"""AI Biome Composer UE5 Studio controller (backend for dockable EUW tab & standalone UE automation).

Provides a clean pure-Python layer (asset classification, Fab search/install payload builders,
studio state defaults, NumPy interpreter discovery) and an Unreal-side ``StudioSession`` class
using ``ToolsetRegistry.execute_tool`` + ``register_slate_post_tick_callback`` for non-blocking
Fab browsing, performance profiling, live lookdev, PCG auto-scatter, and terrain generation.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

STUDIO_VERSION = "3"
DEFAULT_BLENDER_PYTHON = r"C:\Program Files\Blender Foundation\Blender 5.3\5.3\python\bin\python.exe"
DEFAULT_PRESET = "ALPINE_LAKE"
SCATTER_SETTLE_SECONDS = 3.0
ADD_POLL_SECONDS = 2.0
ADD_SETTLE_SECONDS = 8.0
ADD_GIVE_UP_SECONDS = 600.0  # without any new asset; big packs download for minutes
LIVING_TREES = {"CONIFER_TREE", "BROADLEAF_TREE"}
BARE_GROUND = {"ARID_SCRUB_PEBBLES", "SNOW_ICE_SHARDS", "VOLCANIC_RUBBLE", "NONE"}
NEW_BIOME_TINT = 0.65  # how far the project's ground textures are pulled toward a new recipe's colours
MATCHED_BIOME_TINT = 0.25
WOODLAND_SURFACES = {
    "Ground": "/Game/BiomeLibrary/nature/woodland/Surfaces/ground_forest_dark_velvet_moss",
    "Cliff": "/Game/Fab/Megascans/Surfaces/Mossy_Rock_Cliff_umelfhllw/High/umelfhllw_tier_1/Textures",
    "Path": "/Game/Fab/Megascans/Surfaces/Forest_Floor_xdfddec/High/xdfddec_tier_1/Textures",
    "Shoreline": "/Game/Fab/Megascans/Surfaces/Wet_Soil_Ground_shqnchva/High/shqnchva_tier_1/Textures",
}
SCATTER_RETRY_SECONDS = (2.0, 8.0, 20.0)
SCATTER_GIVE_UP_SECONDS = 45.0
API_KEY_ENV = "AI_BIOME_API_KEY"
FAB_MAX_RESULTS = 24
CONTENT_ROOT = "/Game/AIBiome"
LEVEL_FOLDER = f"{CONTENT_ROOT}/Levels"
RECIPE_TAG = "AIBiome.Recipe"
MAX_HISTORY = 5
WEATHERED_MATERIALS = {"M_AIBiome_Ground", "M_AIBiome_Surroundings", "M_AIBiome_GroundedRock"}
MOST_VERTICES = {"ShrubMeshes": 100000, "PlantMeshes": 45000}  # per plant, up close; 20,000 for the rest
PREPARE_SECONDS, PREPARE_FRAMES, PREPARE_SETTLE_FRAMES = 1.5, 4, 60
PLANT_SLOTS = ("TreeMeshes", "ShrubMeshes", "ScrubMeshes", "DeadwoodMeshes", "LeafMeshes", "ReedMeshes", "FernMeshes", "PlantMeshes", "GrassMeshes")
DUST_COLORS = {"desert": (0.36, 0.27, 0.17), "volcanic": (0.15, 0.14, 0.13), "snow": (0.30, 0.27, 0.23)}
MESH_WIDTHS: dict[str, float] = {}  # metres, filled whenever the project is searched for meshes
# The package __init__ imports bpy, so plain Python needs a stand-in package before loading the pack generator.
NATIVE_PACK_BOOTSTRAP = (
    "import sys, types; root = sys.argv.pop(1); pkg = types.ModuleType('ai_biome_composer'); "
    "pkg.__path__ = [root + '/ai_biome_composer']; sys.modules['ai_biome_composer'] = pkg; "
    "from ai_biome_composer.export.ue5_native_pack import main; raise SystemExit(main(sys.argv[1:]))"
)


def _load_sibling(filename: str, module_name: str):
    export_dir = Path(__file__).resolve().parent
    python_root = export_dir.parent.parent  # .../Content/Python (or repo root)
    if str(python_root) not in sys.path:
        sys.path.insert(0, str(python_root))

    # Register parent package so `from ..core...` and `from .ue5_...` resolve
    importlib.import_module("ai_biome_composer.export")

    path = export_dir / filename
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "ai_biome_composer.export"
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def has_leftovers(placed: list[str], slots: dict[str, dict[str, Any]]) -> bool:
    """True while the level still shows meshes from the scatter before this one."""
    wanted = {str(mesh).split(".", 1)[0] for slot in slots.values() for mesh, _weight in slot.get("entries", [])}
    return any(str(mesh).split(".", 1)[0] not in wanted for mesh in placed)


def slots_to_skip(spec: dict[str, Any] | None) -> list[str]:
    """Scatter slots that do not belong in this recipe, so a desert is not filled with woodland plants."""
    if not spec:
        return []
    skip = []
    if not any(p.get("archetype") in LIVING_TREES for p in spec.get("props") or []):
        skip.append("TreeMeshes")
    if spec.get("groundcover_style") in BARE_GROUND:
        skip.append("FernMeshes")
        if spec["groundcover_style"] != "ARID_SCRUB_PEBBLES":  # a desert keeps a few dry tufts
            skip.append("GrassMeshes")
    return skip


def default_studio_state(slug: str = "sunken_forest_relic") -> dict[str, Any]:
    """Return canonical UI state defaults for AI Biome Composer Studio."""
    return {
        "slug": str(slug or "sunken_forest_relic"),
        "prompt": "",
        "preset": DEFAULT_PRESET,
        "season": "summer",
        "lens_preset": "grounded_wide_establishing",
        "lighting_preset": "golden_hour_crosslit",
        "resolution": 1009,
        "tier": "BALANCED",
        "density_scale": 1.0,
        "ground_tiling": 0.0038,
        "path_tiling": 0.0042,
        "cliff_tiling": 0.0022,
        "shoreline_tiling": 0.0040,
        "texture_tint_strength": 0.22,
        "macro_blend_strength": 0.35,
        "moisture_darken": 0.68,
        "dry_roughness_min": 0.80,
        "rock_start_normal_z": 0.78,
        "water_color": [0.008, 0.026, 0.022, 1.0],
        "water_roughness": 0.07,
        "water_opacity": 0.92,
        "water_ripple_strength": 0.14,
        "sun_pitch": -25.0,
        "sun_yaw": -42.0,
        "sun_intensity": 7.0,
        "sun_temp": 5800.0,
        "sky_intensity": 2.8,
        "fog_density": 0.008,
        "wind_strength": 0.25,
        "wind_noise": 0.35,
        "wind_speed": 0.25,
    }


def unique_slug(base: str, taken: Callable[[str], bool]) -> str:
    """``base``, or ``base_2``, ``base_3``... so a new biome never overwrites another one's assets."""
    if not taken(base):
        return base
    number = 2
    while taken(f"{base}_{number}"):
        number += 1
    return f"{base}_{number}"


def next_recipe(recipe: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """The recipe after a change: the old spec moves into the history."""
    history = [*(recipe.get("history") or []), recipe["spec"]][-MAX_HISTORY:]
    return {**recipe, "spec": spec, "history": history}


def previous_recipe(recipe: dict[str, Any]) -> dict[str, Any] | None:
    history = list(recipe.get("history") or [])
    return {**recipe, "spec": history[-1], "history": history[:-1]} if history else None


def _tree_species_key(pkg: str) -> str:
    low = pkg.lower().replace("_", "")
    for sp in ("blackalder", "europeanbeech", "europeanaspen", "norwaymaple", "norwayspruce", "englishoak"):
        if sp in low:
            return sp
    parts = [p for p in pkg.strip("/").split("/") if p]
    return parts[1].lower() if len(parts) >= 2 else pkg.lower()


def auto_classify_project_assets(
    mesh_paths: list[str],
    bounds_m: dict[str, tuple[float, float]] | None = None,
    vertices: dict[str, int] | None = None,
) -> dict[str, list[str]]:
    """Classify Unreal StaticMesh paths into PCG scatter slots, preferring PivotPainter trees."""
    fab_wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_fab_wirer_ctrl")
    lod_re = fab_wirer.LOD_OR_HELPER_RE
    bounds = bounds_m or {}

    slots: dict[str, list[str]] = {
        "TreeMeshes": [],
        "GrassMeshes": [],
        "FernMeshes": [],
        "ReedMeshes": [],
        "BoulderMeshes": [],
        "CliffMeshes": [],
        "DebrisMeshes": [],
        "ShrubMeshes": [],
        "PlantMeshes": [],
        "LeafMeshes": [],
        "LitterMeshes": [],
        "DeadwoodMeshes": [],
        "ScrubMeshes": [],
    }
    raw_trees: list[str] = []

    for raw in sorted(str(p).split(".", 1)[0] for p in mesh_paths if p):
        low = raw.lower()
        stem = raw.rsplit("/", 1)[-1]
        stem_low = stem.lower()

        if "/surfaces/" in low or "/textures/" in low:
            continue
        size = bounds.get(raw, bounds.get(f"{raw}.{stem}"))
        # Whole dead branches pass as fallen wood and dead bushes; the tiny twigs are only parts of trees.
        if re.search(r"^branch_.*_dead_\d+$", stem_low) and "hanging" not in stem_low and size and max(size) >= 1.2:
            slots["DeadwoodMeshes"].append(raw)
            continue
        if "fallen_tree" in low or "dead_tree" in low or "uprooted" in low or "mossy_log" in low or "mossy_tree_log" in low:
            slots["DeadwoodMeshes"].append(raw)
            continue
        if lod_re.search(stem_low):
            continue
        if any(k in low for k in ("dry_common_reed", "giant_reed", "dune_sword", "cattail", "sedge")) or (
            "/bakedplants/" in low and "reed" in low
        ):
            slots["ReedMeshes"].append(raw)
            continue
        # Megascans plants: the folder says what it is, the mesh only has an id.
        scan = re.search(r"/megascans/plants/([^/]+)/", low)
        if scan and size:
            kind, tall = scan.group(1), float(size[0])
            slot = ("ScrubMeshes" if "dead_shrub" in kind else "ShrubMeshes" if re.search(r"willow|shrub|elder|boxwood", kind)
                    else "FernMeshes" if "fern" in kind or ("grass" in kind and tall > 0.75)
                    else "GrassMeshes" if "grass" in kind else "PlantMeshes")
            # Loose blades that came with a scan are too small to see, and some bushes have half a million vertices.
            if tall >= 0.08 and (vertices or {}).get(raw, 0) <= MOST_VERTICES.get(slot, 20000):
                slots[slot].append(raw)
            continue
        if "/pn_groundfoliage/" in low:
            slots["PlantMeshes"].append(raw)
            continue
        if "fallen_leaves" in low:
            slots["LeafMeshes"].append(raw)
            continue
        if re.search(r"ground_root|ground_rock|rocky_ground|/debris_mossy_(tree_roots|pebble)", low):
            slots["LitterMeshes"].append(raw)
            continue
        # Young trees make the shrub layer. One build of each is enough.
        if size and 0.35 <= float(size[0]) < 3.0 and re.search(r"sapling|seedling|/small/", low) and "/simplewind/" not in low:
            slots["ShrubMeshes"].append(raw)
            continue

        h_m = None
        if raw in bounds:
            h_m = float(bounds[raw][0])
        elif f"{raw}.{stem}" in bounds:
            h_m = float(bounds[f"{raw}.{stem}"][0])

        # Exclude Megaplant sub-parts / raw branch cards that are not whole trees or shrubs
        if "/instances/" in low or stem_low.startswith(("branch_", "twig_", "skm_")):
            continue

        # 1. Trees (deferred for PivotPainter deduplication & height filtering)
        compact = low.replace("_", "")
        if any(k in compact for k in ("blackalder", "europeanbeech", "europeanaspen", "norwaymaple", "norwayspruce",
                                       "hornbeam", "englishoak", "spruce", "conifer", "birch",
                                       "pine", "fir", "cedar", "larch", "hazel")) or "pve_" in low or "/trees/" in low or "/bakedtrees/" in low:
            raw_trees.append(raw)
            continue

        # 2. Grass (ankle-height Megascans & low Project Nature clumps)
        if (
            "grass_clumps_" in low
            or "lowgrass_" in stem_low
            or "tdcnfcdr_vare" in stem_low
            or any(stem_low.startswith(p) for p in ("grass_01_", "grass_02_", "grass_12_"))
            or ("grass" in stem_low and h_m is not None and h_m <= 0.45)
        ):
            slots["GrassMeshes"].append(raw)
            continue

        # 3. Ferns & tall understory
        if "tall_grass_" in low or ("tufted_grass_" in low and "tdcnfcdr_vare" not in stem_low) or "/pn_fern/" in low:
            slots["FernMeshes"].append(raw)
            continue

        # 4. Boulders & Cliffs. Fist-sized scans are litter too.
        if ("/megascans/3d/" in low and re.search(r"rock|stone", low) and "cliff" not in low
                and raw in bounds and float(bounds[raw][1]) <= 0.45):
            slots["DebrisMeshes"].append(raw)
            continue
        # A low pile of stones is ground litter, whatever size its name gives.
        if "/megascans/3d/" in low and re.search(r"pile|scatter|debris|rubble|gravel", low):
            # Litter is scattered thickly, so a patch metres across would carpet the ground: place it like a boulder.
            wide = raw in bounds and float(bounds[raw][1]) > 1.5
            slots["BoulderMeshes" if wide else "DebrisMeshes"].append(raw)
            continue
        if "boulder" in low or re.search(r"rock_(small|medium|large)", low):
            slots["BoulderMeshes"].append(raw)
            continue
        if "cliff" in low:
            slots["CliffMeshes"].append(raw)
            continue
        if "/megascans/3d/" in low and re.search(r"rock|stone", low):
            slots["BoulderMeshes"].append(raw)
            continue

        # 5. Debris
        if "debris_mossy_rock_cluster" in low:
            slots["DebrisMeshes"].append(raw)

    # Prefer PivotPainter (_PP) over SimpleWind when both exist for the same tree species
    has_pp_species = {_tree_species_key(p) for p in raw_trees if "/pivotpainter/" in p.lower() or p.lower().endswith("_pp")}
    stems = {p.rsplit("/", 1)[-1].lower() for p in raw_trees}
    for pkg in raw_trees:
        low = pkg.lower()
        if f"{low.rsplit('/', 1)[-1]}_low" in stems:
            continue  # the pack ships a lighter build of the same tree
        sp = _tree_species_key(pkg)
        is_pp = "/pivotpainter/" in low or low.endswith("_pp")
        if sp in has_pp_species and not is_pp and "/simplewind/" in low:
            continue
        stem = pkg.rsplit("/", 1)[-1]
        h_m = bounds.get(pkg, bounds.get(f"{pkg}.{stem}"))
        max_h_m = 34.0 if "/bakedtrees/" in low else 26.0
        if h_m is not None and not (3.0 <= float(h_m[0]) <= max_h_m):
            continue
        slots["TreeMeshes"].append(pkg)

    return slots


def build_fab_sellers_request(seller_name: str = "Quixel Megascans", count: int = 12) -> tuple[str, str, dict[str, Any]]:
    """Build (toolset_name, tool_name, payload) for FabToolset.SearchFabSellers."""
    n = max(1, min(FAB_MAX_RESULTS, int(count)))
    return ("FabToolset.FabToolset", "SearchFabSellers", {"sellerName": str(seller_name or "Quixel Megascans").strip(), "count": n})


def build_fab_details_request(listing_id: str) -> tuple[str, str, dict[str, Any]]:
    """Build (toolset_name, tool_name, payload) for FabToolset.GetFabListingDetails."""
    return ("FabToolset.FabToolset", "GetFabListingDetails", {"listingId": str(listing_id or "").strip()})


def build_fab_search_request(
    query: str,
    *,
    mode: str = "free_packs",
    count: int = 12,
    free_only: bool = True,
    sellers: str = "",
    excluded_sellers: str = "",
    min_average_rating: int = 0,
    sort_by: str = "",
    listing_types: str = "",
    asset_formats: str = "",
    categories: str = "",
    tags: str = "",
) -> tuple[str, str, dict[str, Any]]:
    """Build (toolset_name, tool_name, payload) for FabToolset search."""
    q = str(query or "").strip()
    n = max(1, min(FAB_MAX_RESULTS, int(count)))
    if mode == "my_library":
        payload: dict[str, Any] = {"keywords": q, "count": n}
        if listing_types:
            payload["listingTypes"] = listing_types
        if sellers:
            payload["sellers"] = sellers
        if asset_formats:
            payload["assetFormats"] = asset_formats
        return ("FabToolset.FabToolset", "SearchFabMyLibrary", payload)

    if mode in ("surfaces", "models"):
        payload = {
            "keywords": q,
            "bFreeOnly": bool(free_only),
            "assetFormats": asset_formats or "gltf",
            "count": n,
            "listingTypes": listing_types or ("material" if mode == "surfaces" else "3d-model"),
        }
    elif mode == "megascans_gltf":
        payload = {
            "keywords": q,
            "bFreeOnly": bool(free_only),
            "assetFormats": asset_formats or "gltf,converted-files",
            "count": n,
        }
    elif mode == "megascans_p1":
        payload = {
            "keywords": q,
            "bFreeOnly": True,
            "assetFormats": asset_formats or "gltf,unreal-engine",
            "sortBy": sort_by or "relevance",
            "count": n,
        }
        if listing_types:
            payload["listingTypes"] = listing_types
    elif mode == "fallback_p2":
        payload = {
            "keywords": q,
            "bFreeOnly": True,
            "assetFormats": asset_formats or "unreal-engine,gltf,converted-files",
            "minAverageRating": max(0, min(5, int(min_average_rating or 4))),
            "sortBy": sort_by or "rating",
            "count": n,
        }
        if listing_types:
            payload["listingTypes"] = listing_types
    else:
        payload = {
            "keywords": q,
            "bFreeOnly": bool(free_only),
            "assetFormats": asset_formats or "unreal-engine",
            "count": n,
        }
        if listing_types:
            payload["listingTypes"] = listing_types

    if sellers:
        payload["sellers"] = sellers
    if excluded_sellers:
        payload["excludedSellers"] = excluded_sellers
    if min_average_rating and "minAverageRating" not in payload:
        payload["minAverageRating"] = max(0, min(5, int(min_average_rating)))
    if sort_by and "sortBy" not in payload:
        payload["sortBy"] = sort_by
    if categories:
        payload["categories"] = categories
    if tags:
        payload["tags"] = tags
    return ("FabToolset.FabToolset", "SearchFabListings", payload)


def parse_fab_search_response(raw_json: str) -> list[dict[str, Any]]:
    """Parse JSON returned by SearchFabListings / SearchFabMyLibrary into normalized items."""
    if not raw_json or not str(raw_json).strip():
        return []
    data = json.loads(raw_json)
    if isinstance(data, dict) and isinstance(data.get("returnValue"), str):
        data = json.loads(data["returnValue"])
    if not isinstance(data, dict):
        return []
    results = data.get("results") or []
    out: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        rating_raw = item.get("rating")
        rating_val = float(rating_raw) if isinstance(rating_raw, (int, float)) else None
        out.append({
            "listingId": str(item.get("listingId") or ""),
            "title": str(item.get("title") or ""),
            "seller": str(item.get("seller") or ""),
            "sellerId": str(item.get("sellerId") or ""),
            "listingType": str(item.get("listingType") or ""),
            "category": str(item.get("category") or ""),
            "fabUrl": str(item.get("fabUrl") or ""),
            "free": bool(item.get("free", False)),
            "discounted": bool(item.get("discounted", False)),
            "mature": bool(item.get("mature", False)),
            "owned": bool(item.get("owned", False)),
            "installable": bool(item.get("installable", True)),
            "rating": rating_val,
            "ratingCount": int(item["ratingCount"]) if isinstance(item.get("ratingCount"), int) else None,
            "licenses": list(item.get("licenses") or []),
            "assetFormats": list(item.get("assetFormats") or []),
            "engineVersions": list(item.get("engineVersions") or []),
            "targetPlatforms": list(item.get("targetPlatforms") or []),
            "distributionMethod": str(item.get("distributionMethod") or ""),
            "installOptions": list(item.get("installOptions") or []),
            "notInstallableReason": str(item.get("notInstallableReason") or ""),
        })
    return out


def build_fab_install_request(listing: dict[str, Any], *, file_id: str = "") -> tuple[str, str, dict[str, Any]]:
    """Build (toolset_name, tool_name, payload) for FabToolset.InstallFabListing."""
    opts = [
        o for o in (listing.get("installOptions") or [])
        if isinstance(o, dict) and o.get("assetFormat") and o.get("distributionMethod") not in {"complete_project", "engine"}
    ]
    if not opts:
        raise ValueError(f"Listing {listing.get('title') or listing.get('listingId')!r} has no editor-installable options.")
    opt = dict(opts[0])
    payload: dict[str, Any] = {
        "listingId": str(listing.get("listingId") or ""),
        "title": str(listing.get("title") or ""),
        "assetFormat": str(opt["assetFormat"]),
    }
    if opt.get("engineVersion"):
        payload["engineVersion"] = str(opt["engineVersion"])
    if opt.get("distributionMethod"):
        payload["distributionMethod"] = str(opt["distributionMethod"])
    if file_id:
        payload["fileId"] = str(file_id)
    return ("FabToolset.FabToolset", "InstallFabListing", payload)


def save_project_asset_index(
    path: Path | str,
    slots: dict[str, list[str]],
    surfaces: dict[str, dict[str, str]],
    bounds_cm: dict[str, Any] | None = None,
) -> Path:
    """Persist scanned /Game/ project assets & Z-up cm bounds so subsequent runs avoid full registry walks."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "units": "cm",
        "slots": {str(k): list(v) for k, v in (slots or {}).items()},
        "surfaces": {str(k): dict(v) for k, v in (surfaces or {}).items()},
        "bounds_cm": {str(k): list(v) if isinstance(v, (list, tuple)) else v for k, v in (bounds_cm or {}).items()},
    }
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return p


def load_project_asset_index(path: Path | str) -> dict[str, Any] | None:
    """Load cached UE project asset index from `<Project>/Saved/AIBiome/project_asset_index.json`."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("schema_version") == 1 else None
    except (OSError, ValueError):
        return None


def find_numpy_python(candidates: list[str] | None = None) -> str | None:
    """Return the first existing Python executable from candidates (preferring Blender Python with NumPy)."""
    search = list(candidates) if candidates is not None else [DEFAULT_BLENDER_PYTHON, sys.executable]
    # sys.executable is UnrealEditor.exe inside the editor: never launch that as an interpreter.
    found = [str(c) for c in search if c and Path(c).is_file() and Path(c).name.lower().startswith("python")]
    # The UE editor Python has no NumPy, so it is only a last resort.
    return next((c for c in found if "ue_5" not in c.lower()), found[0] if found else None)


def build_native_pack_command(
    py_exe: str, repo_root: str, out_root: str, *, prompt: str = "", preset: str = "",
    resolution: int = 1009, tier: str = "BALANCED", spec_path: str = "", change: str = "",
    seed: int | None = None, size_m: float | None = None,
) -> list[str]:
    """Command line for ue5_native_pack in a plain (non-Blender) Python. API keys travel by environment only."""
    cmd = [py_exe, "-c", NATIVE_PACK_BOOTSTRAP, str(repo_root).replace("\\", "/"), "--out", str(out_root),
           "--res", str(int(resolution)), "--tier", str(tier)]
    if seed is not None:
        cmd += ["--seed", str(int(seed))]
    if size_m is not None and float(size_m) > 0:
        cmd += ["--size", str(float(size_m))]
    if spec_path:
        return [*cmd, "--spec", str(spec_path), *(["--change", change.strip()] if change.strip() else [])]
    if prompt.strip():
        return [*cmd, "--prompt", prompt.strip()]
    return [*cmd, "--preset", preset or DEFAULT_PRESET]


SKY_BOOTSTRAP = NATIVE_PACK_BOOTSTRAP.replace("export.ue5_native_pack", "core.sky")


def editor_numpy_python() -> tuple[str, str]:
    """(interpreter, NumPy's folder) for the editor's own Python, or ("", "") when NumPy is not installed there.

    The Unreal plugin declares NumPy in its .uplugin, so the editor installs it under Intermediate/PipInstall.
    """
    spec = importlib.util.find_spec("numpy")
    exe = Path(sys.executable or "")
    if spec is None or not spec.origin or not exe.name.lower().startswith("python") or not exe.is_file():
        return "", ""
    return str(exe), str(Path(spec.origin).resolve().parents[1])


def native_pack_environment(api_key: str = "", base: dict[str, str] | None = None,
                            python_path: str = "") -> dict[str, str]:
    """Child environment with only ``python_path`` as extra Python path, and the API key when one was typed."""
    env = dict(os.environ if base is None else base)
    for name in ("PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    env["PYTHONIOENCODING"] = "utf-8"
    if python_path:
        env["PYTHONPATH"] = python_path
    if api_key.strip():
        env[API_KEY_ENV] = api_key.strip()
    return env


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

class ToolsetAsyncRunner:
    """Non-blocking dispatcher around unreal.ToolsetRegistry.execute_tool via Slate post-tick."""

    def __init__(self, timeout_seconds: float = 600.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._pending: list[tuple[Any, Callable[[str, str], None], float]] = []
        self._tick_handle: Any = None

    def run(self, toolset_name: str, tool_name: str, payload: dict[str, Any],
            on_done: Callable[[str, str], None]) -> None:
        import unreal

        try:
            res = unreal.ToolsetRegistry.execute_tool(toolset_name, tool_name, json.dumps(payload))
            if self._tick_handle is None:
                self._tick_handle = unreal.register_slate_post_tick_callback(self._on_tick)
        except Exception as exc:
            on_done("", f"{tool_name} failed: {exc}")
            return
        self._pending.append((res, on_done, time.monotonic() + self.timeout_seconds))

    def _on_tick(self, _delta: float) -> None:
        import unreal

        waiting, completed = [], []
        for res, cb, deadline in self._pending:
            try:
                if res.get_editor_property("is_complete"):
                    value = str(res.get_editor_property("value") or "")
                    error = str(res.get_editor_property("error") or "")
                elif time.monotonic() >= deadline:
                    value, error = "", "Toolset timed out. Check operation status before retrying."
                else:
                    waiting.append((res, cb, deadline))
                    continue
            except Exception as exc:
                value, error = "", f"Toolset polling failed: {exc}"
            completed.append((cb, value, error))
        self._pending = waiting
        if not waiting and self._tick_handle is not None:
            unreal.unregister_slate_post_tick_callback(self._tick_handle)
            self._tick_handle = None
        for cb, value, error in completed:
            try:
                cb(value, error)
            except Exception as exc:
                unreal.log_error(f"[AI Biome] Toolset callback failed: {exc}")


class StudioSession:
    """Live Unreal Editor session controller for the AI Biome Composer Studio UI."""

    def __init__(self, slug: str | None = None) -> None:
        self.slug = slug
        self.quality_mode = "Live Walk"
        self.runner = ToolsetAsyncRunner()
        self._bg_done: list[tuple[Callable[[str, str], None], str, str]] = []
        self._bg_lock = threading.Lock()
        self._bg_tick_handle: Any = None
        self._bg_running = 0
        self._watch_id = 0
        self._quixel_seller_id: str = ""

    def scan_level(self, slug: str | None = None) -> dict[str, Any]:
        """Inspect active biome landscape, PCG counts, materials, lighting, and GlobalFoliage wind."""
        import unreal

        mel = unreal.MaterialEditingLibrary
        eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")

        landscape, active_slug = wirer.find_landscape(unreal, slug or self.slug)
        self.slug = active_slug
        state = default_studio_state(active_slug)

        pcg_counts: dict[str, int] = {}
        total_instances = 0
        for a in eas.get_all_level_actors():
            lbl = a.get_actor_label()
            cls = a.get_class().get_name()
            if f"{active_slug}_PCG_Scatter" in lbl:
                for c in a.get_components_by_class(unreal.InstancedStaticMeshComponent):
                    cnt = int(c.get_instance_count())
                    if cnt > 0 and c.static_mesh:
                        sm_name = c.static_mesh.get_name()
                        pcg_counts[sm_name] = pcg_counts.get(sm_name, 0) + cnt
                        total_instances += cnt
            elif cls == "DirectionalLight":
                dc = a.get_component_by_class(unreal.DirectionalLightComponent)
                rot = a.get_actor_rotation()
                state["sun_pitch"] = round(float(rot.pitch), 2)
                state["sun_yaw"] = round(float(rot.yaw), 2)
                if dc:
                    state["sun_intensity"] = round(float(dc.intensity), 3)
                    state["sun_temp"] = round(float(dc.temperature), 1)
            elif cls == "SkyLight":
                lc = a.get_component_by_class(unreal.SkyLightComponent)
                if lc:
                    state["sky_intensity"] = round(float(lc.intensity), 3)
            elif cls == "ExponentialHeightFog":
                fc = a.get_component_by_class(unreal.ExponentialHeightFogComponent)
                if fc:
                    state["fog_density"] = round(float(fc.fog_density), 5)
            elif "GlobalFoliage" in lbl:
                for attr, key in (("wind_strength", "wind_strength"), ("wind_noise", "wind_noise"), ("wind_speed", "wind_speed")):
                    try:
                        state[key] = round(float(a.get_editor_property(attr)), 3)
                    except Exception:
                        pass

        mi, wmi = self._biome_materials(active_slug)
        if mi:
            for pname, key in (
                ("Ground_Tiling", "ground_tiling"), ("Path_Tiling", "path_tiling"),
                ("Cliff_Tiling", "cliff_tiling"), ("Shoreline_Tiling", "shoreline_tiling"),
                ("TextureTintStrength", "texture_tint_strength"), ("MacroBlendStrength", "macro_blend_strength"),
                ("MoistureDarken", "moisture_darken"), ("DryRoughnessMin", "dry_roughness_min"),
                ("RockStartNormalZ", "rock_start_normal_z"),
            ):
                try:
                    state[key] = round(float(mel.get_material_instance_scalar_parameter_value(mi, pname)), 4)
                except Exception:
                    pass

        if wmi:
            try:
                wc = mel.get_material_instance_vector_parameter_value(wmi, "Water Color")
                state["water_color"] = [round(wc.r, 4), round(wc.g, 4), round(wc.b, 4), round(wc.a, 4)]
                state["water_roughness"] = round(float(mel.get_material_instance_scalar_parameter_value(wmi, "Roughness")), 4)
                state["water_opacity"] = round(float(mel.get_material_instance_scalar_parameter_value(wmi, "Opacity")), 4)
                state["water_ripple_strength"] = round(float(mel.get_material_instance_scalar_parameter_value(wmi, "RippleStrength")), 4)
            except Exception:
                pass

        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        state["density_scale"] = scatter.read_density(unreal, active_slug) or state["density_scale"]
        return {
            "slug": active_slug,
            "landscape": landscape.get_actor_label(),
            "total_instances": total_instances,
            "pcg_mesh_count": len(pcg_counts),
            "state": state,
        }

    @staticmethod
    def _biome_materials(slug: str) -> tuple[Any, Any]:
        """(landscape instance, water instance) that this biome's actors use in the open level."""
        import unreal

        tag, land_mi, water_mi = unreal.Name(f"AIBiome:{slug}"), None, None
        for actor in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
            if tag not in list(actor.tags):
                continue
            if isinstance(actor, unreal.Landscape):
                land_mi = actor.get_editor_property("landscape_material")
            elif isinstance(actor, unreal.StaticMeshActor) and actor.get_actor_label().endswith("_Water"):
                water_mi = actor.static_mesh_component.get_material(0)
        instance = unreal.MaterialInstanceConstant
        return (land_mi if isinstance(land_mi, instance) else None,
                water_mi if isinstance(water_mi, instance) else None)

    def apply_lookdev(self, state: dict[str, Any]) -> dict[str, Any]:
        """Live-apply landscape material, water material, lighting, fog, and wind parameters (one undo step)."""
        import unreal

        with unreal.ScopedEditorTransaction("AI Biome Lookdev"):
            return self._apply_lookdev(state)

    def _apply_lookdev(self, state: dict[str, Any]) -> dict[str, Any]:
        import unreal

        eal = unreal.EditorAssetLibrary
        mel = unreal.MaterialEditingLibrary
        eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        merged = {**default_studio_state(self.slug or state.get("slug") or "sunken_forest_relic"), **state}

        mi, wmi = self._biome_materials(str(merged["slug"]))
        if mi:
            mi.modify()
            for pname, key in (
                ("Ground_Tiling", "ground_tiling"), ("Path_Tiling", "path_tiling"),
                ("Cliff_Tiling", "cliff_tiling"), ("Shoreline_Tiling", "shoreline_tiling"),
                ("TextureTintStrength", "texture_tint_strength"), ("MacroBlendStrength", "macro_blend_strength"),
                ("MoistureDarken", "moisture_darken"), ("DryRoughnessMin", "dry_roughness_min"),
                ("RockStartNormalZ", "rock_start_normal_z"),
            ):
                if key in merged:
                    mel.set_material_instance_scalar_parameter_value(mi, pname, float(merged[key]))
            mel.update_material_instance(mi)
            eal.save_loaded_asset(mi, False)

        if wmi:
            wmi.modify()
            wc = merged.get("water_color") or [0.008, 0.026, 0.022, 1.0]
            mel.set_material_instance_vector_parameter_value(wmi, "Water Color", unreal.LinearColor(*[float(c) for c in wc[:4]]))
            mel.set_material_instance_scalar_parameter_value(wmi, "Roughness", float(merged["water_roughness"]))
            mel.set_material_instance_scalar_parameter_value(wmi, "Opacity", float(merged["water_opacity"]))
            mel.set_material_instance_scalar_parameter_value(wmi, "RippleStrength", float(merged["water_ripple_strength"]))
            mel.update_material_instance(wmi)
            eal.save_loaded_asset(wmi, False)

        for a in eas.get_all_level_actors():
            cls = a.get_class().get_name()
            lbl = a.get_actor_label()
            if cls == "DirectionalLight":
                a.modify()
                a.root_component.modify()
                a.set_actor_rotation(unreal.Rotator(pitch=float(merged["sun_pitch"]), yaw=float(merged["sun_yaw"]), roll=0.0), False)
                dc = a.get_component_by_class(unreal.DirectionalLightComponent)
                if dc:
                    dc.set_editor_property("intensity", float(merged["sun_intensity"]))
                    dc.set_editor_property("temperature", float(merged["sun_temp"]))
            elif cls == "SkyLight":
                lc = a.get_component_by_class(unreal.SkyLightComponent)
                if lc:
                    lc.set_editor_property("intensity", float(merged["sky_intensity"]))
            elif cls == "ExponentialHeightFog":
                fc = a.get_component_by_class(unreal.ExponentialHeightFogComponent)
                if fc:
                    fc.set_editor_property("fog_density", float(merged["fog_density"]))
            elif "GlobalFoliage" in lbl:
                a.modify()
                a.set_editor_property("wind_strength", float(merged["wind_strength"]))
                a.set_editor_property("wind_noise", float(merged["wind_noise"]))
                a.set_editor_property("wind_speed", float(merged["wind_speed"]))
                if hasattr(a, "rerun_construction_scripts"):
                    a.rerun_construction_scripts()

        return {"applied": True, "slug": merged["slug"]}

    @staticmethod
    def _classify_project() -> dict[str, list[str]]:
        """Every usable Static Mesh in the project, sorted into scatter slots."""
        import unreal

        eal = unreal.EditorAssetLibrary
        ar = unreal.AssetRegistryHelpers.get_asset_registry()
        flt = unreal.ARFilter(class_names=["StaticMesh"], package_paths=["/Game"], recursive_paths=True)
        mesh_paths: list[str] = []
        bounds_m: dict[str, tuple[float, float]] = {}
        vertices: dict[str, int] = {}
        stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
        for asset_data in ar.get_assets(flt):
            pkg = str(asset_data.package_name)
            if (pkg.startswith("/Game/AIBiome") and not pkg.startswith((
                "/Game/AIBiome/BakedTrees/",
                "/Game/AIBiome/BakedPlants/",
            ))) or pkg.startswith("/Game/__"):
                continue
            mesh_paths.append(pkg)
            sm = eal.load_asset(pkg)
            if sm and isinstance(sm, unreal.StaticMesh):
                b = sm.get_bounds()
                bounds_m[pkg] = (round(b.box_extent.z * 2.0 / 100.0, 2), round(max(b.box_extent.x, b.box_extent.y) * 2.0 / 100.0, 2))
                if "/megascans/plants/" in pkg.lower():
                    vertices[pkg] = stats.get_number_verts(sm, 0)

        MESH_WIDTHS.clear()
        MESH_WIDTHS.update({path: width for path, (_height, width) in bounds_m.items()})
        classified = auto_classify_project_assets(mesh_paths, bounds_m=bounds_m, vertices=vertices)
        nanite_fol = _load_sibling("ue5_nanite_foliage.py", "aibiome_nanite_foliage_studio")
        copies = nanite_fol.list_existing_copies(unreal)
        if copies:
            for slot in ("GrassMeshes", "FernMeshes", "PlantMeshes"):
                classified[slot] = [nanite_fol.resolve_nanite_override(p, copies) for p in classified.get(slot, [])]
        return classified

    # -- filling gaps from Fab --

    @staticmethod
    def _project_packages() -> list[str]:
        import unreal

        registry = unreal.AssetRegistryHelpers.get_asset_registry()
        return [str(d.package_name) for d in registry.get_assets_by_path("/Game", recursive=True)]

    def find_missing(self, slug: str, on_done: Callable[[list[dict[str, Any]], list[dict[str, Any]], str], None]) -> None:
        """Check the 10-biome BOM against asset_catalog.json and search Fab (My Library -> Megascans -> Fallback).

        Downloads nothing. Saves ``pending_build_state.json`` with clickable Fab links for any paid/manual slots.
        Calls ``on_done(gaps, suggestions, error)``; each suggestion is a listing plus "slot", "label", and "size_m".
        """
        import unreal

        catalog_mod = _load_sibling("ue5_asset_catalog.py", "aibiome_asset_catalog_studio")
        fab_pipe = _load_sibling("ue5_fab_pipeline.py", "aibiome_fab_pipeline_studio")

        spec = (self.read_recipe(slug) or {}).get("spec") or {}
        saved_dir = catalog_mod.project_saved_dir(unreal)
        catalog = catalog_mod.reindex_project_catalog(unreal, save=True)
        gap_report = fab_pipe.check_bom_gaps(spec, catalog)
        biome_id = str(gap_report.get("biome_id") or "")
        gaps = list(gap_report.get("missing") or [])
        if not gaps:
            fab_pipe.clear_pending_build_state(saved_dir)
            on_done([], [], "")
            return

        pools: dict[str, list[dict[str, Any]]] = {g["slot"]: [] for g in gaps}
        manual_by_slot: dict[str, list[dict[str, Any]]] = {g["slot"]: [] for g in gaps}
        found: list[dict[str, Any]] = []
        errors: list[str] = []
        searches: list[tuple[dict[str, Any], dict[str, Any], bool]] = []

        def _queue_searches() -> None:
            for gap in gaps:
                q = str(gap.get("query") or gap.get("label") or gap["slot"]).strip()
                ltype = "material" if gap["slot"] == "terrain_materials" else ""
                searches.append((gap, fab_pipe.build_my_library_request(q, count=12), True))
                searches.append((
                    gap,
                    fab_pipe.build_megascans_search_request(q, self._quixel_seller_id, count=12, listing_types=ltype),
                    False,
                ))
                searches.append((
                    gap,
                    fab_pipe.build_third_party_fallback_request(q, self._quixel_seller_id, count=12, listing_types=ltype),
                    False,
                ))
            _run_next_search()

        def _run_next_search() -> None:
            if not searches:
                for gap in gaps:
                    pools[gap["slot"]] = fab_pipe.rank_slot_candidates(
                        pools[gap["slot"]],
                        biome_id,
                        quixel_seller_id=self._quixel_seller_id,
                    )
                _verify_next(list(gaps), 0, 0)
                return
            gap, req, is_library = searches.pop(0)

            def _got(val: str, error: str) -> None:
                if error:
                    errors.append(error)
                else:
                    items = parse_fab_search_response(val)
                    if is_library:
                        for it in items:
                            it["owned"] = True
                    pools[gap["slot"]].extend(items)
                _run_next_search()

            self.runner.run("FabToolset.FabToolset", req["tool"], req["arguments"], _got)

        def _finish() -> None:
            covered = {item["slot"] for item in found}
            pending_slots: list[dict[str, Any]] = []
            for gap in gaps:
                slot_key = gap["slot"]
                if slot_key not in covered:
                    pending_slots.append({
                        "slot": slot_key,
                        "label": gap.get("label", slot_key),
                        "query": gap.get("query", ""),
                        "candidates": manual_by_slot.get(slot_key, [])[:3],
                    })
            if pending_slots:
                state = fab_pipe.build_pending_state(
                    slug=slug,
                    biome_spec=spec,
                    resolved_slots=[s["slot"] for s in (gap_report.get("satisfied") or [])],
                    pending_slots=pending_slots,
                )
                fab_pipe.save_pending_build_state(saved_dir, state)
            else:
                fab_pipe.clear_pending_build_state(saved_dir)
            on_done(gaps, found, errors[0] if errors and not found and not pending_slots else "")

        def _verify_next(left: list[dict[str, Any]], auto_taken: int, inspected: int) -> None:
            if not left:
                _finish()
                return
            gap = left[0]
            slot_key = gap["slot"]
            pool = pools[slot_key]
            chosen = {item["listingId"] for item in found}
            while pool and pool[0].get("listingId") in chosen:
                pool.pop(0)
            if auto_taken >= 2 or inspected >= 3 or not pool:
                _verify_next(left[1:], 0, 0)
                return
            item = pool.pop(0)
            detail_req = fab_pipe.build_listing_details_request(str(item.get("listingId") or ""))

            def _detail(val: str, error: str) -> None:
                details = None if error else fab_pipe.parse_tool_json(val)
                classified = fab_pipe.classify_listing_acquisition(item, details)
                if classified["action"] == "auto_install":
                    found.append({
                        **item,
                        "slot": slot_key,
                        "label": gap.get("label", slot_key),
                        "size_m": None,
                        "fabUrl": classified["fabUrl"] or item.get("fabUrl", ""),
                        "price_display": classified["price_display"],
                    })
                    _verify_next(left, auto_taken + 1, inspected + 1)
                else:
                    manual_by_slot[slot_key].append(classified)
                    _verify_next(left, auto_taken, inspected + 1)

            self.runner.run("FabToolset.FabToolset", detail_req["tool"], detail_req["arguments"], _detail)

        if self._quixel_seller_id:
            _queue_searches()
        else:
            seller_req = fab_pipe.build_search_sellers_request()

            def _got_seller(val: str, error: str) -> None:
                if not error:
                    self._quixel_seller_id = fab_pipe.extract_seller_id(fab_pipe.parse_tool_json(val))
                _queue_searches()

            self.runner.run("FabToolset.FabToolset", seller_req["tool"], seller_req["arguments"], _got_seller)

    def add_listings(self, items: list[dict[str, Any]], on_progress: Callable[[str], None],
                     on_done: Callable[[list[str], list[str]], None]) -> None:
        """Install listings one after another, wait until they are imported, and save them.

        Calls ``on_done(added titles, problems)``.
        """
        import unreal

        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        before = set(self._project_packages())
        queue, waiting, problems = list(items), [], []

        def _next() -> None:
            if not queue:
                if waiting:
                    on_progress(f"Downloading and importing {len(waiting)} from Fab. You can keep working.")
                    _watch()
                else:
                    on_done([], problems)
                return
            _install(queue.pop(0), "")

        def _install(item: dict[str, Any], file_id: str) -> None:
            on_progress(f"Asking Fab for {item['title']}...")

            def _answer(response: dict[str, Any], error: str) -> None:
                status = str(response.get("status") or "")
                choice = assets.pick_quality_file(response.get("files") or []) if status == "choose-file" else None
                if choice and not file_id and not error:
                    _install(item, str(choice["fileId"]))
                    return
                if not error and status in ("handed-to-editor", "already-in-progress"):
                    waiting.append(item)
                else:
                    problems.append(f"{item['title']}: {error or response.get('message') or 'Fab did not start the download'}")
                _next()

            self.install_fab(item, _answer, file_id=file_id)

        def _watch() -> None:
            state = {"next": 0.0, "count": -1, "changed": time.monotonic()}
            handle: list[Any] = []

            def _tick(_delta: float) -> None:
                now = time.monotonic()
                if now < state["next"]:
                    return
                state["next"] = now + ADD_POLL_SECONDS
                new = [p for p in self._project_packages() if p not in before]
                if len(new) != state["count"]:
                    state.update(count=len(new), changed=now)
                quiet = now - state["changed"]
                missing = [i["title"] for i in waiting
                           if not assets.arrived(i["title"], str(i["installOptions"][0].get("assetFormat")), new)]
                if quiet < (ADD_GIVE_UP_SECONDS if missing else ADD_SETTLE_SECONDS):
                    return
                unreal.unregister_slate_post_tick_callback(handle[0])
                added = set(new)
                for package in list(unreal.EditorLoadingAndSavingUtils.get_dirty_content_packages()):
                    if package.get_name() in added:
                        unreal.EditorAssetLibrary.save_asset(package.get_name(), only_if_is_dirty=False)
                problems.extend(f"{title}: still not imported. Check the editor's Fab notification" for title in missing)
                on_done([i["title"] for i in waiting if i["title"] not in missing], problems)

            handle.append(unreal.register_slate_post_tick_callback(_tick))

        _next()

    def use_new_ground(self, slug: str) -> bool:
        """Wire ground that just arrived for a biome generated here."""
        spec = (self.read_recipe(slug) or {}).get("spec")
        return bool(spec) and self._dress_ground(slug, spec)

    def auto_discover_and_scatter(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Auto-discover StaticMeshes and surfaces under /Game/ and rebuild PCG scatter cleanly."""
        import unreal

        fab_wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_fab_wirer_ctrl")
        wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")

        merged = {**default_studio_state(self.slug or "sunken_forest_relic"), **(state or {})}
        _, slug = wirer.find_landscape(unreal, self.slug or merged["slug"])
        self.slug = slug

        classified, amounts, unsuited, skipped, season, spec = self._choose_meshes(slug)
        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        layers, _suits = self._surface_layers(spec, merged)
        made = self._plant_looks(slug, classified, season) or {}
        options: dict[str, dict[str, Any]] = {slot: {"density": amount} for slot, amount in amounts.items()}
        for slot in PLANT_SLOTS:
            own = {m: made[m] for m in classified.get(slot, []) if m in made}
            if own:
                options.setdefault(slot, {})["looks"] = own
        if any("/megascans/" in m.lower() for m in classified.get("ScrubMeshes", [])):
            options.setdefault("ScrubMeshes", {})["scale"] = assets.DEAD_BUSH_SCALE  # whole bushes, not branches
        self._set_cover(slug, bool(classified.get("GrassMeshes")) and season != "dry", season, spec)
        plan = fab_wirer.build_fab_wire_plan(
            slug,
            layers=layers,
            slots=classified,
            tree_proxy="TreeMeshes" not in skipped,
            density_scale=float(merged["density_scale"]),
            disable_foliage_nanite=True,
            slot_options=options,
        )
        res = fab_wirer.apply_fab_scene(unreal, plan, landscape_slug=slug, lighting=False, biome_spec=spec)

        self._rebind_scatter(slug)
        valley = self.rebuild_valley_detail(slug, density_scale=float(merged["density_scale"]))
        distant = self._plant_hills(slug)
        self.weather_on_ground(self.sky_state()["sky"])  # new materials start out dry
        try:
            self._apply_water_flow(slug)
        except Exception:
            pass
        try:
            self.make_walkable(slug)
        except Exception:
            pass
        try:
            self._ensure_fx(slug, spec)
        except Exception:
            pass
        return {"slug": slug, "slot_counts": {k: len(v) for k, v in classified.items()}, "result": res,
                "skipped": skipped, "unsuited": unsuited, "distant_trees": distant, "valley_detail": valley}

    def _choose_meshes(self, slug: str) -> tuple[dict[str, list[str]], dict[str, float], list[str], list[str], str | None, Any]:
        """(meshes per slot, amounts, slots without a match, slots left out, season, recipe) for this biome."""
        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        spec = (self.read_recipe(slug) or {}).get("spec")
        classified, skipped = self._classify_project(), slots_to_skip(spec)
        for slot in skipped:
            classified.pop(slot, None)
        classified, unsuited = assets.pick_meshes(classified, spec)
        classified, amounts = assets.dress_scene(classified, spec, MESH_WIDTHS)
        return classified, amounts, unsuited, skipped, assets.season_of(spec), spec

    @staticmethod
    def _plant_looks(slug: str, classified: dict[str, list[str]], season: str | None, seconds: float | None = None
                     ) -> dict[str, list[str]] | None:
        import unreal

        looks = _load_sibling("ue5_plant_looks.py", "aibiome_looks_studio")
        return looks.build_looks(unreal, slug, [m for s in PLANT_SLOTS for m in classified.get(s, [])], season,
                                 _load_sibling("ue5_landscape_material.py", "aibiome_landscape_material_studio"),
                                 None if seconds is None else time.monotonic() + seconds)

    def bake_pve_trees(
        self,
        slug: str | None,
        on_done: Callable[[list[str], list[str], str], None],
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        """Bake any PVE / Megaplants trees in the project into Nanite Voxel StaticMeshes."""
        import unreal

        pve = _load_sibling("ue5_pve_trees.py", "aibiome_pve_trees_studio")
        if not pve.is_pve_available(unreal):
            on_done([], [], "")
            return
        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        spec = (self.read_recipe(slug) or {}).get("spec") if slug else None
        wants_conifer = assets.wants_conifers(spec) if spec else None
        pve.bake_pve_trees_async(unreal, on_done, wants_conifer=wants_conifer, on_progress=on_progress)

    def prepare_scatter(self, on_ready: Callable[[str], None]) -> None:
        """Bake any PVE voxel trees and make plant materials over frames, then call ``on_ready(error)``."""
        import unreal

        wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")
        pve = _load_sibling("ue5_pve_trees.py", "aibiome_pve_trees_studio")
        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        state: dict[str, Any] = {"chosen": None, "wait": 0, "done": False}
        handle: list[Any] = []

        def _finish(error: str) -> None:
            if handle:
                unreal.unregister_slate_post_tick_callback(handle[0])
            on_ready(error)

        def _tick(_delta: float) -> None:
            state["wait"] -= 1
            if state["wait"] > 0:
                return
            if state["done"]:
                _finish("")
                return
            try:
                if state["chosen"] is None:
                    _, slug = wirer.find_landscape(unreal, self.slug)
                    picked = self._choose_meshes(slug)
                    state["chosen"] = (slug, picked[0], picked[4])
                state["done"] = self._plant_looks(*state["chosen"], seconds=PREPARE_SECONDS) is not None
                state["wait"] = PREPARE_SETTLE_FRAMES if state["done"] else PREPARE_FRAMES
            except Exception as exc:
                _finish(str(exc) or type(exc).__name__)

        def _start_looks() -> None:
            handle.append(unreal.register_slate_post_tick_callback(_tick))

        if not pve.is_pve_available(unreal):
            _start_looks()
            return

        spec = (self.read_recipe(self.slug) or {}).get("spec") if self.slug else None
        wants_conifer = assets.wants_conifers(spec) if spec else None

        def _after_bake(baked: list[str], warnings: list[str], err: str) -> None:
            for w in warnings:
                unreal.log_warning(f"[AI Biome] PVE bake: {w}")
            if err:
                unreal.log_warning(f"[AI Biome] PVE bake skipped: {err}")
            elif baked:
                unreal.log(f"[AI Biome] Baked {len(baked)} PVE Nanite voxel trees into {pve.BAKED_TREES_FOLDER}.")
            _start_looks()

        pve.bake_pve_trees_async(unreal, _after_bake, wants_conifer=wants_conifer)

    def _set_cover(self, slug: str, planted: bool, season: str | None, spec: dict[str, Any] | None) -> None:
        """Tint the biome's ground like its plants, so nothing changes where they stop being drawn."""
        import unreal

        mat_mod = _load_sibling("ue5_landscape_material.py", "aibiome_landscape_material_studio")
        mi = self._biome_materials(slug)[0]
        if mi is None or mi.get_path_name().split(".", 1)[0] != mat_mod.biome_instance_path(slug):
            return  # the shared material of older levels keeps its look
        mi = mat_mod.ensure_biome_instance(unreal, None, slug)
        looks = _load_sibling("ue5_plant_looks.py", "aibiome_looks_studio")
        climate = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio").biome_climate(spec)
        color, amount = looks.COVER.get(season, looks.COVER[None])
        mel = unreal.MaterialEditingLibrary
        mel.set_material_instance_vector_parameter_value(mi, "CoverColor", unreal.LinearColor(*color, 1.0))
        mel.set_material_instance_vector_parameter_value(mi, "DustColor", unreal.LinearColor(*DUST_COLORS.get(climate, DUST_COLORS["desert"]), 1.0))
        mel.set_material_instance_scalar_parameter_value(mi, "CoverAmount", amount if planted else 0.0)
        water = self._water_z(slug)
        mel.set_material_instance_scalar_parameter_value(mi, "SnowFloor", -1.0e6 if water is None else water + 5.0)
        mel.update_material_instance(mi)
        unreal.EditorAssetLibrary.save_loaded_asset(mi, False)

    @staticmethod
    def _surface_layers(spec: dict[str, Any] | None, tiling: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], bool]:
        """Ground textures from this project that suit the recipe, per landscape layer."""
        import unreal

        fab_wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_fab_wirer_ctrl")
        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        registry = unreal.AssetRegistryHelpers.get_asset_registry()
        flt = unreal.ARFilter(class_names=["Texture2D"], package_paths=["/Game"], recursive_paths=True)
        folders: dict[str, list[str]] = {}
        for data in registry.get_assets(flt):
            package = str(data.package_name)
            if "/surfaces/" in package.lower() and not package.startswith("/Game/AIBiome"):
                folders.setdefault(package.rsplit("/", 1)[0], []).append(package)
        surfaces = {f: fab_wirer.classify_surface_textures(paths) for f, paths in folders.items()}
        preferred = dict(WOODLAND_SURFACES)
        shore_pref = next(
            (f for f, tex in sorted(surfaces.items())
             if tex.get("base_color") and tex.get("normal") and (
                 "shoreline_beach_rocks" in f.lower() or "rounded_cobble" in f.lower()
             )),
            None,
        )
        if shore_pref:
            preferred["Shoreline"] = shore_pref
        chosen, suits = assets.pick_surfaces(surfaces, spec, preferred)
        return {layer: {"textures": surfaces[folder], "tiling": float(tiling[f"{layer.lower()}_tiling"])}
                for layer, folder in chosen.items()}, suits

    def _dress_ground(self, slug: str, spec: dict[str, Any]) -> bool:
        """Give a newly generated biome the project's best matching ground. True when one really suits it."""
        import unreal

        fab_wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_fab_wirer_ctrl")
        layers, suits = self._surface_layers(spec, default_studio_state(slug))
        mi = unreal.load_asset(f"{CONTENT_ROOT}/{slug}/MI_{slug}_Landscape")
        if layers:
            fab_wirer.wire_surfaces(unreal, fab_wirer.build_fab_wire_plan(slug, layers=layers), mi)
        # A texture that belongs here keeps its own colour; a stand-in is pulled toward the recipe's.
        matches = suits and _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio").biome_climate(spec) != "temperate"
        mel = unreal.MaterialEditingLibrary
        mel.set_material_instance_scalar_parameter_value(
            mi, "TextureTintStrength", MATCHED_BIOME_TINT if matches else NEW_BIOME_TINT)
        mel.update_material_instance(mi)
        unreal.EditorAssetLibrary.save_loaded_asset(mi, False)
        return suits

    def rescatter(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Rebuild the scatter at a new density with exactly the meshes it already uses."""
        import unreal

        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")
        mat_mod = _load_sibling("ue5_landscape_material.py", "aibiome_mat_studio")
        merged = {**default_studio_state(self.slug or "sunken_forest_relic"), **(state or {})}
        _, slug = wirer.find_landscape(unreal, self.slug or merged["slug"])
        self.slug = slug
        slots = scatter.read_scatter_slots(unreal, slug)
        if not slots:
            raise RuntimeError("This biome has no scatter yet. Use Auto-Discover & Scatter first.")
        res = wirer.wire_scatter(unreal, scatter, mat_mod, {}, [], slug, float(merged["density_scale"]),
                                 slots_override=slots)
        self._rebind_scatter(slug)
        valley = self.rebuild_valley_detail(slug, slots_override=slots, density_scale=float(merged["density_scale"]))
        distant = self._plant_hills(slug)
        try:
            self._apply_water_flow(slug)
        except Exception:
            pass
        try:
            self.make_walkable(slug)
        except Exception:
            pass
        return {"slug": slug, "slot_counts": {k: len(v["entries"]) for k, v in slots.items()}, "result": res,
                "distant_trees": distant, "valley_detail": valley}

    @staticmethod
    def _hills_file(slug: str) -> Path:
        import unreal

        saved = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()))
        return saved / "AIBiome" / "surroundings" / f"{slug}.bin"

    def _keep_hills(self, pack_dir: str, slug: str) -> None:
        """Keep the tree spots for later scatters; the next biome of the same name overwrites the pack."""
        source, target = Path(pack_dir) / "surroundings.bin", self._hills_file(slug)
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)

    def _plant_hills(self, slug: str) -> int:
        """Match the hills to the tile's current ground and plant them with the biome's own trees."""
        import unreal

        path = self._hills_file(slug)
        hills_mi = f"{CONTENT_ROOT}/{slug}/MI_{slug}_Surroundings"
        if not path.is_file() or not unreal.EditorAssetLibrary.does_asset_exist(hills_mi):
            return 0
        hills = _load_sibling("ue5_surroundings.py", "aibiome_surroundings_studio")
        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        mat_mod = _load_sibling("ue5_landscape_material.py", "aibiome_landscape_material_studio")
        for actor in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
            if actor.get_actor_label() == f"AI_Biome_{slug}{hills.LABEL_END}" and isinstance(actor, unreal.StaticMeshActor):
                hills.let_light_through(actor.static_mesh_component)
        water_z = self._water_z(slug)
        hills.match_ground(unreal, mat_mod, unreal.load_asset(hills_mi), self._biome_materials(slug)[0], water_z_cm=water_z)
        spec = (self.read_recipe(slug) or {}).get("spec")
        if spec:
            assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
            own = assets.biome_climate(spec) != "temperate" and self._surface_layers(spec, default_studio_state(slug))[1]
            hills.set_far_colors(unreal, unreal.load_asset(hills_mi), spec, hills.read_pack(path), bright=own,
                                 woods=_load_sibling("ue5_plant_looks.py", "aibiome_looks_studio").WOODS.get(assets.season_of(spec)))
        slots = scatter.read_scatter_slots(unreal, slug)
        trees = slots.get("TreeMeshes") or {}
        paths = [] if trees.get("proxy") else [mesh for mesh, _weight in trees.get("entries", [])]
        tree_looks = dict(trees.get("looks") or {})
        if paths and spec:
            assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
            looks_mod = _load_sibling("ue5_plant_looks.py", "aibiome_looks_studio")
            extra_looks = looks_mod.build_looks(unreal, slug, paths, assets.season_of(spec), mat_mod) or {}
            tree_looks = {**extra_looks, **tree_looks}
        pack = hills.read_pack(path)
        planted = hills.plant_trees(unreal, slug, pack["trees"], paths, tree_looks, water_z_cm=water_z)
        self._plant_far_rocks(slug, hills, pack, slots, bool(planted))
        self._plant_near(slug, hills, pack, slots, scatter.SLOT_RULES)
        return planted

    def _plant_near(self, slug: str, hills: Any, pack: dict[str, Any], slots: dict[str, Any], rules: dict[str, Any]) -> int:
        """Let the small plants and stones run on past the edge of the tile."""
        import unreal

        placement = _load_sibling("ue5_rock_placement.py", "aibiome_placement_studio")
        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        heights = hills.near_heights(placement, pack)
        if heights is None or not slots:
            return 0
        # Background mid/far HISM carpet complements the full-density partitioned ValleyDetail PCG volume.
        has_valley = any(a.get_actor_label() == scatter.valley_volume_label(slug)
                         for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors())
        spots = hills.near_spots(placement, heights, hills.tile_half_cm(pack), slots, rules, self._water_z(slug),
                                 sum(map(ord, slug)), density_scale=0.20 if has_valley else 1.0)
        looks = {mesh: made for info in slots.values() for mesh, made in (info.get("looks") or {}).items()}
        return hills.plant_near(unreal, slug, spots, rules, looks)

    @staticmethod
    def _water_z(slug: str) -> float | None:
        import unreal

        for actor in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
            if isinstance(actor, unreal.StaticMeshActor) and actor.get_actor_label() == f"AI_Biome_{slug}_Water":
                return float(actor.get_actor_location().z)
        return None

    def _apply_water_flow(self, slug: str) -> bool:
        """Align M_AIBiome_LakeWater flow UVs downstream on valley/canyon biomes, calm on ponds."""
        import math
        import unreal

        _mi, wmi = self._biome_materials(slug)
        if wmi is None:
            return False
        water_z = self._water_z(slug)
        if water_z is None:
            return False
        spec = (self.read_recipe(slug) or {}).get("spec") or {}
        landform = str((spec.get("terrain") or {}).get("landform_type") or "")
        fx, fy, speed = 0.0, 1.0, 22.0
        if landform and landform not in ("VALLEY_RIVER", "CANYON_PLATEAU") and "river" not in slug and "canyon" not in slug:
            speed = 0.0
        else:
            try:
                _tile, height, _land, half, reach, _pack = self._terrain_sampler(slug)
                line = self._flights().valley_line(height, min(20000.0, max(half * 1.5, reach * 0.6)), water_z)
                if len(line) >= 2:
                    dx, dy = line[-1][0] - line[0][0], line[-1][1] - line[0][1]
                    length = math.hypot(dx, dy)
                    if length > 1.0:
                        fx, fy = dx / length, dy / length
            except Exception:
                pass
        mel = unreal.MaterialEditingLibrary
        mel.set_material_instance_scalar_parameter_value(wmi, "FlowDirX", float(fx))
        mel.set_material_instance_scalar_parameter_value(wmi, "FlowDirY", float(fy))
        mel.set_material_instance_scalar_parameter_value(wmi, "FlowSpeed", float(speed))
        mel.set_material_instance_scalar_parameter_value(wmi, "FoamStrength", 0.38 if speed > 1.0 else 0.28)
        mel.set_material_instance_scalar_parameter_value(wmi, "FoamDepthCm", 34.0 if speed > 1.0 else 24.0)
        mel.set_material_instance_scalar_parameter_value(wmi, "FoamRadiusCm", 85.0)
        mel.update_material_instance(wmi)
        unreal.EditorAssetLibrary.save_loaded_asset(wmi, False)
        return True

    def _plant_far_rocks(self, slug: str, hills: Any, pack: dict[str, Any], slots: dict[str, Any], wooded: bool) -> int:
        """Carry the biome's boulders and cliffs on past the edge of the tile."""
        import unreal

        placement = _load_sibling("ue5_rock_placement.py", "aibiome_placement_studio")
        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        heights = hills.near_heights(placement, pack)
        rocks = {s: slots[s]["entries"] for s in ("BoulderMeshes", "CliffMeshes") if s in slots and not slots[s].get("proxy")}
        if heights is None or not rocks:
            return 0
        meshes = {m: unreal.load_asset(m) for entries in rocks.values() for m, _weight in entries}
        shapes = {m: placement.read_shape(unreal, a) for m, a in meshes.items() if isinstance(a, unreal.StaticMesh)}
        spots = hills.rock_spots(placement, heights, hills.tile_half_cm(pack), shapes, rocks,
                                 self._water_z(slug), sum(map(ord, slug)), wooded)
        rock_mat = _load_sibling("ue5_rock_material.py", "aibiome_rock_material_studio")
        mat_mod = _load_sibling("ue5_landscape_material.py", "aibiome_landscape_material_studio")
        materials = rock_mat.ground_rocks(
            unreal, mat_mod, slug, heights, {m: s["tall"] for m, s in shapes.items()}, self._biome_materials(slug)[0],
            self._hills_file(slug).parents[1] / "work", dust=0.08 if wooded else 0.3, match=0.2 if wooded else 0.6,
            suffix="_Far", water_z_cm=self._water_z(slug))
        return hills.plant_rocks(unreal, slug, spots, materials)

    def _rebind_scatter(self, slug: str) -> None:
        """Force the PCG component(s) to re-read their graphs so edited spawner entries take effect."""
        import unreal

        eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        sub = unreal.get_editor_subsystem(unreal.PCGEditorSubsystem)
        targets = (f"{slug}_PCG_Scatter", f"{slug}_PCG_GroundDetail")
        for a in eas.get_all_level_actors():
            lbl = a.get_actor_label()
            if any(t in lbl for t in targets):
                comp = a.get_editor_property("pcg_component")
                comp.cleanup(True)
                g = comp.get_graph()
                comp.set_graph(None)
                comp.set_graph(g)
                if lbl.endswith("_PCG_GroundDetail"):
                    comp.refresh_pcg_runtime_component()
                elif hasattr(sub, "execute_graph_instance"):
                    sub.execute_graph_instance(comp)

    @staticmethod
    def _scatter_status(slug: str) -> tuple[Any, bool, int]:
        """The biome's PCG component, whether it has generated, and how many instances it placed."""
        import unreal

        for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
            if isinstance(a, unreal.PCGVolume) and f"{slug}_PCG_Scatter" in a.get_actor_label():
                comp = a.get_editor_property("pcg_component")
                placed = [(c.static_mesh.get_path_name(), c.get_instance_count())
                          for c in a.get_components_by_class(unreal.InstancedStaticMeshComponent)
                          if c.static_mesh and c.get_instance_count()]
                slots = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio").read_scatter_slots(unreal, slug)
                current = not has_leftovers([mesh for mesh, _ in placed], slots)
                return comp, bool(comp.get_editor_property("generated")) and current, sum(n for _, n in placed)
        return None, False, 0

    def watch_scatter(self, slug: str, on_done: Callable[[int | None], None]) -> None:
        """Report confirmed instances, zero for generated partitioned graphs with unknown counts,
        or None when placement could not be confirmed.

        Unreal drops a generate request made in the same frame a new volume is set up, so the first
        scatter of a biome would silently stay empty. Ask again when nothing has appeared after a while.
        After a terrain swap PCG first runs on flat ground and redoes itself once the heights land, so
        the count is only reported when it has held still.
        """
        import unreal

        self._watch_id += 1
        watch_id, started, retries = self._watch_id, time.monotonic(), list(SCATTER_RETRY_SECONDS)
        handle: list[Any] = []
        steady: list[Any] = [None, started]

        def _tick(_delta: float) -> None:
            now = time.monotonic()
            elapsed = now - started
            result: int | None = None
            if watch_id == self._watch_id:
                try:
                    comp, generated, count = self._scatter_status(slug)
                    # Partitioned ISMs live on shared cell actors. Counting all cells would
                    # attribute unrelated graphs to this biome. Report generation only.
                    partitioned = False
                    if generated and not count and hasattr(comp, "get_editor_property"):
                        try:
                            partitioned = bool(comp.get_editor_property("is_component_partitioned"))
                        except Exception:
                            pass
                    if comp is not None and (not generated or (not count and not partitioned)):
                        steady[:] = [None, now]
                        if not generated and retries and elapsed >= retries[0]:
                            retries.pop(0)
                            unreal.get_editor_subsystem(unreal.PCGEditorSubsystem).execute_graph_instance(comp)
                        if elapsed < SCATTER_GIVE_UP_SECONDS:
                            return
                    if generated and (count > 0 or partitioned):
                        if steady[0] != count:
                            steady[:] = [count, now]
                        if now - steady[1] < SCATTER_SETTLE_SECONDS and elapsed < SCATTER_GIVE_UP_SECONDS:
                            return
                        result = count
                except Exception as exc:
                    unreal.log_warning(f"[AI Biome] Scatter watch failed: {exc}")
            unreal.unregister_slate_post_tick_callback(handle[0])
            if watch_id == self._watch_id:
                on_done(result)

        handle.append(unreal.register_slate_post_tick_callback(_tick))

    # -- levels and recipes --

    @staticmethod
    def level_biomes() -> list[str]:
        """Slugs of the biomes in the open level."""
        import unreal

        found = set()
        for actor in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
            if isinstance(actor, unreal.Landscape):
                found |= {str(t).split(":", 1)[1] for t in actor.tags if str(t).startswith("AIBiome:")}
        return sorted(found)

    @staticmethod
    def has_unsaved_level() -> bool:
        import unreal

        return bool(unreal.EditorLoadingAndSavingUtils.get_dirty_map_packages())

    def read_recipe(self, slug: str) -> dict[str, Any] | None:
        """What this biome was generated from, or None when the tab did not generate it."""
        import unreal

        path = f"{CONTENT_ROOT}/{slug}/MI_{slug}_Landscape"
        if not unreal.EditorAssetLibrary.does_asset_exist(path):
            return None
        raw = str(unreal.EditorAssetLibrary.get_metadata_tag(unreal.load_asset(path), RECIPE_TAG))
        return json.loads(raw) if raw else None

    def _write_recipe(self, slug: str, recipe: dict[str, Any]) -> None:
        import unreal

        asset = unreal.load_asset(f"{CONTENT_ROOT}/{slug}/MI_{slug}_Landscape")
        unreal.EditorAssetLibrary.set_metadata_tag(asset, RECIPE_TAG, json.dumps(recipe, separators=(",", ":")))
        unreal.EditorAssetLibrary.save_loaded_asset(asset, False)

    def write_spec_file(self, slug: str, spec: dict[str, Any]) -> str:
        import unreal

        saved = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()))
        target = saved / "AIBiome" / "work" / f"{slug}_spec.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(spec), encoding="utf-8")
        return str(target)

    def import_new(self, pack_dir: str, *, new_level: bool, resolution: int, tier: str,
                   world_size: str = "Single Tile") -> dict[str, Any]:
        """Import a fresh biome into a new level, or into the open one in place of the biomes there."""
        import unreal

        importer = _load_sibling("ue5_import.py", "aibiome_studio_import")
        wp_mod = _load_sibling("ue5_world_partition.py", "aibiome_world_partition_studio")
        eal = unreal.EditorAssetLibrary
        layout = importer.load_layout(Path(pack_dir))
        slug = unique_slug(importer.slugify(layout["biome_name"]), lambda s: eal.does_directory_exist(
            f"{CONTENT_ROOT}/{s}") or eal.does_asset_exist(f"{LEVEL_FOLDER}/{s}"))
        replaced: list[str] = []
        wp_plan = wp_mod.plan_world_partition(world_size)
        if new_level:
            if self.has_unsaved_level():
                raise RuntimeError("The open level has unsaved changes. Save it, then generate again.")
            if wp_plan["world_partition"]:
                wp_mod.create_world_partition_level(unreal, slug, wp_plan, dest_folder=LEVEL_FOLDER)
            else:
                self._create_level(slug)
        else:
            replaced = self.level_biomes()
        report = importer.run(pack_dir, slug=slug, clear_slugs=replaced)
        self.slug = slug
        self._keep_hills(pack_dir, slug)
        own_ground = self._dress_ground(slug, layout["biome_spec"])
        self._write_recipe(slug, {"spec": layout["biome_spec"], "resolution": resolution, "tier": tier,
                                  "world_size": wp_plan["label"], "history": []})
        self.sky_from_recipe(slug)
        self._ensure_fx(slug, layout["biome_spec"])
        if new_level:
            unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level()
        return {"slug": slug, "name": layout["biome_name"], "replaced": replaced, "new_level": new_level,
                "world_size": wp_plan["label"], "own_ground": own_ground, "report": report}

    @staticmethod
    def _create_level(slug: str) -> None:
        """A blank level with a movable sun, live sky and clouds. The biome's lighting settings adopt these."""
        import unreal

        if not unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).new_level(f"{LEVEL_FOLDER}/{slug}", False):
            raise RuntimeError(f"Unreal could not create {LEVEL_FOLDER}/{slug}.")
        eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        for cls in (unreal.DirectionalLight, unreal.SkyAtmosphere, unreal.SkyLight, unreal.ExponentialHeightFog,
                    unreal.VolumetricCloud):
            actor = eas.spawn_actor_from_class(cls, unreal.Vector(0.0, 0.0, 500.0))
            actor.set_folder_path("Lighting")
            if cls in (unreal.DirectionalLight, unreal.SkyLight):
                actor.root_component.set_mobility(unreal.ComponentMobility.MOVABLE)
            if cls is unreal.SkyLight:
                actor.get_editor_property("light_component").set_editor_property("real_time_capture", True)

    def import_revision(self, pack_dir: str, slug: str, recipe: dict[str, Any]) -> dict[str, Any]:
        """Swap in changed terrain for a biome, keeping its materials, scatter meshes and density.

        The sun, fog and exposure are only reset when the change itself altered the atmosphere.
        """
        import unreal

        importer = _load_sibling("ue5_import.py", "aibiome_studio_import")
        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        new_spec = importer.load_layout(Path(pack_dir))["biome_spec"]
        old = self.read_recipe(slug) or recipe
        relight = any(new_spec.get(k) != old["spec"].get(k) for k in ("atmosphere", "sky"))
        density = scatter.read_density(unreal, slug)
        report = importer.run(pack_dir, slug=slug, lighting=relight, pilot=False)
        self.slug = slug
        self._keep_hills(pack_dir, slug)
        self._write_recipe(slug, {**recipe, "spec": new_spec})
        if relight and self.sky_state()["active"]:
            self.sky_from_recipe(slug)
        if density:
            self.rescatter({"slug": slug, "density_scale": density})
        return {"slug": slug, "relit": relight, "rescattered": bool(density), "report": report}

    def search_fab(self, query: str, mode: str, on_done: Callable[[list[dict[str, Any]], str], None],
                   *, count: int = 12) -> None:
        ts, tool, payload = build_fab_search_request(query, mode=mode, count=count)
        self.runner.run(ts, tool, payload, lambda val, err: on_done([] if err else parse_fab_search_response(val), err))

    def install_fab(self, listing: dict[str, Any], on_done: Callable[[dict[str, Any], str], None], file_id: str = "") -> None:
        ts, tool, payload = build_fab_install_request(listing, file_id=file_id)
        def _parsed(val: str, err: str) -> None:
            if err:
                on_done({}, err)
                return
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict) and isinstance(parsed.get("returnValue"), str):
                    parsed = json.loads(parsed["returnValue"])
                on_done(parsed if isinstance(parsed, dict) else {"raw": val}, "")
            except Exception as exc:
                on_done({}, str(exc))
        self.runner.run(ts, tool, payload, _parsed)

    # -- sky --

    @staticmethod
    def _sky() -> Any:
        return _load_sibling("ue5_sky.py", "aibiome_sky_studio")

    def sky_state(self) -> dict[str, Any]:
        """Whether Ultra Dynamic Sky is in the project and in the level, and what it shows."""
        import unreal

        mod = self._sky()
        sky = mod.read(unreal)
        return {"installed": sky is not None or mod.is_installed(unreal), "active": sky is not None, "sky": sky}

    def _ensure_fx(self, slug: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
        import unreal

        assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
        fx = _load_sibling("ue5_fx.py", "aibiome_fx_studio")
        spec_obj = spec if spec is not None else ((self.read_recipe(slug) or {}).get("spec") or {})
        water_z = self._water_z(slug)
        prof = fx.fx_profile(assets.biome_climate(spec_obj), assets.season_of(spec_obj), has_water=water_z is not None)
        return fx.ensure_ambient_fx(unreal, slug, prof, water_z_cm=water_z)

    def apply_water_patch(self, slug: str, patch: dict[str, float]) -> None:
        """A critique must never reset unrelated material or lighting controls."""
        import unreal

        _, water = self._biome_materials(slug)
        params = {"water_roughness": "Roughness", "water_opacity": "Opacity",
                  "water_ripple_strength": "RippleStrength"}
        keys = params.keys() & patch.keys()
        if not water or not keys:
            return
        mel = unreal.MaterialEditingLibrary
        with unreal.ScopedEditorTransaction("AI Biome Water Critique"):
            water.modify()
            for key in keys:
                mel.set_material_instance_scalar_parameter_value(water, params[key], patch[key])
            mel.update_material_instance(water)

    def critique_and_refine(self, slug: str, api_key: str, on_done: Callable[[dict[str, Any], str], None],
                            *, is_current: Callable[[], bool]) -> None:
        import unreal

        crit = _load_sibling("ue5_critique.py", "aibiome_critique_studio")
        crit.capture_and_critique(unreal, self, slug, api_key, on_done, is_current=is_current)

    def set_sky(self, sky: dict[str, float]) -> dict[str, float]:
        import unreal

        slug = self.slug or next(iter(self.level_biomes()), None)
        result = self._sky().apply(unreal, sky, slug=slug)
        if result["missing"]:
            unreal.log_warning(f"[AI Biome] This Ultra Dynamic Sky version has no {', '.join(result['missing'])}.")
        self.weather_on_ground(result["sky"])
        return result["sky"]

    def weather_on_ground(self, sky: dict[str, float] | None) -> int:
        """Wet, whiten or dust the ground, rocks and hills of the open level's biomes. Returns the materials changed."""
        import unreal

        mel, eal, changed = unreal.MaterialEditingLibrary, unreal.EditorAssetLibrary, 0
        wanted = self._sky().ground_weather(sky)
        for slug in self.level_biomes():
            looks = f"{CONTENT_ROOT}/{slug}/Looks"
            plants = list(eal.list_assets(looks, recursive=False)) if eal.does_directory_exist(looks) else []
            for path in [*eal.list_assets(f"{CONTENT_ROOT}/{slug}", recursive=False), *plants]:
                if "/MI_" not in path:
                    continue
                mi = eal.load_asset(path)
                base = mi.get_base_material() if isinstance(mi, unreal.MaterialInstanceConstant) else None
                if base is None:
                    continue
                by_hand = path in plants and str(eal.get_metadata_tag(base, "AIBiomePlantWeatherByHand")) == "1"
                if base.get_name() not in WEATHERED_MATERIALS and not by_hand:
                    continue  # other plants read the weather from Ultra Dynamic Sky themselves
                if all(abs(mel.get_material_instance_scalar_parameter_value(mi, k) - v) < 1e-3 for k, v in wanted.items()):
                    continue
                for key, value in wanted.items():
                    mel.set_material_instance_scalar_parameter_value(mi, key, value)
                mel.update_material_instance(mi)
                changed += 1
        return changed

    def use_level_lights(self) -> bool:
        import unreal

        with unreal.ScopedEditorTransaction("AI Biome Sky"):
            removed = self._sky().remove(unreal)
        self.weather_on_ground(None)
        return removed

    @staticmethod
    def save_level() -> bool:
        import unreal

        return bool(unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level())

    def recipe_sky(self, slug: str) -> dict[str, float]:
        return self._sky().rules.sky_for_biome((self.read_recipe(slug) or {}).get("spec"))

    def sky_from_recipe(self, slug: str) -> bool:
        """Give a generated biome its own sky, in projects that have Ultra Dynamic Sky."""
        if not self.sky_state()["installed"]:
            return False
        self.set_sky(self.recipe_sky(slug))
        return True

    def ask_sky(self, text: str, current: dict[str, float], api_key: str,
                on_done: Callable[[dict[str, float] | None, str], None]) -> None:
        """Let the AI turn words into a sky, in a background Python."""
        py_exe, numpy_path = editor_numpy_python()
        py_exe = py_exe or find_numpy_python() or ""
        if not py_exe:
            on_done(None, "No Python was found to ask the AI with.")
            return
        root = str(Path(__file__).resolve().parents[2])
        cmd = [py_exe, "-c", SKY_BOOTSTRAP, root.replace("\\", "/"), json.dumps({"text": text, "current": current})]
        self._run_background(cmd, root, native_pack_environment(api_key, python_path=numpy_path), r"^SKY (.+)$",
                             lambda found, error: on_done(None if error else json.loads(found), error))

    def add_sky_plugin(self, on_progress: Callable[[str], None], on_done: Callable[[str], None]) -> None:
        """Bring Ultra Dynamic Sky in from the user's Fab library. Never buys anything."""
        import unreal

        mod = self._sky()

        def _found(items: list[dict[str, Any]], error: str) -> None:
            item = next((i for i in items if i["title"] == mod.LISTING_TITLE), None)
            if error or item is None:
                on_done(error or "Ultra Dynamic Sky is not in your Fab library.")
                return
            self.install_fab(item, _started)

        def _started(_response: dict[str, Any], error: str) -> None:
            if error:
                on_done(error)
                return
            on_progress("Downloading Ultra Dynamic Sky from your Fab library. You can keep working.")
            until, state = time.monotonic() + 1800.0, {"next": 0.0, "handle": None}

            def _tick(_delta: float) -> None:
                now = time.monotonic()
                if now < state["next"]:
                    return
                state["next"] = now + 2.0
                ready = mod.is_installed(unreal)
                if ready or now > until:
                    unreal.unregister_slate_post_tick_callback(state["handle"])
                    on_done("" if ready else "The download did not finish. Check the editor's Fab notification.")

            state["handle"] = unreal.register_slate_post_tick_callback(_tick)

        self.search_fab(mod.LISTING_TITLE, "my_library", _found)

    # -- flyover & walking --

    @staticmethod
    def _flights() -> Any:
        return _load_sibling("ue5_flyover.py", "aibiome_flyover_studio")

    @staticmethod
    def _walk() -> Any:
        return _load_sibling("ue5_walk.py", "aibiome_walk_studio")

    @staticmethod
    def _quality() -> Any:
        return _load_sibling("ue5_quality.py", "aibiome_quality_studio")

    def set_quality_mode(self, mode: str, slug: str | None = None) -> dict[str, Any]:
        """Switch editor rendering and runtime PCG detail radius between Live Walk and Cinematic."""
        import unreal

        mod = self._quality()
        self.quality_mode = mod.normalize_mode(mode)
        return mod.apply_quality_mode(unreal, self.quality_mode, slug or self.slug)

    def _terrain_sampler(self, slug: str) -> tuple[Any, Callable[[float, float], float | None], Any, float, float, dict[str, Any]]:
        import unreal

        placement = _load_sibling("ue5_rock_placement.py", "aibiome_placement_studio")
        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        hills = _load_sibling("ue5_surroundings.py", "aibiome_surroundings_studio")
        wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")
        landscape, _slug = wirer.find_landscape(unreal, slug)
        tile = placement.read_heights(unreal, landscape)
        half = tile.sx * (tile.nx - 1) / 2.0
        pack = hills.read_pack(self._hills_file(slug)) if self._hills_file(slug).is_file() else {}
        land = hills.near_heights(placement, pack) if pack else None
        reach = pack["near"]["half"] if land else half

        def height(x: float, y: float) -> float | None:
            # The tile itself first: it may have been sculpted since the land around it was made.
            z = tile(x, y)
            return z if z is not None or land is None else land(x, y)

        return tile, height, land, half, reach, pack

    def rebuild_valley_detail(self, slug: str, *, slots_override: dict[str, Any] | None = None,
                              density_scale: float = 1.0) -> dict[str, Any]:
        """Populate partitioned full-hero-density groundcover across the surrounding terrain around the tile."""
        import unreal

        scatter = _load_sibling("ue5_pcg_scatter.py", "aibiome_scatter_studio")
        wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")
        hills = _load_sibling("ue5_surroundings.py", "aibiome_surroundings_studio")
        landscape, _slug = wirer.find_landscape(unreal, slug)
        center, half_ext = wirer._landscape_world_bounds(unreal, landscape)
        if scatter.is_partitioned_extent(half_ext.x, half_ext.y):
            return {"skipped": True, "reason": "partitioned_1km_plus", "instances": 0}
        slots = slots_override or scatter.read_scatter_slots(unreal, slug)
        if not slots:
            return {"instances": 0}
        tile_bounds = ((center.x, center.y, center.z), (half_ext.x, half_ext.y, half_ext.z))
        pack = hills.read_pack(self._hills_file(slug)) if self._hills_file(slug).is_file() else {}
        near_z = (pack.get("near") or {}).get("z") or ()
        if near_z:
            z_range = (float(min(near_z)) - 500.0, float(max(near_z)) + 500.0)
        else:
            z_range = (float(center.z - half_ext.z - 500.0), float(center.z + half_ext.z + 4000.0))
        reach = min(22000.0, float((pack.get("near") or {}).get("half") or 22000.0))
        plan = scatter.scatter_plan(slug, slots, water_z_cm=self._water_z(slug), path_mask="",
                                    projection=None, z_range_cm=z_range, density_scale=float(density_scale) * 0.60)
        return scatter.ensure_valley_detail(unreal, slug, plan, tile_bounds=tile_bounds,
                                            reach_cm=reach, z_range_cm=z_range)

    def rebuild_surroundings(self, slug: str) -> dict[str, Any]:
        """Re-plant distant trees and extended full-valley near detail for ``slug``."""
        import unreal

        walk = self._walk()
        valley = self.rebuild_valley_detail(slug)
        distant = self._plant_hills(slug)
        collision = walk.enable_level_collision(unreal, slug)
        try:
            self._apply_water_flow(slug)
        except Exception:
            pass
        try:
            self._ensure_fx(slug)
        except Exception:
            pass
        return {"slug": slug, "distant_trees": distant, "valley_detail": valley, "collision": collision}

    def make_walkable(self, slug: str, *, start_play: bool = False) -> dict[str, Any]:
        """Enable full-map collision, place a dry PlayerStart, set GameMode, and optionally enter PIE."""
        import unreal

        _tile, height, _land, half, _reach, _pack = self._terrain_sampler(slug)
        result = self._walk().setup_walkable_biome(
            unreal,
            slug,
            height,
            tile_half_cm=half,
            water_z_cm=self._water_z(slug),
        )
        result["started"] = False
        if start_play:
            self.set_quality_mode(self.quality_mode, slug)
            unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).editor_request_begin_play()
            result["started"] = True
        return result

    def apply_season(self, slug: str, season: str) -> dict[str, Any]:
        """Apply a seasonal profile (MPC_AIBiome_SeasonSnow + GlobalFoliageActor) to the active biome."""
        import unreal

        season_mod = _load_sibling("ue5_season_engine.py", "aibiome_season_studio")
        recipe = self.read_recipe(slug)
        spec = dict((recipe or {}).get("spec") or {})
        norm_season = str(season or "summer").strip().lower()
        spec["season"] = norm_season
        if recipe is not None:
            self._write_recipe(slug, {**recipe, "spec": spec})

        landscape_mi = None
        for candidate in (
            f"/Game/AIBiome/{slug}/MI_{slug}_Landscape",
            f"/Game/AIBiome/Materials/MI_{slug}_Landscape",
            f"/Game/AIBiome/MI_{slug}_Landscape",
        ):
            if unreal.EditorAssetLibrary.does_asset_exist(candidate):
                landscape_mi = unreal.EditorAssetLibrary.load_asset(candidate)
                break

        result = season_mod.apply_season(
            unreal,
            spec,
            season_override=norm_season,
            landscape_mi=landscape_mi,
        )

        # Keep the outer Surroundings static mesh locked to the Landscape snow/wetness/dust values
        surr_path = f"/Game/AIBiome/{slug}/MI_{slug}_Surroundings"
        if landscape_mi and unreal.EditorAssetLibrary.does_asset_exist(surr_path):
            mel = unreal.MaterialEditingLibrary
            surr_mi = unreal.EditorAssetLibrary.load_asset(surr_path)
            if surr_mi:
                for param in ("Snow", "Wetness", "Dust", "SnowFloor"):
                    val = mel.get_material_instance_scalar_parameter_value(landscape_mi, param)
                    mel.set_material_instance_scalar_parameter_value(surr_mi, param, val)
                mel.update_material_instance(surr_mi)

        return result

    def apply_pbl_lighting(
        self,
        slug: str,
        preset: str,
        *,
        camera_look_yaw_deg: float | None = None,
    ) -> dict[str, Any]:
        """Apply one of the 5 canonical PBL lighting presets (with optional cross-light yaw)."""
        import unreal

        light_mod = _load_sibling("ue5_lighting.py", "aibiome_lighting_studio")
        spec = (self.read_recipe(slug) or {}).get("spec") or {}
        plan = light_mod.lighting_plan(
            spec,
            biome_name=str(spec.get("biome_name") or slug),
            preset=preset,
            camera_look_yaw_deg=camera_look_yaw_deg,
        )
        applied = light_mod.apply_scene_lighting(
            unreal,
            plan,
            tag=f"AIBiome:{slug}",
            folder=f"AI_Biome/{slug}",
            label_prefix=f"AI_Biome_{slug}",
        )
        return {"plan": plan, "applied": applied}

    def get_pending_build_state(self) -> dict[str, Any] | None:
        """Load saved pending_build_state.json if a Fab manual-download pause is active."""
        import unreal

        catalog_mod = _load_sibling("ue5_asset_catalog.py", "aibiome_asset_catalog_studio")
        fab_pipe = _load_sibling("ue5_fab_pipeline.py", "aibiome_fab_pipeline_studio")
        return fab_pipe.load_pending_build_state(catalog_mod.project_saved_dir(unreal))

    def save_pending_fab_pause(
        self,
        slug: str,
        manual_listings: list[dict[str, Any]],
        missing_slots: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist a paused Fab build state with clickable links so Re-index & Resume can finish it."""
        import unreal

        catalog_mod = _load_sibling("ue5_asset_catalog.py", "aibiome_asset_catalog_studio")
        fab_pipe = _load_sibling("ue5_fab_pipeline.py", "aibiome_fab_pipeline_studio")
        spec = (self.read_recipe(slug) or {}).get("spec") or {}
        by_slot: dict[str, list[dict[str, Any]]] = {}
        for item in manual_listings or []:
            slot_key = str(item.get("slot") or "assets")
            by_slot.setdefault(slot_key, []).append(item)
        pending_slots: list[dict[str, Any]] = []
        for slot_key in list(missing_slots or []) or list(by_slot.keys()):
            pending_slots.append({
                "slot": slot_key,
                "label": fab_pipe.SLOT_LABELS.get(slot_key, slot_key),
                "candidates": by_slot.get(slot_key, []),
            })
        state = fab_pipe.build_pending_state(
            slug=slug,
            biome_spec=spec,
            pending_slots=pending_slots,
        )
        fab_pipe.save_pending_build_state(catalog_mod.project_saved_dir(unreal), state)
        return state

    def reindex_and_resume(self, slug: str | None = None) -> dict[str, Any]:
        """Re-index asset_catalog.json, evaluate any paused Fab build, and auto-scatter when ready."""
        import unreal

        fab_pipe = _load_sibling("ue5_fab_pipeline.py", "aibiome_fab_pipeline_studio")
        res = fab_pipe.reindex_and_evaluate_pending(unreal)
        active_slug = slug or (res.get("pending_state") or {}).get("slug") or self.slug
        if res.get("status") in ("ready_to_resume", "no_pending_build") and active_slug:
            try:
                scatter_res = self.auto_discover_and_scatter({"slug": active_slug})
                res["scatter"] = scatter_res
                res["resumed_slug"] = active_slug
            except Exception as exc:
                res["scatter_error"] = str(exc)
        return res

    def make_flyover(
        self,
        slug: str,
        style: str,
        seconds: float,
        hours_passing: float = 0.0,
        *,
        lens_preset: str = "grounded_wide_establishing",
        lighting_preset: str | None = None,
    ) -> dict[str, Any]:
        """Plan a camera flight over this biome, run 3-layer clearance check, and save as Level Sequence."""
        import unreal

        fly = self._flights()
        canonical_lens, focal_mm, fstop = fly.resolve_lens_preset(lens_preset)
        _tile, height, _land, half, reach, pack = self._terrain_sampler(slug)
        sky = self.sky_state()["sky"]
        water_z = self._water_z(slug)
        keys = fly.flyover(
            height,
            style,
            seconds,
            reach=reach,
            tile=half,
            wooded=bool(pack.get("trees")),
            water_z=water_z,
            heading=(sky["sun_yaw"] + 55.0) if sky else 45.0,
            focal_mm=focal_mm,
        )
        clearance = fly.validate_flight_clearance(
            keys,
            height,
            water_z=water_z,
            reach=reach,
            low_hero=(canonical_lens == "low_hero_reveal"),
            focal_mm=focal_mm,
        )
        if lighting_preset and not self.sky_state()["active"]:
            look_yaw = keys[0][2][2] if keys else 45.0
            try:
                self.apply_pbl_lighting(slug, lighting_preset, camera_look_yaw_deg=look_yaw)
            except Exception:
                pass
        hours = (sky["hour"], sky["hour"] + hours_passing) if sky and hours_passing > 0.0 else None
        mod = self._sky()
        seq = fly.build_sequence(
            unreal,
            slug,
            keys,
            hours=hours,
            sky_actor=mod.actor_of(unreal, mod.SKY_CLASS) if hours else None,
            lens_preset=canonical_lens,
            focal_mm=focal_mm,
            aperture_fstop=fstop,
        )
        return {
            "sequence": seq.get_path_name(),
            "seconds": seconds,
            "keys": len(keys),
            "timelapse": bool(hours),
            "lens_preset": canonical_lens,
            "focal_mm": focal_mm,
            "clearance": clearance,
        }

    def has_flyover(self, slug: str) -> bool:
        import unreal

        return bool(unreal.EditorAssetLibrary.does_asset_exist(self._flights().sequence_path(slug)))

    def play_flyover(self, slug: str) -> bool:
        import unreal

        mod = self._sky()
        return self._flights().play(unreal, slug, mod.actor_of(unreal, mod.SKY_CLASS))

    def render_flyover(self, slug: str, on_done: Callable[[bool, str], None]) -> str:
        """Render the flight to a video. Returns the folder it is written to."""
        import unreal

        if not unreal.EditorAssetLibrary.does_asset_exist(self._flights().sequence_path(slug)):
            raise RuntimeError("Press Make Flyover first.")
        if self.has_unsaved_level():
            raise RuntimeError("Save the level first (File > Save All), so the render shows what you see.")
        folder = self._hills_file(slug).parents[1] / "renders"
        folder.mkdir(parents=True, exist_ok=True)
        self._flights().render(unreal, slug, folder, lambda ok: on_done(ok, str(folder)))
        return str(folder)

    def profile_frame(self, on_done: Callable[[dict[str, Any], str], None]) -> None:
        def _parsed(val: str, err: str) -> None:
            if err:
                on_done({}, err)
                return
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict) and isinstance(parsed.get("returnValue"), dict):
                    parsed = parsed["returnValue"]
                on_done(parsed if isinstance(parsed, dict) else {"raw": val}, "")
            except Exception as exc:
                on_done({}, str(exc))
        self.runner.run("PerfToolset.StatsToolset", "GetFrameTimings", {}, _parsed)

    def generate_pack_async(
        self,
        *,
        prompt: str = "",
        preset: str = "",
        out_root: str = "",
        resolution: int = 1009,
        tier: str = "BALANCED",
        world_size: str = "Single Tile",
        api_key: str = "",
        spec_path: str = "",
        change: str = "",
        seed: int | None = None,
        on_done: Callable[[str, str], None] | None = None,
    ) -> None:
        """Build a UE5 Landscape Pack in a background Python: the editor's own with NumPy, else Blender's."""
        import unreal

        py_exe, numpy_path = editor_numpy_python()
        py_exe = py_exe or find_numpy_python() or ""
        if not py_exe:
            if on_done:
                on_done("", "No Python executable with NumPy found.")
            return
        repo_root = str(Path(__file__).resolve().parents[2])
        saved = unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())
        target_root = out_root or str(Path(saved) / "AIBiome" / "packs")
        wp_plan = _load_sibling("ue5_world_partition.py", "aibiome_world_partition_studio").plan_world_partition(world_size)
        size_m = float(wp_plan["extent_cm"]) / 100.0 if wp_plan.get("world_partition") else None
        cmd = build_native_pack_command(py_exe, repo_root, target_root, prompt=prompt, preset=preset,
                                        resolution=resolution, tier=tier, spec_path=spec_path, change=change,
                                        seed=seed, size_m=size_m)
        env = native_pack_environment(api_key, python_path=numpy_path)

        def _built(found: str, error: str) -> None:
            if on_done:
                on_done("" if error else found or target_root, error)

        self._run_background(cmd, repo_root, env, r"->\s*(.+)$", _built)

    def _run_background(self, cmd: list[str], cwd: str, env: dict[str, str], pattern: str,
                        on_done: Callable[[str, str], None]) -> None:
        """Run a Python without blocking the editor, then hand (text matching ``pattern``, error) back on its thread."""
        import unreal

        def _worker() -> None:
            try:
                proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", check=False,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or f"Exit code {proc.returncode}").strip()
                    result_dir, result_err = "", err
                else:
                    match = re.search(pattern, proc.stdout.strip(), re.MULTILINE)
                    result_dir = match.group(1).strip() if match else ""
                    result_err = ""
            except Exception as exc:
                result_dir, result_err = "", str(exc)
            with self._bg_lock:
                self._bg_done.append((on_done, result_dir, result_err))

        if self._bg_tick_handle is None:
            self._bg_tick_handle = unreal.register_slate_post_tick_callback(self._poll_bg_queue)
        self._bg_running += 1
        try:
            threading.Thread(target=_worker, daemon=True).start()
        except Exception as exc:
            with self._bg_lock:
                self._bg_done.append((on_done, "", str(exc)))

    def _poll_bg_queue(self, _delta: float) -> None:
        import unreal

        with self._bg_lock:
            items = list(self._bg_done)
            self._bg_done.clear()
        if not items:
            return
        self._bg_running -= len(items)
        if not self._bg_running:
            unreal.unregister_slate_post_tick_callback(self._bg_tick_handle)
            self._bg_tick_handle = None
        for cb, out_dir, err in items:
            try:
                cb(out_dir, err)
            except Exception as exc:
                unreal.log_error(f"[AI Biome] Background callback failed: {exc}")

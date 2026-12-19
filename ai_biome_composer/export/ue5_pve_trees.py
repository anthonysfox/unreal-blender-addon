"""UE 5.9 Procedural Vegetation Editor (PVE) & Megaplants Parametric Tree Factory.

Supports two complementary workflows without mutating original library/engine assets:
  1. Parametric Master Template Factory: drives ``PVG_Conifer_Master``, ``PVG_Broadleaf_Master``,
     and ``PVG_Shrub_Master`` via exposed ``user_parameters`` (shape/growth, winter bare-branch
     toggle, multi-seed loops, ``BarkMaterial``, and generic ``UObject``/``FSoftObjectPath``
     ``FoliagePalette``), exports Static or Skeletal Meshes asynchronously on Slate ticks
     (never blocking the Game Thread), inspects ``PVEExportedNode.status`` for ``Failed`` /
     ``Skipped`` fallback, and auto-registers ``created_assets`` into ``asset_catalog.json``.
  2. Legacy/Direct Discovery Baker: discovers existing ``pve_*`` assets under ``/Game/`` and
     bakes them into ``/Game/AIBiome/BakedTrees/`` with Nanite Foliage + Voxels.

All Unreal calls strictly use verified UE 5.9 symbols from ``docs/research/ue_pve_api_check.json``.
Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from ..core.biome_rules import (
    DEFAULT_BIOME_ID,
    biome_element_manifest,
    match_biome_id,
    normalize_season,
    resolve_season_modifiers,
)
from . import ue5_asset_catalog as catalog_mod

BAKED_TREES_FOLDER = "/Game/AIBiome/BakedTrees"
PVE_WORK_FOLDER = "/Game/AIBiome/PVE_Work"
PVE_MASTERS_FOLDER = "/Game/AIBiome/PVE/Masters"
PVE_SAMPLE_ROOT = "/ProceduralVegetationEditor/SampleAssets"
EXPORT_TIMEOUT_SECONDS = 180.0

MASTER_GRAPHS: dict[str, str] = {
    "conifer": f"{PVE_MASTERS_FOLDER}/PVG_Conifer_Master",
    "broadleaf": f"{PVE_MASTERS_FOLDER}/PVG_Broadleaf_Master",
    "shrub": f"{PVE_MASTERS_FOLDER}/PVG_Shrub_Master",
}

DEFAULT_SEEDS: tuple[int, ...] = (1337, 2049, 3191)

# Botanical species baseline shape parameters (BarkMaterial & FoliagePalette may be overridden per project).
SPECIES_DEFAULTS: dict[str, dict[str, Any]] = {
    "conifer": {
        "HeightScale": 1.10,
        "CrownTrim": 0.08,
        "BranchAngle": 58.0,
        "FoliageDensity": 1.0,
    },
    "broadleaf": {
        "HeightScale": 1.0,
        "CrownTrim": 0.12,
        "BranchAngle": 42.0,
        "FoliageDensity": 1.0,
    },
    "shrub": {
        "HeightScale": 0.85,
        "CrownTrim": 0.18,
        "BranchAngle": 50.0,
        "FoliageDensity": 1.05,
    },
}

_NON_TREE_TOKENS = (
    "plant_",
    "fern",
    "reed",
    "grass",
    "shrub",
    "bush",
    "sapling",
    "preset",
    "_data",
    "_skeleton",
    "branch_",
    "twig_",
)
_CONIFER_TOKENS = ("spruce", "pine", "fir", "conifer", "cedar", "larch", "cypress", "hemlock", "redwood", "abies", "picea")
_FAILED_NODE_STATUSES = {"failed", "skipped", "error", "canceled", "cancelled"}


def is_pve_tree_asset(asset_path: str) -> bool:
    """True when ``asset_path`` points to a full-canopy PVE tree asset (not plants/presets/twigs)."""
    pkg = str(asset_path or "").split(".", 1)[0].strip().rstrip("/")
    if not pkg or "/" not in pkg:
        return False
    low = pkg.lower()
    if "/instances/" in low or "/presets/" in low:
        return False
    stem = low.rsplit("/", 1)[-1]
    if not stem or not stem.startswith("pve_"):
        return False
    if any(tok in stem for tok in _NON_TREE_TOKENS):
        return False
    return True


def is_conifer_pve(asset_path: str) -> bool:
    """True when a PVE tree or species name denotes a conifer."""
    low = str(asset_path or "").lower()
    return any(tok in low for tok in _CONIFER_TOKENS)


def infer_botanical_family(species_name: str) -> str:
    low = str(species_name or "").lower()
    if any(tok in low for tok in ("shrub", "bush", "heather", "sage", "manzanita", "gorse", "salal", "bramble", "hazel", "rosemary")):
        return "shrub"
    if is_conifer_pve(low):
        return "conifer"
    return "broadleaf"


def baked_tree_mesh_name(pve_asset_path: str) -> str:
    """Return canonical ``SM_*`` asset name inside ``/Game/AIBiome/BakedTrees/`` for a PVE graph."""
    pkg = str(pve_asset_path or "").split(".", 1)[0].strip().rstrip("/")
    stem = pkg.rsplit("/", 1)[-1]
    stem = re.sub(r"^pve_(?:sample_)?", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", stem).strip("_") or "Tree"
    if not stem.upper().startswith("SM_"):
        stem = f"SM_{stem}"
    return stem


def baked_tree_package_path(pve_asset_path: str, dest_folder: str = BAKED_TREES_FOLDER) -> str:
    """Return target Unreal package path for a baked PVE Nanite voxel StaticMesh."""
    return f"{str(dest_folder or BAKED_TREES_FOLDER).rstrip('/')}/{baked_tree_mesh_name(pve_asset_path)}"


def pve_export_config(
    mesh_name: str,
    dest_folder: str = BAKED_TREES_FOLDER,
    *,
    export_mesh_type: str = "STATIC_MESH",
) -> dict[str, Any]:
    """Return canonical UE 5.9 PVExportParams settings enabling Nanite Foliage + Voxels."""
    norm_type = "SKELETAL_MESH" if "SKELETAL" in str(export_mesh_type or "").upper() else "STATIC_MESH"
    return {
        "content_browser_folder": str(dest_folder or BAKED_TREES_FOLDER).rstrip("/"),
        "mesh_name": str(mesh_name or "SM_Tree"),
        "export_mesh_type": norm_type,
        "replace_policy": "REPLACE",
        "create_nanite_foliage": norm_type == "STATIC_MESH",
        "nanite_shape_preservation": "VOXELIZE",
        "collision_generation": "TRUNK_ONLY",
    }


def build_parametric_tree_plan(
    biome_spec: dict[str, Any] | None,
    *,
    species_overrides: dict[str, dict[str, Any]] | None = None,
    master_graphs: dict[str, str] | None = None,
    seeds: tuple[int, ...] | list[int] = DEFAULT_SEEDS,
    export_mesh_type: str = "STATIC_MESH",
    dest_folder: str = BAKED_TREES_FOLDER,
    max_species: int = 3,
    include_shrubs: bool = True,
) -> list[dict[str, Any]]:
    """Map biome + season rules onto master PVE template graph jobs (pure Python).

    Each job specifies ``master_graph``, ``family``, ``species``, ``seed``, ``mesh_name``,
    ``dest_folder``, ``export_mesh_type``, and ``user_parameters`` (including ``BarkMaterial``
    and generic ``UObject`` / ``FSoftObjectPath`` ``FoliagePalette`` overrides when provided).
    """
    spec = dict(biome_spec or {})
    biome_id = str(spec.get("biome_id") or "").strip().lower() or match_biome_id(spec) or DEFAULT_BIOME_ID
    season = normalize_season(spec.get("season"))
    story = spec.get("surface_story") or {}
    base_wind = float(story.get("wind_strength", 0.25))
    wind_dir = float(story.get("wind_direction_deg", 45.0)) % 360.0

    season_mods = resolve_season_modifiers(biome_id, season, base_wind_strength=base_wind)
    pve_mod = season_mods["pve_modifiers"]
    manifest = biome_element_manifest(biome_id)
    graphs = dict(MASTER_GRAPHS)
    if master_graphs:
        graphs.update(master_graphs)

    overrides = dict(species_overrides or {})
    allowed_trees = [str(s) for s in (manifest.get("allowed_trees") or []) if s][: max(0, int(max_species))]
    allowed_shrubs = [str(s) for s in (manifest.get("allowed_shrubs_and_flora") or []) if s][: (1 if include_shrubs else 0)]

    targets: list[tuple[str, str]] = [(infer_botanical_family(sp), sp) for sp in allowed_trees]
    for sh in allowed_shrubs:
        if infer_botanical_family(sh) == "shrub":
            targets.append(("shrub", sh))

    folder = str(dest_folder or BAKED_TREES_FOLDER).rstrip("/")
    norm_type = "SKELETAL_MESH" if "SKELETAL" in str(export_mesh_type or "").upper() else "STATIC_MESH"
    prefix = "SK_" if norm_type == "SKELETAL_MESH" else "SM_"
    seed_list = [int(s) for s in (seeds or DEFAULT_SEEDS)]

    jobs: list[dict[str, Any]] = []
    for family, species in targets:
        graph_path = graphs.get(family)
        if not graph_path:
            continue
        base_shape = dict(SPECIES_DEFAULTS.get(family, SPECIES_DEFAULTS["broadleaf"]))
        sp_override = dict(overrides.get(species) or overrides.get(family) or {})

        bare_winter = bool(pve_mod["bare_winter_broadleaf"]) and (family == "broadleaf")
        foliage_density = 0.0 if bare_winter else round(
            float(sp_override.get("FoliageDensity", base_shape["FoliageDensity"])) * float(pve_mod["foliage_density_mult"]),
            4,
        )
        wind_lean = round(min(1.0, max(0.0, base_wind * float(pve_mod["wind_lean_mult"]) * 0.65)), 4)

        clean_species = re.sub(r"[^A-Za-z0-9_]+", "_", species).strip("_") or family
        for idx, seed_val in enumerate(seed_list):
            mesh_name = f"{prefix}PVE_{clean_species}_{season}_s{idx + 1}"
            params: dict[str, Any] = {
                "HeightScale": round(float(sp_override.get("HeightScale", base_shape["HeightScale"])), 4),
                "CrownTrim": round(float(sp_override.get("CrownTrim", base_shape["CrownTrim"])), 4),
                "BranchAngle": round(float(sp_override.get("BranchAngle", base_shape["BranchAngle"])), 2),
                "WindLeanStrength": wind_lean,
                "WindDirectionDeg": round(wind_dir, 2),
                "FoliageDensity": foliage_density,
                "bDisableFoliage": bare_winter,
                "Seed": int(seed_val),
            }
            if sp_override.get("BarkMaterial"):
                params["BarkMaterial"] = str(sp_override["BarkMaterial"]).strip()
            if sp_override.get("FoliagePalette"):
                # Generic UObject / FSoftObjectPath (supports MaterialInterface, DataAsset, or Foliage Palette asset)
                params["FoliagePalette"] = str(sp_override["FoliagePalette"]).strip()
            jobs.append({
                "master_graph": graph_path,
                "family": family,
                "species": species,
                "biome_id": biome_id,
                "season": season,
                "seed": int(seed_val),
                "mesh_name": mesh_name,
                "dest_folder": folder,
                "dest_path": f"{folder}/{mesh_name}",
                "export_mesh_type": norm_type,
                "user_parameters": params,
            })
    return jobs


def inspect_export_result(export_result: Any) -> dict[str, Any]:
    """Parse a UE 5.9 ``PVEExportResult`` into created assets, warnings, and Failed/Skipped flags."""
    created: list[str] = []
    warnings: list[str] = [str(w) for w in (getattr(export_result, "warnings", ()) or ())]
    failed_nodes: list[dict[str, str]] = []
    succeeded = bool(getattr(export_result, "succeeded", False))

    for node in list(getattr(export_result, "nodes", ()) or ()):
        node_name = str(getattr(node, "node_name", "") or "ExportNode")
        status_raw = str(getattr(node, "status", "") or "").strip()
        status_low = status_raw.lower().rsplit(".", 1)[-1]
        msg = str(getattr(node, "message", "") or "")
        for w in list(getattr(node, "warnings", ()) or ()):
            warnings.append(f"{node_name}: {w}")
        if status_low in _FAILED_NODE_STATUSES:
            failed_nodes.append({"node_name": node_name, "status": status_raw, "message": msg})
            continue
        for asset_ref in list(getattr(node, "created_assets", ()) or ()):
            pkg = str(asset_ref).split(".", 1)[0].strip()
            if pkg and pkg not in created:
                created.append(pkg)

    needs_fallback = (not succeeded) or bool(failed_nodes) or (not created)
    return {
        "succeeded": succeeded and not failed_nodes and bool(created),
        "created_assets": created,
        "warnings": warnings,
        "failed_nodes": failed_nodes,
        "needs_static_fallback": needs_fallback,
    }


def _source_priority(pkg_path: str) -> tuple[int, str]:
    low = pkg_path.lower()
    if low.startswith("/game/megaplant_library/"):
        rank = 0
    elif low.startswith("/game/fab/"):
        rank = 1
    elif low.startswith("/game/"):
        rank = 2
    else:
        rank = 3
    return (rank, low)


def plan_pve_tree_bakes(
    pve_asset_paths: list[str],
    existing_baked_paths: set[str] | list[str],
    *,
    wants_conifer: bool | None = None,
    dest_folder: str = BAKED_TREES_FOLDER,
    max_bakes: int = 8,
) -> list[dict[str, Any]]:
    """Build an ordered queue of PVE tree bakes skipping already-baked meshes/variants."""
    existing = {str(p).split(".", 1)[0].strip().rstrip("/").lower() for p in existing_baked_paths if p}
    existing_stems = {p.rsplit("/", 1)[-1] for p in existing}

    candidates = []
    seen_sources: set[str] = set()
    for raw in pve_asset_paths:
        pkg = str(raw or "").split(".", 1)[0].strip().rstrip("/")
        if not pkg or pkg.lower() in seen_sources or not is_pve_tree_asset(pkg):
            continue
        seen_sources.add(pkg.lower())
        candidates.append(pkg)

    if wants_conifer is not None and candidates:
        matching = [p for p in candidates if is_conifer_pve(p) == bool(wants_conifer)]
        if matching:
            candidates = matching

    candidates.sort(key=_source_priority)
    folder = str(dest_folder or BAKED_TREES_FOLDER).rstrip("/")
    plan: list[dict[str, Any]] = []
    planned_dests: set[str] = set()

    for pkg in candidates:
        mesh_name = baked_tree_mesh_name(pkg)
        dest_path = f"{folder}/{mesh_name}"
        stem_low = mesh_name.lower()
        if dest_path.lower() in existing or dest_path.lower() in planned_dests:
            continue
        if any(ex == stem_low or ex.startswith(stem_low + "_") for ex in existing_stems):
            continue
        planned_dests.add(dest_path.lower())
        plan.append({
            "source": pkg,
            "mesh_name": mesh_name,
            "dest_folder": folder,
            "dest_path": dest_path,
            "is_engine_sample": pkg.startswith("/ProceduralVegetationEditor/"),
        })
        if max_bakes > 0 and len(plan) >= int(max_bakes):
            break
    return plan


def describe_export_support(support: Any) -> dict[str, Any]:
    """Summarize UE 5.9 PVE export support flags with actionable guidance if voxels are off."""
    nanite = bool(getattr(support, "nanite_supported", False))
    foliage = bool(getattr(support, "nanite_foliage_supported", False))
    voxels = bool(getattr(support, "nanite_voxels_supported", False))
    warning = ""
    if nanite and (not foliage or not voxels):
        missing = "Nanite Foliage & Nanite Voxels" if (not foliage and not voxels) else (
            "Nanite Foliage" if not foliage else "Nanite Voxels"
        )
        warning = (
            f"{missing} unavailable. Enable Nanite Foliage (Experimental) in "
            "Project Settings > Rendering and restart Unreal for foliage assemblies and voxels."
        )
    return {
        "nanite_supported": nanite,
        "nanite_foliage_supported": foliage,
        "nanite_voxels_supported": voxels,
        "warning": warning,
    }


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def is_pve_available(unreal: Any) -> bool:
    """True when the ProceduralVegetationEditor plugin and its subsystem are loaded."""
    cls = getattr(unreal, "ProceduralVegetationEditorSubsystem", None)
    if cls is None:
        return False
    try:
        return unreal.get_editor_subsystem(cls) is not None
    except Exception:
        return False


def list_existing_baked_trees(unreal: Any, dest_folder: str = BAKED_TREES_FOLDER) -> set[str]:
    """Return package paths already present in ``dest_folder``."""
    eal = unreal.EditorAssetLibrary
    folder = str(dest_folder or BAKED_TREES_FOLDER).rstrip("/")
    if not eal.does_directory_exist(folder):
        return set()
    return {str(a).split(".", 1)[0] for a in eal.list_assets(folder, recursive=False)}


def discover_pve_tree_assets(unreal: Any, *, include_engine_samples: bool = False) -> list[str]:
    """Discover PVE tree assets in the project (and optionally PVE StarterContent samples)."""
    if not is_pve_available(unreal):
        return []
    subsystem = unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)
    paths: list[str] = []
    seen: set[str] = set()
    roots = ["/Game"] + ([PVE_SAMPLE_ROOT] if include_engine_samples else [])
    for root in roots:
        try:
            listed = list(subsystem.list_assets(root))
        except Exception:
            listed = []
        for raw in listed:
            pkg = str(raw).split(".", 1)[0]
            if pkg.lower() not in seen and is_pve_tree_asset(pkg):
                seen.add(pkg.lower())
                paths.append(pkg)
    return paths


def apply_pve_user_parameters(unreal: Any, graph: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Mutate exposed ``user_parameters`` on a ``ProceduralVegetationGraph``.

    Tier 1: Uses optional compiled C++ ``PVEParameterBridge`` (mutates ``FInstancedPropertyBag``
            cleanly for float/int/bool/generic UObject ``FSoftObjectPath``).
    Tier 2: Falls back to Python ``get_mutable_pcg_graph()`` and node-settings inspection.
    """
    applied: list[str] = []
    skipped: list[str] = []
    bridge = getattr(unreal, "PVEParameterBridge", None)
    pcg_graph = None
    try:
        pcg_graph = graph.get_mutable_pcg_graph() if hasattr(graph, "get_mutable_pcg_graph") else graph
    except Exception:
        pcg_graph = graph

    for key, val in (params or {}).items():
        done = False
        if bridge is not None:
            try:
                if isinstance(val, bool):
                    done = bool(bridge.set_graph_bool_param(pcg_graph, unreal.Name(key), val))
                elif isinstance(val, int):
                    done = bool(bridge.set_graph_int_param(pcg_graph, unreal.Name(key), val))
                elif isinstance(val, float):
                    done = bool(bridge.set_graph_scalar_param(pcg_graph, unreal.Name(key), val))
                elif isinstance(val, str) and val:
                    done = bool(bridge.set_graph_soft_object_param(pcg_graph, unreal.Name(key), val))
            except Exception:
                done = False

        if not done and pcg_graph is not None:
            # Python fallback: inspect graph nodes whose settings expose a matching property name.
            snake_key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower()
            try:
                for node in list(getattr(pcg_graph, "nodes", ()) or ()):
                    settings = node.get_settings() if hasattr(node, "get_settings") else None
                    if settings is None:
                        continue
                    for prop_candidate in (snake_key, key):
                        try:
                            if isinstance(val, str) and val.startswith("/"):
                                obj = unreal.EditorAssetLibrary.load_asset(val)
                                if obj is not None:
                                    settings.set_editor_property(prop_candidate, obj)
                                    done = True
                                    break
                            else:
                                settings.set_editor_property(prop_candidate, val)
                                done = True
                                break
                        except Exception:
                            continue
                    if done:
                        break
            except Exception:
                pass

        if done:
            applied.append(key)
        else:
            skipped.append(key)

    return {"applied": applied, "skipped": skipped, "used_cpp_bridge": bridge is not None}


def ensure_static_mesh_voxel_nanite(unreal: Any, mesh_path: str) -> bool:
    """Ensure baked ``/Game/AIBiome/BakedTrees/`` meshes enable Nanite + Voxelize."""
    pkg = str(mesh_path or "").split(".", 1)[0]
    if not pkg.startswith(f"{BAKED_TREES_FOLDER}/"):
        return False
    eal = unreal.EditorAssetLibrary
    if not eal.does_asset_exist(pkg):
        return False
    mesh = eal.load_asset(pkg)
    if not isinstance(mesh, unreal.StaticMesh):
        return False
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    ns = stats.get_nanite_settings(mesh)
    changed = False
    if not ns.get_editor_property("enabled"):
        ns.set_editor_property("enabled", True)
        changed = True
    vox_enum = getattr(getattr(unreal, "NaniteShapePreservation", None), "VOXELIZE", None)
    if vox_enum is not None:
        try:
            if ns.get_editor_property("shape_preservation") != vox_enum:
                ns.set_editor_property("shape_preservation", vox_enum)
                changed = True
        except Exception:
            pass
    if changed:
        stats.set_nanite_settings(mesh, ns, apply_changes=True)
        eal.save_loaded_asset(mesh, False)
    return changed


def _apply_pv_export_settings(unreal: Any, settings: Any, cfg: dict[str, Any]) -> Any:
    copied = settings.copy()
    folder = unreal.DirectoryPath()
    folder.set_editor_property("path", cfg["content_browser_folder"])
    copied.set_editor_property("content_browser_folder", folder)
    copied.set_editor_property("mesh_name", cfg["mesh_name"])
    mesh_type_enum = (
        unreal.PVExportMeshType.SKELETAL_MESH
        if cfg.get("export_mesh_type") == "SKELETAL_MESH"
        else unreal.PVExportMeshType.STATIC_MESH
    )
    copied.set_editor_property("export_mesh_type", mesh_type_enum)
    copied.set_editor_property("replace_policy", unreal.PVAssetReplacePolicy.REPLACE)
    copied.set_editor_property("create_nanite_foliage", bool(cfg["create_nanite_foliage"]))
    vox_enum = getattr(getattr(unreal, "NaniteShapePreservation", None), "VOXELIZE", None)
    if vox_enum is not None:
        copied.set_editor_property("nanite_shape_preservation", vox_enum)
    coll_enum = getattr(getattr(unreal, "PVCollisionGeneration", None), "TRUNK_ONLY", None)
    if coll_enum is not None:
        try:
            copied.set_editor_property("collision_generation", coll_enum)
        except Exception:
            pass
    return copied


def bake_parametric_trees_async(
    unreal: Any,
    biome_spec: dict[str, Any] | None,
    on_done: Callable[[dict[str, Any]], None],
    *,
    species_overrides: dict[str, dict[str, Any]] | None = None,
    master_graphs: dict[str, str] | None = None,
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
    export_mesh_type: str = "STATIC_MESH",
    dest_folder: str = BAKED_TREES_FOLDER,
    on_progress: Callable[[str], None] | None = None,
    register_catalog: bool = True,
) -> None:
    """Non-blocking Slate-tick parametric PVE factory driving master graphs & registering to asset_catalog.json."""
    if not is_pve_available(unreal):
        on_done({"baked": [], "fallback_slots": ["trees", "shrubs"], "warnings": ["PVE plugin unavailable; using static-mesh fallback."], "used_static_fallback": True})
        return

    subsystem = unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)
    support_info = describe_export_support(subsystem.get_export_support())
    warnings: list[str] = [support_info["warning"]] if support_info["warning"] else []

    jobs = build_parametric_tree_plan(
        biome_spec,
        species_overrides=species_overrides,
        master_graphs=master_graphs,
        seeds=seeds,
        export_mesh_type=export_mesh_type,
        dest_folder=dest_folder,
    )
    if not jobs:
        on_done({"baked": [], "fallback_slots": [], "warnings": warnings, "used_static_fallback": False})
        return

    eal = unreal.EditorAssetLibrary
    eal.make_directory(str(dest_folder or BAKED_TREES_FOLDER).rstrip("/"))
    eal.make_directory(PVE_WORK_FOLDER)

    state: dict[str, Any] = {"queue": list(jobs), "job": None, "graph": None, "async_res": None, "started": 0.0}
    baked: list[str] = []
    fallback_slots: set[str] = set()
    handle: list[Any] = []

    saved_dir = catalog_mod.project_saved_dir(unreal) if register_catalog else None
    catalog = catalog_mod.load_catalog(saved_dir) if saved_dir is not None else None

    def _finish(err: str = "") -> None:
        if handle:
            try:
                unreal.unregister_slate_post_tick_callback(handle[0])
            except Exception:
                pass
            handle.clear()
        if err:
            warnings.append(err)
        if register_catalog and saved_dir is not None and catalog is not None and baked:
            catalog_mod.save_catalog(saved_dir, catalog)
        state["graph"] = None
        state["async_res"] = None
        on_done({
            "baked": baked,
            "fallback_slots": sorted(fallback_slots),
            "warnings": warnings,
            "used_static_fallback": bool(fallback_slots) or (not baked),
        })

    def _tick(_delta: float) -> None:
        try:
            if state["async_res"] is not None:
                async_res = state["async_res"]
                job = state["job"]
                if not getattr(async_res, "is_complete", False):
                    if time.monotonic() - state["started"] > EXPORT_TIMEOUT_SECONDS:
                        if state["graph"] is not None:
                            try:
                                subsystem.cancel_export(state["graph"])
                                subsystem.cancel_execution(state["graph"])
                            except Exception:
                                pass
                        warnings.append(f"Timed out exporting {job['mesh_name']}; falling back to static meshes.")
                        fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                        state.update(job=None, graph=None, async_res=None)
                    return

                if getattr(async_res, "error", ""):
                    warnings.append(f"{job['mesh_name']}: {async_res.error}")
                    fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                elif getattr(async_res, "value", None) is not None:
                    parsed = inspect_export_result(async_res.value)
                    warnings.extend(parsed["warnings"])
                    if parsed["needs_static_fallback"]:
                        fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                    if parsed["created_assets"]:
                        baked.extend(parsed["created_assets"])
                        if catalog is not None:
                            catalog_mod.register_pve_assets(
                                catalog,
                                parsed["created_assets"],
                                family=job["family"],
                                species=job["species"],
                                biome_id=job["biome_id"],
                                season=job["season"],
                                seed=job["seed"],
                                mesh_type=job["export_mesh_type"],
                                source_graph=job["master_graph"],
                            )
                state.update(job=None, graph=None, async_res=None)

            while state["async_res"] is None:
                if not state["queue"]:
                    _finish("")
                    return
                job = state["queue"].pop(0)
                if not eal.does_asset_exist(job["master_graph"]):
                    warnings.append(f"Master PVE graph missing: {job['master_graph']} (using static-mesh fallback).")
                    fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                    continue
                if on_progress:
                    on_progress(f"Exporting parametric PVE {job['species']} ({job['season']}, seed {job['seed']})...")
                master_asset = eal.load_asset(job["master_graph"])
                if master_asset is None:
                    warnings.append(f"Could not load master PVE graph {job['master_graph']}.")
                    fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                    continue

                # Duplicate into scratch PVE_Work so master template graphs are never mutated in place.
                work_path = f"{PVE_WORK_FOLDER}/Work_{job['mesh_name']}"
                if eal.does_asset_exist(work_path):
                    eal.delete_asset(work_path)
                work_asset = eal.duplicate_asset(job["master_graph"], work_path)
                graph = subsystem.get_graph(work_asset) if work_asset is not None else subsystem.get_graph(master_asset)
                if graph is None:
                    warnings.append(f"Could not acquire ProceduralVegetationGraph for {job['mesh_name']}.")
                    fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                    continue

                apply_pve_user_parameters(unreal, graph, job["user_parameters"])
                entries = list(subsystem.get_export_settings(graph) or ())
                if not entries:
                    warnings.append(f"PVE graph {job['master_graph']} has no Export node.")
                    fallback_slots.add("shrubs" if job["family"] == "shrub" else "trees")
                    continue
                entry = entries[0]
                cfg = pve_export_config(job["mesh_name"], job["dest_folder"], export_mesh_type=job["export_mesh_type"])
                settings = _apply_pv_export_settings(unreal, entry.settings, cfg)
                subsystem.execute_graph(graph)
                async_res = subsystem.export_with_settings(
                    graph, entry.node_name, settings, overwrite_existing=True, save=True
                )
                state.update(job=job, graph=graph, async_res=async_res, started=time.monotonic())
        except Exception as exc:
            _finish(str(exc) or type(exc).__name__)

    handle.append(unreal.register_slate_post_tick_callback(_tick))


def bake_pve_trees_async(
    unreal: Any,
    on_done: Callable[[list[str], list[str], str], None],
    *,
    wants_conifer: bool | None = None,
    on_progress: Callable[[str], None] | None = None,
    dest_folder: str = BAKED_TREES_FOLDER,
    max_bakes: int = 8,
    register_catalog: bool = True,
) -> None:
    """Asynchronously bake discovered PVE/Megaplants trees to Nanite Voxel StaticMeshes on Slate ticks."""
    if not is_pve_available(unreal):
        on_done([], [], "")
        return

    subsystem = unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)
    support_info = describe_export_support(subsystem.get_export_support())
    warnings: list[str] = [support_info["warning"]] if support_info["warning"] else []

    existing = list_existing_baked_trees(unreal, dest_folder)
    project_pve = discover_pve_tree_assets(unreal, include_engine_samples=False)

    has_matching_existing = (
        any(is_conifer_pve(p) == bool(wants_conifer) for p in existing)
        if wants_conifer is not None
        else bool(existing)
    )
    has_matching_project = (
        any(is_conifer_pve(p) == bool(wants_conifer) for p in project_pve)
        if wants_conifer is not None
        else bool(project_pve)
    )
    include_samples = (not has_matching_existing) and (not has_matching_project)
    candidates = discover_pve_tree_assets(unreal, include_engine_samples=include_samples)
    queue = plan_pve_tree_bakes(
        candidates, existing, wants_conifer=wants_conifer, dest_folder=dest_folder, max_bakes=max_bakes
    )
    if not queue:
        for mesh_pkg in sorted(existing):
            try:
                ensure_static_mesh_voxel_nanite(unreal, mesh_pkg)
            except Exception:
                pass
        on_done([], warnings, "")
        return

    unreal.EditorAssetLibrary.make_directory(str(dest_folder or BAKED_TREES_FOLDER).rstrip("/"))
    state: dict[str, Any] = {"queue": list(queue), "item": None, "graph": None, "result": None, "started": 0.0}
    baked: list[str] = []
    handle: list[Any] = []
    saved_dir = catalog_mod.project_saved_dir(unreal) if register_catalog else None
    catalog = catalog_mod.load_catalog(saved_dir) if saved_dir is not None else None

    def _finish(err: str = "") -> None:
        if handle:
            try:
                unreal.unregister_slate_post_tick_callback(handle[0])
            except Exception:
                pass
            handle.clear()
        if register_catalog and saved_dir is not None and catalog is not None and baked:
            catalog_mod.save_catalog(saved_dir, catalog)
        state["graph"] = None
        state["result"] = None
        on_done(baked, warnings, err)

    def _tick(_delta: float) -> None:
        try:
            if state["result"] is not None:
                res = state["result"]
                if not res.is_complete:
                    if time.monotonic() - state["started"] > EXPORT_TIMEOUT_SECONDS:
                        item = state["item"]
                        if state["graph"] is not None:
                            try:
                                subsystem.cancel_export(state["graph"])
                                subsystem.cancel_execution(state["graph"])
                            except Exception:
                                pass
                        warnings.append(f"Timed out baking PVE tree {item['mesh_name']}")
                        state.update(item=None, graph=None, result=None)
                    return
                if res.error:
                    warnings.append(f"{state['item']['mesh_name']}: {res.error}")
                elif res.value is not None:
                    parsed = inspect_export_result(res.value)
                    warnings.extend(parsed["warnings"])
                    for pkg in parsed["created_assets"]:
                        loaded = unreal.EditorAssetLibrary.load_asset(pkg)
                        if isinstance(loaded, (unreal.StaticMesh, unreal.SkeletalMesh)):
                            baked.append(pkg)
                            if catalog is not None:
                                catalog_mod.register_pve_assets(
                                    catalog,
                                    [pkg],
                                    family="conifer" if is_conifer_pve(pkg) else "broadleaf",
                                    species=state["item"]["mesh_name"],
                                    biome_id="",
                                    season="",
                                    source_graph=state["item"]["source"],
                                )
                state.update(item=None, graph=None, result=None)

            while state["result"] is None:
                if not state["queue"]:
                    _finish("")
                    return
                item = state["queue"].pop(0)
                if on_progress:
                    on_progress(f"Baking PVE Nanite voxel tree {item['mesh_name']}...")
                asset = unreal.EditorAssetLibrary.load_asset(item["source"])
                if asset is None:
                    warnings.append(f"Could not load PVE asset {item['source']}")
                    continue
                if item["is_engine_sample"]:
                    unreal.EditorAssetLibrary.make_directory(PVE_WORK_FOLDER)
                    graph = subsystem.create_graph(f"Work_{item['mesh_name']}", PVE_WORK_FOLDER, asset)
                else:
                    graph = subsystem.get_graph(asset)
                entries = list(subsystem.get_export_settings(graph) or ())
                if not entries:
                    warnings.append(f"PVE graph {item['source']} has no Export node")
                    continue
                entry = entries[0]
                cfg = pve_export_config(item["mesh_name"], item["dest_folder"])
                settings = _apply_pv_export_settings(unreal, entry.settings, cfg)
                subsystem.execute_graph(graph)
                res = subsystem.export_with_settings(graph, entry.node_name, settings, overwrite_existing=True, save=True)
                state.update(item=item, graph=graph, result=res, started=time.monotonic())
        except Exception as exc:
            _finish(str(exc) or type(exc).__name__)

    handle.append(unreal.register_slate_post_tick_callback(_tick))

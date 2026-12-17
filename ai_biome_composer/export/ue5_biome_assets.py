"""Decide which of the project's meshes and ground textures suit a biome. Pure Python, no Unreal.

Everything goes by asset names, because that is all Fab packs reliably have in common. An asset whose name
says nothing about a climate suits any biome; one that names another climate is only used when a slot would
otherwise stay empty, and the caller is told so.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

# Order matters: the first climate whose words appear wins, so "Red Desert Sand" is desert, not beach.
CLIMATE_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("desert", ("desert", "arid", "canyon", "sandstone", "dune", "utah", "western", "mesa", "hoodoo", "sand", "savanna")),
    ("volcanic", ("volcanic", "lava", "basalt", "obsidian", "icelandic", "ash", "scoria", "magma")),
    ("snow", ("snow", "snowy", "ice", "icy", "glacier", "frozen", "frost", "winter")),
    ("temperate", ("forest", "woodland", "nordic", "moss", "mossy", "meadow", "grass", "fern", "leaves", "leaf",
                   "alder", "beech", "oak", "maple", "birch", "hornbeam", "spruce", "pine", "fir", "conifer", "soil",
                   "dirt", "mud")),
)
CONIFER_WORDS = ("spruce", "pine", "fir", "conifer", "cedar", "larch", "cypress", "abies", "picea")
GROUNDCOVER_CLIMATE = {"ARID_SCRUB_PEBBLES": "desert", "VOLCANIC_RUBBLE": "volcanic", "SNOW_ICE_SHARDS": "snow"}
LAYER_WORDS = {
    "Cliff": ("cliff", "wall", "rock", "stone", "granite", "sandstone", "limestone", "basalt"),
    "Shoreline": ("wet", "mud", "shore", "pebbles", "gravel", "beach"),
    "Path": ("path", "trail", "floor", "dirt", "gravel", "packed"),
    "Ground": ("ground", "sand", "moss", "soil", "grass", "snow", "ash", "dirt", "floor"),
}
# Small things on top of trees, rocks and grass. Left out without a word where a project has none.
EXTRA_SLOTS = ("ShrubMeshes", "ScrubMeshes", "DeadwoodMeshes", "LitterMeshes", "PebbleMeshes", "LeafMeshes", "ReedMeshes", "PlantMeshes")
ANYWHERE_SLOTS = ("DeadwoodMeshes", "ScrubMeshes")
SCENES: dict[str, dict[str, float]] = {  # how much of each a kind of land has; 0 leaves it out
    "temperate": {"ScrubMeshes": 0.0, "PebbleMeshes": 0.5, "LeafMeshes": 0.4},
    "desert": {"ShrubMeshes": 0.0, "PlantMeshes": 0.0, "LeafMeshes": 0.0, "LitterMeshes": 0.0, "DeadwoodMeshes": 0.5,
               "GrassMeshes": 0.10, "PebbleMeshes": 1.5},
    "volcanic": {"ShrubMeshes": 0.0, "PlantMeshes": 0.0, "LeafMeshes": 0.0, "LitterMeshes": 0.0, "DeadwoodMeshes": 0.4,
                 "ScrubMeshes": 0.25, "PebbleMeshes": 4.0},
    "snow": {"PlantMeshes": 0.0, "LeafMeshes": 0.0, "LitterMeshes": 0.0, "ScrubMeshes": 0.4, "PebbleMeshes": 0.5},
}
SCANNED_SLOTS = ("GrassMeshes", "FernMeshes", "PlantMeshes")  # Megascans are used alone here once there are enough
FEW_SCANS = 3
DRY_SCANS = ("vdilbaiia", "vczndjqja")  # straw-coloured grasses that are only called "Wild Grass"
DEAD_BUSH_SCALE = (0.8, 1.9)
MOST_KINDS = {"GrassMeshes": 22, "FernMeshes": 16, "PlantMeshes": 22, "ShrubMeshes": 12, "PebbleMeshes": 6, "ReedMeshes": 8, "TreeMeshes": 14}
LAYER_ORDER = ("Ground", "Cliff", "Path", "Shoreline")


def words(path: str) -> list[str]:
    """Lower-case words of an asset path: splits on separators, digits and camelCase."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(path))
    return [w for w in re.split(r"[^A-Za-z]+", spaced.lower()) if w and w not in {"game", "fab", "megascans", "high"}]


def climate_of(path: str) -> str | None:
    """The climate an asset's name points to, or None when it could go anywhere."""
    found = set(words(path))
    return next((climate for climate, hints in CLIMATE_WORDS if found & set(hints)), None)


def is_conifer(path: str) -> bool:
    low = "".join(words(path))
    return bool(set(words(path)) & set(CONIFER_WORDS)) or "spruce" in low or "conifer" in low


def is_procedural_tree(path_or_title: str) -> bool:
    """True when an asset path or Fab listing title is a PVE / Megaplants Nanite voxel tree."""
    low = str(path_or_title or "").lower()
    return any(
        tok in low
        for tok in (
            "/bakedtrees/",
            "/megaplant_library/",
            "megaplants",
            "megaplant",
            "procedural vegetation",
            "nanite foliage",
            "pve_",
            "voxel",
        )
    )


def biome_climate(spec: dict[str, Any] | None) -> str:
    return GROUNDCOVER_CLIMATE.get(str((spec or {}).get("groundcover_style") or ""), "temperate")


def pick_meshes(slots: dict[str, list[str]], spec: dict[str, Any] | None) -> tuple[dict[str, list[str]], list[str]]:
    """Keep what suits the biome in every slot. Also returns the slots that had nothing suitable.

    ``spec`` is None for biomes made outside the tab. They keep broadleaf trees, as before conifers were known.
    """
    climate = biome_climate(spec)
    archetypes = {str(p.get("archetype")) for p in (spec or {}).get("props") or []}
    picked: dict[str, list[str]] = {}
    unsuited: list[str] = []
    for slot, paths in slots.items():
        if slot in ANYWHERE_SLOTS or (slot == "GrassMeshes" and climate == "desert"):
            picked[slot] = list(paths)  # dead wood is dead wood, and desert grass is recoloured
            continue
        fitting = [p for p in paths if climate_of(p) in (climate, None)]
        own = [p for p in fitting if climate_of(p) == climate]
        # A desert with its own rocks should not mix in unnamed ones; a forest may.
        choice = own if own and climate != "temperate" else fitting
        if slot == "TreeMeshes" and choice:
            wants_conifer = "CONIFER_TREE" in archetypes
            wants_broadleaf = "BROADLEAF_TREE" in archetypes or not wants_conifer
            if wants_conifer != wants_broadleaf:
                choice = [p for p in choice if is_conifer(p) == wants_conifer] or choice
            pve_choice = [p for p in choice if is_procedural_tree(p)]
            if pve_choice:
                choice = pve_choice
        if paths and not choice:
            unsuited.append(slot)
            choice = [] if slot == "DebrisMeshes" or slot in EXTRA_SLOTS else list(paths)
            if slot in EXTRA_SLOTS:
                unsuited.remove(slot)  # nice to have, so nothing to report
        picked[slot] = choice
    return picked, unsuited


def season_of(spec: dict[str, Any] | None) -> str | None:
    """"autumn" or "dry" when the recipe asks for such plants, else None."""
    if biome_climate(spec) == "desert":
        return "dry"
    text = " ".join(str((spec or {}).get(k) or "") for k in ("biome_name", "mood_summary", "art_direction_notes")).lower()
    return "autumn" if re.search(r"\bautumn|\bfall (foliage|colou?rs|leaves)", text) else None


def spread(paths: list[str], most: int) -> list[str]:
    """At most ``most`` of the paths, taken evenly from the whole list so every family is represented."""
    return paths if len(paths) <= most else [paths[i * len(paths) // most] for i in range(most)]


def is_dry_scan(path: str) -> bool:
    low = str(path).lower()
    return "dry_grass" in low or any(name in low for name in DRY_SCANS)


def by_season(paths: list[str], season: str | None, most: int) -> list[str]:
    """Mostly green plants with a few dry ones; half and half in autumn; only dry ones where nothing is green."""
    dry = [p for p in paths if is_dry_scan(p)]
    green = [p for p in paths if p not in dry]
    if season == "dry":
        return spread(dry, most) if len(dry) >= FEW_SCANS else spread(paths, most)
    share = most // 2 if season == "autumn" else most // 10
    return spread(green, most - min(share, len(dry))) + spread(dry, share)


def dress_scene(picked: dict[str, list[str]], spec: dict[str, Any] | None, width_m: dict[str, float]
                ) -> tuple[dict[str, list[str]], dict[str, float]]:
    """Fill in the small things each kind of land has. Returns (meshes per slot, density multiplier per slot)."""
    slots, climate = {k: list(v) for k, v in picked.items()}, biome_climate(spec)
    mix = dict(SCENES[climate])
    if season_of(spec) == "autumn":
        mix.update(LeafMeshes=2.6, GrassMeshes=0.7)
    for slot in SCANNED_SLOTS:  # one family of plants looks better together than a mix of packs
        scans = [p for p in slots.get(slot) or [] if "/megascans/" in p.lower()]
        if len(scans) >= FEW_SCANS:
            slots[slot] = scans
    slots["GrassMeshes"], slots["FernMeshes"] = (by_season(slots.get(s) or [], season_of(spec), MOST_KINDS[s])
                                                 for s in ("GrassMeshes", "FernMeshes"))
    bushes = slots.get("ScrubMeshes") or []
    slots["ScrubMeshes"] = list(bushes) if len(bushes) >= FEW_SCANS else list(slots.get("DeadwoodMeshes") or [])
    rocks = {*(slots.get("BoulderMeshes") or []), *(slots.get("DebrisMeshes") or [])}
    slots["PebbleMeshes"] = sorted(p for p in rocks if width_m.get(p, 9.0) <= 2.5 and "pile" not in p.lower())
    for slot, most in MOST_KINDS.items():
        if slots.get(slot):
            slots[slot] = spread(slots[slot], most)
    out = {slot: paths for slot, paths in slots.items() if mix.get(slot, 1.0) > 0.0 or slot not in EXTRA_SLOTS}
    return out, {slot: mix[slot] for slot in out if mix.get(slot, 1.0) not in (0.0, 1.0)}


def pick_surfaces(surfaces: dict[str, dict[str, str]], spec: dict[str, Any] | None,
                  preferred: dict[str, str]) -> tuple[dict[str, str], bool]:
    """Texture folder per landscape layer, and whether the ground really suits the biome.

    ``surfaces`` maps folder -> classified textures. ``preferred`` is the project's established woodland set:
    used for temperate biomes, and for others only when no better ground exists.
    """
    climate = biome_climate(spec)
    home = {layer: folder for layer, folder in preferred.items() if surfaces.get(folder, {}).get("base_color")}
    if climate == "temperate" and "Ground" in home:
        return home, True
    usable = sorted(f for f, tex in surfaces.items()
                    if tex.get("base_color") and tex.get("normal") and climate_of(f) == climate)

    def score(folder: str, layer: str) -> int:
        return len(set(words(folder)) & set(LAYER_WORDS[layer]))

    grounds = sorted(usable, key=lambda f: (-score(f, "Ground") + score(f, "Cliff"), f))
    if not grounds:
        return home, climate == "temperate" and bool(home)
    out = {"Ground": grounds[0]}
    for layer in LAYER_ORDER[1:]:
        best = sorted(usable, key=lambda f: (-score(f, layer), f))[0]
        # Without a texture of its own a layer reuses the ground, and its recipe tint tells it apart.
        out[layer] = best if score(best, layer) else grounds[0]
    return out, True


# --- what a biome still needs, and how to find it on Fab -----------------------

GAP_LABELS = {"Ground": "ground texture", "TreeMeshes": "trees", "BoulderMeshes": "rocks", "CliffMeshes": "cliff",
              "DebrisMeshes": "small stones", "GrassMeshes": "grass", "FernMeshes": "tall plants"}
WANTED_ROCKS = 3  # fewer kinds than this repeat visibly
CLIMATE_SEARCH = {"desert": ("desert", "desert western", "sandstone"),
                  "volcanic": ("volcanic", "icelandic volcanic", "lava"),
                  "snow": ("snow", "snowy", "ice"),
                  "temperate": ("mossy", "nordic forest", "forest")}
GROUND_SEARCH = {"desert": ("bright desert sand", "desert sand"), "volcanic": ("lava rock", "volcanic ground"),
                 "snow": ("snow", "fresh snow"), "temperate": ("forest ground", "moss")}
# Longest side in metres, as the listing states it.
SIZE_LIMITS = {"BoulderMeshes": (0.5, 5.0), "CliffMeshes": (4.0, 40.0), "DebrisMeshes": (0.15, 0.4)}
UNWANTED_WORDS = {"campfire", "concrete", "military", "trenches", "hewn", "wall", "stylized", "lowpoly", "poly", "mobile",
                  "imposter", "christmas", "terrain", "landscape", "fallen", "cone", "cones",
                  "cooked", "cube", "cubes", "cream", "bushes", "saplings"}


def wants_conifers(spec: dict[str, Any] | None) -> bool:
    return any(p.get("archetype") == "CONIFER_TREE" for p in (spec or {}).get("props") or [])


def find_gaps(picked: dict[str, list[str]], unsuited: list[str], skipped: list[str], ground_suits: bool,
              spec: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What the project lacks for this biome: [{"slot", "label", "want"}], most visible first."""
    gaps = [] if ground_suits else [{"slot": "Ground", "label": GAP_LABELS["Ground"], "want": 1}]
    for slot in ("TreeMeshes", "BoulderMeshes", "CliffMeshes", "DebrisMeshes", "GrassMeshes", "FernMeshes"):
        if slot in skipped:
            continue
        have = [] if slot in unsuited else picked.get(slot) or []
        if slot == "TreeMeshes" and wants_conifers(spec):
            have = [p for p in have if is_conifer(p)]
        want = WANTED_ROCKS - len(have) if slot == "BoulderMeshes" else 0 if have else 1
        if want > 0:
            gaps.append({"slot": slot, "label": GAP_LABELS[slot], "want": want})
    return gaps


def gap_searches(slot: str, spec: dict[str, Any] | None) -> list[tuple[str, str]]:
    """(keywords, search mode) to try for one gap."""
    climate = biome_climate(spec)
    if slot == "Ground":
        return [(q, "surfaces") for q in GROUND_SEARCH[climate]]
    if slot == "TreeMeshes":
        queries = ("megaplants spruce", "megaplants pine", "spruce", "conifer") if wants_conifers(spec) else (
            "megaplants beech", "megaplants oak", "megaplants maple", "beech", "alder"
        )
        return [(q, "free_packs") for q in queries]
    if slot == "GrassMeshes":
        return [("grass clumps", "megascans_gltf")]
    if slot == "FernMeshes":
        return [("tall grass", "megascans_gltf")]
    noun = {"CliffMeshes": "cliff", "BoulderMeshes": "rock", "DebrisMeshes": "small rock"}[slot]
    return [(f"{word} {noun}", "models") for word in CLIMATE_SEARCH[climate]]


def _key(text: str) -> str:
    """Comparable name, numbers included: "Rock Large 11" and "Rock Large 12" are different assets."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")


def rank_listings(slot: str, listings: list[dict[str, Any]], spec: dict[str, Any] | None,
                  project_paths: list[str]) -> list[dict[str, Any]]:
    """Free, installable listings whose name fits the slot and the climate, best first."""
    climate = biome_climate(spec)
    owned = {_key(part) for path in project_paths for part in str(path).split("/")}
    seen: set[str] = set()
    ranked = []
    for order, item in enumerate(listings):
        title, found = str(item.get("title") or ""), set(words(item.get("title") or ""))
        key, options = _key(title), [o for o in item.get("installOptions") or [] if isinstance(o, dict)]
        if item.get("listingId") in seen or not item.get("free") or not options or found & UNWANTED_WORDS:
            continue
        if options[0].get("distributionMethod") == "code_plugin" or item.get("seller") not in TRUSTED_SELLERS:
            continue
        # Megascans folders end in an id, so "desert_sand" is already here as "desert_sand_abc".
        if not key or any(name == key or name.startswith(key + "_") for name in owned):
            continue
        if slot in ("GrassMeshes", "FernMeshes"):
            if not {"GrassMeshes": {"grass", "clumps"}, "FernMeshes": {"tall", "grass"}}[slot] <= found:
                continue
        elif slot == "TreeMeshes":
            if is_conifer(title) != wants_conifers(spec):
                continue
        elif climate_of(title) != climate:
            continue
        elif slot == "CliffMeshes" and "cliff" not in found:
            continue
        elif slot in ("BoulderMeshes", "DebrisMeshes") and ("cliff" in found or not found & {"rock", "rocks", "boulder", "stone", "stones"}):
            continue
        seen.add(str(item.get("listingId")))
        tree_bonus = 0.0
        if slot == "TreeMeshes":
            is_quixel = "quixel" in str(item.get("seller") or "").lower()
            is_pve = is_procedural_tree(title)
            tree_bonus = 20.0 if (is_quixel and is_pve) else (12.0 if (is_quixel or is_pve) else 0.0)
        ranked.append((order - tree_bonus - 4.0 * float(item.get("rating") or 0.0) / 5.0, order, item))
    return [item for _, _, item in sorted(ranked, key=lambda r: r[:2])]


TRUSTED_SELLERS = {"Quixel Megascans", "Project Nature"}  # their folder names and formats are the ones we can sort


def listed_size_m(description: str) -> float | None:
    """Longest side from a Megascans description ("Physical size: 1.8m x 2.9m x 1.2m")."""
    plain = re.sub(r"<[^>]*>", " ", str(description).replace("\\u003c", "<").replace("\\u003e", ">"))
    match = re.search(r"physical size\W*((?:[\d.]+\s*m\s*x?\s*){3})", plain, re.IGNORECASE)
    sides = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", match.group(1))] if match else []
    return max(sides) if sides else None


def size_fits(slot: str, size_m: float | None) -> bool:
    if slot not in SIZE_LIMITS:
        return True
    low, high = SIZE_LIMITS[slot]
    return size_m is not None and low <= size_m <= high


def pick_quality_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The High build (what the rest of the project uses), or the next best one."""
    for tier in ("high", "mid", "low", "raw"):
        for entry in files:
            if tier in re.split(r"[^a-z]+", str(entry.get("fileName") or "").lower()):
                return entry
    return files[0] if files else None


def arrived(title: str, asset_format: str, new_paths: list[str]) -> bool:
    """Whether a requested listing's content is among the packages that appeared since."""
    if asset_format == "unreal-engine":
        # A pack brings its own top-level folder, named however its author liked.
        return any(not p.startswith(("/Game/Fab/", "/Game/AIBiome/", "/Game/__")) for p in new_paths)
    key = _key(title)
    return any(_key(part).startswith(key) for p in new_paths for part in p.split("/")[:-1])


# --- 8-group Matrix BOM & Free-Only Fab Sourcing (Phase 5) --------------------

BOM_GROUPS: tuple[str, ...] = (
    "TreeMeshes",
    "ShrubMeshes",
    "GroundCover",
    "DebrisDecals",
    "RocksCliffs",
    "TerrainMaterials",
    "WaterShoreline",
    "HeroLandmark",
)


def _load_biome_rules() -> Any | None:
    name = "aibiome_core_biome_rules"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[1] / "core" / "biome_rules.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def extract_hero_landmarks(spec: dict[str, Any] | None) -> list[str]:
    """Return descriptive nouns for any SINGLE_HERO landmark prop layers in `spec`."""
    out: list[str] = []
    for prop in (spec or {}).get("props") or ():
        if not isinstance(prop, dict):
            continue
        if str(prop.get("placement_rule") or "").strip().upper() != "SINGLE_HERO":
            continue
        raw = str(prop.get("name") or prop.get("archetype") or "").strip()
        clean = re.sub(r"[_\-]+", " ", raw).strip()
        if clean and clean.lower() not in {x.lower() for x in out}:
            out.append(clean)
    return out


def _clean_manifest_keywords(items: list[str], limit: int = 3) -> list[str]:
    out: list[str] = []
    for raw in items[: max(1, limit * 2)]:
        phrase = re.sub(r"[_]+", " ", str(raw)).strip()
        for stop in ("ecotone only", "ground pbr", "pbr"):
            phrase = phrase.replace(stop, "").strip()
        if phrase and phrase not in out:
            out.append(phrase)
        if len(out) >= limit:
            break
    return out


def _matching_assets(paths: list[str], biome_id: str, br: Any | None) -> list[str]:
    if not br:
        return list(paths)
    return [p for p in paths if not br.is_archetype_forbidden(p, biome_id)]


def build_biome_bom(
    spec_or_biome_id: dict[str, Any] | str | None,
    project_slots: dict[str, list[str]] | None = None,
    project_surfaces: dict[str, dict[str, str]] | None = None,
    *,
    free_only: bool = True,
) -> dict[str, Any]:
    """Audit live UE project slots/surfaces against biome_rules_matrix.json across 8 dynamic BOM groups."""
    br = _load_biome_rules()
    if isinstance(spec_or_biome_id, str):
        spec = None
        biome_id = spec_or_biome_id
    else:
        spec = spec_or_biome_id
        biome_id = br.match_biome_id(spec) if br else "temperate_deciduous_forest"

    rule = br.get_biome_rule(biome_id) if br else {}
    manifest = dict(rule.get("element_manifest") or {})
    layers_map = br.biome_layer_map(biome_id) if br else {}
    slots = project_slots or {}
    surfaces = project_surfaces or {}
    items: list[dict[str, Any]] = []

    def _add_mesh_slot(slot: str, role: str, keywords: list[str], want: int) -> None:
        raw_have = list(slots.get(slot) or [])
        valid_have = _matching_assets(raw_have, biome_id, br)
        have_n = len(valid_have)
        cov = "LOCAL_OK" if have_n >= want else ("LOCAL_PARTIAL" if have_n > 0 else "MISSING")
        items.append({
            "slot": slot,
            "matrix_role": role,
            "biome_tag": biome_id,
            "archetype_keywords": keywords,
            "listing_type": "3d-model",
            "coverage": cov,
            "have_count": have_n,
            "want_count": want,
            "source_tier": "LOCAL_UE" if cov == "LOCAL_OK" else None,
            "local_assets": valid_have,
            "candidate": None,
            "alternates": [],
        })

    # 1. Trees / Canopy
    allowed_trees = list(manifest.get("allowed_trees") or [])
    tree_layer = layers_map.get("canopy_trees") or {}
    if allowed_trees and float(tree_layer.get("density_per_100m2") or 1.0) > 0.0:
        _add_mesh_slot("TreeMeshes", str(tree_layer.get("role") or "canopy_trees"), _clean_manifest_keywords(allowed_trees), 3)

    # 2. Shrubs / Succulents
    flora = list(manifest.get("allowed_shrubs_and_flora") or [])
    shrub_layer = layers_map.get("shrubs") or {}
    if flora and float(shrub_layer.get("density_per_100m2") or 0.5) > 0.0:
        shrub_kw = [k for k in _clean_manifest_keywords(flora, 4) if any(t in k for t in ("shrub", "bush", "cactus", "cacti", "heather", "willow", "sage", "rosemary", "fern", "palm", "yucca", "scrub"))]
        if not shrub_kw:
            shrub_kw = _clean_manifest_keywords(flora, 2)
        _add_mesh_slot("ShrubMeshes", str(shrub_layer.get("role") or "shrubs"), shrub_kw[:3], 2)

    # 3. Ground Cover
    gc_layer = layers_map.get("ground_cover") or {}
    if flora and float(gc_layer.get("density_per_100m2") or 1.0) > 0.0:
        gc_kw = [k for k in _clean_manifest_keywords(flora, 5) if any(t in k for t in ("grass", "moss", "fern", "sedge", "flower", "tussock", "clover"))]
        if not gc_kw:
            gc_kw = _clean_manifest_keywords(flora, 3)
        _add_mesh_slot("GrassMeshes", str(gc_layer.get("role") or "ground_cover"), gc_kw[:3], 3)

    # 4. Debris & Decals
    debris = list(manifest.get("allowed_debris") or [])
    deb_layer = layers_map.get("ground_debris") or {}
    if debris:
        _add_mesh_slot("DebrisMeshes", str(deb_layer.get("role") or "ground_debris"), _clean_manifest_keywords(debris, 3), 2)

    # 5. Rocks & Cliffs
    rocks_mats = list(manifest.get("allowed_rocks_and_materials") or [])
    rock_layer = layers_map.get("boulders_and_outcrops") or {}
    rock_kw = [k for k in _clean_manifest_keywords(rocks_mats, 4) if any(t in k for t in ("rock", "granite", "basalt", "sandstone", "limestone", "slate", "boulder", "cliff"))] or [biome_id.replace("_", " ")]
    _add_mesh_slot("BoulderMeshes", str(rock_layer.get("role") or "boulders_and_outcrops"), rock_kw[:3], 3)
    _add_mesh_slot("CliffMeshes", str(rock_layer.get("role") or "boulders_and_outcrops"), [f"{k} cliff" if "cliff" not in k else k for k in rock_kw[:2]], 2)

    # 6. PBR Terrain Materials (Ground, Cliff, plus optional Water Shoreline surface)
    has_water = bool(spec and (spec.get("atmosphere") or {}).get("water_type", "NONE").upper() != "NONE") or bool(manifest.get("compatible_water"))
    picked_surf, surf_suits = pick_surfaces(surfaces, spec, {})
    for layer in (("Ground", "Cliff", "Shoreline") if has_water else ("Ground", "Cliff")):
        has_layer = layer in picked_surf and bool(surfaces.get(picked_surf[layer], {}).get("base_color")) and (surf_suits or layer != "Ground")
        cov = "LOCAL_OK" if has_layer else "MISSING"
        layer_kw = [k for k in _clean_manifest_keywords(rocks_mats, 4)]
        items.append({
            "slot": f"Surface_{layer}",
            "matrix_role": "terrain_material",
            "biome_tag": biome_id,
            "archetype_keywords": layer_kw[:3] or [f"{biome_id.replace('_', ' ')} {layer.lower()}"],
            "listing_type": "material",
            "coverage": cov,
            "have_count": 1 if has_layer else 0,
            "want_count": 1,
            "source_tier": "LOCAL_UE" if has_layer else None,
            "local_assets": [picked_surf[layer]] if has_layer else [],
            "candidate": None,
            "alternates": [],
        })

    # 7. Water / Shoreline Flora
    comp_water = list(manifest.get("compatible_water") or [])
    if has_water and comp_water:
        shore_kw: list[str] = []
        for cw in comp_water[:2]:
            shore_kw.extend(cw.get("shoreline_elements") or [])
        flora_shore = [k for k in _clean_manifest_keywords(shore_kw, 4) if any(t in k for t in ("reed", "sedge", "fern", "grass", "bamboo"))]
        if flora_shore:
            _add_mesh_slot("ReedMeshes", "water_shoreline", flora_shore[:2], 1)

    # 8. Dynamic Hero Landmark (SINGLE_HERO prompt nouns)
    for idx, landmark in enumerate(extract_hero_landmarks(spec)):
        slot_name = "HeroLandmark" if idx == 0 else f"HeroLandmark_{idx + 1}"
        _add_mesh_slot(slot_name, "story_prop", [landmark], 1)

    summary = {
        "total_slots": len(items),
        "local_ok": sum(1 for i in items if i["coverage"] == "LOCAL_OK"),
        "local_partial": sum(1 for i in items if i["coverage"] == "LOCAL_PARTIAL"),
        "owned_fab": 0,
        "megascans_p1": 0,
        "fallback_p2": 0,
        "missing": sum(1 for i in items if i["coverage"] != "LOCAL_OK"),
    }
    return {
        "schema_version": 2,
        "biome_id": biome_id,
        "free_only": bool(free_only),
        "summary": summary,
        "items": items,
    }


def build_bom_fab_queries(
    bom_report: dict[str, Any],
    *,
    quixel_seller_ids: tuple[str, ...] | list[str] = (),
    free_only: bool = True,
) -> list[dict[str, Any]]:
    """Build ordered (OWNED_FAB -> P1_MEGASCANS -> P2_FALLBACK) Fab MCP search specs for missing BOM slots."""
    seller_csv = ",".join(str(s).strip() for s in quixel_seller_ids if str(s).strip())
    queries: list[dict[str, Any]] = []
    for item in bom_report.get("items") or ():
        if item.get("coverage") == "LOCAL_OK":
            continue
        slot = str(item.get("slot") or "")
        ltype = str(item.get("listing_type") or "3d-model")
        kws = list(item.get("archetype_keywords") or [bom_report.get("biome_id", "nature").replace("_", " ")])
        primary_kw = " ".join(str(kws[0]).split()[:3])
        if ltype == "material" and not any(w in primary_kw.lower() for w in ("ground", "soil", "sand", "rock", "cliff", "snow", "mud")):
            primary_kw = f"{primary_kw} ground"
        queries.append({
            "slot": slot,
            "tier": "OWNED_FAB",
            "tool": "SearchFabMyLibrary",
            "payload": {
                "keywords": primary_kw,
                "listingTypes": ltype,
                **({"sellers": seller_csv} if seller_csv else {}),
                "count": 8,
            },
        })
        p1_kw = primary_kw
        p1_formats = "gltf,unreal-engine"
        if slot == "TreeMeshes":
            if "megaplant" not in p1_kw.lower():
                p1_kw = f"megaplants {p1_kw}"
            p1_formats = "unreal-engine"
        p1_payload: dict[str, Any] = {
            "keywords": p1_kw,
            "bFreeOnly": bool(free_only),
            "assetFormats": p1_formats,
            "listingTypes": ltype,
            "sortBy": "relevance",
            "count": 8,
        }
        if seller_csv:
            p1_payload["sellers"] = seller_csv
        queries.append({
            "slot": slot,
            "tier": "P1_MEGASCANS",
            "tool": "SearchFabListings",
            "payload": p1_payload,
        })
        p2_payload: dict[str, Any] = {
            "keywords": primary_kw if "realistic" in primary_kw.lower() else f"{primary_kw} realistic",
            "bFreeOnly": bool(free_only),
            "assetFormats": "unreal-engine,gltf,converted-files",
            "listingTypes": ltype,
            "minAverageRating": 4,
            "sortBy": "rating",
            "count": 8,
        }
        if seller_csv:
            p2_payload["excludedSellers"] = seller_csv
        queries.append({
            "slot": slot,
            "tier": "P2_FALLBACK",
            "tool": "SearchFabListings",
            "payload": p2_payload,
        })
    return queries


def rank_bom_candidates(
    slot: str,
    listings: list[dict[str, Any]],
    biome_id: str,
    owned_paths: list[str] | tuple[str, ...] = (),
    *,
    tier: str = "P1_MEGASCANS",
    min_rating: float = 4.2,
    free_only: bool = True,
) -> list[dict[str, Any]]:
    """Rank free/owned Fab listings for a BOM slot while rejecting forbidden biome archetypes and helper junk."""
    br = _load_biome_rules()
    owned = {_key(part) for path in owned_paths for part in str(path).split("/")}
    manifest = br.biome_element_manifest(biome_id) if br else {}
    allowed_tokens: set[str] = set()
    for field in ("allowed_trees", "allowed_shrubs_and_flora", "allowed_debris", "allowed_rocks_and_materials"):
        for val in manifest.get(field) or ():
            allowed_tokens.update(words(str(val).replace("_", " ")))

    seen: set[str] = set()
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for order, item in enumerate(listings):
        lid = str(item.get("listingId") or "")
        if not lid or lid in seen:
            continue
        title = str(item.get("title") or "")
        found = set(words(title))
        options = [o for o in item.get("installOptions") or [] if isinstance(o, dict)]
        if not options or (found & UNWANTED_WORDS):
            continue
        if item.get("mature") is True:
            continue
        if free_only and not item.get("free") and not item.get("owned"):
            continue
        if any(o.get("distributionMethod") in {"code_plugin", "complete_project", "engine"} for o in options[:1]):
            continue
        if br and br.is_archetype_forbidden(title, biome_id):
            continue
        key = _key(title)
        if key and any(name == key or name.startswith(key + "_") for name in owned):
            continue
        rating_raw = item.get("rating")
        rating_val = float(rating_raw) if isinstance(rating_raw, (int, float)) else None
        if tier == "P2_FALLBACK" and rating_val is not None and rating_val < float(min_rating):
            continue

        is_megascans = "quixel" in str(item.get("seller") or "").lower()
        if tier == "P1_MEGASCANS" and not is_megascans:
            continue
        archetype_hits = len(found & allowed_tokens)
        has_ue_pack = any(o.get("assetFormat") == "unreal-engine" for o in options)
        tree_pve_bonus = 4.0 if (slot == "TreeMeshes" and is_procedural_tree(title)) else 0.0
        score = (
            (3.0 if archetype_hits > 0 else 0.0)
            + (2.0 if is_megascans else 0.0)
            + (1.0 if has_ue_pack else 0.0)
            + tree_pve_bonus
            + 0.5 * (rating_val if rating_val is not None else 4.0)
            - 0.05 * order
        )
        seen.add(lid)
        scored.append((-score, order, {**item, "rating": rating_val}))
    return [row[2] for row in sorted(scored, key=lambda r: (r[0], r[1]))]


def format_bom_markdown(bom_report: dict[str, Any]) -> str:
    """Format a user-facing BOM & Gap Markdown table with verbatim fabUrl links (never fabricated)."""
    lines = [
        "| Slot | Matrix Role | Biome Tag | Coverage | Source Tier | Candidate (Seller) | Format / Rating / License | Fab Link |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for item in bom_report.get("items") or ():
        slot = str(item.get("slot") or "")
        role = str(item.get("matrix_role") or "")
        tag = str(item.get("biome_tag") or "")
        cov = f"{item.get('coverage')} ({item.get('have_count', 0)} / {item.get('want_count', 1)})"
        tier = str(item.get("source_tier") or "Missing")
        cand = item.get("candidate")
        if isinstance(cand, dict):
            title = str(cand.get("title") or "Candidate")
            seller = str(cand.get("seller") or "Unknown")
            cand_col = f"{title} ({seller})"
            opts = cand.get("installOptions") or ([cand["installOption"]] if cand.get("installOption") else [])
            fmt = str(opts[0].get("assetFormat") or "gltf") if opts and isinstance(opts[0], dict) else "n/a"
            rating_v = cand.get("rating")
            rat = f"{rating_v:.1f}*" if isinstance(rating_v, (int, float)) else "Unrated"
            lic = "Owned" if cand.get("owned") else ("Free" if cand.get("free") else "License Required")
            meta_col = f"`{fmt}` · {rat} · {lic}"
            fab_url = str(cand.get("fabUrl") or "").strip()
            link_col = f"[Open on Fab]({fab_url})" if fab_url else "—"
        else:
            local_list = item.get("local_assets") or []
            cand_col = f"`{local_list[0]}`" if local_list else "*No match found*"
            meta_col = "Local UE Asset" if local_list else "—"
            link_col = "—"
        lines.append(f"| `{slot}` | `{role}` | `{tag}` | {cov} | {tier} | {cand_col} | {meta_col} | {link_col} |")
    return "\n".join(lines)

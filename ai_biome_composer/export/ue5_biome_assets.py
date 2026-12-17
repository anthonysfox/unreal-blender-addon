"""Decide which of the project's meshes and ground textures suit a biome. Pure Python, no Unreal.

Everything goes by asset names, because that is all Fab packs reliably have in common. An asset whose name
says nothing about a climate suits any biome; one that names another climate is only used when a slot would
otherwise stay empty, and the caller is told so.
"""

from __future__ import annotations

import re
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
                  "imposter", "voxel", "megaplants", "christmas", "terrain", "landscape", "fallen", "cone", "cones",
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
        return [(q, "free_packs") for q in (("spruce", "conifer") if wants_conifers(spec) else ("beech", "alder"))]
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
        ranked.append((order - 4.0 * float(item.get("rating") or 0.0) / 5.0, order, item))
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

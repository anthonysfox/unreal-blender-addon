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
            choice = [] if slot == "DebrisMeshes" else list(paths)
        picked[slot] = choice
    return picked, unsuited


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

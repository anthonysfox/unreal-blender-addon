"""Pure-Python biome-agnostic ecological rules, weathering profiles, and scan routing (zero bpy imports)."""

from __future__ import annotations

from typing import Any

from .schema import PropLayerSpec, TerrainMaterialSpec

VEGETATED_GROUNDCOVER_STYLES = frozenset({"FOREST_MOSS_FERNS", "MEADOW_GRASS", "AUTUMN_LEAF_LITTER"})
_VEGETATED_GROUNDCOVER_STYLES = VEGETATED_GROUNDCOVER_STYLES

# Only the reference importer opts in. Macro scale is a frequency multiplier.
REFERENCE_SURFACE = {
    "EcologyStrength": 0.95,
    "HumusStrength": 0.88,
    "DampPatchStrength": 0.78,
    "LeafAccumulationStrength": 0.32,
    "EcologyMacroScale": 0.85,
}

# --- surface_story: shared wind lean (degrees at wind_strength = 1.0) -------------------------------------------
# Flexible groundcover bends hard; woody plants only take a gentle set. Rocks, debris & logs never lean.
WIND_LEAN_RANGES_DEG: dict[str, tuple[float, float]] = {
    "REEDS": (16.0, 22.0),
    "MEADOW_GRASS": (14.0, 22.0),
    "GRASS": (10.0, 18.0),
    "FERN": (6.0, 12.0),
    "SHRUB": (2.0, 6.0),
    "TREE": (2.0, 8.0),
}
WIND_LEAN_AZIMUTH_JITTER_DEG = 18.0

# --- surface_story: patchy dry breaks (shared by GN scatter & terrain shader so bare soil lines up) ------------
PATCH_NOISE_SCALE = 0.11
PATCH_NOISE_DETAIL = 3.0
PATCH_NOISE_ROUGHNESS = 0.55
PATCH_THRESHOLD_BASE = 0.20
PATCH_THRESHOLD_GAIN = 0.36
PATCH_EDGE_SOFTNESS = 0.06


def wind_lean_range(kind: str, wind_strength: float) -> tuple[float, float]:
    """Return the (min, max) lean angle in degrees for a plant kind scaled by wind_strength (0..1)."""
    lo, hi = WIND_LEAN_RANGES_DEG.get((kind or "").strip().upper(), (0.0, 0.0))
    s = max(0.0, min(1.0, float(wind_strength)))
    return (lo * s, hi * s)


def patch_break_threshold(patch_dryness: float) -> float:
    """Noise level below which groundcover is punched out into bare/dry breaks (0.20 at no dryness, 0.56 at full)."""
    d = max(0.0, min(1.0, float(patch_dryness)))
    return PATCH_THRESHOLD_BASE + PATCH_THRESHOLD_GAIN * d


def get_trunk_collar_asset_kinds(groundcover_style: str) -> tuple[str, ...]:
    """Return the biome-appropriate asset kinds allowed in trunk_collar_col for any groundcover_style."""
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    if style_key == "NONE":
        return ()
    if style_key in VEGETATED_GROUNDCOVER_STYLES:
        kinds = ["fern", "brush", "herb", "twig", "stone"]
        if style_key == "AUTUMN_LEAF_LITTER":
            kinds.append("leaf_litter")
        return tuple(kinds)
    # Non-forest biomes (ARID_SCRUB_PEBBLES, SNOW_ICE_SHARDS, VOLCANIC_RUBBLE): biome stones + wood/twig debris ONLY
    return ("stone", "twig")


def get_biome_weathering_profile(
    groundcover_style: str,
    terrain_mat_spec: TerrainMaterialSpec | None = None,
) -> dict[str, Any]:
    """Return biome-matched weathering/accent colors & strengths (moss only on vegetated biomes; sand/frost/ash elsewhere)."""
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    mat_spec = terrain_mat_spec or TerrainMaterialSpec()
    low_c = mat_spec.lowland_color
    mid_c = mat_spec.midland_color
    cliff_c = mat_spec.cliff_color
    peak_c = mat_spec.peak_color
    talus_base = tuple(max(0.02, min(0.88, cf * 0.62 + md * 0.38)) for cf, md in zip(cliff_c, mid_c))

    if style_key in VEGETATED_GROUNDCOVER_STYLES:
        stone_moss = (
            max(0.025, min(0.22, low_c[0] * 0.85 + 0.02)),
            max(0.05, min(0.28, low_c[1] * 1.2 + 0.04)),
            max(0.015, min(0.14, low_c[2] * 0.75 + 0.01)),
        )
        return {
            "is_vegetated": True,
            "gully_tint": (0.68, 0.74, 0.62, 1.0),
            "flow_channel_tint": (0.62, 0.70, 0.56, 1.0),
            "talus_color": talus_base,
            "ruin_accent_color": (0.035, 0.062, 0.022),
            "ruin_accent_strength": 0.68,
            "bark_base_color": (0.032, 0.058, 0.022),
            "bark_base_strength": 0.72,
            "stone_top_accent": True,
            "stone_top_color": stone_moss,
        }

    if style_key == "SNOW_ICE_SHARDS":
        frost = tuple(max(0.55, min(0.95, c * 0.96 + 0.04)) for c in peak_c)
        return {
            "is_vegetated": False,
            "gully_tint": (0.80, 0.84, 0.88, 1.0),
            "flow_channel_tint": (0.74, 0.80, 0.86, 1.0),
            "talus_color": tuple(min(0.90, t * 0.78 + p * 0.22) for t, p in zip(talus_base, peak_c)),
            "ruin_accent_color": frost,
            "ruin_accent_strength": 0.62,
            "bark_base_color": frost,
            "bark_base_strength": 0.52,
            "stone_top_accent": True,
            "stone_top_color": frost,
        }

    if style_key == "ARID_SCRUB_PEBBLES":
        sand_dust = tuple(max(0.08, min(0.75, c * 0.92 + 0.04)) for c in low_c)
        return {
            "is_vegetated": False,
            "gully_tint": (0.76, 0.74, 0.72, 1.0),
            "flow_channel_tint": (0.70, 0.66, 0.62, 1.0),
            "talus_color": tuple(max(0.04, min(0.82, t * 0.72 + l * 0.28)) for t, l in zip(talus_base, low_c)),
            "ruin_accent_color": sand_dust,
            "ruin_accent_strength": 0.46,
            "bark_base_color": tuple(max(0.04, c * 0.68) for c in low_c),
            "bark_base_strength": 0.34,
            "stone_top_accent": False,
            "stone_top_color": sand_dust,
        }

    if style_key == "VOLCANIC_RUBBLE":
        ash = tuple(max(0.02, min(0.18, c * 0.65 + 0.015)) for c in low_c)
        return {
            "is_vegetated": False,
            "gully_tint": (0.72, 0.72, 0.73, 1.0),
            "flow_channel_tint": (0.68, 0.68, 0.70, 1.0),
            "talus_color": tuple(max(0.02, t * 0.85) for t in talus_base),
            "ruin_accent_color": ash,
            "ruin_accent_strength": 0.45,
            "bark_base_color": ash,
            "bark_base_strength": 0.42,
            "stone_top_accent": False,
            "stone_top_color": ash,
        }

    dust = tuple(max(0.05, min(0.65, c * 0.85)) for c in mid_c)
    return {
        "is_vegetated": False,
        "gully_tint": (0.76, 0.76, 0.76, 1.0),
        "flow_channel_tint": (0.72, 0.72, 0.72, 1.0),
        "talus_color": talus_base,
        "ruin_accent_color": dust,
        "ruin_accent_strength": 0.30,
        "bark_base_color": tuple(max(0.03, c * 0.65) for c in mid_c),
        "bark_base_strength": 0.28,
        "stone_top_accent": False,
        "stone_top_color": dust,
    }


def compute_layer_effective_spacing(layer: PropLayerSpec, measured_r: float) -> float:
    """Compute effective Poisson min_distance: scales large order-2 canopies dynamically while respecting compact props."""
    avg_scale = 0.5 * (layer.min_scale + layer.max_scale)
    if layer.scatter_order == 2 and measured_r >= 1.8:
        return max(layer.min_distance, min(5.2, measured_r * avg_scale * 1.15))
    return layer.min_distance


def select_groundcover_scan_bucket(model_id: str, has_liquid_water: bool) -> tuple[str, float]:
    """Choose the ecological collection bucket and normalized height for a Poly Haven 3D groundcover scan."""
    mid_low = (model_id or "").lower()
    if any(k in mid_low for k in ("fern", "plant", "grass", "bush", "clover", "herb", "weed", "shrub")):
        return "gc_shade", 0.42
    if any(k in mid_low for k in ("log", "stump", "branch", "trunk", "wood")):
        return "gc_logs", 0.72
    if has_liquid_water and ("rock" in mid_low or "boulder" in mid_low):
        return "shore", 0.58
    return "gc_debris", 0.58

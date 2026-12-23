"""Ecological biome rules loader, unit conversions, and prompt grounding from biome_rules_matrix.json."""

from __future__ import annotations

import copy
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_BIOME_ID = "temperate_deciduous_forest"
DEFAULT_SEASON = "summer"
VALID_SEASONS: tuple[str, ...] = ("spring", "summer", "autumn", "winter")

# Canonical ecology bucket for each bespoke layer role in biome_rules_matrix.json.
ROLE_BUCKETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("canopy_trees", ("tree", "canopy", "krummholz")),
    ("boulders_and_outcrops", ("boulder", "cliff", "butte", "kopje", "outcrop", "basalt", "erratic")),
    ("shrubs", ("shrub", "scrub", "cacti", "palm", "vine", "tundra_patches")),
    ("ground_debris", ("debris", "scree", "pebble", "gravel", "scoria")),
    ("ground_cover", ("ground_cover", "ground_layer", "meadow", "grass", "moss", "heather")),
)

_BIOME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "temperate_deciduous_forest": ("deciduous", "oak", "beech", "maple", "birch", "broadleaf", "woodland", "forest", "autumn", "fall"),
    "temperate_conifer_forest": ("conifer", "redwood", "sequoia", "douglas", "cedar", "hemlock", "rainforest", "temperate conifer", "pnw"),
    "boreal_taiga": ("taiga", "boreal", "spruce", "subarctic", "nordic", "larch", "bog", "muskeg", "permafrost"),
    "tropical_rainforest": ("tropical", "jungle", "amazon", "monsoon", "palm", "liana", "kapok", "bananas", "humid"),
    "alpine_tundra": ("alpine", "glacier", "glacial", "summit", "cirque", "moraine", "krummholz", "tundra", "snowcapped", "pass"),
    "arid_desert": ("desert", "arid", "canyon", "mesa", "butte", "dune", "sandstone", "badlands", "cactus", "wadi", "oasis", "red rock"),
    "temperate_grassland_savanna": ("savanna", "prairie", "steppe", "grassland", "meadow", "acacia", "baobab", "kopje", "plains"),
    "mediterranean_chaparral": ("chaparral", "mediterranean", "scrubland", "olive", "cork", "rosemary", "garrigue", "maquis", "karst"),
    "coastal_cliffs": ("coast", "coastal", "sea", "ocean", "fjord", "headland", "intertidal", "sea cliff", "salt", "tide"),
    "volcanic_highlands": ("volcanic", "volcano", "lava", "caldera", "basalt", "iceland", "icelandic", "scoria", "obsidian", "black sand", "ash"),
}

_SAFE_FORBIDDEN_WORDS = {"tree", "trees", "forest", "shrub", "shrubs", "rock", "grass", "tall", "lush", "heavy", "continuous", "dense"}


def _matrix_path() -> Path:
    return Path(__file__).resolve().parent / "biome_rules_matrix.json"


@lru_cache(maxsize=1)
def load_biome_matrix() -> dict[str, Any]:
    """Load the canonical biome rules matrix from ai_biome_composer/core/biome_rules_matrix.json."""
    path = _matrix_path()
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"biome_rules_matrix.json not found at {path}.")


def list_biome_ids() -> list[str]:
    """Ordered list of canonical biome IDs defined in biome_rules_matrix.json."""
    return [str(b["id"]) for b in load_biome_matrix().get("biomes") or [] if b.get("id")]


def get_biome_rule(biome_id: str) -> dict[str, Any]:
    """Return a biome entry by ID, falling back to DEFAULT_BIOME_ID if unknown."""
    target = str(biome_id or "").strip().lower()
    biomes = {str(b["id"]).lower(): b for b in load_biome_matrix().get("biomes") or [] if b.get("id")}
    if target in biomes:
        return biomes[target]
    return biomes[DEFAULT_BIOME_ID]


@lru_cache(maxsize=1)
def load_growth_recipes() -> dict[str, dict[str, Any]]:
    """Load the reusable growth recipes from ai_biome_composer/core/growth_recipes.json."""
    path = Path(__file__).resolve().parent / "growth_recipes.json"
    return json.loads(path.read_text(encoding="utf-8"))["recipes"]


def _merge_into(base: dict[str, Any], extra: dict[str, Any]) -> None:
    """Merge nested dicts in place. Lists and scalars are replaced, and the later value wins."""
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge_into(base[key], value)
        else:
            base[key] = copy.deepcopy(value)


def _tuples(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _tuples(v) for k, v in value.items()}
    return tuple(_tuples(v) for v in value) if isinstance(value, list) else value


def growth_profile(biome_id: str | None) -> dict[str, dict[str, Any]]:
    """Combine the recipes a biome lists, then its own adjustments, into {"habitat": ..., "scatter": ...}.

    Both parts are empty for biomes without recipes. Unknown IDs never inherit the default forest's growth.
    """
    out: dict[str, dict[str, Any]] = {"habitat": {}, "scatter": {}}
    rule = get_biome_rule(biome_id or "")
    if rule["id"] != biome_id:
        return out
    growth = rule.get("growth") or {}
    recipes = load_growth_recipes()
    for name in growth.get("recipes") or []:
        if name not in recipes:
            raise ValueError(f"{biome_id} lists unknown growth recipe {name!r}; known: {', '.join(recipes)}.")
        _merge_into(out, {part: recipes[name].get(part, {}) for part in out})
    _merge_into(out, growth.get("adjust") or {})
    out["scatter"] = _tuples(out["scatter"])  # same shape as SLOT_RULES
    return out


def canonical_layer_bucket(role: str) -> str:
    """Normalize a biome-specific matrix layer role name to one of the 5 canonical ecology buckets."""
    low = str(role or "").lower()
    if "ground_cover_and_debris" in low or "scrub_grass" in low or "grass_tuft" in low:
        return "ground_cover"
    for bucket, tokens in ROLE_BUCKETS:
        if any(tok in low for tok in tokens):
            return bucket
    return "ground_cover"


def biome_layer_map(biome_id: str) -> dict[str, dict[str, Any]]:
    """Map canonical ecology bucket -> layer dict (merging rules conservatively if two share a bucket)."""
    rule = get_biome_rule(biome_id)
    out: dict[str, dict[str, Any]] = {}
    for layer in rule.get("layers") or []:
        role = str(layer.get("role") or "")
        bucket = canonical_layer_bucket(role)
        if bucket not in out or float(layer.get("density_per_100m2") or 0.0) > float(out[bucket].get("density_per_100m2") or 0.0):
            out[bucket] = dict(layer)
        # Preserve raw role lookup too so exact queries work seamlessly.
        if role:
            out.setdefault(role, dict(layer))
    return out


def biome_element_manifest(biome_id: str) -> dict[str, Any]:
    return dict(get_biome_rule(biome_id).get("element_manifest") or {})


def match_biome_id(spec_or_prompt: Any) -> str:
    """Resolve a BiomeSpec, dict, or natural-language prompt to the best-matching canonical biome_id."""
    valid = set(list_biome_ids())
    if isinstance(spec_or_prompt, str):
        text = spec_or_prompt.lower()
        groundcover = ""
        landform = ""
        water = ""
        archetypes: set[str] = set()
    else:
        data = spec_or_prompt.to_dict() if hasattr(spec_or_prompt, "to_dict") else dict(spec_or_prompt or {})
        explicit = str(data.get("biome_id") or "").strip().lower()
        if explicit in valid:
            return explicit
        text = " ".join(
            str(data.get(k) or "") for k in ("biome_name", "mood_summary", "art_direction_notes")
        ).lower()
        groundcover = str(data.get("groundcover_style") or "").upper()
        terrain = data.get("terrain") or {}
        landform = str(terrain.get("landform_type") or "").upper()
        water = str((data.get("atmosphere") or {}).get("water_type") or "").upper()
        archetypes = {str(p.get("archetype") or "").upper() for p in data.get("props") or [] if isinstance(p, dict)}
        for p in data.get("props") or []:
            if isinstance(p, dict) and p.get("name"):
                text += f" {str(p['name']).lower()}"

    scores: dict[str, float] = {bid: 0.0 for bid in valid}
    tokens = set(re.findall(r"[a-z]+", text))

    for bid, words in _BIOME_KEYWORDS.items():
        if bid not in scores:
            continue
        for w in words:
            if " " in w:
                if w in text:
                    scores[bid] += 4.5
            elif w in tokens:
                scores[bid] += 3.0

    # Structural priors from BiomeSpec fields when available
    if groundcover == "VOLCANIC_RUBBLE":
        scores["volcanic_highlands"] += 6.0
    elif groundcover == "SNOW_ICE_SHARDS":
        scores["alpine_tundra"] += 5.0
        scores["boreal_taiga"] += 2.0
    elif groundcover == "ARID_SCRUB_PEBBLES":
        scores["arid_desert"] += 5.5
        scores["mediterranean_chaparral"] += 1.5
    elif groundcover == "MEADOW_GRASS":
        scores["temperate_grassland_savanna"] += 4.5
    elif groundcover == "AUTUMN_LEAF_LITTER":
        scores["temperate_deciduous_forest"] += 4.5

    if landform == "COAST_ISLAND":
        scores["coastal_cliffs"] += 6.0
        if groundcover == "VOLCANIC_RUBBLE" or water == "LAVA":
            scores["volcanic_highlands"] += 2.5
    elif landform == "CRATER_CALDERA" or water == "LAVA":
        scores["volcanic_highlands"] += 6.5
    elif landform == "CANYON_PLATEAU" and groundcover == "ARID_SCRUB_PEBBLES":
        scores["arid_desert"] += 3.0
    elif landform == "RIDGE_PEAKS" and groundcover == "SNOW_ICE_SHARDS":
        scores["alpine_tundra"] += 3.0

    if "CONIFER_TREE" in archetypes and "BROADLEAF_TREE" not in archetypes:
        scores["temperate_conifer_forest"] += 2.5
        scores["boreal_taiga"] += 2.0
    elif "BROADLEAF_TREE" in archetypes and "CONIFER_TREE" not in archetypes:
        scores["temperate_deciduous_forest"] += 2.0

    best_id = max(list_biome_ids(), key=lambda bid: (scores.get(bid, 0.0), bid == DEFAULT_BIOME_ID))
    if scores.get(best_id, 0.0) <= 0.0:
        return DEFAULT_BIOME_ID
    return best_id


def density_per_100m2_to_per_m2(density_100m2: float) -> float:
    """Convert matrix `density_per_100m2` to Unreal PCG `points_per_squared_meter`."""
    return max(0.0, float(density_100m2)) / 100.0


def slope_deg_to_normal_z_range(slope_range_deg: tuple[float, float] | list[float]) -> tuple[float, float]:
    """Convert `[min_deg, max_deg]` slope bounds into ascending `(min_normal_z, max_normal_z)` cosines."""
    lo_deg = max(0.0, min(90.0, float(slope_range_deg[0])))
    hi_deg = max(lo_deg, min(90.0, float(slope_range_deg[1])))
    return (round(math.cos(math.radians(hi_deg)), 4), round(math.cos(math.radians(lo_deg)), 4))


def m_to_cm(val_m: float) -> float:
    return float(val_m) * 100.0


def cm_to_m(val_cm: float) -> float:
    return float(val_cm) / 100.0


def treeline_elevation_cm(
    mean_annual_temp_c: float,
    *,
    lapse_c_per_1000m: float = 6.5,
    isotherm_c: float = 6.7,
) -> float:
    """Estimated upper treeline altitude above sea level/tile base in cm (6.7 C growing-season isotherm)."""
    if lapse_c_per_1000m <= 0.0:
        return 0.0
    delta_c = float(mean_annual_temp_c) - float(isotherm_c)
    if delta_c <= 0.0:
        return 0.0
    return round((delta_c / float(lapse_c_per_1000m)) * 100000.0, 1)


def is_archetype_forbidden(text: str, biome_id: str) -> bool:
    """True when an asset name, title, or prop label matches a biome's forbidden_archetypes."""
    low = str(text or "").lower()
    if not low.strip():
        return False
    tokens = set(re.findall(r"[a-z0-9]+", low))
    manifest = biome_element_manifest(biome_id)
    for phrase in manifest.get("forbidden_archetypes") or ():
        parts = [p for p in str(phrase).lower().split("_") if p]
        if not parts:
            continue
        if len(parts) == 1:
            if parts[0] not in _SAFE_FORBIDDEN_WORDS and parts[0] in tokens:
                return True
        else:
            # Multi-word archetype like broadleaf_trees, tall_ferns, lush_moss, palm_trees
            specific = [p for p in parts if p not in _SAFE_FORBIDDEN_WORDS]
            if all(p in tokens for p in parts):
                return True
            if specific and len(specific) == 1 and len(parts) == 2 and parts[1] in {"tree", "trees", "forest"}:
                if specific[0] in tokens and (tokens & {"tree", "trees", "broadleaf", "oak", "maple", "beech", "palm", "cactus"}):
                    return True
            if len(specific) >= 2 and all(p in tokens for p in specific):
                return True
    return False


def normalize_season(season: str | None) -> str:
    """Normalize a season string to spring | summer | autumn | winter (default summer)."""
    clean = str(season or "").strip().lower()
    if clean == "fall":
        return "autumn"
    return clean if clean in VALID_SEASONS else DEFAULT_SEASON


def infer_season_from_text(text: str) -> str:
    """Infer a canonical season from natural-language prompt/name text, defaulting to summer."""
    tokens = set(re.findall(r"[a-z]+", str(text or "").lower()))
    if tokens & {"winter", "snow", "snowy", "blizzard", "frost", "frozen", "ice", "icy", "glacier", "glacial"}:
        return "winter"
    if tokens & {"autumn", "fall", "foliage", "amber", "crimson"}:
        return "autumn"
    if tokens & {"spring", "bloom", "blossom", "budding", "thaw"}:
        return "spring"
    return DEFAULT_SEASON


def get_seasonal_profile(biome_id: str) -> dict[str, Any]:
    """Return the seasonal_profile dict for biome_id from biome_rules_matrix.json."""
    rule = get_biome_rule(biome_id)
    return dict(rule.get("seasonal_profile") or {})


def resolve_season_modifiers(
    biome_id: str,
    season: str | None = None,
    *,
    base_wind_strength: float = 0.25,
    snow_floor_z_cm: float = -1000000.0,
) -> dict[str, Any]:
    """Resolve deterministic biome-gated season parameters for Global Foliage, Z-up Snow MPC, and PVE."""
    rule = get_biome_rule(biome_id)
    canonical_id = str(rule.get("id") or DEFAULT_BIOME_ID)
    norm_season = normalize_season(season)
    profile = dict(rule.get("seasonal_profile") or {})
    mode = str(profile.get("mode") or "four_season_deciduous")
    supports_snow = bool(profile.get("supports_snow", True))
    deciduous_leaf_drop = bool(profile.get("deciduous_leaf_drop", True))
    entry = dict((profile.get("seasons") or {}).get(norm_season) or {})

    snow_amount = float(entry.get("snow_amount", 0.0)) if supports_snow else 0.0
    snow_slope = float(entry.get("snow_slope_threshold", 0.72 if supports_snow else 0.99))
    wetness = max(0.0, min(1.0, float(entry.get("wetness", 0.15))))
    dust_amount = max(0.0, min(1.0, float(entry.get("dust_amount", 0.0))))
    foliage_density_mult = max(0.0, min(1.5, float(entry.get("foliage_density_mult", 1.0))))
    bare_winter = bool(entry.get("bare_winter_broadleaf", False)) and (norm_season == "winter") and (mode in {"four_season_deciduous", "four_season_boreal"})
    wind_mult = max(0.25, min(2.5, float(entry.get("wind_strength_mult", 1.0))))
    tint_raw = entry.get("foliage_tint_rgb") or [1.0, 1.0, 1.0]
    tint_rgb = [round(max(0.0, min(2.0, float(c))), 4) for c in list(tint_raw)[:3]]
    desat = max(0.0, min(1.0, float(entry.get("foliage_desaturation", 0.0))))
    palette_variant = str(entry.get("palette_variant") or norm_season)

    eff_wind = round(max(0.05, min(2.0, float(base_wind_strength) * wind_mult)), 4)
    return {
        "biome_id": canonical_id,
        "season": norm_season,
        "effective_season_mode": mode,
        "supports_snow": supports_snow,
        "deciduous_leaf_drop": deciduous_leaf_drop,
        "global_foliage": {
            "wind_strength": eff_wind,
            "wind_noise": round(max(0.1, min(1.5, 0.35 + eff_wind * 0.45)), 4),
            "wind_speed": round(max(0.2, min(2.5, 0.75 + eff_wind * 0.65)), 4),
            "foliage_tint_rgb": tint_rgb,
            "foliage_desaturation": round(desat, 4),
        },
        "snow_mpc": {
            "SnowAmount": round(max(0.0, min(1.0, snow_amount)), 4),
            "SnowSlopeThreshold": round(max(0.2, min(0.99, snow_slope)), 4),
            "SnowFloorZ": round(float(snow_floor_z_cm), 2),
            "Wetness": round(wetness, 4),
            "DustAmount": round(dust_amount, 4),
            "FoliageDesaturation": round(desat, 4),
            "SeasonFoliageTint": [*tint_rgb, 1.0],
        },
        "pve_modifiers": {
            "foliage_density_mult": round(foliage_density_mult, 4),
            "bare_winter_broadleaf": bare_winter,
            "palette_variant": palette_variant,
            "wind_lean_mult": round(wind_mult, 4),
        },
    }


def biome_prompt_constraints(biome_id: str, season: str | None = None) -> str:
    """Compact ecological and seasonal rule summary injected into LLM generation prompts."""
    rule = get_biome_rule(biome_id)
    cutoffs = (rule.get("terrain_and_blending") or {}).get("dominant_slope_cutoffs_deg") or {}
    manifest = rule.get("element_manifest") or {}
    water_types = [str(w.get("type")) for w in manifest.get("compatible_water") or [] if w.get("type")]
    s_mod = resolve_season_modifiers(biome_id, season)
    lines = [
        f"ECOLOGICAL RULES FOR `{rule['id']}` ({rule.get('display_name', rule['id'])}), season=`{s_mod['season']}` (mode=`{s_mod['effective_season_mode']}`):",
        f"- Slope cutoffs (deg): canopy_max={cutoffs.get('canopy_max', 28)}, "
        f"shrub_max={cutoffs.get('shrub_max', 35)}, grass_max={cutoffs.get('grass_max', 38)}, "
        f"bedrock_expose_min={cutoffs.get('bedrock_expose_min', 42)}.",
        f"- Seasonal gating: supports_snow={s_mod['supports_snow']}, snow_amount={s_mod['snow_mpc']['SnowAmount']}, "
        f"bare_winter_broadleaf={s_mod['pve_modifiers']['bare_winter_broadleaf']}, wetness={s_mod['snow_mpc']['Wetness']}.",
        f"- Allowed trees: {', '.join(manifest.get('allowed_trees') or ['none'])}.",
        f"- Allowed shrubs/flora: {', '.join((manifest.get('allowed_shrubs_and_flora') or [])[:8])}.",
        f"- Allowed rocks/materials: {', '.join((manifest.get('allowed_rocks_and_materials') or [])[:6])}.",
        f"- FORBIDDEN archetypes (never include): {', '.join(manifest.get('forbidden_archetypes') or ['none'])}.",
        f"- Compatible water: {', '.join(water_types) if water_types else 'NONE (keep water_type NONE unless oasis explicitly requested)'}.",
    ]
    return "\n".join(lines)

"""Strict data model, Gemini JSON schema, validation, and built-in presets for AI Biome Composer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

from .sky import clean_sky, sky_response_schema


NOISE_TYPES = (
    "FBM",
    "RIDGED_MULTIFRACTAL",
    "HYBRID_MULTIFRACTAL",
    "MULTIFRACTAL",
    "HETERO_TERRAIN",
)

LANDFORM_TYPES = (
    "VALLEY_RIVER",
    "BASIN_POND",
    "CANYON_PLATEAU",
    "CRATER_CALDERA",
    "RIDGE_PEAKS",
    "ROLLING_PLAINS",
    "COAST_ISLAND",
)

ROCK_GEOLOGIES = (
    "SEDIMENTARY_LAYERED",
    "VOLCANIC_BASALT",
    "GRANITE_ROUNDED",
    "SHARP_SLATE",
    "LIMESTONE_KARST",
)

GROUNDCOVER_STYLES = (
    "FOREST_MOSS_FERNS",
    "MEADOW_GRASS",
    "AUTUMN_LEAF_LITTER",
    "ARID_SCRUB_PEBBLES",
    "SNOW_ICE_SHARDS",
    "VOLCANIC_RUBBLE",
    "NONE",
)

PLACEMENT_RULES = (
    "OPEN",
    "SHORELINE",
    "NEAR_PRIMARY",
    "UNDER_CANOPY",
    "MOIST_HOLLOWS",
    "SINGLE_HERO",
)

SPLINE_ROLES = ("PATH", "RIVER", "RIDGE")
ZONE_ROLES = ("HERO_CLEARING", "DENSE_GROVE", "ROCK_CLUSTER")
CAMERA_STYLES = ("EYE_LEVEL", "LOW_ANGLE_HERO", "OVERLOOK")
LIGHTING_RELATIONS = ("SIDE_RAKING", "BACKLIT_RIM", "GOLDEN_CROSS", "FREE")

PROP_ARCHETYPES = (
    "BOULDER",
    "ROCK_SPIRE",
    "CONIFER_TREE",
    "BROADLEAF_TREE",
    "SHRUB",
    "RUIN_PILLAR",
    "DEAD_TREE",
    "ICE_CRYSTAL",
)

CROWN_SHAPES = (
    "BROADLEAF_DOME",
    "JAPANESE_MAPLE",
    "CONIFER_SPIRE",
    "WEEPING",
    "GNARLED_ANCIENT",
    "DEAD_SNAG",
)

WATER_TYPES = ("NONE", "WATER", "LAVA", "ICE")

SEASONS = ("spring", "summer", "autumn", "winter")

STYLE_MODES = ("PHOTOREAL", "STYLIZED")

PERFORMANCE_TIERS = ("FAST", "BALANCED", "CINEMATIC")

PERFORMANCE_BUDGETS: dict[str, dict[str, Any]] = {
    "FAST": {
        "viewport_subdivisions": 72,
        "render_subdivisions": 96,
        "viewport_subdiv_level": 1,
        "render_subdiv_level": 1,
        "viewport_density_factor": 0.45,
        "prop_variants": 2,
        "cycles_samples": 64,
        "adaptive_threshold": 0.03,
        "max_bounces": 6,
        "diffuse_bounces": 2,
        "glossy_bounces": 2,
        "volume_bounces": 0,
        "volume_step_rate": 3.0,
        "volume_preview_step_rate": 5.0,
    },
    "BALANCED": {
        "viewport_subdivisions": 96,
        "render_subdivisions": 100,
        "viewport_subdiv_level": 1,
        "render_subdiv_level": 2,
        "viewport_density_factor": 0.70,
        "prop_variants": 4,
        "cycles_samples": 128,
        "adaptive_threshold": 0.015,
        "max_bounces": 8,
        "diffuse_bounces": 3,
        "glossy_bounces": 3,
        "volume_bounces": 1,
        "volume_step_rate": 2.0,
        "volume_preview_step_rate": 4.0,
    },
    "CINEMATIC": {
        "viewport_subdivisions": 112,
        "render_subdivisions": 116,
        "viewport_subdiv_level": 1,
        "render_subdiv_level": 2,
        "viewport_density_factor": 0.90,
        "prop_variants": 5,
        "cycles_samples": 256,
        "adaptive_threshold": 0.008,
        "max_bounces": 10,
        "diffuse_bounces": 4,
        "glossy_bounces": 4,
        "volume_bounces": 2,
        "volume_step_rate": 1.25,
        "volume_preview_step_rate": 2.5,
    },
}


def get_performance_budget(tier: str) -> dict[str, Any]:
    return PERFORMANCE_BUDGETS.get((tier or "BALANCED").upper(), PERFORMANCE_BUDGETS["BALANCED"])


def _clamp(value: Any, low: float, high: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _clamp_color(value: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return (
            _clamp(value[0], 0.0, 1.0, default[0]),
            _clamp(value[1], 0.0, 1.0, default[1]),
            _clamp(value[2], 0.0, 1.0, default[2]),
        )
    return default


def _choose(value: Any, allowed: tuple[str, ...], default: str) -> str:
    if isinstance(value, str):
        upper = value.strip().upper()
        if upper in allowed:
            return upper
    return default


@dataclass
class TerrainSpec:
    size: float = 180.0
    subdivisions: int = 180
    height_scale: float = 30.0
    landform_type: str = "VALLEY_RIVER"
    noise_type: str = "RIDGED_MULTIFRACTAL"
    macro_scale: float = 0.014
    macro_detail: float = 7.0
    macro_roughness: float = 0.55
    macro_lacunarity: float = 2.1
    macro_distortion: float = 0.15
    detail_scale: float = 0.085
    detail_strength: float = 0.22
    terrace_steps: int = 0
    terrace_strength: float = 0.0
    valley_depth: float = 0.35
    erosion_strength: float = 0.65
    talus_angle_deg: float = 36.0
    rock_geology: str = "GRANITE_ROUNDED"
    rock_angularity: float = 0.60
    rock_stratification: float = 0.35
    seed: int = 42
    noise_version: int = 1  # 2: no visible grid. New biomes get 2; see terrain_heightfield.py

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TerrainSpec":
        d = data or {}
        return cls(
            size=_clamp(d.get("size"), 20.0, 400.0, 180.0),
            subdivisions=_clamp_int(d.get("subdivisions"), 48, 320, 180),
            height_scale=_clamp(d.get("height_scale"), 1.0, 80.0, 30.0),
            landform_type=_choose(d.get("landform_type"), LANDFORM_TYPES, "VALLEY_RIVER"),
            noise_type=_choose(d.get("noise_type"), NOISE_TYPES, "RIDGED_MULTIFRACTAL"),
            macro_scale=_clamp(d.get("macro_scale"), 0.003, 0.15, 0.014),
            macro_detail=_clamp(d.get("macro_detail"), 1.0, 12.0, 7.0),
            macro_roughness=_clamp(d.get("macro_roughness"), 0.1, 0.9, 0.55),
            macro_lacunarity=_clamp(d.get("macro_lacunarity"), 1.2, 3.5, 2.1),
            macro_distortion=_clamp(d.get("macro_distortion"), 0.0, 2.5, 0.15),
            detail_scale=_clamp(d.get("detail_scale"), 0.02, 0.5, 0.085),
            detail_strength=_clamp(d.get("detail_strength"), 0.0, 1.0, 0.22),
            terrace_steps=_clamp_int(d.get("terrace_steps"), 0, 24, 0),
            terrace_strength=_clamp(d.get("terrace_strength"), 0.0, 1.0, 0.0),
            valley_depth=_clamp(d.get("valley_depth"), -0.5, 1.0, 0.35),
            erosion_strength=_clamp(d.get("erosion_strength"), 0.0, 1.0, 0.65),
            talus_angle_deg=_clamp(d.get("talus_angle_deg"), 22.0, 52.0, 36.0),
            rock_geology=_choose(d.get("rock_geology"), ROCK_GEOLOGIES, "GRANITE_ROUNDED"),
            rock_angularity=_clamp(d.get("rock_angularity"), 0.15, 0.95, 0.60),
            rock_stratification=_clamp(d.get("rock_stratification"), 0.0, 1.0, 0.35),
            seed=_clamp_int(d.get("seed"), 0, 99999, 42),
            noise_version=_clamp_int(d.get("noise_version"), 1, 2, 1),
        )


@dataclass
class TerrainMaterialSpec:
    lowland_color: tuple[float, float, float] = (0.14, 0.18, 0.10)
    midland_color: tuple[float, float, float] = (0.24, 0.22, 0.17)
    cliff_color: tuple[float, float, float] = (0.12, 0.12, 0.13)
    peak_color: tuple[float, float, float] = (0.78, 0.80, 0.84)
    lowland_roughness: float = 0.72
    cliff_roughness: float = 0.85
    peak_roughness: float = 0.45
    cliff_slope_threshold: float = 0.68
    peak_height_ratio: float = 0.72
    bump_strength: float = 0.45

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TerrainMaterialSpec":
        d = data or {}
        return cls(
            lowland_color=_clamp_color(d.get("lowland_color"), (0.14, 0.18, 0.10)),
            midland_color=_clamp_color(d.get("midland_color"), (0.24, 0.22, 0.17)),
            cliff_color=_clamp_color(d.get("cliff_color"), (0.12, 0.12, 0.13)),
            peak_color=_clamp_color(d.get("peak_color"), (0.78, 0.80, 0.84)),
            lowland_roughness=_clamp(d.get("lowland_roughness"), 0.05, 1.0, 0.72),
            cliff_roughness=_clamp(d.get("cliff_roughness"), 0.05, 1.0, 0.85),
            peak_roughness=_clamp(d.get("peak_roughness"), 0.05, 1.0, 0.45),
            cliff_slope_threshold=_clamp(d.get("cliff_slope_threshold"), 0.2, 0.96, 0.68),
            peak_height_ratio=_clamp(d.get("peak_height_ratio"), 0.2, 0.98, 0.72),
            bump_strength=_clamp(d.get("bump_strength"), 0.0, 1.0, 0.45),
        )


@dataclass
class PropLayerSpec:
    name: str = "Boulders"
    archetype: str = "BOULDER"
    crown_shape: str = "BROADLEAF_DOME"
    polyhaven_model_id: str = ""
    scatter_order: int = 2
    placement_rule: str = "OPEN"
    collision_padding: float = 1.0
    thin_view_corridor: bool = False
    scale_with_terrain: bool = False
    min_water_clearance: float = 0.20
    density: float = 0.035
    min_distance: float = 2.5
    min_scale: float = 0.7
    max_scale: float = 2.2
    min_height_ratio: float = 0.0
    max_height_ratio: float = 0.85
    max_slope_deg: float = 42.0
    align_to_normal: float = 0.35
    primary_color: tuple[float, float, float] = (0.18, 0.18, 0.19)
    secondary_color: tuple[float, float, float] = (0.12, 0.22, 0.11)
    roughness: float = 0.82
    seed: int = 101

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, idx: int = 0) -> "PropLayerSpec":
        d = data or {}
        archetype = _choose(d.get("archetype"), PROP_ARCHETYPES, "BOULDER")
        if archetype == "CONIFER_TREE":
            def_crown = "CONIFER_SPIRE"
        elif archetype == "DEAD_TREE":
            def_crown = "DEAD_SNAG"
        else:
            def_crown = "BROADLEAF_DOME"
        crown_shape = _choose(d.get("crown_shape"), CROWN_SHAPES, def_crown)

        if archetype in {"BROADLEAF_TREE", "CONIFER_TREE", "DEAD_TREE"}:
            # Prototypes are now true mature forest height (10.5-15.5m): wide 0.55..1.25 scale variance mixes saplings + giants
            min_scale = _clamp(d.get("min_scale"), 0.40, 1.35, 0.58)
            max_scale = _clamp(d.get("max_scale"), min_scale, 1.55, max(min_scale * 1.45, 1.22))
        elif archetype == "RUIN_PILLAR":
            # Keep landmarks proportional (~3.5-5.8m) so mature 11-15m trees tower above ruins
            min_scale = _clamp(d.get("min_scale"), 0.55, 1.15, 0.80)
            max_scale = _clamp(d.get("max_scale"), min_scale, 1.25, max(min_scale * 1.2, 1.15))
        elif archetype == "SHRUB":
            # Woody mid-story shrubs (0.8-1.8m physical height) bridging ankle groundcover and tall canopy trees
            min_scale = _clamp(d.get("min_scale"), 0.45, 1.35, 0.78)
            max_scale = _clamp(d.get("max_scale"), min_scale, 1.65, max(min_scale * 1.35, 1.22))
        else:
            min_scale = _clamp(d.get("min_scale"), 0.15, 8.0, 0.7)
            max_scale = _clamp(d.get("max_scale"), min_scale, 12.0, max(min_scale * 1.6, 1.5))

        min_h = _clamp(d.get("min_height_ratio"), 0.0, 0.95, 0.0)
        max_h = _clamp(d.get("max_height_ratio"), min_h + 0.05, 1.0, max(min_h + 0.2, 0.85))
        raw_name = str(d.get("name") or f"{archetype.title()}_{idx + 1}").strip()[:40]
        raw_model_id = str(d.get("polyhaven_model_id") or "").strip()[:64]

        # Backwards-compatible defaults for older .blend JSON lacking spatial/ecological scatter fields
        if archetype in {"RUIN_PILLAR", "ROCK_SPIRE", "BOULDER", "ICE_CRYSTAL"}:
            def_order, def_rule, def_pad, def_thin, def_env, def_wclear = 1, "OPEN", 1.15, False, False, 0.40
        elif archetype in {"BROADLEAF_TREE", "CONIFER_TREE", "DEAD_TREE"}:
            def_order, def_rule, def_pad, def_thin, def_env, def_wclear = 2, "OPEN", 1.35, True, True, 0.20
        else:
            def_order, def_rule, def_pad, def_thin, def_env, def_wclear = 3, "UNDER_CANOPY", 0.9, False, True, 0.18

        scatter_order = _clamp_int(d.get("scatter_order"), 1, 3, def_order) if d.get("scatter_order") is not None else def_order
        placement_rule = _choose(d.get("placement_rule"), PLACEMENT_RULES, def_rule)
        collision_padding = _clamp(d.get("collision_padding"), 0.2, 3.0, def_pad) if d.get("collision_padding") is not None else def_pad
        thin_corridor = bool(d["thin_view_corridor"]) if "thin_view_corridor" in d and d["thin_view_corridor"] is not None else def_thin
        scale_terrain = bool(d["scale_with_terrain"]) if "scale_with_terrain" in d and d["scale_with_terrain"] is not None else def_env
        min_wclear = _clamp(d.get("min_water_clearance"), -2.0, 10.0, def_wclear) if d.get("min_water_clearance") is not None else def_wclear

        return cls(
            name=raw_name or f"Layer_{idx + 1}",
            archetype=archetype,
            crown_shape=crown_shape,
            polyhaven_model_id=raw_model_id,
            scatter_order=scatter_order,
            placement_rule=placement_rule,
            collision_padding=collision_padding,
            thin_view_corridor=thin_corridor,
            scale_with_terrain=scale_terrain,
            min_water_clearance=min_wclear,
            density=_clamp(d.get("density"), 0.001, 0.25, 0.035),
            min_distance=_clamp(d.get("min_distance"), 0.5, 25.0, 2.5),
            min_scale=min_scale,
            max_scale=max_scale,
            min_height_ratio=min_h,
            max_height_ratio=max_h,
            max_slope_deg=_clamp(d.get("max_slope_deg"), 5.0, 85.0, 42.0),
            align_to_normal=_clamp(d.get("align_to_normal"), 0.0, 1.0, 0.35),
            primary_color=_clamp_color(d.get("primary_color"), (0.18, 0.18, 0.19)),
            secondary_color=_clamp_color(d.get("secondary_color"), (0.12, 0.22, 0.11)),
            roughness=_clamp(d.get("roughness"), 0.05, 1.0, 0.82),
            seed=_clamp_int(d.get("seed"), 0, 99999, 101 + idx * 37),
        )


@dataclass
class PolyHavenAssetsSpec:
    lowland_texture_id: str = ""
    cliff_texture_id: str = ""
    rock_texture_id: str = ""
    peak_texture_id: str = ""
    bark_texture_id: str = ""
    ruin_texture_id: str = ""
    groundcover_model_ids: list[str] = field(default_factory=list)
    hdri_id: str = ""
    hdri_rotation_deg: float = 0.0
    hdri_strength: float = 1.0
    ground_tile_meters: float = 6.5
    cliff_tile_meters: float = 10.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PolyHavenAssetsSpec":
        d = data or {}
        raw_gc_models = d.get("groundcover_model_ids")
        gc_models: list[str] = []
        if isinstance(raw_gc_models, list):
            for item in raw_gc_models[:3]:
                mid = str(item or "").strip()[:64]
                if mid and mid not in gc_models:
                    gc_models.append(mid)
        return cls(
            lowland_texture_id=str(d.get("lowland_texture_id") or "").strip()[:64],
            cliff_texture_id=str(d.get("cliff_texture_id") or "").strip()[:64],
            rock_texture_id=str(d.get("rock_texture_id") or "").strip()[:64],
            peak_texture_id=str(d.get("peak_texture_id") or "").strip()[:64],
            bark_texture_id=str(d.get("bark_texture_id") or "").strip()[:64],
            ruin_texture_id=str(d.get("ruin_texture_id") or "").strip()[:64],
            groundcover_model_ids=gc_models,
            hdri_id=str(d.get("hdri_id") or "").strip()[:64],
            hdri_rotation_deg=_clamp(d.get("hdri_rotation_deg"), 0.0, 360.0, 0.0),
            hdri_strength=_clamp(d.get("hdri_strength"), 0.1, 4.0, 1.0),
            ground_tile_meters=_clamp(d.get("ground_tile_meters"), 1.5, 40.0, 6.5),
            cliff_tile_meters=_clamp(d.get("cliff_tile_meters"), 2.0, 60.0, 10.0),
        )


@dataclass
class CameraPresetSpec:
    label: str = "Valley Overlook"
    location: tuple[float, float, float] = (0.0, -40.0, 4.0)
    rotation_euler: tuple[float, float, float] = (1.48, 0.0, 0.0)
    lens: float = 38.0
    focus_distance: float = 28.0
    score: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CameraPresetSpec":
        d = data or {}
        raw_loc = d.get("location")
        loc = (
            (_clamp(raw_loc[0], -2000.0, 2000.0, 0.0), _clamp(raw_loc[1], -2000.0, 2000.0, -40.0), _clamp(raw_loc[2], -500.0, 2000.0, 4.0))
            if isinstance(raw_loc, (list, tuple)) and len(raw_loc) >= 3
            else (0.0, -40.0, 4.0)
        )
        raw_rot = d.get("rotation_euler")
        rot = (
            (_clamp(raw_rot[0], -6.3, 6.3, 1.48), _clamp(raw_rot[1], -6.3, 6.3, 0.0), _clamp(raw_rot[2], -6.3, 6.3, 0.0))
            if isinstance(raw_rot, (list, tuple)) and len(raw_rot) >= 3
            else (1.48, 0.0, 0.0)
        )
        return cls(
            label=str(d.get("label") or "Hero View").strip()[:48],
            location=loc,
            rotation_euler=rot,
            lens=_clamp(d.get("lens"), 18.0, 85.0, 38.0),
            focus_distance=_clamp(d.get("focus_distance"), 3.0, 200.0, 28.0),
            score=_clamp(d.get("score"), -1e7, 1e7, 0.0),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "location": [round(v, 4) for v in self.location],
            "rotation_euler": [round(v, 5) for v in self.rotation_euler],
            "lens": round(self.lens, 2),
            "focus_distance": round(self.focus_distance, 3),
            "score": round(self.score, 2),
        }


@dataclass
class VisionCritiqueSpec:
    critique_summary: str = "Refined lighting, texture scale, and prop balance."
    texture_scale_multiplier: float = 1.0
    hdri_rotation_deg: float | None = None
    hdri_strength: float | None = None
    sun_elevation_deg: float | None = None
    sun_rotation_deg: float | None = None
    exposure: float | None = None
    fog_density: float | None = None
    water_level_ratio: float | None = None
    prop_density_multiplier: float = 1.0
    prop_scale_multiplier: float = 1.0
    camera_height_delta: float = 0.0
    camera_pitch_delta_deg: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "VisionCritiqueSpec":
        d = data or {}
        def _opt_clamp(key: str, low: float, high: float) -> float | None:
            if d.get(key) is None:
                return None
            return _clamp(d.get(key), low, high, (low + high) * 0.5)

        return cls(
            critique_summary=str(d.get("critique_summary") or "Applied visual polish.").strip()[:280],
            texture_scale_multiplier=_clamp(d.get("texture_scale_multiplier"), 0.4, 2.5, 1.0),
            hdri_rotation_deg=_opt_clamp("hdri_rotation_deg", 0.0, 360.0),
            hdri_strength=_opt_clamp("hdri_strength", 0.15, 3.5),
            sun_elevation_deg=_opt_clamp("sun_elevation_deg", -3.0, 80.0),
            sun_rotation_deg=_opt_clamp("sun_rotation_deg", 0.0, 360.0),
            exposure=_opt_clamp("exposure", -3.0, 2.5),
            fog_density=_opt_clamp("fog_density", 0.0, 0.04),
            water_level_ratio=_opt_clamp("water_level_ratio", 0.03, 0.55),
            prop_density_multiplier=_clamp(d.get("prop_density_multiplier"), 0.35, 2.2, 1.0),
            prop_scale_multiplier=_clamp(d.get("prop_scale_multiplier"), 0.55, 1.8, 1.0),
            camera_height_delta=_clamp(d.get("camera_height_delta"), -8.0, 15.0, 0.0),
            camera_pitch_delta_deg=_clamp(d.get("camera_pitch_delta_deg"), -20.0, 20.0, 0.0),
        )


@dataclass
class AtmosphereSpec:
    sun_elevation_deg: float = 12.0
    sun_rotation_deg: float = 55.0
    sun_intensity: float = 1.0
    world_strength: float = 0.85
    air_density: float = 1.2
    dust_density: float = 1.6
    ozone_density: float = 1.4
    altitude_m: float = 350.0
    sky_tint: tuple[float, float, float] = (1.0, 0.95, 0.90)
    fog_enabled: bool = True
    fog_density: float = 0.008
    fog_color: tuple[float, float, float] = (0.72, 0.78, 0.86)
    fog_anisotropy: float = 0.55
    fog_height_falloff: float = 0.65
    cloud_gobo_enabled: bool = True
    cloud_gobo_coverage: float = 0.45
    water_type: str = "NONE"
    water_level_ratio: float = 0.22
    water_color: tuple[float, float, float] = (0.04, 0.16, 0.20)
    exposure: float = -0.35

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AtmosphereSpec":
        d = data or {}
        return cls(
            sun_elevation_deg=_clamp(d.get("sun_elevation_deg"), -5.0, 85.0, 12.0),
            sun_rotation_deg=_clamp(d.get("sun_rotation_deg"), 0.0, 360.0, 55.0),
            sun_intensity=_clamp(d.get("sun_intensity"), 0.05, 5.0, 1.0),
            world_strength=_clamp(d.get("world_strength"), 0.05, 3.0, 0.85),
            air_density=_clamp(d.get("air_density"), 0.0, 10.0, 1.2),
            dust_density=_clamp(d.get("dust_density"), 0.0, 10.0, 1.6),
            ozone_density=_clamp(d.get("ozone_density"), 0.0, 10.0, 1.4),
            altitude_m=_clamp(d.get("altitude_m"), 0.0, 8000.0, 350.0),
            sky_tint=_clamp_color(d.get("sky_tint"), (1.0, 0.95, 0.90)),
            fog_enabled=bool(d.get("fog_enabled", True)),
            fog_density=_clamp(d.get("fog_density"), 0.0, 0.08, 0.008),
            fog_color=_clamp_color(d.get("fog_color"), (0.72, 0.78, 0.86)),
            fog_anisotropy=_clamp(d.get("fog_anisotropy"), -0.2, 0.9, 0.55),
            fog_height_falloff=_clamp(d.get("fog_height_falloff"), 0.1, 1.0, 0.65),
            cloud_gobo_enabled=bool(d.get("cloud_gobo_enabled", True)),
            cloud_gobo_coverage=_clamp(d.get("cloud_gobo_coverage"), 0.1, 0.85, 0.45),
            water_type=_choose(d.get("water_type"), WATER_TYPES, "NONE"),
            water_level_ratio=_clamp(d.get("water_level_ratio"), 0.0, 0.60, 0.22),
            water_color=_clamp_color(d.get("water_color"), (0.04, 0.16, 0.20)),
            exposure=_clamp(d.get("exposure"), -4.0, 4.0, -0.35),
        )


@dataclass
class SplineSpec:
    role: str = "PATH"
    points_xy: list[tuple[float, float]] = field(default_factory=list)
    width_m: float = 3.5
    carve_depth: float = 0.35

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SplineSpec":
        d = data or {}
        raw_pts = d.get("points_xy")
        pts: list[tuple[float, float]] = []
        if isinstance(raw_pts, (list, tuple)):
            for pt in raw_pts[:6]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    pts.append((
                        _clamp(pt[0], -0.95, 0.95, 0.0),
                        _clamp(pt[1], -0.95, 0.95, 0.0),
                    ))
        return cls(
            role=_choose(d.get("role"), SPLINE_ROLES, "PATH"),
            points_xy=pts,
            width_m=_clamp(d.get("width_m"), 1.5, 18.0, 3.5),
            carve_depth=_clamp(d.get("carve_depth"), -2.0, 4.0, 0.35),
        )


@dataclass
class ZoneSpec:
    role: str = "HERO_CLEARING"
    center_xy: tuple[float, float] = (0.0, 0.0)
    radius_m: float = 12.0
    flatten_strength: float = 0.65

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ZoneSpec":
        d = data or {}
        raw_c = d.get("center_xy")
        center = (
            (_clamp(raw_c[0], -0.75, 0.75, 0.0), _clamp(raw_c[1], -0.75, 0.75, 0.0))
            if isinstance(raw_c, (list, tuple)) and len(raw_c) >= 2
            else (0.0, 0.0)
        )
        return cls(
            role=_choose(d.get("role"), ZONE_ROLES, "HERO_CLEARING"),
            center_xy=center,
            radius_m=_clamp(d.get("radius_m"), 4.0, 35.0, 12.0),
            flatten_strength=_clamp(d.get("flatten_strength"), 0.0, 1.0, 0.65),
        )


@dataclass
class CompositionSpec:
    focal_point_xy: tuple[float, float] = (0.0, 0.0)
    camera_approach_xy: tuple[float, float] = (0.0, -0.55)
    camera_style: str = "EYE_LEVEL"
    lighting_relation: str = "SIDE_RAKING"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CompositionSpec":
        d = data or {}
        raw_f = d.get("focal_point_xy")
        focal = (
            (_clamp(raw_f[0], -0.75, 0.75, 0.0), _clamp(raw_f[1], -0.75, 0.75, 0.0))
            if isinstance(raw_f, (list, tuple)) and len(raw_f) >= 2
            else (0.0, 0.0)
        )
        raw_a = d.get("camera_approach_xy")
        approach = (
            (_clamp(raw_a[0], -0.85, 0.85, 0.0), _clamp(raw_a[1], -0.85, 0.85, -0.55))
            if isinstance(raw_a, (list, tuple)) and len(raw_a) >= 2
            else (0.0, -0.55)
        )
        return cls(
            focal_point_xy=focal,
            camera_approach_xy=approach,
            camera_style=_choose(d.get("camera_style"), CAMERA_STYLES, "EYE_LEVEL"),
            lighting_relation=_choose(d.get("lighting_relation"), LIGHTING_RELATIONS, "SIDE_RAKING"),
        )


@dataclass
class SurfaceStorySpec:
    """Shared micro-environment story: wind lean, patchy dryness, decay, and shaded moisture."""

    wind_direction_deg: float = 45.0
    wind_strength: float = 0.25
    patch_dryness: float = 0.30
    decay_ratio: float = 0.35
    moisture_bias: float = 0.45

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SurfaceStorySpec":
        d = data or {}
        raw_dir = d.get("wind_direction_deg")
        try:
            wind_dir = float(raw_dir) % 360.0 if raw_dir is not None else 45.0
        except (TypeError, ValueError):
            wind_dir = 45.0
        return cls(
            wind_direction_deg=wind_dir,
            wind_strength=_clamp(d.get("wind_strength"), 0.0, 1.0, 0.25),
            patch_dryness=_clamp(d.get("patch_dryness"), 0.0, 1.0, 0.30),
            decay_ratio=_clamp(d.get("decay_ratio"), 0.0, 1.0, 0.35),
            moisture_bias=_clamp(d.get("moisture_bias"), 0.0, 1.0, 0.45),
        )


@dataclass
class BiomeSpec:
    biome_name: str = "Procedural Biome"
    biome_id: str = ""
    season: str = "summer"
    mood_summary: str = "Atmospheric procedural environment."
    art_direction_notes: str = ""
    style_mode: str = "PHOTOREAL"
    groundcover_style: str = "FOREST_MOSS_FERNS"
    cinematography_preset: str = ""
    terrain: TerrainSpec = field(default_factory=TerrainSpec)
    material: TerrainMaterialSpec = field(default_factory=TerrainMaterialSpec)
    props: list[PropLayerSpec] = field(default_factory=list)
    atmosphere: AtmosphereSpec = field(default_factory=AtmosphereSpec)
    assets: PolyHavenAssetsSpec = field(default_factory=PolyHavenAssetsSpec)
    splines: list[SplineSpec] = field(default_factory=list)
    zones: list[ZoneSpec] = field(default_factory=list)
    composition: CompositionSpec = field(default_factory=CompositionSpec)
    surface_story: SurfaceStorySpec = field(default_factory=SurfaceStorySpec)
    camera_focal_length: float = 35.0
    sky: dict[str, float] = field(default_factory=dict)  # core/sky.py; empty means "derive it from the atmosphere"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "BiomeSpec":
        d = data or {}
        raw_props = d.get("props")
        props_list: list[PropLayerSpec] = []
        if isinstance(raw_props, list):
            for idx, item in enumerate(raw_props[:4]):
                if isinstance(item, dict):
                    props_list.append(PropLayerSpec.from_dict(item, idx=idx))
        raw_splines = d.get("splines")
        splines_list: list[SplineSpec] = []
        if isinstance(raw_splines, list):
            for item in raw_splines[:2]:
                if isinstance(item, dict):
                    splines_list.append(SplineSpec.from_dict(item))
        raw_zones = d.get("zones")
        zones_list: list[ZoneSpec] = []
        if isinstance(raw_zones, list):
            for item in raw_zones[:2]:
                if isinstance(item, dict):
                    zones_list.append(ZoneSpec.from_dict(item))
        biome_name = str(d.get("biome_name") or "AI Biome").strip()[:48]
        biome_id = str(d.get("biome_id") or "").strip()[:64]
        raw_season = str(d.get("season") or "").strip().lower()
        season = raw_season if raw_season in SEASONS else "summer"
        mood_summary = str(d.get("mood_summary") or "").strip()[:240]
        art_notes = str(d.get("art_direction_notes") or "").strip()[:420]
        cine_preset = str(d.get("cinematography_preset") or "").strip()[:48]
        return cls(
            biome_name=biome_name or "AI Biome",
            biome_id=biome_id,
            season=season,
            mood_summary=mood_summary,
            art_direction_notes=art_notes,
            style_mode=_choose(d.get("style_mode"), STYLE_MODES, "PHOTOREAL"),
            groundcover_style=_choose(d.get("groundcover_style"), GROUNDCOVER_STYLES, "FOREST_MOSS_FERNS"),
            cinematography_preset=cine_preset,
            terrain=TerrainSpec.from_dict(d.get("terrain")),
            material=TerrainMaterialSpec.from_dict(d.get("material")),
            props=props_list,
            atmosphere=AtmosphereSpec.from_dict(d.get("atmosphere")),
            assets=PolyHavenAssetsSpec.from_dict(d.get("assets")),
            splines=splines_list,
            zones=zones_list,
            composition=CompositionSpec.from_dict(d.get("composition")),
            surface_story=SurfaceStorySpec.from_dict(d.get("surface_story")),
            camera_focal_length=_clamp(d.get("camera_focal_length"), 18.0, 85.0, 35.0),
            sky=clean_sky(d["sky"]) if isinstance(d.get("sky"), dict) and d["sky"] else {},
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _rgb_schema(description: str) -> dict[str, Any]:
    return {
        "type": "ARRAY",
        "description": description + " Linear sRGB array of 3 floats [r, g, b] in range 0.0..1.0.",
        "items": {"type": "NUMBER"},
    }


def get_biome_response_schema() -> dict[str, Any]:
    """OpenAPI-style JSON schema accepted by Gemini REST generationConfig.responseSchema."""
    return {
        "type": "OBJECT",
        "properties": {
            "biome_name": {
                "type": "STRING",
                "description": "Short 2-4 word evocative title for this environment.",
            },
            "biome_id": {
                "type": "STRING",
                "description": "Canonical ecological biome ID from biome_rules_matrix.json (e.g. temperate_deciduous_forest, temperate_conifer_forest, boreal_taiga, tropical_rainforest, alpine_tundra, arid_desert, temperate_grassland_savanna, mediterranean_chaparral, coastal_cliffs, volcanic_highlands).",
            },
            "season": {
                "type": "STRING",
                "enum": list(SEASONS),
                "description": "Seasonal modifier (spring, summer, autumn, winter); gated deterministically by biome seasonal_profile.",
            },
            "cinematography_preset": {
                "type": "STRING",
                "description": "Optional full-frame lens preset hint (grounded_wide_establishing, low_hero_reveal, cinematic_aerial_standard, compressed_telephoto_vista).",
            },
            "mood_summary": {
                "type": "STRING",
                "description": "One concise sentence describing the terrain silhouette, props, and lighting.",
            },
            "art_direction_notes": {
                "type": "STRING",
                "description": "Brief 1-2 sentence artist/geologist sanity check verifying landform geology, biome-accurate palette & groundcover, prop placement & scale, water/surface balance (if present), and atmospheric lighting contrast.",
            },
            "camera_focal_length": {
                "type": "NUMBER",
                "description": "Camera lens focal length in mm (20-28 for wide sweeping vistas, 35-45 for natural eye-level framing, 55-75 for telephoto compression).",
            },
            "groundcover_style": {
                "type": "STRING",
                "enum": list(GROUNDCOVER_STYLES),
                "description": "Biome-appropriate Tier 4 groundcover style matching the floor (FOREST_MOSS_FERNS, MEADOW_GRASS, AUTUMN_LEAF_LITTER, ARID_SCRUB_PEBBLES, SNOW_ICE_SHARDS, VOLCANIC_RUBBLE, NONE).",
            },
            "terrain": {
                "type": "OBJECT",
                "properties": {
                    "size": {"type": "NUMBER", "description": "Terrain width/depth in meters (160-220 for monumental real-world scale)."},
                    "subdivisions": {"type": "INTEGER", "description": "Grid resolution (140-220)."},
                    "height_scale": {"type": "NUMBER", "description": "Max terrain relief height in meters (24-42 for realistic hills/valleys)."},
                    "landform_type": {
                        "type": "STRING",
                        "enum": list(LANDFORM_TYPES),
                        "description": "Macro terrain topology: VALLEY_RIVER (meandering river valley), BASIN_POND (enclosed pond/lake basin), CANYON_PLATEAU (steep canyon & mesas), CRATER_CALDERA (volcanic crater rim), RIDGE_PEAKS (dramatic alpine ridges), ROLLING_PLAINS (dunes/hills/meadows), COAST_ISLAND (coastal headland/island).",
                    },
                    "noise_type": {
                        "type": "STRING",
                        "enum": list(NOISE_TYPES),
                        "description": "RIDGED_MULTIFRACTAL for alpine/canyons, FBM for hills/dunes, HYBRID_MULTIFRACTAL for craggy rocks, HETERO_TERRAIN for eroded valleys.",
                    },
                    "macro_scale": {"type": "NUMBER", "description": "Primary landmass frequency (0.008-0.045)."},
                    "macro_detail": {"type": "NUMBER", "description": "Octave detail (4.0-10.0)."},
                    "macro_roughness": {"type": "NUMBER", "description": "Fractal roughness (0.35-0.75)."},
                    "macro_lacunarity": {"type": "NUMBER", "description": "Octave lacunarity (1.8-2.6)."},
                    "macro_distortion": {"type": "NUMBER", "description": "Domain warping (0.0-1.2; higher for dunes/volcanic flows)."},
                    "detail_scale": {"type": "NUMBER", "description": "Secondary micro-relief frequency (0.05-0.25)."},
                    "detail_strength": {"type": "NUMBER", "description": "Secondary relief blend strength (0.05-0.45)."},
                    "terrace_steps": {"type": "INTEGER", "description": "Number of geological strata steps (0 for smooth, 5-14 for canyons/mesas/basalt)."},
                    "terrace_strength": {"type": "NUMBER", "description": "Blend weight of geological terracing (0.0-0.85)."},
                    "valley_depth": {"type": "NUMBER", "description": "Central valley/basin carving (-0.2 for central peak/island, 0.2-0.75 for valley/canyon/lake basin)."},
                    "erosion_strength": {"type": "NUMBER", "description": "Hydraulic & thermal erosion intensity 0.0..1.0 (0.75-0.95 for carved canyons/alpine ridges, 0.50-0.70 for river valleys/calderas, 0.20-0.40 for soft meadows/dunes)."},
                    "talus_angle_deg": {"type": "NUMBER", "description": "Thermal scree/talus repose angle in degrees 22..52 (38-46 for steep bedrock cliffs, 26-33 for loose sand dunes/scree hills)."},
                    "rock_geology": {
                        "type": "STRING",
                        "enum": list(ROCK_GEOLOGIES),
                        "description": "Primary rock cleavage geology for procedural boulders/spires/stones: SEDIMENTARY_LAYERED (canyons/mesas/deserts), VOLCANIC_BASALT (calderas/lava), SHARP_SLATE (glaciated alpine peaks), GRANITE_ROUNDED (river valleys/forests/coasts), LIMESTONE_KARST (weathered outcrops/cliffs).",
                    },
                    "rock_angularity": {"type": "NUMBER", "description": "Rock edge sharpness 0.15..0.95 (0.15-0.35 smooth water-worn boulders, 0.50-0.70 natural craggy rock, 0.80-0.95 razor-fractured basalt/slate)."},
                    "rock_stratification": {"type": "NUMBER", "description": "Horizontal sedimentary bedding/ledge strength 0.0..1.0 (0.0 massive monolithic rock, 0.6-1.0 heavy horizontal canyon/mesa strata)."},
                    "seed": {"type": "INTEGER", "description": "Random seed offset."},
                },
                "required": [
                    "size",
                    "height_scale",
                    "landform_type",
                    "noise_type",
                    "macro_scale",
                    "macro_roughness",
                    "terrace_steps",
                    "terrace_strength",
                    "valley_depth",
                ],
            },
            "material": {
                "type": "OBJECT",
                "properties": {
                    "lowland_color": _rgb_schema("Valley floor / lowland ground albedo."),
                    "midland_color": _rgb_schema("Mid-elevation slope albedo."),
                    "cliff_color": _rgb_schema("Steep exposed cliff rock albedo."),
                    "peak_color": _rgb_schema("Highest peak / crest / snow / ash albedo."),
                    "lowland_roughness": {"type": "NUMBER"},
                    "cliff_roughness": {"type": "NUMBER"},
                    "peak_roughness": {"type": "NUMBER"},
                    "cliff_slope_threshold": {
                        "type": "NUMBER",
                        "description": "Normal.Z threshold below which cliff rock appears (0.55-0.85).",
                    },
                    "peak_height_ratio": {
                        "type": "NUMBER",
                        "description": "Normalized height 0..1 where peak material begins (0.55-0.92).",
                    },
                    "bump_strength": {"type": "NUMBER", "description": "Micro surface bump 0.1-0.8."},
                },
                "required": [
                    "lowland_color",
                    "midland_color",
                    "cliff_color",
                    "peak_color",
                    "cliff_slope_threshold",
                    "peak_height_ratio",
                ],
            },
            "props": {
                "type": "ARRAY",
                "description": "1 to 4 procedural/scanned scatter prop layers suited to this biome.",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "name": {"type": "STRING"},
                        "archetype": {"type": "STRING", "enum": list(PROP_ARCHETYPES)},
                        "crown_shape": {
                            "type": "STRING",
                            "enum": list(CROWN_SHAPES),
                            "description": "Tree species crown silhouette for Space Colonization tree layers: BROADLEAF_DOME (oak/beech/birch), JAPANESE_MAPLE (layered umbrella boughs), CONIFER_SPIRE (spruce/fir), WEEPING (willow), GNARLED_ANCIENT (twisted ancient tree), DEAD_SNAG (leafless skeletal tree).",
                        },
                        "polyhaven_model_id": {
                            "type": "STRING",
                            "description": "Exact model ID from the provided Poly Haven 3D models shortlist if a real scanned rock/fern/bush/log matches this layer; leave empty string '' for hero trees or when no shortlist model fits.",
                        },
                        "scatter_order": {
                            "type": "INTEGER",
                            "description": "Ecological priority: 1=primary landmarks/ruins/boulders, 2=main canopy trees/mid-scale, 3=understory shrubs/detail.",
                        },
                        "placement_rule": {
                            "type": "STRING",
                            "enum": list(PLACEMENT_RULES),
                            "description": "Spatial placement affinity: OPEN (dry terrain), SHORELINE (waterline band), NEAR_PRIMARY (clustered 0.8-4m around order-1 landmarks), UNDER_CANOPY (biased toward tree shade & moisture), MOIST_HOLLOWS (concave drainage gullies).",
                        },
                        "collision_padding": {
                            "type": "NUMBER",
                            "description": "Multiplier on measured prop footprint radius for downstream anti-overlap clearance (0.5-2.0; 1.0 default).",
                        },
                        "thin_view_corridor": {
                            "type": "BOOLEAN",
                            "description": "True for dense tall canopy trees so the main camera sightline stays framed instead of blocked.",
                        },
                        "scale_with_terrain": {
                            "type": "BOOLEAN",
                            "description": "True for vegetation that grows larger in fertile lowlands and stunted on high steep ridges.",
                        },
                        "min_water_clearance": {
                            "type": "NUMBER",
                            "description": "Minimum height in meters above water_level_z (0.4+ for dry landmarks/ruins, 0.2 for trees, -0.2 for shoreline rocks).",
                        },
                        "density": {"type": "NUMBER", "description": "Scatter density 0.005-0.08."},
                        "min_distance": {"type": "NUMBER", "description": "Poisson minimum spacing in meters (1.5-10.0)."},
                        "min_scale": {"type": "NUMBER"},
                        "max_scale": {"type": "NUMBER"},
                        "min_height_ratio": {"type": "NUMBER", "description": "Min normalized elevation 0..1."},
                        "max_height_ratio": {"type": "NUMBER", "description": "Max normalized elevation 0..1."},
                        "max_slope_deg": {"type": "NUMBER", "description": "Maximum terrain slope in degrees (15-65; <=25 for upright ruins)."},
                        "align_to_normal": {"type": "NUMBER", "description": "0.0-0.06 for upright pillars/trees, 0.4-0.9 for boulders/shrubs."},
                        "primary_color": _rgb_schema("Main stone/trunk/crystal albedo."),
                        "secondary_color": _rgb_schema("Foliage/moss/accent albedo."),
                        "roughness": {"type": "NUMBER"},
                        "seed": {"type": "INTEGER"},
                    },
                    "required": [
                        "name",
                        "archetype",
                        "scatter_order",
                        "placement_rule",
                        "density",
                        "min_distance",
                        "min_scale",
                        "max_scale",
                        "min_height_ratio",
                        "max_height_ratio",
                        "max_slope_deg",
                        "align_to_normal",
                        "primary_color",
                        "secondary_color",
                    ],
                },
            },
            "atmosphere": get_atmosphere_response_schema(),
            "sky": sky_response_schema(),
            "assets": {
                "type": "OBJECT",
                "description": "Exact Poly Haven CC0 asset IDs selected strictly from the provided candidate lists (or empty string if none provided).",
                "properties": {
                    "lowland_texture_id": {"type": "STRING", "description": "Exact ID from ground_textures shortlist."},
                    "cliff_texture_id": {"type": "STRING", "description": "Exact ID from cliff_textures shortlist."},
                    "rock_texture_id": {"type": "STRING", "description": "Optional exact ID from cliff_textures shortlist for standalone boulders/spires (supports Poly Haven and 'acg:' ambientCG IDs; leave empty '' to reuse cliff_texture_id)."},
                    "peak_texture_id": {"type": "STRING", "description": "Optional exact ID from ground_textures or cliff_textures for peaks/snow."},
                    "bark_texture_id": {"type": "STRING", "description": "Exact ID from bark_textures shortlist for tree trunks/wood (leave empty '' if biome has no trees/wood)."},
                    "ruin_texture_id": {"type": "STRING", "description": "Exact ID from ruin_textures shortlist for masonry/ruins (leave empty '' if biome has no ruins/structures)."},
                    "groundcover_model_ids": {
                        "type": "ARRAY",
                        "description": "Up to 3 exact model IDs from the Poly Haven 3D models shortlist matching the biome (rocks, scree, logs, ferns, shrubs, etc.) to blend into groundcover or shoreline detail.",
                        "items": {"type": "STRING"},
                    },
                    "hdri_id": {"type": "STRING", "description": "Exact ID from hdris shortlist matching time of day & sky mood."},
                    "hdri_rotation_deg": {"type": "NUMBER", "description": "HDRI Z-rotation in degrees 0..360 for dramatic cross-lighting."},
                    "hdri_strength": {"type": "NUMBER", "description": "HDRI world strength multiplier 0.4..2.0."},
                    "ground_tile_meters": {"type": "NUMBER", "description": "Real-world tile size in meters for ground PBR texture (5.0..10.0 so large terrains avoid micro-tiling)."},
                    "cliff_tile_meters": {"type": "NUMBER", "description": "Real-world tile size in meters for cliff rock PBR texture (6..16)."},
                },
            },
            "splines": {
                "type": "ARRAY",
                "description": "0 to 2 purposeful spatial splines (e.g., a winding dirt PATH from camera_approach_xy to focal_point_xy, or a RIVER/RIDGE line).",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "role": {"type": "STRING", "enum": list(SPLINE_ROLES)},
                        "points_xy": {
                            "type": "ARRAY",
                            "description": "3 to 6 normalized [x, y] control points in [-0.95..0.95].",
                            "items": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                        },
                        "width_m": {"type": "NUMBER", "description": "Spline corridor width in meters (1.5..18.0)."},
                        "carve_depth": {"type": "NUMBER", "description": "Meters to carve down (+0.2..+4.0 for trails/rivers) or raise (-2.0..0.0 for ridges)."},
                    },
                    "required": ["role", "points_xy"],
                },
            },
            "zones": {
                "type": "ARRAY",
                "description": "0 to 2 spatial zones (use HERO_CLEARING for a unique focal landmark paired with placement_rule='SINGLE_HERO').",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "role": {"type": "STRING", "enum": list(ZONE_ROLES)},
                        "center_xy": {
                            "type": "ARRAY",
                            "description": "Normalized [x, y] zone center in [-0.75..0.75].",
                            "items": {"type": "NUMBER"},
                        },
                        "radius_m": {"type": "NUMBER", "description": "Zone radius in meters (4.0..35.0)."},
                        "flatten_strength": {"type": "NUMBER", "description": "Terrain leveling strength inside zone (0.0..1.0)."},
                    },
                    "required": ["role", "center_xy", "radius_m"],
                },
            },
            "composition": {
                "type": "OBJECT",
                "description": "Camera framing intent & camera-relative lighting relation.",
                "properties": {
                    "focal_point_xy": {
                        "type": "ARRAY",
                        "description": "Normalized [x, y] primary subject coordinate in [-0.75..0.75].",
                        "items": {"type": "NUMBER"},
                    },
                    "camera_approach_xy": {
                        "type": "ARRAY",
                        "description": "Normalized [x, y] camera approach coordinate in [-0.85..0.85], at least 0.28 away from focal_point_xy.",
                        "items": {"type": "NUMBER"},
                    },
                    "camera_style": {"type": "STRING", "enum": list(CAMERA_STYLES)},
                    "lighting_relation": {"type": "STRING", "enum": list(LIGHTING_RELATIONS)},
                },
            },
            "surface_story": {
                "type": "OBJECT",
                "description": "Shared micro-environment story driving wind lean, dry groundcover breaks, decay litter, and shaded moss.",
                "properties": {
                    "wind_direction_deg": {"type": "NUMBER", "description": "World azimuth 0..360 the prevailing wind blows toward."},
                    "wind_strength": {"type": "NUMBER", "description": "0.0 calm sheltered glade, 0.3 gentle breeze, 0.7+ windswept coast/ridge/alpine pass."},
                    "patch_dryness": {"type": "NUMBER", "description": "0..1 dry straw / bare-earth breaks in groundcover (higher on dry woods, summer meadows, scrub)."},
                    "decay_ratio": {"type": "NUMBER", "description": "0..1 fallen twigs, dead litter pockets, weathered bark (higher in old-growth forests)."},
                    "moisture_bias": {"type": "NUMBER", "description": "0..1 how strongly moss/dampness hugs shaded rock faces and gullies (higher in humid old-growth forests)."},
                },
            },
        },
        "required": [
            "biome_name",
            "mood_summary",
            "groundcover_style",
            "terrain",
            "material",
            "props",
            "atmosphere",
            "assets",
        ],
    }


def get_vision_critique_response_schema() -> dict[str, Any]:
    """Structured schema for AI Vision Render Critique & Auto-Polish."""
    return {
        "type": "OBJECT",
        "properties": {
            "critique_summary": {
                "type": "STRING",
                "description": "1-2 concise sentences identifying what looks unnatural in the render and what you are adjusting.",
            },
            "texture_scale_multiplier": {
                "type": "NUMBER",
                "description": "Multiply ground/cliff PBR tile scale (>1 makes tiles larger if repetitive, <1 makes textures crisper/finer; 1.0 keeps unchanged).",
            },
            "hdri_rotation_deg": {
                "type": "NUMBER",
                "description": "Updated HDRI Z-rotation in degrees 0..360 for better shadows & highlights.",
            },
            "hdri_strength": {
                "type": "NUMBER",
                "description": "Updated HDRI lighting intensity 0.3..2.2.",
            },
            "sun_elevation_deg": {
                "type": "NUMBER",
                "description": "Updated physical sky sun elevation in degrees 3..60.",
            },
            "sun_rotation_deg": {
                "type": "NUMBER",
                "description": "Updated physical sky sun azimuth in degrees 0..360.",
            },
            "exposure": {
                "type": "NUMBER",
                "description": "Updated AgX exposure (-2.0..1.5).",
            },
            "fog_density": {
                "type": "NUMBER",
                "description": "Updated volumetric fog density (0.0005..0.02).",
            },
            "water_level_ratio": {
                "type": "NUMBER",
                "description": "Updated water plane height ratio (0.05..0.45) if water is too high or hidden.",
            },
            "prop_density_multiplier": {
                "type": "NUMBER",
                "description": "Multiply prop scatter density (e.g. 1.3 if too sparse, 0.7 if overcrowded, 1.0 unchanged).",
            },
            "prop_scale_multiplier": {
                "type": "NUMBER",
                "description": "Multiply prop scale if trees/rocks feel too small or oversized (0.7..1.4, 1.0 unchanged).",
            },
            "camera_height_delta": {
                "type": "NUMBER",
                "description": "Meters to raise (+) or lower (-) camera for better composition (-6..10).",
            },
            "camera_pitch_delta_deg": {
                "type": "NUMBER",
                "description": "Degrees to tilt camera up (+) or down (-) (-15..15).",
            },
        },
        "required": [
            "critique_summary",
            "texture_scale_multiplier",
            "exposure",
            "prop_density_multiplier",
            "prop_scale_multiplier",
            "camera_height_delta",
            "camera_pitch_delta_deg",
        ],
    }


def get_atmosphere_response_schema() -> dict[str, Any]:
    """Schema for lighting/atmosphere only (used in both full generation and Relight mode)."""
    return {
        "type": "OBJECT",
        "properties": {
            "sun_elevation_deg": {
                "type": "NUMBER",
                "description": "Sun angle above horizon in degrees (2-14 for golden hour/sunset, 20-55 for daytime, -2 to 3 for dusk/twilight).",
            },
            "sun_rotation_deg": {
                "type": "NUMBER",
                "description": "Sun azimuth in degrees 0..360 (choose 40-130 or 230-320 for strong cross-lighting/backlighting across the scene).",
            },
            "sun_intensity": {"type": "NUMBER", "description": "Sun disc strength 0.3-2.5."},
            "world_strength": {"type": "NUMBER", "description": "Overall sky lighting multiplier 0.2-1.8."},
            "air_density": {"type": "NUMBER", "description": "Rayleigh air scattering 0.5-3.0."},
            "dust_density": {"type": "NUMBER", "description": "Mie dust/haze scattering 0.5-6.0."},
            "ozone_density": {"type": "NUMBER", "description": "Ozone twilight blue tint 0.5-5.0."},
            "altitude_m": {"type": "NUMBER", "description": "Atmosphere altitude in meters 0-4000."},
            "sky_tint": _rgb_schema("Subtle artistic tint multiplied onto the physical sky."),
            "fog_enabled": {"type": "BOOLEAN", "description": "Enable height-gradient volumetric mist/haze."},
            "fog_density": {"type": "NUMBER", "description": "Volumetric fog density (0.002 subtle haze to 0.025 thick valley mist)."},
            "fog_color": _rgb_schema("Volumetric scatter tint."),
            "fog_anisotropy": {"type": "NUMBER", "description": "Forward sun-scattering god-ray anisotropy (0.3-0.8)."},
            "fog_height_falloff": {"type": "NUMBER", "description": "How tightly fog hugs low valleys (0.3-0.9)."},
            "cloud_gobo_enabled": {"type": "BOOLEAN", "description": "Place an off-camera cloud shadow plane overhead for dappled sunlight."},
            "cloud_gobo_coverage": {"type": "NUMBER", "description": "Cloud shadow coverage 0.25-0.75."},
            "water_type": {"type": "STRING", "enum": list(WATER_TYPES)},
            "water_level_ratio": {"type": "NUMBER", "description": "Normalized height 0.15..0.32 for ponds/rivers/lakes, or 0.0 when water_type is NONE."},
            "water_color": _rgb_schema("Water/lava/ice base tint."),
            "exposure": {"type": "NUMBER", "description": "Scene color management exposure (-2.0 to 1.5)."},
        },
        "required": [
            "sun_elevation_deg",
            "sun_rotation_deg",
            "world_strength",
            "air_density",
            "dust_density",
            "fog_enabled",
            "fog_density",
            "fog_color",
            "cloud_gobo_enabled",
            "water_type",
            "exposure",
        ],
    }


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if abs(edge1 - edge0) < 1e-8:
        return 0.0
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def evaluate_landform_raw_height(
    nx: float,
    ny: float,
    noise_val: float,
    landform_type: str = "VALLEY_RIVER",
    valley_depth: float = 0.35,
    seed: int = 42,
) -> float:
    """Pure-Python reference mirror of terrain_builder.py's Geometry Nodes landform shaping formula."""
    import math

    lf = (landform_type or "VALLEY_RIVER").strip().upper()
    vd = max(0.0, min(1.0, float(valley_depth)))
    n_centered = float(noise_val) - 0.45
    edge_dist = max(abs(nx), abs(ny))
    edge_rim = _smoothstep(0.74, 0.96, edge_dist)

    if lf == "BASIN_POND":
        px = nx * 1.05
        py = (ny - 0.08) * 0.92
        pond_r = math.hypot(px, py)
        basin = _smoothstep(0.76, 0.12, pond_r)
        rim = _smoothstep(0.62, 1.22, pond_r)
        base = 0.34 + 0.44 * rim + 0.28 * edge_rim - (0.34 + 0.16 * vd) * basin
        return base + n_centered * (0.34 * (1.0 - 0.50 * basin))

    if lf == "CANYON_PLATEAU":
        cx = 0.20 * math.sin(ny * 2.2 + float(seed))
        d = abs(nx - cx)
        plateau = _smoothstep(0.22, 0.44, d)
        base = 0.08 + 0.68 * plateau
        return base + n_centered * 0.28

    if lf == "CRATER_CALDERA":
        r = math.hypot(nx, ny)
        dip = _smoothstep(0.55, 0.0, r)
        rim_ring = _smoothstep(0.32, 0.74, r) * _smoothstep(1.30, 0.74, r)
        base = 0.30 + 0.52 * rim_ring - (0.28 + 0.14 * vd) * dip
        return base + n_centered * 0.36

    if lf == "RIDGE_PEAKS":
        back_rise = _smoothstep(-0.85, 0.85, ny)
        flank_rise = _smoothstep(0.25, 1.05, abs(nx))
        base = 0.22 + 0.32 * back_rise + 0.26 * flank_rise
        return base + n_centered * 0.56

    if lf == "ROLLING_PLAINS":
        r = math.hypot(nx, ny)
        gentle_bowl = _smoothstep(0.40, 1.25, r) * 0.14
        base = 0.30 + gentle_bowl
        return base + n_centered * 0.46

    if lf == "COAST_ISLAND":
        r = math.hypot(nx, ny)
        island = _smoothstep(0.96, 0.18, r)
        base = 0.04 + 0.66 * island
        return base + n_centered * (0.40 * (0.35 + 0.65 * island))

    # Default: VALLEY_RIVER (meandering channel ~16-24% width + broad rolling banks + sealed enclosing perimeter rim)
    cx = 0.22 * math.sin(ny * 2.4 + float(seed))
    d = abs(nx - cx)
    end_taper = _smoothstep(0.96, 0.72, abs(ny))
    chan = _smoothstep(0.34, 0.0, d) * end_taper
    wall = _smoothstep(0.24, 1.05, d)
    base = 0.34 + 0.42 * wall + 0.30 * edge_rim - (0.34 + 0.16 * vd) * chan
    return base + n_centered * (0.36 * (1.0 - 0.55 * chan))


def compute_shoreline_mask_value(
    water_signed_dist: float,
    water_type: str = "WATER",
    jitter: float = 0.0,
) -> float:
    """Pure-Python mirror of terrain_builder.py's two-sided biome_shoreline_mask (-0.35m..+0.45m band)."""
    if (water_type or "NONE").strip().upper() != "WATER":
        return 0.0
    dist_from_center = abs((water_signed_dist + jitter) - 0.05)
    return 1.0 - _smoothstep(0.0, 0.40, dist_from_center)


def to_standard_json_schema(schema_node: Any) -> Any:
    """Convert OpenAPI uppercase-type schema into standard lowercase JSON Schema for Vercel AI Gateway."""
    if isinstance(schema_node, list):
        return [to_standard_json_schema(item) for item in schema_node]
    if not isinstance(schema_node, dict):
        return schema_node

    result: dict[str, Any] = {}
    for key, value in schema_node.items():
        if key == "type" and isinstance(value, str):
            result[key] = value.lower()
        else:
            result[key] = to_standard_json_schema(value)

    if result.get("type") == "object" and "properties" in result:
        result.setdefault("additionalProperties", False)
    return result


def validate_schema_parity() -> list[str]:
    """Verify every JSON response schema property & required key matches its backing dataclass fields (prevents drift)."""
    errors: list[str] = []

    def _check_obj(label: str, schema_dict: dict[str, Any], dc_cls: type) -> None:
        dc_fields = {f.name for f in fields(dc_cls)}
        props = schema_dict.get("properties") or {}
        for prop_name in props:
            if prop_name not in dc_fields:
                errors.append(f"{label}: schema property '{prop_name}' missing from dataclass {dc_cls.__name__}")
        for req_name in schema_dict.get("required") or ():
            if req_name not in props:
                errors.append(f"{label}: required key '{req_name}' missing from schema properties")

    biome_s = get_biome_response_schema()
    _check_obj("biome", biome_s, BiomeSpec)
    _check_obj("terrain", biome_s["properties"]["terrain"], TerrainSpec)
    _check_obj("material", biome_s["properties"]["material"], TerrainMaterialSpec)
    _check_obj("props[]", biome_s["properties"]["props"]["items"], PropLayerSpec)
    _check_obj("atmosphere", biome_s["properties"]["atmosphere"], AtmosphereSpec)
    _check_obj("assets", biome_s["properties"]["assets"], PolyHavenAssetsSpec)
    _check_obj("splines[]", biome_s["properties"]["splines"]["items"], SplineSpec)
    _check_obj("zones[]", biome_s["properties"]["zones"]["items"], ZoneSpec)
    _check_obj("composition", biome_s["properties"]["composition"], CompositionSpec)
    _check_obj("vision_critique", get_vision_critique_response_schema(), VisionCritiqueSpec)
    return errors


# Backwards-compatible re-exports of extracted offline presets
from .presets import BUILTIN_PRESETS, get_builtin_preset  # noqa: E402, F401


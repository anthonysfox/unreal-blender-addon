"""Cinematic sunlight, height fog, and locked exposure helper for AI Biome Composer UE5 scenes.

Copied into exported UE5 packs and loaded by ``import_to_unreal.py`` and ``ue5_catalog_wirer.py``
from their own folder. Everything above the "Unreal side" banner is pure Python (unit-tested
without Unreal).
"""

from __future__ import annotations

import math
from typing import Any

DEFAULT_SUN_ELEVATION_DEG = 20.0
DEFAULT_SUN_ROTATION_DEG = -38.0
DEFAULT_SUN_LUX = 75000.0
DEFAULT_SUN_TEMPERATURE_K = 5600.0
DEFAULT_SUN_SOURCE_ANGLE_DEG = 0.55
DEFAULT_SUN_COLOR = (1.0, 0.94, 0.86)
DEFAULT_FOG_DENSITY = 0.012
DEFAULT_FOG_FALLOFF = 0.25
DEFAULT_EXPOSURE_BIAS = 0.0

# Canonical 5 PBL presets from docs/research/cinematography_and_flyovers.md.
PBL_PRESETS: dict[str, dict[str, Any]] = {
    "golden_hour_crosslit": {
        "sun_lux": 25000.0,
        "sun_pitch_deg": -13.0,
        "temperature_k": 3500.0,
        "source_angle_deg": 0.8,
        "fog_density": 0.014,
        "fog_scattering": 0.58,
        "volumetric_fog": True,
        "ev100_min": 9.5,
        "ev100_max": 11.5,
    },
    "crisp_morning": {
        "sun_lux": 55000.0,
        "sun_pitch_deg": -26.0,
        "temperature_k": 4800.0,
        "source_angle_deg": 0.535,
        "fog_density": 0.010,
        "fog_scattering": 0.48,
        "volumetric_fog": True,
        "ev100_min": 11.0,
        "ev100_max": 13.0,
    },
    "clear_midday": {
        "sun_lux": 110000.0,
        "sun_pitch_deg": -55.0,
        "temperature_k": 5800.0,
        "source_angle_deg": 0.535,
        "fog_density": 0.004,
        "fog_scattering": 0.35,
        "volumetric_fog": False,
        "ev100_min": 13.5,
        "ev100_max": 15.5,
    },
    "overcast_moody": {
        "sun_lux": 12000.0,
        "sun_pitch_deg": -40.0,
        "temperature_k": 6800.0,
        "source_angle_deg": 4.5,
        "fog_density": 0.025,
        "fog_scattering": 0.32,
        "volumetric_fog": True,
        "ev100_min": 8.0,
        "ev100_max": 10.0,
    },
    "blue_hour_twilight": {
        "sun_lux": 1200.0,
        "sun_pitch_deg": -1.0,
        "temperature_k": 7500.0,
        "source_angle_deg": 1.5,
        "fog_density": 0.020,
        "fog_scattering": 0.45,
        "volumetric_fog": True,
        "ev100_min": 4.5,
        "ev100_max": 6.5,
    },
}
_PBL_PRESET_ALIASES: dict[str, str] = {
    "bright_sunlight": "clear_midday",
    "midday": "clear_midday",
    "golden_hour": "golden_hour_crosslit",
    "morning": "crisp_morning",
    "overcast": "overcast_moody",
    "heavy_overcast": "overcast_moody",
    "twilight": "blue_hour_twilight",
    "blue_hour": "blue_hour_twilight",
}


def resolve_pbl_preset(preset: str | None) -> str | None:
    """Resolve a canonical or legacy PBL preset key, returning None if unrecognized."""
    if not preset:
        return None
    clean = str(preset).strip().lower()
    if clean in PBL_PRESETS:
        return clean
    return _PBL_PRESET_ALIASES.get(clean)


def compute_cross_light_yaw(camera_look_yaw_deg: float, *, side: int = 1, offset_deg: float = 90.0) -> float:
    """Compute a cross-lit sun yaw 60-120 degrees off the camera look vector to carve terrain relief."""
    sign = 1.0 if int(side) >= 0 else -1.0
    clamped_offset = max(60.0, min(120.0, abs(float(offset_deg))))
    return round((float(camera_look_yaw_deg) + sign * clamped_offset) % 360.0, 2)


def ev100_from_lux(lux: float) -> float:
    """Compute physical camera exposure EV100 = log2(Lux / pi), clamped cleanly to [4.5, 15.5]."""
    raw = math.log2(max(float(lux), 1.0) / math.pi)
    return round(max(4.5, min(15.5, raw)), 2)


def select_pbl_preset(biome_spec: dict[str, Any] | None = None) -> str:
    """Choose a canonical cinematography_and_flyovers.md PBL lighting preset from atmosphere & mood hints."""
    spec = biome_spec or {}
    atmosphere = spec.get("atmosphere") or {}
    text = f"{spec.get('biome_name', '')} {spec.get('mood_summary', '')}".lower()
    elev = _float(atmosphere.get("sun_elevation_deg"), DEFAULT_SUN_ELEVATION_DEG)
    fog = _float(atmosphere.get("fog_density"), 0.003)
    if any(w in text for w in ("twilight", "dusk", "blue hour", "night", "moon")) or elev <= 4.0:
        return "blue_hour_twilight"
    if any(w in text for w in ("storm", "blizzard", "downpour", "heavy fog", "gloomy", "overcast", "misty", "cloudy", "foggy")) or fog >= 0.015:
        return "overcast_moody"
    if any(w in text for w in ("golden hour", "sunset", "sunrise", "dawn")) or elev <= 16.0:
        return "golden_hour_crosslit"
    if any(w in text for w in ("morning", "crisp", "early")) or elev <= 32.0:
        return "crisp_morning"
    return "clear_midday"


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _rgb(value: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
    try:
        r, g, b = (min(1.0, max(0.0, float(c))) for c in list(value)[:3])
        return (round(r, 4), round(g, 4), round(b, 4))
    except (TypeError, ValueError):
        return default


def lighting_plan(
    biome_spec: dict[str, Any] | None = None,
    *,
    biome_name: str = "",
    preset: str | None = None,
    camera_look_yaw_deg: float | None = None,
    cross_light_side: int = 1,
) -> dict[str, Any]:
    """Derive PBL calibrated sunlight (Lux/Kelvin/EV100), volumetric fog, and exposure."""
    atmosphere = (biome_spec or {}).get("atmosphere") or {}
    chosen_preset = resolve_pbl_preset(preset) or select_pbl_preset(biome_spec)
    pbl = PBL_PRESETS[chosen_preset]

    if "sun_elevation_deg" in atmosphere and preset is None:
        elev = max(-5.0, min(65.0, _float(atmosphere.get("sun_elevation_deg"), -float(pbl["sun_pitch_deg"]))))
        sun_pitch_deg = round(-elev, 2)
    else:
        sun_pitch_deg = round(float(pbl["sun_pitch_deg"]), 2)

    if camera_look_yaw_deg is not None:
        yaw = compute_cross_light_yaw(camera_look_yaw_deg, side=cross_light_side)
    else:
        yaw = _float(atmosphere.get("sun_rotation_deg"), DEFAULT_SUN_ROTATION_DEG) % 360.0

    custom_lux = False
    if "sun_lux" in atmosphere and preset is None:
        raw_lux = _float(atmosphere.get("sun_lux"), float(pbl["sun_lux"]))
        custom_lux = True
    elif "sun_energy" in atmosphere and preset is None:
        se = _float(atmosphere.get("sun_energy"), 1.0)
        raw_lux = se if se >= 200.0 else float(pbl["sun_lux"]) * max(0.35, min(1.5, se / 8.5))
        custom_lux = True
    elif "sun_intensity" in atmosphere and preset is None:
        raw_lux = float(pbl["sun_lux"]) * max(0.35, min(1.5, _float(atmosphere.get("sun_intensity"), 1.0)))
        custom_lux = True
    else:
        raw_lux = float(pbl["sun_lux"])
    lux = round(max(1200.0, min(110000.0, raw_lux)), 1)

    if custom_lux:
        ev_center = ev100_from_lux(lux)
        ev_min = round(max(4.5, ev_center - 1.0), 2)
        ev_max = round(min(15.5, max(ev_min + 0.5, ev_center + 1.0)), 2)
    else:
        ev_min = float(pbl["ev100_min"])
        ev_max = float(pbl["ev100_max"])

    fog_src = atmosphere.get("fog_density")
    if fog_src is None or preset is not None:
        fog_density = float(pbl["fog_density"])
    else:
        fog_density = round(max(0.004, min(0.035, _float(fog_src, 0.003) * 5.0)), 4)

    fog_falloff = round(max(0.15, min(0.85, _float(atmosphere.get("fog_height_falloff"), DEFAULT_FOG_FALLOFF))), 3)

    if "exposure" in atmosphere:
        raw_exp = _float(atmosphere.get("exposure"), DEFAULT_EXPOSURE_BIAS) * 0.5
    else:
        raw_exp = DEFAULT_EXPOSURE_BIAS
    exposure_bias = round(max(-1.0, min(1.0, raw_exp)), 2)
    return {
        "biome_name": str(biome_name or (biome_spec or {}).get("biome_name") or ""),
        "pbl_preset": chosen_preset,
        "sun_pitch_deg": sun_pitch_deg,
        "sun_yaw_deg": round(yaw, 2),
        "sun_intensity_lux": lux,
        "sun_temperature_k": round(max(3500.0, min(7500.0, _float(atmosphere.get("sun_temperature_k"), float(pbl["temperature_k"])))), 1),
        "sun_source_angle_deg": round(float(pbl["source_angle_deg"]), 3),
        "sun_color": _rgb(atmosphere.get("sun_color"), DEFAULT_SUN_COLOR),
        "sky_light_real_time_capture": True,
        "support_sky_atmosphere_affecting_height_fog": True,
        "volumetric_fog": bool(pbl["volumetric_fog"]),
        "volumetric_fog_scattering_distribution": round(float(pbl["fog_scattering"]), 3),
        "fog_density": fog_density,
        "fog_height_falloff": fog_falloff,
        "exposure_min_ev100": ev_min,
        "exposure_max_ev100": ev_max,
        "exposure_bias": exposure_bias,
    }


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def _log(message: str) -> None:
    line = f"[AI Biome] {message}"
    print(line)
    try:
        import unreal
        unreal.log(line)
    except Exception:
        pass


def _find_or_spawn(unreal: Any, cls: Any, *, tag: str, folder: str, label: str,
                   location: Any = None, prefer_existing_any: bool = True) -> Any:
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    all_actors = list(actor_sub.get_all_level_actors())
    tag_name = unreal.Name(tag)
    for actor in all_actors:
        try:
            if isinstance(actor, cls) and tag_name in list(actor.tags):
                return actor
        except Exception:
            continue
    if prefer_existing_any:
        for actor in all_actors:
            if isinstance(actor, cls):
                return actor
    loc = location or unreal.Vector(0.0, 0.0, 500.0)
    actor = actor_sub.spawn_actor_from_class(cls, loc)
    actor.set_actor_label(label)
    actor.set_editor_property("tags", [tag_name])
    actor.set_folder_path(folder)
    return actor


def apply_scene_lighting(unreal: Any, plan: dict[str, Any], *, tag: str, folder: str,
                         label_prefix: str) -> dict[str, Any]:
    """Configure DirectionalLight, ExponentialHeightFog, and unbound PostProcess exposure."""
    sun = _find_or_spawn(unreal, unreal.DirectionalLight, tag=tag, folder=folder,
                         label=f"{label_prefix}_KeySun", prefer_existing_any=True)
    sun.set_actor_rotation(unreal.Rotator(roll=0.0, pitch=float(plan["sun_pitch_deg"]),
                                          yaw=float(plan["sun_yaw_deg"])), False)
    sun_comp = sun.get_editor_property("light_component")
    try:
        sun_comp.set_editor_property("intensity", float(plan["sun_intensity_lux"]))
    except Exception as exc:
        _log(f"Lighting: could not set sun intensity ({exc}).")
    try:
        r, g, b = plan["sun_color"]
        # UE Python Color(r, g, b, a) MUST use keyword args (positional args map to B, G, R, A).
        sun_comp.set_editor_property("light_color", unreal.Color(r=int(r * 255), g=int(g * 255), b=int(b * 255), a=255))
    except Exception:
        try:
            r, g, b = plan["sun_color"]
            sun_comp.set_editor_property("light_color", unreal.LinearColor(r, g, b, 1.0))
        except Exception:
            pass
    for prop, val in (
        ("atmosphere_sun_light", True),
        ("use_temperature", True),
        ("temperature", float(plan.get("sun_temperature_k", DEFAULT_SUN_TEMPERATURE_K))),
        ("light_source_angle", float(plan.get("sun_source_angle_deg", DEFAULT_SUN_SOURCE_ANGLE_DEG))),
    ):
        try:
            sun_comp.set_editor_property(prop, val)
        except Exception:
            pass

    sky = _find_or_spawn(unreal, unreal.SkyLight, tag=tag, folder=folder,
                         label=f"{label_prefix}_SkyLight", prefer_existing_any=True)
    sky_comp = sky.get_editor_property("light_component")
    movable = getattr(getattr(unreal, "ComponentMobility", None), "MOVABLE", None)
    for prop, val in (
        ("mobility", movable),
        ("real_time_capture", bool(plan.get("sky_light_real_time_capture", True))),
        ("intensity", 1.0),
        ("lower_hemisphere_color", unreal.LinearColor(0.06, 0.07, 0.05, 1.0)),
    ):
        if val is None:
            continue
        try:
            sky_comp.set_editor_property(prop, val)
        except Exception:
            pass

    fog = _find_or_spawn(unreal, unreal.ExponentialHeightFog, tag=tag, folder=folder,
                         label=f"{label_prefix}_HeightFog", prefer_existing_any=True)
    fog_comp = fog.get_editor_property("component")
    for prop, val in (("fog_density", float(plan["fog_density"])),
                      ("fog_height_falloff", float(plan["fog_height_falloff"])),
                      ("start_distance", float(plan.get("fog_start_cm", 1200.0))),
                      ("enable_volumetric_fog", bool(plan.get("volumetric_fog", True))),
                      ("volumetric_fog_scattering_distribution", float(plan.get("volumetric_fog_scattering_distribution", 0.45)))):
        try:
            fog_comp.set_editor_property(prop, val)
        except Exception:
            pass

    if "fog_tint" in plan:
        # SkyLight's lower hemisphere affects indirect light, not the visible backdrop.
        tint = unreal.LinearColor(*plan["fog_tint"], 1.0)
        for name in ("fog_inscattering_luminance", "fog_inscattering_color"):
            try:
                fog_comp.set_editor_property(name, tint)
                break
            except Exception:
                continue
        else:
            unreal.log_warning("AI Biome: height fog tint unavailable")

    pp = _find_or_spawn(unreal, unreal.PostProcessVolume, tag=tag, folder=folder,
                        label=f"{label_prefix}_PostProcess", prefer_existing_any=False)
    try:
        pp.set_editor_property("unbound", True)
        settings = pp.get_editor_property("settings")
        for prop, val in (
            ("override_auto_exposure_bias", True),
            ("auto_exposure_bias", float(plan["exposure_bias"])),
            ("override_local_exposure_shadow_contrast_scale", True),
            ("local_exposure_shadow_contrast_scale", 0.58 if abs(plan["sun_pitch_deg"]) < 20 else 0.85),
            ("override_local_exposure_highlight_contrast_scale", True),
            ("local_exposure_highlight_contrast_scale", 0.65),
            ("override_auto_exposure_min_brightness", True),
            ("auto_exposure_min_brightness", float(plan["exposure_min_ev100"])),
            ("override_auto_exposure_max_brightness", True),
            ("auto_exposure_max_brightness", float(plan["exposure_max_ev100"])),
        ):
            try:
                settings.set_editor_property(prop, val)
            except Exception:
                pass
        pp.set_editor_property("settings", settings)
    except Exception as exc:
        _log(f"Lighting: PostProcess exposure partially skipped ({exc}).")

    return {
        "directional_light": sun.get_actor_label(),
        "height_fog": fog.get_actor_label(),
        "post_process": pp.get_actor_label(),
        "sun_pitch_deg": plan["sun_pitch_deg"],
        "sun_intensity_lux": plan["sun_intensity_lux"],
        "exposure_bias": plan["exposure_bias"],
    }

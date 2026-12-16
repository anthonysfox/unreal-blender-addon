"""Cinematic sunlight, height fog, and locked exposure helper for AI Biome Composer UE5 scenes.

Copied into exported UE5 packs and loaded by ``import_to_unreal.py`` and ``ue5_catalog_wirer.py``
from their own folder. Everything above the "Unreal side" banner is pure Python (unit-tested
without Unreal).
"""

from __future__ import annotations

from typing import Any

DEFAULT_SUN_ELEVATION_DEG = 22.0
DEFAULT_SUN_ROTATION_DEG = -48.0
DEFAULT_SUN_LUX = 5.5
DEFAULT_SUN_COLOR = (1.0, 0.91, 0.78)
DEFAULT_FOG_DENSITY = 0.012
DEFAULT_FOG_FALLOFF = 0.35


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


def lighting_plan(biome_spec: dict[str, Any] | None = None, *, biome_name: str = "") -> dict[str, Any]:
    """Derive balanced raking sunlight, atmospheric fog, and exposure settings (pure Python)."""
    atmosphere = (biome_spec or {}).get("atmosphere") or {}
    elev = max(12.0, min(38.0, _float(atmosphere.get("sun_elevation_deg"), DEFAULT_SUN_ELEVATION_DEG)))
    yaw = _float(atmosphere.get("sun_rotation_deg"), DEFAULT_SUN_ROTATION_DEG) % 360.0
    if "sun_energy" in atmosphere:
        raw_lux = _float(atmosphere.get("sun_energy"), DEFAULT_SUN_LUX)
    elif "sun_intensity" in atmosphere:
        raw_lux = _float(atmosphere.get("sun_intensity"), 1.0) * DEFAULT_SUN_LUX
    else:
        raw_lux = DEFAULT_SUN_LUX
    lux = round(max(3.5, min(7.5, raw_lux)), 2)

    fog_src = atmosphere.get("fog_density")
    if fog_src is None:
        fog_density = DEFAULT_FOG_DENSITY
    else:
        fog_density = round(max(0.004, min(0.035, _float(fog_src, 0.0024) * 5.0)), 4)

    fog_falloff = round(max(0.15, min(0.85, _float(atmosphere.get("fog_height_falloff"), DEFAULT_FOG_FALLOFF))), 3)

    exposure_bias = round(max(-1.2, min(0.3, _float(atmosphere.get("exposure"), -0.5))), 2)
    return {
        "biome_name": str(biome_name or (biome_spec or {}).get("biome_name") or ""),
        "sun_pitch_deg": round(-elev, 2),
        "sun_yaw_deg": round(yaw, 2),
        "sun_intensity_lux": lux,
        "sun_color": _rgb(atmosphere.get("sun_color"), DEFAULT_SUN_COLOR),
        "fog_density": fog_density,
        "fog_height_falloff": fog_falloff,
        "exposure_min_ev100": 0.2,
        "exposure_max_ev100": 1.6,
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
        sun_comp.set_editor_property("light_color", unreal.Color(int(r * 255), int(g * 255), int(b * 255), 255))
    except Exception:
        try:
            r, g, b = plan["sun_color"]
            sun_comp.set_editor_property("light_color", unreal.LinearColor(r, g, b, 1.0))
        except Exception:
            pass
    try:
        sun_comp.set_editor_property("atmosphere_sun_light", True)
    except Exception:
        pass

    fog = _find_or_spawn(unreal, unreal.ExponentialHeightFog, tag=tag, folder=folder,
                         label=f"{label_prefix}_HeightFog", prefer_existing_any=True)
    fog_comp = fog.get_editor_property("component")
    for prop, val in (("fog_density", float(plan["fog_density"])),
                      ("fog_height_falloff", float(plan["fog_height_falloff"]))):
        try:
            fog_comp.set_editor_property(prop, val)
        except Exception:
            pass

    pp = _find_or_spawn(unreal, unreal.PostProcessVolume, tag=tag, folder=folder,
                        label=f"{label_prefix}_PostProcess", prefer_existing_any=False)
    try:
        pp.set_editor_property("unbound", True)
        settings = pp.get_editor_property("settings")
        for prop, val in (
            ("override_auto_exposure_bias", True),
            ("auto_exposure_bias", float(plan["exposure_bias"])),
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

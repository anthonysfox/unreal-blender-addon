"""Biome-aware atmospheric ambient FX (low river mist, drifting autumn leaves, desert dust, volcanic embers).

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
FX_FOLDER = f"{CONTENT_ROOT}/FX"


def fx_profile(climate: str, season: str | None = None, has_water: bool = False) -> dict[str, Any]:
    """Return biome-agnostic mist, particle, and mood parameters from climate, season, and water presence."""
    clim = str(climate or "temperate").lower()
    seas = str(season or "").lower()
    if clim == "desert":
        return {
            "kind": "desert_dust",
            "river_mist": False,
            "mist_density": 0.0,
            "mist_height_cm": 0.0,
            "mist_color": (0.85, 0.72, 0.56),
            "particle_kind": "dust",
            "particle_rate": 18.0,
            "particle_color": (0.78, 0.66, 0.50),
            "wind_speed": 140.0,
        }
    if clim == "volcanic":
        return {
            "kind": "volcanic_ash",
            "river_mist": bool(has_water),
            "mist_density": 0.018 if has_water else 0.010,
            "mist_height_cm": 320.0,
            "mist_color": (0.28, 0.30, 0.34),
            "particle_kind": "embers",
            "particle_rate": 24.0,
            "particle_color": (0.95, 0.36, 0.08),
            "wind_speed": 95.0,
        }
    if clim == "snow":
        return {
            "kind": "alpine_mist",
            "river_mist": bool(has_water),
            "mist_density": 0.020 if has_water else 0.008,
            "mist_height_cm": 380.0,
            "mist_color": (0.74, 0.82, 0.92),
            "particle_kind": "frost",
            "particle_rate": 22.0,
            "particle_color": (0.88, 0.92, 0.98),
            "wind_speed": 110.0,
        }
    if seas == "autumn":
        return {
            "kind": "autumn_river_mist" if has_water else "autumn_forest",
            "river_mist": bool(has_water),
            "mist_density": 0.024 if has_water else 0.008,
            "mist_height_cm": 360.0 if has_water else 220.0,
            "mist_color": (0.92, 0.80, 0.64),
            "particle_kind": "leaves",
            "particle_rate": 16.0,
            "particle_color": (0.86, 0.42, 0.12),
            "wind_speed": 75.0,
        }
    return {
        "kind": "temperate_mist" if has_water else "temperate_calm",
        "river_mist": bool(has_water),
        "mist_density": 0.018 if has_water else 0.004,
        "mist_height_cm": 300.0 if has_water else 160.0,
        "mist_color": (0.76, 0.84, 0.88),
        "particle_kind": "pollen",
        "particle_rate": 10.0,
        "particle_color": (0.88, 0.86, 0.72),
        "wind_speed": 55.0,
    }


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def ensure_ambient_fx(
    unreal: Any,
    slug: str,
    profile: dict[str, Any],
    *,
    water_z_cm: float | None = None,
    center_xy: tuple[float, float] = (0.0, 0.0),
    extent_cm: float = 18000.0,
) -> dict[str, Any]:
    """Spawn lightweight LocalFogVolume river mist / atmospheric volume for ``slug``.

    Uses UE 5.9 built-in ``LocalFogVolume`` (zero custom shader compile stalls) so river valleys
    and humid shores keep subtle ground-hugging mist without washing out upper ridges.
    """
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    tag = unreal.Name(f"AIBiome:{slug}")
    folder = f"AI_Biome/{slug}"
    mist_label = f"AI_Biome_{slug}_RiverMist"
    created_or_updated = {"river_mist": False}

    fog_cls = getattr(unreal, "LocalFogVolume", None)
    existing = next((a for a in eas.get_all_level_actors() if a.get_actor_label() == mist_label), None)
    if profile.get("river_mist") and fog_cls is not None and float(profile.get("mist_density", 0.0)) > 0.0:
        z_pos = float(water_z_cm if water_z_cm is not None else 0.0) + float(profile.get("mist_height_cm", 320.0)) * 0.45
        if existing is None:
            existing = eas.spawn_actor_from_class(fog_cls, unreal.Vector(center_xy[0], center_xy[1], z_pos))
            existing.set_actor_label(mist_label)
            existing.set_editor_property("tags", [tag])
            existing.set_folder_path(folder)
        else:
            existing.set_actor_location(unreal.Vector(center_xy[0], center_xy[1], z_pos), False, False)
        comp = existing.get_component_by_class(getattr(unreal, "LocalFogVolumeComponent", None))
        if comp is not None:
            mc = profile.get("mist_color") or (0.85, 0.85, 0.88)
            for prop, val in (
                ("radial_fog_extinction", float(profile.get("mist_density", 0.018))),
                ("height_fog_extinction", float(profile.get("mist_density", 0.018)) * 0.65),
                ("height_fog_falloff", max(120.0, float(profile.get("mist_height_cm", 320.0)) * 0.65)),
                ("fog_albedo", unreal.LinearColor(float(mc[0]), float(mc[1]), float(mc[2]), 1.0)),
            ):
                try:
                    comp.set_editor_property(prop, val)
                except Exception:
                    pass
            # Scale sphere radius cleanly via actor scale (LocalFogVolume defaults to 100cm sphere/radius)
            scale_xy = max(120.0, float(extent_cm) / 100.0)
            existing.set_actor_scale3d(unreal.Vector(scale_xy, scale_xy, max(8.0, float(profile.get("mist_height_cm", 320.0)) / 40.0)))
        created_or_updated["river_mist"] = True
    elif existing is not None:
        eas.destroy_actor(existing)
    return created_or_updated

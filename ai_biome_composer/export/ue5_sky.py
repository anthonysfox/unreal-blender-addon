"""Drive Ultra Dynamic Sky (the user's own Fab asset) from the plain sky dictionary in ``core/sky.py``.

Nothing from Ultra Dynamic Sky is copied: this only places its two actors and sets their public settings, so it
does nothing in projects without it. The level's own sun, sky and fog are switched off, not deleted, and come
back with ``remove``. Weather goes to Ultra Dynamic Weather, which hands clouds and fog on to the sky.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Callable

FOLDERS = ("/Game/UltraDynamicSky/Blueprints", "/UltraDynamicSky/Blueprints")
SKY_CLASS, WEATHER_CLASS = "Ultra_Dynamic_Sky", "Ultra_Dynamic_Weather"
LISTING_TITLE = "Ultra Dynamic Sky"
OFF_TAG = "AIBiome.SkyOff"  # on the level's own lights while Ultra Dynamic Sky replaces them
LOOK_GRADE_TAG = "AIBiomeLookGrade"
SKY_PROPS = {"brightness": "OverallIntensity", "saturation": "Saturation", "stars": "StarsIntensity", "moon": "MoonPhase"}
WEATHER_PROPS = {"clouds": "CloudCoverage", "fog": "Fog", "dust": "Dust", "rain": "Rain", "snow": "Snow",
                 "lightning": "ThunderAndLightning", "wind": "WindIntensity"}


# Ultra Dynamic Sky drops snow and rain in a small box around someone walking. A flying camera leaves that box before
# anything has fallen into view, so a render uses a larger, fuller one, with nothing right in front of the lens.
FLIGHT_WEATHER = {
    "MaxSpawnDistance": 4200.0,
    "SpawnBoxHeight": 2000.0,
    "CollisionPathBufferLength": 32000,
    "CollisionPathBufferPeriod": 1.0,
    "SnowParticleSpawnCount": 85000.0,
    "RainParticleSpawnCount": 75000.0,
    "SnowFlakesScale": 1.95,
    "RainDropsScale": 1.35,
    "MinimumParticleDistance": 400.0,
    "WeatherParticleMotionStretch": 0.12,
    "ParticleSpriteMotionBlurWithCameraMovement": 0.0,
    "SnowExtraAmbientLight": 0.45,
    "WindFogIntensityFromSnow": 0.0,
}


def _rules() -> Any:
    name = "aibiome_sky_rules"
    path = Path(__file__).resolve().parents[1] / "core" / "sky.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rules = _rules()


def sky_settings(sky: dict[str, float]) -> dict[str, Any]:
    """Ultra Dynamic Sky property values for a sky."""
    sky = rules.clean_sky(sky)
    out: dict[str, Any] = {prop: sky[key] for key, prop in SKY_PROPS.items()}
    out["TimeOfDay"] = round(sky["hour"] * 100.0, 2)  # 0 to 2400, hundredths of an hour
    out["SunYaw"] = round((sky["sun_yaw"] - rules.light_yaw_offset(sky["hour"])) % 360.0, 2)
    out["UseAuroras"] = sky["aurora"] > 0.01
    out["AuroraIntensity"] = sky["aurora"]
    # The sky hands these on to its weather actor, so both must agree. Dust runs 0 to 1 here and 0 to 10 there.
    return {**out, "CloudCoverage": sky["clouds"], "Fog": sky["fog"], "DustAmount": round(sky["dust"] / 10.0, 4)}


def weather_settings(sky: dict[str, float]) -> dict[str, Any]:
    sky = rules.clean_sky(sky)
    wet, white = min(1.0, sky["rain"] / 5.0), min(1.0, sky["snow"] / 5.0)
    return {**{prop: sky[key] for key, prop in WEATHER_PROPS.items()}, "Weather": None,
            "MaterialWetness": wet, "MaterialSnowCoverage": white, "MaterialDustCoverage": min(1.0, sky["dust"] / 10.0)}


def ground_weather(sky: dict[str, float] | None) -> dict[str, float]:
    """How wet, snowy and dusty the ground is under a sky, for this add-on's own ground materials."""
    sky = rules.clean_sky(sky or {})
    return {"Wetness": round(min(1.0, sky["rain"] / 4.0), 3), "Snow": round(min(1.0, sky["snow"] / 6.0), 3),
            "Dust": round(min(1.0, sky["dust"] / 10.0), 3)}


def sky_from_settings(main: dict[str, float], weather: dict[str, float] | None) -> dict[str, float]:
    """The other way round, so the sliders start from what is in the level, also after edits in the Details panel."""
    hour = float(main["TimeOfDay"]) / 100.0 % 24.0
    found = {key: main[prop] for key, prop in SKY_PROPS.items()}
    found.update(hour=hour, sun_yaw=(float(main["SunYaw"]) + rules.light_yaw_offset(hour)) % 360.0,
                 aurora=main["AuroraIntensity"] if main.get("UseAuroras") else 0.0)
    if weather:
        found.update({key: weather[prop] for key, prop in WEATHER_PROPS.items()})
    else:
        found.update(clouds=main["CloudCoverage"], fog=main["Fog"], dust=float(main["DustAmount"]) * 10.0)
    return rules.clean_sky(found)


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def class_path(unreal: Any, name: str) -> str | None:
    # EditorAssetLibrary logs an error for an unmounted optional plugin root.
    # The registry can query both package names without resolving a disk path.
    registry = unreal.AssetRegistryHelpers.get_asset_registry()
    for folder in FOLDERS:
        if registry.get_assets_by_package_name(f"{folder}/{name}"):
            return f"{folder}/{name}"
    return None


def is_installed(unreal: Any) -> bool:
    return class_path(unreal, SKY_CLASS) is not None


def _actors(unreal: Any) -> list[Any]:
    return list(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors())


def actor_of(unreal: Any, name: str, actors: list[Any] | None = None) -> Any:
    return next((a for a in (_actors(unreal) if actors is None else actors) if a.get_class().get_name() == f"{name}_C"), None)


def _built_in(unreal: Any, actors: list[Any]) -> list[Any]:
    kinds = (unreal.DirectionalLight, unreal.SkyLight, unreal.SkyAtmosphere, unreal.ExponentialHeightFog, unreal.VolumetricCloud)
    return [a for a in actors if isinstance(a, kinds)]


def _switch(unreal: Any, actor: Any, on: bool) -> None:
    actor.modify()
    tags = [t for t in actor.tags if str(t) != OFF_TAG]
    actor.set_editor_property("tags", tags if on else [*tags, unreal.Name(OFF_TAG)])
    if isinstance(actor, unreal.PostProcessVolume):
        actor.set_editor_property("enabled", on)
    else:
        actor.root_component.modify()
        actor.root_component.set_visibility(on, True)


def install_actors(unreal: Any) -> tuple[Any, Any]:
    """Make sure the level has the sky and its weather, and switch off what they replace."""
    actors = _actors(unreal)
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    made = []
    for name in (SKY_CLASS, WEATHER_CLASS):
        actor, path = actor_of(unreal, name, actors), class_path(unreal, name)
        if actor is None and path:
            actor = sub.spawn_actor_from_class(unreal.EditorAssetLibrary.load_blueprint_class(path), unreal.Vector(0.0, 0.0, 0.0))
            actor.set_folder_path("Lighting")
        made.append(actor)
    if made[0] is None:
        raise RuntimeError("Ultra Dynamic Sky is not in this project.")
    # This add-on's own exposure volume would fight the sky's exposure. Volumes the user placed are left alone.
    ours = [a for a in actors if isinstance(a, unreal.PostProcessVolume)
            and any(str(t).startswith("AIBiome:") for t in a.tags)]
    for actor in _built_in(unreal, actors) + ours:
        if unreal.Name(OFF_TAG) not in list(actor.tags):
            visible = actor.get_editor_property("enabled") if isinstance(actor, unreal.PostProcessVolume) \
                else actor.root_component.get_editor_property("visible")
            if visible:
                _switch(unreal, actor, False)
    return made[0], made[1]


def remove(unreal: Any) -> bool:
    """Take Ultra Dynamic Sky out of the level and switch the level's own lights back on."""
    actors = _actors(unreal)
    sub, found = unreal.get_editor_subsystem(unreal.EditorActorSubsystem), False
    for name in (WEATHER_CLASS, SKY_CLASS):
        actor = actor_of(unreal, name, actors)
        if actor is not None:
            sub.destroy_actor(actor)
            found = True
    for actor in actors:
        if unreal.Name(OFF_TAG) in list(actor.tags):
            _switch(unreal, actor, True)
    return found


def _set(actor: Any, values: dict[str, Any]) -> list[str]:
    """Set only what differs: every set reruns a large construction script. Returns names this version lacks."""
    missing = []
    for name, value in values.items():
        try:
            now = actor.get_editor_property(name)
            same = now == value if value is None or isinstance(value, bool) else abs(float(now) - float(value)) < 1e-4
            if not same:
                actor.set_editor_property(name, value)
        except Exception:
            missing.append(name)
    return missing


def look_grade_settings(sky: dict[str, float] | None = None) -> dict[str, float]:
    """Mood-aware filmic highlight recovery and bloom settings so bright skies/sandbars keep detail."""
    cleaned = rules.clean_sky(sky or {})
    hour = float(cleaned["hour"])
    clouds = float(cleaned["clouds"])
    if clouds >= 7.0 or hour < 5.0 or hour >= 20.0:
        bias = 0.05
    elif hour < 8.5 or hour >= 16.5:
        bias = -0.35
    else:
        bias = -0.18
    return {
        "auto_exposure_bias": bias,
        "local_exposure_highlight_contrast_scale": 0.62,
        "local_exposure_shadow_contrast_scale": 0.88,
        "bloom_intensity": 0.28,
        "bloom_threshold": 1.6,
        "film_slope": 0.88,
        "film_toe": 0.52,
        "film_shoulder": 0.34,
        "vignette_intensity": 0.22,
    }


def ensure_look_grade_volume(unreal: Any, slug: str, sky: dict[str, float] | None = None) -> Any:
    """Create or update an unbound highlight-recovery PostProcessVolume that works alongside UDS."""
    grade = look_grade_settings(sky)
    label = f"AI_Biome_{slug}_LookGrade"
    actors = _actors(unreal)
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    vol = next((a for a in actors if isinstance(a, unreal.PostProcessVolume) and (
        a.get_actor_label() == label or any(str(t) == LOOK_GRADE_TAG for t in a.tags))), None)
    if vol is None:
        vol = sub.spawn_actor_from_class(unreal.PostProcessVolume, unreal.Vector(0.0, 0.0, 0.0))
        vol.set_actor_label(label)
        vol.set_folder_path("Lighting")
    vol.set_editor_property("tags", [unreal.Name(LOOK_GRADE_TAG)])
    vol.set_editor_property("unbound", True)
    vol.set_editor_property("priority", 5.0)
    vol.set_editor_property("enabled", True)
    settings = vol.get_editor_property("settings")
    overrides = {
        "auto_exposure_bias": "override_auto_exposure_bias",
        "local_exposure_highlight_contrast_scale": "override_local_exposure_highlight_contrast_scale",
        "local_exposure_shadow_contrast_scale": "override_local_exposure_shadow_contrast_scale",
        "bloom_intensity": "override_bloom_intensity",
        "bloom_threshold": "override_bloom_threshold",
        "film_slope": "override_film_slope",
        "film_toe": "override_film_toe",
        "film_shoulder": "override_film_shoulder",
        "vignette_intensity": "override_vignette_intensity",
    }
    for prop, val in grade.items():
        try:
            ovr = overrides.get(prop)
            if ovr:
                settings.set_editor_property(ovr, True)
            settings.set_editor_property(prop, float(val))
        except Exception:
            pass
    vol.set_editor_property("settings", settings)
    return vol


def apply(unreal: Any, sky: dict[str, float], *, slug: str | None = None) -> dict[str, Any]:
    """Show this sky. Adds Ultra Dynamic Sky to the level when needed."""
    with unreal.ScopedEditorTransaction("AI Biome Sky"):
        main, weather = install_actors(unreal)
        missing = _set(weather, weather_settings(sky)) if weather else []
        missing += _set(main, sky_settings(sky))
        if slug:
            ensure_look_grade_volume(unreal, slug, sky)
    refresh(unreal)
    return {"sky": rules.clean_sky(sky), "missing": missing}


def _disable_particle_collision(weather: Any, quiet: Any, before: dict[str, Any] | None = None) -> None:
    """Switch UDW particles off CPU collision path buffers so high-speed drone flights don't sheet."""
    try:
        current = weather.get_editor_property("ParticleCollisionMode")
        enum_val = getattr(type(current), "NO_COLLISION", None)
        if enum_val is not None and current != enum_val:
            if before is not None:
                before["ParticleCollisionMode"] = current
            weather.set_editor_property("ParticleCollisionMode", enum_val, quiet)
    except Exception:
        pass


def weather_for_flight(unreal: Any) -> Callable[[], None]:
    """Make falling weather fill the view of a moving camera. Returns what puts the level's own settings back.

    The level is not marked as changed: a render copies the open level, so it sees these values all the same.
    """
    weather, quiet = actor_of(unreal, WEATHER_CLASS), unreal.PropertyAccessChangeNotifyMode.NEVER
    before: dict[str, Any] = {}
    if weather is not None:
        _disable_particle_collision(weather, quiet, before)
    for name, value in FLIGHT_WEATHER.items() if weather is not None else ():
        try:
            now = weather.get_editor_property(name)
            weather.set_editor_property(name, value, quiet)
            before[name] = now
        except Exception:  # a version without this setting
            continue

    def restore() -> None:
        while before:
            name, value = before.popitem()
            try:
                weather.set_editor_property(name, value, quiet)
            except Exception:  # the level was closed meanwhile
                return

    return restore


def refresh(unreal: Any) -> None:
    """The weather reaches the sky a moment after it is set, so let the sky update again a few frames later."""
    state = {"left": 6, "handle": None}

    def _tick(_delta: float) -> None:
        state["left"] -= 1
        if state["left"] > 0:
            return
        unreal.unregister_slate_post_tick_callback(state["handle"])
        main = actor_of(unreal, SKY_CLASS)
        if main is not None:
            main.set_editor_property("RefreshSettings", True)

    state["handle"] = unreal.register_slate_post_tick_callback(_tick)


def find_actors_in_world(unreal: Any, world: Any, name: str) -> list[Any]:
    """All actors of blueprint class ``<name>_C`` inside ``world`` (editor or Play In Editor)."""
    if world is None:
        return [a for a in _actors(unreal) if a.get_class().get_name() == f"{name}_C"]
    actors = unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
    return [a for a in actors if a.get_class().get_name() == f"{name}_C"]


def apply_flight_weather_in_world(unreal: Any, world: Any, *, sky_override: dict[str, float] | None = None,
                                  weather_overrides: dict[str, Any] | None = None) -> bool:
    """Apply sky state and flight-weather overrides directly inside ``world`` (used in PIE renders)."""
    main = next(iter(find_actors_in_world(unreal, world, SKY_CLASS)), None)
    weather = next(iter(find_actors_in_world(unreal, world, WEATHER_CLASS)), None)
    if main is None and weather is None:
        return False
    quiet = unreal.PropertyAccessChangeNotifyMode.NEVER
    if sky_override is not None:
        if weather is not None:
            for prop, val in weather_settings(sky_override).items():
                try:
                    weather.set_editor_property(prop, val, quiet)
                except Exception:
                    continue
        if main is not None:
            for prop, val in sky_settings(sky_override).items():
                try:
                    main.set_editor_property(prop, val, quiet)
                except Exception:
                    continue
    if weather is not None:
        overrides = FLIGHT_WEATHER if weather_overrides is None else weather_overrides
        if overrides:
            _disable_particle_collision(weather, quiet)
        for prop, val in overrides.items():
            try:
                weather.set_editor_property(prop, val, quiet)
            except Exception:
                continue
        for method in (
            "static_properties_snow",
            "static_properties_rain",
            "static_properties_shared_particles",
            "set_shared_weather_particle_parameters",
            "update_active_variables",
            "update_static_variables",
        ):
            try:
                if hasattr(weather, method):
                    getattr(weather, method)()
            except Exception:
                try:
                    weather.call_method(method)
                except Exception:
                    pass
    if main is not None:
        try:
            main.set_editor_property("RefreshSettings", True)
        except Exception:
            pass
    return True


def follow_weather_camera(unreal: Any, world: Any, weather: Any = None) -> bool:
    """Keep UDW falling snow/rain centered on the active PIE/Sequencer camera anywhere in the map."""
    if world is None:
        return False
    if weather is None:
        weather = next(iter(find_actors_in_world(unreal, world, WEATHER_CLASS)), None)
    if weather is None:
        return False

    cam_loc = cam_fwd = None
    try:
        pcm = unreal.GameplayStatics.get_player_camera_manager(world, 0)
        if pcm is not None:
            cam_loc = pcm.get_camera_location()
            rot = pcm.get_camera_rotation()
            cam_fwd = rot.get_forward_vector() if hasattr(rot, "get_forward_vector") else unreal.MathLibrary.get_forward_vector(rot)
    except Exception:
        pass
    if cam_loc is None:
        try:
            cines = unreal.GameplayStatics.get_all_actors_of_class(world, unreal.CineCameraActor)
            if cines:
                cam_loc = cines[0].get_actor_location()
                cam_fwd = cines[0].get_actor_forward_vector()
        except Exception:
            pass
    if cam_loc is None or cam_fwd is None:
        return False

    quiet = unreal.PropertyAccessChangeNotifyMode.NEVER
    try:
        weather.set_editor_property("ApplyCustomWeatherParticleCameraTransform", True, quiet)
        weather.set_editor_property("CustomWeatherParticleCameraLocation", cam_loc, quiet)
        weather.set_editor_property("CustomWeatherParticleCameraForwardVector", cam_fwd, quiet)
    except Exception:
        return False
    for method in ("ef_update_custom_weather_particle_camera", "update_weather_particles_parent_location"):
        try:
            if hasattr(weather, method):
                getattr(weather, method)()
        except Exception:
            try:
                weather.call_method(method)
            except Exception:
                pass
    return True


def read(unreal: Any) -> dict[str, float] | None:
    """The sky in the level, or None when Ultra Dynamic Sky is not in it."""
    actors = _actors(unreal)
    main, weather = actor_of(unreal, SKY_CLASS, actors), actor_of(unreal, WEATHER_CLASS, actors)
    if main is None:
        return None
    names = (*SKY_PROPS.values(), "TimeOfDay", "SunYaw", "UseAuroras", "AuroraIntensity", "CloudCoverage", "Fog", "DustAmount")
    return sky_from_settings({n: main.get_editor_property(n) for n in names},
                             {n: weather.get_editor_property(n) for n in WEATHER_PROPS.values()} if weather else None)

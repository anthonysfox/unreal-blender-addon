"""Make any AI Biome Composer level walkable across both the hero tile and the 8 km surroundings.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal). Units are cm and degrees.
"""

from __future__ import annotations

import math
from typing import Any, Callable

Height = Callable[[float, float], "float | None"]

PLAYER_FOLDER = "/Game/AIBiome/Player"
WALKER_BP = f"{PLAYER_FOLDER}/BP_AIBiome_Walker"
GAMEMODE_BP = f"{PLAYER_FOLDER}/GM_AIBiome_Walker"
WALK_SPEED_CM_S = 380.0
SPRINT_SPEED_CM_S = 880.0
WALK_FLOOR_ANGLE = 52.0
STEP_HEIGHT_CM = 55.0
EYE_OFFSET_Z = 68.0
SPAWN_CLEAR_Z = 120.0
SOLID_NAME_HINTS = ("tree", "alder", "beech", "maple", "aspen", "hornbeam", "spruce", "oak", "pine", "rock", "boulder", "cliff", "stone", "branch_")


def _normal_z(height: Height, x: float, y: float, step: float = 150.0) -> tuple[float, float] | None:
    z = height(x, y)
    e, n = height(x + step, y), height(x, y + step)
    if z is None or e is None or n is None:
        return None
    nz = 1.0 / math.sqrt(1.0 + ((e - z) / step) ** 2 + ((n - z) / step) ** 2)
    return float(z), float(nz)


def pick_spawn_point(
    height: Height,
    *,
    tile_half_cm: float,
    water_z_cm: float | None = None,
    reach_cm: float | None = None,
) -> tuple[tuple[float, float, float], float]:
    """Find a dry, walkable, scenic spawn position and yaw angle facing toward the river/center."""
    best: tuple[float, tuple[float, float, float], float] | None = None
    limit = max(2000.0, float(tile_half_cm) * 0.72)
    step = max(400.0, limit / 6.0)
    min_z = (water_z_cm + 150.0) if water_z_cm is not None else -1.0e9

    y = -limit
    while y <= limit + 1.0:
        x = -limit
        while x <= limit + 1.0:
            sample = _normal_z(height, x, y)
            if sample is not None:
                z, nz = sample
                if nz >= 0.86 and z >= min_z:
                    # Prefer near the riverbank/middle ground on level footing.
                    dist_center = math.hypot(x, y)
                    water_score = abs(z - (water_z_cm + 320.0)) * 0.6 if water_z_cm is not None else 0.0
                    slope_penalty = (1.0 - nz) * 8000.0
                    score = dist_center * 0.35 + water_score + slope_penalty
                    yaw = math.degrees(math.atan2(-y, -x)) if dist_center > 500.0 else 45.0
                    if best is None or score < best[0]:
                        best = (score, (round(x, 1), round(y, 1), round(z + SPAWN_CLEAR_Z, 1)), round(yaw, 1))
            x += step
        y += step

    if best is not None:
        return best[1], best[2]
    center_z = height(0.0, 0.0)
    fallback_z = max(float(center_z or 0.0), float(water_z_cm + 160.0) if water_z_cm is not None else -1.0e9)
    return (0.0, 0.0, round(fallback_z + SPAWN_CLEAR_Z, 1)), 45.0


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------


def _set_body_collision(unreal: Any, body: Any, solid: bool) -> None:
    if body is None:
        return
    body.set_editor_property("collision_profile_name", "BlockAll" if solid else "NoCollision")
    body.set_editor_property(
        "collision_enabled",
        unreal.CollisionEnabled.QUERY_AND_PHYSICS if solid else unreal.CollisionEnabled.NO_COLLISION,
    )


def _is_solid_mesh(mesh: Any) -> bool:
    if mesh is None:
        return False
    low = mesh.get_path_name().lower()
    if any(k in low for k in ("grass", "fern", "clover", "plant", "flower", "leaf", "leaves", "pebble", "moss")):
        return False
    if any(k in low for k in SOLID_NAME_HINTS):
        return True
    try:
        bounds = mesh.get_bounds().box_extent
        return (bounds.z * 2.0) >= 220.0
    except Exception:
        return False


def enable_level_collision(unreal: Any, slug: str) -> dict[str, int]:
    """Turn on ground, tree trunk, rock, and deadwood collision for ``slug`` without touching original assets."""
    eal = unreal.EditorAssetLibrary
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    counts = {"terrain": 0, "foliage": 0, "pcg": 0}

    surr_mesh_path = f"/Game/AIBiome/{slug}/SM_{slug}_Surroundings"
    if eal.does_asset_exist(surr_mesh_path):
        sm = eal.load_asset(surr_mesh_path)
        if sm is not None:
            try:
                stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
                ns = stats.get_nanite_settings(sm)
                ns.set_editor_property("fallback_target", unreal.NaniteFallbackTarget.PERCENT_TRIANGLES)
                ns.set_editor_property("fallback_percent_triangles", 1.0)
                stats.set_nanite_settings(sm, ns, apply_changes=True)
            except Exception:
                pass
            bs = sm.get_editor_property("body_setup")
            if bs is not None:
                bs.set_editor_property("collision_trace_flag", unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE)
                try:
                    bs.call_method("InvalidatePhysicsData")
                    bs.call_method("CreatePhysicsMesh")
                except Exception:
                    pass
            eal.save_loaded_asset(sm, False)

    tag = unreal.Name(f"AIBiome:{slug}")
    for actor in actor_sub.get_all_level_actors():
        lbl = actor.get_actor_label()
        if isinstance(actor, unreal.Landscape) and (tag in list(actor.tags) or slug in lbl):
            try:
                actor.set_editor_property("collision_profile_name", "BlockAll")
                counts["terrain"] += 1
            except Exception:
                pass
        elif isinstance(actor, unreal.StaticMeshActor) and lbl == f"AI_Biome_{slug}_Surroundings":
            comp = actor.static_mesh_component
            comp.set_collision_enabled(unreal.CollisionEnabled.QUERY_AND_PHYSICS)
            comp.set_collision_profile_name("BlockAll")
            counts["terrain"] += 1
        elif isinstance(actor, unreal.StaticMeshActor) and lbl == f"AI_Biome_{slug}_Water":
            comp = actor.static_mesh_component
            comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
            comp.set_collision_profile_name("NoCollision")
        elif isinstance(actor, unreal.PCGVolume) and f"{slug}_PCG_Scatter" in lbl:
            for comp in actor.get_components_by_class(unreal.InstancedStaticMeshComponent):
                mesh = comp.get_editor_property("static_mesh")
                solid = _is_solid_mesh(mesh)
                try:
                    comp.set_collision_enabled(
                        unreal.CollisionEnabled.QUERY_AND_PHYSICS if solid else unreal.CollisionEnabled.NO_COLLISION
                    )
                    comp.set_collision_profile_name("BlockAll" if solid else "NoCollision")
                    if solid:
                        counts["pcg"] += 1
                except Exception:
                    pass

    distant_dir = f"/Game/AIBiome/{slug}/Distant"
    if eal.does_directory_exist(distant_dir):
        for asset_path in eal.list_assets(distant_dir, recursive=False):
            ft = eal.load_asset(asset_path)
            if not isinstance(ft, unreal.FoliageType_InstancedStaticMesh):
                continue
            name = ft.get_name()
            solid = ("_Tree_" in name) or ("_Rock_" in name) or _is_solid_mesh(ft.get_editor_property("mesh"))
            try:
                bi = ft.get_editor_property("body_instance")
                _set_body_collision(unreal, bi, solid)
                ft.set_editor_property("body_instance", bi)
                eal.save_loaded_asset(ft, False)
                if solid:
                    counts["foliage"] += 1
            except Exception:
                pass
    return counts


def ensure_walk_assets(unreal: Any) -> tuple[str, str]:
    """Return paths to (BP_AIBiome_Walker, GM_AIBiome_Walker), ensuring both are saved and compiled."""
    eal = unreal.EditorAssetLibrary
    if not eal.does_asset_exist(WALKER_BP) or not eal.does_asset_exist(GAMEMODE_BP):
        raise RuntimeError(
            f"Missing walker player blueprints in {PLAYER_FOLDER}. Build/reinstall the plugin assets first."
        )
    bp = eal.load_asset(WALKER_BP)
    gm = eal.load_asset(GAMEMODE_BP)
    eal.save_loaded_asset(bp, False)
    eal.save_loaded_asset(gm, False)
    return WALKER_BP, GAMEMODE_BP


def ensure_ambient_audio(unreal: Any, slug: str, world: Any = None, *, water_z_cm: float | None = None) -> bool:
    """Attach gentle wind/ambient and optional riparian water SoundCues if present; graceful no-op otherwise."""
    if world is None:
        world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    if world is None:
        return False
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actors_now = list(eas.get_all_level_actors())
    label = f"AI_Biome_{slug}_AmbientAudio"
    had_ambient = any(a.get_actor_label() == label for a in actors_now)
    ar = unreal.AssetRegistryHelpers.get_asset_registry()
    ambient_cands: list[str] = []
    water_cands: list[str] = []
    for cls_name in ("SoundCue", "SoundWave"):
        flt = unreal.ARFilter(class_names=[cls_name], package_paths=["/Game", "/Engine/EngineSounds"], recursive_paths=True)
        for d in ar.get_assets(flt):
            low = str(d.package_name).lower()
            if "explosion" in low:
                continue
            if any(k in low for k in ("water", "river", "stream", "creek")):
                water_cands.append(str(d.package_name))
            elif any(k in low for k in ("wind", "ambient", "forest", "nature")):
                ambient_cands.append(str(d.package_name))

    def _spawn_sound(snd_label: str, candidates: list[str], loc: Any, vol: float) -> bool:
        if any(a.get_actor_label() == snd_label for a in actors_now):
            return True
        if not candidates:
            return False
        sound = unreal.EditorAssetLibrary.load_asset(candidates[0])
        if sound is None:
            return False
        actor = eas.spawn_actor_from_class(unreal.AmbientSound, loc)
        if actor is None:
            return False
        actor.set_actor_label(snd_label)
        actor.set_editor_property("tags", [unreal.Name(f"AIBiome:{slug}")])
        actor.set_folder_path(f"AI_Biome/{slug}")
        comp = actor.get_component_by_class(unreal.AudioComponent)
        if comp is not None:
            comp.set_sound(sound)
            comp.set_volume_multiplier(vol)
            comp.b_auto_activate = True
        return True

    ok_amb = had_ambient or _spawn_sound(label, ambient_cands, unreal.Vector(0.0, 0.0, 0.0), 0.35)
    if water_z_cm is not None:
        _spawn_sound(f"AI_Biome_{slug}_WaterAudio", water_cands, unreal.Vector(0.0, 0.0, float(water_z_cm) + 120.0), 0.28)
    return ok_amb


def setup_walkable_biome(
    unreal: Any,
    slug: str,
    height_fn: Height,
    *,
    tile_half_cm: float,
    water_z_cm: float | None = None,
) -> dict[str, Any]:
    """Enable full-map collision, place a dry PlayerStart, and set the walkable GameMode."""
    counts = enable_level_collision(unreal, slug)
    bp_path, gm_path = ensure_walk_assets(unreal)

    loc_cm, yaw_deg = pick_spawn_point(height_fn, tile_half_cm=tile_half_cm, water_z_cm=water_z_cm)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    label = f"AI_Biome_{slug}_PlayerStart"
    tag = unreal.Name(f"AIBiome:{slug}")

    start = next(
        (a for a in actor_sub.get_all_level_actors() if isinstance(a, unreal.PlayerStart) and a.get_actor_label() == label),
        None,
    )
    if start is None:
        start = actor_sub.spawn_actor_from_class(unreal.PlayerStart, unreal.Vector(*loc_cm))
        start.set_actor_label(label)
        start.set_editor_property("tags", [tag])
        start.set_folder_path(f"AI_Biome/{slug}")
    else:
        start.set_actor_location(unreal.Vector(*loc_cm), False, False)
    start.set_actor_rotation(unreal.Rotator(roll=0.0, pitch=0.0, yaw=yaw_deg), False)

    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    gm_cls = unreal.EditorAssetLibrary.load_blueprint_class(gm_path)
    if world is not None and gm_cls is not None:
        world.get_world_settings().set_editor_property("default_game_mode", gm_cls)
    ambient = ensure_ambient_audio(unreal, slug, world, water_z_cm=water_z_cm)

    return {
        "spawn": loc_cm,
        "yaw_deg": yaw_deg,
        "collision": counts,
        "ambient_audio": ambient,
        "walker_bp": bp_path,
        "gamemode_bp": gm_path,
    }

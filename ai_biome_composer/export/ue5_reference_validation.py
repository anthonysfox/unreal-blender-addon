"""REFERENCE_CLEARING inspection. Optional diagnostic overrides are restored before timing. Start in a foreground realtime Lit perspective viewport."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import statistics
import struct
import time

from . import ue5_environment as env
from . import ue5_reference_biome as reference
from . import ue5_validation_report as reports
from ..core.spatial_ecology import SpatialSurvey

_active = None


def _views(recipe):
    if recipe.get("preset") != reference.PRESET:
        raise ValueError("Expected a saved REFERENCE_CLEARING recipe")
    saved = {v["id"]: v for v in recipe["cameras"]}
    water = recipe.get("water")
    canonical = reference.reference_cameras(water=water if (water or "stream_bank" in saved) else None)
    views = {}
    for view in canonical:
        old = saved[view["id"]]
        if any(old[k] != v for k, v in view.items()):
            raise ValueError("Camera recipe differs from canonical " + view["id"])
        views[view["id"]] = dict(view, position_cm=old["position_cm"], look_at_cm=old["look_at_cm"])
    return views


def _aerial_views(wide):
    """Rise above the same XY, retaining the lens and target. Never add PCG camera exclusions."""
    result = {}
    for name, altitude in reports.AERIAL_HEIGHTS.items():
        x, y, z = wide["position_cm"]
        position = [x, y, z + 100 * (altitude - wide["position_m"][2])]
        result[name] = dict(wide, id=name, position_cm=position,
                            position_m=[*wide["position_m"][:2], altitude])
    return result


def _forbidden(path):
    return path.casefold().startswith("/game/megaplant_library/")


def _palette(assets, exists):
    missing = set(assets["missing"])
    groups = dict(assets["slots"], Ground=list(assets["ground"].values()),
                  GroundB=list(assets.get("ground_secondary", {}).values()))
    for slot, (minimum, _) in dict(reference.LIMITS, Ground=(1, 1)).items():
        if len({reference._pack_key(p) for p in groups.get(slot, [])}) < minimum:
            missing.add(slot)
    selected = set()
    for slot, paths in groups.items():
        for path in paths:
            if _forbidden(path):
                selected.add(path)
            if not exists(path):
                missing.add(slot)
    return sorted(missing), sorted(selected)


@contextmanager
def _game_view(editor, key):
    if editor.get_pilot_level_actor(key):
        raise RuntimeError("Eject the piloted actor before validation")
    pose = editor.get_level_viewport_camera_info(key)
    fov = editor.get_level_viewport_fov(key)
    game = editor.editor_get_game_view(key)
    if not pose or not fov:
        raise RuntimeError("No active level viewport")
    try:
        editor.editor_set_game_view(True, key)
        yield
    finally:
        try:
            editor.set_level_viewport_camera_info(*pose, key)
        finally:
            try:
                editor.set_level_viewport_fov(fov, key)
            finally:
                editor.editor_set_game_view(game, key)


def _png_ready(path, size=(1920, 1080)):
    try:
        with path.open("rb") as stream:
            header = stream.read(24)
            if len(header) < 24:
                return False
            if header[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", header[16:24]) != size:
                raise ValueError(f"Expected {size[0]}×{size[1]} PNG at {path}")
            stream.seek(-8, 2)
            return stream.read(4) == b"IEND"
    except (FileNotFoundError, PermissionError):
        return False


# ---- Unreal side ----

def _foreground():
    import ctypes

    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = ctypes.c_void_p
    pid = ctypes.c_ulong()
    user.GetWindowThreadProcessId(ctypes.c_void_p(user.GetForegroundWindow()), ctypes.byref(pid))
    return pid.value == os.getpid()


def _shaders(ue, landscape, rocks):
    from . import ue5_landscape_material as ground, ue5_rock_material as rock

    result = {}
    for role, module, assigned in (("ground", ground, [landscape.get_editor_property("landscape_material")]),
                                   ("rock", rock, rocks)):
        for instance in assigned:
            mat = instance.get_base_material() if instance else None
            if not mat:
                result[f"Missing {role}"] = dict(role=role)
                continue
            path = mat.get_path_name()
            if path in result:
                continue
            row = result[path] = dict(role=role, name=mat.get_name(), instance=instance.get_path_name(),
                                     version=ue.EditorAssetLibrary.get_metadata_tag(mat, module.VERSION_TAG))
            mel = ue.MaterialEditingLibrary
            row["errors"] = len(mel.get_material_error_expressions(mat))
            try:
                stats = mel.get_statistics(instance)
            except Exception as exc:
                # UE raises on failed instance compilation. Keep the failure in the report.
                row["statistics_error"] = str(exc)
                row["errors"] = row["errors"] or None
                stats = None
                ue.log_error(f"{path} — {exc}")
            if stats:
                row.update(pixel=stats.num_pixel_shader_instructions, vertex=stats.num_vertex_shader_instructions)
            ue.log(f"{role} {row['name']} v{row['version']} · {row['errors']} errors · "
                   f"pixel / vertex instructions {row.get('pixel')} / {row.get('vertex')}")
    return result


def _scene_integrity(ue, slug, landscape, views, recipe, centre):
    """Look at what was actually built, not only at the recipe."""
    from .ue5_rock_placement import read_heights

    wmod = reference._load_sibling("ue5_water")
    heights = read_heights(ue, landscape)
    samples = recipe.get("terrain_samples_m")
    actors = {a.get_actor_label(): a
              for a in ue.get_editor_subsystem(ue.EditorActorSubsystem).get_all_level_actors()}
    result = {
        "terrain_error_cm": round(wmod.terrain_error_cm(samples, heights, centre), 2) if samples else None,
        "cameras_below_ground": sorted(
            name for name, v in views.items()
            if v["position_cm"][2] < heights(*v["position_cm"][:2]) + 20),
        "surroundings": sorted(label for label in actors if label.endswith("_Surroundings")),
        "water_requested": bool(recipe.get("water_requested")),
    }
    if env.environment_mode(recipe) == env.FULL:
        actor = actors.get(f"AI_Biome_{slug}_Surroundings")
        mesh = actor.static_mesh_component.get_editor_property("static_mesh") if isinstance(actor, ue.StaticMeshActor) else None
        result["surroundings_mesh"] = bool(mesh and mesh.get_name() == f"SM_{slug}_Surroundings")
    water = recipe.get("water") or {}
    if result["water_requested"] and water.get("creek_path") and water.get("water_z_samples_cm"):
        actor = actors.get(wmod.stream_label(slug))
        stream = wmod.evaluate_stream_geometry(water["creek_path"], water["spec"], water["water_z_samples_cm"],
                                               heights, centre_cm=centre)
        stream.update(mesh_present=bool(actor and actor.static_mesh_component.get_editor_property("static_mesh")),
                      max_cut_m=water.get("max_cut_m"), cut_exceeded=bool(water.get("cut_exceeded")))
        result["stream"] = stream
        if water.get("extended_creek_path") and water.get("extended_water_z_samples_cm"):
            try:
                from . import ue5_surroundings as hills, ue5_rock_placement as placement
                from .ue5_studio_controller import StudioSession

                hills_file = StudioSession(slug)._hills_file(slug)
                if hills_file.is_file():
                    near_fn = hills.near_heights(placement, hills.read_pack(hills_file))
                    result["stream_extension"] = wmod.evaluate_stream_geometry(
                        water["extended_creek_path"], water["spec"], water["extended_water_z_samples_cm"],
                        near_fn, centre_cm=centre, min_abs_m=126.0, half_tile_m=300.0,
                        clamp_to_tile=False, tolerance_cm=15.0)
            except Exception as exc:
                result["stream_extension"] = {"checked": 0, "error": str(exc)}
    return result


def _rock(transform, box):
    centre = transform.transform_location((box.min + box.max) * .5)
    scale = transform.scale3d
    radius = min(abs(scale.x * (box.max.x - box.min.x)), abs(scale.y * (box.max.y - box.min.y))) / 2
    return centre.x, centre.y, radius


def _inspect(ue, slug, assets, views, report, *, water=None, recipe=None):
    from .ue5_fab_wirer import find_landscape

    landscape, _ = find_landscape(ue, slug)
    rock_materials = []
    missing, selected = _palette(assets, ue.EditorAssetLibrary.does_asset_exist)
    slots = assets["slots"]
    lookup = {path: slot for slot, paths in slots.items() for path in paths}
    counts = {slot: dict(tile=0, local=0) for slot in slots}
    heights = {"GrassMeshes": [], "FernMeshes": []}
    plants, hero, rocks, spawned = [], [], [], set()
    distant_trees = 0
    water_instances = []
    check_water = bool(water and water.get("creek_path") and water.get("water_z_samples_cm"))
    v = views["rock_foliage"]
    x, y = v["position_cm"][:2]
    cx, cy = (p - 100 * m for p, m in zip((x, y), v["position_m"]))
    survey = SpatialSurvey(cx, cy)
    actors = ue.get_editor_subsystem(ue.EditorActorSubsystem)
    start = time.monotonic()
    for actor in actors.get_all_level_actors():
        for component in actor.get_components_by_class(ue.StaticMeshComponent):
            mesh = component.get_editor_property("static_mesh")
            if not mesh:
                continue
            path = mesh.get_path_name().split(".")[0]
            instanced = isinstance(component, ue.InstancedStaticMeshComponent)
            n = component.get_instance_count() if instanced else 1
            if n and _forbidden(path):
                spawned.add(path)
            slot = lookup.get(path)
            if not slot:
                continue
            if slot == "BoulderMeshes" and n and (instanced or actor.get_actor_label() == slug + "_rock_foliage"):
                rock_materials.append(component.get_material(0))
            box = mesh.get_bounding_box()
            if not instanced:
                if slot == "BoulderMeshes" and actor.get_actor_label() == slug + "_rock_foliage":
                    hero.append(_rock(component.get_world_transform(), box))
                continue
            for i in range(n):
                if i % 128 == 0 and time.monotonic() - start > .005:
                    yield
                    start = time.monotonic()
                t = component.get_instance_transform(i, True)
                p = t.translation
                if abs(p.x - cx) > 12500 or abs(p.y - cy) > 12500:
                    if slot == "TreeMeshes" and isinstance(actor, ue.InstancedFoliageActor):
                        distant_trees += 1
                    continue
                counts[slot]["tile"] += 1
                survey.add(slot, p.x, p.y)
                if check_water:
                    water_instances.append((slot, p.x, p.y, p.z))
                counts[slot]["local"] += (p.x - x)**2 + (p.y - y)**2 <= 500**2
                if slot in heights:
                    heights[slot].append(abs(t.scale3d.z) * (box.max.z - box.min.z))
                    plants.append((p.x, p.y))
                elif slot == "BoulderMeshes":
                    rocks.append(_rock(t, box))
    report["spatial"] = yield from survey.measure()
    if check_water:
        wmod = reference._load_sibling("ue5_water")
        report["water_integrity"] = wmod.evaluate_water_integrity(
            water_instances, water["creek_path"], water["spec"],
            water["water_z_samples_cm"], centre_cm=(cx, cy))
    if recipe and (recipe.get("terrain_samples_m") or recipe.get("water_requested")):
        report["scene_integrity"] = _scene_integrity(ue, slug, landscape, views, recipe, (cx, cy))
        if env.environment_mode(recipe) == env.FULL:
            report["scene_integrity"]["distant_trees"] = distant_trees
    report.update(missing_asset_slots=missing, megaplant_selected=selected, megaplant_spawned=sorted(spawned),
                  shaders=_shaders(ue, landscape, rock_materials), slots={}, clearance={})
    for slot, scopes in counts.items():
        data = report["slots"][slot] = {k: dict(count=n, per_m2=n / reports.AREAS[k]) for k, n in scopes.items()}
        if heights.get(slot):
            data["median_height_cm"] = round(statistics.median(heights[slot]), 2)
    # Stable spatial sample independent of actor enumeration order.
    rocks.sort()
    for group, sample in (("hero", hero), ("scatter", rocks[::max(1, math.ceil(len(rocks) / 16))])):
        total = 0
        minimum = None
        for rock in sample:
            for i in range(0, len(plants), 8192):
                part = reports.clearance([rock], plants[i:i+8192])
                total += part["deep_pairs"]
                minimum = part["min_cm"] if minimum is None else min(minimum, part["min_cm"])
                if time.monotonic() - start > .005:
                    yield
                    start = time.monotonic()
        report["clearance"][group] = dict(rocks=len(sample), plants=len(plants), min_cm=minimum, deep_pairs=total)


def _settle(ue, editor, key, view):
    location = ue.Vector(*view["position_cm"])
    rotation = ue.MathLibrary.find_look_at_rotation(location, ue.Vector(*view["look_at_cm"]))
    fov = math.degrees(2 * math.atan(view["sensor_width_mm"] / (2 * view["focal_length_mm"])))
    editor.set_level_viewport_camera_info(location, rotation, key)
    editor.set_level_viewport_fov(fov, key)
    editor.editor_invalidate_viewports()
    registry = ue.AssetRegistryHelpers.get_asset_registry()

    def stable():
        pos, rot = editor.get_level_viewport_camera_info(key)
        return (editor.editor_get_game_view(key) and abs(editor.get_level_viewport_fov(key) - fov) < .01
                and all(abs(getattr(pos, k) - getattr(location, k)) < .1 for k in ("x", "y", "z"))
                and all(abs(math.remainder(getattr(rot, k) - getattr(rotation, k), 360)) < .01
                        for k in ("pitch", "yaw", "roll")) and not registry.is_loading_assets())

    start, frames = time.monotonic(), 0
    while frames < 30 or time.monotonic() - start < 3:
        yield
        if stable():
            frames += 1
        else:
            start, frames = time.monotonic(), 0
    return stable


def _capture(ue, editor, key, path, view):
    stable = yield from _settle(ue, editor, key, view)
    task = ue.AutomationLibrary.take_high_res_screenshot(1920, 1080, str(path))
    while True:
        yield
        if not stable():
            raise RuntimeError("Viewport changed during capture")
        if task and task.is_task_done() and _png_ready(path):
            return


def _component_opacity_clip(component):
    try:
        mat = component.get_material(0)
        if not mat:
            return None
        bpo = mat.get_editor_property("base_property_overrides")
        if bpo and bpo.get_editor_property("override_opacity_mask_clip_value"):
            return round(float(bpo.get_editor_property("opacity_mask_clip_value")), 4)
    except Exception:
        pass
    return None


def _cover_audit(ue, recipe, report):
    rows = []
    for slot, mesh, component in reference._cover_components(ue, report["slug"], recipe["assets"]["slots"]):
        if slot not in ("GrassMeshes", "FernMeshes") or not component.get_instance_count():
            continue
        start, end = component.get_cull_distances()
        row = dict(slot=slot, mesh=mesh.get_name(), count=component.get_instance_count(),
                   lod_scale=component.get_lod_distance_scale(), cull_cm=[start, end],
                   wpo_disable_cm=component.get_editor_property("world_position_offset_disable_distance"),
                   evaluate_wpo=component.get_editor_property("evaluate_world_position_offset"))
        clip = _component_opacity_clip(component)
        if clip is not None:
            row["opacity_mask_clip"] = clip
        rows.append(row)
    return rows


@contextmanager
def _legacy_cover_setting(ue, slug, slots, setting):
    """Isolate one legacy setting without saving changes, including on timeout or cancellation."""
    scatter = reference._load_sibling("ue5_pcg_scatter")
    with ExitStack() as restore:
        for slot, _, component in reference._cover_components(ue, slug, slots):
            if slot not in scatter.RICH_COVER_LODS:
                continue
            if setting == "wpo":
                setter = component.set_world_position_offset_disable_distance
                restore.callback(setter, component.get_editor_property("world_position_offset_disable_distance"))
                setter(scatter.SLOT_RULES[slot]["wpo_disable_distance"])
            elif setting == "lod":
                restore.callback(component.set_lod_distance_scale, component.get_lod_distance_scale())
                component.set_lod_distance_scale(scatter.REFERENCE_LOD_SCALES[slot])
            elif setting == "clip":
                for idx in range(int(component.get_num_materials())):
                    current = component.get_material(idx)
                    if not current:
                        continue
                    try:
                        parent = current.get_editor_property("parent")
                    except Exception:
                        parent = None
                    if parent:
                        restore.callback(component.set_material, idx, current)
                        component.set_material(idx, parent)
        yield


def _passes(ue, editor, key, folder, recipe, report):
    views = {**report["cameras"], **report.get("aerial_views", {})}
    with _game_view(editor, key):
        for name, view in views.items():
            yield from _capture(ue, editor, key, folder / (name + ".png"), view)
        if report.get("probe_cover"):
            probe_settings = ["wpo", "lod"]
            if (report.get("cover_visibility") or {}).get("opacity_mask_clip"):
                probe_settings.append("clip")
            for setting in probe_settings:
                with _legacy_cover_setting(ue, report["slug"], recipe["assets"]["slots"], setting):
                    yield from _capture(ue, editor, key, folder / f"wide_legacy_{setting}.png",
                                        views["wide_establishing"])
        if "cover_visibility" in report:
            report["cover_components"] = _cover_audit(ue, recipe, report)
        yield from _inspect(ue, report["slug"], recipe["assets"], views, report, water=recipe.get("water"), recipe=recipe)
        timed_views = list(reports.TIMED)
        if "stream_bank" in views and "stream_bank" not in timed_views:
            timed_views.append("stream_bank")
        timed_views.extend(report.get("aerial_views", {}))
        for name in timed_views:
            stable = yield from _settle(ue, editor, key, views[name])
            start, frames = time.perf_counter(), 0
            while True:
                yield
                elapsed = time.perf_counter() - start
                if not stable():
                    raise RuntimeError("Viewport changed during measurement")
                frames += 1
                if elapsed >= 4:
                    report["performance"][name] = dict(frames=frames, seconds=elapsed,
                                                       ms=1000 * elapsed / frames, fps=frames / elapsed)
                    break


def run_reference_validation(session=None, *, baseline=None, profile=None, promote=None, on_done=None,
                             probe_cover=False):
    """Return the new folder immediately. baseline is a JSON path, promote a fresh name."""
    import unreal as ue
    global _active
    from . import ue5_cinematic_render
    if _active is not None or ue5_cinematic_render._active is not None:
        raise RuntimeError("Validation or stills render already running")
    world_api = ue.get_editor_subsystem(ue.UnrealEditorSubsystem)
    world = world_api.get_editor_world()
    slug = world.get_name()
    if session is None:
        session = reference._load_sibling("ue5_studio_controller").StudioSession(slug)
    if session.slug and session.slug != slug:
        raise ValueError("Studio selection differs from the open level")
    recipe = session.read_recipe(slug) or {}
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    selected = reports.profile_name({"profile": recipe.get("validation_profile", "realtime_strict")}, profile)
    report = dict(environment_mode=env.environment_mode(recipe), ground_detail=recipe.get("ground_detail", "reference"),
                  run_id=run_id, slug=slug, cameras=_views(recipe), performance={}, profile=selected,
                  timing_source="foreground Game View editor viewport cadence")
    if recipe.get("cover_visibility"):
        report.update(cover_visibility=recipe["cover_visibility"], probe_cover=probe_cover,
                      aerial_views=_aerial_views(report["cameras"]["wide_establishing"]))
    elif probe_cover:
        raise ValueError("Cover diagnostics require a fresh 4G.2b rich build")
    locked = reports.read(baseline) if baseline else None
    if locked is not None:
        reports.check_environment(locked, report)
    saved = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_saved_dir()))
    folder = saved / "AIBiome" / "validation" / run_id
    folder.mkdir(parents=True)
    editor = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
    key = editor.get_active_viewport_config_key()
    steps = _passes(ue, editor, key, folder, recipe, report)
    deadline = time.monotonic() + 240

    def tick(_delta):
        global _active
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError("Validation timed out")
            if (world_api.get_editor_world() != world or editor.get_active_viewport_config_key() != key
                    or not _foreground()):
                raise RuntimeError("Keep the original level viewport active and Unreal in the foreground")
            if next(steps, False) is None:  # Bare yields resume on the next Slate frame.
                return
            report["status"], report["gates"] = reports.publish(folder, report, locked)
            reports._write(folder / "report.json", report)
            ue.log(f"Reference validation {report['status']} — {folder}")
            if promote:
                ue.log(f"Locked {reports.promote_baseline(folder / 'report.json', promote)}")
        except Exception as exc:
            report["error"] = str(exc)
            ue.log_error(f"Validation: {exc} ({folder})")
        finally:
            if "status" in report or "error" in report:
                try:
                    steps.close()
                finally:
                    handle, _active = _active, None
                    ue.unregister_slate_post_tick_callback(handle)
                    if on_done:
                        on_done(report)

    _active = ue.register_slate_post_tick_callback(tick)
    return folder


def validate_after_build(session, **options):
    """Pass as run_reference_biome(session, on_done=validate_after_build(session))."""
    def done(result):
        if result["ok"]:
            run_reference_validation(session, **options)
    return done

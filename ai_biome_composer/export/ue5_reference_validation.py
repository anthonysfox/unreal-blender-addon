"""REFERENCE_CLEARING inspection. Optional diagnostic overrides are restored before timing. Start in a foreground realtime Lit perspective viewport."""

from bisect import bisect_right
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

# Native Nanite ray tracing overflowed both stream-out buffers during the _5
# render. Use fallback geometry for ray tracing only, independent of raster LOD.
CREEK_RENDER_CVARS = {"r.RayTracing.Nanite.Mode": 0.0}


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


def _flight_view(water, wide, distance):
    """Metres along the creek, 60 m above water, looking 32 m ahead."""
    path = water["extended_creek_path"]
    arc, pts = path["arc_lengths_m"], path["points_m"]
    z = water["extended_water_z_samples_cm"]

    def at(s):
        i = min(len(arc)-2, max(0, bisect_right(arc, s)-1))
        t = (s - arc[i]) / (arc[i+1] - arc[i])
        xy = [100 * (a + t*(b-a)) for a, b in zip(pts[i], pts[i+1])]
        return [*xy, z[i] + t*(z[i+1]-z[i])]

    eye = at(distance - 32)
    eye[2] += 6000
    return dict(wide, position_cm=eye, look_at_cm=at(distance))


def creek_stations(path, spacing=50, half=125):
    """Arc metres at regular stations, both exact square crossings and both tips."""
    arc, points = path["arc_lengths_m"], path["points_m"]
    stations = {float(s) for s in range(0, math.ceil(arc[-1]), spacing)} | {arc[-1]}
    for i, (a, b) in enumerate(zip(points, points[1:])):
        for axis in (0, 1):
            delta = b[axis] - a[axis]
            if not delta:
                continue
            for edge in (-half, half):
                t = (edge - a[axis]) / delta
                if 0 <= t <= 1 and abs(a[1-axis]*(1-t) + b[1-axis]*t) <= half:
                    stations.add(arc[i] + t*(arc[i+1]-arc[i]))
    return sorted(stations)


def creek_keys(water, speed=28):
    """Sample the benchmark route at four keys per second for Sequencer."""
    length = water["extended_creek_path"]["arc_lengths_m"][-1]
    count = math.ceil(length / speed * 4)
    keys = []
    for i in range(count+1):
        s = length*i/count
        view = _flight_view(water, {}, s)
        eye = tuple(view["position_cm"])
        dx, dy, dz = (a-b for a, b in zip(view["look_at_cm"], eye))
        yaw = math.degrees(math.atan2(dy, dx))
        if keys:
            last = keys[-1][2][2]
            yaw = last + math.remainder(yaw-last, 360)
        keys.append((s/speed, eye, (0., math.degrees(math.atan2(dz, math.hypot(dx, dy))), yaw)))
    return keys


def cinematic_creek_keys(water):
    """A 72 s horizon-locked take. Keep the low passes over the channel."""
    length = water["extended_creek_path"]["arc_lengths_m"][-1]
    # Time fraction, height above water in metres, lateral offset. Rise over
    # the wooded seams before descending into the clearing and receiving pool.
    poses = ((0., 38., -6.), (.17, 8., 0.), (.30, 43., 5.), (.49, 9., 0.),
             (.62, 42., -5.), (.81, 8., 0.), (1., 24., 3.))
    count = 72*6

    def at(distance):
        return _flight_view(water, {}, distance)["look_at_cm"]

    # Integrate a continuous speed curve. Slow down through the clearing and
    # at both ends, normalizing total travel to the actual extended arc.
    travel = [0.]
    for i in range(count):
        t = (i+.5)/count
        travel.append(travel[-1] + .35 + math.sin(2*math.pi*t)**2 + .35*math.sin(math.pi*t)**2)
    keys = []
    for i, progress in enumerate(travel):
        t = i/count
        for (a, h0, side0), (b, h1, side1) in zip(poses, poses[1:]):
            if t <= b:
                u = .5 - .5*math.cos(math.pi*(t-a)/(b-a))
                altitude = h0 + u*(h1-h0)
                side = side0 + u*(side1-side0)
                break
        s = -24 + (length+8)*progress/travel[-1]
        centre = at(s)
        before, after = at(s-6), at(s+6)
        eye = [(a + 6*b + c)/8 for a, b, c in zip(before, centre, after)]
        tx, ty = after[0]-before[0], after[1]-before[1]
        lateral = side*100/max(1., math.hypot(tx, ty))
        eye = (eye[0]-ty*lateral, eye[1]+tx*lateral, eye[2]+altitude*100)
        # Ease the look-ahead into the pool, avoiding a hard yaw stop.
        lead = 16 + .36*altitude
        remaining = length-s
        focus = length - max(0., remaining-lead+6)**2/24 if remaining < lead+6 else s+lead
        dx, dy, dz = (v-p for v, p in zip(at(focus), eye))
        yaw = math.degrees(math.atan2(dy, dx))
        if keys:
            previous = keys[-1][2][2]
            yaw = previous + math.remainder(yaw-previous, 360)
        keys.append((i/6, eye, (0., math.degrees(math.atan2(dz, math.hypot(dx, dy))), yaw)))
    return keys


def _flight_metrics(intervals):
    slow = sorted(intervals, reverse=True)
    elapsed = sum(slow)
    return dict(frames=len(slow), seconds=elapsed, fps=len(slow)/elapsed, ms=1000*elapsed/len(slow),
                p95_ms=1000*slow[len(slow)//20], low_1pct_fps=1/statistics.mean(slow[:math.ceil(len(slow)/100)]),
                worst_ms=1000*slow[0])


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
        if mesh and (recipe.get("surroundings") or {}).get("survey_bands"):
            terrain = actor.static_mesh_component
            settings = ue.get_editor_subsystem(ue.StaticMeshEditorSubsystem).get_nanite_settings(mesh)
            result["terrain_render"] = dict(disallow_nanite=terrain.get_editor_property("disallow_nanite"),
                                            fallback_fraction=settings.get_editor_property("fallback_percent_triangles"),
                                            lod0_triangles=mesh.get_num_triangles(0))
    water = recipe.get("water") or {}
    if result["water_requested"] and water.get("creek_path") and water.get("water_z_samples_cm"):
        actor = actors.get(wmod.stream_label(slug))
        stream = wmod.evaluate_stream_geometry(water["creek_path"], water["spec"], water["water_z_samples_cm"],
                                               heights, centre_cm=centre)
        stream.update(mesh_present=bool(actor and actor.static_mesh_component.get_editor_property("static_mesh")),
                      max_cut_m=water.get("max_cut_m"), cut_exceeded=bool(water.get("cut_exceeded")))
        result["stream"] = stream
        if env.environment_mode(recipe) == env.FULL:
            try:
                from . import ue5_surroundings as hills
                from .ue5_studio_controller import StudioSession

                hills_file = StudioSession(slug)._hills_file(slug)
                pack = hills.read_pack(hills_file)
                outer = hills.ring_height_sampler(pack)
                half = hills.tile_half_cm(pack)
                if "terrain_render" in result and actor:
                    result["terrain_render"]["export_triangles"] = 2*(pack["rings"]-1)*pack["segments"]
                    comp = actor.static_mesh_component
                    imported = comp.get_editor_property("static_mesh")
                    box = imported.get_bounding_box()
                    loc = actor.get_actor_location()
                    vertices = wmod.ribbon_mesh_data(water["extended_creek_path"], water["spec"],
                                                     water["extended_water_z_samples_cm"])["vertices"]
                    error = max(abs(fn(p[i] for p in vertices) + (*centre, 0)[i] - getattr(bound, k) - getattr(loc, k))
                                for fn, bound in ((min, box.min), (max, box.max)) for i, k in enumerate("xyz"))
                    instance = comp.get_material(0)
                    master = instance.get_base_material()
                    stream.update(bounds_error_cm=round(error, 3), material=instance.get_path_name(),
                                  visible=comp.is_visible(), triangles=imported.get_num_triangles(0),
                                  shader_errors=len(ue.MaterialEditingLibrary.get_material_error_expressions(master)),
                                  shader_version=ue.EditorAssetLibrary.get_metadata_tag(master, wmod.VERSION_TAG),
                                  expected_shader_version=wmod.BANK_GRAPH_VERSION)

                def ground(x, y):
                    if max(abs(x), abs(y)) <= half:
                        return heights(x + centre[0], y + centre[1])
                    return outer(x, y)

                result["stream_extension"] = wmod.evaluate_exterior_ribbon(
                    water["extended_creek_path"], water["spec"], water["extended_water_z_samples_cm"],
                    ground, half)
                if water["extended_creek_path"].get("natural_reaches"):
                    keys = cinematic_creek_keys(water)
                    result["cinematic"] = dict(
                        keys=len(keys), duration_s=keys[-1][0],
                        min_ground_clearance_cm=round(min(z-ground(x, y) for _, (x, y, z), _ in keys), 2),
                        pool_width_m=2*water["extended_creek_path"]["half_widths_m"][-1])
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
    rush_mesh = ((recipe or {}).get("surroundings") or {}).get("rush_mesh")
    rush_count = 0
    if rush_mesh:
        lookup[rush_mesh] = "GrassMeshes"
    counts = {slot: dict(tile=0, local=0) for slot in slots}
    heights = {"GrassMeshes": [], "FernMeshes": []}
    plants, hero, rocks, spawned = [], [], [], set()
    distant_trees = 0
    transition = dict.fromkeys(report.get("transition_expected", ("GrassMeshes", "FernMeshes")), 0)
    bands = {}
    floating = 0
    if report.get("survey_bands"):
        from . import ue5_surroundings as hills
        from .ue5_studio_controller import StudioSession
        surface = hills.ring_height_sampler(hills.read_pack(StudioSession(slug)._hills_file(slug)))
        for lo, hi in ((0, 10), (10, 40), (40, 100), (100, 160), (160, 300), (300, 500)):
            bands[hi] = dict(area_m2=4*((125+hi)**2-(125+lo)**2), counts=dict.fromkeys(transition, 0))
    blocked = (reference._load_sibling("ue5_water").exterior_water_guard(water)
               if water and water.get("extended_creek_path") and water.get("extended_water_z_samples_cm") else None)
    wet_roots = 0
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
            if (slot == "BoulderMeshes" and n and not isinstance(actor, ue.InstancedFoliageActor)
                    and (instanced or actor.get_actor_label() == slug + "_rock_foliage")):
                rock_materials.append(component.get_material(0))
            box = mesh.get_bounding_box()
            if not instanced:
                if slot == "BoulderMeshes" and actor.get_actor_label() == slug + "_rock_foliage":
                    hero.append(_rock(component.get_world_transform(), box))
                continue
            bottom_offset = 0.
            if bands and slot == "DeadwoodMeshes":
                upright = box.max.z-box.min.z > max(box.max.x-box.min.x, box.max.y-box.min.y)
                bottom_offset = box.min.x if upright else box.min.z
            elif slot == "BoulderMeshes":
                bottom_offset = box.min.z
            for i in range(n):
                if i % 128 == 0 and time.monotonic() - start > .005:
                    yield
                    start = time.monotonic()
                t = component.get_instance_transform(i, True)
                p = t.translation
                if abs(p.x - cx) > 12500 or abs(p.y - cy) > 12500:
                    if slot == "TreeMeshes" and isinstance(actor, ue.InstancedFoliageActor):
                        distant_trees += 1
                    elif slot in transition and isinstance(actor, ue.InstancedFoliageActor):
                        transition[slot] += 1
                        if path == rush_mesh:
                            rush_count += 1
                        if bands:
                            dx, dy = p.x-cx, p.y-cy
                            distance = max(abs(dx), abs(dy))/100-125
                            band = next(limit for limit in bands if distance <= limit)
                            bands[band]["counts"][slot] += 1
                            bottom = p.z + bottom_offset*t.scale3d.z
                            floating += bottom > surface(dx, dy) + 2
                        if slot != "BoulderMeshes" and blocked and blocked(p.x-cx, p.y-cy, p.z + bottom_offset*t.scale3d.z):
                            wet_roots += 1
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
            report["scene_integrity"]["transition"] = transition
            report["scene_integrity"]["transition_wet_roots"] = wet_roots
            if rush_mesh:
                report["scene_integrity"]["rush_count"] = rush_count
            if bands:
                for row in bands.values():
                    row["per_m2"] = {k: n/row["area_m2"] for k, n in row["counts"].items()}
                report["scene_integrity"].update(transition_floating=floating, bands_m=bands)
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


def _creek_probes(ue, editor, key, folder, report, water, wide):
    slug = report["slug"]
    actors = {a.get_actor_label(): a for a in ue.get_editor_subsystem(ue.EditorActorSubsystem).get_all_level_actors()}
    terrain = actors[f"AI_Biome_{slug}_Surroundings"].static_mesh_component
    stream = actors[f"AI_Biome_{slug}_Stream"].static_mesh_component
    fallback = terrain.get_editor_property("disallow_nanite")
    path = water["extended_creek_path"]
    rows = report["creek_stations"] = []
    for i, distance in enumerate(creek_stations(path)):
        name = f"reach_{i:02d}_{distance:06.1f}m"
        high = _flight_view(water, wide, distance)
        target = high["look_at_cm"]
        low = dict(high, position_cm=[b + (a-b)*factor for a, b, factor in
                                      zip(high["position_cm"], target, (.375, .375, .15))])
        rows.append(dict(name=name, arc_m=distance, target_cm=target, low_cm=low["position_cm"],
                         aerial_cm=high["position_cm"]))
        for suffix, view in (("high", high), ("low", low)):
            yield from _capture(ue, editor, key, folder / f"{name}_{suffix}.png", view)
        if max(map(abs, target[:2])) < 12499:
            continue
        # Same framing with the surface removed, then with the other terrain renderer.
        with ExitStack() as restore:
            restore.callback(stream.set_visibility, stream.is_visible())
            stream.set_visibility(False)
            yield from _capture(ue, editor, key, folder / f"{name}_dry.png", low)
        if report.get("survey_bands"):
            with ExitStack() as restore:
                restore.callback(stream.set_material, 0, stream.get_material(0))
                dynamic = stream.create_dynamic_material_instance(0)
                dynamic.set_scalar_parameter_value("BankOpticalGain", 0.)
                yield from _capture(ue, editor, key, folder / f"{name}_legacy_optics.png", low)
        with ExitStack() as restore:
            restore.callback(terrain.set_editor_property, "disallow_nanite", fallback)
            terrain.set_editor_property("disallow_nanite", not fallback)
            mode = "nanite" if fallback else "fallback"
            yield from _capture(ue, editor, key, folder / f"{name}_{mode}.png", low)
            yield from _capture(ue, editor, key, folder / f"{name}_{mode}_high.png", high)


def _terrain_comparison(ue, editor, key, report, water, wide):
    """Paired static samples after the unchanged flight, without editing the mesh asset."""
    label = f"AI_Biome_{report['slug']}_Surroundings"
    actors = ue.get_editor_subsystem(ue.EditorActorSubsystem)
    terrain = next(a.static_mesh_component for a in actors.get_all_level_actors() if a.get_actor_label() == label)
    original = terrain.get_editor_property("disallow_nanite")
    length = water["extended_creek_path"]["arc_lengths_m"][-1]
    samples = report["terrain_comparison"] = {}
    try:
        for name, distance in (("upstream", 100.), ("pool", length)):
            view = _flight_view(water, wide, distance)
            row = samples[name] = {}
            for fallback in (original, not original):
                terrain.set_editor_property("disallow_nanite", fallback)
                stable = yield from _settle(ue, editor, key, view)
                start, frames = time.perf_counter(), 0
                while True:
                    yield
                    if not stable():
                        raise RuntimeError("Viewport changed during terrain comparison")
                    frames += 1
                    elapsed = time.perf_counter()-start
                    if elapsed >= 4:
                        row["fallback" if fallback else "nanite"] = dict(
                            fps=frames/elapsed, ms=1000*elapsed/frames, frames=frames)
                        break
    finally:
        terrain.set_editor_property("disallow_nanite", original)


def _passes(ue, editor, key, folder, recipe, report):
    views = {**report["cameras"], **report.get("aerial_views", {})}
    with _game_view(editor, key):
        for name, view in views.items():
            yield from _capture(ue, editor, key, folder / (name + ".png"), view)
        if report.get("flight_required"):
            water, wide = recipe["water"], views["wide_establishing"]
            path = water["extended_creek_path"]
            length = path["arc_lengths_m"][-1]
            for name, distance in (("upstream_end", 0), ("downstream_end", length)):
                yield from _capture(ue, editor, key, folder / (name + ".png"), _flight_view(water, wide, distance))
            if report.get("probe_creek"):
                yield from _creek_probes(ue, editor, key, folder, report, water, wide)
                if path.get("natural_reaches"):
                    keys = cinematic_creek_keys(water)
                    for second in sorted(set(range(0, 73, 4)) | {22, 35, 45, 58}):
                        _, eye, (_, pitch, yaw) = keys[second*6]
                        pitch, yaw = math.radians(pitch), math.radians(yaw)
                        direction = (math.cos(pitch)*math.cos(yaw), math.cos(pitch)*math.sin(yaw), math.sin(pitch))
                        view = dict(wide, position_cm=eye, focal_length_mm=28.,
                                    look_at_cm=[x+2000*d for x, d in zip(eye, direction)])
                        yield from _capture(ue, editor, key, folder / f"cinematic_{second:02d}s.png", view)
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
        if report.get("flight_required"):
            yield from _settle(ue, editor, key, _flight_view(water, wide, 0))
            intervals = []
            start = previous = time.perf_counter()
            while True:
                yield
                now = time.perf_counter()
                intervals.append(now - previous)
                previous = now
                distance = (now-start) * 28.0
                if distance >= length:
                    break
                pose = _flight_view(water, wide, distance)
                eye = ue.Vector(*pose["position_cm"])
                rotation = ue.MathLibrary.find_look_at_rotation(eye, ue.Vector(*pose["look_at_cm"]))
                editor.set_level_viewport_camera_info(eye, rotation, key)
                editor.editor_invalidate_viewports()
            report["performance"]["creek_flight"] = _flight_metrics(intervals)
            report["flight_route"] = dict(length_m=length, speed_m_s=28., height_m=60., look_ahead_m=32.,
                                          natural_reaches=bool(path.get("natural_reaches")))
            elapsed = 0.
            report["slow_frames"] = []
            for dt in intervals:
                if dt > 1/45:
                    report["slow_frames"].append(dict(arc_m=round(elapsed*28, 2), ms=round(dt*1000, 2)))
                elapsed += dt
            if report.get("probe_creek") and path.get("natural_reaches"):
                yield from _terrain_comparison(ue, editor, key, report, water, wide)


def run_reference_validation(session=None, *, baseline=None, profile=None, promote=None, on_done=None,
                             probe_cover=False, probe_creek=False, comparison=None):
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
    if (recipe.get("surroundings") or {}).get("transition"):
        report["transition_expected"] = recipe["surroundings"]["transition"]
        report["terrain_nanite"] = recipe.get("terrain_nanite", False)
        report["expected_trees"] = recipe["surroundings"].get("trees")
        if recipe["surroundings"].get("rush_mesh"):
            report["expected_rushes"] = recipe["surroundings"]["rush_count"]
        report["survey_bands"] = recipe["surroundings"].get("survey_bands", False)
        report["flight_required"] = bool((recipe.get("water") or {}).get("extended_creek_path"))
        report["cinematic_available"] = bool(((recipe.get("water") or {}).get("extended_creek_path") or {})
                                               .get("natural_reaches"))
    if probe_creek and not report.get("flight_required"):
        raise ValueError("Creek probes require rich full_environment with extended water")
    report["probe_creek"] = probe_creek
    previous = reports.read(comparison) if comparison else None
    if previous:
        reports.check_environment(previous, report)
    locked = reports.read(baseline) if baseline else None
    if locked is not None:
        reports.check_environment(locked, report)
    saved = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_saved_dir()))
    folder = saved / "AIBiome" / "validation" / run_id
    folder.mkdir(parents=True)
    editor = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
    key = editor.get_active_viewport_config_key()
    steps = _passes(ue, editor, key, folder, recipe, report)
    deadline = time.monotonic() + (1200 if probe_creek else 300 if report.get("flight_required") else 240)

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
            if previous:
                reports._write(folder / "comparison.json", dict(run_id=previous["run_id"],
                               checks=reports.compare_validation_runs(previous, report)))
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


def render_creek_flight(folder, *, cinematic=False):
    """Render either the benchmark or the independent low oblique sequence."""
    import unreal as ue
    from . import ue5_flyover as fly, ue5_cinematic_render as cinema
    from .ue5_studio_controller import StudioSession

    folder = Path(folder)
    report = reports.read(folder / "report.json")
    slug = ue.get_editor_subsystem(ue.UnrealEditorSubsystem).get_editor_world().get_name()
    if slug != report["slug"] or not report.get("survey_bands") or not report.get("flight_required"):
        raise ValueError("Open the fresh rich creek level matching this validation run")
    queue = cinema._preflight(ue)
    if queue.get_queue().get_jobs():
        raise RuntimeError("Save and clear the Movie Render Queue before starting the creek render")
    if StudioSession.has_unsaved_level():
        raise RuntimeError("Save the fresh level before starting the creek render")
    recipe = StudioSession(slug).read_recipe(slug)
    water = recipe["water"]
    if cinematic:
        if not water["extended_creek_path"].get("natural_reaches"):
            raise ValueError("The cinematic requires a fresh 4G.4c creek")
        audit = report["scene_integrity"].get("cinematic", {})
        if audit.get("min_ground_clearance_cm", 0) < 150:
            raise ValueError("Review cinematic terrain clearance before rendering")
    if ue.EditorAssetLibrary.does_asset_exist(fly.sequence_path(slug, creek_cinematic=cinematic)):
        raise RuntimeError("Refusing to replace an existing level sequence")
    keys = cinematic_creek_keys(water) if cinematic else creek_keys(water)
    output = folder / ("creek_cinematic" if cinematic else "creek_flight")
    output.mkdir()
    fly.build_sequence(ue, slug, keys, dof=False, focal_mm=28. if cinematic else 24.,
                       use_rig_rail=False, spawn_corridor_exclusion=False, creek_cinematic=cinematic)
    return fly.render(ue, slug, output, lambda ok: ue.log(f"Creek render success={ok} {output}"),
                      cvars=CREEK_RENDER_CVARS, cull_distance_scale=None, min_cull_end_cm=0,
                      creek_cinematic=cinematic)


def validate_after_build(session, **options):
    """Pass as run_reference_biome(session, on_done=validate_after_build(session))."""
    def done(result):
        if result["ok"]:
            run_reference_validation(session, **options)
    return done

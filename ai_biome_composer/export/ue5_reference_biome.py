"""Single-tile reference clearing. Only project registry assets enter the palette."""

from __future__ import annotations

import importlib
import math
from pathlib import Path
import re
import time

from . import ue5_environment as env
from ..core.ecology_rules import REFERENCE_SURFACE
from ..core.presets import REFERENCE_SEED, get_builtin_preset
from ..core.spatial_ecology import plan_ecology
from ..core.water_spec import REFERENCE_WOODLAND_STREAM, WaterSpec


def _load_sibling(name):
    try:
        return importlib.import_module(f"ai_biome_composer.export.{name}")
    except ModuleNotFoundError:
        return importlib.import_module(f".{name}", __package__)


PRESET = "REFERENCE_CLEARING"
LIGHTING = "crisp_morning"
# Minimum and maximum distinct packages, in reporting order.
LIMITS = {
    "TreeMeshes": (2, 3), "BoulderMeshes": (2, 4), "FernMeshes": (1, 2),
    "GrassMeshes": (1, 2), "LitterMeshes": (1, 1), "LeafMeshes": (1, 1),
}
# Extra layers wired when the project has them: maximum distinct packs, never reported missing.
OPTIONAL_SLOTS = {"DeadwoodMeshes": 8, "ShrubMeshes": 2}
MAX_VARIANTS_PER_PACK = 6  # divides ue5_pcg_scatter.WEIGHT_UNIT (60) evenly
# Keep the original terrain-relative transform for matched viewport timings.
BASELINE_WIDE = ("wide_establishing", (-65, -50, 18), (0, 0, 3), 24)
VIEWS = (
    ("wide_establishing", (-65, -50, 12), (0, 0, 3), 24),
    ("clearing_canopy", (-24, -12, 2.2), (12, 8, 5), 35),
    ("forest_edge", (8, -14, 1.7), (28, -8, 2.5), 40),
    ("trunk_contact", (20, 6, 0.65), (23, 7, 0.35), 50),
    ("rock_foliage", (-15, 12, 0.85), (-12, 14, 0.4), 50),
)
ANCHORS = {"trunk_contact": "TreeMeshes", "rock_foliage": "BoulderMeshes"}
# Half-width of the no-tree, no-shrub box around each camera. The point's own extent (0.7-1.55 m) adds to it.
CAMERA_CLEARANCE_CM = 450.0
# Damp humus: the soil scan alone reads as orange clay.
TERRAIN_TOLERANCE_CM = 15.0
SOIL_TONE = {"SoilValue": 0.58, "SoilDesaturation": 0.46, "MacroBlendStrength": 0.26,
             "GroundB_Amount": 0.50, "MoistureDarken": 0.68, "CoverAmount": 0.36}
HERO_SINK_CM = 12.0
MORNING = {"sun_temperature_k": 5400.0, "sun_color": (1.0, 1.0, 1.0),
           "fog_density": 0.016, "fog_start_cm": 2200.0,
           "fog_tint": (0.31, 0.34, 0.30)}


def reference_avoid_points():
    """Tile-centred XY metres + clearance radius around hero rock, trunk contact, and wide camera."""
    return ((-12.0, 14.0, 6.0), (23.0, 7.0, 6.0), (-65.0, -50.0, 8.0))


def reference_cameras(water=None):
    views = [{"id": name, "position_m": list(pos), "look_at_m": list(target),
              "focal_length_mm": lens, "sensor_width_mm": 36, "roll_deg": 0}
             for name, pos, target, lens in VIEWS]
    if water:
        wmod = _load_sibling("ue5_water")
        if isinstance(water, WaterSpec):
            ws = water
            creek = wmod.generate_creek_path(ws, 250.0, avoid_points_m=reference_avoid_points()) if ws.is_active else {}
        else:
            ws = WaterSpec.from_dict(water.get("spec") if isinstance(water, dict) else None)
            creek = water.get("creek_path") if isinstance(water, dict) else {}
            if ws.is_active and not creek:
                creek = wmod.generate_creek_path(ws, 250.0, avoid_points_m=reference_avoid_points())
        if ws.is_active:
            views.append(wmod.stream_bank_camera(creek, ws))
    return views


def camera_exclusions(cameras):
    """(x, y, half width) in world cm around every camera that has been placed on the tile."""
    return [(*view["position_cm"][:2], CAMERA_CLEARANCE_CM) for view in cameras]


def _ground_sets(paths):
    # Match siblings by full package prefix, never mix unrelated maps in a folder.
    groups = {}
    for path in sorted(paths):
        if not re.search(r"forest|moss|humus|soil|leaf.?litter|(?:fallen|dead).?leaves|woodland|ground|dirt", path, re.I):
            continue
        if re.search(r"/(3d|3d_plants|3d_assets|bakedtrees|props|foliage)/|/sm_", path, re.I):
            continue
        prefix, _, suffix = path.rpartition("_")
        if prefix and suffix.lower() not in ("rough", "roughness"):
            groups.setdefault(prefix, []).append(path)
    wirer = _load_sibling("ue5_fab_wirer")
    for prefix in sorted(
        groups,
        key=lambda p: (
            "/surfaces/" not in p.lower(),
            not re.search(r"forest.?floor|humus|moss.*soil|woodland.*soil", p, re.I),
            not re.search(r"floor|ground|soil|moss", p, re.I),
            "forest" not in p.lower(),
            p,
        ),
    ):
        maps = wirer.classify_surface_textures(groups[prefix])
        if {"base_color", "normal", "orm"} <= maps.keys():
            yield {key: maps[key] for key in ("base_color", "normal", "orm")}

def _pack_key(path):
    match = re.match(r"(/Game/Fab/Megascans/[^/]+/[^/]+)/", path, re.I)
    return match.group(1) if match else path


def _group_by_pack(paths):
    grouped = {}
    for path in paths:
        grouped.setdefault(_pack_key(path), []).append(path)
    return list(grouped.values())

def select_assets(meshes, textures, usable):
    """Resolve sorted candidates lazily, checking only as many packages as needed."""
    def local(paths):
        return sorted({p for p in paths if p.startswith("/Game/") and ".." not in p})

    # Megaplant packages are PVE parts (detached branches, fronds), not placeable plants.
    paths = [p for p in local(meshes)
             if not p.lower().startswith("/game/megaplant_library/") and "/instances/" not in p.lower()]
    classified = _load_sibling("ue5_studio_controller").auto_classify_project_assets(paths)
    # The Studio classifier favours known scan packs. Also accept plain project names.
    extra = {
        "LeafMeshes": r"leaf_?litter|(?:fallen|dead)_?leaves|leaf_?cluster",
        "LitterMeshes": r"debris|ground_?litter|twigs",
        # Before grass and trees: scan packs are named e.g. Grassland_..._Tree_Branch_...
        "DeadwoodMeshes": r"deadwood|stump|branch|fallen_?log",
        "ShrubMeshes": r"shrub|bush|bramble|spindle|locust|hazel|understory",
        "FernMeshes": r"fern", "GrassMeshes": r"grass",
        "BoulderMeshes": r"boulder|rock|granite",
        "TreeMeshes": r"tree|oak|maple|beech|aspen|alder",
    }
    helper = _load_sibling("ue5_fab_wirer").LOD_OR_HELPER_RE
    known = {p for group in classified.values() for p in group}
    for path in paths:
        stem = path.rsplit("/", 1)[-1]
        if path in known or helper.search(stem):
            continue
        for target in (stem, path):
            matched = next((slot for slot, pattern in extra.items() if re.search(pattern, target, re.I)), None)
            if matched:
                classified.setdefault(matched, []).append(path)
                break

    slots, missing = {}, []
    limits = {**LIMITS, **{slot: (0, cap) for slot, cap in OPTIONAL_SLOTS.items()}}
    for slot, (minimum, cap) in limits.items():
        by_pack = {}
        def priority(path):
            broadleaf = is_broadleaf(path)
            return (slot == "TreeMeshes" and not broadleaf, path)

        for path in sorted(set(classified.get(slot, ())), key=priority):
            key = _pack_key(path)
            if key not in by_pack and len(by_pack) >= cap:
                continue
            if len(by_pack.get(key, ())) >= MAX_VARIANTS_PER_PACK:
                continue
            if usable(slot, path):
                by_pack.setdefault(key, []).append(path)
        selected = [path for group in by_pack.values() for path in group]
        if selected:
            slots[slot] = selected
        if len(by_pack) < minimum:
            missing.append(slot)
    surfaces = (maps for maps in _ground_sets(local(textures))
                if all(usable("Ground", path) for path in maps.values()))
    ground = next(surfaces, {})
    if not ground:
        missing.append("Ground")
    # Optional second surface, blended over the first. Scanned surfaces only, fallen leaves first.
    others = [maps for maps in surfaces if "/surfaces/" in maps["base_color"].lower()
              and _pack_key(maps["base_color"]) != _pack_key(ground["base_color"])]
    secondary = min(others, key=lambda maps: not re.search("leaves|litter", maps["base_color"], re.I), default={})
    return {"slots": slots, "ground": ground, "ground_secondary": secondary, "missing": missing}


def is_broadleaf(path):
    return bool(re.search("deciduous|broadleaf|oak|beech|birch|aspen|alder|maple|hornbeam", path, re.I))


def _forward_box(view, start, end, half_width):
    """Oriented XY box at signed distances along the camera heading, in cm."""
    x, y, _ = view["position_cm"]
    tx, ty, _ = view["look_at_cm"]
    yaw = math.atan2(ty - y, tx - x)
    mid = (start + end) / 2
    return (x + mid * math.cos(yaw), y + mid * math.sin(yaw),
            (end - start) / 2, half_width, math.degrees(yaw))


def _sightlines(cameras):
    """Taper the cleared foreground towards each subject. All distances in cm."""
    boxes = []
    for view in cameras:
        if view["id"] not in ANCHORS:
            continue
        if view["id"] == "rock_foliage":
            # Sampler bounds add another 11-19 cm beyond the lens box.
            boxes.append(_forward_box(view, -35, 95, 45))
            continue
        x, y, _ = view["position_cm"]
        tx, ty, _ = view["look_at_cm"]
        for i in range(7):
            t = i / 8
            half = 80 - 8 * i
            boxes.append((x + t * (tx - x), y + t * (ty - y), half, half, 0))
    return boxes


def _rock_boxes(plan, hero, bounds):
    silhouette = _load_sibling("ue5_rock_placement").silhouette_box
    boxes = [silhouette(bounds[path], place)
             for path, places in plan["seated"].get("BoulderMeshes", {}).items() for place in places]
    if hero:
        boxes.append(silhouette(bounds[hero["mesh"]], {
            "at": hero["location_cm"], "scale": 1, "x": (1, 0, 0), "z": (0, 0, 1)}))
    return boxes


def _padded_box(box, reach, extent):
    x, y, w, h, yaw = box
    # The Difference input already has sampler half-extents. Bound the extra
    # clearance on small rocks without ever shrinking the projected silhouette.
    radius = min(w, h)
    cap = 0.65 * radius + max(0, radius - 35)
    pad = max(0, min(reach, cap) - extent)
    return (x, y, w + pad, h + pad, yaw)


def _cover_tiers(branches, bounds, height_limit):
    """Use the existing cull tiers as size cohorts without adding samplers."""
    if not branches:
        return
    grass = branches[0]["slot"] == "GrassMeshes"
    entries = branches[0]["entries"]

    def height(path):
        low, high = bounds[path]
        return high[2] - low[2]

    groups = [[] for _ in branches]
    for entry in entries:
        cm = height(entry[0])
        index = (int(cm > 40) + int(cm > 80)) if grass else 0
        groups[min(index, len(groups) - 1)].append(entry)
    groups = [group for group in groups if group]
    for i, branch in enumerate(branches):
        group = groups[i % len(groups)]
        branch["slot_entries"] = entries  # retain the full palette for graph metadata
        branch["entries"] = group
        tallest = max(height(path) for path, _ in group)
        hi = min(1.35, height_limit / max(1.0, tallest))
        lo = min(0.95 if grass else 0.85, 0.85 * hi)
        branch["scale"] = ((lo,) * 3, (hi,) * 3)

        # Max pivot-to-corner reach under arbitrary yaw, after the largest scale.
        def reach(path):
            low, high = bounds[path]
            return hi * math.hypot(max(abs(low[0]), abs(high[0])), max(abs(low[1]), abs(high[1])))

        branch["reach_cm"] = max(reach(path) for path, _ in group)
        # The hero previously cleared the entire swept corner of the largest
        # plant. Retain at least its longest axis, even for off-centre pivots.
        branch["axis_cm"] = hi * max(abs(v) for path, _ in group for corner in bounds[path] for v in corner[:2])


def _configure_scatter(plan, recipe, bounds, centre):
    # The generic wirer adds a ragged border whenever it finds a hills actor.
    # Reference terrain must keep the same planting area with or without hills.
    plan["border"] = []
    hero = recipe["placements"].get("rock_foliage")
    rocks = _rock_boxes(plan, hero, bounds)
    hero_height = 120
    if hero:
        low, high = bounds[hero["mesh"]]
        hero_height = high[2] - low[2]
    limit = min(75, max(50, 0.6 * hero_height))
    masks = plan["exclusion_boxes"] = {"foreground": _sightlines(recipe["cameras"])}
    # Leave a sheltered transition between the open centre and the 22 m treeline.
    masks["interior"] = [(*centre, 1000, 1000, 0), (*centre, 1000, 1000, 45)]
    close = next(v for v in recipe["cameras"] if v["id"] == "rock_foliage")
    masks["shrub_local"] = [(*close["position_cm"][:2], 500, 500, 0)]
    wide = next(v for v in recipe["cameras"] if v["id"] == "wide_establishing")
    masks["wide"] = [_forward_box(wide, start, start + 500, width)
                     for start, width in ((300, 250), (800, 375), (1300, 500))]
    _load_sibling("ue5_pcg_scatter").tune_reference_groundcover(
        plan["branches"], rich=recipe.get("ground_detail") == "rich")
    for slot in ("GrassMeshes", "FernMeshes", "PlantMeshes"):
        branches = [b for b in plan["branches"] if b["slot"] == slot]
        _cover_tiers(branches, bounds, limit)
        for b in branches:
            b["exclude"] = ["foreground"]
            if rocks:
                key = f"rocks_{slot}_{b['reach_cm']:.2f}_{b['axis_cm']:.2f}"
                if key not in masks:
                    masks[key] = [_padded_box(box, b["reach_cm"], b["extent"]) for box in rocks]
                    if hero and slot in ("GrassMeshes", "FernMeshes"):
                        # Only the last box is the hero. Leave scattered rock protection intact.
                        inset, minimum = (14, 13) if slot == "GrassMeshes" else (40, 18)
                        reach = max(minimum, b["axis_cm"], b["reach_cm"] - inset)
                        masks[key][-1] = _padded_box(rocks[-1], reach, b["extent"])
                b["exclude"].append(key)
    for b in plan["branches"]:
        if b["slot"] == "TreeMeshes":
            b["entries"] = [(p, w * (2 if is_broadleaf(p) else 1)) for p, w in b["entries"]]
            b["exclude"] = ["wide"]
        elif b["slot"] in ("ShrubMeshes", "ScrubMeshes", "DeadwoodMeshes"):
            b.update(ignore_corridor=True, exclude=["interior"])
            if b["slot"] == "ShrubMeshes":
                b["exclude"].extend(["shrub_local", "wide", "foreground"])
    water = recipe.get("water")
    if water and water.get("creek_path"):
        wmod = _load_sibling("ue5_water")
        wboxes = wmod.creek_pcg_boxes(water["creek_path"], water["spec"], centre)
        if wboxes["water_channel"]:
            masks["water_channel"] = wboxes["water_channel"]
            for b in plan["branches"]:
                if b["slot"] in wmod.TERRESTRIAL_WATER_EXCLUDE_SLOTS:
                    b.setdefault("exclude", [])
                    if "water_channel" not in b["exclude"]:
                        b["exclude"].append("water_channel")
        # Open a gap through the trees so the wide view reads the creek.
        view = wmod.creek_view_boxes(water["creek_path"], wide["position_cm"], wide["look_at_cm"],
                                     wide["focal_length_mm"], centre)
        if view:
            masks["water_view"] = view
            for b in plan["branches"]:
                if b["slot"] in ("TreeMeshes", "ShrubMeshes", "ScrubMeshes"):
                    b.setdefault("exclude", []).append("water_view")


def _configure_ecology(plan, recipe, bounds, centre, half, heights):
    """Only the reference single-tile callback enables the extra PCG pass."""
    if plan.get("partitioned"):
        return
    close = next(v for v in recipe["cameras"] if v["id"] == "rock_foliage")
    local = close["position_cm"][:2]
    rocks = _rock_boxes(plan, recipe["placements"].get("rock_foliage"), bounds)
    radius = recipe["spec"]["zones"][0]["radius_m"] * 100
    ecology = plan_ecology(plan["biome_id"], recipe["seed"], centre, half, radius, local, rocks, heights)
    if not ecology:
        return
    # Retain the original shrubs behind the rock, including those beyond the survey disk.
    ecology["boxes"]["frame"] = [_forward_box(close, 350, 1200, 600)]
    trunk = recipe["placements"].get("trunk_contact")
    if trunk:
        ecology["boxes"]["trunk"] = [(*trunk["location_cm"][:2], 35, 35, 0)]
    water = recipe.get("water")
    if water and water.get("creek_path"):
        wmod = _load_sibling("ue5_water")
        wboxes = wmod.creek_pcg_boxes(water["creek_path"], water["spec"], centre)
        ecology["boxes"]["water_channel"] = wboxes["water_channel"]
        ecology["boxes"]["water_bank"] = wboxes["water_bank"]
    plan["ecology"] = ecology
    recipe["spatial_ecology"] = {"version": ecology["version"], "profile": ecology["profile"]}
    masks = plan["exclusion_boxes"]
    # Growth runs after pruning. Bound the full tilted mesh (including off-centre
    # pivots) and leave plants inside that distance at their original size.
    for branch in plan["branches"]:
        slot = branch["slot"]
        guild = ecology["profile"]["guilds"].get(slot, {})
        if "growth" in guild:
            radius = max(math.hypot(*(max(abs(a), abs(b)) for a, b in zip(*bounds[path])))
                         for path, _ in branch["entries"])
            branch["growth_reach_cm"] = radius * branch["scale"][1][0] * max(guild["growth"])
        if slot == "GrassMeshes" and rocks:
            reach = branch["growth_reach_cm"]
            key = f"drift_clearance_{branch['seed']}"
            masks[key] = [(x, y, w + reach, h + reach, yaw) for x, y, w, h, yaw in rocks]
            branch["candidate_exclude"] = [key]
        elif slot == "DeadwoodMeshes":
            branch["candidate_exclude"] = ["wide", "foreground"]
        elif slot in ("LeafMeshes", "LitterMeshes") and rocks:
            branch["candidate_exclude"] = ["foreground"]
        if water and water.get("creek_path") and "water_channel" in masks:
            wmod = _load_sibling("ue5_water")
            if slot in wmod.TERRESTRIAL_WATER_EXCLUDE_SLOTS:
                branch.setdefault("candidate_exclude", [])
                if "water_channel" not in branch["candidate_exclude"]:
                    branch["candidate_exclude"].append("water_channel")
    # Woody debris provides shelter points for both sizes of litter.
    priority = {"TreeMeshes": 0, "DeadwoodMeshes": 1}
    plan["branches"].sort(key=lambda b: priority.get(b["slot"], 2))


def _reference_recipe(spec, request, *, water=None):
    recipe = {"environment_mode": env.environment_mode(request.get("pack_options", {})),
              "ground_detail": request.get("state", {}).get("ground_detail", "reference"),
              "spec": spec, "resolution": request["resolution"], "tier": request["tier"],
              "world_size": request["world_size"], "history": [], "preset": PRESET,
              "seed": REFERENCE_SEED, "lighting_preset": LIGHTING,
              "surface_ecology": dict(REFERENCE_SURFACE), "validation_profile": "walkable_cinematic",
              "camera_space": "UE tile-centred XY metres, Z metres above terrain at each XY",
              "cameras": reference_cameras(water=water)}
    if water:
        # World Z is pack metres x 100. These are the heights the channel was carved for.
        samples = [round(z * 100.0, 2) for z in water.get("water_z_samples_m") or ()]
        wdict = dict(water, water_z_samples_cm=samples) if samples else dict(water)
        ext_samples = [round(z * 100.0, 2) for z in water.get("extended_water_z_samples_m") or ()]
        if ext_samples:
            wdict["extended_water_z_samples_cm"] = ext_samples
        recipe["water"] = wdict
    return recipe


# ---- Unreal side ----

def _project_palette():
    import unreal

    registry = unreal.AssetRegistryHelpers.get_asset_registry()
    if registry.is_loading_assets():
        raise RuntimeError("Wait for the project Asset Registry scan to finish before building.")
    by_type = {"StaticMesh": [], "Texture2D": []}
    for data in registry.get_assets_by_path("/Game", recursive=True) or ():
        kind = str(data.asset_class_path.asset_name)
        if kind in by_type:
            by_type[kind].append(str(data.package_name))

    def usable(slot, path):
        try:
            asset = unreal.EditorAssetLibrary.load_asset(path)
        except RuntimeError:
            return False
        if slot == "Ground":
            return isinstance(asset, unreal.Texture2D)
        if not isinstance(asset, unreal.StaticMesh):
            return False
        box = asset.get_bounding_box()
        height = box.max.z - box.min.z
        width = max(box.max.x - box.min.x, box.max.y - box.min.y)
        if slot == "TreeMeshes":
            return 300 <= height <= 3400
        if slot == "BoulderMeshes":
            return 50 <= width <= 500 and height >= 25
        if slot == "DeadwoodMeshes":
            return 25 <= width <= 350 and 4 <= height <= 200
        if slot == "ShrubMeshes":
            return 35 <= width <= 360 and 45 <= height <= 320
        return 0 < height <= 200 and 0 < width <= 350

    return select_assets(by_type["StaticMesh"], by_type["Texture2D"], usable)


def _import_tile(ctx):
    import unreal

    session = ctx["session"]
    importer = _load_sibling("ue5_import")
    studio = _load_sibling("ue5_studio_controller")
    pack = Path(ctx["pack_dir"])
    layout = importer.load_layout(pack)
    spec = layout["biome_spec"]
    if spec["terrain"]["size"] != 250 or spec["terrain"]["seed"] != REFERENCE_SEED:
        raise ValueError("Unexpected reference terrain size or seed.")
    mode = env.environment_mode(ctx.get("request", {}).get("pack_options", {}))
    if env.environment_mode(layout) != mode:
        raise ValueError(f"Reference pack environment does not match requested {mode}")
    if mode == env.FULL:
        if ((layout.get("surroundings") or {}).get("file") != "surroundings.bin"
                or not (pack / "surroundings.bin").is_file()):
            raise ValueError("full_environment requires surroundings.bin and its layout metadata")
    elif layout.get("surroundings"):
        raise ValueError("isolated_reference pack contains unexpected surroundings")
    water_spec = ctx.get("water_spec")
    wanted = water_spec is not None and WaterSpec.from_dict(water_spec).is_active
    if wanted and not layout.get("stream"):
        raise RuntimeError("A stream was requested but the terrain pack has none. Pass water=False for a dry build.")
    eal = unreal.EditorAssetLibrary
    slug = studio.unique_slug(importer.slugify(layout["biome_name"]), lambda s:
                              eal.does_directory_exist(f"{studio.CONTENT_ROOT}/{s}") or
                              eal.does_asset_exist(f"{studio.LEVEL_FOLDER}/{s}"))
    if session.has_unsaved_level():
        raise RuntimeError("Save the open level before importing the reference tile.")
    session._create_level(slug)
    stream_meta = layout.get("stream")
    report = importer.run(pack, slug=slug, water=False, markers=False, camera=False,
                          pilot=False, lighting=False, surface_ecology=REFERENCE_SURFACE,
                          stream_materials=bool(stream_meta))
    if mode == env.FULL:
        if report.get("surroundings") != f"AI_Biome_{slug}_Surroundings":
            raise RuntimeError("full_environment surroundings failed to import")
        if not report.get("landscape", {}).get("location_ok"):
            raise RuntimeError("Landscape origin does not match the surroundings")
        session._keep_hills(str(pack), slug)
    session.slug = ctx["slug"] = slug
    ctx["recipe"] = _reference_recipe(spec, ctx["request"], water=stream_meta)
    ctx["recipe"]["water_requested"] = wanted
    ctx["recipe"]["terrain_samples_m"] = layout.get("height_samples") or []
    ctx["recipe_dirty"] = True
    ctx["import_result"] = {"slug": slug, "report": report}
    return ctx["import_result"]


def _materials(ctx):
    import unreal

    # The importer already applies summer. Wire the new MI only, leaving source textures intact.
    palette = _project_palette()
    ctx["missing_asset_slots"] = palette["missing"]
    ctx["recipe"]["assets"] = palette
    mat = _load_sibling("ue5_landscape_material")
    mi = unreal.EditorAssetLibrary.load_asset(mat.biome_instance_path(ctx["slug"]))
    for layer in mat.LAYERS:
        wiring = (mat.layer_wiring_updates(layer, palette["ground"], 0.0035, None)
                  if layer == "Ground" and palette["ground"] else mat.layer_unwired_updates(layer))
        mat.apply_layer_wiring(unreal, mi, wiring)
    mat.apply_layer_wiring(unreal, mi, mat.ground_blend_updates(palette["ground"] and palette["ground_secondary"]))
    mel = unreal.MaterialEditingLibrary
    # At 0.23 the original 150 cm repeat also sampled a 652 cm copy.
    # Keep both leaf samples close to physical scale (60 and 75 cm).
    secondary = palette["ground_secondary"].get("base_color", "")
    tiling, macro = (1 / 60, 0.8) if "rmqljcp0" in secondary.lower() else (0.005, 0.23)
    soil = {**SOIL_TONE, "GroundB_Tiling": tiling, "GroundB_MacroScale": macro}
    cover_color = (0.036, 0.061, 0.032)
    if ctx["recipe"].get("ground_detail") == "rich":
        # Keep scanned soil/leaf micro-contrast intact (0.60 washed it out before the
        # ecology luminance recolour) while deepening the meadow-base cover tint.
        scatter = _load_sibling("ue5_pcg_scatter")
        soil["CoverAmount"] = 0.42
        cover_color = (0.032, 0.058, 0.022)
        ctx["recipe"]["cover_visibility"] = {
            "lod_scales": dict(scatter.RICH_COVER_LODS),
            "wpo_disable_cm": dict(scatter.RICH_COVER_WPO_DISABLE_CM),
            "opacity_mask_clip": dict(scatter.RICH_COVER_CLIP_VALUES),
            "cover_amount": soil["CoverAmount"],
            "cover_color": list(cover_color),
        }
    for name, value in soil.items():
        mel.set_material_instance_scalar_parameter_value(mi, name, value)
    water = ctx["recipe"].get("water")
    if water and water.get("spec"):
        wparams = _load_sibling("ue5_water").water_material_params(water["spec"], water.get("creek_path"))
        for name, value in wparams["ground_scalars"].items():
            mel.set_material_instance_scalar_parameter_value(mi, name, value)
    mel.set_material_instance_vector_parameter_value(mi, "CoverColor", unreal.LinearColor(*cover_color, 1.0))
    mel.set_material_instance_static_switch_parameter_value(mi, mat.USE_TEXTURES_PARAM, bool(palette["ground"]))
    mel.update_material_instance(mi)
    if env.environment_mode(ctx["recipe"]) == env.FULL:
        hills = _load_sibling("ue5_surroundings")
        slug = ctx["slug"]
        backdrop = unreal.EditorAssetLibrary.load_asset(f"{hills.CONTENT_ROOT}/{slug}/MI_{slug}_Surroundings")
        if not backdrop:
            raise RuntimeError("Missing full_environment surroundings material")
        if ctx["recipe"].get("ground_detail") == "rich":
            # Keep the meadow surface through the corners before mixing in the hills.
            mel.set_material_instance_vector_parameter_value(backdrop, "Lowland", unreal.LinearColor(.043, .094, .031, 1.))
            mel.set_material_instance_vector_parameter_value(backdrop, "Midland", unreal.LinearColor(.072, .105, .043, 1.))
            for name, value in (("TileRadius", 17500.0), ("FadeLength", 24500.0), ("FarMix", .49)):
                mel.set_material_instance_scalar_parameter_value(backdrop, name, value)
            if water and water.get("extended_creek_path"):
                # Probe both terrain modes without changing the shared asset.
                actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
                terrain = next(a for a in actors.get_all_level_actors()
                               if a.get_actor_label() == f"AI_Biome_{slug}_Surroundings")
                nanite = ctx["request"]["state"].get("terrain_nanite", False)
                terrain.static_mesh_component.set_editor_property("disallow_nanite", not nanite)
                ctx["recipe"]["terrain_nanite"] = nanite
        hills.match_ground(unreal, mat, backdrop, mi)
        if ctx["recipe"].get("ground_detail") == "rich":
            # Set after match_ground copies the tile values. Keep the tile MI untouched.
            mel.set_material_instance_scalar_parameter_value(backdrop, "CoverAmount", .57)
            mel.set_material_instance_vector_parameter_value(backdrop, "CoverColor",
                                                             unreal.LinearColor(.039, .074, .023, 1.))
            mel.update_material_instance(backdrop)
            unreal.EditorAssetLibrary.save_loaded_asset(backdrop, False)
    return palette


def _place_subjects(unreal, slug, slots, heights, placement, cameras, subjects=None):
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    placed = {}
    for view in cameras:
        name = view["id"]
        slot = ANCHORS.get(name)
        if not slots.get(slot):
            continue
        path = slots[slot][0]
        mesh = unreal.EditorAssetLibrary.load_asset(path)
        x, y = view["look_at_cm"][:2]
        if slot == "TreeMeshes":
            z = heights(x, y) - mesh.get_bounding_box().min.z - 5
        else:
            shape = placement.read_shape(unreal, mesh)
            z, _ = placement.seat(heights, shape, x, y, placement.axes((0, 0, 1), 0), 1.0)
            z -= HERO_SINK_CM
        actor = actors.spawn_actor_from_object(mesh, unreal.Vector(x, y, z))
        actor.set_actor_label(f"{slug}_{name}")
        actor.set_folder_path(f"AI_Biome/{slug}")
        if subjects is not None:
            subjects[name] = actor
        placed[name] = {"mesh": path, "location_cm": [x, y, z]}
    return placed


def _check_terrain(wmod, recipe, heights, centre):
    samples = recipe.get("terrain_samples_m")
    if not samples:
        raise RuntimeError("The terrain pack has no height samples to check the landscape against.")
    error = wmod.terrain_error_cm(samples, heights, centre)
    if error > TERRAIN_TOLERANCE_CM:
        raise RuntimeError(f"The landscape differs from the pack heightmap by up to {error:.0f} cm.")


def _scatter_scene(ctx):
    import unreal

    slug, recipe = ctx["slug"], ctx["recipe"]
    slots = recipe["assets"]["slots"]
    wirer = _load_sibling("ue5_fab_wirer")
    placement = _load_sibling("ue5_rock_placement")
    land, _ = wirer.find_landscape(unreal, slug)
    heights = placement.read_heights(unreal, land)
    half_x = heights.sx * (heights.nx - 1) / 2
    half_y = heights.sy * (heights.ny - 1) / 2
    if any(abs(half - 12500) > 1 for half in (half_x, half_y)):
        raise ValueError("Imported reference landscape must measure 250 m on both axes.")
    cx, cy = heights.ox + half_x, heights.oy + half_y

    def world(point):
        x, y = cx + 100 * point[0], cy + 100 * point[1]
        return [x, y, heights(x, y) + 100 * point[2]]

    for view in recipe["cameras"]:
        view["position_cm"] = world(view["position_m"])
        view["look_at_cm"] = world(view["look_at_m"])
    subjects = {}
    recipe["placements"] = _place_subjects(unreal, slug, slots, heights, placement, recipe["cameras"], subjects)
    water = recipe.get("water")
    if water and water.get("creek_path"):
        wmod = _load_sibling("ue5_water")
        _check_terrain(wmod, recipe, heights, (cx, cy))
        samples = water["water_z_samples_cm"]
        water["mean_water_z_cm"] = round(sum(samples) / len(samples), 2)
        spawn_path = water.get("extended_creek_path") or water["creek_path"]
        spawn_samples = water.get("extended_water_z_samples_cm") or samples
        water["spawn"] = wmod.spawn_stream(
            unreal, Path(__file__).resolve().parent, slug, WaterSpec.from_dict(water["spec"]),
            spawn_path, spawn_samples, centre_cm=(cx, cy),
            exterior_optics=bool(recipe.get("ground_detail") == "rich" and water.get("extended_creek_path")))
        if water.get("cut_exceeded"):
            unreal.log_warning(f"[AI Biome] Stream excavation reaches {water['max_cut_m']} m, over the spec limit.")
    if not slots:
        return None
    if "TreeMeshes" in slots:
        # Fill the clearing with the existing 2.5 m half-width tree exclusion corridor.
        radius = recipe["spec"]["zones"][0]["radius_m"] - 2.5
        keys = []
        for i in range(161):
            angle = i * math.tau / 32
            r = radius * i / 160
            keys.append((i, world((r * math.cos(angle), r * math.sin(angle), 0)), (0, 0, 0)))
        _load_sibling("ue5_flyover").spawn_camera_corridor_exclusion(unreal, slug, keys)
    groups = {key: _group_by_pack(paths) for key, paths in slots.items() if key != "TreeMeshes"}

    def configure_tile(plan):
        bounds = {}
        for slot in ("GrassMeshes", "FernMeshes", "PlantMeshes", "BoulderMeshes", "LeafMeshes"):
            for path in slots.get(slot, ()):
                box = unreal.EditorAssetLibrary.load_asset(path).get_bounding_box()
                bounds[path] = [(v.x, v.y, v.z) for v in (box.min, box.max)]
        recipe["mesh_bounds_cm"] = bounds
        if water and water.get("creek_path"):
            # Streams use 2D water_channel PCG exclusion boxes, never a global flat water_z_cm plane
            # (which would wipe out terrestrial scatter across the entire lower half of a rolling tile).
            plan["water_z_cm"] = None
            wmod = _load_sibling("ue5_water")
            cam_avoid = [(*v["position_cm"][:2], 350.0) for v in recipe["cameras"]]
            riparian = wmod.plan_riparian_boulders(
                water["creek_path"], water["spec"], slots.get("BoulderMeshes", ()),
                heights, recipe["seed"], centre_cm=(cx, cy), avoid_cm=cam_avoid)
            seated_b = plan["seated"].setdefault("BoulderMeshes", {})
            for mesh_path, places in riparian.items():
                seated_b.setdefault(mesh_path, []).extend(places)
        _configure_scatter(plan, recipe, bounds, (cx, cy))
        _configure_ecology(plan, recipe, bounds, (cx, cy), half_x, heights)
        hero = recipe["placements"].get("rock_foliage")
        if hero and plan["materials"].get(hero["mesh"]):
            material = unreal.EditorAssetLibrary.load_asset(plan["materials"][hero["mesh"]])
            if material:
                subjects["rock_foliage"].get_editor_property("static_mesh_component").set_material(0, material)

    return wirer.wire_scatter(unreal, _load_sibling("ue5_pcg_scatter"),
                              _load_sibling("ue5_landscape_material"), groups,
                              slots.get("TreeMeshes", []), slug, 1.0, tree_proxy=False,
                              biome_id=recipe["spec"]["biome_id"],
                              exclusions=camera_exclusions(recipe["cameras"]), configure_tile=configure_tile)


def _cover_components(unreal, slug, slots):
    """Only instances on this reference PCG volume, never distant trees or other tiles."""
    scatter = _load_sibling("ue5_pcg_scatter")
    lookup = {path.split(".")[0]: key for key in scatter.REFERENCE_LOD_SCALES
              for path in slots.get(key, ())}
    for volume in scatter.find_tagged(unreal, f"AIBiome:{slug}", unreal.PCGVolume):
        if volume.get_actor_label() != scatter.volume_label(slug):
            continue
        for component in volume.get_components_by_class(unreal.InstancedStaticMeshComponent):
            mesh = component.get_editor_property("static_mesh")
            slot = lookup.get(mesh.get_path_name().split(".")[0]) if mesh else None
            if slot:
                yield slot, mesh, component


def _ensure_cover_material_override(unreal, slug, parent_mi, clip_value, cache):
    """Create or reuse a per-level child MI with a lower OpacityMaskClipValue, leaving /Game/Fab untouched."""
    parent_path = parent_mi.get_path_name()
    key = (parent_path, round(float(clip_value), 4))
    if key in cache:
        return cache[key]
    folder = f"/Game/AIBiome/{slug}/Materials"
    safe_name = re.sub(r"[^A-Za-z0-9_]", "_", parent_mi.get_name())
    asset_name = f"MI_{slug}_{safe_name}_Cover"
    asset_path = f"{folder}/{asset_name}"
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(asset_path):
        mi = eal.load_asset(asset_path)
    else:
        if not eal.does_directory_exist(folder):
            eal.make_directory(folder)
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            asset_name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew()
        )
    if mi is None:
        return None
    mi.set_editor_property("parent", parent_mi)
    bpo = mi.get_editor_property("base_property_overrides")
    bpo.set_editor_property("override_opacity_mask_clip_value", True)
    bpo.set_editor_property("opacity_mask_clip_value", float(clip_value))
    mi.set_editor_property("base_property_overrides", bpo)
    unreal.MaterialEditingLibrary.update_material_instance(mi)
    if hasattr(eal, "save_loaded_asset"):
        eal.save_loaded_asset(mi, only_if_is_dirty=False)
    cache[key] = mi
    return mi


def _apply_cover_lods(unreal, slug, slots, visibility=None):
    """UE 5.9 copies descriptor LOD scale only to HISM. Also handle plain PCG ISMs and cover clip overrides."""
    scales = _load_sibling("ue5_pcg_scatter").REFERENCE_LOD_SCALES
    overrides = (visibility or {}).get("lod_scales", {})
    wpo_cfg = (visibility or {}).get("wpo_disable_cm")
    clip_cfg = (visibility or {}).get("opacity_mask_clip", {})
    mi_cache, looks = {}, {}
    for slot, mesh, component in _cover_components(unreal, slug, slots):
        scale = overrides.get(slot, scales[slot])
        if not math.isclose(component.get_lod_distance_scale(), scale, abs_tol=1e-5):
            component.set_lod_distance_scale(scale)
        if slot in overrides:
            if not component.get_editor_property("evaluate_world_position_offset"):
                component.set_evaluate_world_position_offset(True)
            distance = wpo_cfg.get(slot, 0) if isinstance(wpo_cfg, dict) else (0 if wpo_cfg is None else int(wpo_cfg))
            if component.get_editor_property("world_position_offset_disable_distance") != distance:
                component.set_world_position_offset_disable_distance(distance)
        if slot in clip_cfg:
            clip_value = float(clip_cfg[slot])
            for idx in range(int(component.get_num_materials())):
                parent_mi = component.get_material(idx)
                if parent_mi is None:
                    continue
                child_mi = _ensure_cover_material_override(unreal, slug, parent_mi, clip_value, mi_cache)
                if child_mi is not None:
                    component.set_material(idx, child_mi)
            looks[mesh.get_path_name().split(".")[0]] = [
                material.get_path_name() if material else None
                for material in (component.get_material(i) for i in range(int(component.get_num_materials())))]
    return looks


def _transition_async(unreal, ctx, hills, pack, looks, complete, fail):
    """Share the interior material instances. Spread planning and HISM imports over Slate ticks."""
    recipe = ctx["recipe"]
    rules = _load_sibling("ue5_pcg_scatter").SLOT_RULES
    slots = {key: [p for p in recipe["assets"]["slots"].get(key, ())
                   if key not in ("GrassMeshes", "FernMeshes") or p in looks]
             for key in hills.TRANSITION_LIMITS}
    slots = {k: paths for k, paths in slots.items() if paths or k in ("GrassMeshes", "FernMeshes")}
    water = recipe.get("water")
    blocked = _load_sibling("ue5_water").exterior_water_guard(water) if water else None
    creek = (water or {}).get("extended_creek_path")
    rush_path = None
    if creek and creek.get("natural_reaches"):
        rush_path = hills.create_rush_mesh(unreal, ctx["slug"], recipe["seed"])
        recipe["surroundings"]["rush_mesh"] = rush_path
        recipe["surroundings"]["rush_count"] = 0
    batches = hills.transition_batches(pack, slots, rules, recipe["seed"], blocked, creek=creek,
                                      levels=(water or {}).get("extended_water_z_samples_cm"), rush_path=rush_path)
    totals = dict.fromkeys(slots, 0)
    started = time.monotonic()
    index = 0

    def tick(_delta):
        nonlocal index
        try:
            reason = ctx["_guard_error"]("pcg_scatter")
            if not reason:
                if time.monotonic() - started > 900:
                    raise TimeoutError("Exterior planting timed out")
                batch = next(batches, False)
                if batch is None:
                    return
                if batch:
                    key, places = batch
                    totals[key[0]] += hills.plant_near(unreal, ctx["slug"], {key: places}, rules, looks,
                                                       transition_index=index)
                    if key[1] == rush_path:
                        recipe["surroundings"]["rush_count"] += len(places)
                    index += 1
                    return
                if not all(totals.values()):
                    raise RuntimeError(f"Missing transition cover or material overrides: {totals}")
                recipe["surroundings"]["transition"] = totals
                recipe["surroundings"]["survey_bands"] = True
        except Exception as exc:
            unreal.unregister_slate_post_tick_callback(handle)
            fail(f"Exterior planting failed: {exc}")
            return
        unreal.unregister_slate_post_tick_callback(handle)
        if reason:
            ctx["_cancel"]("pcg_scatter", reason)
        else:
            complete()

    handle = unreal.register_slate_post_tick_callback(tick)


def _scatter(ctx, done, fail):
    import unreal

    ctx["scatter_result"] = _scatter_scene(ctx)

    def finished(count):
        reason = ctx["_guard_error"]("pcg_scatter")
        if reason:
            ctx["_cancel"]("pcg_scatter", reason)
        elif count is None:
            fail("Reference PCG scatter completion could not be confirmed.")
        else:
            looks = {}
            if count:
                try:
                    looks = _apply_cover_lods(unreal, ctx["slug"], ctx["recipe"]["assets"]["slots"],
                                              ctx["recipe"].get("cover_visibility"))
                except Exception as exc:
                    fail(f"Reference groundcover LOD setup failed: {exc}")
                    return
            ctx["scatter_count"] = count
            if env.environment_mode(ctx["recipe"]) == env.FULL:
                try:
                    hills = _load_sibling("ue5_surroundings")
                    pack = hills.read_pack(ctx["session"]._hills_file(ctx["slug"]))
                    spots = pack["trees"]
                    paths = ctx["recipe"]["assets"]["slots"].get("TreeMeshes", [])
                    rich = ctx["recipe"].get("ground_detail") == "rich"
                    planted = hills.plant_trees(unreal, ctx["slug"], spots, paths,
                                                tree_limit=12000 if rich else None)
                    if not planted:
                        raise RuntimeError("No distant trees planted")
                    ctx["recipe"]["surroundings"] = {"trees": planted}
                    if ctx["recipe"].get("ground_detail") == "rich":
                        _transition_async(unreal, ctx, hills, pack, looks, lambda: done({"count": count}), fail)
                        return
                except Exception as exc:
                    fail(f"full_environment woodland failed: {exc}")
                    return
            done({"count": count})

    if ctx["scatter_result"] is None:
        finished(0)
    else:
        _load_sibling("ue5_build_pipeline").watch_scatter_async(
            ctx["session"], ctx["slug"], finished,
            is_valid=lambda: ctx["_guard_error"]("pcg_scatter") is None)


def _lighting(ctx):
    import unreal

    light = _load_sibling("ue5_lighting")
    slug = ctx["slug"]
    plan = {**light.lighting_plan(ctx["recipe"]["spec"], preset=LIGHTING), **MORNING}
    prefix = f"AI_Biome_{slug}"
    result = light.apply_scene_lighting(unreal, plan, tag=f"AIBiome:{slug}",
                                        folder=f"AI_Biome/{slug}", label_prefix=prefix)
    for actor in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
        if actor.get_actor_label() == f"{prefix}_PostProcess":
            settings = actor.get_editor_property("settings")
            settings.set_editor_property("override_bloom_intensity", True)
            settings.set_editor_property("bloom_intensity", 0.10)
            actor.set_editor_property("settings", settings)
            break
    return result


def run_reference_biome(session=None, *, on_done=None, on_stage=None, water=True,
                        environment_mode=env.ISOLATED, ground_detail=None, terrain_nanite=False):
    """Start a fresh level. Use ground_detail="reference" for a full-environment parity control."""
    mode = env.environment_mode({"environment_mode": environment_mode})
    if ground_detail is None:
        ground_detail = "rich" if mode == env.FULL else "reference"
    if ground_detail not in ("reference", "rich") or (mode == env.ISOLATED and ground_detail != "reference"):
        raise ValueError("Use ground_detail='reference', or 'rich' with full_environment")
    if session is None:
        session = _load_sibling("ue5_studio_controller").StudioSession()
    runner = getattr(session, "_reference_pipeline", None)
    if runner is None:
        runner = session._reference_pipeline = _load_sibling("ue5_build_pipeline").BuildPipeline()
    water_spec = (REFERENCE_WOODLAND_STREAM if water is True
                  else (WaterSpec.from_dict(water) if water else None))

    def _import_with_water(ctx):
        ctx["water_spec"] = water_spec
        return _import_tile(ctx)

    pack_options = {"environment_mode": mode, "surroundings": mode == env.FULL}
    if mode == env.FULL and ground_detail == "rich":
        pack_options["natural_reaches"] = True
    if water_spec is not None and water_spec.is_active:
        pack_options.update(water_spec=water_spec.to_dict(),
                            avoid_points_m=[list(p) for p in reference_avoid_points()])

    return runner.run(
        session, pack_options=pack_options, state={"ground_detail": ground_detail, "terrain_nanite": terrain_nanite},
        preset=PRESET, seed=REFERENCE_SEED, resolution=1009, world_size="Single Tile",
        season=get_builtin_preset(PRESET).season, lighting_preset=LIGHTING, new_level=True,
        stage_overrides={"import_landscape": _import_with_water, "materials_and_season": _materials,
                         "pcg_scatter": _scatter, "lighting": _lighting},
        on_done=on_done, on_stage=on_stage)

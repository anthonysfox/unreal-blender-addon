"""UE5 Landscape & Mask Pack exporter: evaluated terrain -> 16-bit heightmap, 8-bit masks, and layout.json."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import bpy
import numpy as np
from mathutils import Vector

from ..blender.assembler import BIOME_COLLECTION_NAME, TERRAIN_OBJECT_NAME
from ..blender.node_graph import get_modifier_input, logger, set_modifier_input
from ..core.schema import BiomeSpec
from .ue5_format import (
    UE5_DEFAULT_RESOLUTION,
    blender_camera_vectors_to_ue5_rotator,
    blender_to_ue5_location,
    build_source_lattice,
    compute_ue5_landscape_settings,
    encode_heightmap_uint16,
    encode_mask_uint8,
    horizontal_fov_deg,
    resample_lattice_to_ue5_grid,
    lattice_is_uniform,
    sample_lattice_bilinear,
    slope_degrees_from_heightfield,
    slugify_biome_name,
    validate_ue5_resolution,
    write_png_gray,
)

PACK_FORMAT = "ai_biome_composer.ue5_landscape_pack"
LAYOUT_SPLINE_PREFIX = "AI_Biome_Spline_"  # PATH / RIVER layout curves (tree skeleton curves are excluded)
PACK_VERSION = 1

UE_IMPORT_SCRIPT_SOURCE = Path(__file__).with_name("ue5_import.py")
UE_IMPORT_SCRIPT_NAME = "import_to_unreal.py"
UE_MATERIAL_SCRIPT_NAME = "ue5_landscape_material.py"  # loaded by the importer from the pack folder
UE_LIGHTING_SCRIPT_NAME = "ue5_lighting.py"            # loaded by the importer from the pack folder
UE_WATER_FILES = ("ue5_water.py", "water_waves_normal.png")  # likewise
DEFAULT_EXPORT_ROOT = "//ue5_exports/"
SLOPE_MASK_MAX_DEG = 90.0

# mask file stem -> (terrain GN attribute, human-readable encoding)
MASK_SOURCES: dict[str, tuple[str | None, str]] = {
    "path": ("biome_path_mask", "biome_path_mask 0..1 -> 0..255 (1 = trail centre)"),
    "shoreline": ("biome_shoreline_mask", "biome_shoreline_mask 0..1 -> 0..255 (1 = wet waterline band)"),
    "clearing": ("biome_clearing_mask", "biome_clearing_mask 0..1 -> 0..255 (1 = hero clearing)"),
    "slope": (None, f"heightfield slope 0..{SLOPE_MASK_MAX_DEG:.0f} deg -> 0..255 (computed from heightmap.png)"),
    "moisture": ("biome_moisture", "biome_moisture 0..1 -> 0..255 (1 = wettest hollows & gullies)"),
}


def resolve_export_dir(root: str, biome_name: str) -> Path:
    """Resolve the export root (Blender '//' relative paths included) and append the biome slug folder."""
    raw = (root or DEFAULT_EXPORT_ROOT).strip() or DEFAULT_EXPORT_ROOT
    if raw.startswith("//") and not bpy.data.filepath:
        # Unsaved .blend: '//' has no anchor, so resolve it against the user's home folder (//ue5_exports/ -> ~/ue5_exports/)
        base = Path.home() / raw[2:]
    else:
        base = Path(bpy.path.abspath(raw))
    return base / slugify_biome_name(biome_name)


def spec_from_scene(scene: bpy.types.Scene) -> BiomeSpec | None:
    props = getattr(scene, "ai_biome", None)
    raw = getattr(props, "last_spec_json", "") if props is not None else ""
    if not raw:
        return None
    try:
        return BiomeSpec.from_dict(json.loads(raw))
    except Exception as exc:
        logger.warning("UE5 export: could not parse last_spec_json: %s", exc)
        return None


def _read_scalar_attribute(mesh: bpy.types.Mesh, name: str) -> np.ndarray | None:
    """Return a per-vertex float array for a scalar attribute on POINT, CORNER, or FACE domain (averaged to points)."""
    attr = mesh.attributes.get(name)
    if attr is None or attr.data_type not in {"FLOAT", "INT", "BOOLEAN", "INT8"}:
        return None
    count = len(attr.data)
    if attr.data_type == "FLOAT":
        vals = np.empty(count, dtype=np.float32)
        attr.data.foreach_get("value", vals)
    else:
        vals = np.array([float(d.value) for d in attr.data], dtype=np.float32)
    vals = vals.astype(np.float64)

    n_verts = len(mesh.vertices)
    if attr.domain == "POINT":
        return vals
    loop_verts = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loop_verts)
    if attr.domain == "CORNER":
        per_loop = vals
    elif attr.domain == "FACE":
        loop_totals = np.empty(len(mesh.polygons), dtype=np.int64)
        mesh.polygons.foreach_get("loop_total", loop_totals)
        per_loop = np.repeat(vals, loop_totals)
    else:
        return None
    sums = np.bincount(loop_verts, weights=per_loop, minlength=n_verts)
    cnts = np.bincount(loop_verts, minlength=n_verts)
    return np.divide(sums, cnts, out=np.zeros(n_verts), where=cnts > 0)


def _evaluate_terrain_samples(context: bpy.types.Context, terrain_obj: bpy.types.Object) -> dict[str, Any]:
    """Evaluate the terrain with its Geometry Nodes applied and return world-space vertices + scalar attributes.

    The ecosystem scatter modifier is bypassed during evaluation (it only adds instances, never moves the terrain),
    and the terrain is evaluated at its render resolution; both are restored afterwards.
    """
    eco_mod = terrain_obj.modifiers.get("AI_Biome_Ecosystem")
    terr_mod = terrain_obj.modifiers.get("AI_Terrain")
    restore: list[Any] = []
    try:
        if eco_mod is not None and eco_mod.show_viewport:
            eco_mod.show_viewport = False
            restore.append(lambda: setattr(eco_mod, "show_viewport", True))
        if terr_mod is not None:
            vp_res = get_modifier_input(terr_mod, "Viewport Resolution")
            rn_res = get_modifier_input(terr_mod, "Render Resolution")
            if vp_res is not None and rn_res is not None and int(rn_res) > int(vp_res):
                set_modifier_input(terr_mod, "Viewport Resolution", int(rn_res))
                restore.append(lambda: set_modifier_input(terr_mod, "Viewport Resolution", int(vp_res)))
        terrain_obj.update_tag()

        depsgraph = context.evaluated_depsgraph_get()
        depsgraph.update()
        eval_obj = terrain_obj.evaluated_get(depsgraph)
        mesh = eval_obj.to_mesh()
        try:
            n = len(mesh.vertices)
            if n < 4:
                raise RuntimeError("Evaluated terrain mesh has no usable vertices.")
            co = np.empty(n * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", co)
            co = co.reshape(n, 3).astype(np.float64)
            mw = np.array(eval_obj.matrix_world, dtype=np.float64)
            world = co @ mw[:3, :3].T + mw[:3, 3]
            attrs = {
                attr_name: _read_scalar_attribute(mesh, attr_name)
                for attr_name, _enc in MASK_SOURCES.values()
                if attr_name is not None
            }
        finally:
            eval_obj.to_mesh_clear()
    finally:
        for fn in reversed(restore):
            fn()
        terrain_obj.update_tag()
    return {"world": world, "attributes": attrs, "vertex_count": n}


def _evaluated_curve_points(curve_obj: bpy.types.Object, depsgraph: Any) -> list[list[float]]:
    eval_obj = curve_obj.evaluated_get(depsgraph)
    try:
        mesh = eval_obj.to_mesh()
    except RuntimeError:
        return []
    try:
        mw = eval_obj.matrix_world
        return [list(mw @ v.co) for v in mesh.vertices]
    finally:
        eval_obj.to_mesh_clear()


def _export_splines(context: bpy.types.Context, lattice: dict[str, Any], terr_mod: Any) -> list[dict[str, Any]]:
    col = bpy.data.collections.get(BIOME_COLLECTION_NAME)
    if col is None:
        return []
    depsgraph = context.evaluated_depsgraph_get()
    out: list[dict[str, Any]] = []
    layout_curves = (o for o in col.all_objects if o.type == "CURVE" and o.name.startswith(LAYOUT_SPLINE_PREFIX))
    for obj in sorted(layout_curves, key=lambda o: o.name):
        role = "RIVER" if "river" in obj.name.lower() else ("PATH" if "path" in obj.name.lower() else "SPLINE")
        width = get_modifier_input(terr_mod, f"{role.title()} Width") if terr_mod is not None and role != "SPLINE" else None
        depth = get_modifier_input(terr_mod, f"{role.title()} Depth") if terr_mod is not None and role != "SPLINE" else None
        mw = obj.matrix_world
        control: list[list[float]] = []
        closed = False
        for sp in obj.data.splines:
            closed = closed or bool(sp.use_cyclic_u)
            if sp.type == "BEZIER":
                control.extend(list(mw @ bp.co) for bp in sp.bezier_points)
            else:
                control.extend(list(mw @ Vector(p.co[:3])) for p in sp.points)
        samples = _evaluated_curve_points(obj, depsgraph) or control
        # Drape the evaluated centreline onto the exported heightfield so UE splines sit on the landscape
        if samples:
            xs = np.array([p[0] for p in samples])
            ys = np.array([p[1] for p in samples])
            zs = sample_lattice_bilinear(lattice, "z", xs, ys)
            draped = [[float(x), float(y), float(z)] for x, y, z in zip(xs, ys, zs)]
        else:
            draped = []
        out.append(
            {
                "name": obj.name,
                "role": role,
                "closed": closed,
                "width_m": None if width is None else float(width),
                "carve_depth_m": None if depth is None else float(depth),
                "control_points_blender_m": [[float(c) for c in p] for p in control],
                "control_points_ue_cm": [blender_to_ue5_location(p) for p in control],
                "samples_on_terrain_blender_m": draped,
                "samples_on_terrain_ue_cm": [blender_to_ue5_location(p) for p in draped],
            }
        )
    return out


def _export_hero_clearing(lattice: dict[str, Any], terr_mod: Any) -> dict[str, Any] | None:
    em = bpy.data.objects.get("AI_Biome_Hero_Clearing")
    if em is None:
        return None
    loc = em.matrix_world.translation
    radius = get_modifier_input(terr_mod, "Hero Clearing Radius") if terr_mod is not None else None
    if radius is None:
        radius = float(getattr(em, "empty_display_size", 0.0))
    z = float(sample_lattice_bilinear(lattice, "z", np.array([loc.x]), np.array([loc.y]))[0])
    centre = [float(loc.x), float(loc.y), z]
    return {
        "center_blender_m": centre,
        "center_ue_cm": blender_to_ue5_location(centre),
        "radius_m": float(radius),
        "radius_cm": float(radius) * 100.0,
    }


def _export_camera(scene: bpy.types.Scene) -> dict[str, Any] | None:
    cam = scene.camera
    if cam is None or cam.type != "CAMERA":
        return None
    mw = cam.matrix_world
    rot = mw.to_3x3().normalized()
    forward = rot @ Vector((0.0, 0.0, -1.0))
    up = rot @ Vector((0.0, 1.0, 0.0))
    data = cam.data
    loc = [float(c) for c in mw.translation]
    return {
        "name": cam.name,
        "location_blender_m": loc,
        "location_ue_cm": blender_to_ue5_location(loc),
        "rotation_ue_deg": blender_camera_vectors_to_ue5_rotator(forward, up),
        "forward_blender": [float(c) for c in forward],
        "up_blender": [float(c) for c in up],
        "focal_length_mm": float(data.lens),
        "sensor_width_mm": float(data.sensor_width),
        "sensor_height_mm": float(data.sensor_height),
        "sensor_fit": str(data.sensor_fit),
        "horizontal_fov_deg": horizontal_fov_deg(data.lens, data.sensor_width),
        "clip_start_cm": float(data.clip_start) * 100.0,
        "clip_end_cm": float(data.clip_end) * 100.0,
        "dof": {
            "enabled": bool(data.dof.use_dof),
            "focus_distance_cm": float(data.dof.focus_distance) * 100.0,
            "aperture_fstop": float(data.dof.aperture_fstop),
        },
        "render_resolution": [int(scene.render.resolution_x), int(scene.render.resolution_y)],
    }


def _water_level_world_z(spec: BiomeSpec | None, terrain_obj: bpy.types.Object, terr_mod: Any) -> float | None:
    if spec is None or spec.atmosphere.water_type == "NONE":
        return None
    local_z = get_modifier_input(terr_mod, "Water Level Z") if terr_mod is not None else None
    if local_z is None:
        local_z = float(spec.terrain.height_scale) * float(spec.atmosphere.water_level_ratio)
    return float((terrain_obj.matrix_world @ Vector((0.0, 0.0, float(local_z)))).z)


def export_ue5_pack(
    output_dir: str,
    resolution: int = UE5_DEFAULT_RESOLUTION,
    spec: BiomeSpec | None = None,
    *,
    context: bpy.types.Context | None = None,
    terrain_obj: bpy.types.Object | None = None,
) -> dict[str, Any]:
    """Write a UE5 Landscape pack (heightmap.png, mask_*.png, layout.json, biome_spec.json) into ``output_dir``.

    ``output_dir`` is used as-is (absolute, or Blender '//'-relative). Returns a summary dict with the written files
    and the exact Landscape import settings (scale, location, resolution, components).
    """
    res = validate_ue5_resolution(resolution)
    ctx = context or bpy.context
    scene = ctx.scene
    terrain = terrain_obj or bpy.data.objects.get(TERRAIN_OBJECT_NAME)
    if terrain is None:
        raise RuntimeError("No generated terrain found. Generate or apply a biome before exporting to UE5.")
    biome_spec = spec or spec_from_scene(scene)

    out_dir = Path(bpy.path.abspath(str(output_dir)))
    out_dir.mkdir(parents=True, exist_ok=True)

    samples = _evaluate_terrain_samples(ctx, terrain)
    world = samples["world"]
    attrs = samples["attributes"]
    fields: dict[str, Any] = {"z": world[:, 2]}
    for attr_name, values in attrs.items():
        if values is not None and values.size == world.shape[0]:
            fields[attr_name] = values
    lattice = build_source_lattice(world[:, 0], world[:, 1], fields)
    x_min, x_max = float(lattice["x"][0]), float(lattice["x"][-1])
    y_min, y_max = float(lattice["y"][0]), float(lattice["y"][-1])
    # Catmull-Rom for the heightmap (smooth upsampling, no faceting), bilinear for masks (no overshoot)
    grids = resample_lattice_to_ue5_grid(lattice, res, (x_min, x_max, y_min, y_max), cubic_names=("z",))

    z_grid = grids["z"]
    z_min, z_max = float(z_grid.min()), float(z_grid.max())
    terr_mod = terrain.modifiers.get("AI_Terrain")
    water_z = _water_level_world_z(biome_spec, terrain, terr_mod)
    settings = compute_ue5_landscape_settings(res, x_min, x_max, y_min, y_max, z_min, z_max, water_level_z=water_z)

    files: dict[str, str] = {}
    heightmap_path = out_dir / "heightmap.png"
    write_png_gray(heightmap_path, encode_heightmap_uint16(z_grid, z_min, z_max), 16)
    files["heightmap"] = heightmap_path.name

    cell_x = (x_max - x_min) / (res - 1)
    cell_y = (y_max - y_min) / (res - 1)
    masks_meta: dict[str, Any] = {}
    for stem, (attr_name, encoding) in MASK_SOURCES.items():
        if attr_name is None:
            mask = slope_degrees_from_heightfield(z_grid, cell_x, cell_y) / SLOPE_MASK_MAX_DEG
            present = True
        elif attr_name in grids:
            mask = grids[attr_name]
            present = True
        else:
            mask = np.zeros_like(z_grid)
            present = False
        mask_path = out_dir / f"mask_{stem}.png"
        write_png_gray(mask_path, encode_mask_uint8(mask), 8)
        files[f"mask_{stem}"] = mask_path.name
        masks_meta[stem] = {"file": mask_path.name, "bit_depth": 8, "encoding": encoding, "source_present": present}

    spec_dict = biome_spec.to_dict() if biome_spec is not None else None
    if spec_dict is not None:
        spec_path = out_dir / "biome_spec.json"
        spec_path.write_text(json.dumps(spec_dict, indent=2), encoding="utf-8")
        files["biome_spec"] = spec_path.name

    layout = {
        "format": PACK_FORMAT,
        "version": PACK_VERSION,
        "biome_name": biome_spec.biome_name if biome_spec is not None else "",
        "coordinate_system": {
            "blender": "right-handed, Z up, metres",
            "ue5": "left-handed, Z up, centimetres",
            "conversion": "ue = (x * 100, -y * 100, z * 100)",
            "image_origin": "top-left pixel = Blender (x_min, y_max) = UE (min X, min Y); rows run toward UE +Y",
        },
        "landscape": settings,
        "heightmap": {
            "file": heightmap_path.name,
            "bit_depth": 16,
            "color_type": "grayscale",
            "encoding": "linear: 0 = z_min_m, 65535 = z_max_m, 32768 = location_z_cm",
        },
        "masks": masks_meta,
        "source": {
            "terrain_object": terrain.name,
            "vertex_count": int(samples["vertex_count"]),
            "lattice_size": [int(lattice["x"].size), int(lattice["y"].size)],
            "is_regular_lattice": bool(lattice["is_lattice"]),
            "heightmap_interpolation": "catmull-rom" if lattice_is_uniform(lattice) else "bilinear",
            "bounds_blender_m": {"x_min": x_min, "x_max": x_max, "y_min": y_min, "y_max": y_max, "z_min": z_min, "z_max": z_max},
        },
        "water": None
        if water_z is None
        else {
            "type": biome_spec.atmosphere.water_type if biome_spec is not None else "UNKNOWN",
            "level_z_m": water_z,
            "level_z_cm": water_z * 100.0,
        },
        "splines": _export_splines(ctx, lattice, terr_mod),
        "hero_clearing": _export_hero_clearing(lattice, terr_mod),
        "camera": _export_camera(scene),
        "import_instructions": [
            f"Automatic: in the Unreal Editor run Tools > Execute Python Script... > {UE_IMPORT_SCRIPT_NAME} "
            "(needs the Python Editor Script Plugin). It builds the landscape (with MI_AIBiome_Landscape_Active "
            "wired to the masks), water plane and camera from this file.",
            "Megascans/Fab: assign textures to the <Layer>_BaseColor/_Normal/_ORM slots of "
            "/Game/AIBiome/MI_AIBiome_Landscape_Active and tick UseTextures; re-imports keep them.",
            "Manual alternative: Landscape Mode > Manage > New > Import from File: choose heightmap.png.",
            f"Set Section Size {settings['section_size']}x{settings['section_size']} quads, "
            f"{settings['sections_per_component']}x{settings['sections_per_component']} sections per component, "
            f"{settings['components']}x{settings['components']} components (resolution {res}x{res}).",
            "Scale X/Y/Z = landscape.scale_x_cm / scale_y_cm / scale_z_cm (enter 4+ decimals); "
            "Location = landscape.location_cm (the landscape centre).",
            "Check: after import the Landscape actor's Details > Location reads landscape.actor_location_cm "
            f"({settings['actor_location_cm'][0]:.1f}, {settings['actor_location_cm'][1]:.1f}, "
            f"{settings['actor_location_cm'][2]:.2f}).",
            "Import mask_*.png as weight-blend layer maps (same resolution, same orientation).",
        ],
        "biome_spec": spec_dict,
    }
    layout_path = out_dir / "layout.json"
    layout_path.write_text(json.dumps(layout, indent=2), encoding="utf-8")
    files["layout"] = layout_path.name

    script_path = out_dir / UE_IMPORT_SCRIPT_NAME
    shutil.copyfile(UE_IMPORT_SCRIPT_SOURCE, script_path)
    files["unreal_import_script"] = script_path.name
    material_script = out_dir / UE_MATERIAL_SCRIPT_NAME
    shutil.copyfile(UE_IMPORT_SCRIPT_SOURCE.with_name(UE_MATERIAL_SCRIPT_NAME), material_script)
    files["unreal_material_script"] = material_script.name
    lighting_script = out_dir / UE_LIGHTING_SCRIPT_NAME
    shutil.copyfile(UE_IMPORT_SCRIPT_SOURCE.with_name(UE_LIGHTING_SCRIPT_NAME), lighting_script)
    files["unreal_lighting_script"] = lighting_script.name
    for name in UE_WATER_FILES:
        shutil.copyfile(UE_IMPORT_SCRIPT_SOURCE.with_name(name), out_dir / name)

    return {"output_dir": str(out_dir), "files": files, "landscape": settings, "layout_path": str(layout_path)}


def format_landscape_report(summary: dict[str, Any]) -> str:
    """One-line info-bar summary with the values to paste into UE5's Landscape Import panel."""
    s = summary["landscape"]
    loc = s["location_cm"]
    return (
        f"UE5 pack {s['resolution']}x{s['resolution']} -> {summary['output_dir']} | "
        f"Scale X {s['scale_x_cm']:.4f}  Y {s['scale_y_cm']:.4f}  Z {s['scale_z_cm']:.4f} | "
        f"Location X {loc[0]:.1f}  Y {loc[1]:.1f}  Z {s['location_z_cm']:.2f} cm"
    )

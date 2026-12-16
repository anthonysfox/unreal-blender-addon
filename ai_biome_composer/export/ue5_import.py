"""One-click Unreal Engine 5 importer for AI Biome Composer landscape packs.

This file is copied into every exported pack as ``import_to_unreal.py``. It runs
inside the Unreal Editor (Python Editor Script Plugin) and reads the adjacent
``layout.json``, so no numbers have to be typed by hand:

    Unreal Editor > Tools > Execute Python Script...  > import_to_unreal.py

or, from the Output Log's command box (set to ``Cmd``):

    py "C:/path/to/pack/import_to_unreal.py" --no-water

What it does, in the currently open level:
  1. removes the landscape/actors from an earlier import of the same pack,
  2. imports mask_path/shoreline/moisture.png as linear mask textures and makes sure the
     master landscape material (ue5_landscape_material.py, shipped alongside) is current,
  3. creates a Landscape with the exact size, scale, location and component layout,
     using the biome's own MI_<slug>_Landscape, and imports heightmap.png (no flip, no resample),
  4. updates only bounds, masks, BiomeSpec tints and shoreline wetness on that instance,
     leaving any Megascans/Fab textures you assigned to its layer slots untouched,
  5. adds a water plane at the exported water level (if the biome has water),
  6. adds a CineCamera matching the Blender hero camera and points the viewport at it,
  7. drops TargetPoint markers on trail/river control points and the hero clearing.

Options: --pack DIR  --material /Game/Path/M_Mat  --rebuild-material  --no-replace
         --no-water  --no-camera  --no-markers  --no-pilot

The planning half (everything above ``run``) is plain Python so it can be unit
tested without Unreal; ``unreal`` is only imported inside ``run``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

PACK_FORMAT = "ai_biome_composer.ue5_landscape_pack"
SUPPORTED_RESOLUTIONS = (505, 1009, 2017)
QUADS_PER_SECTION = 63
SECTIONS_PER_COMPONENT = 2
CONTENT_ROOT = "/Game/AIBiome"
# Levels made before per-biome materials still use the old "M_AIBiome_Water", so that one is left alone.
WATER_MATERIAL_NAME = "M_AIBiome_WaterSurface"
MATERIAL_MODULE_FILE = "ue5_landscape_material.py"
LIGHTING_MODULE_FILE = "ue5_lighting.py"
ENGINE_PLANE_MESH = "/Engine/BasicShapes/Plane"
ENGINE_PLANE_SIZE_CM = 100.0
ACTOR_TAG_PREFIX = "AIBiome:"
LOCATION_TOLERANCE_CM = 1.0
WATER_COLOR_DEPTH = 0.18


class PackError(RuntimeError):
    """The pack folder or its layout.json cannot be imported."""


def slugify(name: str) -> str:
    slug = re.sub(r"[^0-9a-zA-Z]+", "_", str(name or "")).strip("_").lower()
    return slug or "biome"


def default_pack_dir() -> Path:
    here = globals().get("__file__")
    return Path(here).resolve().parent if here else Path.cwd()


def load_layout(pack_dir: Path) -> dict[str, Any]:
    layout_path = Path(pack_dir) / "layout.json"
    if not layout_path.is_file():
        raise PackError(f"No layout.json in {pack_dir}. Run this script from inside an exported pack folder.")
    with layout_path.open("r", encoding="utf-8") as fh:
        layout = json.load(fh)
    if layout.get("format") != PACK_FORMAT:
        raise PackError(f"{layout_path} is not an AI Biome Composer UE5 pack (format={layout.get('format')!r}).")
    return layout


def _vec3(values: Any, what: str) -> list[float]:
    try:
        out = [float(v) for v in values]
    except (TypeError, ValueError) as exc:
        raise PackError(f"{what} is not a list of numbers: {values!r}") from exc
    if len(out) != 3:
        raise PackError(f"{what} needs 3 values, got {len(out)}")
    return out


def build_import_plan(layout: dict[str, Any], pack_dir: Path, slug: str | None = None) -> dict[str, Any]:
    """Turn layout.json into exact actor/landscape arguments (pure, Unreal-free).

    ``slug`` overrides the name-based id, so two biomes called the same can live in one project.
    """
    pack_dir = Path(pack_dir)
    land = layout.get("landscape") or {}
    res = int(land.get("resolution", 0))
    if res not in SUPPORTED_RESOLUTIONS:
        raise PackError(f"Unsupported landscape resolution {res}; expected one of {SUPPORTED_RESOLUTIONS}.")
    components = int(land.get("components", 0))
    quads_per_component = QUADS_PER_SECTION * SECTIONS_PER_COMPONENT
    if components * quads_per_component + 1 != res:
        raise PackError(
            f"layout.json landscape is inconsistent: {components} components x {quads_per_component} quads + 1 != {res}."
        )

    heightmap_name = (layout.get("heightmap") or {}).get("file", "heightmap.png")
    heightmap = pack_dir / heightmap_name
    if not heightmap.is_file():
        raise PackError(f"Missing {heightmap}.")

    centre = _vec3(land.get("location_cm"), "landscape.location_cm")
    scale = _vec3(land.get("scale_cm"), "landscape.scale_cm")
    expected_actor = _vec3(land.get("actor_location_cm"), "landscape.actor_location_cm")
    width_cm = float(land.get("world_width_m", 0.0)) * 100.0
    depth_cm = float(land.get("world_depth_m", 0.0)) * 100.0

    biome_name = str(layout.get("biome_name") or pack_dir.name)
    slug = slugify(slug or biome_name)
    prefix = f"AI_Biome_{slug}"
    folder = f"AI_Biome/{slug}"

    plan: dict[str, Any] = {
        "biome_name": biome_name,
        "slug": slug,
        "tag": ACTOR_TAG_PREFIX + slug,
        "folder": folder,
        "content_path": CONTENT_ROOT,
        "landscape": {
            "label": f"{prefix}_Landscape",
            "location_cm": centre,
            "scale_cm": scale,
            "components": components,
            "sections_per_component": SECTIONS_PER_COMPONENT,
            "quads_per_section": QUADS_PER_SECTION,
            "resolution": res,
            "heightmap": str(heightmap),
            "expected_actor_location_cm": expected_actor,
            "width_cm": width_cm,
            "depth_cm": depth_cm,
        },
        "water": None,
        "camera": None,
        "markers": [],
        "masks": {},
        "biome_spec": layout.get("biome_spec") or {},
        "layout_water": layout.get("water"),
    }

    for stem, meta in (layout.get("masks") or {}).items():
        mask_file = pack_dir / str((meta or {}).get("file", f"mask_{stem}.png"))
        if mask_file.is_file():
            plan["masks"][stem] = str(mask_file)

    water = layout.get("water") or {}
    level_cm = water.get("level_z_cm", land.get("water_level_z_cm"))
    if level_cm is not None and width_cm > 0.0 and depth_cm > 0.0:
        plan["water"] = {
            "label": f"{prefix}_Water",
            "location_cm": [centre[0], centre[1], float(level_cm)],
            "scale": [width_cm / ENGINE_PLANE_SIZE_CM, depth_cm / ENGINE_PLANE_SIZE_CM, 1.0],
        }

    cam = layout.get("camera")
    if cam and cam.get("location_ue_cm") and cam.get("rotation_ue_deg"):
        rot = cam["rotation_ue_deg"]
        dof = cam.get("dof") or {}
        plan["camera"] = {
            "label": f"{prefix}_Camera",
            "location_cm": _vec3(cam["location_ue_cm"], "camera.location_ue_cm"),
            "rotation_deg": {
                "pitch": float(rot.get("pitch", 0.0)),
                "yaw": float(rot.get("yaw", 0.0)),
                "roll": float(rot.get("roll", 0.0)),
            },
            "focal_length_mm": float(cam.get("focal_length_mm", 35.0)),
            "sensor_width_mm": float(cam.get("sensor_width_mm", 36.0)),
            "sensor_height_mm": float(cam.get("sensor_height_mm", 24.0)),
            "focus_distance_cm": float(dof["focus_distance_cm"]) if dof.get("enabled") and dof.get("focus_distance_cm") else None,
            "aperture_fstop": float(dof["aperture_fstop"]) if dof.get("enabled") and dof.get("aperture_fstop") else None,
        }

    markers: list[dict[str, Any]] = []
    for spline in layout.get("splines") or []:
        role = str(spline.get("role", "SPLINE")).title()
        name = slugify(spline.get("name", role))
        draped = [_vec3(p, f"spline {name} sample") for p in spline.get("samples_on_terrain_ue_cm") or []]
        for i, point in enumerate(spline.get("control_points_ue_cm") or []):
            loc = _vec3(point, f"spline {name} point {i}")
            if draped:  # Blender layout curves are flat; sit the marker on the terrain instead
                nearest = min(draped, key=lambda s: (s[0] - loc[0]) ** 2 + (s[1] - loc[1]) ** 2)
                loc[2] = nearest[2]
            markers.append({
                "label": f"{prefix}_{role}_{name}_{i:02d}",
                "location_cm": loc,
                "folder": f"{folder}/Splines",
            })
    clearing = layout.get("hero_clearing")
    if clearing and clearing.get("center_ue_cm"):
        markers.append({
            "label": f"{prefix}_HeroClearing",
            "location_cm": _vec3(clearing["center_ue_cm"], "hero_clearing.center_ue_cm"),
            "folder": folder,
        })
    plan["markers"] = markers
    return plan


def parse_args(argv: list[str]) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "pack": None, "material": None, "replace": True, "water": True,
        "camera": True, "markers": True, "pilot": True, "lighting": True, "rebuild_material": False,
    }
    it = iter(argv)
    for arg in it:
        if arg == "--pack":
            opts["pack"] = next(it, None)
        elif arg == "--material":
            opts["material"] = next(it, None)
        elif arg in ("--no-replace", "--no-water", "--no-camera", "--no-markers", "--no-pilot", "--no-lighting"):
            opts[arg[5:]] = False
        elif arg == "--rebuild-material":
            opts["rebuild_material"] = True
    return opts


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


def _tag_actor(unreal: Any, actor: Any, plan: dict[str, Any], label: str, folder: str | None = None) -> None:
    actor.set_actor_label(label)
    actor.set_editor_property("tags", [unreal.Name(plan["tag"])])
    actor.set_folder_path(folder or plan["folder"])


def _find_previous(unreal: Any, tag: str, cls: Any, label_end: str) -> Any:
    for actor in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
        if isinstance(actor, cls) and unreal.Name(tag) in list(actor.tags) and actor.get_actor_label().endswith(label_end):
            return actor
    return None


def _remove_previous(unreal: Any, tag_name: str, *, keep_lights: bool) -> int:
    """Delete a biome's actors. ``keep_lights`` leaves its sun, sky, fog and exposure as they are."""
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    land_sub = unreal.get_editor_subsystem(unreal.LandscapeEditorSubsystem)
    tag = unreal.Name(tag_name)
    lights = (unreal.DirectionalLight, unreal.SkyLight, unreal.ExponentialHeightFog, unreal.PostProcessVolume)
    removed = 0
    for actor in list(actor_sub.get_all_level_actors()):
        try:
            if tag not in list(actor.tags):
                continue
        except Exception:
            continue
        if keep_lights and isinstance(actor, lights):
            continue
        if isinstance(actor, unreal.Landscape):
            land_sub.delete_landscape(actor)
        else:
            actor_sub.destroy_actor(actor)
        removed += 1
    return removed


def _new_material(unreal: Any, name: str) -> tuple[Any, bool]:
    path = f"{CONTENT_ROOT}/{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        return unreal.EditorAssetLibrary.load_asset(path), False
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    return tools.create_asset(name, CONTENT_ROOT, unreal.Material, unreal.MaterialFactoryNew()), True


def _finish_material(unreal: Any, mat: Any) -> None:
    try:
        unreal.MaterialEditingLibrary.recompile_material(mat)
    except Exception as exc:  # e.g. -nullrhi: the editor compiles it on first use instead
        _log(f"Material {mat.get_name()} will compile on first use ({exc}).")
    unreal.EditorAssetLibrary.save_loaded_asset(mat)


def _expr(unreal: Any, mat: Any, cls: Any, x: int, y: int, **props: Any) -> Any:
    node = unreal.MaterialEditingLibrary.create_material_expression(mat, cls, x, y)
    for key, value in props.items():
        node.set_editor_property(key, value)
    return node


def load_material_module(search_dir: Path | None = None) -> Any:
    """Load ue5_landscape_material.py fresh from the pack (never a stale cached copy)."""
    folder = Path(search_dir) if search_dir else default_pack_dir()
    path = folder / MATERIAL_MODULE_FILE
    if not path.is_file():
        raise PackError(f"{MATERIAL_MODULE_FILE} is missing next to the importer in {folder}. Re-export the pack.")
    spec = importlib.util.spec_from_file_location("aibiome_landscape_material_runtime", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_lighting_module(search_dir: Path | None = None) -> Any | None:
    """Load optional ue5_lighting.py sibling when present (None for older packs without it)."""
    folder = Path(search_dir) if search_dir else default_pack_dir()
    path = folder / LIGHTING_MODULE_FILE
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("aibiome_lighting_runtime", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ensure_water_material(unreal: Any, *, force: bool = False) -> Any:
    mat, created = _new_material(unreal, WATER_MATERIAL_NAME)
    if not created and not force:
        return mat
    mel = unreal.MaterialEditingLibrary
    mel.delete_all_material_expressions(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    try:
        mat.set_editor_property("translucency_lighting_mode", unreal.TranslucencyLightingMode.TLM_SURFACE_PER_PIXEL_LIGHTING)
    except Exception:
        pass
    # Fog on translucency is computed per vertex by default. The water is one quad with corners kilometres
    # away, so the whole lake would come out fully fogged (flat beige).
    mat.set_editor_property("compute_fog_per_pixel", True)
    color = _expr(unreal, mat, unreal.MaterialExpressionVectorParameter, -400, -250,
                  parameter_name="Water Color", default_value=unreal.LinearColor(0.008, 0.026, 0.022, 1.0))
    rough = _expr(unreal, mat, unreal.MaterialExpressionScalarParameter, -400, -50,
                  parameter_name="Roughness", default_value=0.07)
    spec = _expr(unreal, mat, unreal.MaterialExpressionConstant, -400, 50, r=0.40)
    opacity = _expr(unreal, mat, unreal.MaterialExpressionScalarParameter, -700, 220,
                    parameter_name="Opacity", default_value=0.92)
    ripple_strength = _expr(unreal, mat, unreal.MaterialExpressionScalarParameter, -550, 520,
                            parameter_name="RippleStrength", default_value=0.14)

    # Shoreline shallow-bank opacity fade
    df_opac = _expr(unreal, mat, unreal.MaterialExpressionConstant, -900, 140, r=1.0)
    df_dist = _expr(unreal, mat, unreal.MaterialExpressionConstant, -900, 220, r=260.0)
    depth_fade = _expr(unreal, mat, unreal.MaterialExpressionDepthFade, -700, 140)
    mel.connect_material_expressions(df_opac, "", depth_fade, "Opacity")
    mel.connect_material_expressions(df_dist, "", depth_fade, "FadeDistance")
    shore_opac = _expr(unreal, mat, unreal.MaterialExpressionConstant, -700, 80, r=0.14)
    lerp_opac = _expr(unreal, mat, unreal.MaterialExpressionLinearInterpolate, -400, 160)
    mel.connect_material_expressions(shore_opac, "", lerp_opac, "A")
    mel.connect_material_expressions(opacity, "", lerp_opac, "B")
    mel.connect_material_expressions(depth_fade, "", lerp_opac, "Alpha")

    # Two uncorrelated animated noise waves -> XY ripple normal
    wp = _expr(unreal, mat, unreal.MaterialExpressionWorldPosition, -1250, 380)
    tm = _expr(unreal, mat, unreal.MaterialExpressionTime, -1250, 500)
    d1_vec = _expr(unreal, mat, unreal.MaterialExpressionConstant3Vector, -1250, 580,
                   constant=unreal.LinearColor(18.0, 7.0, 0.0, 0.0))
    d2_vec = _expr(unreal, mat, unreal.MaterialExpressionConstant3Vector, -1250, 700,
                   constant=unreal.LinearColor(-11.0, 15.0, 0.0, 0.0))
    m1 = _expr(unreal, mat, unreal.MaterialExpressionMultiply, -1050, 520)
    m2 = _expr(unreal, mat, unreal.MaterialExpressionMultiply, -1050, 660)
    mel.connect_material_expressions(tm, "", m1, "A")
    mel.connect_material_expressions(d1_vec, "", m1, "B")
    mel.connect_material_expressions(tm, "", m2, "A")
    mel.connect_material_expressions(d2_vec, "", m2, "B")
    a1 = _expr(unreal, mat, unreal.MaterialExpressionAdd, -900, 440)
    a2 = _expr(unreal, mat, unreal.MaterialExpressionAdd, -900, 600)
    mel.connect_material_expressions(wp, "", a1, "A")
    mel.connect_material_expressions(m1, "", a1, "B")
    mel.connect_material_expressions(wp, "", a2, "A")
    mel.connect_material_expressions(m2, "", a2, "B")

    n_props = dict(levels=3, output_min=-1.0, output_max=1.0, turbulence=False, quality=1,
                   noise_function=unreal.NoiseFunction.NOISEFUNCTION_SIMPLEX_TEX)
    nx = _expr(unreal, mat, unreal.MaterialExpressionNoise, -720, 440, scale=0.014, **n_props)
    ny = _expr(unreal, mat, unreal.MaterialExpressionNoise, -720, 600, scale=0.019, **n_props)
    mel.connect_material_expressions(a1, "", nx, "World Position")
    mel.connect_material_expressions(a2, "", ny, "World Position")

    app_xy = _expr(unreal, mat, unreal.MaterialExpressionAppendVector, -550, 440)
    mel.connect_material_expressions(nx, "", app_xy, "A")
    mel.connect_material_expressions(ny, "", app_xy, "B")
    scale_xy = _expr(unreal, mat, unreal.MaterialExpressionMultiply, -400, 460)
    mel.connect_material_expressions(app_xy, "", scale_xy, "A")
    mel.connect_material_expressions(ripple_strength, "", scale_xy, "B")
    z_one = _expr(unreal, mat, unreal.MaterialExpressionConstant, -400, 560, r=1.0)
    app_xyz = _expr(unreal, mat, unreal.MaterialExpressionAppendVector, -250, 480)
    mel.connect_material_expressions(scale_xy, "", app_xyz, "A")
    mel.connect_material_expressions(z_one, "", app_xyz, "B")
    norm_n = _expr(unreal, mat, unreal.MaterialExpressionNormalize, -120, 480)
    mel.connect_material_expressions(app_xyz, "", norm_n, "VectorInput")

    mel.connect_material_property(color, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(spec, "", unreal.MaterialProperty.MP_SPECULAR)
    mel.connect_material_property(lerp_opac, "", unreal.MaterialProperty.MP_OPACITY)
    mel.connect_material_property(norm_n, "", unreal.MaterialProperty.MP_NORMAL)
    _finish_material(unreal, mat)
    return mat


def _ensure_water_instance(unreal: Any, plan: dict[str, Any]) -> Any:
    """This biome's own water instance. Its colour comes from the spec once; later tweaks are kept."""
    eal = unreal.EditorAssetLibrary
    folder, name = f"{CONTENT_ROOT}/{plan['slug']}", f"MI_{plan['slug']}_Water"
    if eal.does_asset_exist(f"{folder}/{name}"):
        return eal.load_asset(f"{folder}/{name}")
    mel = unreal.MaterialEditingLibrary
    mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    mel.set_material_instance_parent(mi, _ensure_water_material(unreal))
    color = ((plan.get("biome_spec") or {}).get("atmosphere") or {}).get("water_color")
    if color:
        # The spec gives a surface colour for Blender's glass; deep water in Unreal needs a much darker base.
        r, g, b = (float(c) * WATER_COLOR_DEPTH for c in color[:3])
        mel.set_material_instance_vector_parameter_value(mi, "Water Color", unreal.LinearColor(r, g, b, 1.0))
    mel.update_material_instance(mi)
    eal.save_loaded_asset(mi, False)
    return mi


def _create_landscape(unreal: Any, plan: dict[str, Any], material: Any) -> Any:
    spec = plan["landscape"]
    land_sub = unreal.get_editor_subsystem(unreal.LandscapeEditorSubsystem)
    landscape = land_sub.create_landscape(
        unreal.Vector(*spec["location_cm"]),
        unreal.Rotator(roll=0.0, pitch=0.0, yaw=0.0),
        unreal.Vector(*spec["scale_cm"]),
        unreal.IntPoint(spec["components"], spec["components"]),
        spec["sections_per_component"],
        spec["quads_per_section"],
        material,
    )
    if landscape is None:
        raise PackError("Unreal refused to create the landscape (see the Output Log for the reason).")
    layer_name = "Layer"
    try:
        layers = landscape.get_edit_layers()
        if layers:
            layer_name = str(layers[0].get_layer_name())
    except Exception:
        pass
    ok = land_sub.import_heightmap_from_file(landscape, layer_name, spec["heightmap"], False, False)
    if ok is False:
        raise PackError(f"Heightmap import failed for {spec['heightmap']}.")
    _tag_actor(unreal, landscape, plan, spec["label"])
    return landscape


def _spawn_water(unreal: Any, plan: dict[str, Any], material: Any) -> Any:
    spec = plan["water"]
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actor = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(*spec["location_cm"]))
    comp = actor.static_mesh_component
    comp.set_static_mesh(unreal.EditorAssetLibrary.load_asset(ENGINE_PLANE_MESH))
    comp.set_material(0, material)
    comp.set_editor_property("cast_shadow", False)
    water_type = str((plan.get("layout_water") or {}).get("type") or "WATER").upper()
    sx, sy, sz = (float(v) for v in spec["scale"])
    if water_type == "WATER":
        sx, sy = max(sx, 10000.0), max(sy, 10000.0)
    actor.set_actor_scale3d(unreal.Vector(sx, sy, sz))
    _tag_actor(unreal, actor, plan, spec["label"])
    return actor


def _spawn_camera(unreal: Any, plan: dict[str, Any]) -> Any:
    spec = plan["camera"]
    rot = spec["rotation_deg"]
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    rotator = unreal.Rotator(roll=rot["roll"], pitch=rot["pitch"], yaw=rot["yaw"])
    actor = actor_sub.spawn_actor_from_class(unreal.CineCameraActor, unreal.Vector(*spec["location_cm"]), rotator)
    actor.set_actor_rotation(rotator, False)
    cine = actor.get_cine_camera_component()
    filmback = cine.get_editor_property("filmback")
    filmback.set_editor_property("sensor_width", spec["sensor_width_mm"])
    filmback.set_editor_property("sensor_height", spec["sensor_height_mm"])
    cine.set_editor_property("filmback", filmback)
    cine.set_editor_property("current_focal_length", spec["focal_length_mm"])
    if spec["aperture_fstop"]:
        cine.set_editor_property("current_aperture", spec["aperture_fstop"])
    if spec["focus_distance_cm"]:
        focus = cine.get_editor_property("focus_settings")
        focus.set_editor_property("focus_method", unreal.CameraFocusMethod.MANUAL)
        focus.set_editor_property("manual_focus_distance", spec["focus_distance_cm"])
        cine.set_editor_property("focus_settings", focus)
    _tag_actor(unreal, actor, plan, spec["label"])
    return actor


def _spawn_markers(unreal: Any, plan: dict[str, Any]) -> int:
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for marker in plan["markers"]:
        actor = actor_sub.spawn_actor_from_class(unreal.TargetPoint, unreal.Vector(*marker["location_cm"]))
        _tag_actor(unreal, actor, plan, marker["label"], marker["folder"])
    return len(plan["markers"])


def run(pack_dir: Path | str | None = None, *, material: str | None = None, replace: bool = True,
        water: bool = True, camera: bool = True, markers: bool = True, pilot: bool = True,
        lighting: bool = True, rebuild_material: bool = False, slug: str | None = None,
        clear_slugs: list[str] | None = None) -> dict[str, Any]:
    """Import a pack. ``clear_slugs`` also removes other biomes from the open level."""
    import unreal

    pack = Path(pack_dir) if pack_dir else default_pack_dir()
    plan = build_import_plan(load_layout(pack), pack, slug)
    spec = plan["landscape"]
    report: dict[str, Any] = {"biome": plan["biome_name"], "slug": plan["slug"], "pack": str(pack)}

    # Assets first (outside the undo transaction): masks, master material, active instance.
    mat_mod = None
    instance = None
    mask_textures: dict[str, Any] = {}
    if material:
        mat = unreal.EditorAssetLibrary.load_asset(material)
        if mat is None:
            raise PackError(f"--material {material} not found.")
    else:
        mat_mod = load_material_module(Path(__file__).resolve().parent if "__file__" in globals() else pack)
        defaults = mat_mod.ensure_default_textures(unreal)
        master, rebuilt = mat_mod.build_master_material(unreal, defaults, force=rebuild_material)
        mask_textures = mat_mod.import_mask_textures(unreal, plan["masks"], plan["slug"])
        previous = _find_previous(unreal, plan["tag"], unreal.Landscape, "") if replace else None
        instance = mat_mod.landscape_instance(unreal, previous) or \
            mat_mod.ensure_biome_instance(unreal, master, plan["slug"])
        mat = instance
        report["material"] = {"master": master.get_path_name(), "rebuilt": rebuilt,
                              "compile_errors": list(mat_mod.LAST_COMPILE_ERRORS) if rebuilt else None,
                              "instance": instance.get_path_name(),
                              "masks": {k: v.get_path_name() for k, v in mask_textures.items()}}

    water_material = None
    if water and plan["water"]:
        old_water = _find_previous(unreal, plan["tag"], unreal.StaticMeshActor, "_Water")
        water_material = old_water.static_mesh_component.get_material(0) if old_water else None
        if not isinstance(water_material, unreal.MaterialInstanceConstant):
            water_material = _ensure_water_instance(unreal, plan)

    with unreal.ScopedEditorTransaction(f"Import AI Biome {plan['biome_name']}"):
        if replace:
            report["removed_previous"] = _remove_previous(unreal, plan["tag"], keep_lights=True)
        for other in clear_slugs or ():
            if other != plan["slug"]:
                _remove_previous(unreal, ACTOR_TAG_PREFIX + other, keep_lights=False)

        landscape = _create_landscape(unreal, plan, mat)
        actual = landscape.get_actor_location()
        actual_xyz = [actual.x, actual.y, actual.z]
        drift = max(abs(a - e) for a, e in zip(actual_xyz, spec["expected_actor_location_cm"]))
        report["landscape"] = {
            "label": spec["label"],
            "resolution": spec["resolution"],
            "actor_location_cm": [round(v, 3) for v in actual_xyz],
            "expected_actor_location_cm": [round(v, 3) for v in spec["expected_actor_location_cm"]],
            "location_ok": drift <= LOCATION_TOLERANCE_CM,
        }

        if instance is not None:
            projection = mat_mod.mask_projection_params(actual_xyz, spec["scale_cm"], spec["resolution"])
            updates = mat_mod.active_instance_updates(plan["biome_spec"], plan["layout_water"], projection,
                                                      {k: v.get_path_name() for k, v in mask_textures.items()})
            textures = {mat_mod.MASK_PARAMS[k]: v for k, v in mask_textures.items()}
            # Layer textures (BaseColor/Normal/ORM/Height) and <Layer>_HeightFromORM switches belong to the
            # user / ue5_catalog_wirer: a re-import writes only bounds, masks, tints and wetness.
            report["material"].update(mat_mod.apply_instance_updates(unreal, instance, updates, textures))
            for key in ("megascans_slots_preserved", "height_switches_preserved"):
                if report["material"].get(key) is False:
                    _log(f"WARNING: {key} is False: a layer slot on {instance.get_name()} changed during import.")
            report["material"]["origin_xy_cm"] = [round(v, 3) for v in projection["origin"]]
            report["material"]["extent_xy_cm"] = [round(v, 3) for v in projection["extent"]]
            report["material"]["shoreline_wetness"] = updates["scalars"]["ShorelineWetness"]

        if water and plan["water"]:
            _spawn_water(unreal, plan, water_material)
            report["water_z_cm"] = round(plan["water"]["location_cm"][2], 2)
        if camera and plan["camera"]:
            cam = _spawn_camera(unreal, plan)
            report["camera"] = plan["camera"]["label"]
            if pilot:
                try:
                    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
                    level_sub.set_level_viewport_camera_info(
                        cam.get_actor_location(), cam.get_actor_rotation(), level_sub.get_active_viewport_config_key())
                except Exception as exc:
                    _log(f"Could not point the viewport at the biome ({exc}).")
        if markers and plan["markers"]:
            report["markers"] = _spawn_markers(unreal, plan)
        if lighting:
            light_mod = load_lighting_module(Path(__file__).resolve().parent if "__file__" in globals() else pack)
            if light_mod is not None:
                l_plan = light_mod.lighting_plan(plan["biome_spec"], biome_name=plan["biome_name"])
                report["lighting"] = light_mod.apply_scene_lighting(
                    unreal, l_plan, tag=plan["tag"], folder=plan["folder"],
                    label_prefix=f"AI_Biome_{plan['slug']}",
                )

    status = "OK" if report["landscape"]["location_ok"] else "CHECK LOCATION"
    _log(f"{status}: imported '{plan['biome_name']}' {spec['resolution']}x{spec['resolution']} at "
         f"{report['landscape']['actor_location_cm']} (expected {report['landscape']['expected_actor_location_cm']})")
    _log("RESULT " + json.dumps(report))
    return report


def main(argv: list[str] | None = None) -> dict[str, Any] | None:
    opts = parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        return run(opts["pack"], material=opts["material"], replace=opts["replace"], water=opts["water"],
                   camera=opts["camera"], markers=opts["markers"], pilot=opts["pilot"],
                   lighting=opts["lighting"], rebuild_material=opts["rebuild_material"])
    except PackError as exc:
        _log(f"ERROR: {exc}")
        return None


if __name__ == "__main__":
    main()

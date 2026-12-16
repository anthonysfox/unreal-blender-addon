"""High-level scene assembly, preview rendering, and Vision Critique application for Blender 5.0."""

from __future__ import annotations

import json
import math
from pathlib import Path

import bpy

from ..core.asset_loader import DownloadedAssetBundle
from .atmosphere import (
    apply_scene_optimizations,
    build_cloud_gobo,
    build_fog_domain,
    build_key_sun_light,
    build_water_plane,
    setup_hero_camera,
    setup_world_sky,
)
from .materials import build_distant_horizon_material, build_terrain_material, update_moss_shade_direction
from .node_graph import (
    clear_collection_objects,
    get_or_create_collection,
    logger,
    set_modifier_input,
    sweep_orphaned_biome_datablocks,
)
from ..core.polyhaven_client import get_cache_root
from .props import attach_horizon_midring_scatter, attach_prop_layers
from ..core.schema import AtmosphereSpec, BiomeSpec, VisionCritiqueSpec
from ..core.spec_validator import compute_camera_relative_sun_azimuth
from .terrain import (
    bake_terrain_erosion,
    create_distant_horizon_object,
    create_layout_spline_objects,
    create_terrain_object,
)

BIOME_COLLECTION_NAME = "AI_Biome"
TERRAIN_OBJECT_NAME = "AI_Biome_Terrain"


def sync_camera_keepout(
    scene: bpy.types.Scene | None = None,
    camera_location: tuple[float, float, float] | None = None,
    keepout_radius: float | None = None,
) -> bool:
    """Update Camera Position (and optional keepout radius) on AI_Biome_Ecosystem via Blender 5.x-safe set_modifier_input."""
    terrain_obj = bpy.data.objects.get(TERRAIN_OBJECT_NAME)
    if terrain_obj is None:
        return False
    eco_mod = terrain_obj.modifiers.get("AI_Biome_Ecosystem")
    if eco_mod is None:
        return False

    loc = camera_location
    if loc is None:
        cam = bpy.data.objects.get("AI_Biome_Camera") or (getattr(scene, "camera", None) if scene else None)
        if cam is None:
            return False
        loc = (float(cam.location.x), float(cam.location.y), float(cam.location.z))
    else:
        loc = (float(loc[0]), float(loc[1]), float(loc[2]))

    ok = set_modifier_input(eco_mod, "Camera Position", loc)
    if keepout_radius is not None:
        set_modifier_input(eco_mod, "Camera Keepout Radius", float(keepout_radius))
    return ok


def _log_gn_modifier_warnings(collection: bpy.types.Collection) -> list[str]:
    """Inspect Blender 5.2+/5.3 node_warnings on generated Geometry Nodes modifiers for instant console diagnostics."""
    logged: list[str] = []
    target_names = {"AI_Terrain", "AI_Biome_Ecosystem", "AI_Tree_Skin", "AI_Distant_Horizon", "AI_Biome_Horizon_Props"}

    def _walk(col: bpy.types.Collection) -> None:
        for obj in getattr(col, "objects", ()):
            for mod in getattr(obj, "modifiers", ()):
                if mod.type != "NODES":
                    continue
                if mod.name not in target_names and not mod.name.startswith("AI_Scatter_"):
                    continue
                warnings = getattr(mod, "node_warnings", None) or ()
                for warn in warnings:
                    msg = getattr(warn, "message", str(warn))
                    wtype = getattr(warn, "type", "WARNING")
                    entry = f"[AI Biome Composer] GN {wtype} on {obj.name}.{mod.name}: {msg}"
                    logger.warning("GN %s on %s.%s: %s", wtype, obj.name, mod.name, msg)
                    logged.append(entry)
        for child in getattr(col, "children", ()):
            _walk(child)

    _walk(collection)
    return logged


def _cleanup_default_startup_objects(biome_col: bpy.types.Collection) -> None:
    """Remove/hide Blender's default startup Cube (8-vert cube at origin) and default Light outside AI_Biome."""
    biome_objs = set(biome_col.all_objects) if hasattr(biome_col, "all_objects") else set()
    cube = bpy.data.objects.get("Cube")
    if (
        cube is not None
        and cube not in biome_objs
        and cube.type == "MESH"
        and getattr(cube, "data", None) is not None
        and len(cube.data.vertices) == 8
        and (abs(cube.location.x) < 1e-4 and abs(cube.location.y) < 1e-4 and abs(cube.location.z) < 1e-4)
    ):
        try:
            bpy.data.objects.remove(cube, do_unlink=True)
        except Exception:
            cube.hide_viewport = True
            cube.hide_render = True

    default_light = bpy.data.objects.get("Light")
    if default_light is not None and default_light not in biome_objs and default_light.type == "LIGHT":
        default_light.hide_viewport = True
        default_light.hide_render = True


def build_biome_in_scene(
    scene: bpy.types.Scene,
    spec: BiomeSpec,
    style_mode: str | None = None,
    performance_tier: str = "BALANCED",
    optimize_render: bool = True,
    create_camera: bool = True,
    replace_existing: bool = True,
    asset_bundle: DownloadedAssetBundle | None = None,
    use_hdri: bool = True,
) -> bpy.types.Collection:
    """Build or rebuild the entire biome with real Poly Haven PBR maps, HDRIs, 3D scans, and botanical trees."""
    active_style = (style_mode or spec.style_mode or "PHOTOREAL").upper()
    spec.style_mode = active_style
    bundle = asset_bundle or DownloadedAssetBundle()

    col = get_or_create_collection(BIOME_COLLECTION_NAME)
    if replace_existing:
        clear_collection_objects(col)
        sweep_orphaned_biome_datablocks()
        _cleanup_default_startup_objects(col)

    # 0. Create live selectable spatial layout splines (PATH/RIVER) & HERO_CLEARING empty
    layout_info = create_layout_spline_objects(spec, col)

    # 0b. Camera-relative lighting alignment BEFORE any material is built, so directional shaded moss on terrain
    # and rock props is aimed at the final key sun (pure composition math; no scene state needed).
    if spec.composition and (spec.composition.lighting_relation or "FREE").strip().upper() != "FREE":
        rel_az = compute_camera_relative_sun_azimuth(
            focal_xy=spec.composition.focal_point_xy,
            approach_xy=spec.composition.camera_approach_xy,
            lighting_relation=spec.composition.lighting_relation,
            fallback_deg=spec.atmosphere.sun_rotation_deg,
        )
        spec.atmosphere.sun_rotation_deg = rel_az
        spec.assets.hdri_rotation_deg = rel_az
        if spec.composition.lighting_relation.strip().upper() == "GOLDEN_CROSS":
            spec.atmosphere.sun_elevation_deg = min(float(spec.atmosphere.sun_elevation_deg), 14.0)

    # 1. Terrain material (real triplanar Poly Haven PBR in Photoreal or painterly in Stylized) + LOD Terrain
    terrain_mat = build_terrain_material(
        spec.material,
        style_mode=active_style,
        atmosphere=spec.atmosphere,
        assets=spec.assets,
        downloaded_pbr=bundle.pbr,
        groundcover_style=spec.groundcover_style,
        landform_type=spec.terrain.landform_type,
        name="AI_Biome_Terrain_Mat",
        surface_story=spec.surface_story,
    )
    terrain_obj = create_terrain_object(
        spec=spec.terrain,
        material=terrain_mat,
        collection=col,
        atmosphere=spec.atmosphere,
        performance_tier=performance_tier,
        layout_info=layout_info,
        name=TERRAIN_OBJECT_NAME,
    )

    # 1b. Seamless Distant Horizon Vista Skirt (zero-gap stitched to hero perimeter, sharing real biome PBR maps!)
    horizon_mat = build_distant_horizon_material(
        spec.material,
        terrain_size=spec.terrain.size,
        atmosphere=spec.atmosphere,
        prop_layers=spec.props,
        style_mode=active_style,
        height_scale=spec.terrain.height_scale,
        landform_type=spec.terrain.landform_type,
        downloaded_pbr=bundle.pbr,
        assets=spec.assets,
        groundcover_style=spec.groundcover_style,
        name="AI_Biome_Distant_Horizon_Mat",
    )
    horizon_obj = create_distant_horizon_object(
        spec=spec.terrain,
        material=horizon_mat,
        collection=col,
        hero_terrain=terrain_obj,
        name="AI_Biome_Distant_Horizon",
    )

    # 2. Unified 4-tier cascading ecological Geometry Nodes ecosystem (Anchors -> Canopy -> Understory/Shore -> Groundcover)
    attach_prop_layers(
        terrain_obj=terrain_obj,
        layers=spec.props,
        parent_collection=col,
        terrain_spec=spec.terrain,
        terrain_mat_spec=spec.material,
        atmosphere=spec.atmosphere,
        groundcover_style=spec.groundcover_style,
        style_mode=active_style,
        performance_tier=performance_tier,
        downloaded_pbr=bundle.pbr,
        downloaded_models=bundle.models,
        groundcover_model_ids=spec.assets.groundcover_model_ids,
        base_seed=spec.terrain.seed,
        composition=spec.composition,
        hero_clearing_xy=layout_info["clearing_center_xy"] if layout_info.get("clearing_obj") is not None else None,
        path_half_width=(float(layout_info.get("path_width", 0.0)) * 0.5) if layout_info.get("path_obj") is not None else 0.0,
        prefix="AI_Biome",
        surface_story=spec.surface_story,
    )

    # 2b. Populate surrounding mid-ring (0.505..1.55 * Hero Size) on Distant Horizon with unrealized hero rocks/trees
    attach_horizon_midring_scatter(
        horizon_obj=horizon_obj,
        layers=spec.props,
        terrain_spec=spec.terrain,
        atmosphere=spec.atmosphere,
        performance_tier=performance_tier,
        prefix="AI_Biome",
    )

    # 3. Water / lava / ice surface plane
    build_water_plane(spec.terrain, spec.atmosphere, collection=col, style_mode=active_style)

    # 4. Real 360 HDRI (paired with warm raking key sun!) or Physical Sky (sun already camera-aligned in step 0b)
    using_hdri = use_hdri and active_style != "STYLIZED" and bundle.hdri_path is not None
    setup_world_sky(
        scene,
        spec.atmosphere,
        style_mode=active_style,
        hdri_path=bundle.hdri_path if using_hdri else None,
        assets=spec.assets,
        has_key_sun=using_hdri,
    )
    build_key_sun_light(spec.atmosphere, collection=col, enabled=using_hdri)
    update_moss_shade_direction(spec.atmosphere.sun_elevation_deg, spec.atmosphere.sun_rotation_deg)
    build_fog_domain(spec.terrain, spec.atmosphere, collection=col)
    build_cloud_gobo(spec.terrain, spec.atmosphere, collection=col)

    # 5. Scene render/viewport performance optimizations
    if optimize_render:
        apply_scene_optimizations(scene, performance_tier=performance_tier)

    # 6. Multi-candidate depsgraph camera scorer + Top-3 preset switcher + live Camera Keepout sync
    if create_camera:
        cam_obj = setup_hero_camera(
            scene,
            spec.terrain,
            spec.camera_focal_length,
            collection=col,
            atmosphere=spec.atmosphere,
            prop_layers=spec.props,
            composition=spec.composition,
        )
        sync_camera_keepout(scene, tuple(cam_obj.location))

    # Persist spec on scene
    props = getattr(scene, "ai_biome", None)
    if props is not None:
        props.last_biome_name = spec.biome_name
        props.last_mood_summary = spec.mood_summary
        props.last_spec_json = json.dumps(spec.to_dict(), indent=2)

    # Surface any Blender 5.2+/5.3 Geometry Nodes warnings on generated modifiers to the console
    try:
        bpy.context.view_layer.update()
        _log_gn_modifier_warnings(col)
    except Exception as exc:
        logger.debug("Skipping post-build GN warning scan: %s", exc)

    return col


def apply_atmosphere_only(
    scene: bpy.types.Scene,
    spec: BiomeSpec,
    atmo: AtmosphereSpec,
    style_mode: str | None = None,
    asset_bundle: DownloadedAssetBundle | None = None,
    use_hdri: bool = True,
) -> None:
    """Update only world sky/HDRI, volumetric fog, cloud gobos, terrain shoreline wetness, and surface plane."""
    active_style = (style_mode or spec.style_mode or "PHOTOREAL").upper()
    bundle = asset_bundle or DownloadedAssetBundle()
    spec.atmosphere = atmo
    spec.style_mode = active_style
    col = get_or_create_collection(BIOME_COLLECTION_NAME)

    using_hdri = use_hdri and active_style != "STYLIZED" and bundle.hdri_path is not None
    setup_world_sky(
        scene,
        atmo,
        style_mode=active_style,
        hdri_path=bundle.hdri_path if using_hdri else None,
        assets=spec.assets,
        has_key_sun=using_hdri,
    )
    build_key_sun_light(atmo, collection=col, enabled=using_hdri)
    build_fog_domain(spec.terrain, atmo, collection=col)
    build_cloud_gobo(spec.terrain, atmo, collection=col)
    build_water_plane(spec.terrain, atmo, collection=col, style_mode=active_style)
    build_terrain_material(
        spec.material,
        style_mode=active_style,
        atmosphere=atmo,
        assets=spec.assets,
        downloaded_pbr=bundle.pbr,
        groundcover_style=spec.groundcover_style,
        landform_type=spec.terrain.landform_type,
        name="AI_Biome_Terrain_Mat",
        surface_story=spec.surface_story,
    )
    # Re-aim directional shaded moss on rock/ruin props (and the rebuilt terrain) at the relit key sun
    update_moss_shade_direction(atmo.sun_elevation_deg, atmo.sun_rotation_deg)
    build_distant_horizon_material(
        spec.material,
        terrain_size=spec.terrain.size,
        atmosphere=atmo,
        prop_layers=spec.props,
        style_mode=active_style,
        height_scale=spec.terrain.height_scale,
        landform_type=spec.terrain.landform_type,
        downloaded_pbr=bundle.pbr,
        assets=spec.assets,
        groundcover_style=spec.groundcover_style,
        name="AI_Biome_Distant_Horizon_Mat",
    )

    # Sync water level & shoreline gating live on AI_Terrain Geometry Nodes modifier
    terrain_obj = bpy.data.objects.get(TERRAIN_OBJECT_NAME)
    if terrain_obj is not None:
        t_mod = terrain_obj.modifiers.get("AI_Terrain")
        if t_mod is not None:
            has_surface = atmo.water_type != "NONE"
            has_liquid_water = atmo.water_type == "WATER"
            water_z = spec.terrain.height_scale * atmo.water_level_ratio if has_surface else -100.0
            set_modifier_input(t_mod, "Water Level Z", water_z)
            set_modifier_input(t_mod, "Has Surface Plane", has_surface)
            set_modifier_input(t_mod, "Has Liquid Water", has_liquid_water)
            terrain_obj.update_tag()

    props = getattr(scene, "ai_biome", None)
    if props is not None:
        props.last_spec_json = json.dumps(spec.to_dict(), indent=2)


def render_preview_for_critique(scene: bpy.types.Scene) -> Path:
    """Render a fast 640x360 PNG preview from the active camera while preserving all user render settings."""
    out_path = get_cache_root() / "vision_preview.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    render = scene.render
    img_settings = render.image_settings
    cycles = getattr(scene, "cycles", None)
    eevee = getattr(scene, "eevee", None)

    saved = {
        "res_x": render.resolution_x,
        "res_y": render.resolution_y,
        "res_pct": render.resolution_percentage,
        "filepath": render.filepath,
        "file_format": img_settings.file_format,
        "cycles_samples": getattr(cycles, "samples", None) if cycles else None,
        "eevee_samples": getattr(eevee, "taa_render_samples", None) if eevee else None,
    }

    cam = bpy.data.objects.get("AI_Biome_Camera") or scene.camera
    if cam is not None:
        scene.camera = cam

    try:
        render.resolution_x = 640
        render.resolution_y = 360
        render.resolution_percentage = 100
        render.filepath = str(out_path)
        img_settings.file_format = "PNG"
        if cycles is not None and hasattr(cycles, "samples"):
            cycles.samples = min(24, int(saved["cycles_samples"] or 24))
        if eevee is not None and hasattr(eevee, "taa_render_samples"):
            eevee.taa_render_samples = min(24, int(saved["eevee_samples"] or 24))

        bpy.ops.render.render(write_still=True)
    finally:
        render.resolution_x = saved["res_x"]
        render.resolution_y = saved["res_y"]
        render.resolution_percentage = saved["res_pct"]
        render.filepath = saved["filepath"]
        img_settings.file_format = saved["file_format"]
        if cycles is not None and saved["cycles_samples"] is not None:
            cycles.samples = saved["cycles_samples"]
        if eevee is not None and saved["eevee_samples"] is not None:
            eevee.taa_render_samples = saved["eevee_samples"]

    return out_path


def apply_vision_critique(
    scene: bpy.types.Scene,
    spec: BiomeSpec,
    critique: VisionCritiqueSpec,
    asset_bundle: DownloadedAssetBundle | None = None,
    use_hdri: bool = True,
) -> None:
    """Apply structured AI visual critique adjustments directly to the active biome."""
    # 1. Texture scale refinement
    if abs(critique.texture_scale_multiplier - 1.0) > 0.02:
        spec.assets.ground_tile_meters = max(1.5, min(40.0, spec.assets.ground_tile_meters * critique.texture_scale_multiplier))
        spec.assets.cliff_tile_meters = max(2.0, min(60.0, spec.assets.cliff_tile_meters * critique.texture_scale_multiplier))

    # 2. Lighting / HDRI / fog / water refinements
    if critique.hdri_rotation_deg is not None:
        spec.assets.hdri_rotation_deg = critique.hdri_rotation_deg
    if critique.hdri_strength is not None:
        spec.assets.hdri_strength = critique.hdri_strength
    if critique.sun_elevation_deg is not None:
        spec.atmosphere.sun_elevation_deg = critique.sun_elevation_deg
    if critique.sun_rotation_deg is not None:
        spec.atmosphere.sun_rotation_deg = critique.sun_rotation_deg
    if critique.exposure is not None:
        spec.atmosphere.exposure = critique.exposure
    if critique.fog_density is not None:
        spec.atmosphere.fog_density = critique.fog_density
    if critique.water_level_ratio is not None and spec.atmosphere.water_type != "NONE":
        spec.atmosphere.water_level_ratio = critique.water_level_ratio

    apply_atmosphere_only(
        scene,
        spec,
        spec.atmosphere,
        style_mode=spec.style_mode,
        asset_bundle=asset_bundle,
        use_hdri=use_hdri,
    )

    # 3. Live prop density & scale adjustments on AI_Biome_Ecosystem (and legacy scatter modifiers if present)
    terrain_obj = bpy.data.objects.get(TERRAIN_OBJECT_NAME)
    if terrain_obj is not None and (
        abs(critique.prop_density_multiplier - 1.0) > 0.02 or abs(critique.prop_scale_multiplier - 1.0) > 0.02
    ):
        eco_mod = terrain_obj.modifiers.get("AI_Biome_Ecosystem")
        if eco_mod is not None:
            set_modifier_input(eco_mod, "Density Multiplier", critique.prop_density_multiplier)
            set_modifier_input(eco_mod, "Scale Multiplier", critique.prop_scale_multiplier)
        for layer in spec.props:
            layer.density = max(0.002, min(0.25, layer.density * critique.prop_density_multiplier))
            layer.min_scale = max(0.15, min(8.0, layer.min_scale * critique.prop_scale_multiplier))
            layer.max_scale = max(layer.min_scale, min(12.0, layer.max_scale * critique.prop_scale_multiplier))
            mod = terrain_obj.modifiers.get(f"AI_Scatter_{layer.name}")
            if mod is not None:
                set_modifier_input(mod, "Density", layer.density)
                set_modifier_input(mod, "Min Scale", layer.min_scale)
                set_modifier_input(mod, "Max Scale", layer.max_scale)
        terrain_obj.update_tag()

    # 4. Camera framing adjustments + sync Camera Keepout Bubble
    cam = bpy.data.objects.get("AI_Biome_Camera") or scene.camera
    if cam is not None and cam.type == "CAMERA":
        if abs(critique.camera_height_delta) > 0.05:
            cam.location.z += critique.camera_height_delta
        if abs(critique.camera_pitch_delta_deg) > 0.2:
            cam.rotation_euler.x += math.radians(critique.camera_pitch_delta_deg)
        sync_camera_keepout(scene, tuple(cam.location))

    props = getattr(scene, "ai_biome", None)
    if props is not None:
        props.last_critique_notes = critique.critique_summary
        props.last_spec_json = json.dumps(spec.to_dict(), indent=2)


def randomize_active_biome_seeds(scene: bpy.types.Scene, new_seed: int) -> bool:
    """Live-update terrain and scatter Geometry Nodes seeds instantaneously."""
    terrain_obj = bpy.data.objects.get(TERRAIN_OBJECT_NAME)
    if terrain_obj is None:
        return False

    updated = False
    for idx, mod in enumerate(terrain_obj.modifiers):
        if mod.type != "NODES" or mod.node_group is None:
            continue
        if mod.name == "AI_Terrain":
            if set_modifier_input(mod, "Seed", float(new_seed)):
                updated = True
        elif mod.name == "AI_Biome_Ecosystem" or mod.name.startswith("AI_Scatter_"):
            if set_modifier_input(mod, "Seed", int(new_seed + idx * 53)):
                updated = True

    horizon_obj = bpy.data.objects.get("AI_Biome_Distant_Horizon")
    if horizon_obj is not None:
        h_mod = horizon_obj.modifiers.get("AI_Distant_Horizon")
        if h_mod is not None:
            set_modifier_input(h_mod, "Seed", float(new_seed))

    props = getattr(scene, "ai_biome", None)
    if props is not None and props.last_spec_json:
        try:
            data = json.loads(props.last_spec_json)
            spec = BiomeSpec.from_dict(data)
            spec.terrain.seed = new_seed
            for idx, layer in enumerate(spec.props):
                layer.seed = new_seed + (idx + 1) * 53
            props.last_spec_json = json.dumps(spec.to_dict(), indent=2)
            tier = str(getattr(props, "performance_tier", "BALANCED") or "BALANCED")
            bake_terrain_erosion(terrain_obj, spec.terrain, performance_tier=tier)
        except Exception as exc:
            logger.debug("Could not update seed in last_spec_json: %s", exc)

    if updated:
        terrain_obj.update_tag()
        bpy.context.view_layer.update()

    return updated


def clear_active_biome(scene: bpy.types.Scene) -> bool:
    """Delete all generated biome objects from the AI_Biome collection and sweep orphaned datablocks."""
    col = bpy.data.collections.get(BIOME_COLLECTION_NAME)
    if col is None:
        return False
    clear_collection_objects(col)
    sweep_orphaned_biome_datablocks()
    props = getattr(scene, "ai_biome", None)
    if props is not None:
        props.last_biome_name = ""
        props.last_mood_summary = ""
        props.last_critique_notes = ""
        props.last_spec_json = ""
        if hasattr(props, "camera_presets_json"):
            props.camera_presets_json = ""
        if hasattr(props, "active_camera_index"):
            props.active_camera_index = 0
    return True

"""Blender 5.0 physical sky, height-gradient volumetric fog, cloud gobos, water plane, and camera setup."""

from __future__ import annotations

import math
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector

from .material_builder import build_surface_plane_material
from .node_utils import (
    ensure_node_tree,
    get_socket,
    link_object_exclusively,
    rgba,
    set_enum_safe,
)
from .schema import AtmosphereSpec, PolyHavenAssetsSpec, TerrainSpec, get_performance_budget


def setup_world_sky(
    scene: bpy.types.Scene,
    atmo: AtmosphereSpec,
    style_mode: str = "PHOTOREAL",
    hdri_path: Path | None = None,
    assets: PolyHavenAssetsSpec | None = None,
    world_name: str = "AI_Biome_World",
) -> bpy.types.World:
    """Configure a real 360-degree Poly Haven HDRI (in Photoreal when downloaded) or Blender 5.0 Physical Sky."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    asset_cfg = assets or PolyHavenAssetsSpec()
    world = bpy.data.worlds.get(world_name) or bpy.data.worlds.new(name=world_name)
    scene.world = world

    tree = ensure_node_tree(world)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputWorld")
    out.location = (620, 0)

    bg = nodes.new("ShaderNodeBackground")
    bg.location = (360, 0)
    links.new(bg.outputs["Background"], out.inputs["Surface"])

    use_real_hdri = (not is_stylized) and hdri_path is not None and Path(hdri_path).is_file()
    hdri_img = None
    if use_real_hdri:
        try:
            hdri_img = bpy.data.images.load(str(hdri_path), check_existing=True)
        except Exception:
            hdri_img = None

    if hdri_img is not None:
        tex_coord = nodes.new("ShaderNodeTexCoord")
        tex_coord.location = (-680, 0)

        mapping = nodes.new("ShaderNodeMapping")
        mapping.location = (-440, 0)
        mapping.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(asset_cfg.hdri_rotation_deg))
        links.new(tex_coord.outputs["Generated"], mapping.inputs["Vector"])

        env_tex = nodes.new("ShaderNodeTexEnvironment")
        env_tex.image = hdri_img
        env_tex.location = (-180, 0)
        links.new(mapping.outputs["Vector"], env_tex.inputs["Vector"])

        tint = nodes.new("ShaderNodeMix")
        tint.data_type = "RGBA"
        tint.blend_type = "MULTIPLY"
        tint.location = (120, 0)
        get_socket(tint.inputs, "Factor", socket_type="VALUE").default_value = 0.22
        links.new(env_tex.outputs["Color"], get_socket(tint.inputs, "A", socket_type="RGBA"))
        get_socket(tint.inputs, "B", socket_type="RGBA").default_value = rgba(atmo.sky_tint)

        links.new(get_socket(tint.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])
        bg.inputs["Strength"].default_value = max(0.25, asset_cfg.hdri_strength)
    else:
        elev_t = max(0.0, min(1.0, (atmo.sun_elevation_deg - 4.0) / 36.0))
        base_sky_scale = 0.28 * (1.0 - elev_t) + 0.14 * elev_t
        if is_stylized:
            base_sky_scale *= 1.18
        bg.inputs["Strength"].default_value = max(0.06, atmo.world_strength * base_sky_scale)

        sky = nodes.new("ShaderNodeTexSky")
        sky.location = (-280, 0)
        set_enum_safe(sky, "sky_type", ("MULTIPLE_SCATTERING", "NISHITA", "HOSEK_WILKIE"))

        if hasattr(sky, "sun_disc"):
            sky.sun_disc = True
        if hasattr(sky, "sun_size"):
            sky.sun_size = math.radians(1.2 if is_stylized else 0.65)
        if hasattr(sky, "sun_intensity"):
            sky.sun_intensity = min(2.0, atmo.sun_intensity * 0.85)
        if hasattr(sky, "sun_elevation"):
            sky.sun_elevation = math.radians(atmo.sun_elevation_deg)
        if hasattr(sky, "sun_rotation"):
            sky.sun_rotation = math.radians(atmo.sun_rotation_deg)
        if hasattr(sky, "altitude"):
            sky.altitude = atmo.altitude_m
        if hasattr(sky, "air_density"):
            sky.air_density = atmo.air_density
        if hasattr(sky, "dust_density"):
            sky.dust_density = min(4.5, atmo.dust_density)
        if hasattr(sky, "ozone_density"):
            sky.ozone_density = atmo.ozone_density * (1.35 if is_stylized else 1.0)

        tint = nodes.new("ShaderNodeMix")
        tint.data_type = "RGBA"
        tint.blend_type = "MULTIPLY"
        tint.location = (20, 0)
        get_socket(tint.inputs, "Factor", socket_type="VALUE").default_value = 0.85 if is_stylized else 0.72
        links.new(sky.outputs["Color"], get_socket(tint.inputs, "A", socket_type="RGBA"))
        get_socket(tint.inputs, "B", socket_type="RGBA").default_value = rgba(atmo.sky_tint)
        links.new(get_socket(tint.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])

    # Exposure & AgX view transform + look contrast
    try:
        scene.view_settings.exposure = max(-2.0, min(1.8, atmo.exposure * 0.55 + (0.25 if is_stylized else 0.05)))
        set_enum_safe(scene.view_settings, "view_transform", ("AgX", "Filmic", "Standard"))
        if is_stylized:
            set_enum_safe(scene.view_settings, "look", ("AgX - Punchy", "AgX - High Contrast", "None"))
        else:
            set_enum_safe(scene.view_settings, "look", ("AgX - Medium High Contrast", "AgX - Medium Contrast", "None"))
    except Exception:
        pass

    return world


def build_fog_domain(
    terrain_spec: TerrainSpec,
    atmo: AtmosphereSpec,
    collection: bpy.types.Collection,
    name: str = "AI_Biome_Fog_Domain",
) -> bpy.types.Object | None:
    """Create a wireframe volumetric fog domain with valley-hugging height falloff."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    if not atmo.fog_enabled or atmo.fog_density <= 0.0001:
        return None

    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)

    fog_h = max(12.0, terrain_spec.height_scale * 1.45)
    obj.scale = (terrain_spec.size * 1.08, terrain_spec.size * 1.08, fog_h)
    obj.location = (0.0, 0.0, fog_h * 0.5 - 2.0)
    obj.display_type = "BOUNDS"
    obj.hide_select = True

    mat = bpy.data.materials.get(f"{name}_Mat") or bpy.data.materials.new(name=f"{name}_Mat")
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (680, 0)

    vol = nodes.new("ShaderNodeVolumePrincipled")
    vol.location = (360, 0)
    vol.inputs["Color"].default_value = rgba(atmo.fog_color)
    # Forward-scattering anisotropy (0.65-0.75) for natural volumetric sun shafts!
    vol.inputs["Anisotropy"].default_value = max(0.65, min(0.78, atmo.fog_anisotropy))
    links.new(vol.outputs["Volume"], out.inputs["Volume"])

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-620, 0)

    sep = nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-400, 120)
    links.new(tex_coord.outputs["Generated"], sep.inputs["Vector"])

    # Height falloff: subtle valley-hugging atmospheric depth (avoid whiteout across 120m+ distances!)
    effective_fog = min(0.0055, max(0.0005, atmo.fog_density * 0.28))
    height_falloff = nodes.new("ShaderNodeMapRange")
    height_falloff.location = (-160, 140)
    height_falloff.clamp = True
    height_falloff.interpolation_type = "SMOOTHSTEP"
    height_falloff.inputs["From Min"].default_value = 0.0
    height_falloff.inputs["From Max"].default_value = max(0.15, min(0.55, atmo.fog_height_falloff * 0.65))
    height_falloff.inputs["To Min"].default_value = effective_fog
    height_falloff.inputs["To Max"].default_value = 0.0
    links.new(sep.outputs["Z"], height_falloff.inputs["Value"])

    # Subtle wispy cloudiness in the mist
    mist_noise = nodes.new("ShaderNodeTexNoise")
    mist_noise.location = (-400, -140)
    mist_noise.inputs["Scale"].default_value = 3.2
    mist_noise.inputs["Detail"].default_value = 4.0
    mist_noise.inputs["Roughness"].default_value = 0.55
    links.new(tex_coord.outputs["Generated"], mist_noise.inputs["Vector"])

    mist_mod = nodes.new("ShaderNodeMapRange")
    mist_mod.location = (-160, -140)
    mist_mod.clamp = True
    mist_mod.inputs["To Min"].default_value = 0.55
    mist_mod.inputs["To Max"].default_value = 1.35
    links.new(mist_noise.outputs["Fac"], mist_mod.inputs["Value"])

    final_density = nodes.new("ShaderNodeMath")
    final_density.operation = "MULTIPLY"
    final_density.location = (100, 20)
    links.new(height_falloff.outputs["Result"], final_density.inputs[0])
    links.new(mist_mod.outputs["Result"], final_density.inputs[1])
    links.new(final_density.outputs["Value"], vol.inputs["Density"])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return obj


def build_cloud_gobo(
    terrain_spec: TerrainSpec,
    atmo: AtmosphereSpec,
    collection: bpy.types.Collection,
    name: str = "AI_Biome_Cloud_Gobo",
) -> bpy.types.Object | None:
    """Create an overhead shadow-only cloud gobo plane for dappled environmental sunlight."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    if not atmo.cloud_gobo_enabled:
        return None

    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=terrain_spec.size * 1.6)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)
    obj.location = (0.0, 0.0, max(45.0, terrain_spec.height_scale * 2.8))
    obj.display_type = "BOUNDS"
    obj.hide_select = True

    # Shadow-only ray visibility so it never obscures the sky or camera
    for attr, val in (
        ("visible_camera", False),
        ("visible_diffuse", False),
        ("visible_glossy", False),
        ("visible_transmission", False),
        ("visible_volume_scatter", False),
        ("visible_shadow", True),
    ):
        if hasattr(obj, attr):
            setattr(obj, attr, val)

    mat = bpy.data.materials.get(f"{name}_Mat") or bpy.data.materials.new(name=f"{name}_Mat")
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (640, 0)

    mix_sh = nodes.new("ShaderNodeMixShader")
    mix_sh.location = (380, 0)
    links.new(mix_sh.outputs["Shader"], out.inputs["Surface"])

    transp = nodes.new("ShaderNodeBsdfTransparent")
    transp.location = (120, 120)

    opaque = nodes.new("ShaderNodeBsdfDiffuse")
    opaque.location = (120, -120)
    opaque.inputs["Color"].default_value = (0.02, 0.02, 0.02, 1.0)

    links.new(transp.outputs["BSDF"], mix_sh.inputs[1])
    links.new(opaque.outputs["BSDF"], mix_sh.inputs[2])

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-560, 0)

    cloud_noise = nodes.new("ShaderNodeTexNoise")
    cloud_noise.location = (-320, 0)
    cloud_noise.inputs["Scale"].default_value = 3.8
    cloud_noise.inputs["Detail"].default_value = 5.0
    cloud_noise.inputs["Roughness"].default_value = 0.55
    links.new(tex_coord.outputs["Generated"], cloud_noise.inputs["Vector"])

    # Coverage maps noise into soft cloud shadow density (never 100% pitch black)
    threshold = max(0.12, min(0.85, 1.0 - atmo.cloud_gobo_coverage))
    cloud_mask = nodes.new("ShaderNodeMapRange")
    cloud_mask.location = (-60, 0)
    cloud_mask.clamp = True
    cloud_mask.interpolation_type = "SMOOTHSTEP"
    cloud_mask.inputs["From Min"].default_value = max(0.05, threshold - 0.14)
    cloud_mask.inputs["From Max"].default_value = min(0.95, threshold + 0.14)
    cloud_mask.inputs["To Min"].default_value = 0.0
    cloud_mask.inputs["To Max"].default_value = 0.72
    links.new(cloud_noise.outputs["Fac"], cloud_mask.inputs["Value"])
    links.new(cloud_mask.outputs["Result"], mix_sh.inputs["Fac"])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return obj


def build_water_plane(
    terrain_spec: TerrainSpec,
    atmo: AtmosphereSpec,
    collection: bpy.types.Collection,
    style_mode: str = "PHOTOREAL",
    name: str = "AI_Biome_Surface_Plane",
) -> bpy.types.Object | None:
    """Create an optional water, lava, or ice plane at the biome's water_level_ratio."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    if atmo.water_type == "NONE":
        return None

    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=4, y_segments=4, size=terrain_spec.size * 0.495)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)
    obj.location = (0.0, 0.0, terrain_spec.height_scale * atmo.water_level_ratio)

    mat = build_surface_plane_material(atmo, style_mode=style_mode, name=f"{name}_Mat")
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return obj


def build_key_sun_light(
    atmo: AtmosphereSpec,
    collection: bpy.types.Collection,
    enabled: bool = True,
    name: str = "AI_Biome_Key_Sun",
) -> bpy.types.Object | None:
    """Add a warm low raking key SUN lamp cross/backlit relative to the valley camera for translucent foliage & god-rays."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    if not enabled or atmo.sun_elevation_deg <= 0.5:
        return None

    light_data = bpy.data.lights.new(name=f"{name}_Data", type="SUN")
    # Clamp raking golden-hour/morning key sun nicely into cinematic 14..26 deg unless explicitly high noon
    raking_elev = max(12.0, min(26.0, atmo.sun_elevation_deg)) if atmo.sun_elevation_deg < 32.0 else atmo.sun_elevation_deg
    elev_t = max(0.0, min(1.0, (raking_elev - 10.0) / 30.0))
    light_data.color = (
        1.0,
        0.78 + 0.18 * elev_t,
        0.52 + 0.42 * elev_t,
    )
    light_data.energy = max(1.6, min(4.8, atmo.sun_intensity * 3.0))
    light_data.angle = math.radians(1.8)

    # Prefer cross/backlit azimuth (120..150 deg relative to +Y camera) if AI gives flat front-lighting
    rot_deg = atmo.sun_rotation_deg % 360.0
    if rot_deg < 35.0 or rot_deg > 325.0:
        rot_deg = 135.0

    obj = bpy.data.objects.new(name, light_data)
    link_object_exclusively(obj, collection)
    obj.location = (0.0, 0.0, 40.0)
    tilt_from_zenith = math.radians(max(5.0, 90.0 - raking_elev))
    obj.rotation_euler = (tilt_from_zenith, 0.0, math.radians(rot_deg))
    return obj


def apply_scene_optimizations(scene: bpy.types.Scene, performance_tier: str = "BALANCED") -> None:
    """Optimize Cycles & EEVEE settings so environments look great while staying fast."""
    budget = get_performance_budget(performance_tier)

    # Cycles optimizations (adaptive sampling, denoising, 32 transparent bounces for lush cutout foliage!)
    cycles = getattr(scene, "cycles", None)
    if cycles is not None:
        for attr, val in (
            ("use_adaptive_sampling", True),
            ("adaptive_threshold", float(budget["adaptive_threshold"])),
            ("samples", int(budget["cycles_samples"])),
            ("use_preview_adaptive_sampling", True),
            ("preview_adaptive_threshold", 0.08),
            ("preview_samples", 32),
            ("use_denoising", True),
            ("use_preview_denoising", True),
            ("max_bounces", int(budget["max_bounces"])),
            ("diffuse_bounces", int(budget["diffuse_bounces"])),
            ("glossy_bounces", int(budget["glossy_bounces"])),
            ("transmission_bounces", 8),
            ("volume_bounces", int(budget["volume_bounces"])),
            ("transparent_max_bounces", 32),
            ("sample_clamp_indirect", 10.0),
            ("volume_step_rate", float(budget["volume_step_rate"])),
            ("volume_preview_step_rate", float(budget["volume_preview_step_rate"])),
            ("volume_max_steps", 128),
        ):
            if hasattr(cycles, attr):
                try:
                    setattr(cycles, attr, val)
                except Exception:
                    pass

    # EEVEE optimizations (Blender 5.0 EEVEE Next safe attribute checks)
    eevee = getattr(scene, "eevee", None)
    if eevee is not None:
        if hasattr(eevee, "volumetric_tile_size"):
            tile = "8" if performance_tier == "FAST" else ("4" if performance_tier == "BALANCED" else "2")
            set_enum_safe(eevee, "volumetric_tile_size", (tile, "4", "8"))
        for attr, val in (
            ("volumetric_samples", 48 if performance_tier == "FAST" else (64 if performance_tier == "BALANCED" else 96)),
            ("use_volumetric_shadows", performance_tier != "FAST"),
            ("taa_render_samples", 32 if performance_tier == "FAST" else (64 if performance_tier == "BALANCED" else 96)),
            ("taa_samples", 16),
        ):
            if hasattr(eevee, attr):
                try:
                    setattr(eevee, attr, val)
                except Exception:
                    pass


def setup_hero_camera(
    scene: bpy.types.Scene,
    terrain_spec: TerrainSpec,
    focal_length: float,
    collection: bpy.types.Collection,
    atmosphere: AtmosphereSpec | None = None,
    name: str = "AI_Biome_Camera",
) -> bpy.types.Object:
    """Place an eye-level cinematic 35-45mm camera with subtle DoF looking down the cleared view corridor."""
    cam_obj = bpy.data.objects.get(name)
    if cam_obj is None or cam_obj.type != "CAMERA":
        cam_data = bpy.data.cameras.new(name=f"{name}_Data")
        cam_obj = bpy.data.objects.new(name, cam_data)
    link_object_exclusively(cam_obj, collection)

    # Cinematic 35-45mm focal length range
    cinematic_lens = max(35.0, min(45.0, float(focal_length or 38.0)))
    cam_obj.data.lens = cinematic_lens
    cam_obj.data.clip_start = 0.2
    cam_obj.data.clip_end = max(1000.0, terrain_spec.size * 12.0)

    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()

    # Position on the scenic valley bank looking right down the cleared biome_view_corridor
    cam_y = -terrain_spec.size * 0.34
    valley_x = math.sin(cam_y * 0.032 + float(terrain_spec.seed)) * (terrain_spec.size * 0.14)
    cam_x = valley_x + terrain_spec.size * 0.035
    ground_z = terrain_spec.height_scale * 0.24

    hit, hit_loc, _, _, _, _ = scene.ray_cast(
        depsgraph,
        Vector((cam_x, cam_y, terrain_spec.height_scale * 3.0 + 50.0)),
        Vector((0.0, 0.0, -1.0)),
    )
    if hit:
        ground_z = hit_loc.z

    # Keep camera at human eye-level (ground_z + 2.2m) and safely above any water surface (+ 1.8m)
    min_surface_z = 0.0
    if atmosphere is not None and atmosphere.water_type != "NONE":
        min_surface_z = terrain_spec.height_scale * atmosphere.water_level_ratio + 1.8

    cam_z = max(ground_z + 2.2, min_surface_z)
    cam_pos = Vector((cam_x, cam_y, cam_z))
    target_y = terrain_spec.size * 0.18
    target_x = math.sin(target_y * 0.032 + float(terrain_spec.seed)) * (terrain_spec.size * 0.11)
    target_z = max(cam_z + 0.6, terrain_spec.height_scale * 0.30)
    target = Vector((target_x, target_y, target_z))

    cam_obj.location = cam_pos
    direction = target - cam_pos
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

    # Subtle Depth of Field focused on the midground landscape (~35-55m)
    if hasattr(cam_obj.data, "dof"):
        cam_obj.data.dof.use_dof = True
        cam_obj.data.dof.focus_distance = max(18.0, min(65.0, direction.length * 0.55))
        cam_obj.data.dof.aperture_fstop = 5.6

    scene.camera = cam_obj
    return cam_obj

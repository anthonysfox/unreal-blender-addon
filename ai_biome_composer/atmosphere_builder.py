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
    has_key_sun: bool = False,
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
            loaded = bpy.data.images.load(str(hdri_path), check_existing=True)
            # Guard against broken/0-pixel HDRI downloads falling back to flat grey!
            img_size = getattr(loaded, "size", (0, 0))
            if loaded is not None and img_size[0] > 0 and img_size[1] > 0:
                hdri_img = loaded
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
        get_socket(tint.inputs, "Factor", socket_type="VALUE").default_value = 0.14
        links.new(env_tex.outputs["Color"], get_socket(tint.inputs, "A", socket_type="RGBA"))
        get_socket(tint.inputs, "B", socket_type="RGBA").default_value = rgba(atmo.sky_tint)

        links.new(get_socket(tint.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])
        bg.inputs["Strength"].default_value = max(0.85, asset_cfg.hdri_strength)
        print(f"[AI Biome Composer] World sky: HDRI ({asset_cfg.hdri_id or Path(hdri_path).name})")
    else:
        elev_t = max(0.0, min(1.0, (atmo.sun_elevation_deg - 4.0) / 40.0))
        base_sky_scale = 0.52 * (1.0 - elev_t) + 0.28 * elev_t
        if is_stylized:
            base_sky_scale *= 1.15
        bg.inputs["Strength"].default_value = max(0.32, atmo.world_strength * base_sky_scale)

        sky = nodes.new("ShaderNodeTexSky")
        sky.location = (-560, 120)
        set_enum_safe(sky, "sky_type", ("NISHITA", "MULTIPLE_SCATTERING", "HOSEK_WILKIE"))

        # Blender 5.3 EEVEE & Cycles both evaluate Sky.sun_disc for real lighting; disable sun_disc if a separate Key Sun is active!
        if hasattr(sky, "sun_disc"):
            sky.sun_disc = not has_key_sun
        if hasattr(sky, "sun_size"):
            sky.sun_size = math.radians(1.2 if is_stylized else 0.70)
        if hasattr(sky, "sun_intensity"):
            sky.sun_intensity = min(2.5, max(0.55, atmo.sun_intensity))
        if hasattr(sky, "sun_elevation"):
            sky.sun_elevation = math.radians(atmo.sun_elevation_deg)
        if hasattr(sky, "sun_rotation"):
            sky.sun_rotation = math.radians(atmo.sun_rotation_deg)
        if hasattr(sky, "altitude"):
            sky.altitude = atmo.altitude_m
        if hasattr(sky, "air_density"):
            sky.air_density = min(1.8, max(0.6, atmo.air_density))
        # Cap aerosol/dust density <= 1.15 so eye-level horizon stays vivid blue/warm instead of flat grey haze!
        capped_dust = min(1.15, max(0.30, atmo.dust_density * 0.65))
        if hasattr(sky, "dust_density"):
            sky.dust_density = capped_dust
        if hasattr(sky, "aerosol_density"):
            sky.aerosol_density = capped_dust
        if hasattr(sky, "ozone_density"):
            sky.ozone_density = max(1.4, atmo.ozone_density) * (1.35 if is_stylized else 1.20)

        tint = nodes.new("ShaderNodeMix")
        tint.data_type = "RGBA"
        tint.blend_type = "MULTIPLY"
        tint.location = (-260, 120)
        get_socket(tint.inputs, "Factor", socket_type="VALUE").default_value = 0.55 if is_stylized else 0.32
        links.new(sky.outputs["Color"], get_socket(tint.inputs, "A", socket_type="RGBA"))
        get_socket(tint.inputs, "B", socket_type="RGBA").default_value = rgba(atmo.sky_tint)

        # Layer subtle sunlit sky-dome clouds above the horizon so Physical Sky & water reflections always have real sky texture!
        sky_coord = nodes.new("ShaderNodeTexCoord")
        sky_coord.location = (-960, -240)
        sep_sky = nodes.new("ShaderNodeSeparateXYZ")
        sep_sky.location = (-780, -240)
        links.new(sky_coord.outputs["Generated"], sep_sky.inputs["Vector"])

        z_safe = nodes.new("ShaderNodeMath")
        z_safe.operation = "MAXIMUM"
        z_safe.location = (-600, -340)
        z_safe.inputs[1].default_value = 0.08
        links.new(sep_sky.outputs["Z"], z_safe.inputs[0])

        cloud_u = nodes.new("ShaderNodeMath")
        cloud_u.operation = "DIVIDE"
        cloud_u.location = (-440, -180)
        links.new(sep_sky.outputs["X"], cloud_u.inputs[0])
        links.new(z_safe.outputs["Value"], cloud_u.inputs[1])

        cloud_v = nodes.new("ShaderNodeMath")
        cloud_v.operation = "DIVIDE"
        cloud_v.location = (-440, -340)
        links.new(sep_sky.outputs["Y"], cloud_v.inputs[0])
        links.new(z_safe.outputs["Value"], cloud_v.inputs[1])

        cloud_vec = nodes.new("ShaderNodeCombineXYZ")
        cloud_vec.location = (-280, -260)
        links.new(cloud_u.outputs["Value"], cloud_vec.inputs["X"])
        links.new(cloud_v.outputs["Value"], cloud_vec.inputs["Y"])

        sky_clouds = nodes.new("ShaderNodeTexNoise")
        sky_clouds.location = (-120, -260)
        sky_clouds.inputs["Scale"].default_value = 0.55
        sky_clouds.inputs["Detail"].default_value = 6.0
        sky_clouds.inputs["Roughness"].default_value = 0.58
        sky_clouds.inputs["Distortion"].default_value = 0.35
        links.new(cloud_vec.outputs["Vector"], sky_clouds.inputs["Vector"])

        cloud_shape = nodes.new("ShaderNodeMapRange")
        cloud_shape.location = (60, -200)
        cloud_shape.clamp = True
        cloud_shape.interpolation_type = "SMOOTHSTEP"
        cloud_shape.inputs["From Min"].default_value = 0.48
        cloud_shape.inputs["From Max"].default_value = 0.74
        cloud_shape.inputs["To Min"].default_value = 0.0
        cloud_shape.inputs["To Max"].default_value = 0.65 if atmo.cloud_gobo_enabled else 0.25
        links.new(sky_clouds.outputs["Fac"], cloud_shape.inputs["Value"])

        horizon_fade = nodes.new("ShaderNodeMapRange")
        horizon_fade.location = (-120, -480)
        horizon_fade.clamp = True
        horizon_fade.interpolation_type = "SMOOTHSTEP"
        horizon_fade.inputs["From Min"].default_value = 0.005
        horizon_fade.inputs["From Max"].default_value = 0.09
        horizon_fade.inputs["To Min"].default_value = 0.0
        horizon_fade.inputs["To Max"].default_value = 1.0
        links.new(sep_sky.outputs["Z"], horizon_fade.inputs["Value"])

        cloud_fac = nodes.new("ShaderNodeMath")
        cloud_fac.operation = "MULTIPLY"
        cloud_fac.use_clamp = True
        cloud_fac.location = (220, -240)
        links.new(cloud_shape.outputs["Result"], cloud_fac.inputs[0])
        links.new(horizon_fade.outputs["Result"], cloud_fac.inputs[1])

        cloud_mix = nodes.new("ShaderNodeMix")
        cloud_mix.data_type = "RGBA"
        cloud_mix.location = (160, 80)
        links.new(cloud_fac.outputs["Value"], get_socket(cloud_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(tint.outputs, "Result", socket_type="RGBA"), get_socket(cloud_mix.inputs, "A", socket_type="RGBA"))
        # Luminous sunlit cloud color tinted gently by sky_tint (scales with Physical Sky radiance!)
        cloud_lit = tuple(min(6.0, max(1.8, c * 4.5)) for c in atmo.sky_tint)
        get_socket(cloud_mix.inputs, "B", socket_type="RGBA").default_value = rgba(cloud_lit)
        links.new(get_socket(cloud_mix.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])
        print("[AI Biome Composer] World sky: Physical Sky (Nishita + procedural clouds)")

    # Exposure & AgX view transform + look contrast
    try:
        scene.view_settings.exposure = max(-2.0, min(1.8, atmo.exposure * 0.65 + (0.20 if is_stylized else 0.10)))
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

    # Anchor fog domain bottom cleanly near water_z - 0.5 (never terminating underwater!)
    water_z = (terrain_spec.height_scale * atmo.water_level_ratio) if atmo.water_type != "NONE" else 0.0
    fog_bottom = water_z - 0.5
    fog_h = max(10.0, terrain_spec.height_scale * 0.85)
    obj.scale = (terrain_spec.size * 1.04, terrain_spec.size * 1.04, fog_h)
    obj.location = (0.0, 0.0, fog_bottom + fog_h * 0.5)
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
    # Forward-scattering anisotropy (0.65-0.75) for natural sunbeams
    vol.inputs["Anisotropy"].default_value = max(0.65, min(0.75, atmo.fog_anisotropy))
    links.new(vol.outputs["Volume"], out.inputs["Volume"])

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-620, 0)

    sep = nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-400, 120)
    links.new(tex_coord.outputs["Generated"], sep.inputs["Vector"])

    # Visible wispy valley mist hovering above water & between trunks while fading cleanly to 0.0 below upper sky!
    effective_fog = min(0.0040, max(0.0008, atmo.fog_density * 0.35))
    height_falloff = nodes.new("ShaderNodeMapRange")
    height_falloff.location = (-160, 140)
    height_falloff.clamp = True
    height_falloff.interpolation_type = "SMOOTHSTEP"
    height_falloff.inputs["From Min"].default_value = 0.0
    height_falloff.inputs["From Max"].default_value = max(0.38, min(0.72, atmo.fog_height_falloff * 0.85))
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
    cloud_noise.inputs["Scale"].default_value = 2.8
    cloud_noise.inputs["Detail"].default_value = 5.0
    cloud_noise.inputs["Roughness"].default_value = 0.55
    links.new(tex_coord.outputs["Generated"], cloud_noise.inputs["Vector"])

    # Coverage maps noise into soft dappled cloud shadows (open bright sunlit gaps; wired strictly by index!)
    threshold = max(0.18, min(0.84, 1.0 - atmo.cloud_gobo_coverage))
    cloud_mask = nodes.new("ShaderNodeMapRange")
    cloud_mask.location = (-60, 0)
    cloud_mask.clamp = True
    cloud_mask.interpolation_type = "SMOOTHSTEP"
    cloud_mask.inputs["From Min"].default_value = max(0.05, threshold - 0.14)
    cloud_mask.inputs["From Max"].default_value = min(0.95, threshold + 0.14)
    cloud_mask.inputs["To Min"].default_value = 0.0
    cloud_mask.inputs["To Max"].default_value = 0.58
    links.new(cloud_noise.outputs["Fac"], cloud_mask.inputs["Value"])
    links.new(cloud_mask.outputs["Result"], mix_sh.inputs[0])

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
    """Create a closed watertight water slab (for physically clean Cycles Volume Absorption) or lava/ice surface."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    if atmo.water_type == "NONE":
        return None

    water_z = terrain_spec.height_scale * atmo.water_level_ratio
    # Keep inland water slabs inset strictly inside the raised outer terrain rim so flat outer edges never peek out
    lf = (terrain_spec.landform_type or "VALLEY_RIVER").strip().upper()
    half_xy = terrain_spec.size * (0.495 if lf == "COAST_ISLAND" else 0.465)

    bm = bmesh.new()
    if atmo.water_type == "WATER":
        # Closed manifold watertight slab so Cycles Volume Absorption exits cleanly and never turns pitch black!
        slab_depth = max(4.0, water_z + 2.5)
        bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts:
            v.co.x *= half_xy * 2.0
            v.co.y *= half_xy * 2.0
            # Top face sits cleanly at local Z = 0.0; bottom sits below terrain floor at Z = -slab_depth
            v.co.z = 0.0 if v.co.z > 0.0 else -slab_depth
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    else:
        bmesh.ops.create_grid(bm, x_segments=4, y_segments=4, size=half_xy)

    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)
    obj.location = (0.0, 0.0, water_z)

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
    """Add a schema-driven directional SUN lamp matching AtmosphereSpec elevation, azimuth, and intensity."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    if not enabled or atmo.sun_elevation_deg <= 0.5:
        return None

    light_data = bpy.data.lights.new(name=f"{name}_Data", type="SUN")
    # Physically derive sun color smoothly from AtmosphereSpec sun elevation (no hardcoded golden override)
    sun_elev = max(2.0, min(85.0, float(atmo.sun_elevation_deg)))
    elev_t = max(0.0, min(1.0, (sun_elev - 4.0) / 32.0))
    phys_r = 1.0
    phys_g = 0.72 + 0.26 * elev_t
    phys_b = 0.46 + 0.52 * elev_t
    # Gently blend with AtmosphereSpec sky_tint so moody/stylized/overcast prompts render faithfully
    tint_r, tint_g, tint_b = atmo.sky_tint
    light_data.color = (
        max(0.2, min(1.0, phys_r * (0.75 + 0.25 * tint_r))),
        max(0.2, min(1.0, phys_g * (0.75 + 0.25 * tint_g))),
        max(0.2, min(1.0, phys_b * (0.75 + 0.25 * tint_b))),
    )
    light_data.energy = max(2.4, min(7.5, atmo.sun_intensity * 4.2))
    light_data.angle = math.radians(1.6)

    rot_deg = float(atmo.sun_rotation_deg) % 360.0
    obj = bpy.data.objects.new(name, light_data)
    link_object_exclusively(obj, collection)
    obj.location = (0.0, 0.0, 40.0)
    tilt_from_zenith = math.radians(max(5.0, 90.0 - sun_elev))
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
        # Blender 5.3 GPU Compute viewport DLSS denoiser (strictly preview_denoiser only, safely enum-checked!)
        if getattr(cycles, "device", "") == "GPU" and hasattr(cycles, "preview_denoiser"):
            try:
                set_enum_safe(cycles, "preview_denoiser", ("DLSS", "OPTIX", "OPENIMAGEDENOISE", "AUTO"))
            except Exception:
                pass

    # EEVEE optimizations (Blender 5.0–5.3 EEVEE safe attribute checks)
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

    # Position on a scenic dry foreground bank looking down biome_view_corridor according to landform_type
    lf = (getattr(terrain_spec, "landform_type", "VALLEY_RIVER") or "VALLEY_RIVER").strip().upper()
    half_s = terrain_spec.size * 0.5
    cam_y = -terrain_spec.size * 0.34
    ny_cam = cam_y / max(1.0, half_s)

    if lf in {"VALLEY_RIVER", "CANYON_PLATEAU"}:
        freq = 2.2 if lf == "CANYON_PLATEAU" else 2.4
        amp = 0.20 if lf == "CANYON_PLATEAU" else 0.22
        valley_x = math.sin(ny_cam * freq + float(terrain_spec.seed)) * (amp * half_s)
        cam_x = valley_x + terrain_spec.size * 0.08
        target_y = terrain_spec.size * 0.18
        ny_tgt = target_y / max(1.0, half_s)
        target_x = math.sin(ny_tgt * freq + float(terrain_spec.seed)) * (amp * half_s * 0.85)
    elif lf == "BASIN_POND":
        cam_x = terrain_spec.size * 0.06
        cam_y = -terrain_spec.size * 0.36
        target_x = 0.0
        target_y = terrain_spec.size * 0.14
    elif lf == "CRATER_CALDERA":
        cam_x = terrain_spec.size * 0.05
        cam_y = -terrain_spec.size * 0.38
        target_x = 0.0
        target_y = terrain_spec.size * 0.12
    else:
        cam_x = terrain_spec.size * 0.04
        target_x = 0.0
        target_y = terrain_spec.size * 0.20

    ground_z = terrain_spec.height_scale * 0.30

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
    # Frame foreground shoreline/water, midground landmarks, and treeline together without forced upward tilt
    target_z = max(min_surface_z - 0.8, terrain_spec.height_scale * 0.28)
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

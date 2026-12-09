"""Blender 5.0–5.3.1 physical sky, volumetric fog, cloud gobos, water slab, and depsgraph camera scorer."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .schema import (
    AtmosphereSpec,
    CameraPresetSpec,
    PolyHavenAssetsSpec,
    PropLayerSpec,
    TerrainSpec,
    get_performance_budget,
)

try:
    import bmesh
    import bpy
    from mathutils import Euler, Vector

    _HAS_BLENDER = True
except ImportError:  # Allows pure-Python camera scorer unit testing outside Blender
    bmesh = None  # type: ignore[assignment]
    bpy = None  # type: ignore[assignment]
    Euler = None  # type: ignore[assignment]
    Vector = None  # type: ignore[assignment]
    _HAS_BLENDER = False

if _HAS_BLENDER:
    from .material_builder import build_surface_plane_material
    from .node_utils import (
        ensure_node_tree,
        get_socket,
        link_object_exclusively,
        rgba,
        set_enum_safe,
    )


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
        tint.location = (60, 40)
        get_socket(tint.inputs, "Factor", socket_type="VALUE").default_value = 0.14
        links.new(env_tex.outputs["Color"], get_socket(tint.inputs, "A", socket_type="RGBA"))
        get_socket(tint.inputs, "B", socket_type="RGBA").default_value = rgba(atmo.sky_tint)

        # Gently blend lower HDRI horizon band (Generated.Z -0.02..0.06) toward atmospheric haze so blurry ground HDRI hills never clash with 3D horizon peaks
        sep_hdri = nodes.new("ShaderNodeSeparateXYZ")
        sep_hdri.location = (-440, -240)
        links.new(tex_coord.outputs["Generated"], sep_hdri.inputs["Vector"])

        hdri_haze_band = nodes.new("ShaderNodeMapRange")
        hdri_haze_band.location = (-180, -240)
        hdri_haze_band.clamp = True
        hdri_haze_band.interpolation_type = "SMOOTHSTEP"
        hdri_haze_band.inputs["From Min"].default_value = -0.02
        hdri_haze_band.inputs["From Max"].default_value = 0.06
        hdri_haze_band.inputs["To Min"].default_value = 0.68
        hdri_haze_band.inputs["To Max"].default_value = 0.0
        links.new(sep_hdri.outputs["Z"], hdri_haze_band.inputs["Value"])

        horizon_haze_col = tuple(
            min(1.0, max(0.05, fc * 0.65 + st * 0.35))
            for fc, st in zip(atmo.fog_color, atmo.sky_tint)
        )
        hdri_horizon_mix = nodes.new("ShaderNodeMix")
        hdri_horizon_mix.data_type = "RGBA"
        hdri_horizon_mix.location = (220, 0)
        links.new(hdri_haze_band.outputs["Result"], get_socket(hdri_horizon_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(tint.outputs, "Result", socket_type="RGBA"), get_socket(hdri_horizon_mix.inputs, "A", socket_type="RGBA"))
        get_socket(hdri_horizon_mix.inputs, "B", socket_type="RGBA").default_value = rgba(horizon_haze_col)

        links.new(get_socket(hdri_horizon_mix.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])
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
        # Keep normal clear skies crisp (<=1.15) while allowing intentional hazy dust storms/volcanic smog (>2.2)
        if atmo.dust_density > 2.2:
            capped_dust = min(4.5, atmo.dust_density * 0.85)
        else:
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
    # Respect low anisotropy for isotropic dust/blizzard haze while keeping forward scatter for sunlit mist
    vol.inputs["Anisotropy"].default_value = max(0.15, min(0.85, atmo.fog_anisotropy))
    links.new(vol.outputs["Volume"], out.inputs["Volume"])

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-620, 0)

    sep = nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-400, 120)
    links.new(tex_coord.outputs["Generated"], sep.inputs["Vector"])

    # Light valley mist (fog_density <= 0.015) stays wispy & water-hugging; heavy storms/sandstorms (>0.015) scale taller/denser
    if atmo.fog_density <= 0.015:
        effective_fog = min(0.0022, max(0.0005, atmo.fog_density * 0.22))
        falloff_max = max(0.22, min(0.45, atmo.fog_height_falloff * 0.55))
    else:
        effective_fog = min(0.012, max(0.0022, atmo.fog_density * 0.26))
        falloff_max = max(0.42, min(0.88, atmo.fog_height_falloff * 0.85))
    height_falloff = nodes.new("ShaderNodeMapRange")
    height_falloff.location = (-160, 140)
    height_falloff.clamp = True
    height_falloff.interpolation_type = "SMOOTHSTEP"
    height_falloff.inputs["From Min"].default_value = 0.0
    height_falloff.inputs["From Max"].default_value = falloff_max
    height_falloff.inputs["To Min"].default_value = effective_fog
    height_falloff.inputs["To Max"].default_value = 0.0
    links.new(sep.outputs["Z"], height_falloff.inputs["Value"])

    # High-contrast wispy mist ribbons (To Min = 0.08 opens clear dark water/canopy pockets between mist banks!)
    mist_noise = nodes.new("ShaderNodeTexNoise")
    mist_noise.location = (-400, -140)
    mist_noise.inputs["Scale"].default_value = 2.4
    mist_noise.inputs["Detail"].default_value = 5.0
    mist_noise.inputs["Roughness"].default_value = 0.58
    links.new(tex_coord.outputs["Generated"], mist_noise.inputs["Vector"])

    mist_mod = nodes.new("ShaderNodeMapRange")
    mist_mod.location = (-160, -140)
    mist_mod.clamp = True
    mist_mod.interpolation_type = "SMOOTHSTEP"
    mist_mod.inputs["From Min"].default_value = 0.34
    mist_mod.inputs["From Max"].default_value = 0.72
    mist_mod.inputs["To Min"].default_value = 0.08
    mist_mod.inputs["To Max"].default_value = 1.45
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


# ---------------------------------------------------------------------------
# Multi-Candidate Depsgraph Camera Scorer & Top-3 Selection (Pure-Python Core)
# ---------------------------------------------------------------------------

@dataclass
class CameraRaySample:
    """Single ray result from a 5x3 frustum probe (row 0=top sky, 1=mid horizon, 2=lower foreground)."""

    hit: bool
    distance: float
    hit_x: float
    hit_y: float
    hit_z: float
    hit_name: str
    row: int
    col: int


def score_camera_candidate(
    samples: list[CameraRaySample],
    forward_xy: tuple[float, float],
    sun_dir_xy: tuple[float, float],
    terrain_size: float,
    has_water: bool,
    landmark_visible: bool = False,
    landmark_third_offset: float | None = None,
) -> float:
    """Score a 5x3 (15-ray) camera candidate for composition, depth, sky, water, landmarks, and cross-lighting."""
    if not samples:
        return -1_000_000.0

    # 1. Hard reject: close lens obstruction (any center/inner ray < 4.0m, or outer corner < 1.8m)
    for s in samples:
        if not s.hit:
            continue
        if s.col in {1, 2, 3} and s.distance < 4.0:
            return -1_000_000.0
        if s.distance < 1.8:
            return -1_000_000.0

    # 2. Hard reject: tile edge / void on lower or mid horizon rows (outer 8% border of hero terrain_size, allowing Distant Horizon hits!)
    edge_limit = float(terrain_size) * 0.42
    for s in samples:
        if s.row in {1, 2}:
            if not s.hit:
                return -1_000_000.0
            if s.hit_name != "AI_Biome_Distant_Horizon" and max(abs(s.hit_x), abs(s.hit_y)) > edge_limit:
                return -1_000_000.0

    score = 0.0
    total = float(len(samples))

    # 3. Multi-plane depth layering & geological relief (foreground 8-22m -> midground 22-65m -> far ridge/distant vista 65m+)
    hit_dists = [s.distance for s in samples if s.hit]
    if hit_dists:
        has_near = any(8.0 <= d < 22.0 for d in hit_dists)
        has_mid = any(22.0 <= d < 65.0 for d in hit_dists)
        has_far = any(d >= 65.0 for d in hit_dists)
        score += 8.5 * (int(has_near) + int(has_mid) + int(has_far))
        if has_near and has_mid and has_far:
            score += 8.0  # Bonus for true multi-plane foreground -> mid -> distant mountain depth
        if any(s.hit and s.hit_name == "AI_Biome_Distant_Horizon" for s in samples):
            score += 6.0
        spread = max(hit_dists) - min(hit_dists)
        score += min(6.0, spread / 10.0)
        # Reward vertical geological relief so dry canyons, dunes, peaks & spires score evenly with water views
        hit_zs = [s.hit_z for s in samples if s.hit]
        if len(hit_zs) >= 3:
            z_relief = max(hit_zs) - min(hit_zs)
            score += min(12.0, max(0.0, z_relief * 0.75))
        if max(hit_dists) < 14.0:
            score -= 16.0

    # Penalize views staring into a close bare perimeter berm blocking the upper background
    close_top_hits = sum(
        1
        for s in samples
        if s.row == 0 and s.hit and s.distance < 38.0 and s.hit_name == "AI_Biome_Terrain"
    )
    if close_top_hits >= 3:
        score -= 26.0

    # 4. Sky balance: reward healthy 18%-40% sky-hit ratio (primarily in top row)
    sky_hits = sum(1 for s in samples if not s.hit)
    sky_ratio = sky_hits / total
    top_sky = sum(1 for s in samples if s.row == 0 and not s.hit)
    if 0.18 <= sky_ratio <= 0.40:
        score += 22.0
    elif sky_ratio == 0.0:
        score -= 14.0
    elif sky_ratio < 0.18:
        score += 22.0 * (sky_ratio / 0.18)
    elif sky_ratio <= 0.55:
        score += 22.0 * max(0.0, 1.0 - (sky_ratio - 0.40) / 0.15)
    else:
        score -= 12.0
    if top_sky >= 2:
        score += 4.0

    # 5. Balanced water framing (when water is active): modest reward so dry landmarks/ridges still compete evenly
    if has_water:
        water_hits = [s for s in samples if s.hit and s.hit_name == "AI_Biome_Surface_Plane"]
        lower_mid_water = sum(1 for s in water_hits if s.row in {1, 2})
        water_ratio = len(water_hits) / total
        if 0.12 <= water_ratio <= 0.38:
            score += 14.0
        elif water_ratio == 0.0:
            score -= 3.0
        elif water_ratio < 0.12:
            score += 14.0 * (water_ratio / 0.12)
        elif water_ratio <= 0.55:
            score += 14.0 * max(0.0, 1.0 - (water_ratio - 0.38) / 0.17)
        else:
            score -= 10.0
        if lower_mid_water >= 2:
            score += 2.0

    # 6. Hero landmark priority sightline + Rule-of-Thirds horizontal offset bonus (guarantees Shot #1 frames hero landmarks!)
    if landmark_visible:
        score += 42.0
        if landmark_third_offset is not None:
            third_err = abs(abs(float(landmark_third_offset)) - 0.33)
            score += max(0.0, 1.0 - third_err / 0.35) * 14.0

    # 7. Lighting angle: reward cross-lighting & soft semi-backlighting (60-135 deg) over flat front lighting (< 30 deg)
    fx, fy = forward_xy
    sx, sy = sun_dir_xy
    flen = math.hypot(fx, fy)
    slen = math.hypot(sx, sy)
    if flen > 1e-5 and slen > 1e-5:
        cos_a = max(-1.0, min(1.0, (fx * sx + fy * sy) / (flen * slen)))
        ang_deg = math.degrees(math.acos(cos_a))
        if 60.0 <= ang_deg <= 135.0:
            score += 22.0 * (1.0 - abs(ang_deg - 95.0) / 85.0)
        elif 135.0 < ang_deg <= 165.0:
            score += 12.0
        elif 30.0 <= ang_deg < 60.0:
            score += 6.0
        elif ang_deg < 30.0:
            score -= 18.0
        else:
            score -= 4.0

    return round(score, 3)


def _wrapped_angle_diff_deg(yaw_a: float, yaw_b: float) -> float:
    diff = abs(yaw_a - yaw_b) % math.tau
    if diff > math.pi:
        diff = math.tau - diff
    return math.degrees(diff)


def select_top_distinct_cameras(
    candidates: list[CameraPresetSpec],
    count: int = 3,
    min_dist: float = 14.0,
    min_yaw_deg: float = 40.0,
) -> list[CameraPresetSpec]:
    """Select up to `count` highest-scoring spatially or angularly distinct camera presets."""
    if not candidates:
        return []
    ordered = sorted(candidates, key=lambda c: c.score, reverse=True)
    valid = [c for c in ordered if c.score > -500_000.0]
    pool = valid if valid else ordered

    selected: list[CameraPresetSpec] = []
    for cand in pool:
        if len(selected) >= count:
            break
        distinct = True
        for prev in selected:
            dist = math.sqrt(
                (cand.location[0] - prev.location[0]) ** 2
                + (cand.location[1] - prev.location[1]) ** 2
                + (cand.location[2] - prev.location[2]) ** 2
            )
            yaw_diff = _wrapped_angle_diff_deg(cand.rotation_euler[2], prev.rotation_euler[2])
            if dist < min_dist and yaw_diff < min_yaw_deg:
                distinct = False
                break
        if distinct:
            selected.append(cand)

    # If strict spacing left fewer than `count` slots, fill gracefully from remaining pool
    if len(selected) < count:
        for cand in pool:
            if len(selected) >= count:
                break
            if cand not in selected:
                selected.append(cand)
    return selected


def apply_camera_preset(
    scene: "bpy.types.Scene",
    cam_obj: "bpy.types.Object",
    preset: CameraPresetSpec,
) -> None:
    """Apply a CameraPresetSpec (location, rotation, lens, auto-focused DoF) to AI_Biome_Camera."""
    cam_obj.location = Vector(preset.location)
    cam_obj.rotation_euler = Euler(preset.rotation_euler, "XYZ")
    cam_obj.data.lens = max(18.0, min(85.0, float(preset.lens)))
    if hasattr(cam_obj.data, "dof"):
        cam_obj.data.dof.use_dof = True
        cam_obj.data.dof.focus_distance = max(4.0, min(95.0, float(preset.focus_distance)))
        cam_obj.data.dof.aperture_fstop = 5.6
    scene.camera = cam_obj


def _probe_candidate_frustum(
    scene: "bpy.types.Scene",
    depsgraph: Any,
    cam_pos: "Vector",
    target: "Vector",
    lens_mm: float,
    max_ray_dist: float,
) -> tuple[list[CameraRaySample], "Euler", float]:
    """Cast a 5x3 (15-ray) frustum from cam_pos aimed at target; returns (samples, rotation_euler, center_hit_dist)."""
    fwd = (target - cam_pos)
    if fwd.length < 1e-4:
        fwd = Vector((0.0, 1.0, 0.0))
    fwd.normalize()

    rot_quat = fwd.to_track_quat("-Z", "Y")
    rot_euler = rot_quat.to_euler("XYZ")
    rot_mat = rot_quat.to_matrix()

    # Standard 36mm full-frame 16:9 sensor FOV tangents
    half_tan_x = 18.0 / max(15.0, float(lens_mm))
    half_tan_y = half_tan_x * (9.0 / 16.0)

    # 5 columns (-0.72..+0.72) x 3 rows (+0.62 top sky, +0.04 mid horizon, -0.56 lower foreground)
    col_fracs = (-0.72, -0.36, 0.0, 0.36, 0.72)
    row_fracs = (0.62, 0.04, -0.56)

    samples: list[CameraRaySample] = []
    center_hit_dist = max(12.0, min(65.0, (target - cam_pos).length))

    for r_idx, ry in enumerate(row_fracs):
        for c_idx, cx in enumerate(col_fracs):
            local_dir = Vector((cx * half_tan_x, ry * half_tan_y, -1.0)).normalized()
            world_dir = (rot_mat @ local_dir).normalized()
            hit, hit_loc, _norm, _poly, hit_obj, _mat = scene.ray_cast(
                depsgraph,
                cam_pos + world_dir * 0.05,
                world_dir,
                distance=max_ray_dist,
            )
            if hit:
                dist = (hit_loc - cam_pos).length
                h_name = hit_obj.name if hit_obj is not None else ""
                samples.append(
                    CameraRaySample(
                        hit=True,
                        distance=dist,
                        hit_x=float(hit_loc.x),
                        hit_y=float(hit_loc.y),
                        hit_z=float(hit_loc.z),
                        hit_name=h_name,
                        row=r_idx,
                        col=c_idx,
                    )
                )
                if r_idx == 1 and c_idx == 2:
                    center_hit_dist = dist
            else:
                samples.append(
                    CameraRaySample(
                        hit=False,
                        distance=max_ray_dist,
                        hit_x=0.0,
                        hit_y=0.0,
                        hit_z=0.0,
                        hit_name="",
                        row=r_idx,
                        col=c_idx,
                    )
                )

    return samples, rot_euler, center_hit_dist


def _collect_order1_landmarks(
    depsgraph: Any,
    prop_layers: list[PropLayerSpec] | None,
    terrain_size: float,
) -> list["Vector"]:
    """Gather world-space positions of placed order-1 primary landmark instances inside the interior 75% bounds."""
    order1_prefixes: set[str] = set()
    for lyr in prop_layers or ():
        if getattr(lyr, "scatter_order", 2) == 1:
            order1_prefixes.add(f"AI_Biome_Props_{lyr.name}")

    if not order1_prefixes:
        return []

    # Map prototype object names belonging to order-1 collections
    order1_proto_names: set[str] = set()
    for col_name in order1_prefixes:
        col = bpy.data.collections.get(col_name)
        if col is not None:
            for obj in col.objects:
                order1_proto_names.add(obj.name)

    limit = terrain_size * 0.375  # interior 75%
    landmarks: list[Vector] = []
    for inst in depsgraph.object_instances:
        if not inst.is_instance:
            continue
        src_obj = inst.object
        if src_obj is None:
            continue
        base_name = getattr(getattr(src_obj, "original", src_obj), "name", src_obj.name)
        if base_name not in order1_proto_names and not any(base_name.startswith(p) for p in order1_prefixes):
            continue
        loc = inst.matrix_world.to_translation()
        if abs(loc.x) <= limit and abs(loc.y) <= limit:
            # Deduplicate clustered instances within 4m
            if all((loc - prev).length > 4.0 for prev in landmarks):
                landmarks.append(loc.copy())
        if len(landmarks) >= 16:
            break
    return landmarks


def _get_sun_horizontal_dir(atmo: AtmosphereSpec | None) -> tuple[float, float]:
    """Compute horizontal sun travel direction from AI_Biome_Key_Sun or AtmosphereSpec.sun_rotation_deg."""
    sun_obj = bpy.data.objects.get("AI_Biome_Key_Sun")
    if sun_obj is not None and sun_obj.type == "LIGHT" and not sun_obj.hide_viewport:
        light_dir = sun_obj.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0))
        if math.hypot(light_dir.x, light_dir.y) > 1e-4:
            return (float(light_dir.x), float(light_dir.y))
    az = math.radians(atmo.sun_rotation_deg if atmo is not None else 55.0)
    return (math.sin(az), math.cos(az))


def setup_hero_camera(
    scene: "bpy.types.Scene",
    terrain_spec: TerrainSpec,
    focal_length: float,
    collection: "bpy.types.Collection",
    atmosphere: AtmosphereSpec | None = None,
    prop_layers: list[PropLayerSpec] | None = None,
    name: str = "AI_Biome_Camera",
) -> "bpy.types.Object":
    """Evaluate 24-36 depsgraph candidates across 3 shot archetypes, apply #1, and store Top 3 presets."""
    cam_obj = bpy.data.objects.get(name)
    if cam_obj is None or cam_obj.type != "CAMERA":
        cam_data = bpy.data.cameras.new(name=f"{name}_Data")
        cam_obj = bpy.data.objects.new(name, cam_data)
    link_object_exclusively(cam_obj, collection)

    cinematic_lens = max(20.0, min(75.0, float(focal_length or 38.0)))
    cam_obj.data.lens = cinematic_lens
    cam_obj.data.clip_start = 0.2
    cam_obj.data.clip_end = max(3500.0, terrain_spec.size * 22.0)

    has_water = atmosphere is not None and atmosphere.water_type == "WATER"
    has_surface = atmosphere is not None and atmosphere.water_type != "NONE"
    water_z = (terrain_spec.height_scale * atmosphere.water_level_ratio) if has_surface else -100.0
    sun_dir_xy = _get_sun_horizontal_dir(atmosphere)
    max_ray_dist = max(2200.0, terrain_spec.size * 12.0)

    # Temporarily hide atmospheric helper boxes so sky & terrain raycasts never strike Fog_Domain or Cloud_Gobo!
    helper_restore: list[tuple[Any, bool]] = []
    for h_name in ("AI_Biome_Fog_Domain", "AI_Biome_Cloud_Gobo"):
        h_obj = bpy.data.objects.get(h_name)
        if h_obj is not None:
            helper_restore.append((h_obj, bool(h_obj.hide_viewport)))
            h_obj.hide_viewport = True

    top_presets: list[CameraPresetSpec] = []
    try:
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()

        # 1. Gather placed order-1 primary landmarks from evaluated depsgraph instances
        landmarks = _collect_order1_landmarks(depsgraph, prop_layers, terrain_spec.size)

        # 2. Sample a coarse 12x12 grid over the interior 70% of terrain_spec.size
        grid_n = 12
        half_span = terrain_spec.size * 0.35
        ray_top_z = terrain_spec.height_scale * 3.0 + 60.0
        dry_cells: list[tuple[float, float, float]] = []
        water_cells: list[tuple[float, float, float]] = []

        for iy in range(grid_n):
            gy = -half_span + (2.0 * half_span) * (iy / float(grid_n - 1))
            for ix in range(grid_n):
                gx = -half_span + (2.0 * half_span) * (ix / float(grid_n - 1))
                hit, hloc, _n, _p, hobj, _m = scene.ray_cast(
                    depsgraph,
                    Vector((gx, gy, ray_top_z)),
                    Vector((0.0, 0.0, -1.0)),
                    distance=ray_top_z + 120.0,
                )
                if not hit:
                    continue
                is_water_hit = hobj is not None and hobj.name == "AI_Biome_Surface_Plane"
                if is_water_hit or (has_surface and hloc.z <= water_z + 0.35):
                    water_cells.append((gx, gy, float(hloc.z)))
                else:
                    dry_cells.append((gx, gy, float(hloc.z)))

        # Compute balanced scene/landmark focal center (never snapping purely to water-cell average!)
        scene_cx, scene_cy = 0.0, 0.0
        scene_cz = terrain_spec.height_scale * 0.32
        if water_cells:
            wx_c = sum(p[0] for p in water_cells) / len(water_cells)
            wy_c = sum(p[1] for p in water_cells) / len(water_cells)
            scene_cx = wx_c * 0.50
            scene_cy = wy_c * 0.50
            scene_cz = max(water_z + 0.9, terrain_spec.height_scale * 0.28)
        if landmarks:
            lm_cx = sum(p.x for p in landmarks) / len(landmarks)
            lm_cy = sum(p.y for p in landmarks) / len(landmarks)
            lm_cz = sum(p.z for p in landmarks) / len(landmarks)
            focal_center = Vector((
                lm_cx * 0.65 + scene_cx * 0.35,
                lm_cy * 0.65 + scene_cy * 0.35,
                max(scene_cz, lm_cz + 1.2),
            ))
        else:
            focal_center = Vector((scene_cx, scene_cy, scene_cz))

        min_dry_z = min((p[2] for p in dry_cells), default=max(0.0, water_z))
        basin_floor_z = max(water_z, min_dry_z)

        def _sample_ground_z(x: float, y: float) -> tuple[bool, float, bool]:
            hit, hloc, _n, _p, hobj, _m = scene.ray_cast(
                depsgraph,
                Vector((x, y, ray_top_z)),
                Vector((0.0, 0.0, -1.0)),
                distance=ray_top_z + 120.0,
            )
            if not hit:
                return False, 0.0, False
            is_w = (hobj is not None and hobj.name == "AI_Biome_Surface_Plane") or (has_surface and hloc.z <= water_z + 0.25)
            return True, float(hloc.z), is_w

        # 3. Generate 24-36 candidates across 3 shot archetypes:
        #    (label, cam_pos, target_pos, optional_landmark_pos)
        raw_candidates: list[tuple[str, Vector, Vector, Vector | None]] = []
        interior_lim = terrain_spec.size * 0.38

        # Archetype A: Hero Landmark (Rule of Thirds) — up to 4 landmarks x 3 vantage angles = up to 12 candidates
        for lm_idx, lm in enumerate(landmarks[:4]):
            for v_idx, ang_off in enumerate((-1.15, 0.35, 1.85)):
                dist = 14.0 + (v_idx * 6.0) + (lm_idx % 2) * 3.0  # 14..29m
                base_ang = math.atan2(focal_center.y - lm.y, focal_center.x - lm.x) + math.pi + ang_off
                cx = lm.x + math.cos(base_ang) * dist
                cy = lm.y + math.sin(base_ang) * dist
                if abs(cx) > interior_lim or abs(cy) > interior_lim:
                    continue
                ok, gz, is_w = _sample_ground_z(cx, cy)
                if not ok or is_w or (has_surface and gz <= water_z + 1.4):
                    continue
                cam_pos = Vector((cx, cy, max(gz + 2.1, water_z + 1.8 if has_surface else gz + 2.1)))
                to_lm = (lm - cam_pos)
                fwd_lm = Vector((to_lm.x, to_lm.y, 0.0)).normalized() if math.hypot(to_lm.x, to_lm.y) > 0.1 else Vector((0.0, 1.0, 0.0))
                right_lm = Vector((fwd_lm.y, -fwd_lm.x, 0.0))
                # Offset aim laterally so landmark lands near horizontal 1/3 line rather than dead center!
                side_sign = 1.0 if ((lm_idx + v_idx) % 2 == 0) else -1.0
                lat_shift = dist * 0.20 * side_sign
                target = Vector((
                    lm.x + fwd_lm.x * 16.0 + right_lm.x * lat_shift,
                    lm.y + fwd_lm.y * 16.0 + right_lm.y * lat_shift,
                    max(lm.z + 1.6, focal_center.z + 0.6),
                ))
                raw_candidates.append(("Hero Landmark", cam_pos, target, lm + Vector((0.0, 0.0, 1.8))))

        # Archetype B: Shoreline Eye-Level (water biomes) OR Open-Horizon / Coastal Cliff Vista (islands & dry plains/canyons)
        lf_key = (terrain_spec.landform_type or "VALLEY_RIVER").strip().upper()
        if lf_key == "COAST_ISLAND" and dry_cells:
            # Outward-looking headland/cliff vistas facing across the coast toward the sea & horizon
            sorted_high = sorted(dry_cells, key=lambda p: p[2], reverse=True)
            coastal_perches = sorted_high[: max(8, len(sorted_high) // 4)]
            coastal_perches.sort(key=lambda item: math.atan2(item[1], item[0]))
            c_stride = max(1, len(coastal_perches) // 10)
            for idx in range(0, len(coastal_perches), c_stride):
                if len(raw_candidates) >= 24:
                    break
                cx, cy, cz = coastal_perches[idx]
                outward = Vector((cx, cy, 0.0))
                if outward.length < 3.0:
                    outward = Vector((0.0, 1.0, 0.0))
                outward.normalize()
                # Look obliquely along the headland and out over the water
                tangent = Vector((-outward.y, outward.x, 0.0))
                look_dir = (outward * 0.72 + tangent * 0.69).normalized()
                cam_pos = Vector((cx, cy, max(cz + 2.2, water_z + 2.0 if has_surface else cz + 2.2)))
                target = Vector((
                    cx + look_dir.x * (terrain_spec.size * 0.30),
                    cy + look_dir.y * (terrain_spec.size * 0.30),
                    max(water_z + 0.5, cz - 1.5),
                ))
                raw_candidates.append(("Coastal Cliff Vista", cam_pos, target, None))
        elif has_water and water_cells:
            shore_banks: list[tuple[float, float, float, float]] = []
            for dx, dy, dz in dry_cells:
                if dz < water_z + 0.35 or dz > water_z + 6.5:
                    continue
                d_water = min(math.hypot(dx - wx, dy - wy) for wx, wy, _ in water_cells)
                if 3.0 <= d_water <= 12.0:
                    shore_banks.append((dx, dy, dz, d_water))
            # Spread shoreline candidates evenly around the water body by azimuth
            shore_banks.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
            stride = max(1, len(shore_banks) // 12)
            for idx in range(0, len(shore_banks), stride):
                if len(raw_candidates) >= 24:
                    break
                sx, sy, sz, _dw = shore_banks[idx]
                eye_z = max(sz + 2.1, water_z + 1.65)
                cam_pos = Vector((sx, sy, eye_z))
                across = Vector((focal_center.x - sx, focal_center.y - sy, 0.0))
                if across.length < 2.0:
                    continue
                across.normalize()
                # Aim slightly past water center toward opposite bank & treeline
                target = Vector((
                    focal_center.x + across.x * (terrain_spec.size * 0.14),
                    focal_center.y + across.y * (terrain_spec.size * 0.14),
                    max(water_z + 1.5, terrain_spec.height_scale * 0.28),
                ))
                raw_candidates.append(("Shoreline Eye-Level", cam_pos, target, None))
        elif dry_cells:
            # Dry biomes (dunes, canyons, plains, ridges, calderas): eye-level sweeping terrain vistas
            outer_dry = [
                (dx, dy, dz)
                for dx, dy, dz in dry_cells
                if math.hypot(dx - focal_center.x, dy - focal_center.y) >= terrain_spec.size * 0.16
            ] or dry_cells
            outer_dry.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
            d_stride = max(1, len(outer_dry) // 12)
            for idx in range(0, len(outer_dry), d_stride):
                if len(raw_candidates) >= 24:
                    break
                dx, dy, dz = outer_dry[idx]
                cam_pos = Vector((dx, dy, dz + 2.1))
                across = Vector((focal_center.x - dx, focal_center.y - dy, 0.0))
                if across.length < 4.0:
                    continue
                across.normalize()
                target = Vector((
                    focal_center.x + across.x * (terrain_spec.size * 0.18),
                    focal_center.y + across.y * (terrain_spec.size * 0.18),
                    max(dz + 0.4, focal_center.z + 1.2),
                ))
                raw_candidates.append(("Open Horizon Vista", cam_pos, target, None))

        # Archetype C: Valley Overlook — elevated hillside perches (5-11m above basin floor) aimed down corridor
        overlooks = [
            (dx, dy, dz)
            for dx, dy, dz in dry_cells
            if (basin_floor_z + 5.0) <= dz <= (basin_floor_z + 14.0)
        ]
        if len(overlooks) < 8 and dry_cells:
            sorted_dry = sorted(dry_cells, key=lambda p: p[2], reverse=True)
            overlooks = sorted_dry[: max(8, len(sorted_dry) // 3)]

        overlooks.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
        ov_stride = max(1, len(overlooks) // 12)
        for idx in range(0, len(overlooks), ov_stride):
            if len(raw_candidates) >= 36:
                break
            ox, oy, oz = overlooks[idx]
            cam_pos = Vector((ox, oy, oz + 2.4))
            to_ctr = Vector((focal_center.x - ox, focal_center.y - oy, 0.0))
            if to_ctr.length < 6.0:
                continue
            to_ctr.normalize()
            target = Vector((
                focal_center.x + to_ctr.x * (terrain_spec.size * 0.12),
                focal_center.y + to_ctr.y * (terrain_spec.size * 0.12),
                max(basin_floor_z + 1.2, terrain_spec.height_scale * 0.28),
            ))
            raw_candidates.append(("Valley Overlook", cam_pos, target, None))

        # Guarantee at least a classic valley corridor fallback candidate
        if not raw_candidates:
            fb_x = terrain_spec.size * 0.06
            fb_y = -terrain_spec.size * 0.34
            ok, gz, _ = _sample_ground_z(fb_x, fb_y)
            cam_z = max((gz if ok else terrain_spec.height_scale * 0.30) + 2.2, water_z + 1.8 if has_surface else 2.2)
            raw_candidates.append((
                "Valley Overlook",
                Vector((fb_x, fb_y, cam_z)),
                Vector((0.0, terrain_spec.size * 0.16, max(water_z + 1.0, terrain_spec.height_scale * 0.28))),
                None,
            ))

        # 4. Probe all candidates with 5x3 frustum raycasts + score + auto-focus DoF
        scored: list[CameraPresetSpec] = []
        half_tan_x = 18.0 / max(15.0, cinematic_lens)

        for label, cam_pos, target, lm_ref in raw_candidates[:36]:
            samples, rot_euler, center_hit_dist = _probe_candidate_frustum(
                scene,
                depsgraph,
                cam_pos,
                target,
                cinematic_lens,
                max_ray_dist,
            )
            fwd = (target - cam_pos).normalized()

            # Check unobstructed sightline to any order-1 landmark inside frustum + Rule-of-Thirds offset
            lm_visible = False
            lm_third_off: float | None = None
            focus_dist = center_hit_dist
            check_lms = [lm_ref] if lm_ref is not None else [p + Vector((0.0, 0.0, 1.8)) for p in landmarks[:6]]
            right_vec = Vector((fwd.y, -fwd.x, 0.0))
            if right_vec.length > 1e-4:
                right_vec.normalize()
            for lm_pt in check_lms:
                if lm_pt is None:
                    continue
                to_lm = lm_pt - cam_pos
                lm_dist = to_lm.length
                if lm_dist < 10.0 or lm_dist > 50.0:
                    continue
                lm_dir = to_lm / lm_dist
                fwd_dot = lm_dir.dot(fwd)
                if fwd_dot <= 0.65:
                    continue
                lat_ratio = (lm_dir.dot(right_vec) / max(0.2, fwd_dot)) / max(0.1, half_tan_x)
                if abs(lat_ratio) > 0.70:
                    continue
                # Cast sightline ray to confirm landmark isn't hidden behind a dense tree/ridge
                hit, hloc, _n, _p, _o, _m = scene.ray_cast(
                    depsgraph,
                    cam_pos + lm_dir * 0.1,
                    lm_dir,
                    distance=lm_dist + 2.5,
                )
                if not hit or (hloc - cam_pos).length >= lm_dist - 2.8:
                    lm_visible = True
                    lm_third_off = lat_ratio
                    focus_dist = lm_dist
                    break

            sc = score_camera_candidate(
                samples=samples,
                forward_xy=(float(fwd.x), float(fwd.y)),
                sun_dir_xy=sun_dir_xy,
                terrain_size=terrain_spec.size,
                has_water=has_water,
                landmark_visible=lm_visible,
                landmark_third_offset=lm_third_off,
            )
            scored.append(
                CameraPresetSpec(
                    label=label,
                    location=(float(cam_pos.x), float(cam_pos.y), float(cam_pos.z)),
                    rotation_euler=(float(rot_euler.x), float(rot_euler.y), float(rot_euler.z)),
                    lens=cinematic_lens,
                    focus_distance=max(6.0, min(85.0, float(focus_dist))),
                    score=sc,
                )
            )

        top_presets = select_top_distinct_cameras(scored, count=3, min_dist=14.0, min_yaw_deg=40.0)
    finally:
        for h_obj, was_hidden in helper_restore:
            try:
                h_obj.hide_viewport = was_hidden
            except Exception:
                pass

    if top_presets:
        apply_camera_preset(scene, cam_obj, top_presets[0])
        print(
            f"[AI Biome Composer] Selected Camera 1/{len(top_presets)}: "
            f"{top_presets[0].label} (score={top_presets[0].score:.1f}, focus={top_presets[0].focus_distance:.1f}m)"
        )

    # Persist Top 3 distinct camera presets on scene.ai_biome (survives .blend saves & powers Cycle Camera!)
    props = getattr(scene, "ai_biome", None)
    if props is not None:
        if hasattr(props, "camera_presets_json"):
            props.camera_presets_json = json.dumps([p.to_dict() for p in top_presets])
        if hasattr(props, "active_camera_index"):
            props.active_camera_index = 0

    return cam_obj

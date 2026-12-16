"""Blender 5.0–5.3.1 physical sky, volumetric fog, cloud gobos, water slab, and depsgraph camera scorer."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.schema import (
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
    from .materials import build_surface_plane_material
    from .node_graph import (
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
        hdri_haze_band.inputs["From Max"].default_value = 0.15
        hdri_haze_band.inputs["To Min"].default_value = 0.88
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


def compute_water_plane_half_extent(terrain_spec: TerrainSpec, atmo: AtmosphereSpec) -> float:
    """Compute XY half-extent of AI_Biome_Surface_Plane: expansive under Distant Horizon for open-water landforms,
    inset inside the rim for contained CRATER_CALDERA / LAVA pools."""
    lf = (terrain_spec.landform_type or "VALLEY_RIVER").strip().upper()
    w_type = (atmo.water_type or "NONE").strip().upper()
    if w_type == "LAVA" or lf == "CRATER_CALDERA":
        return float(terrain_spec.size) * 0.465
    if lf in {"VALLEY_RIVER", "BASIN_POND", "COAST_ISLAND"}:
        return max(550.0, float(terrain_spec.size) * 3.8)
    return float(terrain_spec.size) * 0.465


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

    w_type = (atmo.water_type or "NONE").strip().upper()
    if w_type == "NONE" or w_type not in {"WATER", "LAVA", "ICE"}:
        return None

    water_z = terrain_spec.height_scale * atmo.water_level_ratio
    half_xy = compute_water_plane_half_extent(terrain_spec, atmo)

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

    mat = build_surface_plane_material(
        atmo,
        style_mode=style_mode,
        landform_type=terrain_spec.landform_type,
        name=f"{name}_Mat",
    )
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


# Backwards-compatible re-exports of extracted camera scoring & depsgraph framing module
from .camera import (  # noqa: E402, F401
    CameraRaySample,
    apply_camera_preset,
    score_camera_candidate,
    select_top_distinct_cameras,
    setup_hero_camera,
)

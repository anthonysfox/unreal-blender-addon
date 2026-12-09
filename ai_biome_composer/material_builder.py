"""Photoreal (Poly Haven real PBR + botanical alpha cutouts + transmissive water) & Stylized shaders for Blender 5.0."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import bpy

from .botanical_textures import ensure_botanical_texture_pair
from .node_utils import ensure_node_tree, get_socket, rgba, set_enum_safe
from .schema import AtmosphereSpec, PolyHavenAssetsSpec, PropLayerSpec, TerrainMaterialSpec

_VEGETATED_GROUNDCOVER_STYLES = frozenset({"FOREST_MOSS_FERNS", "MEADOW_GRASS", "AUTUMN_LEAF_LITTER"})


def get_biome_weathering_profile(
    groundcover_style: str,
    terrain_mat_spec: TerrainMaterialSpec | None = None,
) -> dict[str, Any]:
    """Return biome-matched weathering/accent colors & strengths (moss only on vegetated biomes; sand/frost/ash elsewhere)."""
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    mat_spec = terrain_mat_spec or TerrainMaterialSpec()
    low_c = mat_spec.lowland_color
    mid_c = mat_spec.midland_color
    peak_c = mat_spec.peak_color

    if style_key in _VEGETATED_GROUNDCOVER_STYLES:
        stone_moss = (
            max(0.025, min(0.22, low_c[0] * 0.85 + 0.02)),
            max(0.05, min(0.28, low_c[1] * 1.2 + 0.04)),
            max(0.015, min(0.14, low_c[2] * 0.75 + 0.01)),
        )
        return {
            "is_vegetated": True,
            "gully_tint": (0.68, 0.74, 0.62, 1.0),
            "ruin_accent_color": (0.035, 0.062, 0.022),
            "ruin_accent_strength": 0.68,
            "bark_base_color": (0.032, 0.058, 0.022),
            "bark_base_strength": 0.72,
            "stone_top_accent": True,
            "stone_top_color": stone_moss,
        }

    if style_key == "SNOW_ICE_SHARDS":
        frost = tuple(max(0.55, min(0.95, c * 0.96 + 0.04)) for c in peak_c)
        return {
            "is_vegetated": False,
            "gully_tint": (0.80, 0.84, 0.88, 1.0),
            "ruin_accent_color": frost,
            "ruin_accent_strength": 0.62,
            "bark_base_color": frost,
            "bark_base_strength": 0.52,
            "stone_top_accent": True,
            "stone_top_color": frost,
        }

    if style_key == "ARID_SCRUB_PEBBLES":
        sand_dust = tuple(max(0.08, min(0.75, c * 0.92 + 0.04)) for c in low_c)
        return {
            "is_vegetated": False,
            "gully_tint": (0.76, 0.74, 0.72, 1.0),
            "ruin_accent_color": sand_dust,
            "ruin_accent_strength": 0.46,
            "bark_base_color": tuple(max(0.04, c * 0.68) for c in low_c),
            "bark_base_strength": 0.34,
            "stone_top_accent": False,
            "stone_top_color": sand_dust,
        }

    if style_key == "VOLCANIC_RUBBLE":
        ash = tuple(max(0.02, min(0.18, c * 0.65 + 0.015)) for c in low_c)
        return {
            "is_vegetated": False,
            "gully_tint": (0.72, 0.72, 0.73, 1.0),
            "ruin_accent_color": ash,
            "ruin_accent_strength": 0.45,
            "bark_base_color": ash,
            "bark_base_strength": 0.42,
            "stone_top_accent": False,
            "stone_top_color": ash,
        }

    # NONE or unrecognized: neutral mineral dust weathering
    dust = tuple(max(0.05, min(0.65, c * 0.85)) for c in mid_c)
    return {
        "is_vegetated": False,
        "gully_tint": (0.76, 0.76, 0.76, 1.0),
        "ruin_accent_color": dust,
        "ruin_accent_strength": 0.30,
        "bark_base_color": tuple(max(0.03, c * 0.65) for c in mid_c),
        "bark_base_strength": 0.28,
        "stone_top_accent": False,
        "stone_top_color": dust,
    }


def _load_image_cached(
    path: Path | str | None,
    colorspace: str = "sRGB",
    straight_alpha: bool = False,
    pack: bool = False,
) -> bpy.types.Image | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        img = bpy.data.images.load(str(p), check_existing=True)
        try:
            img.colorspace_settings.name = colorspace
        except Exception:
            pass
        if straight_alpha and hasattr(img, "alpha_mode"):
            try:
                img.alpha_mode = "STRAIGHT"
            except Exception:
                pass
        if pack and not getattr(img, "packed_file", None):
            try:
                img.pack()
            except Exception:
                pass
        return img
    except Exception:
        return None


def _build_box_pbr_sample(
    nodes: Any,
    links: Any,
    pos_sock: Any,
    pbr_maps: dict[str, Path] | None,
    tile_meters: float,
    tint_color: tuple[float, float, float],
    fallback_roughness: float,
    x_base: float,
    y_base: float,
    tint_strength: float = 0.22,
    use_normal_map: bool = True,
    dual_scale: bool = False,
) -> tuple[Any | None, Any | None, Any | None, Any | None]:
    """Create a triplanar (BOX-projected) real PBR sample with optional dual-scale anti-tiling."""
    if not pbr_maps or not pbr_maps.get("diffuse"):
        return None, None, None, None

    diff_img = _load_image_cached(pbr_maps.get("diffuse"), colorspace="sRGB")
    if diff_img is None:
        return None, None, None, None

    scale_val = 1.0 / max(0.4, float(tile_meters))
    sample_coord_sock = pos_sock
    if dual_scale:
        # Subtle organic coordinate warp breaks up straight vertical/horizontal PBR box stripes on bare slopes
        warp_noise = nodes.new("ShaderNodeTexNoise")
        warp_noise.location = (x_base - 920, y_base - 120)
        warp_noise.inputs["Scale"].default_value = 0.09
        warp_noise.inputs["Detail"].default_value = 3.0
        links.new(pos_sock, warp_noise.inputs["Vector"])

        warp_mix = nodes.new("ShaderNodeMix")
        warp_mix.data_type = "VECTOR"
        warp_mix.location = (x_base - 720, y_base)
        get_socket(warp_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.035
        links.new(pos_sock, get_socket(warp_mix.inputs, "A", socket_type="VECTOR"))
        links.new(warp_noise.outputs["Color"], get_socket(warp_mix.inputs, "B", socket_type="VECTOR"))
        sample_coord_sock = get_socket(warp_mix.outputs, "Result", socket_type="VECTOR")

    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (x_base - 520, y_base)
    mapping.inputs["Scale"].default_value = (scale_val, scale_val, scale_val)
    links.new(sample_coord_sock, mapping.inputs["Vector"])

    # Secondary 0.37x rotated (~38 deg) + offset tile scale blended via smoothstepped low-freq world noise (Scale=0.045)
    mapping_b = None
    blend_fac = None
    if dual_scale:
        scale_b = scale_val * 0.37
        mapping_b = nodes.new("ShaderNodeMapping")
        mapping_b.location = (x_base - 520, y_base - 240)
        mapping_b.inputs["Location"].default_value = (17.3, -29.1, 11.7)
        mapping_b.inputs["Rotation"].default_value = (0.0, 0.0, 0.663)  # ~38 deg anti-stripe rotation
        mapping_b.inputs["Scale"].default_value = (scale_b, scale_b, scale_b)
        links.new(sample_coord_sock, mapping_b.inputs["Vector"])

        tile_noise = nodes.new("ShaderNodeTexNoise")
        tile_noise.location = (x_base - 520, y_base - 480)
        tile_noise.inputs["Scale"].default_value = 0.045
        tile_noise.inputs["Detail"].default_value = 4.0
        tile_noise.inputs["Roughness"].default_value = 0.55
        links.new(pos_sock, tile_noise.inputs["Vector"])

        tile_map = nodes.new("ShaderNodeMapRange")
        tile_map.location = (x_base - 340, y_base - 480)
        tile_map.clamp = True
        tile_map.interpolation_type = "SMOOTHSTEP"
        tile_map.inputs["From Min"].default_value = 0.35
        tile_map.inputs["From Max"].default_value = 0.65
        tile_map.inputs["To Min"].default_value = 0.0
        tile_map.inputs["To Max"].default_value = 1.0
        links.new(tile_noise.outputs["Fac"], tile_map.inputs["Value"])
        blend_fac = tile_map.outputs["Result"]

    def _sample_box(img, loc_y: float):
        n1 = nodes.new("ShaderNodeTexImage")
        n1.image = img
        n1.projection = "BOX"
        n1.projection_blend = 0.28
        n1.location = (x_base - 240, loc_y)
        links.new(mapping.outputs["Vector"], n1.inputs["Vector"])
        if not dual_scale or mapping_b is None or blend_fac is None:
            return n1.outputs["Color"]
        n2 = nodes.new("ShaderNodeTexImage")
        n2.image = img
        n2.projection = "BOX"
        n2.projection_blend = 0.28
        n2.location = (x_base - 240, loc_y - 120)
        links.new(mapping_b.outputs["Vector"], n2.inputs["Vector"])
        bmix = nodes.new("ShaderNodeMix")
        bmix.data_type = "RGBA"
        bmix.location = (x_base - 40, loc_y - 40)
        links.new(blend_fac, get_socket(bmix.inputs, "Factor", socket_type="VALUE"))
        links.new(n1.outputs["Color"], get_socket(bmix.inputs, "A", socket_type="RGBA"))
        links.new(n2.outputs["Color"], get_socket(bmix.inputs, "B", socket_type="RGBA"))
        return get_socket(bmix.outputs, "Result", socket_type="RGBA")

    diff_out = _sample_box(diff_img, y_base + 160)

    if tint_strength > 0.01:
        tint_mix = nodes.new("ShaderNodeMix")
        tint_mix.data_type = "RGBA"
        tint_mix.blend_type = "MULTIPLY"
        tint_mix.location = (x_base + 140, y_base + 160)
        get_socket(tint_mix.inputs, "Factor", socket_type="VALUE").default_value = tint_strength
        links.new(diff_out, get_socket(tint_mix.inputs, "A", socket_type="RGBA"))
        lifted = tuple(min(1.0, c * 1.45 + 0.25) for c in tint_color)
        get_socket(tint_mix.inputs, "B", socket_type="RGBA").default_value = rgba(lifted)
        color_sock = get_socket(tint_mix.outputs, "Result", socket_type="RGBA")
    else:
        color_sock = diff_out

    # Roughness (strict Non-Color; ARM-packed splits Green channel cleanly via SeparateColor)
    rough_sock = None
    rough_img = _load_image_cached(pbr_maps.get("roughness"), colorspace="Non-Color")
    if rough_img is not None:
        r_out = _sample_box(rough_img, y_base - 100)
        if pbr_maps.get("is_arm_packed"):
            sep_arm = nodes.new("ShaderNodeSeparateColor")
            sep_arm.location = (x_base + 140, y_base - 100)
            links.new(r_out, sep_arm.inputs["Color"])
            rough_sock = sep_arm.outputs["Green"]
        else:
            rough_sock = r_out

    # OpenGL Normal Map (strict Non-Color)
    normal_col_sock = None
    if use_normal_map and pbr_maps.get("normal"):
        nor_img = _load_image_cached(pbr_maps.get("normal"), colorspace="Non-Color")
        if nor_img is not None:
            normal_col_sock = _sample_box(nor_img, y_base - 360)

    # Displacement / micro-bump height (strict Non-Color)
    bump_sock = None
    disp_img = _load_image_cached(pbr_maps.get("displacement"), colorspace="Non-Color")
    if disp_img is not None:
        bump_sock = _sample_box(disp_img, y_base - 620)
    elif rough_sock is not None:
        bump_sock = rough_sock
    else:
        bump_sock = diff_out

    _ = fallback_roughness
    return color_sock, rough_sock, bump_sock, normal_col_sock


def _build_uv_pbr_sample(
    nodes: Any,
    links: Any,
    uv_map_name: str,
    pbr_maps: dict[str, Path] | None,
    uv_scale: tuple[float, float, float],
    tint_color: tuple[float, float, float],
    x_base: float,
    y_base: float,
    tint_strength: float = 0.18,
) -> tuple[Any | None, Any | None, Any | None, Any | None]:
    """Continuous UV-mapped PBR sample (Diffuse, Roughness/ARM, Displacement, nor_gl NormalMap) for spline bark."""
    if not pbr_maps or not pbr_maps.get("diffuse"):
        return None, None, None, None

    diff_img = _load_image_cached(pbr_maps.get("diffuse"), colorspace="sRGB")
    if diff_img is None:
        return None, None, None, None

    uv_node = nodes.new("ShaderNodeUVMap")
    uv_node.uv_map = uv_map_name
    uv_node.location = (x_base - 720, y_base)

    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (x_base - 500, y_base)
    mapping.inputs["Scale"].default_value = uv_scale
    links.new(uv_node.outputs["UV"], mapping.inputs["Vector"])

    diff_node = nodes.new("ShaderNodeTexImage")
    diff_node.image = diff_img
    diff_node.location = (x_base - 240, y_base + 160)
    links.new(mapping.outputs["Vector"], diff_node.inputs["Vector"])

    if tint_strength > 0.01:
        tint_mix = nodes.new("ShaderNodeMix")
        tint_mix.data_type = "RGBA"
        tint_mix.blend_type = "MULTIPLY"
        tint_mix.location = (x_base + 80, y_base + 160)
        get_socket(tint_mix.inputs, "Factor", socket_type="VALUE").default_value = tint_strength
        links.new(diff_node.outputs["Color"], get_socket(tint_mix.inputs, "A", socket_type="RGBA"))
        lifted = tuple(min(1.0, c * 1.45 + 0.25) for c in tint_color)
        get_socket(tint_mix.inputs, "B", socket_type="RGBA").default_value = rgba(lifted)
        color_sock = get_socket(tint_mix.outputs, "Result", socket_type="RGBA")
    else:
        color_sock = diff_node.outputs["Color"]

    rough_sock = None
    rough_img = _load_image_cached(pbr_maps.get("roughness"), colorspace="Non-Color")
    if rough_img is not None:
        r_node = nodes.new("ShaderNodeTexImage")
        r_node.image = rough_img
        r_node.location = (x_base - 240, y_base - 100)
        links.new(mapping.outputs["Vector"], r_node.inputs["Vector"])
        if pbr_maps.get("is_arm_packed"):
            sep_arm = nodes.new("ShaderNodeSeparateColor")
            sep_arm.location = (x_base + 60, y_base - 100)
            links.new(r_node.outputs["Color"], sep_arm.inputs["Color"])
            rough_sock = sep_arm.outputs["Green"]
        else:
            rough_sock = r_node.outputs["Color"]

    normal_sock = None
    if pbr_maps.get("normal"):
        nor_img = _load_image_cached(pbr_maps.get("normal"), colorspace="Non-Color")
        if nor_img is not None:
            n_node = nodes.new("ShaderNodeTexImage")
            n_node.image = nor_img
            n_node.location = (x_base - 240, y_base - 360)
            links.new(mapping.outputs["Vector"], n_node.inputs["Vector"])

            nor_map = nodes.new("ShaderNodeNormalMap")
            nor_map.uv_map = uv_map_name
            nor_map.location = (x_base + 40, y_base - 360)
            nor_map.inputs["Strength"].default_value = 0.85
            links.new(n_node.outputs["Color"], nor_map.inputs["Color"])
            normal_sock = nor_map.outputs["Normal"]

    bump_sock = None
    disp_img = _load_image_cached(pbr_maps.get("displacement"), colorspace="Non-Color")
    if disp_img is not None:
        d_node = nodes.new("ShaderNodeTexImage")
        d_node.image = disp_img
        d_node.location = (x_base - 240, y_base - 620)
        links.new(mapping.outputs["Vector"], d_node.inputs["Vector"])
        bump_sock = d_node.outputs["Color"]
    elif rough_sock is not None:
        bump_sock = rough_sock
    else:
        bump_sock = diff_node.outputs["Color"]

    return color_sock, rough_sock, bump_sock, normal_sock


def build_terrain_material(
    spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    atmosphere: AtmosphereSpec | None = None,
    assets: PolyHavenAssetsSpec | None = None,
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    name: str = "AI_Biome_Terrain_Mat",
) -> bpy.types.Material:
    """Build a Photoreal (dry-clamped triplanar Poly Haven PBR + shoreline-gated wet zone) or Stylized terrain shader."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    asset_cfg = assets or PolyHavenAssetsSpec()
    has_liquid_water = atmosphere is not None and atmosphere.water_type == "WATER"
    weathering = get_biome_weathering_profile(groundcover_style, spec)

    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (1860, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (1480, 0)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    geom = nodes.new("ShaderNodeNewGeometry")
    geom.location = (-1680, 220)

    sep_norm = nodes.new("ShaderNodeSeparateXYZ")
    sep_norm.location = (-1400, 320)
    links.new(geom.outputs["Normal"], sep_norm.inputs["Vector"])

    height_attr = nodes.new("ShaderNodeAttribute")
    height_attr.attribute_name = "biome_height_norm"
    height_attr.location = (-1680, -80)

    # Ecological shoreline attribute computed inside AI_Terrain GN (0.0 everywhere when water_type != 'WATER')
    shoreline_attr = nodes.new("ShaderNodeAttribute")
    shoreline_attr.attribute_name = "biome_shoreline_mask"
    shoreline_attr.location = (560, -340)

    moisture_attr = nodes.new("ShaderNodeAttribute")
    moisture_attr.attribute_name = "biome_moisture"
    moisture_attr.location = (320, 420)

    macro_noise = nodes.new("ShaderNodeTexNoise")
    macro_noise.location = (-1400, -240)
    macro_noise.inputs["Scale"].default_value = 0.04 if not is_stylized else 0.06
    macro_noise.inputs["Detail"].default_value = 7.0 if not is_stylized else 3.0
    macro_noise.inputs["Roughness"].default_value = 0.62 if not is_stylized else 0.45
    links.new(geom.outputs["Position"], macro_noise.inputs["Vector"])

    med_noise = nodes.new("ShaderNodeTexNoise")
    med_noise.location = (-1400, -520)
    med_noise.inputs["Scale"].default_value = 0.35 if not is_stylized else 0.22
    med_noise.inputs["Detail"].default_value = 8.0 if not is_stylized else 3.5
    med_noise.inputs["Roughness"].default_value = 0.68 if not is_stylized else 0.42
    med_noise.inputs["Distortion"].default_value = 0.25 if not is_stylized else 0.5
    links.new(geom.outputs["Position"], med_noise.inputs["Vector"])

    micro_noise = nodes.new("ShaderNodeTexNoise")
    micro_noise.location = (-1400, -800)
    micro_noise.inputs["Scale"].default_value = 6.5 if not is_stylized else 0.9
    micro_noise.inputs["Detail"].default_value = 11.0 if not is_stylized else 2.0
    micro_noise.inputs["Roughness"].default_value = 0.78 if not is_stylized else 0.4
    links.new(geom.outputs["Position"], micro_noise.inputs["Vector"])

    # Real Poly Haven triplanar PBR layers (Photoreal mode)
    low_pbr_col = low_pbr_rough = low_pbr_bump = low_pbr_nor = None
    cliff_pbr_col = cliff_pbr_rough = cliff_pbr_bump = cliff_pbr_nor = None
    peak_pbr_col = peak_pbr_rough = peak_pbr_bump = peak_pbr_nor = None

    if not is_stylized:
        low_pbr_col, low_pbr_rough, low_pbr_bump, low_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("lowland"),
            tile_meters=asset_cfg.ground_tile_meters,
            tint_color=spec.lowland_color,
            fallback_roughness=spec.lowland_roughness,
            x_base=-680,
            y_base=860,
            tint_strength=0.22,
            dual_scale=True,
        )
        cliff_pbr_col, cliff_pbr_rough, cliff_pbr_bump, cliff_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("cliff"),
            tile_meters=asset_cfg.cliff_tile_meters,
            tint_color=spec.cliff_color,
            fallback_roughness=spec.cliff_roughness,
            x_base=-680,
            y_base=1680,
            tint_strength=0.18,
            dual_scale=True,
        )
        peak_pbr_col, peak_pbr_rough, peak_pbr_bump, peak_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("peak"),
            tile_meters=asset_cfg.ground_tile_meters * 1.4,
            tint_color=spec.peak_color,
            fallback_roughness=spec.peak_roughness,
            x_base=-680,
            y_base=2480,
            tint_strength=0.20,
        )

    strata_map = nodes.new("ShaderNodeMapping")
    strata_map.location = (-1680, -1080)
    strata_map.inputs["Scale"].default_value = (0.16, 0.16, 0.62)
    links.new(geom.outputs["Position"], strata_map.inputs["Vector"])

    strata_noise = nodes.new("ShaderNodeTexNoise")
    strata_noise.location = (-1400, -1080)
    set_enum_safe(strata_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(strata_noise, "normalize"):
        strata_noise.normalize = True
    strata_noise.inputs["Detail"].default_value = 9.0 if not is_stylized else 3.0
    strata_noise.inputs["Roughness"].default_value = 0.65 if not is_stylized else 0.42
    strata_noise.inputs["Distortion"].default_value = 0.35 if not is_stylized else 0.18
    links.new(strata_map.outputs["Vector"], strata_noise.inputs["Vector"])

    # Organic height perturbation
    noise_shift = nodes.new("ShaderNodeMath")
    noise_shift.operation = "MULTIPLY_ADD"
    noise_shift.location = (-1040, -80)
    noise_shift.inputs[1].default_value = 0.14 if not is_stylized else 0.07
    noise_shift.inputs[2].default_value = -0.07 if not is_stylized else -0.035
    links.new(macro_noise.outputs["Fac"], noise_shift.inputs[0])

    noisy_height = nodes.new("ShaderNodeMath")
    noisy_height.operation = "ADD"
    noisy_height.use_clamp = True
    noisy_height.location = (-840, -80)
    links.new(height_attr.outputs["Fac"], noisy_height.inputs[0])
    links.new(noise_shift.outputs["Value"], noisy_height.inputs[1])

    # 1. Lowland -> Midland blend
    mid_mask = nodes.new("ShaderNodeMapRange")
    mid_mask.location = (-560, 40)
    mid_mask.clamp = True
    mid_mask.interpolation_type = "SMOOTHSTEP"
    mid_mask.inputs["From Min"].default_value = 0.15 if not is_stylized else 0.22
    mid_mask.inputs["From Max"].default_value = (
        max(0.32, spec.peak_height_ratio * 0.72)
        if not is_stylized
        else max(0.34, spec.peak_height_ratio * 0.56)
    )
    links.new(noisy_height.outputs["Value"], mid_mask.inputs["Value"])

    mix_low_mid = nodes.new("ShaderNodeMix")
    mix_low_mid.data_type = "RGBA"
    mix_low_mid.location = (-220, 120)
    if low_pbr_col is not None:
        links.new(low_pbr_col, get_socket(mix_low_mid.inputs, "A", socket_type="RGBA"))
        mid_tint = nodes.new("ShaderNodeMix")
        mid_tint.data_type = "RGBA"
        mid_tint.blend_type = "MULTIPLY"
        mid_tint.location = (-440, 260)
        get_socket(mid_tint.inputs, "Factor", socket_type="VALUE").default_value = 0.36
        links.new(low_pbr_col, get_socket(mid_tint.inputs, "A", socket_type="RGBA"))
        get_socket(mid_tint.inputs, "B", socket_type="RGBA").default_value = rgba(
            tuple(min(1.0, c * 1.4 + 0.25) for c in spec.midland_color)
        )
        links.new(get_socket(mid_tint.outputs, "Result", socket_type="RGBA"), get_socket(mix_low_mid.inputs, "B", socket_type="RGBA"))
    else:
        get_socket(mix_low_mid.inputs, "A", socket_type="RGBA").default_value = rgba(spec.lowland_color)
        get_socket(mix_low_mid.inputs, "B", socket_type="RGBA").default_value = rgba(spec.midland_color)
    links.new(mid_mask.outputs["Result"], get_socket(mix_low_mid.inputs, "Factor", socket_type="VALUE"))

    # 2. Steep Cliff Mask & Rock Layer
    slope_pad = 0.14 if not is_stylized else 0.05
    cliff_mask = nodes.new("ShaderNodeMapRange")
    cliff_mask.location = (-560, 320)
    cliff_mask.clamp = True
    cliff_mask.interpolation_type = "SMOOTHSTEP"
    cliff_mask.inputs["From Min"].default_value = max(0.05, spec.cliff_slope_threshold - slope_pad)
    cliff_mask.inputs["From Max"].default_value = min(0.99, spec.cliff_slope_threshold + slope_pad * 0.6)
    cliff_mask.inputs["To Min"].default_value = 1.0
    cliff_mask.inputs["To Max"].default_value = 0.0
    links.new(sep_norm.outputs["Z"], cliff_mask.inputs["Value"])

    if cliff_pbr_col is not None:
        cliff_col_sock = cliff_pbr_col
    else:
        strata_tint = nodes.new("ShaderNodeMix")
        strata_tint.data_type = "RGBA"
        strata_tint.location = (-220, 380)
        darker_cliff = tuple(max(0.01, c * 0.58) for c in spec.cliff_color)
        lighter_cliff = tuple(min(1.0, c * 1.32) for c in spec.cliff_color)
        get_socket(strata_tint.inputs, "A", socket_type="RGBA").default_value = rgba(darker_cliff)
        get_socket(strata_tint.inputs, "B", socket_type="RGBA").default_value = rgba(lighter_cliff)
        links.new(strata_noise.outputs["Fac"], get_socket(strata_tint.inputs, "Factor", socket_type="VALUE"))
        cliff_col_sock = get_socket(strata_tint.outputs, "Result", socket_type="RGBA")

    mix_ground_cliff = nodes.new("ShaderNodeMix")
    mix_ground_cliff.data_type = "RGBA"
    mix_ground_cliff.location = (220, 180)
    links.new(
        get_socket(mix_low_mid.outputs, "Result", socket_type="RGBA"),
        get_socket(mix_ground_cliff.inputs, "A", socket_type="RGBA"),
    )
    links.new(cliff_col_sock, get_socket(mix_ground_cliff.inputs, "B", socket_type="RGBA"))
    links.new(cliff_mask.outputs["Result"], get_socket(mix_ground_cliff.inputs, "Factor", socket_type="VALUE"))

    # 3. High-altitude Peak / Snow / Ridge mask
    peak_pad = 0.10 if not is_stylized else 0.04
    peak_height_mask = nodes.new("ShaderNodeMapRange")
    peak_height_mask.location = (-560, -260)
    peak_height_mask.clamp = True
    peak_height_mask.interpolation_type = "SMOOTHSTEP"
    peak_height_mask.inputs["From Min"].default_value = max(0.1, spec.peak_height_ratio - peak_pad)
    peak_height_mask.inputs["From Max"].default_value = min(1.0, spec.peak_height_ratio + peak_pad)
    links.new(noisy_height.outputs["Value"], peak_height_mask.inputs["Value"])

    not_sheer = nodes.new("ShaderNodeMapRange")
    not_sheer.location = (-560, -500)
    not_sheer.clamp = True
    not_sheer.inputs["From Min"].default_value = max(0.1, spec.cliff_slope_threshold - 0.18)
    not_sheer.inputs["From Max"].default_value = min(0.98, spec.cliff_slope_threshold)
    links.new(sep_norm.outputs["Z"], not_sheer.inputs["Value"])

    peak_mask = nodes.new("ShaderNodeMath")
    peak_mask.operation = "MULTIPLY"
    peak_mask.use_clamp = True
    peak_mask.location = (-220, -320)
    links.new(peak_height_mask.outputs["Result"], peak_mask.inputs[0])
    links.new(not_sheer.outputs["Result"], peak_mask.inputs[1])

    mix_peak = nodes.new("ShaderNodeMix")
    mix_peak.data_type = "RGBA"
    mix_peak.location = (440, 180)
    links.new(
        get_socket(mix_ground_cliff.outputs, "Result", socket_type="RGBA"),
        get_socket(mix_peak.inputs, "A", socket_type="RGBA"),
    )
    if peak_pbr_col is not None:
        links.new(peak_pbr_col, get_socket(mix_peak.inputs, "B", socket_type="RGBA"))
    else:
        get_socket(mix_peak.inputs, "B", socket_type="RGBA").default_value = rgba(spec.peak_color)
    links.new(peak_mask.outputs["Value"], get_socket(mix_peak.inputs, "Factor", socket_type="VALUE"))

    albedo_sock = get_socket(mix_peak.outputs, "Result", socket_type="RGBA")

    # 4. Macro anti-tiling breakup + moisture gully richness + AO crevices
    if not is_stylized:
        has_real_pbr = low_pbr_col is not None or cliff_pbr_col is not None
        var_range = nodes.new("ShaderNodeMapRange")
        var_range.location = (440, -100)
        var_range.inputs["To Min"].default_value = 0.72 if has_real_pbr else 0.45
        var_range.inputs["To Max"].default_value = 1.24 if has_real_pbr else 1.35
        links.new(macro_noise.outputs["Fac"], var_range.inputs["Value"])

        albedo_var = nodes.new("ShaderNodeMix")
        albedo_var.data_type = "RGBA"
        albedo_var.blend_type = "MULTIPLY"
        albedo_var.location = (680, 160)
        get_socket(albedo_var.inputs, "Factor", socket_type="VALUE").default_value = 0.44 if has_real_pbr else 0.58
        links.new(albedo_sock, get_socket(albedo_var.inputs, "A", socket_type="RGBA"))
        links.new(var_range.outputs["Result"], get_socket(albedo_var.inputs, "B", socket_type="RGBA"))

        # Subtle richer darkening in concave drainage gullies (biome-matched tint — never green in desert/snow/volcanic!)
        gully_dark = nodes.new("ShaderNodeMix")
        gully_dark.data_type = "RGBA"
        gully_dark.blend_type = "MULTIPLY"
        gully_dark.location = (840, 340)
        gully_fac = nodes.new("ShaderNodeMath")
        gully_fac.operation = "MULTIPLY"
        gully_fac.use_clamp = True
        gully_fac.location = (600, 420)
        gully_fac.inputs[1].default_value = 0.25
        links.new(moisture_attr.outputs["Fac"], gully_fac.inputs[0])
        links.new(gully_fac.outputs["Value"], get_socket(gully_dark.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(albedo_var.outputs, "Result", socket_type="RGBA"), get_socket(gully_dark.inputs, "A", socket_type="RGBA"))
        get_socket(gully_dark.inputs, "B", socket_type="RGBA").default_value = weathering["gully_tint"]

        ao = nodes.new("ShaderNodeAmbientOcclusion")
        ao.samples = 8
        ao.location = (840, 560)
        ao.inputs["Distance"].default_value = 3.0
        links.new(get_socket(gully_dark.outputs, "Result", socket_type="RGBA"), ao.inputs["Color"])

        ao_dark = nodes.new("ShaderNodeMix")
        ao_dark.data_type = "RGBA"
        ao_dark.blend_type = "MULTIPLY"
        ao_dark.location = (1040, 180)
        get_socket(ao_dark.inputs, "Factor", socket_type="VALUE").default_value = 0.45
        links.new(get_socket(gully_dark.outputs, "Result", socket_type="RGBA"), get_socket(ao_dark.inputs, "A", socket_type="RGBA"))
        links.new(ao.outputs["AO"], get_socket(ao_dark.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(ao_dark.outputs, "Result", socket_type="RGBA")
    else:
        hsv = nodes.new("ShaderNodeHueSaturation")
        hsv.location = (740, 180)
        hsv.inputs["Saturation"].default_value = 1.24
        hsv.inputs["Value"].default_value = 1.06
        links.new(albedo_sock, hsv.inputs["Color"])
        albedo_sock = hsv.outputs["Color"]

    # 5. Strictly shoreline-gated wet band + submerged riverbed silt/gravel override (ONLY when water_type == 'WATER')
    wet_mask_sock = None
    if has_liquid_water:
        wet_mask_sock = shoreline_attr.outputs["Fac"]
        wet_darken = nodes.new("ShaderNodeMix")
        wet_darken.data_type = "RGBA"
        wet_darken.blend_type = "MULTIPLY"
        wet_darken.location = (1180, 160)
        links.new(wet_mask_sock, get_socket(wet_darken.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(wet_darken.inputs, "A", socket_type="RGBA"))
        get_socket(wet_darken.inputs, "B", socket_type="RGBA").default_value = (0.45, 0.43, 0.41, 1.0)
        albedo_sock = get_socket(wet_darken.outputs, "Result", socket_type="RGBA")

        # Submerged riverbed silt & gravel override (0.0m down to -2.5m -> non-repeating dark organic bed, never dry tiled grass!)
        water_dist_attr = nodes.new("ShaderNodeAttribute")
        water_dist_attr.attribute_name = "biome_water_signed_dist"
        water_dist_attr.location = (960, -100)

        submerged_depth_map = nodes.new("ShaderNodeMapRange")
        submerged_depth_map.location = (1160, -100)
        submerged_depth_map.clamp = True
        submerged_depth_map.interpolation_type = "SMOOTHSTEP"
        submerged_depth_map.inputs["From Min"].default_value = -2.5
        submerged_depth_map.inputs["From Max"].default_value = 0.0
        submerged_depth_map.inputs["To Min"].default_value = 1.0
        submerged_depth_map.inputs["To Max"].default_value = 0.0
        links.new(water_dist_attr.outputs["Fac"], submerged_depth_map.inputs["Value"])

        # Derive submerged bed silt/sand/rock colors from the biome's own lowland & cliff palette (no hardcoded green pond mud!)
        bed_dark = tuple(max(0.02, min(0.32, c * 0.40 + 0.012)) for c in spec.cliff_color)
        bed_light = tuple(max(0.035, min(0.46, c * 0.56 + 0.020)) for c in spec.lowland_color)
        silt_mix = nodes.new("ShaderNodeMix")
        silt_mix.data_type = "RGBA"
        silt_mix.location = (1160, 420)
        links.new(med_noise.outputs["Fac"], get_socket(silt_mix.inputs, "Factor", socket_type="VALUE"))
        get_socket(silt_mix.inputs, "A", socket_type="RGBA").default_value = rgba(bed_dark)
        get_socket(silt_mix.inputs, "B", socket_type="RGBA").default_value = rgba(bed_light)

        riverbed_mix = nodes.new("ShaderNodeMix")
        riverbed_mix.data_type = "RGBA"
        riverbed_mix.location = (1340, 220)
        links.new(submerged_depth_map.outputs["Result"], get_socket(riverbed_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(riverbed_mix.inputs, "A", socket_type="RGBA"))
        links.new(get_socket(silt_mix.outputs, "Result", socket_type="RGBA"), get_socket(riverbed_mix.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(riverbed_mix.outputs, "Result", socket_type="RGBA")

    links.new(albedo_sock, bsdf.inputs["Base Color"])

    # 6. Dry-clamped Roughness Map (0.76..0.95 on dry ground so Poly Haven soil NEVER looks like glossy vinyl!)
    rough_gc = nodes.new("ShaderNodeMix")
    rough_gc.data_type = "FLOAT"
    rough_gc.location = (440, -480)
    if low_pbr_rough is not None:
        links.new(low_pbr_rough, get_socket(rough_gc.inputs, "A", socket_type="VALUE"))
    else:
        get_socket(rough_gc.inputs, "A", socket_type="VALUE").default_value = spec.lowland_roughness
    if cliff_pbr_rough is not None:
        links.new(cliff_pbr_rough, get_socket(rough_gc.inputs, "B", socket_type="VALUE"))
    else:
        get_socket(rough_gc.inputs, "B", socket_type="VALUE").default_value = spec.cliff_roughness
    links.new(cliff_mask.outputs["Result"], get_socket(rough_gc.inputs, "Factor", socket_type="VALUE"))

    rough_peak = nodes.new("ShaderNodeMix")
    rough_peak.data_type = "FLOAT"
    rough_peak.location = (660, -480)
    links.new(get_socket(rough_gc.outputs, "Result", socket_type="VALUE"), get_socket(rough_peak.inputs, "A", socket_type="VALUE"))
    if peak_pbr_rough is not None:
        links.new(peak_pbr_rough, get_socket(rough_peak.inputs, "B", socket_type="VALUE"))
    else:
        get_socket(rough_peak.inputs, "B", socket_type="VALUE").default_value = spec.peak_roughness
    links.new(peak_mask.outputs["Value"], get_socket(rough_peak.inputs, "Factor", socket_type="VALUE"))

    # CRITICAL DRY-TERRAIN GUARD: remap dry ground/cliff roughness into matte [0.76..0.95] so damp PBR maps never look like plastic,
    # while allowing intentionally glossy peaks (snow/glacier ice/obsidian with spec.peak_roughness < 0.65) to keep their sheen!
    dry_rough_clamp = nodes.new("ShaderNodeMapRange")
    dry_rough_clamp.location = (860, -480)
    dry_rough_clamp.clamp = True
    dry_rough_clamp.inputs["From Min"].default_value = 0.0
    dry_rough_clamp.inputs["From Max"].default_value = 1.0
    dry_rough_clamp.inputs["To Min"].default_value = 0.76
    dry_rough_clamp.inputs["To Max"].default_value = 0.95
    links.new(get_socket(rough_gc.outputs, "Result", socket_type="VALUE"), dry_rough_clamp.inputs["Value"])

    if spec.peak_roughness < 0.65:
        peak_r_node = nodes.new("ShaderNodeMapRange")
        peak_r_node.location = (860, -280)
        peak_r_node.clamp = True
        peak_r_node.inputs["To Min"].default_value = max(0.18, spec.peak_roughness - 0.08)
        peak_r_node.inputs["To Max"].default_value = min(0.76, spec.peak_roughness + 0.12)
        if peak_pbr_rough is not None:
            links.new(peak_pbr_rough, peak_r_node.inputs["Value"])
        else:
            links.new(micro_noise.outputs["Fac"], peak_r_node.inputs["Value"])

        rough_peak_final = nodes.new("ShaderNodeMix")
        rough_peak_final.data_type = "FLOAT"
        rough_peak_final.location = (1000, -420)
        links.new(peak_mask.outputs["Value"], get_socket(rough_peak_final.inputs, "Factor", socket_type="VALUE"))
        links.new(dry_rough_clamp.outputs["Result"], get_socket(rough_peak_final.inputs, "A", socket_type="VALUE"))
        links.new(peak_r_node.outputs["Result"], get_socket(rough_peak_final.inputs, "B", socket_type="VALUE"))
        rough_out_sock = get_socket(rough_peak_final.outputs, "Result", socket_type="VALUE")
    else:
        links.new(get_socket(rough_peak.outputs, "Result", socket_type="VALUE"), dry_rough_clamp.inputs["Value"])
        rough_out_sock = dry_rough_clamp.outputs["Result"]

    if wet_mask_sock is not None:
        # Wet shoreline roughness modulated naturally between 0.12 and 0.28
        wet_rough_var = nodes.new("ShaderNodeMapRange")
        wet_rough_var.location = (860, -700)
        wet_rough_var.clamp = True
        wet_rough_var.inputs["To Min"].default_value = 0.12
        wet_rough_var.inputs["To Max"].default_value = 0.28
        links.new(micro_noise.outputs["Fac"], wet_rough_var.inputs["Value"])

        rough_wet = nodes.new("ShaderNodeMix")
        rough_wet.data_type = "FLOAT"
        rough_wet.location = (1120, -480)
        links.new(wet_mask_sock, get_socket(rough_wet.inputs, "Factor", socket_type="VALUE"))
        links.new(rough_out_sock, get_socket(rough_wet.inputs, "A", socket_type="VALUE"))
        links.new(wet_rough_var.outputs["Result"], get_socket(rough_wet.inputs, "B", socket_type="VALUE"))
        rough_out_sock = get_socket(rough_wet.outputs, "Result", socket_type="VALUE")

    if "Specular IOR Level" in bsdf.inputs:
        if wet_mask_sock is not None:
            spec_wet = nodes.new("ShaderNodeMix")
            spec_wet.data_type = "FLOAT"
            spec_wet.location = (1120, -680)
            links.new(wet_mask_sock, get_socket(spec_wet.inputs, "Factor", socket_type="VALUE"))
            get_socket(spec_wet.inputs, "A", socket_type="VALUE").default_value = 0.24
            get_socket(spec_wet.inputs, "B", socket_type="VALUE").default_value = 0.55
            links.new(get_socket(spec_wet.outputs, "Result", socket_type="VALUE"), bsdf.inputs["Specular IOR Level"])
        else:
            bsdf.inputs["Specular IOR Level"].default_value = 0.24

    links.new(rough_out_sock, bsdf.inputs["Roughness"])

    # 7. Real Normal Map + Displacement Micro-Bump (Photoreal) or clean soft brush (Stylized)
    if not is_stylized:
        bump_gc = nodes.new("ShaderNodeMix")
        bump_gc.data_type = "FLOAT"
        bump_gc.location = (700, -920)
        links.new(cliff_mask.outputs["Result"], get_socket(bump_gc.inputs, "Factor", socket_type="VALUE"))
        links.new(
            low_pbr_bump if low_pbr_bump is not None else med_noise.outputs["Fac"],
            get_socket(bump_gc.inputs, "A", socket_type="VALUE"),
        )
        links.new(
            cliff_pbr_bump if cliff_pbr_bump is not None else strata_noise.outputs["Fac"],
            get_socket(bump_gc.inputs, "B", socket_type="VALUE"),
        )

        # Blend real nor_gl normal maps when available (uses UVMap stored on terrain grid)
        base_normal_sock = None
        if low_pbr_nor is not None or cliff_pbr_nor is not None:
            nor_mix = nodes.new("ShaderNodeMix")
            nor_mix.data_type = "RGBA"
            nor_mix.location = (700, -1160)
            links.new(cliff_mask.outputs["Result"], get_socket(nor_mix.inputs, "Factor", socket_type="VALUE"))
            if low_pbr_nor is not None:
                links.new(low_pbr_nor, get_socket(nor_mix.inputs, "A", socket_type="RGBA"))
            else:
                get_socket(nor_mix.inputs, "A", socket_type="RGBA").default_value = (0.5, 0.5, 1.0, 1.0)
            if cliff_pbr_nor is not None:
                links.new(cliff_pbr_nor, get_socket(nor_mix.inputs, "B", socket_type="RGBA"))
            else:
                get_socket(nor_mix.inputs, "B", socket_type="RGBA").default_value = (0.5, 0.5, 1.0, 1.0)

            nor_map_node = nodes.new("ShaderNodeNormalMap")
            nor_map_node.location = (920, -1160)
            nor_map_node.inputs["Strength"].default_value = 0.85
            links.new(get_socket(nor_mix.outputs, "Result", socket_type="RGBA"), nor_map_node.inputs["Color"])
            base_normal_sock = nor_map_node.outputs["Normal"]

        fine_bump = nodes.new("ShaderNodeBump")
        fine_bump.location = (1080, -1040)
        fine_bump.inputs["Strength"].default_value = 0.44 if (low_pbr_bump or cliff_pbr_bump) else 0.56
        fine_bump.inputs["Distance"].default_value = 0.06
        links.new(micro_noise.outputs["Fac"], fine_bump.inputs["Height"])
        if base_normal_sock is not None:
            links.new(base_normal_sock, fine_bump.inputs["Normal"])

        macro_bump = nodes.new("ShaderNodeBump")
        macro_bump.location = (1260, -920)
        macro_bump.inputs["Strength"].default_value = min(0.90, max(0.76, spec.bump_strength * 1.15))
        macro_bump.inputs["Distance"].default_value = 0.24
        links.new(get_socket(bump_gc.outputs, "Result", socket_type="VALUE"), macro_bump.inputs["Height"])
        links.new(fine_bump.outputs["Normal"], macro_bump.inputs["Normal"])
        links.new(macro_bump.outputs["Normal"], bsdf.inputs["Normal"])

        # Subtle Cycles true + bump micro-relief (Scale <= 0.038 pops soil/pebbles without burying lifted leaf litter!)
        disp_node = nodes.new("ShaderNodeDisplacement")
        disp_node.location = (1540, -680)
        disp_node.inputs["Midlevel"].default_value = 0.5
        disp_node.inputs["Scale"].default_value = 0.038
        links.new(get_socket(bump_gc.outputs, "Result", socket_type="VALUE"), disp_node.inputs["Height"])
        links.new(disp_node.outputs["Displacement"], out.inputs["Displacement"])
        if hasattr(mat, "displacement_method"):
            set_enum_safe(mat, "displacement_method", ("BOTH", "BUMP"))
    else:
        soft_bump = nodes.new("ShaderNodeBump")
        soft_bump.location = (1060, -780)
        soft_bump.inputs["Strength"].default_value = min(0.18, spec.bump_strength * 0.30)
        soft_bump.inputs["Distance"].default_value = 0.16
        links.new(med_noise.outputs["Fac"], soft_bump.inputs["Height"])
        links.new(soft_bump.outputs["Normal"], bsdf.inputs["Normal"])

    return mat


def build_prop_materials(
    layer: PropLayerSpec,
    prefix: str,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    terrain_mat_spec: TerrainMaterialSpec | None = None,
) -> tuple[bpy.types.Material, bpy.types.Material]:
    """Create primary (real bark/stone PBR + biome-matched weathering) and secondary (botanical cutout foliage) materials."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    weathering = get_biome_weathering_profile(groundcover_style, terrain_mat_spec)

    primary_name = f"{prefix}_{layer.name}_Primary"
    secondary_name = f"{prefix}_{layer.name}_Secondary"

    is_tree = layer.archetype in {"CONIFER_TREE", "BROADLEAF_TREE", "DEAD_TREE"}
    is_shrub = layer.archetype == "SHRUB"
    is_ruin = layer.archetype == "RUIN_PILLAR"
    is_rock = layer.archetype in {"BOULDER", "ROCK_SPIRE"}
    is_crystal = layer.archetype == "ICE_CRYSTAL"

    primary_mode = "BARK" if (is_tree or is_shrub) else ("CRYSTAL" if is_crystal else ("RUIN" if is_ruin else "ROCK"))
    primary_pbr = pbr.get("bark") if (is_tree or is_shrub) else (pbr.get("ruin") if is_ruin else (pbr.get("cliff") if is_rock else None))

    foliage_kind = "conifer" if layer.archetype == "CONIFER_TREE" else "broadleaf"
    weather_col = weathering["bark_base_color"] if primary_mode == "BARK" else weathering["ruin_accent_color"]
    weather_str = weathering["bark_base_strength"] if primary_mode == "BARK" else weathering["ruin_accent_strength"]

    mat_primary = _make_prop_shader(
        name=primary_name,
        color=layer.primary_color,
        accent_color=layer.secondary_color,
        roughness=layer.roughness,
        mode=primary_mode,
        is_stylized=is_stylized,
        top_accent=is_rock or is_ruin,
        pbr_maps=primary_pbr if not is_stylized else None,
        use_bark_uv=is_tree and not is_stylized,
        weathering_color=weather_col,
        weathering_strength=weather_str,
    )
    mat_secondary = _make_prop_shader(
        name=secondary_name,
        color=layer.secondary_color,
        accent_color=layer.primary_color,
        roughness=min(0.86, layer.roughness * 0.9),
        mode="FOLIAGE" if (is_tree or layer.archetype == "SHRUB") else "ROCK",
        is_stylized=is_stylized,
        top_accent=False,
        foliage_kind=foliage_kind,
    )
    return mat_primary, mat_secondary


def _make_prop_shader(
    name: str,
    color: tuple[float, float, float],
    accent_color: tuple[float, float, float],
    roughness: float,
    mode: str,
    is_stylized: bool,
    top_accent: bool = False,
    pbr_maps: dict[str, Path] | None = None,
    foliage_kind: str = "broadleaf",
    roughness_range: tuple[float, float] | None = None,
    specular_ior: float | None = None,
    use_bark_uv: bool = False,
    weathering_color: tuple[float, float, float] | None = None,
    weathering_strength: float | None = None,
) -> bpy.types.Material:
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (1080, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (660, 0)
    bsdf.inputs["Roughness"].default_value = roughness
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    obj_info = nodes.new("ShaderNodeObjectInfo")
    obj_info.location = (-820, 420)

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-980, -40)

    # Real Poly Haven PBR sample:
    # - Hybrid trees with spline-aligned "bark_uv" use UV-mapped Diffuse/Roughness/Displacement + nor_gl NormalMap!
    # - UV-less procedural BOX props (Ruin, Rock, twigs) use seamless BOX projection + Bump (no tangent artifacts).
    pbr_col = pbr_rough = pbr_bump = pbr_normal_vec = None
    if pbr_maps and not is_stylized and mode in {"BARK", "RUIN", "ROCK"}:
        if mode == "BARK" and use_bark_uv:
            pbr_col, pbr_rough, pbr_bump, pbr_normal_vec = _build_uv_pbr_sample(
                nodes,
                links,
                uv_map_name="bark_uv",
                pbr_maps=pbr_maps,
                uv_scale=(1.2, 1.2, 1.0),
                tint_color=color,
                x_base=-340,
                y_base=-420,
                tint_strength=0.18,
            )
        else:
            tile_m = 0.72 if mode == "BARK" else (1.8 if mode == "RUIN" else 2.6)
            pbr_col, pbr_rough, pbr_bump, _ = _build_box_pbr_sample(
                nodes,
                links,
                tex_coord.outputs["Object"],
                pbr_maps,
                tile_meters=tile_m,
                tint_color=color,
                fallback_roughness=roughness,
                x_base=-340,
                y_base=-420,
                tint_strength=0.20,
                use_normal_map=False,
            )

    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (-720, -40)
    mapping.inputs["Scale"].default_value = (8.5, 8.5, 1.1) if mode == "BARK" else (2.4, 2.4, 2.4)
    links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])

    noise = nodes.new("ShaderNodeTexNoise")
    noise.location = (-480, -80)
    if mode == "BARK" and not is_stylized:
        set_enum_safe(noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
        noise.inputs["Scale"].default_value = 3.8
        noise.inputs["Detail"].default_value = 10.0
        noise.inputs["Roughness"].default_value = 0.74
        noise.inputs["Distortion"].default_value = 0.28
    else:
        noise.inputs["Scale"].default_value = 3.2 if not is_stylized else 1.8
        noise.inputs["Detail"].default_value = 8.0 if not is_stylized else 3.0
        noise.inputs["Roughness"].default_value = 0.68 if not is_stylized else 0.42
    links.new(mapping.outputs["Vector"], noise.inputs["Vector"])

    mix_col = nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.location = (40, 140)
    foliage_bump_sock = None
    foliage_rough_sock = None
    foliage_alpha_cutout_sock = None

    if mode == "FOLIAGE":
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-760, 220)
        sep = nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (-520, 220)
        links.new(geom.outputs["Normal"], sep.inputs["Vector"])

        leaf_noise = nodes.new("ShaderNodeTexNoise")
        leaf_noise.location = (-520, 40)
        leaf_noise.inputs["Scale"].default_value = 1.4
        leaf_noise.inputs["Detail"].default_value = 4.0
        links.new(geom.outputs["Position"], leaf_noise.inputs["Vector"])

        sun_grad = nodes.new("ShaderNodeMapRange")
        sun_grad.location = (-260, 220)
        sun_grad.clamp = True
        sun_grad.inputs["From Min"].default_value = -0.35
        sun_grad.inputs["From Max"].default_value = 0.85
        links.new(sep.outputs["Z"], sun_grad.inputs["Value"])

        leaf_mix_fac = nodes.new("ShaderNodeMix")
        leaf_mix_fac.data_type = "FLOAT"
        leaf_mix_fac.location = (-80, 140)
        get_socket(leaf_mix_fac.inputs, "Factor", socket_type="VALUE").default_value = 0.55 if not is_stylized else 0.25
        links.new(sun_grad.outputs["Result"], get_socket(leaf_mix_fac.inputs, "A", socket_type="VALUE"))
        links.new(leaf_noise.outputs["Fac"], get_socket(leaf_mix_fac.inputs, "B", socket_type="VALUE"))

        is_ground_plant = foliage_kind in {"fern", "grass", "herb"}
        dark_mult = 0.46 if (is_ground_plant and not is_stylized) else (0.72 if not is_stylized else 0.65)
        bright_mult = 1.42 if (is_ground_plant and not is_stylized) else (1.48 if not is_stylized else 1.50)
        dark_leaf = tuple(max(0.012, c * dark_mult) for c in color)
        bright_leaf = tuple(min(1.0, c * bright_mult) for c in color)
        get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(dark_leaf)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(bright_leaf)
        links.new(get_socket(leaf_mix_fac.outputs, "Result", socket_type="VALUE"), get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

        # Photoreal 768x768 botanical RGBA cutout + paired Non-Color roughness/bump map!
        if not is_stylized:
            bot_col_path, bot_rough_path = ensure_botanical_texture_pair(foliage_kind)
            bot_img = _load_image_cached(bot_col_path, colorspace="sRGB", straight_alpha=True, pack=True)
            bot_rough_img = _load_image_cached(bot_rough_path, colorspace="Non-Color", pack=True)

            if bot_img is not None:
                # Explicit ShaderNodeUVMap("leaf_uv") evaluates cleanly on unrealized Cycles GN instances!
                uv_map = nodes.new("ShaderNodeUVMap")
                uv_map.uv_map = "leaf_uv"
                uv_map.location = (-560, -360)

                bot_tex = nodes.new("ShaderNodeTexImage")
                bot_tex.image = bot_img
                bot_tex.extension = "CLIP"
                bot_tex.location = (-280, -340)
                links.new(uv_map.outputs["UV"], bot_tex.inputs["Vector"])

                # Crisp binary alpha cutout (Alpha > 0.35)
                alpha_cut = nodes.new("ShaderNodeMath")
                alpha_cut.operation = "GREATER_THAN"
                alpha_cut.location = (20, -360)
                alpha_cut.inputs[1].default_value = 0.35
                links.new(bot_tex.outputs["Alpha"], alpha_cut.inputs[0])
                foliage_alpha_cutout_sock = alpha_cut.outputs["Value"]

                if hasattr(mat, "surface_render_method"):
                    set_enum_safe(mat, "surface_render_method", ("DITHERED", "BLENDED"))

                vein_mul = nodes.new("ShaderNodeMix")
                vein_mul.data_type = "RGBA"
                vein_mul.blend_type = "MULTIPLY"
                vein_mul.location = (200, 40)
                get_socket(vein_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.34
                links.new(get_socket(mix_col.outputs, "Result", socket_type="RGBA"), get_socket(vein_mul.inputs, "A", socket_type="RGBA"))
                links.new(bot_tex.outputs["Color"], get_socket(vein_mul.inputs, "B", socket_type="RGBA"))
                mix_col = vein_mul

                if bot_rough_img is not None:
                    r_tex = nodes.new("ShaderNodeTexImage")
                    r_tex.image = bot_rough_img
                    r_tex.extension = "CLIP"
                    r_tex.location = (-280, -620)
                    links.new(uv_map.outputs["UV"], r_tex.inputs["Vector"])

                    leaf_rough_map = nodes.new("ShaderNodeMapRange")
                    leaf_rough_map.location = (40, -600)
                    leaf_rough_map.clamp = True
                    leaf_rough_map.inputs["To Min"].default_value = 0.28
                    leaf_rough_map.inputs["To Max"].default_value = 0.72
                    links.new(r_tex.outputs["Color"], leaf_rough_map.inputs["Value"])
                    foliage_rough_sock = leaf_rough_map.outputs["Result"]
                    foliage_bump_sock = r_tex.outputs["Color"]
                else:
                    foliage_bump_sock = bot_tex.outputs["Color"]

        if "Subsurface Weight" in bsdf.inputs:
            bsdf.inputs["Subsurface Weight"].default_value = 0.24 if not is_stylized else 0.16
        if "Subsurface Scale" in bsdf.inputs:
            bsdf.inputs["Subsurface Scale"].default_value = 0.08

    elif mode == "BARK":
        # Rich weathered wood bark with vertical fissure darkening + biome-matched base weathering (moss/frost/dust)
        sep_obj = nodes.new("ShaderNodeSeparateXYZ")
        sep_obj.location = (-480, 140)
        links.new(tex_coord.outputs["Object"], sep_obj.inputs["Vector"])

        base_weather_str = float(weathering_strength) if weathering_strength is not None else 0.72
        base_moss = nodes.new("ShaderNodeMapRange")
        base_moss.location = (-260, 140)
        base_moss.clamp = True
        base_moss.inputs["From Min"].default_value = -0.1
        base_moss.inputs["From Max"].default_value = 1.35
        base_moss.inputs["To Min"].default_value = base_weather_str
        base_moss.inputs["To Max"].default_value = 0.0
        links.new(sep_obj.outputs["Z"], base_moss.inputs["Value"])

        moss_broken = nodes.new("ShaderNodeMath")
        moss_broken.operation = "MULTIPLY"
        moss_broken.use_clamp = True
        moss_broken.location = (-80, 140)
        links.new(base_moss.outputs["Result"], moss_broken.inputs[0])
        links.new(noise.outputs["Fac"], moss_broken.inputs[1])

        # Deepen bark color into rich weathered wood & darken deep fissures via ridged bark noise
        fissure_shade = nodes.new("ShaderNodeMapRange")
        fissure_shade.location = (-260, -20)
        fissure_shade.clamp = True
        fissure_shade.inputs["From Min"].default_value = 0.18
        fissure_shade.inputs["From Max"].default_value = 0.85
        fissure_shade.inputs["To Min"].default_value = 0.36
        fissure_shade.inputs["To Max"].default_value = 0.82
        links.new(noise.outputs["Fac"], fissure_shade.inputs["Value"])

        bark_dark = nodes.new("ShaderNodeMix")
        bark_dark.data_type = "RGBA"
        bark_dark.blend_type = "MULTIPLY"
        bark_dark.location = (-100, -20)
        get_socket(bark_dark.inputs, "Factor", socket_type="VALUE").default_value = 0.85 if not is_stylized else 0.45
        if pbr_col is not None:
            links.new(pbr_col, get_socket(bark_dark.inputs, "A", socket_type="RGBA"))
        else:
            dark_wood = tuple(min(0.14, max(0.025, c * 0.65)) for c in color)
            get_socket(bark_dark.inputs, "A", socket_type="RGBA").default_value = rgba(dark_wood)
        links.new(fissure_shade.outputs["Result"], get_socket(bark_dark.inputs, "B", socket_type="RGBA"))

        links.new(get_socket(bark_dark.outputs, "Result", socket_type="RGBA"), get_socket(mix_col.inputs, "A", socket_type="RGBA"))
        bark_base_col = weathering_color if weathering_color is not None else (0.032, 0.058, 0.022)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(bark_base_col)
        links.new(moss_broken.outputs["Value"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

    elif mode == "RUIN":
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-720, 220)
        sep_n = nodes.new("ShaderNodeSeparateXYZ")
        sep_n.location = (-480, 260)
        links.new(geom.outputs["Normal"], sep_n.inputs["Vector"])

        sep_obj = nodes.new("ShaderNodeSeparateXYZ")
        sep_obj.location = (-480, 100)
        links.new(tex_coord.outputs["Object"], sep_obj.inputs["Vector"])

        # High-frequency rocky crevice noise breaks up top weathering (moss/sand/frost/ash) cleanly!
        crevice_noise = nodes.new("ShaderNodeTexNoise")
        crevice_noise.location = (-480, -200)
        crevice_noise.inputs["Scale"].default_value = 8.5
        crevice_noise.inputs["Detail"].default_value = 9.0
        crevice_noise.inputs["Roughness"].default_value = 0.75
        links.new(tex_coord.outputs["Object"], crevice_noise.inputs["Vector"])

        ruin_w_str = float(weathering_strength) if weathering_strength is not None else 0.68
        crevice_mask = nodes.new("ShaderNodeMapRange")
        crevice_mask.location = (-260, -200)
        crevice_mask.clamp = True
        crevice_mask.interpolation_type = "SMOOTHSTEP"
        crevice_mask.inputs["From Min"].default_value = 0.42
        crevice_mask.inputs["From Max"].default_value = 0.72
        crevice_mask.inputs["To Min"].default_value = 0.0
        crevice_mask.inputs["To Max"].default_value = ruin_w_str
        links.new(crevice_noise.outputs["Fac"], crevice_mask.inputs["Value"])

        base_moss = nodes.new("ShaderNodeMapRange")
        base_moss.location = (-260, 100)
        base_moss.clamp = True
        base_moss.inputs["From Min"].default_value = 0.15
        base_moss.inputs["From Max"].default_value = 1.65
        base_moss.inputs["To Min"].default_value = 0.72
        base_moss.inputs["To Max"].default_value = 0.0
        links.new(sep_obj.outputs["Z"], base_moss.inputs["Value"])

        top_moss = nodes.new("ShaderNodeMapRange")
        top_moss.location = (-260, 280)
        top_moss.clamp = True
        top_moss.inputs["From Min"].default_value = 0.74
        top_moss.inputs["From Max"].default_value = 0.96
        top_moss.inputs["To Min"].default_value = 0.0
        top_moss.inputs["To Max"].default_value = 0.58
        links.new(sep_n.outputs["Z"], top_moss.inputs["Value"])

        moss_max = nodes.new("ShaderNodeMath")
        moss_max.operation = "MAXIMUM"
        moss_max.use_clamp = True
        moss_max.location = (-80, 200)
        links.new(base_moss.outputs["Result"], moss_max.inputs[0])
        links.new(top_moss.outputs["Result"], moss_max.inputs[1])

        moss_broken = nodes.new("ShaderNodeMath")
        moss_broken.operation = "MULTIPLY"
        moss_broken.use_clamp = True
        moss_broken.location = (-80, 20)
        links.new(moss_max.outputs["Value"], moss_broken.inputs[0])
        links.new(crevice_mask.outputs["Result"], moss_broken.inputs[1])

        if pbr_col is not None:
            links.new(pbr_col, get_socket(mix_col.inputs, "A", socket_type="RGBA"))
        else:
            stone_weathered = tuple(max(0.03, c * 0.72) for c in color)
            get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(stone_weathered)
        # Biome-matched weathering accent (olive moss in forests, sand in deserts, frost in snow, ash in calderas)
        ruin_accent_col = weathering_color if weathering_color is not None else (0.035, 0.062, 0.022)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(ruin_accent_col)
        links.new(moss_broken.outputs["Value"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

    elif top_accent:
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-720, 220)
        sep = nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (-480, 220)
        links.new(geom.outputs["Normal"], sep.inputs["Vector"])

        top_map = nodes.new("ShaderNodeMapRange")
        top_map.location = (-260, 220)
        top_map.clamp = True
        top_map.inputs["From Min"].default_value = 0.62
        top_map.inputs["From Max"].default_value = 0.90
        links.new(sep.outputs["Z"], top_map.inputs["Value"])

        mul = nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.use_clamp = True
        mul.location = (-160, 20)
        links.new(top_map.outputs["Result"], mul.inputs[0])
        links.new(noise.outputs["Fac"], mul.inputs[1])

        if pbr_col is not None:
            links.new(pbr_col, get_socket(mix_col.inputs, "A", socket_type="RGBA"))
        else:
            get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(color)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(accent_color)
        links.new(mul.outputs["Value"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))
    else:
        if pbr_col is not None:
            links.new(pbr_col, get_socket(mix_col.inputs, "A", socket_type="RGBA"))
            links.new(pbr_col, get_socket(mix_col.inputs, "B", socket_type="RGBA"))
            get_socket(mix_col.inputs, "Factor", socket_type="VALUE").default_value = 0.0
        else:
            dark_col = tuple(max(0.01, c * 0.72) for c in color)
            light_col = tuple(min(1.0, c * 1.18) for c in color)
            get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(dark_col)
            get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(light_col)
            links.new(noise.outputs["Fac"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

    # Per-instance Hue, Value & Saturation jitter:
    # - Red-dominant autumn foliage uses 0.490..0.545 (shifts crimson -> scarlet/gold without wrapping into magenta!)
    # - Green/blossom/other foliage uses symmetric 0.478..0.522 so greens never skew cyan!
    is_red_foliage = mode == "FOLIAGE" and color[0] > color[1] * 1.45 and color[0] > color[2] * 1.60
    hue_lo = 0.490 if is_red_foliage else (0.478 if mode == "FOLIAGE" else 0.485)
    hue_hi = 0.545 if is_red_foliage else (0.522 if mode == "FOLIAGE" else 0.515)
    hue_map = nodes.new("ShaderNodeMapRange")
    hue_map.location = (-200, 460)
    hue_map.inputs["To Min"].default_value = hue_lo
    hue_map.inputs["To Max"].default_value = hue_hi
    links.new(obj_info.outputs["Random"], hue_map.inputs["Value"])

    val_map = nodes.new("ShaderNodeMapRange")
    val_map.location = (-200, 660)
    val_map.inputs["To Min"].default_value = 0.68 if mode == "FOLIAGE" else 0.80
    val_map.inputs["To Max"].default_value = 1.28 if mode == "FOLIAGE" else 1.18
    links.new(obj_info.outputs["Random"], val_map.inputs["Value"])

    hsv = nodes.new("ShaderNodeHueSaturation")
    hsv.location = (340, 180)
    if mode == "FOLIAGE" and not is_stylized:
        sat_hash = nodes.new("ShaderNodeMath")
        sat_hash.operation = "MULTIPLY"
        sat_hash.location = (-380, 820)
        sat_hash.inputs[1].default_value = 7.31
        links.new(obj_info.outputs["Random"], sat_hash.inputs[0])

        sat_fract = nodes.new("ShaderNodeMath")
        sat_fract.operation = "FRACT"
        sat_fract.location = (-200, 820)
        links.new(sat_hash.outputs["Value"], sat_fract.inputs[0])

        sat_map = nodes.new("ShaderNodeMapRange")
        sat_map.location = (0, 820)
        sat_map.inputs["To Min"].default_value = 0.85
        sat_map.inputs["To Max"].default_value = 1.12
        links.new(sat_fract.outputs["Value"], sat_map.inputs["Value"])
        links.new(sat_map.outputs["Result"], hsv.inputs["Saturation"])
    else:
        hsv.inputs["Saturation"].default_value = 1.24 if is_stylized else 1.0
    links.new(hue_map.outputs["Result"], hsv.inputs["Hue"])
    links.new(val_map.outputs["Result"], hsv.inputs["Value"])
    links.new(get_socket(mix_col.outputs, "Result", socket_type="RGBA"), hsv.inputs["Color"])

    prop_albedo_out = hsv.outputs["Color"]
    if mode in {"RUIN", "ROCK", "BARK"} and not is_stylized:
        ao_prop = nodes.new("ShaderNodeAmbientOcclusion")
        ao_prop.samples = 8
        ao_prop.location = (360, 420)
        ao_prop.inputs["Distance"].default_value = 0.90
        links.new(prop_albedo_out, ao_prop.inputs["Color"])

        ao_prop_mix = nodes.new("ShaderNodeMix")
        ao_prop_mix.data_type = "RGBA"
        ao_prop_mix.blend_type = "MULTIPLY"
        ao_prop_mix.location = (480, 260)
        get_socket(ao_prop_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.52
        links.new(prop_albedo_out, get_socket(ao_prop_mix.inputs, "A", socket_type="RGBA"))
        links.new(ao_prop.outputs["AO"], get_socket(ao_prop_mix.inputs, "B", socket_type="RGBA"))
        prop_albedo_out = get_socket(ao_prop_mix.outputs, "Result", socket_type="RGBA")

    links.new(prop_albedo_out, bsdf.inputs["Base Color"])

    if mode == "CRYSTAL":
        bsdf.inputs["IOR"].default_value = 1.38
        if "Transmission Weight" in bsdf.inputs and roughness < 0.4:
            bsdf.inputs["Transmission Weight"].default_value = 0.62
        if "Coat Weight" in bsdf.inputs:
            bsdf.inputs["Coat Weight"].default_value = 0.45
        if "Dispersion" in bsdf.inputs:
            bsdf.inputs["Dispersion"].default_value = 0.06

    if "Specular IOR Level" in bsdf.inputs and (specular_ior is not None or mode in {"ROCK", "RUIN", "BARK", "FOLIAGE"}):
        bsdf.inputs["Specular IOR Level"].default_value = (
            float(specular_ior) if specular_ior is not None else (0.25 if mode != "FOLIAGE" else 0.40)
        )

    # Roughness (botanical roughness map > explicit roughness_range / real PBR clamped matte > procedural)
    r_lo = roughness_range[0] if roughness_range is not None else (0.72 if mode in {"BARK", "RUIN", "ROCK"} else max(0.06, roughness - 0.12))
    r_hi = roughness_range[1] if roughness_range is not None else (0.95 if mode in {"BARK", "RUIN", "ROCK"} else min(0.96, roughness + 0.12))

    if foliage_rough_sock is not None:
        links.new(foliage_rough_sock, bsdf.inputs["Roughness"])
    elif pbr_rough is not None:
        if roughness_range is not None or mode in {"BARK", "RUIN", "ROCK"}:
            clamp_r = nodes.new("ShaderNodeMapRange")
            clamp_r.location = (320, -140)
            clamp_r.clamp = True
            clamp_r.inputs["To Min"].default_value = r_lo
            clamp_r.inputs["To Max"].default_value = r_hi
            links.new(pbr_rough, clamp_r.inputs["Value"])
            links.new(clamp_r.outputs["Result"], bsdf.inputs["Roughness"])
        else:
            links.new(pbr_rough, bsdf.inputs["Roughness"])
    else:
        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.location = (300, -140)
        rough_map.clamp = True
        rough_map.inputs["To Min"].default_value = r_lo
        rough_map.inputs["To Max"].default_value = r_hi
        links.new(noise.outputs["Fac"], rough_map.inputs["Value"])
        links.new(rough_map.outputs["Result"], bsdf.inputs["Roughness"])

    # Layered Normal + Displacement + procedural micro-noise Bump (spline nor_gl on hybrid BARK, canopy_normal on FOLIAGE!)
    final_normal_sock = None
    if pbr_bump is not None and not is_stylized:
        micro_bump = nodes.new("ShaderNodeBump")
        micro_bump.location = (180, -440)
        micro_bump.inputs["Strength"].default_value = 0.48 if (mode == "BARK" and pbr_normal_vec is not None) else (0.56 if mode == "BARK" else 0.30)
        micro_bump.inputs["Distance"].default_value = 0.06 if mode == "BARK" else 0.04
        links.new(noise.outputs["Fac"], micro_bump.inputs["Height"])
        if pbr_normal_vec is not None:
            links.new(pbr_normal_vec, micro_bump.inputs["Normal"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (380, -340)
        bump.inputs["Strength"].default_value = 0.82 if mode == "BARK" else 0.64
        bump.inputs["Distance"].default_value = 0.09 if mode == "BARK" else 0.12
        links.new(pbr_bump, bump.inputs["Height"])
        links.new(micro_bump.outputs["Normal"], bump.inputs["Normal"])
        final_normal_sock = bump.outputs["Normal"]
    else:
        bump_src = foliage_bump_sock if foliage_bump_sock is not None else noise.outputs["Fac"]
        bump_strength = 0.14 if is_stylized else (0.82 if mode == "BARK" else (0.32 if mode == "FOLIAGE" else 0.54))
        bump = nodes.new("ShaderNodeBump")
        bump.location = (380, -340)
        bump.inputs["Strength"].default_value = bump_strength
        bump.inputs["Distance"].default_value = 0.08 if mode == "BARK" else (0.06 if mode == "FOLIAGE" else 0.12)
        links.new(bump_src, bump.inputs["Height"])
        if pbr_normal_vec is not None:
            links.new(pbr_normal_vec, bump.inputs["Normal"])
        final_normal_sock = bump.outputs["Normal"]

    # Canopy Normal Transfer blend on FOLIAGE: mixes 60% outward "canopy_normal" with 40% card vein normal when present!
    if mode == "FOLIAGE" and not is_stylized:
        cn_attr = nodes.new("ShaderNodeAttribute")
        cn_attr.attribute_name = "canopy_normal"
        cn_attr.location = (180, -780)

        cn_len = nodes.new("ShaderNodeVectorMath")
        cn_len.operation = "LENGTH"
        cn_len.location = (360, -860)
        links.new(cn_attr.outputs["Vector"], cn_len.inputs[0])

        cn_has = nodes.new("ShaderNodeMath")
        cn_has.operation = "GREATER_THAN"
        cn_has.location = (520, -860)
        cn_has.inputs[1].default_value = 0.05
        links.new(cn_len.outputs["Value"], cn_has.inputs[0])

        cn_weight = nodes.new("ShaderNodeMath")
        cn_weight.operation = "MULTIPLY"
        cn_weight.location = (680, -860)
        cn_weight.inputs[1].default_value = 0.60
        links.new(cn_has.outputs["Value"], cn_weight.inputs[0])

        cn_mix = nodes.new("ShaderNodeMix")
        cn_mix.data_type = "VECTOR"
        cn_mix.location = (540, -640)
        links.new(cn_weight.outputs["Value"], get_socket(cn_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(final_normal_sock, get_socket(cn_mix.inputs, "A", socket_type="VECTOR"))
        links.new(cn_attr.outputs["Vector"], get_socket(cn_mix.inputs, "B", socket_type="VECTOR"))

        cn_norm = nodes.new("ShaderNodeVectorMath")
        cn_norm.operation = "NORMALIZE"
        cn_norm.location = (740, -640)
        links.new(get_socket(cn_mix.outputs, "Result", socket_type="VECTOR"), cn_norm.inputs[0])
        final_normal_sock = cn_norm.outputs["Vector"]

    links.new(final_normal_sock, bsdf.inputs["Normal"])

    # Photoreal backlit Translucent + crisp Transparent cutout shader for botanical leaf cards!
    # Wire ALL ShaderNodeMixShader inputs strictly by index: inputs[0]=Fac, inputs[1]=Shader1, inputs[2]=Shader2
    if mode == "FOLIAGE" and foliage_alpha_cutout_sock is not None:
        translucent = nodes.new("ShaderNodeBsdfTranslucent")
        translucent.location = (660, -420)
        links.new(prop_albedo_out, translucent.inputs["Color"])
        links.new(final_normal_sock, translucent.inputs["Normal"])

        leaf_mix = nodes.new("ShaderNodeMixShader")
        leaf_mix.location = (900, -140)
        leaf_mix.inputs[0].default_value = 0.30
        links.new(bsdf.outputs["BSDF"], leaf_mix.inputs[1])
        links.new(translucent.outputs["BSDF"], leaf_mix.inputs[2])

        transp = nodes.new("ShaderNodeBsdfTransparent")
        transp.location = (900, 140)

        cutout_mix = nodes.new("ShaderNodeMixShader")
        cutout_mix.location = (1120, 0)
        links.new(foliage_alpha_cutout_sock, cutout_mix.inputs[0])
        links.new(transp.outputs["BSDF"], cutout_mix.inputs[1])
        links.new(leaf_mix.outputs["Shader"], cutout_mix.inputs[2])

        out.location = (1340, 0)
        for lnk in list(out.inputs["Surface"].links):
            links.remove(lnk)
        links.new(cutout_mix.outputs["Shader"], out.inputs["Surface"])

    return mat


def build_shore_rock_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    prefix: str = "AI_Biome_Shore",
) -> bpy.types.Material:
    """Create a biome-matched wet shoreline rock material (preserving sandstone/basalt/granite/chalk hue)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    cliff_c = terrain_mat_spec.cliff_color
    wet_rock = (
        max(0.032, min(0.42, cliff_c[0] * 0.62 + 0.014)),
        max(0.032, min(0.42, cliff_c[1] * 0.62 + 0.014)),
        max(0.034, min(0.44, cliff_c[2] * 0.64 + 0.016)),
    )
    return _make_prop_shader(
        name=f"{prefix}_WetRock",
        color=wet_rock,
        accent_color=wet_rock,
        roughness=0.34 if not is_stylized else 0.55,
        mode="ROCK",
        is_stylized=is_stylized,
        top_accent=False,
        pbr_maps=pbr.get("cliff") if not is_stylized else None,
        roughness_range=(0.24, 0.46) if not is_stylized else (0.45, 0.68),
        specular_ior=0.50 if not is_stylized else 0.30,
    )


def build_twig_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a matte weathered wood/bark material for fallen twigs and dry driftwood/branches."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    weathering = get_biome_weathering_profile(groundcover_style, terrain_mat_spec)
    return _make_prop_shader(
        name=f"{prefix}_TwigWood",
        color=(0.11, 0.08, 0.055),
        accent_color=weathering["bark_base_color"],
        roughness=0.86,
        mode="BARK",
        is_stylized=is_stylized,
        top_accent=False,
        pbr_maps=pbr.get("bark") if not is_stylized else None,
        roughness_range=(0.76, 0.94),
        specular_ior=0.22,
        weathering_color=weathering["bark_base_color"],
        weathering_strength=weathering["bark_base_strength"] * 0.6,
    )


def build_dry_stone_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a matte biome-matched dry stone material (mossy in forests, frosted in snow, clean rock in desert/volcanic)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    weathering = get_biome_weathering_profile(groundcover_style, terrain_mat_spec)
    return _make_prop_shader(
        name=f"{prefix}_DryWoodlandStone",
        color=terrain_mat_spec.cliff_color,
        accent_color=weathering["stone_top_color"],
        roughness=0.86,
        mode="ROCK",
        is_stylized=is_stylized,
        top_accent=bool(weathering["stone_top_accent"]),
        pbr_maps=pbr.get("cliff") if not is_stylized else None,
        roughness_range=(0.76, 0.95),
        specular_ior=0.24,
    )


def build_grass_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a rich chlorophyll woodland grass / sedge blade cutout material (low specular glare)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    low_c = terrain_mat_spec.lowland_color
    grass_col = (
        max(0.032, min(0.18, low_c[0] * 0.72 + 0.022)),
        max(0.085, min(0.28, low_c[1] * 1.25 + 0.055)),
        max(0.012, min(0.075, low_c[2] * 0.58 + 0.008)),
    )
    return _make_prop_shader(
        name=f"{prefix}_WoodlandGrass",
        color=grass_col,
        accent_color=(0.14, 0.24, 0.04),
        roughness=0.68,
        mode="FOLIAGE",
        is_stylized=is_stylized,
        foliage_kind="grass",
        specular_ior=0.22,
    )


def build_herb_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a deep saturated broadleaf woodland herb / clover groundcover material (low specular glare)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    low_c = terrain_mat_spec.lowland_color
    herb_col = (
        max(0.022, min(0.14, low_c[0] * 0.62 + 0.016)),
        max(0.078, min(0.26, low_c[1] * 1.32 + 0.052)),
        max(0.014, min(0.082, low_c[2] * 0.62 + 0.009)),
    )
    return _make_prop_shader(
        name=f"{prefix}_WoodlandHerb",
        color=herb_col,
        accent_color=terrain_mat_spec.midland_color,
        roughness=0.66,
        mode="FOLIAGE",
        is_stylized=is_stylized,
        foliage_kind="herb",
        specular_ior=0.22,
    )


def build_groundcover_materials(
    terrain_mat_spec: TerrainMaterialSpec,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prop_layers: list[PropLayerSpec] | None = None,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    prefix: str = "AI_Biome_GC",
) -> tuple[bpy.types.Material, bpy.types.Material]:
    """Create biome-adaptive Tier 4 groundcover materials matching groundcover_style."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    pbr = downloaded_pbr or {}
    low_c = terrain_mat_spec.lowland_color

    # Rich deep chlorophyll woodland green (never washes out to chalky grey-green under direct sun!)
    lush_green = (
        max(0.020, min(0.14, low_c[0] * 0.58 + 0.014)),
        max(0.072, min(0.25, low_c[1] * 1.30 + 0.048)),
        max(0.012, min(0.075, low_c[2] * 0.55 + 0.008)),
    )

    if style_key == "AUTUMN_LEAF_LITTER":
        # Inherit autumn canopy tone but mute to earthier russet/ochre (~0.65 value) so dead floor litter contrasts with sunlit trees
        raw_leaf = (0.48, 0.14, 0.025)
        for lyr in prop_layers or []:
            if lyr.archetype == "BROADLEAF_TREE":
                raw_leaf = lyr.secondary_color
                break
        russet = (0.24, 0.11, 0.035)
        leaf_col = tuple(
            max(0.02, min(0.45, (c * 0.65) * 0.68 + r * 0.32))
            for c, r in zip(raw_leaf, russet)
        )
        primary_mat = _make_prop_shader(
            name=f"{prefix}_AutumnLitter",
            color=leaf_col,
            accent_color=(0.30, 0.14, 0.032),
            roughness=0.74,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="broadleaf",
            specular_ior=0.22,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_ForestFern",
            color=lush_green,
            accent_color=terrain_mat_spec.midland_color,
            roughness=0.70,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="fern",
            specular_ior=0.22,
        )
        return primary_mat, secondary_mat

    if style_key == "MEADOW_GRASS":
        meadow_col = (
            max(0.038, min(0.22, low_c[0] * 0.82 + 0.028)),
            max(0.095, min(0.32, low_c[1] * 1.35 + 0.062)),
            max(0.015, min(0.09, low_c[2] * 0.62 + 0.010)),
        )
        primary_mat = _make_prop_shader(
            name=f"{prefix}_MeadowGrass",
            color=meadow_col,
            accent_color=(0.18, 0.28, 0.05),
            roughness=0.68,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="grass",
            specular_ior=0.22,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_FieldStone",
            color=terrain_mat_spec.cliff_color,
            accent_color=meadow_col,
            roughness=0.86,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
            pbr_maps=pbr.get("cliff") if not is_stylized else None,
        )
        return primary_mat, secondary_mat

    if style_key == "ARID_SCRUB_PEBBLES":
        scrub_col = (0.24, 0.23, 0.13)
        primary_mat = _make_prop_shader(
            name=f"{prefix}_AridScree",
            color=terrain_mat_spec.midland_color,
            accent_color=terrain_mat_spec.cliff_color,
            roughness=0.88,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
            pbr_maps=pbr.get("cliff") if not is_stylized else None,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_AridScrub",
            color=scrub_col,
            accent_color=terrain_mat_spec.lowland_color,
            roughness=0.82,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="grass",
        )
        return primary_mat, secondary_mat

    if style_key == "SNOW_ICE_SHARDS":
        primary_mat = _make_prop_shader(
            name=f"{prefix}_IceShards",
            color=(0.74, 0.84, 0.94),
            accent_color=(0.88, 0.92, 0.98),
            roughness=0.18,
            mode="CRYSTAL",
            is_stylized=is_stylized,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_FrostScree",
            color=terrain_mat_spec.cliff_color,
            accent_color=terrain_mat_spec.peak_color,
            roughness=0.78,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=True,
        )
        return primary_mat, secondary_mat

    if style_key == "VOLCANIC_RUBBLE":
        volc_col = (0.045, 0.045, 0.05)
        primary_mat = _make_prop_shader(
            name=f"{prefix}_BasaltRubble",
            color=volc_col,
            accent_color=(0.10, 0.09, 0.09),
            roughness=0.82,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
            pbr_maps=pbr.get("cliff") if not is_stylized else None,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_AshScree",
            color=(0.08, 0.075, 0.075),
            accent_color=volc_col,
            roughness=0.90,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
        )
        return primary_mat, secondary_mat

    # Default: FOREST_MOSS_FERNS
    grass_mat = _make_prop_shader(
        name=f"{prefix}_ForestFern",
        color=lush_green,
        accent_color=terrain_mat_spec.midland_color,
        roughness=0.70,
        mode="FOLIAGE",
        is_stylized=is_stylized,
        foliage_kind="fern",
        specular_ior=0.22,
    )
    stone_mat = _make_prop_shader(
        name=f"{prefix}_WoodlandStone",
        color=terrain_mat_spec.cliff_color,
        accent_color=lush_green,
        roughness=0.86,
        mode="ROCK",
        is_stylized=is_stylized,
        top_accent=True,
        pbr_maps=pbr.get("cliff") if not is_stylized else None,
    )
    return grass_mat, stone_mat


def build_distant_horizon_material(
    terrain_mat_spec: TerrainMaterialSpec,
    terrain_size: float,
    atmosphere: AtmosphereSpec | None = None,
    prop_layers: list[PropLayerSpec] | None = None,
    style_mode: str = "PHOTOREAL",
    height_scale: float = 30.0,
    name: str = "AI_Biome_Distant_Horizon_Mat",
) -> bpy.types.Material:
    """Lightweight forested mountain-range shader with canopy mottling and ShaderNodeCameraData aerial perspective."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    atmo = atmosphere or AtmosphereSpec()
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (1320, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (980, 0)
    bsdf.inputs["Roughness"].default_value = 0.92
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.14
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    geom = nodes.new("ShaderNodeNewGeometry")
    geom.location = (-1080, 200)

    sep_n = nodes.new("ShaderNodeSeparateXYZ")
    sep_n.location = (-840, 340)
    links.new(geom.outputs["Normal"], sep_n.inputs["Vector"])

    sep_p = nodes.new("ShaderNodeSeparateXYZ")
    sep_p.location = (-840, 120)
    links.new(geom.outputs["Position"], sep_p.inputs["Vector"])

    # Collect live canopy tree colors ONLY when BROADLEAF_TREE or CONIFER_TREE layers exist;
    # treeless biomes (deserts, volcanic calderas, alpine glaciers, coastal cliffs) shade purely from terrain palette!
    canopy_cols = [
        lyr.secondary_color
        for lyr in (prop_layers or [])
        if lyr.archetype in {"BROADLEAF_TREE", "CONIFER_TREE"}
    ]
    has_live_trees = bool(canopy_cols)

    # Multi-scale procedural geological / canopy mottling noise
    mottle_macro = nodes.new("ShaderNodeTexNoise")
    mottle_macro.location = (-840, -120)
    mottle_macro.inputs["Scale"].default_value = 0.018
    mottle_macro.inputs["Detail"].default_value = 6.0
    mottle_macro.inputs["Roughness"].default_value = 0.62
    links.new(geom.outputs["Position"], mottle_macro.inputs["Vector"])

    mottle_fine = nodes.new("ShaderNodeTexNoise")
    mottle_fine.location = (-840, -380)
    mottle_fine.inputs["Scale"].default_value = 0.11
    mottle_fine.inputs["Detail"].default_value = 8.0
    mottle_fine.inputs["Roughness"].default_value = 0.72
    links.new(geom.outputs["Position"], mottle_fine.inputs["Vector"])

    if has_live_trees:
        canopy_a = canopy_cols[0]
        canopy_b = canopy_cols[1] if len(canopy_cols) > 1 else tuple(max(0.02, c * 0.62) for c in canopy_a)
        # Slightly darken distant canopy albedo for realistic tree-shadow depth at 300-1500m
        forest_a = tuple(max(0.015, c * 0.58) for c in canopy_a)
        forest_b = tuple(max(0.015, c * 0.52) for c in canopy_b)

        canopy_mix = nodes.new("ShaderNodeMix")
        canopy_mix.data_type = "RGBA"
        canopy_mix.location = (-460, -140)
        links.new(mottle_macro.outputs["Fac"], get_socket(canopy_mix.inputs, "Factor", socket_type="VALUE"))
        get_socket(canopy_mix.inputs, "A", socket_type="RGBA").default_value = rgba(forest_a)
        get_socket(canopy_mix.inputs, "B", socket_type="RGBA").default_value = rgba(forest_b)

        # Blend woodland floor / midland with forested canopy mottling
        slope_base = nodes.new("ShaderNodeMix")
        slope_base.data_type = "RGBA"
        slope_base.location = (-220, 40)
        get_socket(slope_base.inputs, "Factor", socket_type="VALUE").default_value = 0.72
        get_socket(slope_base.inputs, "A", socket_type="RGBA").default_value = rgba(terrain_mat_spec.midland_color)
        links.new(get_socket(canopy_mix.outputs, "Result", socket_type="RGBA"), get_socket(slope_base.inputs, "B", socket_type="RGBA"))
    else:
        # Pure terrain-palette lowland/midland blend (no darkened forest canopy mottling on deserts/volcanoes/ice!)
        slope_base = nodes.new("ShaderNodeMix")
        slope_base.data_type = "RGBA"
        slope_base.location = (-220, 40)
        links.new(mottle_macro.outputs["Fac"], get_socket(slope_base.inputs, "Factor", socket_type="VALUE"))
        get_socket(slope_base.inputs, "A", socket_type="RGBA").default_value = rgba(terrain_mat_spec.lowland_color)
        get_socket(slope_base.inputs, "B", socket_type="RGBA").default_value = rgba(terrain_mat_spec.midland_color)

    # Steep exposed cliff rock mask from Normal.Z
    cliff_mask = nodes.new("ShaderNodeMapRange")
    cliff_mask.location = (-480, 320)
    cliff_mask.clamp = True
    cliff_mask.interpolation_type = "SMOOTHSTEP"
    cliff_mask.inputs["From Min"].default_value = max(0.35, terrain_mat_spec.cliff_slope_threshold - 0.14)
    cliff_mask.inputs["From Max"].default_value = min(0.92, terrain_mat_spec.cliff_slope_threshold + 0.08)
    cliff_mask.inputs["To Min"].default_value = 1.0
    cliff_mask.inputs["To Max"].default_value = 0.0
    links.new(sep_n.outputs["Z"], cliff_mask.inputs["Value"])

    rock_mix = nodes.new("ShaderNodeMix")
    rock_mix.data_type = "RGBA"
    rock_mix.location = (40, 120)
    links.new(cliff_mask.outputs["Result"], get_socket(rock_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(slope_base.outputs, "Result", socket_type="RGBA"), get_socket(rock_mix.inputs, "A", socket_type="RGBA"))
    get_socket(rock_mix.inputs, "B", socket_type="RGBA").default_value = rgba(terrain_mat_spec.cliff_color)

    # Elevation-scaled crest tint (adapts dynamically to low-relief plains vs tall alpine mountains!)
    hs = max(8.0, float(height_scale))
    crest_lo = hs * max(0.95, terrain_mat_spec.peak_height_ratio * 1.85)
    crest_hi = max(crest_lo + hs * 2.2, hs * 4.8)
    crest_map = nodes.new("ShaderNodeMapRange")
    crest_map.location = (-480, 120)
    crest_map.clamp = True
    crest_map.interpolation_type = "SMOOTHSTEP"
    crest_map.inputs["From Min"].default_value = crest_lo
    crest_map.inputs["From Max"].default_value = crest_hi
    crest_map.inputs["To Min"].default_value = 0.0
    crest_map.inputs["To Max"].default_value = 0.45
    links.new(sep_p.outputs["Z"], crest_map.inputs["Value"])

    crest_mix = nodes.new("ShaderNodeMix")
    crest_mix.data_type = "RGBA"
    crest_mix.location = (280, 120)
    links.new(crest_map.outputs["Result"], get_socket(crest_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(rock_mix.outputs, "Result", socket_type="RGBA"), get_socket(crest_mix.inputs, "A", socket_type="RGBA"))
    get_socket(crest_mix.inputs, "B", socket_type="RGBA").default_value = rgba(terrain_mat_spec.peak_color)

    # Distance-driven Aerial Perspective via ShaderNodeCameraData -> View Z Depth (0.6*size .. 4.5*size)
    cam_data = nodes.new("ShaderNodeCameraData")
    cam_data.location = (-220, -440)

    aerial_map = nodes.new("ShaderNodeMapRange")
    aerial_map.location = (40, -440)
    aerial_map.clamp = True
    aerial_map.interpolation_type = "SMOOTHSTEP"
    aerial_map.inputs["From Min"].default_value = max(60.0, float(terrain_size) * 0.6)
    aerial_map.inputs["From Max"].default_value = max(350.0, float(terrain_size) * 4.5)
    aerial_map.inputs["To Min"].default_value = 0.0
    aerial_map.inputs["To Max"].default_value = 0.84 if not is_stylized else 0.72
    links.new(cam_data.outputs["View Z Depth"], aerial_map.inputs["Value"])

    # Atmospheric horizon haze color derived from fog_color + sky_tint
    haze_col = tuple(
        min(1.0, max(0.06, fc * 0.70 + st * 0.30))
        for fc, st in zip(atmo.fog_color, atmo.sky_tint)
    )
    aerial_mix = nodes.new("ShaderNodeMix")
    aerial_mix.data_type = "RGBA"
    aerial_mix.location = (620, 120)
    links.new(aerial_map.outputs["Result"], get_socket(aerial_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(crest_mix.outputs, "Result", socket_type="RGBA"), get_socket(aerial_mix.inputs, "A", socket_type="RGBA"))
    get_socket(aerial_mix.inputs, "B", socket_type="RGBA").default_value = rgba(haze_col)
    links.new(get_socket(aerial_mix.outputs, "Result", socket_type="RGBA"), bsdf.inputs["Base Color"])

    # Gentle atmospheric emission lift on farthest mountain ridges so they dissolve softly into the horizon sky
    if "Emission Color" in bsdf.inputs and "Emission Strength" in bsdf.inputs:
        bsdf.inputs["Emission Color"].default_value = rgba(haze_col)
        em_scale = nodes.new("ShaderNodeMath")
        em_scale.operation = "MULTIPLY"
        em_scale.location = (620, -240)
        em_scale.inputs[1].default_value = 0.12
        links.new(aerial_map.outputs["Result"], em_scale.inputs[0])
        links.new(em_scale.outputs["Value"], bsdf.inputs["Emission Strength"])

    # Crisp macro canopy & geological ridge bump for raking distant sunlight
    bump = nodes.new("ShaderNodeBump")
    bump.location = (620, -480)
    bump.inputs["Strength"].default_value = 0.55 if not is_stylized else 0.25
    bump.inputs["Distance"].default_value = 1.6
    links.new(mottle_fine.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def build_surface_plane_material(
    atmo: AtmosphereSpec,
    style_mode: str = "PHOTOREAL",
    name: str = "AI_Biome_Surface_Mat",
) -> bpy.types.Material:
    """Create physically transmissive water (Transmission=1 + Volume Absorption + fine wind ripples), lava, or ice."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (840, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (460, 80)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-740, 0)

    noise = nodes.new("ShaderNodeTexNoise")
    noise.location = (-440, 40)
    links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])

    if atmo.water_type == "LAVA":
        noise.inputs["Scale"].default_value = 0.16
        noise.inputs["Detail"].default_value = 8.0
        noise.inputs["Roughness"].default_value = 0.65
        noise.inputs["Distortion"].default_value = 1.1

        crust_mask = nodes.new("ShaderNodeMapRange")
        crust_mask.location = (-120, 140)
        crust_mask.clamp = True
        crust_mask.inputs["From Min"].default_value = 0.40
        crust_mask.inputs["From Max"].default_value = 0.65
        links.new(noise.outputs["Fac"], crust_mask.inputs["Value"])

        bsdf.inputs["Base Color"].default_value = (0.03, 0.025, 0.025, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.72
        if "Emission Color" in bsdf.inputs:
            hot_col = nodes.new("ShaderNodeMix")
            hot_col.data_type = "RGBA"
            hot_col.location = (160, 180)
            get_socket(hot_col.inputs, "A", socket_type="RGBA").default_value = rgba(atmo.water_color)
            get_socket(hot_col.inputs, "B", socket_type="RGBA").default_value = (1.0, 0.78, 0.18, 1.0)
            links.new(crust_mask.outputs["Result"], get_socket(hot_col.inputs, "Factor", socket_type="VALUE"))
            links.new(get_socket(hot_col.outputs, "Result", socket_type="RGBA"), bsdf.inputs["Emission Color"])
        if "Emission Strength" in bsdf.inputs:
            em_mul = nodes.new("ShaderNodeMath")
            em_mul.operation = "MULTIPLY"
            em_mul.location = (160, -20)
            em_mul.inputs[1].default_value = 11.0
            links.new(crust_mask.outputs["Result"], em_mul.inputs[0])
            links.new(em_mul.outputs["Value"], bsdf.inputs["Emission Strength"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (160, -220)
        bump.inputs["Strength"].default_value = 0.48
        links.new(noise.outputs["Fac"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    elif atmo.water_type == "ICE":
        noise.inputs["Scale"].default_value = 0.35
        noise.inputs["Detail"].default_value = 8.0
        noise.inputs["Roughness"].default_value = 0.55

        vor = nodes.new("ShaderNodeTexVoronoi")
        vor.location = (-440, -240)
        set_enum_safe(vor, "feature", ("DISTANCE_TO_EDGE",))
        vor.inputs["Scale"].default_value = 0.65
        links.new(tex_coord.outputs["Object"], vor.inputs["Vector"])

        bsdf.inputs["Base Color"].default_value = rgba(atmo.water_color)
        bsdf.inputs["IOR"].default_value = 1.31
        if "Transmission Weight" in bsdf.inputs:
            bsdf.inputs["Transmission Weight"].default_value = 0.55 if not is_stylized else 0.25
        if "Coat Weight" in bsdf.inputs:
            bsdf.inputs["Coat Weight"].default_value = 0.6

        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.location = (80, 40)
        rough_map.inputs["To Min"].default_value = 0.06
        rough_map.inputs["To Max"].default_value = 0.30
        links.new(noise.outputs["Fac"], rough_map.inputs["Value"])
        links.new(rough_map.outputs["Result"], bsdf.inputs["Roughness"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (140, -220)
        bump.inputs["Strength"].default_value = 0.16 if not is_stylized else 0.08
        links.new(vor.outputs["Distance"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    else:
        # Physically transmissive Cycles water with realistic world-meter wavelengths & directional wind stretch:
        # - Medium wind swells (Scale ~1.4) + crisp fine wind ripples (Scale ~7.2) with anisotropic XY stretch
        # - Light Path -> Is Shadow Ray -> Transparent BSDF bypass so sunlight illuminates shallow beds & submerged rocks
        # - Natural murky-depth Volume Absorption (Density ~0.26) paired with solidified watertight slab
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-960, -180)

        wind_map = nodes.new("ShaderNodeMapping")
        wind_map.location = (-720, -180)
        wind_map.inputs["Scale"].default_value = (1.0, 2.4, 1.0)
        links.new(geom.outputs["Position"], wind_map.inputs["Vector"])

        # Medium directional wind swells (world-meter wavelength ~0.7m)
        noise.inputs["Scale"].default_value = 1.4 if not is_stylized else 0.9
        noise.inputs["Detail"].default_value = 5.0
        noise.inputs["Roughness"].default_value = 0.50
        links.new(wind_map.outputs["Vector"], noise.inputs["Vector"])

        # Crisp fine wind ripples (world-meter wavelength ~0.14m so reflections sparkle instead of aliasing!)
        fine_ripple = nodes.new("ShaderNodeTexNoise")
        fine_ripple.location = (-440, -260)
        fine_ripple.inputs["Scale"].default_value = 7.2 if not is_stylized else 3.2
        fine_ripple.inputs["Detail"].default_value = 6.0
        fine_ripple.inputs["Roughness"].default_value = 0.56
        links.new(wind_map.outputs["Vector"], fine_ripple.inputs["Vector"])

        fine_bump = nodes.new("ShaderNodeBump")
        fine_bump.location = (-40, -260)
        fine_bump.inputs["Strength"].default_value = 0.135 if not is_stylized else 0.045
        fine_bump.inputs["Distance"].default_value = 0.035
        links.new(fine_ripple.outputs["Fac"], fine_bump.inputs["Height"])

        swell_bump = nodes.new("ShaderNodeBump")
        swell_bump.location = (200, -180)
        swell_bump.inputs["Strength"].default_value = 0.105 if not is_stylized else 0.052
        swell_bump.inputs["Distance"].default_value = 0.09
        links.new(noise.outputs["Fac"], swell_bump.inputs["Height"])
        links.new(fine_bump.outputs["Normal"], swell_bump.inputs["Normal"])
        links.new(swell_bump.outputs["Normal"], bsdf.inputs["Normal"])

        if not is_stylized:
            bsdf.inputs["Base Color"].default_value = (0.96, 0.995, 0.995, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.020
            bsdf.inputs["IOR"].default_value = 1.333
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 1.0

            # Cycles shadow-ray bypass: let direct sunlight illuminate shallow beds & submerged shoreline rocks!
            light_path = nodes.new("ShaderNodeLightPath")
            light_path.location = (460, 320)

            water_transp = nodes.new("ShaderNodeBsdfTransparent")
            water_transp.location = (460, -120)
            water_transp.inputs["Color"].default_value = (0.92, 0.96, 0.96, 1.0)

            shadow_mix = nodes.new("ShaderNodeMixShader")
            shadow_mix.location = (740, 80)
            links.new(light_path.outputs["Is Shadow Ray"], shadow_mix.inputs[0])
            links.new(bsdf.outputs["BSDF"], shadow_mix.inputs[1])
            links.new(water_transp.outputs["BSDF"], shadow_mix.inputs[2])

            out.location = (980, 80)
            for lnk in list(out.inputs["Surface"].links):
                links.remove(lnk)
            links.new(shadow_mix.outputs["Shader"], out.inputs["Surface"])

            # Clear cool-green/teal low-density absorption: shallow submerged stones stay crisp, deep water tints cleanly
            vol_abs = nodes.new("ShaderNodeVolumeAbsorption")
            vol_abs.location = (640, -280)
            wc = atmo.water_color
            abs_col = (
                max(0.32, min(0.86, wc[0] * 1.8 + 0.28)),
                max(0.52, min(0.92, wc[1] * 1.9 + 0.40)),
                max(0.54, min(0.94, wc[2] * 1.9 + 0.42)),
            )
            vol_abs.inputs["Color"].default_value = rgba(abs_col)
            vol_abs.inputs["Density"].default_value = 0.26
            links.new(vol_abs.outputs["Volume"], out.inputs["Volume"])
        else:
            water_col = tuple(min(1.0, c * 1.45) for c in atmo.water_color)
            bsdf.inputs["Base Color"].default_value = rgba(water_col)
            bsdf.inputs["Roughness"].default_value = 0.06
            bsdf.inputs["IOR"].default_value = 1.333
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 0.65

    return mat


def calibrate_imported_scan_materials(
    objects: list[bpy.types.Object],
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    is_wet_shore: bool = False,
) -> int:
    """Ground imported Poly Haven 3D scan materials (Non-Color maps, matte/wet roughness clamp, subtle palette harmony)."""
    calibrated = 0
    seen_mats: set[int] = set()
    r_lo, r_hi = (0.24, 0.48) if is_wet_shore else (0.68, 0.95)
    spec_val = 0.50 if is_wet_shore else 0.26
    tint_col = None
    if terrain_mat_spec is not None:
        base_t = terrain_mat_spec.cliff_color if is_wet_shore else terrain_mat_spec.midland_color
        tint_col = tuple(max(0.08, min(0.95, c * 0.65 + 0.35)) for c in base_t)

    for obj in objects:
        mesh = getattr(obj, "data", None)
        for mat in getattr(mesh, "materials", ()) or ():
            if mat is None or id(mat) in seen_mats:
                continue
            seen_mats.add(id(mat))
            tree = getattr(mat, "node_tree", None)
            if tree is None:
                continue
            nodes = tree.nodes
            links = tree.links

            # 1. Guarantee Non-Color colorspace on normal/roughness/bump/displacement image nodes
            for nd in nodes:
                if nd.type == "TEX_IMAGE" and getattr(nd, "image", None) is not None:
                    img_name = (nd.image.name or "").lower()
                    if any(tok in img_name for tok in ("nor", "rough", "arm", "disp", "bump", "ao", "metal")):
                        try:
                            nd.image.colorspace_settings.name = "Non-Color"
                        except Exception:
                            pass

            # 2. Ground roughness, Specular IOR Level, and subtle albedo harmonization on Principled BSDFs
            for bsdf in nodes:
                if bsdf.type != "BSDF_PRINCIPLED":
                    continue
                if "Specular IOR Level" in bsdf.inputs:
                    bsdf.inputs["Specular IOR Level"].default_value = spec_val

                rough_in = bsdf.inputs.get("Roughness")
                if rough_in is not None:
                    if rough_in.is_linked:
                        src_sock = rough_in.links[0].from_socket
                        if getattr(src_sock.node, "label", "") != "AI_Scan_RoughClamp":
                            rmap = nodes.new("ShaderNodeMapRange")
                            rmap.label = "AI_Scan_RoughClamp"
                            rmap.clamp = True
                            rmap.location = (bsdf.location.x - 220, bsdf.location.y - 180)
                            rmap.inputs["From Min"].default_value = 0.0
                            rmap.inputs["From Max"].default_value = 1.0
                            rmap.inputs["To Min"].default_value = r_lo
                            rmap.inputs["To Max"].default_value = r_hi
                            for lnk in list(rough_in.links):
                                links.remove(lnk)
                            links.new(src_sock, rmap.inputs["Value"])
                            links.new(rmap.outputs["Result"], rough_in)
                    else:
                        rough_in.default_value = max(r_lo, min(r_hi, float(rough_in.default_value)))

                base_in = bsdf.inputs.get("Base Color")
                if tint_col is not None and base_in is not None and base_in.is_linked:
                    src_col = base_in.links[0].from_socket
                    if getattr(src_col.node, "label", "") != "AI_Scan_AlbedoHarmony":
                        hmix = nodes.new("ShaderNodeMix")
                        hmix.label = "AI_Scan_AlbedoHarmony"
                        hmix.data_type = "RGBA"
                        hmix.blend_type = "MULTIPLY"
                        hmix.location = (bsdf.location.x - 220, bsdf.location.y + 120)
                        get_socket(hmix.inputs, "Factor", socket_type="VALUE").default_value = 0.20 if not is_wet_shore else 0.35
                        get_socket(hmix.inputs, "B", socket_type="RGBA").default_value = rgba(tint_col)
                        for lnk in list(base_in.links):
                            links.remove(lnk)
                        links.new(src_col, get_socket(hmix.inputs, "A", socket_type="RGBA"))
                        links.new(get_socket(hmix.outputs, "Result", socket_type="RGBA"), base_in)

                calibrated += 1

    return calibrated

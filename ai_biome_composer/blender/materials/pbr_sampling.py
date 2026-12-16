"""PBR image caching and dual-scale triplanar box / continuous UV shader sampling."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import bpy

from ..node_graph import get_socket, rgba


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
    """Create a triplanar (BOX-projected) real PBR sample with optional 3-scale anti-tiling."""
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
        warp_noise.location = (x_base - 980, y_base - 120)
        warp_noise.inputs["Scale"].default_value = 0.09
        warp_noise.inputs["Detail"].default_value = 3.0
        links.new(pos_sock, warp_noise.inputs["Vector"])

        warp_mix = nodes.new("ShaderNodeMix")
        warp_mix.data_type = "VECTOR"
        warp_mix.location = (x_base - 780, y_base)
        get_socket(warp_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.015
        links.new(pos_sock, get_socket(warp_mix.inputs, "A", socket_type="VECTOR"))
        links.new(warp_noise.outputs["Color"], get_socket(warp_mix.inputs, "B", socket_type="VECTOR"))
        sample_coord_sock = get_socket(warp_mix.outputs, "Result", socket_type="VECTOR")

    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (x_base - 560, y_base)
    mapping.inputs["Scale"].default_value = (scale_val, scale_val, scale_val)
    links.new(sample_coord_sock, mapping.inputs["Vector"])

    # Crisp 3-angle anti-tiling blend at near-1.0x texel density (1.0x, rotated 0.83x @ ~38 deg, rotated 1.17x @ ~74 deg)
    # Eliminates repeating grids on large open terrain WITHOUT stretching/blurring PBR detail into clay!
    mapping_b = None
    mapping_c = None
    blend_fac = None
    macro_blend_fac = None
    if dual_scale:
        scale_b = scale_val * 0.83
        mapping_b = nodes.new("ShaderNodeMapping")
        mapping_b.location = (x_base - 560, y_base - 220)
        mapping_b.inputs["Location"].default_value = (17.3, -29.1, 11.7)
        mapping_b.inputs["Rotation"].default_value = (0.0, 0.0, 0.663)  # ~38 deg anti-stripe rotation
        mapping_b.inputs["Scale"].default_value = (scale_b, scale_b, scale_b)
        links.new(sample_coord_sock, mapping_b.inputs["Vector"])

        scale_c = scale_val * 1.17
        mapping_c = nodes.new("ShaderNodeMapping")
        mapping_c.location = (x_base - 560, y_base - 440)
        mapping_c.inputs["Location"].default_value = (-43.7, 31.9, -19.3)
        mapping_c.inputs["Rotation"].default_value = (0.0, 0.0, 1.292)  # ~74 deg anti-stripe rotation
        mapping_c.inputs["Scale"].default_value = (scale_c, scale_c, scale_c)
        links.new(sample_coord_sock, mapping_c.inputs["Vector"])

        tile_noise = nodes.new("ShaderNodeTexNoise")
        tile_noise.location = (x_base - 560, y_base - 660)
        tile_noise.inputs["Scale"].default_value = 0.055
        tile_noise.inputs["Detail"].default_value = 4.0
        tile_noise.inputs["Roughness"].default_value = 0.58
        links.new(pos_sock, tile_noise.inputs["Vector"])

        tile_map = nodes.new("ShaderNodeMapRange")
        tile_map.location = (x_base - 380, y_base - 660)
        tile_map.clamp = True
        tile_map.interpolation_type = "SMOOTHSTEP"
        tile_map.inputs["From Min"].default_value = 0.34
        tile_map.inputs["From Max"].default_value = 0.66
        tile_map.inputs["To Min"].default_value = 0.0
        tile_map.inputs["To Max"].default_value = 1.0
        links.new(tile_noise.outputs["Fac"], tile_map.inputs["Value"])
        blend_fac = tile_map.outputs["Result"]

        macro_tile_noise = nodes.new("ShaderNodeTexNoise")
        macro_tile_noise.location = (x_base - 560, y_base - 880)
        macro_tile_noise.inputs["Scale"].default_value = 0.024
        macro_tile_noise.inputs["Detail"].default_value = 4.0
        macro_tile_noise.inputs["Roughness"].default_value = 0.58
        links.new(pos_sock, macro_tile_noise.inputs["Vector"])

        macro_tile_map = nodes.new("ShaderNodeMapRange")
        macro_tile_map.location = (x_base - 380, y_base - 880)
        macro_tile_map.clamp = True
        macro_tile_map.interpolation_type = "SMOOTHSTEP"
        macro_tile_map.inputs["From Min"].default_value = 0.35
        macro_tile_map.inputs["From Max"].default_value = 0.65
        macro_tile_map.inputs["To Min"].default_value = 0.0
        macro_tile_map.inputs["To Max"].default_value = 0.85
        links.new(macro_tile_noise.outputs["Fac"], macro_tile_map.inputs["Value"])
        macro_blend_fac = macro_tile_map.outputs["Result"]

    def _sample_box(img, loc_y: float, include_macro: bool = True, crisp_only: bool = False):
        n1 = nodes.new("ShaderNodeTexImage")
        n1.image = img
        n1.projection = "BOX"
        n1.projection_blend = 0.28
        n1.location = (x_base - 280, loc_y)
        links.new(mapping.outputs["Vector"], n1.inputs["Vector"])
        if crisp_only or not dual_scale or mapping_b is None or blend_fac is None:
            return n1.outputs["Color"]
        n2 = nodes.new("ShaderNodeTexImage")
        n2.image = img
        n2.projection = "BOX"
        n2.projection_blend = 0.28
        n2.location = (x_base - 280, loc_y - 110)
        links.new(mapping_b.outputs["Vector"], n2.inputs["Vector"])
        bmix = nodes.new("ShaderNodeMix")
        bmix.data_type = "RGBA"
        bmix.location = (x_base - 110, loc_y - 40)
        links.new(blend_fac, get_socket(bmix.inputs, "Factor", socket_type="VALUE"))
        links.new(n1.outputs["Color"], get_socket(bmix.inputs, "A", socket_type="RGBA"))
        links.new(n2.outputs["Color"], get_socket(bmix.inputs, "B", socket_type="RGBA"))
        ab_out = get_socket(bmix.outputs, "Result", socket_type="RGBA")
        if not include_macro or mapping_c is None or macro_blend_fac is None:
            return ab_out
        n3 = nodes.new("ShaderNodeTexImage")
        n3.image = img
        n3.projection = "BOX"
        n3.projection_blend = 0.32
        n3.location = (x_base - 280, loc_y - 220)
        links.new(mapping_c.outputs["Vector"], n3.inputs["Vector"])
        cmix = nodes.new("ShaderNodeMix")
        cmix.data_type = "RGBA"
        cmix.location = (x_base + 20, loc_y - 80)
        links.new(macro_blend_fac, get_socket(cmix.inputs, "Factor", socket_type="VALUE"))
        links.new(ab_out, get_socket(cmix.inputs, "A", socket_type="RGBA"))
        links.new(n3.outputs["Color"], get_socket(cmix.inputs, "B", socket_type="RGBA"))
        return get_socket(cmix.outputs, "Result", socket_type="RGBA")

    diff_out = _sample_box(diff_img, y_base + 160, include_macro=True)

    if tint_strength > 0.01:
        tint_lum = 0.2126 * float(tint_color[0]) + 0.7152 * float(tint_color[1]) + 0.0722 * float(tint_color[2])
        if tint_lum < 0.08:
            # Preserve true dark volcanic / black-sand / obsidian linear albedos (0.015..0.05) without lifting to tan!
            dark_hsv = nodes.new("ShaderNodeHueSaturation")
            dark_hsv.location = (x_base + 40, y_base + 160)
            dark_hsv.inputs["Saturation"].default_value = 0.22
            dark_hsv.inputs["Value"].default_value = 0.42
            links.new(diff_out, dark_hsv.inputs["Color"])

            tint_mix = nodes.new("ShaderNodeMix")
            tint_mix.data_type = "RGBA"
            tint_mix.blend_type = "MULTIPLY"
            tint_mix.location = (x_base + 200, y_base + 160)
            get_socket(tint_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.90
            links.new(dark_hsv.outputs["Color"], get_socket(tint_mix.inputs, "A", socket_type="RGBA"))
            dark_target = tuple(max(0.015, min(0.18, c * 2.2 + 0.015)) for c in tint_color)
            get_socket(tint_mix.inputs, "B", socket_type="RGBA").default_value = rgba(dark_target)
            color_sock = get_socket(tint_mix.outputs, "Result", socket_type="RGBA")
        else:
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

    # Roughness (strict Non-Color; uses crisp 3-angle anti-tiling so roughness never tiles!)
    rough_sock = None
    rough_img = _load_image_cached(pbr_maps.get("roughness"), colorspace="Non-Color")
    if rough_img is not None:
        r_out = _sample_box(rough_img, y_base - 100, include_macro=True)
        if pbr_maps.get("is_arm_packed"):
            sep_arm = nodes.new("ShaderNodeSeparateColor")
            sep_arm.location = (x_base + 140, y_base - 100)
            links.new(r_out, sep_arm.inputs["Color"])
            rough_sock = sep_arm.outputs["Green"]
        else:
            rough_sock = r_out

    # OpenGL Normal Map (strict Non-Color; keep crisp_only=True so rotated normal vectors never cancel out!)
    normal_col_sock = None
    if use_normal_map and pbr_maps.get("normal"):
        nor_img = _load_image_cached(pbr_maps.get("normal"), colorspace="Non-Color")
        if nor_img is not None:
            normal_col_sock = _sample_box(nor_img, y_base - 360, include_macro=False, crisp_only=True)

    # Displacement / micro-bump height (strict Non-Color; crisp 3-angle anti-tiling prevents visible bump grid!)
    bump_sock = None
    disp_img = _load_image_cached(pbr_maps.get("displacement"), colorspace="Non-Color")
    if disp_img is not None:
        bump_sock = _sample_box(disp_img, y_base - 620, include_macro=True)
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


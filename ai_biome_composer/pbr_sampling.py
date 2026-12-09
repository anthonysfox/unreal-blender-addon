"""PBR image caching, dual-scale triplanar box/UV sampling, and imported 3D scan material calibration."""

from __future__ import annotations

from pathlib import Path

import bpy

from .node_utils import get_socket, logger, rgba, set_enum_safe
from .schema import TerrainMaterialSpec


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

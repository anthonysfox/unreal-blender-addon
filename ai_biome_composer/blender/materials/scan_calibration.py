"""Imported Poly Haven 3D photogrammetry scan material calibration (Non-Color, roughness clamp, albedo harmony)."""

from __future__ import annotations

import bpy

from ...core.schema import TerrainMaterialSpec
from ..node_graph import get_socket, rgba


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

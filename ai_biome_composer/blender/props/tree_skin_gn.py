"""Blender 5.0-5.3+ Curve datablock, botanical sprig prototype, and AI_Tree_Skin_GN modifier."""

from __future__ import annotations

from typing import Any

import bmesh
import bpy
from mathutils import Matrix, Vector

from ...core.tree_skeleton import TreeSkeleton, generate_tree_skeleton, normalize_age_class, tree_age_root_flare
from ..node_graph import (
    add_interface_socket,
    get_socket,
    link_object_exclusively,
    set_enum_safe,
    set_modifier_input,
)


# ---------------------------------------------------------------------------
# Blender 5.0 Curve Datablock + Reusable Sprig Mesh + AI_Tree_Skin_GN
# ---------------------------------------------------------------------------

def _get_or_create_sprig_prototype(
    foliage_kind: str,
    collection: "bpy.types.Collection",
    is_stylized: bool = False,
) -> "bpy.types.Object":
    """Create or reuse a compact 3D crossed 2-quad botanical sprig mesh carrying clean 'leaf_uv'."""
    tag = "Stylized" if is_stylized else foliage_kind.title()
    obj_name = f"AI_Tree_Sprig_Proto_{tag}"
    existing = bpy.data.objects.get(obj_name)
    if existing is not None:
        return existing

    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.get("leaf_uv") or bm.loops.layers.uv.new("leaf_uv")

    if is_stylized:
        res = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=0.45)
        for v in res["verts"]:
            v.co.z *= 0.78
    else:
        # 3D crossed 2-quad cupped botanical sprig (rich volume from every viewing angle!)
        length = 0.56
        width = 0.48
        cup = 0.08
        for idx, roll in enumerate((-0.44, 0.48)):
            pitch = -0.14 if idx == 0 else 0.16
            yaw = -0.18 if idx == 0 else 0.22
            rot = (
                Matrix.Rotation(yaw, 3, "Z")
                @ Matrix.Rotation(pitch, 3, "Y")
                @ Matrix.Rotation(roll, 3, "X")
            )
            half_w = width * 0.5
            pts_local = (
                Vector((0.0, -half_w * 0.72, 0.0)),
                Vector((0.0, half_w * 0.72, 0.0)),
                Vector((length * 0.52, -half_w, cup)),
                Vector((length * 0.52, half_w, cup)),
                Vector((length, -half_w * 0.80, -cup * 0.45)),
                Vector((length, half_w * 0.80, -cup * 0.45)),
            )
            verts = [bm.verts.new(rot @ p) for p in pts_local]
            uv_coords = (
                (0.0, 0.0),
                (1.0, 0.0),
                (0.0, 0.52),
                (1.0, 0.52),
                (0.0, 1.0),
                (1.0, 1.0),
            )
            for quad_idx in ((0, 1, 3, 2), (2, 3, 5, 4)):
                try:
                    face = bm.faces.new([verts[k] for k in quad_idx])
                    face.material_index = 0
                    for loop, k in zip(face.loops, quad_idx):
                        loop[uv_layer].uv = uv_coords[k]
                except ValueError:
                    pass

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(f"{obj_name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    for poly in mesh.polygons:
        poly.use_smooth = True
    mesh.update()

    obj = bpy.data.objects.new(obj_name, mesh)
    link_object_exclusively(obj, collection)
    return obj


def create_tree_skin_node_group(
    sprig_obj: "bpy.types.Object | None" = None,
    group_name: str = "AI_Tree_Skin_GN",
) -> "bpy.types.NodeTree":
    """Build reusable non-destructive Blender 5.0 Geometry Nodes tree skinner + foliage + canopy normal transfer."""
    existing = bpy.data.node_groups.get(group_name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    ng = bpy.data.node_groups.new(name=group_name, type="GeometryNodeTree")
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True

    # Exposed live modifier sliders
    add_interface_socket(ng, "Geometry", "INPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Geometry", "OUTPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Bark Thickness", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.4, max_value=2.0)
    add_interface_socket(ng, "Root Flare", "INPUT", "NodeSocketFloat", default_value=1.68, min_value=1.0, max_value=3.0)
    add_interface_socket(ng, "Bark Roughness Disp", "INPUT", "NodeSocketFloat", default_value=0.035, min_value=0.0, max_value=0.15)
    add_interface_socket(ng, "Leaf Density", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.0, max_value=3.0)
    add_interface_socket(ng, "Leaf Size", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.3, max_value=2.2)
    add_interface_socket(ng, "Twig Droop", "INPUT", "NodeSocketFloat", default_value=0.22, min_value=-0.5, max_value=1.0)
    add_interface_socket(ng, "Bark Material", "INPUT", "NodeSocketMaterial")
    add_interface_socket(ng, "Foliage Material", "INPUT", "NodeSocketMaterial")
    add_interface_socket(ng, "Seed", "INPUT", "NodeSocketInt", default_value=42, min_value=0, max_value=99999)

    nodes = ng.nodes
    links = ng.links

    group_in = nodes.new("NodeGroupInput")
    group_in.location = (-1800, 0)

    group_out = nodes.new("NodeGroupOutput")
    group_out.location = (2200, 0)

    # ------------------------------------------------------------------
    # 1. Curve organic gnarl + root-flare radius + continuous spline V
    # ------------------------------------------------------------------
    pos = nodes.new("GeometryNodeInputPosition")
    pos.location = (-1580, 340)

    sep_pos = nodes.new("ShaderNodeSeparateXYZ")
    sep_pos.location = (-1380, 340)
    links.new(pos.outputs["Position"], sep_pos.inputs["Vector"])

    spline_param = nodes.new("GeometryNodeSplineParameter")
    spline_param.location = (-1580, 120)

    gnarl_noise = nodes.new("ShaderNodeTexNoise")
    gnarl_noise.location = (-1360, 560)
    gnarl_noise.inputs["Scale"].default_value = 0.42
    gnarl_noise.inputs["Detail"].default_value = 4.0
    links.new(pos.outputs["Position"], gnarl_noise.inputs["Vector"])

    gnarl_center = nodes.new("ShaderNodeVectorMath")
    gnarl_center.operation = "SUBTRACT"
    gnarl_center.location = (-1140, 560)
    gnarl_center.inputs[1].default_value = (0.5, 0.5, 0.5)
    links.new(gnarl_noise.outputs["Color"], gnarl_center.inputs[0])

    # Zero gnarl at rooted base (Z <= 0.3m), subtle bend higher up
    gnarl_z_mask = nodes.new("ShaderNodeMapRange")
    gnarl_z_mask.location = (-1140, 380)
    gnarl_z_mask.clamp = True
    gnarl_z_mask.inputs["From Min"].default_value = 0.25
    gnarl_z_mask.inputs["From Max"].default_value = 2.6
    gnarl_z_mask.inputs["To Min"].default_value = 0.0
    gnarl_z_mask.inputs["To Max"].default_value = 0.14
    links.new(sep_pos.outputs["Z"], gnarl_z_mask.inputs["Value"])

    gnarl_scale = nodes.new("ShaderNodeVectorMath")
    gnarl_scale.operation = "SCALE"
    gnarl_scale.location = (-920, 520)
    links.new(gnarl_center.outputs["Vector"], gnarl_scale.inputs[0])
    links.new(gnarl_z_mask.outputs["Result"], gnarl_scale.inputs["Scale"])

    set_curve_pos = nodes.new("GeometryNodeSetPosition")
    set_curve_pos.location = (-700, 260)
    links.new(group_in.outputs["Geometry"], set_curve_pos.inputs["Geometry"])
    links.new(gnarl_scale.outputs["Vector"], set_curve_pos.inputs["Offset"])

    # Root-base exponential buttress flare (Z = -0.55..1.35m -> Root Flare..1.0) * Bark Thickness * spline Radius
    # (Root Flare: ~1.40 saplings, 1.68 mature, ~2.15 buttressed old-growth veterans)
    in_rad = nodes.new("GeometryNodeInputRadius")
    in_rad.location = (-1140, 140)

    flare_map = nodes.new("ShaderNodeMapRange")
    flare_map.location = (-1140, -20)
    flare_map.clamp = True
    flare_map.interpolation_type = "SMOOTHSTEP"
    flare_map.inputs["From Min"].default_value = -0.55
    flare_map.inputs["From Max"].default_value = 1.35
    flare_map.inputs["To Min"].default_value = 1.68
    flare_map.inputs["To Max"].default_value = 1.0
    links.new(sep_pos.outputs["Z"], flare_map.inputs["Value"])
    links.new(group_in.outputs["Root Flare"], flare_map.inputs["To Min"])

    rad_thick = nodes.new("ShaderNodeMath")
    rad_thick.operation = "MULTIPLY"
    rad_thick.location = (-900, 120)
    links.new(in_rad.outputs["Radius"], rad_thick.inputs[0])
    links.new(group_in.outputs["Bark Thickness"], rad_thick.inputs[1])

    rad_flared = nodes.new("ShaderNodeMath")
    rad_flared.operation = "MULTIPLY"
    rad_flared.location = (-700, 80)
    links.new(rad_thick.outputs["Value"], rad_flared.inputs[0])
    links.new(flare_map.outputs["Result"], rad_flared.inputs[1])

    set_rad = nodes.new("GeometryNodeSetCurveRadius")
    set_rad.location = (-480, 240)
    links.new(set_curve_pos.outputs["Geometry"], set_rad.inputs["Curve"])
    links.new(rad_flared.outputs["Value"], set_rad.inputs["Radius"])

    # Store spline-length V coordinate on curve points (propagated cleanly through CurveToMesh)
    v_scale = nodes.new("ShaderNodeMath")
    v_scale.operation = "MULTIPLY"
    v_scale.location = (-480, 20)
    v_scale.inputs[1].default_value = 0.42  # real-world ~2.4m repeat along trunk/branches
    links.new(spline_param.outputs["Length"], v_scale.inputs[0])

    store_v = nodes.new("GeometryNodeStoreNamedAttribute")
    store_v.data_type = "FLOAT"
    store_v.domain = "POINT"
    store_v.location = (-240, 240)
    store_v.inputs["Name"].default_value = "bark_v"
    links.new(set_rad.outputs["Curve"], store_v.inputs["Geometry"])
    links.new(v_scale.outputs["Value"], get_socket(store_v.inputs, "Value", socket_type="VALUE"))

    # Profile circle + continuous U coordinate around circumference
    prof_circle = nodes.new("GeometryNodeCurvePrimitiveCircle")
    prof_circle.location = (-680, -240)
    prof_circle.inputs["Resolution"].default_value = 8
    prof_circle.inputs["Radius"].default_value = 1.0

    prof_param = nodes.new("GeometryNodeSplineParameter")
    prof_param.location = (-680, -440)

    u_scale = nodes.new("ShaderNodeMath")
    u_scale.operation = "MULTIPLY"
    u_scale.location = (-460, -440)
    u_scale.inputs[1].default_value = 2.0
    links.new(prof_param.outputs["Factor"], u_scale.inputs[0])

    store_u = nodes.new("GeometryNodeStoreNamedAttribute")
    store_u.data_type = "FLOAT"
    store_u.domain = "POINT"
    store_u.location = (-240, -240)
    store_u.inputs["Name"].default_value = "bark_u"
    links.new(prof_circle.outputs["Curve"], store_u.inputs["Geometry"])
    links.new(u_scale.outputs["Value"], get_socket(store_u.inputs, "Value", socket_type="VALUE"))

    # ------------------------------------------------------------------
    # 2. CurveToMesh + Store Continuous "bark_uv" + Fluted Radial Bark Disp
    # ------------------------------------------------------------------
    c2m_rad = nodes.new("GeometryNodeInputRadius")
    c2m_rad.location = (-240, 40)

    c2m = nodes.new("GeometryNodeCurveToMesh")
    c2m.location = (20, 220)
    if "Fill Caps" in c2m.inputs:
        c2m.inputs["Fill Caps"].default_value = False
    links.new(store_v.outputs["Geometry"], c2m.inputs["Curve"])
    links.new(store_u.outputs["Geometry"], c2m.inputs["Profile Curve"])
    # Blender 5.0+ GeometryNodeCurveToMesh uses an explicit Scale socket (default 1.0) rather than implicit curve radius!
    if "Scale" in c2m.inputs:
        links.new(c2m_rad.outputs["Radius"], c2m.inputs["Scale"])

    read_u = nodes.new("GeometryNodeInputNamedAttribute")
    read_u.data_type = "FLOAT"
    read_u.location = (20, -60)
    read_u.inputs["Name"].default_value = "bark_u"

    read_v = nodes.new("GeometryNodeInputNamedAttribute")
    read_v.data_type = "FLOAT"
    read_v.location = (20, -220)
    read_v.inputs["Name"].default_value = "bark_v"

    comb_uv = nodes.new("ShaderNodeCombineXYZ")
    comb_uv.location = (240, -100)
    links.new(get_socket(read_u.outputs, "Attribute", socket_type="VALUE"), comb_uv.inputs["X"])
    links.new(get_socket(read_v.outputs, "Attribute", socket_type="VALUE"), comb_uv.inputs["Y"])

    store_bark_uv = nodes.new("GeometryNodeStoreNamedAttribute")
    set_enum_safe(store_bark_uv, "data_type", ("FLOAT2", "FLOAT_VECTOR"))
    store_bark_uv.domain = "CORNER"
    store_bark_uv.location = (460, 220)
    store_bark_uv.inputs["Name"].default_value = "bark_uv"
    links.new(c2m.outputs["Mesh"], store_bark_uv.inputs["Geometry"])
    links.new(comb_uv.outputs["Vector"], get_socket(store_bark_uv.inputs, "Value", socket_type="VECTOR"))

    # Radial bark roughness & organic root-flute displacement along mesh normal
    bark_pos = nodes.new("GeometryNodeInputPosition")
    bark_pos.location = (240, 560)
    bark_nrm = nodes.new("GeometryNodeInputNormal")
    bark_nrm.location = (240, 440)

    bark_sep = nodes.new("ShaderNodeSeparateXYZ")
    bark_sep.location = (420, 440)
    links.new(bark_pos.outputs["Position"], bark_sep.inputs["Vector"])

    # Stretch vertically for organic trunk buttress fluting & fissured bark ridges
    flute_vec = nodes.new("ShaderNodeVectorMath")
    flute_vec.operation = "MULTIPLY"
    flute_vec.location = (420, 620)
    flute_vec.inputs[1].default_value = (4.0, 4.0, 0.45)
    links.new(bark_pos.outputs["Position"], flute_vec.inputs[0])

    bark_noise = nodes.new("ShaderNodeTexNoise")
    bark_noise.location = (600, 620)
    set_enum_safe(bark_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    bark_noise.inputs["Scale"].default_value = 2.0
    bark_noise.inputs["Detail"].default_value = 6.0
    links.new(flute_vec.outputs["Vector"], bark_noise.inputs["Vector"])

    bark_centered = nodes.new("ShaderNodeMath")
    bark_centered.operation = "SUBTRACT"
    bark_centered.location = (780, 620)
    bark_centered.inputs[1].default_value = 0.45
    links.new(bark_noise.outputs["Fac"], bark_centered.inputs[0])

    root_boost = nodes.new("ShaderNodeMapRange")
    root_boost.location = (600, 420)
    root_boost.clamp = True
    root_boost.interpolation_type = "SMOOTHSTEP"
    root_boost.inputs["From Min"].default_value = -0.3
    root_boost.inputs["From Max"].default_value = 1.6
    root_boost.inputs["To Min"].default_value = 3.4
    root_boost.inputs["To Max"].default_value = 0.65
    links.new(bark_sep.outputs["Z"], root_boost.inputs["Value"])

    disp_amp = nodes.new("ShaderNodeMath")
    disp_amp.operation = "MULTIPLY"
    disp_amp.location = (780, 440)
    links.new(group_in.outputs["Bark Roughness Disp"], disp_amp.inputs[0])
    links.new(root_boost.outputs["Result"], disp_amp.inputs[1])

    disp_val = nodes.new("ShaderNodeMath")
    disp_val.operation = "MULTIPLY"
    disp_val.location = (960, 520)
    links.new(bark_centered.outputs["Value"], disp_val.inputs[0])
    links.new(disp_amp.outputs["Value"], disp_val.inputs[1])

    disp_vec = nodes.new("ShaderNodeVectorMath")
    disp_vec.operation = "SCALE"
    disp_vec.location = (1140, 460)
    links.new(bark_nrm.outputs["Normal"], disp_vec.inputs[0])
    links.new(disp_val.outputs["Value"], disp_vec.inputs["Scale"])

    bark_disp = nodes.new("GeometryNodeSetPosition")
    bark_disp.location = (1340, 240)
    links.new(store_bark_uv.outputs["Geometry"], bark_disp.inputs["Geometry"])
    links.new(disp_vec.outputs["Vector"], bark_disp.inputs["Offset"])

    bark_smooth = nodes.new("GeometryNodeSetShadeSmooth")
    bark_smooth.location = (1540, 240)
    if "Shade Smooth" in bark_smooth.inputs:
        bark_smooth.inputs["Shade Smooth"].default_value = True
    links.new(bark_disp.outputs["Geometry"], bark_smooth.inputs["Geometry"])

    bark_mat = nodes.new("GeometryNodeSetMaterial")
    bark_mat.location = (1740, 240)
    links.new(bark_smooth.outputs["Geometry"], bark_mat.inputs["Geometry"])
    links.new(group_in.outputs["Bark Material"], bark_mat.inputs["Material"])

    # ------------------------------------------------------------------
    # 3. Lush Foliage Instancing on Outer Branches + Canopy Normal Transfer
    # ------------------------------------------------------------------
    if sprig_obj is None:
        links.new(bark_mat.outputs["Geometry"], group_out.inputs["Geometry"])
        return ng

    # Convert curves to dense points scaled by Leaf Density (length = 0.24 / max(0.15, Leaf Density))
    dens_safe = nodes.new("ShaderNodeMath")
    dens_safe.operation = "MAXIMUM"
    dens_safe.location = (-240, -560)
    dens_safe.inputs[1].default_value = 0.15
    links.new(group_in.outputs["Leaf Density"], dens_safe.inputs[0])

    pt_spacing = nodes.new("ShaderNodeMath")
    pt_spacing.operation = "DIVIDE"
    pt_spacing.location = (-40, -560)
    pt_spacing.inputs[0].default_value = 0.22
    links.new(dens_safe.outputs["Value"], pt_spacing.inputs[1])

    c2p = nodes.new("GeometryNodeCurveToPoints")
    c2p.mode = "LENGTH"
    c2p.location = (180, -480)
    links.new(set_rad.outputs["Curve"], c2p.inputs["Curve"])
    links.new(pt_spacing.outputs["Value"], c2p.inputs["Length"])

    # Keep only outer branches & terminal twigs (Radius <= 0.105m AND Z > 2.0m)
    pt_rad = nodes.new("GeometryNodeInputRadius")
    pt_rad.location = (-40, -760)
    rad_too_thick = nodes.new("FunctionNodeCompare")
    rad_too_thick.data_type = "FLOAT"
    rad_too_thick.operation = "GREATER_THAN"
    rad_too_thick.location = (180, -760)
    links.new(pt_rad.outputs["Radius"], get_socket(rad_too_thick.inputs, "A", socket_type="VALUE"))
    get_socket(rad_too_thick.inputs, "B", socket_type="VALUE").default_value = 0.105

    pt_pos = nodes.new("GeometryNodeInputPosition")
    pt_pos.location = (-40, -920)
    pt_sep = nodes.new("ShaderNodeSeparateXYZ")
    pt_sep.location = (140, -920)
    links.new(pt_pos.outputs["Position"], pt_sep.inputs["Vector"])

    too_low = nodes.new("FunctionNodeCompare")
    too_low.data_type = "FLOAT"
    too_low.operation = "LESS_THAN"
    too_low.location = (320, -920)
    links.new(pt_sep.outputs["Z"], get_socket(too_low.inputs, "A", socket_type="VALUE"))
    get_socket(too_low.inputs, "B", socket_type="VALUE").default_value = 2.0

    del_branch = nodes.new("FunctionNodeBooleanMath")
    del_branch.operation = "OR"
    del_branch.location = (480, -820)
    links.new(rad_too_thick.outputs["Result"], del_branch.inputs[0])
    links.new(too_low.outputs["Result"], del_branch.inputs[1])

    twig_pts = nodes.new("GeometryNodeDeleteGeometry")
    twig_pts.location = (660, -500)
    links.new(c2p.outputs["Points"], twig_pts.inputs["Geometry"])
    links.new(del_branch.outputs["Boolean"], twig_pts.inputs["Selection"])

    # Subtle 3D volumetric offset around twig tips so leaf clusters form full airy canopy volume
    jit_pos = nodes.new("FunctionNodeRandomValue")
    jit_pos.data_type = "FLOAT_VECTOR"
    jit_pos.location = (660, -760)
    get_socket(jit_pos.inputs, "Min", socket_type="VECTOR").default_value = (-0.28, -0.28, -0.18)
    get_socket(jit_pos.inputs, "Max", socket_type="VECTOR").default_value = (0.28, 0.28, 0.24)
    links.new(group_in.outputs["Seed"], jit_pos.inputs["Seed"])

    twig_vol = nodes.new("GeometryNodeSetPosition")
    twig_vol.location = (880, -500)
    links.new(twig_pts.outputs["Geometry"], twig_vol.inputs["Geometry"])
    links.new(get_socket(jit_pos.outputs, "Value", socket_type="VECTOR"), twig_vol.inputs["Offset"])

    # Build smooth Convex Hull around foliage points for Canopy Normal Transfer!
    canopy_hull = nodes.new("GeometryNodeConvexHull")
    canopy_hull.location = (1100, -240)
    links.new(twig_vol.outputs["Geometry"], canopy_hull.inputs["Geometry"])

    hull_smooth = nodes.new("GeometryNodeSetShadeSmooth")
    hull_smooth.location = (1300, -240)
    if "Shade Smooth" in hull_smooth.inputs:
        hull_smooth.inputs["Shade Smooth"].default_value = True
    links.new(canopy_hull.outputs["Convex Hull"], hull_smooth.inputs["Geometry"])

    # Outward orientation + gentle downward Twig Droop + random organic pitch/roll/yaw (Blender 5.0 safe!)
    outward_dir = nodes.new("ShaderNodeCombineXYZ")
    outward_dir.location = (440, -1120)
    links.new(pt_sep.outputs["X"], outward_dir.inputs["X"])
    links.new(pt_sep.outputs["Y"], outward_dir.inputs["Y"])

    droop_neg = nodes.new("ShaderNodeMath")
    droop_neg.operation = "MULTIPLY"
    droop_neg.location = (240, -1160)
    droop_neg.inputs[1].default_value = -2.2
    links.new(group_in.outputs["Twig Droop"], droop_neg.inputs[0])
    links.new(droop_neg.outputs["Value"], outward_dir.inputs["Z"])

    align_rot = nodes.new("FunctionNodeAlignRotationToVector")
    align_rot.axis = "X"
    align_rot.pivot_axis = "AUTO"
    align_rot.location = (660, -1100)
    links.new(outward_dir.outputs["Vector"], align_rot.inputs["Vector"])

    rand_rot = nodes.new("FunctionNodeRandomValue")
    rand_rot.data_type = "FLOAT_VECTOR"
    rand_rot.location = (480, -1300)
    get_socket(rand_rot.inputs, "Min", socket_type="VECTOR").default_value = (-1.15, -0.75, -1.65)
    get_socket(rand_rot.inputs, "Max", socket_type="VECTOR").default_value = (1.15, 0.75, 1.65)
    links.new(group_in.outputs["Seed"], rand_rot.inputs["Seed"])

    rand_rot_euler = nodes.new("FunctionNodeEulerToRotation")
    rand_rot_euler.location = (680, -1300)
    links.new(get_socket(rand_rot.outputs, "Value", socket_type="VECTOR"), rand_rot_euler.inputs["Euler"])

    comb_rot = nodes.new("FunctionNodeRotateRotation")
    comb_rot.rotation_space = "LOCAL"
    comb_rot.location = (880, -1120)
    links.new(align_rot.outputs["Rotation"], comb_rot.inputs["Rotation"])
    links.new(rand_rot_euler.outputs["Rotation"], comb_rot.inputs["Rotate By"])

    # Randomized sprig scale (0.72..1.28 * Leaf Size -> ~0.40..0.72m sprig clusters)
    rand_sc = nodes.new("FunctionNodeRandomValue")
    rand_sc.data_type = "FLOAT"
    rand_sc.location = (660, -1520)
    get_socket(rand_sc.inputs, "Min", socket_type="VALUE").default_value = 0.72
    get_socket(rand_sc.inputs, "Max", socket_type="VALUE").default_value = 1.28
    links.new(group_in.outputs["Seed"], rand_sc.inputs["Seed"])

    leaf_sc = nodes.new("ShaderNodeMath")
    leaf_sc.operation = "MULTIPLY"
    leaf_sc.location = (880, -1480)
    links.new(get_socket(rand_sc.outputs, "Value", socket_type="VALUE"), leaf_sc.inputs[0])
    links.new(group_in.outputs["Leaf Size"], leaf_sc.inputs[1])

    leaf_sc_vec = nodes.new("ShaderNodeCombineXYZ")
    leaf_sc_vec.location = (1060, -1480)
    links.new(leaf_sc.outputs["Value"], leaf_sc_vec.inputs["X"])
    links.new(leaf_sc.outputs["Value"], leaf_sc_vec.inputs["Y"])
    links.new(leaf_sc.outputs["Value"], leaf_sc_vec.inputs["Z"])

    sprig_info = nodes.new("GeometryNodeObjectInfo")
    sprig_info.location = (880, -860)
    sprig_info.transform_space = "RELATIVE"
    if "As Instance" in sprig_info.inputs:
        sprig_info.inputs["As Instance"].default_value = True
    sprig_info.inputs["Object"].default_value = sprig_obj

    inst_leaves = nodes.new("GeometryNodeInstanceOnPoints")
    inst_leaves.location = (1140, -540)
    links.new(twig_vol.outputs["Geometry"], inst_leaves.inputs["Points"])
    links.new(sprig_info.outputs["Geometry"], inst_leaves.inputs["Instance"])
    links.new(comb_rot.outputs["Rotation"], inst_leaves.inputs["Rotation"])
    links.new(leaf_sc_vec.outputs["Vector"], inst_leaves.inputs["Scale"])

    # Realize foliage ONLY inside the prototype so every leaf vertex receives transferred canopy_normal
    # (the outer AI_Biome_Ecosystem_GN still scatters entire tree prototypes as unrealized GPU instances!)
    realize_leaves = nodes.new("GeometryNodeRealizeInstances")
    realize_leaves.location = (1340, -540)
    links.new(inst_leaves.outputs["Instances"], realize_leaves.inputs["Geometry"])

    hull_nrm = nodes.new("GeometryNodeInputNormal")
    hull_nrm.location = (1300, -380)

    sample_nrm = nodes.new("GeometryNodeSampleNearestSurface")
    sample_nrm.data_type = "FLOAT_VECTOR"
    sample_nrm.location = (1520, -300)
    links.new(hull_smooth.outputs["Geometry"], sample_nrm.inputs["Mesh"])
    links.new(hull_nrm.outputs["Normal"], get_socket(sample_nrm.inputs, "Value", socket_type="VECTOR"))

    store_canopy_nrm = nodes.new("GeometryNodeStoreNamedAttribute")
    store_canopy_nrm.data_type = "FLOAT_VECTOR"
    store_canopy_nrm.domain = "POINT"
    store_canopy_nrm.location = (1720, -500)
    store_canopy_nrm.inputs["Name"].default_value = "canopy_normal"
    links.new(realize_leaves.outputs["Geometry"], store_canopy_nrm.inputs["Geometry"])
    links.new(get_socket(sample_nrm.outputs, "Value", socket_type="VECTOR"), get_socket(store_canopy_nrm.inputs, "Value", socket_type="VECTOR"))

    leaf_mat = nodes.new("GeometryNodeSetMaterial")
    leaf_mat.location = (1900, -500)
    links.new(store_canopy_nrm.outputs["Geometry"], leaf_mat.inputs["Geometry"])
    links.new(group_in.outputs["Foliage Material"], leaf_mat.inputs["Material"])

    # Gate foliage completely off when Leaf Density <= 0.01 (e.g. DEAD_SNAG) using strict BOOLEAN Compare
    has_leaves = nodes.new("FunctionNodeCompare")
    has_leaves.data_type = "FLOAT"
    has_leaves.operation = "GREATER_THAN"
    has_leaves.location = (1720, -140)
    links.new(group_in.outputs["Leaf Density"], get_socket(has_leaves.inputs, "A", socket_type="VALUE"))
    get_socket(has_leaves.inputs, "B", socket_type="VALUE").default_value = 0.01

    join_all = nodes.new("GeometryNodeJoinGeometry")
    join_all.location = (1940, 120)
    links.new(bark_mat.outputs["Geometry"], join_all.inputs["Geometry"])
    links.new(leaf_mat.outputs["Geometry"], join_all.inputs["Geometry"])

    out_switch = nodes.new("GeometryNodeSwitch")
    out_switch.input_type = "GEOMETRY"
    out_switch.location = (2060, 0)
    links.new(has_leaves.outputs["Result"], out_switch.inputs["Switch"])
    links.new(bark_mat.outputs["Geometry"], get_socket(out_switch.inputs, "False", socket_type="GEOMETRY"))
    links.new(join_all.outputs["Geometry"], get_socket(out_switch.inputs, "True", socket_type="GEOMETRY"))

    links.new(get_socket(out_switch.outputs, "Output", socket_type="GEOMETRY"), group_out.inputs["Geometry"])
    return ng


def build_hybrid_tree_prototype(
    name: str,
    crown_shape: str,
    seed: int,
    bark_mat: "bpy.types.Material",
    foliage_mat: "bpy.types.Material",
    collection: "bpy.types.Collection",
    sprig_collection: "bpy.types.Collection",
    foliage_kind: str = "broadleaf",
    is_stylized: bool = False,
    age_class: str = "MATURE",
) -> "bpy.types.Object":
    """Create a hybrid Curve prototype object with Space Colonization skeleton + live AI_Tree_Skin_GN modifier."""
    age_key = normalize_age_class(age_class)
    skeleton = generate_tree_skeleton(crown_shape=crown_shape, seed=seed, age_class=age_key)

    curve_data = bpy.data.curves.new(name=f"{name}_Curve", type="CURVE")
    curve_data.dimensions = "3D"
    curve_data.resolution_u = 4

    for chain in skeleton.splines:
        sp = curve_data.splines.new("POLY")
        sp.points.add(len(chain) - 1)
        for idx, (x, y, z, rad, _twig) in enumerate(chain):
            pt = sp.points[idx]
            pt.co = (x, y, z, 1.0)
            pt.radius = rad

    obj = bpy.data.objects.new(name, curve_data)
    link_object_exclusively(obj, collection)
    # Store footprint metadata directly on prototype for fast collision-radius lookup in prop_builder
    obj["ai_tree_trunk_radius"] = float(skeleton.root_radius)
    obj["ai_tree_crown_radius"] = float(skeleton.bounds_xy_radius)
    obj["ai_tree_height"] = float(skeleton.height)

    sprig_obj = None
    if not skeleton.is_dead:
        sprig_obj = _get_or_create_sprig_prototype(foliage_kind, sprig_collection, is_stylized=is_stylized)

    group_name = f"AI_Tree_Skin_GN_{'Stylized' if is_stylized else foliage_kind.title()}"
    if skeleton.is_dead:
        group_name = "AI_Tree_Skin_GN_Dead"
    ng = bpy.data.node_groups.get(group_name)
    # Rebuild shared node group if missing or if its sprig ObjectInfo reference went stale after Clear Biome
    needs_rebuild = ng is None
    if ng is not None and "Root Flare" not in {
        getattr(item, "name", "") for item in ng.interface.items_tree if getattr(item, "in_out", "") == "INPUT"
    }:
        needs_rebuild = True  # group saved by an older add-on version without the per-age root flare input
    if ng is not None and sprig_obj is not None:
        obj_info_nodes = [n for n in ng.nodes if n.bl_idname == "GeometryNodeObjectInfo"]
        if not obj_info_nodes or obj_info_nodes[0].inputs["Object"].default_value != sprig_obj:
            needs_rebuild = True
    if needs_rebuild:
        ng = create_tree_skin_node_group(sprig_obj=sprig_obj, group_name=group_name)

    mod = obj.modifiers.new(name="AI_Tree_Skin", type="NODES")
    mod.node_group = ng

    # Species-tailored default live slider values
    leaf_density = 0.0 if skeleton.is_dead else (1.35 if crown_shape in {"BROADLEAF_DOME", "JAPANESE_MAPLE", "WEEPING"} else 1.55)
    leaf_size = 0.92 if crown_shape == "JAPANESE_MAPLE" else (0.85 if crown_shape == "CONIFER_SPIRE" else 1.05)
    droop = 0.52 if crown_shape == "WEEPING" else (0.35 if crown_shape == "CONIFER_SPIRE" else 0.18)

    bark_thick = 1.08 if age_key == "VETERAN" else (0.94 if age_key == "SAPLING" else 1.0)
    bark_disp = 0.015 if is_stylized else (0.052 if age_key == "VETERAN" else 0.038)
    set_modifier_input(mod, "Bark Thickness", bark_thick)
    set_modifier_input(mod, "Root Flare", tree_age_root_flare(age_key))
    set_modifier_input(mod, "Bark Roughness Disp", bark_disp)
    set_modifier_input(mod, "Leaf Density", leaf_density)
    set_modifier_input(mod, "Leaf Size", leaf_size)
    set_modifier_input(mod, "Twig Droop", droop)
    set_modifier_input(mod, "Bark Material", bark_mat)
    set_modifier_input(mod, "Foliage Material", foliage_mat)
    set_modifier_input(mod, "Seed", int(seed))

    return obj

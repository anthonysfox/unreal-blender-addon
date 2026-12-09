"""Non-destructive Geometry Nodes terrain builder with Viewport/Render LOD & Ecological Analysis Attributes."""

from __future__ import annotations

import bpy

from .node_utils import (
    add_interface_socket,
    get_socket,
    link_object_exclusively,
    set_enum_safe,
    set_modifier_input,
)
from .schema import AtmosphereSpec, TerrainSpec, get_performance_budget


def create_terrain_node_group(
    spec: TerrainSpec,
    material: bpy.types.Material,
    atmosphere: AtmosphereSpec | None = None,
    performance_tier: str = "BALANCED",
    group_name: str = "AI_Biome_Terrain_GN",
) -> bpy.types.NodeTree:
    """Create terrain GN group with Viewport/Render LOD, rocky micro-relief, and ecological point attributes."""
    existing = bpy.data.node_groups.get(group_name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    budget = get_performance_budget(performance_tier)
    vp_res = int(budget["viewport_subdivisions"])
    render_res = max(vp_res, int(budget["render_subdivisions"]))

    atmo = atmosphere or AtmosphereSpec()
    has_surface = atmo.water_type != "NONE"
    has_liquid_water = atmo.water_type == "WATER"
    water_level_z = spec.height_scale * atmo.water_level_ratio if has_surface else -100.0

    ng = bpy.data.node_groups.new(name=group_name, type="GeometryNodeTree")
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True

    # Exposed live modifier sliders
    add_interface_socket(ng, "Geometry", "OUTPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Size", "INPUT", "NodeSocketFloat", default_value=spec.size, min_value=10.0, max_value=500.0)
    add_interface_socket(ng, "Viewport Resolution", "INPUT", "NodeSocketInt", default_value=vp_res, min_value=24, max_value=320)
    add_interface_socket(ng, "Render Resolution", "INPUT", "NodeSocketInt", default_value=render_res, min_value=32, max_value=450)
    add_interface_socket(ng, "Height Scale", "INPUT", "NodeSocketFloat", default_value=spec.height_scale, min_value=0.5, max_value=120.0)
    add_interface_socket(ng, "Macro Scale", "INPUT", "NodeSocketFloat", default_value=spec.macro_scale, min_value=0.001, max_value=0.25)
    add_interface_socket(ng, "Detail Strength", "INPUT", "NodeSocketFloat", default_value=spec.detail_strength, min_value=0.0, max_value=1.0)
    add_interface_socket(ng, "Terrace Steps", "INPUT", "NodeSocketInt", default_value=spec.terrace_steps, min_value=0, max_value=32)
    add_interface_socket(ng, "Terrace Strength", "INPUT", "NodeSocketFloat", default_value=spec.terrace_strength, min_value=0.0, max_value=1.0)
    add_interface_socket(ng, "Valley Depth", "INPUT", "NodeSocketFloat", default_value=spec.valley_depth, min_value=-0.8, max_value=1.0)
    add_interface_socket(ng, "Water Level Z", "INPUT", "NodeSocketFloat", default_value=water_level_z, min_value=-200.0, max_value=200.0)
    add_interface_socket(ng, "Has Surface Plane", "INPUT", "NodeSocketBool", default_value=has_surface)
    add_interface_socket(ng, "Has Liquid Water", "INPUT", "NodeSocketBool", default_value=has_liquid_water)
    add_interface_socket(ng, "Seed", "INPUT", "NodeSocketFloat", default_value=float(spec.seed), min_value=0.0, max_value=100000.0)
    add_interface_socket(ng, "Terrain Material", "INPUT", "NodeSocketMaterial", default_value=material)

    nodes = ng.nodes
    links = ng.links

    group_in = nodes.new("NodeGroupInput")
    group_in.location = (-1800, 0)

    group_out = nodes.new("NodeGroupOutput")
    group_out.location = (2500, 260)

    # 1. Viewport vs Render Resolution LOD switch
    is_vp = nodes.new("GeometryNodeIsViewport")
    is_vp.location = (-1620, 440)

    res_switch = nodes.new("GeometryNodeSwitch")
    res_switch.input_type = "INT"
    res_switch.location = (-1380, 380)
    links.new(is_vp.outputs["Is Viewport"], res_switch.inputs["Switch"])
    links.new(group_in.outputs["Render Resolution"], get_socket(res_switch.inputs, "False", socket_type="INT"))
    links.new(group_in.outputs["Viewport Resolution"], get_socket(res_switch.inputs, "True", socket_type="INT"))
    res_out = get_socket(res_switch.outputs, "Output", socket_type="INT")

    # 2. Base Grid + store UVMap attribute for tangent-space normal maps
    grid = nodes.new("GeometryNodeMeshGrid")
    grid.location = (-1120, 320)
    links.new(group_in.outputs["Size"], grid.inputs["Size X"])
    links.new(group_in.outputs["Size"], grid.inputs["Size Y"])
    links.new(res_out, grid.inputs["Vertices X"])
    links.new(res_out, grid.inputs["Vertices Y"])

    geom_stream = grid.outputs["Mesh"]
    if "UV Map" in grid.outputs:
        store_uv = nodes.new("GeometryNodeStoreNamedAttribute")
        set_enum_safe(store_uv, "data_type", ("FLOAT2", "FLOAT_VECTOR"))
        store_uv.domain = "CORNER"
        store_uv.location = (-860, 320)
        store_uv.inputs["Name"].default_value = "UVMap"
        links.new(geom_stream, store_uv.inputs["Geometry"])
        links.new(grid.outputs["UV Map"], get_socket(store_uv.inputs, "Value", socket_type="VECTOR"))
        geom_stream = store_uv.outputs["Geometry"]

    # 3. Seeded XY coordinates for noise sampling
    pos = nodes.new("GeometryNodeInputPosition")
    pos.location = (-1600, -340)

    seed_x = nodes.new("ShaderNodeMath")
    seed_x.operation = "MULTIPLY"
    seed_x.location = (-1360, -200)
    seed_x.inputs[1].default_value = 17.31
    links.new(group_in.outputs["Seed"], seed_x.inputs[0])

    seed_y = nodes.new("ShaderNodeMath")
    seed_y.operation = "MULTIPLY"
    seed_y.location = (-1360, -360)
    seed_y.inputs[1].default_value = 11.73
    links.new(group_in.outputs["Seed"], seed_y.inputs[0])

    seed_vec = nodes.new("ShaderNodeCombineXYZ")
    seed_vec.location = (-1140, -260)
    links.new(seed_x.outputs["Value"], seed_vec.inputs["X"])
    links.new(seed_y.outputs["Value"], seed_vec.inputs["Y"])

    sample_pos = nodes.new("ShaderNodeVectorMath")
    sample_pos.operation = "ADD"
    sample_pos.location = (-920, -280)
    links.new(pos.outputs["Position"], sample_pos.inputs[0])
    links.new(seed_vec.outputs["Vector"], sample_pos.inputs[1])

    # 4. Macro geological noise
    macro_noise = nodes.new("ShaderNodeTexNoise")
    macro_noise.location = (-660, -120)
    macro_noise.noise_dimensions = "3D"
    set_enum_safe(macro_noise, "noise_type", (spec.noise_type, "FBM"))
    if hasattr(macro_noise, "normalize"):
        macro_noise.normalize = True
    macro_noise.inputs["Detail"].default_value = spec.macro_detail
    macro_noise.inputs["Roughness"].default_value = spec.macro_roughness
    if "Lacunarity" in macro_noise.inputs:
        macro_noise.inputs["Lacunarity"].default_value = spec.macro_lacunarity
    macro_noise.inputs["Distortion"].default_value = spec.macro_distortion
    links.new(sample_pos.outputs["Vector"], macro_noise.inputs["Vector"])
    links.new(group_in.outputs["Macro Scale"], macro_noise.inputs["Scale"])

    # 5. Secondary erosion/detail noise + 3rd high-frequency rocky micro-relief (breaks up smooth clay banks!)
    detail_noise = nodes.new("ShaderNodeTexNoise")
    detail_noise.location = (-660, -440)
    detail_noise.noise_dimensions = "3D"
    set_enum_safe(detail_noise, "noise_type", ("FBM",))
    if hasattr(detail_noise, "normalize"):
        detail_noise.normalize = True
    detail_noise.inputs["Scale"].default_value = spec.detail_scale
    detail_noise.inputs["Detail"].default_value = 7.0
    detail_noise.inputs["Roughness"].default_value = 0.65
    links.new(sample_pos.outputs["Vector"], detail_noise.inputs["Vector"])

    micro_rock_noise = nodes.new("ShaderNodeTexNoise")
    micro_rock_noise.location = (-660, -760)
    micro_rock_noise.noise_dimensions = "3D"
    set_enum_safe(micro_rock_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(micro_rock_noise, "normalize"):
        micro_rock_noise.normalize = True
    micro_rock_noise.inputs["Scale"].default_value = max(0.18, spec.detail_scale * 2.8)
    micro_rock_noise.inputs["Detail"].default_value = 8.0
    micro_rock_noise.inputs["Roughness"].default_value = 0.68
    links.new(sample_pos.outputs["Vector"], micro_rock_noise.inputs["Vector"])

    detail_centered = nodes.new("ShaderNodeMath")
    detail_centered.operation = "SUBTRACT"
    detail_centered.location = (-400, -440)
    detail_centered.inputs[1].default_value = 0.5
    links.new(detail_noise.outputs["Fac"], detail_centered.inputs[0])

    detail_scaled = nodes.new("ShaderNodeMath")
    detail_scaled.operation = "MULTIPLY"
    detail_scaled.location = (-200, -440)
    links.new(detail_centered.outputs["Value"], detail_scaled.inputs[0])
    links.new(group_in.outputs["Detail Strength"], detail_scaled.inputs[1])

    micro_centered = nodes.new("ShaderNodeMath")
    micro_centered.operation = "SUBTRACT"
    micro_centered.location = (-400, -740)
    micro_centered.inputs[1].default_value = 0.5
    links.new(micro_rock_noise.outputs["Fac"], micro_centered.inputs[0])

    micro_scaled = nodes.new("ShaderNodeMath")
    micro_scaled.operation = "MULTIPLY"
    micro_scaled.location = (-200, -740)
    micro_scaled.inputs[1].default_value = 0.065
    links.new(micro_centered.outputs["Value"], micro_scaled.inputs[0])

    detail_total = nodes.new("ShaderNodeMath")
    detail_total.operation = "ADD"
    detail_total.location = (-20, -540)
    links.new(detail_scaled.outputs["Value"], detail_total.inputs[0])
    links.new(micro_scaled.outputs["Value"], detail_total.inputs[1])

    combined_h = nodes.new("ShaderNodeMath")
    combined_h.operation = "ADD"
    combined_h.use_clamp = True
    combined_h.location = (140, -180)
    links.new(macro_noise.outputs["Fac"], combined_h.inputs[0])
    links.new(detail_total.outputs["Value"], combined_h.inputs[1])

    # 6. Geological terracing
    safe_steps = nodes.new("ShaderNodeMath")
    safe_steps.operation = "MAXIMUM"
    safe_steps.location = (-20, -760)
    safe_steps.inputs[1].default_value = 1.0
    links.new(group_in.outputs["Terrace Steps"], safe_steps.inputs[0])

    has_terrace = nodes.new("ShaderNodeMath")
    has_terrace.operation = "GREATER_THAN"
    has_terrace.location = (-20, -940)
    has_terrace.inputs[1].default_value = 0.5
    links.new(group_in.outputs["Terrace Steps"], has_terrace.inputs[0])

    effective_terrace_fac = nodes.new("ShaderNodeMath")
    effective_terrace_fac.operation = "MULTIPLY"
    effective_terrace_fac.use_clamp = True
    effective_terrace_fac.location = (160, -840)
    links.new(has_terrace.outputs["Value"], effective_terrace_fac.inputs[0])
    links.new(group_in.outputs["Terrace Strength"], effective_terrace_fac.inputs[1])

    h_mul_steps = nodes.new("ShaderNodeMath")
    h_mul_steps.operation = "MULTIPLY"
    h_mul_steps.location = (160, -440)
    links.new(combined_h.outputs["Value"], h_mul_steps.inputs[0])
    links.new(safe_steps.outputs["Value"], h_mul_steps.inputs[1])

    h_floor = nodes.new("ShaderNodeMath")
    h_floor.operation = "FLOOR"
    h_floor.location = (320, -440)
    links.new(h_mul_steps.outputs["Value"], h_floor.inputs[0])

    h_terraced = nodes.new("ShaderNodeMath")
    h_terraced.operation = "DIVIDE"
    h_terraced.location = (480, -440)
    links.new(h_floor.outputs["Value"], h_terraced.inputs[0])
    links.new(safe_steps.outputs["Value"], h_terraced.inputs[1])

    mix_terrace = nodes.new("ShaderNodeMix")
    mix_terrace.data_type = "FLOAT"
    mix_terrace.location = (640, -240)
    links.new(effective_terrace_fac.outputs["Value"], get_socket(mix_terrace.inputs, "Factor", socket_type="VALUE"))
    links.new(combined_h.outputs["Value"], get_socket(mix_terrace.inputs, "A", socket_type="VALUE"))
    links.new(h_terraced.outputs["Value"], get_socket(mix_terrace.inputs, "B", socket_type="VALUE"))

    # 7. Meandering valley/fjord channel + flanking mountain ridges + view corridor
    sep_pos = nodes.new("ShaderNodeSeparateXYZ")
    sep_pos.location = (-780, -1140)
    links.new(pos.outputs["Position"], sep_pos.inputs["Vector"])

    y_freq = nodes.new("ShaderNodeMath")
    y_freq.operation = "MULTIPLY"
    y_freq.location = (-560, -1240)
    y_freq.inputs[1].default_value = 0.032
    links.new(sep_pos.outputs["Y"], y_freq.inputs[0])

    y_phase = nodes.new("ShaderNodeMath")
    y_phase.operation = "ADD"
    y_phase.location = (-380, -1240)
    links.new(y_freq.outputs["Value"], y_phase.inputs[0])
    links.new(group_in.outputs["Seed"], y_phase.inputs[1])

    sin_y = nodes.new("ShaderNodeMath")
    sin_y.operation = "SINE"
    sin_y.location = (-200, -1240)
    links.new(y_phase.outputs["Value"], sin_y.inputs[0])

    meander_amp = nodes.new("ShaderNodeMath")
    meander_amp.operation = "MULTIPLY"
    meander_amp.location = (-380, -1400)
    meander_amp.inputs[1].default_value = 0.14
    links.new(group_in.outputs["Size"], meander_amp.inputs[0])

    x_center = nodes.new("ShaderNodeMath")
    x_center.operation = "MULTIPLY"
    x_center.location = (-20, -1300)
    links.new(sin_y.outputs["Value"], x_center.inputs[0])
    links.new(meander_amp.outputs["Value"], x_center.inputs[1])

    x_diff = nodes.new("ShaderNodeMath")
    x_diff.operation = "SUBTRACT"
    x_diff.location = (160, -1160)
    links.new(sep_pos.outputs["X"], x_diff.inputs[0])
    links.new(x_center.outputs["Value"], x_diff.inputs[1])

    x_abs = nodes.new("ShaderNodeMath")
    x_abs.operation = "ABSOLUTE"
    x_abs.location = (320, -1160)
    links.new(x_diff.outputs["Value"], x_abs.inputs[0])

    channel_half_w = nodes.new("ShaderNodeMath")
    channel_half_w.operation = "MULTIPLY"
    channel_half_w.location = (160, -1360)
    channel_half_w.inputs[1].default_value = 0.42
    links.new(group_in.outputs["Size"], channel_half_w.inputs[0])

    dx_norm = nodes.new("ShaderNodeMath")
    dx_norm.operation = "DIVIDE"
    dx_norm.use_clamp = True
    dx_norm.location = (480, -1220)
    links.new(x_abs.outputs["Value"], dx_norm.inputs[0])
    links.new(channel_half_w.outputs["Value"], dx_norm.inputs[1])

    # View corridor mask along valley sightline (1.0 in central corridor, fading smoothly to 0.0 on flanks)
    corridor_map = nodes.new("ShaderNodeMapRange")
    corridor_map.location = (680, -1540)
    corridor_map.clamp = True
    corridor_map.interpolation_type = "SMOOTHSTEP"
    corridor_map.inputs["From Min"].default_value = 0.08
    corridor_map.inputs["From Max"].default_value = 0.46
    corridor_map.inputs["To Min"].default_value = 1.0
    corridor_map.inputs["To Max"].default_value = 0.0
    links.new(dx_norm.outputs["Value"], corridor_map.inputs["Value"])

    valley_wall = nodes.new("ShaderNodeMath")
    valley_wall.operation = "MULTIPLY"
    valley_wall.location = (640, -1220)
    links.new(dx_norm.outputs["Value"], valley_wall.inputs[0])
    links.new(dx_norm.outputs["Value"], valley_wall.inputs[1])

    inv_wall = nodes.new("ShaderNodeMath")
    inv_wall.operation = "SUBTRACT"
    inv_wall.use_clamp = True
    inv_wall.location = (640, -1380)
    inv_wall.inputs[0].default_value = 1.0
    links.new(valley_wall.outputs["Value"], inv_wall.inputs[1])

    channel_sq = nodes.new("ShaderNodeMath")
    channel_sq.operation = "MULTIPLY"
    channel_sq.location = (800, -1380)
    links.new(inv_wall.outputs["Value"], channel_sq.inputs[0])
    links.new(inv_wall.outputs["Value"], channel_sq.inputs[1])

    pos_vd = nodes.new("ShaderNodeMath")
    pos_vd.operation = "MAXIMUM"
    pos_vd.location = (480, -1000)
    pos_vd.inputs[1].default_value = 0.0
    links.new(group_in.outputs["Valley Depth"], pos_vd.inputs[0])

    wall_lift_term = nodes.new("ShaderNodeMath")
    wall_lift_term.operation = "MULTIPLY_ADD"
    wall_lift_term.location = (800, -1080)
    wall_lift_term.inputs[1].default_value = 0.55
    wall_lift_term.inputs[2].default_value = -0.18
    links.new(valley_wall.outputs["Value"], wall_lift_term.inputs[0])

    flank_mult = nodes.new("ShaderNodeMath")
    flank_mult.operation = "MULTIPLY_ADD"
    flank_mult.location = (960, -1080)
    flank_mult.inputs[2].default_value = 1.0
    links.new(wall_lift_term.outputs["Value"], flank_mult.inputs[0])
    links.new(pos_vd.outputs["Value"], flank_mult.inputs[1])

    h_flanked = nodes.new("ShaderNodeMath")
    h_flanked.operation = "MULTIPLY"
    h_flanked.use_clamp = True
    h_flanked.location = (760, -560)
    links.new(get_socket(mix_terrace.outputs, "Result", socket_type="VALUE"), h_flanked.inputs[0])
    links.new(flank_mult.outputs["Value"], h_flanked.inputs[1])

    carve_amt = nodes.new("ShaderNodeMath")
    carve_amt.operation = "MULTIPLY"
    carve_amt.location = (960, -1260)
    links.new(channel_sq.outputs["Value"], carve_amt.inputs[0])
    links.new(group_in.outputs["Valley Depth"], carve_amt.inputs[1])

    carve_scaled = nodes.new("ShaderNodeMath")
    carve_scaled.operation = "MULTIPLY"
    carve_scaled.location = (960, -820)
    carve_scaled.inputs[1].default_value = 0.45
    links.new(carve_amt.outputs["Value"], carve_scaled.inputs[0])

    final_norm_h = nodes.new("ShaderNodeMath")
    final_norm_h.operation = "SUBTRACT"
    final_norm_h.use_clamp = True
    final_norm_h.location = (960, -540)
    links.new(h_flanked.outputs["Value"], final_norm_h.inputs[0])
    links.new(carve_scaled.outputs["Value"], final_norm_h.inputs[1])

    # 8. Scale to world height and displace Z
    world_z = nodes.new("ShaderNodeMath")
    world_z.operation = "MULTIPLY"
    world_z.location = (1120, -240)
    links.new(final_norm_h.outputs["Value"], world_z.inputs[0])
    links.new(group_in.outputs["Height Scale"], world_z.inputs[1])

    offset_vec = nodes.new("ShaderNodeCombineXYZ")
    offset_vec.location = (1120, -40)
    links.new(world_z.outputs["Value"], offset_vec.inputs["Z"])

    set_pos = nodes.new("GeometryNodeSetPosition")
    set_pos.location = (220, 260)
    links.new(geom_stream, set_pos.inputs["Geometry"])
    links.new(offset_vec.outputs["Vector"], set_pos.inputs["Offset"])

    # --- 9. Ecological Analysis Attributes (evaluated AFTER SetPosition on real displaced geometry!) ---
    cur_geo = set_pos.outputs["Geometry"]

    def _store_point_attr(geo_in, attr_name: str, data_type: str, value_sock, x_loc: float):
        st = nodes.new("GeometryNodeStoreNamedAttribute")
        st.data_type = data_type
        st.domain = "POINT"
        st.location = (x_loc, 260)
        st.inputs["Name"].default_value = attr_name
        links.new(geo_in, st.inputs["Geometry"])
        sock_type = "BOOLEAN" if data_type == "BOOLEAN" else "VALUE"
        links.new(value_sock, get_socket(st.inputs, "Value", socket_type=sock_type))
        return st.outputs["Geometry"]

    # 9a. biome_height_norm
    cur_geo = _store_point_attr(cur_geo, "biome_height_norm", "FLOAT", final_norm_h.outputs["Value"], 460)

    # 9b. biome_flatness (Normal.Z) & biome_slope_deg
    norm_in = nodes.new("GeometryNodeInputNormal")
    norm_in.location = (360, 620)
    sep_norm = nodes.new("ShaderNodeSeparateXYZ")
    sep_norm.location = (540, 620)
    links.new(norm_in.outputs["Normal"], sep_norm.inputs["Vector"])

    acos_n = nodes.new("ShaderNodeMath")
    acos_n.operation = "ARCCOSINE"
    acos_n.location = (720, 740)
    links.new(sep_norm.outputs["Z"], acos_n.inputs[0])

    slope_deg = nodes.new("ShaderNodeMath")
    slope_deg.operation = "DEGREES"
    slope_deg.location = (900, 740)
    links.new(acos_n.outputs["Value"], slope_deg.inputs[0])

    cur_geo = _store_point_attr(cur_geo, "biome_flatness", "FLOAT", sep_norm.outputs["Z"], 700)
    cur_geo = _store_point_attr(cur_geo, "biome_slope_deg", "FLOAT", slope_deg.outputs["Value"], 940)

    # 9c. Water signed distance & submerged boolean (evaluated on actual displaced Position.Z)
    post_pos = nodes.new("GeometryNodeInputPosition")
    post_pos.location = (960, -20)
    sep_post_pos = nodes.new("ShaderNodeSeparateXYZ")
    sep_post_pos.location = (1140, -20)
    links.new(post_pos.outputs["Position"], sep_post_pos.inputs["Vector"])

    raw_water_dist = nodes.new("ShaderNodeMath")
    raw_water_dist.operation = "SUBTRACT"
    raw_water_dist.location = (1320, -60)
    links.new(sep_post_pos.outputs["Z"], raw_water_dist.inputs[0])
    links.new(group_in.outputs["Water Level Z"], raw_water_dist.inputs[1])

    water_dist_sw = nodes.new("GeometryNodeSwitch")
    water_dist_sw.input_type = "FLOAT"
    water_dist_sw.location = (1500, -60)
    links.new(group_in.outputs["Has Surface Plane"], water_dist_sw.inputs["Switch"])
    get_socket(water_dist_sw.inputs, "False", socket_type="VALUE").default_value = 100.0
    links.new(raw_water_dist.outputs["Value"], get_socket(water_dist_sw.inputs, "True", socket_type="VALUE"))
    water_dist_out = get_socket(water_dist_sw.outputs, "Output", socket_type="VALUE")

    is_submerged_cmp = nodes.new("FunctionNodeCompare")
    is_submerged_cmp.data_type = "FLOAT"
    is_submerged_cmp.operation = "LESS_EQUAL"
    is_submerged_cmp.location = (1680, -60)
    links.new(water_dist_out, get_socket(is_submerged_cmp.inputs, "A", socket_type="VALUE"))
    get_socket(is_submerged_cmp.inputs, "B", socket_type="VALUE").default_value = 0.18

    cur_geo = _store_point_attr(cur_geo, "biome_water_signed_dist", "FLOAT", water_dist_out, 1180)
    cur_geo = _store_point_attr(cur_geo, "biome_is_submerged", "BOOLEAN", is_submerged_cmp.outputs["Result"], 1420)

    # 9d. Crisp biome_shoreline_mask: strictly 0.15m..0.35m band above water with noise breakup;
    # FORCED TO 0.0 whenever Has Liquid Water is False (NONE / LAVA / ICE)!
    shore_noise = nodes.new("ShaderNodeTexNoise")
    shore_noise.location = (1320, -340)
    shore_noise.inputs["Scale"].default_value = 0.45
    shore_noise.inputs["Detail"].default_value = 4.0
    links.new(post_pos.outputs["Position"], shore_noise.inputs["Vector"])

    shore_jitter = nodes.new("ShaderNodeMath")
    shore_jitter.operation = "MULTIPLY_ADD"
    shore_jitter.location = (1500, -340)
    shore_jitter.inputs[1].default_value = 0.16
    shore_jitter.inputs[2].default_value = -0.08
    links.new(shore_noise.outputs["Fac"], shore_jitter.inputs[0])

    jittered_dist = nodes.new("ShaderNodeMath")
    jittered_dist.operation = "ADD"
    jittered_dist.location = (1680, -300)
    links.new(water_dist_out, jittered_dist.inputs[0])
    links.new(shore_jitter.outputs["Value"], jittered_dist.inputs[1])

    shore_band = nodes.new("ShaderNodeMapRange")
    shore_band.location = (1860, -300)
    shore_band.clamp = True
    shore_band.interpolation_type = "SMOOTHSTEP"
    shore_band.inputs["From Min"].default_value = -0.10
    shore_band.inputs["From Max"].default_value = 0.34
    shore_band.inputs["To Min"].default_value = 1.0
    shore_band.inputs["To Max"].default_value = 0.0
    links.new(jittered_dist.outputs["Value"], shore_band.inputs["Value"])

    shore_sw = nodes.new("GeometryNodeSwitch")
    shore_sw.input_type = "FLOAT"
    shore_sw.location = (2040, -300)
    links.new(group_in.outputs["Has Liquid Water"], shore_sw.inputs["Switch"])
    get_socket(shore_sw.inputs, "False", socket_type="VALUE").default_value = 0.0
    links.new(shore_band.outputs["Result"], get_socket(shore_sw.inputs, "True", socket_type="VALUE"))
    shore_mask_out = get_socket(shore_sw.outputs, "Output", socket_type="VALUE")

    cur_geo = _store_point_attr(cur_geo, "biome_shoreline_mask", "FLOAT", shore_mask_out, 1660)

    # 9e. biome_moisture via local terrain concavity (BlurAttribute(Position.Z) - Position.Z) + shoreline boost!
    blur_z = nodes.new("GeometryNodeBlurAttribute")
    blur_z.data_type = "FLOAT"
    blur_z.location = (1320, 620)
    blur_z.inputs["Iterations"].default_value = 10
    if "Weight" in blur_z.inputs:
        blur_z.inputs["Weight"].default_value = 1.0
    links.new(sep_post_pos.outputs["Z"], get_socket(blur_z.inputs, "Value", socket_type="VALUE"))

    concavity = nodes.new("ShaderNodeMath")
    concavity.operation = "SUBTRACT"
    concavity.location = (1520, 620)
    links.new(get_socket(blur_z.outputs, "Value", socket_type="VALUE"), concavity.inputs[0])
    links.new(sep_post_pos.outputs["Z"], concavity.inputs[1])

    moisture_map = nodes.new("ShaderNodeMapRange")
    moisture_map.location = (1700, 620)
    moisture_map.clamp = True
    moisture_map.interpolation_type = "SMOOTHSTEP"
    moisture_map.inputs["From Min"].default_value = -0.65
    moisture_map.inputs["From Max"].default_value = 0.85
    moisture_map.inputs["To Min"].default_value = 0.0
    moisture_map.inputs["To Max"].default_value = 1.0
    links.new(concavity.outputs["Value"], moisture_map.inputs["Value"])

    moisture_final = nodes.new("ShaderNodeMath")
    moisture_final.operation = "MAXIMUM"
    moisture_final.use_clamp = True
    moisture_final.location = (1880, 620)
    links.new(moisture_map.outputs["Result"], moisture_final.inputs[0])
    links.new(shore_mask_out, moisture_final.inputs[1])

    cur_geo = _store_point_attr(cur_geo, "biome_moisture", "FLOAT", moisture_final.outputs["Value"], 1880)

    # 9f. biome_view_corridor
    cur_geo = _store_point_attr(cur_geo, "biome_view_corridor", "FLOAT", corridor_map.outputs["Result"], 2080)

    # 10. Smooth shading + terrain material
    smooth = nodes.new("GeometryNodeSetShadeSmooth")
    smooth.location = (2240, 260)
    smooth.inputs["Shade Smooth"].default_value = True
    links.new(cur_geo, smooth.inputs["Geometry"])

    set_mat = nodes.new("GeometryNodeSetMaterial")
    set_mat.location = (2380, 260)
    links.new(smooth.outputs["Geometry"], set_mat.inputs["Geometry"])
    links.new(group_in.outputs["Terrain Material"], set_mat.inputs["Material"])

    links.new(set_mat.outputs["Geometry"], group_out.inputs["Geometry"])
    return ng


def create_terrain_object(
    spec: TerrainSpec,
    material: bpy.types.Material,
    collection: bpy.types.Collection,
    atmosphere: AtmosphereSpec | None = None,
    performance_tier: str = "BALANCED",
    name: str = "AI_Biome_Terrain",
) -> bpy.types.Object:
    """Create the terrain mesh object with live Geometry Nodes modifier, LOD, and ecological attributes."""
    budget = get_performance_budget(performance_tier)
    vp_res = int(budget["viewport_subdivisions"])
    render_res = max(vp_res, int(budget["render_subdivisions"]))

    atmo = atmosphere or AtmosphereSpec()
    has_surface = atmo.water_type != "NONE"
    has_liquid_water = atmo.water_type == "WATER"
    water_level_z = spec.height_scale * atmo.water_level_ratio if has_surface else -100.0

    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)

    ng = create_terrain_node_group(
        spec,
        material,
        atmosphere=atmo,
        performance_tier=performance_tier,
        group_name=f"{name}_GN",
    )
    mod = obj.modifiers.new(name="AI_Terrain", type="NODES")
    mod.node_group = ng

    set_modifier_input(mod, "Size", spec.size)
    set_modifier_input(mod, "Viewport Resolution", vp_res)
    set_modifier_input(mod, "Render Resolution", render_res)
    set_modifier_input(mod, "Height Scale", spec.height_scale)
    set_modifier_input(mod, "Macro Scale", spec.macro_scale)
    set_modifier_input(mod, "Detail Strength", spec.detail_strength)
    set_modifier_input(mod, "Terrace Steps", spec.terrace_steps)
    set_modifier_input(mod, "Terrace Strength", spec.terrace_strength)
    set_modifier_input(mod, "Valley Depth", spec.valley_depth)
    set_modifier_input(mod, "Water Level Z", water_level_z)
    set_modifier_input(mod, "Has Surface Plane", has_surface)
    set_modifier_input(mod, "Has Liquid Water", has_liquid_water)
    set_modifier_input(mod, "Seed", float(spec.seed))
    set_modifier_input(mod, "Terrain Material", material)

    return obj

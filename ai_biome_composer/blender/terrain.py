"""Non-destructive Geometry Nodes multi-landform terrain builder with Z-normalization & Ecological Attributes."""

from __future__ import annotations

import bpy
import numpy as np

from .node_graph import (
    add_interface_socket,
    get_socket,
    link_object_exclusively,
    logger,
    set_enum_safe,
    set_modifier_input,
)
from ..core.erosion_solver import get_erosion_grid_resolution, solve_terrain_erosion
from ..core.schema import AtmosphereSpec, BiomeSpec, TerrainSpec, get_performance_budget


def _build_landform_shaping(
    nodes,
    links,
    landform_type: str,
    nx_sock,
    ny_sock,
    terraced_noise_sock,
    valley_depth_sock,
    seed_sock,
):
    """Build Geometry Nodes macro landform shaping returning (raw_height_sock, view_corridor_sock)."""
    lf = (landform_type or "VALLEY_RIVER").strip().upper()

    def _smooth_map(val_sock, fmin: float, fmax: float, tmin: float, tmax: float, loc: tuple[float, float]):
        mr = nodes.new("ShaderNodeMapRange")
        mr.location = loc
        mr.clamp = True
        mr.interpolation_type = "SMOOTHSTEP"
        mr.inputs["From Min"].default_value = fmin
        mr.inputs["From Max"].default_value = fmax
        mr.inputs["To Min"].default_value = tmin
        mr.inputs["To Max"].default_value = tmax
        links.new(val_sock, mr.inputs["Value"])
        return mr.outputs["Result"]

    def _math(op: str, a, b=None, loc=(0, 0), clamp=False):
        m = nodes.new("ShaderNodeMath")
        m.operation = op
        m.use_clamp = clamp
        m.location = loc
        if hasattr(a, "node"):
            links.new(a, m.inputs[0])
        else:
            m.inputs[0].default_value = float(a)
        if b is not None:
            if hasattr(b, "node"):
                links.new(b, m.inputs[1])
            else:
                m.inputs[1].default_value = float(b)
        return m.outputs["Value"]

    def _madd(a, b, c, loc=(0, 0), clamp=False):
        m = nodes.new("ShaderNodeMath")
        m.operation = "MULTIPLY_ADD"
        m.use_clamp = clamp
        m.location = loc
        for idx, val in enumerate((a, b, c)):
            if hasattr(val, "node"):
                links.new(val, m.inputs[idx])
            else:
                m.inputs[idx].default_value = float(val)
        return m.outputs["Value"]

    # Center noise around 0.0 (mean ~0.45)
    n_centered = _math("SUBTRACT", terraced_noise_sock, 0.45, loc=(520, -480))
    vd_pos = _math("MAXIMUM", valley_depth_sock, 0.0, loc=(320, -1040), clamp=True)

    # Radial helper sqrt(nx^2 + ny^2)
    def _radial(sx: float = 1.0, sy: float = 1.0, oy: float = 0.0):
        px = _math("MULTIPLY", nx_sock, sx, loc=(-200, -1240))
        py_shifted = _math("ADD", ny_sock, oy, loc=(-200, -1380)) if abs(oy) > 1e-6 else ny_sock
        py = _math("MULTIPLY", py_shifted, sy, loc=(-20, -1380))
        r2 = _math("ADD", _math("MULTIPLY", px, px, loc=(140, -1240)), _math("MULTIPLY", py, py, loc=(140, -1380)), loc=(300, -1300))
        return _math("SQRT", r2, loc=(460, -1300))

    # Central corridor sightline fallback & outer perimeter rim distance
    abs_nx = _math("ABSOLUTE", nx_sock, loc=(120, -1580))
    abs_ny = _math("ABSOLUTE", ny_sock, loc=(120, -1720))
    edge_dist = _math("MAXIMUM", abs_nx, abs_ny, loc=(280, -1660))
    edge_rim = _smooth_map(edge_dist, 0.74, 0.96, 0.0, 1.0, (440, -1660))

    # Seeded normalized 3D vector for organic centerline domain-warping & channel-width modulation
    lf_seed_off = _math("MULTIPLY", seed_sock, 0.173, loc=(-540, -1520))
    lf_vec = nodes.new("ShaderNodeCombineXYZ")
    lf_vec.location = (-360, -1520)
    links.new(_math("ADD", nx_sock, lf_seed_off, loc=(-540, -1380)), lf_vec.inputs["X"])
    links.new(_math("ADD", ny_sock, lf_seed_off, loc=(-540, -1450)), lf_vec.inputs["Y"])
    links.new(lf_seed_off, lf_vec.inputs["Z"])

    def _lf_noise(scale: float, detail: float = 4.0, noise_type: str = "FBM", loc=(-180, -1520)):
        n = nodes.new("ShaderNodeTexNoise")
        n.location = loc
        n.noise_dimensions = "3D"
        set_enum_safe(n, "noise_type", (noise_type, "FBM"))
        if hasattr(n, "normalize"):
            n.normalize = True
        n.inputs["Scale"].default_value = scale
        n.inputs["Detail"].default_value = detail
        n.inputs["Roughness"].default_value = 0.56
        links.new(lf_vec.outputs["Vector"], n.inputs["Vector"])
        return n.outputs["Fac"]

    if lf == "BASIN_POND":
        # Seeded off-center organic lakeshore / cove (30-45% open water flowing off at least one outer tile edge,
        # dry side rising organically into rolling wooded banks & hills — ZERO square edge_rim wall!)
        shore_ang = _math("MULTIPLY", seed_sock, 1.13, loc=(-160, -1180))
        cos_a = _math("COSINE", shore_ang, loc=(20, -1140))
        sin_a = _math("SINE", shore_ang, loc=(20, -1240))
        proj_x = _math("MULTIPLY", nx_sock, cos_a, loc=(180, -1140))
        proj_y = _math("MULTIPLY", ny_sock, sin_a, loc=(180, -1240))
        diag = _math("ADD", proj_x, proj_y, loc=(320, -1190))

        # Domain-warp coastline into organic peninsulas, bays, and inlets
        coast_warp_n = _lf_noise(scale=1.25, detail=4.5, noise_type="FBM", loc=(-160, -1380))
        cove_warp_n = _lf_noise(scale=2.20, detail=3.5, noise_type="FBM", loc=(-160, -1520))
        coast_warp = _madd(coast_warp_n, 0.65, -0.325, loc=(180, -1380))
        cove_warp = _madd(cove_warp_n, 0.22, -0.11, loc=(180, -1520))
        coast_coord = _math("ADD", diag, _math("ADD", coast_warp, cove_warp, loc=(340, -1440)), loc=(480, -1240))

        # Water side (coast_coord < 0.05) stays open to the outer tile border; dry side rises smoothly into rolling hills
        basin = _smooth_map(coast_coord, -0.78, 0.14, 1.0, 0.0, (640, -1180))
        dry_rise = _smooth_map(coast_coord, -0.04, 0.96, 0.0, 1.0, (640, -1380))
        carve_coeff = _madd(vd_pos, 0.16, 0.34, loc=(640, -1020))
        carve_term = _math("MULTIPLY", carve_coeff, basin, loc=(820, -1140))
        bank_lift = _madd(dry_rise, 0.42, 0.32, loc=(820, -1340))
        base = _math("SUBTRACT", bank_lift, carve_term, loc=(1020, -1220))
        noise_amp = _math("MULTIPLY", _madd(basin, -0.52, 1.0, loc=(820, -940)), 0.42, loc=(980, -940))
        raw_h = _madd(n_centered, noise_amp, base, loc=(1180, -960))
        corridor = _smooth_map(_math("ABSOLUTE", coast_coord, loc=(500, -1600)), 0.04, 0.42, 1.0, 0.0, (680, -1620))
        return raw_h, corridor

    if lf == "CANYON_PLATEAU":
        # Domain-warped meandering canyon centerline + variable gorge/amphitheater width + side-alcove cliff scalloping
        y_phase1 = _madd(ny_sock, 2.1, seed_sock, loc=(-160, -1160))
        y_phase2 = _madd(ny_sock, 4.3, _math("MULTIPLY", seed_sock, 1.7, loc=(-320, -1260)), loc=(-160, -1260))
        cx_sin1 = _math("MULTIPLY", _math("SINE", y_phase1, loc=(0, -1160)), 0.17, loc=(140, -1160))
        cx_sin2 = _math("MULTIPLY", _math("SINE", y_phase2, loc=(0, -1260)), 0.06, loc=(140, -1260))
        warp_n = _lf_noise(scale=1.15, detail=4.5, noise_type="FBM", loc=(-160, -1380))
        cx_warp = _madd(warp_n, 0.26, -0.13, loc=(140, -1380))
        cx = _math("ADD", _math("ADD", cx_sin1, cx_sin2, loc=(280, -1200)), cx_warp, loc=(400, -1260))

        d_raw = _math("ABSOLUTE", _math("SUBTRACT", nx_sock, cx, loc=(520, -1240)), loc=(640, -1240))
        # Side-canyon tributary & cliff-promontory scalloping so walls read as fractured rock headlands, never extruded U-pipes
        alcove_n = _lf_noise(scale=2.35, detail=5.5, noise_type="RIDGED_MULTIFRACTAL", loc=(-160, -1520))
        d_warped = _math("ADD", d_raw, _madd(alcove_n, 0.14, -0.07, loc=(520, -1420)), loc=(760, -1320))

        # Modulate canyon floor half-width organically along length (tight 0.11 slot gorges -> 0.27 amphitheater bends)
        width_n = _lf_noise(scale=1.35, detail=3.5, noise_type="FBM", loc=(-160, -1660))
        floor_hw = _madd(width_n, 0.16, 0.11, loc=(520, -1560))
        cliff_top = _math("ADD", floor_hw, _madd(alcove_n, 0.08, 0.11, loc=(520, -1660)), loc=(680, -1600))

        # Crisp steep lower canyon cliff wall + secondary stepped upper mesa bench
        wall_t = nodes.new("ShaderNodeMapRange")
        wall_t.location = (880, -1240)
        wall_t.clamp = True
        wall_t.interpolation_type = "SMOOTHSTEP"
        wall_t.inputs["To Min"].default_value = 0.0
        wall_t.inputs["To Max"].default_value = 1.0
        links.new(d_warped, wall_t.inputs["Value"])
        links.new(floor_hw, wall_t.inputs["From Min"])
        links.new(cliff_top, wall_t.inputs["From Max"])

        upper_bench_top = _math("ADD", cliff_top, 0.18, loc=(820, -1460))
        bench_t = nodes.new("ShaderNodeMapRange")
        bench_t.location = (880, -1440)
        bench_t.clamp = True
        bench_t.interpolation_type = "SMOOTHSTEP"
        bench_t.inputs["To Min"].default_value = 0.0
        bench_t.inputs["To Max"].default_value = 1.0
        links.new(d_warped, bench_t.inputs["Value"])
        links.new(cliff_top, bench_t.inputs["From Min"])
        links.new(upper_bench_top, bench_t.inputs["From Max"])

        plateau = _madd(wall_t.outputs["Result"], 0.72, _math("MULTIPLY", bench_t.outputs["Result"], 0.28, loc=(1040, -1440)), loc=(1060, -1260))
        base = _madd(plateau, 0.72, 0.06, loc=(1200, -1240))
        # Stronger geological relief on plateau tops & cliff shoulders, cleaner flat drainage floor inside canyon bottom
        noise_amp = _madd(wall_t.outputs["Result"], 0.20, 0.12, loc=(1060, -1080))
        raw_h = _madd(n_centered, noise_amp, base, loc=(1340, -1100))
        corridor = _smooth_map(d_raw, 0.08, 0.45, 1.0, 0.0, (780, -1740))
        return raw_h, corridor

    if lf == "CRATER_CALDERA":
        r = _radial()
        dip = _smooth_map(r, 0.0, 0.55, 1.0, 0.0, (640, -1200))
        rim_in = _smooth_map(r, 0.32, 0.74, 0.0, 1.0, (640, -1380))
        rim_out = _smooth_map(r, 0.74, 1.30, 1.0, 0.0, (640, -1560))
        rim_ring = _math("MULTIPLY", rim_in, rim_out, loc=(820, -1440))
        carve_coeff = _madd(vd_pos, 0.14, 0.28, loc=(640, -1040))
        base = _math(
            "SUBTRACT",
            _madd(rim_ring, 0.52, 0.30, loc=(980, -1380)),
            _math("MULTIPLY", carve_coeff, dip, loc=(820, -1160)),
            loc=(1120, -1240),
        )
        raw_h = _madd(n_centered, 0.36, base, loc=(1260, -1100))
        corridor = _smooth_map(abs_nx, 0.06, 0.40, 1.0, 0.0, (680, -1720))
        return raw_h, corridor

    if lf == "RIDGE_PEAKS":
        back_rise = _smooth_map(ny_sock, -0.85, 0.85, 0.0, 1.0, (640, -1220))
        flank_rise = _smooth_map(abs_nx, 0.25, 1.05, 0.0, 1.0, (640, -1420))
        base = _madd(flank_rise, 0.26, _madd(back_rise, 0.32, 0.22, loc=(820, -1220)), loc=(980, -1320))
        raw_h = _madd(n_centered, 0.56, base, loc=(1140, -1120))
        corridor = _smooth_map(abs_nx, 0.06, 0.38, 1.0, 0.0, (680, -1620))
        return raw_h, corridor

    if lf == "ROLLING_PLAINS":
        r = _radial()
        gentle_bowl = _math("MULTIPLY", _smooth_map(r, 0.40, 1.25, 0.0, 1.0, (640, -1280)), 0.14, loc=(820, -1280))
        base = _math("ADD", gentle_bowl, 0.30, loc=(980, -1280))
        raw_h = _madd(n_centered, 0.46, base, loc=(1140, -1120))
        corridor = _smooth_map(abs_nx, 0.06, 0.36, 1.0, 0.0, (680, -1560))
        return raw_h, corridor

    if lf == "COAST_ISLAND":
        # Domain-warped one-sided coastline: Open Ocean (-X) -> Flat Beach Apron -> Stratified Coastal Cliffs (+X)
        coast_warp = _madd(
            _lf_noise(scale=1.1, detail=4.0, noise_type="FBM", loc=(-160, -1340)),
            0.42,
            -0.21,
            loc=(60, -1340),
        )
        coast_x = _math("ADD", nx_sock, coast_warp, loc=(260, -1340))

        # Zone 1 & 2: Open ocean drops smoothly below waterline (-X), leveling into a flat beach apron around coast_x in [-0.12..+0.16]
        ocean_to_beach = _smooth_map(coast_x, -0.68, -0.10, 0.02, 0.24, (480, -1200))
        beach_slope = _smooth_map(coast_x, -0.10, 0.16, 0.0, 0.05, (480, -1360))
        beach_shelf = _math("ADD", ocean_to_beach, beach_slope, loc=(680, -1260))

        # Zone 3: Steep coastal headlands / sea cliffs behind the beach shelf with stratified ledge steps
        cliff_raw = _smooth_map(coast_x, 0.14, 0.44, 0.0, 0.56, (480, -1520))
        cliff_steps_f = _math("FLOOR", _math("MULTIPLY", cliff_raw, 6.0, loc=(660, -1560)), loc=(800, -1560))
        cliff_stepped = _math("DIVIDE", cliff_steps_f, 6.0, loc=(940, -1560))
        cliff_shelf = _madd(cliff_raw, 0.65, _math("MULTIPLY", cliff_stepped, 0.35, loc=(940, -1420)), loc=(1080, -1480))

        upper_plateau = _smooth_map(coast_x, 0.52, 0.94, 0.0, 0.15, (680, -1700))
        base = _math("ADD", _math("ADD", beach_shelf, cliff_shelf, loc=(1140, -1320)), upper_plateau, loc=(1260, -1320))

        # Keep the beach apron genuinely flat & smooth (noise_amp ~0.06) while ruggedizing upper headlands/cliffs (~0.30)
        headland_rough_mask = _smooth_map(coast_x, 0.14, 0.42, 0.0, 1.0, (860, -1080))
        noise_amp = _madd(headland_rough_mask, 0.24, 0.06, loc=(1080, -1080))
        raw_h = _madd(n_centered, noise_amp, base, loc=(1360, -1160))

        beach_dist = _math("ABSOLUTE", _math("SUBTRACT", coast_x, 0.02, loc=(480, -1720)), loc=(640, -1720))
        corridor = _smooth_map(beach_dist, 0.06, 0.40, 1.0, 0.0, (820, -1720))
        return raw_h, corridor

    # Default: VALLEY_RIVER (open meandering river flowing continuously through -Y and +Y edges, ZERO square edge_rim!)
    y_phase = _madd(ny_sock, 2.4, seed_sock, loc=(-160, -1240))
    val_warp = _madd(_lf_noise(scale=1.2, detail=4.0, noise_type="FBM", loc=(-160, -1380)), 0.20, -0.10, loc=(40, -1380))
    cx = _math("ADD", _math("MULTIPLY", _math("SINE", y_phase, loc=(20, -1240)), 0.20, loc=(180, -1240)), val_warp, loc=(280, -1240))
    d = _math("ABSOLUTE", _math("SUBTRACT", nx_sock, cx, loc=(380, -1240)), loc=(500, -1240))
    val_width_n = _lf_noise(scale=1.4, detail=3.5, noise_type="FBM", loc=(-160, -1520))
    chan_hw = _madd(val_width_n, 0.16, 0.24, loc=(480, -1380))
    chan_map = nodes.new("ShaderNodeMapRange")
    chan_map.location = (660, -1220)
    chan_map.clamp = True
    chan_map.interpolation_type = "SMOOTHSTEP"
    chan_map.inputs["From Min"].default_value = 0.0
    chan_map.inputs["To Min"].default_value = 1.0
    chan_map.inputs["To Max"].default_value = 0.0
    links.new(d, chan_map.inputs["Value"])
    links.new(chan_hw, chan_map.inputs["From Max"])
    chan = chan_map.outputs["Result"]
    wall = _smooth_map(d, 0.24, 1.05, 0.0, 1.0, (660, -1400))
    carve_coeff = _madd(vd_pos, 0.16, 0.34, loc=(660, -1040))
    carve_term = _math("MULTIPLY", carve_coeff, chan, loc=(940, -1140))
    wall_rim = _madd(wall, 0.44, 0.32, loc=(840, -1360))
    base = _math("SUBTRACT", wall_rim, carve_term, loc=(1100, -1220))
    noise_amp = _math("MULTIPLY", _madd(chan, -0.55, 1.0, loc=(940, -940)), 0.36, loc=(1100, -940))
    raw_h = _madd(n_centered, noise_amp, base, loc=(1240, -960))
    corridor = _smooth_map(d, 0.08, 0.44, 1.0, 0.0, (680, -1680))
    return raw_h, corridor


def create_layout_spline_objects(
    spec: BiomeSpec,
    collection: bpy.types.Collection,
) -> dict[str, Any]:
    """Create selectable Blender CURVE objects for PATH/RIVER splines and an Empty for HERO_CLEARING."""
    half = float(spec.terrain.size) * 0.5
    info: dict[str, Any] = {
        "path_obj": None,
        "path_width": 3.5,
        "path_depth": 0.35,
        "river_obj": None,
        "river_width": 6.0,
        "river_depth": 1.6,
        "clearing_obj": None,
        "clearing_center_xy": (0.0, 0.0),
        "clearing_radius": 0.0,
        "clearing_flatten": 0.0,
    }

    for stale_name in ("AI_Biome_Spline_Path", "AI_Biome_Spline_River", "AI_Biome_Hero_Clearing"):
        old = bpy.data.objects.get(stale_name)
        if old is not None:
            bpy.data.objects.remove(old, do_unlink=True)

    for sp in spec.splines:
        if len(sp.points_xy) < 2:
            continue
        role = (sp.role or "PATH").strip().upper()
        if role == "PATH" and info["path_obj"] is None:
            obj_name = "AI_Biome_Spline_Path"
            key_prefix = "path"
        elif role == "RIVER" and info["river_obj"] is None:
            obj_name = "AI_Biome_Spline_River"
            key_prefix = "river"
        else:
            continue

        curve_data = bpy.data.curves.new(name=f"{obj_name}_Curve", type="CURVE")
        curve_data.dimensions = "3D"
        curve_data.resolution_u = 16
        spline = curve_data.splines.new(type="NURBS")
        spline.points.add(len(sp.points_xy) - 1)
        for idx, (nx, ny) in enumerate(sp.points_xy):
            spline.points[idx].co = (float(nx) * half, float(ny) * half, 0.0, 1.0)
        spline.use_endpoint_u = True
        spline.order_u = min(4, len(sp.points_xy))

        c_obj = bpy.data.objects.new(obj_name, curve_data)
        c_obj.display_type = "WIRE"
        c_obj.hide_render = True
        if hasattr(c_obj, "visible_camera"):
            c_obj.visible_camera = False
        link_object_exclusively(c_obj, collection)

        info[f"{key_prefix}_obj"] = c_obj
        info[f"{key_prefix}_width"] = float(sp.width_m)
        info[f"{key_prefix}_depth"] = float(sp.carve_depth)

    for zn in spec.zones:
        if (zn.role or "").strip().upper() == "HERO_CLEARING" and info["clearing_obj"] is None:
            cx = float(zn.center_xy[0]) * half
            cy = float(zn.center_xy[1]) * half
            em = bpy.data.objects.new("AI_Biome_Hero_Clearing", None)
            em.empty_display_type = "CIRCLE"
            em.empty_display_size = float(zn.radius_m)
            em.location = (cx, cy, 0.0)
            em.hide_render = True
            link_object_exclusively(em, collection)

            info["clearing_obj"] = em
            info["clearing_center_xy"] = (cx, cy)
            info["clearing_radius"] = float(zn.radius_m)
            info["clearing_flatten"] = float(zn.flatten_strength)
            break

    return info


def create_terrain_node_group(
    spec: TerrainSpec,
    material: bpy.types.Material,
    atmosphere: AtmosphereSpec | None = None,
    performance_tier: str = "BALANCED",
    layout_info: dict[str, Any] | None = None,
    group_name: str = "AI_Biome_Terrain_GN",
) -> bpy.types.NodeTree:
    """Create multi-landform terrain GN group with strict [0..height_scale] Z-normalization and ecological attributes."""
    existing = bpy.data.node_groups.get(group_name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    budget = get_performance_budget(performance_tier)
    vp_res = int(budget["viewport_subdivisions"])
    render_res = max(vp_res, int(budget["render_subdivisions"]))
    vp_subdiv = int(budget.get("viewport_subdiv_level", 1))
    render_subdiv = max(vp_subdiv, int(budget.get("render_subdiv_level", 2)))

    atmo = atmosphere or AtmosphereSpec()
    has_surface = atmo.water_type != "NONE"
    has_liquid_water = atmo.water_type == "WATER"
    water_level_z = spec.height_scale * atmo.water_level_ratio if has_surface else -100.0

    ng = bpy.data.node_groups.new(name=group_name, type="GeometryNodeTree")
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True

    # Exposed live modifier sliders
    add_interface_socket(ng, "Geometry", "INPUT", "NodeSocketGeometry")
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
    add_interface_socket(ng, "Erosion Mix", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.0, max_value=2.0)
    add_interface_socket(ng, "Bake Base Grid", "INPUT", "NodeSocketBool", default_value=False)
    add_interface_socket(ng, "Water Level Z", "INPUT", "NodeSocketFloat", default_value=water_level_z, min_value=-200.0, max_value=200.0)
    add_interface_socket(ng, "Has Surface Plane", "INPUT", "NodeSocketBool", default_value=has_surface)
    add_interface_socket(ng, "Has Liquid Water", "INPUT", "NodeSocketBool", default_value=has_liquid_water)
    add_interface_socket(ng, "Seed", "INPUT", "NodeSocketFloat", default_value=float(spec.seed), min_value=0.0, max_value=100000.0)
    add_interface_socket(ng, "Terrain Material", "INPUT", "NodeSocketMaterial", default_value=material)

    l_info = layout_info or {}
    path_spline_obj = l_info.get("path_obj")
    river_spline_obj = l_info.get("river_obj")
    clearing_center = l_info.get("clearing_center_xy", (0.0, 0.0))
    clearing_radius = float(l_info.get("clearing_radius", 0.0))
    clearing_flatten = float(l_info.get("clearing_flatten", 0.0))

    if path_spline_obj is not None:
        add_interface_socket(ng, "Path Spline", "INPUT", "NodeSocketObject", default_value=path_spline_obj)
        add_interface_socket(ng, "Path Width", "INPUT", "NodeSocketFloat", default_value=float(l_info.get("path_width", 3.5)), min_value=1.0, max_value=24.0)
        add_interface_socket(ng, "Path Depth", "INPUT", "NodeSocketFloat", default_value=float(l_info.get("path_depth", 0.35)), min_value=-2.0, max_value=4.0)
    if river_spline_obj is not None:
        add_interface_socket(ng, "River Spline", "INPUT", "NodeSocketObject", default_value=river_spline_obj)
        add_interface_socket(ng, "River Width", "INPUT", "NodeSocketFloat", default_value=float(l_info.get("river_width", 6.0)), min_value=1.5, max_value=28.0)
        add_interface_socket(ng, "River Depth", "INPUT", "NodeSocketFloat", default_value=float(l_info.get("river_depth", 1.6)), min_value=-2.0, max_value=6.0)
    add_interface_socket(ng, "Hero Clearing Center", "INPUT", "NodeSocketVector", default_value=(float(clearing_center[0]), float(clearing_center[1]), 0.0))
    add_interface_socket(ng, "Hero Clearing Radius", "INPUT", "NodeSocketFloat", default_value=clearing_radius, min_value=0.0, max_value=60.0)
    add_interface_socket(ng, "Hero Flatten", "INPUT", "NodeSocketFloat", default_value=clearing_flatten, min_value=0.0, max_value=1.0)

    nodes = ng.nodes
    links = ng.links

    group_in = nodes.new("NodeGroupInput")
    group_in.location = (-1800, 0)

    group_out = nodes.new("NodeGroupOutput")
    group_out.location = (3100, 260)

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

    # 2. Base Grid: use baked unit-XY erosion mesh (scaled live by Size) when populated, else fallback MeshGrid
    dom_in = nodes.new("GeometryNodeAttributeDomainSize")
    set_enum_safe(dom_in, "component", ("MESH",))
    dom_in.location = (-1560, 660)
    links.new(group_in.outputs["Geometry"], dom_in.inputs["Geometry"])

    has_base_mesh = nodes.new("FunctionNodeCompare")
    has_base_mesh.data_type = "INT"
    has_base_mesh.operation = "GREATER_THAN"
    has_base_mesh.location = (-1360, 660)
    links.new(get_socket(dom_in.outputs, "Point Count", socket_type="INT"), get_socket(has_base_mesh.inputs, "A", socket_type="INT"))
    get_socket(has_base_mesh.inputs, "B", socket_type="INT").default_value = 0

    size_scale_vec = nodes.new("ShaderNodeCombineXYZ")
    size_scale_vec.location = (-1360, 520)
    links.new(group_in.outputs["Size"], size_scale_vec.inputs["X"])
    links.new(group_in.outputs["Size"], size_scale_vec.inputs["Y"])
    size_scale_vec.inputs["Z"].default_value = 1.0

    scale_base = nodes.new("GeometryNodeTransform")
    scale_base.location = (-1140, 540)
    links.new(group_in.outputs["Geometry"], scale_base.inputs["Geometry"])
    links.new(size_scale_vec.outputs["Vector"], scale_base.inputs["Scale"])

    grid = nodes.new("GeometryNodeMeshGrid")
    grid.location = (-1120, 320)
    links.new(group_in.outputs["Size"], grid.inputs["Size X"])
    links.new(group_in.outputs["Size"], grid.inputs["Size Y"])
    links.new(res_out, grid.inputs["Vertices X"])
    links.new(res_out, grid.inputs["Vertices Y"])

    fallback_grid = grid.outputs["Mesh"]
    if "UV Map" in grid.outputs:
        store_uv = nodes.new("GeometryNodeStoreNamedAttribute")
        set_enum_safe(store_uv, "data_type", ("FLOAT2", "FLOAT_VECTOR"))
        store_uv.domain = "CORNER"
        store_uv.location = (-920, 320)
        store_uv.inputs["Name"].default_value = "UVMap"
        links.new(fallback_grid, store_uv.inputs["Geometry"])
        links.new(grid.outputs["UV Map"], get_socket(store_uv.inputs, "Value", socket_type="VECTOR"))
        fallback_grid = store_uv.outputs["Geometry"]

    base_geo_sw = nodes.new("GeometryNodeSwitch")
    base_geo_sw.input_type = "GEOMETRY"
    base_geo_sw.location = (-720, 420)
    links.new(has_base_mesh.outputs["Result"], base_geo_sw.inputs["Switch"])
    links.new(fallback_grid, get_socket(base_geo_sw.inputs, "False", socket_type="GEOMETRY"))
    links.new(scale_base.outputs["Geometry"], get_socket(base_geo_sw.inputs, "True", socket_type="GEOMETRY"))
    geom_stream = get_socket(base_geo_sw.outputs, "Output", socket_type="GEOMETRY")

    # 3. Seeded XY coordinates + normalized [-1..1] coordinates (nx, ny)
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

    sep_pos = nodes.new("ShaderNodeSeparateXYZ")
    sep_pos.location = (-1140, -1240)
    links.new(pos.outputs["Position"], sep_pos.inputs["Vector"])

    half_size = nodes.new("ShaderNodeMath")
    half_size.operation = "MULTIPLY"
    half_size.location = (-1140, -1420)
    half_size.inputs[1].default_value = 0.5
    links.new(group_in.outputs["Size"], half_size.inputs[0])

    safe_half = nodes.new("ShaderNodeMath")
    safe_half.operation = "MAXIMUM"
    safe_half.location = (-960, -1420)
    safe_half.inputs[1].default_value = 1.0
    links.new(half_size.outputs["Value"], safe_half.inputs[0])

    nx_node = nodes.new("ShaderNodeMath")
    nx_node.operation = "DIVIDE"
    nx_node.location = (-740, -1200)
    links.new(sep_pos.outputs["X"], nx_node.inputs[0])
    links.new(safe_half.outputs["Value"], nx_node.inputs[1])

    ny_node = nodes.new("ShaderNodeMath")
    ny_node.operation = "DIVIDE"
    ny_node.location = (-740, -1360)
    links.new(sep_pos.outputs["Y"], ny_node.inputs[0])
    links.new(safe_half.outputs["Value"], ny_node.inputs[1])

    # 4. Macro geological noise (capped roughness prevents jagged sawtooth needle spikes)
    macro_noise = nodes.new("ShaderNodeTexNoise")
    macro_noise.location = (-660, -120)
    macro_noise.noise_dimensions = "3D"
    set_enum_safe(macro_noise, "noise_type", (spec.noise_type, "FBM"))
    if hasattr(macro_noise, "normalize"):
        macro_noise.normalize = True
    macro_noise.inputs["Detail"].default_value = min(7.5, spec.macro_detail)
    macro_noise.inputs["Roughness"].default_value = min(0.58, spec.macro_roughness)
    if "Lacunarity" in macro_noise.inputs:
        macro_noise.inputs["Lacunarity"].default_value = min(2.25, spec.macro_lacunarity)
    macro_noise.inputs["Distortion"].default_value = spec.macro_distortion
    links.new(sample_pos.outputs["Vector"], macro_noise.inputs["Vector"])
    links.new(group_in.outputs["Macro Scale"], macro_noise.inputs["Scale"])

    # 5. Secondary erosion/detail noise + fine geological micro-relief
    detail_noise = nodes.new("ShaderNodeTexNoise")
    detail_noise.location = (-660, -440)
    detail_noise.noise_dimensions = "3D"
    set_enum_safe(detail_noise, "noise_type", ("FBM",))
    if hasattr(detail_noise, "normalize"):
        detail_noise.normalize = True
    detail_noise.inputs["Scale"].default_value = spec.detail_scale
    detail_noise.inputs["Detail"].default_value = 6.0
    detail_noise.inputs["Roughness"].default_value = 0.58
    links.new(sample_pos.outputs["Vector"], detail_noise.inputs["Vector"])

    micro_rock_noise = nodes.new("ShaderNodeTexNoise")
    micro_rock_noise.location = (-660, -760)
    micro_rock_noise.noise_dimensions = "3D"
    set_enum_safe(micro_rock_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(micro_rock_noise, "normalize"):
        micro_rock_noise.normalize = True
    micro_rock_noise.inputs["Scale"].default_value = max(0.14, spec.detail_scale * 2.2)
    micro_rock_noise.inputs["Detail"].default_value = 6.5
    micro_rock_noise.inputs["Roughness"].default_value = 0.56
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

    combined_h = nodes.new("ShaderNodeMath")
    combined_h.operation = "ADD"
    combined_h.use_clamp = True
    combined_h.location = (60, -240)
    links.new(macro_noise.outputs["Fac"], combined_h.inputs[0])
    links.new(detail_scaled.outputs["Value"], combined_h.inputs[1])

    # 6. Geological terracing
    safe_steps = nodes.new("ShaderNodeMath")
    safe_steps.operation = "MAXIMUM"
    safe_steps.location = (-40, -640)
    safe_steps.inputs[1].default_value = 1.0
    links.new(group_in.outputs["Terrace Steps"], safe_steps.inputs[0])

    has_terrace = nodes.new("ShaderNodeMath")
    has_terrace.operation = "GREATER_THAN"
    has_terrace.location = (-40, -820)
    has_terrace.inputs[1].default_value = 0.5
    links.new(group_in.outputs["Terrace Steps"], has_terrace.inputs[0])

    effective_terrace_fac = nodes.new("ShaderNodeMath")
    effective_terrace_fac.operation = "MULTIPLY"
    effective_terrace_fac.use_clamp = True
    effective_terrace_fac.location = (140, -740)
    links.new(has_terrace.outputs["Value"], effective_terrace_fac.inputs[0])
    links.new(group_in.outputs["Terrace Strength"], effective_terrace_fac.inputs[1])

    h_mul_steps = nodes.new("ShaderNodeMath")
    h_mul_steps.operation = "MULTIPLY"
    h_mul_steps.location = (140, -440)
    links.new(combined_h.outputs["Value"], h_mul_steps.inputs[0])
    links.new(safe_steps.outputs["Value"], h_mul_steps.inputs[1])

    h_floor = nodes.new("ShaderNodeMath")
    h_floor.operation = "FLOOR"
    h_floor.location = (260, -440)
    links.new(h_mul_steps.outputs["Value"], h_floor.inputs[0])

    # Crisp sedimentary bench + sharp vertical cliff riser (70% flat bench, 30% sharp rock step)
    h_frac = nodes.new("ShaderNodeMath")
    h_frac.operation = "SUBTRACT"
    h_frac.location = (260, -600)
    links.new(h_mul_steps.outputs["Value"], h_frac.inputs[0])
    links.new(h_floor.outputs["Value"], h_frac.inputs[1])

    riser_map = nodes.new("ShaderNodeMapRange")
    riser_map.location = (400, -600)
    riser_map.clamp = True
    riser_map.interpolation_type = "SMOOTHSTEP"
    riser_map.inputs["From Min"].default_value = 0.70
    riser_map.inputs["From Max"].default_value = 0.98
    riser_map.inputs["To Min"].default_value = 0.0
    riser_map.inputs["To Max"].default_value = 1.0
    links.new(h_frac.outputs["Value"], riser_map.inputs["Value"])

    step_plus_riser = nodes.new("ShaderNodeMath")
    step_plus_riser.operation = "ADD"
    step_plus_riser.location = (400, -440)
    links.new(h_floor.outputs["Value"], step_plus_riser.inputs[0])
    links.new(riser_map.outputs["Result"], step_plus_riser.inputs[1])

    h_terraced = nodes.new("ShaderNodeMath")
    h_terraced.operation = "DIVIDE"
    h_terraced.location = (520, -440)
    links.new(step_plus_riser.outputs["Value"], h_terraced.inputs[0])
    links.new(safe_steps.outputs["Value"], h_terraced.inputs[1])

    mix_terrace = nodes.new("ShaderNodeMix")
    mix_terrace.data_type = "FLOAT"
    mix_terrace.location = (580, -240)
    links.new(effective_terrace_fac.outputs["Value"], get_socket(mix_terrace.inputs, "Factor", socket_type="VALUE"))
    links.new(combined_h.outputs["Value"], get_socket(mix_terrace.inputs, "A", socket_type="VALUE"))
    links.new(h_terraced.outputs["Value"], get_socket(mix_terrace.inputs, "B", socket_type="VALUE"))

    # 7. Multi-Biome Landform Macro Shaping (7 topologies)
    raw_h_sock, corridor_sock = _build_landform_shaping(
        nodes=nodes,
        links=links,
        landform_type=spec.landform_type,
        nx_sock=nx_node.outputs["Value"],
        ny_sock=ny_node.outputs["Value"],
        terraced_noise_sock=get_socket(mix_terrace.outputs, "Result", socket_type="VALUE"),
        valley_depth_sock=group_in.outputs["Valley Depth"],
        seed_sock=group_in.outputs["Seed"],
    )

    # 7b. Exact Post-Shaping Z-Range Normalization via AttributeStatistic -> [0.0 .. 1.0]
    # Guarantees water_level_ratio always behaves predictably without flooding 85% of the tile!
    h_stat = nodes.new("GeometryNodeAttributeStatistic")
    h_stat.data_type = "FLOAT"
    h_stat.domain = "POINT"
    h_stat.location = (1320, -680)
    links.new(geom_stream, h_stat.inputs["Geometry"])
    links.new(raw_h_sock, get_socket(h_stat.inputs, "Attribute", socket_type="VALUE"))

    min_plus_eps = nodes.new("ShaderNodeMath")
    min_plus_eps.operation = "ADD"
    min_plus_eps.location = (1500, -820)
    min_plus_eps.inputs[1].default_value = 0.05
    links.new(h_stat.outputs["Min"], min_plus_eps.inputs[0])

    safe_max = nodes.new("ShaderNodeMath")
    safe_max.operation = "MAXIMUM"
    safe_max.location = (1660, -760)
    links.new(h_stat.outputs["Max"], safe_max.inputs[0])
    links.new(min_plus_eps.outputs["Value"], safe_max.inputs[1])

    norm_h_map = nodes.new("ShaderNodeMapRange")
    norm_h_map.location = (1840, -680)
    norm_h_map.clamp = True
    norm_h_map.inputs["To Min"].default_value = 0.0
    norm_h_map.inputs["To Max"].default_value = 1.0
    links.new(raw_h_sock, norm_h_map.inputs["Value"])
    links.new(h_stat.outputs["Min"], norm_h_map.inputs["From Min"])
    links.new(safe_max.outputs["Value"], norm_h_map.inputs["From Max"])

    # 1-pass light blur removes single-vertex needle spikes while keeping canyon rims & rock ledges crisp
    smooth_h = nodes.new("GeometryNodeBlurAttribute")
    smooth_h.data_type = "FLOAT"
    smooth_h.location = (2020, -680)
    smooth_h.inputs["Iterations"].default_value = 1
    if "Weight" in smooth_h.inputs:
        smooth_h.inputs["Weight"].default_value = 0.45
    links.new(norm_h_map.outputs["Result"], get_socket(smooth_h.inputs, "Value", socket_type="VALUE"))

    # Detect steep cliff/rim transitions (|norm_h - smooth_h|) to inject fractured rocky edge breakup along rims & cliffs
    h_diff = nodes.new("ShaderNodeMath")
    h_diff.operation = "SUBTRACT"
    h_diff.location = (2020, -860)
    links.new(norm_h_map.outputs["Result"], h_diff.inputs[0])
    links.new(get_socket(smooth_h.outputs, "Value", socket_type="VALUE"), h_diff.inputs[1])

    h_diff_abs = nodes.new("ShaderNodeMath")
    h_diff_abs.operation = "ABSOLUTE"
    h_diff_abs.location = (2160, -860)
    links.new(h_diff.outputs["Value"], h_diff_abs.inputs[0])

    cliff_edge_boost = nodes.new("ShaderNodeMapRange")
    cliff_edge_boost.location = (2300, -860)
    cliff_edge_boost.clamp = True
    cliff_edge_boost.interpolation_type = "SMOOTHSTEP"
    cliff_edge_boost.inputs["From Min"].default_value = 0.003
    cliff_edge_boost.inputs["From Max"].default_value = 0.028
    cliff_edge_boost.inputs["To Min"].default_value = 0.024
    cliff_edge_boost.inputs["To Max"].default_value = 0.095
    links.new(h_diff_abs.outputs["Value"], cliff_edge_boost.inputs["Value"])

    # Add crisp, slope-boosted fractured rocky edge detail back on top
    micro_centered = nodes.new("ShaderNodeMath")
    micro_centered.operation = "SUBTRACT"
    micro_centered.location = (-200, -760)
    micro_centered.inputs[1].default_value = 0.5
    links.new(micro_rock_noise.outputs["Fac"], micro_centered.inputs[0])

    micro_scaled = nodes.new("ShaderNodeMath")
    micro_scaled.operation = "MULTIPLY"
    micro_scaled.location = (2460, -880)
    links.new(micro_centered.outputs["Value"], micro_scaled.inputs[0])
    links.new(cliff_edge_boost.outputs["Result"], micro_scaled.inputs[1])

    # Blend 30% of crisp pre-blur terrace/rim profile back so canyon rims read as sharp rock ledges
    crisp_blend = nodes.new("ShaderNodeMix")
    crisp_blend.data_type = "FLOAT"
    crisp_blend.location = (2180, -660)
    get_socket(crisp_blend.inputs, "Factor", socket_type="VALUE").default_value = 0.30
    links.new(get_socket(smooth_h.outputs, "Value", socket_type="VALUE"), get_socket(crisp_blend.inputs, "A", socket_type="VALUE"))
    links.new(norm_h_map.outputs["Result"], get_socket(crisp_blend.inputs, "B", socket_type="VALUE"))

    final_norm_h = nodes.new("ShaderNodeMath")
    final_norm_h.operation = "ADD"
    final_norm_h.use_clamp = True
    final_norm_h.location = (2340, -660)
    links.new(get_socket(crisp_blend.outputs, "Result", socket_type="VALUE"), final_norm_h.inputs[0])
    links.new(micro_scaled.outputs["Value"], final_norm_h.inputs[1])

    # 8. Scale to exact [0 .. Height Scale], layer baked hydraulic/thermal erosion delta, and displace Z
    world_z = nodes.new("ShaderNodeMath")
    world_z.operation = "MULTIPLY"
    world_z.location = (2380, -440)
    links.new(final_norm_h.outputs["Value"], world_z.inputs[0])
    links.new(group_in.outputs["Height Scale"], world_z.inputs[1])

    erode_delta_attr = nodes.new("GeometryNodeInputNamedAttribute")
    erode_delta_attr.data_type = "FLOAT"
    erode_delta_attr.location = (2200, -240)
    erode_delta_attr.inputs["Name"].default_value = "_erosion_delta_norm"

    erode_scaled = nodes.new("ShaderNodeMath")
    erode_scaled.operation = "MULTIPLY"
    erode_scaled.location = (2380, -240)
    links.new(get_socket(erode_delta_attr.outputs, "Attribute", socket_type="VALUE"), erode_scaled.inputs[0])
    links.new(group_in.outputs["Height Scale"], erode_scaled.inputs[1])

    erode_mixed = nodes.new("ShaderNodeMath")
    erode_mixed.operation = "MULTIPLY"
    erode_mixed.location = (2520, -240)
    links.new(erode_scaled.outputs["Value"], erode_mixed.inputs[0])
    links.new(group_in.outputs["Erosion Mix"], erode_mixed.inputs[1])

    erode_bake_sw = nodes.new("GeometryNodeSwitch")
    erode_bake_sw.input_type = "FLOAT"
    erode_bake_sw.location = (2660, -240)
    links.new(group_in.outputs["Bake Base Grid"], erode_bake_sw.inputs["Switch"])
    links.new(erode_mixed.outputs["Value"], get_socket(erode_bake_sw.inputs, "False", socket_type="VALUE"))
    get_socket(erode_bake_sw.inputs, "True", socket_type="VALUE").default_value = 0.0

    displaced_z = nodes.new("ShaderNodeMath")
    displaced_z.operation = "ADD"
    displaced_z.location = (2800, -340)
    links.new(world_z.outputs["Value"], displaced_z.inputs[0])
    links.new(get_socket(erode_bake_sw.outputs, "Output", socket_type="VALUE"), displaced_z.inputs[1])
    cur_z_sock = displaced_z.outputs["Value"]

    # 8a. Live 2D XY Spatial Spline (Path / River) & Hero Clearing Masks + Carving / Leveling
    pos_xy = nodes.new("ShaderNodeCombineXYZ")
    pos_xy.location = (2400, -1160)
    links.new(sep_pos.outputs["X"], pos_xy.inputs["X"])
    links.new(sep_pos.outputs["Y"], pos_xy.inputs["Y"])
    pos_xy.inputs["Z"].default_value = 0.0

    def _build_spline_mask(obj_sock_name: str, width_sock_name: str, y_base: float):
        sp_info = nodes.new("GeometryNodeObjectInfo")
        sp_info.transform_space = "RELATIVE"
        sp_info.location = (2200, y_base)
        links.new(group_in.outputs[obj_sock_name], sp_info.inputs["Object"])

        sp_c2m = nodes.new("GeometryNodeCurveToMesh")
        sp_c2m.location = (2380, y_base)
        links.new(sp_info.outputs["Geometry"], sp_c2m.inputs["Curve"])

        sp_prox = nodes.new("GeometryNodeProximity")
        sp_prox.target_element = "EDGES"
        sp_prox.location = (2560, y_base)
        links.new(sp_c2m.outputs["Mesh"], sp_prox.inputs["Geometry"])
        links.new(pos_xy.outputs["Vector"], sp_prox.inputs["Source Position"])

        sp_half_w = nodes.new("ShaderNodeMath")
        sp_half_w.operation = "MULTIPLY"
        sp_half_w.location = (2560, y_base - 180)
        sp_half_w.inputs[1].default_value = 0.5
        links.new(group_in.outputs[width_sock_name], sp_half_w.inputs[0])

        sp_mask = nodes.new("ShaderNodeMapRange")
        sp_mask.location = (2760, y_base)
        sp_mask.clamp = True
        sp_mask.interpolation_type = "SMOOTHSTEP"
        sp_mask.inputs["From Min"].default_value = 0.0
        sp_mask.inputs["To Min"].default_value = 1.0
        sp_mask.inputs["To Max"].default_value = 0.0
        links.new(sp_prox.outputs["Distance"], sp_mask.inputs["Value"])
        links.new(sp_half_w.outputs["Value"], sp_mask.inputs["From Max"])
        return sp_mask.outputs["Result"], sp_prox.outputs["Distance"]

    # Hero Clearing circular 2D mask (computed first so path_mask fades cleanly at clearing entrance!)
    cl_dist = nodes.new("ShaderNodeVectorMath")
    cl_dist.operation = "DISTANCE"
    cl_dist.location = (2560, -1980)
    links.new(pos_xy.outputs["Vector"], cl_dist.inputs[0])
    links.new(group_in.outputs["Hero Clearing Center"], cl_dist.inputs[1])

    cl_safe_r = nodes.new("ShaderNodeMath")
    cl_safe_r.operation = "MAXIMUM"
    cl_safe_r.location = (2560, -2140)
    cl_safe_r.inputs[1].default_value = 0.001
    links.new(group_in.outputs["Hero Clearing Radius"], cl_safe_r.inputs[0])

    cl_has = nodes.new("ShaderNodeMath")
    cl_has.operation = "GREATER_THAN"
    cl_has.location = (2740, -2140)
    cl_has.inputs[1].default_value = 0.05
    links.new(group_in.outputs["Hero Clearing Radius"], cl_has.inputs[0])

    cl_map = nodes.new("ShaderNodeMapRange")
    cl_map.location = (2740, -1960)
    cl_map.clamp = True
    cl_map.interpolation_type = "SMOOTHSTEP"
    cl_map.inputs["From Min"].default_value = 0.0
    cl_map.inputs["To Min"].default_value = 1.0
    cl_map.inputs["To Max"].default_value = 0.0
    links.new(cl_dist.outputs["Value"], cl_map.inputs["Value"])
    links.new(cl_safe_r.outputs["Value"], cl_map.inputs["From Max"])

    cl_mask_mul = nodes.new("ShaderNodeMath")
    cl_mask_mul.operation = "MULTIPLY"
    cl_mask_mul.use_clamp = True
    cl_mask_mul.location = (2920, -1980)
    links.new(cl_map.outputs["Result"], cl_mask_mul.inputs[0])
    links.new(cl_has.outputs["Value"], cl_mask_mul.inputs[1])
    clearing_mask_sock = cl_mask_mul.outputs["Value"]

    if path_spline_obj is not None:
        raw_path_mask, path_dist_sock = _build_spline_mask("Path Spline", "Path Width", -1320)
        # Fade path_mask smoothly to 0.0 inside HERO_CLEARING (> 0.5) so the trail opens into the clearing cleanly!
        cl_path_fade = nodes.new("ShaderNodeMapRange")
        cl_path_fade.location = (2920, -1480)
        cl_path_fade.clamp = True
        cl_path_fade.interpolation_type = "SMOOTHSTEP"
        cl_path_fade.inputs["From Min"].default_value = 0.35
        cl_path_fade.inputs["From Max"].default_value = 0.72
        cl_path_fade.inputs["To Min"].default_value = 1.0
        cl_path_fade.inputs["To Max"].default_value = 0.0
        links.new(clearing_mask_sock, cl_path_fade.inputs["Value"])

        path_faded = nodes.new("ShaderNodeMath")
        path_faded.operation = "MULTIPLY"
        path_faded.use_clamp = True
        path_faded.location = (3100, -1380)
        links.new(raw_path_mask, path_faded.inputs[0])
        links.new(cl_path_fade.outputs["Result"], path_faded.inputs[1])
        path_mask_sock = path_faded.outputs["Value"]

        # Gently flatten trail cross-section toward local smoothed elevation so the footpath cuts a walkable bench
        trail_blur_z = nodes.new("GeometryNodeBlurAttribute")
        trail_blur_z.data_type = "FLOAT"
        trail_blur_z.location = (3100, -1180)
        trail_blur_z.inputs["Iterations"].default_value = 10
        if "Weight" in trail_blur_z.inputs:
            trail_blur_z.inputs["Weight"].default_value = 1.0
        links.new(cur_z_sock, get_socket(trail_blur_z.inputs, "Value", socket_type="VALUE"))

        path_level_fac = nodes.new("ShaderNodeMath")
        path_level_fac.operation = "MULTIPLY"
        path_level_fac.use_clamp = True
        path_level_fac.location = (3260, -1180)
        path_level_fac.inputs[1].default_value = 0.72
        links.new(path_mask_sock, path_level_fac.inputs[0])

        trail_level_mix = nodes.new("ShaderNodeMix")
        trail_level_mix.data_type = "FLOAT"
        trail_level_mix.location = (2960, -340)
        links.new(path_level_fac.outputs["Value"], get_socket(trail_level_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(cur_z_sock, get_socket(trail_level_mix.inputs, "A", socket_type="VALUE"))
        links.new(get_socket(trail_blur_z.outputs, "Value", socket_type="VALUE"), get_socket(trail_level_mix.inputs, "B", socket_type="VALUE"))

        path_recess_depth = nodes.new("ShaderNodeMath")
        path_recess_depth.operation = "MULTIPLY"
        path_recess_depth.location = (3260, -1460)
        path_recess_depth.inputs[1].default_value = 0.65
        links.new(group_in.outputs["Path Depth"], path_recess_depth.inputs[0])

        path_carve = nodes.new("ShaderNodeMath")
        path_carve.operation = "MULTIPLY"
        path_carve.location = (3420, -1380)
        links.new(path_mask_sock, path_carve.inputs[0])
        links.new(path_recess_depth.outputs["Value"], path_carve.inputs[1])

        z_after_path = nodes.new("ShaderNodeMath")
        z_after_path.operation = "SUBTRACT"
        z_after_path.location = (3120, -340)
        links.new(get_socket(trail_level_mix.outputs, "Result", socket_type="VALUE"), z_after_path.inputs[0])
        links.new(path_carve.outputs["Value"], z_after_path.inputs[1])
        cur_z_sock = z_after_path.outputs["Value"]
    else:
        path_zero = nodes.new("ShaderNodeValue")
        path_zero.location = (2760, -1320)
        path_zero.outputs[0].default_value = 0.0
        path_mask_sock = path_zero.outputs[0]

        path_far = nodes.new("ShaderNodeValue")
        path_far.location = (2760, -1440)
        path_far.outputs[0].default_value = 999.0
        path_dist_sock = path_far.outputs[0]

    if river_spline_obj is not None:
        river_mask_sock, _ = _build_spline_mask("River Spline", "River Width", -1660)
        river_carve = nodes.new("ShaderNodeMath")
        river_carve.operation = "MULTIPLY"
        river_carve.location = (2940, -1660)
        links.new(river_mask_sock, river_carve.inputs[0])
        links.new(group_in.outputs["River Depth"], river_carve.inputs[1])

        z_after_river = nodes.new("ShaderNodeMath")
        z_after_river.operation = "SUBTRACT"
        z_after_river.location = (3220, -340)
        links.new(cur_z_sock, z_after_river.inputs[0])
        links.new(river_carve.outputs["Value"], z_after_river.inputs[1])
        cur_z_sock = z_after_river.outputs["Value"]

    # Gently level ground inside HERO_CLEARING toward local blurred elevation
    cl_blur_z = nodes.new("GeometryNodeBlurAttribute")
    cl_blur_z.data_type = "FLOAT"
    cl_blur_z.location = (2920, -1800)
    cl_blur_z.inputs["Iterations"].default_value = 14
    links.new(cur_z_sock, get_socket(cl_blur_z.inputs, "Value", socket_type="VALUE"))

    cl_flat_fac = nodes.new("ShaderNodeMath")
    cl_flat_fac.operation = "MULTIPLY"
    cl_flat_fac.use_clamp = True
    cl_flat_fac.location = (3100, -1960)
    links.new(clearing_mask_sock, cl_flat_fac.inputs[0])
    links.new(group_in.outputs["Hero Flatten"], cl_flat_fac.inputs[1])

    cl_z_mix = nodes.new("ShaderNodeMix")
    cl_z_mix.data_type = "FLOAT"
    cl_z_mix.location = (3360, -340)
    links.new(cl_flat_fac.outputs["Value"], get_socket(cl_z_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(cur_z_sock, get_socket(cl_z_mix.inputs, "A", socket_type="VALUE"))
    links.new(get_socket(cl_blur_z.outputs, "Value", socket_type="VALUE"), get_socket(cl_z_mix.inputs, "B", socket_type="VALUE"))
    cur_z_sock = get_socket(cl_z_mix.outputs, "Result", socket_type="VALUE")

    # 8a-2. Ease steep "shark-fin" bank ridges right at the water's edge when liquid water is active
    bank_dz = nodes.new("ShaderNodeMath")
    bank_dz.operation = "SUBTRACT"
    bank_dz.location = (3120, -680)
    links.new(cur_z_sock, bank_dz.inputs[0])
    links.new(group_in.outputs["Water Level Z"], bank_dz.inputs[1])

    bank_abs_dz = nodes.new("ShaderNodeMath")
    bank_abs_dz.operation = "ABSOLUTE"
    bank_abs_dz.location = (3260, -680)
    links.new(bank_dz.outputs["Value"], bank_abs_dz.inputs[0])

    bank_prox = nodes.new("ShaderNodeMapRange")
    bank_prox.location = (3400, -680)
    bank_prox.clamp = True
    bank_prox.interpolation_type = "SMOOTHSTEP"
    bank_prox.inputs["From Min"].default_value = 0.0
    bank_prox.inputs["From Max"].default_value = 4.5
    bank_prox.inputs["To Min"].default_value = 1.0
    bank_prox.inputs["To Max"].default_value = 0.0
    links.new(bank_abs_dz.outputs["Value"], bank_prox.inputs["Value"])

    bank_prox_sw = nodes.new("GeometryNodeSwitch")
    bank_prox_sw.input_type = "FLOAT"
    bank_prox_sw.location = (3560, -680)
    links.new(group_in.outputs["Has Liquid Water"], bank_prox_sw.inputs["Switch"])
    get_socket(bank_prox_sw.inputs, "False", socket_type="VALUE").default_value = 0.0
    links.new(bank_prox.outputs["Result"], get_socket(bank_prox_sw.inputs, "True", socket_type="VALUE"))

    bank_blur_z = nodes.new("GeometryNodeBlurAttribute")
    bank_blur_z.data_type = "FLOAT"
    bank_blur_z.location = (3400, -520)
    bank_blur_z.inputs["Iterations"].default_value = 8
    if "Weight" in bank_blur_z.inputs:
        bank_blur_z.inputs["Weight"].default_value = 1.0
    links.new(cur_z_sock, get_socket(bank_blur_z.inputs, "Value", socket_type="VALUE"))

    bank_ease_fac = nodes.new("ShaderNodeMath")
    bank_ease_fac.operation = "MULTIPLY"
    bank_ease_fac.use_clamp = True
    bank_ease_fac.location = (3720, -640)
    bank_ease_fac.inputs[1].default_value = 0.45
    links.new(get_socket(bank_prox_sw.outputs, "Output", socket_type="VALUE"), bank_ease_fac.inputs[0])

    bank_z_mix = nodes.new("ShaderNodeMix")
    bank_z_mix.data_type = "FLOAT"
    bank_z_mix.location = (3520, -340)
    links.new(bank_ease_fac.outputs["Value"], get_socket(bank_z_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(cur_z_sock, get_socket(bank_z_mix.inputs, "A", socket_type="VALUE"))
    links.new(get_socket(bank_blur_z.outputs, "Value", socket_type="VALUE"), get_socket(bank_z_mix.inputs, "B", socket_type="VALUE"))
    cur_z_sock = get_socket(bank_z_mix.outputs, "Result", socket_type="VALUE")

    # 8a-3. On COAST_ISLAND, drop the open-ocean floor (-X side) cleanly below water_level_z - 8.0m before the tile edge
    # so the hero tile boundary never sits near the surface or creates a bright refraction/foam line across the ocean!
    if (spec.landform_type or "").strip().upper() == "COAST_ISLAND" and has_liquid_water:
        ocean_drop_map = nodes.new("ShaderNodeMapRange")
        ocean_drop_map.location = (3480, -140)
        ocean_drop_map.clamp = True
        ocean_drop_map.interpolation_type = "SMOOTHSTEP"
        ocean_drop_map.inputs["From Min"].default_value = -0.88
        ocean_drop_map.inputs["From Max"].default_value = -0.22
        ocean_drop_map.inputs["To Min"].default_value = 9.0
        ocean_drop_map.inputs["To Max"].default_value = 0.0
        links.new(nx_node.outputs["Value"], ocean_drop_map.inputs["Value"])

        z_after_ocean = nodes.new("ShaderNodeMath")
        z_after_ocean.operation = "SUBTRACT"
        z_after_ocean.location = (3620, -340)
        links.new(cur_z_sock, z_after_ocean.inputs[0])
        links.new(ocean_drop_map.outputs["Result"], z_after_ocean.inputs[1])
        cur_z_sock = z_after_ocean.outputs["Value"]

    offset_vec = nodes.new("ShaderNodeCombineXYZ")
    offset_vec.location = (3680, -340)
    links.new(cur_z_sock, offset_vec.inputs["Z"])

    set_pos = nodes.new("GeometryNodeSetPosition")
    set_pos.location = (40, 260)
    links.new(geom_stream, set_pos.inputs["Geometry"])
    links.new(offset_vec.outputs["Vector"], set_pos.inputs["Offset"])

    # 8b. Live LOD Subdivision: base erosion mesh is already 128/192/256, so 0 viewport / 1 render keeps 60fps + 4x crisp render!
    vp_sub_mesh = 0
    rn_sub_mesh = 1
    sub_vp_sw = nodes.new("GeometryNodeSwitch")
    sub_vp_sw.input_type = "INT"
    sub_vp_sw.location = (-120, 560)
    links.new(has_base_mesh.outputs["Result"], sub_vp_sw.inputs["Switch"])
    get_socket(sub_vp_sw.inputs, "False", socket_type="INT").default_value = vp_subdiv
    get_socket(sub_vp_sw.inputs, "True", socket_type="INT").default_value = vp_sub_mesh

    sub_rn_sw = nodes.new("GeometryNodeSwitch")
    sub_rn_sw.input_type = "INT"
    sub_rn_sw.location = (-120, 700)
    links.new(has_base_mesh.outputs["Result"], sub_rn_sw.inputs["Switch"])
    get_socket(sub_rn_sw.inputs, "False", socket_type="INT").default_value = render_subdiv
    get_socket(sub_rn_sw.inputs, "True", socket_type="INT").default_value = rn_sub_mesh

    subdiv_sw = nodes.new("GeometryNodeSwitch")
    subdiv_sw.input_type = "INT"
    subdiv_sw.location = (40, 520)
    links.new(is_vp.outputs["Is Viewport"], subdiv_sw.inputs["Switch"])
    links.new(get_socket(sub_rn_sw.outputs, "Output", socket_type="INT"), get_socket(subdiv_sw.inputs, "False", socket_type="INT"))
    links.new(get_socket(sub_vp_sw.outputs, "Output", socket_type="INT"), get_socket(subdiv_sw.inputs, "True", socket_type="INT"))

    subdiv_mesh = nodes.new("GeometryNodeSubdivideMesh")
    subdiv_mesh.location = (220, 260)
    links.new(set_pos.outputs["Geometry"], subdiv_mesh.inputs["Mesh"])
    links.new(get_socket(subdiv_sw.outputs, "Output", socket_type="INT"), subdiv_mesh.inputs["Level"])

    sub_pos = nodes.new("GeometryNodeInputPosition")
    sub_pos.location = (-20, -280)

    # 1.05m rolling hummocks/root-mounds (amp +-0.13m) + 0.38m fine soil ruts/clods (amp +-0.05m)
    hummock_n = nodes.new("ShaderNodeTexNoise")
    hummock_n.location = (140, -240)
    hummock_n.inputs["Scale"].default_value = 0.95
    hummock_n.inputs["Detail"].default_value = 5.0
    hummock_n.inputs["Roughness"].default_value = 0.56
    links.new(sub_pos.outputs["Position"], hummock_n.inputs["Vector"])

    rut_n = nodes.new("ShaderNodeTexNoise")
    rut_n.location = (140, -480)
    rut_n.inputs["Scale"].default_value = 2.6
    rut_n.inputs["Detail"].default_value = 6.0
    rut_n.inputs["Roughness"].default_value = 0.64
    links.new(sub_pos.outputs["Position"], rut_n.inputs["Vector"])

    hum_z = nodes.new("ShaderNodeMath")
    hum_z.operation = "MULTIPLY_ADD"
    hum_z.location = (340, -240)
    hum_z.inputs[1].default_value = 0.26
    hum_z.inputs[2].default_value = -0.13
    links.new(hummock_n.outputs["Fac"], hum_z.inputs[0])

    rut_z = nodes.new("ShaderNodeMath")
    rut_z.operation = "MULTIPLY_ADD"
    rut_z.location = (340, -480)
    rut_z.inputs[1].default_value = 0.10
    rut_z.inputs[2].default_value = -0.05
    links.new(rut_n.outputs["Fac"], rut_z.inputs[0])

    undul_z = nodes.new("ShaderNodeMath")
    undul_z.operation = "ADD"
    undul_z.location = (520, -340)
    links.new(hum_z.outputs["Value"], undul_z.inputs[0])
    links.new(rut_z.outputs["Value"], undul_z.inputs[1])

    # Damp 1m soil hummocks/root-mounds along the footpath AND near the waterline so lumps don't create jagged wedges
    path_undul_damp = nodes.new("ShaderNodeMath")
    path_undul_damp.operation = "MULTIPLY_ADD"
    path_undul_damp.use_clamp = True
    path_undul_damp.location = (520, -520)
    path_undul_damp.inputs[1].default_value = -0.75
    path_undul_damp.inputs[2].default_value = 1.0
    links.new(path_mask_sock, path_undul_damp.inputs[0])

    sep_sub_pos = nodes.new("ShaderNodeSeparateXYZ")
    sep_sub_pos.location = (140, -680)
    links.new(sub_pos.outputs["Position"], sep_sub_pos.inputs["Vector"])

    sub_wdz = nodes.new("ShaderNodeMath")
    sub_wdz.operation = "SUBTRACT"
    sub_wdz.location = (300, -680)
    links.new(sep_sub_pos.outputs["Z"], sub_wdz.inputs[0])
    links.new(group_in.outputs["Water Level Z"], sub_wdz.inputs[1])

    sub_abs_wdz = nodes.new("ShaderNodeMath")
    sub_abs_wdz.operation = "ABSOLUTE"
    sub_abs_wdz.location = (440, -680)
    links.new(sub_wdz.outputs["Value"], sub_abs_wdz.inputs[0])

    sub_bank_prox = nodes.new("ShaderNodeMapRange")
    sub_bank_prox.location = (580, -680)
    sub_bank_prox.clamp = True
    sub_bank_prox.interpolation_type = "SMOOTHSTEP"
    sub_bank_prox.inputs["From Min"].default_value = 0.0
    sub_bank_prox.inputs["From Max"].default_value = 4.5
    sub_bank_prox.inputs["To Min"].default_value = 1.0
    sub_bank_prox.inputs["To Max"].default_value = 0.0
    links.new(sub_abs_wdz.outputs["Value"], sub_bank_prox.inputs["Value"])

    sub_bank_sw = nodes.new("GeometryNodeSwitch")
    sub_bank_sw.input_type = "FLOAT"
    sub_bank_sw.location = (740, -680)
    links.new(group_in.outputs["Has Liquid Water"], sub_bank_sw.inputs["Switch"])
    get_socket(sub_bank_sw.inputs, "False", socket_type="VALUE").default_value = 0.0
    links.new(sub_bank_prox.outputs["Result"], get_socket(sub_bank_sw.inputs, "True", socket_type="VALUE"))

    bank_undul_damp = nodes.new("ShaderNodeMath")
    bank_undul_damp.operation = "MULTIPLY_ADD"
    bank_undul_damp.use_clamp = True
    bank_undul_damp.location = (900, -680)
    bank_undul_damp.inputs[1].default_value = -0.72
    bank_undul_damp.inputs[2].default_value = 1.0
    links.new(get_socket(sub_bank_sw.outputs, "Output", socket_type="VALUE"), bank_undul_damp.inputs[0])

    comb_undul_damp = nodes.new("ShaderNodeMath")
    comb_undul_damp.operation = "MULTIPLY"
    comb_undul_damp.location = (640, -520)
    links.new(path_undul_damp.outputs["Value"], comb_undul_damp.inputs[0])
    links.new(bank_undul_damp.outputs["Value"], comb_undul_damp.inputs[1])

    undul_z_damped = nodes.new("ShaderNodeMath")
    undul_z_damped.operation = "MULTIPLY"
    undul_z_damped.location = (780, -340)
    links.new(undul_z.outputs["Value"], undul_z_damped.inputs[0])
    links.new(comb_undul_damp.outputs["Value"], undul_z_damped.inputs[1])

    undul_vec = nodes.new("ShaderNodeCombineXYZ")
    undul_vec.location = (920, -340)
    links.new(undul_z_damped.outputs["Value"], undul_vec.inputs["Z"])

    micro_undul_pos = nodes.new("GeometryNodeSetPosition")
    micro_undul_pos.location = (380, 260)
    links.new(subdiv_mesh.outputs["Mesh"], micro_undul_pos.inputs["Geometry"])
    links.new(undul_vec.outputs["Vector"], micro_undul_pos.inputs["Offset"])

    # --- 9. Ecological Analysis Attributes (evaluated AFTER Subdivide + micro-undulation on real displaced geometry!) ---
    cur_geo = micro_undul_pos.outputs["Geometry"]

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

    # 9a. Actual displaced Position.Z -> exact biome_height_norm (avoids re-evaluating 3D noise after Z displacement!)
    post_pos = nodes.new("GeometryNodeInputPosition")
    post_pos.location = (360, -20)
    sep_post_pos = nodes.new("ShaderNodeSeparateXYZ")
    sep_post_pos.location = (540, -20)
    links.new(post_pos.outputs["Position"], sep_post_pos.inputs["Vector"])

    safe_h_scale = nodes.new("ShaderNodeMath")
    safe_h_scale.operation = "MAXIMUM"
    safe_h_scale.location = (540, -200)
    safe_h_scale.inputs[1].default_value = 0.5
    links.new(group_in.outputs["Height Scale"], safe_h_scale.inputs[0])

    actual_h_norm = nodes.new("ShaderNodeMath")
    actual_h_norm.operation = "DIVIDE"
    actual_h_norm.use_clamp = True
    actual_h_norm.location = (740, -80)
    links.new(sep_post_pos.outputs["Z"], actual_h_norm.inputs[0])
    links.new(safe_h_scale.outputs["Value"], actual_h_norm.inputs[1])

    cur_geo = _store_point_attr(cur_geo, "biome_height_norm", "FLOAT", actual_h_norm.outputs["Value"], 460)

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
    get_socket(is_submerged_cmp.inputs, "B", socket_type="VALUE").default_value = 0.16

    cur_geo = _store_point_attr(cur_geo, "biome_water_signed_dist", "FLOAT", water_dist_out, 1180)
    cur_geo = _store_point_attr(cur_geo, "biome_is_submerged", "BOOLEAN", is_submerged_cmp.outputs["Result"], 1420)

    # 9d. STRICT TWO-SIDED biome_shoreline_mask (-0.35m .. +0.95m band around waterline):
    # Guaranteed 0.0 deep underwater (< -0.35m), 0.0 high dry land (> +0.95m), AND 0.0 whenever water_type != 'WATER'!
    shore_noise = nodes.new("ShaderNodeTexNoise")
    shore_noise.location = (1160, -340)
    shore_noise.inputs["Scale"].default_value = 0.45
    shore_noise.inputs["Detail"].default_value = 4.0
    links.new(post_pos.outputs["Position"], shore_noise.inputs["Vector"])

    shore_jitter = nodes.new("ShaderNodeMath")
    shore_jitter.operation = "MULTIPLY_ADD"
    shore_jitter.location = (1340, -340)
    shore_jitter.inputs[1].default_value = 0.36
    shore_jitter.inputs[2].default_value = -0.18
    links.new(shore_noise.outputs["Fac"], shore_jitter.inputs[0])

    jittered_dist = nodes.new("ShaderNodeMath")
    jittered_dist.operation = "ADD"
    jittered_dist.location = (1520, -300)
    links.new(water_dist_out, jittered_dist.inputs[0])
    links.new(shore_jitter.outputs["Value"], jittered_dist.inputs[1])

    # Center band at +0.30m with half-width 0.65m -> strictly covers [-0.35m .. +0.95m]
    shore_offset = nodes.new("ShaderNodeMath")
    shore_offset.operation = "SUBTRACT"
    shore_offset.location = (1680, -300)
    shore_offset.inputs[1].default_value = 0.30
    links.new(jittered_dist.outputs["Value"], shore_offset.inputs[0])

    shore_abs = nodes.new("ShaderNodeMath")
    shore_abs.operation = "ABSOLUTE"
    shore_abs.location = (1840, -300)
    links.new(shore_offset.outputs["Value"], shore_abs.inputs[0])

    shore_band = nodes.new("ShaderNodeMapRange")
    shore_band.location = (2000, -300)
    shore_band.clamp = True
    shore_band.interpolation_type = "SMOOTHSTEP"
    shore_band.inputs["From Min"].default_value = 0.0
    shore_band.inputs["From Max"].default_value = 0.65
    shore_band.inputs["To Min"].default_value = 1.0
    shore_band.inputs["To Max"].default_value = 0.0
    links.new(shore_abs.outputs["Value"], shore_band.inputs["Value"])

    shore_sw = nodes.new("GeometryNodeSwitch")
    shore_sw.input_type = "FLOAT"
    shore_sw.location = (2180, -300)
    links.new(group_in.outputs["Has Liquid Water"], shore_sw.inputs["Switch"])
    get_socket(shore_sw.inputs, "False", socket_type="VALUE").default_value = 0.0
    links.new(shore_band.outputs["Result"], get_socket(shore_sw.inputs, "True", socket_type="VALUE"))
    shore_mask_out = get_socket(shore_sw.outputs, "Output", socket_type="VALUE")

    cur_geo = _store_point_attr(cur_geo, "biome_shoreline_mask", "FLOAT", shore_mask_out, 1660)

    # 9e. biome_moisture via local terrain concavity (BlurAttribute(Position.Z) - Position.Z) + shoreline + erosion flow!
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

    read_flow = nodes.new("GeometryNodeInputNamedAttribute")
    read_flow.data_type = "FLOAT"
    read_flow.location = (1700, 820)
    read_flow.inputs["Name"].default_value = "biome_erosion_flow"
    flow_sock = get_socket(read_flow.outputs, "Attribute", socket_type="VALUE")

    read_talus = nodes.new("GeometryNodeInputNamedAttribute")
    read_talus.data_type = "FLOAT"
    read_talus.location = (1700, 960)
    read_talus.inputs["Name"].default_value = "biome_talus"
    talus_sock = get_socket(read_talus.outputs, "Attribute", socket_type="VALUE")

    read_wear = nodes.new("GeometryNodeInputNamedAttribute")
    read_wear.data_type = "FLOAT"
    read_wear.location = (1700, 1100)
    read_wear.inputs["Name"].default_value = "biome_wear"
    wear_sock = get_socket(read_wear.outputs, "Attribute", socket_type="VALUE")

    flow_moist_boost = nodes.new("ShaderNodeMath")
    flow_moist_boost.operation = "MULTIPLY"
    flow_moist_boost.use_clamp = True
    flow_moist_boost.location = (1880, 780)
    flow_moist_boost.inputs[1].default_value = 0.85
    links.new(flow_sock, flow_moist_boost.inputs[0])

    moisture_shore = nodes.new("ShaderNodeMath")
    moisture_shore.operation = "MAXIMUM"
    moisture_shore.use_clamp = True
    moisture_shore.location = (1880, 620)
    links.new(moisture_map.outputs["Result"], moisture_shore.inputs[0])
    links.new(shore_mask_out, moisture_shore.inputs[1])

    moisture_final = nodes.new("ShaderNodeMath")
    moisture_final.operation = "MAXIMUM"
    moisture_final.use_clamp = True
    moisture_final.location = (2040, 680)
    links.new(moisture_shore.outputs["Value"], moisture_final.inputs[0])
    links.new(flow_moist_boost.outputs["Value"], moisture_final.inputs[1])

    cur_geo = _store_point_attr(cur_geo, "biome_moisture", "FLOAT", moisture_final.outputs["Value"], 1880)
    cur_geo = _store_point_attr(cur_geo, "biome_erosion_flow", "FLOAT", flow_sock, 2040)
    cur_geo = _store_point_attr(cur_geo, "biome_talus", "FLOAT", talus_sock, 2200)
    cur_geo = _store_point_attr(cur_geo, "biome_wear", "FLOAT", wear_sock, 2360)

    # 9f. biome_view_corridor, biome_path_mask, biome_path_dist_m, and biome_clearing_mask
    cur_geo = _store_point_attr(cur_geo, "biome_view_corridor", "FLOAT", corridor_sock, 2520)
    cur_geo = _store_point_attr(cur_geo, "biome_path_mask", "FLOAT", path_mask_sock, 2600)
    cur_geo = _store_point_attr(cur_geo, "biome_path_dist_m", "FLOAT", path_dist_sock, 2640)
    cur_geo = _store_point_attr(cur_geo, "biome_clearing_mask", "FLOAT", clearing_mask_sock, 2680)

    # 10. Smooth shading + terrain material (or raw N*N base grid during 1-frame pre-erosion readback)
    smooth = nodes.new("GeometryNodeSetShadeSmooth")
    smooth.location = (2700, 260)
    smooth.inputs["Shade Smooth"].default_value = True
    links.new(cur_geo, smooth.inputs["Geometry"])

    set_mat = nodes.new("GeometryNodeSetMaterial")
    set_mat.location = (2840, 260)
    links.new(smooth.outputs["Geometry"], set_mat.inputs["Geometry"])
    links.new(group_in.outputs["Terrain Material"], set_mat.inputs["Material"])

    bake_out_sw = nodes.new("GeometryNodeSwitch")
    bake_out_sw.input_type = "GEOMETRY"
    bake_out_sw.location = (2980, 260)
    links.new(group_in.outputs["Bake Base Grid"], bake_out_sw.inputs["Switch"])
    links.new(set_mat.outputs["Geometry"], get_socket(bake_out_sw.inputs, "False", socket_type="GEOMETRY"))
    links.new(set_pos.outputs["Geometry"], get_socket(bake_out_sw.inputs, "True", socket_type="GEOMETRY"))

    links.new(get_socket(bake_out_sw.outputs, "Output", socket_type="GEOMETRY"), group_out.inputs["Geometry"])
    return ng


def _populate_erosion_base_grid(mesh: bpy.types.Mesh, grid_res: int) -> None:
    """Populate a unit [-0.5..+0.5] N*N quad grid with UVMap and zeroed geological erosion point attributes."""
    n = max(16, int(grid_res))
    n_verts = n * n
    n_quads = (n - 1) * (n - 1)

    lin = np.linspace(-0.5, 0.5, n, dtype=np.float32)
    gx, gy = np.meshgrid(lin, lin, indexing="xy")
    coords = np.zeros((n_verts, 3), dtype=np.float32)
    coords[:, 0] = gx.ravel()
    coords[:, 1] = gy.ravel()

    r_idx = np.arange(n - 1, dtype=np.int32)[:, None]
    c_idx = np.arange(n - 1, dtype=np.int32)[None, :]
    v00 = (r_idx * n + c_idx).ravel()
    v10 = v00 + 1
    v11 = v00 + n + 1
    v01 = v00 + n
    loops = np.stack((v00, v10, v11, v01), axis=1).ravel().astype(np.int32)

    mesh.clear_geometry()
    mesh.vertices.add(n_verts)
    mesh.loops.add(n_quads * 4)
    mesh.polygons.add(n_quads)

    mesh.vertices.foreach_set("co", coords.ravel())
    mesh.loops.foreach_set("vertex_index", loops)
    mesh.polygons.foreach_set("loop_start", np.arange(0, n_quads * 4, 4, dtype=np.int32))
    mesh.polygons.foreach_set("loop_total", np.full(n_quads, 4, dtype=np.int32))
    mesh.update()

    # Store clean 0..1 UVMap on CORNER domain for tangent-space normal maps
    uv_layer = mesh.uv_layers.get("UVMap") or mesh.uv_layers.new(name="UVMap")
    uvs = (coords[loops, :2] + 0.5).astype(np.float32)
    uv_layer.data.foreach_set("uv", uvs.ravel())

    zeros = np.zeros(n_verts, dtype=np.float32)
    for attr_name in ("_erosion_delta_norm", "biome_erosion_flow", "biome_talus", "biome_wear"):
        attr = mesh.attributes.get(attr_name)
        if attr is None:
            attr = mesh.attributes.new(name=attr_name, type="FLOAT", domain="POINT")
        attr.data.foreach_set("value", zeros)


def bake_terrain_erosion(
    terrain_obj: bpy.types.Object,
    spec: TerrainSpec,
    performance_tier: str = "BALANCED",
) -> bool:
    """Evaluate macro GN heightfield, solve NumPy hydraulic + thermal erosion, and bake delta + masks onto mesh."""
    mesh = getattr(terrain_obj, "data", None)
    mod = terrain_obj.modifiers.get("AI_Terrain")
    if mesh is None or mod is None:
        return False

    grid_res = get_erosion_grid_resolution(performance_tier)
    n_verts = grid_res * grid_res
    if len(mesh.vertices) != n_verts:
        _populate_erosion_base_grid(mesh, grid_res)

    strength = float(getattr(spec, "erosion_strength", 0.65))
    zeros = np.zeros(n_verts, dtype=np.float32)
    if strength <= 0.01:
        for attr_name in ("_erosion_delta_norm", "biome_erosion_flow", "biome_talus", "biome_wear"):
            attr = mesh.attributes.get(attr_name) or mesh.attributes.new(name=attr_name, type="FLOAT", domain="POINT")
            attr.data.foreach_set("value", zeros)
        mesh.update()
        terrain_obj.update_tag()
        return False

    # Temporarily bypass ecosystem scatter & subdivision to sample exact N*N macro heightfield in ~2ms
    eco_mod = terrain_obj.modifiers.get("AI_Biome_Ecosystem")
    saved_eco_vp = bool(eco_mod.show_viewport) if eco_mod is not None else False
    if eco_mod is not None:
        eco_mod.show_viewport = False

    set_modifier_input(mod, "Bake Base Grid", True)
    try:
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        eval_obj = terrain_obj.evaluated_get(depsgraph)
        eval_mesh = eval_obj.to_mesh()
        try:
            if len(eval_mesh.vertices) != n_verts:
                logger.warning(
                    "Skipping erosion bake: evaluated vertex count %d != expected %d",
                    len(eval_mesh.vertices),
                    n_verts,
                )
                return False
            raw_co = np.empty(n_verts * 3, dtype=np.float32)
            eval_mesh.vertices.foreach_get("co", raw_co)
            h0 = raw_co[2::3].reshape((grid_res, grid_res)).copy()
        finally:
            eval_obj.to_mesh_clear()
    finally:
        set_modifier_input(mod, "Bake Base Grid", False)
        if eco_mod is not None:
            eco_mod.show_viewport = saved_eco_vp

    res = solve_terrain_erosion(h0, spec, performance_tier=performance_tier)
    safe_hs = max(0.5, float(spec.height_scale))
    delta_norm = ((res.heightmap - h0) / safe_hs).ravel().astype(np.float32)

    for attr_name, arr in (
        ("_erosion_delta_norm", delta_norm),
        ("biome_erosion_flow", res.flow_mask.ravel()),
        ("biome_talus", res.talus_mask.ravel()),
        ("biome_wear", res.wear_mask.ravel()),
    ):
        attr = mesh.attributes.get(attr_name) or mesh.attributes.new(name=attr_name, type="FLOAT", domain="POINT")
        attr.data.foreach_set("value", arr)

    mesh.update()
    terrain_obj.update_tag()
    return True


def create_terrain_object(
    spec: TerrainSpec,
    material: bpy.types.Material,
    collection: bpy.types.Collection,
    atmosphere: AtmosphereSpec | None = None,
    performance_tier: str = "BALANCED",
    layout_info: dict[str, Any] | None = None,
    name: str = "AI_Biome_Terrain",
) -> bpy.types.Object:
    """Create the terrain mesh object with live Geometry Nodes modifier, LOD, and ecological attributes."""
    budget = get_performance_budget(performance_tier)
    vp_res = int(budget["viewport_subdivisions"])
    render_res = max(vp_res, int(budget["render_subdivisions"]))
    vp_subdiv = int(budget.get("viewport_subdiv_level", 1))
    render_subdiv = max(vp_subdiv, int(budget.get("render_subdiv_level", 2)))

    atmo = atmosphere or AtmosphereSpec()
    has_surface = atmo.water_type != "NONE"
    has_liquid_water = atmo.water_type == "WATER"
    water_level_z = spec.height_scale * atmo.water_level_ratio if has_surface else -100.0

    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    _populate_erosion_base_grid(mesh, get_erosion_grid_resolution(performance_tier))
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)

    ng = create_terrain_node_group(
        spec,
        material,
        atmosphere=atmo,
        performance_tier=performance_tier,
        layout_info=layout_info,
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
    set_modifier_input(mod, "Erosion Mix", 1.0)
    set_modifier_input(mod, "Bake Base Grid", False)
    set_modifier_input(mod, "Water Level Z", water_level_z)
    set_modifier_input(mod, "Has Surface Plane", has_surface)
    set_modifier_input(mod, "Has Liquid Water", has_liquid_water)
    set_modifier_input(mod, "Seed", float(spec.seed))
    set_modifier_input(mod, "Terrain Material", material)
    l_info = layout_info or {}
    if l_info.get("path_obj") is not None:
        set_modifier_input(mod, "Path Spline", l_info["path_obj"])
        set_modifier_input(mod, "Path Width", float(l_info.get("path_width", 3.5)))
        set_modifier_input(mod, "Path Depth", float(l_info.get("path_depth", 0.35)))
    if l_info.get("river_obj") is not None:
        set_modifier_input(mod, "River Spline", l_info["river_obj"])
        set_modifier_input(mod, "River Width", float(l_info.get("river_width", 6.0)))
        set_modifier_input(mod, "River Depth", float(l_info.get("river_depth", 1.6)))
    cl_c = l_info.get("clearing_center_xy", (0.0, 0.0))
    set_modifier_input(mod, "Hero Clearing Center", (float(cl_c[0]), float(cl_c[1]), 0.0))
    set_modifier_input(mod, "Hero Clearing Radius", float(l_info.get("clearing_radius", 0.0)))
    set_modifier_input(mod, "Hero Flatten", float(l_info.get("clearing_flatten", 0.0)))

    bake_terrain_erosion(obj, spec, performance_tier=performance_tier)

    return obj


def create_distant_horizon_node_group(
    spec: TerrainSpec,
    material: bpy.types.Material,
    hero_terrain: bpy.types.Object | None = None,
    group_name: str = "AI_Biome_Distant_Horizon_GN",
) -> bpy.types.NodeTree:
    """Build a 160-224x224 outer horizon vista ring (7x-9x hero tile) seamlessly stitched to hero perimeter Z."""
    existing = bpy.data.node_groups.get(group_name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    ng = bpy.data.node_groups.new(name=group_name, type="GeometryNodeTree")
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True

    horizon_size = max(1200.0, float(spec.size) * 8.0)
    lf = (spec.landform_type or "VALLEY_RIVER").strip().upper()
    if lf in {"VALLEY_RIVER", "RIDGE_PEAKS", "CRATER_CALDERA"}:
        ridge_amp = max(48.0, float(spec.height_scale) * 4.6)
        foothill_amp = max(24.0, float(spec.height_scale) * 2.1)
        crag_amp = max(10.0, float(spec.height_scale) * 0.85)
        horizon_noise_type = "RIDGED_MULTIFRACTAL"
    elif lf == "BASIN_POND":
        ridge_amp = max(20.0, float(spec.height_scale) * 1.55)
        foothill_amp = max(12.0, float(spec.height_scale) * 0.90)
        crag_amp = max(6.0, float(spec.height_scale) * 0.45)
        horizon_noise_type = "RIDGED_MULTIFRACTAL"
    elif lf == "CANYON_PLATEAU":
        ridge_amp = max(42.0, float(spec.height_scale) * 2.8)
        foothill_amp = max(18.0, float(spec.height_scale) * 1.35)
        crag_amp = max(9.0, float(spec.height_scale) * 0.65)
        horizon_noise_type = "RIDGED_MULTIFRACTAL"
    elif lf == "COAST_ISLAND":
        ridge_amp = max(10.0, float(spec.height_scale) * 0.65)
        foothill_amp = max(4.0, float(spec.height_scale) * 0.30)
        crag_amp = max(2.0, float(spec.height_scale) * 0.14)
        horizon_noise_type = "HYBRID_MULTIFRACTAL"
    else:
        # ROLLING_PLAINS
        ridge_amp = max(18.0, float(spec.height_scale) * 1.45)
        foothill_amp = max(10.0, float(spec.height_scale) * 0.85)
        crag_amp = max(4.0, float(spec.height_scale) * 0.35)
        horizon_noise_type = "RIDGED_MULTIFRACTAL"

    add_interface_socket(ng, "Geometry", "OUTPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Hero Size", "INPUT", "NodeSocketFloat", default_value=float(spec.size), min_value=20.0, max_value=500.0)
    add_interface_socket(ng, "Horizon Size", "INPUT", "NodeSocketFloat", default_value=horizon_size, min_value=400.0, max_value=4000.0)
    add_interface_socket(ng, "Height Scale", "INPUT", "NodeSocketFloat", default_value=float(spec.height_scale), min_value=1.0, max_value=120.0)
    add_interface_socket(ng, "Seed", "INPUT", "NodeSocketFloat", default_value=float(spec.seed), min_value=0.0, max_value=100000.0)
    add_interface_socket(ng, "Horizon Material", "INPUT", "NodeSocketMaterial", default_value=material)
    if hero_terrain is not None:
        add_interface_socket(ng, "Hero Terrain", "INPUT", "NodeSocketObject", default_value=hero_terrain)

    nodes = ng.nodes
    links = ng.links

    group_in = nodes.new("NodeGroupInput")
    group_in.location = (-1680, 0)

    group_out = nodes.new("NodeGroupOutput")
    group_out.location = (1960, 0)

    # 1. Higher-resolution LOD vista grid (160x160 viewport / 224x224 render) so mesas & ridges have crisp geological facets
    is_vp = nodes.new("GeometryNodeIsViewport")
    is_vp.location = (-1620, 420)

    res_sw = nodes.new("GeometryNodeSwitch")
    res_sw.input_type = "INT"
    res_sw.location = (-1460, 380)
    links.new(is_vp.outputs["Is Viewport"], res_sw.inputs["Switch"])
    get_socket(res_sw.inputs, "False", socket_type="INT").default_value = 224
    get_socket(res_sw.inputs, "True", socket_type="INT").default_value = 160
    res_sock = get_socket(res_sw.outputs, "Output", socket_type="INT")

    grid = nodes.new("GeometryNodeMeshGrid")
    grid.location = (-1280, 260)
    links.new(res_sock, grid.inputs["Vertices X"])
    links.new(res_sock, grid.inputs["Vertices Y"])
    links.new(group_in.outputs["Horizon Size"], grid.inputs["Size X"])
    links.new(group_in.outputs["Horizon Size"], grid.inputs["Size Y"])

    pos = nodes.new("GeometryNodeInputPosition")
    pos.location = (-1320, -140)
    sep = nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-1120, -140)
    links.new(pos.outputs["Position"], sep.inputs["Vector"])

    abs_x = nodes.new("ShaderNodeMath")
    abs_x.operation = "ABSOLUTE"
    abs_x.location = (-920, -60)
    links.new(sep.outputs["X"], abs_x.inputs[0])

    abs_y = nodes.new("ShaderNodeMath")
    abs_y.operation = "ABSOLUTE"
    abs_y.location = (-920, -220)
    links.new(sep.outputs["Y"], abs_y.inputs[0])

    edge_d = nodes.new("ShaderNodeMath")
    edge_d.operation = "MAXIMUM"
    edge_d.location = (-720, -140)
    links.new(abs_x.outputs["Value"], edge_d.inputs[0])
    links.new(abs_y.outputs["Value"], edge_d.inputs[1])

    # 2. Continuous zero-gap horizon skirt: NEVER delete interior faces (which leaves a jagged 10-15m hole!).
    # Instead, smoothly depress vertices inside 0.455..0.498 * Hero Size down to -18.0m cleanly beneath the hero tile.
    inner_r = nodes.new("ShaderNodeMath")
    inner_r.operation = "MULTIPLY"
    inner_r.location = (-500, -120)
    inner_r.inputs[1].default_value = 0.50
    links.new(group_in.outputs["Hero Size"], inner_r.inputs[0])

    outer_r = nodes.new("ShaderNodeMath")
    outer_r.operation = "MULTIPLY"
    outer_r.location = (-500, -280)
    outer_r.inputs[1].default_value = 0.48
    links.new(group_in.outputs["Horizon Size"], outer_r.inputs[0])

    t_out = nodes.new("ShaderNodeMapRange")
    t_out.location = (-260, -180)
    t_out.clamp = True
    t_out.interpolation_type = "SMOOTHSTEP"
    t_out.inputs["To Min"].default_value = 0.0
    t_out.inputs["To Max"].default_value = 1.0
    links.new(edge_d.outputs["Value"], t_out.inputs["Value"])
    links.new(inner_r.outputs["Value"], t_out.inputs["From Min"])
    links.new(outer_r.outputs["Value"], t_out.inputs["From Max"])

    overlap_start = nodes.new("ShaderNodeMath")
    overlap_start.operation = "MULTIPLY"
    overlap_start.location = (-500, 320)
    overlap_start.inputs[1].default_value = 0.455
    links.new(group_in.outputs["Hero Size"], overlap_start.inputs[0])

    overlap_end = nodes.new("ShaderNodeMath")
    overlap_end.operation = "MULTIPLY"
    overlap_end.location = (-500, 460)
    overlap_end.inputs[1].default_value = 0.498
    links.new(group_in.outputs["Hero Size"], overlap_end.inputs[0])

    skirt_depress = nodes.new("ShaderNodeMapRange")
    skirt_depress.location = (-260, 420)
    skirt_depress.clamp = True
    skirt_depress.interpolation_type = "SMOOTHSTEP"
    skirt_depress.inputs["To Min"].default_value = -18.0
    skirt_depress.inputs["To Max"].default_value = 0.0
    links.new(edge_d.outputs["Value"], skirt_depress.inputs["Value"])
    links.new(overlap_start.outputs["Value"], skirt_depress.inputs["From Min"])
    links.new(overlap_end.outputs["Value"], skirt_depress.inputs["From Max"])

    # Seeded world coordinates for multi-range distant mountain/mesa silhouettes
    seed_off = nodes.new("ShaderNodeCombineXYZ")
    seed_off.location = (-500, -520)
    links.new(group_in.outputs["Seed"], seed_off.inputs["X"])
    links.new(group_in.outputs["Seed"], seed_off.inputs["Y"])

    seeded_pos = nodes.new("ShaderNodeVectorMath")
    seeded_pos.operation = "ADD"
    seeded_pos.location = (-260, -500)
    links.new(pos.outputs["Position"], seeded_pos.inputs[0])
    links.new(seed_off.outputs["Vector"], seeded_pos.inputs[1])

    # Layer 1: Near-mid RIDGED_MULTIFRACTAL foothill / mesa bench ranges
    n_foot = nodes.new("ShaderNodeTexNoise")
    n_foot.location = (0, -380)
    set_enum_safe(n_foot, "noise_type", (horizon_noise_type, "FBM"))
    if hasattr(n_foot, "normalize"):
        n_foot.normalize = True
    n_foot.inputs["Scale"].default_value = 0.0062
    n_foot.inputs["Detail"].default_value = 7.0
    n_foot.inputs["Roughness"].default_value = 0.58
    n_foot.inputs["Distortion"].default_value = 0.14
    links.new(seeded_pos.outputs["Vector"], n_foot.inputs["Vector"])

    # Layer 2: Towering RIDGED_MULTIFRACTAL distant mountain / mesa massifs
    n_range = nodes.new("ShaderNodeTexNoise")
    n_range.location = (0, -640)
    set_enum_safe(n_range, "noise_type", (horizon_noise_type, "FBM"))
    if hasattr(n_range, "normalize"):
        n_range.normalize = True
    n_range.inputs["Scale"].default_value = 0.0024
    n_range.inputs["Detail"].default_value = 8.0
    n_range.inputs["Roughness"].default_value = 0.60
    n_range.inputs["Distortion"].default_value = 0.18
    links.new(seeded_pos.outputs["Vector"], n_range.inputs["Vector"])

    # Layer 3: Secondary high-frequency RIDGED_MULTIFRACTAL rocky ridge/spire detail (eliminates smooth rounded mounds!)
    n_crag = nodes.new("ShaderNodeTexNoise")
    n_crag.location = (0, -900)
    set_enum_safe(n_crag, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(n_crag, "normalize"):
        n_crag.normalize = True
    n_crag.inputs["Scale"].default_value = 0.016
    n_crag.inputs["Detail"].default_value = 7.5
    n_crag.inputs["Roughness"].default_value = 0.60
    links.new(seeded_pos.outputs["Vector"], n_crag.inputs["Vector"])

    # Multi-range radial wave creates 2-3 dramatic staggered distant ridge bands
    wave_phase = nodes.new("ShaderNodeMath")
    wave_phase.operation = "MULTIPLY"
    wave_phase.location = (0, -140)
    wave_phase.inputs[1].default_value = 7.85
    links.new(t_out.outputs["Result"], wave_phase.inputs[0])

    wave_sin = nodes.new("ShaderNodeMath")
    wave_sin.operation = "SINE"
    wave_sin.location = (180, -140)
    links.new(wave_phase.outputs["Value"], wave_sin.inputs[0])

    wave_mod = nodes.new("ShaderNodeMath")
    wave_mod.operation = "MULTIPLY_ADD"
    wave_mod.location = (360, -140)
    wave_mod.inputs[1].default_value = 0.28
    wave_mod.inputs[2].default_value = 0.82
    links.new(wave_sin.outputs["Value"], wave_mod.inputs[0])

    # Seamlessly stitch inner horizon edge to actual evaluated Hero Terrain perimeter Z via SampleNearestSurface,
    # then fade smoothly over 0.50..0.95 * Hero Size toward natural outer landform elevation so canyon troughs don't drag out flat!
    rim_anchor_ratios = {
        "BASIN_POND": 0.26,
        "VALLEY_RIVER": 0.48,
        "RIDGE_PEAKS": 0.50,
        "CANYON_PLATEAU": 0.48,
        "CRATER_CALDERA": 0.38,
        "ROLLING_PLAINS": 0.34,
        "COAST_ISLAND": 0.02,
    }
    rim_anchor = nodes.new("ShaderNodeMath")
    rim_anchor.operation = "MULTIPLY"
    rim_anchor.location = (180, 80)
    rim_anchor.inputs[1].default_value = rim_anchor_ratios.get(lf, 0.45)
    links.new(group_in.outputs["Height Scale"], rim_anchor.inputs[0])

    if hero_terrain is not None:
        hero_info = nodes.new("GeometryNodeObjectInfo")
        hero_info.transform_space = "RELATIVE"
        hero_info.location = (-260, 660)
        links.new(group_in.outputs["Hero Terrain"], hero_info.inputs["Object"])

        sep_comp = nodes.new("GeometryNodeSeparateComponents")
        sep_comp.location = (-60, 660)
        links.new(hero_info.outputs["Geometry"], sep_comp.inputs["Geometry"])

        hero_p = nodes.new("GeometryNodeInputPosition")
        hero_p.location = (-260, 820)
        sep_hp = nodes.new("ShaderNodeSeparateXYZ")
        sep_hp.location = (-60, 820)
        links.new(hero_p.outputs["Position"], sep_hp.inputs["Vector"])

        sample_perim = nodes.new("GeometryNodeSampleNearestSurface")
        sample_perim.data_type = "FLOAT"
        sample_perim.location = (160, 680)
        links.new(sep_comp.outputs["Mesh"], sample_perim.inputs["Mesh"])
        links.new(sep_hp.outputs["Z"], get_socket(sample_perim.inputs, "Value", socket_type="VALUE"))
        links.new(pos.outputs["Position"], sample_perim.inputs["Sample Position"])

        fade_far_mult = 1.45 if lf == "BASIN_POND" else (1.35 if lf == "VALLEY_RIVER" else 0.95)
        fade_far = nodes.new("ShaderNodeMath")
        fade_far.operation = "MULTIPLY"
        fade_far.location = (-60, 480)
        fade_far.inputs[1].default_value = fade_far_mult
        links.new(group_in.outputs["Hero Size"], fade_far.inputs[0])

        anchor_fade = nodes.new("ShaderNodeMapRange")
        anchor_fade.location = (160, 480)
        anchor_fade.clamp = True
        anchor_fade.interpolation_type = "SMOOTHSTEP"
        anchor_fade.inputs["To Min"].default_value = 0.0
        anchor_fade.inputs["To Max"].default_value = 1.0
        links.new(edge_d.outputs["Value"], anchor_fade.inputs["Value"])
        links.new(inner_r.outputs["Value"], anchor_fade.inputs["From Min"])
        links.new(fade_far.outputs["Value"], anchor_fade.inputs["From Max"])

        anchor_blend = nodes.new("ShaderNodeMix")
        anchor_blend.data_type = "FLOAT"
        anchor_blend.location = (360, 560)
        links.new(anchor_fade.outputs["Result"], get_socket(anchor_blend.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(sample_perim.outputs, "Value", socket_type="VALUE"), get_socket(anchor_blend.inputs, "A", socket_type="VALUE"))
        links.new(rim_anchor.outputs["Value"], get_socket(anchor_blend.inputs, "B", socket_type="VALUE"))
        raw_anchor_sock = get_socket(anchor_blend.outputs, "Result", socket_type="VALUE")
    else:
        raw_anchor_sock = rim_anchor.outputs["Value"]

    # For VALLEY_RIVER, carve a domain-warped meandering river corridor continuation into the horizon ring
    # so the river winds around a distant bend behind overlapping foothills instead of hitting a flat wall!
    if lf == "VALLEY_RIVER":
        h_half = nodes.new("ShaderNodeMath")
        h_half.operation = "MULTIPLY"
        h_half.location = (-260, 980)
        h_half.inputs[1].default_value = 0.5
        links.new(group_in.outputs["Hero Size"], h_half.inputs[0])

        h_ny = nodes.new("ShaderNodeMath")
        h_ny.operation = "DIVIDE"
        h_ny.location = (-80, 980)
        links.new(sep.outputs["Y"], h_ny.inputs[0])
        links.new(h_half.outputs["Value"], h_ny.inputs[1])

        h_yphase = nodes.new("ShaderNodeMath")
        h_yphase.operation = "MULTIPLY_ADD"
        h_yphase.location = (80, 980)
        h_yphase.inputs[1].default_value = 1.35
        links.new(h_ny.outputs["Value"], h_yphase.inputs[0])
        links.new(group_in.outputs["Seed"], h_yphase.inputs[2])

        h_sin = nodes.new("ShaderNodeMath")
        h_sin.operation = "SINE"
        h_sin.location = (240, 980)
        links.new(h_yphase.outputs["Value"], h_sin.inputs[0])

        h_cx = nodes.new("ShaderNodeMath")
        h_cx.operation = "MULTIPLY"
        h_cx.location = (400, 980)
        links.new(h_sin.outputs["Value"], h_cx.inputs[0])
        h_cx_amp = nodes.new("ShaderNodeMath")
        h_cx_amp.operation = "MULTIPLY"
        h_cx_amp.location = (240, 1120)
        h_cx_amp.inputs[1].default_value = 0.35
        links.new(group_in.outputs["Hero Size"], h_cx_amp.inputs[0])
        links.new(h_cx_amp.outputs["Value"], h_cx.inputs[1])

        h_dx = nodes.new("ShaderNodeMath")
        h_dx.operation = "ABSOLUTE"
        h_dx.location = (560, 980)
        h_dx_sub = nodes.new("ShaderNodeMath")
        h_dx_sub.operation = "SUBTRACT"
        h_dx_sub.location = (400, 840)
        links.new(sep.outputs["X"], h_dx_sub.inputs[0])
        links.new(h_cx.outputs["Value"], h_dx_sub.inputs[1])
        links.new(h_dx_sub.outputs["Value"], h_dx.inputs[0])

        h_corridor_w = nodes.new("ShaderNodeMath")
        h_corridor_w.operation = "MULTIPLY"
        h_corridor_w.location = (400, 1120)
        h_corridor_w.inputs[1].default_value = 0.28
        links.new(group_in.outputs["Hero Size"], h_corridor_w.inputs[0])

        h_river_mask = nodes.new("ShaderNodeMapRange")
        h_river_mask.location = (740, 980)
        h_river_mask.clamp = True
        h_river_mask.interpolation_type = "SMOOTHSTEP"
        h_river_mask.inputs["From Min"].default_value = 0.0
        h_river_mask.inputs["To Min"].default_value = 1.0
        h_river_mask.inputs["To Max"].default_value = 0.0
        links.new(h_dx.outputs["Value"], h_river_mask.inputs["Value"])
        links.new(h_corridor_w.outputs["Value"], h_river_mask.inputs["From Max"])

        # Fade river corridor carve out cleanly by 2.6 * Hero Size so distant mountains close the vista naturally
        h_far_end = nodes.new("ShaderNodeMath")
        h_far_end.operation = "MULTIPLY"
        h_far_end.location = (560, 1120)
        h_far_end.inputs[1].default_value = 2.6
        links.new(group_in.outputs["Hero Size"], h_far_end.inputs[0])

        h_river_fade = nodes.new("ShaderNodeMapRange")
        h_river_fade.location = (740, 1140)
        h_river_fade.clamp = True
        h_river_fade.interpolation_type = "SMOOTHSTEP"
        h_river_fade.inputs["To Min"].default_value = 1.0
        h_river_fade.inputs["To Max"].default_value = 0.0
        links.new(edge_d.outputs["Value"], h_river_fade.inputs["Value"])
        links.new(inner_r.outputs["Value"], h_river_fade.inputs["From Min"])
        links.new(h_far_end.outputs["Value"], h_river_fade.inputs["From Max"])

        h_river_w = nodes.new("ShaderNodeMath")
        h_river_w.operation = "MULTIPLY"
        h_river_w.location = (920, 1020)
        links.new(h_river_mask.outputs["Result"], h_river_w.inputs[0])
        links.new(h_river_fade.outputs["Result"], h_river_w.inputs[1])

        h_river_carve = nodes.new("ShaderNodeMath")
        h_river_carve.operation = "MULTIPLY"
        h_river_carve.location = (1080, 1020)
        links.new(h_river_w.outputs["Value"], h_river_carve.inputs[0])
        h_carve_depth = nodes.new("ShaderNodeMath")
        h_carve_depth.operation = "MULTIPLY"
        h_carve_depth.location = (920, 860)
        h_carve_depth.inputs[1].default_value = 0.42
        links.new(group_in.outputs["Height Scale"], h_carve_depth.inputs[0])
        links.new(h_carve_depth.outputs["Value"], h_river_carve.inputs[1])

        river_carved_anchor = nodes.new("ShaderNodeMath")
        river_carved_anchor.operation = "SUBTRACT"
        river_carved_anchor.location = (1240, 820)
        links.new(raw_anchor_sock, river_carved_anchor.inputs[0])
        links.new(h_river_carve.outputs["Value"], river_carved_anchor.inputs[1])
        raw_anchor_sock = river_carved_anchor.outputs["Value"]

    stitched_anchor = nodes.new("ShaderNodeMath")
    stitched_anchor.operation = "ADD"
    stitched_anchor.location = (380, 320)
    links.new(raw_anchor_sock, stitched_anchor.inputs[0])
    links.new(skirt_depress.outputs["Result"], stitched_anchor.inputs[1])

    # Shape macro noise tailored to landform_type (stepped flat-topped mesas/buttes for CANYON_PLATEAU, sharp peaks for mountains)
    if lf == "CANYON_PLATEAU":
        # Quantize macro range into stepped sedimentary mesa/butte plateaus with flat tops & steep cliff walls
        mesa_scaled = nodes.new("ShaderNodeMath")
        mesa_scaled.operation = "MULTIPLY"
        mesa_scaled.location = (200, -640)
        mesa_scaled.inputs[1].default_value = 5.0
        links.new(n_range.outputs["Fac"], mesa_scaled.inputs[0])

        mesa_flr = nodes.new("ShaderNodeMath")
        mesa_flr.operation = "FLOOR"
        mesa_flr.location = (340, -640)
        links.new(mesa_scaled.outputs["Value"], mesa_flr.inputs[0])

        mesa_frac = nodes.new("ShaderNodeMath")
        mesa_frac.operation = "SUBTRACT"
        mesa_frac.location = (340, -780)
        links.new(mesa_scaled.outputs["Value"], mesa_frac.inputs[0])
        links.new(mesa_flr.outputs["Value"], mesa_frac.inputs[1])

        mesa_riser = nodes.new("ShaderNodeMapRange")
        mesa_riser.location = (480, -780)
        mesa_riser.clamp = True
        mesa_riser.interpolation_type = "SMOOTHSTEP"
        mesa_riser.inputs["From Min"].default_value = 0.62
        mesa_riser.inputs["From Max"].default_value = 0.94
        links.new(mesa_frac.outputs["Value"], mesa_riser.inputs["Value"])

        mesa_step = nodes.new("ShaderNodeMath")
        mesa_step.operation = "ADD"
        mesa_step.location = (480, -640)
        links.new(mesa_flr.outputs["Value"], mesa_step.inputs[0])
        links.new(mesa_riser.outputs["Result"], mesa_step.inputs[1])

        mesa_norm = nodes.new("ShaderNodeMath")
        mesa_norm.operation = "DIVIDE"
        mesa_norm.location = (620, -640)
        mesa_norm.inputs[1].default_value = 5.0
        links.new(mesa_step.outputs["Value"], mesa_norm.inputs[0])
        range_fac_sock = mesa_norm.outputs["Value"]
    else:
        range_fac_sock = n_range.outputs["Fac"]

    foot_h = nodes.new("ShaderNodeMath")
    foot_h.operation = "MULTIPLY"
    foot_h.location = (240, -380)
    foot_h.inputs[1].default_value = foothill_amp
    links.new(n_foot.outputs["Fac"], foot_h.inputs[0])

    range_h = nodes.new("ShaderNodeMath")
    range_h.operation = "MULTIPLY"
    range_h.location = (740, -640)
    range_h.inputs[1].default_value = ridge_amp
    links.new(range_fac_sock, range_h.inputs[0])

    crag_h = nodes.new("ShaderNodeMath")
    crag_h.operation = "MULTIPLY_ADD"
    crag_h.location = (480, -900)
    crag_h.inputs[1].default_value = crag_amp
    crag_h.inputs[2].default_value = -crag_amp * 0.35
    links.new(n_crag.outputs["Fac"], crag_h.inputs[0])

    # Combine foothill + distant ranges + secondary crag detail gated cleanly by t_out (0 at hero seam!)
    range_waved = nodes.new("ShaderNodeMath")
    range_waved.operation = "MULTIPLY"
    range_waved.location = (900, -560)
    links.new(range_h.outputs["Value"], range_waved.inputs[0])
    links.new(wave_mod.outputs["Value"], range_waved.inputs[1])

    foot_plus_crag = nodes.new("ShaderNodeMath")
    foot_plus_crag.operation = "ADD"
    foot_plus_crag.location = (740, -420)
    links.new(foot_h.outputs["Value"], foot_plus_crag.inputs[0])
    links.new(crag_h.outputs["Value"], foot_plus_crag.inputs[1])

    mountain_sum = nodes.new("ShaderNodeMath")
    mountain_sum.operation = "ADD"
    mountain_sum.location = (1060, -460)
    links.new(foot_plus_crag.outputs["Value"], mountain_sum.inputs[0])
    links.new(range_waved.outputs["Value"], mountain_sum.inputs[1])

    # Progressive rise outward from stitched hero perimeter seam (smooth zero-slope tangent near seam!)
    t_rise = nodes.new("ShaderNodeMath")
    t_rise.operation = "POWER"
    t_rise.location = (680, -200)
    t_rise.inputs[1].default_value = 1.15
    links.new(t_out.outputs["Result"], t_rise.inputs[0])

    outer_disp = nodes.new("ShaderNodeMath")
    outer_disp.operation = "MULTIPLY"
    outer_disp.location = (1220, -340)
    links.new(mountain_sum.outputs["Value"], outer_disp.inputs[0])
    links.new(t_rise.outputs["Value"], outer_disp.inputs[1])

    final_z = nodes.new("ShaderNodeMath")
    final_z.operation = "ADD"
    final_z.location = (1380, -140)
    links.new(stitched_anchor.outputs["Value"], final_z.inputs[0])
    links.new(outer_disp.outputs["Value"], final_z.inputs[1])
    horizon_z_sock = final_z.outputs["Value"]

    # On COAST_ISLAND, keep the -X open-ocean half of Distant Horizon deeply submerged (-14.0m) so it never pokes through the sea!
    if lf == "COAST_ISLAND":
        coast_x_lo = nodes.new("ShaderNodeMath")
        coast_x_lo.operation = "MULTIPLY"
        coast_x_lo.location = (1180, -680)
        coast_x_lo.inputs[1].default_value = -0.18
        links.new(group_in.outputs["Hero Size"], coast_x_lo.inputs[0])

        coast_x_hi = nodes.new("ShaderNodeMath")
        coast_x_hi.operation = "MULTIPLY"
        coast_x_hi.location = (1180, -820)
        coast_x_hi.inputs[1].default_value = 0.22
        links.new(group_in.outputs["Hero Size"], coast_x_hi.inputs[0])

        coast_land_mask = nodes.new("ShaderNodeMapRange")
        coast_land_mask.location = (1340, -720)
        coast_land_mask.clamp = True
        coast_land_mask.interpolation_type = "SMOOTHSTEP"
        coast_land_mask.inputs["To Min"].default_value = 0.0
        coast_land_mask.inputs["To Max"].default_value = 1.0
        links.new(sep.outputs["X"], coast_land_mask.inputs["Value"])
        links.new(coast_x_lo.outputs["Value"], coast_land_mask.inputs["From Min"])
        links.new(coast_x_hi.outputs["Value"], coast_land_mask.inputs["From Max"])

        coast_z_mix = nodes.new("ShaderNodeMix")
        coast_z_mix.data_type = "FLOAT"
        coast_z_mix.location = (1480, -280)
        links.new(coast_land_mask.outputs["Result"], get_socket(coast_z_mix.inputs, "Factor", socket_type="VALUE"))
        get_socket(coast_z_mix.inputs, "A", socket_type="VALUE").default_value = -14.0
        links.new(horizon_z_sock, get_socket(coast_z_mix.inputs, "B", socket_type="VALUE"))
        horizon_z_sock = get_socket(coast_z_mix.outputs, "Result", socket_type="VALUE")

    disp_vec = nodes.new("ShaderNodeCombineXYZ")
    disp_vec.location = (1560, -140)
    links.new(horizon_z_sock, disp_vec.inputs["Z"])

    set_pos = nodes.new("GeometryNodeSetPosition")
    set_pos.location = (1640, 220)
    links.new(grid.outputs["Mesh"], set_pos.inputs["Geometry"])
    links.new(disp_vec.outputs["Vector"], set_pos.inputs["Offset"])

    smooth = nodes.new("GeometryNodeSetShadeSmooth")
    smooth.location = (1780, 220)
    if "Shade Smooth" in smooth.inputs:
        smooth.inputs["Shade Smooth"].default_value = True
    links.new(set_pos.outputs["Geometry"], smooth.inputs["Geometry"])

    set_mat = nodes.new("GeometryNodeSetMaterial")
    set_mat.location = (1900, 220)
    links.new(smooth.outputs["Geometry"], set_mat.inputs["Geometry"])
    links.new(group_in.outputs["Horizon Material"], set_mat.inputs["Material"])

    links.new(set_mat.outputs["Geometry"], group_out.inputs["Geometry"])
    return ng


def create_distant_horizon_object(
    spec: TerrainSpec,
    material: bpy.types.Material,
    collection: bpy.types.Collection,
    hero_terrain: bpy.types.Object | None = None,
    name: str = "AI_Biome_Distant_Horizon",
) -> bpy.types.Object:
    """Create the seamless non-destructive outer horizon mountain vista skirt stitched to the hero terrain tile."""
    existing = bpy.data.objects.get(name)
    if existing is not None:
        bpy.data.objects.remove(existing, do_unlink=True)

    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    link_object_exclusively(obj, collection)

    ng = create_distant_horizon_node_group(spec, material, hero_terrain=hero_terrain, group_name=f"{name}_GN")
    mod = obj.modifiers.new(name="AI_Distant_Horizon", type="NODES")
    mod.node_group = ng

    horizon_size = max(1200.0, float(spec.size) * 8.0)
    set_modifier_input(mod, "Hero Size", float(spec.size))
    set_modifier_input(mod, "Horizon Size", horizon_size)
    set_modifier_input(mod, "Height Scale", float(spec.height_scale))
    set_modifier_input(mod, "Seed", float(spec.seed))
    set_modifier_input(mod, "Horizon Material", material)
    if hero_terrain is not None:
        set_modifier_input(mod, "Hero Terrain", hero_terrain)
    return obj

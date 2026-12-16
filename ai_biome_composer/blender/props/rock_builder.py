"""Geology-driven 360-degree watertight procedural rock builder (bmesh + mathutils.noise)."""

from __future__ import annotations

import math
import random

import bmesh
import bpy
from mathutils import Matrix, Vector, noise

from ...core.schema import ROCK_GEOLOGIES
from .meshes import _finalize_prop_mesh


def _cap_boundary_edges(bm: bmesh.types.BMesh) -> None:
    """Close any open boundary loops left by bisect_plane so the mesh stays 100% watertight."""
    boundary_edges = [e for e in bm.edges if e.is_boundary]
    if not boundary_edges:
        return
    try:
        bmesh.ops.contextual_create(bm, geom=boundary_edges)
    except Exception:
        pass
    remaining = [e for e in bm.edges if e.is_boundary]
    if remaining:
        try:
            bmesh.ops.holes_fill(bm, edges=remaining, sides=0)
        except Exception:
            pass
    remaining = [e for e in bm.edges if e.is_boundary]
    if remaining:
        try:
            bmesh.ops.edgenet_fill(bm, edges=remaining)
        except Exception:
            pass


def _safe_bisect_and_cap(
    bm: bmesh.types.BMesh,
    plane_co: Vector,
    plane_no: Vector,
    min_kept_verts: int = 8,
) -> bool:
    """Slice away the outer half-space of `plane_no` and cap the cut, skipping degenerate cuts."""
    n = plane_no.normalized()
    if n.length < 1e-6:
        return False

    kept = 0
    clipped = 0
    for v in bm.verts:
        d = (v.co - plane_co).dot(n)
        if d <= -1e-4:
            kept += 1
        elif d >= 1e-4:
            clipped += 1
    if kept < min_kept_verts or clipped < 1:
        return False

    geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
    bmesh.ops.bisect_plane(
        bm,
        geom=geom,
        dist=1e-5,
        plane_co=plane_co,
        plane_no=n,
        use_snap_center=False,
        clear_outer=True,
        clear_inner=False,
    )
    _cap_boundary_edges(bm)
    return True


def _compute_bounds(bm: bmesh.types.BMesh) -> tuple[Vector, Vector, Vector]:
    """Return (min_co, max_co, center) of the current BMesh."""
    if not bm.verts:
        z = Vector((0.0, 0.0, 0.0))
        return z, z, z
    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    mn = Vector((min(xs), min(ys), min(zs)))
    mx = Vector((max(xs), max(ys), max(zs)))
    return mn, mx, (mn + mx) * 0.5


def _sample_cleavage_planes(
    rng: random.Random,
    rock_geology: str,
    angularity: float,
    stratification: float,
    is_spire: bool,
) -> list[tuple[Vector, float]]:
    """Return a list of (outward_normal, fractional_offset_0_to_1) cleavage planes for the geology."""
    geol = (rock_geology or "GRANITE_ROUNDED").upper()
    if geol not in ROCK_GEOLOGIES:
        geol = "GRANITE_ROUNDED"

    planes: list[tuple[Vector, float]] = []
    # Higher angularity => deeper, more numerous planar cuts
    depth_bias = 0.58 + (1.0 - angularity) * 0.22  # ~0.58..0.80 of radius along normal

    if geol == "SEDIMENTARY_LAYERED":
        # Strong near-horizontal bedding planes (top/bottom slabs) + vertical orthogonal joint cracks
        n_horiz = 2 if not is_spire else 2
        for sign in (1.0, -1.0)[:n_horiz]:
            n = Vector((rng.uniform(-0.14, 0.14), rng.uniform(-0.14, 0.14), sign)).normalized()
            planes.append((n, rng.uniform(0.56, 0.78) * (0.92 if sign > 0 else 1.0)))
        joint_yaw = rng.uniform(0.0, math.tau)
        n_joints = rng.randint(5, 8)
        for j in range(n_joints):
            # Orthogonal/conjugate vertical joint sets
            ang = joint_yaw + (j % 4) * (math.pi * 0.5) + rng.uniform(-0.24, 0.24)
            tilt = rng.uniform(-0.22, 0.22) if not is_spire else rng.uniform(0.08, 0.28)
            n = Vector((math.cos(ang), math.sin(ang), tilt)).normalized()
            planes.append((n, rng.uniform(depth_bias, min(0.88, depth_bias + 0.18))))
        if stratification > 0.35:
            # Extra angled ledge shoulder cut
            ang = rng.uniform(0.0, math.tau)
            n = Vector((math.cos(ang) * 0.45, math.sin(ang) * 0.45, 0.88)).normalized()
            planes.append((n, rng.uniform(0.58, 0.76)))

    elif geol == "VOLCANIC_BASALT":
        # Quasi-hexagonal steep columnar vertical facets + crisp fractured top planes
        sides = rng.choice((5, 6, 7))
        base_yaw = rng.uniform(0.0, math.tau)
        for s in range(sides):
            ang = base_yaw + (math.tau * s) / sides + rng.uniform(-0.14, 0.14)
            tilt = rng.uniform(-0.12, 0.18) if not is_spire else rng.uniform(0.06, 0.22)
            n = Vector((math.cos(ang), math.sin(ang), tilt)).normalized()
            planes.append((n, rng.uniform(0.62, 0.82)))
        # 2-4 crisp angled top fractures
        for _ in range(rng.randint(2, 4)):
            ang = rng.uniform(0.0, math.tau)
            n = Vector((math.cos(ang) * rng.uniform(0.25, 0.65), math.sin(ang) * rng.uniform(0.25, 0.65), 1.0)).normalized()
            planes.append((n, rng.uniform(0.58, 0.80)))

    elif geol == "SHARP_SLATE":
        # Steeply tilted parallel foliation planes + sharp transverse snaps
        strike = rng.uniform(0.0, math.tau)
        dip = rng.uniform(0.95, 1.32)  # ~55..75 deg dip
        foliation_dir = Vector((math.cos(strike) * math.sin(dip), math.sin(strike) * math.sin(dip), math.cos(dip))).normalized()
        for side_sign in (1.0, -1.0):
            for _ in range(rng.randint(2, 3)):
                jitter = Vector((rng.uniform(-0.16, 0.16), rng.uniform(-0.16, 0.16), rng.uniform(-0.12, 0.12)))
                n = (foliation_dir * side_sign + jitter).normalized()
                planes.append((n, rng.uniform(0.52, 0.78)))
        # Transverse knife-edge snaps
        perp = strike + math.pi * 0.5
        for _ in range(rng.randint(3, 5)):
            ang = perp + rng.uniform(-0.45, 0.45)
            n = Vector((math.cos(ang), math.sin(ang), rng.uniform(0.15, 0.65))).normalized()
            planes.append((n, rng.uniform(0.56, 0.82)))

    elif geol == "LIMESTONE_KARST":
        # Terraced horizontal weathering shoulders + diagonal fracture planes
        for _ in range(2):
            ang = rng.uniform(0.0, math.tau)
            n = Vector((math.cos(ang) * 0.25, math.sin(ang) * 0.25, 0.96)).normalized()
            planes.append((n, rng.uniform(0.62, 0.82)))
        for _ in range(rng.randint(5, 8)):
            ang = rng.uniform(0.0, math.tau)
            tilt = rng.uniform(-0.30, 0.55)
            n = Vector((math.cos(ang), math.sin(ang), tilt)).normalized()
            planes.append((n, rng.uniform(0.60, 0.84)))

    else:  # GRANITE_ROUNDED
        # Broad gentle cleavage facets distributed evenly across 3D sphere
        n_cuts = rng.randint(6, 9)
        for idx in range(n_cuts):
            ang = (math.tau * idx) / n_cuts + rng.uniform(-0.35, 0.35)
            tilt = rng.uniform(-0.35, 0.85)
            n = Vector((math.cos(ang), math.sin(ang), tilt)).normalized()
            planes.append((n, rng.uniform(0.66, 0.86)))

    return planes


def _apply_geology_displacement(
    bm: bmesh.types.BMesh,
    rng: random.Random,
    rock_geology: str,
    angularity: float,
    stratification: float,
    is_spire: bool,
    is_stylized: bool,
) -> None:
    """Displace vertices with ridged multifractal detail, strata stepping, and karst/granite weathering."""
    geol = (rock_geology or "GRANITE_ROUNDED").upper()
    seed_off = Vector((rng.uniform(-40.0, 40.0), rng.uniform(-40.0, 40.0), rng.uniform(-40.0, 40.0)))
    mn, mx, center = _compute_bounds(bm)
    extent = max(0.35, (mx - mn).length * 0.5)

    bm.normal_update()
    disp_amp = extent * (0.065 if is_stylized else 0.135) * (0.72 + 0.45 * angularity)
    strata_freq = rng.uniform(4.2, 7.5) / max(0.5, (mx.z - mn.z) * 0.5)
    strata_phase = rng.uniform(0.0, math.tau)

    for v in bm.verts:
        p = v.co + seed_off
        # Ridged multifractal rock chipping
        ridge = noise.ridged_multi_fractal(p * (0.85 / max(0.45, extent * 0.55)), 0.9, 2.05, 3, 0.95, 1.4)
        ridge_centered = max(-0.8, min(1.2, (ridge - 0.55)))
        fine = noise.noise(p * (2.6 / max(0.45, extent * 0.55)))

        offset = (ridge_centered * 0.72 + fine * 0.28) * disp_amp

        # Horizontal sedimentary ledges / bedding planes
        if stratification > 0.08:
            warp = noise.noise(Vector((p.x * 0.45, p.y * 0.45, p.z * 0.25))) * 0.55
            s_wave = math.sin(v.co.z * strata_freq + strata_phase + warp)
            # Sharpen sine wave into stepped sedimentary shelves
            step = math.copysign(abs(s_wave) ** 0.55, s_wave)
            ledge_strength = extent * 0.075 * stratification
            # Push outward radially (XY) so strata form overhanging/recessed horizontal shelves
            radial = Vector((v.co.x - center.x, v.co.y - center.y, 0.0))
            if radial.length > 1e-4:
                v.co += radial.normalized() * (step * ledge_strength)

        # Geology-specific secondary micro-sculpture
        if geol == "LIMESTONE_KARST":
            # Vertical fluted rillenkarren + dissolution pockets
            flute = noise.noise(Vector((p.x * 3.8, p.y * 3.8, p.z * 0.65)))
            pit = max(0.0, noise.noise(p * 2.2) - 0.25)
            offset += (flute * 0.45 - pit * 0.85) * disp_amp * 0.75
        elif geol == "VOLCANIC_BASALT":
            # Crisp angular ridge emphasis
            offset *= 0.85 + 0.35 * angularity
        elif geol == "SHARP_SLATE":
            # Fine laminar chipping
            lam = noise.noise(Vector((p.x * 1.4, p.y * 1.4, p.z * 4.5)))
            offset += lam * disp_amp * 0.55

        # Keep displacement primarily along vertex normal (clamped to prevent self-intersection)
        max_step = extent * 0.16
        step_clamped = max(-max_step, min(max_step, offset))
        v.co += v.normal * step_clamped


def _ground_and_taper_underside(
    bm: bmesh.types.BMesh,
    embed_depth: float,
) -> None:
    """Sink rock base cleanly below Z=0 (capped at 42% of height so low slabs stay visible) and taper underside."""
    mn, mx, center = _compute_bounds(bm)
    height = max(0.15, mx.z - mn.z)
    eff_embed = min(abs(embed_depth), height * 0.42)
    z_shift = -mn.z - eff_embed
    for v in bm.verts:
        v.co.z += z_shift

    # Gently flatten and tuck vertices well below Z=0 so steep hillsides never expose hollow/floating bases
    bury_band = max(0.06, eff_embed * 0.85)
    for v in bm.verts:
        if v.co.z < -0.04:
            depth_t = min(1.0, (-v.co.z - 0.04) / bury_band)
            # Slight inward tuck + gentle bottom flattening
            v.co.x = center.x + (v.co.x - center.x) * (1.0 - 0.14 * depth_t)
            v.co.y = center.y + (v.co.y - center.y) * (1.0 - 0.14 * depth_t)
            if v.co.z < -eff_embed * 0.92:
                v.co.z = -eff_embed * 0.92 - (abs(v.co.z) - eff_embed * 0.92) * 0.25


def _build_geology_rock_core(
    name: str,
    rng: random.Random,
    rock_geology: str = "GRANITE_ROUNDED",
    angularity: float = 0.60,
    stratification: float = 0.35,
    is_spire: bool = False,
    is_stylized: bool = False,
    performance_tier: str = "BALANCED",
    scale_mult: float = 1.0,
    embed_depth: float = 0.30,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Core watertight 360-degree planar-cleavage rock generator."""
    geol = (rock_geology or "GRANITE_ROUNDED").upper()
    if geol not in ROCK_GEOLOGIES:
        geol = "GRANITE_ROUNDED"
    ang = max(0.15, min(0.95, float(angularity)))
    strat = max(0.0, min(1.0, float(stratification)))

    bm = bmesh.new()
    # Use subdivisions=3 in Photoreal so sliced boulders have organic natural rock curvature instead of low-poly flat wedges!
    bmesh.ops.create_icosphere(bm, subdivisions=2 if is_stylized else 3, radius=1.0)

    # 1. Macro rock proportions tailored to archetype & geology
    if is_spire:
        sx = rng.uniform(0.72, 1.15) * scale_mult
        sy = rng.uniform(0.68, 1.10) * scale_mult
        sz = rng.uniform(2.35, 3.85) * scale_mult
        lean_x = rng.uniform(-0.18, 0.18)
        lean_y = rng.uniform(-0.18, 0.18)
        for v in bm.verts:
            # Taper gracefully toward top while keeping a sturdy anchored base
            t = max(0.0, min(1.0, (v.co.z + 1.0) * 0.5))
            taper = 1.18 - 0.72 * (t ** 1.15)
            v.co.x = v.co.x * sx * taper + lean_x * t * sz * 0.35
            v.co.y = v.co.y * sy * taper + lean_y * t * sz * 0.35
            v.co.z = v.co.z * sz * 0.5
    else:
        if geol == "SEDIMENTARY_LAYERED":
            # Wide blocky slab / mesa boulder
            sx = rng.uniform(0.95, 1.55) * scale_mult
            sy = rng.uniform(0.80, 1.35) * scale_mult
            sz = rng.uniform(0.58, 0.95) * scale_mult
        elif geol == "VOLCANIC_BASALT":
            # Chunky polygonal / columnar block
            sx = rng.uniform(0.78, 1.25) * scale_mult
            sy = rng.uniform(0.75, 1.20) * scale_mult
            sz = rng.uniform(0.82, 1.35) * scale_mult
        elif geol == "SHARP_SLATE":
            # Elongated angular wedge
            sx = rng.uniform(1.00, 1.55) * scale_mult
            sy = rng.uniform(0.62, 1.05) * scale_mult
            sz = rng.uniform(0.72, 1.22) * scale_mult
        else:
            # Wide aspect-ratio variety (low flat-bedded slabs, angular blocks, irregular tall outcrops) — no uniform gumdrops!
            habit = rng.random()
            if habit < 0.38:
                # Low flat-bedded rock slab
                sx = rng.uniform(1.22, 1.78) * scale_mult
                sy = rng.uniform(0.92, 1.48) * scale_mult
                sz = rng.uniform(0.32, 0.52) * scale_mult
            elif habit < 0.72:
                # Asymmetrical angular block
                sx = rng.uniform(1.00, 1.58) * scale_mult
                sy = rng.uniform(0.74, 1.24) * scale_mult
                sz = rng.uniform(0.48, 0.72) * scale_mult
            else:
                # Taller irregular rocky outcrop
                sx = rng.uniform(0.88, 1.42) * scale_mult
                sy = rng.uniform(0.68, 1.16) * scale_mult
                sz = rng.uniform(0.65, 0.95) * scale_mult
        bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)
        # Stronger asymmetrical skew so boulders read as natural fractured outcrops instead of symmetric domes
        shear = Matrix.Identity(4)
        shear[0][2] = rng.uniform(-0.26, 0.26)
        shear[1][2] = rng.uniform(-0.26, 0.26)
        bmesh.ops.transform(bm, matrix=shear, verts=bm.verts)

    # 2. Planar cleavage slicing (6-14 deterministic geology-biased cuts, capped immediately)
    planes = _sample_cleavage_planes(rng, geol, ang, strat, is_spire=is_spire)
    for normal, frac in planes:
        mn, mx, center = _compute_bounds(bm)
        # Project current vertices onto normal to find exact extent along cut direction
        projs = [(v.co - center).dot(normal) for v in bm.verts]
        if not projs:
            break
        max_proj = max(projs)
        min_proj = min(projs)
        span = max_proj - min_proj
        if span < 0.25 * scale_mult:
            continue
        # Deepen cleavage cuts so boulders keep real flat geological facets instead of smooth soap-bar ellipsoids
        cut_dist = min_proj + span * max(0.54, min(0.84, frac))
        plane_co = center + normal * cut_dist
        _safe_bisect_and_cap(bm, plane_co=plane_co, plane_no=normal, min_kept_verts=14)

    # 3. Triangulate large planar cap n-gons & apply organic edge softening + subdivision for photoreal rock detail
    ngons = [f for f in bm.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(bm, faces=ngons)

    tier_upper = (performance_tier or "BALANCED").upper()
    if not is_stylized and tier_upper != "FAST" and len(bm.edges) < 750:
        bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=1, use_grid_fill=True)

    # Subtle edge relax (0.09) removes razor pinching while keeping crisp rock cleavage planes intact
    if not is_stylized:
        bmesh.ops.smooth_vert(
            bm,
            verts=list(bm.verts),
            factor=0.09,
            use_axis_x=True,
            use_axis_y=True,
            use_axis_z=True,
        )

    # 4. Multi-frequency ridged multifractal + horizontal strata displacement
    _apply_geology_displacement(
        bm,
        rng=rng,
        rock_geology=geol,
        angularity=ang,
        stratification=strat,
        is_spire=is_spire,
        is_stylized=is_stylized,
    )

    # 5. Final manifold safety check + slope-safe base grounding
    _cap_boundary_edges(bm)
    _ground_and_taper_underside(bm, embed_depth=embed_depth * max(0.35, min(1.3, scale_mult)))

    # Always smooth-shade in Photoreal mode (real rock crispness comes from subdivided crag displacement + PBR bump, not flat triangles!)
    use_smooth = not is_stylized
    for f in bm.faces:
        f.material_index = 0
    return _finalize_prop_mesh(bm, name, smooth=use_smooth, materials=materials)


def build_geology_boulder_mesh(
    name: str,
    rng: random.Random,
    rock_geology: str = "GRANITE_ROUNDED",
    angularity: float = 0.60,
    stratification: float = 0.35,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
    performance_tier: str = "BALANCED",
    scale_mult: float = 1.0,
) -> bpy.types.Mesh:
    """Build a watertight 360-degree geology-driven boulder mesh sunk deeply into slopes."""
    embed = rng.uniform(0.35, 0.48)
    return _build_geology_rock_core(
        name=name,
        rng=rng,
        rock_geology=rock_geology,
        angularity=angularity,
        stratification=stratification,
        is_spire=False,
        is_stylized=is_stylized,
        performance_tier=performance_tier,
        scale_mult=scale_mult,
        embed_depth=embed,
        materials=materials,
    )


def build_geology_spire_mesh(
    name: str,
    rng: random.Random,
    rock_geology: str = "GRANITE_ROUNDED",
    angularity: float = 0.60,
    stratification: float = 0.35,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
    performance_tier: str = "BALANCED",
    scale_mult: float = 1.0,
) -> bpy.types.Mesh:
    """Build a watertight 360-degree geology-driven rock spire / monolith mesh."""
    embed = rng.uniform(0.30, 0.42)
    return _build_geology_rock_core(
        name=name,
        rng=rng,
        rock_geology=rock_geology,
        angularity=angularity,
        stratification=stratification,
        is_spire=True,
        is_stylized=is_stylized,
        performance_tier=performance_tier,
        scale_mult=scale_mult,
        embed_depth=embed,
        materials=materials,
    )


def build_geology_cliff_slab_mesh(
    name: str,
    rng: random.Random,
    rock_geology: str = "GRANITE_ROUNDED",
    angularity: float = 0.72,
    stratification: float = 0.55,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
    performance_tier: str = "BALANCED",
    scale_mult: float = 1.65,
) -> bpy.types.Mesh:
    """Build a jagged, Voronoi-fractured embedded rock ledge (subdivisions>=4, zero boxy cube faces)."""
    geol = (rock_geology or "GRANITE_ROUNDED").upper()
    if geol not in ROCK_GEOLOGIES:
        geol = "GRANITE_ROUNDED"
    ang = max(0.50, min(0.95, float(angularity) + 0.10))
    strat = max(0.40, min(1.0, float(stratification)))

    bm = bmesh.new()
    # High-resolution subdivided hull (subdivisions=4 in Photoreal) eliminates 6-sided boxy/prism silhouettes
    subdiv = 2 if is_stylized else (3 if (performance_tier or "BALANCED").upper() == "FAST" else 4)
    bmesh.ops.create_icosphere(bm, subdivisions=subdiv, radius=1.0)

    # Wide, flatter, deeply embedded ledge proportions (sx 1.2..2.0, sy 0.9..1.5, sz 0.45..0.85)
    sx = rng.uniform(1.20, 2.00) * scale_mult
    sy = rng.uniform(0.90, 1.50) * scale_mult
    sz = rng.uniform(0.45, 0.85) * scale_mult
    bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)

    # Irregular asymmetrical shear so no two ledges share a symmetric outline
    shear = Matrix.Identity(4)
    shear[0][2] = rng.uniform(-0.32, 0.32)
    shear[1][2] = rng.uniform(-0.32, 0.32)
    shear[0][1] = rng.uniform(-0.18, 0.18)
    bmesh.ops.transform(bm, matrix=shear, verts=bm.verts)

    # Layer macro-fracture Voronoi (F1 + DISTANCE_TO_EDGE cracks) + stepped stratification + high-freq crag noise
    seed_off = Vector((rng.uniform(-60.0, 60.0), rng.uniform(-60.0, 60.0), rng.uniform(-60.0, 60.0)))
    mn, mx, center = _compute_bounds(bm)
    extent = max(0.5, (mx - mn).length * 0.5)
    bm.normal_update()

    disp_amp = extent * (0.09 if is_stylized else 0.19) * (0.78 + 0.35 * ang)
    strata_freq = rng.uniform(5.2, 8.8) / max(0.45, (mx.z - mn.z) * 0.5)
    strata_phase = rng.uniform(0.0, math.tau)
    vor_scale = 1.25 / max(0.6, extent * 0.55)

    for v in bm.verts:
        p = v.co + seed_off
        # Macro Voronoi cell fracture: F1 facet steps + (d2 - d1) sharp crevice cracks
        dists, _pts = noise.voronoi(p * vor_scale)
        f1 = dists[0]
        edge_crack = max(0.0, min(1.0, (dists[1] - dists[0]) * 2.4))
        vor_disp = (0.55 - f1) * 0.65 - (1.0 - edge_crack) * 0.42

        # High-frequency ridged crag breakup
        ridge = noise.ridged_multi_fractal(p * (1.15 / max(0.5, extent * 0.5)), 0.9, 2.1, 4, 0.95, 1.45)
        crag = max(-0.8, min(1.2, ridge - 0.52))
        fine = noise.noise(p * (3.2 / max(0.5, extent * 0.5)))

        offset = (vor_disp * 0.52 + crag * 0.34 + fine * 0.14) * disp_amp

        # Stepped horizontal bedding ledges
        warp = noise.noise(Vector((p.x * 0.5, p.y * 0.5, p.z * 0.3))) * 0.65
        s_wave = math.sin(v.co.z * strata_freq + strata_phase + warp)
        step = math.copysign(abs(s_wave) ** 0.50, s_wave)
        radial = Vector((v.co.x - center.x, v.co.y - center.y, 0.0))
        if radial.length > 1e-4:
            v.co += radial.normalized() * (step * extent * 0.095 * strat)

        max_step = extent * 0.22
        v.co += v.normal * max(-max_step, min(max_step, offset))

    _ground_and_taper_underside(bm, embed_depth=0.68 * scale_mult)
    for f in bm.faces:
        f.material_index = 0
    return _finalize_prop_mesh(bm, name, smooth=(not is_stylized), materials=materials)

"""Procedural BMesh prop, shrub, landmark, and multi-species groundcover geometry factories."""

from __future__ import annotations

import math
import random
from typing import Any

import bmesh
import bpy
from mathutils import Matrix, Vector, noise


def _get_leaf_uv_layer(bm: bmesh.types.BMesh):
    """Return an explicitly named UV layer ('leaf_uv') readable by ShaderNodeUVMap on Cycles GN instances."""
    return bm.loops.layers.uv.get("leaf_uv") or bm.loops.layers.uv.new("leaf_uv")


def _finalize_prop_mesh(
    bm: bmesh.types.BMesh,
    name: str,
    smooth: bool = True,
    has_leaf_uv: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Convert BMesh to Mesh, attaching material slots BEFORE bm.to_mesh() so material_index >= 1 is never clamped to 0."""
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.faces.ensure_lookup_table()
    face_mat_indices = [int(f.material_index) for f in bm.faces]
    mesh = bpy.data.meshes.new(name)
    if materials:
        for mat in materials:
            mesh.materials.append(mat)
    bm.to_mesh(mesh)
    bm.free()
    if hasattr(mesh, "polygons"):
        max_slot = max(0, len(mesh.materials) - 1) if len(mesh.materials) > 0 else 0
        for idx, poly in enumerate(mesh.polygons):
            poly.use_smooth = smooth
            if idx < len(face_mat_indices):
                poly.material_index = min(max_slot, face_mat_indices[idx]) if len(mesh.materials) > 0 else face_mat_indices[idx]
    if has_leaf_uv and hasattr(mesh, "uv_layers"):
        uv_layer = mesh.uv_layers.get("leaf_uv")
        if uv_layer is not None:
            mesh.uv_layers.active = uv_layer
            uv_layer.active_render = True
    return mesh


def _add_curved_branch(
    bm: bmesh.types.BMesh,
    start: Vector,
    direction: Vector,
    length: float,
    r_base: float,
    r_tip: float,
    bend: Vector,
    s_curve: Vector | None = None,
    segments: int = 6,
    sides: int = 7,
    mat_idx: int = 0,
    flare_base: float = 1.0,
    root_flutes: int = 0,
    flute_phase: float = 0.0,
) -> tuple[Vector, list[Vector]]:
    """Create a smooth organic S-curve wood trunk/limb with asymmetric noise-perturbed root flare."""
    dir_n = direction.normalized()
    up_ref = Vector((0.0, 0.0, 1.0)) if abs(dir_n.z) < 0.92 else Vector((1.0, 0.0, 0.0))
    u_axis = dir_n.cross(up_ref).normalized()
    v_axis = dir_n.cross(u_axis).normalized()
    s_vec = s_curve if s_curve is not None else Vector((0.0, 0.0, 0.0))

    rings: list[list[bmesh.types.BMVert]] = []
    spine_pts: list[Vector] = []
    for i in range(segments):
        t = i / max(1, segments - 1)
        # Smooth natural S-curve + parabolic lean
        s_wave = math.sin(t * math.pi * 1.5) * 0.45
        center = start + dir_n * (length * t) + bend * (t * t) + s_vec * s_wave
        spine_pts.append(center)
        # Organic tapering + exponential root buttress flare near base
        base_rad = r_base * ((1.0 - t) ** 0.85) + r_tip * t
        flare_mult = 1.0 + (flare_base - 1.0) * math.exp(-t * 6.5)
        ring = []
        for s in range(sides):
            ang = (math.tau * s) / sides
            flute = 1.0
            if root_flutes > 0 and t < 0.30:
                asym = (
                    0.50
                    + 0.32 * math.sin(ang * root_flutes + flute_phase)
                    + 0.18 * math.cos(ang * (root_flutes + 1) - flute_phase * 1.7)
                )
                n_jit = noise.noise(Vector((math.cos(ang) * 1.6 + flute_phase, math.sin(ang) * 1.6, t * 4.0)))
                flute = 1.0 + (0.28 * asym + 0.12 * n_jit) * math.exp(-t * 6.8)
            rad = max(0.012, base_rad * flare_mult * flute)
            p = center + (u_axis * math.cos(ang) + v_axis * math.sin(ang)) * rad
            ring.append(bm.verts.new(p))
        rings.append(ring)

    for i in range(segments - 1):
        for s in range(sides):
            sn = (s + 1) % sides
            f = bm.faces.new((rings[i][s], rings[i][sn], rings[i + 1][sn], rings[i + 1][s]))
            f.material_index = mat_idx
    cap = bm.faces.new(rings[-1])
    cap.material_index = mat_idx
    return spine_pts[-1], spine_pts


def _add_leaf_card(
    bm: bmesh.types.BMesh,
    center: Vector,
    rot_mat: Matrix,
    length: float,
    width: float,
    cup: float = 0.16,
    mat_idx: int = 1,
    uv_layer=None,
) -> None:
    """Add a gently curved UV-mapped botanical sprig quad (maps 768x768 RGBA leaf/needle/fern PNG)."""
    if uv_layer is None:
        uv_layer = _get_leaf_uv_layer(bm)
    hw = width * 0.5
    drop = -cup * length * 0.35
    lift = cup * width * 0.42
    p0 = Vector((-hw * 0.86, 0.0, 0.0))
    p1 = Vector((hw * 0.86, 0.0, 0.0))
    p2 = Vector((hw, length, drop + lift))
    p3 = Vector((-hw, length, drop + lift))
    v0 = bm.verts.new(center + (rot_mat @ p0))
    v1 = bm.verts.new(center + (rot_mat @ p1))
    v2 = bm.verts.new(center + (rot_mat @ p2))
    v3 = bm.verts.new(center + (rot_mat @ p3))
    f = bm.faces.new((v0, v1, v2, v3))
    f.material_index = mat_idx
    uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    for loop, uv in zip(f.loops, uvs):
        loop[uv_layer].uv = uv


def _add_crossed_leaf_sprig(
    bm: bmesh.types.BMesh,
    center: Vector,
    outward_dir: Vector,
    rng: random.Random,
    length: float,
    width: float,
    mat_idx: int = 1,
    uv_layer=None,
) -> None:
    """Create a 3D crossed 2-quad botanical sprig cluster oriented organically outward from a twig tip."""
    if uv_layer is None:
        uv_layer = _get_leaf_uv_layer(bm)
    d = outward_dir.normalized() if outward_dir.length > 1e-4 else Vector((0.0, 1.0, 0.2)).normalized()
    yaw = math.atan2(d.y, d.x) - math.pi * 0.5 + rng.uniform(-0.65, 0.65)
    pitch = math.asin(max(-0.85, min(0.85, d.z))) + rng.uniform(-0.55, 0.45)
    roll_base = rng.uniform(-0.5, 0.5)

    # First curved sprig quad
    rot1 = (
        Matrix.Rotation(yaw, 3, "Z")
        @ Matrix.Rotation(pitch, 3, "X")
        @ Matrix.Rotation(roll_base, 3, "Y")
    )
    _add_leaf_card(bm, center, rot1, length=length, width=width, cup=rng.uniform(0.12, 0.22), mat_idx=mat_idx, uv_layer=uv_layer)

    # Intersecting second quad rolled ~65 deg so the sprig has genuine 3D fullness from every camera angle!
    rot2 = (
        Matrix.Rotation(yaw + rng.uniform(-0.28, 0.28), 3, "Z")
        @ Matrix.Rotation(pitch + rng.uniform(-0.25, 0.25), 3, "X")
        @ Matrix.Rotation(roll_base + rng.uniform(0.95, 1.35), 3, "Y")
    )
    jitter_off = Vector((rng.uniform(-0.05, 0.05), rng.uniform(-0.05, 0.05), rng.uniform(-0.04, 0.04)))
    _add_leaf_card(
        bm,
        center + jitter_off,
        rot2,
        length=length * rng.uniform(0.85, 1.12),
        width=width * rng.uniform(0.85, 1.12),
        cup=rng.uniform(0.12, 0.22),
        mat_idx=mat_idx,
        uv_layer=uv_layer,
    )


def _add_twig_foliage_cluster(
    bm: bmesh.types.BMesh,
    twig_tip: Vector,
    twig_dir: Vector,
    rng: random.Random,
    pair_count: int,
    spread_radius: float,
    sprig_len: float,
    sprig_width: float,
    mat_idx: int = 1,
    uv_layer=None,
) -> None:
    """Populate airy crossed 2-quad leaf sprig clusters strictly anchored around a terminal twig tip."""
    if uv_layer is None:
        uv_layer = _get_leaf_uv_layer(bm)
    for _ in range(pair_count):
        ang = rng.uniform(0.0, math.tau)
        elev = rng.uniform(-0.35, 0.72)
        dist = rng.uniform(0.04, spread_radius)
        local_off = Vector((
            math.cos(ang) * math.cos(elev) * dist,
            math.sin(ang) * math.cos(elev) * dist,
            math.sin(elev) * dist * 0.65,
        ))
        out_dir = (twig_dir * 0.55 + local_off.normalized() * 0.45).normalized()
        s_j = rng.uniform(0.78, 1.24)
        _add_crossed_leaf_sprig(
            bm,
            center=twig_tip + local_off,
            outward_dir=out_dir,
            rng=rng,
            length=sprig_len * s_j,
            width=sprig_width * s_j,
            mat_idx=mat_idx,
            uv_layer=uv_layer,
        )


def _add_base_rubble_skirt(
    bm: bmesh.types.BMesh,
    rng: random.Random,
    base_radius: float,
    count_range: tuple[int, int],
    offset: Vector,
    is_stylized: bool = False,
    dist_mult_range: tuple[float, float] = (0.85, 1.65),
    size_range: tuple[float, float] = (0.20, 0.46),
    mat_idx: int = 0,
) -> None:
    """Nestle fractured talus/rubble debris chunks around a landmark base so it sits solidly on sloped terrain."""
    count = rng.randint(count_range[0], count_range[1])
    for _ in range(count):
        ang = rng.uniform(0.0, math.tau)
        dist = base_radius * rng.uniform(dist_mult_range[0], dist_mult_range[1])
        r_size = rng.uniform(size_range[0], size_range[1])
        r_mat = (
            Matrix.Translation((math.cos(ang) * dist, math.sin(ang) * dist, r_size * 0.24 - 0.06))
            @ Matrix.Rotation(rng.uniform(0.0, math.tau), 4, "Z")
            @ Matrix.Rotation(rng.uniform(-0.30, 0.30), 4, "X")
            @ Matrix.Diagonal((r_size * 1.28, r_size * 0.92, r_size * 0.66, 1.0))
        )
        res_rub = bmesh.ops.create_icosphere(bm, subdivisions=1, radius=0.62, matrix=r_mat)
        chip = 0.025 if is_stylized else 0.065
        for v in res_rub["verts"]:
            v.co += Vector((noise.noise(v.co * 3.0 + offset) * chip,) * 3)
            v.co.z = max(-0.20, v.co.z)
        for v in res_rub["verts"]:
            for f in v.link_faces:
                f.material_index = mat_idx


def _build_boulder_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
    add_base_rubble: bool = True,
) -> bpy.types.Mesh:
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=2 if is_stylized else 3, radius=1.0)
    offset = Vector((rng.uniform(-50, 50), rng.uniform(-50, 50), rng.uniform(-50, 50)))
    sx = rng.uniform(0.85, 1.48)
    sy = rng.uniform(0.85, 1.48)
    sz = rng.uniform(0.45, 0.90)
    freq = rng.uniform(1.0, 1.8)

    for v in bm.verts:
        p = v.co * freq + offset
        n1 = noise.noise(p)
        if is_stylized:
            disp = 1.0 + 0.26 * n1
        else:
            ridge = 1.0 - abs(noise.noise(p * 2.1))
            fine = noise.noise(p * 4.2) * 0.08
            strata = math.sin(v.co.z * 6.5 + n1 * 2.0) * 0.045
            disp = 0.85 + 0.28 * n1 + 0.22 * ridge + strata + fine
        v.co = Vector((v.co.x * sx * disp, v.co.y * sy * disp, v.co.z * sz * disp))
        if v.co.z < -0.22:
            v.co.z = -0.22 + (v.co.z + 0.22) * 0.25

    # Shallow sink (-0.22m) below Z=0 so rocks sit solidly on slopes without poking under thin terrain
    min_z = min((v.co.z for v in bm.verts), default=0.0)
    for v in bm.verts:
        v.co.z -= min_z + 0.22

    if add_base_rubble:
        _add_base_rubble_skirt(
            bm,
            rng,
            base_radius=max(sx, sy),
            count_range=(2, 4),
            offset=offset,
            is_stylized=is_stylized,
            dist_mult_range=(0.82, 1.38),
            size_range=(0.18, 0.40),
            mat_idx=0,
        )

    return _finalize_prop_mesh(bm, name, smooth=not is_stylized, materials=materials)


def _build_rock_spire_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
    add_base_rubble: bool = True,
) -> bpy.types.Mesh:
    bm = bmesh.new()
    height = rng.uniform(3.2, 6.0)
    base_radius = rng.uniform(0.85, 1.45)
    rings = 7 if is_stylized else 13
    sides = rng.randint(5, 7) if is_stylized else rng.randint(10, 13)
    offset = Vector((rng.uniform(-30, 30), rng.uniform(-30, 30), rng.uniform(-30, 30)))
    lean_x = rng.uniform(-0.38, 0.38)
    lean_y = rng.uniform(-0.38, 0.38)

    ring_verts: list[list[bmesh.types.BMVert]] = []
    for r in range(rings):
        t = r / (rings - 1)
        z = -0.45 + t * (height + 0.45)
        taper = max(0.06, (1.0 - t) ** 0.72)
        strata_step = 0.0 if is_stylized else (0.09 * math.sin(t * 20.0))
        ring: list[bmesh.types.BMVert] = []
        for s in range(sides):
            ang = (math.tau * s) / sides + t * 0.22
            n_val = abs(noise.noise(Vector((math.cos(ang), math.sin(ang), t * 2.8)) + offset))
            rad_var = 0.72 + 0.48 * n_val + strata_step
            rad = base_radius * taper * rad_var
            x = math.cos(ang) * rad + lean_x * t * height * 0.25
            y = math.sin(ang) * rad + lean_y * t * height * 0.25
            ring.append(bm.verts.new((x, y, z)))
        ring_verts.append(ring)

    bm.verts.ensure_lookup_table()
    for r in range(rings - 1):
        for s in range(sides):
            s_next = (s + 1) % sides
            bm.faces.new((ring_verts[r][s], ring_verts[r][s_next], ring_verts[r + 1][s_next], ring_verts[r + 1][s]))

    top_center = bm.verts.new((lean_x * height * 0.25, lean_y * height * 0.25, height + 0.15))
    for s in range(sides):
        s_next = (s + 1) % sides
        bm.faces.new((ring_verts[-1][s], ring_verts[-1][s_next], top_center))
    bm.faces.new(list(reversed(ring_verts[0])))

    if add_base_rubble:
        _add_base_rubble_skirt(
            bm,
            rng,
            base_radius=base_radius,
            count_range=(3, 5),
            offset=offset,
            is_stylized=is_stylized,
            dist_mult_range=(0.88, 1.55),
            size_range=(0.24, 0.56),
            mat_idx=0,
        )

    return _finalize_prop_mesh(bm, name, smooth=not is_stylized, materials=materials)


def _build_shrub_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Woody understory shrub (0.8-1.8m) with crooked branching twig stems + small broadleaf sprig clusters."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    offset = Vector((rng.uniform(-25, 25), rng.uniform(-25, 25), 0.0))

    if is_stylized:
        clumps = rng.randint(4, 6)
        for i in range(clumps):
            ang = (math.tau * i) / clumps + rng.uniform(-0.4, 0.4)
            dist = rng.uniform(0.0, 0.58)
            rad = rng.uniform(0.42, 0.80)
            center = Vector((math.cos(ang) * dist, math.sin(ang) * dist, rad * 0.45 - 0.12))
            res = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=rad, matrix=Matrix.Translation(center))
            for v in res["verts"]:
                n = noise.noise(v.co * 1.4 + offset)
                v.co += (v.co - center) * (0.20 * n)
                v.co.z = max(-0.22, v.co.z * 0.76)
        for f in bm.faces:
            f.material_index = 1
    else:
        # 5-7 crooked woody stems rising 0.90-1.75m (sunk -0.28m for slope grounding) with forked twigs & leaf sprigs
        stems = rng.randint(5, 7)
        for i in range(stems):
            ang = (math.tau * i) / stems + rng.uniform(-0.38, 0.38)
            tilt = rng.uniform(0.28, 0.78)
            stem_len = rng.uniform(0.95, 1.75)
            s_dir = Vector((math.cos(ang) * math.sin(tilt), math.sin(ang) * math.sin(tilt), math.cos(tilt)))
            bend = Vector((math.cos(ang) * rng.uniform(0.10, 0.28), math.sin(ang) * rng.uniform(0.10, 0.28), rng.uniform(-0.08, 0.12)))
            tip, spine = _add_curved_branch(
                bm,
                start=Vector((rng.uniform(-0.08, 0.08), rng.uniform(-0.08, 0.08), -0.28)),
                direction=s_dir,
                length=stem_len + 0.10,
                r_base=rng.uniform(0.022, 0.036),
                r_tip=0.008,
                bend=bend,
                s_curve=Vector((rng.uniform(-0.08, 0.08), rng.uniform(-0.08, 0.08), 0.0)),
                segments=4,
                sides=5,
                mat_idx=0,
            )
            # 1-2 lateral woody twigs per stem
            for fork_idx in (max(1, len(spine) - 3), max(1, len(spine) - 2)):
                f_ang = ang + rng.uniform(-0.95, 0.95)
                f_elev = rng.uniform(0.18, 0.65)
                f_dir = Vector((math.cos(f_ang) * math.cos(f_elev), math.sin(f_ang) * math.cos(f_elev), math.sin(f_elev)))
                f_tip, _ = _add_curved_branch(
                    bm,
                    start=spine[fork_idx],
                    direction=f_dir,
                    length=rng.uniform(0.32, 0.58),
                    r_base=0.014,
                    r_tip=0.006,
                    bend=Vector((0.0, 0.0, rng.uniform(-0.04, 0.08))),
                    segments=3,
                    sides=4,
                    mat_idx=0,
                )
                _add_twig_foliage_cluster(
                    bm,
                    twig_tip=f_tip,
                    twig_dir=f_dir,
                    rng=rng,
                    pair_count=4,
                    spread_radius=0.28,
                    sprig_len=rng.uniform(0.32, 0.46),
                    sprig_width=rng.uniform(0.28, 0.42),
                    mat_idx=1,
                    uv_layer=uv_layer,
                )
            # Mid-stem foliage fill so shrubs read as lush organic bushes rather than bare black spider-brooms
            if len(spine) >= 3:
                _add_twig_foliage_cluster(
                    bm,
                    twig_tip=spine[len(spine) // 2],
                    twig_dir=s_dir,
                    rng=rng,
                    pair_count=3,
                    spread_radius=0.26,
                    sprig_len=rng.uniform(0.28, 0.42),
                    sprig_width=rng.uniform(0.26, 0.38),
                    mat_idx=1,
                    uv_layer=uv_layer,
                )
            _add_twig_foliage_cluster(
                bm,
                twig_tip=tip,
                twig_dir=s_dir,
                rng=rng,
                pair_count=4,
                spread_radius=0.30,
                sprig_len=rng.uniform(0.34, 0.48),
                sprig_width=rng.uniform(0.30, 0.44),
                mat_idx=1,
                uv_layer=uv_layer,
            )

    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=not is_stylized, materials=materials)


def _add_arching_frond(
    bm: bmesh.types.BMesh,
    origin: Vector,
    azimuth: float,
    length: float,
    width: float,
    arch_height: float,
    droop: float,
    roll: float,
    mat_idx: int,
    uv_layer: Any,
) -> None:
    """Create a graceful 3-segment curved botanical frond (4 vertex rows) arching outward and drooping gently."""
    ca, sa = math.cos(azimuth), math.sin(azimuth)
    fwd = Vector((ca, sa, 0.0))
    side = Vector((-sa, ca, 0.0))
    up = Vector((0.0, 0.0, 1.0))
    side_tilted = (side * math.cos(roll) + up * math.sin(roll)).normalized()

    # 4 lengthwise stations: base -> ascending arch -> crest -> gently drooping tip
    stations = (
        (0.00, 0.00, 0.28, 0.00),
        (0.34, arch_height * 0.72, 0.92, 0.34),
        (0.70, arch_height * 0.96 - droop * 0.18, 1.00, 0.70),
        (1.00, arch_height * 0.44 - droop, 0.42, 1.00),
    )
    rows: list[tuple[Any, Any]] = []
    for t_len, z_off, w_fac, v_uv in stations:
        center = origin + fwd * (length * t_len) + Vector((0.0, 0.0, z_off))
        hw = width * 0.5 * w_fac
        vl = bm.verts.new(center - side_tilted * hw)
        vr = bm.verts.new(center + side_tilted * hw)
        rows.append((vl, vr))

    v_coords = (0.0, 0.34, 0.70, 1.0)
    for seg in range(3):
        vl0, vr0 = rows[seg]
        vl1, vr1 = rows[seg + 1]
        v0, v1 = v_coords[seg], v_coords[seg + 1]
        try:
            face = bm.faces.new([vl0, vr0, vr1, vl1])
            face.material_index = mat_idx
            uvs = ((0.0, v0), (1.0, v0), (1.0, v1), (0.0, v1))
            for loop, uv in zip(face.loops, uvs):
                loop[uv_layer].uv = uv
        except ValueError:
            pass


def _build_fern_rosette_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Ankle/knee-height arching woodland fern rosette (0.26-0.44m) with 3-segment gracefully drooping fronds."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    fronds = 9 if not is_stylized else 6
    base_ang = rng.uniform(0.0, math.tau)
    for i in range(fronds):
        # Two natural rings: inner upright-arching young fronds + outer longer gracefully drooping fronds
        is_inner = i < (fronds // 3)
        ang = base_ang + (math.tau * i) / fronds + rng.uniform(-0.28, 0.28)
        f_len = rng.uniform(0.30, 0.44) if is_inner else rng.uniform(0.42, 0.62)
        f_wid = f_len * rng.uniform(0.34, 0.44)
        arch_h = rng.uniform(0.28, 0.42) if is_inner else rng.uniform(0.22, 0.36)
        droop = rng.uniform(0.08, 0.16) if is_inner else rng.uniform(0.16, 0.28)
        origin = Vector((math.cos(ang) * 0.03, math.sin(ang) * 0.03, -0.03))
        _add_arching_frond(
            bm,
            origin=origin,
            azimuth=ang,
            length=f_len,
            width=f_wid,
            arch_height=arch_h,
            droop=droop,
            roll=rng.uniform(-0.22, 0.22),
            mat_idx=0,
            uv_layer=uv_layer,
        )
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=True, materials=materials)


def _build_grass_tuft_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Ankle-height wispy woodland grass / sedge clump (0.18-0.36m) with gently curving tapered blade cards."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    cards = 6 if not is_stylized else 4
    base_ang = rng.uniform(0.0, math.tau)
    for i in range(cards):
        ang = base_ang + (math.tau * i) / cards + rng.uniform(-0.35, 0.35)
        origin = Vector((rng.uniform(-0.14, 0.14), rng.uniform(-0.14, 0.14), -0.03))
        c_len = rng.uniform(0.22, 0.38)
        c_wid = rng.uniform(0.18, 0.30)
        arch_h = rng.uniform(0.18, 0.34)
        droop = rng.uniform(0.05, 0.15)
        _add_arching_frond(
            bm,
            origin=origin,
            azimuth=ang,
            length=c_len,
            width=c_wid,
            arch_height=arch_h,
            droop=droop,
            roll=rng.uniform(-0.30, 0.30),
            mat_idx=0,
            uv_layer=uv_layer,
        )
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=True, materials=materials)


def _build_meadow_grass_patch_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Wide (1.1-1.45m) multi-tuft meadow grass carpet patch for dense, continuous rolling grass fields."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    tuft_count = 8 if not is_stylized else 5
    for t_idx in range(tuft_count):
        if t_idx == 0:
            tx, ty = 0.0, 0.0
        else:
            r = rng.uniform(0.18, 0.58)
            th = (math.tau * (t_idx - 1)) / max(1, tuft_count - 1) + rng.uniform(-0.42, 0.42)
            tx = math.cos(th) * r
            ty = math.sin(th) * r
        cards_per_tuft = 4 if not is_stylized else 3
        height_bias = rng.uniform(0.82, 1.24)
        for c_idx in range(cards_per_tuft):
            ang = (math.tau * c_idx) / cards_per_tuft + rng.uniform(-0.45, 0.45)
            orig = Vector((tx + rng.uniform(-0.05, 0.05), ty + rng.uniform(-0.05, 0.05), -0.12))
            _add_arching_frond(
                bm,
                origin=orig,
                azimuth=ang,
                length=rng.uniform(0.28, 0.48) * height_bias,
                width=rng.uniform(0.22, 0.36),
                arch_height=rng.uniform(0.24, 0.46) * height_bias,
                droop=rng.uniform(0.06, 0.18),
                roll=rng.uniform(-0.35, 0.35),
                mat_idx=0,
                uv_layer=uv_layer,
            )
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=True, materials=materials)


def _build_herb_cluster_mesh(
    name: str,
    rng: random.Random,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Low sprawling broadleaf forest floor herbs / clover patch (0.10-0.22m height)."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    for i in range(rng.randint(4, 6)):
        ang = (math.tau * i) / 5.0 + rng.uniform(-0.4, 0.4)
        dist = rng.uniform(0.02, 0.20)
        pos = Vector((math.cos(ang) * dist, math.sin(ang) * dist, rng.uniform(0.04, 0.14)))
        rot = (
            Matrix.Rotation(rng.uniform(0.0, math.tau), 3, "Z")
            @ Matrix.Rotation(rng.uniform(-0.26, 0.26), 3, "X")
            @ Matrix.Rotation(rng.uniform(-0.26, 0.26), 3, "Y")
        )
        h_size = rng.uniform(0.22, 0.36)
        _add_leaf_card(bm, pos, rot, length=h_size, width=h_size * 0.94, cup=0.045, mat_idx=0, uv_layer=uv_layer)
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=True, materials=materials)


def _build_fallen_log_mesh(
    name: str,
    rng: random.Random,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Craggy weathered fallen mossy woodland log (1.2-2.8m) resting flush on the forest floor."""
    bm = bmesh.new()
    log_len = rng.uniform(1.25, 2.75)
    r_base = rng.uniform(0.11, 0.22)
    ang = rng.uniform(0.0, math.tau)
    l_dir = Vector((math.cos(ang), math.sin(ang), rng.uniform(-0.03, 0.03)))
    start = -l_dir * (log_len * 0.5) + Vector((0.0, 0.0, r_base * 0.42))
    _, spine = _add_curved_branch(
        bm,
        start=start,
        direction=l_dir,
        length=log_len,
        r_base=r_base,
        r_tip=r_base * rng.uniform(0.68, 0.88),
        bend=Vector((-math.sin(ang) * rng.uniform(-0.18, 0.18), math.cos(ang) * rng.uniform(-0.18, 0.18), -0.04)),
        s_curve=Vector((rng.uniform(-0.08, 0.08), rng.uniform(-0.08, 0.08), 0.0)),
        segments=7,
        sides=8,
        mat_idx=0,
    )
    # Add 1-2 short broken snag stubs along the decaying trunk
    for _ in range(rng.randint(1, 2)):
        st_idx = rng.randint(1, max(1, len(spine) - 2))
        s_ang = ang + rng.choice((-1.0, 1.0)) * rng.uniform(0.55, 1.25)
        s_elev = rng.uniform(0.15, 0.65)
        s_dir = Vector((math.cos(s_ang) * math.cos(s_elev), math.sin(s_ang) * math.cos(s_elev), math.sin(s_elev)))
        _add_curved_branch(
            bm,
            start=spine[st_idx],
            direction=s_dir,
            length=rng.uniform(0.28, 0.65),
            r_base=r_base * 0.38,
            r_tip=r_base * 0.14,
            bend=Vector((0.0, 0.0, rng.uniform(-0.05, 0.08))),
            segments=3,
            sides=5,
            mat_idx=0,
        )
    # Slight organic gnarl on vertices
    offset = Vector((rng.uniform(-30, 30), rng.uniform(-30, 30), rng.uniform(-30, 30)))
    for v in bm.verts:
        n = noise.noise(v.co * 3.2 + offset) * 0.025
        v.co += Vector((n, n, n * 0.6))
    return _finalize_prop_mesh(bm, name, smooth=True, materials=materials)


def _build_leaf_litter_mesh(
    name: str,
    rng: random.Random,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Low-lying cluster of scattered fallen leaves lifted slightly (Z=0.035..0.085m) above micro-displaced soil."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    for _ in range(rng.randint(7, 10)):
        ang = rng.uniform(0.0, math.tau)
        dist = rng.uniform(0.02, 0.42)
        pos = Vector((math.cos(ang) * dist, math.sin(ang) * dist, rng.uniform(0.035, 0.085)))
        rot = (
            Matrix.Rotation(rng.uniform(0.0, math.tau), 3, "Z")
            @ Matrix.Rotation(rng.uniform(-0.18, 0.18), 3, "X")
            @ Matrix.Rotation(rng.uniform(-0.18, 0.18), 3, "Y")
        )
        l_size = rng.uniform(0.28, 0.46)
        _add_leaf_card(bm, pos, rot, length=l_size, width=l_size * 0.88, cup=0.055, mat_idx=0, uv_layer=uv_layer)
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=True, materials=materials)


def _build_shore_rock_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    variant: int = 0,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Angular, craggy displaced rock variants (boulder, fractured cobble, gravel cluster) sunk into banks."""
    bm = bmesh.new()
    offset = Vector((rng.uniform(-40, 40), rng.uniform(-40, 40), rng.uniform(-40, 40)))

    def _add_craggy_chunk(center: Vector, radius: float, scale_xyz: tuple[float, float, float], subs: int):
        res = bmesh.ops.create_icosphere(bm, subdivisions=subs, radius=radius, matrix=Matrix.Translation(center))
        sx, sy, sz = scale_xyz
        freq = rng.uniform(1.5, 2.6)
        for v in res["verts"]:
            local = v.co - center
            p = local * freq + offset
            n1 = noise.noise(p)
            ridge = 1.0 - abs(noise.noise(p * 2.2))
            chip = abs(noise.noise(p * 3.8))
            # Sharp geological facets & angular breaks (no smooth oval eggs!)
            disp = 0.72 + 0.34 * ridge + 0.24 * n1 - 0.16 * chip
            nx = local.x * sx * disp
            ny = local.y * sy * disp
            nz = local.z * sz * disp
            # Flatten one fractured bedding plane for realistic angular stone slabs
            if nz > radius * sz * 0.48:
                nz = radius * sz * 0.48 + (nz - radius * sz * 0.48) * 0.25
            v.co = center + Vector((nx, ny, nz))

    if variant == 2:
        # Clustered angular shoreline gravel / scree chunks
        for _ in range(rng.randint(3, 5)):
            ang = rng.uniform(0.0, math.tau)
            dist = rng.uniform(0.05, 0.34)
            _add_craggy_chunk(
                center=Vector((math.cos(ang) * dist, math.sin(ang) * dist, rng.uniform(-0.04, 0.06))),
                radius=rng.uniform(0.14, 0.26),
                scale_xyz=(rng.uniform(0.9, 1.5), rng.uniform(0.75, 1.3), rng.uniform(0.42, 0.72)),
                subs=1,
            )
    elif variant == 1:
        # Fractured flat-layered cobble stone
        _add_craggy_chunk(
            center=Vector((0.0, 0.0, 0.0)),
            radius=rng.uniform(0.36, 0.50),
            scale_xyz=(rng.uniform(1.1, 1.65), rng.uniform(0.8, 1.3), rng.uniform(0.35, 0.58)),
            subs=2,
        )
    else:
        # Angular craggy shoreline boulder
        _add_craggy_chunk(
            center=Vector((0.0, 0.0, 0.0)),
            radius=rng.uniform(0.50, 0.72),
            scale_xyz=(rng.uniform(0.9, 1.45), rng.uniform(0.85, 1.35), rng.uniform(0.55, 0.92)),
            subs=2,
        )

    min_z = min((v.co.z for v in bm.verts), default=0.0)
    for v in bm.verts:
        v.co.z -= min_z + 0.24
    # Flat-shaded craggy rock facets read crisply in Cycles instead of smooth shiny eggs
    return _finalize_prop_mesh(bm, name, smooth=False, materials=materials)


def _build_fallen_twig_mesh(
    name: str,
    rng: random.Random,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Cheap low-poly forked fallen woodland branch/twig cluster for natural trunk-base & forest-floor clutter."""
    bm = bmesh.new()
    for _ in range(rng.randint(2, 3)):
        ang = rng.uniform(0.0, math.tau)
        origin = Vector((rng.uniform(-0.22, 0.22), rng.uniform(-0.22, 0.22), rng.uniform(0.01, 0.04)))
        t_dir = Vector((math.cos(ang), math.sin(ang), rng.uniform(-0.04, 0.08))).normalized()
        t_len = rng.uniform(0.42, 0.88)
        tip, spine = _add_curved_branch(
            bm,
            start=origin,
            direction=t_dir,
            length=t_len,
            r_base=rng.uniform(0.022, 0.042),
            r_tip=0.009,
            bend=Vector((0.0, 0.0, rng.uniform(-0.04, 0.06))),
            segments=3,
            sides=4,
            mat_idx=0,
        )
        # Small forked side twig
        fork_ang = ang + rng.choice((-0.65, 0.65)) + rng.uniform(-0.2, 0.2)
        f_dir = Vector((math.cos(fork_ang), math.sin(fork_ang), rng.uniform(0.02, 0.14))).normalized()
        _add_curved_branch(
            bm,
            start=spine[1],
            direction=f_dir,
            length=t_len * 0.48,
            r_base=0.016,
            r_tip=0.007,
            bend=Vector((0.0, 0.0, 0.02)),
            segments=2,
            sides=4,
            mat_idx=0,
        )
        _ = tip
    return _finalize_prop_mesh(bm, name, smooth=True, materials=materials)


def _build_ruin_pillar_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Three distinct architectural ruin variants: tall broken column, crumbled half-column, or stub + fallen drum."""
    bm = bmesh.new()
    radius = rng.uniform(0.46, 0.64)
    offset = Vector((rng.uniform(-20, 20), rng.uniform(-20, 20), rng.uniform(-20, 20)))

    # Pick genuinely distinct architectural variant deterministically across Var1/Var2/Var3/Var4
    if name and name[-1].isdigit():
        variant_kind = (int(name[-1]) - 1) % 3
    else:
        variant_kind = rng.randint(0, 2)

    # 1. Stepped stone plinth sitting cleanly above Z=0 with shallow -0.26m foundation skirt
    plinth_w = 2.80 if variant_kind == 1 else 2.65
    for w_mult, z_pos, h_tier in ((plinth_w, 0.16, 0.84), (2.10, 0.76, 0.36)):
        res_base = bmesh.ops.create_cube(
            bm,
            size=1.0,
            matrix=Matrix.Translation((0.0, 0.0, z_pos)) @ Matrix.Diagonal((radius * w_mult, radius * w_mult, h_tier, 1.0)),
        )
        if not is_stylized:
            bmesh.ops.subdivide_edges(bm, edges=list({e for v in res_base["verts"] for e in v.link_edges}), cuts=2, use_grid_fill=True)
            for v in bm.verts:
                if abs(v.co.z - z_pos) <= h_tier * 0.55:
                    n = noise.noise(v.co * 1.9 + offset) * 0.055
                    v.co.x += n
                    v.co.y += n
                    v.co.z += n * 0.35

    # 2. Architectural variant courses:
    #    0 = taller weathered broken column (3.8-5.5m)
    #    1 = short heavily crumbled half-column/plinth (1.6-2.6m)
    #    2 = broken stub (1.9-2.8m) + fallen horizontal cylindrical masonry drum resting beside plinth!
    if variant_kind == 0:
        courses = rng.randint(5, 6)
        course_h_range = (0.62, 0.82)
    elif variant_kind == 1:
        courses = rng.randint(1, 2)
        course_h_range = (0.58, 0.78)
    else:
        courses = rng.randint(2, 3)
        course_h_range = (0.55, 0.72)

    z_cursor = 0.94
    sides = 8 if is_stylized else 12
    tilt_x = rng.uniform(-0.55, 0.55)
    tilt_y = rng.uniform(-0.55, 0.55)

    for c in range(courses):
        course_h = rng.uniform(*course_h_range)
        c_rad = radius * (1.0 - c * 0.025) * rng.uniform(0.95, 1.04)
        shift_x = rng.uniform(-0.045, 0.045)
        shift_y = rng.uniform(-0.045, 0.045)
        rot_z = rng.uniform(-0.22, 0.22)

        mat = Matrix.Translation((shift_x, shift_y, z_cursor + course_h * 0.5)) @ Matrix.Rotation(rot_z, 4, "Z")
        res_drum = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=sides,
            radius1=c_rad,
            radius2=c_rad * 0.96,
            depth=course_h * 0.94,
            matrix=mat,
        )
        chip = 0.03 if is_stylized else 0.085
        is_top_course = c == courses - 1
        for v in res_drum["verts"]:
            n = noise.noise(v.co * 2.3 + offset) * chip
            v.co.x += n
            v.co.y += n
            if is_top_course and v.co.z > z_cursor + course_h * 0.42:
                # Jagged fractured break instead of identical clean flat candle-cut
                fracture = abs(noise.noise(v.co * 3.4 + offset)) * 0.28
                v.co.z += v.co.x * tilt_x + v.co.y * tilt_y + n * 2.5 - fracture
        z_cursor += course_h

    # Variant 2 special: fallen horizontal cylindrical masonry drum resting on the ground beside the plinth!
    if variant_kind == 2:
        fall_ang = rng.uniform(0.0, math.tau)
        fall_dist = radius * rng.uniform(2.3, 3.2)
        drum_len = rng.uniform(1.15, 1.75)
        drum_rad = radius * rng.uniform(0.86, 0.96)
        fall_pos = Vector((math.cos(fall_ang) * fall_dist, math.sin(fall_ang) * fall_dist, drum_rad * 0.72))
        fall_mat = (
            Matrix.Translation(fall_pos)
            @ Matrix.Rotation(fall_ang + rng.uniform(0.4, 1.3), 4, "Z")
            @ Matrix.Rotation(math.pi * 0.5 + rng.uniform(-0.12, 0.12), 4, "X")
        )
        res_fallen = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=sides,
            radius1=drum_rad,
            radius2=drum_rad * 0.95,
            depth=drum_len,
            matrix=fall_mat,
        )
        for v in res_fallen["verts"]:
            n = noise.noise(v.co * 2.4 + offset) * (0.025 if is_stylized else 0.075)
            v.co.x += n
            v.co.y += n
            v.co.z = max(-0.14, v.co.z + n * 0.6)

    # 3. Fallen fractured rubble chunks resting around the plinth for natural slope grounding
    _add_base_rubble_skirt(
        bm,
        rng,
        base_radius=radius,
        count_range=(3, 5) if variant_kind == 1 else (2, 3),
        offset=offset,
        is_stylized=is_stylized,
        dist_mult_range=(1.65, 2.75),
        size_range=(0.26, 0.52),
        mat_idx=0,
    )

    return _finalize_prop_mesh(bm, name, smooth=False, materials=materials)


def _build_ice_crystal_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    bm = bmesh.new()
    shards = rng.randint(3, 5)
    for i in range(shards):
        is_main = i == 0
        h = rng.uniform(2.6, 4.2) if is_main else rng.uniform(1.2, 2.5)
        r = rng.uniform(0.32, 0.52) if is_main else rng.uniform(0.18, 0.34)
        ang = rng.uniform(0.0, math.tau)
        tilt = rng.uniform(0.05, 0.18) if is_main else rng.uniform(0.22, 0.55)
        rot = Matrix.Rotation(ang, 4, "Z") @ Matrix.Rotation(tilt, 4, "X")
        mat = rot @ Matrix.Translation((0.0, 0.0, h * 0.45 - 0.38))

        bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=True,
            segments=6,
            radius1=r,
            radius2=r * 0.72,
            depth=h * 0.75,
            matrix=mat,
        )
        tip_mat = rot @ Matrix.Translation((0.0, 0.0, h * 0.82 - 0.38))
        bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=True,
            segments=6,
            radius1=r * 0.72,
            radius2=0.01,
            depth=h * 0.35,
            matrix=tip_mat,
        )

    return _finalize_prop_mesh(bm, name, smooth=False, materials=materials)


_MESH_BUILDERS = {
    "BOULDER": _build_boulder_mesh,
    "ROCK_SPIRE": _build_rock_spire_mesh,
    "SHRUB": _build_shrub_mesh,
    "RUIN_PILLAR": _build_ruin_pillar_mesh,
    "ICE_CRYSTAL": _build_ice_crystal_mesh,
}



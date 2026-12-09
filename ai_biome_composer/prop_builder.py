"""Hero trees, grounded props, Poly Haven 3D loader, and 4-tier cascading ecological GN scatter for Blender 5.0."""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

import bmesh
import bpy
from mathutils import Matrix, Vector, noise

from .material_builder import build_groundcover_materials, build_prop_materials
from .node_utils import (
    add_interface_socket,
    get_or_create_collection,
    get_socket,
    link_object_exclusively,
    set_enum_safe,
    set_modifier_input,
)
from .schema import AtmosphereSpec, PropLayerSpec, TerrainMaterialSpec, get_performance_budget

# Ecological tier ordering
_TIER1_ANCHORS = {"RUIN_PILLAR", "ROCK_SPIRE", "BOULDER", "ICE_CRYSTAL"}
_TIER2_CANOPY = {"BROADLEAF_TREE", "CONIFER_TREE", "DEAD_TREE"}
_TIER3_UNDERSTORY = {"SHRUB"}


def _get_leaf_uv_layer(bm: bmesh.types.BMesh):
    """Return an explicitly named UV layer ('leaf_uv') readable by ShaderNodeAttribute on GN instances."""
    return bm.loops.layers.uv.get("leaf_uv") or bm.loops.layers.uv.new("leaf_uv")


def _finalize_prop_mesh(bm: bmesh.types.BMesh, name: str, smooth: bool = True, has_leaf_uv: bool = False) -> bpy.types.Mesh:
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    if hasattr(mesh, "polygons"):
        for poly in mesh.polygons:
            poly.use_smooth = smooth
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
) -> tuple[Vector, list[Vector]]:
    """Create a smooth organic S-curve wood trunk/limb with exponential root buttress flare."""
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
        flare_mult = 1.0 + (flare_base - 1.0) * math.exp(-t * 7.5)
        ring = []
        for s in range(sides):
            ang = (math.tau * s) / sides
            flute = 1.0
            if root_flutes > 0 and t < 0.25:
                flute = 1.0 + 0.22 * math.exp(-t * 8.0) * (0.5 + 0.5 * math.sin(ang * root_flutes))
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


def _build_boulder_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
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

    # Sink base -0.35m below Z=0 so rocks never float on sloped embankments!
    min_z = min((v.co.z for v in bm.verts), default=0.0)
    for v in bm.verts:
        v.co.z -= min_z + 0.35

    return _finalize_prop_mesh(bm, name, smooth=not is_stylized)


def _build_rock_spire_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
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

    return _finalize_prop_mesh(bm, name, smooth=not is_stylized)


def _build_conifer_tree_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    """Hero Photoreal S-curve spruce/fir with real woody branches + crossed needle-sprig cards vs Stylized pine."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    trunk_h = rng.uniform(6.4, 9.6)
    trunk_r = rng.uniform(0.16, 0.24)
    bend = Vector((rng.uniform(-0.26, 0.26), rng.uniform(-0.26, 0.26), 0.0))
    s_curve = Vector((rng.uniform(-0.18, 0.18), rng.uniform(-0.18, 0.18), 0.0))

    # Trunk sunk -0.45m below Z=0 with buttress root flare
    trunk_top, spine = _add_curved_branch(
        bm,
        start=Vector((0.0, 0.0, -0.45)),
        direction=Vector((0.0, 0.0, 1.0)),
        length=trunk_h + 0.30,
        r_base=trunk_r,
        r_tip=0.022,
        bend=bend,
        s_curve=s_curve,
        segments=8,
        sides=8,
        mat_idx=0,
        flare_base=1.70,
        root_flutes=4,
    )

    offset = Vector((rng.uniform(-20, 20), rng.uniform(-20, 20), rng.uniform(-20, 20)))

    if is_stylized:
        tiers = rng.randint(6, 7)
        foliage_start = trunk_h * 0.14
        for i in range(tiers):
            t = i / max(1, tiers - 1)
            z_base = foliage_start + t * (trunk_h * 0.72)
            cx = bend.x * (t * t)
            cy = bend.y * (t * t)
            tier_h = rng.uniform(1.6, 2.2) * (1.0 - t * 0.36)
            tier_r = rng.uniform(1.7, 2.3) * ((1.0 - t * 0.78) ** 0.85)
            phase = rng.uniform(0.0, math.tau)
            res_cone = bmesh.ops.create_cone(
                bm,
                cap_ends=True,
                cap_tris=True,
                segments=14,
                radius1=tier_r,
                radius2=max(0.04, tier_r * 0.14),
                depth=tier_h,
                matrix=Matrix.Translation((cx, cy, z_base + tier_h * 0.44)),
            )
            cone_set = set(res_cone["verts"])
            for v in res_cone["verts"]:
                if v.co.z < z_base + tier_h * 0.35:
                    ang = math.atan2(v.co.y - cy, v.co.x - cx)
                    lobe = 0.84 + 0.24 * math.sin(ang * 5.0 + phase)
                    n = noise.noise(v.co * 1.1 + offset)
                    v.co.x = cx + (v.co.x - cx) * lobe * (1.0 + 0.14 * n)
                    v.co.y = cy + (v.co.y - cy) * lobe * (1.0 + 0.14 * n)
                    v.co.z -= (1.0 - lobe) * 0.28 + abs(n) * 0.14
            for f in bm.faces:
                if all(v in cone_set for v in f.verts):
                    f.material_index = 1
    else:
        # Photoreal conifer: 14-16 staggered whorls of wooden branch arms + compact crossed needle-sprigs
        whorls = rng.randint(14, 16)
        foliage_start = trunk_h * 0.15
        max_radius = trunk_h * rng.uniform(0.22, 0.29)

        for w in range(whorls):
            t = w / max(1, whorls - 1)
            z_base = foliage_start + t * (trunk_h * 0.80)
            cx = bend.x * (t * t) + s_curve.x * math.sin(t * math.pi * 1.5) * 0.45
            cy = bend.y * (t * t) + s_curve.y * math.sin(t * math.pi * 1.5) * 0.45
            envelope = ((1.0 - t) ** 0.78) * (0.88 + 0.16 * math.sin(t * math.pi))
            bough_len = max(0.32, max_radius * envelope * rng.uniform(0.84, 1.16))
            boughs = 6 if t < 0.48 else (5 if t < 0.80 else 4)
            phase = rng.uniform(0.0, math.tau)

            for b in range(boughs):
                ang = phase + (math.tau * b) / boughs + rng.uniform(-0.28, 0.28)
                z_stagger = z_base + rng.uniform(-0.18, 0.18)
                droop = rng.uniform(-0.32, -0.06) * (1.0 - t * 0.72) + (0.28 * t)
                b_dir = Vector((math.cos(ang), math.sin(ang), droop)).normalized()
                b_origin = Vector((cx, cy, z_stagger))

                # Real woody lateral branch on lower/mid whorls
                if t < 0.72 and b % 2 == 0:
                    _add_curved_branch(
                        bm,
                        start=b_origin,
                        direction=b_dir,
                        length=bough_len * 0.78,
                        r_base=max(0.025, trunk_r * 0.26 * (1.0 - t * 0.5)),
                        r_tip=0.012,
                        bend=Vector((0.0, 0.0, -0.18 * (1.0 - t))),
                        segments=3,
                        sides=4,
                        mat_idx=0,
                    )

                # Compact crossed needle-sprig cards along outer 75% of each branch
                fronds = 4 if t < 0.55 else 3
                for k in range(fronds):
                    fk = 0.28 + 0.72 * (k / max(1, fronds - 1))
                    f_pos = b_origin + b_dir * (bough_len * fk)
                    f_pos.z -= (fk * fk) * 0.22 * (1.0 - t * 0.65)
                    f_len = max(0.28, min(0.58, bough_len * (0.42 - 0.12 * fk) * rng.uniform(0.85, 1.15)))
                    f_w = f_len * rng.uniform(0.75, 0.95)
                    _add_crossed_leaf_sprig(
                        bm,
                        center=f_pos,
                        outward_dir=b_dir,
                        rng=rng,
                        length=f_len,
                        width=f_w,
                        mat_idx=1,
                        uv_layer=uv_layer,
                    )

        _add_twig_foliage_cluster(
            bm,
            twig_tip=trunk_top,
            twig_dir=Vector((0.0, 0.0, 1.0)),
            rng=rng,
            pair_count=6,
            spread_radius=0.28,
            sprig_len=0.38,
            sprig_width=0.32,
            mat_idx=1,
            uv_layer=uv_layer,
        )

    _ = spine
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=not is_stylized)


def _build_broadleaf_tree_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    """Hero Photoreal broadleaf tree: S-curve flared trunk -> staggered limbs/twigs -> compact crossed 2-quad leaf sprigs."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    trunk_h = rng.uniform(3.4, 5.0)
    trunk_r = rng.uniform(0.22, 0.34)
    trunk_bend = Vector((rng.uniform(-0.42, 0.42), rng.uniform(-0.42, 0.42), 0.0))
    trunk_s = Vector((rng.uniform(-0.24, 0.24), rng.uniform(-0.24, 0.24), 0.0))

    # Trunk sunk -0.45m below Z=0 with organic S-curve & fluted buttress roots!
    trunk_top, trunk_spine = _add_curved_branch(
        bm,
        start=Vector((0.0, 0.0, -0.45)),
        direction=Vector((0.0, 0.0, 1.0)),
        length=trunk_h + 0.45,
        r_base=trunk_r,
        r_tip=trunk_r * 0.38,
        bend=trunk_bend,
        s_curve=trunk_s,
        segments=7,
        sides=9,
        mat_idx=0,
        flare_base=1.80,
        root_flutes=5,
    )

    offset = Vector((rng.uniform(-40, 40), rng.uniform(-40, 40), rng.uniform(-40, 40)))

    if is_stylized:
        clusters = rng.randint(6, 8)
        for i in range(clusters):
            ang = (math.tau * i) / clusters + rng.uniform(-0.3, 0.3)
            dist = 0.0 if i == 0 else rng.uniform(0.95, 1.75)
            rad = rng.uniform(1.3, 1.85) if i == 0 else rng.uniform(0.95, 1.48)
            center = trunk_top + Vector((
                math.cos(ang) * dist,
                math.sin(ang) * dist,
                rng.uniform(-0.15, 0.95),
            ))
            res_blob = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=rad, matrix=Matrix.Translation(center))
            blob_set = set(res_blob["verts"])
            for v in res_blob["verts"]:
                d = v.co - center
                n = noise.noise(v.co * 0.8 + offset)
                v.co = center + Vector((d.x * (1.0 + 0.16 * n), d.y * (1.0 + 0.16 * n), d.z * 0.78 * (1.0 + 0.14 * n)))
            for f in bm.faces:
                if all(v in blob_set for v in f.verts):
                    f.material_index = 1
    else:
        # Staggered asymmetrical primary limbs (no identical-height Y-forks!) -> secondary -> thin terminal twigs
        primary_heights = [0.52, 0.64, 0.75, 0.86, 0.96]
        rng.shuffle(primary_heights)
        primary_count = rng.randint(4, 5)
        base_phase = rng.uniform(0.0, math.tau)
        terminal_twigs: list[tuple[Vector, Vector, float]] = []

        for i in range(primary_count):
            start_t = primary_heights[i] + rng.uniform(-0.04, 0.04)
            spine_idx = min(len(trunk_spine) - 1, max(1, int(start_t * (len(trunk_spine) - 1))))
            limb_start = trunk_spine[spine_idx]
            ang = base_phase + (math.tau * i) / primary_count + rng.uniform(-0.42, 0.42)
            limb_len = rng.uniform(2.1, 3.2) * (1.12 - 0.30 * start_t)
            elev = rng.uniform(0.32, 0.78)
            l_dir = Vector((math.cos(ang) * math.cos(elev), math.sin(ang) * math.cos(elev), math.sin(elev)))
            l_bend = Vector((math.cos(ang) * 0.25, math.sin(ang) * 0.25, rng.uniform(0.10, 0.42)))

            limb_tip, limb_spine = _add_curved_branch(
                bm,
                start=limb_start,
                direction=l_dir,
                length=limb_len,
                r_base=trunk_r * (0.46 - 0.12 * start_t),
                r_tip=trunk_r * 0.12,
                bend=l_bend,
                s_curve=Vector((rng.uniform(-0.14, 0.14), rng.uniform(-0.14, 0.14), 0.0)),
                segments=5,
                sides=6,
                mat_idx=0,
            )

            # 2-3 staggered secondary branches per primary limb
            sub_count = rng.randint(2, 3)
            for j in range(sub_count):
                sub_t = 0.42 + 0.50 * (j / max(1, sub_count - 1)) + rng.uniform(-0.06, 0.06)
                sub_idx = min(len(limb_spine) - 1, max(1, int(sub_t * (len(limb_spine) - 1))))
                sub_start = limb_spine[sub_idx]
                sub_ang = ang + rng.uniform(-1.05, 1.05)
                sub_elev = rng.uniform(0.12, 0.72)
                sub_dir = Vector((math.cos(sub_ang) * math.cos(sub_elev), math.sin(sub_ang) * math.cos(sub_elev), math.sin(sub_elev)))
                sub_len = rng.uniform(1.0, 1.75)

                sub_tip, sub_spine = _add_curved_branch(
                    bm,
                    start=sub_start,
                    direction=sub_dir,
                    length=sub_len,
                    r_base=trunk_r * 0.16,
                    r_tip=0.024,
                    bend=Vector((0.0, 0.0, rng.uniform(0.05, 0.22))),
                    segments=4,
                    sides=5,
                    mat_idx=0,
                )
                terminal_twigs.append((sub_tip, sub_dir, rng.uniform(0.55, 0.82)))

                # 2 thin terminal twigs branching off each secondary limb (foliage attaches ONLY at terminal twigs!)
                for tw in range(2):
                    tw_start = sub_spine[min(len(sub_spine) - 1, max(1, len(sub_spine) - 2))] if tw == 0 else sub_tip
                    tw_ang = sub_ang + (0.65 if tw == 0 else -0.65) + rng.uniform(-0.3, 0.3)
                    tw_elev = rng.uniform(0.05, 0.65)
                    tw_dir = Vector((math.cos(tw_ang) * math.cos(tw_elev), math.sin(tw_ang) * math.cos(tw_elev), math.sin(tw_elev)))
                    tw_tip, _ = _add_curved_branch(
                        bm,
                        start=tw_start,
                        direction=tw_dir,
                        length=rng.uniform(0.55, 0.95),
                        r_base=0.032,
                        r_tip=0.012,
                        bend=Vector((0.0, 0.0, rng.uniform(-0.08, 0.14))),
                        segments=3,
                        sides=4,
                        mat_idx=0,
                    )
                    terminal_twigs.append((tw_tip, tw_dir, rng.uniform(0.45, 0.72)))

            terminal_twigs.append((limb_tip, l_dir, rng.uniform(0.58, 0.85)))

        # Add compact (55-65% smaller!) crossed 2-quad botanical sprig clusters at terminal twigs!
        for tip_pos, tip_dir, spread in terminal_twigs:
            _add_twig_foliage_cluster(
                bm,
                twig_tip=tip_pos,
                twig_dir=tip_dir,
                rng=rng,
                pair_count=rng.randint(5, 7),
                spread_radius=spread,
                sprig_len=rng.uniform(0.38, 0.56),
                sprig_width=rng.uniform(0.34, 0.52),
                mat_idx=1,
                uv_layer=uv_layer,
            )

    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=not is_stylized)


def _build_shrub_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    """Photoreal airy crossed fern/bush fronds vs Stylized sculpted shrub."""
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
        stems = rng.randint(8, 11)
        for i in range(stems):
            ang = (math.tau * i) / stems + rng.uniform(-0.35, 0.35)
            tilt = rng.uniform(0.32, 0.92)
            stem_len = rng.uniform(0.55, 1.05)
            s_dir = Vector((math.cos(ang) * math.sin(tilt), math.sin(ang) * math.sin(tilt), math.cos(tilt)))
            for k in range(3):
                fk = 0.25 + 0.75 * (k / 2.0)
                p = s_dir * (stem_len * fk)
                p.z = max(-0.08, p.z - (fk * fk) * 0.18 - 0.08)
                b_len = rng.uniform(0.38, 0.62) * (1.12 - 0.24 * fk)
                _add_crossed_leaf_sprig(
                    bm,
                    center=p,
                    outward_dir=s_dir,
                    rng=rng,
                    length=b_len,
                    width=b_len * 0.68,
                    mat_idx=1,
                    uv_layer=uv_layer,
                )

    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=not is_stylized)


def _build_grass_tuft_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    """Lightweight Tier 4 forest-floor grass/fern tuft mesh (10-14 crossed botanical blades)."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    pairs = 5 if not is_stylized else 4
    for i in range(pairs):
        ang = (math.tau * i) / pairs + rng.uniform(-0.4, 0.4)
        tilt = rng.uniform(0.35, 0.85)
        d = Vector((math.cos(ang) * math.sin(tilt), math.sin(ang) * math.sin(tilt), math.cos(tilt)))
        origin = Vector((rng.uniform(-0.14, 0.14), rng.uniform(-0.14, 0.14), -0.10))
        b_len = rng.uniform(0.32, 0.56)
        _add_crossed_leaf_sprig(
            bm,
            center=origin,
            outward_dir=d,
            rng=rng,
            length=b_len,
            width=b_len * 0.62,
            mat_idx=0,
            uv_layer=uv_layer,
        )
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=True)


def _build_shore_rock_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    """Smooth water-worn river cobble / shoreline rock sunk -0.22m into banks."""
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=2, radius=0.45)
    offset = Vector((rng.uniform(-40, 40), rng.uniform(-40, 40), rng.uniform(-40, 40)))
    sx = rng.uniform(0.85, 1.55)
    sy = rng.uniform(0.85, 1.45)
    sz = rng.uniform(0.45, 0.78)
    for v in bm.verts:
        n = noise.noise(v.co * 1.9 + offset)
        disp = 0.90 + 0.25 * n
        v.co = Vector((v.co.x * sx * disp, v.co.y * sy * disp, v.co.z * sz * disp))
    min_z = min((v.co.z for v in bm.verts), default=0.0)
    for v in bm.verts:
        v.co.z -= min_z + 0.22
    return _finalize_prop_mesh(bm, name, smooth=not is_stylized)


def _build_ruin_pillar_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    """Weathered ancient stacked stone ruin pillar sunk -0.42m into slopes with shifted courses & rubble."""
    bm = bmesh.new()
    radius = rng.uniform(0.46, 0.66)
    offset = Vector((rng.uniform(-20, 20), rng.uniform(-20, 20), rng.uniform(-20, 20)))

    # 1. Stepped mossy stone plinth sunk -0.42m below Z=0 so it never floats on sloped ground!
    for w_mult, z_pos, h_tier in ((2.85, -0.05, 0.78), (2.2, 0.52, 0.38)):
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
                    v.co.z += n * 0.5

    # 2. Stacked weathered masonry courses
    courses = rng.randint(4, 6)
    z_cursor = 0.72
    sides = 8 if is_stylized else 12
    tilt_x = rng.uniform(-0.55, 0.55)
    tilt_y = rng.uniform(-0.55, 0.55)

    for c in range(courses):
        course_h = rng.uniform(0.62, 0.92)
        c_rad = radius * (1.0 - c * 0.025) * rng.uniform(0.95, 1.04)
        shift_x = rng.uniform(-0.045, 0.045)
        shift_y = rng.uniform(-0.045, 0.045)
        rot_z = rng.uniform(-0.18, 0.18)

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
        chip = 0.025 if is_stylized else 0.075
        is_top_course = c == courses - 1
        for v in res_drum["verts"]:
            n = noise.noise(v.co * 2.1 + offset) * chip
            v.co.x += n
            v.co.y += n
            if is_top_course and v.co.z > z_cursor + course_h * 0.45:
                v.co.z += v.co.x * tilt_x + v.co.y * tilt_y + n * 2.6
        z_cursor += course_h

    # 3. Fallen rubble chunks resting around the plinth
    for _ in range(rng.randint(2, 3)):
        ang = rng.uniform(0.0, math.tau)
        dist = radius * rng.uniform(1.6, 2.7)
        r_size = rng.uniform(0.28, 0.52)
        r_mat = (
            Matrix.Translation((math.cos(ang) * dist, math.sin(ang) * dist, r_size * 0.25 - 0.18))
            @ Matrix.Rotation(rng.uniform(0.0, math.tau), 4, "Z")
            @ Matrix.Rotation(rng.uniform(-0.35, 0.35), 4, "X")
            @ Matrix.Diagonal((r_size * 1.3, r_size * 0.9, r_size * 0.72, 1.0))
        )
        res_rub = bmesh.ops.create_icosphere(bm, subdivisions=1, radius=0.65, matrix=r_mat)
        for v in res_rub["verts"]:
            v.co += Vector((noise.noise(v.co * 3.0 + offset) * 0.08,) * 3)

    return _finalize_prop_mesh(bm, name, smooth=False)


def _build_dead_tree_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
    bm = bmesh.new()
    trunk_h = rng.uniform(3.6, 5.8)
    base_r = rng.uniform(0.22, 0.32)
    bend = Vector((rng.uniform(-0.42, 0.42), rng.uniform(-0.42, 0.42), 0.0))

    _, spine = _add_curved_branch(
        bm,
        start=Vector((0.0, 0.0, -0.42)),
        direction=Vector((0.0, 0.0, 1.0)),
        length=trunk_h + 0.42,
        r_base=base_r,
        r_tip=base_r * 0.20,
        bend=bend,
        s_curve=Vector((rng.uniform(-0.18, 0.18), rng.uniform(-0.18, 0.18), 0.0)),
        segments=7,
        sides=7,
        mat_idx=0,
        flare_base=1.65,
        root_flutes=4,
    )

    for i in range(rng.randint(3, 5)):
        t = rng.uniform(0.45, 0.90)
        idx = min(len(spine) - 1, max(1, int(t * (len(spine) - 1))))
        ang = (math.tau * i) / 4.0 + rng.uniform(-0.45, 0.45)
        br_len = rng.uniform(1.2, 2.5)
        elev = rng.uniform(0.32, 0.85)
        b_dir = Vector((math.cos(ang) * math.cos(elev), math.sin(ang) * math.cos(elev), math.sin(elev)))
        _add_curved_branch(
            bm,
            start=spine[idx],
            direction=b_dir,
            length=br_len,
            r_base=base_r * 0.34,
            r_tip=0.025,
            bend=Vector((0.0, 0.0, rng.uniform(-0.25, 0.35))),
            segments=4,
            sides=6,
            mat_idx=0,
        )

    return _finalize_prop_mesh(bm, name, smooth=True)


def _build_ice_crystal_mesh(name: str, rng: random.Random, is_stylized: bool = False) -> bpy.types.Mesh:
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

    return _finalize_prop_mesh(bm, name, smooth=False)


_MESH_BUILDERS = {
    "BOULDER": _build_boulder_mesh,
    "ROCK_SPIRE": _build_rock_spire_mesh,
    "CONIFER_TREE": _build_conifer_tree_mesh,
    "BROADLEAF_TREE": _build_broadleaf_tree_mesh,
    "SHRUB": _build_shrub_mesh,
    "RUIN_PILLAR": _build_ruin_pillar_mesh,
    "DEAD_TREE": _build_dead_tree_mesh,
    "ICE_CRYSTAL": _build_ice_crystal_mesh,
}


def _import_polyhaven_model_into_collection(
    model_info: tuple[str, Path],
    prop_col: bpy.types.Collection,
    target_height: float = 1.6,
) -> bool:
    """Append a real Poly Haven photogrammetry 3D model (.blend preferred, .gltf fallback) grounded into slopes."""
    fmt_key, model_path = model_info
    if not model_path.is_file():
        return False

    imported_meshes: list[bpy.types.Object] = []

    if fmt_key == "blend":
        try:
            with bpy.data.libraries.load(str(model_path), link=False) as (data_from, data_to):
                data_to.objects = list(data_from.objects)
            for obj in data_to.objects:
                if obj is None:
                    continue
                if obj.type == "MESH":
                    link_object_exclusively(obj, prop_col)
                    imported_meshes.append(obj)
                else:
                    bpy.data.objects.remove(obj, do_unlink=True)
        except Exception as exc:
            print(f"[AI Biome Composer] Failed loading .blend model {model_path}: {exc}")
            return False
    elif fmt_key == "gltf":
        try:
            before = set(bpy.data.objects)
            bpy.ops.import_scene.gltf(filepath=str(model_path))
            after = [obj for obj in bpy.data.objects if obj not in before]
            for obj in after:
                if obj.type == "MESH":
                    link_object_exclusively(obj, prop_col)
                    imported_meshes.append(obj)
                else:
                    bpy.data.objects.remove(obj, do_unlink=True)
        except Exception as exc:
            print(f"[AI Biome Composer] Failed importing .gltf model {model_path}: {exc}")
            return False

    if not imported_meshes:
        return False

    for obj in imported_meshes:
        try:
            obj.location = (0.0, 0.0, 0.0)
            bbox = [Vector(corner) for corner in obj.bound_box]
            xs = [p.x for p in bbox]
            ys = [p.y for p in bbox]
            zs = [p.z for p in bbox]
            max_dim = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs), 0.001)
            scale_fac = target_height / max_dim
            cx = (min(xs) + max(xs)) * 0.5
            cy = (min(ys) + max(ys)) * 0.5
            min_z = min(zs)
            # Sink slightly (-0.18m) below Z=0 so scanned rocks/stumps sit solidly in embankments
            mat_norm = (
                Matrix.Translation((0.0, 0.0, -0.18))
                @ Matrix.Diagonal((scale_fac, scale_fac, scale_fac, 1.0))
                @ Matrix.Translation((-cx, -cy, -min_z))
            )
            obj.data.transform(mat_norm)
            obj.scale = (1.0, 1.0, 1.0)
            obj.rotation_euler = (0.0, 0.0, 0.0)
        except Exception:
            pass

    return True


def build_prop_collection(
    layer: PropLayerSpec,
    parent_collection: bpy.types.Collection,
    style_mode: str = "PHOTOREAL",
    performance_tier: str = "BALANCED",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    prefix: str = "AI_Biome",
) -> bpy.types.Collection:
    """Populate prop collection using real Poly Haven 3D scans when available, or hero procedural props."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    budget = get_performance_budget(performance_tier)
    variants = int(budget["prop_variants"])

    col_name = f"{prefix}_Props_{layer.name}"
    prop_col = get_or_create_collection(col_name, parent=parent_collection)
    prop_col.hide_viewport = True
    prop_col.hide_render = True

    if (
        not is_stylized
        and layer.polyhaven_model_id
        and downloaded_models
        and layer.polyhaven_model_id in downloaded_models
    ):
        target_h = 2.6 if layer.archetype in {"ROCK_SPIRE", "RUIN_PILLAR"} else (
            5.5 if layer.archetype in {"CONIFER_TREE", "BROADLEAF_TREE", "DEAD_TREE"} else 1.5
        )
        if _import_polyhaven_model_into_collection(
            downloaded_models[layer.polyhaven_model_id],
            prop_col,
            target_height=target_h,
        ):
            return prop_col

    mat_primary, mat_secondary = build_prop_materials(
        layer,
        prefix=prefix,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
    )
    builder = _MESH_BUILDERS.get(layer.archetype, _build_boulder_mesh)

    for v_idx in range(variants):
        rng = random.Random(layer.seed * 31 + v_idx * 97 + 7)
        mesh_name = f"{col_name}_Var{v_idx + 1}"
        mesh = builder(mesh_name, rng, is_stylized=is_stylized)
        mesh.materials.clear()
        mesh.materials.append(mat_primary)
        mesh.materials.append(mat_secondary)

        obj = bpy.data.objects.new(mesh_name, mesh)
        link_object_exclusively(obj, prop_col)

    return prop_col


def _build_aux_ecology_collections(
    terrain_mat_spec: TerrainMaterialSpec,
    parent_collection: bpy.types.Collection,
    style_mode: str = "PHOTOREAL",
    prefix: str = "AI_Biome",
) -> tuple[bpy.types.Collection, bpy.types.Collection]:
    """Create lightweight hidden collections for Shoreline Rocks and Tier 4 Forest-Floor Groundcover."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    grass_mat, pebble_mat = build_groundcover_materials(terrain_mat_spec, style_mode=style_mode, prefix=f"{prefix}_GC")

    # 1. Shoreline wet rocks + pebbles
    shore_col = get_or_create_collection(f"{prefix}_Shoreline_Rocks", parent=parent_collection)
    shore_col.hide_viewport = True
    shore_col.hide_render = True
    for v_idx in range(3):
        rng = random.Random(8100 + v_idx * 47)
        mesh = _build_shore_rock_mesh(f"{prefix}_ShoreRock_{v_idx + 1}", rng, is_stylized=is_stylized)
        mesh.materials.clear()
        mesh.materials.append(pebble_mat)
        obj = bpy.data.objects.new(mesh.name, mesh)
        link_object_exclusively(obj, shore_col)

    # 2. Tier 4 Forest-Floor Groundcover (grass/fern tufts + small mossy stones)
    gc_col = get_or_create_collection(f"{prefix}_Groundcover", parent=parent_collection)
    gc_col.hide_viewport = True
    gc_col.hide_render = True
    for v_idx in range(2):
        rng = random.Random(9200 + v_idx * 61)
        g_mesh = _build_grass_tuft_mesh(f"{prefix}_GrassTuft_{v_idx + 1}", rng, is_stylized=is_stylized)
        g_mesh.materials.clear()
        g_mesh.materials.append(grass_mat)
        g_obj = bpy.data.objects.new(g_mesh.name, g_mesh)
        link_object_exclusively(g_obj, gc_col)

    rng_peb = random.Random(9301)
    p_mesh = _build_shore_rock_mesh(f"{prefix}_ForestPebble", rng_peb, is_stylized=is_stylized)
    p_mesh.transform(Matrix.Diagonal((0.55, 0.55, 0.55, 1.0)))
    p_mesh.materials.clear()
    p_mesh.materials.append(pebble_mat)
    p_obj = bpy.data.objects.new(p_mesh.name, p_mesh)
    link_object_exclusively(p_obj, gc_col)

    return shore_col, gc_col


def _layer_tier(archetype: str) -> int:
    if archetype in _TIER1_ANCHORS:
        return 1
    if archetype in _TIER2_CANOPY:
        return 2
    return 3


def _layer_clearance_radius(layer: PropLayerSpec) -> float:
    avg_scale = 0.5 * (layer.min_scale + layer.max_scale)
    if layer.archetype == "RUIN_PILLAR":
        return max(2.2, 1.8 * avg_scale)
    if layer.archetype in {"ROCK_SPIRE", "BOULDER"}:
        return max(1.6, 1.4 * avg_scale)
    if layer.archetype in _TIER2_CANOPY:
        return max(1.4, 1.15 * avg_scale)
    return max(0.65, 0.6 * avg_scale)


def create_ecosystem_node_group(
    layers_with_cols: list[tuple[PropLayerSpec, bpy.types.Collection]],
    shore_col: bpy.types.Collection | None,
    groundcover_col: bpy.types.Collection | None,
    atmosphere: AtmosphereSpec,
    performance_tier: str = "BALANCED",
    base_seed: int = 42,
    group_name: str = "AI_Biome_Ecosystem_GN",
) -> bpy.types.NodeTree:
    """Build a unified 4-tier cascading ecological Geometry Nodes scatter graph with anti-overlap & positive clustering."""
    existing = bpy.data.node_groups.get(group_name)
    if existing is not None:
        bpy.data.node_groups.remove(existing)

    budget = get_performance_budget(performance_tier)
    vp_density_factor = float(budget["viewport_density_factor"])

    ng = bpy.data.node_groups.new(name=group_name, type="GeometryNodeTree")
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True

    add_interface_socket(ng, "Geometry", "INPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Geometry", "OUTPUT", "NodeSocketGeometry")
    add_interface_socket(ng, "Viewport Density Factor", "INPUT", "NodeSocketFloat", default_value=vp_density_factor, min_value=0.05, max_value=1.0)
    add_interface_socket(ng, "Density Multiplier", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.1, max_value=3.0)
    add_interface_socket(ng, "Scale Multiplier", "INPUT", "NodeSocketFloat", default_value=1.0, min_value=0.2, max_value=2.5)
    add_interface_socket(ng, "Seed", "INPUT", "NodeSocketInt", default_value=int(base_seed), min_value=0, max_value=100000)

    nodes = ng.nodes
    links = ng.links

    group_in = nodes.new("NodeGroupInput")
    group_in.location = (-1800, 0)

    group_out = nodes.new("NodeGroupOutput")
    group_out.location = (2200, 0)

    # Shared Viewport vs Render Density LOD multiplier
    is_vp = nodes.new("GeometryNodeIsViewport")
    is_vp.location = (-1560, 420)

    vp_dens_sw = nodes.new("GeometryNodeSwitch")
    vp_dens_sw.input_type = "FLOAT"
    vp_dens_sw.location = (-1340, 420)
    links.new(is_vp.outputs["Is Viewport"], vp_dens_sw.inputs["Switch"])
    get_socket(vp_dens_sw.inputs, "False", socket_type="VALUE").default_value = 1.0
    links.new(group_in.outputs["Viewport Density Factor"], get_socket(vp_dens_sw.inputs, "True", socket_type="VALUE"))

    global_dens_mult = nodes.new("ShaderNodeMath")
    global_dens_mult.operation = "MULTIPLY"
    global_dens_mult.location = (-1120, 420)
    links.new(get_socket(vp_dens_sw.outputs, "Output", socket_type="VALUE"), global_dens_mult.inputs[0])
    links.new(group_in.outputs["Density Multiplier"], global_dens_mult.inputs[1])
    dens_mult_sock = global_dens_mult.outputs["Value"]

    # Shared Ecological Terrain Attributes
    def _named_attr(attr_name: str, data_type: str, y_loc: float):
        nd = nodes.new("GeometryNodeInputNamedAttribute")
        nd.data_type = data_type
        nd.location = (-1560, y_loc)
        nd.inputs["Name"].default_value = attr_name
        sock_type = "BOOLEAN" if data_type == "BOOLEAN" else "VALUE"
        return get_socket(nd.outputs, "Attribute", socket_type=sock_type)

    h_attr = _named_attr("biome_height_norm", "FLOAT", -120)
    slope_attr = _named_attr("biome_slope_deg", "FLOAT", -260)
    flat_attr = _named_attr("biome_flatness", "FLOAT", -400)
    submerged_attr = _named_attr("biome_is_submerged", "BOOLEAN", -540)
    shore_attr = _named_attr("biome_shoreline_mask", "FLOAT", -680)
    moisture_attr = _named_attr("biome_moisture", "FLOAT", -820)
    corridor_attr = _named_attr("biome_view_corridor", "FLOAT", -960)

    not_submerged = nodes.new("FunctionNodeBooleanMath")
    not_submerged.operation = "NOT"
    not_submerged.location = (-1320, -540)
    links.new(submerged_attr, not_submerged.inputs[0])

    def _join_points(point_socks: list[Any], x_loc: float, y_loc: float):
        if not point_socks:
            return None
        if len(point_socks) == 1:
            return point_socks[0]
        jg = nodes.new("GeometryNodeJoinGeometry")
        jg.location = (x_loc, y_loc)
        for ps in point_socks:
            links.new(ps, jg.inputs["Geometry"])
        return jg.outputs["Geometry"]

    def _proximity_distance_if_nonempty(
        pts_geom,
        target_pts_geom,
        x_loc: float,
        y_loc: float,
    ) -> tuple[Any, Any]:
        """Return (distance_sock, has_targets_bool_sock) using DomainSize guard against empty point clouds."""
        dom = nodes.new("GeometryNodeAttributeDomainSize")
        set_enum_safe(dom, "component", ("POINTCLOUD",))
        dom.location = (x_loc - 180, y_loc + 120)
        links.new(target_pts_geom, dom.inputs["Geometry"])

        has_pts = nodes.new("FunctionNodeCompare")
        has_pts.data_type = "INT"
        has_pts.operation = "GREATER_THAN"
        has_pts.location = (x_loc, y_loc + 120)
        links.new(get_socket(dom.outputs, "Point Count", socket_type="INT"), get_socket(has_pts.inputs, "A", socket_type="INT"))
        get_socket(has_pts.inputs, "B", socket_type="INT").default_value = 0

        prox = nodes.new("GeometryNodeProximity")
        set_enum_safe(prox, "target_element", ("POINTS",))
        prox.location = (x_loc, y_loc - 60)
        links.new(target_pts_geom, prox.inputs["Target"])
        _ = pts_geom
        return prox.outputs["Distance"], has_pts.outputs["Result"]

    def _build_scatter_branch(
        *,
        prop_col: bpy.types.Collection,
        density: float,
        min_dist: float,
        min_scale: float,
        max_scale: float,
        min_h: float,
        max_h: float,
        max_slope: float,
        align_to_normal: float,
        seed_offset: int,
        y_row: float,
        exclude_submerged: bool = True,
        shoreline_only: bool = False,
        thin_view_corridor: bool = False,
        env_scale_mod: bool = False,
        avoid_points: Any | None = None,
        avoid_radius: float = 2.0,
        attract_points: Any | None = None,
        attract_min_dist: float = 0.8,
        attract_max_dist: float = 3.5,
        moisture_or_canopy_affinity: Any | None = None,
    ) -> tuple[Any, Any]:
        """Build one complete ecologically-aware scatter branch returning (instances_geo, placed_points_geo)."""
        # 1. Selection mask
        cmp_min = nodes.new("FunctionNodeCompare")
        cmp_min.data_type = "FLOAT"
        cmp_min.operation = "GREATER_EQUAL"
        cmp_min.location = (-900, y_row + 140)
        links.new(h_attr, get_socket(cmp_min.inputs, "A", socket_type="VALUE"))
        get_socket(cmp_min.inputs, "B", socket_type="VALUE").default_value = min_h

        cmp_max = nodes.new("FunctionNodeCompare")
        cmp_max.data_type = "FLOAT"
        cmp_max.operation = "LESS_EQUAL"
        cmp_max.location = (-900, y_row)
        links.new(h_attr, get_socket(cmp_max.inputs, "A", socket_type="VALUE"))
        get_socket(cmp_max.inputs, "B", socket_type="VALUE").default_value = max_h

        sel_h = nodes.new("FunctionNodeBooleanMath")
        sel_h.operation = "AND"
        sel_h.location = (-700, y_row + 70)
        links.new(cmp_min.outputs["Result"], sel_h.inputs[0])
        links.new(cmp_max.outputs["Result"], sel_h.inputs[1])

        cmp_slope = nodes.new("FunctionNodeCompare")
        cmp_slope.data_type = "FLOAT"
        cmp_slope.operation = "LESS_EQUAL"
        cmp_slope.location = (-900, y_row - 140)
        links.new(slope_attr, get_socket(cmp_slope.inputs, "A", socket_type="VALUE"))
        get_socket(cmp_slope.inputs, "B", socket_type="VALUE").default_value = max_slope

        sel_cur = nodes.new("FunctionNodeBooleanMath")
        sel_cur.operation = "AND"
        sel_cur.location = (-520, y_row)
        links.new(sel_h.outputs["Boolean"], sel_cur.inputs[0])
        links.new(cmp_slope.outputs["Result"], sel_cur.inputs[1])
        sel_sock = sel_cur.outputs["Boolean"]

        if shoreline_only:
            cmp_shore = nodes.new("FunctionNodeCompare")
            cmp_shore.data_type = "FLOAT"
            cmp_shore.operation = "GREATER_THAN"
            cmp_shore.location = (-520, y_row - 160)
            links.new(shore_attr, get_socket(cmp_shore.inputs, "A", socket_type="VALUE"))
            get_socket(cmp_shore.inputs, "B", socket_type="VALUE").default_value = 0.22
            sel_shore = nodes.new("FunctionNodeBooleanMath")
            sel_shore.operation = "AND"
            sel_shore.location = (-360, y_row)
            links.new(sel_sock, sel_shore.inputs[0])
            links.new(cmp_shore.outputs["Result"], sel_shore.inputs[1])
            sel_sock = sel_shore.outputs["Boolean"]
        elif exclude_submerged:
            sel_dry = nodes.new("FunctionNodeBooleanMath")
            sel_dry.operation = "AND"
            sel_dry.location = (-360, y_row)
            links.new(sel_sock, sel_dry.inputs[0])
            links.new(not_submerged.outputs["Boolean"], sel_dry.inputs[1])
            sel_sock = sel_dry.outputs["Boolean"]

        # 2. Seed + LOD Density
        seed_add = nodes.new("ShaderNodeMath")
        seed_add.operation = "ADD"
        seed_add.location = (-520, y_row + 220)
        seed_add.inputs[1].default_value = float(seed_offset)
        links.new(group_in.outputs["Seed"], seed_add.inputs[0])

        eff_dens = nodes.new("ShaderNodeMath")
        eff_dens.operation = "MULTIPLY"
        eff_dens.location = (-360, y_row + 220)
        eff_dens.inputs[0].default_value = density
        links.new(dens_mult_sock, eff_dens.inputs[1])

        # 3. Poisson Disk point distribution on terrain mesh
        dist = nodes.new("GeometryNodeDistributePointsOnFaces")
        dist.location = (-160, y_row)
        set_enum_safe(dist, "distribute_method", ("POISSON", "RANDOM"))
        links.new(group_in.outputs["Geometry"], get_socket(dist.inputs, "Mesh", "Geometry"))
        links.new(sel_sock, dist.inputs["Selection"])
        if "Distance Min" in dist.inputs:
            dist.inputs["Distance Min"].default_value = min_dist
        if "Density Max" in dist.inputs:
            links.new(eff_dens.outputs["Value"], dist.inputs["Density Max"])
        elif "Density" in dist.inputs:
            links.new(eff_dens.outputs["Value"], dist.inputs["Density"])
        links.new(seed_add.outputs["Value"], dist.inputs["Seed"])

        # Capture terrain normal onto distributed points so filtering via DeleteGeometry preserves normals cleanly
        store_norm = nodes.new("GeometryNodeStoreNamedAttribute")
        store_norm.data_type = "FLOAT_VECTOR"
        store_norm.domain = "POINT"
        store_norm.location = (60, y_row)
        store_norm.inputs["Name"].default_value = "_eco_normal"
        links.new(dist.outputs["Points"], store_norm.inputs["Geometry"])
        links.new(dist.outputs["Normal"], get_socket(store_norm.inputs, "Value", socket_type="VECTOR"))
        pts_geo = store_norm.outputs["Geometry"]

        # 4. Anti-overlap deletion against upstream obstacle points
        if avoid_points is not None:
            prox_dist, has_obs = _proximity_distance_if_nonempty(pts_geo, avoid_points, 280, y_row - 160)
            too_close = nodes.new("FunctionNodeCompare")
            too_close.data_type = "FLOAT"
            too_close.operation = "LESS_THAN"
            too_close.location = (460, y_row - 120)
            links.new(prox_dist, get_socket(too_close.inputs, "A", socket_type="VALUE"))
            get_socket(too_close.inputs, "B", socket_type="VALUE").default_value = avoid_radius

            del_cond = nodes.new("FunctionNodeBooleanMath")
            del_cond.operation = "AND"
            del_cond.location = (620, y_row - 80)
            links.new(too_close.outputs["Result"], del_cond.inputs[0])
            links.new(has_obs, del_cond.inputs[1])

            del_overlap = nodes.new("GeometryNodeDeleteGeometry")
            del_overlap.domain = "POINT"
            del_overlap.mode = "ALL"
            del_overlap.location = (760, y_row)
            links.new(pts_geo, del_overlap.inputs["Geometry"])
            links.new(del_cond.outputs["Boolean"], del_overlap.inputs["Selection"])
            pts_geo = del_overlap.outputs["Geometry"]

        # 5. Sightline corridor thinning for Canopy trees (prevents flat wall of trunks blocking the camera!)
        if thin_view_corridor:
            rv_corr = nodes.new("FunctionNodeRandomValue")
            rv_corr.data_type = "FLOAT"
            rv_corr.location = (560, y_row + 220)
            get_socket(rv_corr.inputs, "Min", socket_type="VALUE").default_value = 0.0
            get_socket(rv_corr.inputs, "Max", socket_type="VALUE").default_value = 1.0
            links.new(seed_add.outputs["Value"], rv_corr.inputs["Seed"])

            corr_prob = nodes.new("ShaderNodeMath")
            corr_prob.operation = "MULTIPLY"
            corr_prob.location = (720, y_row + 220)
            corr_prob.inputs[1].default_value = 0.72
            links.new(corridor_attr, corr_prob.inputs[0])

            in_corridor_del = nodes.new("FunctionNodeCompare")
            in_corridor_del.data_type = "FLOAT"
            in_corridor_del.operation = "LESS_THAN"
            in_corridor_del.location = (880, y_row + 200)
            links.new(get_socket(rv_corr.outputs, "Value", socket_type="VALUE"), get_socket(in_corridor_del.inputs, "A", socket_type="VALUE"))
            links.new(corr_prob.outputs["Value"], get_socket(in_corridor_del.inputs, "B", socket_type="VALUE"))

            del_corr = nodes.new("GeometryNodeDeleteGeometry")
            del_corr.domain = "POINT"
            del_corr.mode = "ALL"
            del_corr.location = (940, y_row)
            links.new(pts_geo, del_corr.inputs["Geometry"])
            links.new(in_corridor_del.outputs["Result"], del_corr.inputs["Selection"])
            pts_geo = del_corr.outputs["Geometry"]

        # 6. Positive ecological clustering (tight ring around Anchor ruins/boulders)
        if attract_points is not None:
            att_dist, has_att = _proximity_distance_if_nonempty(pts_geo, attract_points, 760, y_row - 260)
            too_near = nodes.new("FunctionNodeCompare")
            too_near.data_type = "FLOAT"
            too_near.operation = "LESS_THAN"
            too_near.location = (940, y_row - 200)
            links.new(att_dist, get_socket(too_near.inputs, "A", socket_type="VALUE"))
            get_socket(too_near.inputs, "B", socket_type="VALUE").default_value = attract_min_dist

            too_far = nodes.new("FunctionNodeCompare")
            too_far.data_type = "FLOAT"
            too_far.operation = "GREATER_THAN"
            too_far.location = (940, y_row - 340)
            links.new(att_dist, get_socket(too_far.inputs, "A", socket_type="VALUE"))
            get_socket(too_far.inputs, "B", socket_type="VALUE").default_value = attract_max_dist

            outside_ring = nodes.new("FunctionNodeBooleanMath")
            outside_ring.operation = "OR"
            outside_ring.location = (1080, y_row - 260)
            links.new(too_near.outputs["Result"], outside_ring.inputs[0])
            links.new(too_far.outputs["Result"], outside_ring.inputs[1])

            no_att = nodes.new("FunctionNodeBooleanMath")
            no_att.operation = "NOT"
            no_att.location = (1080, y_row - 140)
            links.new(has_att, no_att.inputs[0])

            del_ring_cond = nodes.new("FunctionNodeBooleanMath")
            del_ring_cond.operation = "OR"
            del_ring_cond.location = (1200, y_row - 200)
            links.new(outside_ring.outputs["Boolean"], del_ring_cond.inputs[0])
            links.new(no_att.outputs["Boolean"], del_ring_cond.inputs[1])

            del_ring = nodes.new("GeometryNodeDeleteGeometry")
            del_ring.domain = "POINT"
            del_ring.mode = "ALL"
            del_ring.location = (1120, y_row)
            links.new(pts_geo, del_ring.inputs["Geometry"])
            links.new(del_ring_cond.outputs["Boolean"], del_ring.inputs["Selection"])
            pts_geo = del_ring.outputs["Geometry"]

        # 7. Understory moisture + canopy drip-line affinity (keeps shrubs in fertile moist gullies or shade rings)
        if moisture_or_canopy_affinity is not None:
            can_dist, has_can = _proximity_distance_if_nonempty(pts_geo, moisture_or_canopy_affinity, 840, y_row - 280)
            in_shade = nodes.new("FunctionNodeCompare")
            in_shade.data_type = "FLOAT"
            in_shade.operation = "LESS_THAN"
            in_shade.location = (1020, y_row - 240)
            links.new(can_dist, get_socket(in_shade.inputs, "A", socket_type="VALUE"))
            get_socket(in_shade.inputs, "B", socket_type="VALUE").default_value = 5.5

            shade_ok = nodes.new("FunctionNodeBooleanMath")
            shade_ok.operation = "AND"
            shade_ok.location = (1140, y_row - 240)
            links.new(in_shade.outputs["Result"], shade_ok.inputs[0])
            links.new(has_can, shade_ok.inputs[1])

            moist_ok = nodes.new("FunctionNodeCompare")
            moist_ok.data_type = "FLOAT"
            moist_ok.operation = "GREATER_THAN"
            moist_ok.location = (1020, y_row - 380)
            links.new(moisture_attr, get_socket(moist_ok.inputs, "A", socket_type="VALUE"))
            get_socket(moist_ok.inputs, "B", socket_type="VALUE").default_value = 0.36

            good_spot = nodes.new("FunctionNodeBooleanMath")
            good_spot.operation = "OR"
            good_spot.location = (1260, y_row - 280)
            links.new(shade_ok.outputs["Boolean"], good_spot.inputs[0])
            links.new(moist_ok.outputs["Result"], good_spot.inputs[1])

            # Delete 65% of points in dry exposed spots, keep 100% in moist gullies or canopy shade!
            rv_moist = nodes.new("FunctionNodeRandomValue")
            rv_moist.data_type = "FLOAT"
            rv_moist.location = (1020, y_row - 520)
            get_socket(rv_moist.inputs, "Min", socket_type="VALUE").default_value = 0.0
            get_socket(rv_moist.inputs, "Max", socket_type="VALUE").default_value = 1.0
            links.new(seed_add.outputs["Value"], rv_moist.inputs["Seed"])

            thin_dry = nodes.new("FunctionNodeCompare")
            thin_dry.data_type = "FLOAT"
            thin_dry.operation = "LESS_THAN"
            thin_dry.location = (1260, y_row - 460)
            links.new(get_socket(rv_moist.outputs, "Value", socket_type="VALUE"), get_socket(thin_dry.inputs, "A", socket_type="VALUE"))
            get_socket(thin_dry.inputs, "B", socket_type="VALUE").default_value = 0.65

            not_good = nodes.new("FunctionNodeBooleanMath")
            not_good.operation = "NOT"
            not_good.location = (1380, y_row - 280)
            links.new(good_spot.outputs["Boolean"], not_good.inputs[0])

            del_dry_cond = nodes.new("FunctionNodeBooleanMath")
            del_dry_cond.operation = "AND"
            del_dry_cond.location = (1480, y_row - 340)
            links.new(not_good.outputs["Boolean"], del_dry_cond.inputs[0])
            links.new(thin_dry.outputs["Result"], del_dry_cond.inputs[1])

            del_dry = nodes.new("GeometryNodeDeleteGeometry")
            del_dry.domain = "POINT"
            del_dry.mode = "ALL"
            del_dry.location = (1260, y_row)
            links.new(pts_geo, del_dry.inputs["Geometry"])
            links.new(del_dry_cond.outputs["Boolean"], del_dry.inputs["Selection"])
            pts_geo = del_dry.outputs["Geometry"]

        # 8. Collection Info + Rotation + Environmental Scaling + Unrealized InstanceOnPoints
        col_info = nodes.new("GeometryNodeCollectionInfo")
        col_info.location = (1340, y_row - 200)
        col_info.transform_space = "RELATIVE"
        col_info.inputs["Collection"].default_value = prop_col
        col_info.inputs["Separate Children"].default_value = True
        col_info.inputs["Reset Children"].default_value = True

        rand_yaw = nodes.new("FunctionNodeRandomValue")
        rand_yaw.data_type = "FLOAT"
        rand_yaw.location = (1260, y_row + 220)
        get_socket(rand_yaw.inputs, "Min", socket_type="VALUE").default_value = 0.0
        get_socket(rand_yaw.inputs, "Max", socket_type="VALUE").default_value = math.tau
        links.new(seed_add.outputs["Value"], rand_yaw.inputs["Seed"])

        yaw_vec = nodes.new("ShaderNodeCombineXYZ")
        yaw_vec.location = (1420, y_row + 220)
        links.new(get_socket(rand_yaw.outputs, "Value", socket_type="VALUE"), yaw_vec.inputs["Z"])

        euler_to_rot = nodes.new("FunctionNodeEulerToRotation")
        euler_to_rot.location = (1560, y_row + 220)
        links.new(yaw_vec.outputs["Vector"], euler_to_rot.inputs[0])

        read_norm = nodes.new("GeometryNodeInputNamedAttribute")
        read_norm.data_type = "FLOAT_VECTOR"
        read_norm.location = (1420, y_row + 380)
        read_norm.inputs["Name"].default_value = "_eco_normal"

        align_rot = nodes.new("FunctionNodeAlignRotationToVector")
        align_rot.location = (1700, y_row + 220)
        set_enum_safe(align_rot, "axis", ("Z",))
        set_enum_safe(align_rot, "pivot_axis", ("AUTO",))
        align_rot.inputs["Factor"].default_value = align_to_normal
        links.new(euler_to_rot.outputs["Rotation"], align_rot.inputs["Rotation"])
        links.new(get_socket(read_norm.outputs, "Attribute", socket_type="VECTOR"), align_rot.inputs["Vector"])

        seed_scale = nodes.new("ShaderNodeMath")
        seed_scale.operation = "ADD"
        seed_scale.location = (1260, y_row + 40)
        seed_scale.inputs[1].default_value = 29.0
        links.new(seed_add.outputs["Value"], seed_scale.inputs[0])

        rand_scale = nodes.new("FunctionNodeRandomValue")
        rand_scale.data_type = "FLOAT"
        rand_scale.location = (1420, y_row + 40)
        get_socket(rand_scale.inputs, "Min", socket_type="VALUE").default_value = min_scale
        get_socket(rand_scale.inputs, "Max", socket_type="VALUE").default_value = max_scale
        links.new(seed_scale.outputs["Value"], rand_scale.inputs["Seed"])

        scale_scalar = get_socket(rand_scale.outputs, "Value", socket_type="VALUE")
        if env_scale_mod:
            # Sturdier/taller in fertile flat lowlands, stunted/windswept on steep high slopes!
            alt_mod = nodes.new("ShaderNodeMapRange")
            alt_mod.location = (1420, y_row - 100)
            alt_mod.clamp = True
            alt_mod.inputs["From Min"].default_value = 0.15
            alt_mod.inputs["From Max"].default_value = 0.90
            alt_mod.inputs["To Min"].default_value = 1.15
            alt_mod.inputs["To Max"].default_value = 0.62
            links.new(h_attr, alt_mod.inputs["Value"])

            flat_mod = nodes.new("ShaderNodeMapRange")
            flat_mod.location = (1420, y_row - 260)
            flat_mod.clamp = True
            flat_mod.inputs["From Min"].default_value = 0.50
            flat_mod.inputs["From Max"].default_value = 0.98
            flat_mod.inputs["To Min"].default_value = 0.72
            flat_mod.inputs["To Max"].default_value = 1.08
            links.new(flat_attr, flat_mod.inputs["Value"])

            env_m1 = nodes.new("ShaderNodeMath")
            env_m1.operation = "MULTIPLY"
            env_m1.location = (1580, y_row - 100)
            links.new(scale_scalar, env_m1.inputs[0])
            links.new(alt_mod.outputs["Result"], env_m1.inputs[1])

            env_m2 = nodes.new("ShaderNodeMath")
            env_m2.operation = "MULTIPLY"
            env_m2.location = (1720, y_row - 100)
            links.new(env_m1.outputs["Value"], env_m2.inputs[0])
            links.new(flat_mod.outputs["Result"], env_m2.inputs[1])
            scale_scalar = env_m2.outputs["Value"]

        # Apply global Scale Multiplier (live Vision Critique control!)
        final_s = nodes.new("ShaderNodeMath")
        final_s.operation = "MULTIPLY"
        final_s.location = (1580, y_row + 40)
        links.new(scale_scalar, final_s.inputs[0])
        links.new(group_in.outputs["Scale Multiplier"], final_s.inputs[1])

        scale_vec = nodes.new("ShaderNodeCombineXYZ")
        scale_vec.location = (1720, y_row + 40)
        links.new(final_s.outputs["Value"], scale_vec.inputs["X"])
        links.new(final_s.outputs["Value"], scale_vec.inputs["Y"])
        links.new(final_s.outputs["Value"], scale_vec.inputs["Z"])

        inst = nodes.new("GeometryNodeInstanceOnPoints")
        inst.location = (1880, y_row)
        inst.inputs["Pick Instance"].default_value = True
        links.new(pts_geo, inst.inputs["Points"])
        links.new(col_info.outputs["Instances"], inst.inputs["Instance"])
        links.new(align_rot.outputs["Rotation"], inst.inputs["Rotation"])
        links.new(scale_vec.outputs["Vector"], inst.inputs["Scale"])

        return inst.outputs["Instances"], pts_geo

    # Sort user/AI prop layers into ecological tiers
    tier1 = [(l, c) for l, c in layers_with_cols if _layer_tier(l.archetype) == 1]
    tier2 = [(l, c) for l, c in layers_with_cols if _layer_tier(l.archetype) == 2]
    tier3 = [(l, c) for l, c in layers_with_cols if _layer_tier(l.archetype) == 3]

    all_instances: list[Any] = []
    tier1_pts: list[Any] = []
    tier2_pts: list[Any] = []
    row_y = 600.0
    seed_step = 11

    # --- TIER 1: Anchors (Ruins, Spires, Hero Boulders) ---
    for layer, col in tier1:
        avoid = _join_points(tier1_pts, 200, row_y - 220) if tier1_pts else None
        inst_out, pts_out = _build_scatter_branch(
            prop_col=col,
            density=layer.density,
            min_dist=layer.min_distance,
            min_scale=layer.min_scale,
            max_scale=layer.max_scale,
            min_h=layer.min_height_ratio,
            max_h=layer.max_height_ratio,
            max_slope=layer.max_slope_deg,
            align_to_normal=layer.align_to_normal,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            avoid_points=avoid,
            avoid_radius=_layer_clearance_radius(layer),
        )
        all_instances.append(inst_out)
        tier1_pts.append(pts_out)
        row_y -= 720.0
        seed_step += 53

    t1_combined = _join_points(tier1_pts, 100, row_y + 200)

    # --- TIER 2: Canopy Trees (avoids Tier 1 anchors + submerged zones + thins view corridor + env scaling!) ---
    for layer, col in tier2:
        obstacles = _join_points(tier1_pts + tier2_pts, 200, row_y - 220) if (tier1_pts or tier2_pts) else None
        inst_out, pts_out = _build_scatter_branch(
            prop_col=col,
            density=layer.density,
            min_dist=layer.min_distance,
            min_scale=layer.min_scale,
            max_scale=layer.max_scale,
            min_h=layer.min_height_ratio,
            max_h=layer.max_height_ratio,
            max_slope=layer.max_slope_deg,
            align_to_normal=layer.align_to_normal,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            thin_view_corridor=True,
            env_scale_mod=True,
            avoid_points=obstacles,
            avoid_radius=max(2.2, _layer_clearance_radius(layer) + 0.9),
        )
        all_instances.append(inst_out)
        tier2_pts.append(pts_out)
        row_y -= 720.0
        seed_step += 53

    t2_combined = _join_points(tier2_pts, 100, row_y + 200)
    t1_t2_obstacles = _join_points(tier1_pts + tier2_pts, 100, row_y + 100)

    # --- TIER 3a: Understory Shrubs & Ferns (avoids trunks/anchors + moisture/canopy shade affinity!) ---
    for layer, col in tier3:
        inst_out, _ = _build_scatter_branch(
            prop_col=col,
            density=layer.density,
            min_dist=layer.min_distance,
            min_scale=layer.min_scale,
            max_scale=layer.max_scale,
            min_h=layer.min_height_ratio,
            max_h=layer.max_height_ratio,
            max_slope=layer.max_slope_deg,
            align_to_normal=layer.align_to_normal,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            env_scale_mod=True,
            avoid_points=t1_t2_obstacles,
            avoid_radius=1.25,
            moisture_or_canopy_affinity=t2_combined,
        )
        all_instances.append(inst_out)
        row_y -= 720.0
        seed_step += 53

    # --- TIER 3b: Automatic Positive-Affinity Anchor Dressing (clusters ferns/stones around ruins & hero boulders!) ---
    if t1_combined is not None and groundcover_col is not None:
        dress_inst, _ = _build_scatter_branch(
            prop_col=groundcover_col,
            density=0.22,
            min_dist=0.55,
            min_scale=0.85,
            max_scale=1.65,
            min_h=0.0,
            max_h=0.95,
            max_slope=48.0,
            align_to_normal=0.45,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            attract_points=t1_combined,
            attract_min_dist=0.75,
            attract_max_dist=3.4,
        )
        all_instances.append(dress_inst)
        row_y -= 720.0
        seed_step += 53

    # --- TIER 3c: Automatic Shoreline Ecology (wet river rocks & pebbles strictly along biome_shoreline_mask!) ---
    if atmosphere.water_type == "WATER" and shore_col is not None:
        shore_inst, _ = _build_scatter_branch(
            prop_col=shore_col,
            density=0.28,
            min_dist=0.65,
            min_scale=0.55,
            max_scale=1.75,
            min_h=0.0,
            max_h=0.85,
            max_slope=55.0,
            align_to_normal=0.65,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            shoreline_only=True,
            avoid_points=t1_t2_obstacles,
            avoid_radius=1.1,
        )
        all_instances.append(shore_inst)
        row_y -= 720.0
        seed_step += 53

    # --- TIER 4: Automatic Forest-Floor Groundcover (grass/fern tufts + pebbles across fertile ground) ---
    if groundcover_col is not None and atmosphere.water_type != "LAVA":
        gc_inst, _ = _build_scatter_branch(
            prop_col=groundcover_col,
            density=0.14,
            min_dist=1.15,
            min_scale=0.65,
            max_scale=1.35,
            min_h=0.02,
            max_h=0.72,
            max_slope=38.0,
            align_to_normal=0.45,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            avoid_points=t1_t2_obstacles,
            avoid_radius=1.05,
        )
        all_instances.append(gc_inst)

    # Join Terrain Mesh + all ecological tier instances
    final_join = nodes.new("GeometryNodeJoinGeometry")
    final_join.location = (2040, 0)
    links.new(group_in.outputs["Geometry"], final_join.inputs["Geometry"])
    for inst_sock in all_instances:
        links.new(inst_sock, final_join.inputs["Geometry"])

    links.new(final_join.outputs["Geometry"], group_out.inputs["Geometry"])
    return ng


def attach_prop_layers(
    terrain_obj: bpy.types.Object,
    layers: list[PropLayerSpec],
    parent_collection: bpy.types.Collection,
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    atmosphere: AtmosphereSpec | None = None,
    style_mode: str = "PHOTOREAL",
    performance_tier: str = "BALANCED",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    base_seed: int = 42,
    prefix: str = "AI_Biome",
) -> list[bpy.types.Modifier]:
    """Build procedural/photogrammetry prop collections and attach the unified 4-tier AI_Biome_Ecosystem modifier."""
    atmo = atmosphere or AtmosphereSpec()
    mat_spec = terrain_mat_spec or TerrainMaterialSpec()
    budget = get_performance_budget(performance_tier)
    vp_density_factor = float(budget["viewport_density_factor"])

    layers_with_cols: list[tuple[PropLayerSpec, bpy.types.Collection]] = []
    for layer in layers:
        prop_col = build_prop_collection(
            layer,
            parent_collection=parent_collection,
            style_mode=style_mode,
            performance_tier=performance_tier,
            downloaded_pbr=downloaded_pbr,
            downloaded_models=downloaded_models,
            prefix=prefix,
        )
        layers_with_cols.append((layer, prop_col))

    shore_col, gc_col = _build_aux_ecology_collections(
        mat_spec,
        parent_collection=parent_collection,
        style_mode=style_mode,
        prefix=prefix,
    )

    ng = create_ecosystem_node_group(
        layers_with_cols=layers_with_cols,
        shore_col=shore_col if atmo.water_type == "WATER" else None,
        groundcover_col=gc_col,
        atmosphere=atmo,
        performance_tier=performance_tier,
        base_seed=base_seed,
        group_name=f"{prefix}_Ecosystem_GN",
    )

    mod = terrain_obj.modifiers.new(name="AI_Biome_Ecosystem", type="NODES")
    mod.node_group = ng
    set_modifier_input(mod, "Viewport Density Factor", vp_density_factor)
    set_modifier_input(mod, "Density Multiplier", 1.0)
    set_modifier_input(mod, "Scale Multiplier", 1.0)
    set_modifier_input(mod, "Seed", int(base_seed))
    return [mod]

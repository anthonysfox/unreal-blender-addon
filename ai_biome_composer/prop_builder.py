"""Hero trees, grounded props, Poly Haven 3D loader, and 4-tier cascading ecological GN scatter for Blender 5.0."""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

import bmesh
import bpy
from mathutils import Matrix, Vector, noise

from .material_builder import (
    build_dry_stone_material,
    build_grass_material,
    build_groundcover_materials,
    build_herb_material,
    build_prop_materials,
    build_shore_rock_material,
    build_twig_material,
    calibrate_imported_scan_materials,
)
from .node_utils import (
    add_interface_socket,
    get_or_create_collection,
    get_socket,
    link_object_exclusively,
    set_enum_safe,
    set_modifier_input,
)
from .schema import AtmosphereSpec, PropLayerSpec, TerrainMaterialSpec, get_performance_budget
from .tree_builder import build_hybrid_tree_prototype

_VEGETATED_GROUNDCOVER_STYLES = frozenset({"FOREST_MOSS_FERNS", "MEADOW_GRASS", "AUTUMN_LEAF_LITTER"})


def get_trunk_collar_asset_kinds(groundcover_style: str) -> tuple[str, ...]:
    """Return the biome-appropriate asset kinds allowed in trunk_collar_col for any groundcover_style."""
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    if style_key == "NONE":
        return ()
    if style_key in _VEGETATED_GROUNDCOVER_STYLES:
        kinds = ["fern", "brush", "herb", "twig", "stone"]
        if style_key == "AUTUMN_LEAF_LITTER":
            kinds.append("leaf_litter")
        return tuple(kinds)
    # Non-forest biomes (ARID_SCRUB_PEBBLES, SNOW_ICE_SHARDS, VOLCANIC_RUBBLE): biome stones + wood/twig debris ONLY!
    return ("stone", "twig")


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


def _build_conifer_tree_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Hero Photoreal S-curve spruce/fir with real woody branches + crossed needle-sprig cards vs Stylized pine."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    trunk_h = rng.uniform(6.4, 9.6)
    trunk_r = rng.uniform(0.16, 0.24)
    bend = Vector((rng.uniform(-0.26, 0.26), rng.uniform(-0.26, 0.26), 0.0))
    s_curve = Vector((rng.uniform(-0.18, 0.18), rng.uniform(-0.18, 0.18), 0.0))

    # Trunk sunk -0.32m below Z=0 with buttress root flare
    trunk_top, spine = _add_curved_branch(
        bm,
        start=Vector((0.0, 0.0, -0.32)),
        direction=Vector((0.0, 0.0, 1.0)),
        length=trunk_h + 0.32,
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
    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=not is_stylized, materials=materials)


def _build_broadleaf_tree_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
    """Hero Photoreal broadleaf tree: diverse S-curve fluted trunk -> slope-safe root knees -> multi-leaf twigs."""
    bm = bmesh.new()
    uv_layer = _get_leaf_uv_layer(bm)
    # Wide per-variant diversity in height, lean, S-curve, trunk flare, and first-branch height
    trunk_h = rng.uniform(4.4, 7.6) if not is_stylized else rng.uniform(3.4, 5.2)
    trunk_r = rng.uniform(0.22, 0.36)
    trunk_bend = Vector((rng.uniform(-0.68, 0.68), rng.uniform(-0.68, 0.68), 0.0))
    trunk_s = Vector((rng.uniform(-0.40, 0.40), rng.uniform(-0.40, 0.40), 0.0))

    # Deep slope-safe trunk embed (-0.55m below Z=0) with irregular randomized fluted base flare (1.32..1.58)
    trunk_top, trunk_spine = _add_curved_branch(
        bm,
        start=Vector((0.0, 0.0, -0.55)),
        direction=Vector((0.0, 0.0, 1.0)),
        length=trunk_h + 0.55,
        r_base=trunk_r,
        r_tip=0.024 if not is_stylized else trunk_r * 0.36,
        bend=trunk_bend,
        s_curve=trunk_s,
        segments=11 if not is_stylized else 7,
        sides=10,
        mat_idx=0,
        flare_base=rng.uniform(1.32, 1.58),
        root_flutes=rng.randint(3, 6),
        flute_phase=rng.uniform(0.0, math.tau),
    )

    # 0 to 3 short, crooked, steeply-plunging root knees tight against the trunk flare (never floating over slopes!)
    knee_count = rng.randint(0, 3)
    knee_phase = rng.uniform(0.0, math.tau)
    for k_idx in range(knee_count):
        k_ang = knee_phase + (math.tau * k_idx) / max(1, knee_count) + rng.uniform(-0.65, 0.65)
        k_start_z = rng.uniform(0.18, 0.44)
        k_len = rng.uniform(0.40, 0.75)
        ca, sa = math.cos(k_ang), math.sin(k_ang)
        k_start = Vector((ca * trunk_r * 0.62, sa * trunk_r * 0.62, k_start_z))
        # Plunge sharply downward tight against trunk into Z = -0.55m
        k_dir = Vector((ca * 0.52, sa * 0.52, -0.85)).normalized()
        _add_curved_branch(
            bm,
            start=k_start,
            direction=k_dir,
            length=k_len,
            r_base=trunk_r * rng.uniform(0.32, 0.48),
            r_tip=trunk_r * 0.12,
            bend=Vector((ca * 0.08, sa * 0.08, -0.35)),
            s_curve=Vector((-sa * rng.uniform(-0.08, 0.08), ca * rng.uniform(-0.08, 0.08), 0.0)),
            segments=4,
            sides=5,
            mat_idx=0,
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
        # 5-7 staggered multi-directional primary limbs climbing along the central leader (38%..86% height)
        # creating a full, natural, asymmetrical rounded crown with zero empty-center V-fork!
        primary_count = rng.randint(5, 7)
        base_phase = rng.uniform(0.0, math.tau)
        golden_angle = 2.399963229728653  # phyllotaxis spiral avoids symmetrical forks
        terminal_twigs: list[tuple[Vector, Vector, float]] = []

        first_branch_t = rng.uniform(0.28, 0.48)
        crown_width_var = rng.uniform(0.86, 1.24)
        for i in range(primary_count):
            frac = i / max(1, primary_count - 1)
            start_t = first_branch_t + frac * (0.88 - first_branch_t) + rng.uniform(-0.03, 0.03)
            start_t = max(0.26, min(0.90, start_t))
            spine_idx = min(len(trunk_spine) - 1, max(2, int(start_t * (len(trunk_spine) - 1))))
            limb_start = trunk_spine[spine_idx]

            ang = base_phase + i * golden_angle + rng.uniform(-0.32, 0.32)
            # Lower limbs reach wider; upper limbs tighten gracefully into a rounded crown dome
            crown_profile = (1.15 - 0.58 * frac) * crown_width_var
            limb_len = rng.uniform(2.0, 2.95) * crown_profile
            elev = rng.uniform(0.18, 0.55) + 0.32 * frac
            l_dir = Vector((math.cos(ang) * math.cos(elev), math.sin(ang) * math.cos(elev), math.sin(elev)))
            l_bend = Vector((math.cos(ang) * 0.22, math.sin(ang) * 0.22, rng.uniform(0.06, 0.34)))

            limb_tip, limb_spine = _add_curved_branch(
                bm,
                start=limb_start,
                direction=l_dir,
                length=limb_len,
                r_base=max(0.04, trunk_r * (0.44 - 0.22 * frac)),
                r_tip=0.022,
                bend=l_bend,
                s_curve=Vector((rng.uniform(-0.14, 0.14), rng.uniform(-0.14, 0.14), 0.0)),
                segments=5,
                sides=6,
                mat_idx=0,
            )

            # 2-3 staggered secondary branches per primary limb
            sub_count = 3 if frac < 0.55 else 2
            for j in range(sub_count):
                sub_t = 0.38 + 0.52 * (j / max(1, sub_count - 1)) + rng.uniform(-0.06, 0.06)
                sub_idx = min(len(limb_spine) - 1, max(1, int(sub_t * (len(limb_spine) - 1))))
                sub_start = limb_spine[sub_idx]
                sub_ang = ang + rng.uniform(-1.10, 1.10)
                sub_elev = rng.uniform(0.08, 0.70)
                sub_dir = Vector((math.cos(sub_ang) * math.cos(sub_elev), math.sin(sub_ang) * math.cos(sub_elev), math.sin(sub_elev)))
                sub_len = rng.uniform(0.85, 1.50) * (1.05 - 0.30 * frac)

                sub_tip, sub_spine = _add_curved_branch(
                    bm,
                    start=sub_start,
                    direction=sub_dir,
                    length=sub_len,
                    r_base=max(0.024, trunk_r * (0.17 - 0.06 * frac)),
                    r_tip=0.016,
                    bend=Vector((0.0, 0.0, rng.uniform(0.04, 0.20))),
                    segments=4,
                    sides=5,
                    mat_idx=0,
                )
                terminal_twigs.append((sub_tip, sub_dir, rng.uniform(0.45, 0.72)))

                # 2 thin terminal twigs branching off each secondary limb
                for tw in range(2):
                    tw_start = sub_spine[min(len(sub_spine) - 1, max(1, len(sub_spine) - 2))] if tw == 0 else sub_tip
                    tw_ang = sub_ang + (0.68 if tw == 0 else -0.68) + rng.uniform(-0.30, 0.30)
                    tw_elev = rng.uniform(0.02, 0.65)
                    tw_dir = Vector((math.cos(tw_ang) * math.cos(tw_elev), math.sin(tw_ang) * math.cos(tw_elev), math.sin(tw_elev)))
                    tw_tip, _ = _add_curved_branch(
                        bm,
                        start=tw_start,
                        direction=tw_dir,
                        length=rng.uniform(0.45, 0.80),
                        r_base=0.022,
                        r_tip=0.010,
                        bend=Vector((0.0, 0.0, rng.uniform(-0.06, 0.14))),
                        segments=3,
                        sides=4,
                        mat_idx=0,
                    )
                    terminal_twigs.append((tw_tip, tw_dir, rng.uniform(0.38, 0.62)))

            terminal_twigs.append((limb_tip, l_dir, rng.uniform(0.48, 0.74)))

        # Apical crown twigs fanning around the central leader apex (closes the top dome naturally!)
        for ap in range(3):
            ap_ang = base_phase + ap * (math.tau / 3.0) + rng.uniform(-0.35, 0.35)
            ap_dir = Vector((math.cos(ap_ang) * 0.55, math.sin(ap_ang) * 0.55, rng.uniform(0.68, 0.95))).normalized()
            ap_start = trunk_spine[-2] if ap < 2 else trunk_top
            ap_tip, _ = _add_curved_branch(
                bm,
                start=ap_start,
                direction=ap_dir,
                length=rng.uniform(0.65, 1.15),
                r_base=0.032,
                r_tip=0.012,
                bend=Vector((0.0, 0.0, 0.12)),
                segments=3,
                sides=4,
                mat_idx=0,
            )
            terminal_twigs.append((ap_tip, ap_dir, rng.uniform(0.45, 0.68)))
        terminal_twigs.append((trunk_top, Vector((0.0, 0.0, 1.0)), 0.52))

        # Populate balanced sprig cards (0.34-0.46m) — each v6 card carries 36 realistic small serrated leaves!
        for tip_pos, tip_dir, spread in terminal_twigs:
            _add_twig_foliage_cluster(
                bm,
                twig_tip=tip_pos,
                twig_dir=tip_dir,
                rng=rng,
                pair_count=rng.randint(6, 8),
                spread_radius=spread,
                sprig_len=rng.uniform(0.34, 0.46),
                sprig_width=rng.uniform(0.30, 0.42),
                mat_idx=1,
                uv_layer=uv_layer,
            )

    return _finalize_prop_mesh(bm, name, smooth=True, has_leaf_uv=not is_stylized, materials=materials)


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
                    pair_count=2,
                    spread_radius=0.22,
                    sprig_len=rng.uniform(0.24, 0.36),
                    sprig_width=rng.uniform(0.22, 0.32),
                    mat_idx=1,
                    uv_layer=uv_layer,
                )
            _add_twig_foliage_cluster(
                bm,
                twig_tip=tip,
                twig_dir=s_dir,
                rng=rng,
                pair_count=2,
                spread_radius=0.24,
                sprig_len=rng.uniform(0.26, 0.38),
                sprig_width=rng.uniform(0.22, 0.34),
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


def _build_dead_tree_mesh(
    name: str,
    rng: random.Random,
    is_stylized: bool = False,
    materials: tuple[bpy.types.Material, ...] | None = None,
) -> bpy.types.Mesh:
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

    return _finalize_prop_mesh(bm, name, smooth=True, materials=materials)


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
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    is_wet_shore: bool = False,
) -> bool:
    """Append a real Poly Haven photogrammetry 3D model (.blend/.gltf), normalize physical scale, and ground materials."""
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

    # Compute unified world-space bounding box across all imported parts so multi-part scans scale cohesively
    all_pts: list[Vector] = []
    for obj in imported_meshes:
        try:
            mw = obj.matrix_world
            all_pts.extend(mw @ Vector(corner) for corner in obj.bound_box)
        except Exception:
            pass

    if all_pts:
        xs = [p.x for p in all_pts]
        ys = [p.y for p in all_pts]
        zs = [p.z for p in all_pts]
        span_x = max(xs) - min(xs)
        span_y = max(ys) - min(ys)
        span_z = max(zs) - min(zs)
        ref_dim = max(span_z, max(span_x, span_y) * 0.85, 0.001)
        scale_fac = max(0.02, min(40.0, float(target_height) / ref_dim))
        cx = (min(xs) + max(xs)) * 0.5
        cy = (min(ys) + max(ys)) * 0.5
        min_z = min(zs)
        embed_z = -min(0.22, max(0.05, float(target_height) * 0.12))
        mat_world_norm = (
            Matrix.Translation((0.0, 0.0, embed_z))
            @ Matrix.Diagonal((scale_fac, scale_fac, scale_fac, 1.0))
            @ Matrix.Translation((-cx, -cy, -min_z))
        )
        for obj in imported_meshes:
            try:
                mesh_xf = mat_world_norm @ obj.matrix_world
                obj.data.transform(mesh_xf)
                obj.location = (0.0, 0.0, 0.0)
                obj.scale = (1.0, 1.0, 1.0)
                obj.rotation_euler = (0.0, 0.0, 0.0)
            except Exception:
                pass

    calibrate_imported_scan_materials(
        imported_meshes,
        terrain_mat_spec=terrain_mat_spec,
        is_wet_shore=is_wet_shore,
    )
    return True


def build_prop_collection(
    layer: PropLayerSpec,
    parent_collection: bpy.types.Collection,
    style_mode: str = "PHOTOREAL",
    performance_tier: str = "BALANCED",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    terrain_mat_spec: TerrainMaterialSpec | None = None,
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
        target_h = 2.6 if layer.scatter_order == 1 else (1.35 if layer.archetype == "SHRUB" else (5.5 if layer.scatter_order == 2 else 1.25))
        if _import_polyhaven_model_into_collection(
            downloaded_models[layer.polyhaven_model_id],
            prop_col,
            target_height=target_h,
            terrain_mat_spec=terrain_mat_spec,
            is_wet_shore=(layer.placement_rule == "SHORELINE"),
        ):
            return prop_col

    mat_primary, mat_secondary = build_prop_materials(
        layer,
        prefix=prefix,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        groundcover_style=groundcover_style,
        terrain_mat_spec=terrain_mat_spec,
    )

    # Hybrid Space Colonization + Geometry Nodes tree generator for all tree archetypes!
    if layer.archetype in {"BROADLEAF_TREE", "CONIFER_TREE", "DEAD_TREE"}:
        sprig_col = get_or_create_collection(f"{prefix}_TreeSprigs", parent=parent_collection)
        sprig_col.hide_viewport = True
        sprig_col.hide_render = True
        foliage_kind = "conifer" if layer.archetype == "CONIFER_TREE" else "broadleaf"
        crown_shape = (layer.crown_shape or "").strip().upper()
        if not crown_shape:
            crown_shape = (
                "DEAD_SNAG"
                if layer.archetype == "DEAD_TREE"
                else ("CONIFER_SPIRE" if layer.archetype == "CONIFER_TREE" else "BROADLEAF_DOME")
            )

        for v_idx in range(variants):
            proto_seed = layer.seed * 31 + v_idx * 97 + 7
            proto_name = f"{col_name}_Var{v_idx + 1}"
            build_hybrid_tree_prototype(
                name=proto_name,
                crown_shape=crown_shape,
                seed=proto_seed,
                bark_mat=mat_primary,
                foliage_mat=mat_secondary,
                collection=prop_col,
                sprig_collection=sprig_col,
                foliage_kind=foliage_kind,
                is_stylized=is_stylized,
            )
        return prop_col

    builder = _MESH_BUILDERS.get(layer.archetype, _build_boulder_mesh)

    for v_idx in range(variants):
        rng = random.Random(layer.seed * 31 + v_idx * 97 + 7)
        mesh_name = f"{col_name}_Var{v_idx + 1}"
        # Pass materials directly so mesh.materials slots exist BEFORE bm.to_mesh() and polygon material_index assignment!
        mesh = builder(mesh_name, rng, is_stylized=is_stylized, materials=(mat_primary, mat_secondary))

        obj = bpy.data.objects.new(mesh_name, mesh)
        link_object_exclusively(obj, prop_col)

    return prop_col


def _build_aux_ecology_collections(
    terrain_mat_spec: TerrainMaterialSpec,
    parent_collection: bpy.types.Collection,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prop_layers: list[PropLayerSpec] | None = None,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    groundcover_model_ids: list[str] | None = None,
    has_liquid_water: bool = True,
    prefix: str = "AI_Biome",
) -> dict[str, bpy.types.Collection | None]:
    """Create multi-species shoreline, collar, and 3-patch ecological groundcover collections + Poly Haven 3D scans."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()

    shore_rock_mat = build_shore_rock_material(
        terrain_mat_spec,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        prefix=f"{prefix}_Shore",
    )
    twig_mat = build_twig_material(
        terrain_mat_spec,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        groundcover_style=style_key,
        prefix=f"{prefix}_GC",
    )
    dry_stone_mat = build_dry_stone_material(
        terrain_mat_spec,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        groundcover_style=style_key,
        prefix=f"{prefix}_GC",
    )
    grass_mat = build_grass_material(
        terrain_mat_spec,
        style_mode=style_mode,
        prefix=f"{prefix}_GC",
    )
    herb_mat = build_herb_material(
        terrain_mat_spec,
        style_mode=style_mode,
        prefix=f"{prefix}_GC",
    )
    primary_gc_mat, secondary_gc_mat = build_groundcover_materials(
        terrain_mat_spec,
        groundcover_style=style_key,
        prop_layers=prop_layers,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        prefix=f"{prefix}_GC",
    )

    # 1. Angular craggy wet shoreline rocks + waterline gravel (only built when liquid water is active)
    shore_col: bpy.types.Collection | None = None
    shore_gravel_col: bpy.types.Collection | None = None
    if has_liquid_water:
        shore_col = get_or_create_collection(f"{prefix}_Shoreline_Rocks", parent=parent_collection)
        shore_col.hide_viewport = True
        shore_col.hide_render = True
        for v_idx in range(3):
            rng = random.Random(8100 + v_idx * 47)
            mesh = _build_shore_rock_mesh(
                f"{prefix}_ShoreRock_{v_idx + 1}",
                rng,
                is_stylized=is_stylized,
                variant=v_idx,
                materials=(shore_rock_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(mesh.name, mesh), shore_col)

        shore_gravel_col = get_or_create_collection(f"{prefix}_Shoreline_Gravel", parent=parent_collection)
        shore_gravel_col.hide_viewport = True
        shore_gravel_col.hide_render = True
        for v_idx in range(2):
            rng_g = random.Random(8250 + v_idx * 53)
            gr_mesh = _build_shore_rock_mesh(
                f"{prefix}_ShoreGravel_{v_idx + 1}",
                rng_g,
                is_stylized=is_stylized,
                variant=2,
                materials=(shore_rock_mat,),
            )
            gr_mesh.transform(Matrix.Diagonal((0.48, 0.48, 0.40, 1.0)))
            link_object_exclusively(bpy.data.objects.new(gr_mesh.name, gr_mesh), shore_gravel_col)

    # 2. Biome-matched anchor rubble (clusters around order-1 landmarks; skipped when groundcover_style == 'NONE')
    rubble_col: bpy.types.Collection | None = None
    if style_key != "NONE":
        rubble_col = get_or_create_collection(f"{prefix}_Anchor_Rubble", parent=parent_collection)
        rubble_col.hide_viewport = True
        rubble_col.hide_render = True
        rubble_mat = (
            primary_gc_mat
            if style_key in {"ARID_SCRUB_PEBBLES", "VOLCANIC_RUBBLE"}
            else (secondary_gc_mat if style_key == "SNOW_ICE_SHARDS" else dry_stone_mat)
        )
        for v_idx in range(2):
            rng_r = random.Random(8400 + v_idx * 59)
            r_mesh = _build_shore_rock_mesh(
                f"{prefix}_AnchorRubble_{v_idx + 1}",
                rng_r,
                is_stylized=is_stylized,
                variant=1 + (v_idx % 2),
                materials=(rubble_mat,),
            )
            r_mesh.transform(Matrix.Diagonal((0.68, 0.68, 0.68, 1.0)))
            link_object_exclusively(bpy.data.objects.new(r_mesh.name, r_mesh), rubble_col)

    # 3. Optional Shoreline Bank Reeds/Sedges (wispy grass blades + arching ferns on moist vegetated banks)
    bank_reeds_col: bpy.types.Collection | None = None
    if style_key in {"FOREST_MOSS_FERNS", "MEADOW_GRASS", "AUTUMN_LEAF_LITTER"}:
        bank_reeds_col = get_or_create_collection(f"{prefix}_Shoreline_Reeds", parent=parent_collection)
        bank_reeds_col.hide_viewport = True
        bank_reeds_col.hide_render = True
        fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat
        for v_idx in range(2):
            rng_b = random.Random(8650 + v_idx * 37)
            reed_mesh = _build_grass_tuft_mesh(
                f"{prefix}_BankSedge_{v_idx + 1}",
                rng_b,
                is_stylized=is_stylized,
                materials=(grass_mat,),
            )
            reed_mesh.transform(Matrix.Diagonal((1.05, 1.05, 1.55, 1.0)))  # 0.55-0.95m riparian bank sedges/reeds
            link_object_exclusively(bpy.data.objects.new(reed_mesh.name, reed_mesh), bank_reeds_col)
        rng_bf = random.Random(8711)
        bf_mesh = _build_fern_rosette_mesh(
            f"{prefix}_BankFern",
            rng_bf,
            is_stylized=is_stylized,
            materials=(fern_mat,),
        )
        bf_mesh.transform(Matrix.Diagonal((1.15, 1.15, 1.25, 1.0)))
        link_object_exclusively(bpy.data.objects.new(bf_mesh.name, bf_mesh), bank_reeds_col)

    # 3b. Biome-gated Trunk-Base Collar Dressing:
    #     - Vegetated styles (FOREST_MOSS_FERNS, MEADOW_GRASS, AUTUMN_LEAF_LITTER): ferns, brush, herbs, stones, twigs
    #     - Arid / Snow / Volcanic styles: biome-matched stones & weathered twigs ONLY (no green forest ferns/herbs!)
    trunk_collar_col: bpy.types.Collection | None = None
    collar_kinds = get_trunk_collar_asset_kinds(style_key)
    if collar_kinds:
        trunk_collar_col = get_or_create_collection(f"{prefix}_Trunk_Collar", parent=parent_collection)
        trunk_collar_col.hide_viewport = True
        trunk_collar_col.hide_render = True
        if "fern" in collar_kinds:
            fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat
            rng_tc1 = random.Random(8801)
            tc_fern = _build_fern_rosette_mesh(f"{prefix}_CollarFern", rng_tc1, is_stylized=is_stylized, materials=(fern_mat,))
            tc_fern.transform(Matrix.Diagonal((1.28, 1.28, 1.38, 1.0)))
            link_object_exclusively(bpy.data.objects.new(tc_fern.name, tc_fern), trunk_collar_col)
        if "brush" in collar_kinds:
            fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat
            rng_tc_br = random.Random(8829)
            tc_brush = _build_shrub_mesh(f"{prefix}_CollarBrush", rng_tc_br, is_stylized=is_stylized, materials=(twig_mat, fern_mat))
            tc_brush.transform(Matrix.Diagonal((0.46, 0.46, 0.44, 1.0)))
            link_object_exclusively(bpy.data.objects.new(tc_brush.name, tc_brush), trunk_collar_col)
        if "herb" in collar_kinds:
            rng_tc2 = random.Random(8843)
            tc_herb = _build_herb_cluster_mesh(f"{prefix}_CollarHerb", rng_tc2, materials=(herb_mat,))
            link_object_exclusively(bpy.data.objects.new(tc_herb.name, tc_herb), trunk_collar_col)
        if "twig" in collar_kinds:
            rng_tw = random.Random(8911)
            tw_mesh = _build_fallen_twig_mesh(f"{prefix}_CollarTwig", rng_tw, materials=(twig_mat,))
            link_object_exclusively(bpy.data.objects.new(tw_mesh.name, tw_mesh), trunk_collar_col)
        if "stone" in collar_kinds:
            collar_stone_mat = (
                primary_gc_mat
                if style_key in {"ARID_SCRUB_PEBBLES", "VOLCANIC_RUBBLE"}
                else (secondary_gc_mat if style_key == "SNOW_ICE_SHARDS" else dry_stone_mat)
            )
            rng_st = random.Random(8953)
            st_mesh = _build_shore_rock_mesh(
                f"{prefix}_CollarStone",
                rng_st,
                is_stylized=is_stylized,
                variant=2,
                materials=(collar_stone_mat,),
            )
            st_mesh.transform(Matrix.Diagonal((0.55, 0.55, 0.50, 1.0)))
            link_object_exclusively(bpy.data.objects.new(st_mesh.name, st_mesh), trunk_collar_col)
        if "leaf_litter" in collar_kinds:
            rng_al = random.Random(8977)
            al_mesh = _build_leaf_litter_mesh(f"{prefix}_CollarLeaves", rng_al, materials=(primary_gc_mat,))
            link_object_exclusively(bpy.data.objects.new(al_mesh.name, al_mesh), trunk_collar_col)

    result: dict[str, bpy.types.Collection | None] = {
        "shore": shore_col,
        "shore_gravel": shore_gravel_col,
        "bank_reeds": bank_reeds_col,
        "rubble": rubble_col,
        "trunk_collar": trunk_collar_col,
        "gc_shade": None,
        "gc_grass": None,
        "gc_debris": None,
        "gc_logs": None,
    }

    if style_key == "NONE":
        return result

    # 4. Biome-Adaptive Multi-Patch Ecological Groundcover Communities (strictly ankle/knee height 0.10-0.46m!)
    if style_key in {"FOREST_MOSS_FERNS", "AUTUMN_LEAF_LITTER", "MEADOW_GRASS"}:
        fern_mat = secondary_gc_mat if style_key == "AUTUMN_LEAF_LITTER" else primary_gc_mat

        # Community A: Shade & Moist-Gully Arching Woodland Ferns + Low Broadleaf Forest Herbs
        gc_shade_col = get_or_create_collection(f"{prefix}_GC_ShadeFernsHerbs", parent=parent_collection)
        gc_shade_col.hide_viewport = True
        gc_shade_col.hide_render = True
        for v_idx in range(2):
            f_mesh = _build_fern_rosette_mesh(
                f"{prefix}_ArchFern_{v_idx + 1}",
                random.Random(9100 + v_idx * 41),
                is_stylized=is_stylized,
                materials=(fern_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(f_mesh.name, f_mesh), gc_shade_col)
        for v_idx in range(2):
            h_mesh = _build_herb_cluster_mesh(
                f"{prefix}_WoodHerb_{v_idx + 1}",
                random.Random(9180 + v_idx * 37),
                materials=(herb_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(h_mesh.name, h_mesh), gc_shade_col)
        result["gc_shade"] = gc_shade_col

        # Community B: Sunlit Clearings Fine Wispy Grass / Sedge Drifts (0.18-0.38m)
        gc_grass_col = get_or_create_collection(f"{prefix}_GC_GrassDrifts", parent=parent_collection)
        gc_grass_col.hide_viewport = True
        gc_grass_col.hide_render = True
        for v_idx in range(3):
            g_mesh = _build_grass_tuft_mesh(
                f"{prefix}_GrassClump_{v_idx + 1}",
                random.Random(9260 + v_idx * 53),
                is_stylized=is_stylized,
                materials=(grass_mat,),
            )
            if style_key == "MEADOW_GRASS":
                g_mesh.transform(Matrix.Diagonal((1.05, 1.05, 1.15, 1.0)))
            link_object_exclusively(bpy.data.objects.new(g_mesh.name, g_mesh), gc_grass_col)
        result["gc_grass"] = gc_grass_col

        # Community C: Under-Canopy Leaf Litter, Fallen Twigs & Woodland Pebbles
        gc_debris_col = get_or_create_collection(f"{prefix}_GC_FloorDebris", parent=parent_collection)
        gc_debris_col.hide_viewport = True
        gc_debris_col.hide_render = True
        if style_key == "AUTUMN_LEAF_LITTER":
            for v_idx in range(2):
                l_mesh = _build_leaf_litter_mesh(
                    f"{prefix}_LeafLitter_{v_idx + 1}",
                    random.Random(9340 + v_idx * 61),
                    materials=(primary_gc_mat,),
                )
                link_object_exclusively(bpy.data.objects.new(l_mesh.name, l_mesh), gc_debris_col)
        tw_mesh = _build_fallen_twig_mesh(f"{prefix}_FloorTwig", random.Random(9411), materials=(twig_mat,))
        link_object_exclusively(bpy.data.objects.new(tw_mesh.name, tw_mesh), gc_debris_col)
        p_mesh = _build_shore_rock_mesh(
            f"{prefix}_FloorStone",
            random.Random(9451),
            is_stylized=is_stylized,
            variant=2,
            materials=(dry_stone_mat,),
        )
        p_mesh.transform(Matrix.Diagonal((0.48, 0.48, 0.44, 1.0)))
        link_object_exclusively(bpy.data.objects.new(p_mesh.name, p_mesh), gc_debris_col)
        result["gc_debris"] = gc_debris_col

        # Community D: Sparse Weathered Fallen Mossy Logs (1.2-2.8m) on forest floors
        if style_key in {"FOREST_MOSS_FERNS", "AUTUMN_LEAF_LITTER"}:
            gc_logs_col = get_or_create_collection(f"{prefix}_GC_FallenLogs", parent=parent_collection)
            gc_logs_col.hide_viewport = True
            gc_logs_col.hide_render = True
            for v_idx in range(2):
                log_mesh = _build_fallen_log_mesh(
                    f"{prefix}_FallenLog_{v_idx + 1}",
                    random.Random(9510 + v_idx * 71),
                    materials=(twig_mat,),
                )
                link_object_exclusively(bpy.data.objects.new(log_mesh.name, log_mesh), gc_logs_col)
            result["gc_logs"] = gc_logs_col

    else:
        # Non-forest groundcover (ARID_SCRUB_PEBBLES, SNOW_ICE_SHARDS, VOLCANIC_RUBBLE)
        gc_debris_col = get_or_create_collection(f"{prefix}_Groundcover", parent=parent_collection)
        gc_debris_col.hide_viewport = True
        gc_debris_col.hide_render = True
        if style_key == "ARID_SCRUB_PEBBLES":
            for v_idx in range(2):
                s_mesh = _build_shore_rock_mesh(
                    f"{prefix}_AridPebble_{v_idx + 1}",
                    random.Random(9200 + v_idx * 61),
                    is_stylized=is_stylized,
                    variant=2,
                    materials=(primary_gc_mat,),
                )
                s_mesh.transform(Matrix.Diagonal((0.55, 0.55, 0.48, 1.0)))
                link_object_exclusively(bpy.data.objects.new(s_mesh.name, s_mesh), gc_debris_col)
            sc_mesh = _build_grass_tuft_mesh(
                f"{prefix}_DesertScrub",
                random.Random(9321),
                is_stylized=is_stylized,
                materials=(secondary_gc_mat,),
            )
            link_object_exclusively(bpy.data.objects.new(sc_mesh.name, sc_mesh), gc_debris_col)
        elif style_key == "SNOW_ICE_SHARDS":
            for v_idx in range(2):
                ic_mesh = _build_ice_crystal_mesh(
                    f"{prefix}_IceShardGC_{v_idx + 1}",
                    random.Random(9200 + v_idx * 61),
                    is_stylized=is_stylized,
                    materials=(primary_gc_mat,),
                )
                ic_mesh.transform(Matrix.Diagonal((0.20, 0.20, 0.20, 1.0)))
                link_object_exclusively(bpy.data.objects.new(ic_mesh.name, ic_mesh), gc_debris_col)
            fr_mesh = _build_shore_rock_mesh(
                f"{prefix}_FrostScree",
                random.Random(9331),
                is_stylized=is_stylized,
                variant=2,
                materials=(secondary_gc_mat,),
            )
            fr_mesh.transform(Matrix.Diagonal((0.54, 0.54, 0.48, 1.0)))
            link_object_exclusively(bpy.data.objects.new(fr_mesh.name, fr_mesh), gc_debris_col)
        else:
            for v_idx in range(3):
                v_mesh = _build_shore_rock_mesh(
                    f"{prefix}_VolcRubble_{v_idx + 1}",
                    random.Random(9200 + v_idx * 61),
                    is_stylized=is_stylized,
                    variant=1 + (v_idx % 2),
                    materials=(primary_gc_mat if v_idx < 2 else secondary_gc_mat,),
                )
                v_mesh.transform(Matrix.Diagonal((0.60, 0.60, 0.56, 1.0)))
                link_object_exclusively(bpy.data.objects.new(v_mesh.name, v_mesh), gc_debris_col)
        result["gc_debris"] = gc_debris_col

    # 5. Blend up to 3 curated Poly Haven 3D photogrammetry scans directly into groundcover / shoreline collections!
    #    In dry biomes (has_liquid_water=False), rock/boulder scans route into gc_debris instead of being silently dropped!
    if not is_stylized and downloaded_models and groundcover_model_ids:
        for mid in groundcover_model_ids[:3]:
            model_info = downloaded_models.get(mid)
            if not model_info:
                continue
            mid_low = mid.lower()
            if any(k in mid_low for k in ("fern", "plant", "grass", "bush", "clover", "herb", "weed", "shrub")):
                target_col = result["gc_shade"] or result["gc_debris"]
                target_h = 0.42
            elif any(k in mid_low for k in ("log", "stump", "branch", "trunk", "wood")):
                target_col = result["gc_logs"] or result["gc_debris"]
                target_h = 0.72
            else:
                if has_liquid_water and shore_col is not None and ("rock" in mid_low or "boulder" in mid_low):
                    target_col = shore_col
                else:
                    target_col = result["gc_debris"] or shore_col
                target_h = 0.58
            if target_col is not None:
                _import_polyhaven_model_into_collection(
                    model_info,
                    target_col,
                    target_height=target_h,
                    terrain_mat_spec=terrain_mat_spec,
                    is_wet_shore=(target_col is shore_col),
                )

    return result


def _measure_collection_footprint_radius(prop_col: bpy.types.Collection) -> float:
    """Measure average horizontal XY footprint radius from MESH bound_boxes or hybrid CURVE tree skeletons."""
    radii: list[float] = []
    for obj in getattr(prop_col, "objects", ()):
        otype = getattr(obj, "type", "")
        if otype == "CURVE":
            # Hybrid Space Colonization Curve prototype: use trunk/crown clearance metadata when available
            trunk_r = obj.get("ai_tree_trunk_radius") if hasattr(obj, "get") else None
            crown_r = obj.get("ai_tree_crown_radius") if hasattr(obj, "get") else None
            if trunk_r is not None or crown_r is not None:
                tr = float(trunk_r or 0.32)
                cr = float(crown_r or 3.5)
                radii.append(max(tr * 3.0, cr * 0.42))
                continue
            splines = getattr(getattr(obj, "data", None), "splines", ())
            xs = [float(pt.co.x) for sp in splines for pt in sp.points]
            ys = [float(pt.co.y) for sp in splines for pt in sp.points]
            if xs and ys:
                r = max(max(xs) - min(xs), max(ys) - min(ys)) * 0.25
                if r > 0.05:
                    radii.append(r)
                    continue
        if otype != "MESH":
            continue
        bbox = getattr(obj, "bound_box", None)
        if bbox:
            xs = [float(p[0]) for p in bbox]
            ys = [float(p[1]) for p in bbox]
            dx = max(xs) - min(xs)
            dy = max(ys) - min(ys)
            r = max(dx, dy) * 0.5
            if r > 0.01:
                radii.append(r)
                continue
        mesh = getattr(obj, "data", None)
        verts = getattr(mesh, "vertices", None)
        if verts:
            xs = [float(v.co.x) for v in verts]
            ys = [float(v.co.y) for v in verts]
            r = max(max(xs) - min(xs), max(ys) - min(ys)) * 0.5
            if r > 0.01:
                radii.append(r)
    if not radii:
        return 0.65
    return sum(radii) / len(radii)


def create_ecosystem_node_group(
    layers_with_cols: list[tuple[PropLayerSpec, bpy.types.Collection]],
    shore_col: bpy.types.Collection | None,
    groundcover_col: bpy.types.Collection | None,
    atmosphere: AtmosphereSpec,
    shore_gravel_col: bpy.types.Collection | None = None,
    bank_reeds_col: bpy.types.Collection | None = None,
    rubble_col: bpy.types.Collection | None = None,
    trunk_collar_col: bpy.types.Collection | None = None,
    gc_shade_col: bpy.types.Collection | None = None,
    gc_grass_col: bpy.types.Collection | None = None,
    gc_logs_col: bpy.types.Collection | None = None,
    performance_tier: str = "BALANCED",
    groundcover_style: str = "FOREST_MOSS_FERNS",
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
    add_interface_socket(ng, "Camera Position", "INPUT", "NodeSocketVector", default_value=(0.0, -40.0, 4.0))
    add_interface_socket(ng, "Camera Keepout Radius", "INPUT", "NodeSocketFloat", default_value=4.5, min_value=0.0, max_value=20.0)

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
    water_dist_attr = _named_attr("biome_water_signed_dist", "FLOAT", -480)
    submerged_attr = _named_attr("biome_is_submerged", "BOOLEAN", -560)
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
        min_water_clearance: float | None = None,
        shoreline_only: bool = False,
        thin_view_corridor: bool = False,
        env_scale_mod: bool = False,
        avoid_points: Any | None = None,
        avoid_radius: float = 2.0,
        attract_points: Any | None = None,
        attract_min_dist: float = 0.8,
        attract_max_dist: float = 3.5,
        moisture_or_canopy_affinity: Any | None = None,
        moisture_only: bool = False,
        clump_noise_scale: float | None = None,
        clump_from_min: float = 0.38,
        clump_from_max: float = 0.62,
        clump_to_min: float = 0.02,
        clump_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
        apply_camera_keepout: bool = False,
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
            get_socket(cmp_shore.inputs, "B", socket_type="VALUE").default_value = 0.25
            sel_shore = nodes.new("FunctionNodeBooleanMath")
            sel_shore.operation = "AND"
            sel_shore.location = (-360, y_row)
            links.new(sel_sock, sel_shore.inputs[0])
            links.new(cmp_shore.outputs["Result"], sel_shore.inputs[1])
            sel_sock = sel_shore.outputs["Boolean"]

        if min_water_clearance is not None:
            cmp_wclear = nodes.new("FunctionNodeCompare")
            cmp_wclear.data_type = "FLOAT"
            cmp_wclear.operation = "GREATER_THAN"
            cmp_wclear.location = (-520, y_row - 300)
            links.new(water_dist_attr, get_socket(cmp_wclear.inputs, "A", socket_type="VALUE"))
            get_socket(cmp_wclear.inputs, "B", socket_type="VALUE").default_value = float(min_water_clearance)
            sel_wclear = nodes.new("FunctionNodeBooleanMath")
            sel_wclear.operation = "AND"
            sel_wclear.location = (-320, y_row - 120)
            links.new(sel_sock, sel_wclear.inputs[0])
            links.new(cmp_wclear.outputs["Result"], sel_wclear.inputs[1])
            sel_sock = sel_wclear.outputs["Boolean"]
        elif exclude_submerged and not shoreline_only:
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

        # 3. Poisson Disk point distribution on terrain mesh (optional 3D noise clumping into organic drifts!)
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
        if clump_noise_scale is not None and "Density Factor" in dist.inputs:
            clump_pos = nodes.new("GeometryNodeInputPosition")
            clump_pos.location = (-840, y_row + 380)
            clump_vec_sock = clump_pos.outputs["Position"]
            if any(abs(c) > 1e-4 for c in clump_offset):
                clump_shift = nodes.new("ShaderNodeVectorMath")
                clump_shift.operation = "ADD"
                clump_shift.location = (-660, y_row + 380)
                clump_shift.inputs[1].default_value = clump_offset
                links.new(clump_vec_sock, clump_shift.inputs[0])
                clump_vec_sock = clump_shift.outputs["Vector"]

            clump_noise = nodes.new("ShaderNodeTexNoise")
            clump_noise.noise_dimensions = "3D"
            clump_noise.location = (-480, y_row + 380)
            clump_noise.inputs["Scale"].default_value = float(clump_noise_scale)
            clump_noise.inputs["Detail"].default_value = 4.5
            clump_noise.inputs["Roughness"].default_value = 0.58
            links.new(clump_vec_sock, clump_noise.inputs["Vector"])

            clump_map = nodes.new("ShaderNodeMapRange")
            clump_map.location = (-280, y_row + 380)
            clump_map.clamp = True
            clump_map.interpolation_type = "SMOOTHSTEP"
            clump_map.inputs["From Min"].default_value = float(clump_from_min)
            clump_map.inputs["From Max"].default_value = float(clump_from_max)
            clump_map.inputs["To Min"].default_value = float(clump_to_min)
            clump_map.inputs["To Max"].default_value = 1.0
            links.new(clump_noise.outputs["Fac"], clump_map.inputs["Value"])
            links.new(clump_map.outputs["Result"], dist.inputs["Density Factor"])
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

        # 3b. Camera Keepout Bubble (deletes tall/mid props within Camera Keepout Radius of Camera Position)
        if apply_camera_keepout:
            cam_pt_pos = nodes.new("GeometryNodeInputPosition")
            cam_pt_pos.location = (60, y_row - 360)

            cam_dist = nodes.new("ShaderNodeVectorMath")
            cam_dist.operation = "DISTANCE"
            cam_dist.location = (240, y_row - 360)
            links.new(cam_pt_pos.outputs["Position"], cam_dist.inputs[0])
            links.new(group_in.outputs["Camera Position"], cam_dist.inputs[1])

            cam_too_close = nodes.new("FunctionNodeCompare")
            cam_too_close.data_type = "FLOAT"
            cam_too_close.operation = "LESS_THAN"
            cam_too_close.location = (440, y_row - 360)
            links.new(cam_dist.outputs["Value"], get_socket(cam_too_close.inputs, "A", socket_type="VALUE"))
            links.new(group_in.outputs["Camera Keepout Radius"], get_socket(cam_too_close.inputs, "B", socket_type="VALUE"))

            cam_rad_active = nodes.new("FunctionNodeCompare")
            cam_rad_active.data_type = "FLOAT"
            cam_rad_active.operation = "GREATER_THAN"
            cam_rad_active.location = (440, y_row - 520)
            links.new(group_in.outputs["Camera Keepout Radius"], get_socket(cam_rad_active.inputs, "A", socket_type="VALUE"))
            get_socket(cam_rad_active.inputs, "B", socket_type="VALUE").default_value = 0.01

            cam_del_cond = nodes.new("FunctionNodeBooleanMath")
            cam_del_cond.operation = "AND"
            cam_del_cond.location = (620, y_row - 420)
            links.new(cam_too_close.outputs["Result"], cam_del_cond.inputs[0])
            links.new(cam_rad_active.outputs["Result"], cam_del_cond.inputs[1])

            del_cam_keepout = nodes.new("GeometryNodeDeleteGeometry")
            del_cam_keepout.domain = "POINT"
            del_cam_keepout.location = (760, y_row - 360)
            links.new(pts_geo, del_cam_keepout.inputs["Geometry"])
            links.new(cam_del_cond.outputs["Boolean"], del_cam_keepout.inputs["Selection"])
            pts_geo = del_cam_keepout.outputs["Geometry"]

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

        # 7b. Moisture-hollows bias (MOIST_HOLLOWS placement rule)
        if moisture_only:
            moist_req = nodes.new("FunctionNodeCompare")
            moist_req.data_type = "FLOAT"
            moist_req.operation = "LESS_THAN"
            moist_req.location = (1020, y_row - 380)
            links.new(moisture_attr, get_socket(moist_req.inputs, "A", socket_type="VALUE"))
            get_socket(moist_req.inputs, "B", socket_type="VALUE").default_value = 0.38

            del_moist = nodes.new("GeometryNodeDeleteGeometry")
            del_moist.domain = "POINT"
            del_moist.mode = "ALL"
            del_moist.location = (1260, y_row)
            links.new(pts_geo, del_moist.inputs["Geometry"])
            links.new(moist_req.outputs["Result"], del_moist.inputs["Selection"])
            pts_geo = del_moist.outputs["Geometry"]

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

    # Data-driven ecological sorting by (scatter_order, -measured_footprint_radius) — ZERO hardcoded archetype lists!
    measured_layers: list[tuple[PropLayerSpec, bpy.types.Collection, float]] = [
        (layer, col, _measure_collection_footprint_radius(col))
        for layer, col in layers_with_cols
    ]
    measured_layers.sort(key=lambda item: (item[0].scatter_order, -item[2]))

    all_instances: list[Any] = []
    primary_pts: list[Any] = []
    canopy_pts: list[Any] = []
    understory_pts: list[Any] = []
    obstacle_pts: list[Any] = []
    row_y = 600.0
    seed_step = 11

    for layer, col, measured_r in measured_layers:
        avg_scale = 0.5 * (layer.min_scale + layer.max_scale)
        footprint_clearance = max(0.45, measured_r * avg_scale * layer.collision_padding)
        rule = (layer.placement_rule or "OPEN").strip().upper()

        upstream_obstacles = _join_points(obstacle_pts, 200, row_y - 220) if obstacle_pts else None
        primary_ref = _join_points(primary_pts, 100, row_y - 260) if primary_pts else None
        canopy_ref = _join_points(canopy_pts, 100, row_y - 300) if canopy_pts else None

        is_shore_rule = rule == "SHORELINE"
        w_clear = None if is_shore_rule else (layer.min_water_clearance if layer.min_water_clearance > 0.0 else None)
        # Dynamic size-based spacing for large order-2 canopies (measured_r >= 1.8m) without overriding compact non-tree layers!
        eff_min_dist = (
            max(layer.min_distance, min(5.2, measured_r * avg_scale * 1.15))
            if (layer.scatter_order == 2 and measured_r >= 1.8)
            else layer.min_distance
        )
        eff_max_slope = layer.max_slope_deg
        eff_density = max(layer.density, 0.0015) if layer.scatter_order == 1 else layer.density
        # Support UNDER_CANOPY cleanly on both order-2 and order-3 mid-story shrubs (falling back to moisture if no canopies exist)
        use_moisture_fallback = (rule == "MOIST_HOLLOWS") or (rule == "UNDER_CANOPY" and canopy_ref is None)

        inst_out, pts_out = _build_scatter_branch(
            prop_col=col,
            density=eff_density,
            min_dist=eff_min_dist,
            min_scale=layer.min_scale,
            max_scale=layer.max_scale,
            min_h=layer.min_height_ratio,
            max_h=layer.max_height_ratio,
            max_slope=eff_max_slope,
            align_to_normal=layer.align_to_normal,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=not is_shore_rule,
            min_water_clearance=w_clear,
            shoreline_only=is_shore_rule,
            thin_view_corridor=layer.thin_view_corridor,
            env_scale_mod=layer.scale_with_terrain,
            avoid_points=upstream_obstacles,
            avoid_radius=footprint_clearance,
            attract_points=primary_ref if rule == "NEAR_PRIMARY" else None,
            attract_min_dist=max(0.8, footprint_clearance),
            attract_max_dist=max(3.8, footprint_clearance * 2.6),
            moisture_or_canopy_affinity=canopy_ref if rule == "UNDER_CANOPY" else None,
            moisture_only=use_moisture_fallback,
            apply_camera_keepout=(layer.scatter_order in {1, 2, 3}),
        )
        all_instances.append(inst_out)
        if layer.scatter_order == 1:
            primary_pts.append(pts_out)
            obstacle_pts.append(pts_out)
        elif layer.scatter_order == 2:
            canopy_pts.append(pts_out)
            obstacle_pts.append(pts_out)
        else:
            understory_pts.append(pts_out)
        row_y -= 720.0
        seed_step += 53

    t1_combined = _join_points(primary_pts, 100, row_y + 200)
    t2_combined = _join_points(canopy_pts, 100, row_y + 150)
    t1_t2_obstacles = _join_points(obstacle_pts, 100, row_y + 100)
    # Include order-3 mid-story shrubs/props in groundcover obstacle clearance so ankle-height plants never clash inside shrub stems
    gc_obstacles = _join_points(obstacle_pts + understory_pts, 100, row_y + 50)

    # --- Positive-Affinity Anchor Dressing (clusters fallen dry rubble/stones 0.8m-3.5m around order-1 landmarks) ---
    dress_col = rubble_col or groundcover_col
    if t1_combined is not None and dress_col is not None:
        dress_inst, _ = _build_scatter_branch(
            prop_col=dress_col,
            density=0.35,
            min_dist=0.45,
            min_scale=0.75,
            max_scale=1.50,
            min_h=0.0,
            max_h=0.95,
            max_slope=48.0,
            align_to_normal=0.55,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            attract_points=t1_combined,
            attract_min_dist=0.80,
            attract_max_dist=3.50,
        )
        all_instances.append(dress_inst)
        row_y -= 720.0
        seed_step += 53

    # --- Shoreline Ecology (biome-scaled shoreline rocks/gravel + vegetated bank reeds when liquid water is active) ---
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    shore_rock_dens = 0.26 if style_key in {"ARID_SCRUB_PEBBLES", "NONE"} else 0.68
    shore_pts_out = None
    if atmosphere.water_type == "WATER" and shore_col is not None:
        shore_inst, shore_pts_out = _build_scatter_branch(
            prop_col=shore_col,
            density=shore_rock_dens,
            min_dist=0.52,
            min_scale=0.45,
            max_scale=2.35,
            min_h=0.0,
            max_h=0.85,
            max_slope=55.0,
            align_to_normal=0.65,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            shoreline_only=True,
            clump_noise_scale=0.10,
            clump_from_min=0.32,
            clump_from_max=0.60,
            clump_to_min=0.05,
            avoid_points=t1_t2_obstacles,
            avoid_radius=1.1,
        )
        all_instances.append(shore_inst)
        row_y -= 720.0
        seed_step += 53

    if atmosphere.water_type == "WATER" and shore_gravel_col is not None:
        gravel_inst, _ = _build_scatter_branch(
            prop_col=shore_gravel_col,
            density=1.6,
            min_dist=0.22,
            min_scale=0.36,
            max_scale=0.98,
            min_h=0.0,
            max_h=0.85,
            max_slope=58.0,
            align_to_normal=0.75,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            shoreline_only=True,
            attract_points=shore_pts_out,
            attract_min_dist=0.20,
            attract_max_dist=2.8,
            clump_noise_scale=0.12,
            clump_from_min=0.30,
            clump_from_max=0.62,
            clump_to_min=0.05,
            avoid_points=t1_t2_obstacles,
            avoid_radius=0.80,
        )
        all_instances.append(gravel_inst)
        row_y -= 720.0
        seed_step += 53

    if atmosphere.water_type == "WATER" and bank_reeds_col is not None:
        reeds_inst, _ = _build_scatter_branch(
            prop_col=bank_reeds_col,
            density=1.6,
            min_dist=0.22,
            min_scale=0.95,
            max_scale=1.65,
            min_h=0.0,
            max_h=0.85,
            max_slope=44.0,
            align_to_normal=0.22,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=False,
            min_water_clearance=0.02,
            shoreline_only=True,
            clump_noise_scale=0.12,
            clump_from_min=0.38,
            clump_from_max=0.64,
            clump_to_min=0.0,
            clump_offset=(-37.0, 29.0, 5.0),
            avoid_points=t1_t2_obstacles,
            avoid_radius=0.85,
        )
        all_instances.append(reeds_inst)
        row_y -= 720.0
        seed_step += 53

    # --- Fuller Trunk-Base Collar Dressing (0.45-0.75m ferns, woody brush, herbs, stones & twigs 0.25-2.4m around trunks!) ---
    if t2_combined is not None and trunk_collar_col is not None:
        collar_inst, _ = _build_scatter_branch(
            prop_col=trunk_collar_col,
            density=3.6,
            min_dist=0.20,
            min_scale=0.78,
            max_scale=1.42,
            min_h=0.0,
            max_h=0.94,
            max_slope=48.0,
            align_to_normal=0.48,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            attract_points=t2_combined,
            attract_min_dist=0.25,
            attract_max_dist=2.4,
        )
        all_instances.append(collar_inst)
        row_y -= 720.0
        seed_step += 53

    # --- High-Contrast Multi-Patch Ecological Groundcover (lush overlapping drifts alternating with clearings!) ---
    # Community A: Shade & Moist-Gully Arching Ferns + Broadleaf Forest Herbs
    if gc_shade_col is not None:
        shade_inst, _ = _build_scatter_branch(
            prop_col=gc_shade_col,
            density=4.8,
            min_dist=0.16,
            min_scale=0.72,
            max_scale=1.22,
            min_h=0.01,
            max_h=0.82,
            max_slope=42.0,
            align_to_normal=0.45,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            clump_noise_scale=0.072,
            clump_from_min=0.46,
            clump_from_max=0.62,
            clump_to_min=0.0,
            clump_offset=(11.0, 17.0, 3.0),
            moisture_or_canopy_affinity=t2_combined,
            avoid_points=gc_obstacles,
            avoid_radius=0.75,
        )
        all_instances.append(shade_inst)
        row_y -= 720.0
        seed_step += 53

    # Community B: Sunlit Clearings Fine Wispy Grass / Sedge Drifts
    if gc_grass_col is not None:
        grass_inst, _ = _build_scatter_branch(
            prop_col=gc_grass_col,
            density=5.4,
            min_dist=0.15,
            min_scale=0.75,
            max_scale=1.24,
            min_h=0.01,
            max_h=0.84,
            max_slope=44.0,
            align_to_normal=0.48,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            clump_noise_scale=0.080,
            clump_from_min=0.46,
            clump_from_max=0.62,
            clump_to_min=0.0,
            clump_offset=(47.0, -31.0, 13.0),
            avoid_points=gc_obstacles,
            avoid_radius=0.70,
        )
        all_instances.append(grass_inst)
        row_y -= 720.0
        seed_step += 53

    # Community C: Under-Canopy Leaf Litter, Twigs & Woodland Pebbles (organic drifts letting soil, grass & ferns breathe!)
    if groundcover_col is not None:
        gc_inst, _ = _build_scatter_branch(
            prop_col=groundcover_col,
            density=1.4,
            min_dist=0.40,
            min_scale=0.72,
            max_scale=1.22,
            min_h=0.01,
            max_h=0.78,
            max_slope=44.0,
            align_to_normal=0.55,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            clump_noise_scale=0.14,
            clump_from_min=0.42,
            clump_from_max=0.68,
            clump_to_min=0.0,
            clump_offset=(-63.0, 52.0, -19.0),
            avoid_points=gc_obstacles,
            avoid_radius=0.75,
        )
        all_instances.append(gc_inst)
        row_y -= 720.0
        seed_step += 53

    # Community D: Sparse Weathered Fallen Mossy Logs resting flush on the forest floor
    if gc_logs_col is not None:
        logs_inst, _ = _build_scatter_branch(
            prop_col=gc_logs_col,
            density=0.014,
            min_dist=5.5,
            min_scale=0.78,
            max_scale=1.22,
            min_h=0.02,
            max_h=0.68,
            max_slope=28.0,
            align_to_normal=0.75,
            seed_offset=seed_step,
            y_row=row_y,
            exclude_submerged=True,
            avoid_points=gc_obstacles,
            avoid_radius=1.6,
        )
        all_instances.append(logs_inst)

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
    groundcover_style: str = "FOREST_MOSS_FERNS",
    style_mode: str = "PHOTOREAL",
    performance_tier: str = "BALANCED",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    downloaded_models: dict[str, tuple[str, Path]] | None = None,
    groundcover_model_ids: list[str] | None = None,
    base_seed: int = 42,
    prefix: str = "AI_Biome",
) -> list[bpy.types.Modifier]:
    """Build procedural/hybrid/scanned prop collections and attach the unified 4-tier AI_Biome_Ecosystem modifier."""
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
            groundcover_style=groundcover_style,
            terrain_mat_spec=mat_spec,
            prefix=prefix,
        )
        layers_with_cols.append((layer, prop_col))

    aux = _build_aux_ecology_collections(
        mat_spec,
        parent_collection=parent_collection,
        groundcover_style=groundcover_style,
        prop_layers=layers,
        style_mode=style_mode,
        downloaded_pbr=downloaded_pbr,
        downloaded_models=downloaded_models,
        groundcover_model_ids=groundcover_model_ids,
        has_liquid_water=(atmo.water_type == "WATER"),
        prefix=prefix,
    )

    ng = create_ecosystem_node_group(
        layers_with_cols=layers_with_cols,
        shore_col=aux["shore"] if atmo.water_type == "WATER" else None,
        groundcover_col=aux["gc_debris"],
        atmosphere=atmo,
        shore_gravel_col=aux["shore_gravel"] if atmo.water_type == "WATER" else None,
        bank_reeds_col=aux["bank_reeds"] if atmo.water_type == "WATER" else None,
        rubble_col=aux["rubble"],
        trunk_collar_col=aux["trunk_collar"],
        gc_shade_col=aux["gc_shade"],
        gc_grass_col=aux["gc_grass"],
        gc_logs_col=aux["gc_logs"],
        performance_tier=performance_tier,
        groundcover_style=groundcover_style,
        base_seed=base_seed,
        group_name=f"{prefix}_Ecosystem_GN",
    )

    mod = terrain_obj.modifiers.new(name="AI_Biome_Ecosystem", type="NODES")
    mod.node_group = ng
    set_modifier_input(mod, "Viewport Density Factor", vp_density_factor)
    set_modifier_input(mod, "Density Multiplier", 1.0)
    set_modifier_input(mod, "Scale Multiplier", 1.0)
    set_modifier_input(mod, "Seed", int(base_seed))
    set_modifier_input(mod, "Camera Position", (0.0, -40.0, 4.0))
    set_modifier_input(mod, "Camera Keepout Radius", 4.5)
    return [mod]

"""Hybrid Procedural Tree Generator: Space Colonization (Python) + Non-Destructive Geometry Nodes Skinning & Foliage."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from .schema import CROWN_SHAPES

try:
    import bmesh
    import bpy
    from mathutils import Matrix, Vector
    from mathutils.kdtree import KDTree as _BlenderKDTree

    _HAS_BLENDER = True
except ImportError:  # Allows pure-Python unit testing outside Blender
    bmesh = None  # type: ignore[assignment]
    bpy = None  # type: ignore[assignment]
    Matrix = None  # type: ignore[assignment]
    Vector = None  # type: ignore[assignment]
    _BlenderKDTree = None
    _HAS_BLENDER = False

if _HAS_BLENDER:
    from .node_utils import (
        add_interface_socket,
        get_socket,
        link_object_exclusively,
        set_enum_safe,
        set_modifier_input,
    )


# ---------------------------------------------------------------------------
# Pure-Python Space Colonization + Leonardo Pipe Model (Runions et al.)
# ---------------------------------------------------------------------------

@dataclass
class TreeNode:
    pos: tuple[float, float, float]
    parent: int = -1
    children: list[int] = field(default_factory=list)
    order: int = 0
    radius: float = 0.02
    twig_factor: float = 0.0


@dataclass
class TreeSkeleton:
    crown_shape: str
    height: float
    root_radius: float
    tip_radius: float
    nodes: list[TreeNode]
    splines: list[list[tuple[float, float, float, float, float]]]  # (x, y, z, radius, twig_factor)
    bounds_xy_radius: float
    is_dead: bool = False


class _FallbackSpatialIndex:
    """Zero-dependency pure-Python 3D grid index used when mathutils.kdtree is unavailable."""

    def __init__(self, cell_size: float) -> None:
        self.cell_size = max(0.25, float(cell_size))
        self._cells: dict[tuple[int, int, int], list[tuple[int, tuple[float, float, float]]]] = {}

    def _key(self, p: tuple[float, float, float]) -> tuple[int, int, int]:
        inv = 1.0 / self.cell_size
        return (int(math.floor(p[0] * inv)), int(math.floor(p[1] * inv)), int(math.floor(p[2] * inv)))

    def insert(self, p: tuple[float, float, float], idx: int) -> None:
        k = self._key(p)
        self._cells.setdefault(k, []).append((idx, p))

    def find_nearest(
        self, p: tuple[float, float, float], max_dist: float
    ) -> tuple[int, float]:
        r_cells = max(1, int(math.ceil(max_dist / self.cell_size)))
        cx, cy, cz = self._key(p)
        best_idx = -1
        best_d2 = max_dist * max_dist
        px, py, pz = p
        for dx in range(-r_cells, r_cells + 1):
            for dy in range(-r_cells, r_cells + 1):
                for dz in range(-r_cells, r_cells + 1):
                    bucket = self._cells.get((cx + dx, cy + dy, cz + dz))
                    if not bucket:
                        continue
                    for idx, q in bucket:
                        ddx = px - q[0]
                        ddy = py - q[1]
                        ddz = pz - q[2]
                        d2 = ddx * ddx + ddy * ddy + ddz * ddz
                        if d2 < best_d2:
                            best_d2 = d2
                            best_idx = idx
        return best_idx, (math.sqrt(best_d2) if best_idx >= 0 else max_dist + 1.0)


def _species_params(crown_shape: str, rng: random.Random) -> dict[str, Any]:
    shape = (crown_shape or "BROADLEAF_DOME").strip().upper()
    if shape not in CROWN_SHAPES:
        shape = "BROADLEAF_DOME"

    if shape == "JAPANESE_MAPLE":
        h = rng.uniform(10.5, 13.8)
        return {
            "shape": shape,
            "height": h,
            "clear_frac": rng.uniform(0.28, 0.36),
            "rx": h * rng.uniform(0.42, 0.54),
            "ry": h * rng.uniform(0.42, 0.54),
            "attractors": rng.randint(680, 960),
            "seg_len": rng.uniform(0.44, 0.52),
            "influence_dist": 3.4,
            "kill_dist": 0.98,
            "root_r": rng.uniform(0.24, 0.36),
            "tip_r": rng.uniform(0.014, 0.021),
            "lean": rng.uniform(0.45, 1.15),
            "phototropism": 0.14,
            "gravity_outer": -0.22,
            "spread_bias": 0.24,
            "central_leader": False,
            "is_dead": False,
        }
    if shape == "CONIFER_SPIRE":
        h = rng.uniform(12.2, 15.5)
        return {
            "shape": shape,
            "height": h,
            "clear_frac": rng.uniform(0.22, 0.30),
            "rx": h * rng.uniform(0.22, 0.30),
            "ry": h * rng.uniform(0.22, 0.30),
            "attractors": rng.randint(700, 1020),
            "seg_len": rng.uniform(0.42, 0.50),
            "influence_dist": 3.0,
            "kill_dist": 0.90,
            "root_r": rng.uniform(0.26, 0.40),
            "tip_r": rng.uniform(0.013, 0.020),
            "lean": rng.uniform(0.12, 0.42),
            "phototropism": 0.04,
            "gravity_outer": -0.28,
            "spread_bias": 0.26,
            "central_leader": True,
            "is_dead": False,
        }
    if shape == "WEEPING":
        h = rng.uniform(10.8, 14.4)
        return {
            "shape": shape,
            "height": h,
            "clear_frac": rng.uniform(0.32, 0.42),
            "rx": h * rng.uniform(0.38, 0.48),
            "ry": h * rng.uniform(0.38, 0.48),
            "attractors": rng.randint(700, 980),
            "seg_len": rng.uniform(0.45, 0.53),
            "influence_dist": 3.4,
            "kill_dist": 0.98,
            "root_r": rng.uniform(0.28, 0.42),
            "tip_r": rng.uniform(0.012, 0.018),
            "lean": rng.uniform(0.30, 0.85),
            "phototropism": 0.08,
            "gravity_outer": -0.46,
            "spread_bias": 0.20,
            "central_leader": False,
            "is_dead": False,
        }
    if shape == "GNARLED_ANCIENT":
        h = rng.uniform(10.5, 13.8)
        return {
            "shape": shape,
            "height": h,
            "clear_frac": rng.uniform(0.26, 0.34),
            "rx": h * rng.uniform(0.40, 0.52),
            "ry": h * rng.uniform(0.38, 0.50),
            "attractors": rng.randint(650, 920),
            "seg_len": rng.uniform(0.46, 0.55),
            "influence_dist": 3.5,
            "kill_dist": 1.05,
            "root_r": rng.uniform(0.32, 0.44),
            "tip_r": rng.uniform(0.015, 0.023),
            "lean": rng.uniform(0.75, 1.55),
            "phototropism": 0.16,
            "gravity_outer": -0.14,
            "spread_bias": 0.22,
            "central_leader": False,
            "is_dead": False,
        }
    if shape == "DEAD_SNAG":
        h = rng.uniform(10.5, 14.2)
        return {
            "shape": shape,
            "height": h,
            "clear_frac": rng.uniform(0.30, 0.42),
            "rx": h * rng.uniform(0.28, 0.38),
            "ry": h * rng.uniform(0.28, 0.38),
            "attractors": rng.randint(360, 520),
            "seg_len": rng.uniform(0.50, 0.60),
            "influence_dist": 3.6,
            "kill_dist": 1.25,
            "root_r": rng.uniform(0.26, 0.40),
            "tip_r": rng.uniform(0.016, 0.025),
            "lean": rng.uniform(0.55, 1.35),
            "phototropism": 0.22,
            "gravity_outer": -0.06,
            "spread_bias": 0.16,
            "central_leader": False,
            "is_dead": True,
        }

    # Default: BROADLEAF_DOME (tall mature oak/beech/birch spreading canopy)
    h = rng.uniform(11.4, 15.5)
    return {
        "shape": "BROADLEAF_DOME",
        "height": h,
        "clear_frac": rng.uniform(0.30, 0.40),
        "rx": h * rng.uniform(0.34, 0.45),
        "ry": h * rng.uniform(0.34, 0.45),
        "attractors": rng.randint(720, 1080),
        "seg_len": rng.uniform(0.45, 0.54),
        "influence_dist": 3.3,
        "kill_dist": 0.98,
        "root_r": rng.uniform(0.26, 0.42),
        "tip_r": rng.uniform(0.014, 0.022),
        "lean": rng.uniform(0.25, 0.85),
        "phototropism": 0.20,
        "gravity_outer": -0.10,
        "spread_bias": 0.16,
        "central_leader": False,
        "is_dead": False,
    }


def _sample_crown_attractors(
    params: dict[str, Any],
    crown_offset_xy: tuple[float, float],
    rng: random.Random,
) -> list[tuple[float, float, float]]:
    shape = params["shape"]
    h = float(params["height"])
    clear_z = h * float(params["clear_frac"])
    rx = float(params["rx"])
    ry = float(params["ry"])
    ox, oy = crown_offset_xy
    target_n = int(params["attractors"])

    pts: list[tuple[float, float, float]] = []
    # Layered lobe centers for Japanese maple & gnarled ancient crowns
    lobes: list[tuple[float, float, float, float, float]] = []
    if shape == "JAPANESE_MAPLE":
        for i in range(4):
            ang = i * 1.65 + rng.uniform(-0.35, 0.35)
            dist = rx * rng.uniform(0.28, 0.56)
            lz = clear_z + (h - clear_z) * (0.28 + 0.19 * i + rng.uniform(-0.05, 0.05))
            lobes.append((ox + math.cos(ang) * dist, oy + math.sin(ang) * dist, lz, rx * 0.58, (h - clear_z) * 0.28))
    elif shape == "GNARLED_ANCIENT":
        for i in range(3):
            ang = i * 2.15 + rng.uniform(-0.45, 0.45)
            dist = rx * rng.uniform(0.22, 0.48)
            lz = clear_z + (h - clear_z) * rng.uniform(0.32, 0.78)
            lobes.append((ox + math.cos(ang) * dist, oy + math.sin(ang) * dist, lz, rx * 0.56, (h - clear_z) * 0.38))

    attempts = 0
    max_attempts = target_n * 8
    z_mid = clear_z + (h - clear_z) * 0.52
    rz = max(1.5, (h - clear_z) * 0.52)

    while len(pts) < target_n and attempts < max_attempts:
        attempts += 1
        if shape == "CONIFER_SPIRE":
            u = rng.random()
            # Bias slightly more points in the fuller lower-mid tiers while keeping a crisp apex
            t = 1.0 - math.pow(1.0 - u, 0.72)
            z = clear_z + t * (h - clear_z)
            # Whorled tier modulation for authentic spruce/fir silhouette
            tier_mod = 0.86 + 0.14 * math.sin(t * math.pi * 11.0)
            rad_max = max(0.35, rx * math.pow(max(0.0, 1.0 - t), 0.85) * tier_mod)
            r = rad_max * math.sqrt(rng.uniform(0.18, 1.0))
            ang = rng.uniform(0.0, math.tau)
            pts.append((ox + math.cos(ang) * r, oy + math.sin(ang) * r, z))
        elif lobes and rng.random() < 0.72:
            lx, ly, lz, lr, lrz = rng.choice(lobes)
            ang = rng.uniform(0.0, math.tau)
            rad = lr * math.sqrt(rng.uniform(0.06, 1.0))
            dz = rng.uniform(-1.0, 1.0) * lrz * math.sqrt(max(0.05, 1.0 - (rad / max(0.1, lr)) ** 2))
            z = max(clear_z + 0.4, min(h, lz + dz))
            pts.append((lx + math.cos(ang) * rad, ly + math.sin(ang) * rad, z))
        elif shape == "WEEPING":
            # Dome shell biased toward outer cascading curtain
            ang = rng.uniform(0.0, math.tau)
            u_r = math.pow(rng.random(), 0.38)
            z_norm = rng.uniform(-0.85, 1.0)
            shell_r = math.sqrt(max(0.04, 1.0 - max(0.0, z_norm) ** 2))
            x = ox + math.cos(ang) * rx * u_r * shell_r
            y = oy + math.sin(ang) * ry * u_r * shell_r
            z = max(clear_z * 0.72, min(h, z_mid + z_norm * rz))
            pts.append((x, y, z))
        else:
            # Organic slightly irregular dome / ovoid crown (BROADLEAF_DOME, DEAD_SNAG)
            ux = rng.uniform(-1.0, 1.0)
            uy = rng.uniform(-1.0, 1.0)
            uz = rng.uniform(-1.0, 1.0)
            # Flatten bottom slightly and round the top dome
            d2 = ux * ux + uy * uy + (uz * 1.08) ** 2
            if d2 > 1.0:
                continue
            # Slightly denser in outer 70% of crown so foliage volume fills organically
            if d2 < 0.12 and rng.random() < 0.55:
                continue
            z = z_mid + uz * rz
            if z < clear_z + 0.2:
                continue
            asym = 1.0 + 0.14 * math.sin(math.atan2(uy, ux) * 3.0 + ox)
            pts.append((ox + ux * rx * asym, oy + uy * ry * asym, min(h, z)))

    return pts


def generate_tree_skeleton(
    crown_shape: str = "BROADLEAF_DOME",
    seed: int = 42,
    target_height: float | None = None,
) -> TreeSkeleton:
    """Generate a deterministic species-driven Space Colonization tree skeleton with Leonardo's Pipe Model radii."""
    rng = random.Random(int(seed))
    params = _species_params(crown_shape, rng)
    if target_height is not None:
        ratio = max(0.5, min(2.0, float(target_height) / max(1.0, float(params["height"]))))
        params["height"] = float(target_height)
        params["rx"] *= ratio
        params["ry"] *= ratio

    h = float(params["height"])
    clear_z = h * float(params["clear_frac"])
    seg_len = float(params["seg_len"])
    inf_dist = float(params["influence_dist"])
    kill_dist = float(params["kill_dist"])
    lean_mag = float(params["lean"])
    lean_ang = rng.uniform(0.0, math.tau)
    lean_dx = math.cos(lean_ang) * lean_mag
    lean_dy = math.sin(lean_ang) * lean_mag
    s_ang = lean_ang + rng.uniform(1.1, 2.2)
    s_amp = lean_mag * rng.uniform(0.22, 0.42)
    s_dx = math.cos(s_ang) * s_amp
    s_dy = math.sin(s_ang) * s_amp

    # 1. Build slope-safe rooted trunk starting at Z = -0.55m with organic lower-trunk lean, S-sway & crook
    nodes: list[TreeNode] = [TreeNode(pos=(0.0, 0.0, -0.55), parent=-1, order=0)]
    spine_top_z = (h * 0.94) if params["central_leader"] else (clear_z + seg_len * 1.4)
    trunk_steps = max(5, int(math.ceil((spine_top_z + 0.55) / seg_len)))
    bow_ang = lean_ang + rng.uniform(-1.3, 1.3)
    bow_amp = rng.uniform(0.14, 0.36) if not params["central_leader"] else rng.uniform(0.06, 0.16)
    bow_dx = math.cos(bow_ang) * bow_amp
    bow_dy = math.sin(bow_ang) * bow_amp
    walk_x = 0.0
    walk_y = 0.0

    for step in range(1, trunk_steps + 1):
        t = step / float(trunk_steps)
        z = -0.55 + t * (spine_top_z + 0.55)
        curve_t = max(0.0, z / max(1.0, h))
        sway = math.sin(curve_t * math.pi * 1.45)
        lower_bow = math.sin(min(1.0, t) * math.pi)
        walk_x += rng.uniform(-0.045, 0.045) * (0.4 + curve_t)
        walk_y += rng.uniform(-0.045, 0.045) * (0.4 + curve_t)
        x = lean_dx * (curve_t ** 1.12) + s_dx * sway * 1.38 + bow_dx * lower_bow + walk_x
        y = lean_dy * (curve_t ** 1.12) + s_dy * sway * 1.38 + bow_dy * lower_bow + walk_y
        parent_idx = len(nodes) - 1
        nodes.append(TreeNode(pos=(x, y, z), parent=parent_idx, order=0))
        nodes[parent_idx].children.append(len(nodes) - 1)

    crown_anchor = nodes[-1].pos if not params["central_leader"] else (lean_dx * 0.55, lean_dy * 0.55, clear_z)
    attractors = _sample_crown_attractors(params, (crown_anchor[0], crown_anchor[1]), rng)

    # Seed 3-5 staggered primary scaffold shoots on broadleaf/maple/weeping/ancient trunks for immediate natural spread
    if not params["central_leader"]:
        fork_start_idx = max(3, int(len(nodes) * 0.72))
        scaffolds = rng.randint(4, 5) if params["shape"] in {"JAPANESE_MAPLE", "GNARLED_ANCIENT"} else rng.randint(3, 5)
        phase0 = rng.uniform(0.0, math.tau)
        for i in range(scaffolds):
            p_idx = min(len(nodes) - 1, fork_start_idx + int((len(nodes) - 1 - fork_start_idx) * (i / max(1, scaffolds - 1))))
            ang = phase0 + i * 2.399963229728653 + rng.uniform(-0.28, 0.28)
            elev = rng.uniform(0.32, 0.68) if params["shape"] != "JAPANESE_MAPLE" else rng.uniform(0.22, 0.52)
            dx = math.cos(ang) * math.cos(elev)
            dy = math.sin(ang) * math.cos(elev)
            dz = math.sin(elev)
            px, py, pz = nodes[p_idx].pos
            child_pos = (px + dx * seg_len, py + dy * seg_len, pz + dz * seg_len)
            c_idx = len(nodes)
            nodes.append(TreeNode(pos=child_pos, parent=p_idx, order=1))
            nodes[p_idx].children.append(c_idx)

    # 2. Iterative Space Colonization growth
    active_attractors = list(attractors)
    max_nodes = 1450 if not params["is_dead"] else 480
    max_iters = 68 if not params["is_dead"] else 42
    min_growth_z = clear_z * 0.62
    phototropism = float(params["phototropism"])
    gravity_outer = float(params["gravity_outer"])
    spread_bias = float(params["spread_bias"])

    for _it in range(max_iters):
        if not active_attractors or len(nodes) >= max_nodes:
            break

        # Build spatial index over current skeleton nodes (Blender KDTree in runtime, fallback grid in unit tests)
        if _HAS_BLENDER and _BlenderKDTree is not None:
            kd = _BlenderKDTree(len(nodes))
            for idx, nd in enumerate(nodes):
                kd.insert(nd.pos, idx)
            kd.balance()
        else:
            kd = _FallbackSpatialIndex(cell_size=max(0.75, inf_dist * 0.5))
            for idx, nd in enumerate(nodes):
                kd.insert(nd.pos, idx)

        accum_x: dict[int, float] = {}
        accum_y: dict[int, float] = {}
        accum_z: dict[int, float] = {}
        accum_cnt: dict[int, int] = {}
        next_attractors: list[tuple[float, float, float]] = []

        for ax, ay, az in active_attractors:
            if _HAS_BLENDER and _BlenderKDTree is not None:
                _co, nearest_idx, dist = kd.find((ax, ay, az))
                if nearest_idx is None:
                    nearest_idx, dist = -1, inf_dist + 1.0
            else:
                nearest_idx, dist = kd.find_nearest((ax, ay, az), inf_dist)

            if nearest_idx >= 0 and dist < kill_dist:
                continue  # Attractor consumed!

            next_attractors.append((ax, ay, az))
            if nearest_idx >= 0 and dist <= inf_dist:
                nx, ny, nz = nodes[nearest_idx].pos
                # Do not sprout new limbs from the bare lower trunk below min_growth_z
                if nz < min_growth_z:
                    continue
                inv_d = 1.0 / max(1e-5, dist)
                accum_x[nearest_idx] = accum_x.get(nearest_idx, 0.0) + (ax - nx) * inv_d
                accum_y[nearest_idx] = accum_y.get(nearest_idx, 0.0) + (ay - ny) * inv_d
                accum_z[nearest_idx] = accum_z.get(nearest_idx, 0.0) + (az - nz) * inv_d
                accum_cnt[nearest_idx] = accum_cnt.get(nearest_idx, 0) + 1

        active_attractors = next_attractors
        if not accum_cnt:
            # If attractors are temporarily outside influence radius, extend highest active tip slightly toward nearest
            if active_attractors and _it < 10:
                tip_idx = len(nodes) - 1
                tx, ty, tz = nodes[tip_idx].pos
                best_a = min(active_attractors, key=lambda a: (a[0] - tx) ** 2 + (a[1] - ty) ** 2 + (a[2] - tz) ** 2)
                vx, vy, vz = best_a[0] - tx, best_a[1] - ty, best_a[2] - tz
                vlen = max(1e-5, math.sqrt(vx * vx + vy * vy + vz * vz))
                npos = (tx + vx / vlen * seg_len, ty + vy / vlen * seg_len, tz + vz / vlen * seg_len)
                nodes.append(TreeNode(pos=npos, parent=tip_idx, order=nodes[tip_idx].order))
                nodes[tip_idx].children.append(len(nodes) - 1)
                continue
            break

        spawned = 0
        for p_idx, cnt in accum_cnt.items():
            if len(nodes) >= max_nodes:
                break
            inv_c = 1.0 / float(cnt)
            dx = accum_x[p_idx] * inv_c
            dy = accum_y[p_idx] * inv_c
            dz = accum_z[p_idx] * inv_c

            p_node = nodes[p_idx]
            px, py, pz = p_node.pos
            # Blend subtle organic phototropism, radial spread, gravity droop, and crooked jitter
            r_xy = math.hypot(px - crown_anchor[0], py - crown_anchor[1])
            if r_xy > 0.15:
                dx += ((px - crown_anchor[0]) / r_xy) * spread_bias
                dy += ((py - crown_anchor[1]) / r_xy) * spread_bias
            outer_t = min(1.0, r_xy / max(1.0, float(params["rx"])))
            dz += phototropism * (1.0 - 0.55 * outer_t) + gravity_outer * (outer_t ** 1.15)
            dx += rng.uniform(-0.10, 0.10)
            dy += rng.uniform(-0.10, 0.10)
            dz += rng.uniform(-0.07, 0.07)

            dlen = math.sqrt(dx * dx + dy * dy + dz * dz)
            if dlen < 1e-5:
                continue
            dx /= dlen
            dy /= dlen
            dz /= dlen

            # Step slightly shorter on fine outer branches for natural twig refinement
            step_d = seg_len * (0.94 if p_node.order >= 2 else 1.0)
            npos = (px + dx * step_d, py + dy * step_d, max(clear_z * 0.55, pz + dz * step_d))

            # Prevent degenerate backtracking onto an existing child
            too_close = False
            for c_i in p_node.children:
                cx, cy, cz = nodes[c_i].pos
                if (cx - npos[0]) ** 2 + (cy - npos[1]) ** 2 + (cz - npos[2]) ** 2 < (step_d * 0.45) ** 2:
                    too_close = True
                    break
            if too_close:
                continue

            new_order = p_node.order if not p_node.children else (p_node.order + 1)
            c_idx = len(nodes)
            nodes.append(TreeNode(pos=npos, parent=p_idx, order=new_order))
            p_node.children.append(c_idx)
            spawned += 1

        if spawned == 0:
            break

    # 3. Leonardo's Pipe Model bottom-up radius calculation: r_parent^2.3 = sum(r_child^2.3)
    pipe_exp = 2.3
    tip_r = float(params["tip_r"])
    target_root_r = float(params["root_r"])

    for idx in range(len(nodes) - 1, -1, -1):
        nd = nodes[idx]
        if not nd.children:
            nd.radius = tip_r
        else:
            acc = sum(nodes[c].radius ** pipe_exp for c in nd.children)
            nd.radius = max(tip_r, acc ** (1.0 / pipe_exp))

    raw_root_r = max(tip_r * 2.0, nodes[0].radius)
    raw_span = max(1e-5, raw_root_r - tip_r)
    twig_r_thresh = max(tip_r * 3.4, target_root_r * 0.24)

    max_z = -10.0
    max_xy = 0.5
    for nd in nodes:
        # Remap [tip_r..raw_root_r] cleanly into [tip_r..target_root_r] so root matches target_root_r AND tips stay fine!
        t_rad = max(0.0, (nd.radius - tip_r) / raw_span)
        nd.radius = min(target_root_r * 1.08, tip_r + t_rad * (target_root_r - tip_r))
        # Continuous [0..1] twig_factor identifying fine outer twigs & mid-outer branches for lush foliage instancing
        if nd.pos[2] < clear_z * 0.85:
            nd.twig_factor = 0.0
        elif nd.radius <= twig_r_thresh:
            nd.twig_factor = max(0.0, min(1.0, 1.0 - (nd.radius - tip_r) / max(1e-4, twig_r_thresh - tip_r)))
        else:
            nd.twig_factor = 0.0
        if nd.pos[2] > max_z:
            max_z = nd.pos[2]
        r_xy = math.hypot(nd.pos[0], nd.pos[1])
        if r_xy > max_xy:
            max_xy = r_xy

    # 4. Decompose tree graph into continuous maximal splines (thickest child continues parent spline)
    splines: list[list[tuple[float, float, float, float, float]]] = []
    # Queue of (start_node_idx, prepend_parent_idx)
    queue: list[tuple[int, int]] = [(0, -1)]
    visited: set[int] = set()

    while queue:
        start_idx, parent_idx = queue.pop(0)
        if start_idx in visited:
            continue
        chain: list[tuple[float, float, float, float, float]] = []
        if parent_idx >= 0:
            pn = nodes[parent_idx]
            # Anchor branch start smoothly inside its parent with radius capped slightly below parent
            start_r = min(pn.radius * 0.88, nodes[start_idx].radius * 1.15)
            chain.append((pn.pos[0], pn.pos[1], pn.pos[2], start_r, nodes[start_idx].twig_factor * 0.5))

        curr = start_idx
        while curr >= 0 and curr not in visited:
            visited.add(curr)
            cn = nodes[curr]
            chain.append((cn.pos[0], cn.pos[1], cn.pos[2], cn.radius, cn.twig_factor))
            if not cn.children:
                break
            # Continue along thickest child; enqueue secondary branches to spawn cleanly from curr
            sorted_kids = sorted(cn.children, key=lambda c_i: nodes[c_i].radius, reverse=True)
            for side_child in sorted_kids[1:]:
                queue.append((side_child, curr))
            curr = sorted_kids[0]

        if len(chain) >= 2:
            splines.append(chain)

    return TreeSkeleton(
        crown_shape=params["shape"],
        height=max(1.0, max_z),
        root_radius=nodes[0].radius,
        tip_radius=min(nd.radius for nd in nodes),
        nodes=nodes,
        splines=splines,
        bounds_xy_radius=max_xy,
        is_dead=bool(params["is_dead"]),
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

    # Root-base exponential buttress flare (Z = -0.55..1.35m -> 1.68..1.0) * Bark Thickness * spline Radius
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
) -> "bpy.types.Object":
    """Create a hybrid Curve prototype object with Space Colonization skeleton + live AI_Tree_Skin_GN modifier."""
    skeleton = generate_tree_skeleton(crown_shape=crown_shape, seed=seed)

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

    set_modifier_input(mod, "Bark Thickness", 1.0)
    set_modifier_input(mod, "Bark Roughness Disp", 0.015 if is_stylized else 0.038)
    set_modifier_input(mod, "Leaf Density", leaf_density)
    set_modifier_input(mod, "Leaf Size", leaf_size)
    set_modifier_input(mod, "Twig Droop", droop)
    set_modifier_input(mod, "Bark Material", bark_mat)
    set_modifier_input(mod, "Foliage Material", foliage_mat)
    set_modifier_input(mod, "Seed", int(seed))

    return obj

"""Pure-Python Space Colonization + Leonardo Pipe Model tree skeleton generator."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from .schema import CROWN_SHAPES

try:
    from mathutils.kdtree import KDTree as _BlenderKDTree
except ImportError:  # Pure-Python fallback outside Blender
    _BlenderKDTree = None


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


TREE_AGE_CLASSES: tuple[str, ...] = ("SAPLING", "MATURE", "VETERAN")

# Per-age growth profile. ``girth`` scales the root trunk radius (Leonardo pipe model propagates it up the tree),
# ``crown`` scales the crown footprint, ``lean``/``jitter`` scale trunk lean and limb crookedness amplitudes
# (saplings grow straighter whips, veterans keep full character), ``root_flare`` is the tree-skin GN flare peak.
TREE_AGE_PROFILES: dict[str, dict[str, object]] = {
    "SAPLING": {"girth": (0.55, 0.72), "crown": (0.68, 0.82), "lean": 0.45, "jitter": 0.60, "root_flare": 1.40},
    "MATURE": {"girth": (0.90, 1.15), "crown": None, "lean": 1.00, "jitter": 1.00, "root_flare": 1.68},
    "VETERAN": {"girth": (1.35, 1.75), "crown": (1.16, 1.32), "lean": 1.00, "jitter": 1.00, "root_flare": 2.15},
}


def normalize_age_class(age_class: str | None) -> str:
    """Return a valid uppercase tree age class, defaulting to MATURE."""
    key = (age_class or "MATURE").strip().upper()
    return key if key in TREE_AGE_PROFILES else "MATURE"


def tree_age_root_flare(age_class: str | None) -> float:
    """Root-flare peak multiplier used by the tree-skin GN group for a given age class."""
    return float(TREE_AGE_PROFILES[normalize_age_class(age_class)]["root_flare"])


def assign_tree_age_classes(count: int) -> list[str]:
    """Assign age classes to ``count`` tree prototype variants with a ~25% sapling / 50% mature / 25% veteran mix.

    Small variant budgets still get visible contrast: 1 -> mature, 2 -> mature + veteran,
    3 -> sapling + mature + veteran, 4 -> sapling, mature, veteran, mature.
    """
    n = max(0, int(count))
    if n == 0:
        return []
    if n == 1:
        return ["MATURE"]
    if n == 2:
        return ["MATURE", "VETERAN"]
    saplings = max(1, int(round(n * 0.25)))
    veterans = max(1, int(round(n * 0.25)))
    mature = max(1, n - saplings - veterans)
    while saplings + mature + veterans > n:
        if saplings >= veterans and saplings > 1:
            saplings -= 1
        else:
            veterans -= 1
    pool = {"SAPLING": saplings, "MATURE": mature, "VETERAN": veterans}
    order: list[str] = []
    # Interleave so the first variants already cover every age class.
    while len(order) < n:
        for key in ("SAPLING", "MATURE", "VETERAN", "MATURE"):
            if pool[key] > 0 and len(order) < n:
                order.append(key)
                pool[key] -= 1
    return order


def generate_tree_skeleton(
    crown_shape: str = "BROADLEAF_DOME",
    seed: int = 42,
    target_height: float | None = None,
    age_class: str = "MATURE",
) -> TreeSkeleton:
    """Generate a deterministic species-driven Space Colonization tree skeleton with Leonardo's Pipe Model radii."""
    rng = random.Random(int(seed))
    params = _species_params(crown_shape, rng)
    age_key = normalize_age_class(age_class)
    profile = TREE_AGE_PROFILES[age_key]
    g_lo, g_hi = profile["girth"]  # type: ignore[misc]
    girth_mult = rng.uniform(float(g_lo), float(g_hi))
    if profile["crown"] is not None:
        c_lo, c_hi = profile["crown"]  # type: ignore[misc]
        crown_mult = rng.uniform(float(c_lo), float(c_hi))
        params["rx"] = float(params["rx"]) * crown_mult
        params["ry"] = float(params["ry"]) * crown_mult
    params["root_r"] = float(params["root_r"]) * girth_mult
    if age_key == "SAPLING":
        params["clear_frac"] = min(0.46, float(params["clear_frac"]) * 1.06)
    elif age_key == "VETERAN":
        params["clear_frac"] = max(0.18, float(params["clear_frac"]) * 0.86)
        params["spread_bias"] = float(params["spread_bias"]) + 0.08
    limb_jitter = float(profile["jitter"])  # type: ignore[arg-type]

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
    lean_mag = float(params["lean"]) * float(profile["lean"])  # type: ignore[arg-type]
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
        fork_start_idx = max(3, int(len(nodes) * (0.64 if age_key == "VETERAN" else 0.72)))
        scaffolds = rng.randint(4, 5) if params["shape"] in {"JAPANESE_MAPLE", "GNARLED_ANCIENT"} else rng.randint(3, 5)
        if age_key == "VETERAN":
            scaffolds += 1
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
        if _BlenderKDTree is not None:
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
            if _BlenderKDTree is not None:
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
            dx += rng.uniform(-0.10, 0.10) * limb_jitter
            dy += rng.uniform(-0.10, 0.10) * limb_jitter
            dz += rng.uniform(-0.07, 0.07) * limb_jitter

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

"""Lake, river and sea water for Unreal, using the engine's Single Layer Water shading model.

Loaded by ``ue5_import.py`` and ``ue5_reference_biome.py`` from the same folder.
Pure-Python hydrology planning (creek path generation, heightfield carving, riparian PCG boxes,
wet-shoreline mask computation, ``stream_bank`` camera framing, and underwater integrity checks)
lives above ``# ---- Unreal side ----`` with zero ``unreal``, ``bpy``, or third-party dependencies.
"""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any, Sequence

try:
    from ..core.water_spec import REFERENCE_WOODLAND_STREAM, WaterSpec
except ImportError:
    try:
        from ai_biome_composer.core.water_spec import REFERENCE_WOODLAND_STREAM, WaterSpec
    except ImportError:  # copied alone into a pack folder: only the material builders are used there
        WaterSpec = REFERENCE_WOODLAND_STREAM = None

CONTENT_ROOT = "/Game/AIBiome"
# Levels made before per-biome materials still use the old translucent "M_AIBiome_Water"; it is left alone.
MATERIAL_NAME = "M_AIBiome_LakeWater"
TEXTURE_NAME = "T_AIBiome_WaterWaves_N"
TEXTURE_FILE = "water_waves_normal.png"
GRAPH_VERSION = "6"
BANK_GRAPH_VERSION = GRAPH_VERSION + ".bank2"
VERSION_TAG = "AIBiomeWaterGraph"
DEFAULT_FLOW_SPEED_CM_S = 22.0
DEFAULT_FOAM_STRENGTH = 0.28
DEFAULT_FOAM_DEPTH_CM = 24.0
DEFAULT_ROCK_FOAM_RADIUS_CM = 85.0

# Light lost per cm of clear lake water (red goes first). "Opacity" scales it: higher is murkier.
ABSORPTION_PER_CM = (0.0052, 0.0016, 0.0012)
# Forest creeks carry tannin: they swallow blue first and look olive-brown, not turquoise.
STREAM_ABSORPTION_PER_CM = (0.0045, 0.0048, 0.0100)
# "Water Color" is a dark surface colour; this turns it into light scattered back per cm.
SCATTER_PER_CM = 0.007
# (tile size cm, drift cm/s along x, along y, strength)
WAVE_LAYERS = ((560.0, 9.0, 4.0, 0.45), (1430.0, -12.0, 15.0, 0.8), (4700.0, 22.0, -13.0, 0.6))
FAR_ROUGHNESS = 0.16
FAR_DISTANCE_CM = 14000.0

# Phase 4E hydrology constants (pure Python)
UNDERWATER_HARD_FAIL_SLOTS = ("TreeMeshes", "ShrubMeshes", "GrassMeshes", "FernMeshes", "DeadwoodMeshes")
UNDERWATER_WARN_SLOTS = ("LeafMeshes", "LitterMeshes")
TERRESTRIAL_WATER_EXCLUDE_SLOTS = UNDERWATER_HARD_FAIL_SLOTS + UNDERWATER_WARN_SLOTS
def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    span = edge1 - edge0
    if abs(span) < 1e-9:
        return 0.0 if x < edge0 else 1.0
    t = max(0.0, min(1.0, (x - edge0) / span))
    return t * t * (3.0 - 2.0 * t)


def _hash_noise_2d(x: float, y: float, seed: int) -> float:
    """Deterministic stdlib-only smooth 2D value noise in [0.0, 1.0]."""
    ix = math.floor(x)
    iy = math.floor(y)
    fx = x - ix
    fy = y - iy
    u = fx * fx * (3.0 - 2.0 * fx)
    v = fy * fy * (3.0 - 2.0 * fy)

    def _h(px: int, py: int) -> float:
        n = (px * 374761393 + py * 668265263 + seed * 1442695041) & 0xFFFFFFFF
        n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
        return ((n ^ (n >> 16)) & 0xFFFFFF) / float(0xFFFFFF)

    v00 = _h(ix, iy)
    v10 = _h(ix + 1, iy)
    v01 = _h(ix, iy + 1)
    v11 = _h(ix + 1, iy + 1)
    return (v00 + (v10 - v00) * u) * (1.0 - v) + (v01 + (v11 - v01) * u) * v


def generate_creek_path(
    spec: WaterSpec | dict[str, Any],
    tile_size_m: float = 250.0,
    *,
    num_samples: int = 161,
    avoid_points_m: Sequence[tuple[float, float, float]] = (),
) -> dict[str, Any]:
    """Generate a deterministic winding creek polyline in UE tile-centred XY metres.

    Each sample carries ``(x_m, y_m)`` centerline coordinates, unit tangent ``(tx, ty)``,
    left-bank normal ``(nx, ny)``, organic ``half_width_m``, and cumulative arc length ``s_m``.
    ``avoid_points_m`` accepts ``(x_m, y_m, min_clearance_m)`` obstacles to gently deflect around.
    """
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    if not ws.is_active:
        return {"active": False, "kind": "none", "points_m": [], "tangents": [], "normals": [],
                "half_widths_m": [], "arc_lengths_m": [], "spec": ws.to_dict()}

    n = max(11, int(num_samples))
    half = float(tile_size_m) * 0.5
    rng = random.Random(ws.seed)
    phase1 = rng.uniform(0.0, math.tau)
    phase2 = rng.uniform(0.0, math.tau)
    phase_w = rng.uniform(0.0, math.tau)

    rad = math.radians(ws.angle_deg)
    fwd_x, fwd_y = math.cos(rad), math.sin(rad)
    perp_x, perp_y = -fwd_y, fwd_x
    ox, oy = ws.offset_xy_m

    raw_pts: list[list[float]] = []
    half_widths: list[float] = []
    wl = max(10.0, ws.meander_wavelength_m)
    amp = ws.meander_amplitude_m

    def point(u: float) -> tuple[float, float]:
        lat = (
            amp * 0.72 * math.sin(math.tau * u / wl + phase1)
            + amp * 0.28 * math.sin(math.tau * u / (wl * 0.47) + phase2)
        )
        return ox + fwd_x * u + perp_x * lat, oy + fwd_y * u + perp_y * lat

    # Follow the flow axis each way until the creek is past the tile border, wherever it starts,
    # so neither end of the water stops inside the map.
    def reach(step: float) -> float:
        u = 0.0
        while abs(u) < half * 4.0 and max(map(abs, point(u))) < half * 1.04:
            u += step
        return u

    u_lo, u_hi = reach(-1.0), reach(1.0)
    for i in range(n):
        u = u_lo + (u_hi - u_lo) * (i / (n - 1))
        px, py = point(u)
        # Gentle organic width variation (±12%) along bends.
        hw = ws.half_width_m * (1.0 + 0.12 * math.sin(math.tau * u / (wl * 0.65) + phase_w))
        raw_pts.append([px, py])
        half_widths.append(round(hw, 4))

    # Gentle repulsion from avoid_points_m (hero rocks, trunks, camera origins)
    if avoid_points_m:
        for _ in range(3):
            for i, pt in enumerate(raw_pts):
                for ax, ay, clearance in avoid_points_m:
                    dx = pt[0] - float(ax)
                    dy = pt[1] - float(ay)
                    dist = math.hypot(dx, dy)
                    need = float(clearance) + half_widths[i]
                    if dist < need:
                        if dist < 1e-6:
                            nx_p, ny_p = perp_x, perp_y
                        else:
                            nx_p, ny_p = dx / dist, dy / dist
                        push = (need - dist) * 1.05
                        pt[0] += nx_p * push
                        pt[1] += ny_p * push
            # Smooth interior points so deflections remain natural curves
            smoothed = [raw_pts[0]]
            for i in range(1, n - 1):
                smoothed.append([
                    0.25 * raw_pts[i - 1][0] + 0.5 * raw_pts[i][0] + 0.25 * raw_pts[i + 1][0],
                    0.25 * raw_pts[i - 1][1] + 0.5 * raw_pts[i][1] + 0.25 * raw_pts[i + 1][1],
                ])
            smoothed.append(raw_pts[-1])
            raw_pts = smoothed

    points_m = [(round(p[0], 4), round(p[1], 4)) for p in raw_pts]
    tangents: list[tuple[float, float]] = []
    normals: list[tuple[float, float]] = []
    arc_lengths: list[float] = [0.0]

    for i in range(n):
        if i > 0:
            arc_lengths.append(round(arc_lengths[-1] + math.hypot(
                points_m[i][0] - points_m[i - 1][0], points_m[i][1] - points_m[i - 1][1]), 4))
        p0 = points_m[max(0, i - 1)]
        p1 = points_m[min(n - 1, i + 1)]
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        mag = max(1e-9, math.hypot(dx, dy))
        tx, ty = dx / mag, dy / mag
        tangents.append((round(tx, 5), round(ty, 5)))
        normals.append((round(-ty, 5), round(tx, 5)))

    return {
        "active": True,
        "kind": ws.kind,
        "points_m": points_m,
        "tangents": tangents,
        "normals": normals,
        "half_widths_m": half_widths,
        "arc_lengths_m": arc_lengths,
        "tile_half_m": half,
        "spec": ws.to_dict(),
    }


def extend_creek_path(
    creek_path: dict[str, Any],
    spec: WaterSpec | dict[str, Any],
    water_z_samples_m: Sequence[float],
    height_fn: Any,
    *,
    upstream_m: float = 220.0,
    downstream_m: float = 280.0,
    step_m: float = 5.0,
    natural_reaches: bool = False,
) -> dict[str, Any]:
    """Extend a downstream-ordered inner creek path smoothly into the surrounding terrain.

    Preserves every inner point, width, shoulder, and water height verbatim. Exterior
    extensions are C1-continuous at both ends and maintain a never-rising downstream water line.
    """
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    in_pts = [(float(p[0]), float(p[1])) for p in creek_path["points_m"]]
    in_tans = [(float(t[0]), float(t[1])) for t in creek_path["tangents"]]
    in_hws = [float(v) for v in creek_path["half_widths_m"]]
    in_sh = [float(v) for v in (creek_path.get("shoulders_m") or [ws.bank_shoulder_m] * len(in_pts))]
    in_wz = [float(z) for z in water_z_samples_m]
    if len(in_pts) < 2 or len(in_wz) != len(in_pts):
        raise ValueError("extend_creek_path requires matching inner creek points and water heights.")

    def _march(origin: tuple[float, float], direction: tuple[float, float],
               reach_m: float, phase: float) -> list[tuple[float, float]]:
        dx, dy = direction
        mag = max(1e-9, math.hypot(dx, dy))
        tx, ty = dx / mag, dy / mag
        nx, ny = -ty, tx
        steps = max(1, int(round(reach_m / max(1.0, step_m))))
        pts: list[tuple[float, float]] = []
        for k in range(1, steps + 1):
            s = reach_m * (k / steps)
            ramp = _smoothstep(0.0, 75.0, s)
            lat = ramp * (14.0 * math.sin(s / 55.0 + phase) + 8.0 * math.sin(s / 115.0 + phase * 1.7))
            if natural_reaches:
                # Broad bends leave enough turning radius for the buried ribbon edges.
                lat += ramp * (11*math.sin(s/30 + phase*.73) + 3*math.sin(s/19 + phase))
            pts.append((round(origin[0] + tx * s + nx * lat, 4),
                        round(origin[1] + ty * s + ny * lat, 4)))
        return pts

    # Upstream marches backward from index 0, then reverses so the combined path stays downstream-ordered.
    up_raw = _march(in_pts[0], (-in_tans[0][0], -in_tans[0][1]), upstream_m, ws.seed * 0.13 + 0.7)
    dn_raw = _march(in_pts[-1], in_tans[-1], downstream_m, ws.seed * 0.19 + 2.1)

    def _bank_lowest(p: tuple[float, float], prev: tuple[float, float], hw: float) -> float:
        dx, dy = p[0] - prev[0], p[1] - prev[1]
        mag = max(1e-9, math.hypot(dx, dy))
        nx, ny = -dy / mag, dx / mag
        reach = hw + ws.bank_shoulder_m
        return min(
            float(height_fn(p[0], p[1])),
            float(height_fn(p[0] + nx * reach, p[1] + ny * reach)),
            float(height_fn(p[0] - nx * reach, p[1] - ny * reach)),
        )

    def widths(count, reach, base, downstream):
        if not natural_reaches:
            return [base] * count
        values = []
        for k in range(1, count+1):
            s = reach*k/count
            phase = ws.seed*.17 + (1.9 if downstream else 0.)
            variation = .11 + .21*math.sin(s/17+phase) + .09*math.sin(s/8+phase)
            # A narrow spring upstream and a gradually widening receiving pool downstream.
            tip = _smoothstep(.86, 1., s/reach)
            factor = 1 + _smoothstep(0., 45., s)*variation
            values.append(round(base*(factor*(1-tip) + (3.1 if downstream else .92)*tip), 4))
        return values

    up_width = widths(len(up_raw), upstream_m, in_hws[0], False)
    dn_width = widths(len(dn_raw), downstream_m, in_hws[-1], True)
    up_wz_rev: list[float] = []
    prev_z = in_wz[0]
    prev_p = in_pts[0]
    for p, width in zip(up_raw, up_width):
        ds = math.hypot(p[0] - prev_p[0], p[1] - prev_p[1])
        lowest_z = _bank_lowest(p, prev_p, width)
        target = lowest_z - ws.water_surface_offset_m
        # Going upstream, water height stays >= prev_z with a gentle grade cap.
        z = max(prev_z + 0.003 * ds, min(prev_z + 0.022 * ds, target))
        up_wz_rev.append(round(z, 4))
        prev_z, prev_p = z, p

    dn_wz: list[float] = []
    prev_z = in_wz[-1]
    prev_p = in_pts[-1]
    for p, width in zip(dn_raw, dn_width):
        ds = math.hypot(p[0] - prev_p[0], p[1] - prev_p[1])
        lowest_z = _bank_lowest(p, prev_p, width)
        target = lowest_z - ws.water_surface_offset_m
        # Going downstream, water height never rises above prev_z.
        z = min(prev_z - 0.003 * ds, max(prev_z - 0.025 * ds, target))
        dn_wz.append(round(z, 4))
        prev_z, prev_p = z, p

    up_pts = up_raw[::-1]
    up_wz = up_wz_rev[::-1]
    all_pts = up_pts + [(round(p[0], 4), round(p[1], 4)) for p in in_pts] + dn_raw
    all_wz = up_wz + [round(z, 4) for z in in_wz] + dn_wz

    all_hws = up_width[::-1] + in_hws + dn_width

    # Leave enough shoulder for the coarser outer triangles to bury the ribbon.
    up_sh = [round(min(14.0, max(4.0, ws.bank_shoulder_m, (float(height_fn(p[0], p[1])) - z) / ws.bank_slope)), 4)
             for p, z in zip(up_pts, up_wz)]
    dn_sh = [round(min(14.0, max(4.0, ws.bank_shoulder_m, (float(height_fn(p[0], p[1])) - z) / ws.bank_slope)), 4)
             for p, z in zip(dn_raw, dn_wz)]
    all_sh = up_sh + [round(v, 4) for v in in_sh] + dn_sh

    n = len(all_pts)
    tangents: list[tuple[float, float]] = []
    normals: list[tuple[float, float]] = []
    arc_lengths: list[float] = [0.0]
    for i in range(n):
        if i > 0:
            arc_lengths.append(round(arc_lengths[-1] + math.hypot(
                all_pts[i][0] - all_pts[i - 1][0], all_pts[i][1] - all_pts[i - 1][1]), 4))
        p0 = all_pts[max(0, i - 1)]
        p1 = all_pts[min(n - 1, i + 1)]
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        mag = max(1e-9, math.hypot(dx, dy))
        tx, ty = dx / mag, dy / mag
        tangents.append((round(tx, 5), round(ty, 5)))
        normals.append((round(-ty, 5), round(tx, 5)))

    extended_path = {
        "active": True,
        "extended": True,
        **({"natural_reaches": True} if natural_reaches else {}),
        "rounded_ends": True,
        "kind": ws.kind,
        "points_m": all_pts,
        "tangents": tangents,
        "normals": normals,
        "half_widths_m": all_hws,
        "shoulders_m": all_sh,
        "arc_lengths_m": arc_lengths,
        "tile_half_m": None,
        "upstream_count": len(up_pts),
        "downstream_count": len(dn_raw),
        "spec": ws.to_dict(),
    }
    return {
        "creek_path": extended_path,
        "water_z_samples_m": all_wz,
        "upstream_count": len(up_pts),
        "downstream_count": len(dn_raw),
    }


def point_to_creek_distance(
    x_m: float,
    y_m: float,
    centerline_m: Sequence[Sequence[float]],
) -> tuple[float, int, float]:
    """Exact 2D distance (metres) from ``(x_m, y_m)`` to a creek polyline.

    Returns ``(distance_m, segment_index, segment_t)``.
    """
    n = len(centerline_m)
    if n == 0:
        return (9999.0, 0, 0.0)
    if n == 1:
        return (math.hypot(x_m - centerline_m[0][0], y_m - centerline_m[0][1]), 0, 0.0)
    best_d2 = 1.0e18
    best_i = 0
    best_t = 0.0
    for i in range(n - 1):
        ax, ay = centerline_m[i][0], centerline_m[i][1]
        bx, by = centerline_m[i + 1][0], centerline_m[i + 1][1]
        dx = bx - ax
        dy = by - ay
        len_sq = dx * dx + dy * dy
        if len_sq <= 1e-12:
            t = 0.0
            px, py = ax, ay
        else:
            t = max(0.0, min(1.0, ((x_m - ax) * dx + (y_m - ay) * dy) / len_sq))
            px = ax + t * dx
            py = ay + t * dy
        d2 = (x_m - px) ** 2 + (y_m - py) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_i = i
            best_t = t
    return (math.sqrt(best_d2), best_i, best_t)


def _sample_grid_bilinear(
    xs: Sequence[float],
    ys: Sequence[float],
    z_grid: Any,
    x_m: float,
    y_m: float,
    *,
    ys_is_blender: bool,
) -> float:
    """Bilinear sample on a 2D height grid (works on both Python lists and NumPy arrays)."""
    ny = len(ys)
    nx = len(xs)
    x0, x1 = float(xs[0]), float(xs[-1])
    fx = (x_m - x0) / max(1e-9, (x1 - x0)) * (nx - 1)
    fx = max(0.0, min(float(nx - 1), fx))
    ix0 = int(math.floor(fx))
    ix1 = min(nx - 1, ix0 + 1)
    tx = fx - ix0

    y_lookup = -y_m if ys_is_blender else y_m
    y0, y1 = float(ys[0]), float(ys[-1])
    fy = (y_lookup - y0) / (y1 - y0) * (ny - 1) if abs(y1 - y0) > 1e-9 else 0.0
    fy = max(0.0, min(float(ny - 1), fy))
    iy0 = int(math.floor(fy))
    iy1 = min(ny - 1, iy0 + 1)
    ty = fy - iy0

    z00 = float(z_grid[iy0][ix0])
    z10 = float(z_grid[iy0][ix1])
    z01 = float(z_grid[iy1][ix0])
    z11 = float(z_grid[iy1][ix1])
    return (z00 * (1.0 - tx) + z10 * tx) * (1.0 - ty) + (z01 * (1.0 - tx) + z11 * tx) * ty


def _running_min(values: Sequence[float]) -> list[float]:
    out: list[float] = []
    for v in values:
        out.append(v if not out else min(out[-1], v))
    return out


def reverse_creek_path(creek_path: dict[str, Any]) -> dict[str, Any]:
    """The same creek flowing the other way."""
    total = creek_path["arc_lengths_m"][-1]
    out = dict(creek_path)
    for key in ("points_m", "half_widths_m"):
        out[key] = list(creek_path[key])[::-1]
    for key in ("tangents", "normals"):
        out[key] = [(-v[0], -v[1]) for v in creek_path[key]][::-1]
    out["arc_lengths_m"] = [round(total - v, 4) for v in creek_path["arc_lengths_m"][::-1]]
    return out


def downhill_water_profile(targets: Sequence[float]) -> tuple[list[float], bool]:
    """Highest never-rising water line at or below ``targets``, in whichever direction needs less digging.

    Returns ``(profile, reversed)``. ``profile`` is already in flow order.
    """
    forward, backward = list(targets), list(targets)[::-1]
    options = []
    for flipped, values in ((False, forward), (True, backward)):
        low = _running_min(values)
        options.append((sum(v - w for v, w in zip(values, low)), flipped, low))
    _, flipped, low = min(options)
    smooth = list(low)
    for _ in range(4):
        smooth = [smooth[0]] + [0.25 * smooth[i - 1] + 0.5 * smooth[i] + 0.25 * smooth[i + 1]
                                for i in range(1, len(smooth) - 1)] + [smooth[-1]]
    # The minimum of two never-rising lines never rises either.
    return [min(a, b) for a, b in zip(smooth, low)], flipped


def carve_creek_into_heightfield(
    xs: Sequence[float],
    ys: Sequence[float],
    z_grid: Any,
    spec: WaterSpec | dict[str, Any],
    creek_path: dict[str, Any],
    *,
    ys_is_blender: bool | None = None,
) -> dict[str, Any]:
    """Carve a shallow natural streambed into a heightfield and compute a ``water_proximity`` mask.

    Works on both pure-Python 2D lists (stdlib-only) and 2D NumPy arrays (auto-detected).
    ``ys_is_blender`` defaults to ``True`` when ``ys[0] > ys[-1]`` (native heightfield convention).
    """
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    pts = creek_path.get("points_m") or []
    hws = creek_path.get("half_widths_m") or [ws.half_width_m] * len(pts)
    if ys_is_blender is None:
        ys_is_blender = len(ys) >= 2 and float(ys[0]) > float(ys[-1])

    is_numpy = hasattr(z_grid, "dtype") and hasattr(z_grid, "shape")
    if not ws.is_active or len(pts) < 2:
        if is_numpy:
            import numpy as np
            return {"z": z_grid.copy(), "water_proximity": np.zeros_like(z_grid, dtype=np.float64),
                    "water_z_samples_m": [], "mean_water_z_m": None, "creek_path": creek_path,
                    "max_cut_m": 0.0, "cut_exceeded": False}
        zeros = [[0.0 for _ in row] for row in z_grid]
        return {"z": [list(row) for row in z_grid], "water_proximity": zeros,
                "water_z_samples_m": [], "mean_water_z_m": None, "creek_path": creek_path,
                "max_cut_m": 0.0, "cut_exceeded": False}

    def ground(x_m: float, y_m: float) -> float:
        return _sample_grid_bilinear(xs, ys, z_grid, x_m, y_m, ys_is_blender=ys_is_blender)

    # The water must sit below the lowest ground at the centre and both banks, between samples too.
    shoulder = ws.bank_shoulder_m
    normals = creek_path["normals"]
    centre = [ground(px, py) for px, py in pts]
    lowest = []
    for i, (px, py) in enumerate(pts):
        found = []
        for j in {max(0, i - 1), i, min(len(pts) - 1, i + 1)}:
            qx, qy = (px + pts[j][0]) * 0.5, (py + pts[j][1]) * 0.5
            for lat in (-(hws[i] + shoulder), 0.0, hws[i] + shoulder):
                found.append(ground(qx + normals[i][0] * lat, qy + normals[i][1] * lat))
        lowest.append(min(found))
    water_z_samples, flipped = downhill_water_profile([h - ws.water_surface_offset_m for h in lowest])
    if flipped:
        creek_path = reverse_creek_path(creek_path)
        pts, hws, centre = creek_path["points_m"], creek_path["half_widths_m"], centre[::-1]
    column = max(0.15, ws.depth_m - ws.water_surface_offset_m)
    bed_z_samples = [wz - column for wz in water_z_samples]
    # A deeper cut needs a wider bank, or the sides turn into cliffs.
    shoulders = [min(12.0, max(shoulder, (h - wz) / ws.bank_slope)) for h, wz in zip(centre, water_z_samples)]
    creek_path = dict(creek_path, shoulders_m=[round(v, 4) for v in shoulders])
    max_cut = round(max(h - bed for h, bed in zip(centre, bed_z_samples)), 4)
    extras = {"creek_path": creek_path, "max_cut_m": max_cut, "cut_exceeded": max_cut > ws.max_cut_m}
    wet_margin = max(0.8, ws.wet_band_m * 1.4)

    if is_numpy:
        import numpy as np
        z_arr = np.asarray(z_grid, dtype=np.float64).copy()
        xs_arr = np.asarray(xs, dtype=np.float64)
        ys_ue = -np.asarray(ys, dtype=np.float64) if ys_is_blender else np.asarray(ys, dtype=np.float64)
        gx, gy = np.meshgrid(xs_arr, ys_ue)
        best_d2 = np.full(gx.shape, 1.0e12, dtype=np.float64)
        best_hw = np.full(gx.shape, ws.half_width_m, dtype=np.float64)
        best_bed = np.full(gx.shape, bed_z_samples[0], dtype=np.float64)
        best_wz = np.full(gx.shape, water_z_samples[0], dtype=np.float64)
        best_sh = np.full(gx.shape, shoulders[0], dtype=np.float64)

        for i in range(len(pts) - 1):
            ax, ay = float(pts[i][0]), float(pts[i][1])
            bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
            dx, dy = bx - ax, by - ay
            len_sq = dx * dx + dy * dy
            if len_sq <= 1e-12:
                t = np.zeros_like(gx)
                px, py = ax, ay
            else:
                t = np.clip(((gx - ax) * dx + (gy - ay) * dy) / len_sq, 0.0, 1.0)
                px = ax + t * dx
                py = ay + t * dy
            d2 = (gx - px) ** 2 + (gy - py) ** 2
            closer = d2 < best_d2
            if np.any(closer):
                best_d2 = np.where(closer, d2, best_d2)
                best_hw = np.where(closer, hws[i] + (hws[i + 1] - hws[i]) * t, best_hw)
                best_bed = np.where(closer, bed_z_samples[i] + (bed_z_samples[i + 1] - bed_z_samples[i]) * t, best_bed)
                best_wz = np.where(closer, water_z_samples[i] + (water_z_samples[i + 1] - water_z_samples[i]) * t, best_wz)
                best_sh = np.where(closer, shoulders[i] + (shoulders[i + 1] - shoulders[i]) * t, best_sh)

        dist = np.sqrt(best_d2)
        # Flat-bottomed U-trough inside channel so the carved streambed reads clearly below the banks
        inner_t = np.clip(dist / np.maximum(best_hw, 0.2), 0.0, 1.0)
        channel_z = best_bed + (best_wz - best_bed) * (inner_t ** 4) * 0.45
        outer_t = np.clip((dist - best_hw) / np.maximum(best_sh, 0.2), 0.0, 1.0)
        blend = outer_t * outer_t * (3.0 - 2.0 * outer_t)
        carved_target = np.where(dist <= best_hw, channel_z, channel_z * (1.0 - blend) + z_arr * blend)
        # Only carve downward (never raise terrain above bank except smoothly blending back)
        carved_z = np.minimum(z_arr, carved_target)

        # Wet-shoreline proximity mask: 1.0 in bed/waterline, smooth ragged taper up to wet_band_m above water
        dz_above = np.maximum(0.0, carved_z - best_wz)
        h_wet = np.clip(1.0 - dz_above / max(ws.wet_band_m, 0.2), 0.0, 1.0)
        lat_wet = np.clip(1.0 - np.maximum(0.0, dist - best_hw) / (best_sh + wet_margin), 0.0, 1.0)
        # Deterministic ragged breakup using trigonometric multi-frequency modulation
        rag = 0.5 + 0.30 * np.sin(gx * 0.43 + gy * 0.37 + ws.seed) + 0.20 * np.cos(gx * 0.91 - gy * 0.83 + ws.seed * 0.5)
        wet_prox = np.clip(np.where(dist <= best_hw, 1.0, h_wet * lat_wet * (0.78 + 0.44 * rag)), 0.0, 1.0)

        mean_wz = float(sum(water_z_samples) / len(water_z_samples))
        return {
            "z": carved_z,
            "water_proximity": wet_prox,
            "water_z_samples_m": [round(v, 4) for v in water_z_samples],
            "mean_water_z_m": round(mean_wz, 4),
            **extras,
        }

    # Pure-Python stdlib path (for offline tests without NumPy)
    ny = len(ys)
    nx = len(xs)
    carved_rows: list[list[float]] = []
    wet_rows: list[list[float]] = []
    for r in range(ny):
        y_ue = -float(ys[r]) if ys_is_blender else float(ys[r])
        c_row: list[float] = []
        w_row: list[float] = []
        for c in range(nx):
            x_ue = float(xs[c])
            z0 = float(z_grid[r][c])
            dist, seg_i, seg_t = point_to_creek_distance(x_ue, y_ue, pts)
            hw = hws[seg_i] + (hws[seg_i + 1] - hws[seg_i]) * seg_t
            bed_z = bed_z_samples[seg_i] + (bed_z_samples[seg_i + 1] - bed_z_samples[seg_i]) * seg_t
            wz = water_z_samples[seg_i] + (water_z_samples[seg_i + 1] - water_z_samples[seg_i]) * seg_t

            reach = shoulders[seg_i] + (shoulders[seg_i + 1] - shoulders[seg_i]) * seg_t
            inner_t = min(1.0, dist / max(hw, 0.2))
            channel_z = bed_z + (wz - bed_z) * (inner_t ** 4) * 0.45
            if dist <= hw:
                target = channel_z
            else:
                blend = _smoothstep(hw, hw + reach, dist)
                target = channel_z * (1.0 - blend) + z0 * blend
            z_carved = min(z0, target)
            c_row.append(z_carved)

            if dist <= hw:
                wet = 1.0
            else:
                dz_above = max(0.0, z_carved - wz)
                h_wet = max(0.0, min(1.0, 1.0 - dz_above / max(ws.wet_band_m, 0.2)))
                lat_wet = max(0.0, min(1.0, 1.0 - (dist - hw) / (reach + wet_margin)))
                rag = _hash_noise_2d(x_ue * 0.35, y_ue * 0.35, ws.seed)
                wet = max(0.0, min(1.0, h_wet * lat_wet * (0.78 + 0.44 * rag)))
            w_row.append(wet)
        carved_rows.append(c_row)
        wet_rows.append(w_row)

    mean_wz = sum(water_z_samples) / len(water_z_samples)
    return {
        "z": carved_rows,
        "water_proximity": wet_rows,
        "water_z_samples_m": [round(v, 4) for v in water_z_samples],
        "mean_water_z_m": round(mean_wz, 4),
        **extras,
    }


def creek_pcg_boxes(
    creek_path: dict[str, Any],
    spec: WaterSpec | dict[str, Any],
    centre_cm: tuple[float, float] = (0.0, 0.0),
) -> dict[str, list[tuple[float, float, float, float, float]]]:
    """Convert a creek path into oriented PCG XY boxes ``(x, y, half_len, half_w, yaw_deg)`` in cm.

    - ``water_channel``: hard underwater exclusion boxes covering the wet channel + 35 cm margin.
    - ``water_bank``: riparian clustering boxes along both banks in ``spec.bank_margin_m`` (1.0–3.5 m).
    """
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    pts = creek_path.get("points_m") or []
    hws = creek_path.get("half_widths_m") or [ws.half_width_m] * len(pts)
    if not ws.is_active or len(pts) < 2:
        return {"water_channel": [], "water_bank": []}

    cx, cy = float(centre_cm[0]), float(centre_cm[1])
    margin_lo, margin_hi = ws.bank_margin_m
    bank_mid_m = 0.5 * (margin_lo + margin_hi)
    bank_half_w_cm = max(40.0, 0.5 * (margin_hi - margin_lo) * 100.0)

    channel_boxes: list[tuple[float, float, float, float, float]] = []
    bank_boxes: list[tuple[float, float, float, float, float]] = []

    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        dx, dy = bx - ax, by - ay
        seg_len_m = math.hypot(dx, dy)
        if seg_len_m < 1e-4:
            continue
        mid_x_cm = cx + 50.0 * (ax + bx)
        mid_y_cm = cy + 50.0 * (ay + by)
        yaw_deg = math.degrees(math.atan2(dy, dx))
        hw_m = 0.5 * (hws[i] + hws[i + 1])
        half_len_cm = seg_len_m * 50.0 + 35.0
        half_w_cm = hw_m * 100.0 + 35.0
        channel_boxes.append((round(mid_x_cm, 2), round(mid_y_cm, 2),
                              round(half_len_cm, 2), round(half_w_cm, 2), round(yaw_deg, 2)))

        # Left and right riparian bank strips
        nx, ny = -dy / seg_len_m, dx / seg_len_m
        offset_cm = (hw_m + bank_mid_m) * 100.0
        for side in (-1.0, 1.0):
            bx_cm = mid_x_cm + side * nx * offset_cm
            by_cm = mid_y_cm + side * ny * offset_cm
            bank_boxes.append((round(bx_cm, 2), round(by_cm, 2),
                               round(half_len_cm, 2), round(bank_half_w_cm, 2), round(yaw_deg, 2)))

    return {"water_channel": channel_boxes, "water_bank": bank_boxes}


def plan_riparian_boulders(
    creek_path: dict[str, Any],
    spec: WaterSpec | dict[str, Any],
    boulder_meshes: Sequence[str],
    heights: Any,
    seed: int,
    *,
    centre_cm: tuple[float, float] = (0.0, 0.0),
    count: int = 16,
    avoid_cm: Sequence[tuple[float, float, float]] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Deterministically place mossy boulders partially seated along the creek's wet banks."""
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    pts = creek_path.get("points_m") or []
    normals = creek_path.get("normals") or []
    hws = creek_path.get("half_widths_m") or [ws.half_width_m] * len(pts)
    if not ws.is_active or len(pts) < 4 or not boulder_meshes:
        return {}

    cx, cy = float(centre_cm[0]), float(centre_cm[1])
    rng = random.Random(int(seed) + 4109)
    placed: dict[str, list[dict[str, Any]]] = {}
    chosen_xy: list[tuple[float, float]] = []

    # Sample evenly across the central 70% of the creek (visible from wide_establishing and stream_bank)
    lo_idx = max(2, int(len(pts) * 0.16))
    hi_idx = min(len(pts) - 3, int(len(pts) * 0.84))
    span = max(1, hi_idx - lo_idx)

    for k in range(count):
        idx = lo_idx + int((k + rng.uniform(0.15, 0.85)) * span / max(1, count))
        idx = max(lo_idx, min(hi_idx, idx))
        px, py = pts[idx]
        nx, ny = normals[idx]
        hw = hws[idx]
        side = -1.0 if (k % 2 == 0) else 1.0
        # Partially seated right along the waterline edge (0.85..1.45 * hw + 0.2..1.6 m)
        lat_m = hw * rng.uniform(0.88, 1.18) + rng.uniform(0.15, 1.55)
        wx = cx + (px + side * nx * lat_m) * 100.0
        wy = cy + (py + side * ny * lat_m) * 100.0

        # Skip if too close to camera origins or previously placed bank boulders
        if any(math.hypot(wx - ax, wy - ay) < r for ax, ay, r in avoid_cm):
            continue
        if any(math.hypot(wx - ox, wy - oy) < 260.0 for ox, oy in chosen_xy):
            continue
        chosen_xy.append((wx, wy))

        z = float(heights(wx, wy)) if callable(heights) else 0.0
        scale = round(rng.uniform(0.65, 1.15), 3)
        yaw = rng.uniform(0.0, math.tau)
        mesh = boulder_meshes[k % len(boulder_meshes)]
        placed.setdefault(mesh, []).append({
            "at": (round(wx, 2), round(wy, 2), round(z - 14.0 * scale, 2)),
            "scale": scale,
            "x": (round(math.cos(yaw), 5), round(math.sin(yaw), 5), 0.0),
            "z": (0.0, 0.0, 1.0),
        })
    return placed


def stream_bank_camera(
    creek_path: dict[str, Any],
    spec: WaterSpec | dict[str, Any],
) -> dict[str, Any]:
    """Deterministic 6th canonical camera: 38 mm eye-level framing along a creek bend."""
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    pts = creek_path.get("points_m") or []
    normals = creek_path.get("normals") or []
    hws = creek_path.get("half_widths_m") or [ws.half_width_m] * len(pts)
    if len(pts) < 10:
        return {
            "id": "stream_bank",
            "position_m": [-22.0, -20.0, 1.35],
            "look_at_m": [-4.0, -24.0, 0.35],
            "focal_length_mm": 38,
            "sensor_width_mm": 36,
            "roll_deg": 0,
        }

    # Stand just upstream of where the creek passes closest to the clearing and look about 16 m downstream.
    ahead = max(4, int(len(pts) * 0.06))
    closest = min(range(len(pts)), key=lambda i: math.hypot(*pts[i]))
    idx = max(0, min(len(pts) - 2 - ahead, closest - ahead // 2))
    look_idx = idx + ahead
    px, py = pts[idx]
    nx, ny = normals[idx]
    # Choose the side facing the clearing centre (0, 0)
    side = 1.0 if ((px + nx) ** 2 + (py + ny) ** 2) < ((px - nx) ** 2 + (py - ny) ** 2) else -1.0
    bank_offset = hws[idx] + 2.4
    cam_x = round(px + side * nx * bank_offset, 2)
    cam_y = round(py + side * ny * bank_offset, 2)
    tx, ty = pts[look_idx]
    return {
        "id": "stream_bank",
        "position_m": [cam_x, cam_y, 1.35],
        "look_at_m": [round(tx, 2), round(ty, 2), 0.35],
        "focal_length_mm": 38,
        "sensor_width_mm": 36,
        "roll_deg": 0,
    }


def creek_view_boxes(
    creek_path: dict[str, Any],
    view_cm: Sequence[float],
    look_cm: Sequence[float],
    focal_mm: float,
    centre_cm: Sequence[float] = (0.0, 0.0),
    *,
    max_distance_cm: float = 9000.0,
    half_width_cm: float = 450.0,
) -> list[tuple[float, float, float, float, float]]:
    """Exclusion boxes (cx, cy, half length, half width, yaw) from a camera to the creek it frames."""
    vx, vy = float(view_cm[0]), float(view_cm[1])
    heading = math.atan2(float(look_cm[1]) - vy, float(look_cm[0]) - vx)
    half_fov = math.atan(18.0 / float(focal_mm)) - math.radians(3.0)
    boxes: list[tuple[float, float, float, float, float]] = []
    last: tuple[float, float] | None = None
    for px, py in creek_path.get("points_m") or ():
        x = float(centre_cm[0]) + px * 100.0
        y = float(centre_cm[1]) + py * 100.0
        dist = math.hypot(x - vx, y - vy)
        yaw = math.atan2(y - vy, x - vx)
        off = math.atan2(math.sin(yaw - heading), math.cos(yaw - heading))
        if dist > max_distance_cm or abs(off) > half_fov:
            continue
        if last and math.hypot(x - last[0], y - last[1]) < 400.0:
            continue
        last = (x, y)
        boxes.append(((vx + x) / 2, (vy + y) / 2, dist / 2, half_width_cm, math.degrees(yaw)))
    return boxes


def water_material_params(
    spec: WaterSpec | dict[str, Any],
    creek_path: dict[str, Any] | None = None,
    *,
    water_z_cm: float | None = None,
) -> dict[str, Any]:
    """Compute Single Layer Water MI parameters and wet-shoreline ground/rock shader parameters."""
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    tangents = (creek_path or {}).get("tangents") or []
    if tangents:
        mid = tangents[len(tangents) // 2]
        flow_x, flow_y = float(mid[0]), float(mid[1])
    else:
        rad = math.radians(ws.angle_deg)
        flow_x, flow_y = math.cos(rad), math.sin(rad)

    water_scalars = {
        "Opacity": round(0.55 + 0.45 * ws.turbidity, 4),
        "OpticalDensity": round(1.15 + 0.65 * ws.turbidity, 4),
        "Roughness": 0.055,
        "RippleStrength": 0.045,
        "FlowDirX": round(flow_x, 4),
        "FlowDirY": round(flow_y, 4),
        "FlowSpeed": round(ws.flow_speed_cm_s, 3),
        # A thin fleck at the edges only: a wider collar reaches the bed of a shallow creek.
        "FoamStrength": 0.07,
        "FoamDepthCm": 6.0,
        "FoamRadiusCm": 14.0,
    }
    ground_scalars = {
        "ShorelineWetness": 0.90,
        "WetDarkenFactor": 0.42,
        "WetRoughness": 0.20,
    }
    rock_scalars = {
        "WetBandCm": round(ws.wet_band_m * 100.0, 2),
        "WaterLevelZ": round(float(water_z_cm), 2) if water_z_cm is not None else -100000.0,
    }
    return {
        "water_color": list(ws.water_tint),
        "water_absorption": list(STREAM_ABSORPTION_PER_CM if ws.kind == "stream" else ABSORPTION_PER_CM),
        "water_scalars": water_scalars,
        "ground_scalars": ground_scalars,
        "rock_scalars": rock_scalars,
    }


def evaluate_water_integrity(
    instances: Sequence[tuple[str, float, float, float]],
    creek_path: dict[str, Any],
    spec: WaterSpec | dict[str, Any],
    water_z_samples_cm: Sequence[float],
    *,
    centre_cm: tuple[float, float] = (0.0, 0.0),
    z_tolerance_cm: float = 5.0,
) -> dict[str, Any]:
    """Check terrestrial foliage/tree/litter instances against the creek channel & water surface.

    ``instances`` is a sequence of ``(slot, x_cm, y_cm, z_cm)``.
    Returns counts by slot plus ``hard_fail_total`` (underwater trees/shrubs/grass/ferns/deadwood)
    and ``minor_litter_total`` (underwater stray leaf/litter pieces).
    """
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    pts = creek_path.get("points_m") or []
    hws = creek_path.get("half_widths_m") or [ws.half_width_m] * len(pts)
    if not ws.is_active or len(pts) < 2 or not water_z_samples_cm:
        return {
            "water_active": False,
            "checked_instances": 0,
            "underwater_counts": {},
            "hard_fail_total": 0,
            "minor_litter_total": 0,
        }

    cx, cy = float(centre_cm[0]), float(centre_cm[1])
    counts: dict[str, int] = {slot: 0 for slot in TERRESTRIAL_WATER_EXCLUDE_SLOTS}
    checked = 0
    for slot, x_cm, y_cm, z_cm in instances:
        if slot not in counts:
            continue
        checked += 1
        x_m = (float(x_cm) - cx) / 100.0
        y_m = (float(y_cm) - cy) / 100.0
        dist_m, seg_i, seg_t = point_to_creek_distance(x_m, y_m, pts)
        hw_m = hws[seg_i] + (hws[seg_i + 1] - hws[seg_i]) * seg_t
        if dist_m < hw_m:
            i1 = min(len(water_z_samples_cm) - 1, seg_i + 1)
            local_wz = water_z_samples_cm[seg_i] + (water_z_samples_cm[i1] - water_z_samples_cm[seg_i]) * seg_t
            if float(z_cm) < local_wz + z_tolerance_cm:
                counts[slot] += 1

    hard_fail = sum(counts[s] for s in UNDERWATER_HARD_FAIL_SLOTS)
    minor_litter = sum(counts[s] for s in UNDERWATER_WARN_SLOTS)
    return {
        "water_active": True,
        "checked_instances": checked,
        "underwater_counts": {k: v for k, v in counts.items() if v > 0},
        "hard_fail_total": hard_fail,
        "minor_litter_total": minor_litter,
    }


RIBBON_ACROSS = (-1.0, -0.5, 0.0, 0.5, 1.0)


def _ribbon_half_widths(creek_path: dict[str, Any], ws: Any) -> list[float]:
    """Out to where each bank is back at natural height, so the mesh edges are buried."""
    hws = creek_path["half_widths_m"]
    shoulders = creek_path.get("shoulders_m") or [ws.bank_shoulder_m] * len(hws)
    return [hw + sh for hw, sh in zip(hws, shoulders)]


def ribbon_mesh_data(creek_path: dict[str, Any], spec: Any, water_z_cm: Sequence[float]) -> dict[str, list]:
    """One continuous water surface. XY in cm from the tile centre, Z in world cm, triangles facing up."""
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    pts, normals = creek_path["points_m"], creek_path["normals"]
    if len(water_z_cm) != len(pts):
        raise ValueError(f"Expected {len(pts)} water heights, got {len(water_z_cm)}.")
    vertices, uvs, triangles = [], [], []
    # The path runs past the tile border so the channel exits cleanly; the water stops at the border.
    limit = float(creek_path.get("tile_half_m") or math.inf) * 100.0
    clipped: set[int] = set()
    rows = list(zip(pts, normals, _ribbon_half_widths(creek_path, ws), water_z_cm, creek_path["arc_lengths_m"]))
    if creek_path.get("rounded_ends"):
        # Continue flat water over each rounded excavation until the transverse
        # mesh edge is under the bank. The hydrology samples stay unchanged.
        for index, direction in ((0, -1), (-1, 1)):
            (px, py), (nx, ny), half, z, along = rows[index]
            run = direction * half
            cap = ((px + ny * run, py - nx * run), (nx, ny), half, z, along + run)
            rows.insert(0 if direction < 0 else len(rows), cap)
    for (px, py), (nx, ny), half, z, along in rows:
        for t in RIBBON_ACROSS:
            x, y = (px + nx * half * t) * 100.0, (py + ny * half * t) * 100.0
            if max(abs(x), abs(y)) > limit:
                clipped.add(len(vertices))
                x, y = max(-limit, min(limit, x)), max(-limit, min(limit, y))
            vertices.append((x, y, float(z)))
            uvs.append((along / 4.0, half * t / 4.0))
    width = len(RIBBON_ACROSS)
    for row in range(len(rows) - 1):
        for col in range(width - 1):
            a, b = row * width + col, row * width + col + 1
            c, d = a + width, b + width
            # Seen from above in the editor. The other order is visible only from under the water.
            for tri in ((a, b, c), (b, d, c)):
                if clipped.intersection(tri):
                    (ax, ay, _), (bx, by, _), (cx, cy, _) = (vertices[i] for i in tri)
                    if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) > -1.0:
                        continue  # Flattened onto the border.
                triangles.append(tri)
    return {"vertices": vertices, "uvs": uvs, "triangles": triangles}


def terrain_error_cm(samples_m: Sequence[Sequence[float]], height_fn: Any,
                     centre_cm: tuple[float, float] = (0.0, 0.0)) -> float:
    """Worst difference between the built landscape and the pack's heightmap at ``[x_m, y_m, z_m]`` samples."""
    return max(abs(float(height_fn(centre_cm[0] + 100.0 * x, centre_cm[1] + 100.0 * y)) - 100.0 * z)
               for x, y, z in samples_m)


def exterior_water_guard(water):
    """Reject roots in the channel or under shallow water on a bank. Inputs in local UE cm."""
    path = water["extended_creek_path"]
    points, widths = path["points_m"], path["half_widths_m"]
    levels = water["extended_water_z_samples_cm"]
    cells = {}
    for i, (a, b) in enumerate(zip(points, points[1:])):
        radius = max(widths[j] + path["shoulders_m"][j] for j in (i, i+1)) + 0.5
        for x in range(math.floor((min(a[0], b[0])-radius)/8), math.floor((max(a[0], b[0])+radius)/8)+1):
            for y in range(math.floor((min(a[1], b[1])-radius)/8), math.floor((max(a[1], b[1])+radius)/8)+1):
                cells.setdefault((x, y), []).append((i, a, b, radius))

    def blocked(x, y, z):
        for i, a, b, radius in cells.get((x//800, y//800), ()):
            distance, _, t = point_to_creek_distance(x/100, y/100, (a, b))
            if distance <= radius:
                if distance <= max(widths[i], widths[i+1]) + 0.5:
                    return True
                if z < levels[i] + t * (levels[i+1]-levels[i]) + 12:
                    return True
        return False

    return blocked


def evaluate_exterior_ribbon(path, spec, water_z_cm, ground, half_tile_cm):
    """Check every exterior cross-section, segment midpoint and both transverse ends."""
    vertices = ribbon_mesh_data(path, spec, water_z_cm)["vertices"]
    width = len(RIBBON_ACROSS)
    rows = [vertices[i:i+width] for i in range(0, len(vertices), width)]
    checked = dry = floating = exposed = 0
    caps = bool(path.get("rounded_ends"))
    channel = rows[1:-1] if caps else rows

    def clearance(point):
        x, y, z = point
        return ground(x, y) - z

    def middle(a, b):
        return tuple((i+j)*0.5 for i, j in zip(a, b))

    sections = channel + [[middle(a, b) for a, b in zip(prev, cur)]
                          for prev, cur in zip(channel, channel[1:])]
    for row in sections:
        centre = row[width // 2]
        if max(abs(centre[0]), abs(centre[1])) <= half_tile_cm:
            continue
        checked += 1
        dry += clearance(centre) > -15.0
        floating += any(clearance(p) < -15.0 for p in (row[0], row[-1]))
    for end, neighbour in ((rows[0], rows[1]), (rows[-1], rows[-2])):
        samples = end + [middle(a, b) for a, b in zip(end, end[1:])]
        if caps:
            samples.extend(middle(end[i], neighbour[i]) for i in (0, -1))
        exposed += any(clearance(p) < 0 for p in samples)
    return {"checked": checked, "dry_bed": dry, "floating_edges": floating, "exposed_ends": exposed,
            "uphill_steps": sum(b > a + 0.5 for a, b in zip(water_z_cm, water_z_cm[1:]))}


def evaluate_stream_geometry(creek_path: dict[str, Any], spec: Any, water_z_cm: Sequence[float], height_fn: Any, *,
                             centre_cm: tuple[float, float] = (0.0, 0.0), half_tile_m: float = 124.0,
                             min_abs_m: float = 0.0, clamp_to_tile: bool = True,
                             tolerance_cm: float = 5.0) -> dict[str, int]:
    """Check the built terrain holds the water: bed below it, mesh edges buried, never flowing uphill."""
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    checked = dry = floating = 0
    for (px, py), (nx, ny), half, z in zip(creek_path["points_m"], creek_path["normals"],
                                           _ribbon_half_widths(creek_path, ws), water_z_cm):
        edge_dist = max(abs(px), abs(py))
        if edge_dist > half_tile_m or edge_dist < min_abs_m:
            continue

        def ground(lat: float) -> float:
            x, y = px + nx * lat, py + ny * lat
            if clamp_to_tile:
                x, y = (max(-half_tile_m, min(half_tile_m, v)) for v in (x, y))
            return float(height_fn(centre_cm[0] + 100.0 * x, centre_cm[1] + 100.0 * y))

        checked += 1
        dry += ground(0.0) > z - tolerance_cm
        floating += any(ground(side * half) < z - tolerance_cm for side in (-1.0, 1.0))
    uphill = sum(b > a + 0.5 for a, b in zip(water_z_cm, water_z_cm[1:]))
    return {"checked": checked, "dry_bed": dry, "floating_edges": floating, "uphill_steps": uphill}


# ---- Unreal side ----


def _import_waves(unreal: Any, source: Path) -> Any:
    path = f"{CONTENT_ROOT}/{TEXTURE_NAME}"
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(path):
        return eal.load_asset(path)
    if not source.is_file():
        raise RuntimeError(f"{source.name} is missing next to ue5_water.py. Re-export the pack.")
    task = unreal.AssetImportTask()
    for key, value in {"filename": str(source), "destination_path": CONTENT_ROOT, "destination_name": TEXTURE_NAME,
                       "automated": True, "replace_existing": True, "save": False}.items():
        task.set_editor_property(key, value)
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    tex = eal.load_asset(path)
    if tex is None:
        raise RuntimeError("Unreal could not import the water wave texture.")
    tex.set_editor_property("srgb", False)
    tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_NORMALMAP)
    eal.save_loaded_asset(tex, False)
    return tex


def build_material(unreal: Any, source_dir: Path, *, force: bool = False, exterior_slug=None) -> Any:
    """Keep the reference stream experiment separate from existing water masters."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    folder = f"{CONTENT_ROOT}/{exterior_slug}" if exterior_slug else CONTENT_ROOT
    name = "M_ReferenceBankWater" if exterior_slug else MATERIAL_NAME
    version = BANK_GRAPH_VERSION if exterior_slug else GRAPH_VERSION
    path = f"{folder}/{name}"
    waves = _import_waves(unreal, Path(source_dir) / TEXTURE_FILE)
    if eal.does_asset_exist(path):
        mat = eal.load_asset(path)
        if not force and eal.get_metadata_tag(mat, VERSION_TAG) == version:
            return mat
        mel.delete_all_material_expressions(mat)
    else:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.Material, unreal.MaterialFactoryNew())
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    # Set the shading model once its mandatory volume output is connected.

    def node(cls: str, x: int, y: int, **props: Any) -> Any:
        expr = mel.create_material_expression(mat, getattr(unreal, "MaterialExpression" + cls), x, y)
        for key, value in props.items():
            expr.set_editor_property(key, value)
        return expr

    def link(src: Any, dst: Any, pin: str, out: str = "") -> None:
        if not mel.connect_material_expressions(src, out, dst, pin):
            raise RuntimeError(f"Water material: could not connect {src.get_name()} -> {dst.get_name()}.{pin}")

    def op(cls: str, x: int, y: int, a: Any, b: Any) -> Any:
        expr = node(cls, x, y)
        link(a, expr, "A")
        link(b, expr, "B")
        return expr

    def const(value: float, x: int, y: int) -> Any:
        return node("Constant", x, y, r=float(value))

    def const3(rgb: tuple[float, float, float], x: int, y: int) -> Any:
        return node("Constant3Vector", x, y, constant=unreal.LinearColor(*rgb, 0.0))

    def output(src: Any, prop: str) -> None:
        if not mel.connect_material_property(src, "", getattr(unreal.MaterialProperty, prop)):
            raise RuntimeError(f"Water material: could not connect {prop}")

    color = node("VectorParameter", -900, -700, parameter_name="Water Color",
                 default_value=unreal.LinearColor(0.006, 0.026, 0.030, 1.0))
    murk = node("ScalarParameter", -900, -450, parameter_name="Opacity", default_value=0.92)
    rough = node("ScalarParameter", -900, -100, parameter_name="Roughness", default_value=0.07)
    ripple = node("ScalarParameter", -900, 100, parameter_name="RippleStrength", default_value=0.14)
    flow_x = node("ScalarParameter", -2250, 120, parameter_name="FlowDirX", default_value=0.0)
    flow_y = node("ScalarParameter", -2250, 200, parameter_name="FlowDirY", default_value=1.0)
    flow_speed = node("ScalarParameter", -2100, 240, parameter_name="FlowSpeed", default_value=DEFAULT_FLOW_SPEED_CM_S)
    foam_strength = node("ScalarParameter", -900, -200, parameter_name="FoamStrength", default_value=DEFAULT_FOAM_STRENGTH)
    foam_depth = node("ScalarParameter", -1250, -160, parameter_name="FoamDepthCm", default_value=DEFAULT_FOAM_DEPTH_CM)
    foam_radius = node("ScalarParameter", -1250, -80, parameter_name="FoamRadiusCm", default_value=DEFAULT_ROCK_FOAM_RADIUS_CM)

    # Volume: what the water does to light on the way to the bottom and back.
    # Scale both coefficients together so deeper water hides lakebed seams without
    # changing its colour balance or the user's opacity control.
    optical = node("ScalarParameter", -1200, -550, parameter_name="OpticalDensity", default_value=1.0)
    # Only rich reference builds use this variant. Their landscape is centred
    # on world XY zero. Leave the complete 250 m square optically unchanged.
    if exterior_slug:
        absolute = node("Abs", -2300, -900)
        link(node("WorldPosition", -2500, -900), absolute, "")
        # UE masks default to RG. Each axis must be scalar through the optical gain.
        x = node("ComponentMask", -2100, -950, r=True, g=False, b=False, a=False)
        y = node("ComponentMask", -2100, -800, r=False, g=True, b=False, a=False)
        link(absolute, x, "")
        link(absolute, y, "")
        distance = op("Subtract", -1750, -900, op("Max", -1900, -900, x, y), const(12500, -1950, -720))
        bank = node("Saturate", -1440, -900)
        link(op("Divide", -1600, -900, distance, const(6000, -1750, -720)), bank, "")
        gain = node("ScalarParameter", -1440, -780, parameter_name="BankOpticalGain", default_value=1.25)
        strength = op("Multiply", -1280, -900, bank, gain)
        optical = op("Multiply", -980, -900, optical, op("Add", -1120, -900, const(1, -1280, -760), strength))
    volume = node("SingleLayerWaterMaterialOutput", 0, -600)
    link(op("Multiply", -500, -700, color, op("Multiply", -720, -600, optical, const(SCATTER_PER_CM, -950, -600))), volume, "ScatteringCoefficients")
    absorption = node("VectorParameter", -900, -550, parameter_name="Absorption",
                      default_value=unreal.LinearColor(*ABSORPTION_PER_CM, 0.0))
    if exterior_slug:
        absorption = op("Add", -720, -1100, absorption,
                        op("Multiply", -920, -1100, strength, const3((.0032, .0008, 0.), -1160, -1100)))
    link(op("Multiply", -500, -450, absorption, op("Multiply", -700, -380, optical, murk)), volume, "AbsorptionCoefficients")
    link(const(0.0, -300, -350), volume, "PhaseG")

    # Waves: downstream flow offset + three world-space ripple layers drifting across each other.
    world = node("WorldPosition", -2300, 340)
    flat = node("ComponentMask", -2100, 340, r=True, g=True, b=False, a=False)
    link(world, flat, "")
    flow_vec = node("AppendVector", -2080, 150)
    link(flow_x, flow_vec, "A")
    link(flow_y, flow_vec, "B")
    flow_disp = op("Multiply", -1850, 160, op("Multiply", -1960, 160, flow_vec, flow_speed), node("Time", -2020, 260))
    total = None
    foam_sample = None
    for i, (tile, vx, vy, weight) in enumerate(WAVE_LAYERS):
        y = 320 + i * 260
        moved = op("Subtract", -1820, y, flat, flow_disp)
        uv = op("Divide", -1680, y, moved, const(tile, -1820, y + 80))
        pan = node("Panner", -1530, y, speed_x=vx / tile, speed_y=vy / tile)
        link(uv, pan, "Coordinate")
        sample = node("TextureSample", -1350, y, texture=waves,
                      sampler_type=unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
        link(pan, sample, "UVs")
        if foam_sample is None:
            foam_sample = sample
        xy = node("ComponentMask", -1100, y, r=True, g=True, b=False, a=False)
        link(sample, xy, "", "RGB")
        layer = op("Multiply", -950, y, xy, const(weight, -1050, y + 80))
        total = layer if total is None else op("Add", -800, y, total, layer)
    # RippleStrength 0.14 (the old default) is a light breeze.
    slope = op("Multiply", -600, 300, total, op("Multiply", -700, 200, ripple, const(2.0, -850, 220)))
    normal = node("AppendVector", -450, 300)
    link(slope, normal, "A")
    link(const(1.0, -600, 420), normal, "B")
    unit = node("Normalize", -300, 300)
    link(normal, unit, "VectorInput")

    # Subtle depth-based shoreline foam broken up by the drifting wave normal pattern.
    depth_diff = op("Subtract", -1150, -280, node("SceneDepthWithoutWater", -1350, -320), node("PixelDepth", -1350, -240))
    depth_norm = op("Divide", -980, -280, op("Max", -1050, -280, depth_diff, const(0.0, -1180, -200)),
                    op("Max", -1180, -160, foam_depth, const(1.0, -1300, -120)))
    depth_sat = node("Saturate", -860, -280)
    link(depth_norm, depth_sat, "")
    shallow_lin = op("Subtract", -740, -280, const(1.0, -860, -340), depth_sat)
    shallow = op("Multiply", -640, -280, shallow_lin, shallow_lin)
    combined_foam_shape = shallow
    if hasattr(unreal, "MaterialExpressionDistanceToNearestSurface"):
        try:
            df_dist = node("DistanceToNearestSurface", -1350, -40)
            df_norm = op("Divide", -1050, -40, op("Max", -1150, -40, df_dist, const(0.0, -1250, 0)),
                         op("Max", -1150, 20, foam_radius, const(1.0, -1300, 40)))
            df_sat = node("Saturate", -920, -40)
            link(df_norm, df_sat, "")
            df_lin = op("Subtract", -800, -40, const(1.0, -920, -80), df_sat)
            df_collar = op("Multiply", -700, -40, df_lin, df_lin)
            combined_foam_shape = op("Max", -580, -180, shallow, df_collar)
        except Exception:
            combined_foam_shape = shallow
    foam_chan = node("ComponentMask", -1100, 120, r=True, g=False, b=False, a=False)
    link(foam_sample, foam_chan, "", "RGB")
    foam_breakup = op("Add", -860, 120, const(0.35, -1000, 80),
                      op("Multiply", -1000, 160, foam_chan, const(0.95, -1140, 180)))
    foam_sat_str = node("Saturate", -820, -200)
    link(foam_strength, foam_sat_str, "")
    foam_raw = op("Multiply", -540, -260, combined_foam_shape, op("Multiply", -700, -200, foam_sat_str, foam_breakup))
    foam_mask = node("Saturate", -450, -260)
    link(foam_raw, foam_mask, "")

    # Far away the waves are smaller than a pixel: they read as a softer reflection, not as sparkle.
    far = node("Saturate", -600, 0)
    link(op("Divide", -750, 0, node("PixelDepth", -900, 20), const(FAR_DISTANCE_CM, -900, 60)), far, "")
    blend = node("LinearInterpolate", -450, -100)
    link(rough, blend, "A")
    link(const(FAR_ROUGHNESS, -600, -50), blend, "B")
    link(far, blend, "Alpha")

    foam_rough = node("LinearInterpolate", -300, -80)
    link(blend, foam_rough, "A")
    link(const(0.35, -450, -20), foam_rough, "B")
    link(foam_mask, foam_rough, "Alpha")

    output(op("Multiply", -300, -250, const3((0.82, 0.88, 0.92), -450, -280), foam_mask), "MP_BASE_COLOR")
    output(const(0.255, -300, -180), "MP_SPECULAR")  # 2% reflectance head-on, as real water
    output(foam_rough, "MP_ROUGHNESS")
    output(unit, "MP_NORMAL")
    output(foam_mask, "MP_OPACITY")  # in this shading model: how much foam/solid sits on top
    output(const(1.33, -300, 180), "MP_REFRACTION")

    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SINGLE_LAYER_WATER)
    mel.recompile_material(mat)
    if exterior_slug and mel.get_material_error_expressions(mat):
        raise RuntimeError(f"Stream shader failed to compile at {path}. See LogMaterial for details.")
    eal.set_metadata_tag(mat, VERSION_TAG, version)
    eal.save_loaded_asset(mat, False)
    return mat


def _build_solid(unreal: Any, kind: str) -> Any:
    """Lava (dark crust over glowing cracks) or ice (pale, scuffed, slightly glossy)."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    name = f"M_AIBiome_{kind.title()}"
    path = f"{CONTENT_ROOT}/{name}"
    if eal.does_asset_exist(path):
        mat = eal.load_asset(path)
        if eal.get_metadata_tag(mat, VERSION_TAG) == GRAPH_VERSION:
            return mat
        mel.delete_all_material_expressions(mat)
    else:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, CONTENT_ROOT, unreal.Material, unreal.MaterialFactoryNew())

    def node(cls: str, x: int, y: int, **props: Any) -> Any:
        expr = mel.create_material_expression(mat, getattr(unreal, "MaterialExpression" + cls), x, y)
        for key, value in props.items():
            expr.set_editor_property(key, value)
        return expr

    def op(cls: str, x: int, y: int, **pins: Any) -> Any:
        expr = node(cls, x, y)
        for pin, src in pins.items():
            if not mel.connect_material_expressions(src, "", expr, pin):
                raise RuntimeError(f"{name}: could not connect {pin}")
        return expr

    lava = kind == "LAVA"
    color = node("VectorParameter", -900, -300, parameter_name="Water Color",
                 default_value=unreal.LinearColor(*((1.0, 0.22, 0.03) if lava else (0.62, 0.75, 0.82)), 1.0))
    rough = node("ScalarParameter", -900, 200, parameter_name="Roughness", default_value=0.85 if lava else 0.22)
    noise = node("Noise", -900, 0, scale=0.0035 if lava else 0.002, levels=5, output_min=0.0, output_max=1.0,
                 turbulence=True, noise_function=unreal.NoiseFunction.NOISEFUNCTION_GRADIENT_ALU)
    if lava:
        # Turbulence is near zero along thin lines: those are the cracks.
        crack = op("Saturate", -450, 0, Input=op("OneMinus", -600, 0, Input=op(
            "Multiply", -700, 0, A=noise, B=node("Constant", -900, 120, r=3.2))))
        hot = op("Multiply", -300, 0, A=crack, B=op("Multiply", -400, 80, A=crack, B=crack))
        glow = op("Multiply", -100, -100, A=op("Multiply", -200, -200, A=color, B=hot),
                  B=node("ScalarParameter", -400, 200, parameter_name="Glow", default_value=14.0))
        mel.connect_material_property(glow, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
        base = node("Constant3Vector", -300, -350, constant=unreal.LinearColor(0.018, 0.014, 0.013, 0.0))
    else:
        base = op("Multiply", -300, -300, A=color, B=op(
            "LinearInterpolate", -500, -100, A=node("Constant", -700, -120, r=0.62),
            B=node("Constant", -700, -60, r=1.05), Alpha=noise))
    mel.connect_material_property(base, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.recompile_material(mat)
    eal.set_metadata_tag(mat, VERSION_TAG, GRAPH_VERSION)
    eal.save_loaded_asset(mat, False)
    return mat


def material_for(unreal: Any, source_dir: Path, water_type: str) -> Any:
    return _build_solid(unreal, water_type) if water_type in {"LAVA", "ICE"} else build_material(unreal, source_dir)


def ensure_stream_material_instance(
    unreal: Any,
    source_dir: Path,
    slug: str,
    spec: WaterSpec | dict[str, Any],
    creek_path: dict[str, Any] | None = None,
    *, exterior_optics=False,
) -> Any:
    """Create or update the biome's Single Layer Water MaterialInstanceConstant for a stream."""
    master = build_material(unreal, source_dir, exterior_slug=slug if exterior_optics else None)
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    folder = f"{CONTENT_ROOT}/{slug}"
    name = f"MI_{slug}_StreamWater"
    path = f"{folder}/{name}"
    if eal.does_asset_exist(path):
        mi = eal.load_asset(path)
    else:
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    mel.set_material_instance_parent(mi, master)
    params = water_material_params(spec, creek_path)
    tint = params["water_color"]
    mel.set_material_instance_vector_parameter_value(
        mi, "Water Color", unreal.LinearColor(tint[0], tint[1], tint[2], 1.0))
    mel.set_material_instance_vector_parameter_value(
        mi, "Absorption", unreal.LinearColor(*params["water_absorption"], 0.0))
    for key, val in params["water_scalars"].items():
        mel.set_material_instance_scalar_parameter_value(mi, key, float(val))
    if exterior_optics and (creek_path or {}).get("natural_reaches"):
        mel.set_material_instance_scalar_parameter_value(mi, "BankOpticalGain", .86)
    mel.update_material_instance(mi)
    eal.save_loaded_asset(mi, False)
    return mi


def _tag_water_actor(actor: Any, slug: str, label: str) -> None:
    actor.set_actor_label(label)
    actor.set_folder_path(f"AI_Biome/{slug}/Water")
    actor.set_editor_property("tags", [f"AIBiome:{slug}", "AIBiome:Stream"])


def stream_label(slug: str) -> str:
    return f"AI_Biome_{slug}_Stream"


def build_stream_mesh(unreal: Any, data: dict[str, list], slug: str, material: Any) -> Any:
    """Static mesh of the water surface. Not Nanite, which Single Layer Water does not support."""
    buffers = unreal.GeometryScriptSimpleMeshBuffers()
    buffers.set_editor_property("vertices", [unreal.Vector(*v) for v in data["vertices"]])
    buffers.set_editor_property("normals", [unreal.Vector(0.0, 0.0, 1.0) for _ in data["vertices"]])
    buffers.set_editor_property("uv0", [unreal.Vector2D(*uv) for uv in data["uvs"]])
    buffers.set_editor_property("triangles", [unreal.IntVector(*t) for t in data["triangles"]])
    dynamic = unreal.DynamicMesh()
    unreal.GeometryScript_MeshEdits.append_buffers_to_mesh(dynamic, buffers)

    options = unreal.GeometryScriptCreateNewStaticMeshAssetOptions()
    options.set_editor_property("enable_recompute_normals", False)
    options.set_editor_property("enable_recompute_tangents", True)
    options.set_editor_property("enable_nanite", False)
    options.set_editor_property("enable_collision", False)
    asset = f"{CONTENT_ROOT}/{slug}/SM_{slug}_Stream"
    mesh = unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(dynamic, asset, options)
    mesh = mesh[0] if isinstance(mesh, tuple) else mesh
    if mesh is None:
        raise RuntimeError("Unreal could not build the stream mesh.")
    mesh.set_material(0, material)
    unreal.EditorAssetLibrary.save_loaded_asset(mesh, False)
    return mesh


def spawn_stream(
    unreal: Any,
    source_dir: Path,
    slug: str,
    spec: WaterSpec | dict[str, Any],
    creek_path: dict[str, Any],
    water_z_samples_cm: Sequence[float],
    *,
    centre_cm: tuple[float, float] = (0.0, 0.0),
    exterior_optics=False,
) -> dict[str, Any]:
    """Place the stream as one Single Layer Water mesh. It never touches the landscape. Raises on failure."""
    ws = WaterSpec.from_dict(spec) if not isinstance(spec, WaterSpec) else spec
    if not ws.is_active:
        return {"spawned": False, "mode": "none", "actors": []}
    data = ribbon_mesh_data(creek_path, ws, water_z_samples_cm)
    mi = ensure_stream_material_instance(unreal, source_dir, slug, ws, creek_path, exterior_optics=exterior_optics)
    mesh = build_stream_mesh(unreal, data, slug, mi)
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actor = actors.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(centre_cm[0], centre_cm[1], 0.0))
    if actor is None:
        raise RuntimeError("Unreal could not spawn the stream actor.")
    component = actor.static_mesh_component
    if not component.set_static_mesh(mesh):
        raise RuntimeError("Unreal could not assign the stream mesh.")
    component.set_material(0, mi)
    component.set_editor_property("cast_shadow", False)
    component.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    _tag_water_actor(actor, slug, stream_label(slug))
    return {"spawned": True, "mode": "ribbon_mesh", "actors": [stream_label(slug)],
            "material": mi.get_path_name(), "mesh": mesh.get_path_name(),
            "mean_water_z_cm": round(sum(water_z_samples_cm) / len(water_z_samples_cm), 2)}

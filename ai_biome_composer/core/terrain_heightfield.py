"""Pure-NumPy biome heightfield + mask generator (zero bpy/Blender imports)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from .erosion_solver import solve_terrain_erosion
from .noise import turned_fbm
from .schema import BiomeSpec


def _smoothstep(edge0: float | np.ndarray, edge1: float | np.ndarray, x: np.ndarray) -> np.ndarray:
    # Reversed edges (edge0 > edge1) are a falling ramp; only a zero-width span needs guarding.
    span = np.asarray(edge1, dtype=np.float64) - np.asarray(edge0, dtype=np.float64)
    span = np.where(np.abs(span) < 1e-6, 1e-6, span)
    t = np.clip((x - edge0) / span, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _value_noise_2d(x: np.ndarray, y: np.ndarray, seed: int) -> np.ndarray:
    """Fast vectorized 2D quintic-interpolated value noise in [0.0, 1.0]."""
    ix = np.floor(x).astype(np.int64)
    iy = np.floor(y).astype(np.int64)
    fx = x - ix
    fy = y - iy
    u = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0)
    v = fy * fy * fy * (fy * (fy * 6.0 - 15.0) + 10.0)

    def _hash(px: np.ndarray, py: np.ndarray) -> np.ndarray:
        n = (px * 374761393 + py * 668265263 + int(seed) * 1442695041) & 0xFFFFFFFF
        n = (n ^ (n >> 13)) * 1274126177 & 0xFFFFFFFF
        return ((n ^ (n >> 16)) & 0xFFFFFF) / float(0xFFFFFF)

    v00 = _hash(ix, iy)
    v10 = _hash(ix + 1, iy)
    v01 = _hash(ix, iy + 1)
    v11 = _hash(ix + 1, iy + 1)
    nx0 = v00 + (v10 - v00) * u
    nx1 = v01 + (v11 - v01) * u
    return (nx0 + (nx1 - nx0) * v).astype(np.float64)


def _fbm_2d(
    x: np.ndarray,
    y: np.ndarray,
    *,
    octaves: int = 5,
    lacunarity: float = 2.05,
    gain: float = 0.52,
    seed: int = 42,
    ridged: bool = False,
) -> np.ndarray:
    """Deterministic multi-octave 2D FBM or ridged multifractal in [0.0, 1.0]."""
    total = np.zeros_like(x, dtype=np.float64)
    amp = 1.0
    freq = 1.0
    norm = 0.0
    for idx in range(max(1, int(octaves))):
        n = _value_noise_2d(x * freq + idx * 17.3, y * freq - idx * 11.7, seed + idx * 97)
        if ridged:
            n = 1.0 - np.abs(n * 2.0 - 1.0)
            n = n * n
        total += n * amp
        norm += amp
        amp *= gain
        freq *= lacunarity
    return total / max(norm, 1e-8)


def _polyline_distance(gx: np.ndarray, gy: np.ndarray, points_xy: list[tuple[float, float]]) -> np.ndarray:
    """Exact 2D distance (metres) from every grid sample to a piecewise polyline."""
    if len(points_xy) < 2:
        return np.full(gx.shape, 9999.0, dtype=np.float64)
    best = np.full(gx.shape, 1.0e12, dtype=np.float64)
    for (ax, ay), (bx, by) in zip(points_xy[:-1], points_xy[1:]):
        dx = float(bx) - float(ax)
        dy = float(by) - float(ay)
        len_sq = dx * dx + dy * dy
        if len_sq <= 1e-8:
            d2 = (gx - ax) ** 2 + (gy - ay) ** 2
        else:
            t = np.clip(((gx - ax) * dx + (gy - ay) * dy) / len_sq, 0.0, 1.0)
            px = ax + t * dx
            py = ay + t * dy
            d2 = (gx - px) ** 2 + (gy - py) ** 2
        best = np.minimum(best, d2)
    return np.sqrt(best)


def _shape_landform(
    nx: np.ndarray,
    ny: np.ndarray,
    base_noise: np.ndarray,
    warp_a: np.ndarray,
    warp_b: np.ndarray,
    spec: BiomeSpec,
) -> np.ndarray:
    """Shape normalized [0..1] macro landform before physical scaling and erosion."""
    lf = spec.terrain.landform_type
    vd = max(0.0, min(1.0, float(spec.terrain.valley_depth)))

    if lf == "VALLEY_RIVER":
        center = 0.22 * np.sin(ny * 2.2 + spec.terrain.seed * 0.13) + (warp_a - 0.5) * 0.28
        d = np.abs(nx - center)
        banks = _smoothstep(0.10, 0.72, d)
        raw = base_noise * (0.28 + 0.52 * banks) + banks * (0.35 + 0.45 * vd)
    elif lf == "BASIN_POND":
        # Off-center organic cove: water opens toward (+X, +Y), wooded slopes rise on (-X, -Y)
        shore_val = 0.42 * nx + 0.38 * ny + (warp_a - 0.5) * 0.55 + (warp_b - 0.5) * 0.22
        land_rise = _smoothstep(0.32, -0.45, shore_val)
        raw = base_noise * (0.22 + 0.48 * land_rise) + land_rise * (0.48 + 0.35 * vd)
    elif lf == "CANYON_PLATEAU":
        center = (warp_a - 0.5) * 0.42 + 0.12 * np.cos(ny * 2.6)
        width = 0.18 + 0.08 * warp_b
        d = np.abs(nx - center)
        wall = _smoothstep(width, width + 0.26, d)
        steps = max(3, int(spec.terrain.terrace_steps) or 6)
        terraced = np.floor(wall * steps) / steps * 0.35 + wall * 0.65
        raw = base_noise * 0.28 + terraced * (0.65 + 0.25 * vd)
    elif lf == "CRATER_CALDERA":
        r = np.hypot(nx + (warp_a - 0.5) * 0.18, ny + (warp_b - 0.5) * 0.18)
        rim = np.exp(-((r - 0.58) / 0.16) ** 2) * (0.65 + 0.3 * vd)
        bowl = _smoothstep(0.12, 0.56, r) * 0.55
        raw = base_noise * 0.32 + bowl + rim
    elif lf == "RIDGE_PEAKS":
        ridge = 1.0 - np.abs(nx * 0.75 - ny * 0.35 + (warp_a - 0.5) * 0.45)
        raw = base_noise * 0.58 + np.clip(ridge, 0.0, 1.0) ** 1.6 * 0.55
    elif lf == "COAST_ISLAND":
        coast = nx * 0.65 + 0.25 * ny + (warp_a - 0.5) * 0.45
        beach = _smoothstep(0.38, -0.02, coast) * 0.24
        headland = _smoothstep(-0.08, -0.62, coast) * (0.62 + 0.25 * vd)
        raw = base_noise * (0.14 + 0.38 * _smoothstep(0.35, -0.45, coast)) + beach + headland
    else:
        # ROLLING_PLAINS
        raw = base_noise * 0.72 + warp_a * 0.28

    if spec.terrain.terrace_steps >= 2 and spec.terrain.terrace_strength > 0.01 and lf != "CANYON_PLATEAU":
        lo, hi = float(raw.min()), float(raw.max())
        norm = (raw - lo) / max(hi - lo, 1e-6)
        steps = float(spec.terrain.terrace_steps)
        stepped = np.round(norm * steps) / steps
        raw = raw * (1.0 - spec.terrain.terrace_strength) + (lo + stepped * (hi - lo)) * spec.terrain.terrace_strength
    return raw


def _settle(z: np.ndarray, cell: float) -> np.ndarray:
    """Fill the pits that single water drops leave on gentle ground. Steep faces keep every gully."""
    def blur(a: np.ndarray) -> np.ndarray:
        for axis in (0, 1):
            p = np.pad(a, [(2, 2) if k == axis else (0, 0) for k in (0, 1)], mode="edge")
            take = [np.take(p, np.arange(k, k + a.shape[axis]), axis=axis) for k in range(5)]
            a = (take[0] + take[4] + 4.0 * (take[1] + take[3]) + 6.0 * take[2]) / 16.0
        return a

    soft = blur(blur(z))
    steep = np.hypot(*np.gradient(blur(soft), cell))
    return soft + (z - soft) * _smoothstep(0.30, 0.75, steep)


def generate_biome_heightfield(
    spec: BiomeSpec,
    *,
    grid_res: int | None = None,
    performance_tier: str = "BALANCED",
) -> dict[str, Any]:
    """Generate a top-left-origin physical heightfield (metres) plus normalized [0..1] masks without Blender."""
    size = float(spec.terrain.size)
    half = size * 0.5
    res = int(grid_res or max(128, min(256, int(spec.terrain.subdivisions))))
    xs = np.linspace(-half, half, res, dtype=np.float64)
    ys = np.linspace(half, -half, res, dtype=np.float64)  # row 0 = top-left (Blender +Y = UE -Y)
    gx, gy = np.meshgrid(xs, ys)
    nx = gx / max(half, 1.0)
    ny = gy / max(half, 1.0)

    seed = int(spec.terrain.seed)
    octaves = max(2, min(8, int(round(float(spec.terrain.macro_detail)))))
    ridged = spec.terrain.noise_type in {"RIDGED_MULTIFRACTAL", "VORONOI_CRAGS"}
    macro_f = max(0.004, float(spec.terrain.macro_scale))
    detail_f = max(0.02, float(spec.terrain.detail_scale))

    # Version 1 noise sits on a square grid, which shows as straight ridges and egg-carton bumps. It stays for
    # recipes made with it, so updating such a biome does not change its shape.
    modern = int(spec.terrain.noise_version) >= 2
    fbm = turned_fbm if modern else _fbm_2d
    warp_a = fbm(nx * 1.45, ny * 1.45, octaves=4, seed=seed + 19)
    warp_b = fbm(nx * 2.1 + 4.2, ny * 2.1 - 3.1, octaves=3, seed=seed + 41)
    dist = float(spec.terrain.macro_distortion)
    wx = gx + (warp_a - 0.5) * size * 0.14 * max(0.2, dist)
    wy = gy + (warp_b - 0.5) * size * 0.14 * max(0.2, dist)

    macro_noise = fbm(
        wx * macro_f,
        wy * macro_f,
        octaves=octaves,
        lacunarity=float(spec.terrain.macro_lacunarity),
        gain=float(spec.terrain.macro_roughness),
        seed=seed,
        ridged=ridged,
    )
    detail_noise = fbm(gx * detail_f, gy * detail_f, octaves=3, seed=seed + 137)
    detail_share = 0.3 * float(spec.terrain.detail_strength)
    if modern:  # rough here, smooth there, instead of the same bumps everywhere
        detail_share *= 0.15 + 0.85 * _smoothstep(0.42, 0.68, fbm(gx / 38.0, gy / 38.0, octaves=3, seed=seed + 139))
    base_noise = macro_noise * (1.0 - detail_share) + detail_noise * detail_share

    raw = _shape_landform(nx, ny, base_noise, warp_a, warp_b, spec)
    r_min, r_max = float(raw.min()), float(raw.max())
    z = ((raw - r_min) / max(r_max - r_min, 1e-6)) * float(spec.terrain.height_scale)

    # Zones (HERO_CLEARING)
    clearing_mask = np.zeros_like(z, dtype=np.float64)
    for zone in spec.zones:
        cx = float(zone.center_xy[0]) * half
        cy = float(zone.center_xy[1]) * half
        rad = max(2.0, float(zone.radius_m))
        d = np.hypot(gx - cx, gy - cy)
        w = 1.0 - _smoothstep(rad * 0.45, rad, d)
        if zone.role == "HERO_CLEARING":
            clearing_mask = np.maximum(clearing_mask, w)
            target_z = float(np.median(z[d <= rad])) if np.any(d <= rad) else float(z.mean())
            z = z * (1.0 - w * float(zone.flatten_strength)) + target_z * (w * float(zone.flatten_strength))

    # Splines (PATH / RIVER / RIDGE)
    path_mask = np.zeros_like(z, dtype=np.float64)
    for sp in spec.splines:
        pts = [(float(px) * half, float(py) * half) for px, py in sp.points_xy]
        if len(pts) < 2:
            continue
        dist_m = _polyline_distance(gx, gy, pts)
        hw = max(0.8, float(sp.width_m) * 0.5)
        edge_jit = (detail_noise - 0.5) * hw * 0.45
        m = 1.0 - _smoothstep(hw * 0.55, hw * 1.45, dist_m + edge_jit)
        if sp.role == "PATH":
            m = m * (1.0 - _smoothstep(0.45, 0.85, clearing_mask))
            path_mask = np.maximum(path_mask, m)
            z = z - m * max(0.0, float(sp.carve_depth)) * 0.65
        elif sp.role == "RIVER":
            z = z - m * max(0.5, float(sp.carve_depth))
        elif sp.role == "RIDGE":
            z = z + m * max(1.0, abs(float(sp.carve_depth)))

    # Hydraulic + thermal erosion
    erosion = solve_terrain_erosion(z.astype(np.float32), spec.terrain, performance_tier=performance_tier)
    z = erosion.heightmap.astype(np.float64)
    z = _settle(z, size / max(1, res - 1))
    z_min, z_max = float(z.min()), float(z.max())
    z_norm = (z - z_min) / max(z_max - z_min, 1e-6)

    has_liquid_water = spec.atmosphere.water_type == "WATER"
    water_z = (
        z_min + (z_max - z_min) * float(spec.atmosphere.water_level_ratio)
        if spec.atmosphere.water_type != "NONE"
        else None
    )

    if has_liquid_water and water_z is not None:
        dw = z - water_z
        shoreline_mask = np.clip(1.0 - np.abs(dw - 0.30) / 0.90, 0.0, 1.0)
        water_prox = np.clip(1.0 - np.maximum(dw, 0.0) / 6.0, 0.0, 1.0)
    else:
        shoreline_mask = np.zeros_like(z, dtype=np.float64)
        water_prox = np.zeros_like(z, dtype=np.float64)

    cell = size / max(1, res - 1)
    dz_dy, dz_dx = np.gradient(z, cell, cell)
    slope_deg = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
    slope_mask = np.clip(slope_deg / 90.0, 0.0, 1.0)
    # Discrete Laplacian profile curvature: <0.5 concave gullies/basins, 0.5 flat, >0.5 convex ridges
    d2z_dx2 = np.gradient(dz_dx, cell, axis=1)
    d2z_dy2 = np.gradient(dz_dy, cell, axis=0)
    laplacian = d2z_dx2 + d2z_dy2
    curvature_mask = np.clip(0.5 + 0.5 * np.tanh(laplacian * 12.0), 0.0, 1.0)
    flow_arr = np.clip(erosion.flow_mask.astype(np.float64), 0.0, 1.0)
    talus_arr = np.clip(erosion.talus_mask.astype(np.float64), 0.0, 1.0)
    wear_arr = np.clip(erosion.wear_mask.astype(np.float64), 0.0, 1.0)
    moisture_mask = np.clip(
        0.55 * flow_arr
        + 0.25 * (1.0 - z_norm)
        + 0.45 * water_prox,
        0.0,
        1.0,
    )

    return {
        "xs": xs,
        "ys": ys,
        "z": z,
        "x_min": float(-half),
        "x_max": float(half),
        "y_min": float(-half),
        "y_max": float(half),
        "z_min": z_min,
        "z_max": z_max,
        "water_level_z": None if water_z is None else float(water_z),
        "masks": {
            "path": np.clip(path_mask, 0.0, 1.0),
            "shoreline": np.clip(shoreline_mask, 0.0, 1.0),
            "clearing": np.clip(clearing_mask, 0.0, 1.0),
            "slope": slope_mask,
            "moisture": moisture_mask,
            "flow": flow_arr,
            "talus": talus_arr,
            "wear": wear_arr,
            "curvature": curvature_mask,
        },
        "erosion_flow": erosion.flow_mask,
        "erosion_talus": erosion.talus_mask,
        "erosion_wear": erosion.wear_mask,
    }

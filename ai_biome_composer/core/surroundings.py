"""Distant land around a biome tile, so the view does not end in a cut edge or an endless sea.

Pure NumPy. The mesh is a set of rings: the first follows the tile's own edge heights exactly, the later
ones rise into hills that suit the landform.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from .schema import BiomeSpec
from .terrain_heightfield import _fbm_2d, _smoothstep

EDGE_SEGMENTS = 126  # per side of the tile
RINGS = 64
REACH_M = 1900.0
# How high the far hills get (m). Coasts and islands are meant to sit in open water.
HILL_HEIGHT_M = {
    "BASIN_POND": 420.0, "RIDGE_PEAKS": 340.0, "VALLEY_RIVER": 170.0, "CANYON_PLATEAU": 130.0,
    "CRATER_CALDERA": 190.0, "ROLLING_PLAINS": 55.0,
}


def _perimeter(half: float) -> np.ndarray:
    """(4 * EDGE_SEGMENTS, 2) points round the tile edge, counter-clockwise, without repeating the first."""
    t = np.linspace(-half, half, EDGE_SEGMENTS + 1)[:-1]
    h = np.full_like(t, half)
    return np.vstack([np.column_stack(p) for p in ((t, -h), (h, t), (-t, h), (-h, -t))])


def _sample(grid: np.ndarray, half: float, xy: np.ndarray) -> np.ndarray:
    """Bilinear sample of a top-left-origin square grid."""
    n = grid.shape[0] - 1
    col = np.clip((xy[:, 0] + half) / (2 * half) * n, 0, n)
    row = np.clip((half - xy[:, 1]) / (2 * half) * n, 0, n)
    c0, r0 = np.minimum(col.astype(int), n - 1), np.minimum(row.astype(int), n - 1)
    fc, fr = col - c0, row - r0
    return ((grid[r0, c0] * (1 - fc) + grid[r0, c0 + 1] * fc) * (1 - fr)
            + (grid[r0 + 1, c0] * (1 - fc) + grid[r0 + 1, c0 + 1] * fc) * fr)


def build_surroundings(spec: BiomeSpec, z_grid: np.ndarray, water_z: float | None) -> dict[str, Any] | None:
    """Vertices and normals in metres, shaped (rings, segments, 3), or None for landforms in open water."""
    hills = HILL_HEIGHT_M.get(spec.terrain.landform_type)
    if hills is None:
        return None
    half = float(spec.terrain.size) * 0.5
    seed = int(spec.terrain.seed)
    edge = _perimeter(half)
    radius = np.hypot(edge[:, 0], edge[:, 1])
    outward = edge / radius[:, None]
    edge_z = _sample(z_grid, half, edge)

    # Ring 0 tucks under the tile so no crack can show; ring 1 is the edge itself; then growing steps.
    dist = np.concatenate([[-2.0, 0.0], REACH_M * np.linspace(0.0, 1.0, RINGS - 1)[1:] ** 2.6])
    d = dist[:, None]
    x = outward[None, :, 0] * (radius[None] + d)
    y = outward[None, :, 1] * (radius[None] + d)

    # Keep the tile's outline from being copied straight outward: average it more the further out we are.
    n = edge_z.size
    freq = np.fft.rfftfreq(n) * n
    spread = np.maximum(d, 0.0) / (2.0 * half)
    carried = np.fft.irfft(np.fft.rfft(edge_z)[None] * np.exp(-((freq[None] * spread * 0.9) ** 2)), n=n, axis=1)

    warp_x = (_fbm_2d(x / 420.0 + 5.1, y / 420.0, octaves=3, seed=seed + 301) - 0.5) * 260.0
    warp_y = (_fbm_2d(x / 420.0, y / 420.0 - 8.3, octaves=3, seed=seed + 302) - 0.5) * 260.0
    ridges = _fbm_2d((x + warp_x) / 520.0, (y + warp_y) / 520.0, octaves=6, gain=0.46, seed=seed + 311, ridged=True)
    massif = _fbm_2d(x / 900.0 + 2.0, y / 900.0, octaves=2, seed=seed + 312)
    crags = _fbm_2d((x + warp_x) / 150.0, (y + warp_y) / 150.0, octaves=5, gain=0.5, seed=seed + 314, ridged=True)
    rough = _fbm_2d(x / 34.0, y / 34.0, octaves=4, seed=seed + 313) - 0.5

    base = float(np.mean(edge_z)) if water_z is None else float(water_z) + 5.0
    near = _smoothstep(0.0, 110.0, d)
    far = _smoothstep(40.0, REACH_M * 0.62, d)
    # Higher ground at the tile edge runs on as a spur instead of dropping into a moat.
    spur = np.maximum(carried - base, 0.0) * np.exp(-np.maximum(d, 0.0) / 320.0)
    target = (base + spur + 9.0 * _smoothstep(40.0, 260.0, d) + rough * 9.0 * near
              + hills * far * (0.25 + 0.75 * massif) * (0.25 + 1.1 * ridges)
              + hills * 0.22 * far * (crags - 0.35))
    target += hills * 0.35 * _smoothstep(REACH_M * 0.62, REACH_M, d)  # a last ridge closes the horizon
    z = carried * (1.0 - near) + target * near
    z += rough * 4.0 * _smoothstep(0.0, 14.0, d) * (1.0 - near)
    for _ in range(2):  # round off needle peaks far out; leaves the first rings alone
        soft = (np.roll(z, 1, 1) + np.roll(z, -1, 1) + 2.0 * z) * 0.25
        soft[1:-1] = (soft[:-2] + soft[2:] + 2.0 * soft[1:-1]) * 0.25
        z = z + (soft - z) * _smoothstep(60.0, 260.0, d)
    z[1] = edge_z - 0.04
    z[0] = _sample(z_grid, half, np.column_stack([x[0], y[0]])) - 0.8

    pos = np.dstack([x, y, z])
    along_ring = np.roll(pos, -1, axis=1) - np.roll(pos, 1, axis=1)
    across = np.gradient(pos, axis=0)
    normal = np.cross(across, along_ring)
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    return {"positions": pos, "normals": normal}


def has_trees(spec: BiomeSpec) -> bool:
    return any(p.archetype in {"CONIFER_TREE", "BROADLEAF_TREE"} for p in spec.props)


def tree_spots(spec: BiomeSpec, data: dict[str, Any], water_z: float | None, limit: int = 9000) -> np.ndarray:
    """(n, 6) x, y, z in metres, yaw in degrees, scale, and a 0..1 pick between tree kinds."""
    if not has_trees(spec):
        return np.zeros((0, 6))
    rng = np.random.default_rng(int(spec.terrain.seed) + 977)
    pos, normal = data["positions"], data["normals"]
    nxt = np.roll(pos, -1, axis=1)
    a, b, c, e = pos[1:-1], nxt[1:-1], pos[2:], nxt[2:]
    centre = (a + b + c + e) * 0.25
    area = np.linalg.norm(np.cross(b - a, c - a), axis=2)
    half = float(spec.terrain.size) * 0.5
    away = np.hypot(centre[..., 0], centre[..., 1]) - half
    up = normal[1:-1, :, 2]
    clumps = _fbm_2d(centre[..., 0] / 60.0, centre[..., 1] / 60.0, octaves=3, seed=int(spec.terrain.seed) + 978)
    weight = area * (1.0 - _smoothstep(260.0, 760.0, away)) * _smoothstep(0.80, 0.90, up)
    weight *= 0.10 + _smoothstep(0.38, 0.55, clumps)
    if water_z is not None:
        weight *= centre[..., 2] > water_z + 1.2
    total = float(weight.sum())
    if total <= 0.0:
        return np.zeros((0, 6))
    count = min(limit, int(total * 0.03))
    pick = rng.choice(weight.size, size=count, p=(weight / total).ravel())
    r, s = np.unravel_index(pick, weight.shape)
    u, v = rng.random((2, count, 1))
    xyz = (a[r, s] * (1 - u) + b[r, s] * u) * (1 - v) + (c[r, s] * (1 - u) + e[r, s] * u) * v
    return np.column_stack([xyz[:, 0], xyz[:, 1], xyz[:, 2] - 0.15, rng.random(count) * 360.0,
                            rng.uniform(0.8, 1.35, count), rng.random(count)])


def encode_surroundings(data: dict[str, Any], trees: np.ndarray) -> bytes:
    """Little-endian: int32 rings, segments, trees; then float32 positions (Unreal cm), normals, tree spots."""
    flip = np.array([1.0, -1.0, 1.0])  # Blender +Y is Unreal -Y
    pos, normal = data["positions"] * flip * 100.0, data["normals"] * flip
    spots = trees * np.array([100.0, -100.0, 100.0, 1.0, 1.0, 1.0])
    return (np.array([*pos.shape[:2], len(trees)], dtype="<i4").tobytes()
            + pos.astype("<f4").tobytes() + normal.astype("<f4").tobytes() + spots.astype("<f4").tobytes())

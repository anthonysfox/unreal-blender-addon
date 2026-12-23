"""The land around a biome tile: 8 km of terrain that suits the recipe, for wide shots and flyovers.

Pure NumPy. Height is worked out in world space (water-carved mountains, dune fields with mesas, or volcanic
cones), so nothing is copied outward from the tile's square edge. The mesh is a set of rings whose spacing
grows with distance: about half a metre at the tile, about 25 m on the horizon. Ring 1 follows the tile edge
exactly, and the difference between tile and land fades out like a stretched sheet, fast for small bumps and
slowly for broad ones.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from .schema import BiomeSpec
from .noise import turned_fbm as _fbm_2d
from .terrain_heightfield import _smoothstep

EDGE_SEGMENTS = 216  # per side of the tile
RINGS = 560
REACH_M = 4000.0
APRON_RINGS, APRON_M = 44, 15000.0  # hazy far ranges that close the horizon
NEAR_GRID = 1201  # heights within FINE_HALF_M, for seating rocks
COARSE = 641  # cells across the whole map
FINE, FINE_HALF_M = 641, 900.0  # second pass around the tile
# How high the far land gets (m). Coasts and islands are meant to sit in open water.
HILL_HEIGHT_M = {
    "BASIN_POND": 620.0, "RIDGE_PEAKS": 680.0, "VALLEY_RIVER": 360.0, "CANYON_PLATEAU": 260.0,
    "CRATER_CALDERA": 330.0, "ROLLING_PLAINS": 130.0,
}
PACK_MAGIC = b"AIH2"
ARID, VOLCANIC, CARVED = "dunes", "volcanic", "mountains"


def land_style(spec: BiomeSpec) -> str:
    cover = str(spec.groundcover_style)
    return ARID if cover == "ARID_SCRUB_PEBBLES" else VOLCANIC if cover == "VOLCANIC_RUBBLE" else CARVED


def _perimeter(half: float) -> np.ndarray:
    """(4 * EDGE_SEGMENTS, 2) points round the tile edge, counter-clockwise, without repeating the first."""
    t = np.linspace(-half, half, EDGE_SEGMENTS + 1)[:-1]
    h = np.full_like(t, half)
    return np.vstack([np.column_stack(p) for p in ((t, -h), (h, t), (-t, h), (-h, -t))])


def _sample(grid: np.ndarray, half: float, xy: np.ndarray) -> np.ndarray:
    """Bilinear sample of a top-left-origin square grid."""
    n = grid.shape[0] - 1
    col = np.clip((xy[..., 0] + half) / (2 * half) * n, 0, n)
    row = np.clip((half - xy[..., 1]) / (2 * half) * n, 0, n)
    c0, r0 = np.minimum(col.astype(int), n - 1), np.minimum(row.astype(int), n - 1)
    fc, fr = col - c0, row - r0
    return ((grid[r0, c0] * (1 - fc) + grid[r0, c0 + 1] * fc) * (1 - fr)
            + (grid[r0 + 1, c0] * (1 - fc) + grid[r0 + 1, c0 + 1] * fc) * fr)


def _sample_smooth(grid: np.ndarray, half: float, xy: np.ndarray) -> np.ndarray:
    """Cubic B-spline sample: no visible facets where the mesh is finer than the grid."""
    n = grid.shape[0] - 1
    col = np.clip((xy[..., 0] + half) / (2 * half) * n, 0, n - 1e-6)
    row = np.clip((half - xy[..., 1]) / (2 * half) * n, 0, n - 1e-6)
    c0, r0 = col.astype(int), row.astype(int)

    def weights(t: np.ndarray) -> tuple[np.ndarray, ...]:
        return ((1 - t) ** 3 / 6, (3 * t ** 3 - 6 * t ** 2 + 4) / 6, (-3 * t ** 3 + 3 * t ** 2 + 3 * t + 1) / 6, t ** 3 / 6)

    wc, wr = weights(col - c0), weights(row - r0)
    out = np.zeros(col.shape)
    for j in range(4):
        rj = np.clip(r0 + j - 1, 0, n)
        line = sum(grid[rj, np.clip(c0 + i - 1, 0, n)] * wc[i] for i in range(4))
        out += line * wr[j]
    return out


def _grid(half: float, count: int) -> tuple[np.ndarray, np.ndarray]:
    t = np.linspace(-half, half, count)
    return np.meshgrid(t, -t)


def _drain(z: np.ndarray, cell: float, bias: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each cell's steepest downhill neighbour (flat index, itself in a pit) and the distance to it."""
    rows, cols = z.shape
    padded = np.pad(z, 1, constant_values=np.inf)
    index = np.arange(z.size).reshape(z.shape)
    best = np.zeros_like(z)
    to, dist = index.copy(), np.full(z.shape, cell)
    k = 0
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                step = cell * math.hypot(dx, dy)
                slope = (z - padded[1 + dy:rows + 1 + dy, 1 + dx:cols + 1 + dx]) / step * bias[k]
                better = slope > best
                best = np.where(better, slope, best)
                to = np.where(better, index + dy * cols + dx, to)
                dist = np.where(better, step, dist)
                k += 1
    return to.ravel(), dist.ravel()


def carve(z: np.ndarray, cell: float, uplift: np.ndarray, steps: int, *, strength: float, seed: int,
          fixed: np.ndarray, soften: float = 0.06) -> tuple[np.ndarray, np.ndarray]:
    """Rivers cutting into rising land (stream-power law, solved implicitly). Returns heights and drained area.

    Both the drained area and the heights are sums along downhill paths, so each is solved for the whole grid in
    a dozen pointer-doubling steps instead of walking the paths cell by cell.
    """
    z = z.astype(np.float64).copy()
    bias = np.random.default_rng(seed).uniform(0.75, 1.25, (8, *z.shape))  # breaks up grid-aligned valleys
    keep = fixed.ravel()
    area = np.ones(z.size)
    for _ in range(steps):
        to, dist = _drain(z, cell, bias)
        here = np.arange(z.size)
        to = np.where(keep, here, to)
        root = to == here
        area = np.ones(z.size)
        ptr, live = to.copy(), ~root
        while live.any():  # invariant: a live cell's pointer is exactly 2^k steps downhill
            area = area + np.bincount(ptr[live], weights=area[live], minlength=z.size)
            live, ptr = live & live[ptr], ptr[ptr]
        cut = np.where(root, 0.0, strength * np.sqrt(area) * cell / dist)
        a = np.where(root, z.ravel() + np.where(keep, 0.0, uplift.ravel()), (z.ravel() + uplift.ravel()) / (1 + cut))
        b = np.where(root, 0.0, cut / (1 + cut))
        ptr = to.copy()
        for _ in range(14):
            if not b.any():
                break
            a, b, ptr = a + b * a[ptr], b * b[ptr], ptr[ptr]
        z = a.reshape(z.shape)
        soft = np.pad(z, 1, mode="edge")
        soft = (soft[:-2, 1:-1] + soft[2:, 1:-1] + soft[1:-1, :-2] + soft[1:-1, 2:]) * 0.25
        z = np.where(fixed, z, z + (soft - z) * soften)
    return z, area.reshape(z.shape) * cell * cell


def _dunes(x: np.ndarray, y: np.ndarray, spacing: np.ndarray, seed: int) -> np.ndarray:
    """Wind-blown dunes at three sizes: a long climb, a sharp crest, a short slip face. Metres."""
    wind = (seed % 360) * math.pi / 180.0
    u, v = x * math.cos(wind) + y * math.sin(wind), -x * math.sin(wind) + y * math.cos(wind)
    total = np.zeros_like(x)
    for i, (length, height) in enumerate(((760.0, 52.0), (210.0, 19.0), (58.0, 3.2))):
        bend = _fbm_2d(v / (length * 2.2) + 3.7 * i, u / (length * 4.5), octaves=3, seed=seed + 41 + i)
        f = (u / length + bend * 2.6) % 1.0
        climb = np.clip(f / 0.74, 0.0, 1.0)
        slip = np.clip((1.0 - f) / 0.26, 0.0, 1.0)
        shape = np.minimum(climb ** 1.5, slip ** 0.85)
        size = _fbm_2d(x / (length * 1.7) - 9.0, y / (length * 1.7), octaves=3, seed=seed + 51 + i)
        if i == 0:
            size = size * (0.3 + 0.7 * _smoothstep(150.0, 650.0, np.hypot(x, y)))  # the tile sits between big ones
        total += height * shape * _smoothstep(0.22, 0.68, size) * (1.0 - _smoothstep(length / 9.0, length / 4.0, spacing))
    return total


def _mesas(x: np.ndarray, y: np.ndarray, height: float, seed: int) -> np.ndarray:
    """Flat-topped rock standing out of the sand, with a rubble apron and one ledge."""
    n = _fbm_2d(x / 560.0 + 4.0, y / 560.0, octaves=5, gain=0.48, seed=seed + 71)
    r = np.hypot(x, y)
    n = n - 0.35 * (1.0 - _smoothstep(350.0, 1100.0, r))
    flutes = (_fbm_2d(x / 38.0, y / 38.0, octaves=3, seed=seed + 72, ridged=True) - 0.5) * 0.012
    n = n + flutes
    tall = 0.45 + 0.9 * _fbm_2d(x / 1400.0, y / 1400.0 + 3.0, octaves=2, seed=seed + 73)
    return height * tall * (0.24 * _smoothstep(0.555, 0.625, n) + 0.36 * _smoothstep(0.621, 0.634, n)
                            + 0.40 * _smoothstep(0.665, 0.678, n) + 0.5 * np.maximum(n - 0.68, 0.0))


def _cones(x: np.ndarray, y: np.ndarray, height: float, seed: int) -> np.ndarray:
    """One big volcano on the horizon and a family of cinder cones."""
    rng = np.random.default_rng(seed + 81)
    out = np.zeros_like(x)
    turn = rng.uniform(0.0, math.tau)
    for i in range(11):
        big = i == 0
        away = 2700.0 if big else rng.uniform(420.0, 2900.0)
        a = turn + i * 2.399963
        reach = 1900.0 if big else rng.uniform(150.0, 520.0) * (0.6 + away / 4000.0)
        tall = height * (1.5 if big else 1.0) if big else reach * rng.uniform(0.30, 0.44)
        d = np.hypot(x - away * math.cos(a), y - away * math.sin(a))
        d = d * (1.0 + 0.22 * (_fbm_2d(x / (reach * 0.8), y / (reach * 0.8), octaves=3, seed=seed + 90 + i) - 0.5))
        slope = np.clip(1.0 - d / reach, 0.0, 1.0) ** 1.45
        rim = 0.16 if big else 0.24
        bowl = np.clip(1.0 - d / (reach * rim), 0.0, 1.0)
        top = (1.0 - rim) ** 1.45
        out = np.maximum(out, tall * np.where(d < reach * rim, top - 0.30 * bowl ** 0.8, slope))
    return out


def _lava(x: np.ndarray, y: np.ndarray, seed: int) -> np.ndarray:
    """Old flows: broad lobes with raised rims and a wrinkled crust."""
    wx = x + (_fbm_2d(x / 140.0, y / 140.0, octaves=3, seed=seed + 61) - 0.5) * 150.0
    wy = y + (_fbm_2d(x / 140.0 + 7.0, y / 140.0, octaves=3, seed=seed + 62) - 0.5) * 150.0
    lobes = _fbm_2d(wx / 210.0, wy / 210.0, octaves=3, seed=seed + 63)
    flow = 6.0 * _smoothstep(0.47, 0.56, lobes) + 5.0 * _smoothstep(0.58, 0.65, lobes)
    crust = _fbm_2d(wx / 24.0, wy / 52.0, octaves=4, seed=seed + 64, ridged=True)
    return flow + crust * (1.2 + 2.2 * _smoothstep(0.5, 0.55, lobes))


def _regional(spec: BiomeSpec, style: str, gorge: _Gorge | None) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Heights above the plain and drained area, on the coarse and the fine grid."""
    seed, height = int(spec.terrain.seed), HILL_HEIGHT_M[spec.terrain.landform_type]
    half = float(spec.terrain.size) * 0.5
    x, y = _grid(REACH_M + half, COARSE)
    r = np.hypot(x, y)
    cell = 2 * (REACH_M + half) / (COARSE - 1)
    border = r > REACH_M
    wx = x + (_fbm_2d(x / 700.0 + 5.1, y / 700.0, octaves=3, seed=seed + 301) - 0.5) * 520.0
    wy = y + (_fbm_2d(x / 700.0, y / 700.0 - 8.3, octaves=3, seed=seed + 302) - 0.5) * 520.0
    grain = _fbm_2d(wx / 160.0, wy / 160.0, octaves=4, seed=seed + 303)
    massif = _fbm_2d(wx / 1500.0 + 2.0, wy / 1500.0, octaves=4, seed=seed + 312)

    if style == ARID:
        low = _mesas(x, y, height * 0.8, seed)
        area = np.full_like(low, cell * cell)
    elif style == VOLCANIC:
        low = _cones(x, y, height, seed) + 46.0 * massif * _smoothstep(120.0, 900.0, r) + grain * 10.0
        low, area = carve(low, cell, np.zeros_like(low), 8, strength=0.03, seed=seed, fixed=border | (r + (grain - 0.5) * 200.0 < half * 1.5))
    else:
        # Rivers leave the map along the valley, or gather in the basin the tile sits in.
        floor = np.abs(x - gorge.centre(y)) < 45.0 if gorge else r + (grain - 0.5) * 260.0 < half * 1.9
        rise = _smoothstep(120.0, 1300.0, np.abs(x - gorge.centre(y))) if gorge else _smoothstep(half * 2.0, 1500.0, r)
        uplift = (0.10 + rise) * (0.35 + 1.5 * _smoothstep(0.30, 0.72, massif)) * (1.0 - _smoothstep(0.8, 1.0, r / REACH_M) * 0.6)
        low, area = carve(grain * 40.0 + rise * 30.0 * grain, cell, uplift * 9.0, 110, strength=0.10, seed=seed, fixed=border | floor)
    low = low - float(np.median(low[r < half * 1.6]))
    if style != ARID:
        low = low * (height / max(float(np.percentile(low[~border], 99.7)), 1.0))

    fx, fy = _grid(FINE_HALF_M, FINE)
    fr = np.hypot(fx, fy)
    fcell = 2 * FINE_HALF_M / (FINE - 1)
    at = np.dstack([fx, fy])
    fine = _sample_smooth(low, REACH_M + half, at)
    inside = _smoothstep(FINE_HALF_M, FINE_HALF_M * 0.75, fr)
    if style == ARID:
        return low, _mesas(fx, fy, height * 0.8, seed), area, np.full_like(fine, fcell * fcell)
    steep = np.hypot(*np.gradient(fine, fcell))
    bumps = _fbm_2d(fx / 46.0, fy / 46.0, octaves=5, seed=seed + 321, ridged=True) - 0.45
    fine = fine + bumps * inside * np.clip(steep * 34.0, 2.0, 16.0)
    cut, farea = carve(fine, fcell, np.zeros_like(fine), 9, strength=0.012, seed=seed + 1,
                       fixed=fr > FINE_HALF_M * 0.97, soften=0.05)
    return low, cut, area, farea


class _Gorge:
    """The tile's own river or canyon, carried on past both edges it leaves through, across the whole map."""

    def __init__(self, z_grid: np.ndarray, half: float, seed: int) -> None:
        self.half, self.seed, self.turn = half, seed, seed % 7
        self.across = np.linspace(-half, half, z_grid.shape[1])
        k = max(3, z_grid.shape[1] // 100)
        self.cuts = []
        for row in (z_grid[0], z_grid[-1]):  # +y edge, -y edge
            cut = np.convolve(np.pad(row.astype(np.float64), k, mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), mode="valid")
            low = np.maximum(np.percentile(cut, 35) - cut, 0.0)
            self.cuts.append((cut, float((self.across * low).sum() / max(low.sum(), 1e-9))))
        self.rim = float(np.median([np.percentile(cut, 75) for cut, _ in self.cuts]))

    def centre(self, y: np.ndarray) -> np.ndarray:
        """Where the river runs (x) at this y: straight out of the tile, then in ever wider bends."""
        out = np.maximum(np.abs(y) - self.half, 0.0)
        side = np.where(y >= 0.0, 1.0, -1.0)
        bends = (95.0 * np.sin(out / 210.0 + side * self.turn) * _smoothstep(0.0, 500.0, out)
                 + 330.0 * np.sin(out / 840.0 + 1.3 * side) * _smoothstep(100.0, 1500.0, out))
        start = np.where(y >= 0.0, self.cuts[0][1], self.cuts[1][1])
        inside = self.cuts[1][1] + (self.cuts[0][1] - self.cuts[1][1]) * np.clip(0.5 + y / (2 * self.half), 0.0, 1.0)
        return np.where(out > 0.0, start + bends, inside)

    def height(self, x: np.ndarray, y: np.ndarray, spacing: np.ndarray) -> np.ndarray:
        """Height of the gorge's floor and walls; far above the land once clear of it."""
        out = np.maximum(np.abs(y) - self.half, 0.0)
        wild = _smoothstep(10.0, 160.0, out)
        bays = (_fbm_2d(x / 130.0, y / 130.0, octaves=3, seed=self.seed + 501) - 0.5) * 85.0  # side bays and spurs
        ribs = (_fbm_2d(x / 34.0, y / 34.0, octaves=2, seed=self.seed + 502, ridged=True) - 0.4) * 16.0
        ribs *= 1.0 - _smoothstep(2.5, 6.0, spacing)  # finer than the mesh would only fold into slivers
        wide = 1.0 + wild * 1.5 * _fbm_2d(y / 420.0, y * 0.0 + 3.3, octaves=2, seed=self.seed + 503)
        off = (x - self.centre(y) + wild * (bays + ribs)) / wide
        top, bottom = (np.interp(off + mid, self.across, cut) for cut, mid in self.cuts)
        wall = np.where(y >= 0.0, top, bottom)
        return wall + 0.9 * np.maximum(np.abs(off) - 0.62 * self.half, 0.0)


def build_surroundings(spec: BiomeSpec, z_grid: np.ndarray, water_z: float | None) -> dict[str, Any] | None:
    """Positions and normals in metres, (rings, segments, 3), and masks, or None for landforms in open water.

    ``masks`` (0..1): drainage lines, sheltered hollows, woodland, bare rock.
    """
    if spec.terrain.landform_type not in HILL_HEIGHT_M:
        return None
    style = land_style(spec)
    half, seed = float(spec.terrain.size) * 0.5, int(spec.terrain.seed)
    edge = _perimeter(half)
    n = len(edge)
    radius = np.hypot(edge[:, 0], edge[:, 1])
    outward = edge / radius[:, None]
    edge_z = _sample(z_grid, half, edge)

    # Ring 0 tucks under the tile so no crack can show, ring 1 is the edge itself, then square-ish cells all the way.
    dist = np.concatenate([[-2.0], half * (np.exp(np.linspace(0.0, 1.0, RINGS - 1) * math.log(1.0 + REACH_M / half)) - 1.0),
                           np.geomspace(REACH_M, APRON_M, APRON_RINGS + 1)[1:]])[:, None]
    rings = len(dist)
    spacing = np.broadcast_to((np.maximum(dist, 0.0) + half) * 2 * math.pi / n, (rings, n))
    x = outward[None, :, 0] * (radius[None] + dist)
    y = outward[None, :, 1] * (radius[None] + dist)
    at, r = np.dstack([x, y]), np.hypot(x, y)

    gorge = _Gorge(z_grid, half, seed) if spec.terrain.landform_type in {"VALLEY_RIVER", "CANYON_PLATEAU"} else None
    low, fine, area, farea = _regional(spec, style, gorge)
    near = _smoothstep(FINE_HALF_M * 0.92, FINE_HALF_M * 0.65, r)
    land = _sample_smooth(low, REACH_M + half, at) * (1.0 - near) + _sample_smooth(fine, FINE_HALF_M, at) * near
    drained = np.log10(_sample(area, REACH_M + half, at)) * (1.0 - near) + np.log10(_sample(farea, FINE_HALF_M, at)) * near

    # Small bumps like the tile's own, as strong as they are on the tile.
    grit_f = max(0.02, float(spec.terrain.detail_scale))
    bumps = _tile_bumps(z_grid)
    grit = (_fbm_2d(x * grit_f, y * grit_f, octaves=4, seed=seed + 137) - 0.5) * 5.0 * bumps
    grit *= 1.0 - _smoothstep(4.0, 12.0, spacing)
    rock = np.zeros_like(land)
    if style == ARID:
        rock = _smoothstep(2.0, 14.0, land)
        land = land + _dunes(x, y, spacing, seed) * (1.0 - rock)
    elif style == VOLCANIC:
        # The tile is smoother than fresh lava: let flows reach it raggedly, not along its outline.
        ragged = dist + (_fbm_2d(x / 55.0, y / 55.0, octaves=3, seed=seed + 65) - 0.5) * 150.0
        land = land + _lava(x, y, seed) * (1.0 - _smoothstep(8.0, 24.0, spacing)) * _smoothstep(5.0, 110.0, ragged)
    base = gorge.rim if gorge else float(np.median(edge_z)) if water_z is None else float(water_z) + 3.0
    if style == ARID:
        base -= float(np.mean(land[1]))
    ranges = _fbm_2d(x / 3600.0 + 1.7, y / 3600.0, octaves=5, seed=seed + 401, ridged=True)
    tall = max(240.0, 0.75 * HILL_HEIGHT_M[spec.terrain.landform_type])
    if style == ARID:  # flat-topped here too
        ranges = 0.45 * _smoothstep(0.30, 0.36, ranges) + 0.45 * _smoothstep(0.47, 0.52, ranges) + 0.1
    land = land * (1.0 - _smoothstep(REACH_M, REACH_M * 1.6, dist)) + base + grit
    land = land + tall * (0.35 + 0.9 * ranges) * _smoothstep(REACH_M * 1.02, REACH_M * 2.3, dist)
    if water_z is not None:  # the water plane reaches past the tile, so the land must stay above it there
        floor = float(water_z) + 1.0 + 2.0 * _smoothstep(20.0, 150.0, dist)
        land = floor + 5.0 * np.logaddexp(0.0, (land - floor) / 5.0)

    in_gorge = np.zeros_like(land)
    if gorge:
        cut = gorge.height(x, y, spacing) + grit
        in_gorge = _smoothstep(0.0, 1.5, land - cut)
        land = np.minimum(land, cut)

    # Join: the mismatch at the edge relaxes outward, each wave of it over its own length.
    freq = np.fft.rfftfreq(n) * n
    fade = np.exp(-freq[None] * np.log1p(np.maximum(dist, 0.0) / half) * 1.1)
    fade = fade * np.exp(-np.maximum(dist, 0.0) / (half * 2.4))
    z = land + np.fft.irfft(np.fft.rfft(edge_z - land[1])[None] * fade, n=n, axis=1)
    # Carry the tile's slope over the edge as well as its height, or its outline shows as a crease.
    inside, first = 3.0, int(np.searchsorted(dist[:, 0], 3.0))
    slope_in = (edge_z - _sample(z_grid, half, edge - outward * inside)) / inside
    slope_out = (z[first] - edge_z) / dist[first, 0]
    # Broad slopes only: following every bump would draw streaks fanning out from the tile.
    bend = np.fft.irfft(np.fft.rfft(np.clip(slope_in - slope_out, -0.5, 0.5)) * np.exp(-(freq / 7.0) ** 2), n=n)
    run = np.maximum(dist, 0.0)
    z = z + bend[None] * run * np.exp(-run / 16.0)
    if water_z is not None:
        dry = np.maximum(z, float(water_z) + (edge_z - float(water_z)) * (1.0 - _smoothstep(0.0, 140.0, dist))
                       + 1.2 * _smoothstep(60.0, 150.0, dist) - 400.0 * (1.0 - _smoothstep(60.0, 150.0, dist)))
        z = z * in_gorge + dry * (1.0 - in_gorge)
    z[1] = edge_z - 0.04
    z[0] = _sample(z_grid, half, at[0]) - 0.8

    pos = np.dstack([x, y, z])
    normal = np.cross(np.gradient(pos, axis=0), np.roll(pos, -1, axis=1) - np.roll(pos, 1, axis=1))
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    if normal[..., 2].mean() < 0:
        normal = -normal
    normal[:2] = normal[2]  # the tucked ring would tilt the edge

    up = normal[..., 2]
    mean = z.copy()
    for step in (2, 5, 11):  # height against the average around it: hollows are positive
        mean = (np.roll(mean, step, 1) + np.roll(mean, -step, 1)
                + mean[np.clip(np.arange(rings) + step, 0, rings - 1)] + mean[np.clip(np.arange(rings) - step, 0, rings - 1)]) / 4
    hollow = np.clip(0.5 + (mean - z) / (spacing * 3.0), 0.0, 1.0)
    streams = _smoothstep(3.1, 5.3, drained)
    if style != ARID:
        rock = _smoothstep(0.80, 0.62, up + (hollow - 0.5) * 0.12)
    woods = np.zeros_like(z)
    if has_trees(spec):
        line = base + 0.50 * HILL_HEIGHT_M[spec.terrain.landform_type]  # tree line
        clumps = _fbm_2d(x / 130.0, y / 130.0, octaves=4, seed=seed + 978)
        woods = (_smoothstep(0.70, 0.84, up) * _smoothstep(line + 45.0, line - 45.0, z + (clumps - 0.5) * 160.0)
                 * _smoothstep(0.30, 0.46, clumps + 0.10 * (hollow - 0.5)))
        if water_z is not None:
            woods *= _smoothstep(float(water_z) + 0.8, float(water_z) + 2.2, z)
    fade = 1.0 - _smoothstep(REACH_M * 0.9, REACH_M * 1.2, dist)
    if style == ARID:
        rock = np.maximum(rock * fade, _smoothstep(REACH_M * 1.1, REACH_M * 1.5, dist))
    masks = np.dstack([streams * fade, 0.5 + (hollow - 0.5) * fade, woods, rock])
    return {"positions": pos, "normals": normal, "masks": masks, "near": _near_grid(z, dist[:, 0], half, z_grid)}


def sample_near_height_ue(near: np.ndarray, x_ue_m: float, y_ue_m: float) -> float:
    """Bilinear height sample (metres) from ``near`` grid using Unreal XY coordinates."""
    # near is top-left origin in Blender Y (+Y north -> row 0), so Blender y = -y_ue_m.
    return float(_sample(near, FINE_HALF_M, np.array([[x_ue_m, -y_ue_m]], dtype=np.float64))[0])


def carve_creek_into_surroundings(
    data: dict[str, Any],
    creek_path: dict[str, Any],
    water_z_samples_m: list[float],
    depth_m: float,
    water_surface_offset_m: float,
    half_tile_m: float,
    z_grid: np.ndarray,
) -> dict[str, Any]:
    """Carve an extended creek channel into the surroundings rings, refresh normals/near grid, and clear woodland."""
    pts = creek_path.get("points_m") or []
    if len(pts) < 2 or len(water_z_samples_m) != len(pts):
        return data
    hws = creek_path["half_widths_m"]
    shoulders = creek_path.get("shoulders_m") or [3.0] * len(pts)
    column = max(0.15, float(depth_m) - float(water_surface_offset_m))
    bed_z_samples = [float(wz) - column for wz in water_z_samples_m]
    natural = creek_path.get("natural_reaches")
    if natural:
        arc = creek_path["arc_lengths_m"]
        for i, s in enumerate(arc):
            # Deepen the receiving pool as its banks open up.
            bed_z_samples[i] -= .65 * float(_smoothstep(arc[-1]-35, arc[-1], s))

    pos = data["positions"].copy()
    x = pos[..., 0]
    y_ue = -pos[..., 1]  # surroundings Y is Blender Y; creek_path is Unreal Y
    z = pos[..., 2].copy()

    # Only evaluate vertices within the bounding box of the extended creek + max shoulder.
    xs_p = [float(p[0]) for p in pts]
    ys_p = [float(p[1]) for p in pts]
    pad = max(hws) + max(shoulders) + 12.0
    roi = (x >= min(xs_p) - pad) & (x <= max(xs_p) + pad) & (y_ue >= min(ys_p) - pad) & (y_ue <= max(ys_p) + pad)
    # Keep rings 0 & 1 tucked seamlessly to the inner tile edge.
    roi[:2, :] = False
    if not np.any(roi):
        return data

    rx = x[roi]
    ry = y_ue[roi]
    best_d2 = np.full(rx.shape, 1.0e12, dtype=np.float64)
    best_hw = np.full(rx.shape, float(hws[0]), dtype=np.float64)
    best_sh = np.full(rx.shape, float(shoulders[0]), dtype=np.float64)
    best_bed = np.full(rx.shape, bed_z_samples[0], dtype=np.float64)
    best_wz = np.full(rx.shape, float(water_z_samples_m[0]), dtype=np.float64)

    if natural:
        shelf = np.zeros_like(rx)
    n_seg = len(pts) - 1
    for i in range(n_seg):
        ax, ay = float(pts[i][0]), float(pts[i][1])
        bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
        dx, dy = bx - ax, by - ay
        len_sq = dx * dx + dy * dy
        if len_sq <= 1e-12:
            t = np.zeros_like(rx)
            px, py = ax, ay
        else:
            t = np.clip(((rx - ax) * dx + (ry - ay) * dy) / len_sq, 0.0, 1.0)
            px = ax + t * dx
            py = ay + t * dy
        d2 = (rx - px) ** 2 + (ry - py) ** 2
        closer = d2 < best_d2
        if np.any(closer):
            if natural:
                along = arc[i] + (arc[i+1]-arc[i])*t
                side = np.sign(dx*(ry-py) - dy*(rx-px))
                shelf = np.where(closer, side*np.sin(along/14), shelf)
            best_d2 = np.where(closer, d2, best_d2)
            best_hw = np.where(closer, hws[i] + (hws[i + 1] - hws[i]) * t, best_hw)
            best_sh = np.where(closer, shoulders[i] + (shoulders[i + 1] - shoulders[i]) * t, best_sh)
            best_bed = np.where(closer, bed_z_samples[i] + (bed_z_samples[i + 1] - bed_z_samples[i]) * t, best_bed)
            best_wz = np.where(closer, water_z_samples_m[i] + (water_z_samples_m[i + 1] - water_z_samples_m[i]) * t, best_wz)

    dist = np.sqrt(best_d2)
    if natural:
        # Alternating shallow shelves on opposite banks. Retain the centre depth,
        # stitched seam and full outer containment margin of the exported ribbon.
        edge = np.maximum(np.abs(rx), np.abs(ry)) - half_tile_m
        bar = _smoothstep(6., 35., edge) * _smoothstep(.1, .95, shelf)
        bar *= 1 - _smoothstep(3., 5., best_hw)
        best_hw *= 1 - .16*bar
        best_sh *= 1 - .18*bar
        # Recess the waterline into uneven shelves on the broad pool only.
        # The ribbon and containment lip still extend past every shelf.
        tip_x, tip_y = pts[-1]
        u, v = rx-tip_x, ry-tip_y
        pool = _smoothstep(3.2, 5.8, best_hw) * _smoothstep(2., 5., dist)
        scallop = .5 + .3*np.sin(.57*u + .29*v) + .2*np.cos(.43*v - .19*u)
        best_hw *= 1 - .28*pool*scallop
        best_sh *= 1 - .12*pool*scallop
    # Projection clamps to the last segment, so distance already rounds off each
    # end. Keep full depth through the last sample and blend across that arc.
    inner_t = np.clip(dist / np.maximum(best_hw, 0.2), 0.0, 1.0)
    channel_z = best_bed + (best_wz - best_bed) * (inner_t ** 4) * 0.45
    outer_t = np.clip((dist - best_hw) / np.maximum(best_sh, 0.2), 0.0, 1.0)
    blend = outer_t * outer_t * (3.0 - 2.0 * outer_t)
    z_roi = z[roi]
    raw_target = np.where(dist <= best_hw, channel_z, channel_z * (1.0 - blend) + z_roi * blend)
    carved_roi = np.minimum(z_roi, raw_target)
    # Subtle natural bank-lip containment on cross-slopes so outer ribbon edges stay buried.
    bank_rise = _smoothstep(best_hw, best_hw + np.maximum(best_sh * 0.5, 1.0), dist) * (
        1.0 - _smoothstep(best_hw + best_sh + 1.5, best_hw + best_sh + 7.5, dist)
    )
    bank_floor = best_wz + 0.30
    contained = np.maximum(carved_roi, carved_roi + (bank_floor - carved_roi) * bank_rise)
    carved_roi = np.where(dist <= best_hw, carved_roi, contained)
    z[roi] = carved_roi
    pos[..., 2] = z

    normal = np.cross(np.gradient(pos, axis=0), np.roll(pos, -1, axis=1) - np.roll(pos, 1, axis=1))
    normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
    if normal[..., 2].mean() < 0:
        normal = -normal
    normal[:2] = normal[2]

    masks = data["masks"].copy()
    if natural:
        # Reuse the shader's hollow/weathering channel for mottling. Leave
        # seams, slopes, woodland and the drainage channel itself intact.
        mx, my = x, y_ue
        zone = ((_smoothstep(8., 95., np.maximum(abs(mx), abs(my))-half_tile_m))
                * (1-_smoothstep(470., 740., np.hypot(mx, my)))
                * _smoothstep(.77, .95, normal[..., 2]) * (1-masks[..., 2]))
        zone[roi] *= _smoothstep(0., 6., dist-best_hw)
        meadow = zone > 0
        noise = _fbm_2d(mx[meadow]/34., my[meadow]/34., octaves=3, seed=creek_path["spec"]["seed"]+311)
        shade = masks[..., 1]
        shade[meadow] = np.clip(shade[meadow] + zone[meadow]*(noise-.5)*1.4, 0., 1.)
    # Clear woodland mask in and beside the exterior creek channel so distant trees never stand in water.
    clear_woods = dist < (best_hw + best_sh + 3.5)
    woods_roi = masks[..., 2][roi]
    masks[..., 2][roi] = np.where(clear_woods, 0.0, woods_roi)
    # Mark the exterior channel in the stream drainage channel mask too.
    streams_roi = masks[..., 0][roi]
    masks[..., 0][roi] = np.where(dist < (best_hw + 1.5), np.maximum(streams_roi, 0.85), streams_roi)

    dist_rings = np.concatenate([[-2.0], half_tile_m * (np.exp(np.linspace(0.0, 1.0, RINGS - 1) * math.log(1.0 + REACH_M / half_tile_m)) - 1.0),
                                 np.geomspace(REACH_M, APRON_M, APRON_RINGS + 1)[1:]])
    return {"positions": pos, "normals": normal, "masks": masks,
            "near": _near_grid(z, dist_rings, half_tile_m, z_grid)}


def _near_grid(z: np.ndarray, dist: np.ndarray, half: float, z_grid: np.ndarray) -> np.ndarray:
    """The finished land as a plain square grid (top-left origin), read back from the mesh itself."""
    x, y = _grid(FINE_HALF_M, NEAR_GRID)
    out = np.maximum(np.abs(x), np.abs(y))
    safe = np.maximum(out, 1e-6)
    ex, ey = x / safe * half, y / safe * half
    ring = np.interp(np.hypot(x - ex, y - ey) * (out >= half), dist, np.arange(len(dist)))
    side = np.where(ey <= -half + 1e-6, 0, np.where(ex >= half - 1e-6, 1, np.where(ey >= half - 1e-6, 2, 3)))
    along = np.choose(side, [ex, ey, -ex, -ey])
    seg = (side + (along + half) / (2 * half)) * EDGE_SEGMENTS
    r0, s0 = np.minimum(ring.astype(int), len(dist) - 2), seg.astype(int)
    fr, fs, n = ring - r0, seg - s0, z.shape[1]
    land = ((z[r0, s0 % n] * (1 - fs) + z[r0, (s0 + 1) % n] * fs) * (1 - fr)
            + (z[r0 + 1, s0 % n] * (1 - fs) + z[r0 + 1, (s0 + 1) % n] * fs) * fr)
    return np.where(out < half, _sample(z_grid, half, np.dstack([x, y])), land)


def _tile_bumps(z_grid: np.ndarray) -> float:
    """How bumpy the tile is at walking scale (m): what is left after smoothing over about a tenth of it."""
    step = max(1, z_grid.shape[0] // 128)
    z = z_grid[::step, ::step].astype(np.float64)
    k = 6
    pad = np.pad(z, k, mode="edge")
    total = np.pad(pad.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    w = 2 * k + 1
    mean = (total[w:, w:] - total[:-w, w:] - total[w:, :-w] + total[:-w, :-w]) / (w * w)
    return float(np.clip(np.median(np.abs(z - mean)), 0.05, 1.2))


def has_trees(spec: BiomeSpec) -> bool:
    return any(p.archetype in {"CONIFER_TREE", "BROADLEAF_TREE"} for p in spec.props)


def tree_spots(spec: BiomeSpec, data: dict[str, Any], water_z: float | None, limit: int = 30000) -> np.ndarray:
    """(n, 6) x, y, z in metres, yaw in degrees, scale, and a 0..1 pick between tree kinds."""
    if not has_trees(spec):
        return np.zeros((0, 6))
    rng = np.random.default_rng(int(spec.terrain.seed) + 977)
    pos = data["positions"]
    nxt = np.roll(pos, -1, axis=1)
    a, b, c, e = pos[1:-1], nxt[1:-1], pos[2:], nxt[2:]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=2)
    centre = (a + b + c + e) * 0.25
    away = np.hypot(centre[..., 0], centre[..., 1]) - float(spec.terrain.size) * 0.5
    # Thins out with distance, where the woodland colour of the ground takes over.
    weight = area * data["masks"][1:-1, :, 2] * (1.0 - 0.72 * _smoothstep(150.0, 700.0, away)) * (1.0 - _smoothstep(1100.0, 1900.0, away))
    total = float(weight.sum())
    if total <= 0.0:
        return np.zeros((0, 6))
    count = min(limit, int(total * 0.045))
    pick = rng.choice(weight.size, size=count, p=(weight / total).ravel())
    r, s = np.unravel_index(pick, weight.shape)
    u, v = rng.random((2, count, 1))
    xyz = (a[r, s] * (1 - u) + b[r, s] * u) * (1 - v) + (c[r, s] * (1 - u) + e[r, s] * u) * v
    return np.column_stack([xyz[:, 0], xyz[:, 1], xyz[:, 2] - 0.15, rng.random(count) * 360.0,
                            rng.uniform(0.75, 1.4, count), rng.random(count)])


def encode_surroundings(data: dict[str, Any], trees: np.ndarray) -> bytes:
    """Little-endian, in Unreal cm. Header: magic, int32 rings, segments, trees, grid size, float32 grid half width.

    Then float32 positions and normals, uint8 masks (4 per vertex), float32 near heights (lowest Unreal Y first),
    and float32 tree spots.
    """
    flip = np.array([1.0, -1.0, 1.0])  # Blender +Y is Unreal -Y, so the near grid's row order already fits
    pos, normal, near = data["positions"] * flip * 100.0, data["normals"] * flip, data["near"] * 100.0
    spots = trees * np.array([100.0, -100.0, 100.0, 1.0, 1.0, 1.0])
    return (PACK_MAGIC + np.array([*pos.shape[:2], len(trees), near.shape[0]], dtype="<i4").tobytes()
            + np.array([FINE_HALF_M * 100.0], dtype="<f4").tobytes()
            + pos.astype("<f4").tobytes() + normal.astype("<f4").tobytes()
            + (np.clip(data["masks"], 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8).tobytes()
            + near.astype("<f4").tobytes() + spots.astype("<f4").tobytes())

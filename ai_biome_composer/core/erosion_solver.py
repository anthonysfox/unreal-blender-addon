"""Pure-NumPy hydraulic droplet and vectorized thermal talus erosion solver (zero bpy imports)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from .schema import TerrainSpec


@dataclass
class ErosionResult:
    """Eroded heightmap (meters) plus normalized [0..1] geological masks for shading and scatter."""

    heightmap: np.ndarray  # float32 (H, W)
    flow_mask: np.ndarray  # float32 (H, W) in [0.0, 1.0]: hydraulic drainage / gully accumulation
    talus_mask: np.ndarray  # float32 (H, W) in [0.0, 1.0]: deposited scree / sediment aprons
    wear_mask: np.ndarray  # float32 (H, W) in [0.0, 1.0]: scoured bedrock / ridge & cliff erosion


def get_erosion_grid_resolution(performance_tier: str = "BALANCED") -> int:
    """Return erosion grid resolution matched cleanly to FAST / BALANCED / CINEMATIC performance tiers."""
    tier = (performance_tier or "BALANCED").strip().upper()
    if tier == "FAST":
        return 128
    if tier in {"CINEMATIC", "HIGH"}:
        return 256
    return 192


def get_erosion_params(
    terrain_spec: TerrainSpec,
    performance_tier: str = "BALANCED",
) -> dict[str, Any]:
    """Derive biome-agnostic hydraulic & thermal erosion parameters from landform_type, strength, and tier."""
    tier = (performance_tier or "BALANCED").strip().upper()
    if tier == "FAST":
        base_droplets = 12_000
    elif tier in {"CINEMATIC", "HIGH"}:
        base_droplets = 45_000
    else:
        base_droplets = 28_000

    strength = max(0.0, min(1.0, float(getattr(terrain_spec, "erosion_strength", 0.65))))
    user_talus = max(22.0, min(52.0, float(getattr(terrain_spec, "talus_angle_deg", 36.0))))
    lf = (getattr(terrain_spec, "landform_type", "VALLEY_RIVER") or "VALLEY_RIVER").strip().upper()

    if lf in {"CANYON_PLATEAU", "RIDGE_PEAKS"}:
        landform_talus = 41.0
        thermal_iters = 30
        erosion_rate = 0.34
        deposition_rate = 0.28
        thermal_relax = 0.24
        brush_radius = 2
    elif lf == "CRATER_CALDERA":
        landform_talus = 40.0
        thermal_iters = 28
        erosion_rate = 0.28
        deposition_rate = 0.35
        thermal_relax = 0.25
        brush_radius = 2
    elif lf == "ROLLING_PLAINS":
        landform_talus = 30.0
        thermal_iters = 22
        erosion_rate = 0.18
        deposition_rate = 0.38
        thermal_relax = 0.22
        brush_radius = 3
    elif lf == "COAST_ISLAND":
        landform_talus = 37.0
        thermal_iters = 24
        erosion_rate = 0.26
        deposition_rate = 0.32
        thermal_relax = 0.22
        brush_radius = 2
    elif lf == "BASIN_POND":
        landform_talus = 32.0
        thermal_iters = 16
        erosion_rate = 0.16
        deposition_rate = 0.36
        thermal_relax = 0.20
        brush_radius = 3
    else:
        # VALLEY_RIVER
        landform_talus = 36.0
        thermal_iters = 24
        erosion_rate = 0.30
        deposition_rate = 0.32
        thermal_relax = 0.22
        brush_radius = 2

    # Respect explicit user/AI talus angle while nudging default 36.0 toward landform geology
    if abs(user_talus - 36.0) < 0.5:
        eff_talus_deg = landform_talus
    else:
        eff_talus_deg = 0.72 * user_talus + 0.28 * landform_talus

    scaled_iters = max(12, min(36, int(round(thermal_iters * (0.65 + 0.45 * strength)))))
    scaled_droplets = max(1000, int(round(base_droplets * (0.45 + 0.55 * strength)))) if strength > 0.01 else 0

    return {
        "strength": strength,
        "talus_angle_deg": max(22.0, min(52.0, eff_talus_deg)),
        "thermal_iterations": scaled_iters,
        "thermal_relaxation": thermal_relax * (0.45 + 0.55 * strength),
        "num_droplets": scaled_droplets,
        "erosion_rate": erosion_rate * (0.40 + 0.65 * strength),
        "deposition_rate": deposition_rate,
        "brush_radius": brush_radius,
        "max_steps": 36,
        "inertia": 0.08,
        "capacity_factor": 4.2,
        "min_slope": 0.012,
        "evaporation": 0.024,
        "gravity": 4.0,
    }


def _smooth_3x3(arr: np.ndarray, passes: int = 1) -> np.ndarray:
    """Fast separable 3x3 binomial smoothing with edge clamping."""
    out = arr.astype(np.float32, copy=True)
    for _ in range(max(0, int(passes))):
        p = np.pad(out, 1, mode="edge")
        horiz = 0.25 * p[:, :-2] + 0.50 * p[:, 1:-1] + 0.25 * p[:, 2:]
        out = (0.25 * horiz[:-2, :] + 0.50 * horiz[1:-1, :] + 0.25 * horiz[2:, :]).astype(np.float32)
    return out


def _normalize_geological_mask(
    raw_mask: np.ndarray,
    log_gain: float = 4.0,
    percentile: float = 98.0,
    smooth_passes: int = 1,
    min_denom: float = 0.08,
) -> np.ndarray:
    """Normalize positive accumulation mask smoothly via log1p + 98th-percentile clamp to [0.0, 1.0]."""
    clean = np.maximum(np.nan_to_num(raw_mask, nan=0.0, posinf=0.0, neginf=0.0), 0.0).astype(np.float32)
    if smooth_passes > 0 and clean.shape[0] >= 3 and clean.shape[1] >= 3:
        clean = _smooth_3x3(clean, passes=smooth_passes)
    logged = np.log1p(clean * float(log_gain))
    max_val = float(np.max(logged))
    if max_val <= 1e-7:
        return np.zeros_like(clean, dtype=np.float32)
    hi = float(np.percentile(logged, percentile))
    denom = max(hi, max_val * 0.25, float(min_denom), 1e-6)
    return np.clip(logged / denom, 0.0, 1.0).astype(np.float32)


# 8-neighbor offsets: (dy, dx, distance_multiplier)
_NEIGHBORS_8: tuple[tuple[int, int, float], ...] = (
    (-1, 0, 1.0),
    (1, 0, 1.0),
    (0, -1, 1.0),
    (0, 1, 1.0),
    (-1, -1, math.sqrt(2.0)),
    (-1, 1, math.sqrt(2.0)),
    (1, -1, math.sqrt(2.0)),
    (1, 1, math.sqrt(2.0)),
)


def apply_thermal_erosion(
    heightmap: np.ndarray,
    cell_size: float,
    talus_angle_deg: float = 36.0,
    iterations: int = 24,
    relaxation: float = 0.20,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized 8-neighbor np.roll thermal talus slippage returning (eroded_h, talus_deposit, bedrock_wear)."""
    h = np.asarray(heightmap, dtype=np.float32).copy()
    rows, cols = h.shape
    talus_acc = np.zeros((rows, cols), dtype=np.float32)
    wear_acc = np.zeros((rows, cols), dtype=np.float32)

    if rows < 3 or cols < 3 or iterations <= 0 or relaxation <= 1e-5:
        return h, talus_acc, wear_acc

    c_size = max(0.05, float(cell_size))
    tan_angle = math.tan(math.radians(max(10.0, min(75.0, float(talus_angle_deg)))))
    rate = max(0.02, min(0.42, float(relaxation)))

    # Prebuild non-wrapping boundary masks for each np.roll shift so opposite tile edges never wrap toroidally
    valid_masks: list[np.ndarray] = []
    thresholds: list[float] = []
    for dy, dx, dist_mult in _NEIGHBORS_8:
        m = np.ones((rows, cols), dtype=np.float32)
        if dy == -1:
            m[0, :] = 0.0
        elif dy == 1:
            m[-1, :] = 0.0
        if dx == -1:
            m[:, 0] = 0.0
        elif dx == 1:
            m[:, -1] = 0.0
        valid_masks.append(m)
        thresholds.append(tan_angle * c_size * dist_mult)

    for _ in range(int(iterations)):
        excess_list: list[np.ndarray] = []
        max_excess = np.zeros((rows, cols), dtype=np.float32)
        total_excess = np.zeros((rows, cols), dtype=np.float32)

        for (dy, dx, _dm), vmask, thresh in zip(_NEIGHBORS_8, valid_masks, thresholds):
            # Neighbor at (y + dy, x + dx) rolled onto (y, x)
            nbr = np.roll(h, shift=(-dy, -dx), axis=(0, 1))
            diff = (h - nbr) * vmask
            exc = np.maximum(diff - thresh, 0.0)
            excess_list.append(exc)
            total_excess += exc
            np.maximum(max_excess, exc, out=max_excess)

        active = total_excess > 1e-6
        if not np.any(active):
            break

        # Move at most half of max_excess scaled by relaxation so slopes converge smoothly without checkerboard oscillation
        outflow = np.where(active, rate * 0.5 * max_excess, 0.0).astype(np.float32)
        inv_total = np.where(active, 1.0 / np.maximum(total_excess, 1e-7), 0.0).astype(np.float32)

        inflow = np.zeros((rows, cols), dtype=np.float32)
        for (dy, dx, _dm), exc in zip(_NEIGHBORS_8, excess_list):
            share = outflow * (exc * inv_total)
            # Push share onto downhill neighbor at (y + dy, x + dx)
            inflow += np.roll(share, shift=(dy, dx), axis=(0, 1))

        h = h - outflow + inflow
        wear_acc += outflow
        talus_acc += np.maximum(inflow - outflow * 0.35, 0.0)

    return h, talus_acc, wear_acc


def _build_brush_offsets(radius: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Precompute normalized circular erosion brush offsets (dy, dx, weight) for radius 2-3 cells."""
    r = max(1, min(4, int(radius)))
    dys: list[int] = []
    dxs: list[int] = []
    ws: list[float] = []
    r_outer = float(r) + 0.65
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            dist = math.hypot(float(dx), float(dy))
            if dist <= r_outer:
                w = max(0.0, 1.0 - dist / r_outer)
                if w > 1e-4:
                    dys.append(dy)
                    dxs.append(dx)
                    ws.append(w)
    w_arr = np.asarray(ws, dtype=np.float32)
    w_arr /= float(np.sum(w_arr))
    return (
        np.asarray(dys, dtype=np.int32),
        np.asarray(dxs, dtype=np.int32),
        w_arr,
    )


def apply_hydraulic_erosion(
    heightmap: np.ndarray,
    cell_size: float,
    num_droplets: int = 28_000,
    seed: int = 42,
    erosion_rate: float = 0.28,
    deposition_rate: float = 0.30,
    brush_radius: int = 2,
    max_steps: int = 44,
    inertia: float = 0.08,
    capacity_factor: float = 4.2,
    min_slope: float = 0.012,
    evaporation: float = 0.024,
    gravity: float = 4.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Batched vectorized hydraulic droplet erosion returning (eroded_h, flow_acc, deposit_acc, scour_acc)."""
    h = np.asarray(heightmap, dtype=np.float32).copy()
    rows, cols = h.shape
    flow_acc = np.zeros((rows, cols), dtype=np.float32)
    deposit_acc = np.zeros((rows, cols), dtype=np.float32)
    scour_acc = np.zeros((rows, cols), dtype=np.float32)

    if rows < 6 or cols < 6 or num_droplets <= 0:
        return h, flow_acc, deposit_acc, scour_acc

    # Normalize working elevation into grid-cell units so droplet physics stay scale-invariant across any size/height
    c_size = max(0.05, float(cell_size))
    h_grid = (h / c_size).astype(np.float32)

    rng = np.random.default_rng(int(seed))
    b_dy, b_dx, b_w = _build_brush_offsets(brush_radius)
    pad = max(2, int(brush_radius) + 1)

    max_x = float(cols - 1 - pad)
    max_y = float(rows - 1 - pad)
    min_xy = float(pad)
    if max_x <= min_xy + 1.0 or max_y <= min_xy + 1.0:
        min_xy = 1.0
        max_x = float(cols - 2)
        max_y = float(rows - 2)

    batch_size = min(9000, max(1500, int(num_droplets // 6) or int(num_droplets)))
    remaining = int(num_droplets)
    n_cells = rows * cols
    flat_h = h_grid.ravel()
    flat_flow = flow_acc.ravel()
    flat_dep = deposit_acc.ravel()
    flat_scour = scour_acc.ravel()
    b_dy_col = b_dy[:, None]
    b_dx_col = b_dx[:, None]
    b_w_col = b_w[:, None]

    while remaining > 0:
        n_cur = min(batch_size, remaining)
        remaining -= n_cur

        px = rng.uniform(min_xy, max_x, size=n_cur).astype(np.float32)
        py = rng.uniform(min_xy, max_y, size=n_cur).astype(np.float32)
        dir_x = np.zeros(n_cur, dtype=np.float32)
        dir_y = np.zeros(n_cur, dtype=np.float32)
        speed = np.ones(n_cur, dtype=np.float32)
        water = np.ones(n_cur, dtype=np.float32)
        sediment = np.zeros(n_cur, dtype=np.float32)
        alive = np.ones(n_cur, dtype=bool)

        for step_idx in range(int(max_steps)):
            if not np.any(alive):
                break

            idx_alive = np.flatnonzero(alive)
            ax = px[idx_alive]
            ay = py[idx_alive]

            x0 = ax.astype(np.int32)
            y0 = ay.astype(np.int32)
            fx = ax - x0
            fy = ay - y0

            i00 = y0 * cols + x0
            i10 = i00 + 1
            i01 = i00 + cols
            i11 = i01 + 1

            h00 = flat_h[i00]
            h10 = flat_h[i10]
            h01 = flat_h[i01]
            h11 = flat_h[i11]

            # Bilinear height and gradient at current position
            omx = 1.0 - fx
            omy = 1.0 - fy
            w00 = omx * omy
            w10 = fx * omy
            w01 = omx * fy
            w11 = fx * fy
            h_old = h00 * w00 + h10 * w10 + h01 * w01 + h11 * w11

            gx = (h10 - h00) * omy + (h11 - h01) * fy
            gy = (h01 - h00) * omx + (h11 - h10) * fx

            # Accumulate water passage into flow_mask (skip step 0 uniform spawn rain noise so channels stand out!)
            if step_idx >= 2:
                flow_contrib = water[idx_alive] * np.minimum(speed[idx_alive], 2.5)
                flow_idx = np.concatenate((i00, i10, i01, i11))
                flow_w = np.concatenate((flow_contrib * w00, flow_contrib * w10, flow_contrib * w01, flow_contrib * w11))
                flat_flow += np.bincount(flow_idx, weights=flow_w, minlength=n_cells).astype(np.float32)

            # Update direction with inertia and slight micro-jitter on dead-flat cells
            ndx = dir_x[idx_alive] * inertia - gx * (1.0 - inertia)
            ndy = dir_y[idx_alive] * inertia - gy * (1.0 - inertia)
            dlen = np.hypot(ndx, ndy)
            flat_dir = dlen < 1e-6
            if np.any(flat_dir):
                rand_ang = rng.uniform(0.0, math.tau, size=int(np.sum(flat_dir))).astype(np.float32)
                ndx[flat_dir] = np.cos(rand_ang)
                ndy[flat_dir] = np.sin(rand_ang)
                dlen[flat_dir] = 1.0
            ndx /= dlen
            ndy /= dlen

            nx = ax + ndx
            ny = ay + ndy

            # Retire droplets leaving the safe interior domain
            in_bounds = (nx >= min_xy) & (nx < max_x) & (ny >= min_xy) & (ny < max_y)
            if not np.all(in_bounds):
                dead_local = ~in_bounds
                alive[idx_alive[dead_local]] = False
                if not np.any(in_bounds):
                    break
                idx_alive = idx_alive[in_bounds]
                ax = ax[in_bounds]
                ay = ay[in_bounds]
                nx = nx[in_bounds]
                ny = ny[in_bounds]
                ndx = ndx[in_bounds]
                ndy = ndy[in_bounds]
                x0 = x0[in_bounds]
                y0 = y0[in_bounds]
                i00 = i00[in_bounds]
                i10 = i10[in_bounds]
                i01 = i01[in_bounds]
                i11 = i11[in_bounds]
                w00 = w00[in_bounds]
                w10 = w10[in_bounds]
                w01 = w01[in_bounds]
                w11 = w11[in_bounds]
                h_old = h_old[in_bounds]

            # Bilinear height at new position
            nx0 = nx.astype(np.int32)
            ny0 = ny.astype(np.int32)
            nfx = nx - nx0
            nfy = ny - ny0
            ni00 = ny0 * cols + nx0
            nh_new = (
                flat_h[ni00] * ((1.0 - nfx) * (1.0 - nfy))
                + flat_h[ni00 + 1] * (nfx * (1.0 - nfy))
                + flat_h[ni00 + cols] * ((1.0 - nfx) * nfy)
                + flat_h[ni00 + cols + 1] * (nfx * nfy)
            )

            dh = nh_new - h_old
            cur_sed = sediment[idx_alive]
            cur_spd = speed[idx_alive]
            cur_wat = water[idx_alive]

            cap = np.maximum(-dh, min_slope) * cur_spd * cur_wat * capacity_factor
            depositing = (cur_sed > cap) | (dh > 0.0)

            # 1. Deposition branch (pits or sediment over-capacity)
            if np.any(depositing):
                dep_amt = np.where(
                    dh > 0.0,
                    np.minimum(dh, cur_sed),
                    (cur_sed - cap) * deposition_rate,
                )
                dep_amt = np.maximum(dep_amt, 0.0) * depositing.astype(np.float32)
                cur_sed = cur_sed - dep_amt

                dep_idx = np.concatenate((i00, i10, i01, i11))
                dep_w = np.concatenate((dep_amt * w00, dep_amt * w10, dep_amt * w01, dep_amt * w11))
                dep_grid = np.clip(
                    np.bincount(dep_idx, weights=dep_w, minlength=n_cells), 0.0, 0.35
                ).astype(np.float32)
                flat_h += dep_grid
                flat_dep += dep_grid * c_size

            # 2. Erosion branch (scouring channel with multi-cell circular brush in one vectorized bincount pass!)
            eroding = ~depositing
            if np.any(eroding):
                er_idx = np.flatnonzero(eroding)
                er_amt = np.minimum((cap[er_idx] - cur_sed[er_idx]) * erosion_rate, -dh[er_idx] * 0.92)
                er_amt = np.maximum(er_amt, 0.0)
                cur_sed[er_idx] += er_amt

                by = np.clip(y0[er_idx][None, :] + b_dy_col, 0, rows - 1)
                bx = np.clip(x0[er_idx][None, :] + b_dx_col, 0, cols - 1)
                b_flat = (by * cols + bx).ravel()
                b_delta = (b_w_col * er_amt[None, :]).ravel()
                scour_grid = np.clip(
                    np.bincount(b_flat, weights=b_delta, minlength=n_cells), 0.0, 0.35
                ).astype(np.float32)
                flat_h -= scour_grid
                flat_scour += scour_grid * c_size

            # Advance droplet state
            px[idx_alive] = nx
            py[idx_alive] = ny
            dir_x[idx_alive] = ndx
            dir_y[idx_alive] = ndy
            sediment[idx_alive] = cur_sed
            speed[idx_alive] = np.sqrt(np.clip(cur_spd * cur_spd - dh * gravity, 0.04, 16.0))
            water[idx_alive] = cur_wat * (1.0 - evaporation)
            alive[idx_alive] = water[idx_alive] > 0.05

    eroded_meters = (h_grid * c_size).astype(np.float32)
    return eroded_meters, flow_acc, deposit_acc, scour_acc


def _build_perimeter_taper(rows: int, cols: int, border_cells: int = 4) -> np.ndarray:
    """Smooth [0..1] window that pins the outermost ring to 0.0 so perimeter stitching stays airtight."""
    b = max(1, min(border_cells, min(rows, cols) // 6))
    ry = np.minimum(np.arange(rows, dtype=np.float32), np.arange(rows - 1, -1, -1, dtype=np.float32))
    rx = np.minimum(np.arange(cols, dtype=np.float32), np.arange(cols - 1, -1, -1, dtype=np.float32))
    ty = np.clip(ry / float(b), 0.0, 1.0)
    tx = np.clip(rx / float(b), 0.0, 1.0)
    ty = ty * ty * (3.0 - 2.0 * ty)
    tx = tx * tx * (3.0 - 2.0 * tx)
    return np.minimum(ty[:, None], tx[None, :]).astype(np.float32)


def solve_terrain_erosion(
    heightmap: np.ndarray,
    terrain_spec: TerrainSpec,
    performance_tier: str = "BALANCED",
) -> ErosionResult:
    """Run coupled hydraulic droplet + vectorized thermal talus erosion and return normalized geological masks."""
    h0 = np.asarray(heightmap, dtype=np.float32)
    if h0.ndim != 2:
        raise ValueError(f"Expected 2D heightmap array, got shape {h0.shape}")

    rows, cols = h0.shape
    params = get_erosion_params(terrain_spec, performance_tier=performance_tier)
    strength = float(params["strength"])

    if strength <= 0.01 or rows < 6 or cols < 6:
        zeros = np.zeros((rows, cols), dtype=np.float32)
        return ErosionResult(heightmap=h0.copy(), flow_mask=zeros, talus_mask=zeros.copy(), wear_mask=zeros.copy())

    cell_size = float(terrain_spec.size) / float(max(1, max(rows, cols) - 1))

    # Stage 1: Primary hydraulic gully carving (75% of droplets)
    n_drop_1 = int(round(params["num_droplets"] * 0.75))
    n_drop_2 = max(0, int(params["num_droplets"]) - n_drop_1)

    h1, flow_1, dep_1, scour_1 = apply_hydraulic_erosion(
        h0,
        cell_size=cell_size,
        num_droplets=n_drop_1,
        seed=int(terrain_spec.seed) + 101,
        erosion_rate=params["erosion_rate"],
        deposition_rate=params["deposition_rate"],
        brush_radius=params["brush_radius"],
        max_steps=params["max_steps"],
        inertia=params["inertia"],
        capacity_factor=params["capacity_factor"],
        min_slope=params["min_slope"],
        evaporation=params["evaporation"],
        gravity=params["gravity"],
    )

    # Stage 2: Vectorized thermal slippage sharpens cliff lips and builds cliff-base talus/scree aprons
    h2, th_talus, th_wear = apply_thermal_erosion(
        h1,
        cell_size=cell_size,
        talus_angle_deg=params["talus_angle_deg"],
        iterations=params["thermal_iterations"],
        relaxation=params["thermal_relaxation"],
    )

    # Stage 3: Finishing hydraulic pass carves natural drainage rills across newly deposited talus fans
    if n_drop_2 > 0:
        h3, flow_2, dep_2, scour_2 = apply_hydraulic_erosion(
            h2,
            cell_size=cell_size,
            num_droplets=n_drop_2,
            seed=int(terrain_spec.seed) + 709,
            erosion_rate=params["erosion_rate"] * 0.75,
            deposition_rate=params["deposition_rate"] * 1.10,
            brush_radius=params["brush_radius"],
            max_steps=params["max_steps"],
            inertia=params["inertia"],
            capacity_factor=params["capacity_factor"],
            min_slope=params["min_slope"],
            evaporation=params["evaporation"],
            gravity=params["gravity"],
        )
    else:
        h3 = h2
        flow_2 = dep_2 = scour_2 = np.zeros_like(h0)

    # Pin outermost perimeter ring smoothly to h0 so Distant Horizon stitching never sees a boundary step
    taper = _build_perimeter_taper(rows, cols, border_cells=4)
    eroded_h = (h0 + (h3 - h0) * taper).astype(np.float32)

    raw_flow = (flow_1 + flow_2 * 1.15) * taper
    raw_talus = (th_talus * 1.45 + (dep_1 + dep_2) * 0.85) * taper
    raw_wear = (th_wear * 1.15 + (scour_1 + scour_2) * 1.25) * taper

    mask_scale = max(0.25, min(1.0, strength))
    flow_mask = np.clip(
        _normalize_geological_mask(raw_flow, log_gain=0.65, percentile=98.0, smooth_passes=1, min_denom=0.10) * mask_scale,
        0.0,
        1.0,
    ).astype(np.float32)
    talus_mask = np.clip(
        _normalize_geological_mask(raw_talus, log_gain=10.0, percentile=98.0, smooth_passes=1, min_denom=0.12) * mask_scale,
        0.0,
        1.0,
    ).astype(np.float32)
    wear_mask = np.clip(
        _normalize_geological_mask(raw_wear, log_gain=9.0, percentile=98.0, smooth_passes=1, min_denom=0.12) * mask_scale,
        0.0,
        1.0,
    ).astype(np.float32)

    return ErosionResult(
        heightmap=eroded_h,
        flow_mask=flow_mask,
        talus_mask=talus_mask,
        wear_mask=wear_mask,
    )

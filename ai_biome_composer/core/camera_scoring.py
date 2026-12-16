"""Pure-Python 15-ray camera frustum composition scorer and Top-3 distinct preset selector."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .schema import CameraPresetSpec


@dataclass
class CameraRaySample:
    """Single ray result from a 5x3 frustum probe (row 0=top sky, 1=mid horizon, 2=lower foreground)."""

    hit: bool
    distance: float
    hit_x: float
    hit_y: float
    hit_z: float
    hit_name: str
    row: int
    col: int


def score_camera_candidate(
    samples: list[CameraRaySample],
    forward_xy: tuple[float, float],
    sun_dir_xy: tuple[float, float],
    terrain_size: float,
    has_water: bool,
    landmark_visible: bool = False,
    landmark_third_offset: float | None = None,
) -> float:
    """Score a 5x3 (15-ray) camera candidate for composition, depth, sky, water, landmarks, and cross-lighting."""
    if not samples:
        return -1_000_000.0

    # 1. Hard reject: close lens obstruction (any center/inner ray < 4.0m, or outer corner < 1.8m)
    for s in samples:
        if not s.hit:
            continue
        if s.col in {1, 2, 3} and s.distance < 4.0:
            return -1_000_000.0
        if s.distance < 1.8:
            return -1_000_000.0

    # 2. Hard reject: tile edge / void on lower or mid horizon rows (outer 8% border of hero terrain_size,
    # allowing Distant Horizon AND continuous open-water AI_Biome_Surface_Plane hits!)
    edge_limit = float(terrain_size) * 0.42
    for s in samples:
        if s.row in {1, 2}:
            if not s.hit:
                return -1_000_000.0
            if s.hit_name not in {"AI_Biome_Distant_Horizon", "AI_Biome_Surface_Plane"} and max(abs(s.hit_x), abs(s.hit_y)) > edge_limit:
                return -1_000_000.0

    score = 0.0
    total = float(len(samples))

    # 3. Multi-plane depth layering & geological relief (foreground 8-22m -> midground 22-65m -> far ridge/distant vista 65m+)
    hit_dists = [s.distance for s in samples if s.hit]
    if hit_dists:
        has_near = any(8.0 <= d < 22.0 for d in hit_dists)
        has_mid = any(22.0 <= d < 65.0 for d in hit_dists)
        has_far = any(d >= 65.0 for d in hit_dists)
        score += 8.5 * (int(has_near) + int(has_mid) + int(has_far))
        if has_near and has_mid and has_far:
            score += 8.0
        if any(s.hit and s.hit_name == "AI_Biome_Distant_Horizon" for s in samples):
            score += 6.0
        spread = max(hit_dists) - min(hit_dists)
        score += min(6.0, spread / 10.0)
        # Reward vertical geological relief so dry canyons, dunes, peaks & spires score evenly with water views
        hit_zs = [s.hit_z for s in samples if s.hit]
        if len(hit_zs) >= 3:
            z_relief = max(hit_zs) - min(hit_zs)
            score += min(12.0, max(0.0, z_relief * 0.75))
        if max(hit_dists) < 14.0:
            score -= 16.0

    # Penalize views staring into a close bare perimeter berm blocking the upper background
    close_top_hits = sum(
        1
        for s in samples
        if s.row == 0 and s.hit and s.distance < 38.0 and s.hit_name == "AI_Biome_Terrain"
    )
    if close_top_hits >= 3:
        score -= 26.0

    # Penalize views staring dead-on into a close perpendicular wall (< 28m across >= 4 mid-horizon rays)
    close_mid_wall_hits = sum(1 for s in samples if s.row == 1 and s.hit and s.distance < 28.0)
    if close_mid_wall_hits >= 4:
        score -= 34.0

    # Penalize featureless distant flat foregrounds (>60% bare flat ground in row 2 with zero nearby <18m foreground anchors)
    row2_hits = [s for s in samples if s.row == 2 and s.hit]
    if row2_hits:
        row2_bare_terrain = sum(1 for s in row2_hits if s.hit_name == "AI_Biome_Terrain")
        row2_zs = [s.hit_z for s in row2_hits]
        row2_flat = (max(row2_zs) - min(row2_zs)) < 1.6
        no_nearby_fg = all(s.distance > 18.0 for s in row2_hits)
        if (row2_bare_terrain / float(len(row2_hits))) > 0.60 and row2_flat and no_nearby_fg:
            score -= 22.0

    # 4. Sky balance: reward healthy 18%-40% sky-hit ratio (primarily in top row)
    sky_hits = sum(1 for s in samples if not s.hit)
    sky_ratio = sky_hits / total
    top_sky = sum(1 for s in samples if s.row == 0 and not s.hit)
    if 0.18 <= sky_ratio <= 0.40:
        score += 22.0
    elif sky_ratio == 0.0:
        score -= 14.0
    elif sky_ratio < 0.18:
        score += 22.0 * (sky_ratio / 0.18)
    elif sky_ratio <= 0.55:
        score += 22.0 * max(0.0, 1.0 - (sky_ratio - 0.40) / 0.15)
    else:
        score -= 12.0
    if top_sky >= 2:
        score += 4.0

    # 5. Balanced water framing (when water is active): modest reward so dry landmarks/ridges still compete evenly
    if has_water:
        water_hits = [s for s in samples if s.hit and s.hit_name == "AI_Biome_Surface_Plane"]
        lower_mid_water = sum(1 for s in water_hits if s.row in {1, 2})
        water_ratio = len(water_hits) / total
        if 0.12 <= water_ratio <= 0.38:
            score += 14.0
        elif water_ratio == 0.0:
            score -= 3.0
        elif water_ratio < 0.12:
            score += 14.0 * (water_ratio / 0.12)
        elif water_ratio <= 0.55:
            score += 14.0 * max(0.0, 1.0 - (water_ratio - 0.38) / 0.17)
        else:
            score -= 10.0
        if lower_mid_water >= 2:
            score += 2.0

    # 6. Hero landmark priority sightline + Rule-of-Thirds horizontal offset bonus
    if landmark_visible:
        score += 42.0
        if landmark_third_offset is not None:
            third_err = abs(abs(float(landmark_third_offset)) - 0.33)
            score += max(0.0, 1.0 - third_err / 0.35) * 14.0

    # 7. Lighting angle: reward cross-lighting & soft semi-backlighting (60-135 deg) over flat front lighting (< 30 deg)
    fx, fy = forward_xy
    sx, sy = sun_dir_xy
    flen = math.hypot(fx, fy)
    slen = math.hypot(sx, sy)
    if flen > 1e-5 and slen > 1e-5:
        cos_a = max(-1.0, min(1.0, (fx * sx + fy * sy) / (flen * slen)))
        ang_deg = math.degrees(math.acos(cos_a))
        if 60.0 <= ang_deg <= 135.0:
            score += 22.0 * (1.0 - abs(ang_deg - 95.0) / 85.0)
        elif 135.0 < ang_deg <= 165.0:
            score += 12.0
        elif 30.0 <= ang_deg < 60.0:
            score += 6.0
        elif ang_deg < 30.0:
            score -= 18.0
        else:
            score -= 4.0

    return round(score, 3)


def _wrapped_angle_diff_deg(yaw_a: float, yaw_b: float) -> float:
    diff = abs(yaw_a - yaw_b) % math.tau
    if diff > math.pi:
        diff = math.tau - diff
    return math.degrees(diff)


def select_top_distinct_cameras(
    candidates: list[CameraPresetSpec],
    count: int = 3,
    min_dist: float = 14.0,
    min_yaw_deg: float = 40.0,
) -> list[CameraPresetSpec]:
    """Select up to `count` highest-scoring spatially or angularly distinct camera presets."""
    if not candidates:
        return []
    ordered = sorted(candidates, key=lambda c: c.score, reverse=True)
    valid = [c for c in ordered if c.score > -500_000.0]
    pool = valid if valid else ordered

    selected: list[CameraPresetSpec] = []
    for cand in pool:
        if len(selected) >= count:
            break
        distinct = True
        for prev in selected:
            dist = math.sqrt(
                (cand.location[0] - prev.location[0]) ** 2
                + (cand.location[1] - prev.location[1]) ** 2
                + (cand.location[2] - prev.location[2]) ** 2
            )
            yaw_diff = _wrapped_angle_diff_deg(cand.rotation_euler[2], prev.rotation_euler[2])
            if dist < min_dist and yaw_diff < min_yaw_deg:
                distinct = False
                break
        if distinct:
            selected.append(cand)

    if len(selected) < count:
        for cand in pool:
            if len(selected) >= count:
                break
            if cand not in selected:
                selected.append(cand)
    return selected



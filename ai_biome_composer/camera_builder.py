"""Multi-candidate depsgraph camera scorer, landform vista generator, and Top-3 preset switcher."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import Any

from .schema import AtmosphereSpec, CameraPresetSpec, PropLayerSpec, TerrainSpec

logger = logging.getLogger("ai_biome_composer")

try:
    import bpy
    from mathutils import Euler, Vector

    _HAS_BLENDER = True
except ImportError:  # Allows pure-Python camera scorer unit testing outside Blender
    bpy = None  # type: ignore[assignment]
    Euler = None  # type: ignore[assignment]
    Vector = None  # type: ignore[assignment]
    _HAS_BLENDER = False

if _HAS_BLENDER:
    from .node_utils import link_object_exclusively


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

    # 2. Hard reject: tile edge / void on lower or mid horizon rows (outer 8% border of hero terrain_size, allowing Distant Horizon hits!)
    edge_limit = float(terrain_size) * 0.42
    for s in samples:
        if s.row in {1, 2}:
            if not s.hit:
                return -1_000_000.0
            if s.hit_name != "AI_Biome_Distant_Horizon" and max(abs(s.hit_x), abs(s.hit_y)) > edge_limit:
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


def apply_camera_preset(
    scene: "bpy.types.Scene",
    cam_obj: "bpy.types.Object",
    preset: CameraPresetSpec,
) -> None:
    """Apply a CameraPresetSpec (location, rotation, lens, auto-focused DoF) to AI_Biome_Camera."""
    cam_obj.location = Vector(preset.location)
    cam_obj.rotation_euler = Euler(preset.rotation_euler, "XYZ")
    cam_obj.data.lens = max(18.0, min(85.0, float(preset.lens)))
    if hasattr(cam_obj.data, "dof"):
        cam_obj.data.dof.use_dof = True
        cam_obj.data.dof.focus_distance = max(4.0, min(95.0, float(preset.focus_distance)))
        cam_obj.data.dof.aperture_fstop = 5.6
    scene.camera = cam_obj


def _probe_candidate_frustum(
    scene: "bpy.types.Scene",
    depsgraph: Any,
    cam_pos: "Vector",
    target: "Vector",
    lens_mm: float,
    max_ray_dist: float,
) -> tuple[list[CameraRaySample], "Euler", float]:
    """Cast a 5x3 (15-ray) frustum from cam_pos aimed at target; returns (samples, rotation_euler, center_hit_dist)."""
    fwd = target - cam_pos
    if fwd.length < 1e-4:
        fwd = Vector((0.0, 1.0, 0.0))
    fwd.normalize()

    rot_quat = fwd.to_track_quat("-Z", "Y")
    rot_euler = rot_quat.to_euler("XYZ")
    rot_mat = rot_quat.to_matrix()

    half_tan_x = 18.0 / max(15.0, float(lens_mm))
    half_tan_y = half_tan_x * (9.0 / 16.0)

    col_fracs = (-0.72, -0.36, 0.0, 0.36, 0.72)
    row_fracs = (0.62, 0.04, -0.56)

    samples: list[CameraRaySample] = []
    center_hit_dist = max(12.0, min(65.0, (target - cam_pos).length))

    for r_idx, ry in enumerate(row_fracs):
        for c_idx, cx in enumerate(col_fracs):
            local_dir = Vector((cx * half_tan_x, ry * half_tan_y, -1.0)).normalized()
            world_dir = (rot_mat @ local_dir).normalized()
            hit, hit_loc, _norm, _poly, hit_obj, _mat = scene.ray_cast(
                depsgraph,
                cam_pos + world_dir * 0.05,
                world_dir,
                distance=max_ray_dist,
            )
            if hit:
                dist = (hit_loc - cam_pos).length
                h_name = hit_obj.name if hit_obj is not None else ""
                samples.append(
                    CameraRaySample(
                        hit=True,
                        distance=dist,
                        hit_x=float(hit_loc.x),
                        hit_y=float(hit_loc.y),
                        hit_z=float(hit_loc.z),
                        hit_name=h_name,
                        row=r_idx,
                        col=c_idx,
                    )
                )
                if r_idx == 1 and c_idx == 2:
                    center_hit_dist = dist
            else:
                samples.append(
                    CameraRaySample(
                        hit=False,
                        distance=max_ray_dist,
                        hit_x=0.0,
                        hit_y=0.0,
                        hit_z=0.0,
                        hit_name="",
                        row=r_idx,
                        col=c_idx,
                    )
                )

    return samples, rot_euler, center_hit_dist


def _collect_order1_landmarks(
    depsgraph: Any,
    prop_layers: list[PropLayerSpec] | None,
    terrain_size: float,
) -> list["Vector"]:
    """Gather world-space positions of placed order-1 primary landmark instances inside the interior 75% bounds."""
    order1_prefixes: set[str] = set()
    for lyr in prop_layers or ():
        if getattr(lyr, "scatter_order", 2) == 1:
            order1_prefixes.add(f"AI_Biome_Props_{lyr.name}")

    if not order1_prefixes:
        return []

    order1_proto_names: set[str] = set()
    for col_name in order1_prefixes:
        col = bpy.data.collections.get(col_name)
        if col is not None:
            for obj in col.objects:
                order1_proto_names.add(obj.name)

    limit = terrain_size * 0.375
    landmarks: list[Vector] = []
    for inst in depsgraph.object_instances:
        if not inst.is_instance:
            continue
        src_obj = inst.object
        if src_obj is None:
            continue
        base_name = getattr(getattr(src_obj, "original", src_obj), "name", src_obj.name)
        if base_name not in order1_proto_names and not any(base_name.startswith(p) for p in order1_prefixes):
            continue
        loc = inst.matrix_world.to_translation()
        if abs(loc.x) <= limit and abs(loc.y) <= limit:
            if all((loc - prev).length > 4.0 for prev in landmarks):
                landmarks.append(loc.copy())
        if len(landmarks) >= 16:
            break
    return landmarks


def _get_sun_horizontal_dir(atmo: AtmosphereSpec | None) -> tuple[float, float]:
    """Compute horizontal sun travel direction from AI_Biome_Key_Sun or AtmosphereSpec.sun_rotation_deg."""
    sun_obj = bpy.data.objects.get("AI_Biome_Key_Sun")
    if sun_obj is not None and sun_obj.type == "LIGHT" and not sun_obj.hide_viewport:
        light_dir = sun_obj.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0))
        if math.hypot(light_dir.x, light_dir.y) > 1e-4:
            return (float(light_dir.x), float(light_dir.y))
    az = math.radians(atmo.sun_rotation_deg if atmo is not None else 55.0)
    return (math.sin(az), math.cos(az))


def _generate_camera_candidates(
    terrain_spec: TerrainSpec,
    dry_cells: list[tuple[float, float, float]],
    water_cells: list[tuple[float, float, float]],
    landmarks: list["Vector"],
    focal_center: "Vector",
    basin_floor_z: float,
    has_water: bool,
    has_surface: bool,
    water_z: float,
    sample_ground_fn: Any,
) -> list[tuple[str, "Vector", "Vector", "Vector | None"]]:
    """Generate 24-36 candidate viewpoints across Hero Landmark, Shoreline/Coastal/Open Vista, and Valley Overlook."""
    raw_candidates: list[tuple[str, Vector, Vector, Vector | None]] = []
    interior_lim = terrain_spec.size * 0.38

    # Archetype A: Hero Landmark (Rule of Thirds)
    for lm_idx, lm in enumerate(landmarks[:4]):
        for v_idx, ang_off in enumerate((-1.15, 0.35, 1.85)):
            dist = 14.0 + (v_idx * 6.0) + (lm_idx % 2) * 3.0
            base_ang = math.atan2(focal_center.y - lm.y, focal_center.x - lm.x) + math.pi + ang_off
            cx = lm.x + math.cos(base_ang) * dist
            cy = lm.y + math.sin(base_ang) * dist
            if abs(cx) > interior_lim or abs(cy) > interior_lim:
                continue
            ok, gz, is_w = sample_ground_fn(cx, cy)
            if not ok or is_w or (has_surface and gz <= water_z + 1.4):
                continue
            cam_pos = Vector((cx, cy, max(gz + 2.1, water_z + 1.8 if has_surface else gz + 2.1)))
            to_lm = lm - cam_pos
            fwd_lm = Vector((to_lm.x, to_lm.y, 0.0)).normalized() if math.hypot(to_lm.x, to_lm.y) > 0.1 else Vector((0.0, 1.0, 0.0))
            right_lm = Vector((fwd_lm.y, -fwd_lm.x, 0.0))
            side_sign = 1.0 if ((lm_idx + v_idx) % 2 == 0) else -1.0
            lat_shift = dist * 0.20 * side_sign
            target = Vector((
                lm.x + fwd_lm.x * 16.0 + right_lm.x * lat_shift,
                lm.y + fwd_lm.y * 16.0 + right_lm.y * lat_shift,
                max(lm.z + 1.6, focal_center.z + 0.6),
            ))
            raw_candidates.append(("Hero Landmark", cam_pos, target, lm + Vector((0.0, 0.0, 1.8))))

    # Archetype B: Coastal Cliff Vista / Shoreline Eye-Level / Open Horizon Vista
    lf_key = (terrain_spec.landform_type or "VALLEY_RIVER").strip().upper()
    if lf_key == "COAST_ISLAND" and dry_cells:
        sorted_high = sorted(dry_cells, key=lambda p: p[2], reverse=True)
        coastal_perches = sorted_high[: max(8, len(sorted_high) // 4)]
        coastal_perches.sort(key=lambda item: math.atan2(item[1], item[0]))
        c_stride = max(1, len(coastal_perches) // 10)
        for idx in range(0, len(coastal_perches), c_stride):
            if len(raw_candidates) >= 24:
                break
            cx, cy, cz = coastal_perches[idx]
            outward = Vector((cx, cy, 0.0))
            if outward.length < 3.0:
                outward = Vector((0.0, 1.0, 0.0))
            outward.normalize()
            tangent = Vector((-outward.y, outward.x, 0.0))
            look_dir = (outward * 0.72 + tangent * 0.69).normalized()
            cam_pos = Vector((cx, cy, max(cz + 2.2, water_z + 2.0 if has_surface else cz + 2.2)))
            target = Vector((
                cx + look_dir.x * (terrain_spec.size * 0.30),
                cy + look_dir.y * (terrain_spec.size * 0.30),
                max(water_z + 0.5, cz - 1.5),
            ))
            raw_candidates.append(("Coastal Cliff Vista", cam_pos, target, None))
    elif has_water and water_cells:
        shore_banks: list[tuple[float, float, float, float]] = []
        for dx, dy, dz in dry_cells:
            if dz < water_z + 0.35 or dz > water_z + 6.5:
                continue
            d_water = min(math.hypot(dx - wx, dy - wy) for wx, wy, _ in water_cells)
            if 3.0 <= d_water <= 12.0:
                shore_banks.append((dx, dy, dz, d_water))
        shore_banks.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
        stride = max(1, len(shore_banks) // 12)
        for idx in range(0, len(shore_banks), stride):
            if len(raw_candidates) >= 24:
                break
            sx, sy, sz, _dw = shore_banks[idx]
            eye_z = max(sz + 2.1, water_z + 1.65)
            cam_pos = Vector((sx, sy, eye_z))
            across = Vector((focal_center.x - sx, focal_center.y - sy, 0.0))
            if across.length < 2.0:
                continue
            across.normalize()
            target = Vector((
                focal_center.x + across.x * (terrain_spec.size * 0.14),
                focal_center.y + across.y * (terrain_spec.size * 0.14),
                max(water_z + 1.5, terrain_spec.height_scale * 0.28),
            ))
            raw_candidates.append(("Shoreline Eye-Level", cam_pos, target, None))
    elif dry_cells:
        outer_dry = [
            (dx, dy, dz)
            for dx, dy, dz in dry_cells
            if math.hypot(dx - focal_center.x, dy - focal_center.y) >= terrain_spec.size * 0.16
        ] or dry_cells
        outer_dry.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
        d_stride = max(1, len(outer_dry) // 12)
        for idx in range(0, len(outer_dry), d_stride):
            if len(raw_candidates) >= 24:
                break
            dx, dy, dz = outer_dry[idx]
            cam_pos = Vector((dx, dy, dz + 2.1))
            across = Vector((focal_center.x - dx, focal_center.y - dy, 0.0))
            if across.length < 4.0:
                continue
            across.normalize()
            target = Vector((
                focal_center.x + across.x * (terrain_spec.size * 0.18),
                focal_center.y + across.y * (terrain_spec.size * 0.18),
                max(dz + 0.4, focal_center.z + 1.2),
            ))
            raw_candidates.append(("Open Horizon Vista", cam_pos, target, None))

    # Archetype C: Valley Overlook
    overlooks = [
        (dx, dy, dz)
        for dx, dy, dz in dry_cells
        if (basin_floor_z + 5.0) <= dz <= (basin_floor_z + 14.0)
    ]
    if len(overlooks) < 8 and dry_cells:
        sorted_dry = sorted(dry_cells, key=lambda p: p[2], reverse=True)
        overlooks = sorted_dry[: max(8, len(sorted_dry) // 3)]

    overlooks.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
    ov_stride = max(1, len(overlooks) // 12)
    for idx in range(0, len(overlooks), ov_stride):
        if len(raw_candidates) >= 36:
            break
        ox, oy, oz = overlooks[idx]
        cam_pos = Vector((ox, oy, oz + 2.4))
        to_ctr = Vector((focal_center.x - ox, focal_center.y - oy, 0.0))
        if to_ctr.length < 6.0:
            continue
        to_ctr.normalize()
        target = Vector((
            focal_center.x + to_ctr.x * (terrain_spec.size * 0.12),
            focal_center.y + to_ctr.y * (terrain_spec.size * 0.12),
            max(basin_floor_z + 1.2, terrain_spec.height_scale * 0.28),
        ))
        raw_candidates.append(("Valley Overlook", cam_pos, target, None))

    if not raw_candidates:
        fb_x = terrain_spec.size * 0.06
        fb_y = -terrain_spec.size * 0.34
        ok, gz, _ = sample_ground_fn(fb_x, fb_y)
        cam_z = max((gz if ok else terrain_spec.height_scale * 0.30) + 2.2, water_z + 1.8 if has_surface else 2.2)
        raw_candidates.append((
            "Valley Overlook",
            Vector((fb_x, fb_y, cam_z)),
            Vector((0.0, terrain_spec.size * 0.16, max(water_z + 1.0, terrain_spec.height_scale * 0.28))),
            None,
        ))

    return raw_candidates


def setup_hero_camera(
    scene: "bpy.types.Scene",
    terrain_spec: TerrainSpec,
    focal_length: float,
    collection: "bpy.types.Collection",
    atmosphere: AtmosphereSpec | None = None,
    prop_layers: list[PropLayerSpec] | None = None,
    name: str = "AI_Biome_Camera",
) -> "bpy.types.Object":
    """Evaluate 24-36 depsgraph candidates across 3 shot archetypes, apply #1, and store Top 3 presets."""
    cam_obj = bpy.data.objects.get(name)
    if cam_obj is None or cam_obj.type != "CAMERA":
        cam_data = bpy.data.cameras.new(name=f"{name}_Data")
        cam_obj = bpy.data.objects.new(name, cam_data)
    link_object_exclusively(cam_obj, collection)

    cinematic_lens = max(20.0, min(75.0, float(focal_length or 38.0)))
    cam_obj.data.lens = cinematic_lens
    cam_obj.data.clip_start = 0.2
    cam_obj.data.clip_end = max(3500.0, terrain_spec.size * 22.0)

    has_water = atmosphere is not None and atmosphere.water_type == "WATER"
    has_surface = atmosphere is not None and atmosphere.water_type != "NONE"
    water_z = (terrain_spec.height_scale * atmosphere.water_level_ratio) if has_surface else -100.0
    sun_dir_xy = _get_sun_horizontal_dir(atmosphere)
    max_ray_dist = max(2200.0, terrain_spec.size * 12.0)

    helper_restore: list[tuple[Any, bool]] = []
    for h_name in ("AI_Biome_Fog_Domain", "AI_Biome_Cloud_Gobo"):
        h_obj = bpy.data.objects.get(h_name)
        if h_obj is not None:
            helper_restore.append((h_obj, bool(h_obj.hide_viewport)))
            h_obj.hide_viewport = True

    top_presets: list[CameraPresetSpec] = []
    try:
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()

        landmarks = _collect_order1_landmarks(depsgraph, prop_layers, terrain_spec.size)

        grid_n = 12
        half_span = terrain_spec.size * 0.35
        ray_top_z = terrain_spec.height_scale * 3.0 + 60.0
        dry_cells: list[tuple[float, float, float]] = []
        water_cells: list[tuple[float, float, float]] = []

        for iy in range(grid_n):
            gy = -half_span + (2.0 * half_span) * (iy / float(grid_n - 1))
            for ix in range(grid_n):
                gx = -half_span + (2.0 * half_span) * (ix / float(grid_n - 1))
                hit, hloc, _n, _p, hobj, _m = scene.ray_cast(
                    depsgraph,
                    Vector((gx, gy, ray_top_z)),
                    Vector((0.0, 0.0, -1.0)),
                    distance=ray_top_z + 120.0,
                )
                if not hit:
                    continue
                is_water_hit = hobj is not None and hobj.name == "AI_Biome_Surface_Plane"
                if is_water_hit or (has_surface and hloc.z <= water_z + 0.35):
                    water_cells.append((gx, gy, float(hloc.z)))
                else:
                    dry_cells.append((gx, gy, float(hloc.z)))

        scene_cx, scene_cy = 0.0, 0.0
        scene_cz = terrain_spec.height_scale * 0.32
        if water_cells:
            wx_c = sum(p[0] for p in water_cells) / len(water_cells)
            wy_c = sum(p[1] for p in water_cells) / len(water_cells)
            scene_cx = wx_c * 0.50
            scene_cy = wy_c * 0.50
            scene_cz = max(water_z + 0.9, terrain_spec.height_scale * 0.28)
        if landmarks:
            lm_cx = sum(p.x for p in landmarks) / len(landmarks)
            lm_cy = sum(p.y for p in landmarks) / len(landmarks)
            lm_cz = sum(p.z for p in landmarks) / len(landmarks)
            focal_center = Vector((
                lm_cx * 0.65 + scene_cx * 0.35,
                lm_cy * 0.65 + scene_cy * 0.35,
                max(scene_cz, lm_cz + 1.2),
            ))
        else:
            focal_center = Vector((scene_cx, scene_cy, scene_cz))

        min_dry_z = min((p[2] for p in dry_cells), default=max(0.0, water_z))
        basin_floor_z = max(water_z, min_dry_z)

        def _sample_ground_z(x: float, y: float) -> tuple[bool, float, bool]:
            hit, hloc, _n, _p, hobj, _m = scene.ray_cast(
                depsgraph,
                Vector((x, y, ray_top_z)),
                Vector((0.0, 0.0, -1.0)),
                distance=ray_top_z + 120.0,
            )
            if not hit:
                return False, 0.0, False
            is_w = (hobj is not None and hobj.name == "AI_Biome_Surface_Plane") or (has_surface and hloc.z <= water_z + 0.25)
            return True, float(hloc.z), is_w

        raw_candidates = _generate_camera_candidates(
            terrain_spec=terrain_spec,
            dry_cells=dry_cells,
            water_cells=water_cells,
            landmarks=landmarks,
            focal_center=focal_center,
            basin_floor_z=basin_floor_z,
            has_water=has_water,
            has_surface=has_surface,
            water_z=water_z,
            sample_ground_fn=_sample_ground_z,
        )

        scored: list[CameraPresetSpec] = []
        half_tan_x = 18.0 / max(15.0, cinematic_lens)

        for label, cam_pos, target, lm_ref in raw_candidates[:36]:
            samples, rot_euler, center_hit_dist = _probe_candidate_frustum(
                scene,
                depsgraph,
                cam_pos,
                target,
                cinematic_lens,
                max_ray_dist,
            )
            fwd = (target - cam_pos).normalized()

            lm_visible = False
            lm_third_off: float | None = None
            focus_dist = center_hit_dist
            check_lms = [lm_ref] if lm_ref is not None else [p + Vector((0.0, 0.0, 1.8)) for p in landmarks[:6]]
            right_vec = Vector((fwd.y, -fwd.x, 0.0))
            if right_vec.length > 1e-4:
                right_vec.normalize()
            for lm_pt in check_lms:
                if lm_pt is None:
                    continue
                to_lm = lm_pt - cam_pos
                lm_dist = to_lm.length
                if lm_dist < 10.0 or lm_dist > 50.0:
                    continue
                lm_dir = to_lm / lm_dist
                fwd_dot = lm_dir.dot(fwd)
                if fwd_dot <= 0.65:
                    continue
                lat_ratio = (lm_dir.dot(right_vec) / max(0.2, fwd_dot)) / max(0.1, half_tan_x)
                if abs(lat_ratio) > 0.70:
                    continue
                hit, hloc, _n, _p, _o, _m = scene.ray_cast(
                    depsgraph,
                    cam_pos + lm_dir * 0.1,
                    lm_dir,
                    distance=lm_dist + 2.5,
                )
                if not hit or (hloc - cam_pos).length >= lm_dist - 2.8:
                    lm_visible = True
                    lm_third_off = lat_ratio
                    focus_dist = lm_dist
                    break

            sc = score_camera_candidate(
                samples=samples,
                forward_xy=(float(fwd.x), float(fwd.y)),
                sun_dir_xy=sun_dir_xy,
                terrain_size=terrain_spec.size,
                has_water=has_water,
                landmark_visible=lm_visible,
                landmark_third_offset=lm_third_off,
            )
            scored.append(
                CameraPresetSpec(
                    label=label,
                    location=(float(cam_pos.x), float(cam_pos.y), float(cam_pos.z)),
                    rotation_euler=(float(rot_euler.x), float(rot_euler.y), float(rot_euler.z)),
                    lens=cinematic_lens,
                    focus_distance=max(6.0, min(85.0, float(focus_dist))),
                    score=sc,
                )
            )

        top_presets = select_top_distinct_cameras(scored, count=3, min_dist=14.0, min_yaw_deg=40.0)
    finally:
        for h_obj, was_hidden in helper_restore:
            try:
                h_obj.hide_viewport = was_hidden
            except Exception as exc:
                logger.debug("Failed restoring helper visibility for %s: %s", getattr(h_obj, "name", "?"), exc)

    if top_presets:
        apply_camera_preset(scene, cam_obj, top_presets[0])
        logger.info(
            "Selected Camera 1/%d: %s (score=%.1f, focus=%.1fm)",
            len(top_presets),
            top_presets[0].label,
            top_presets[0].score,
            top_presets[0].focus_distance,
        )

    props = getattr(scene, "ai_biome", None)
    if props is not None:
        if hasattr(props, "camera_presets_json"):
            props.camera_presets_json = json.dumps([p.to_dict() for p in top_presets])
        if hasattr(props, "active_camera_index"):
            props.active_camera_index = 0

    return cam_obj

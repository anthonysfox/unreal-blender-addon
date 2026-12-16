"""Blender 5.0-5.3+ depsgraph camera candidate sampler, auto-focus DoF, and Top-3 preset switcher."""

from __future__ import annotations

import json
import logging
import math
from typing import Any

import bpy
from mathutils import Euler, Vector

from ..core.camera_scoring import (
    CameraRaySample,
    score_camera_candidate,
    select_top_distinct_cameras,
)
from ..core.schema import AtmosphereSpec, CameraPresetSpec, CompositionSpec, PropLayerSpec, TerrainSpec
from .node_graph import link_object_exclusively

logger = logging.getLogger("ai_biome_composer")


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
    composition: CompositionSpec | None = None,
) -> list[tuple[str, "Vector", "Vector", "Vector | None"]]:
    """Generate 24-36 candidate viewpoints across Composition Intent, Hero Landmark, Shoreline, and Valley Overlook."""
    raw_candidates: list[tuple[str, Vector, Vector, Vector | None]] = []
    interior_lim = terrain_spec.size * 0.38

    # Archetype 0: AI Spatial Composition Intent (camera_approach_xy -> focal_point_xy honoring camera_style)
    if composition is not None:
        half_t = float(terrain_spec.size) * 0.5
        fx = float(composition.focal_point_xy[0]) * half_t
        fy = float(composition.focal_point_xy[1]) * half_t
        ax = float(composition.camera_approach_xy[0]) * half_t
        ay = float(composition.camera_approach_xy[1]) * half_t
        ok_f, fz, _ = sample_ground_fn(fx, fy)
        focal_pt = Vector((fx, fy, (fz if ok_f else focal_center.z) + 1.8))

        base_vec = Vector((fx - ax, fy - ay, 0.0))
        if base_vec.length >= 4.0:
            fwd_c = base_vec.normalized()
            right_c = Vector((fwd_c.y, -fwd_c.x, 0.0))
            c_style = (composition.camera_style or "EYE_LEVEL").strip().upper()
            if c_style == "LOW_ANGLE_HERO":
                eye_heights = (1.15, 1.35, 1.50)
                shot_label = "Composed Hero Low-Angle"
            elif c_style == "OVERLOOK":
                eye_heights = (6.5, 9.0, 11.5)
                shot_label = "Composed Overlook"
            else:
                eye_heights = (1.85, 2.15, 2.40)
                shot_label = "Composed Approach"

            offsets = (
                (0.0, 0.0),
                (-6.0, 0.0),
                (6.0, 0.0),
                (-11.0, 5.0),
                (11.0, 5.0),
                (0.0, -7.0),
                (0.0, 7.0),
            )
            for idx_o, (lat_o, fwd_o) in enumerate(offsets):
                cx = ax + right_c.x * lat_o + fwd_c.x * fwd_o
                cy = ay + right_c.y * lat_o + fwd_c.y * fwd_o
                if abs(cx) > terrain_spec.size * 0.43 or abs(cy) > terrain_spec.size * 0.43:
                    continue
                ok_c, gz, is_w = sample_ground_fn(cx, cy)
                if not ok_c or is_w or (has_surface and gz <= water_z + 0.8):
                    continue
                eye_h = eye_heights[idx_o % len(eye_heights)]
                cam_pos = Vector((cx, cy, max(gz + eye_h, water_z + 1.5 if has_surface else gz + eye_h)))
                target = Vector((
                    fx + fwd_c.x * 12.0,
                    fy + fwd_c.y * 12.0,
                    focal_pt.z + (0.6 if c_style == "LOW_ANGLE_HERO" else -0.4 if c_style == "OVERLOOK" else 0.0),
                ))
                raw_candidates.append((shot_label, cam_pos, target, focal_pt))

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
        # One-sided coastline (ocean on -X, beach around X~=0, cliffs rising on +X):
        # Place beach & lower-bluff candidates aimed diagonally ALONG the coastline curve slightly inland (+X)
        # so the sea cliffs & black-sand beach occupy ~45-55% of frame while open ocean swells fill the rest!
        beach_cells = [
            (dx, dy, dz)
            for dx, dy, dz in dry_cells
            if (water_z + 0.5 <= dz <= water_z + 6.5 if has_surface else True)
            and abs(dx) <= terrain_spec.size * 0.34
        ]
        if not beach_cells:
            beach_cells = sorted(dry_cells, key=lambda p: p[2])[: max(8, len(dry_cells) // 3)]
        beach_cells.sort(key=lambda item: item[1])
        b_stride = max(1, len(beach_cells) // 8)
        for step_i, idx in enumerate(range(0, len(beach_cells), b_stride)):
            if len(raw_candidates) >= 22:
                break
            cx, cy, cz = beach_cells[idx]
            along_y = 1.0 if cy < 0.0 else -1.0
            # Diagonal coastal sweep: strongly along the beach/headland curve (±Y) + slightly inland (+X) toward the sea cliffs
            look_dir = Vector((0.46 if step_i % 2 == 0 else 0.32, along_y * (0.89 if step_i % 2 == 0 else 0.95), 0.0)).normalized()
            cam_pos = Vector((cx, cy, max(cz + 2.1, water_z + 1.8 if has_surface else cz + 2.1)))
            target = Vector((
                cx + look_dir.x * (terrain_spec.size * 0.36),
                cy + look_dir.y * (terrain_spec.size * 0.36),
                max(water_z + 3.2, cz + terrain_spec.height_scale * 0.16),
            ))
            raw_candidates.append(("Coastal Cliff Sweep", cam_pos, target, None))

        # Plus 3-4 elevated headland overlooks looking diagonally back down the beach & sea cliffs
        sorted_high = sorted(dry_cells, key=lambda p: p[2], reverse=True)[: max(6, len(dry_cells) // 5)]
        h_stride = max(1, len(sorted_high) // 4)
        for idx in range(0, len(sorted_high), h_stride):
            if len(raw_candidates) >= 26:
                break
            cx, cy, cz = sorted_high[idx]
            along_y = 1.0 if cy < 0.0 else -1.0
            look_dir = Vector((-0.38, along_y * 0.92, 0.0)).normalized()
            cam_pos = Vector((cx, cy, max(cz + 2.4, water_z + 3.0 if has_surface else cz + 2.4)))
            target = Vector((
                cx + look_dir.x * (terrain_spec.size * 0.34),
                cy + look_dir.y * (terrain_spec.size * 0.34),
                max(water_z + 1.4, cz - terrain_spec.height_scale * 0.22),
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
        stride = max(1, len(shore_banks) // 10)
        for step_i, idx in enumerate(range(0, len(shore_banks), stride)):
            if len(raw_candidates) >= 26:
                break
            sx, sy, sz, _dw = shore_banks[idx]
            eye_z = max(sz + 2.1, water_z + 1.65)
            cam_pos = Vector((sx, sy, eye_z))
            across = Vector((focal_center.x - sx, focal_center.y - sy, 0.0))
            if across.length < 2.0:
                continue
            across.normalize()
            # Alternate between across-water views and sweeping diagonal shoreline / river-corridor shots toward the distant horizon!
            if step_i % 2 == 1:
                tangent = Vector((-across.y, across.x, 0.0)) * (1.0 if (step_i % 4 == 1) else -1.0)
                if lf_key == "VALLEY_RIVER":
                    river_dir = Vector((0.0, 1.0 if sy < 0.0 else -1.0, 0.0))
                    sweep_dir = (river_dir * 0.78 + across * 0.22).normalized()
                else:
                    sweep_dir = (tangent * 0.72 + across * 0.69).normalized()
                target = Vector((
                    sx + sweep_dir.x * (terrain_spec.size * 0.42),
                    sy + sweep_dir.y * (terrain_spec.size * 0.42),
                    max(water_z + 1.8, terrain_spec.height_scale * 0.24),
                ))
                raw_candidates.append(("Shoreline Sweep", cam_pos, target, None))
            else:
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

    # Archetype C: Valley / Canyon Overlook (both radial basin overlooks AND corridor-aligned longitudinal vistas!)
    overlooks = [
        (dx, dy, dz)
        for dx, dy, dz in dry_cells
        if (basin_floor_z + 4.5) <= dz <= (basin_floor_z + 18.0)
    ]
    if len(overlooks) < 8 and dry_cells:
        sorted_dry = sorted(dry_cells, key=lambda p: p[2], reverse=True)
        overlooks = sorted_dry[: max(8, len(sorted_dry) // 3)]

    # Estimate principal low-elevation corridor axis (defaults to Y axis along meandering canyon/river channels)
    low_cells = water_cells if len(water_cells) >= 4 else sorted(dry_cells, key=lambda p: p[2])[: max(6, len(dry_cells) // 4)]
    corr_ax, corr_ay = 0.0, 1.0
    corr_cx, corr_cy = float(focal_center.x), float(focal_center.y)
    if len(low_cells) >= 4:
        corr_cx = sum(p[0] for p in low_cells) / len(low_cells)
        corr_cy = sum(p[1] for p in low_cells) / len(low_cells)
        sxx = sum((p[0] - corr_cx) ** 2 for p in low_cells)
        syy = sum((p[1] - corr_cy) ** 2 for p in low_cells)
        sxy = sum((p[0] - corr_cx) * (p[1] - corr_cy) for p in low_cells)
        theta = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
        corr_ax, corr_ay = math.cos(theta), math.sin(theta)

    # C1. Corridor-aligned sweeping vistas looking DOWN the length of the canyon / valley / ridge pass
    corridor_perches = sorted(
        overlooks,
        key=lambda p: abs((p[0] - corr_cx) * corr_ax + (p[1] - corr_cy) * corr_ay),
        reverse=True,
    )
    cp_stride = max(1, len(corridor_perches) // 8)
    for idx in range(0, len(corridor_perches), cp_stride):
        if len(raw_candidates) >= 32:
            break
        ox, oy, oz = corridor_perches[idx]
        cam_pos = Vector((ox, oy, oz + 2.3))
        proj = (ox - corr_cx) * corr_ax + (oy - corr_cy) * corr_ay
        dir_sign = -1.0 if proj >= 0.0 else 1.0
        look_ahead = terrain_spec.size * 0.36
        tx = corr_cx + corr_ax * (proj + dir_sign * look_ahead) * 0.65
        ty = corr_cy + corr_ay * (proj + dir_sign * look_ahead) * 0.65
        tz = max(basin_floor_z + 1.8, min(oz - 1.2, terrain_spec.height_scale * 0.34))
        if math.hypot(tx - ox, ty - oy) >= 12.0:
            raw_candidates.append(("Canyon Corridor Vista" if lf_key == "CANYON_PLATEAU" else "Valley Overlook", cam_pos, Vector((tx, ty, tz)), None))

    # C2. Radial basin / plateau overlooks
    overlooks.sort(key=lambda item: math.atan2(item[1] - focal_center.y, item[0] - focal_center.x))
    ov_stride = max(1, len(overlooks) // 10)
    for idx in range(0, len(overlooks), ov_stride):
        if len(raw_candidates) >= 42:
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
    composition: CompositionSpec | None = None,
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
            composition=composition,
        )

        scored: list[CameraPresetSpec] = []
        half_tan_x = 18.0 / max(15.0, cinematic_lens)

        for label, cam_pos, target, lm_ref in raw_candidates[:42]:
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

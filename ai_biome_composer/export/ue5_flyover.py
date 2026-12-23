"""Animated camera flights over a biome, as a Level Sequence that can be played, edited and rendered.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal). Units are cm and degrees.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any, Callable

Height = Callable[[float, float], "float | None"]
Key = tuple[float, tuple[float, float, float], tuple[float, float, float]]  # seconds, place, (roll, pitch, yaw)

STYLES = ("Sweep in", "Parallax lateral truck", "Orbit", "Follow the valley", "Low river skim")
_STYLE_ALIASES = {
    "establishing reveal": "Sweep in",
    "parallax lateral truck": "Parallax lateral truck",
    "controlled partial orbit": "Orbit",
    "partial orbit": "Orbit",
    "leading-line river/valley glide": "Follow the valley",
    "valley river glide": "Follow the valley",
}
FPS = 24
DEFAULT_SHOT_SECONDS = 10.0
KEY_SECONDS = 0.5
CLEARANCE_CM = 1800.0  # above the ground, and above the trees where there are any
TREE_CM = 2300.0
FOCAL_MM = 24.0
SENSOR_WIDTH_MM = 36.0
SENSOR_HEIGHT_MM = 20.25
MIN_FOCUS_DISTANCE_CM = 500.0
CAMERA_CORRIDOR_EXCLUSION_TAG = "PCG_CameraCorridor_Exclusion"

# Canonical full-frame (36.0 x 20.25 mm) lens presets from docs/research/cinematography_and_flyovers.md.
LENS_PRESETS: dict[str, tuple[float, float]] = {
    "grounded_wide_establishing": (24.0, 8.0),
    "low_hero_reveal": (21.0, 11.0),
    "cinematic_aerial_standard": (35.0, 5.6),
    "compressed_telephoto_vista": (85.0, 4.5),
}
_LENS_PRESET_ALIASES: dict[str, str] = {
    "establishing": "grounded_wide_establishing",
    "ultra_wide": "low_hero_reveal",
    "natural": "cinematic_aerial_standard",
    "telephoto": "compressed_telephoto_vista",
}
LENS_PRESET_HEIGHT_CM: dict[str, float] = {
    "grounded_wide_establishing": 170.0,
    "low_hero_reveal": 100.0,
    "cinematic_aerial_standard": 2800.0,
    "compressed_telephoto_vista": 1800.0,
}
VALLEY_CM_PER_S = 1500.0  # legacy reference constant; flyover() uses cinematic_speed_cm_s()


def resolve_lens_preset(preset: str | None) -> tuple[str, float, float]:
    """Resolve a canonical or legacy lens preset name to (canonical_name, focal_mm, aperture_fstop)."""
    raw = str(preset or "grounded_wide_establishing").strip().lower()
    canonical = raw if raw in LENS_PRESETS else _LENS_PRESET_ALIASES.get(raw, "grounded_wide_establishing")
    focal_mm, fstop = LENS_PRESETS[canonical]
    return canonical, focal_mm, fstop


def resolve_style(style: str) -> str:
    clean = str(style or "").strip()
    if clean in STYLES:
        return clean
    mapped = _STYLE_ALIASES.get(clean.lower())
    if mapped:
        return mapped
    raise ValueError(f"Unknown flight: {style}")


def cinematic_speed_cm_s(altitude_cm: float, focal_mm: float = FOCAL_MM) -> float:
    """4-band altitude-scaled camera speed with telephoto damping (cinematography_and_flyovers.md).

    Bands:
    - Low Ground (150-400 cm): 80-250 cm/s
    - Low Canopy (600-2,000 cm): 300-800 cm/s
    - Mid-Aerial (2,500-8,000 cm): 800-2,000 cm/s
    - High Aerial (>10,000 cm): 2,000-4,500 cm/s
    Telephoto damping: multiply by (35 / focal_mm) whenever focal_mm >= 50 mm.
    """
    alt = max(0.0, float(altitude_cm))
    if alt <= 150.0:
        base = 80.0
    elif alt <= 400.0:
        base = 80.0 + (alt - 150.0) / 250.0 * (250.0 - 80.0)
    elif alt <= 600.0:
        base = 250.0 + (alt - 400.0) / 200.0 * (300.0 - 250.0)
    elif alt <= 2000.0:
        base = 300.0 + (alt - 600.0) / 1400.0 * (800.0 - 300.0)
    elif alt <= 2500.0:
        base = 800.0
    elif alt <= 8000.0:
        base = 800.0 + (alt - 2500.0) / 5500.0 * (2000.0 - 800.0)
    elif alt <= 10000.0:
        base = 2000.0
    else:
        base = min(4500.0, 2000.0 + (alt - 10000.0) / 10000.0 * (4500.0 - 2000.0))
    focal = max(14.0, float(focal_mm))
    damping = (35.0 / focal) if focal >= 50.0 else 1.0
    return round(base * damping, 2)


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _flight_progress(t: float, ramp: float = 0.14, min_speed: float = 0.35) -> float:
    """Monotonic path parameter ``0..1`` with smooth ease-in/out and steady cruise in the middle."""
    steps = 128
    t = max(0.0, min(1.0, t))

    def speed(u: float) -> float:
        edge = min(u, 1.0 - u)
        return min_speed + (1.0 - min_speed) * _ease(edge / ramp) if ramp > 0.0 else 1.0

    # Integrate analytically enough via fine trapezoid samples so curve stays smooth and deterministic.
    total = 0.0
    part = 0.0
    target = t * steps
    prev = speed(0.0)
    for i in range(1, steps + 1):
        cur = speed(i / steps)
        seg = 0.5 * (prev + cur)
        if i <= target:
            part += seg
        elif i - 1 < target:
            part += seg * (target - (i - 1))
        total += seg
        prev = cur
    return part / total if total > 0.0 else t


def _smooth(values: list[float], radius: int) -> list[float]:
    n = len(values)
    out = []
    for i in range(n):
        near = values[max(0, i - radius):min(n, i + radius + 1)]
        out.append(sum(near) / len(near))
    return out


def ground_below(height: Height, x: float, y: float, radius: float, floor: float) -> float:
    """Highest ground or water in a small circle, so a ridge beside the camera counts too."""
    top = floor
    for ring, count in ((0.0, 1), (0.5, 6), (1.0, 8)):
        for k in range(count):
            a = 2.0 * math.pi * k / count
            z = height(x + math.cos(a) * radius * ring, y + math.sin(a) * radius * ring)
            if z is not None and z > top:
                top = z
    return top


def valley_line(height: Height, reach: float, floor: float) -> list[tuple[float, float]]:
    """The lowest smooth way across the land through the tile: along a river where there is one."""
    steps, lanes = 41, 33
    best: tuple[float, list[tuple[float, float]]] | None = None
    for turn in range(4):
        a = math.pi * turn / 4.0
        along, side = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))

        def at(i: int, j: int) -> tuple[float, float]:
            u, v = reach * (2.0 * i / (steps - 1) - 1.0), 0.55 * reach * (2.0 * j / (lanes - 1) - 1.0)
            return along[0] * u + side[0] * v, along[1] * u + side[1] * v

        def price(i: int, j: int) -> float:
            x, y = at(i, j)
            z = height(x, y)
            # Stay near the tile halfway through, whatever the rest of the route does.
            pull = 0.22 * abs(2.0 * j / (lanes - 1) - 1.0) * reach * math.exp(-((i - steps // 2) / 4.0) ** 2)
            return (1.0e6 if z is None else max(z, floor) - floor) + pull

        cost = [price(0, j) for j in range(lanes)]
        back: list[list[int]] = []
        for i in range(1, steps):
            row, came = [], []
            for j in range(lanes):
                k = min(range(max(0, j - 2), min(lanes, j + 3)), key=lambda q: cost[q] + 260.0 * abs(q - j))
                row.append(cost[k] + 260.0 * abs(k - j) + price(i, j))
                came.append(k)
            cost = row
            back.append(came)
        j = min(range(lanes), key=lambda q: cost[q])
        total, line = cost[j], [j]
        for came in reversed(back):
            line.append(came[line[-1]])
        line.reverse()
        if best is None or total < best[0]:
            best = (total, [at(i, lane) for i, lane in enumerate(line)])
    assert best is not None
    xs, ys = (_smooth(_smooth([p[k] for p in best[1]], 2), 2) for k in (0, 1))
    return list(zip(xs, ys))


def _along(line: list[tuple[float, float]], t: float) -> tuple[float, float]:
    """Point at share ``t`` of a polyline's length, rounded with Catmull-Rom."""
    f = max(0.0, min(1.0, t)) * (len(line) - 1)
    i = min(int(f), len(line) - 2)
    u = f - i
    p = [line[max(0, min(len(line) - 1, i + k))] for k in (-1, 0, 1, 2)]
    return tuple(0.5 * (2 * p[1][a] + (p[2][a] - p[0][a]) * u + (2 * p[0][a] - 5 * p[1][a] + 4 * p[2][a] - p[3][a]) * u * u  # type: ignore[return-value]
                        + (3 * p[1][a] - p[0][a] - 3 * p[2][a] + p[3][a]) * u ** 3) for a in (0, 1))


def _stretch(line: list[tuple[float, float]], length: float) -> tuple[float, float]:
    """Shares of the line where a piece this long starts and ends, with the tile's middle just past halfway."""
    runs = [0.0]
    for a, b in zip(line, line[1:]):
        runs.append(runs[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    if length >= runs[-1]:
        return 0.0, 1.0
    near = runs[min(range(len(line)), key=lambda i: math.hypot(*line[i]))]
    start = max(0.0, min(runs[-1] - length, near - 0.55 * length))

    def share(run: float) -> float:
        i = max(k for k in range(len(runs) - 1) if runs[k] <= run)
        return (i + (run - runs[i]) / ((runs[i + 1] - runs[i]) or 1.0)) / (len(line) - 1)

    return share(start), share(start + length)


def flyover(height: Height, style: str, seconds: float = DEFAULT_SHOT_SECONDS, *, reach: float, tile: float, water_z: float | None = None,
            wooded: bool = False, heading: float = 45.0, focal_mm: float = FOCAL_MM) -> list[Key]:
    """Camera keys for one flight with locked horizon (roll=0). ``reach``: surroundings radius, ``tile``: half tile."""
    style = resolve_style(style)
    floor = water_z if water_z is not None else -1.0e9
    middle = ground_below(height, 0.0, 0.0, tile * 0.4, floor)
    clear = CLEARANCE_CM + (TREE_CM if wooded else 0.0)
    count = max(8, int(round(seconds / KEY_SECONDS)) + 1)
    far = reach * 0.9
    a0 = math.radians(heading)
    focal = max(14.0, float(focal_mm))
    damping = (35.0 / focal) if focal >= 50.0 else 1.0
    line: list[tuple[float, float]] = []
    first, last = 0.0, 1.0
    if style in ("Follow the valley", "Low river skim"):
        line = valley_line(height, far, floor)
        est_alt_cm = 950.0 if style == "Low river skim" else max(1200.0, clear * 0.85)
        speed = cinematic_speed_cm_s(est_alt_cm, focal)
        first, last = _stretch(line, speed * seconds)
    elif style == "Sweep in":
        ahead, side = (math.cos(a0), math.sin(a0)), (-math.sin(a0), math.cos(a0))
        line = [(ahead[0] * u * far + side[0] * v * far, ahead[1] * u * far + side[1] * v * far)
                for u, v in ((-1.0, 0.16), (-0.72, 0.2), (-0.42, 0.06), (-0.16, -0.05), (0.1, 0.0), (0.4, 0.12), (0.72, 0.1))]
    elif style == "Parallax lateral truck":
        ahead, side = (math.cos(a0), math.sin(a0)), (-math.sin(a0), math.cos(a0))
        span = min(far * 0.65, max(tile * 2.4, 18000.0 * damping))
        back = -min(far * 0.52, max(tile * 1.45, 9500.0))
        line = [
            (ahead[0] * back + side[0] * (u * span), ahead[1] * back + side[1] * (u * span))
            for u in (-1.0, -0.66, -0.33, 0.0, 0.33, 0.66, 1.0)
        ]

    flat, want, ts = [], [], []
    extra_ahead = 8
    for k in range(count + extra_ahead):  # look well ahead along the curve without clipping early
        t_raw = k / (count - 1)
        t = _flight_progress(t_raw) if t_raw <= 1.0 else 1.0 + (t_raw - 1.0) * 0.45
        ts.append(min(1.0, t_raw))
        if style == "Orbit":
            # Controlled partial orbit (90 deg arc instead of 300 deg spin)
            turn = a0 + math.pi + math.radians(90.0) * t
            out = min(far, max(tile * 1.5, reach * (0.42 - 0.10 * _ease(t))))
            flat.append((math.cos(turn) * out, math.sin(turn) * out))
            want.append(middle + tile * (1.4 - 0.55 * _ease(t)))
        elif style == "Parallax lateral truck":
            flat.append(_along(line, max(0.0, min(1.0, t))))
            want.append(middle + tile * 1.1)
        else:
            flat.append(_along(line, first + (last - first) * min(1.05, t) * 0.97))
            if style == "Sweep in":
                low = 1.0 - _ease(abs(t - 0.56) / 0.5)
                want.append(middle + tile * (2.3 * (1.0 - low) + 0.42 * low))
            else:
                want.append(-1.0e9)  # as low as the ground allows
    if style == "Low river skim":
        check_radius = 1800.0
        need = []
        for x, y in flat:
            gz = ground_below(height, x, y, check_radius, floor)
            over_water = water_z is not None and gz <= water_z + 280.0
            skim_clear = 880.0 if over_water else max(1300.0, clear * 0.70)
            need.append(gz + skim_clear)
    else:
        check_radius = 2600.0 if style == "Follow the valley" else 2200.0
        need = [ground_below(height, x, y, check_radius, floor) + (clear if style != "Follow the valley" else clear * 0.85)
                for x, y in flat]
    # Rise smoothly ahead of ridges, zero sinusoidal bobbing so horizon stays calm and clean.
    ahead_of = [max(need[max(0, i - 2):i + 4]) for i in range(len(need))]
    z = [max(w, n) for w, n in zip(want, ahead_of)]
    z = [max(s, n) for s, n in zip(_smooth(_smooth(z, 3), 2), need)]
    place = [(x, y, h) for (x, y), h in zip(flat, z)]

    yaw, pitch = [], []
    lead_a, lead_b = (4, 8) if style == "Low river skim" else (5, extra_ahead)
    for k, (x, y, h) in enumerate(place[:count]):
        t = k / (count - 1)
        look_a = place[min(len(place) - 1, k + lead_a)]
        look_b = place[min(len(place) - 1, k + lead_b)]
        dx = 0.45 * (look_a[0] - x) + 0.55 * (look_b[0] - x)
        dy = 0.45 * (look_a[1] - y) + 0.55 * (look_b[1] - y)
        step = math.hypot(dx, dy) or 1.0
        look_dist = 22000.0 if style == "Low river skim" else 28000.0
        fx, fy = x + dx / step * look_dist, y + dy / step * look_dist
        gz = max(height(fx, fy) or middle, floor)
        fz = (0.68 * gz + 0.32 * h) if style == "Low river skim" else (0.58 * gz + 0.42 * h)
        if style in ("Orbit", "Parallax lateral truck"):
            mix = 1.0
        elif style == "Sweep in":
            mix = (1.0 - _ease((t - 0.18) / 0.3)) * 0.9
        else:  # look ahead down the river; only a light glance toward center early on
            mix = (1.0 - _ease(t / 0.35)) * 0.15
        tx, ty, tz = fx * (1 - mix), fy * (1 - mix), fz * (1 - mix) + middle * mix
        yaw.append(math.degrees(math.atan2(ty - y, tx - x)))
        pitch.append(max(-55.0, min(12.0, math.degrees(math.atan2(tz - h, math.hypot(tx - x, ty - y))))))
    for k in range(1, count):  # no jumps from 179 to -181
        yaw[k] = yaw[k - 1] + (yaw[k] - yaw[k - 1] + 180.0) % 360.0 - 180.0
    yaw, pitch = _smooth(_smooth(yaw, 2), 2), _smooth(_smooth(pitch, 2), 2)
    real = seconds / (count - 1)
    # Horizon locked level (roll = 0.0) per cinematography_and_flyovers.md.
    return [(round(k * real, 4), place[k], (0.0, pitch[k], yaw[k])) for k in range(count)]


def horizontal_fov_deg(focal_mm: float = FOCAL_MM, sensor_width_mm: float = SENSOR_WIDTH_MM) -> float:
    """Compute horizontal field of view in degrees for a full-frame sensor."""
    focal = max(10.0, float(focal_mm))
    return round(math.degrees(2.0 * math.atan(float(sensor_width_mm) / (2.0 * focal))), 2)


def validate_flight_clearance(
    keys: list[Key],
    height: Height,
    *,
    water_z: float | None = None,
    reach: float = 90000.0,
    sample_step_cm: float = 100.0,
    sphere_radius_cm: float = 150.0,
    min_clearance_cm: float | None = None,
    low_hero: bool = False,
    focal_mm: float = FOCAL_MM,
    canopy_height: Height | None = None,
    foreground_ray_cm: float = 450.0,
) -> dict[str, Any]:
    """3-layer 100 cm rail clearance check: terrain, 150 cm sphere + 250-500 cm foreground ray, +/-HFOV/2 horizon."""
    floor = water_z if water_z is not None else -1.0e9
    req_clearance = float(min_clearance_cm) if min_clearance_cm is not None else (80.0 if low_hero else 150.0)
    hfov_deg = horizontal_fov_deg(focal_mm)
    half_hfov_rad = math.radians(hfov_deg * 0.5)
    ray_dists = (250.0, max(250.0, min(500.0, float(foreground_ray_cm))))
    min_room = 1.0e9
    terrain_collisions = 0
    foreground_collisions = 0
    horizon_exposed = False
    samples = 0
    for (_t0, p0, r0), (_t1, p1, r1) in zip(keys[:-1], keys[1:]):
        dist = math.dist(p0, p1)
        steps = max(1, int(math.ceil(dist / max(25.0, sample_step_cm))))
        for s in range(steps):
            u = s / steps
            x = p0[0] + (p1[0] - p0[0]) * u
            y = p0[1] + (p1[1] - p0[1]) * u
            z = p0[2] + (p1[2] - p0[2]) * u
            pitch_rad = math.radians(r0[1] + (r1[1] - r0[1]) * u)
            yaw_rad = math.radians(r0[2] + (r1[2] - r0[2]) * u)
            samples += 1
            gz = max(ground_below(height, x, y, sphere_radius_cm, floor), floor)
            room = z - gz
            min_room = min(min_room, room)
            if room < req_clearance:
                terrain_collisions += 1
            cp = math.cos(pitch_rad)
            sp = math.sin(pitch_rad)
            for rd in ray_dists:
                rx = x + cp * math.cos(yaw_rad) * rd
                ry = y + cp * math.sin(yaw_rad) * rd
                rz = z + sp * rd
                rgz = height(rx, ry)
                if rgz is not None and rz < max(rgz, floor) + req_clearance * 0.5:
                    foreground_collisions += 1
                    break
                if canopy_height is not None:
                    cz = canopy_height(rx, ry)
                    if cz is not None and rz < cz + 100.0:
                        foreground_collisions += 1
                        break
            for delta_yaw in (-half_hfov_rad, 0.0, half_hfov_rad):
                fyaw = yaw_rad + delta_yaw
                look_x = x + math.cos(fyaw) * reach * 0.65
                look_y = y + math.sin(fyaw) * reach * 0.65
                if height(look_x, look_y) is None and math.hypot(look_x, look_y) > reach * 0.98:
                    horizon_exposed = True
                    break
    total_collisions = terrain_collisions + foreground_collisions
    return {
        "ok": total_collisions == 0 and not horizon_exposed,
        "samples": samples,
        "min_clearance_cm": round(min_room if samples else 0.0, 2),
        "min_required_clearance_cm": req_clearance,
        "terrain_collisions": terrain_collisions,
        "foreground_collisions": foreground_collisions,
        "collisions": total_collisions,
        "horizon_edge_exposed": horizon_exposed,
        "hfov_deg": hfov_deg,
    }


def build_rail_rig_data(keys: list[Key], *, look_distance_cm: float = 25000.0) -> dict[str, Any]:
    """Convert camera keys into decoupled ACineCameraRigRail points, LookAtTarget points, and clamped focus distances."""
    rail_points: list[tuple[float, tuple[float, float, float]]] = []
    look_points: list[tuple[float, tuple[float, float, float]]] = []
    focus_distances_cm: list[tuple[float, float]] = []
    for sec, pos, (_roll, pitch_deg, yaw_deg) in keys:
        rail_points.append((sec, pos))
        pr = math.radians(pitch_deg)
        yr = math.radians(yaw_deg)
        cp = math.cos(pr)
        tx = pos[0] + cp * math.cos(yr) * look_distance_cm
        ty = pos[1] + cp * math.sin(yr) * look_distance_cm
        tz = pos[2] + math.sin(pr) * look_distance_cm
        tgt = (tx, ty, tz)
        look_points.append((sec, tgt))
        focus_distances_cm.append((sec, round(max(MIN_FOCUS_DISTANCE_CM, math.dist(pos, tgt)), 1)))
    return {
        "rail_points_cm": rail_points,
        "look_at_points_cm": look_points,
        "focus_distances_cm": focus_distances_cm,
    }


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def sequence_path(slug: str, *, creek_cinematic: bool = False) -> str:
    suffix = "CreekCinematic" if creek_cinematic else "Flyover"
    return f"/Game/AIBiome/{slug}/LS_{slug}_{suffix}"


def spawn_camera_corridor_exclusion(
    unreal: Any,
    slug: str,
    keys: list[Key],
    *,
    folder: str | None = None,
) -> Any:
    """Spawn or update a world-space Spline actor tagged PCG_CameraCorridor_Exclusion along the flyover path."""
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    tag_name = unreal.Name(CAMERA_CORRIDOR_EXCLUSION_TAG)
    label = f"{slug}_CameraCorridorExclusion"
    existing = None
    for actor in list(actor_sub.get_all_level_actors()):
        try:
            if actor.get_actor_label() == label or tag_name in list(actor.tags):
                existing = actor
                break
        except Exception:
            continue
    if existing is None:
        base_pos = keys[0][1] if keys else (0.0, 0.0, 0.0)
        existing = actor_sub.spawn_actor_from_class(unreal.Actor, unreal.Vector(*base_pos))
        existing.set_actor_label(label)
        if folder:
            try:
                existing.set_folder_path(folder)
            except Exception:
                pass
    try:
        tags = list(existing.tags)
        if tag_name not in tags:
            tags.append(tag_name)
            existing.set_editor_property("tags", tags)
    except Exception:
        pass
    spline = existing.get_component_by_class(unreal.SplineComponent)
    if spline is None and hasattr(existing, "add_component_by_class"):
        try:
            spline = existing.add_component_by_class(unreal.SplineComponent, False, unreal.Transform(), False)
        except Exception:
            spline = None
    if spline is not None:
        try:
            spline.clear_spline_points(False)
            for idx, (_sec, pt, _rot) in enumerate(keys):
                spline.add_spline_point(unreal.Vector(*pt), unreal.SplineCoordinateSpace.WORLD, False)
                try:
                    spline.set_spline_point_type(idx, unreal.SplinePointType.CURVE, False)
                except Exception:
                    pass
            spline.update_spline()
        except Exception:
            pass
    return existing


def build_sequence(unreal: Any, slug: str, keys: list[Key], *, sky_actor: Any = None,
                   hours: tuple[float, float] | None = None, dof: bool = True,
                   focus_distance_cm: float = 6500.0, aperture_fstop: float | None = None,
                   lens_preset: str = "grounded_wide_establishing", focal_mm: float | None = None,
                   use_rig_rail: bool = True, spawn_corridor_exclusion: bool = True,
                   creek_cinematic: bool = False) -> Any:
    """Create (or refill) the biome's flyover sequence: decoupled CameraRigRail + LookAtTarget or direct camera."""
    eal, path = unreal.EditorAssetLibrary, sequence_path(slug, creek_cinematic=creek_cinematic)
    folder, name = path.rsplit("/", 1)
    if eal.does_asset_exist(path):
        seq = eal.load_asset(path)
        for binding in seq.get_bindings():
            binding.remove()
        for track in seq.get_tracks():
            seq.remove_track(track)
    else:
        seq = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
    end = int(round(keys[-1][0] * FPS))
    seq.set_display_rate(unreal.FrameRate(FPS, 1))
    seq.set_playback_start(0)
    seq.set_playback_end(end)
    seq.set_view_range_start(0.0)
    seq.set_view_range_end(keys[-1][0])

    _canonical_lens, preset_focal, preset_fstop = resolve_lens_preset(lens_preset)
    chosen_focal = float(focal_mm if focal_mm is not None else preset_focal)
    chosen_fstop = float(aperture_fstop if aperture_fstop is not None else preset_fstop)
    clamped_focus = max(MIN_FOCUS_DISTANCE_CM, float(focus_distance_cm))

    camera = seq.add_spawnable_from_class(unreal.CineCameraActor)
    camera.set_display_name("Flyover Camera")
    cam_tmpl = camera.get_object_template()
    lens = cam_tmpl.get_editor_property("camera_component")
    # Keep rapid sweeps readable without changing the level's post process.
    post = lens.get_editor_property("post_process_settings")
    post.set_editor_property("override_motion_blur_amount", True)
    post.set_editor_property("motion_blur_amount", 0.05)
    lens.set_editor_property("post_process_settings", post)
    try:
        filmback = lens.get_editor_property("filmback")
        filmback.set_editor_property("sensor_width", SENSOR_WIDTH_MM)
        filmback.set_editor_property("sensor_height", SENSOR_HEIGHT_MM)
        lens.set_editor_property("filmback", filmback)
    except Exception:
        pass
    lens.set_editor_property("current_focal_length", chosen_focal)
    focus = lens.get_editor_property("focus_settings")
    if dof and hasattr(getattr(unreal, "CameraFocusMethod", None), "MANUAL"):
        focus.set_editor_property("focus_method", unreal.CameraFocusMethod.MANUAL)
        focus.set_editor_property("manual_focus_distance", clamped_focus)
        try:
            lens.set_editor_property("current_aperture", chosen_fstop)
        except Exception:
            pass
    else:
        focus.set_editor_property("focus_method", unreal.CameraFocusMethod.DISABLE)
    lens.set_editor_property("focus_settings", focus)

    rail_cls = getattr(unreal, "CineCameraRigRail", None)
    rig_built = False
    if use_rig_rail and rail_cls is not None:
        try:
            rig_data = build_rail_rig_data(keys)
            rail = seq.add_spawnable_from_class(rail_cls)
            rail.set_display_name("Flyover Rig Rail")
            rail_tmpl = rail.get_object_template()
            spline = rail_tmpl.get_editor_property("rail_spline_component")
            spline.clear_spline_points(False)
            for idx, (_sec, pt) in enumerate(rig_data["rail_points_cm"]):
                spline.add_spline_point(unreal.Vector(*pt), unreal.SplineCoordinateSpace.WORLD, False)
                try:
                    spline.set_spline_point_type(idx, unreal.SplinePointType.CURVE, False)
                except Exception:
                    pass
            spline.update_spline()

            rail_pos_track = rail.add_track(unreal.MovieSceneFloatTrack)
            rail_pos_track.set_property_name_and_path("CurrentPositionOnRail", "CurrentPositionOnRail")
            rail_sec = rail_pos_track.add_section()
            rail_sec.set_range(0, end)
            rail_sec.get_all_channels()[0].add_key(
                unreal.FrameNumber(0), 0.0, 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE, unreal.MovieSceneKeyInterpolation.LINEAR
            )
            rail_sec.get_all_channels()[0].add_key(
                unreal.FrameNumber(end), 1.0, 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE, unreal.MovieSceneKeyInterpolation.LINEAR
            )

            target = seq.add_spawnable_from_class(unreal.TargetPoint)
            target.set_display_name("Flyover LookAt Target")
            t_sec = target.add_track(unreal.MovieScene3DTransformTrack).add_section()
            t_sec.set_range(0, end)
            t_chans = t_sec.get_all_channels()
            for seconds, tgt_xyz in rig_data["look_at_points_cm"]:
                frame = unreal.FrameNumber(int(round(seconds * FPS)))
                for channel, value in zip(t_chans, (*tgt_xyz, 0.0, 0.0, 0.0)):
                    channel.add_key(frame, float(value), 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE, unreal.MovieSceneKeyInterpolation.AUTO)

            attach = camera.add_track(unreal.MovieScene3DAttachTrack).add_section()
            attach.set_range(0, end)
            attach.set_constraint_binding_id(seq.get_binding_id(rail))

            lookat = cam_tmpl.get_editor_property("lookat_tracking_settings")
            lookat.set_editor_property("enable_look_at_tracking", True)
            lookat.set_editor_property("allow_roll", False)
            lookat.set_editor_property("actor_to_track", target.get_object_template())
            cam_tmpl.set_editor_property("lookat_tracking_settings", lookat)
            if dof and rig_data.get("focus_distances_cm"):
                try:
                    cam_comp_binding = seq.add_possessable(lens)
                    f_track = cam_comp_binding.add_track(unreal.MovieSceneFloatTrack)
                    f_track.set_property_name_and_path("ManualFocusDistance", "FocusSettings.ManualFocusDistance")
                    f_sec = f_track.add_section()
                    f_sec.set_range(0, end)
                    f_chan = f_sec.get_all_channels()[0]
                    for seconds, fdist in rig_data["focus_distances_cm"]:
                        f_chan.add_key(
                            unreal.FrameNumber(int(round(seconds * FPS))),
                            float(max(MIN_FOCUS_DISTANCE_CM, fdist)),
                            0.0,
                            unreal.MovieSceneTimeUnit.DISPLAY_RATE,
                            unreal.MovieSceneKeyInterpolation.AUTO,
                        )
                except Exception:
                    pass
            rig_built = True
        except Exception:
            rig_built = False

    if not rig_built:
        section = camera.add_track(unreal.MovieScene3DTransformTrack).add_section()
        section.set_range(0, end)
        channels = section.get_all_channels()
        for seconds, place, turn in keys:
            frame = unreal.FrameNumber(int(round(seconds * FPS)))
            for channel, value in zip(channels, (*place, *turn)):
                channel.add_key(frame, float(value), 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE, unreal.MovieSceneKeyInterpolation.AUTO)

    cut = seq.add_track(unreal.MovieSceneCameraCutTrack).add_section()
    cut.set_range(0, end)
    cut.set_camera_binding_id(seq.get_binding_id(camera))

    if sky_actor is not None and hours:
        binding = seq.add_possessable(sky_actor)
        track = binding.add_track(unreal.MovieSceneDoubleTrack)
        track.set_property_name_and_path("TimeOfDay", "TimeOfDay")
        day = track.add_section()
        day.set_range(0, end)
        for frame, hour in ((0, hours[0]), (end, hours[1])):  # past 24 simply runs into the next day
            day.get_all_channels()[0].add_key(unreal.FrameNumber(frame), hour * 100.0, 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE,
                                              unreal.MovieSceneKeyInterpolation.LINEAR)
    if spawn_corridor_exclusion:
        try:
            spawn_camera_corridor_exclusion(unreal, slug, keys, folder=f"AIBiome/{slug}")
        except Exception:
            pass
    eal.save_loaded_asset(seq, False)
    return seq


def play(unreal: Any, slug: str, sky_actor: Any = None) -> bool:
    """Open the flight in Sequencer and play it through its camera."""
    path, lib = sequence_path(slug), unreal.LevelSequenceEditorBlueprintLibrary
    if not unreal.EditorAssetLibrary.does_asset_exist(path):
        return False
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    for name, val in LIVE_VIEW_CVARS.items():
        try:
            unreal.SystemLibrary.execute_console_command(world, f"{name} {val}")
        except Exception:
            pass
    lib.open_level_sequence(unreal.load_asset(path))
    lib.set_lock_camera_cut_to_viewport(True)
    unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).editor_set_viewport_realtime(True)
    if sky_actor is not None:
        _follow_time(unreal, path, sky_actor)
    lib.set_current_time(0)
    lib.play()
    return True


def _follow_time(unreal: Any, path: str, sky_actor: Any) -> None:
    """In the editor the sky ignores a time that Sequencer sets, so nudge it until the flight is closed.

    Renders and Play In Editor do not need this.
    """
    state: dict[str, Any] = {"hour": None, "handle": None}

    def _tick(_delta: float) -> None:
        try:
            hour = sky_actor.get_editor_property("TimeOfDay")
            if hour != state["hour"]:
                state["hour"] = hour
                sky_actor.call_method("UserConstructionScript")
            current = unreal.LevelSequenceEditorBlueprintLibrary.get_current_level_sequence()
            if current is None or not current.get_path_name().startswith(path):
                stop()
        except Exception:  # the level or the sky went away
            stop()

    def stop() -> None:
        unreal.unregister_slate_post_tick_callback(state["handle"])
        if _follow_time.stop is stop:  # type: ignore[attr-defined]
            _follow_time.stop = None  # type: ignore[attr-defined]

    previous = getattr(_follow_time, "stop", None)
    if previous:
        previous()
    _follow_time.stop = stop  # type: ignore[attr-defined]
    state["handle"] = unreal.register_slate_post_tick_callback(_tick)


RENDER_STAGING_MAP = "/Engine/Maps/Entry"
RENDER_CVARS: dict[str, float] = {
    "foliage.ForceLOD": 0.0,
    "r.ForceLOD": 0.0,
    "r.StaticMeshLODDistanceScale": 0.1,
    "r.ScreenPercentage": 100.0,
    "r.Lumen.ScreenProbeGather.DownsampleFactor": 16.0,
    "r.Lumen.Reflections.Allow": 1.0,
    "r.Nanite.MaxPixelsPerEdge": 0.25,
    "r.Nanite.ViewMeshLODBias.Offset": -1.0,
    "r.Nanite.AllowMaskedMaterials": 1.0,
    "r.RayTracing.Nanite.Mode": 1.0,
    "r.RayTracing.Culling.Radius": 150000.0,
    "foliage.CullDistanceScale": 3.0,
    "foliage.LODDistanceScale": 8.0,
    "foliage.MinimumScreenSize": 0.00001,
    "r.ViewDistanceScale": 2.5,
}
LIVE_VIEW_CVARS: dict[str, float] = {
    "r.StaticMeshLODDistanceScale": 0.5,
    "foliage.LODDistanceScale": 3.0,
    "foliage.DitheredLOD": 1.0,
    "r.RayTracing.Culling.Radius": 90000.0,
}


def _sky_module() -> Any:
    name = "aibiome_sky_flyover"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parent / "ue5_sky.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _quality_module() -> Any:
    name = "aibiome_quality_flyover"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parent / "ue5_quality.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def render_cvar_map(overrides: dict[str, float] | None = None) -> dict[str, float]:
    """Console variables applied cleanly to Movie Render Queue renders."""
    try:
        merged = {**_quality_module().CINEMATIC_CVARS, **RENDER_CVARS}
    except Exception:
        merged = dict(RENDER_CVARS)
    if overrides:
        for name, value in overrides.items():
            if value is not None:
                merged[str(name)] = float(value)
    return merged


def _scale_world_cull_distances(unreal: Any, world: Any, scale: float, min_end_cm: float = 0.0) -> int:
    """Push PCG/static ISMC cull distances out inside ``world`` for render only (Foliage scales via CVar)."""
    if world is None or (scale <= 1.0 and min_end_cm <= 0.0):
        return 0
    changed = 0
    actors = unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
    for actor in actors:
        if "Foliage" in actor.get_class().get_name():
            continue
        for comp in actor.get_components_by_class(unreal.InstancedStaticMeshComponent):
            try:
                start_c = float(comp.get_editor_property("instance_start_cull_distance"))
                end_c = float(comp.get_editor_property("instance_end_cull_distance"))
                if end_c <= 0.0:
                    continue
                new_end = max(end_c * scale, min_end_cm)
                ratio = (start_c / end_c) if end_c > 0.0 else 0.7
                new_start = max(start_c * scale, new_end * ratio) if start_c > 0.0 else 0.0
                comp.set_editor_property("instance_start_cull_distance", int(round(new_start)))
                comp.set_editor_property("instance_end_cull_distance", int(round(new_end)))
                changed += 1
            except Exception:
                continue
    return changed


def render(
    unreal: Any,
    slug: str,
    folder: Path,
    on_done: Callable[[bool], None],
    *,
    cvars: dict[str, float] | None = None,
    start_frame: int | None = None,
    end_frame: int | None = None,
    sky_override: dict[str, float] | None = None,
    weather_overrides: dict[str, Any] | None = None,
    cull_distance_scale: float | None = 3.0,
    min_cull_end_cm: float = 42000.0,
    use_staging_map: bool = True,
    creek_cinematic: bool = False,
) -> str:
    """Render the flight with Movie Render Queue. Returns what it writes ("mp4" or "png frames")."""
    queue_system = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem)
    if queue_system.is_rendering():
        raise RuntimeError("A render is already running.")
    queue = queue_system.get_queue()
    for old in list(queue.get_jobs()):
        if str(old.job_name).startswith("AI Biome "):
            queue.delete_job(old)
    if list(queue.get_jobs()):
        raise RuntimeError("Movie Render Queue already has other jobs in it. Render or clear those first.")

    editor_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    world = editor_sub.get_editor_world()
    world_path = world.get_path_name()
    original_pkg = world.get_outermost().get_path_name()
    sky_mod = _sky_module()
    live_sky = sky_override if sky_override is not None else sky_mod.read(unreal)

    job = queue.allocate_new_job(unreal.MoviePipelinePIEExecutorJob if hasattr(unreal, "MoviePipelinePIEExecutorJob")
                                 else unreal.MoviePipelineExecutorJob)
    job.job_name = f"AI Biome {slug}"
    path = sequence_path(slug, creek_cinematic=creek_cinematic)
    job.sequence = unreal.SoftObjectPath(f"{path}.{path.rsplit('/', 1)[-1]}")
    job.map = unreal.SoftObjectPath(world_path)
    config = job.get_configuration()
    config.find_or_add_setting_by_class(unreal.MoviePipelineDeferredPassBase)
    movie = getattr(unreal, "MoviePipelineMP4EncoderOutput", None)
    config.find_or_add_setting_by_class(movie or unreal.MoviePipelineImageSequenceOutput_PNG)
    output = config.find_or_add_setting_by_class(unreal.MoviePipelineOutputSetting)
    output.output_directory = unreal.DirectoryPath(str(folder).replace("\\", "/"))
    stem = f"{slug}_creek_cinematic" if creek_cinematic else f"{slug}_flyover"
    output.file_name_format = stem if movie else stem + ".{frame_number}"
    output.output_resolution = unreal.IntPoint(1920, 1080)
    if start_frame is not None and end_frame is not None:
        output.use_custom_playback_range = True
        output.custom_start_frame = int(start_frame)
        output.custom_end_frame = int(end_frame)
    smooth = config.find_or_add_setting_by_class(unreal.MoviePipelineAntiAliasingSetting)
    smooth.spatial_sample_count = 1
    smooth.temporal_sample_count = 4
    smooth.engine_warm_up_count = 64  # lets clouds, grass and streaming settle before the first frame
    smooth.render_warm_up_count = 64

    cvar_map = render_cvar_map(cvars)
    cvar_cls = getattr(unreal, "MoviePipelineConsoleVariableSetting", None)
    if cvar_map and cvar_cls is not None:
        cvar_setting = config.find_or_add_setting_by_class(cvar_cls)
        for name, val in cvar_map.items():
            cvar_setting.add_or_update_console_variable(name, float(val))

    switched = bool(
        use_staging_map
        and original_pkg != RENDER_STAGING_MAP
        and unreal.EditorAssetLibrary.does_asset_exist(RENDER_STAGING_MAP)
    )
    state: dict[str, Any] = {
        "done": False,
        "applied": False,
        "launched": False,
        "wait": 30 if switched else 0,
        "tick": None,
        "weather": None,
    }

    def _stop_tick() -> None:
        if state["tick"] is not None:
            try:
                unreal.unregister_slate_post_tick_callback(state["tick"])
            except Exception:
                pass
            state["tick"] = None

    def _restore_level() -> None:
        if not switched:
            return
        try:
            level_sub.load_level(original_pkg)
        except Exception:
            pass

    def _finish(_executor: Any, success: bool) -> None:
        if state["done"]:
            return
        state["done"] = True
        state["weather"] = None
        _stop_tick()
        try:
            _restore_level()
            try:
                _quality_module().apply_quality_mode(unreal, "Live Walk", slug)
            except Exception:
                pass
        finally:
            render.keep = None  # type: ignore[attr-defined]
            on_done(bool(success))

    executor = unreal.MoviePipelinePIEExecutor()
    executor.on_executor_finished_delegate.add_callable_unique(_finish)
    if hasattr(executor, "on_executor_errored_delegate"):
        executor.on_executor_errored_delegate.add_callable_unique(lambda _ex, _pipe, _fatal, _err: _finish(_ex, False))

    def _launch_queue() -> None:
        if state["launched"] or state["done"]:
            return
        state["launched"] = True
        try:
            if switched:
                unreal.SystemLibrary.collect_garbage()
            queue_system.render_queue_with_executor_instance(executor)
        except Exception:
            state["done"] = True
            state["weather"] = None
            _stop_tick()
            _restore_level()
            render.keep = None  # type: ignore[attr-defined]
            on_done(False)
            raise

    def _watch_pie(_delta: float) -> None:
        if state["done"]:
            _stop_tick()
            return
        if not state["launched"]:
            if state["wait"] > 0:
                state["wait"] -= 1
                return
            _launch_queue()
            return
        try:
            game_world = editor_sub.get_game_world()
            if game_world is None:
                return
            if not state["applied"]:
                state["applied"] = True
                sky_mod.apply_flight_weather_in_world(
                    unreal,
                    game_world,
                    sky_override=live_sky,
                    weather_overrides=weather_overrides,
                )
                state["weather"] = next(iter(sky_mod.find_actors_in_world(unreal, game_world, sky_mod.WEATHER_CLASS)), None)
                try:
                    qmod = _quality_module()
                    qmod.apply_quality_mode(unreal, "Cinematic", slug, world=game_world,
                                            managed_cvars=cvars if cvar_cls and cvars else ())
                except Exception:
                    pass
                try:
                    gen_cls = getattr(unreal, "PCGGenSourceComponent", None)
                    if gen_cls is not None:
                        for cine in unreal.GameplayStatics.get_all_actors_of_class(game_world, unreal.CineCameraActor):
                            if cine.get_component_by_class(gen_cls) is None and hasattr(cine, "add_component_by_class"):
                                cine.add_component_by_class(gen_cls, False, unreal.Transform(), False)
                except Exception:
                    pass
                if cull_distance_scale or min_cull_end_cm > 0.0:
                    _scale_world_cull_distances(unreal, game_world, cull_distance_scale or 1.0, min_cull_end_cm)
            sky_mod.follow_weather_camera(unreal, game_world, state["weather"])
        except Exception:
            pass

    render.keep = (executor, state)  # type: ignore[attr-defined]  # Unreal holds Python callbacks weakly
    if switched:
        level_sub.load_level(RENDER_STAGING_MAP)
        unreal.SystemLibrary.collect_garbage()
        state["tick"] = unreal.register_slate_post_tick_callback(_watch_pie)
    else:
        state["tick"] = unreal.register_slate_post_tick_callback(_watch_pie)
        _launch_queue()
    return "mp4" if movie else "png frames"

"""Pure-Python BiomeSpec contradiction validator, auto-repair pass, and camera-relative lighting math."""

from __future__ import annotations

import math

from .biome_rules import (
    VALID_SEASONS,
    biome_layer_map,
    get_biome_rule,
    infer_season_from_text,
    is_archetype_forbidden,
    list_biome_ids,
    match_biome_id,
    normalize_season,
    resolve_season_modifiers,
)
from .schema import BiomeSpec, ZoneSpec


def _clamp_f(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def compute_camera_relative_sun_azimuth(
    focal_xy: tuple[float, float],
    approach_xy: tuple[float, float],
    lighting_relation: str,
    fallback_deg: float = 55.0,
) -> float:
    """Compute Blender world sun azimuth (degrees, 0..360) relative to the camera->focal sightline.

    - SIDE_RAKING: ~90 deg across the sightline for crisp terrain relief & shadows
    - BACKLIT_RIM: ~150 deg ahead of the camera for glowing backlit foliage & mist
    - GOLDEN_CROSS: ~115 deg three-quarter cross-backlighting
    - FREE: leaves `fallback_deg` untouched
    """
    rel = (lighting_relation or "FREE").strip().upper()
    if rel == "FREE":
        return float(fallback_deg) % 360.0

    dx = float(focal_xy[0]) - float(approach_xy[0])
    dy = float(focal_xy[1]) - float(approach_xy[1])
    if math.hypot(dx, dy) < 1e-4:
        cam_az_deg = 0.0
    else:
        # Match atmosphere/camera convention: az=0 looks along +Y, az=90 looks along +X
        cam_az_deg = math.degrees(math.atan2(dx, dy)) % 360.0

    offset_map = {
        "SIDE_RAKING": 90.0,
        "BACKLIT_RIM": 150.0,
        "GOLDEN_CROSS": 115.0,
    }
    offset_deg = offset_map.get(rel)
    if offset_deg is None:
        return float(fallback_deg) % 360.0
    return (cam_az_deg + offset_deg) % 360.0


def compute_sun_direction(sun_elevation_deg: float, sun_rotation_deg: float) -> tuple[float, float, float]:
    """Unit vector pointing from the ground TOWARD the key sun, matching ``build_key_sun_light``'s euler convention.

    The key sun is rotated (radians(max(5, 90 - elev)), 0, radians(rot)); its -Z beam therefore travels along
    (-cos e * sin r, cos e * cos r, -sin e), so the direction toward the sun is the negation of that.
    """
    tilt = math.radians(max(5.0, 90.0 - _clamp_f(sun_elevation_deg, 2.0, 85.0)))
    rot = math.radians(float(sun_rotation_deg) % 360.0)
    elev = math.pi * 0.5 - tilt
    return (math.cos(elev) * math.sin(rot), -math.cos(elev) * math.cos(rot), math.sin(elev))


def compute_moss_shade_direction(sun_elevation_deg: float, sun_rotation_deg: float) -> tuple[float, float, float]:
    """Horizontal unit vector pointing AWAY from the sun: rock faces whose normals align with it stay shaded & mossy."""
    lx, ly, _lz = compute_sun_direction(sun_elevation_deg, sun_rotation_deg)
    mag = math.hypot(lx, ly)
    if mag < 1e-6:
        return (0.0, 1.0, 0.0)
    return (-lx / mag, -ly / mag, 0.0)


def compute_wind_lean_axis(wind_direction_deg: float) -> tuple[float, float, float]:
    """Horizontal rotation axis that tilts world +Z toward the downwind azimuth (0 = +Y, 90 = +X) for positive angles."""
    az = math.radians(float(wind_direction_deg) % 360.0)
    return (-math.cos(az), math.sin(az), 0.0)


def validate_and_repair_spec(spec: BiomeSpec) -> list[str]:
    """Validate and repair common AI spec contradictions before Blender builds the scene.

    Returns a list of human-readable repair notes (empty when the spec was already consistent).
    """
    notes: list[str] = []

    # 1. Dry/Water consistency
    w_type = (spec.atmosphere.water_type or "NONE").strip().upper()
    if w_type == "NONE" and abs(float(spec.atmosphere.water_level_ratio)) > 1e-5:
        spec.atmosphere.water_level_ratio = 0.0
        notes.append("Forced water_level_ratio=0.0 for dry water_type='NONE'.")

    # 2. Non-snow peak blowout guard (prevents bleached white rims on summer/arid/forest terrains)
    gc_style = (spec.groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    if (
        gc_style != "SNOW_ICE_SHARDS"
        and float(spec.material.peak_roughness) >= 0.65
        and min(spec.material.peak_color) > 0.65
    ):
        cc = spec.material.cliff_color
        pc = spec.material.peak_color
        repaired = tuple(
            max(0.04, min(0.58, cc[i] * 0.72 + pc[i] * 0.28))
            for i in range(3)
        )
        spec.material.peak_color = (repaired[0], repaired[1], repaired[2])
        notes.append("Clamped bright non-snow peak_color toward cliff_color to prevent bleached rims.")

    # 3. Composition focal & camera approach bounds + minimum separation (>= 0.28 normalized units)
    fx = _clamp_f(spec.composition.focal_point_xy[0], -0.65, 0.65)
    fy = _clamp_f(spec.composition.focal_point_xy[1], -0.65, 0.65)
    ax = _clamp_f(spec.composition.camera_approach_xy[0], -0.82, 0.82)
    ay = _clamp_f(spec.composition.camera_approach_xy[1], -0.82, 0.82)
    if (fx, fy) != tuple(spec.composition.focal_point_xy):
        spec.composition.focal_point_xy = (fx, fy)
        notes.append("Clamped composition.focal_point_xy inside safe interior bounds.")
    if (ax, ay) != tuple(spec.composition.camera_approach_xy):
        spec.composition.camera_approach_xy = (ax, ay)
        notes.append("Clamped composition.camera_approach_xy inside safe interior bounds.")

    dx = ax - fx
    dy = ay - fy
    dist = math.hypot(dx, dy)
    if dist < 0.28:
        if dist < 1e-4:
            ux, uy = 0.0, -1.0
        else:
            ux, uy = dx / dist, dy / dist
        ax = _clamp_f(fx + ux * 0.42, -0.82, 0.82)
        ay = _clamp_f(fy + uy * 0.42, -0.82, 0.82)
        if math.hypot(ax - fx, ay - fy) < 0.28:
            # Flip direction if pushing hit the tile border
            ax = _clamp_f(fx - ux * 0.42, -0.82, 0.82)
            ay = _clamp_f(fy - uy * 0.42, -0.82, 0.82)
        spec.composition.camera_approach_xy = (ax, ay)
        notes.append("Separated composition.camera_approach_xy at least 0.28 units from focal_point_xy.")

    # 4. Spline point bounds & minimum vertex count (>= 2 points)
    valid_splines = []
    dropped_splines = 0
    clamped_spline_pts = False
    for sp in spec.splines:
        cleaned_pts: list[tuple[float, float]] = []
        for pt in sp.points_xy[:6]:
            px = _clamp_f(pt[0], -0.95, 0.95)
            py = _clamp_f(pt[1], -0.95, 0.95)
            if abs(px - float(pt[0])) > 1e-5 or abs(py - float(pt[1])) > 1e-5:
                clamped_spline_pts = True
            cleaned_pts.append((px, py))
        if len(cleaned_pts) < 2:
            dropped_splines += 1
            continue
        sp.points_xy = cleaned_pts
        valid_splines.append(sp)
    if dropped_splines:
        notes.append(f"Dropped {dropped_splines} spline(s) with fewer than 2 control points.")
    if clamped_spline_pts:
        notes.append("Clamped spline control points inside [-0.95..0.95].")
    spec.splines = valid_splines

    # 5. Zone center bounds & Single-Hero clearing alignment
    clamped_zones = False
    has_hero_clearing = False
    for zn in spec.zones:
        zx = _clamp_f(zn.center_xy[0], -0.75, 0.75)
        zy = _clamp_f(zn.center_xy[1], -0.75, 0.75)
        if abs(zx - float(zn.center_xy[0])) > 1e-5 or abs(zy - float(zn.center_xy[1])) > 1e-5:
            clamped_zones = True
        zn.center_xy = (zx, zy)
        if (zn.role or "").strip().upper() == "HERO_CLEARING":
            has_hero_clearing = True
    if clamped_zones:
        notes.append("Clamped zone centers inside [-0.75..0.75].")

    has_single_hero = any((lyr.placement_rule or "").strip().upper() == "SINGLE_HERO" for lyr in spec.props)
    if has_single_hero and not has_hero_clearing:
        spec.zones.append(
            ZoneSpec(
                role="HERO_CLEARING",
                center_xy=spec.composition.focal_point_xy,
                radius_m=12.0,
                flatten_strength=0.65,
            )
        )
        notes.append("Auto-created HERO_CLEARING zone at composition.focal_point_xy for SINGLE_HERO prop layer.")

    # 6. Surface story ranges (wind azimuth wraps to 0..360, ratios clamp to 0..1)
    story = spec.surface_story
    clamped_story = False
    raw_dir = float(story.wind_direction_deg)
    wrapped_dir = raw_dir % 360.0
    if abs(wrapped_dir - raw_dir) > 1e-6:
        story.wind_direction_deg = wrapped_dir
        clamped_story = True
    for attr in ("wind_strength", "patch_dryness", "decay_ratio", "moisture_bias"):
        raw_v = float(getattr(story, attr))
        cv = _clamp_f(raw_v, 0.0, 1.0)
        if abs(cv - raw_v) > 1e-6:
            setattr(story, attr, cv)
            clamped_story = True
    if clamped_story:
        notes.append("Normalized surface_story wind_direction_deg and clamped surface_story ratios to 0..1.")

    # 7. Matrix ecology alignment: resolve canonical biome_id, drop forbidden archetypes, clamp slopes & clearance
    valid_ids = set(list_biome_ids())
    resolved_id = match_biome_id(spec)
    if (spec.biome_id or "").strip().lower() not in valid_ids:
        spec.biome_id = resolved_id
        notes.append(f"Resolved canonical biome_id={resolved_id!r} from biome_rules_matrix.json.")
    else:
        spec.biome_id = spec.biome_id.strip().lower()

    rule = get_biome_rule(spec.biome_id)
    cutoffs = (rule.get("terrain_and_blending") or {}).get("dominant_slope_cutoffs_deg") or {}
    layers_map = biome_layer_map(spec.biome_id)
    canopy_max = float(cutoffs["canopy_max"]) if cutoffs.get("canopy_max") is not None else 28.0
    shrub_max = float(cutoffs["shrub_max"]) if cutoffs.get("shrub_max") is not None else 35.0
    canopy_layer = layers_map.get("canopy_trees") or {}
    min_tree_water_m = max(
        0.0,
        (float(canopy_layer["water_clearance_cm"]) if canopy_layer.get("water_clearance_cm") is not None else 150.0) / 100.0,
    )

    kept_props = []
    removed_forbidden = 0
    clamped_props = False
    for lyr in spec.props:
        is_hero = (lyr.placement_rule or "").strip().upper() == "SINGLE_HERO"
        is_geo = (lyr.archetype or "").strip().upper() in {"BOULDER", "ROCK_SPIRE", "RUIN_PILLAR", "ICE_CRYSTAL"}
        label_text = f"{lyr.name} {lyr.archetype.replace('_', ' ')}"
        if not is_hero and not is_geo and is_archetype_forbidden(label_text, spec.biome_id):
            removed_forbidden += 1
            continue
        arch = (lyr.archetype or "").strip().upper()
        if arch in {"BROADLEAF_TREE", "CONIFER_TREE", "DEAD_TREE"}:
            if canopy_max <= 0.0 and not is_hero:
                removed_forbidden += 1
                continue
            if float(lyr.max_slope_deg) > canopy_max > 0.0:
                lyr.max_slope_deg = canopy_max
                clamped_props = True
            if w_type == "WATER" and float(lyr.min_water_clearance) < min_tree_water_m:
                lyr.min_water_clearance = min_tree_water_m
                clamped_props = True
        elif arch == "SHRUB" and shrub_max > 0.0 and float(lyr.max_slope_deg) > shrub_max:
            lyr.max_slope_deg = shrub_max
            clamped_props = True
        kept_props.append(lyr)

    if removed_forbidden:
        spec.props = kept_props
        notes.append(f"Removed {removed_forbidden} forbidden prop layer(s) violating {spec.biome_id} rules.")
    if clamped_props:
        notes.append(f"Clamped vegetation slope/water clearance to {spec.biome_id} ecological cutoffs.")

    compatible_water = (rule.get("element_manifest") or {}).get("compatible_water") or []
    water_hint_text = f"{spec.biome_name} {spec.mood_summary}".lower()
    explicit_water_request = any(w in water_hint_text for w in ("lake", "river", "pond", "oasis", "creek", "stream", "coast", "ocean", "sea", "waterfall"))
    if w_type != "NONE" and not compatible_water and not explicit_water_request and spec.biome_id == "arid_desert":
        notes.append(f"Note: {spec.biome_id} has no compatible_water in biome_rules_matrix.json; verify water_type={w_type} is intentional.")

    # 8. Season normalization & biome-gated seasonal sanity checks
    raw_season = str(getattr(spec, "season", "") or "").strip().lower()
    if raw_season not in VALID_SEASONS:
        inferred = infer_season_from_text(f"{spec.biome_name} {spec.mood_summary} {spec.groundcover_style}")
        spec.season = inferred
        notes.append(f"Normalized season={inferred!r} for {spec.biome_id}.")
    else:
        spec.season = normalize_season(raw_season)

    season_mod = resolve_season_modifiers(
        spec.biome_id,
        spec.season,
        base_wind_strength=float(spec.surface_story.wind_strength),
    )
    if not season_mod["supports_snow"] and gc_style == "SNOW_ICE_SHARDS":
        spec.groundcover_style = "ARID_SCRUB_PEBBLES" if spec.biome_id in {"arid_desert", "mediterranean_chaparral"} else "FOREST_MOSS_FERNS"
        notes.append(
            f"Gated snow groundcover off for non-snow biome {spec.biome_id} "
            f"(mode={season_mod['effective_season_mode']})."
        )
    if season_mod["effective_season_mode"] == "subtle_arid" and gc_style == "AUTUMN_LEAF_LITTER":
        spec.groundcover_style = "ARID_SCRUB_PEBBLES"
        notes.append(f"Replaced autumn leaf litter with ARID_SCRUB_PEBBLES for {spec.biome_id}.")

    return notes

"""Terrain, distant horizon aerial-perspective, and water/lava/ice surface shader builders."""

from __future__ import annotations

from pathlib import Path

import bpy

from ...core.ecology_rules import (
    PATCH_NOISE_DETAIL,
    PATCH_NOISE_ROUGHNESS,
    PATCH_NOISE_SCALE,
    PATCH_THRESHOLD_BASE,
    PATCH_THRESHOLD_GAIN,
    VEGETATED_GROUNDCOVER_STYLES,
    get_biome_weathering_profile,
)
from ..node_graph import ensure_node_tree, get_socket, rgba, set_enum_safe
from .moss_mask import build_directional_moss_mask
from .pbr_sampling import _build_box_pbr_sample
from ...core.schema import AtmosphereSpec, PolyHavenAssetsSpec, PropLayerSpec, SurfaceStorySpec, TerrainMaterialSpec
from ...core.spec_validator import compute_moss_shade_direction


def build_terrain_material(
    spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    atmosphere: AtmosphereSpec | None = None,
    assets: PolyHavenAssetsSpec | None = None,
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    landform_type: str = "VALLEY_RIVER",
    name: str = "AI_Biome_Terrain_Mat",
    surface_story: SurfaceStorySpec | None = None,
) -> bpy.types.Material:
    """Build a Photoreal (dry-clamped triplanar Poly Haven PBR + shoreline-gated wet zone) or Stylized terrain shader."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    story = surface_story or SurfaceStorySpec()
    is_vegetated_style = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper() in VEGETATED_GROUNDCOVER_STYLES
    pbr = downloaded_pbr or {}
    asset_cfg = assets or PolyHavenAssetsSpec()
    has_liquid_water = atmosphere is not None and atmosphere.water_type == "WATER"
    is_coast = (landform_type or "").strip().upper() == "COAST_ISLAND"
    weathering = get_biome_weathering_profile(groundcover_style, spec)

    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (1860, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (1480, 0)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    geom = nodes.new("ShaderNodeNewGeometry")
    geom.location = (-1680, 220)

    sep_norm = nodes.new("ShaderNodeSeparateXYZ")
    sep_norm.location = (-1400, 320)
    links.new(geom.outputs["Normal"], sep_norm.inputs["Vector"])

    height_attr = nodes.new("ShaderNodeAttribute")
    height_attr.attribute_name = "biome_height_norm"
    height_attr.location = (-1680, -80)

    # Ecological shoreline attribute computed inside AI_Terrain GN (0.0 everywhere when water_type != 'WATER')
    shoreline_attr = nodes.new("ShaderNodeAttribute")
    shoreline_attr.attribute_name = "biome_shoreline_mask"
    shoreline_attr.location = (560, -340)

    moisture_attr = nodes.new("ShaderNodeAttribute")
    moisture_attr.attribute_name = "biome_moisture"
    moisture_attr.location = (320, 420)

    flow_attr = nodes.new("ShaderNodeAttribute")
    flow_attr.attribute_name = "biome_erosion_flow"
    flow_attr.location = (320, 620)

    talus_attr = nodes.new("ShaderNodeAttribute")
    talus_attr.attribute_name = "biome_talus"
    talus_attr.location = (-360, 640)

    wear_attr = nodes.new("ShaderNodeAttribute")
    wear_attr.attribute_name = "biome_wear"
    wear_attr.location = (-560, 560)

    path_attr = nodes.new("ShaderNodeAttribute")
    path_attr.attribute_name = "biome_path_mask"
    path_attr.location = (1180, 420)

    macro_noise = nodes.new("ShaderNodeTexNoise")
    macro_noise.location = (-1400, -240)
    macro_noise.inputs["Scale"].default_value = 0.04 if not is_stylized else 0.06
    macro_noise.inputs["Detail"].default_value = 7.0 if not is_stylized else 3.0
    macro_noise.inputs["Roughness"].default_value = 0.62 if not is_stylized else 0.45
    links.new(geom.outputs["Position"], macro_noise.inputs["Vector"])

    med_noise = nodes.new("ShaderNodeTexNoise")
    med_noise.location = (-1400, -520)
    med_noise.inputs["Scale"].default_value = 0.35 if not is_stylized else 0.22
    med_noise.inputs["Detail"].default_value = 8.0 if not is_stylized else 3.5
    med_noise.inputs["Roughness"].default_value = 0.68 if not is_stylized else 0.42
    med_noise.inputs["Distortion"].default_value = 0.25 if not is_stylized else 0.5
    links.new(geom.outputs["Position"], med_noise.inputs["Vector"])

    micro_noise = nodes.new("ShaderNodeTexNoise")
    micro_noise.location = (-1400, -800)
    micro_noise.inputs["Scale"].default_value = 6.5 if not is_stylized else 0.9
    micro_noise.inputs["Detail"].default_value = 11.0 if not is_stylized else 2.0
    micro_noise.inputs["Roughness"].default_value = 0.78 if not is_stylized else 0.4
    links.new(geom.outputs["Position"], micro_noise.inputs["Vector"])

    # Real Poly Haven triplanar PBR layers (Photoreal mode)
    low_pbr_col = low_pbr_rough = low_pbr_bump = low_pbr_nor = None
    cliff_pbr_col = cliff_pbr_rough = cliff_pbr_bump = cliff_pbr_nor = None
    peak_pbr_col = peak_pbr_rough = peak_pbr_bump = peak_pbr_nor = None

    if not is_stylized:
        eff_g_tile = max(3.5, min(12.0, float(asset_cfg.ground_tile_meters)))
        eff_c_tile = max(4.5, min(16.0, float(asset_cfg.cliff_tile_meters)))
        low_pbr_col, low_pbr_rough, low_pbr_bump, low_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("lowland"),
            tile_meters=eff_g_tile,
            tint_color=spec.lowland_color,
            fallback_roughness=spec.lowland_roughness,
            x_base=-680,
            y_base=860,
            tint_strength=0.22,
            dual_scale=True,
        )
        cliff_pbr_col, cliff_pbr_rough, cliff_pbr_bump, cliff_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("cliff"),
            tile_meters=eff_c_tile,
            tint_color=spec.cliff_color,
            fallback_roughness=spec.cliff_roughness,
            x_base=-680,
            y_base=1680,
            tint_strength=0.18,
            dual_scale=True,
        )
        peak_pbr_col, peak_pbr_rough, peak_pbr_bump, peak_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("peak"),
            tile_meters=eff_g_tile * 1.35,
            tint_color=spec.peak_color,
            fallback_roughness=spec.peak_roughness,
            x_base=-680,
            y_base=2480,
            tint_strength=0.20,
            dual_scale=True,
        )

    strata_map = nodes.new("ShaderNodeMapping")
    strata_map.location = (-1680, -1080)
    strata_map.inputs["Scale"].default_value = (0.14, 0.14, 0.65)
    links.new(geom.outputs["Position"], strata_map.inputs["Vector"])

    strata_noise = nodes.new("ShaderNodeTexNoise")
    strata_noise.location = (-1400, -1080)
    set_enum_safe(strata_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(strata_noise, "normalize"):
        strata_noise.normalize = True
    strata_noise.inputs["Detail"].default_value = 9.0 if not is_stylized else 3.0
    strata_noise.inputs["Roughness"].default_value = 0.68 if not is_stylized else 0.42
    strata_noise.inputs["Distortion"].default_value = 0.35 if not is_stylized else 0.18
    links.new(strata_map.outputs["Vector"], strata_noise.inputs["Vector"])

    # High-frequency organic rock crag & fissure detail (domain-warped ridged multifractal — no geometric Voronoi webs!)
    cliff_crag_noise = nodes.new("ShaderNodeTexNoise")
    cliff_crag_noise.location = (-1160, -1560)
    set_enum_safe(cliff_crag_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(cliff_crag_noise, "normalize"):
        cliff_crag_noise.normalize = True
    cliff_crag_noise.inputs["Scale"].default_value = 1.85 if not is_stylized else 0.9
    cliff_crag_noise.inputs["Detail"].default_value = 10.0 if not is_stylized else 3.0
    cliff_crag_noise.inputs["Roughness"].default_value = 0.72
    cliff_crag_noise.inputs["Distortion"].default_value = 0.42
    links.new(geom.outputs["Position"], cliff_crag_noise.inputs["Vector"])

    # Organic height perturbation
    noise_shift = nodes.new("ShaderNodeMath")
    noise_shift.operation = "MULTIPLY_ADD"
    noise_shift.location = (-1040, -80)
    noise_shift.inputs[1].default_value = 0.14 if not is_stylized else 0.07
    noise_shift.inputs[2].default_value = -0.07 if not is_stylized else -0.035
    links.new(macro_noise.outputs["Fac"], noise_shift.inputs[0])

    noisy_height = nodes.new("ShaderNodeMath")
    noisy_height.operation = "ADD"
    noisy_height.use_clamp = True
    noisy_height.location = (-840, -80)
    links.new(height_attr.outputs["Fac"], noisy_height.inputs[0])
    links.new(noise_shift.outputs["Value"], noisy_height.inputs[1])

    # 1. Lowland -> Midland blend (strictly gated off beach aprons < 2.2m and steep cliffs > 28 deg when water/mossy tundra is active!)
    water_dist_attr = None
    if has_liquid_water:
        water_dist_attr = nodes.new("ShaderNodeAttribute")
        water_dist_attr.attribute_name = "biome_water_signed_dist"
        water_dist_attr.location = (-1680, -320)

    mid_mask = nodes.new("ShaderNodeMapRange")
    mid_mask.location = (-560, 40)
    mid_mask.clamp = True
    mid_mask.interpolation_type = "SMOOTHSTEP"
    mid_mask.inputs["From Min"].default_value = 0.15 if not is_stylized else 0.22
    mid_mask.inputs["From Max"].default_value = (
        max(0.32, spec.peak_height_ratio * 0.72)
        if not is_stylized
        else max(0.34, spec.peak_height_ratio * 0.56)
    )
    links.new(noisy_height.outputs["Value"], mid_mask.inputs["Value"])
    mid_fac_sock = mid_mask.outputs["Result"]

    is_green_midland = (
        spec.midland_color[1] > spec.midland_color[0] * 1.06
        and spec.midland_color[1] > spec.midland_color[2] * 1.12
    )
    if has_liquid_water and water_dist_attr is not None:
        # Keep the beach apron (< 2.2m) pure lowland_color; ramp upper moss/tundra shelves above 4.5m on coasts
        above_beach = nodes.new("ShaderNodeMapRange")
        above_beach.location = (-560, -140)
        above_beach.clamp = True
        above_beach.interpolation_type = "SMOOTHSTEP"
        above_beach.inputs["From Min"].default_value = 4.5 if (is_coast or is_green_midland) else 2.2
        above_beach.inputs["From Max"].default_value = 7.5 if (is_coast or is_green_midland) else 4.5
        links.new(water_dist_attr.outputs["Fac"], above_beach.inputs["Value"])

        mid_above_mul = nodes.new("ShaderNodeMath")
        mid_above_mul.operation = "MULTIPLY"
        mid_above_mul.use_clamp = True
        mid_above_mul.location = (-380, -20)
        links.new(mid_fac_sock, mid_above_mul.inputs[0])
        links.new(above_beach.outputs["Result"], mid_above_mul.inputs[1])
        mid_fac_sock = mid_above_mul.outputs["Value"]

    if is_coast or is_green_midland:
        # Restrict moss/tundra midland tint strictly to flat elevated shelves (normal.Z > 0.78) so steep cliffs stay crisp dark rock!
        flat_shelf_mask = nodes.new("ShaderNodeMapRange")
        flat_shelf_mask.location = (-560, -320)
        flat_shelf_mask.clamp = True
        flat_shelf_mask.interpolation_type = "SMOOTHSTEP"
        flat_shelf_mask.inputs["From Min"].default_value = 0.78
        flat_shelf_mask.inputs["From Max"].default_value = 0.90
        links.new(sep_norm.outputs["Z"], flat_shelf_mask.inputs["Value"])

        mid_flat_mul = nodes.new("ShaderNodeMath")
        mid_flat_mul.operation = "MULTIPLY"
        mid_flat_mul.use_clamp = True
        mid_flat_mul.location = (-320, -120)
        links.new(mid_fac_sock, mid_flat_mul.inputs[0])
        links.new(flat_shelf_mask.outputs["Result"], mid_flat_mul.inputs[1])
        mid_fac_sock = mid_flat_mul.outputs["Value"]

    mix_low_mid = nodes.new("ShaderNodeMix")
    mix_low_mid.data_type = "RGBA"
    mix_low_mid.location = (-220, 120)
    if low_pbr_col is not None:
        links.new(low_pbr_col, get_socket(mix_low_mid.inputs, "A", socket_type="RGBA"))
        mid_tint = nodes.new("ShaderNodeMix")
        mid_tint.data_type = "RGBA"
        mid_tint.blend_type = "MULTIPLY"
        mid_tint.location = (-440, 260)
        get_socket(mid_tint.inputs, "Factor", socket_type="VALUE").default_value = 0.36
        links.new(low_pbr_col, get_socket(mid_tint.inputs, "A", socket_type="RGBA"))
        get_socket(mid_tint.inputs, "B", socket_type="RGBA").default_value = rgba(
            tuple(min(1.0, c * 1.4 + 0.25) for c in spec.midland_color)
        )
        links.new(get_socket(mid_tint.outputs, "Result", socket_type="RGBA"), get_socket(mix_low_mid.inputs, "B", socket_type="RGBA"))
    else:
        get_socket(mix_low_mid.inputs, "A", socket_type="RGBA").default_value = rgba(spec.lowland_color)
        get_socket(mix_low_mid.inputs, "B", socket_type="RGBA").default_value = rgba(spec.midland_color)
    links.new(mid_fac_sock, get_socket(mix_low_mid.inputs, "Factor", socket_type="VALUE"))

    # 2. Steep Cliff Mask + Organic Noise Breakup + Bedrock Wear (eliminates smooth airbrushed slope seams!)
    slope_breakup = nodes.new("ShaderNodeMath")
    slope_breakup.operation = "MULTIPLY_ADD"
    slope_breakup.location = (-920, 340)
    slope_breakup.inputs[1].default_value = 0.24 if not is_stylized else 0.08
    slope_breakup.inputs[2].default_value = -0.12 if not is_stylized else -0.04
    links.new(med_noise.outputs["Fac"], slope_breakup.inputs[0])

    noisy_nz = nodes.new("ShaderNodeMath")
    noisy_nz.operation = "ADD"
    noisy_nz.use_clamp = True
    noisy_nz.location = (-740, 340)
    links.new(sep_norm.outputs["Z"], noisy_nz.inputs[0])
    links.new(slope_breakup.outputs["Value"], noisy_nz.inputs[1])

    slope_pad = 0.12 if not is_stylized else 0.05
    cliff_mask = nodes.new("ShaderNodeMapRange")
    cliff_mask.location = (-560, 320)
    cliff_mask.clamp = True
    cliff_mask.interpolation_type = "SMOOTHSTEP"
    # On coastal cliffs, expose dark cliff_color cleanly for slope > 28 deg (cos(28) ~= 0.883) so zero green bleeds onto sea cliffs!
    cliff_from_min = 0.74 if (is_coast and not is_stylized) else max(0.05, spec.cliff_slope_threshold - (slope_pad * 0.75 if not is_stylized else slope_pad))
    cliff_from_max = (
        0.885
        if (is_coast and not is_stylized)
        else (
            min(0.99, max(0.83, spec.cliff_slope_threshold + slope_pad * 0.95))
            if not is_stylized
            else min(0.99, spec.cliff_slope_threshold + slope_pad * 0.65)
        )
    )
    cliff_mask.inputs["From Min"].default_value = cliff_from_min
    cliff_mask.inputs["From Max"].default_value = cliff_from_max
    cliff_mask.inputs["To Min"].default_value = 1.0
    cliff_mask.inputs["To Max"].default_value = 0.0
    links.new(noisy_nz.outputs["Value"], cliff_mask.inputs["Value"])

    wear_boost = nodes.new("ShaderNodeMath")
    wear_boost.operation = "MULTIPLY"
    wear_boost.location = (-360, 520)
    wear_boost.inputs[1].default_value = 0.45 if not is_stylized else 0.25
    links.new(wear_attr.outputs["Fac"], wear_boost.inputs[0])

    eff_cliff_mask = nodes.new("ShaderNodeMath")
    eff_cliff_mask.operation = "ADD"
    eff_cliff_mask.use_clamp = True
    eff_cliff_mask.location = (-160, 320)
    links.new(cliff_mask.outputs["Result"], eff_cliff_mask.inputs[0])
    links.new(wear_boost.outputs["Value"], eff_cliff_mask.inputs[1])
    cliff_fac_sock = eff_cliff_mask.outputs["Value"]

    if cliff_pbr_col is not None:
        # Modulate real cliff PBR with organic horizontal strata + subtle ridged crag contrast (no geometric webs!)
        cliff_strata_range = nodes.new("ShaderNodeMapRange")
        cliff_strata_range.location = (-440, 460)
        cliff_strata_range.clamp = True
        cliff_strata_range.inputs["From Min"].default_value = 0.0
        cliff_strata_range.inputs["From Max"].default_value = 1.0
        cliff_strata_range.inputs["To Min"].default_value = 0.66
        cliff_strata_range.inputs["To Max"].default_value = 1.24
        links.new(strata_noise.outputs["Fac"], cliff_strata_range.inputs["Value"])

        cliff_strata_mul = nodes.new("ShaderNodeMix")
        cliff_strata_mul.data_type = "RGBA"
        cliff_strata_mul.blend_type = "MULTIPLY"
        cliff_strata_mul.location = (-200, 440)
        get_socket(cliff_strata_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.52
        links.new(cliff_pbr_col, get_socket(cliff_strata_mul.inputs, "A", socket_type="RGBA"))
        links.new(cliff_strata_range.outputs["Result"], get_socket(cliff_strata_mul.inputs, "B", socket_type="RGBA"))
        cliff_col_sock = get_socket(cliff_strata_mul.outputs, "Result", socket_type="RGBA")
    else:
        strata_tint = nodes.new("ShaderNodeMix")
        strata_tint.data_type = "RGBA"
        strata_tint.location = (-220, 380)
        darker_cliff = tuple(max(0.01, c * 0.56) for c in spec.cliff_color)
        lighter_cliff = tuple(min(1.0, c * 1.30) for c in spec.cliff_color)
        get_socket(strata_tint.inputs, "A", socket_type="RGBA").default_value = rgba(darker_cliff)
        get_socket(strata_tint.inputs, "B", socket_type="RGBA").default_value = rgba(lighter_cliff)
        links.new(strata_noise.outputs["Fac"], get_socket(strata_tint.inputs, "Factor", socket_type="VALUE"))
        cliff_col_sock = get_socket(strata_tint.outputs, "Result", socket_type="RGBA")

    mix_ground_cliff = nodes.new("ShaderNodeMix")
    mix_ground_cliff.data_type = "RGBA"
    mix_ground_cliff.location = (220, 180)
    links.new(
        get_socket(mix_low_mid.outputs, "Result", socket_type="RGBA"),
        get_socket(mix_ground_cliff.inputs, "A", socket_type="RGBA"),
    )
    links.new(cliff_col_sock, get_socket(mix_ground_cliff.inputs, "B", socket_type="RGBA"))
    links.new(cliff_fac_sock, get_socket(mix_ground_cliff.inputs, "Factor", socket_type="VALUE"))

    # 3. High-altitude Peak / Snow / Ridge mask (gated for non-snow biomes so rims never bleach flat white!)
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    is_non_snow_peak = style_key != "SNOW_ICE_SHARDS" and spec.peak_roughness >= 0.65
    peak_pad = 0.10 if not is_stylized else 0.04
    peak_from_min = (
        max(0.72, spec.peak_height_ratio - peak_pad)
        if is_non_snow_peak
        else max(0.1, spec.peak_height_ratio - peak_pad)
    )
    peak_height_mask = nodes.new("ShaderNodeMapRange")
    peak_height_mask.location = (-560, -260)
    peak_height_mask.clamp = True
    peak_height_mask.interpolation_type = "SMOOTHSTEP"
    peak_height_mask.inputs["From Min"].default_value = peak_from_min
    peak_height_mask.inputs["From Max"].default_value = min(1.0, max(peak_from_min + 0.08, spec.peak_height_ratio + peak_pad))
    links.new(noisy_height.outputs["Value"], peak_height_mask.inputs["Value"])

    not_sheer = nodes.new("ShaderNodeMapRange")
    not_sheer.location = (-560, -500)
    not_sheer.clamp = True
    not_sheer.inputs["From Min"].default_value = max(0.1, spec.cliff_slope_threshold - 0.18)
    not_sheer.inputs["From Max"].default_value = min(0.98, spec.cliff_slope_threshold)
    links.new(sep_norm.outputs["Z"], not_sheer.inputs["Value"])

    peak_mask = nodes.new("ShaderNodeMath")
    peak_mask.operation = "MULTIPLY"
    peak_mask.use_clamp = True
    peak_mask.location = (-220, -320)
    links.new(peak_height_mask.outputs["Result"], peak_mask.inputs[0])
    links.new(not_sheer.outputs["Result"], peak_mask.inputs[1])

    peak_fac_sock = peak_mask.outputs["Value"]
    if is_non_snow_peak:
        peak_cap = nodes.new("ShaderNodeMath")
        peak_cap.operation = "MULTIPLY"
        peak_cap.use_clamp = True
        peak_cap.location = (-40, -320)
        peak_cap.inputs[1].default_value = 0.42
        links.new(peak_fac_sock, peak_cap.inputs[0])
        peak_fac_sock = peak_cap.outputs["Value"]

    mix_peak = nodes.new("ShaderNodeMix")
    mix_peak.data_type = "RGBA"
    mix_peak.location = (440, 180)
    links.new(
        get_socket(mix_ground_cliff.outputs, "Result", socket_type="RGBA"),
        get_socket(mix_peak.inputs, "A", socket_type="RGBA"),
    )
    if peak_pbr_col is not None:
        links.new(peak_pbr_col, get_socket(mix_peak.inputs, "B", socket_type="RGBA"))
    else:
        # Modulate peak_color with rock grain & med_noise so untextured peaks never bleach into flat solid white!
        peak_grain = nodes.new("ShaderNodeMapRange")
        peak_grain.location = (40, -200)
        peak_grain.clamp = True
        peak_grain.inputs["To Min"].default_value = 0.72
        peak_grain.inputs["To Max"].default_value = 1.14
        links.new(med_noise.outputs["Fac"], peak_grain.inputs["Value"])

        peak_rock_blend = nodes.new("ShaderNodeMix")
        peak_rock_blend.data_type = "RGBA"
        peak_rock_blend.location = (180, -80)
        get_socket(peak_rock_blend.inputs, "Factor", socket_type="VALUE").default_value = 0.35 if is_non_snow_peak else 0.16
        get_socket(peak_rock_blend.inputs, "A", socket_type="RGBA").default_value = rgba(spec.peak_color)
        links.new(cliff_col_sock, get_socket(peak_rock_blend.inputs, "B", socket_type="RGBA"))

        peak_mod = nodes.new("ShaderNodeMix")
        peak_mod.data_type = "RGBA"
        peak_mod.blend_type = "MULTIPLY"
        peak_mod.location = (300, -80)
        get_socket(peak_mod.inputs, "Factor", socket_type="VALUE").default_value = 0.78 if not is_stylized else 0.35
        links.new(get_socket(peak_rock_blend.outputs, "Result", socket_type="RGBA"), get_socket(peak_mod.inputs, "A", socket_type="RGBA"))
        links.new(peak_grain.outputs["Result"], get_socket(peak_mod.inputs, "B", socket_type="RGBA"))
        links.new(get_socket(peak_mod.outputs, "Result", socket_type="RGBA"), get_socket(mix_peak.inputs, "B", socket_type="RGBA"))
    links.new(peak_fac_sock, get_socket(mix_peak.inputs, "Factor", socket_type="VALUE"))

    albedo_sock = get_socket(mix_peak.outputs, "Result", socket_type="RGBA")

    # 3b. Cliff-Base Talus & Scree Aprons (biome_talus blends loose gritty rock/sediment debris fans at cliff bases!)
    scree_noise = nodes.new("ShaderNodeTexNoise")
    scree_noise.location = (-1400, -1320)
    scree_noise.inputs["Scale"].default_value = 15.5 if not is_stylized else 2.2
    scree_noise.inputs["Detail"].default_value = 9.5 if not is_stylized else 3.0
    scree_noise.inputs["Roughness"].default_value = 0.76 if not is_stylized else 0.45
    links.new(geom.outputs["Position"], scree_noise.inputs["Vector"])

    talus_grit = nodes.new("ShaderNodeMapRange")
    talus_grit.location = (180, 560)
    talus_grit.clamp = True
    talus_grit.inputs["To Min"].default_value = 0.72
    talus_grit.inputs["To Max"].default_value = 1.28
    links.new(scree_noise.outputs["Fac"], talus_grit.inputs["Value"])

    talus_base_mix = nodes.new("ShaderNodeMix")
    talus_base_mix.data_type = "RGBA"
    talus_base_mix.location = (180, 420)
    get_socket(talus_base_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.58
    if cliff_pbr_col is not None and low_pbr_col is not None:
        links.new(low_pbr_col, get_socket(talus_base_mix.inputs, "A", socket_type="RGBA"))
        links.new(cliff_pbr_col, get_socket(talus_base_mix.inputs, "B", socket_type="RGBA"))
    else:
        get_socket(talus_base_mix.inputs, "A", socket_type="RGBA").default_value = rgba(weathering["talus_color"])
        links.new(cliff_col_sock, get_socket(talus_base_mix.inputs, "B", socket_type="RGBA"))

    talus_shaded = nodes.new("ShaderNodeMix")
    talus_shaded.data_type = "RGBA"
    talus_shaded.blend_type = "MULTIPLY"
    talus_shaded.location = (380, 480)
    get_socket(talus_shaded.inputs, "Factor", socket_type="VALUE").default_value = 0.55 if not is_stylized else 0.25
    links.new(get_socket(talus_base_mix.outputs, "Result", socket_type="RGBA"), get_socket(talus_shaded.inputs, "A", socket_type="RGBA"))
    links.new(talus_grit.outputs["Result"], get_socket(talus_shaded.inputs, "B", socket_type="RGBA"))

    talus_strength = nodes.new("ShaderNodeMath")
    talus_strength.operation = "MULTIPLY"
    talus_strength.use_clamp = True
    talus_strength.location = (380, 640)
    talus_strength.inputs[1].default_value = 0.72 if not is_stylized else 0.42
    links.new(talus_attr.outputs["Fac"], talus_strength.inputs[0])

    mix_talus = nodes.new("ShaderNodeMix")
    mix_talus.data_type = "RGBA"
    mix_talus.location = (560, 280)
    links.new(talus_strength.outputs["Value"], get_socket(mix_talus.inputs, "Factor", socket_type="VALUE"))
    links.new(albedo_sock, get_socket(mix_talus.inputs, "A", socket_type="RGBA"))
    links.new(get_socket(talus_shaded.outputs, "Result", socket_type="RGBA"), get_socket(mix_talus.inputs, "B", socket_type="RGBA"))
    albedo_sock = get_socket(mix_talus.outputs, "Result", socket_type="RGBA")

    # 4. Macro anti-tiling breakup + hydraulic flow & concavity gully richness + AO crevices
    if not is_stylized:
        has_real_pbr = low_pbr_col is not None or cliff_pbr_col is not None
        var_range = nodes.new("ShaderNodeMapRange")
        var_range.location = (440, -100)
        var_range.inputs["To Min"].default_value = 0.72 if has_real_pbr else 0.45
        var_range.inputs["To Max"].default_value = 1.24 if has_real_pbr else 1.35
        links.new(macro_noise.outputs["Fac"], var_range.inputs["Value"])

        albedo_var = nodes.new("ShaderNodeMix")
        albedo_var.data_type = "RGBA"
        albedo_var.blend_type = "MULTIPLY"
        albedo_var.location = (680, 160)
        get_socket(albedo_var.inputs, "Factor", socket_type="VALUE").default_value = 0.44 if has_real_pbr else 0.58
        links.new(albedo_sock, get_socket(albedo_var.inputs, "A", socket_type="RGBA"))
        links.new(var_range.outputs["Result"], get_socket(albedo_var.inputs, "B", socket_type="RGBA"))

        # Combine concavity moisture + hydraulic biome_erosion_flow inside carved drainage gullies (100% biome-matched tint!)
        moist_gully = nodes.new("ShaderNodeMath")
        moist_gully.operation = "MULTIPLY"
        moist_gully.use_clamp = True
        moist_gully.location = (520, 420)
        moist_gully.inputs[1].default_value = 0.24
        links.new(moisture_attr.outputs["Fac"], moist_gully.inputs[0])

        flow_gully = nodes.new("ShaderNodeMath")
        flow_gully.operation = "MULTIPLY"
        flow_gully.use_clamp = True
        flow_gully.location = (520, 580)
        flow_gully.inputs[1].default_value = 0.44
        links.new(flow_attr.outputs["Fac"], flow_gully.inputs[0])

        gully_fac = nodes.new("ShaderNodeMath")
        gully_fac.operation = "MAXIMUM"
        gully_fac.use_clamp = True
        gully_fac.location = (680, 480)
        links.new(moist_gully.outputs["Value"], gully_fac.inputs[0])
        links.new(flow_gully.outputs["Value"], gully_fac.inputs[1])

        gully_dark = nodes.new("ShaderNodeMix")
        gully_dark.data_type = "RGBA"
        gully_dark.blend_type = "MULTIPLY"
        gully_dark.location = (840, 340)
        links.new(gully_fac.outputs["Value"], get_socket(gully_dark.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(albedo_var.outputs, "Result", socket_type="RGBA"), get_socket(gully_dark.inputs, "A", socket_type="RGBA"))
        get_socket(gully_dark.inputs, "B", socket_type="RGBA").default_value = weathering["flow_channel_tint"]

        ao = nodes.new("ShaderNodeAmbientOcclusion")
        ao.samples = 8
        ao.location = (840, 560)
        ao.inputs["Distance"].default_value = 3.0
        links.new(get_socket(gully_dark.outputs, "Result", socket_type="RGBA"), ao.inputs["Color"])

        ao_dark = nodes.new("ShaderNodeMix")
        ao_dark.data_type = "RGBA"
        ao_dark.blend_type = "MULTIPLY"
        ao_dark.location = (1040, 180)
        get_socket(ao_dark.inputs, "Factor", socket_type="VALUE").default_value = 0.45
        links.new(get_socket(gully_dark.outputs, "Result", socket_type="RGBA"), get_socket(ao_dark.inputs, "A", socket_type="RGBA"))
        links.new(ao.outputs["AO"], get_socket(ao_dark.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(ao_dark.outputs, "Result", socket_type="RGBA")
    else:
        hsv = nodes.new("ShaderNodeHueSaturation")
        hsv.location = (740, 180)
        hsv.inputs["Saturation"].default_value = 1.24
        hsv.inputs["Value"].default_value = 1.06
        links.new(albedo_sock, hsv.inputs["Color"])
        albedo_sock = hsv.outputs["Color"]

    # 5. Strictly shoreline-gated wet band + damp lakeside loam + submerged riverbed silt/gravel override (ONLY when water_type == 'WATER')
    wet_mask_sock = None
    if has_liquid_water and water_dist_attr is not None:
        # Soft secondary damp lakeside loam transition (0.0m..2.8m above waterline) with med_noise breakup
        damp_bank_map = nodes.new("ShaderNodeMapRange")
        damp_bank_map.location = (960, 60)
        damp_bank_map.clamp = True
        damp_bank_map.interpolation_type = "SMOOTHSTEP"
        damp_bank_map.inputs["From Min"].default_value = 0.0
        damp_bank_map.inputs["From Max"].default_value = 2.8
        damp_bank_map.inputs["To Min"].default_value = 1.0
        damp_bank_map.inputs["To Max"].default_value = 0.0
        links.new(water_dist_attr.outputs["Fac"], damp_bank_map.inputs["Value"])

        damp_noise_mod = nodes.new("ShaderNodeMapRange")
        damp_noise_mod.location = (960, 220)
        damp_noise_mod.clamp = True
        damp_noise_mod.inputs["From Min"].default_value = 0.25
        damp_noise_mod.inputs["From Max"].default_value = 0.78
        damp_noise_mod.inputs["To Min"].default_value = 0.55
        damp_noise_mod.inputs["To Max"].default_value = 1.0
        links.new(med_noise.outputs["Fac"], damp_noise_mod.inputs["Value"])

        damp_bank_fac = nodes.new("ShaderNodeMath")
        damp_bank_fac.operation = "MULTIPLY"
        damp_bank_fac.use_clamp = True
        damp_bank_fac.location = (1080, 120)
        links.new(damp_bank_map.outputs["Result"], damp_bank_fac.inputs[0])
        links.new(damp_noise_mod.outputs["Result"], damp_bank_fac.inputs[1])

        damp_bank_darken = nodes.new("ShaderNodeMix")
        damp_bank_darken.data_type = "RGBA"
        damp_bank_darken.blend_type = "MULTIPLY"
        damp_bank_darken.location = (1120, 220)
        links.new(damp_bank_fac.outputs["Value"], get_socket(damp_bank_darken.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(damp_bank_darken.inputs, "A", socket_type="RGBA"))
        get_socket(damp_bank_darken.inputs, "B", socket_type="RGBA").default_value = (0.76, 0.78, 0.72, 1.0)
        albedo_sock = get_socket(damp_bank_darken.outputs, "Result", socket_type="RGBA")

        wet_mask_sock = shoreline_attr.outputs["Fac"]
        wet_darken = nodes.new("ShaderNodeMix")
        wet_darken.data_type = "RGBA"
        wet_darken.blend_type = "MULTIPLY"
        wet_darken.location = (1220, 160)
        links.new(wet_mask_sock, get_socket(wet_darken.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(wet_darken.inputs, "A", socket_type="RGBA"))
        get_socket(wet_darken.inputs, "B", socket_type="RGBA").default_value = (0.45, 0.43, 0.41, 1.0)
        albedo_sock = get_socket(wet_darken.outputs, "Result", socket_type="RGBA")

        # Submerged riverbed silt & gravel override (0.0m down to -2.5m -> non-repeating dark organic bed, never dry tiled grass!)
        submerged_depth_map = nodes.new("ShaderNodeMapRange")
        submerged_depth_map.location = (1160, -100)
        submerged_depth_map.clamp = True
        submerged_depth_map.interpolation_type = "SMOOTHSTEP"
        submerged_depth_map.inputs["From Min"].default_value = -2.5
        submerged_depth_map.inputs["From Max"].default_value = 0.0
        submerged_depth_map.inputs["To Min"].default_value = 1.0
        submerged_depth_map.inputs["To Max"].default_value = 0.0
        links.new(water_dist_attr.outputs["Fac"], submerged_depth_map.inputs["Value"])

        # Derive submerged bed silt/sand/rock colors from the biome's own lowland & cliff palette (no hardcoded green pond mud!)
        bed_dark = tuple(max(0.02, min(0.32, c * 0.40 + 0.012)) for c in spec.cliff_color)
        bed_light = tuple(max(0.035, min(0.46, c * 0.56 + 0.020)) for c in spec.lowland_color)
        silt_mix = nodes.new("ShaderNodeMix")
        silt_mix.data_type = "RGBA"
        silt_mix.location = (1160, 420)
        links.new(med_noise.outputs["Fac"], get_socket(silt_mix.inputs, "Factor", socket_type="VALUE"))
        get_socket(silt_mix.inputs, "A", socket_type="RGBA").default_value = rgba(bed_dark)
        get_socket(silt_mix.inputs, "B", socket_type="RGBA").default_value = rgba(bed_light)

        riverbed_mix = nodes.new("ShaderNodeMix")
        riverbed_mix.data_type = "RGBA"
        riverbed_mix.location = (1340, 220)
        links.new(submerged_depth_map.outputs["Result"], get_socket(riverbed_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(riverbed_mix.inputs, "A", socket_type="RGBA"))
        links.new(get_socket(silt_mix.outputs, "Result", socket_type="RGBA"), get_socket(riverbed_mix.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(riverbed_mix.outputs, "Result", socket_type="RGBA")

        # Subtle lacy white coastal surf-foam rim right along biome_water_signed_dist (0.0m .. 0.35m) on COAST_ISLAND
        if is_coast and not is_stylized:
            foam_lo = nodes.new("ShaderNodeMapRange")
            foam_lo.location = (1180, -240)
            foam_lo.clamp = True
            foam_lo.inputs["From Min"].default_value = -0.04
            foam_lo.inputs["From Max"].default_value = 0.06
            links.new(water_dist_attr.outputs["Fac"], foam_lo.inputs["Value"])

            foam_hi = nodes.new("ShaderNodeMapRange")
            foam_hi.location = (1180, -400)
            foam_hi.clamp = True
            foam_hi.interpolation_type = "SMOOTHSTEP"
            foam_hi.inputs["From Min"].default_value = 0.04
            foam_hi.inputs["From Max"].default_value = 0.35
            foam_hi.inputs["To Min"].default_value = 1.0
            foam_hi.inputs["To Max"].default_value = 0.0
            links.new(water_dist_attr.outputs["Fac"], foam_hi.inputs["Value"])

            foam_band = nodes.new("ShaderNodeMath")
            foam_band.operation = "MULTIPLY"
            foam_band.use_clamp = True
            foam_band.location = (1340, -300)
            links.new(foam_lo.outputs["Result"], foam_band.inputs[0])
            links.new(foam_hi.outputs["Result"], foam_band.inputs[1])

            foam_lace = nodes.new("ShaderNodeMapRange")
            foam_lace.location = (1340, -460)
            foam_lace.clamp = True
            foam_lace.inputs["From Min"].default_value = 0.42
            foam_lace.inputs["From Max"].default_value = 0.72
            foam_lace.inputs["To Min"].default_value = 0.0
            foam_lace.inputs["To Max"].default_value = 0.52
            links.new(scree_noise.outputs["Fac"], foam_lace.inputs["Value"])

            foam_fac = nodes.new("ShaderNodeMath")
            foam_fac.operation = "MULTIPLY"
            foam_fac.use_clamp = True
            foam_fac.location = (1480, -340)
            links.new(foam_band.outputs["Value"], foam_fac.inputs[0])
            links.new(foam_lace.outputs["Result"], foam_fac.inputs[1])

            foam_mix = nodes.new("ShaderNodeMix")
            foam_mix.data_type = "RGBA"
            foam_mix.location = (1480, 120)
            links.new(foam_fac.outputs["Value"], get_socket(foam_mix.inputs, "Factor", socket_type="VALUE"))
            links.new(albedo_sock, get_socket(foam_mix.inputs, "A", socket_type="RGBA"))
            get_socket(foam_mix.inputs, "B", socket_type="RGBA").default_value = (0.84, 0.88, 0.90, 1.0)
            albedo_sock = get_socket(foam_mix.outputs, "Result", socket_type="RGBA")

    # 5a. Subtle organic mottling on dry bare slopes (neutral charcoal for dark volcanic albedos; warm-dust vs damp-loam otherwise)
    if not is_stylized:
        low_lum = 0.2126 * spec.lowland_color[0] + 0.7152 * spec.lowland_color[1] + 0.0722 * spec.lowland_color[2]
        cliff_lum = 0.2126 * spec.cliff_color[0] + 0.7152 * spec.cliff_color[1] + 0.0722 * spec.cliff_color[2]
        is_dark_volcanic = low_lum < 0.08 or cliff_lum < 0.08

        soil_mottle_n = nodes.new("ShaderNodeMix")
        soil_mottle_n.data_type = "FLOAT"
        soil_mottle_n.location = (1180, 720)
        get_socket(soil_mottle_n.inputs, "Factor", socket_type="VALUE").default_value = 0.50
        links.new(macro_noise.outputs["Fac"], get_socket(soil_mottle_n.inputs, "A", socket_type="VALUE"))
        links.new(med_noise.outputs["Fac"], get_socket(soil_mottle_n.inputs, "B", socket_type="VALUE"))

        soil_mottle_map = nodes.new("ShaderNodeMapRange")
        soil_mottle_map.location = (1300, 720)
        soil_mottle_map.clamp = True
        soil_mottle_map.interpolation_type = "SMOOTHSTEP"
        soil_mottle_map.inputs["From Min"].default_value = 0.28
        soil_mottle_map.inputs["From Max"].default_value = 0.72
        links.new(get_socket(soil_mottle_n.outputs, "Result", socket_type="VALUE"), soil_mottle_map.inputs["Value"])

        soil_tone_mix = nodes.new("ShaderNodeMix")
        soil_tone_mix.data_type = "RGBA"
        soil_tone_mix.location = (1420, 720)
        links.new(soil_mottle_map.outputs["Result"], get_socket(soil_tone_mix.inputs, "Factor", socket_type="VALUE"))
        if is_dark_volcanic:
            # Neutral damp charcoal vs cool volcanic ash (never warm tan dust on black sand!)
            get_socket(soil_tone_mix.inputs, "A", socket_type="RGBA").default_value = (0.78, 0.80, 0.82, 1.0)
            get_socket(soil_tone_mix.inputs, "B", socket_type="RGBA").default_value = (1.08, 1.08, 1.10, 1.0)
        else:
            # Damp loam (slightly darker/cooler) vs warm granular dust (slightly lighter/warmer)
            get_socket(soil_tone_mix.inputs, "A", socket_type="RGBA").default_value = (0.82, 0.78, 0.73, 1.0)
            get_socket(soil_tone_mix.inputs, "B", socket_type="RGBA").default_value = (1.12, 1.07, 0.98, 1.0)

        non_cliff_fac = nodes.new("ShaderNodeMath")
        non_cliff_fac.operation = "MULTIPLY_ADD"
        non_cliff_fac.use_clamp = True
        non_cliff_fac.location = (1420, 580)
        non_cliff_fac.inputs[1].default_value = -0.36
        non_cliff_fac.inputs[2].default_value = 0.36
        links.new(cliff_fac_sock, non_cliff_fac.inputs[0])

        soil_mottle_mul = nodes.new("ShaderNodeMix")
        soil_mottle_mul.data_type = "RGBA"
        soil_mottle_mul.blend_type = "MULTIPLY"
        soil_mottle_mul.location = (1560, 640)
        links.new(non_cliff_fac.outputs["Value"], get_socket(soil_mottle_mul.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(soil_mottle_mul.inputs, "A", socket_type="RGBA"))
        links.new(get_socket(soil_tone_mix.outputs, "Result", socket_type="RGBA"), get_socket(soil_mottle_mul.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(soil_mottle_mul.outputs, "Result", socket_type="RGBA")

    # 5c. surface_story patchy dry breaks: warm-straw / dry-loam mottling in vegetated lowland, using the SAME
    # low-frequency Object-space noise the ecosystem GN uses to punch bare gaps in grass & fern carpets.
    if not is_stylized and is_vegetated_style and float(story.patch_dryness) > 0.01:
        dry_tc = nodes.new("ShaderNodeTexCoord")
        dry_tc.location = (900, 1180)

        dry_noise = nodes.new("ShaderNodeTexNoise")
        dry_noise.name = "AI_Patch_Noise"
        dry_noise.noise_dimensions = "3D"
        dry_noise.location = (1060, 1180)
        dry_noise.inputs["Scale"].default_value = float(PATCH_NOISE_SCALE)
        dry_noise.inputs["Detail"].default_value = float(PATCH_NOISE_DETAIL)
        dry_noise.inputs["Roughness"].default_value = float(PATCH_NOISE_ROUGHNESS)
        links.new(dry_tc.outputs["Object"], dry_noise.inputs["Vector"])

        dry_thresh = PATCH_THRESHOLD_BASE + PATCH_THRESHOLD_GAIN * max(0.0, min(1.0, float(story.patch_dryness)))
        dry_map = nodes.new("ShaderNodeMapRange")
        dry_map.location = (1220, 1180)
        dry_map.clamp = True
        dry_map.interpolation_type = "SMOOTHSTEP"
        # 1.0 inside the bare GN breaks, fading out over a slightly wider sun-bleached halo
        dry_map.inputs["From Min"].default_value = dry_thresh - 0.03
        dry_map.inputs["From Max"].default_value = dry_thresh + 0.09
        dry_map.inputs["To Min"].default_value = 1.0
        dry_map.inputs["To Max"].default_value = 0.0
        links.new(dry_noise.outputs["Fac"], dry_map.inputs["Value"])

        # Vegetated lowland only: fade out on cliffs, high ground and the wet shoreline band
        dry_low = nodes.new("ShaderNodeMapRange")
        dry_low.location = (1220, 1020)
        dry_low.clamp = True
        dry_low.inputs["From Min"].default_value = 0.62
        dry_low.inputs["From Max"].default_value = 0.88
        dry_low.inputs["To Min"].default_value = 1.0
        dry_low.inputs["To Max"].default_value = 0.0
        links.new(height_attr.outputs["Fac"], dry_low.inputs["Value"])

        dry_not_cliff = nodes.new("ShaderNodeMath")
        dry_not_cliff.operation = "SUBTRACT"
        dry_not_cliff.use_clamp = True
        dry_not_cliff.location = (1220, 880)
        dry_not_cliff.inputs[0].default_value = 1.0
        links.new(cliff_fac_sock, dry_not_cliff.inputs[1])

        dry_not_shore = nodes.new("ShaderNodeMath")
        dry_not_shore.operation = "SUBTRACT"
        dry_not_shore.use_clamp = True
        dry_not_shore.location = (1220, 800)
        dry_not_shore.inputs[0].default_value = 1.0
        links.new(shoreline_attr.outputs["Fac"], dry_not_shore.inputs[1])

        dry_g1 = nodes.new("ShaderNodeMath")
        dry_g1.operation = "MULTIPLY"
        dry_g1.use_clamp = True
        dry_g1.location = (1380, 1120)
        links.new(dry_map.outputs["Result"], dry_g1.inputs[0])
        links.new(dry_low.outputs["Result"], dry_g1.inputs[1])

        dry_g2 = nodes.new("ShaderNodeMath")
        dry_g2.operation = "MULTIPLY"
        dry_g2.use_clamp = True
        dry_g2.location = (1380, 980)
        links.new(dry_g1.outputs["Value"], dry_g2.inputs[0])
        links.new(dry_not_cliff.outputs["Value"], dry_g2.inputs[1])

        dry_g3 = nodes.new("ShaderNodeMath")
        dry_g3.operation = "MULTIPLY"
        dry_g3.use_clamp = True
        dry_g3.location = (1380, 860)
        links.new(dry_g2.outputs["Value"], dry_g3.inputs[0])
        links.new(dry_not_shore.outputs["Value"], dry_g3.inputs[1])

        dry_fac = nodes.new("ShaderNodeMath")
        dry_fac.operation = "MULTIPLY"
        dry_fac.use_clamp = True
        dry_fac.location = (1520, 940)
        links.new(dry_g3.outputs["Value"], dry_fac.inputs[0])
        dry_fac.inputs[1].default_value = 0.40 + 0.38 * max(0.0, min(1.0, float(story.patch_dryness)))

        # Straw vs dry loam mottling from the shared med + macro noise
        dry_mottle_n = nodes.new("ShaderNodeMix")
        dry_mottle_n.data_type = "FLOAT"
        dry_mottle_n.location = (1060, 1340)
        get_socket(dry_mottle_n.inputs, "Factor", socket_type="VALUE").default_value = 0.55
        links.new(macro_noise.outputs["Fac"], get_socket(dry_mottle_n.inputs, "A", socket_type="VALUE"))
        links.new(med_noise.outputs["Fac"], get_socket(dry_mottle_n.inputs, "B", socket_type="VALUE"))

        dry_mottle_map = nodes.new("ShaderNodeMapRange")
        dry_mottle_map.location = (1220, 1340)
        dry_mottle_map.clamp = True
        dry_mottle_map.interpolation_type = "SMOOTHSTEP"
        dry_mottle_map.inputs["From Min"].default_value = 0.34
        dry_mottle_map.inputs["From Max"].default_value = 0.66
        links.new(get_socket(dry_mottle_n.outputs, "Result", socket_type="VALUE"), dry_mottle_map.inputs["Value"])

        dry_tint = nodes.new("ShaderNodeMix")
        dry_tint.data_type = "RGBA"
        dry_tint.location = (1380, 1340)
        links.new(dry_mottle_map.outputs["Result"], get_socket(dry_tint.inputs, "Factor", socket_type="VALUE"))
        get_socket(dry_tint.inputs, "A", socket_type="RGBA").default_value = (1.32, 1.10, 0.66, 1.0)  # warm straw
        get_socket(dry_tint.inputs, "B", socket_type="RGBA").default_value = (0.92, 0.74, 0.54, 1.0)  # dry loam

        # Keep the PBR ground detail: desaturate the existing albedo, then tint it straw/loam
        dry_desat = nodes.new("ShaderNodeHueSaturation")
        dry_desat.location = (1380, 1200)
        dry_desat.inputs["Saturation"].default_value = 0.22
        dry_desat.inputs["Value"].default_value = 1.18
        links.new(albedo_sock, dry_desat.inputs["Color"])

        dry_col = nodes.new("ShaderNodeMix")
        dry_col.data_type = "RGBA"
        dry_col.blend_type = "MULTIPLY"
        dry_col.location = (1520, 1260)
        get_socket(dry_col.inputs, "Factor", socket_type="VALUE").default_value = 1.0
        links.new(dry_desat.outputs["Color"], get_socket(dry_col.inputs, "A", socket_type="RGBA"))
        links.new(get_socket(dry_tint.outputs, "Result", socket_type="RGBA"), get_socket(dry_col.inputs, "B", socket_type="RGBA"))

        dry_blend = nodes.new("ShaderNodeMix")
        dry_blend.data_type = "RGBA"
        dry_blend.location = (1660, 1100)
        links.new(dry_fac.outputs["Value"], get_socket(dry_blend.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(dry_blend.inputs, "A", socket_type="RGBA"))
        links.new(get_socket(dry_col.outputs, "Result", socket_type="RGBA"), get_socket(dry_blend.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(dry_blend.outputs, "Result", socket_type="RGBA")

    # 5d. surface_story directional shaded rock-face moss: damp moss on ledges & shade-side rock faces in vegetated
    # biomes (crevice proxy = drainage flow/moisture), sunlit faces stay clean stone.
    if not is_stylized and is_vegetated_style and float(story.moisture_bias) > 0.02:
        moss_atmo = atmosphere or AtmosphereSpec()
        terrain_moss = build_directional_moss_mask(
            nodes,
            links,
            geom.outputs["Normal"],
            shade_dir=compute_moss_shade_direction(moss_atmo.sun_elevation_deg, moss_atmo.sun_rotation_deg),
            moisture_bias=float(story.moisture_bias),
            up_range=(0.30, 0.78),
            with_crevice=False,
            x=-200,
            y=1500,
        )

        moss_rock_zone = nodes.new("ShaderNodeMapRange")
        moss_rock_zone.location = (1060, 1660)
        moss_rock_zone.clamp = True
        moss_rock_zone.interpolation_type = "SMOOTHSTEP"
        moss_rock_zone.inputs["From Min"].default_value = 0.18
        moss_rock_zone.inputs["From Max"].default_value = 0.62
        links.new(cliff_fac_sock, moss_rock_zone.inputs["Value"])

        moss_damp_max = nodes.new("ShaderNodeMath")
        moss_damp_max.operation = "MAXIMUM"
        moss_damp_max.use_clamp = True
        moss_damp_max.location = (1060, 1820)
        links.new(moisture_attr.outputs["Fac"], moss_damp_max.inputs[0])
        links.new(flow_attr.outputs["Fac"], moss_damp_max.inputs[1])

        moss_damp = nodes.new("ShaderNodeMapRange")
        moss_damp.location = (1220, 1820)
        moss_damp.clamp = True
        moss_damp.inputs["From Min"].default_value = 0.10
        moss_damp.inputs["From Max"].default_value = 0.60
        moss_damp.inputs["To Min"].default_value = 0.40
        moss_damp.inputs["To Max"].default_value = 1.0
        links.new(moss_damp_max.outputs["Value"], moss_damp.inputs["Value"])

        moss_break = nodes.new("ShaderNodeMapRange")
        moss_break.location = (1220, 1980)
        moss_break.clamp = True
        moss_break.inputs["From Min"].default_value = 0.30
        moss_break.inputs["From Max"].default_value = 0.70
        moss_break.inputs["To Min"].default_value = 0.35
        moss_break.inputs["To Max"].default_value = 1.0
        links.new(med_noise.outputs["Fac"], moss_break.inputs["Value"])

        moss_m1 = nodes.new("ShaderNodeMath")
        moss_m1.operation = "MULTIPLY"
        moss_m1.use_clamp = True
        moss_m1.location = (1380, 1700)
        links.new(terrain_moss["mask"], moss_m1.inputs[0])
        links.new(moss_rock_zone.outputs["Result"], moss_m1.inputs[1])

        moss_m2 = nodes.new("ShaderNodeMath")
        moss_m2.operation = "MULTIPLY"
        moss_m2.use_clamp = True
        moss_m2.location = (1520, 1760)
        links.new(moss_m1.outputs["Value"], moss_m2.inputs[0])
        links.new(moss_damp.outputs["Result"], moss_m2.inputs[1])

        moss_m3 = nodes.new("ShaderNodeMath")
        moss_m3.operation = "MULTIPLY"
        moss_m3.use_clamp = True
        moss_m3.location = (1660, 1820)
        links.new(moss_m2.outputs["Value"], moss_m3.inputs[0])
        links.new(moss_break.outputs["Result"], moss_m3.inputs[1])

        moss_fac = nodes.new("ShaderNodeMath")
        moss_fac.operation = "MULTIPLY"
        moss_fac.use_clamp = True
        moss_fac.location = (1800, 1820)
        links.new(moss_m3.outputs["Value"], moss_fac.inputs[0])
        moss_fac.inputs[1].default_value = 0.78

        raw_moss = weathering["stone_top_color"]
        moss_lum = raw_moss[0] * 0.2126 + raw_moss[1] * 0.7152 + raw_moss[2] * 0.0722
        muted_moss = tuple(max(0.01, (c * 0.62 + moss_lum * 0.38) * 0.82) for c in raw_moss)
        deep_moss = tuple(max(0.008, c * 0.52) for c in muted_moss)

        # Darker, denser moss where drainage concentrates (crevice proxy)
        moss_tone = nodes.new("ShaderNodeMix")
        moss_tone.data_type = "RGBA"
        moss_tone.location = (1660, 1980)
        links.new(flow_attr.outputs["Fac"], get_socket(moss_tone.inputs, "Factor", socket_type="VALUE"))
        get_socket(moss_tone.inputs, "A", socket_type="RGBA").default_value = rgba(muted_moss)
        get_socket(moss_tone.inputs, "B", socket_type="RGBA").default_value = rgba(deep_moss)

        moss_blend = nodes.new("ShaderNodeMix")
        moss_blend.data_type = "RGBA"
        moss_blend.location = (1940, 1500)
        links.new(moss_fac.outputs["Value"], get_socket(moss_blend.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(moss_blend.inputs, "A", socket_type="RGBA"))
        links.new(get_socket(moss_tone.outputs, "Result", socket_type="RGBA"), get_socket(moss_blend.inputs, "B", socket_type="RGBA"))
        albedo_sock = get_socket(moss_blend.outputs, "Result", socket_type="RGBA")

    # 5b. Organic ragged worn-dirt trail preserving real PBR ground texture + center/shoulder variation + packed gravel!
    path_edge_noise = nodes.new("ShaderNodeMix")
    path_edge_noise.data_type = "FLOAT"
    path_edge_noise.location = (1180, 560)
    get_socket(path_edge_noise.inputs, "Factor", socket_type="VALUE").default_value = 0.35
    links.new(med_noise.outputs["Fac"], get_socket(path_edge_noise.inputs, "A", socket_type="VALUE"))
    links.new(micro_noise.outputs["Fac"], get_socket(path_edge_noise.inputs, "B", socket_type="VALUE"))

    path_edge_jit = nodes.new("ShaderNodeMath")
    path_edge_jit.operation = "MULTIPLY_ADD"
    path_edge_jit.location = (1280, 560)
    path_edge_jit.inputs[1].default_value = 0.56
    path_edge_jit.inputs[2].default_value = -0.28
    links.new(get_socket(path_edge_noise.outputs, "Result", socket_type="VALUE"), path_edge_jit.inputs[0])

    path_perturbed = nodes.new("ShaderNodeMath")
    path_perturbed.operation = "ADD"
    path_perturbed.use_clamp = True
    path_perturbed.location = (1380, 480)
    links.new(path_attr.outputs["Fac"], path_perturbed.inputs[0])
    links.new(path_edge_jit.outputs["Value"], path_perturbed.inputs[1])

    ragged_path_map = nodes.new("ShaderNodeMapRange")
    ragged_path_map.location = (1480, 480)
    ragged_path_map.clamp = True
    ragged_path_map.interpolation_type = "SMOOTHSTEP"
    ragged_path_map.inputs["From Min"].default_value = 0.24
    ragged_path_map.inputs["From Max"].default_value = 0.74
    ragged_path_map.inputs["To Min"].default_value = 0.0
    ragged_path_map.inputs["To Max"].default_value = 1.0
    links.new(path_perturbed.outputs["Value"], ragged_path_map.inputs["Value"])

    # Gate ragged mask strictly by path_attr > 0.02 so noise never leaks dirt patches outside the trail corridor
    path_in_band = nodes.new("ShaderNodeMapRange")
    path_in_band.location = (1380, 340)
    path_in_band.clamp = True
    path_in_band.inputs["From Min"].default_value = 0.02
    path_in_band.inputs["From Max"].default_value = 0.22
    links.new(path_attr.outputs["Fac"], path_in_band.inputs["Value"])

    ragged_path_fac = nodes.new("ShaderNodeMath")
    ragged_path_fac.operation = "MULTIPLY"
    ragged_path_fac.use_clamp = True
    ragged_path_fac.location = (1580, 420)
    links.new(ragged_path_map.outputs["Result"], ragged_path_fac.inputs[0])
    links.new(path_in_band.outputs["Result"], ragged_path_fac.inputs[1])
    ragged_path_sock = ragged_path_fac.outputs["Value"]

    # Center tread (darker, compacted earth) vs ragged shoulders (0.15..0.55: dustier, rougher gravel/pebble mix)
    trail_center_hsv = nodes.new("ShaderNodeHueSaturation")
    trail_center_hsv.location = (1260, 260)
    trail_center_hsv.inputs["Saturation"].default_value = 0.58
    trail_center_hsv.inputs["Value"].default_value = 0.72
    links.new(albedo_sock, trail_center_hsv.inputs["Color"])

    trail_center_mul = nodes.new("ShaderNodeMix")
    trail_center_mul.data_type = "RGBA"
    trail_center_mul.blend_type = "MULTIPLY"
    trail_center_mul.location = (1380, 260)
    get_socket(trail_center_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.58 if not is_stylized else 0.28
    links.new(trail_center_hsv.outputs["Color"], get_socket(trail_center_mul.inputs, "A", socket_type="RGBA"))
    get_socket(trail_center_mul.inputs, "B", socket_type="RGBA").default_value = (0.58, 0.52, 0.46, 1.0)

    trail_shoulder_hsv = nodes.new("ShaderNodeHueSaturation")
    trail_shoulder_hsv.location = (1260, 100)
    trail_shoulder_hsv.inputs["Saturation"].default_value = 0.54
    trail_shoulder_hsv.inputs["Value"].default_value = 0.90
    links.new(albedo_sock, trail_shoulder_hsv.inputs["Color"])

    shoulder_gravel_tint = nodes.new("ShaderNodeMix")
    shoulder_gravel_tint.data_type = "RGBA"
    shoulder_gravel_tint.blend_type = "MULTIPLY"
    shoulder_gravel_tint.location = (1380, 100)
    get_socket(shoulder_gravel_tint.inputs, "Factor", socket_type="VALUE").default_value = 0.42 if not is_stylized else 0.20
    links.new(trail_shoulder_hsv.outputs["Color"], get_socket(shoulder_gravel_tint.inputs, "A", socket_type="RGBA"))
    get_socket(shoulder_gravel_tint.inputs, "B", socket_type="RGBA").default_value = (0.86, 0.79, 0.69, 1.0)

    shoulder_pebble_mod = nodes.new("ShaderNodeMapRange")
    shoulder_pebble_mod.location = (1260, -40)
    shoulder_pebble_mod.clamp = True
    shoulder_pebble_mod.inputs["To Min"].default_value = 0.84
    shoulder_pebble_mod.inputs["To Max"].default_value = 1.18
    links.new(scree_noise.outputs["Fac"], shoulder_pebble_mod.inputs["Value"])

    shoulder_gritty = nodes.new("ShaderNodeMix")
    shoulder_gritty.data_type = "RGBA"
    shoulder_gritty.blend_type = "MULTIPLY"
    shoulder_gritty.location = (1480, 80)
    get_socket(shoulder_gritty.inputs, "Factor", socket_type="VALUE").default_value = 0.55 if not is_stylized else 0.20
    links.new(get_socket(shoulder_gravel_tint.outputs, "Result", socket_type="RGBA"), get_socket(shoulder_gritty.inputs, "A", socket_type="RGBA"))
    links.new(shoulder_pebble_mod.outputs["Result"], get_socket(shoulder_gritty.inputs, "B", socket_type="RGBA"))

    # Map path_attr 0.15..0.55 (shoulder) -> 0.55..0.85 (compacted center tread)
    trail_tread_fac = nodes.new("ShaderNodeMapRange")
    trail_tread_fac.location = (1380, 200)
    trail_tread_fac.clamp = True
    trail_tread_fac.interpolation_type = "SMOOTHSTEP"
    trail_tread_fac.inputs["From Min"].default_value = 0.35
    trail_tread_fac.inputs["From Max"].default_value = 0.72
    links.new(path_attr.outputs["Fac"], trail_tread_fac.inputs["Value"])

    trail_profile_mix = nodes.new("ShaderNodeMix")
    trail_profile_mix.data_type = "RGBA"
    trail_profile_mix.location = (1560, 180)
    links.new(trail_tread_fac.outputs["Result"], get_socket(trail_profile_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(shoulder_gritty.outputs, "Result", socket_type="RGBA"), get_socket(trail_profile_mix.inputs, "A", socket_type="RGBA"))
    links.new(get_socket(trail_center_mul.outputs, "Result", socket_type="RGBA"), get_socket(trail_profile_mix.inputs, "B", socket_type="RGBA"))

    trail_blend = nodes.new("ShaderNodeMix")
    trail_blend.data_type = "RGBA"
    trail_blend.location = (1680, 180)
    links.new(ragged_path_sock, get_socket(trail_blend.inputs, "Factor", socket_type="VALUE"))
    links.new(albedo_sock, get_socket(trail_blend.inputs, "A", socket_type="RGBA"))
    links.new(get_socket(trail_profile_mix.outputs, "Result", socket_type="RGBA"), get_socket(trail_blend.inputs, "B", socket_type="RGBA"))
    albedo_sock = get_socket(trail_blend.outputs, "Result", socket_type="RGBA")

    links.new(albedo_sock, bsdf.inputs["Base Color"])

    # 6. Dry-clamped Roughness Map (0.76..0.95 on dry ground so Poly Haven soil NEVER looks like glossy vinyl!)
    rough_gc = nodes.new("ShaderNodeMix")
    rough_gc.data_type = "FLOAT"
    rough_gc.location = (440, -480)
    if low_pbr_rough is not None:
        links.new(low_pbr_rough, get_socket(rough_gc.inputs, "A", socket_type="VALUE"))
    else:
        get_socket(rough_gc.inputs, "A", socket_type="VALUE").default_value = spec.lowland_roughness
    if cliff_pbr_rough is not None:
        links.new(cliff_pbr_rough, get_socket(rough_gc.inputs, "B", socket_type="VALUE"))
    else:
        get_socket(rough_gc.inputs, "B", socket_type="VALUE").default_value = spec.cliff_roughness
    links.new(cliff_fac_sock, get_socket(rough_gc.inputs, "Factor", socket_type="VALUE"))

    rough_peak = nodes.new("ShaderNodeMix")
    rough_peak.data_type = "FLOAT"
    rough_peak.location = (660, -480)
    links.new(get_socket(rough_gc.outputs, "Result", socket_type="VALUE"), get_socket(rough_peak.inputs, "A", socket_type="VALUE"))
    if peak_pbr_rough is not None:
        links.new(peak_pbr_rough, get_socket(rough_peak.inputs, "B", socket_type="VALUE"))
    else:
        get_socket(rough_peak.inputs, "B", socket_type="VALUE").default_value = spec.peak_roughness
    links.new(peak_mask.outputs["Value"], get_socket(rough_peak.inputs, "Factor", socket_type="VALUE"))

    # CRITICAL DRY-TERRAIN GUARD: remap dry ground/cliff roughness into matte [0.76..0.95] so damp PBR maps never look like plastic,
    # while allowing intentionally glossy peaks (snow/glacier ice/obsidian with spec.peak_roughness < 0.65) to keep their sheen!
    dry_rough_clamp = nodes.new("ShaderNodeMapRange")
    dry_rough_clamp.location = (860, -480)
    dry_rough_clamp.clamp = True
    dry_rough_clamp.inputs["From Min"].default_value = 0.0
    dry_rough_clamp.inputs["From Max"].default_value = 1.0
    dry_rough_clamp.inputs["To Min"].default_value = 0.76
    dry_rough_clamp.inputs["To Max"].default_value = 0.95
    links.new(get_socket(rough_gc.outputs, "Result", socket_type="VALUE"), dry_rough_clamp.inputs["Value"])

    if spec.peak_roughness < 0.65:
        peak_r_node = nodes.new("ShaderNodeMapRange")
        peak_r_node.location = (860, -280)
        peak_r_node.clamp = True
        peak_r_node.inputs["To Min"].default_value = max(0.18, spec.peak_roughness - 0.08)
        peak_r_node.inputs["To Max"].default_value = min(0.76, spec.peak_roughness + 0.12)
        if peak_pbr_rough is not None:
            links.new(peak_pbr_rough, peak_r_node.inputs["Value"])
        else:
            links.new(micro_noise.outputs["Fac"], peak_r_node.inputs["Value"])

        rough_peak_final = nodes.new("ShaderNodeMix")
        rough_peak_final.data_type = "FLOAT"
        rough_peak_final.location = (1000, -420)
        links.new(peak_mask.outputs["Value"], get_socket(rough_peak_final.inputs, "Factor", socket_type="VALUE"))
        links.new(dry_rough_clamp.outputs["Result"], get_socket(rough_peak_final.inputs, "A", socket_type="VALUE"))
        links.new(peak_r_node.outputs["Result"], get_socket(rough_peak_final.inputs, "B", socket_type="VALUE"))
        rough_out_sock = get_socket(rough_peak_final.outputs, "Result", socket_type="VALUE")
    else:
        links.new(get_socket(rough_peak.outputs, "Result", socket_type="VALUE"), dry_rough_clamp.inputs["Value"])
        rough_out_sock = dry_rough_clamp.outputs["Result"]

    # Talus aprons stay gritty matte (0.86..0.95) so loose crushed scree never looks slick
    talus_matte = nodes.new("ShaderNodeMix")
    talus_matte.data_type = "FLOAT"
    talus_matte.location = (1060, -320)
    links.new(talus_attr.outputs["Fac"], get_socket(talus_matte.inputs, "Factor", socket_type="VALUE"))
    links.new(rough_out_sock, get_socket(talus_matte.inputs, "A", socket_type="VALUE"))
    get_socket(talus_matte.inputs, "B", socket_type="VALUE").default_value = 0.91
    rough_out_sock = get_socket(talus_matte.outputs, "Result", socket_type="VALUE")

    if wet_mask_sock is not None:
        # Wet shoreline roughness modulated naturally between 0.12 and 0.28
        wet_rough_var = nodes.new("ShaderNodeMapRange")
        wet_rough_var.location = (860, -700)
        wet_rough_var.clamp = True
        wet_rough_var.inputs["To Min"].default_value = 0.12
        wet_rough_var.inputs["To Max"].default_value = 0.28
        links.new(micro_noise.outputs["Fac"], wet_rough_var.inputs["Value"])

        rough_wet = nodes.new("ShaderNodeMix")
        rough_wet.data_type = "FLOAT"
        rough_wet.location = (1120, -480)
        links.new(wet_mask_sock, get_socket(rough_wet.inputs, "Factor", socket_type="VALUE"))
        links.new(rough_out_sock, get_socket(rough_wet.inputs, "A", socket_type="VALUE"))
        links.new(wet_rough_var.outputs["Result"], get_socket(rough_wet.inputs, "B", socket_type="VALUE"))
        rough_out_sock = get_socket(rough_wet.outputs, "Result", socket_type="VALUE")

    if "Specular IOR Level" in bsdf.inputs:
        if wet_mask_sock is not None:
            spec_wet = nodes.new("ShaderNodeMix")
            spec_wet.data_type = "FLOAT"
            spec_wet.location = (1120, -680)
            links.new(wet_mask_sock, get_socket(spec_wet.inputs, "Factor", socket_type="VALUE"))
            get_socket(spec_wet.inputs, "A", socket_type="VALUE").default_value = 0.24
            get_socket(spec_wet.inputs, "B", socket_type="VALUE").default_value = 0.55
            links.new(get_socket(spec_wet.outputs, "Result", socket_type="VALUE"), bsdf.inputs["Specular IOR Level"])
        else:
            bsdf.inputs["Specular IOR Level"].default_value = 0.24

    links.new(rough_out_sock, bsdf.inputs["Roughness"])

    # 7. Real Normal Map + Displacement Micro-Bump (Photoreal) or clean soft brush (Stylized)
    if not is_stylized:
        bump_gc = nodes.new("ShaderNodeMix")
        bump_gc.data_type = "FLOAT"
        bump_gc.location = (700, -920)
        links.new(cliff_fac_sock, get_socket(bump_gc.inputs, "Factor", socket_type="VALUE"))
        links.new(
            low_pbr_bump if low_pbr_bump is not None else med_noise.outputs["Fac"],
            get_socket(bump_gc.inputs, "A", socket_type="VALUE"),
        )
        # Combine horizontal strata + organic ridged crag detail with real cliff PBR displacement
        cliff_crag_blend = nodes.new("ShaderNodeMix")
        cliff_crag_blend.data_type = "FLOAT"
        cliff_crag_blend.location = (460, -1080)
        get_socket(cliff_crag_blend.inputs, "Factor", socket_type="VALUE").default_value = 0.36
        links.new(strata_noise.outputs["Fac"], get_socket(cliff_crag_blend.inputs, "A", socket_type="VALUE"))
        links.new(cliff_crag_noise.outputs["Fac"], get_socket(cliff_crag_blend.inputs, "B", socket_type="VALUE"))
        proc_cliff_bump = get_socket(cliff_crag_blend.outputs, "Result", socket_type="VALUE")

        if cliff_pbr_bump is not None:
            cliff_bump_strata = nodes.new("ShaderNodeMix")
            cliff_bump_strata.data_type = "FLOAT"
            cliff_bump_strata.location = (600, -960)
            get_socket(cliff_bump_strata.inputs, "Factor", socket_type="VALUE").default_value = 0.38
            links.new(cliff_pbr_bump, get_socket(cliff_bump_strata.inputs, "A", socket_type="VALUE"))
            links.new(proc_cliff_bump, get_socket(cliff_bump_strata.inputs, "B", socket_type="VALUE"))
            cliff_bump_sock = get_socket(cliff_bump_strata.outputs, "Result", socket_type="VALUE")
        else:
            cliff_bump_sock = proc_cliff_bump

        links.new(
            cliff_bump_sock,
            get_socket(bump_gc.inputs, "B", socket_type="VALUE"),
        )

        # Layer granular talus gravel bump across cliff-base scree aprons + packed gravel micro-relief along PATH trails
        talus_bump_mix = nodes.new("ShaderNodeMix")
        talus_bump_mix.data_type = "FLOAT"
        talus_bump_mix.location = (880, -920)
        links.new(talus_strength.outputs["Value"], get_socket(talus_bump_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(bump_gc.outputs, "Result", socket_type="VALUE"), get_socket(talus_bump_mix.inputs, "A", socket_type="VALUE"))
        links.new(scree_noise.outputs["Fac"], get_socket(talus_bump_mix.inputs, "B", socket_type="VALUE"))

        path_grit_gate = nodes.new("ShaderNodeMapRange")
        path_grit_gate.location = (760, -760)
        path_grit_gate.clamp = True
        path_grit_gate.interpolation_type = "SMOOTHSTEP"
        path_grit_gate.inputs["From Min"].default_value = 0.10
        path_grit_gate.inputs["From Max"].default_value = 0.36
        path_grit_gate.inputs["To Min"].default_value = 0.0
        path_grit_gate.inputs["To Max"].default_value = 0.82
        links.new(path_attr.outputs["Fac"], path_grit_gate.inputs["Value"])

        path_bump_fac = nodes.new("ShaderNodeMath")
        path_bump_fac.operation = "MAXIMUM"
        path_bump_fac.use_clamp = True
        path_bump_fac.location = (880, -760)
        links.new(path_grit_gate.outputs["Result"], path_bump_fac.inputs[0])
        links.new(ragged_path_sock, path_bump_fac.inputs[1])

        path_bump_mix = nodes.new("ShaderNodeMix")
        path_bump_mix.data_type = "FLOAT"
        path_bump_mix.location = (1000, -860)
        links.new(path_bump_fac.outputs["Value"], get_socket(path_bump_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(talus_bump_mix.outputs, "Result", socket_type="VALUE"), get_socket(path_bump_mix.inputs, "A", socket_type="VALUE"))
        links.new(scree_noise.outputs["Fac"], get_socket(path_bump_mix.inputs, "B", socket_type="VALUE"))
        macro_height_sock = get_socket(path_bump_mix.outputs, "Result", socket_type="VALUE")

        # Blend real nor_gl normal maps when available (uses UVMap stored on terrain grid)
        base_normal_sock = None
        if low_pbr_nor is not None or cliff_pbr_nor is not None:
            nor_mix = nodes.new("ShaderNodeMix")
            nor_mix.data_type = "RGBA"
            nor_mix.location = (700, -1160)
            links.new(cliff_fac_sock, get_socket(nor_mix.inputs, "Factor", socket_type="VALUE"))
            if low_pbr_nor is not None:
                links.new(low_pbr_nor, get_socket(nor_mix.inputs, "A", socket_type="RGBA"))
            else:
                get_socket(nor_mix.inputs, "A", socket_type="RGBA").default_value = (0.5, 0.5, 1.0, 1.0)
            if cliff_pbr_nor is not None:
                links.new(cliff_pbr_nor, get_socket(nor_mix.inputs, "B", socket_type="RGBA"))
            else:
                get_socket(nor_mix.inputs, "B", socket_type="RGBA").default_value = (0.5, 0.5, 1.0, 1.0)

            nor_map_node = nodes.new("ShaderNodeNormalMap")
            nor_map_node.location = (920, -1160)
            nor_map_node.inputs["Strength"].default_value = 0.85
            links.new(get_socket(nor_mix.outputs, "Result", socket_type="RGBA"), nor_map_node.inputs["Color"])
            base_normal_sock = nor_map_node.outputs["Normal"]

        fine_grit_mix = nodes.new("ShaderNodeMix")
        fine_grit_mix.data_type = "FLOAT"
        fine_grit_mix.location = (940, -1040)
        get_socket(fine_grit_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.45
        links.new(micro_noise.outputs["Fac"], get_socket(fine_grit_mix.inputs, "A", socket_type="VALUE"))
        links.new(scree_noise.outputs["Fac"], get_socket(fine_grit_mix.inputs, "B", socket_type="VALUE"))

        fine_bump = nodes.new("ShaderNodeBump")
        fine_bump.location = (1080, -1040)
        fine_bump.inputs["Strength"].default_value = 0.58
        fine_bump.inputs["Distance"].default_value = 0.045
        links.new(get_socket(fine_grit_mix.outputs, "Result", socket_type="VALUE"), fine_bump.inputs["Height"])
        if base_normal_sock is not None:
            links.new(base_normal_sock, fine_bump.inputs["Normal"])

        macro_bump = nodes.new("ShaderNodeBump")
        macro_bump.location = (1260, -920)
        macro_bump.inputs["Strength"].default_value = min(0.92, max(0.80, spec.bump_strength * 1.18))
        macro_bump.inputs["Distance"].default_value = 0.24
        links.new(macro_height_sock, macro_bump.inputs["Height"])
        links.new(fine_bump.outputs["Normal"], macro_bump.inputs["Normal"])
        links.new(macro_bump.outputs["Normal"], bsdf.inputs["Normal"])

        # Safe subtle Cycles micro-displacement (0.038m everywhere prevents steep cliff triangle self-intersection spikes!)
        disp_node = nodes.new("ShaderNodeDisplacement")
        disp_node.location = (1540, -680)
        disp_node.inputs["Midlevel"].default_value = 0.5
        disp_node.inputs["Scale"].default_value = 0.038
        links.new(macro_height_sock, disp_node.inputs["Height"])
        links.new(disp_node.outputs["Displacement"], out.inputs["Displacement"])
        if hasattr(mat, "displacement_method"):
            set_enum_safe(mat, "displacement_method", ("BUMP", "BOTH"))
    else:
        soft_bump = nodes.new("ShaderNodeBump")
        soft_bump.location = (1060, -780)
        soft_bump.inputs["Strength"].default_value = min(0.18, spec.bump_strength * 0.30)
        soft_bump.inputs["Distance"].default_value = 0.16
        links.new(med_noise.outputs["Fac"], soft_bump.inputs["Height"])
        links.new(soft_bump.outputs["Normal"], bsdf.inputs["Normal"])

    return mat

def build_distant_horizon_material(
    terrain_mat_spec: TerrainMaterialSpec,
    terrain_size: float,
    atmosphere: AtmosphereSpec | None = None,
    prop_layers: list[PropLayerSpec] | None = None,
    style_mode: str = "PHOTOREAL",
    height_scale: float = 30.0,
    landform_type: str = "VALLEY_RIVER",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    assets: PolyHavenAssetsSpec | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    name: str = "AI_Biome_Distant_Horizon_Mat",
) -> bpy.types.Material:
    """Seamless PBR + strata + canopy-mottled horizon vista shader matching the hero terrain across the seam."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    atmo = atmosphere or AtmosphereSpec()
    pbr = downloaded_pbr or {}
    g_tile = max(5.0, float(assets.ground_tile_meters) if assets else 6.5)
    c_tile = max(6.5, float(assets.cliff_tile_meters) if assets else 10.0)
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (1320, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (980, 0)
    bsdf.inputs["Roughness"].default_value = 0.92
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.14
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    geom = nodes.new("ShaderNodeNewGeometry")
    geom.location = (-1080, 200)

    sep_n = nodes.new("ShaderNodeSeparateXYZ")
    sep_n.location = (-840, 340)
    links.new(geom.outputs["Normal"], sep_n.inputs["Vector"])

    sep_p = nodes.new("ShaderNodeSeparateXYZ")
    sep_p.location = (-840, 120)
    links.new(geom.outputs["Position"], sep_p.inputs["Vector"])

    # Collect live canopy tree colors ONLY when BROADLEAF_TREE or CONIFER_TREE layers exist;
    # treeless biomes (deserts, volcanic calderas, alpine glaciers, coastal cliffs) shade purely from terrain palette!
    canopy_cols = [
        lyr.secondary_color
        for lyr in (prop_layers or [])
        if lyr.archetype in {"BROADLEAF_TREE", "CONIFER_TREE"}
    ]
    has_live_trees = bool(canopy_cols)

    # Multi-scale procedural geological / canopy mottling noise
    mottle_macro = nodes.new("ShaderNodeTexNoise")
    mottle_macro.location = (-840, -120)
    mottle_macro.inputs["Scale"].default_value = 0.018
    mottle_macro.inputs["Detail"].default_value = 6.0
    mottle_macro.inputs["Roughness"].default_value = 0.62
    links.new(geom.outputs["Position"], mottle_macro.inputs["Vector"])

    mottle_fine = nodes.new("ShaderNodeTexNoise")
    mottle_fine.location = (-840, -380)
    mottle_fine.inputs["Scale"].default_value = 0.11
    mottle_fine.inputs["Detail"].default_value = 8.0
    mottle_fine.inputs["Roughness"].default_value = 0.72
    links.new(geom.outputs["Position"], mottle_fine.inputs["Vector"])

    # Sample the biome's real lowland & cliff PBR maps via 3-scale anti-tiling triplanar BOX projection
    # so the surrounding horizon terrain matches the hero tile seamlessly instead of looking like flat beige mud!
    hor_low_col = hor_cliff_col = None
    if not is_stylized and pbr.get("lowland"):
        hor_low_col, _, _, _ = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr["lowland"],
            tile_meters=g_tile * 1.35,
            tint_color=terrain_mat_spec.lowland_color,
            fallback_roughness=terrain_mat_spec.lowland_roughness,
            x_base=-1700,
            y_base=120,
            tint_strength=0.22,
            dual_scale=True,
            use_normal_map=False,
        )
    if not is_stylized and pbr.get("cliff"):
        hor_cliff_col, _, _, _ = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr["cliff"],
            tile_meters=c_tile * 1.35,
            tint_color=terrain_mat_spec.cliff_color,
            fallback_roughness=terrain_mat_spec.cliff_roughness,
            x_base=-1700,
            y_base=620,
            tint_strength=0.22,
            dual_scale=True,
            use_normal_map=False,
        )

    if has_live_trees:
        canopy_a = canopy_cols[0]
        canopy_b = canopy_cols[1] if len(canopy_cols) > 1 else tuple(max(0.02, c * 0.62) for c in canopy_a)
        # Slightly darken distant canopy albedo for realistic tree-shadow depth at 300-1500m
        forest_a = tuple(max(0.015, c * 0.58) for c in canopy_a)
        forest_b = tuple(max(0.015, c * 0.52) for c in canopy_b)

        canopy_mix = nodes.new("ShaderNodeMix")
        canopy_mix.data_type = "RGBA"
        canopy_mix.location = (-460, -140)
        links.new(mottle_macro.outputs["Fac"], get_socket(canopy_mix.inputs, "Factor", socket_type="VALUE"))
        get_socket(canopy_mix.inputs, "A", socket_type="RGBA").default_value = rgba(forest_a)
        get_socket(canopy_mix.inputs, "B", socket_type="RGBA").default_value = rgba(forest_b)

        # Blend real ground PBR / midland with forested canopy mottling
        slope_base = nodes.new("ShaderNodeMix")
        slope_base.data_type = "RGBA"
        slope_base.location = (-220, 40)
        get_socket(slope_base.inputs, "Factor", socket_type="VALUE").default_value = 0.58 if hor_low_col is not None else 0.72
        if hor_low_col is not None:
            links.new(hor_low_col, get_socket(slope_base.inputs, "A", socket_type="RGBA"))
        else:
            get_socket(slope_base.inputs, "A", socket_type="RGBA").default_value = rgba(terrain_mat_spec.midland_color)
        links.new(get_socket(canopy_mix.outputs, "Result", socket_type="RGBA"), get_socket(slope_base.inputs, "B", socket_type="RGBA"))
    else:
        # Pure terrain-palette / real PBR lowland-midland blend (no darkened forest canopy mottling on deserts/volcanoes/ice!)
        slope_base = nodes.new("ShaderNodeMix")
        slope_base.data_type = "RGBA"
        slope_base.location = (-220, 40)
        links.new(mottle_macro.outputs["Fac"], get_socket(slope_base.inputs, "Factor", socket_type="VALUE"))
        if hor_low_col is not None:
            links.new(hor_low_col, get_socket(slope_base.inputs, "A", socket_type="RGBA"))
            mid_hor_tint = nodes.new("ShaderNodeMix")
            mid_hor_tint.data_type = "RGBA"
            mid_hor_tint.blend_type = "MULTIPLY"
            mid_hor_tint.location = (-440, 60)
            get_socket(mid_hor_tint.inputs, "Factor", socket_type="VALUE").default_value = 0.35
            links.new(hor_low_col, get_socket(mid_hor_tint.inputs, "A", socket_type="RGBA"))
            get_socket(mid_hor_tint.inputs, "B", socket_type="RGBA").default_value = rgba(
                tuple(min(1.0, c * 1.35 + 0.22) for c in terrain_mat_spec.midland_color)
            )
            links.new(get_socket(mid_hor_tint.outputs, "Result", socket_type="RGBA"), get_socket(slope_base.inputs, "B", socket_type="RGBA"))
        else:
            get_socket(slope_base.inputs, "A", socket_type="RGBA").default_value = rgba(terrain_mat_spec.lowland_color)
            get_socket(slope_base.inputs, "B", socket_type="RGBA").default_value = rgba(terrain_mat_spec.midland_color)

    # Steep exposed cliff rock mask from Normal.Z + horizontal sedimentary strata modulation
    cliff_mask = nodes.new("ShaderNodeMapRange")
    cliff_mask.location = (-480, 320)
    cliff_mask.clamp = True
    cliff_mask.interpolation_type = "SMOOTHSTEP"
    cliff_mask.inputs["From Min"].default_value = max(0.35, terrain_mat_spec.cliff_slope_threshold - 0.14)
    cliff_mask.inputs["From Max"].default_value = min(0.92, terrain_mat_spec.cliff_slope_threshold + 0.08)
    cliff_mask.inputs["To Min"].default_value = 1.0
    cliff_mask.inputs["To Max"].default_value = 0.0
    links.new(sep_n.outputs["Z"], cliff_mask.inputs["Value"])

    horizon_strata_map = nodes.new("ShaderNodeMapping")
    horizon_strata_map.location = (-840, 520)
    horizon_strata_map.inputs["Scale"].default_value = (0.045, 0.045, 0.24)
    links.new(geom.outputs["Position"], horizon_strata_map.inputs["Vector"])

    horizon_strata = nodes.new("ShaderNodeTexNoise")
    horizon_strata.location = (-640, 520)
    set_enum_safe(horizon_strata, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(horizon_strata, "normalize"):
        horizon_strata.normalize = True
    horizon_strata.inputs["Detail"].default_value = 7.0
    horizon_strata.inputs["Roughness"].default_value = 0.62
    links.new(horizon_strata_map.outputs["Vector"], horizon_strata.inputs["Vector"])

    if hor_cliff_col is not None:
        hor_strata_rng = nodes.new("ShaderNodeMapRange")
        hor_strata_rng.location = (-420, 520)
        hor_strata_rng.clamp = True
        hor_strata_rng.inputs["To Min"].default_value = 0.56
        hor_strata_rng.inputs["To Max"].default_value = 1.28
        links.new(horizon_strata.outputs["Fac"], hor_strata_rng.inputs["Value"])

        horizon_cliff_tint = nodes.new("ShaderNodeMix")
        horizon_cliff_tint.data_type = "RGBA"
        horizon_cliff_tint.blend_type = "MULTIPLY"
        horizon_cliff_tint.location = (-220, 440)
        get_socket(horizon_cliff_tint.inputs, "Factor", socket_type="VALUE").default_value = 0.72
        links.new(hor_cliff_col, get_socket(horizon_cliff_tint.inputs, "A", socket_type="RGBA"))
        links.new(hor_strata_rng.outputs["Result"], get_socket(horizon_cliff_tint.inputs, "B", socket_type="RGBA"))
    else:
        horizon_cliff_tint = nodes.new("ShaderNodeMix")
        horizon_cliff_tint.data_type = "RGBA"
        horizon_cliff_tint.location = (-220, 440)
        links.new(horizon_strata.outputs["Fac"], get_socket(horizon_cliff_tint.inputs, "Factor", socket_type="VALUE"))
        get_socket(horizon_cliff_tint.inputs, "A", socket_type="RGBA").default_value = rgba(
            tuple(max(0.01, c * 0.64) for c in terrain_mat_spec.cliff_color)
        )
        get_socket(horizon_cliff_tint.inputs, "B", socket_type="RGBA").default_value = rgba(
            tuple(min(1.0, c * 1.24) for c in terrain_mat_spec.cliff_color)
        )

    rock_mix = nodes.new("ShaderNodeMix")
    rock_mix.data_type = "RGBA"
    rock_mix.location = (40, 120)
    links.new(cliff_mask.outputs["Result"], get_socket(rock_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(slope_base.outputs, "Result", socket_type="RGBA"), get_socket(rock_mix.inputs, "A", socket_type="RGBA"))
    links.new(get_socket(horizon_cliff_tint.outputs, "Result", socket_type="RGBA"), get_socket(rock_mix.inputs, "B", socket_type="RGBA"))

    # Dynamic horizon peak height estimate matching create_distant_horizon_node_group() landform amplitude
    hs = max(8.0, float(height_scale))
    lf = (landform_type or "VALLEY_RIVER").strip().upper()
    if lf in {"VALLEY_RIVER", "RIDGE_PEAKS", "CRATER_CALDERA"}:
        est_peak_z = hs * 0.50 + max(48.0, hs * 4.6) + max(24.0, hs * 2.1)
    elif lf == "BASIN_POND":
        est_peak_z = hs * 0.45 + max(20.0, hs * 1.55) + max(12.0, hs * 0.90)
    elif lf == "CANYON_PLATEAU":
        est_peak_z = hs * 0.55 + max(42.0, hs * 2.8) + max(18.0, hs * 1.35)
    elif lf == "COAST_ISLAND":
        est_peak_z = max(14.0, hs * 0.98)
    else:
        est_peak_z = hs * 0.34 + max(18.0, hs * 1.45) + max(10.0, hs * 0.85)

    hor_style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    hor_is_snow = hor_style_key == "SNOW_ICE_SHARDS" or terrain_mat_spec.peak_roughness < 0.65

    crest_lo = max(hs * 0.80, est_peak_z * max(0.45, terrain_mat_spec.peak_height_ratio * 0.68))
    crest_hi = max(crest_lo + hs * 0.75, est_peak_z * 0.96)
    crest_map = nodes.new("ShaderNodeMapRange")
    crest_map.location = (-480, 120)
    crest_map.clamp = True
    crest_map.interpolation_type = "SMOOTHSTEP"
    crest_map.inputs["From Min"].default_value = crest_lo
    crest_map.inputs["From Max"].default_value = crest_hi
    crest_map.inputs["To Min"].default_value = 0.0
    crest_map.inputs["To Max"].default_value = 0.45 if hor_is_snow else 0.25
    links.new(sep_p.outputs["Z"], crest_map.inputs["Value"])

    # Modulate distant peak_color with horizon_strata & rock_mix so background hills never turn into smooth white cones!
    hor_peak_strata = nodes.new("ShaderNodeMapRange")
    hor_peak_strata.location = (-40, 320)
    hor_peak_strata.clamp = True
    hor_peak_strata.inputs["To Min"].default_value = 0.72
    hor_peak_strata.inputs["To Max"].default_value = 1.12
    links.new(horizon_strata.outputs["Fac"], hor_peak_strata.inputs["Value"])

    hor_peak_rock = nodes.new("ShaderNodeMix")
    hor_peak_rock.data_type = "RGBA"
    hor_peak_rock.location = (80, 260)
    get_socket(hor_peak_rock.inputs, "Factor", socket_type="VALUE").default_value = 0.20 if hor_is_snow else 0.40
    get_socket(hor_peak_rock.inputs, "A", socket_type="RGBA").default_value = rgba(terrain_mat_spec.peak_color)
    links.new(get_socket(rock_mix.outputs, "Result", socket_type="RGBA"), get_socket(hor_peak_rock.inputs, "B", socket_type="RGBA"))

    hor_peak_mod = nodes.new("ShaderNodeMix")
    hor_peak_mod.data_type = "RGBA"
    hor_peak_mod.blend_type = "MULTIPLY"
    hor_peak_mod.location = (180, 260)
    get_socket(hor_peak_mod.inputs, "Factor", socket_type="VALUE").default_value = 0.75 if not is_stylized else 0.30
    links.new(get_socket(hor_peak_rock.outputs, "Result", socket_type="RGBA"), get_socket(hor_peak_mod.inputs, "A", socket_type="RGBA"))
    links.new(hor_peak_strata.outputs["Result"], get_socket(hor_peak_mod.inputs, "B", socket_type="RGBA"))

    crest_mix = nodes.new("ShaderNodeMix")
    crest_mix.data_type = "RGBA"
    crest_mix.location = (280, 120)
    links.new(crest_map.outputs["Result"], get_socket(crest_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(rock_mix.outputs, "Result", socket_type="RGBA"), get_socket(crest_mix.inputs, "A", socket_type="RGBA"))
    links.new(get_socket(hor_peak_mod.outputs, "Result", socket_type="RGBA"), get_socket(crest_mix.inputs, "B", socket_type="RGBA"))

    # Distance-driven Aerial Perspective via ShaderNodeCameraData -> View Z Depth (1.15*size .. 6.0*size)
    cam_data = nodes.new("ShaderNodeCameraData")
    cam_data.location = (-220, -440)

    aerial_map = nodes.new("ShaderNodeMapRange")
    aerial_map.location = (40, -440)
    aerial_map.clamp = True
    aerial_map.interpolation_type = "SMOOTHSTEP"
    aerial_map.inputs["From Min"].default_value = max(140.0, float(terrain_size) * 1.15)
    aerial_map.inputs["From Max"].default_value = max(600.0, float(terrain_size) * 6.0)
    aerial_map.inputs["To Min"].default_value = 0.0
    aerial_map.inputs["To Max"].default_value = 0.68 if not is_stylized else 0.58
    links.new(cam_data.outputs["View Z Depth"], aerial_map.inputs["Value"])

    # Atmospheric horizon haze color derived from fog_color + sky_tint
    haze_col = tuple(
        min(1.0, max(0.06, fc * 0.70 + st * 0.30))
        for fc, st in zip(atmo.fog_color, atmo.sky_tint)
    )
    aerial_mix = nodes.new("ShaderNodeMix")
    aerial_mix.data_type = "RGBA"
    aerial_mix.location = (620, 120)
    links.new(aerial_map.outputs["Result"], get_socket(aerial_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(crest_mix.outputs, "Result", socket_type="RGBA"), get_socket(aerial_mix.inputs, "A", socket_type="RGBA"))
    get_socket(aerial_mix.inputs, "B", socket_type="RGBA").default_value = rgba(haze_col)
    links.new(get_socket(aerial_mix.outputs, "Result", socket_type="RGBA"), bsdf.inputs["Base Color"])

    # Subtle atmospheric emission lift (0.04) on farthest mountain ridges — preserves dark rock shadows in midground!
    if "Emission Color" in bsdf.inputs and "Emission Strength" in bsdf.inputs:
        bsdf.inputs["Emission Color"].default_value = rgba(haze_col)
        em_scale = nodes.new("ShaderNodeMath")
        em_scale.operation = "MULTIPLY"
        em_scale.location = (620, -240)
        em_scale.inputs[1].default_value = 0.04
        links.new(aerial_map.outputs["Result"], em_scale.inputs[0])
        links.new(em_scale.outputs["Value"], bsdf.inputs["Emission Strength"])

    # Fine canopy/talus bump chained into RIDGED_MULTIFRACTAL macro ridge bump so distant landforms catch raking shadows
    ridge_bump_noise = nodes.new("ShaderNodeTexNoise")
    ridge_bump_noise.location = (-520, -560)
    set_enum_safe(ridge_bump_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
    if hasattr(ridge_bump_noise, "normalize"):
        ridge_bump_noise.normalize = True
    ridge_bump_noise.inputs["Scale"].default_value = 0.035
    ridge_bump_noise.inputs["Detail"].default_value = 8.0
    ridge_bump_noise.inputs["Roughness"].default_value = 0.62
    links.new(geom.outputs["Position"], ridge_bump_noise.inputs["Vector"])

    fine_bump = nodes.new("ShaderNodeBump")
    fine_bump.location = (420, -480)
    fine_bump.inputs["Strength"].default_value = 0.42 if not is_stylized else 0.20
    fine_bump.inputs["Distance"].default_value = 1.4
    links.new(mottle_fine.outputs["Fac"], fine_bump.inputs["Height"])

    macro_ridge_bump = nodes.new("ShaderNodeBump")
    macro_ridge_bump.location = (660, -480)
    macro_ridge_bump.inputs["Strength"].default_value = 0.65 if not is_stylized else 0.28
    macro_ridge_bump.inputs["Distance"].default_value = 3.2
    links.new(ridge_bump_noise.outputs["Fac"], macro_ridge_bump.inputs["Height"])
    links.new(fine_bump.outputs["Normal"], macro_ridge_bump.inputs["Normal"])
    links.new(macro_ridge_bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat

def build_surface_plane_material(
    atmo: AtmosphereSpec,
    style_mode: str = "PHOTOREAL",
    landform_type: str = "VALLEY_RIVER",
    name: str = "AI_Biome_Surface_Mat",
) -> bpy.types.Material:
    """Create physically transmissive water (Transmission=1 + Volume Absorption + fine wind ripples), lava, or ice."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    is_coast = (landform_type or "").strip().upper() == "COAST_ISLAND"
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (840, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (460, 80)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-740, 0)

    noise = nodes.new("ShaderNodeTexNoise")
    noise.location = (-440, 40)
    links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])

    if atmo.water_type == "LAVA":
        noise.inputs["Scale"].default_value = 0.16
        noise.inputs["Detail"].default_value = 8.0
        noise.inputs["Roughness"].default_value = 0.65
        noise.inputs["Distortion"].default_value = 1.1

        crust_mask = nodes.new("ShaderNodeMapRange")
        crust_mask.location = (-120, 140)
        crust_mask.clamp = True
        crust_mask.inputs["From Min"].default_value = 0.40
        crust_mask.inputs["From Max"].default_value = 0.65
        links.new(noise.outputs["Fac"], crust_mask.inputs["Value"])

        bsdf.inputs["Base Color"].default_value = (0.03, 0.025, 0.025, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.72
        if "Emission Color" in bsdf.inputs:
            hot_col = nodes.new("ShaderNodeMix")
            hot_col.data_type = "RGBA"
            hot_col.location = (160, 180)
            get_socket(hot_col.inputs, "A", socket_type="RGBA").default_value = rgba(atmo.water_color)
            get_socket(hot_col.inputs, "B", socket_type="RGBA").default_value = (1.0, 0.78, 0.18, 1.0)
            links.new(crust_mask.outputs["Result"], get_socket(hot_col.inputs, "Factor", socket_type="VALUE"))
            links.new(get_socket(hot_col.outputs, "Result", socket_type="RGBA"), bsdf.inputs["Emission Color"])
        if "Emission Strength" in bsdf.inputs:
            em_mul = nodes.new("ShaderNodeMath")
            em_mul.operation = "MULTIPLY"
            em_mul.location = (160, -20)
            em_mul.inputs[1].default_value = 11.0
            links.new(crust_mask.outputs["Result"], em_mul.inputs[0])
            links.new(em_mul.outputs["Value"], bsdf.inputs["Emission Strength"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (160, -220)
        bump.inputs["Strength"].default_value = 0.48
        links.new(noise.outputs["Fac"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    elif atmo.water_type == "ICE":
        noise.inputs["Scale"].default_value = 0.35
        noise.inputs["Detail"].default_value = 8.0
        noise.inputs["Roughness"].default_value = 0.55

        vor = nodes.new("ShaderNodeTexVoronoi")
        vor.location = (-440, -240)
        set_enum_safe(vor, "feature", ("DISTANCE_TO_EDGE",))
        vor.inputs["Scale"].default_value = 0.65
        links.new(tex_coord.outputs["Object"], vor.inputs["Vector"])

        bsdf.inputs["Base Color"].default_value = rgba(atmo.water_color)
        bsdf.inputs["IOR"].default_value = 1.31
        if "Transmission Weight" in bsdf.inputs:
            bsdf.inputs["Transmission Weight"].default_value = 0.55 if not is_stylized else 0.25
        if "Coat Weight" in bsdf.inputs:
            bsdf.inputs["Coat Weight"].default_value = 0.6

        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.location = (80, 40)
        rough_map.inputs["To Min"].default_value = 0.06
        rough_map.inputs["To Max"].default_value = 0.30
        links.new(noise.outputs["Fac"], rough_map.inputs["Value"])
        links.new(rough_map.outputs["Result"], bsdf.inputs["Roughness"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (140, -220)
        bump.inputs["Strength"].default_value = 0.16 if not is_stylized else 0.08
        links.new(vor.outputs["Distance"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    else:
        # Physically transmissive Cycles water with realistic world-meter wavelengths & directional wind stretch:
        # - Medium wind swells (Scale ~1.4) + crisp fine wind ripples (Scale ~7.2) with anisotropic XY stretch
        # - Light Path -> Is Shadow Ray -> Transparent BSDF bypass so sunlight illuminates shallow beds & submerged rocks
        # - Natural murky-depth Volume Absorption (Density ~0.26) paired with solidified watertight slab
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-960, -180)

        wind_map = nodes.new("ShaderNodeMapping")
        wind_map.location = (-720, -180)
        wind_map.inputs["Scale"].default_value = (1.0, 2.4, 1.0)
        links.new(geom.outputs["Position"], wind_map.inputs["Vector"])

        if is_coast and not is_stylized:
            # Open-ocean multi-scale wave & swell bump (Scale 0.35 macro swell + 2.8 chop + 14.0 capillary ripples)
            wind_map.inputs["Scale"].default_value = (1.4, 0.65, 1.0)

            ocean_swell = nodes.new("ShaderNodeTexNoise")
            ocean_swell.location = (-440, 220)
            ocean_swell.inputs["Scale"].default_value = 0.35
            ocean_swell.inputs["Detail"].default_value = 4.0
            ocean_swell.inputs["Roughness"].default_value = 0.48
            links.new(wind_map.outputs["Vector"], ocean_swell.inputs["Vector"])

            noise.inputs["Scale"].default_value = 2.8
            noise.inputs["Detail"].default_value = 5.5
            noise.inputs["Roughness"].default_value = 0.54
            links.new(wind_map.outputs["Vector"], noise.inputs["Vector"])

            fine_ripple = nodes.new("ShaderNodeTexNoise")
            fine_ripple.location = (-440, -260)
            fine_ripple.inputs["Scale"].default_value = 14.0
            fine_ripple.inputs["Detail"].default_value = 6.0
            fine_ripple.inputs["Roughness"].default_value = 0.58
            links.new(wind_map.outputs["Vector"], fine_ripple.inputs["Vector"])

            fine_bump = nodes.new("ShaderNodeBump")
            fine_bump.location = (-160, -260)
            fine_bump.inputs["Strength"].default_value = 0.055
            fine_bump.inputs["Distance"].default_value = 0.035
            links.new(fine_ripple.outputs["Fac"], fine_bump.inputs["Height"])

            chop_bump = nodes.new("ShaderNodeBump")
            chop_bump.location = (40, -180)
            chop_bump.inputs["Strength"].default_value = 0.095
            chop_bump.inputs["Distance"].default_value = 0.12
            links.new(noise.outputs["Fac"], chop_bump.inputs["Height"])
            links.new(fine_bump.outputs["Normal"], chop_bump.inputs["Normal"])

            swell_bump = nodes.new("ShaderNodeBump")
            swell_bump.location = (220, -140)
            swell_bump.inputs["Strength"].default_value = 0.145
            swell_bump.inputs["Distance"].default_value = 0.35
            links.new(ocean_swell.outputs["Fac"], swell_bump.inputs["Height"])
            links.new(chop_bump.outputs["Normal"], swell_bump.inputs["Normal"])
            links.new(swell_bump.outputs["Normal"], bsdf.inputs["Normal"])
        else:
            # Medium directional wind swells (world-meter wavelength ~0.7m)
            noise.inputs["Scale"].default_value = 1.4 if not is_stylized else 0.9
            noise.inputs["Detail"].default_value = 5.0
            noise.inputs["Roughness"].default_value = 0.50
            links.new(wind_map.outputs["Vector"], noise.inputs["Vector"])

            # Crisp fine wind ripples (world-meter wavelength ~0.14m so reflections sparkle instead of aliasing!)
            fine_ripple = nodes.new("ShaderNodeTexNoise")
            fine_ripple.location = (-440, -260)
            fine_ripple.inputs["Scale"].default_value = 7.2 if not is_stylized else 3.2
            fine_ripple.inputs["Detail"].default_value = 6.0
            fine_ripple.inputs["Roughness"].default_value = 0.56
            links.new(wind_map.outputs["Vector"], fine_ripple.inputs["Vector"])

            fine_bump = nodes.new("ShaderNodeBump")
            fine_bump.location = (-40, -260)
            fine_bump.inputs["Strength"].default_value = 0.045 if not is_stylized else 0.032
            fine_bump.inputs["Distance"].default_value = 0.035
            links.new(fine_ripple.outputs["Fac"], fine_bump.inputs["Height"])

            swell_bump = nodes.new("ShaderNodeBump")
            swell_bump.location = (200, -180)
            swell_bump.inputs["Strength"].default_value = 0.042 if not is_stylized else 0.035
            swell_bump.inputs["Distance"].default_value = 0.09
            links.new(noise.outputs["Fac"], swell_bump.inputs["Height"])
            links.new(fine_bump.outputs["Normal"], swell_bump.inputs["Normal"])
            links.new(swell_bump.outputs["Normal"], bsdf.inputs["Normal"])

        if not is_stylized:
            bsdf.inputs["Base Color"].default_value = (0.96, 0.995, 0.995, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.020
            bsdf.inputs["IOR"].default_value = 1.333
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 1.0

            water_surface_sock = bsdf.outputs["BSDF"]
            if is_coast:
                # Subtle white shoreline surf foam right where ocean water meets beach & sea-stack boulders
                shore_ao = nodes.new("ShaderNodeAmbientOcclusion")
                shore_ao.samples = 8
                shore_ao.only_local = False
                shore_ao.location = (220, 420)
                shore_ao.inputs["Distance"].default_value = 0.85

                foam_n = nodes.new("ShaderNodeTexNoise")
                foam_n.location = (40, 420)
                foam_n.inputs["Scale"].default_value = 6.5
                foam_n.inputs["Detail"].default_value = 7.0
                foam_n.inputs["Roughness"].default_value = 0.68
                links.new(geom.outputs["Position"], foam_n.inputs["Vector"])

                ao_inv = nodes.new("ShaderNodeMapRange")
                ao_inv.location = (420, 420)
                ao_inv.clamp = True
                ao_inv.interpolation_type = "SMOOTHSTEP"
                ao_inv.inputs["From Min"].default_value = 0.35
                ao_inv.inputs["From Max"].default_value = 0.88
                ao_inv.inputs["To Min"].default_value = 1.0
                ao_inv.inputs["To Max"].default_value = 0.0
                links.new(shore_ao.outputs["AO"], ao_inv.inputs["Value"])

                foam_mask = nodes.new("ShaderNodeMath")
                foam_mask.operation = "MULTIPLY"
                foam_mask.use_clamp = True
                foam_mask.location = (580, 420)
                links.new(ao_inv.outputs["Result"], foam_mask.inputs[0])
                links.new(foam_n.outputs["Fac"], foam_mask.inputs[1])

                foam_bsdf = nodes.new("ShaderNodeBsdfPrincipled")
                foam_bsdf.location = (460, -280)
                foam_bsdf.inputs["Base Color"].default_value = (0.88, 0.91, 0.93, 1.0)
                foam_bsdf.inputs["Roughness"].default_value = 0.38

                foam_sh_mix = nodes.new("ShaderNodeMixShader")
                foam_sh_mix.location = (640, 140)
                links.new(foam_mask.outputs["Value"], foam_sh_mix.inputs[0])
                links.new(bsdf.outputs["BSDF"], foam_sh_mix.inputs[1])
                links.new(foam_bsdf.outputs["BSDF"], foam_sh_mix.inputs[2])
                water_surface_sock = foam_sh_mix.outputs["Shader"]

            # Cycles shadow-ray bypass: let direct sunlight illuminate shallow beds & submerged shoreline rocks!
            light_path = nodes.new("ShaderNodeLightPath")
            light_path.location = (460, 320)

            water_transp = nodes.new("ShaderNodeBsdfTransparent")
            water_transp.location = (460, -120)
            water_transp.inputs["Color"].default_value = (0.92, 0.96, 0.96, 1.0)

            shadow_mix = nodes.new("ShaderNodeMixShader")
            shadow_mix.location = (800, 80)
            links.new(light_path.outputs["Is Shadow Ray"], shadow_mix.inputs[0])
            links.new(water_surface_sock, shadow_mix.inputs[1])
            links.new(water_transp.outputs["BSDF"], shadow_mix.inputs[2])

            out.location = (980, 80)
            for lnk in list(out.inputs["Surface"].links):
                links.remove(lnk)
            links.new(shadow_mix.outputs["Shader"], out.inputs["Surface"])

            # Deepen coastal open-water Volume Absorption for moody dark ocean depth without bright seabed bleed
            vol_abs = nodes.new("ShaderNodeVolumeAbsorption")
            vol_abs.location = (640, -280)
            wc = atmo.water_color
            if is_coast:
                abs_col = (
                    max(0.08, min(0.38, wc[0] * 0.95 + 0.06)),
                    max(0.14, min(0.46, wc[1] * 1.05 + 0.10)),
                    max(0.18, min(0.52, wc[2] * 1.10 + 0.12)),
                )
            else:
                abs_col = (
                    max(0.18, min(0.68, wc[0] * 1.3 + 0.14)),
                    max(0.28, min(0.74, wc[1] * 1.35 + 0.22)),
                    max(0.30, min(0.76, wc[2] * 1.35 + 0.24)),
                )
            vol_abs.inputs["Color"].default_value = rgba(abs_col)
            vol_abs.inputs["Density"].default_value = 0.45
            if is_coast:
                vol_abs.inputs["Density"].default_value = 0.62
            links.new(vol_abs.outputs["Volume"], out.inputs["Volume"])
        else:
            water_col = tuple(min(1.0, c * 1.45) for c in atmo.water_color)
            bsdf.inputs["Base Color"].default_value = rgba(water_col)
            bsdf.inputs["Roughness"].default_value = 0.06
            bsdf.inputs["IOR"].default_value = 1.333
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 0.65

    return mat

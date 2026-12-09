"""Terrain, distant horizon aerial-perspective, and water/lava/ice surface shader builders."""

from __future__ import annotations

from pathlib import Path

import bpy

from ...core.ecology_rules import get_biome_weathering_profile
from ..node_graph import ensure_node_tree, get_socket, rgba, set_enum_safe
from .pbr_sampling import _build_box_pbr_sample
from ...core.schema import AtmosphereSpec, PolyHavenAssetsSpec, PropLayerSpec, TerrainMaterialSpec


def build_terrain_material(
    spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    atmosphere: AtmosphereSpec | None = None,
    assets: PolyHavenAssetsSpec | None = None,
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    name: str = "AI_Biome_Terrain_Mat",
) -> bpy.types.Material:
    """Build a Photoreal (dry-clamped triplanar Poly Haven PBR + shoreline-gated wet zone) or Stylized terrain shader."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    asset_cfg = assets or PolyHavenAssetsSpec()
    has_liquid_water = atmosphere is not None and atmosphere.water_type == "WATER"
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
        low_pbr_col, low_pbr_rough, low_pbr_bump, low_pbr_nor = _build_box_pbr_sample(
            nodes,
            links,
            geom.outputs["Position"],
            pbr.get("lowland"),
            tile_meters=asset_cfg.ground_tile_meters,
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
            tile_meters=asset_cfg.cliff_tile_meters,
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
            tile_meters=asset_cfg.ground_tile_meters * 1.4,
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
    strata_noise.inputs["Roughness"].default_value = 0.65 if not is_stylized else 0.42
    strata_noise.inputs["Distortion"].default_value = 0.35 if not is_stylized else 0.18
    links.new(strata_map.outputs["Vector"], strata_noise.inputs["Vector"])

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

    # 1. Lowland -> Midland blend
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
    links.new(mid_mask.outputs["Result"], get_socket(mix_low_mid.inputs, "Factor", socket_type="VALUE"))

    # 2. Steep Cliff Mask + Bedrock Wear (biome_wear reveals scoured underlying rock strata on eroded ridges & ribs!)
    slope_pad = 0.14 if not is_stylized else 0.05
    cliff_mask = nodes.new("ShaderNodeMapRange")
    cliff_mask.location = (-560, 320)
    cliff_mask.clamp = True
    cliff_mask.interpolation_type = "SMOOTHSTEP"
    cliff_mask.inputs["From Min"].default_value = max(0.05, spec.cliff_slope_threshold - slope_pad)
    cliff_mask.inputs["From Max"].default_value = min(0.99, spec.cliff_slope_threshold + slope_pad * 0.6)
    cliff_mask.inputs["To Min"].default_value = 1.0
    cliff_mask.inputs["To Max"].default_value = 0.0
    links.new(sep_norm.outputs["Z"], cliff_mask.inputs["Value"])

    wear_boost = nodes.new("ShaderNodeMath")
    wear_boost.operation = "MULTIPLY"
    wear_boost.location = (-360, 520)
    wear_boost.inputs[1].default_value = 0.54 if not is_stylized else 0.30
    links.new(wear_attr.outputs["Fac"], wear_boost.inputs[0])

    eff_cliff_mask = nodes.new("ShaderNodeMath")
    eff_cliff_mask.operation = "ADD"
    eff_cliff_mask.use_clamp = True
    eff_cliff_mask.location = (-160, 320)
    links.new(cliff_mask.outputs["Result"], eff_cliff_mask.inputs[0])
    links.new(wear_boost.outputs["Value"], eff_cliff_mask.inputs[1])
    cliff_fac_sock = eff_cliff_mask.outputs["Value"]

    if cliff_pbr_col is not None:
        # Modulate real Poly Haven cliff PBR by horizontal RIDGED_MULTIFRACTAL rock strata (0.62..1.25)
        cliff_strata_range = nodes.new("ShaderNodeMapRange")
        cliff_strata_range.location = (-440, 460)
        cliff_strata_range.clamp = True
        cliff_strata_range.inputs["From Min"].default_value = 0.0
        cliff_strata_range.inputs["From Max"].default_value = 1.0
        cliff_strata_range.inputs["To Min"].default_value = 0.62
        cliff_strata_range.inputs["To Max"].default_value = 1.25
        links.new(strata_noise.outputs["Fac"], cliff_strata_range.inputs["Value"])

        cliff_strata_mul = nodes.new("ShaderNodeMix")
        cliff_strata_mul.data_type = "RGBA"
        cliff_strata_mul.blend_type = "MULTIPLY"
        cliff_strata_mul.location = (-200, 440)
        get_socket(cliff_strata_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.72
        links.new(cliff_pbr_col, get_socket(cliff_strata_mul.inputs, "A", socket_type="RGBA"))
        links.new(cliff_strata_range.outputs["Result"], get_socket(cliff_strata_mul.inputs, "B", socket_type="RGBA"))
        cliff_col_sock = get_socket(cliff_strata_mul.outputs, "Result", socket_type="RGBA")
    else:
        strata_tint = nodes.new("ShaderNodeMix")
        strata_tint.data_type = "RGBA"
        strata_tint.location = (-220, 380)
        darker_cliff = tuple(max(0.01, c * 0.58) for c in spec.cliff_color)
        lighter_cliff = tuple(min(1.0, c * 1.32) for c in spec.cliff_color)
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

    # 3. High-altitude Peak / Snow / Ridge mask
    peak_pad = 0.10 if not is_stylized else 0.04
    peak_height_mask = nodes.new("ShaderNodeMapRange")
    peak_height_mask.location = (-560, -260)
    peak_height_mask.clamp = True
    peak_height_mask.interpolation_type = "SMOOTHSTEP"
    peak_height_mask.inputs["From Min"].default_value = max(0.1, spec.peak_height_ratio - peak_pad)
    peak_height_mask.inputs["From Max"].default_value = min(1.0, spec.peak_height_ratio + peak_pad)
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
        get_socket(mix_peak.inputs, "B", socket_type="RGBA").default_value = rgba(spec.peak_color)
    links.new(peak_mask.outputs["Value"], get_socket(mix_peak.inputs, "Factor", socket_type="VALUE"))

    albedo_sock = get_socket(mix_peak.outputs, "Result", socket_type="RGBA")

    # 3b. Cliff-Base Talus & Scree Aprons (biome_talus blends loose gritty rock/sediment debris fans at cliff bases!)
    scree_noise = nodes.new("ShaderNodeTexNoise")
    scree_noise.location = (-1400, -1320)
    scree_noise.inputs["Scale"].default_value = 13.5 if not is_stylized else 2.2
    scree_noise.inputs["Detail"].default_value = 9.0 if not is_stylized else 3.0
    scree_noise.inputs["Roughness"].default_value = 0.74 if not is_stylized else 0.45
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

    # 5. Strictly shoreline-gated wet band + submerged riverbed silt/gravel override (ONLY when water_type == 'WATER')
    wet_mask_sock = None
    if has_liquid_water:
        wet_mask_sock = shoreline_attr.outputs["Fac"]
        wet_darken = nodes.new("ShaderNodeMix")
        wet_darken.data_type = "RGBA"
        wet_darken.blend_type = "MULTIPLY"
        wet_darken.location = (1180, 160)
        links.new(wet_mask_sock, get_socket(wet_darken.inputs, "Factor", socket_type="VALUE"))
        links.new(albedo_sock, get_socket(wet_darken.inputs, "A", socket_type="RGBA"))
        get_socket(wet_darken.inputs, "B", socket_type="RGBA").default_value = (0.45, 0.43, 0.41, 1.0)
        albedo_sock = get_socket(wet_darken.outputs, "Result", socket_type="RGBA")

        # Submerged riverbed silt & gravel override (0.0m down to -2.5m -> non-repeating dark organic bed, never dry tiled grass!)
        water_dist_attr = nodes.new("ShaderNodeAttribute")
        water_dist_attr.attribute_name = "biome_water_signed_dist"
        water_dist_attr.location = (960, -100)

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
        if cliff_pbr_bump is not None:
            cliff_bump_strata = nodes.new("ShaderNodeMix")
            cliff_bump_strata.data_type = "FLOAT"
            cliff_bump_strata.location = (480, -960)
            get_socket(cliff_bump_strata.inputs, "Factor", socket_type="VALUE").default_value = 0.44
            links.new(cliff_pbr_bump, get_socket(cliff_bump_strata.inputs, "A", socket_type="VALUE"))
            links.new(strata_noise.outputs["Fac"], get_socket(cliff_bump_strata.inputs, "B", socket_type="VALUE"))
            cliff_bump_sock = get_socket(cliff_bump_strata.outputs, "Result", socket_type="VALUE")
        else:
            cliff_bump_sock = strata_noise.outputs["Fac"]

        links.new(
            cliff_bump_sock,
            get_socket(bump_gc.inputs, "B", socket_type="VALUE"),
        )

        # Layer granular talus gravel bump across cliff-base scree aprons + crisp flow-channel micro-relief
        talus_bump_mix = nodes.new("ShaderNodeMix")
        talus_bump_mix.data_type = "FLOAT"
        talus_bump_mix.location = (880, -920)
        links.new(talus_strength.outputs["Value"], get_socket(talus_bump_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(get_socket(bump_gc.outputs, "Result", socket_type="VALUE"), get_socket(talus_bump_mix.inputs, "A", socket_type="VALUE"))
        links.new(scree_noise.outputs["Fac"], get_socket(talus_bump_mix.inputs, "B", socket_type="VALUE"))
        macro_height_sock = get_socket(talus_bump_mix.outputs, "Result", socket_type="VALUE")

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

        fine_bump = nodes.new("ShaderNodeBump")
        fine_bump.location = (1080, -1040)
        fine_bump.inputs["Strength"].default_value = 0.44 if (low_pbr_bump or cliff_pbr_bump) else 0.56
        fine_bump.inputs["Distance"].default_value = 0.06
        links.new(micro_noise.outputs["Fac"], fine_bump.inputs["Height"])
        if base_normal_sock is not None:
            links.new(base_normal_sock, fine_bump.inputs["Normal"])

        macro_bump = nodes.new("ShaderNodeBump")
        macro_bump.location = (1260, -920)
        macro_bump.inputs["Strength"].default_value = min(0.90, max(0.76, spec.bump_strength * 1.15))
        macro_bump.inputs["Distance"].default_value = 0.24
        links.new(macro_height_sock, macro_bump.inputs["Height"])
        links.new(fine_bump.outputs["Normal"], macro_bump.inputs["Normal"])
        links.new(macro_bump.outputs["Normal"], bsdf.inputs["Normal"])

        # Subtle Cycles true + bump micro-relief (Scale <= 0.038 pops soil/pebbles without burying lifted leaf litter!)
        disp_node = nodes.new("ShaderNodeDisplacement")
        disp_node.location = (1540, -680)
        disp_node.inputs["Midlevel"].default_value = 0.5
        disp_node.inputs["Scale"].default_value = 0.038
        links.new(macro_height_sock, disp_node.inputs["Height"])
        links.new(disp_node.outputs["Displacement"], out.inputs["Displacement"])
        if hasattr(mat, "displacement_method"):
            set_enum_safe(mat, "displacement_method", ("BOTH", "BUMP"))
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
    name: str = "AI_Biome_Distant_Horizon_Mat",
) -> bpy.types.Material:
    """Lightweight forested mountain-range shader with canopy mottling and ShaderNodeCameraData aerial perspective."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    atmo = atmosphere or AtmosphereSpec()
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

        # Blend woodland floor / midland with forested canopy mottling
        slope_base = nodes.new("ShaderNodeMix")
        slope_base.data_type = "RGBA"
        slope_base.location = (-220, 40)
        get_socket(slope_base.inputs, "Factor", socket_type="VALUE").default_value = 0.72
        get_socket(slope_base.inputs, "A", socket_type="RGBA").default_value = rgba(terrain_mat_spec.midland_color)
        links.new(get_socket(canopy_mix.outputs, "Result", socket_type="RGBA"), get_socket(slope_base.inputs, "B", socket_type="RGBA"))
    else:
        # Pure terrain-palette lowland/midland blend (no darkened forest canopy mottling on deserts/volcanoes/ice!)
        slope_base = nodes.new("ShaderNodeMix")
        slope_base.data_type = "RGBA"
        slope_base.location = (-220, 40)
        links.new(mottle_macro.outputs["Fac"], get_socket(slope_base.inputs, "Factor", socket_type="VALUE"))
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
    if lf in {"VALLEY_RIVER", "BASIN_POND", "RIDGE_PEAKS", "CRATER_CALDERA"}:
        est_peak_z = hs * 0.50 + max(48.0, hs * 4.6) + max(24.0, hs * 2.1)
    elif lf == "CANYON_PLATEAU":
        est_peak_z = hs * 0.55 + max(42.0, hs * 2.8) + max(18.0, hs * 1.35)
    elif lf == "COAST_ISLAND":
        est_peak_z = max(14.0, hs * 0.98)
    else:
        est_peak_z = hs * 0.34 + max(18.0, hs * 1.45) + max(10.0, hs * 0.85)

    crest_lo = max(hs * 0.80, est_peak_z * max(0.45, terrain_mat_spec.peak_height_ratio * 0.68))
    crest_hi = max(crest_lo + hs * 0.75, est_peak_z * 0.96)
    crest_map = nodes.new("ShaderNodeMapRange")
    crest_map.location = (-480, 120)
    crest_map.clamp = True
    crest_map.interpolation_type = "SMOOTHSTEP"
    crest_map.inputs["From Min"].default_value = crest_lo
    crest_map.inputs["From Max"].default_value = crest_hi
    crest_map.inputs["To Min"].default_value = 0.0
    crest_map.inputs["To Max"].default_value = 0.45
    links.new(sep_p.outputs["Z"], crest_map.inputs["Value"])

    crest_mix = nodes.new("ShaderNodeMix")
    crest_mix.data_type = "RGBA"
    crest_mix.location = (280, 120)
    links.new(crest_map.outputs["Result"], get_socket(crest_mix.inputs, "Factor", socket_type="VALUE"))
    links.new(get_socket(rock_mix.outputs, "Result", socket_type="RGBA"), get_socket(crest_mix.inputs, "A", socket_type="RGBA"))
    get_socket(crest_mix.inputs, "B", socket_type="RGBA").default_value = rgba(terrain_mat_spec.peak_color)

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
    name: str = "AI_Biome_Surface_Mat",
) -> bpy.types.Material:
    """Create physically transmissive water (Transmission=1 + Volume Absorption + fine wind ripples), lava, or ice."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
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
        fine_bump.inputs["Strength"].default_value = 0.135 if not is_stylized else 0.045
        fine_bump.inputs["Distance"].default_value = 0.035
        links.new(fine_ripple.outputs["Fac"], fine_bump.inputs["Height"])

        swell_bump = nodes.new("ShaderNodeBump")
        swell_bump.location = (200, -180)
        swell_bump.inputs["Strength"].default_value = 0.105 if not is_stylized else 0.052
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

            # Cycles shadow-ray bypass: let direct sunlight illuminate shallow beds & submerged shoreline rocks!
            light_path = nodes.new("ShaderNodeLightPath")
            light_path.location = (460, 320)

            water_transp = nodes.new("ShaderNodeBsdfTransparent")
            water_transp.location = (460, -120)
            water_transp.inputs["Color"].default_value = (0.92, 0.96, 0.96, 1.0)

            shadow_mix = nodes.new("ShaderNodeMixShader")
            shadow_mix.location = (740, 80)
            links.new(light_path.outputs["Is Shadow Ray"], shadow_mix.inputs[0])
            links.new(bsdf.outputs["BSDF"], shadow_mix.inputs[1])
            links.new(water_transp.outputs["BSDF"], shadow_mix.inputs[2])

            out.location = (980, 80)
            for lnk in list(out.inputs["Surface"].links):
                links.remove(lnk)
            links.new(shadow_mix.outputs["Shader"], out.inputs["Surface"])

            # Clear cool-green/teal low-density absorption: shallow submerged stones stay crisp, deep water tints cleanly
            vol_abs = nodes.new("ShaderNodeVolumeAbsorption")
            vol_abs.location = (640, -280)
            wc = atmo.water_color
            abs_col = (
                max(0.32, min(0.86, wc[0] * 1.8 + 0.28)),
                max(0.52, min(0.92, wc[1] * 1.9 + 0.40)),
                max(0.54, min(0.94, wc[2] * 1.9 + 0.42)),
            )
            vol_abs.inputs["Color"].default_value = rgba(abs_col)
            vol_abs.inputs["Density"].default_value = 0.26
            links.new(vol_abs.outputs["Volume"], out.inputs["Volume"])
        else:
            water_col = tuple(min(1.0, c * 1.45) for c in atmo.water_color)
            bsdf.inputs["Base Color"].default_value = rgba(water_col)
            bsdf.inputs["Roughness"].default_value = 0.06
            bsdf.inputs["IOR"].default_value = 1.333
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 0.65

    return mat

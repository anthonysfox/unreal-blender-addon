"""Prop, botanical foliage alpha-cutout, shoreline rock, twig, and biome-adaptive groundcover shaders."""

from __future__ import annotations

import colorsys
from pathlib import Path

import bpy

from ...core.botanical_textures import ensure_botanical_texture_pair
from ...core.ecology_rules import VEGETATED_GROUNDCOVER_STYLES, get_biome_weathering_profile
from ..node_graph import ensure_node_tree, get_socket, rgba, set_enum_safe
from .moss_mask import build_crevice_darkened_moss_color, build_directional_moss_mask
from .pbr_sampling import _build_box_pbr_sample, _build_uv_pbr_sample, _load_image_cached
from ...core.schema import AtmosphereSpec, PropLayerSpec, SurfaceStorySpec, TerrainMaterialSpec
from ...core.spec_validator import compute_moss_shade_direction


def _cool_woodland_rock_color(
    color: tuple[float, float, float],
    groundcover_style: str,
) -> tuple[tuple[float, float, float], bool]:
    """Desaturate and ground woodland rock colors toward cool damp slate/granite (preserving explicit red sandstone)."""
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    if style_key not in VEGETATED_GROUNDCOVER_STYLES:
        return color, False
    r, g, b = float(color[0]), float(color[1]), float(color[2])
    # Preserve explicit sandstone / red-rock palettes when strongly red-dominant
    if r > g * 1.48 and r > b * 1.85:
        return color, False
    h, s, v = colorsys.rgb_to_hsv(max(0.0, min(1.0, r)), max(0.0, min(1.0, g)), max(0.0, min(1.0, b)))
    # Preserve very dark charcoal / volcanic basalt rocks untouched (never lift or tint them)
    if v <= 0.14:
        s = min(s, 0.12)
        cr, cg, cb = colorsys.hsv_to_rgb(h, s, v)
        return (cr, cg, cb), False
    v = min(v, 0.32)
    s = min(s, 0.18)
    # Shift warm peach/cream/orange stone hues toward cool damp slate/granite
    if h < 0.22 or h > 0.85:
        h = 0.58
        s = min(s, 0.10)
    cr, cg, cb = colorsys.hsv_to_rgb(h, s, v)
    return (max(0.025, cr), max(0.028, cg), max(0.032, cb)), True


def build_prop_materials(
    layer: PropLayerSpec,
    prefix: str,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    rock_stratification: float = 0.0,
    atmosphere: AtmosphereSpec | None = None,
    surface_story: SurfaceStorySpec | None = None,
) -> tuple[bpy.types.Material, bpy.types.Material]:
    """Create primary (real bark/stone PBR + biome-matched weathering) and secondary (botanical cutout foliage) materials."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    weathering = get_biome_weathering_profile(groundcover_style, terrain_mat_spec)
    directional_moss = build_directional_moss_config(groundcover_style, style_mode, atmosphere, surface_story)

    primary_name = f"{prefix}_{layer.name}_Primary"
    secondary_name = f"{prefix}_{layer.name}_Secondary"

    is_tree = layer.archetype in {"CONIFER_TREE", "BROADLEAF_TREE", "DEAD_TREE"}
    is_shrub = layer.archetype == "SHRUB"
    is_ruin = layer.archetype == "RUIN_PILLAR"
    is_rock = layer.archetype in {"BOULDER", "ROCK_SPIRE"}
    is_crystal = layer.archetype == "ICE_CRYSTAL"

    primary_mode = "BARK" if (is_tree or is_shrub) else ("CRYSTAL" if is_crystal else ("RUIN" if is_ruin else "ROCK"))
    rock_pbr = pbr.get("rock") or pbr.get("cliff")
    primary_pbr = pbr.get("bark") if (is_tree or is_shrub) else (pbr.get("ruin") if is_ruin else (rock_pbr if is_rock else None))

    foliage_kind = "conifer" if layer.archetype == "CONIFER_TREE" else "broadleaf"
    if primary_mode == "BARK":
        weather_col = weathering["bark_base_color"]
        weather_str = weathering["bark_base_strength"]
    elif primary_mode == "ROCK":
        raw_top = weathering["stone_top_color"]
        weather_col = (
            max(0.02, raw_top[0] * 0.72),
            max(0.02, raw_top[1] * 0.72),
            max(0.02, raw_top[2] * 0.72),
        )
        weather_str = 0.40 if weathering["stone_top_accent"] else 0.26
    else:
        weather_col = weathering["ruin_accent_color"]
        weather_str = weathering["ruin_accent_strength"]

    primary_col = layer.primary_color
    cool_rock = False
    if is_rock:
        primary_col, cool_rock = _cool_woodland_rock_color(primary_col, groundcover_style)

    mat_primary = _make_prop_shader(
        name=primary_name,
        color=primary_col,
        accent_color=weather_col if is_rock else layer.secondary_color,
        roughness=layer.roughness,
        mode=primary_mode,
        is_stylized=is_stylized,
        top_accent=is_rock or is_ruin,
        pbr_maps=primary_pbr if not is_stylized else None,
        use_bark_uv=is_tree and not is_stylized,
        weathering_color=weather_col,
        weathering_strength=weather_str,
        rock_stratification=rock_stratification if is_rock else 0.0,
        cool_woodland_rock=cool_rock,
        directional_moss=directional_moss if (is_rock or is_ruin) else None,
    )
    mat_secondary = _make_prop_shader(
        name=secondary_name,
        color=layer.secondary_color,
        accent_color=layer.primary_color,
        roughness=min(0.86, layer.roughness * 0.9),
        mode="FOLIAGE" if (is_tree or layer.archetype == "SHRUB") else "ROCK",
        is_stylized=is_stylized,
        top_accent=False,
        foliage_kind=foliage_kind,
        is_autumn=(groundcover_style or "").strip().upper() == "AUTUMN_LEAF_LITTER",
    )
    return mat_primary, mat_secondary


def build_directional_moss_config(
    groundcover_style: str,
    style_mode: str = "PHOTOREAL",
    atmosphere: AtmosphereSpec | None = None,
    surface_story: SurfaceStorySpec | None = None,
) -> dict[str, object] | None:
    """Directional shaded-moss settings for vegetated photoreal biomes (None = keep classic top-cap weathering)."""
    if (style_mode or "PHOTOREAL").upper() == "STYLIZED":
        return None
    if (groundcover_style or "FOREST_MOSS_FERNS").strip().upper() not in VEGETATED_GROUNDCOVER_STYLES:
        return None
    atmo = atmosphere or AtmosphereSpec()
    story = surface_story or SurfaceStorySpec()
    return {
        "shade_dir": compute_moss_shade_direction(atmo.sun_elevation_deg, atmo.sun_rotation_deg),
        "moisture_bias": float(story.moisture_bias),
    }


def _make_prop_shader(
    name: str,
    color: tuple[float, float, float],
    accent_color: tuple[float, float, float],
    roughness: float,
    mode: str,
    is_stylized: bool,
    top_accent: bool = False,
    pbr_maps: dict[str, Path] | None = None,
    foliage_kind: str = "broadleaf",
    roughness_range: tuple[float, float] | None = None,
    specular_ior: float | None = None,
    use_bark_uv: bool = False,
    weathering_color: tuple[float, float, float] | None = None,
    weathering_strength: float | None = None,
    rock_stratification: float = 0.0,
    is_autumn: bool = False,
    cool_woodland_rock: bool = False,
    directional_moss: dict[str, object] | None = None,
) -> bpy.types.Material:
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    tree = ensure_node_tree(mat)
    nodes = tree.nodes
    links = tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (1080, 0)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (660, 0)
    bsdf.inputs["Roughness"].default_value = roughness
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    obj_info = nodes.new("ShaderNodeObjectInfo")
    obj_info.location = (-820, 420)

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-980, -40)

    # Real Poly Haven PBR sample:
    # - Hybrid trees with spline-aligned "bark_uv" use UV-mapped Diffuse/Roughness/Displacement + nor_gl NormalMap!
    # - UV-less procedural BOX props (Ruin, Rock, twigs) use seamless BOX projection + Bump (no tangent artifacts).
    pbr_col = pbr_rough = pbr_bump = pbr_normal_vec = None
    if pbr_maps and not is_stylized and mode in {"BARK", "RUIN", "ROCK"}:
        if mode == "BARK" and use_bark_uv:
            pbr_col, pbr_rough, pbr_bump, pbr_normal_vec = _build_uv_pbr_sample(
                nodes,
                links,
                uv_map_name="bark_uv",
                pbr_maps=pbr_maps,
                uv_scale=(1.2, 1.2, 1.0),
                tint_color=color,
                x_base=-340,
                y_base=-420,
                tint_strength=0.18,
            )
        else:
            tile_m = 0.72 if mode == "BARK" else (1.8 if mode == "RUIN" else 1.45)
            pbr_col, pbr_rough, pbr_bump, _ = _build_box_pbr_sample(
                nodes,
                links,
                tex_coord.outputs["Object"],
                pbr_maps,
                tile_meters=tile_m,
                tint_color=color,
                fallback_roughness=roughness,
                x_base=-340,
                y_base=-420,
                tint_strength=0.20,
                use_normal_map=False,
                dual_scale=(mode == "ROCK"),
            )

    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (-720, -40)
    mapping.inputs["Scale"].default_value = (8.5, 8.5, 1.1) if mode == "BARK" else (2.4, 2.4, 2.4)
    links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])

    noise = nodes.new("ShaderNodeTexNoise")
    noise.location = (-480, -80)
    if mode == "BARK" and not is_stylized:
        set_enum_safe(noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
        noise.inputs["Scale"].default_value = 3.8
        noise.inputs["Detail"].default_value = 10.0
        noise.inputs["Roughness"].default_value = 0.74
        noise.inputs["Distortion"].default_value = 0.28
    else:
        noise.inputs["Scale"].default_value = 3.2 if not is_stylized else 1.8
        noise.inputs["Detail"].default_value = 8.0 if not is_stylized else 3.0
        noise.inputs["Roughness"].default_value = 0.68 if not is_stylized else 0.42
    links.new(mapping.outputs["Vector"], noise.inputs["Vector"])

    # Horizontal geological strata variation for stratified procedural rocks (rock_stratification > 0.25)
    rock_strata_bump_sock = None
    rock_base_col_sock = pbr_col
    if mode == "ROCK" and rock_stratification > 0.25 and not is_stylized:
        strata_map = nodes.new("ShaderNodeMapping")
        strata_map.location = (-720, -280)
        strata_map.inputs["Scale"].default_value = (0.45, 0.45, 3.6)
        links.new(tex_coord.outputs["Object"], strata_map.inputs["Vector"])

        strata_noise = nodes.new("ShaderNodeTexNoise")
        strata_noise.location = (-500, -280)
        set_enum_safe(strata_noise, "noise_type", ("RIDGED_MULTIFRACTAL", "FBM"))
        strata_noise.inputs["Scale"].default_value = 1.65
        strata_noise.inputs["Detail"].default_value = 6.0
        strata_noise.inputs["Roughness"].default_value = 0.62
        strata_noise.inputs["Distortion"].default_value = 0.18
        links.new(strata_map.outputs["Vector"], strata_noise.inputs["Vector"])
        rock_strata_bump_sock = strata_noise.outputs["Fac"]

        strata_shade = nodes.new("ShaderNodeMapRange")
        strata_shade.location = (-300, -260)
        strata_shade.clamp = True
        strata_shade.inputs["From Min"].default_value = 0.15
        strata_shade.inputs["From Max"].default_value = 0.85
        strata_shade.inputs["To Min"].default_value = 0.68
        strata_shade.inputs["To Max"].default_value = 1.24
        links.new(strata_noise.outputs["Fac"], strata_shade.inputs["Value"])

        strata_mul = nodes.new("ShaderNodeMix")
        strata_mul.data_type = "RGBA"
        strata_mul.blend_type = "MULTIPLY"
        strata_mul.location = (-120, -220)
        get_socket(strata_mul.inputs, "Factor", socket_type="VALUE").default_value = min(0.75, 0.28 + rock_stratification * 0.48)
        if pbr_col is not None:
            links.new(pbr_col, get_socket(strata_mul.inputs, "A", socket_type="RGBA"))
        else:
            get_socket(strata_mul.inputs, "A", socket_type="RGBA").default_value = rgba(color)
        links.new(strata_shade.outputs["Result"], get_socket(strata_mul.inputs, "B", socket_type="RGBA"))
        rock_base_col_sock = get_socket(strata_mul.outputs, "Result", socket_type="RGBA")

    mix_col = nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.location = (40, 140)
    foliage_bump_sock = None
    foliage_rough_sock = None
    foliage_alpha_cutout_sock = None

    if mode == "FOLIAGE":
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-760, 220)
        sep = nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (-520, 220)
        links.new(geom.outputs["Normal"], sep.inputs["Vector"])

        leaf_noise = nodes.new("ShaderNodeTexNoise")
        leaf_noise.location = (-520, 40)
        leaf_noise.inputs["Scale"].default_value = 1.4
        leaf_noise.inputs["Detail"].default_value = 4.0
        links.new(geom.outputs["Position"], leaf_noise.inputs["Vector"])

        sun_grad = nodes.new("ShaderNodeMapRange")
        sun_grad.location = (-260, 220)
        sun_grad.clamp = True
        sun_grad.inputs["From Min"].default_value = -0.35
        sun_grad.inputs["From Max"].default_value = 0.85
        links.new(sep.outputs["Z"], sun_grad.inputs["Value"])

        leaf_mix_fac = nodes.new("ShaderNodeMix")
        leaf_mix_fac.data_type = "FLOAT"
        leaf_mix_fac.location = (-80, 140)
        get_socket(leaf_mix_fac.inputs, "Factor", socket_type="VALUE").default_value = 0.55 if not is_stylized else 0.25
        links.new(sun_grad.outputs["Result"], get_socket(leaf_mix_fac.inputs, "A", socket_type="VALUE"))
        links.new(leaf_noise.outputs["Fac"], get_socket(leaf_mix_fac.inputs, "B", socket_type="VALUE"))

        is_ground_plant = foliage_kind in {"fern", "grass", "herb"}
        dark_mult = 0.46 if (is_ground_plant and not is_stylized) else (0.72 if not is_stylized else 0.65)
        bright_mult = 1.42 if (is_ground_plant and not is_stylized) else (1.48 if not is_stylized else 1.50)
        dark_leaf = tuple(max(0.012, c * dark_mult) for c in color)
        bright_leaf = tuple(min(1.0, c * bright_mult) for c in color)
        get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(dark_leaf)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(bright_leaf)
        links.new(get_socket(leaf_mix_fac.outputs, "Result", socket_type="VALUE"), get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

        # World-space macro meadow variation + darker earthy base thatch on grass (breaks up uniform neon AstroTurf look!)
        if foliage_kind == "grass" and not is_stylized:
            macro_patch = nodes.new("ShaderNodeTexNoise")
            macro_patch.location = (-520, -140)
            macro_patch.inputs["Scale"].default_value = 0.055
            macro_patch.inputs["Detail"].default_value = 4.5
            macro_patch.inputs["Roughness"].default_value = 0.58
            links.new(geom.outputs["Position"], macro_patch.inputs["Vector"])

            patch_map = nodes.new("ShaderNodeMapRange")
            patch_map.location = (-320, -140)
            patch_map.clamp = True
            patch_map.interpolation_type = "SMOOTHSTEP"
            patch_map.inputs["From Min"].default_value = 0.36
            patch_map.inputs["From Max"].default_value = 0.72
            patch_map.inputs["To Min"].default_value = 0.0
            patch_map.inputs["To Max"].default_value = 0.48
            links.new(macro_patch.outputs["Fac"], patch_map.inputs["Value"])

            # Muted olive / pale straw-ochre dry tips (low saturation, never rust-orange!)
            dry_straw = (
                min(0.32, color[0] * 1.45 + 0.04),
                min(0.34, color[1] * 1.15 + 0.04),
                max(0.020, color[2] * 0.72 + 0.015),
            )
            straw_mix = nodes.new("ShaderNodeMix")
            straw_mix.data_type = "RGBA"
            straw_mix.location = (120, 260)
            links.new(patch_map.outputs["Result"], get_socket(straw_mix.inputs, "Factor", socket_type="VALUE"))
            links.new(get_socket(mix_col.outputs, "Result", socket_type="RGBA"), get_socket(straw_mix.inputs, "A", socket_type="RGBA"))
            get_socket(straw_mix.inputs, "B", socket_type="RGBA").default_value = rgba(dry_straw)

            # Vertical blade self-shadowing: darker earthy thatch near ground (Object Z < 0.08) -> sunlit tips
            sep_obj_g = nodes.new("ShaderNodeSeparateXYZ")
            sep_obj_g.location = (-320, -300)
            links.new(tex_coord.outputs["Object"], sep_obj_g.inputs["Vector"])

            thatch_map = nodes.new("ShaderNodeMapRange")
            thatch_map.location = (-120, -300)
            thatch_map.clamp = True
            thatch_map.inputs["From Min"].default_value = -0.05
            thatch_map.inputs["From Max"].default_value = 0.24
            thatch_map.inputs["To Min"].default_value = 0.42
            thatch_map.inputs["To Max"].default_value = 1.0
            links.new(sep_obj_g.outputs["Z"], thatch_map.inputs["Value"])

            thatch_mul = nodes.new("ShaderNodeMix")
            thatch_mul.data_type = "RGBA"
            thatch_mul.blend_type = "MULTIPLY"
            thatch_mul.location = (180, 200)
            get_socket(thatch_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.85
            links.new(get_socket(straw_mix.outputs, "Result", socket_type="RGBA"), get_socket(thatch_mul.inputs, "A", socket_type="RGBA"))
            links.new(thatch_map.outputs["Result"], get_socket(thatch_mul.inputs, "B", socket_type="RGBA"))
            mix_col = thatch_mul

        # Photoreal 768x768 botanical RGBA cutout + paired Non-Color roughness/bump map!
        if not is_stylized:
            bot_col_path, bot_rough_path = ensure_botanical_texture_pair(foliage_kind)
            bot_img = _load_image_cached(bot_col_path, colorspace="sRGB", straight_alpha=True, pack=True)
            bot_rough_img = _load_image_cached(bot_rough_path, colorspace="Non-Color", pack=True)

            if bot_img is not None:
                # Explicit ShaderNodeUVMap("leaf_uv") evaluates cleanly on unrealized Cycles GN instances!
                uv_map = nodes.new("ShaderNodeUVMap")
                uv_map.uv_map = "leaf_uv"
                uv_map.location = (-560, -360)

                bot_tex = nodes.new("ShaderNodeTexImage")
                bot_tex.image = bot_img
                bot_tex.extension = "CLIP"
                bot_tex.location = (-280, -340)
                links.new(uv_map.outputs["UV"], bot_tex.inputs["Vector"])

                # Crisp binary alpha cutout (Alpha > 0.35)
                alpha_cut = nodes.new("ShaderNodeMath")
                alpha_cut.operation = "GREATER_THAN"
                alpha_cut.location = (20, -360)
                alpha_cut.inputs[1].default_value = 0.35
                links.new(bot_tex.outputs["Alpha"], alpha_cut.inputs[0])
                foliage_alpha_cutout_sock = alpha_cut.outputs["Value"]

                if hasattr(mat, "surface_render_method"):
                    set_enum_safe(mat, "surface_render_method", ("DITHERED", "BLENDED"))

                vein_mul = nodes.new("ShaderNodeMix")
                vein_mul.data_type = "RGBA"
                vein_mul.blend_type = "MULTIPLY"
                vein_mul.location = (200, 40)
                get_socket(vein_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.34
                links.new(get_socket(mix_col.outputs, "Result", socket_type="RGBA"), get_socket(vein_mul.inputs, "A", socket_type="RGBA"))
                links.new(bot_tex.outputs["Color"], get_socket(vein_mul.inputs, "B", socket_type="RGBA"))
                mix_col = vein_mul

                if bot_rough_img is not None:
                    r_tex = nodes.new("ShaderNodeTexImage")
                    r_tex.image = bot_rough_img
                    r_tex.extension = "CLIP"
                    r_tex.location = (-280, -620)
                    links.new(uv_map.outputs["UV"], r_tex.inputs["Vector"])

                    leaf_rough_map = nodes.new("ShaderNodeMapRange")
                    leaf_rough_map.location = (40, -600)
                    leaf_rough_map.clamp = True
                    leaf_rough_map.inputs["To Min"].default_value = 0.28
                    leaf_rough_map.inputs["To Max"].default_value = 0.72
                    links.new(r_tex.outputs["Color"], leaf_rough_map.inputs["Value"])
                    foliage_rough_sock = leaf_rough_map.outputs["Result"]
                    foliage_bump_sock = r_tex.outputs["Color"]
                else:
                    foliage_bump_sock = bot_tex.outputs["Color"]

        # Never leave Principled Subsurface Radius at Blender's red-heavy skin default (1.0, 0.2, 0.1)!
        # Photoreal thin leaf cards use Translucent BSDF (Subsurface Weight = 0.0) to prevent red/orange Random Walk SSS spots.
        if "Subsurface Radius" in bsdf.inputs:
            bsdf.inputs["Subsurface Radius"].default_value = (0.35, 0.85, 0.25)
        if "Subsurface Scale" in bsdf.inputs:
            bsdf.inputs["Subsurface Scale"].default_value = 0.006
        if "Subsurface Weight" in bsdf.inputs:
            bsdf.inputs["Subsurface Weight"].default_value = 0.0 if not is_stylized else 0.12

    elif mode == "BARK":
        # Rich weathered wood bark with vertical fissure darkening + biome-matched base weathering (moss/frost/dust)
        sep_obj = nodes.new("ShaderNodeSeparateXYZ")
        sep_obj.location = (-480, 140)
        links.new(tex_coord.outputs["Object"], sep_obj.inputs["Vector"])

        base_weather_str = float(weathering_strength) if weathering_strength is not None else 0.72
        base_moss = nodes.new("ShaderNodeMapRange")
        base_moss.location = (-260, 140)
        base_moss.clamp = True
        base_moss.inputs["From Min"].default_value = -0.1
        base_moss.inputs["From Max"].default_value = 1.35
        base_moss.inputs["To Min"].default_value = base_weather_str
        base_moss.inputs["To Max"].default_value = 0.0
        links.new(sep_obj.outputs["Z"], base_moss.inputs["Value"])

        moss_broken = nodes.new("ShaderNodeMath")
        moss_broken.operation = "MULTIPLY"
        moss_broken.use_clamp = True
        moss_broken.location = (-80, 140)
        links.new(base_moss.outputs["Result"], moss_broken.inputs[0])
        links.new(noise.outputs["Fac"], moss_broken.inputs[1])

        # Deepen bark color into rich weathered wood & darken deep fissures via ridged bark noise
        fissure_shade = nodes.new("ShaderNodeMapRange")
        fissure_shade.location = (-260, -20)
        fissure_shade.clamp = True
        fissure_shade.inputs["From Min"].default_value = 0.18
        fissure_shade.inputs["From Max"].default_value = 0.85
        fissure_shade.inputs["To Min"].default_value = 0.36
        fissure_shade.inputs["To Max"].default_value = 0.82
        links.new(noise.outputs["Fac"], fissure_shade.inputs["Value"])

        bark_dark = nodes.new("ShaderNodeMix")
        bark_dark.data_type = "RGBA"
        bark_dark.blend_type = "MULTIPLY"
        bark_dark.location = (-100, -20)
        get_socket(bark_dark.inputs, "Factor", socket_type="VALUE").default_value = 0.85 if not is_stylized else 0.45
        if pbr_col is not None:
            links.new(pbr_col, get_socket(bark_dark.inputs, "A", socket_type="RGBA"))
        else:
            dark_wood = tuple(min(0.14, max(0.025, c * 0.65)) for c in color)
            get_socket(bark_dark.inputs, "A", socket_type="RGBA").default_value = rgba(dark_wood)
        links.new(fissure_shade.outputs["Result"], get_socket(bark_dark.inputs, "B", socket_type="RGBA"))

        links.new(get_socket(bark_dark.outputs, "Result", socket_type="RGBA"), get_socket(mix_col.inputs, "A", socket_type="RGBA"))
        bark_base_col = weathering_color if weathering_color is not None else (0.032, 0.058, 0.022)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(bark_base_col)
        links.new(moss_broken.outputs["Value"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

    elif mode == "RUIN":
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-720, 220)
        sep_n = nodes.new("ShaderNodeSeparateXYZ")
        sep_n.location = (-480, 260)
        links.new(geom.outputs["Normal"], sep_n.inputs["Vector"])

        sep_obj = nodes.new("ShaderNodeSeparateXYZ")
        sep_obj.location = (-480, 100)
        links.new(tex_coord.outputs["Object"], sep_obj.inputs["Vector"])

        # High-frequency rocky crevice noise breaks up top weathering (moss/sand/frost/ash) cleanly!
        crevice_noise = nodes.new("ShaderNodeTexNoise")
        crevice_noise.location = (-480, -200)
        crevice_noise.inputs["Scale"].default_value = 8.5
        crevice_noise.inputs["Detail"].default_value = 9.0
        crevice_noise.inputs["Roughness"].default_value = 0.75
        links.new(tex_coord.outputs["Object"], crevice_noise.inputs["Vector"])

        ruin_w_str = float(weathering_strength) if weathering_strength is not None else 0.68
        crevice_mask = nodes.new("ShaderNodeMapRange")
        crevice_mask.location = (-260, -200)
        crevice_mask.clamp = True
        crevice_mask.interpolation_type = "SMOOTHSTEP"
        crevice_mask.inputs["From Min"].default_value = 0.42
        crevice_mask.inputs["From Max"].default_value = 0.72
        crevice_mask.inputs["To Min"].default_value = 0.0
        crevice_mask.inputs["To Max"].default_value = ruin_w_str
        links.new(crevice_noise.outputs["Fac"], crevice_mask.inputs["Value"])

        base_moss = nodes.new("ShaderNodeMapRange")
        base_moss.location = (-260, 100)
        base_moss.clamp = True
        base_moss.inputs["From Min"].default_value = 0.15
        base_moss.inputs["From Max"].default_value = 1.65
        base_moss.inputs["To Min"].default_value = 0.72
        base_moss.inputs["To Max"].default_value = 0.0
        links.new(sep_obj.outputs["Z"], base_moss.inputs["Value"])

        top_moss = nodes.new("ShaderNodeMapRange")
        top_moss.location = (-260, 280)
        top_moss.clamp = True
        top_moss.inputs["From Min"].default_value = 0.74
        top_moss.inputs["From Max"].default_value = 0.96
        top_moss.inputs["To Min"].default_value = 0.0
        top_moss.inputs["To Max"].default_value = 0.58
        links.new(sep_n.outputs["Z"], top_moss.inputs["Value"])

        moss_max = nodes.new("ShaderNodeMath")
        moss_max.operation = "MAXIMUM"
        moss_max.use_clamp = True
        moss_max.location = (-80, 200)
        links.new(base_moss.outputs["Result"], moss_max.inputs[0])
        links.new(top_moss.outputs["Result"], moss_max.inputs[1])

        ruin_moss_col_sock = None
        if directional_moss is not None:
            # Directional shaded moss: sunlit faces show clean stone, shade-side faces & cracks hold damp moss
            ruin_dir = build_directional_moss_mask(
                nodes,
                links,
                geom.outputs["Normal"],
                shade_dir=directional_moss["shade_dir"],  # type: ignore[arg-type]
                moisture_bias=float(directional_moss["moisture_bias"]),  # type: ignore[arg-type]
                up_range=(0.60, 0.94),
                x=-1300,
                y=900,
            )
            ruin_gated = nodes.new("ShaderNodeMath")
            ruin_gated.operation = "MULTIPLY"
            ruin_gated.use_clamp = True
            ruin_gated.location = (40, 260)
            links.new(moss_max.outputs["Value"], ruin_gated.inputs[0])
            links.new(ruin_dir["gate"], ruin_gated.inputs[1])

            ruin_dir_max = nodes.new("ShaderNodeMath")
            ruin_dir_max.operation = "MAXIMUM"
            ruin_dir_max.use_clamp = True
            ruin_dir_max.location = (160, 260)
            links.new(ruin_gated.outputs["Value"], ruin_dir_max.inputs[0])
            links.new(ruin_dir["mask"], ruin_dir_max.inputs[1])
            moss_max = ruin_dir_max
            ruin_moss_col_sock = build_crevice_darkened_moss_color(
                nodes,
                links,
                weathering_color if weathering_color is not None else (0.035, 0.062, 0.022),
                ruin_dir["crevice"],
                x=-80,
                y=900,
            )

        moss_broken = nodes.new("ShaderNodeMath")
        moss_broken.operation = "MULTIPLY"
        moss_broken.use_clamp = True
        moss_broken.location = (-80, 20)
        links.new(moss_max.outputs["Value"], moss_broken.inputs[0])
        links.new(crevice_mask.outputs["Result"], moss_broken.inputs[1])

        if pbr_col is not None:
            links.new(pbr_col, get_socket(mix_col.inputs, "A", socket_type="RGBA"))
        else:
            stone_weathered = tuple(max(0.03, c * 0.72) for c in color)
            get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(stone_weathered)
        # Biome-matched weathering accent (olive moss in forests, sand in deserts, frost in snow, ash in calderas)
        ruin_accent_col = weathering_color if weathering_color is not None else (0.035, 0.062, 0.022)
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(ruin_accent_col)
        if ruin_moss_col_sock is not None:
            links.new(ruin_moss_col_sock, get_socket(mix_col.inputs, "B", socket_type="RGBA"))
        links.new(moss_broken.outputs["Value"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

    elif top_accent:
        geom = nodes.new("ShaderNodeNewGeometry")
        geom.location = (-720, 220)
        sep = nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (-480, 220)
        links.new(geom.outputs["Normal"], sep.inputs["Vector"])

        top_map = nodes.new("ShaderNodeMapRange")
        top_map.location = (-260, 220)
        top_map.clamp = True
        # Restrict rock top moss/weathering strictly to flat upward-facing caps (normal.Z > 0.85) so sides stay pure cliff_color!
        top_map.inputs["From Min"].default_value = 0.85 if mode == "ROCK" else 0.60
        top_map.inputs["From Max"].default_value = 0.96 if mode == "ROCK" else 0.90
        links.new(sep.outputs["Z"], top_map.inputs["Value"])

        rock_dir = None
        if directional_moss is not None and mode == "ROCK":
            # Directional shaded moss replaces the flat cap-only mask: caps + shade-side faces, packed into cracks
            rock_dir = build_directional_moss_mask(
                nodes,
                links,
                geom.outputs["Normal"],
                shade_dir=directional_moss["shade_dir"],  # type: ignore[arg-type]
                moisture_bias=float(directional_moss["moisture_bias"]),  # type: ignore[arg-type]
                up_range=(0.55, 0.92),
                x=-1300,
                y=900,
            )

        breakup_sock = noise.outputs["Fac"]
        if rock_dir is not None:
            # Noise only breaks the directional moss up (0.45..1.0) instead of halving it
            mul_n = nodes.new("ShaderNodeMath")
            mul_n.operation = "MULTIPLY_ADD"
            mul_n.use_clamp = True
            mul_n.location = (-300, -80)
            links.new(noise.outputs["Fac"], mul_n.inputs[0])
            mul_n.inputs[1].default_value = 0.55
            mul_n.inputs[2].default_value = 0.45
            breakup_sock = mul_n.outputs["Value"]

        mul = nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.use_clamp = True
        mul.location = (-160, 20)
        links.new(rock_dir["mask"] if rock_dir is not None else top_map.outputs["Result"], mul.inputs[0])
        links.new(breakup_sock, mul.inputs[1])

        top_fac_sock = mul.outputs["Value"]
        if weathering_strength is not None:
            w_scale = nodes.new("ShaderNodeMath")
            w_scale.operation = "MULTIPLY"
            w_scale.use_clamp = True
            w_scale.location = (-40, 20)
            w_scale.inputs[1].default_value = max(0.0, min(1.0, float(weathering_strength)))
            links.new(top_fac_sock, w_scale.inputs[0])
            top_fac_sock = w_scale.outputs["Value"]

        if rock_base_col_sock is not None:
            links.new(rock_base_col_sock, get_socket(mix_col.inputs, "A", socket_type="RGBA"))
        else:
            get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(color)
        raw_top_col = weathering_color if weathering_color is not None else accent_color
        if mode == "ROCK":
            # Keep rock moss/top caps muted and low-saturation (never neon olive-yellow!)
            lum = raw_top_col[0] * 0.2126 + raw_top_col[1] * 0.7152 + raw_top_col[2] * 0.0722
            top_col = tuple(c * 0.58 + lum * 0.42 for c in raw_top_col)
        else:
            top_col = raw_top_col
        get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(top_col)
        if rock_dir is not None:
            dark_moss_sock = build_crevice_darkened_moss_color(nodes, links, top_col, rock_dir["crevice"], x=-80, y=900)
            if dark_moss_sock is not None:
                links.new(dark_moss_sock, get_socket(mix_col.inputs, "B", socket_type="RGBA"))
        links.new(top_fac_sock, get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))
    else:
        if rock_base_col_sock is not None:
            links.new(rock_base_col_sock, get_socket(mix_col.inputs, "A", socket_type="RGBA"))
            links.new(rock_base_col_sock, get_socket(mix_col.inputs, "B", socket_type="RGBA"))
            get_socket(mix_col.inputs, "Factor", socket_type="VALUE").default_value = 0.0
        else:
            dark_col = tuple(max(0.01, c * 0.72) for c in color)
            light_col = tuple(min(1.0, c * 1.18) for c in color)
            get_socket(mix_col.inputs, "A", socket_type="RGBA").default_value = rgba(dark_col)
            get_socket(mix_col.inputs, "B", socket_type="RGBA").default_value = rgba(light_col)
            links.new(noise.outputs["Fac"], get_socket(mix_col.inputs, "Factor", socket_type="VALUE"))

    # Per-instance Hue, Value & Saturation jitter:
    # - Reserve warm orange-red leaf ramps strictly for AUTUMN_LEAF_LITTER or explicitly red-dominant autumn foliage.
    # - Keep non-autumn green canopies tightly within olive / yellow-green / muted ochre (Hue 0.476..0.524).
    is_red_foliage = mode == "FOLIAGE" and color[0] > color[1] * 1.45 and color[0] > color[2] * 1.60
    allow_autumn_ramp = mode == "FOLIAGE" and (is_autumn or is_red_foliage)
    hue_lo = 0.490 if allow_autumn_ramp else (0.476 if mode == "FOLIAGE" else 0.485)
    hue_hi = 0.545 if allow_autumn_ramp else (0.524 if mode == "FOLIAGE" else 0.515)
    hue_map = nodes.new("ShaderNodeMapRange")
    hue_map.location = (-200, 460)
    hue_map.inputs["To Min"].default_value = hue_lo
    hue_map.inputs["To Max"].default_value = hue_hi
    links.new(obj_info.outputs["Random"], hue_map.inputs["Value"])

    val_map = nodes.new("ShaderNodeMapRange")
    val_map.location = (-200, 660)
    val_map.inputs["To Min"].default_value = 0.68 if mode == "FOLIAGE" else 0.80
    val_map.inputs["To Max"].default_value = 1.28 if mode == "FOLIAGE" else 1.18
    links.new(obj_info.outputs["Random"], val_map.inputs["Value"])

    hsv = nodes.new("ShaderNodeHueSaturation")
    hsv.location = (340, 180)
    if mode == "FOLIAGE" and not is_stylized:
        sat_hash = nodes.new("ShaderNodeMath")
        sat_hash.operation = "MULTIPLY"
        sat_hash.location = (-380, 820)
        sat_hash.inputs[1].default_value = 7.31
        links.new(obj_info.outputs["Random"], sat_hash.inputs[0])

        sat_fract = nodes.new("ShaderNodeMath")
        sat_fract.operation = "FRACT"
        sat_fract.location = (-200, 820)
        links.new(sat_hash.outputs["Value"], sat_fract.inputs[0])

        sat_map = nodes.new("ShaderNodeMapRange")
        sat_map.location = (0, 820)
        sat_map.inputs["To Min"].default_value = 0.85 if allow_autumn_ramp else 0.78
        sat_map.inputs["To Max"].default_value = 1.12 if allow_autumn_ramp else 1.05
        links.new(sat_fract.outputs["Value"], sat_map.inputs["Value"])
        links.new(sat_map.outputs["Result"], hsv.inputs["Saturation"])
    else:
        hsv.inputs["Saturation"].default_value = 1.24 if is_stylized else 1.0
    links.new(hue_map.outputs["Result"], hsv.inputs["Hue"])
    links.new(val_map.outputs["Result"], hsv.inputs["Value"])
    links.new(get_socket(mix_col.outputs, "Result", socket_type="RGBA"), hsv.inputs["Color"])

    prop_albedo_out = hsv.outputs["Color"]
    if cool_woodland_rock and mode == "ROCK" and not is_stylized:
        # Ground sunlit woodland boulders & pebbles toward cool damp slate/granite even when PBR maps are warm/bright
        cool_hsv = nodes.new("ShaderNodeHueSaturation")
        cool_hsv.location = (380, 260)
        cool_hsv.inputs["Saturation"].default_value = 0.45
        cool_hsv.inputs["Value"].default_value = 0.72
        links.new(prop_albedo_out, cool_hsv.inputs["Color"])

        slate_mul = nodes.new("ShaderNodeMix")
        slate_mul.data_type = "RGBA"
        slate_mul.blend_type = "MULTIPLY"
        slate_mul.location = (430, 320)
        get_socket(slate_mul.inputs, "Factor", socket_type="VALUE").default_value = 0.38
        links.new(cool_hsv.outputs["Color"], get_socket(slate_mul.inputs, "A", socket_type="RGBA"))
        get_socket(slate_mul.inputs, "B", socket_type="RGBA").default_value = (0.86, 0.90, 0.95, 1.0)
        prop_albedo_out = get_socket(slate_mul.outputs, "Result", socket_type="RGBA")

    if mode in {"RUIN", "ROCK", "BARK"} and not is_stylized:
        ao_prop = nodes.new("ShaderNodeAmbientOcclusion")
        ao_prop.samples = 8
        ao_prop.location = (360, 420)
        ao_prop.inputs["Distance"].default_value = 0.85 if mode == "ROCK" else 0.90
        links.new(prop_albedo_out, ao_prop.inputs["Color"])

        ao_prop_mix = nodes.new("ShaderNodeMix")
        ao_prop_mix.data_type = "RGBA"
        ao_prop_mix.blend_type = "MULTIPLY"
        ao_prop_mix.location = (480, 260)
        get_socket(ao_prop_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.52
        links.new(prop_albedo_out, get_socket(ao_prop_mix.inputs, "A", socket_type="RGBA"))
        links.new(ao_prop.outputs["AO"], get_socket(ao_prop_mix.inputs, "B", socket_type="RGBA"))
        prop_albedo_out = get_socket(ao_prop_mix.outputs, "Result", socket_type="RGBA")

    links.new(prop_albedo_out, bsdf.inputs["Base Color"])

    if mode == "CRYSTAL":
        bsdf.inputs["IOR"].default_value = 1.38
        if "Transmission Weight" in bsdf.inputs and roughness < 0.4:
            bsdf.inputs["Transmission Weight"].default_value = 0.62
        if "Coat Weight" in bsdf.inputs:
            bsdf.inputs["Coat Weight"].default_value = 0.45
        if "Dispersion" in bsdf.inputs:
            bsdf.inputs["Dispersion"].default_value = 0.06

    if "Specular IOR Level" in bsdf.inputs and (specular_ior is not None or mode in {"ROCK", "RUIN", "BARK", "FOLIAGE"}):
        bsdf.inputs["Specular IOR Level"].default_value = (
            float(specular_ior) if specular_ior is not None else (0.25 if mode != "FOLIAGE" else 0.40)
        )

    # Roughness (botanical roughness map > explicit roughness_range / real PBR clamped matte > procedural)
    r_lo = roughness_range[0] if roughness_range is not None else (0.72 if mode in {"BARK", "RUIN", "ROCK"} else max(0.06, roughness - 0.12))
    r_hi = roughness_range[1] if roughness_range is not None else (0.95 if mode in {"BARK", "RUIN", "ROCK"} else min(0.96, roughness + 0.12))

    if foliage_rough_sock is not None:
        links.new(foliage_rough_sock, bsdf.inputs["Roughness"])
    elif pbr_rough is not None:
        if roughness_range is not None or mode in {"BARK", "RUIN", "ROCK"}:
            clamp_r = nodes.new("ShaderNodeMapRange")
            clamp_r.location = (320, -140)
            clamp_r.clamp = True
            clamp_r.inputs["To Min"].default_value = r_lo
            clamp_r.inputs["To Max"].default_value = r_hi
            links.new(pbr_rough, clamp_r.inputs["Value"])
            links.new(clamp_r.outputs["Result"], bsdf.inputs["Roughness"])
        else:
            links.new(pbr_rough, bsdf.inputs["Roughness"])
    else:
        rough_map = nodes.new("ShaderNodeMapRange")
        rough_map.location = (300, -140)
        rough_map.clamp = True
        rough_map.inputs["To Min"].default_value = r_lo
        rough_map.inputs["To Max"].default_value = r_hi
        links.new(noise.outputs["Fac"], rough_map.inputs["Value"])
        links.new(rough_map.outputs["Result"], bsdf.inputs["Roughness"])

    # Layered Normal + Displacement + procedural micro-noise/Voronoi Bump (spline nor_gl on hybrid BARK, canopy_normal on FOLIAGE!)
    rock_micro_height_sock = noise.outputs["Fac"]
    if mode == "ROCK" and not is_stylized:
        rock_vor = nodes.new("ShaderNodeTexVoronoi")
        rock_vor.location = (-200, -560)
        set_enum_safe(rock_vor, "feature", ("F1",))
        rock_vor.inputs["Scale"].default_value = 6.5
        if "Randomness" in rock_vor.inputs:
            rock_vor.inputs["Randomness"].default_value = 0.92
        links.new(mapping.outputs["Vector"], rock_vor.inputs["Vector"])

        rock_grain_mix = nodes.new("ShaderNodeMix")
        rock_grain_mix.data_type = "FLOAT"
        rock_grain_mix.location = (0, -520)
        get_socket(rock_grain_mix.inputs, "Factor", socket_type="VALUE").default_value = 0.42
        links.new(noise.outputs["Fac"], get_socket(rock_grain_mix.inputs, "A", socket_type="VALUE"))
        links.new(rock_vor.outputs["Distance"], get_socket(rock_grain_mix.inputs, "B", socket_type="VALUE"))
        rock_micro_height_sock = get_socket(rock_grain_mix.outputs, "Result", socket_type="VALUE")

    final_normal_sock = None
    if pbr_bump is not None and not is_stylized:
        micro_bump = nodes.new("ShaderNodeBump")
        micro_bump.location = (180, -440)
        micro_bump.inputs["Strength"].default_value = (
            0.48 if (mode == "BARK" and pbr_normal_vec is not None) else (0.56 if mode == "BARK" else (0.44 if mode == "ROCK" else 0.30))
        )
        micro_bump.inputs["Distance"].default_value = 0.06 if mode == "BARK" else 0.045
        links.new(rock_micro_height_sock, micro_bump.inputs["Height"])
        if pbr_normal_vec is not None:
            links.new(pbr_normal_vec, micro_bump.inputs["Normal"])

        bump = nodes.new("ShaderNodeBump")
        bump.location = (380, -340)
        bump.inputs["Strength"].default_value = 0.82 if mode == "BARK" else (0.74 if mode == "ROCK" else 0.64)
        bump.inputs["Distance"].default_value = 0.09 if mode == "BARK" else 0.12
        links.new(pbr_bump, bump.inputs["Height"])
        links.new(micro_bump.outputs["Normal"], bump.inputs["Normal"])
        final_normal_sock = bump.outputs["Normal"]
    else:
        bump_src = foliage_bump_sock if foliage_bump_sock is not None else rock_micro_height_sock
        bump_strength = 0.14 if is_stylized else (0.82 if mode == "BARK" else (0.32 if mode == "FOLIAGE" else (0.68 if mode == "ROCK" else 0.54)))
        bump = nodes.new("ShaderNodeBump")
        bump.location = (380, -340)
        bump.inputs["Strength"].default_value = bump_strength
        bump.inputs["Distance"].default_value = 0.08 if mode == "BARK" else (0.06 if mode == "FOLIAGE" else 0.12)
        links.new(bump_src, bump.inputs["Height"])
        if pbr_normal_vec is not None:
            links.new(pbr_normal_vec, bump.inputs["Normal"])
        final_normal_sock = bump.outputs["Normal"]

    if rock_strata_bump_sock is not None and final_normal_sock is not None:
        strata_bump = nodes.new("ShaderNodeBump")
        strata_bump.location = (520, -340)
        strata_bump.inputs["Strength"].default_value = min(0.65, 0.25 + rock_stratification * 0.42)
        strata_bump.inputs["Distance"].default_value = 0.14
        links.new(rock_strata_bump_sock, strata_bump.inputs["Height"])
        links.new(final_normal_sock, strata_bump.inputs["Normal"])
        final_normal_sock = strata_bump.outputs["Normal"]

    # Canopy Normal Transfer blend on FOLIAGE: mixes 60% outward "canopy_normal" with 40% card vein normal when present!
    if mode == "FOLIAGE" and not is_stylized:
        cn_attr = nodes.new("ShaderNodeAttribute")
        cn_attr.attribute_name = "canopy_normal"
        cn_attr.location = (180, -780)

        cn_len = nodes.new("ShaderNodeVectorMath")
        cn_len.operation = "LENGTH"
        cn_len.location = (360, -860)
        links.new(cn_attr.outputs["Vector"], cn_len.inputs[0])

        cn_has = nodes.new("ShaderNodeMath")
        cn_has.operation = "GREATER_THAN"
        cn_has.location = (520, -860)
        cn_has.inputs[1].default_value = 0.05
        links.new(cn_len.outputs["Value"], cn_has.inputs[0])

        cn_weight = nodes.new("ShaderNodeMath")
        cn_weight.operation = "MULTIPLY"
        cn_weight.location = (680, -860)
        cn_weight.inputs[1].default_value = 0.60
        links.new(cn_has.outputs["Value"], cn_weight.inputs[0])

        cn_mix = nodes.new("ShaderNodeMix")
        cn_mix.data_type = "VECTOR"
        cn_mix.location = (540, -640)
        links.new(cn_weight.outputs["Value"], get_socket(cn_mix.inputs, "Factor", socket_type="VALUE"))
        links.new(final_normal_sock, get_socket(cn_mix.inputs, "A", socket_type="VECTOR"))
        links.new(cn_attr.outputs["Vector"], get_socket(cn_mix.inputs, "B", socket_type="VECTOR"))

        cn_norm = nodes.new("ShaderNodeVectorMath")
        cn_norm.operation = "NORMALIZE"
        cn_norm.location = (740, -640)
        links.new(get_socket(cn_mix.outputs, "Result", socket_type="VECTOR"), cn_norm.inputs[0])
        final_normal_sock = cn_norm.outputs["Vector"]

    links.new(final_normal_sock, bsdf.inputs["Normal"])

    # Photoreal backlit Translucent + crisp Transparent cutout shader for botanical leaf cards!
    # Wire ALL ShaderNodeMixShader inputs strictly by index: inputs[0]=Fac, inputs[1]=Shader1, inputs[2]=Shader2
    if mode == "FOLIAGE" and foliage_alpha_cutout_sock is not None:
        trans_hsv = nodes.new("ShaderNodeHueSaturation")
        trans_hsv.location = (440, -420)
        trans_hsv.inputs["Saturation"].default_value = 0.84 if not allow_autumn_ramp else 0.90
        trans_hsv.inputs["Value"].default_value = 1.05
        links.new(prop_albedo_out, trans_hsv.inputs["Color"])

        trans_col_sock = trans_hsv.outputs["Color"]
        if not allow_autumn_ramp:
            trans_tint = nodes.new("ShaderNodeMix")
            trans_tint.data_type = "RGBA"
            trans_tint.blend_type = "MULTIPLY"
            trans_tint.location = (550, -420)
            get_socket(trans_tint.inputs, "Factor", socket_type="VALUE").default_value = 0.35
            links.new(trans_col_sock, get_socket(trans_tint.inputs, "A", socket_type="RGBA"))
            get_socket(trans_tint.inputs, "B", socket_type="RGBA").default_value = (0.92, 1.0, 0.78, 1.0)
            trans_col_sock = get_socket(trans_tint.outputs, "Result", socket_type="RGBA")

        translucent = nodes.new("ShaderNodeBsdfTranslucent")
        translucent.location = (680, -420)
        links.new(trans_col_sock, translucent.inputs["Color"])
        links.new(final_normal_sock, translucent.inputs["Normal"])

        leaf_mix = nodes.new("ShaderNodeMixShader")
        leaf_mix.location = (900, -140)
        leaf_mix.inputs[0].default_value = 0.22
        links.new(bsdf.outputs["BSDF"], leaf_mix.inputs[1])
        links.new(translucent.outputs["BSDF"], leaf_mix.inputs[2])

        transp = nodes.new("ShaderNodeBsdfTransparent")
        transp.location = (900, 140)

        cutout_mix = nodes.new("ShaderNodeMixShader")
        cutout_mix.location = (1120, 0)
        links.new(foliage_alpha_cutout_sock, cutout_mix.inputs[0])
        links.new(transp.outputs["BSDF"], cutout_mix.inputs[1])
        links.new(leaf_mix.outputs["Shader"], cutout_mix.inputs[2])

        out.location = (1340, 0)
        for lnk in list(out.inputs["Surface"].links):
            links.remove(lnk)
        links.new(cutout_mix.outputs["Shader"], out.inputs["Surface"])

    return mat

def build_shore_rock_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    prefix: str = "AI_Biome_Shore",
) -> bpy.types.Material:
    """Create a biome-matched wet shoreline rock material (preserving sandstone/basalt/granite/chalk hue)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    cliff_c = terrain_mat_spec.cliff_color
    wet_rock = (
        max(0.020, min(0.32, cliff_c[0] * 0.48 + 0.010)),
        max(0.020, min(0.32, cliff_c[1] * 0.48 + 0.010)),
        max(0.022, min(0.34, cliff_c[2] * 0.50 + 0.012)),
    )
    return _make_prop_shader(
        name=f"{prefix}_WetRock",
        color=wet_rock,
        accent_color=wet_rock,
        roughness=0.34 if not is_stylized else 0.55,
        mode="ROCK",
        is_stylized=is_stylized,
        top_accent=False,
        pbr_maps=(pbr.get("rock") or pbr.get("cliff")) if not is_stylized else None,
        roughness_range=(0.24, 0.46) if not is_stylized else (0.45, 0.68),
        specular_ior=0.50 if not is_stylized else 0.30,
    )

def build_twig_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a matte weathered wood/bark material for fallen twigs and dry driftwood/branches."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    weathering = get_biome_weathering_profile(groundcover_style, terrain_mat_spec)
    return _make_prop_shader(
        name=f"{prefix}_TwigWood",
        color=(0.11, 0.08, 0.055),
        accent_color=weathering["bark_base_color"],
        roughness=0.86,
        mode="BARK",
        is_stylized=is_stylized,
        top_accent=False,
        pbr_maps=pbr.get("bark") if not is_stylized else None,
        roughness_range=(0.76, 0.94),
        specular_ior=0.22,
        weathering_color=weathering["bark_base_color"],
        weathering_strength=weathering["bark_base_strength"] * 0.6,
    )

def build_dry_stone_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a matte biome-matched dry stone material (mossy in forests, frosted in snow, clean rock in desert/volcanic)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    pbr = downloaded_pbr or {}
    weathering = get_biome_weathering_profile(groundcover_style, terrain_mat_spec)
    stone_col, cool_rock = _cool_woodland_rock_color(terrain_mat_spec.cliff_color, groundcover_style)
    return _make_prop_shader(
        name=f"{prefix}_DryWoodlandStone",
        color=stone_col,
        accent_color=weathering["stone_top_color"],
        roughness=0.86,
        mode="ROCK",
        is_stylized=is_stylized,
        top_accent=bool(weathering["stone_top_accent"]),
        pbr_maps=(pbr.get("rock") or pbr.get("cliff")) if not is_stylized else None,
        roughness_range=(0.76, 0.95),
        specular_ior=0.24,
        cool_woodland_rock=cool_rock,
    )

def build_grass_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a rich chlorophyll woodland grass / sedge blade cutout material (low specular glare)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    low_c = terrain_mat_spec.lowland_color
    grass_col = (
        max(0.032, min(0.18, low_c[0] * 0.72 + 0.022)),
        max(0.085, min(0.28, low_c[1] * 1.25 + 0.055)),
        max(0.012, min(0.075, low_c[2] * 0.58 + 0.008)),
    )
    return _make_prop_shader(
        name=f"{prefix}_WoodlandGrass",
        color=grass_col,
        accent_color=(0.14, 0.24, 0.04),
        roughness=0.68,
        mode="FOLIAGE",
        is_stylized=is_stylized,
        foliage_kind="grass",
        specular_ior=0.22,
    )

def build_herb_material(
    terrain_mat_spec: TerrainMaterialSpec,
    style_mode: str = "PHOTOREAL",
    prefix: str = "AI_Biome_GC",
) -> bpy.types.Material:
    """Create a deep saturated broadleaf woodland herb / clover groundcover material (low specular glare)."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    low_c = terrain_mat_spec.lowland_color
    herb_col = (
        max(0.022, min(0.14, low_c[0] * 0.62 + 0.016)),
        max(0.078, min(0.26, low_c[1] * 1.32 + 0.052)),
        max(0.014, min(0.082, low_c[2] * 0.62 + 0.009)),
    )
    return _make_prop_shader(
        name=f"{prefix}_WoodlandHerb",
        color=herb_col,
        accent_color=terrain_mat_spec.midland_color,
        roughness=0.66,
        mode="FOLIAGE",
        is_stylized=is_stylized,
        foliage_kind="herb",
        specular_ior=0.22,
    )

def build_groundcover_materials(
    terrain_mat_spec: TerrainMaterialSpec,
    groundcover_style: str = "FOREST_MOSS_FERNS",
    prop_layers: list[PropLayerSpec] | None = None,
    style_mode: str = "PHOTOREAL",
    downloaded_pbr: dict[str, dict[str, Path]] | None = None,
    prefix: str = "AI_Biome_GC",
) -> tuple[bpy.types.Material, bpy.types.Material]:
    """Create biome-adaptive Tier 4 groundcover materials matching groundcover_style."""
    is_stylized = (style_mode or "PHOTOREAL").upper() == "STYLIZED"
    style_key = (groundcover_style or "FOREST_MOSS_FERNS").strip().upper()
    pbr = downloaded_pbr or {}
    low_c = terrain_mat_spec.lowland_color

    # Rich deep chlorophyll woodland green (never washes out to chalky grey-green under direct sun!)
    lush_green = (
        max(0.020, min(0.14, low_c[0] * 0.58 + 0.014)),
        max(0.072, min(0.25, low_c[1] * 1.30 + 0.048)),
        max(0.012, min(0.075, low_c[2] * 0.55 + 0.008)),
    )

    if style_key == "AUTUMN_LEAF_LITTER":
        # Inherit autumn canopy tone but mute to earthier russet/ochre (~0.65 value) so dead floor litter contrasts with sunlit trees
        raw_leaf = (0.48, 0.14, 0.025)
        for lyr in prop_layers or []:
            if lyr.archetype == "BROADLEAF_TREE":
                raw_leaf = lyr.secondary_color
                break
        russet = (0.24, 0.11, 0.035)
        leaf_col = tuple(
            max(0.02, min(0.45, (c * 0.65) * 0.68 + r * 0.32))
            for c, r in zip(raw_leaf, russet)
        )
        primary_mat = _make_prop_shader(
            name=f"{prefix}_AutumnLitter",
            color=leaf_col,
            accent_color=(0.30, 0.14, 0.032),
            roughness=0.74,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="broadleaf",
            specular_ior=0.22,
            is_autumn=True,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_ForestFern",
            color=lush_green,
            accent_color=terrain_mat_spec.midland_color,
            roughness=0.70,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="fern",
            specular_ior=0.22,
        )
        return primary_mat, secondary_mat

    if style_key == "MEADOW_GRASS":
        meadow_col = (
            max(0.038, min(0.22, low_c[0] * 0.82 + 0.028)),
            max(0.095, min(0.32, low_c[1] * 1.35 + 0.062)),
            max(0.015, min(0.09, low_c[2] * 0.62 + 0.010)),
        )
        primary_mat = _make_prop_shader(
            name=f"{prefix}_MeadowGrass",
            color=meadow_col,
            accent_color=(0.18, 0.28, 0.05),
            roughness=0.68,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="grass",
            specular_ior=0.22,
        )
        field_stone_col, cool_field_rock = _cool_woodland_rock_color(terrain_mat_spec.cliff_color, style_key)
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_FieldStone",
            color=field_stone_col,
            accent_color=meadow_col,
            roughness=0.86,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
            pbr_maps=(pbr.get("rock") or pbr.get("cliff")) if not is_stylized else None,
            cool_woodland_rock=cool_field_rock,
        )
        return primary_mat, secondary_mat

    if style_key == "ARID_SCRUB_PEBBLES":
        scrub_col = (0.24, 0.23, 0.13)
        primary_mat = _make_prop_shader(
            name=f"{prefix}_AridScree",
            color=terrain_mat_spec.midland_color,
            accent_color=terrain_mat_spec.cliff_color,
            roughness=0.88,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
            pbr_maps=(pbr.get("rock") or pbr.get("cliff")) if not is_stylized else None,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_AridScrub",
            color=scrub_col,
            accent_color=terrain_mat_spec.lowland_color,
            roughness=0.82,
            mode="FOLIAGE",
            is_stylized=is_stylized,
            foliage_kind="grass",
        )
        return primary_mat, secondary_mat

    if style_key == "SNOW_ICE_SHARDS":
        primary_mat = _make_prop_shader(
            name=f"{prefix}_IceShards",
            color=(0.74, 0.84, 0.94),
            accent_color=(0.88, 0.92, 0.98),
            roughness=0.18,
            mode="CRYSTAL",
            is_stylized=is_stylized,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_FrostScree",
            color=terrain_mat_spec.cliff_color,
            accent_color=terrain_mat_spec.peak_color,
            roughness=0.78,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=True,
        )
        return primary_mat, secondary_mat

    if style_key == "VOLCANIC_RUBBLE":
        volc_col = (0.045, 0.045, 0.05)
        primary_mat = _make_prop_shader(
            name=f"{prefix}_BasaltRubble",
            color=volc_col,
            accent_color=(0.10, 0.09, 0.09),
            roughness=0.82,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
            pbr_maps=pbr.get("cliff") if not is_stylized else None,
        )
        secondary_mat = _make_prop_shader(
            name=f"{prefix}_AshScree",
            color=(0.08, 0.075, 0.075),
            accent_color=volc_col,
            roughness=0.90,
            mode="ROCK",
            is_stylized=is_stylized,
            top_accent=False,
        )
        return primary_mat, secondary_mat

    # Default: FOREST_MOSS_FERNS
    grass_mat = _make_prop_shader(
        name=f"{prefix}_ForestFern",
        color=lush_green,
        accent_color=terrain_mat_spec.midland_color,
        roughness=0.70,
        mode="FOLIAGE",
        is_stylized=is_stylized,
        foliage_kind="fern",
        specular_ior=0.22,
    )
    wood_stone_col, cool_wood_rock = _cool_woodland_rock_color(terrain_mat_spec.cliff_color, style_key)
    stone_mat = _make_prop_shader(
        name=f"{prefix}_WoodlandStone",
        color=wood_stone_col,
        accent_color=lush_green,
        roughness=0.86,
        mode="ROCK",
        is_stylized=is_stylized,
        top_accent=True,
        pbr_maps=pbr.get("cliff") if not is_stylized else None,
        cool_woodland_rock=cool_wood_rock,
    )
    return grass_mat, stone_mat

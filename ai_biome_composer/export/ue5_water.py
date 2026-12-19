"""Lake, river and sea water for Unreal, using the engine's Single Layer Water shading model.

Loaded by ``ue5_import.py`` from the same folder. The colour comes from how light is absorbed and scattered
over the real depth of the water, so shallows are clear and deep water goes dark; reflections are the
engine's own. Waves are three drifting layers of one tiling normal map.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
# Levels made before per-biome materials still use the old translucent "M_AIBiome_Water"; it is left alone.
MATERIAL_NAME = "M_AIBiome_LakeWater"
TEXTURE_NAME = "T_AIBiome_WaterWaves_N"
TEXTURE_FILE = "water_waves_normal.png"
GRAPH_VERSION = "5"
VERSION_TAG = "AIBiomeWaterGraph"
DEFAULT_FLOW_SPEED_CM_S = 22.0
DEFAULT_FOAM_STRENGTH = 0.28
DEFAULT_FOAM_DEPTH_CM = 24.0
DEFAULT_ROCK_FOAM_RADIUS_CM = 85.0

# Light lost per cm of clear lake water (red goes first). "Opacity" scales it: higher is murkier.
ABSORPTION_PER_CM = (0.0052, 0.0016, 0.0012)
# "Water Color" is a dark surface colour; this turns it into light scattered back per cm.
SCATTER_PER_CM = 0.007
# (tile size cm, drift cm/s along x, along y, strength)
WAVE_LAYERS = ((560.0, 9.0, 4.0, 0.45), (1430.0, -12.0, 15.0, 0.8), (4700.0, 22.0, -13.0, 0.6))
FAR_ROUGHNESS = 0.16
FAR_DISTANCE_CM = 14000.0


def _import_waves(unreal: Any, source: Path) -> Any:
    path = f"{CONTENT_ROOT}/{TEXTURE_NAME}"
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(path):
        return eal.load_asset(path)
    if not source.is_file():
        raise RuntimeError(f"{source.name} is missing next to ue5_water.py. Re-export the pack.")
    task = unreal.AssetImportTask()
    for key, value in {"filename": str(source), "destination_path": CONTENT_ROOT, "destination_name": TEXTURE_NAME,
                       "automated": True, "replace_existing": True, "save": False}.items():
        task.set_editor_property(key, value)
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    tex = eal.load_asset(path)
    if tex is None:
        raise RuntimeError("Unreal could not import the water wave texture.")
    tex.set_editor_property("srgb", False)
    tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_NORMALMAP)
    eal.save_loaded_asset(tex, False)
    return tex


def build_material(unreal: Any, source_dir: Path, *, force: bool = False) -> Any:
    """Create the shared water master, or rebuild it when this file's graph changed."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    path = f"{CONTENT_ROOT}/{MATERIAL_NAME}"
    waves = _import_waves(unreal, Path(source_dir) / TEXTURE_FILE)
    if eal.does_asset_exist(path):
        mat = eal.load_asset(path)
        if not force and eal.get_metadata_tag(mat, VERSION_TAG) == GRAPH_VERSION:
            return mat
        mel.delete_all_material_expressions(mat)
    else:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            MATERIAL_NAME, CONTENT_ROOT, unreal.Material, unreal.MaterialFactoryNew())
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SINGLE_LAYER_WATER)

    def node(cls: str, x: int, y: int, **props: Any) -> Any:
        expr = mel.create_material_expression(mat, getattr(unreal, "MaterialExpression" + cls), x, y)
        for key, value in props.items():
            expr.set_editor_property(key, value)
        return expr

    def link(src: Any, dst: Any, pin: str, out: str = "") -> None:
        if not mel.connect_material_expressions(src, out, dst, pin):
            raise RuntimeError(f"Water material: could not connect {src.get_name()} -> {dst.get_name()}.{pin}")

    def op(cls: str, x: int, y: int, a: Any, b: Any) -> Any:
        expr = node(cls, x, y)
        link(a, expr, "A")
        link(b, expr, "B")
        return expr

    def const(value: float, x: int, y: int) -> Any:
        return node("Constant", x, y, r=float(value))

    def const3(rgb: tuple[float, float, float], x: int, y: int) -> Any:
        return node("Constant3Vector", x, y, constant=unreal.LinearColor(*rgb, 0.0))

    def output(src: Any, prop: str) -> None:
        if not mel.connect_material_property(src, "", getattr(unreal.MaterialProperty, prop)):
            raise RuntimeError(f"Water material: could not connect {prop}")

    color = node("VectorParameter", -900, -700, parameter_name="Water Color",
                 default_value=unreal.LinearColor(0.006, 0.026, 0.030, 1.0))
    murk = node("ScalarParameter", -900, -450, parameter_name="Opacity", default_value=0.92)
    rough = node("ScalarParameter", -900, -100, parameter_name="Roughness", default_value=0.07)
    ripple = node("ScalarParameter", -900, 100, parameter_name="RippleStrength", default_value=0.14)
    flow_x = node("ScalarParameter", -2250, 120, parameter_name="FlowDirX", default_value=0.0)
    flow_y = node("ScalarParameter", -2250, 200, parameter_name="FlowDirY", default_value=1.0)
    flow_speed = node("ScalarParameter", -2100, 240, parameter_name="FlowSpeed", default_value=DEFAULT_FLOW_SPEED_CM_S)
    foam_strength = node("ScalarParameter", -900, -200, parameter_name="FoamStrength", default_value=DEFAULT_FOAM_STRENGTH)
    foam_depth = node("ScalarParameter", -1250, -160, parameter_name="FoamDepthCm", default_value=DEFAULT_FOAM_DEPTH_CM)
    foam_radius = node("ScalarParameter", -1250, -80, parameter_name="FoamRadiusCm", default_value=DEFAULT_ROCK_FOAM_RADIUS_CM)

    # Volume: what the water does to light on the way to the bottom and back.
    # Scale both coefficients together so deeper water hides lakebed seams without
    # changing its colour balance or the user's opacity control.
    optical = node("ScalarParameter", -1200, -550, parameter_name="OpticalDensity", default_value=1.0)
    volume = node("SingleLayerWaterMaterialOutput", 0, -600)
    link(op("Multiply", -500, -700, color, op("Multiply", -720, -600, optical, const(SCATTER_PER_CM, -950, -600))), volume, "ScatteringCoefficients")
    link(op("Multiply", -500, -450, const3(ABSORPTION_PER_CM, -700, -500), op("Multiply", -700, -380, optical, murk)), volume, "AbsorptionCoefficients")
    link(const(0.0, -300, -350), volume, "PhaseG")

    # Waves: downstream flow offset + three world-space ripple layers drifting across each other.
    world = node("WorldPosition", -2300, 340)
    flat = node("ComponentMask", -2100, 340, r=True, g=True, b=False, a=False)
    link(world, flat, "")
    flow_vec = node("AppendVector", -2080, 150)
    link(flow_x, flow_vec, "A")
    link(flow_y, flow_vec, "B")
    flow_disp = op("Multiply", -1850, 160, op("Multiply", -1960, 160, flow_vec, flow_speed), node("Time", -2020, 260))
    total = None
    foam_sample = None
    for i, (tile, vx, vy, weight) in enumerate(WAVE_LAYERS):
        y = 320 + i * 260
        moved = op("Subtract", -1820, y, flat, flow_disp)
        uv = op("Divide", -1680, y, moved, const(tile, -1820, y + 80))
        pan = node("Panner", -1530, y, speed_x=vx / tile, speed_y=vy / tile)
        link(uv, pan, "Coordinate")
        sample = node("TextureSample", -1350, y, texture=waves,
                      sampler_type=unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
        link(pan, sample, "UVs")
        if foam_sample is None:
            foam_sample = sample
        xy = node("ComponentMask", -1100, y, r=True, g=True, b=False, a=False)
        link(sample, xy, "", "RGB")
        layer = op("Multiply", -950, y, xy, const(weight, -1050, y + 80))
        total = layer if total is None else op("Add", -800, y, total, layer)
    # RippleStrength 0.14 (the old default) is a light breeze.
    slope = op("Multiply", -600, 300, total, op("Multiply", -700, 200, ripple, const(2.0, -850, 220)))
    normal = node("AppendVector", -450, 300)
    link(slope, normal, "A")
    link(const(1.0, -600, 420), normal, "B")
    unit = node("Normalize", -300, 300)
    link(normal, unit, "VectorInput")

    # Subtle depth-based shoreline foam broken up by the drifting wave normal pattern.
    depth_diff = op("Subtract", -1150, -280, node("SceneDepthWithoutWater", -1350, -320), node("PixelDepth", -1350, -240))
    depth_norm = op("Divide", -980, -280, op("Max", -1050, -280, depth_diff, const(0.0, -1180, -200)),
                    op("Max", -1180, -160, foam_depth, const(1.0, -1300, -120)))
    depth_sat = node("Saturate", -860, -280)
    link(depth_norm, depth_sat, "")
    shallow_lin = op("Subtract", -740, -280, const(1.0, -860, -340), depth_sat)
    shallow = op("Multiply", -640, -280, shallow_lin, shallow_lin)
    combined_foam_shape = shallow
    if hasattr(unreal, "MaterialExpressionDistanceToNearestSurface"):
        try:
            df_dist = node("DistanceToNearestSurface", -1350, -40)
            df_norm = op("Divide", -1050, -40, op("Max", -1150, -40, df_dist, const(0.0, -1250, 0)),
                         op("Max", -1150, 20, foam_radius, const(1.0, -1300, 40)))
            df_sat = node("Saturate", -920, -40)
            link(df_norm, df_sat, "")
            df_lin = op("Subtract", -800, -40, const(1.0, -920, -80), df_sat)
            df_collar = op("Multiply", -700, -40, df_lin, df_lin)
            combined_foam_shape = op("Max", -580, -180, shallow, df_collar)
        except Exception:
            combined_foam_shape = shallow
    foam_chan = node("ComponentMask", -1100, 120, r=True, g=False, b=False, a=False)
    link(foam_sample, foam_chan, "", "RGB")
    foam_breakup = op("Add", -860, 120, const(0.35, -1000, 80),
                      op("Multiply", -1000, 160, foam_chan, const(0.95, -1140, 180)))
    foam_sat_str = node("Saturate", -820, -200)
    link(foam_strength, foam_sat_str, "")
    foam_raw = op("Multiply", -540, -260, combined_foam_shape, op("Multiply", -700, -200, foam_sat_str, foam_breakup))
    foam_mask = node("Saturate", -450, -260)
    link(foam_raw, foam_mask, "")

    # Far away the waves are smaller than a pixel: they read as a softer reflection, not as sparkle.
    far = node("Saturate", -600, 0)
    link(op("Divide", -750, 0, node("PixelDepth", -900, 20), const(FAR_DISTANCE_CM, -900, 60)), far, "")
    blend = node("LinearInterpolate", -450, -100)
    link(rough, blend, "A")
    link(const(FAR_ROUGHNESS, -600, -50), blend, "B")
    link(far, blend, "Alpha")

    foam_rough = node("LinearInterpolate", -300, -80)
    link(blend, foam_rough, "A")
    link(const(0.35, -450, -20), foam_rough, "B")
    link(foam_mask, foam_rough, "Alpha")

    output(op("Multiply", -300, -250, const3((0.82, 0.88, 0.92), -450, -280), foam_mask), "MP_BASE_COLOR")
    output(const(0.255, -300, -180), "MP_SPECULAR")  # 2% reflectance head-on, as real water
    output(foam_rough, "MP_ROUGHNESS")
    output(unit, "MP_NORMAL")
    output(foam_mask, "MP_OPACITY")  # in this shading model: how much foam/solid sits on top
    output(const(1.33, -300, 180), "MP_REFRACTION")

    mel.recompile_material(mat)
    eal.set_metadata_tag(mat, VERSION_TAG, GRAPH_VERSION)
    eal.save_loaded_asset(mat, False)
    return mat


def _build_solid(unreal: Any, kind: str) -> Any:
    """Lava (dark crust over glowing cracks) or ice (pale, scuffed, slightly glossy)."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    name = f"M_AIBiome_{kind.title()}"
    path = f"{CONTENT_ROOT}/{name}"
    if eal.does_asset_exist(path):
        mat = eal.load_asset(path)
        if eal.get_metadata_tag(mat, VERSION_TAG) == GRAPH_VERSION:
            return mat
        mel.delete_all_material_expressions(mat)
    else:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, CONTENT_ROOT, unreal.Material, unreal.MaterialFactoryNew())

    def node(cls: str, x: int, y: int, **props: Any) -> Any:
        expr = mel.create_material_expression(mat, getattr(unreal, "MaterialExpression" + cls), x, y)
        for key, value in props.items():
            expr.set_editor_property(key, value)
        return expr

    def op(cls: str, x: int, y: int, **pins: Any) -> Any:
        expr = node(cls, x, y)
        for pin, src in pins.items():
            if not mel.connect_material_expressions(src, "", expr, pin):
                raise RuntimeError(f"{name}: could not connect {pin}")
        return expr

    lava = kind == "LAVA"
    color = node("VectorParameter", -900, -300, parameter_name="Water Color",
                 default_value=unreal.LinearColor(*((1.0, 0.22, 0.03) if lava else (0.62, 0.75, 0.82)), 1.0))
    rough = node("ScalarParameter", -900, 200, parameter_name="Roughness", default_value=0.85 if lava else 0.22)
    noise = node("Noise", -900, 0, scale=0.0035 if lava else 0.002, levels=5, output_min=0.0, output_max=1.0,
                 turbulence=True, noise_function=unreal.NoiseFunction.NOISEFUNCTION_GRADIENT_ALU)
    if lava:
        # Turbulence is near zero along thin lines: those are the cracks.
        crack = op("Saturate", -450, 0, Input=op("OneMinus", -600, 0, Input=op(
            "Multiply", -700, 0, A=noise, B=node("Constant", -900, 120, r=3.2))))
        hot = op("Multiply", -300, 0, A=crack, B=op("Multiply", -400, 80, A=crack, B=crack))
        glow = op("Multiply", -100, -100, A=op("Multiply", -200, -200, A=color, B=hot),
                  B=node("ScalarParameter", -400, 200, parameter_name="Glow", default_value=14.0))
        mel.connect_material_property(glow, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
        base = node("Constant3Vector", -300, -350, constant=unreal.LinearColor(0.018, 0.014, 0.013, 0.0))
    else:
        base = op("Multiply", -300, -300, A=color, B=op(
            "LinearInterpolate", -500, -100, A=node("Constant", -700, -120, r=0.62),
            B=node("Constant", -700, -60, r=1.05), Alpha=noise))
    mel.connect_material_property(base, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.recompile_material(mat)
    eal.set_metadata_tag(mat, VERSION_TAG, GRAPH_VERSION)
    eal.save_loaded_asset(mat, False)
    return mat


def material_for(unreal: Any, source_dir: Path, water_type: str) -> Any:
    return _build_solid(unreal, water_type) if water_type in {"LAVA", "ICE"} else build_material(unreal, source_dir)

"""Blend rocks into the ground they sit on: the ground's own texture fades up the base of each rock.

The material knows where the ground is from a height texture of the terrain, refreshed with every scatter.
"""

from __future__ import annotations

import struct
import sys
import zlib
from array import array
from pathlib import Path
from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
MATERIAL_NAME = "M_AIBiome_GroundedRock"
GRAPH_VERSION = "6"
REFERENCE_ROCK_NAME = "M_AIBiome_GroundedRock_Phase4D"
REFERENCE_ROCK_VERSION = "3"   # 3: same graph as 2, rebuilds assets overwritten by early 4E builds
STREAM_ROCK_NAME = "M_AIBiome_GroundedRock_Phase4E"
STREAM_ROCK_VERSION = "1"
MOSS_TINT = (0.43, 0.68, 0.26)
VERSION_TAG = "AIBiomeRockGraph"
# Texture parameters of the Megascans/Fab materials -> ours.
ROCK_TEXTURES = {"BaseColorTexture": "Rock_BaseColor", "NormalTexture": "Rock_Normal",
                 "MetallicRoughnessTexture": "Rock_ORM"}


def height_png(values: Any, width: int, height: int) -> tuple[bytes, float, float]:
    """(16-bit grey PNG, lowest, range) of a height grid."""
    low, high = min(values), max(values)
    span = max(high - low, 1.0)
    grid = array("H", (int((v - low) / span * 65535.0 + 0.5) for v in values))
    if sys.byteorder == "little":
        grid.byteswap()
    raw, stride = grid.tobytes(), width * 2
    rows = b"".join(b"\x00" + raw[r * stride:(r + 1) * stride] for r in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 16, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 3)) + chunk(b"IEND", b"")), low, span


def blend_height_cm(tall_cm: float) -> float:
    """How far the ground creeps up a rock: a few cm on a pebble, a hand's width on a boulder, half a metre on a cliff."""
    return max(min(8.0, 0.25 * tall_cm), min(50.0, 0.16 * tall_cm), 1.0)


# ---- Unreal side ----

def _build_graph(unreal: Any, mat_mod: Any, mat: Any, height_tex: Any, *, stream=False, reference=False) -> None:
    defaults = mat_mod.ensure_default_textures(unreal)
    g = mat_mod._Graph(unreal, mat, defaults)

    def scalar(name: str, default: float) -> Any:
        return (g.node("MaterialExpressionScalarParameter", 0, parameter_name=name, default_value=float(default)), "")

    def vector(name: str, rgb: tuple[float, float, float]) -> Any:
        return (g.node("MaterialExpressionVectorParameter", 0, parameter_name=name,
                       default_value=unreal.LinearColor(*rgb, 1.0)), "RGB")

    def rock(name: str, like: str, **extra: Any) -> Any:
        slot = g.params[like]["slot"]
        return g.node("MaterialExpressionTextureSampleParameter2D", 4, parameter_name=name, texture=defaults[slot], **extra,
                      sampler_type=getattr(unreal.MaterialSamplerType, mat_mod.SAMPLER_TYPES[slot]),
                      sampler_source=unreal.SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS)

    world = g.node("MaterialExpressionWorldPosition", 0)
    xy, xyz = (world, "XY"), (world, "XYZ")

    # Height of this pixel above the terrain directly below it.
    uv = g.sat(g.div(g.sub(xy, g.mask(vector("HeightOrigin", (0.0, 0.0, 0.0)), "rg", 1), 2),
                     g.mask(vector("HeightExtent", (1.0, 1.0, 0.0)), "rg", 1), 3), 4)
    span, texel = scalar("HeightSpan", 1.0), scalar("HeightTexel", 0.001)

    def height(at: Any) -> Any:
        default_height = defaults.get("height") or height_tex
        if default_height is None:
            raise RuntimeError("M_AIBiome_GroundedRock requires a valid default GroundHeight texture.")
        sample = g.node("MaterialExpressionTextureSampleParameter2D", 5, parameter_name="GroundHeight", texture=default_height,
                        sampler_type=unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_GRAYSCALE,
                        sampler_source=unreal.SamplerSourceMode.SSM_CLAMP_WORLD_GROUP_SETTINGS)
        g.link(at, sample, "UVs", 4)
        return g.mul((sample, "R"), span, 6)

    here = height(uv)
    ground_z = g.add(scalar("HeightLow", 0.0), here, 7)
    # The ground's own slope. Blended parts are lit with it: a low sun hits a rock's side far harder than flat
    # sand, and the same sand texture would otherwise look bleached on the rock.
    step = scalar("HeightStep", 100.0)
    slopes = [g.div(g.sub(here, height(g.add(uv, g.mul(texel, (g.node("MaterialExpressionConstant2Vector", 1, r=axis[0], g=axis[1]), ""), 2), 3)), 7),
                    step, 8) for axis in ((1.0, 0.0), (0.0, 1.0))]
    across = g.op("MaterialExpressionAppendVector", 9, {"A": slopes[0], "B": slopes[1]})
    ground_normal = g.op("MaterialExpressionNormalize", 11, {
        "VectorInput": g.op("MaterialExpressionAppendVector", 10, {"A": across, "B": 1.0})})
    ground_normal = g.op("MaterialExpressionTransform", 12, {"Input": ground_normal},
                         transform_source_type=unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_WORLD,
                         transform_type=unreal.MaterialVectorCoordTransform.TRANSFORM_TANGENT)
    above = g.sub(g.mask((world, ""), "b", 1), ground_z, 8)
    ragged = g.sub(g.noise(xyz, 0.03, 4, 1), 0.5, 2)
    reach = scalar("BlendHeight", 25.0)
    base = g.sat(g.sub(1.0, g.div(g.add(above, g.mul(ragged, g.mul(reach, 1.5, 2), 3), 9), reach, 10), 11), 12)
    # A little of the ground also settles on top, where the rock faces up.
    face = (g.node("MaterialExpressionVertexNormalWS", 0), "")
    up = g.mask(face, "b", 1)
    dust = g.mul(g.mul(g.sat(g.mul(g.sub(up, 0.72, 2), 4.0, 3), 4), g.sat(g.add(g.mul(ragged, 3.0, 3), 0.5, 4), 5), 6),
                 scalar("Dust", 0.2), 7)
    # The soil samples use world XY. Keep the scan's own UVs and normals on
    # vertical faces and undersides, fading in soil from normal Z 0.30 to 0.70.
    slope_mask = g.sat(g.mul(g.sub(up, 0.30, 2), 2.5, 3), 4)
    cover = g.max(g.mul(base, slope_mask, 13), dust, 13)

    f = mat_mod.ground_fields(g, world)
    layer = mat_mod.flat_layer(g, f, "Ground", mid=True, height=False)
    ground = mat_mod.covered(g, {**f, "up": g.pin(1.0, 1)}, g.mul(layer["bc"], mat_mod.tone(g, f, 6), 10), 11)

    # Pull the scan's overall colour toward the ground's, so tan rock does not glow on black ash. The smallest mips
    # are each texture's average colour.
    average = {"mip_value_mode": unreal.TextureMipValueMode.TMVM_MIP_LEVEL, "const_mip_value": 11}
    ground_avg = g.mul((rock("Ground_BaseColor", "Ground_BaseColor", **average), "RGB"), mat_mod.tinted(g, "Ground"), 9)
    rock_avg = g.max((rock("Rock_BaseColor", "Ground_BaseColor", **average), "RGB"), 0.02, 9)
    shift = g.clamp(g.div(ground_avg, rock_avg, 10), 0.2, 1.5, 11)
    match = g.lerp(1.0, shift, scalar("GroundMatch", 0.5), 13)

    color, normal, orm = rock("Rock_BaseColor", "Ground_BaseColor"), rock("Rock_Normal", "Ground_Normal"), \
        rock("Rock_ORM", "Ground_ORM")
    scan_bc, scan_r = g.mul((color, "RGB"), match, 13), (orm, "G")
    if reference:
        # The reference sun's rays travel at yaw 125 degrees. The sheltered
        # face points along those rays. Keep the contact soil and normals intact.
        shade = g.sat(g.dot(face, vector("ShadeDirection", (-0.574, 0.819, 0.0)), 2), 3)
        exposure = g.sat(g.add(g.sat(up, 2), g.mul(shade, 0.90, 4), 5), 6)
        moisture = (g.texture("Mask_Moisture", uv, 5, clamp=True), "R")
        patch = g.add(f["patch"], g.mul(ragged, 1.25, 4), 5)
        patch = g.sat(g.mul(g.sub(patch, 0.18, 6), 1.95, 7), 8)
        moss = g.mul(g.mul(patch, exposure, 9), g.lerp(0.72, 1.0, moisture, 6), 10)
        patina = g.mul(g.dot(scan_bc, g.const3(mat_mod.LUMA, 1), 14), g.const3(MOSS_TINT, 1), 15)
        scan_bc = g.lerp(scan_bc, patina, moss, 16)
        scan_r = g.sat(g.sub(scan_r, g.mul(0.17, moss, 11), 12), 13)
    rock_bc = g.lerp(scan_bc, ground, cover, 14)
    rock_r = g.lerp(scan_r, g.max(layer["r"], 0.7, 8), cover, 14)
    # Wet waterline darkening & glossiness on boulders sitting in/near water.
    water_z = scalar("WaterLevelZ", -100000.0)
    wet_band = g.max(scalar("WetBandCm", 55.0), 1.0, 2)
    world_z = g.mask((world, ""), "b", 1)
    wet_shore = g.sat(g.sub(1.0, g.div(g.sub(world_z, water_z, 8), wet_band, 9), 10), 11)
    wet_shore = g.mul(wet_shore, g.sat(g.div(g.add(g.sub(world_z, water_z, 8), 160.0, 9), 40.0, 10), 11), 12)
    if stream:
        # Sloping-stream wet-shoreline mask: darkens and polishes rock bases within WetBandCm of water.
        shore_tex = (g.texture("Mask_Shoreline", uv, 5, clamp=True), "R")
        rock_height_wet = g.sat(g.sub(1.0, g.div(g.add(above, g.mul(ragged, g.mul(wet_band, 0.35, 3), 4), 9), wet_band, 10), 11), 12)
        shore_wet = g.sat(g.mul(shore_tex, rock_height_wet, 12), 12)
        wet_shore = g.max(wet_shore, shore_wet, 12)
    wet_bc = g.mul(rock_bc, g.lerp(1.0, 0.48, wet_shore, 13), 14)
    wet_r = g.lerp(rock_r, 0.14, g.mul(wet_shore, 0.85, 13), 14)
    s = mat_mod.weathered(g, f, {"bc": wet_bc,
                                 "n": g.lerp((normal, "RGB"), ground_normal, g.mul(cover, 0.92, 13), 14),
                                 "r": wet_r}, 15, puddles=False)
    g.output(s["bc"], "MP_BASE_COLOR")
    g.output(s["n"], "MP_NORMAL")
    g.output(s["r"], "MP_ROUGHNESS")
    g.output(g.lerp((orm, "R"), 1.0, base, 14), "MP_AMBIENT_OCCLUSION")
    g.output(g.lerp(0.35, 0.18, cover, 14), "MP_SPECULAR")


def ensure_material(unreal: Any, mat_mod: Any, height_tex: Any, *, force: bool = False, reference=False,
                    stream=False) -> Any:
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    name, version = (REFERENCE_ROCK_NAME, REFERENCE_ROCK_VERSION) if reference else (MATERIAL_NAME, GRAPH_VERSION)
    if stream:
        name, version = STREAM_ROCK_NAME, STREAM_ROCK_VERSION
    path = f"{CONTENT_ROOT}/{name}"
    if eal.does_asset_exist(path):
        mat = eal.load_asset(path)
        if not force and eal.get_metadata_tag(mat, VERSION_TAG) == version:
            return mat
        mel.delete_all_material_expressions(mat)
    else:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, CONTENT_ROOT, unreal.Material, unreal.MaterialFactoryNew())
    for prop in ("used_with_instanced_static_meshes", "used_with_nanite"):
        mat.set_editor_property(prop, True)
    _build_graph(unreal, mat_mod, mat, height_tex, reference=reference, stream=stream)
    errors = mel.recompile_material(mat)
    if reference and (errors or mel.get_material_error_expressions(mat)):
        raise RuntimeError(f"{name} failed to compile: {errors}")
    eal.set_metadata_tag(mat, VERSION_TAG, version)
    eal.save_loaded_asset(mat, False)
    return mat


def rock_textures(unreal: Any, mesh: Any) -> dict[str, Any] | None:
    """Our texture parameters for a one-material scanned rock, or None when it is built some other way."""
    slots = list(mesh.static_materials)
    source = slots[0].material_interface if len(slots) == 1 else None
    if not isinstance(source, unreal.MaterialInstanceConstant):
        return None
    mel = unreal.MaterialEditingLibrary
    names = {str(n) for n in mel.get_texture_parameter_names(source)}
    if not set(ROCK_TEXTURES) <= names:
        return None
    found = {ours: mel.get_material_instance_texture_parameter_value(source, theirs) for theirs, ours in ROCK_TEXTURES.items()}
    return found if all(found.values()) else None


def ground_rocks(unreal: Any, mat_mod: Any, slug: str, heights: Any, tall_cm: dict[str, float], landscape_mi: Any,
                 work_dir: Path, *, dust: float, match: float,
                 suffix: str = "", water_z_cm: float | None = None) -> dict[str, str]:
    """A blended material per rock mesh: {mesh path: material path}. Rocks it cannot rebuild keep their own."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    textures = {path: rock_textures(unreal, eal.load_asset(path)) for path in tall_cm}
    if landscape_mi is None or not any(textures.values()):
        return {}
    folder = f"{CONTENT_ROOT}/{slug}"
    png, low, span = height_png(heights.z, heights.nx, heights.ny)
    work_dir.mkdir(parents=True, exist_ok=True)
    source = work_dir / f"{slug}_ground_height{suffix}.png"
    source.write_bytes(png)
    # Pebbles lie on the same ground as the boulders, so they share its height image.
    shared = "" if suffix == "_Pebble" else suffix
    height_tex = mat_mod.import_if_changed(unreal, source, folder, f"T_{slug}_GroundHeight{shared}", srgb=False,
                                           compression="TC_GRAYSCALE", clamp=True)
    parent = landscape_mi.get_base_material()
    parent_path = parent.get_path_name().split(".")[0] if parent is not None else ""
    stream = parent_path == f"{CONTENT_ROOT}/{mat_mod.STREAM_GROUND_NAME}"
    reference = stream or parent_path == f"{CONTENT_ROOT}/{mat_mod.REFERENCE_GROUND_NAME}"
    master = ensure_material(unreal, mat_mod, height_tex, reference=reference, stream=stream)
    shoreline = None
    if reference:
        moisture = mel.get_material_instance_texture_parameter_value(landscape_mi, "Mask_Moisture")
        if moisture is None:
            raise RuntimeError("Reference ground has no moisture mask")
    if stream:
        shoreline = mel.get_material_instance_texture_parameter_value(landscape_mi, "Mask_Shoreline")
        if shoreline is None:
            raise RuntimeError("Stream ground has no shoreline mask")
    out = {}
    for path, maps in textures.items():
        if not maps:
            continue
        name = f"MI_{slug}_{path.rsplit('/', 1)[-1]}{suffix}"
        mi = eal.load_asset(f"{folder}/{name}") if eal.does_asset_exist(f"{folder}/{name}") else \
            unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
        mel.set_material_instance_parent(mi, master)
        for param, tex in {**maps, "GroundHeight": height_tex}.items():
            mel.set_material_instance_texture_parameter_value(mi, param, tex)
        mat_mod.copy_ground(unreal, landscape_mi, mi)
        if reference:
            mel.set_material_instance_texture_parameter_value(mi, "Mask_Moisture", moisture)
            if shoreline is not None:
                mel.set_material_instance_texture_parameter_value(mi, "Mask_Shoreline", shoreline)
        # Texel centres sit on the terrain's vertices, so the image starts half a step before the first one.
        mel.set_material_instance_vector_parameter_value(mi, "HeightOrigin", unreal.LinearColor(
            heights.ox - heights.sx / 2.0, heights.oy - heights.sy / 2.0, 0.0, 0.0))
        mel.set_material_instance_vector_parameter_value(mi, "HeightExtent", unreal.LinearColor(
            heights.sx * heights.nx, heights.sy * heights.ny, 0.0, 0.0))
        for param, value in {"HeightLow": low, "HeightSpan": span, "HeightTexel": 1.0 / heights.nx,
                             "HeightStep": heights.sx, "Dust": dust, "GroundMatch": match,
                             "WaterLevelZ": float(water_z_cm) if water_z_cm is not None else -100000.0,
                             **({"WetBandCm": 85.0} if stream else {}),
                             "BlendHeight": blend_height_cm(tall_cm[path])}.items():
            mel.set_material_instance_scalar_parameter_value(mi, param, value)
        mel.update_material_instance(mi)
        eal.save_loaded_asset(mi, False)
        out[path] = f"{folder}/{name}"
    return out

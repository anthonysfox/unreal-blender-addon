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
GRAPH_VERSION = "3"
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


def _build_graph(unreal: Any, mat_mod: Any, mat: Any, height_tex: Any) -> None:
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
        sample = g.node("MaterialExpressionTextureSampleParameter2D", 5, parameter_name="GroundHeight", texture=height_tex,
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
    up = g.mask((g.node("MaterialExpressionVertexNormalWS", 0), ""), "b", 1)
    dust = g.mul(g.mul(g.sat(g.mul(g.sub(up, 0.72, 2), 4.0, 3), 4), g.sat(g.add(g.mul(ragged, 3.0, 3), 0.5, 4), 5), 6),
                 scalar("Dust", 0.2), 7)
    cover = g.max(base, dust, 13)

    tiling, tint = g.param("Ground_Tiling"), g.param("Ground_Tint")
    ground_uv = g.mul(xy, tiling, 2)
    ground_tex, ground_orm = g.texture("Ground_BaseColor", ground_uv, 4), g.texture("Ground_ORM", ground_uv, 4)
    hue = g.div(tint, g.max(g.dot(tint, g.const3(mat_mod.LUMA, 1), 5), 0.02, 6), 7)
    ground = g.mul((ground_tex, "RGB"), g.lerp(1.0, hue, g.param("TextureTintStrength"), 8), 9)

    # Pull the scan's overall colour toward the ground's, so tan rock does not glow on black ash. The smallest mips
    # are each texture's average colour.
    average = {"mip_value_mode": unreal.TextureMipValueMode.TMVM_MIP_LEVEL, "const_mip_value": 11}
    ground_avg = g.mul((rock("Ground_BaseColor", "Ground_BaseColor", **average), "RGB"),
                       g.lerp(1.0, hue, g.param("TextureTintStrength"), 8), 9)
    rock_avg = g.max((rock("Rock_BaseColor", "Ground_BaseColor", **average), "RGB"), 0.02, 9)
    shift = g.clamp(g.div(ground_avg, rock_avg, 10), 0.2, 1.5, 11)
    match = g.lerp(1.0, shift, scalar("GroundMatch", 0.5), 13)

    color, normal, orm = rock("Rock_BaseColor", "Ground_BaseColor"), rock("Rock_Normal", "Ground_Normal"), \
        rock("Rock_ORM", "Ground_ORM")
    g.output(g.lerp(g.mul((color, "RGB"), match, 13), ground, cover, 14), "MP_BASE_COLOR")
    g.output(g.lerp((normal, "RGB"), ground_normal, g.mul(cover, 0.92, 13), 14), "MP_NORMAL")
    g.output(g.lerp((orm, "G"), g.max((ground_orm, "G"), 0.7, 5), cover, 14), "MP_ROUGHNESS")
    g.output(g.lerp((orm, "R"), 1.0, base, 14), "MP_AMBIENT_OCCLUSION")
    g.output(g.lerp(0.35, 0.18, cover, 14), "MP_SPECULAR")


def ensure_material(unreal: Any, mat_mod: Any, height_tex: Any, *, force: bool = False) -> Any:
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    path = f"{CONTENT_ROOT}/{MATERIAL_NAME}"
    if eal.does_asset_exist(path):
        mat = eal.load_asset(path)
        if not force and eal.get_metadata_tag(mat, VERSION_TAG) == GRAPH_VERSION:
            return mat
        mel.delete_all_material_expressions(mat)
    else:
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            MATERIAL_NAME, CONTENT_ROOT, unreal.Material, unreal.MaterialFactoryNew())
    for prop in ("used_with_instanced_static_meshes", "used_with_nanite"):
        mat.set_editor_property(prop, True)
    _build_graph(unreal, mat_mod, mat, height_tex)
    mel.recompile_material(mat)
    eal.set_metadata_tag(mat, VERSION_TAG, GRAPH_VERSION)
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
                 suffix: str = "") -> dict[str, str]:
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
    height_tex = mat_mod._import_texture(unreal, source, folder, f"T_{slug}_GroundHeight{suffix}", srgb=False,
                                         compression="TC_GRAYSCALE", clamp=True)
    master = ensure_material(unreal, mat_mod, height_tex)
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
        for param in ("Ground_BaseColor", "Ground_ORM"):
            tex = mel.get_material_instance_texture_parameter_value(landscape_mi, param)
            if tex is not None:
                mel.set_material_instance_texture_parameter_value(mi, param, tex)
        for param in ("Ground_Tiling", "TextureTintStrength"):
            mel.set_material_instance_scalar_parameter_value(
                mi, param, mel.get_material_instance_scalar_parameter_value(landscape_mi, param))
        mel.set_material_instance_vector_parameter_value(
            mi, "Ground_Tint", mel.get_material_instance_vector_parameter_value(landscape_mi, "Ground_Tint"))
        # Texel centres sit on the terrain's vertices, so the image starts half a step before the first one.
        mel.set_material_instance_vector_parameter_value(mi, "HeightOrigin", unreal.LinearColor(
            heights.ox - heights.sx / 2.0, heights.oy - heights.sy / 2.0, 0.0, 0.0))
        mel.set_material_instance_vector_parameter_value(mi, "HeightExtent", unreal.LinearColor(
            heights.sx * heights.nx, heights.sy * heights.ny, 0.0, 0.0))
        for param, value in {"HeightLow": low, "HeightSpan": span, "HeightTexel": 1.0 / heights.nx,
                             "HeightStep": heights.sx, "Dust": dust, "GroundMatch": match,
                             "BlendHeight": blend_height_cm(tall_cm[path])}.items():
            mel.set_material_instance_scalar_parameter_value(mi, param, value)
        mel.update_material_instance(mi)
        eal.save_loaded_asset(mi, False)
        out[path] = f"{folder}/{name}"
    return out

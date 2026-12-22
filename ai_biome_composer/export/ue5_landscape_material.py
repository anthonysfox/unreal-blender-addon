"""Master landscape material + active instance builder for AI Biome Composer UE5 packs.

Copied into every exported pack next to ``import_to_unreal.py``; the importer loads it
from its own folder. It can also be run on its own inside the Unreal Editor to rebuild
the master material in place (``py ".../ue5_landscape_material.py"``).

Assets it owns (all under ``/Game/AIBiome``):
  * ``M_AIBiome_Landscape_Auto``     master material, rebuilt idempotently when its
                                       build version changes (or on ``--rebuild-material``)
  * ``MI_AIBiome_Landscape_Active``  the instance assigned to landscapes; each import
                                       updates only bounds, masks, tints and wetness on it
  * ``Defaults/T_AIBiome_Default_*`` tiny neutral textures so every texture slot has a
                                       valid default of the right sampler type
  * ``<biome>/T_<biome>_Mask_*``      the Blender masks, imported as linear data

Shader layout: four surface layers (Ground, Cliff, Path, Shoreline), each with
BaseColor / Normal / ORM / Height texture slots, tint, tiling and roughness multiplier. Layer UVs
are world-aligned (AbsoluteWorldPosition.XY * Tiling) and BaseColor/Normal are sampled
at two scales blended by low-frequency world noise. Ground/Cliff split by world normal Z
with noise breakup, then Path and Shoreline are laid on top from the Blender masks,
which are projected straight from world XY (no weightmaps). ``UseTextures`` (static
switch, off by default) selects textured layers vs. tinted procedural variation, so the
material looks right before any Megascans textures are assigned; ``<Layer>_UseTextures``
(default on) lets a layer without textures stay procedural while the others are textured.

Nanite tessellation is enabled on the master (Displacement Scaling 10 cm, centre 0.5) and
Displacement = Lerp(0.5, blended layer height, DisplacementStrength), blended through the
same Ground/Cliff/Path/Shoreline chain as BaseColor. Each layer's height comes from ORM.B
(UE/Fab ORDp textures) or, when its static switch ``<Layer>_HeightFromORM`` is off, from
the R channel of its own ``<Layer>_Height`` texture (Megascans ``_H`` maps, whose ORM.B is
metallic). The Height default is neutral grey, so a layer without a height map stays flat. It only moves the surface on a Nanite
landscape in a project with r.Nanite.AllowTessellation=1.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

import colorsys
import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Any

MATERIAL_BUILD_VERSION = "7"   # 7: flow & talus erosion masks, distance far-tiling fade, optional RVT switch
VERSION_TAG = "AIBiome.MaterialVersion"
CONTENT_ROOT = "/Game/AIBiome"
DEFAULTS_FOLDER = f"{CONTENT_ROOT}/Defaults"
MASTER_MATERIAL_NAME = "M_AIBiome_Landscape_Auto"
ACTIVE_INSTANCE_NAME = "MI_AIBiome_Landscape_Active"
GROUND_MATERIAL_NAME = "M_AIBiome_Ground"   # what biomes made in the Studio tab use; the one above stays as it is
GROUND_BUILD_VERSION = "5"   # Independent scale for the second surface's larger sample.
REFERENCE_GROUND_NAME = "M_AIBiome_Ground_Phase4D"
REFERENCE_GROUND_VERSION = "3"   # 3: same graph as 2, rebuilds assets overwritten by early 4E builds
# Wet-shoreline variant, under its own name so Phase 4D levels keep their material.
STREAM_GROUND_NAME = "M_AIBiome_Ground_Phase4E"
STREAM_GROUND_VERSION = "1"
MEADOW_TURF = (0.92, 1.08, 0.53)
WOODLAND_MOSS = (0.47, 0.69, 0.32)
ECOLOGY_MASKS = {"clearing": "Mask_Clearing", "curvature": "Mask_Curvature"}
SEASON_MPC_PATH = f"{CONTENT_ROOT}/MPC_AIBiome_SeasonSnow"

LAYERS = ("Ground", "Cliff", "Path", "Shoreline")
LAYER_TEXTURE_SLOTS = ("BaseColor", "Normal", "ORM", "Height")
HEIGHT_SWITCH_SUFFIX = "HeightFromORM"   # static switch per layer, True = height from ORM.B
LAYER_TEXTURED_SUFFIX = "UseTextures"    # static switch per layer, ANDed with the global UseTextures
MASK_PARAMS = {
    "path": "Mask_Path",
    "shoreline": "Mask_Shoreline",
    "moisture": "Mask_Moisture",
    "flow": "Mask_Flow",
    "talus": "Mask_Talus",
}
USE_TEXTURES_PARAM = "UseTextures"
ENABLE_RVT_PARAM = "EnableRVTOutput"

GROUP_BOUNDS = "1. Bounds & Masks"
GROUP_BLEND = "6. Blending & Detail"

DEFAULT_LAYER_TILING = 0.0025          # 1 / 400 cm -> ~4 m world-space tiles
DEFAULT_SHORELINE_WETNESS = 0.75
UNTEXTURED_ROUGHNESS = {"Ground": 0.88, "Cliff": 0.78, "Path": 0.93, "Shoreline": 0.72}
BLEND_SCALARS = (
    ("RockStartNormalZ", 0.74),
    ("RockSharpness", 10.0),
    ("MacroTilingScale", 0.33),
    ("MacroBlendStrength", 0.22),
    ("ShorelineWetness", DEFAULT_SHORELINE_WETNESS),
    ("WetDarkenFactor", 0.42),
    ("WetRoughness", 0.10),
    ("MoistureDarken", 0.78),          # BaseColor multiplier in fully damp pockets
    ("MoistureRoughnessMult", 0.85),   # roughness multiplier in fully damp pockets
    ("TextureTintStrength", 0.18),     # hue-only tint strength on textured layers
    ("DisplacementStrength", 1.0),     # 0 = flat (0.5 everywhere), 1 = full blended ORM.B height
    ("DryRoughnessMin", 0.72),         # matte floor for dry soil/rock before shoreline wetness
    ("DrySpecular", 0.22),             # lower F0 on dry earth (~1.8%), lerping to 0.5 in wet shore
    ("FarTilingScale", 0.14),          # macro distance-blend tiling multiplier (OpenLand/TerraPrime pattern)
    ("FarBlendStartCm", 8000.0),       # distance where far tiling begins fading in
    ("FarBlendEndCm", 32000.0),        # distance where far tiling dominates
    ("TalusBlendStrength", 0.35),      # extra cliff/scree mix on thermal talus aprons
    ("FlowWetnessStrength", 0.25),     # gully flow darkening/roughness boost from Mask_Flow
)
ROUGHNESS_CLAMP = (0.06, 0.98)
MACRO_NOISE_SCALE = 0.00035            # ~30 m features (world units are cm)
DETAIL_NOISE_SCALE = 0.004             # ~2.5 m features
CLIFF_BREAKUP = 0.10                   # +-0.05 jitter on normal Z before the rock threshold
LUMA = (0.2126, 0.7152, 0.0722)

DISPLACEMENT_MAGNITUDE_CM = 10.0       # Material > Nanite > Displacement Scaling
DISPLACEMENT_CENTER = 0.5              # height value that leaves the surface where it is
NEUTRAL_HEIGHT = 0.5

DEFAULT_LOWLAND = (0.14, 0.18, 0.10)
DEFAULT_CLIFF = (0.12, 0.12, 0.13)

# Sampler type per slot kind. ORM and masks are linear data imported as TC_MASKS.
SAMPLER_TYPES = {"color": "SAMPLERTYPE_COLOR", "normal": "SAMPLERTYPE_NORMAL", "orm": "SAMPLERTYPE_MASKS",
                 "mask": "SAMPLERTYPE_MASKS", "height": "SAMPLERTYPE_LINEAR_GRAYSCALE"}
DEFAULT_TEXTURES = {
    "color": {"name": "T_AIBiome_Default_White", "rgb": (255, 255, 255), "srgb": True, "compression": "TC_DEFAULT"},
    "normal": {"name": "T_AIBiome_Default_Normal", "rgb": (128, 128, 255), "srgb": False, "compression": "TC_NORMALMAP"},
    # ORDp layout like Megascans: R = AO 1, G = roughness 0.88, B = height 0.5 (neutral displacement)
    "orm": {"name": "T_AIBiome_Default_ORM", "rgb": (255, 224, 128), "srgb": False, "compression": "TC_MASKS"},
    "mask": {"name": "T_AIBiome_Default_MaskBlack", "rgb": (0, 0, 0), "srgb": False, "compression": "TC_MASKS"},
    # Single-channel height, neutral 0.5 (128/255 = 0.502 -> 0.02 cm with 10 cm Nanite magnitude)
    "height": {"name": "T_AIBiome_Default_Height", "rgb": (128, 128, 128), "srgb": False, "compression": "TC_GRAYSCALE"},
}
DEFAULT_TEXTURE_SIZE = 8
DEFAULT_RGB_TAG = "AIBiome.DefaultRGB"
LAST_COMPILE_ERRORS: list[str] = []


# Extra parameters of M_AIBiome_Ground. The land around the tile and the rocks on it read the same ones.
GROUP_COVER, GROUP_WEATHER = "7. Plant Cover", "8. Weather"
GROUND_EXTRAS: tuple[tuple[str, str, str, Any], ...] = (
    ("CoverColor", "vector", GROUP_COVER, (0.05, 0.07, 0.025, 1.0)),  # what the plants on it look like from afar
    ("CoverAmount", "scalar", GROUP_COVER, 0.0),
    ("VariationStrength", "scalar", GROUP_COVER, 1.0),
    ("Wetness", "scalar", GROUP_WEATHER, 0.0),
    ("Snow", "scalar", GROUP_WEATHER, 0.0),
    ("Dust", "scalar", GROUP_WEATHER, 0.0),
    ("SnowFloor", "scalar", GROUP_WEATHER, -1000000.0),  # no snow below this height: the water line
    ("DustColor", "vector", GROUP_WEATHER, (0.36, 0.27, 0.17, 1.0)),
)
WEATHER_PARAMS = ("Wetness", "Snow", "Dust")
# A second surface laid over the Ground layer in world-space patches (off unless wired), and the soil's own tone.
GROUND_BLEND_LAYER = "GroundB"
GROUND_BLEND_SWITCH = f"{GROUND_BLEND_LAYER}_{LAYER_TEXTURED_SUFFIX}"
GROUP_GROUND_BLEND = "9. Ground Blend"
GROUND_BLEND_PARAMS: tuple[tuple[str, str, Any, str | None], ...] = (   # name, kind, default, texture slot
    ("GroundB_BaseColor", "texture", "color", "color"),
    ("GroundB_Normal", "texture", "normal", "normal"),
    ("GroundB_ORM", "texture", "orm", "orm"),
    (GROUND_BLEND_SWITCH, "switch", False, None),
    ("GroundB_Tint", "vector", (0.5, 0.5, 0.5, 1.0), None),
    ("GroundB_Tiling", "scalar", DEFAULT_LAYER_TILING, None),
    ("GroundB_MacroScale", "scalar", 0.23, None),
    ("GroundB_RoughnessMult", "scalar", 1.0, None),
    ("GroundB_Amount", "scalar", 0.5, None),     # roughly the share of the ground the second surface covers
    ("SoilValue", "scalar", 1.0, None),          # brightness of the first surface
    ("SoilDesaturation", "scalar", 0.0, None),
)


def ground_blend_updates(textures: dict[str, str] | None) -> dict[str, Any]:
    """Instance values that wire (or switch off) the second ground surface, for apply_layer_wiring."""
    slot_names = {"base_color": "BaseColor", "normal": "Normal", "orm": "ORM"}
    wired = {f"{GROUND_BLEND_LAYER}_{slot_names[k]}": v for k, v in (textures or {}).items() if k in slot_names and v}
    return {"textures": wired, "scalars": {}, "switches": {GROUND_BLEND_SWITCH: len(wired) == len(slot_names)},
            "reset_height": False}
# Everything the ground next to a surface depends on: copied to the surroundings and the rocks so they match it.
SHARED_TEXTURES = ("Ground_BaseColor", "Ground_Normal", "Ground_ORM")
SHARED_SCALARS = ("Ground_Tiling", "MacroBlendStrength", "Ground_RoughnessMult", "TextureTintStrength", "DryRoughnessMin", "CoverAmount",
                  "VariationStrength", "SnowFloor", *WEATHER_PARAMS)
SHARED_VECTORS = ("Ground_Tint", "CoverColor", "DustColor")


def layer_group(layer: str) -> str:
    return f"{2 + LAYERS.index(layer)}. Layer - {layer}"


def layer_texture_parameter_names() -> tuple[str, ...]:
    """Slots that belong to the user (Megascans/Fab) or the catalog wirer; the importer never writes them."""
    return tuple(f"{layer}_{slot}" for layer in LAYERS for slot in LAYER_TEXTURE_SLOTS)


def layer_switch_parameter_names() -> tuple[str, ...]:
    """Per-layer switches (height source, textured); like the texture slots, never written by an import."""
    return tuple(f"{layer}_{suffix}" for layer in LAYERS for suffix in (HEIGHT_SWITCH_SUFFIX, LAYER_TEXTURED_SUFFIX))


def layer_wiring_updates(layer: str, textures: dict[str, str], tiling: float | None,
                         displacement_source: str | None) -> dict[str, dict[str, Any]]:
    """MI values that wire one catalog surface into a layer (used by ue5_catalog_wirer).

    ``textures`` maps slot kind (base_color/normal/orm/height) to an asset path. Height:
    ``orm_b`` reads ORM.B (switch on); ``height_map`` reads ``<Layer>_Height`` (switch off);
    no source -> switch off with the neutral grey default, so the layer never sinks or rises.
    """
    if layer not in LAYERS:
        raise ValueError(f"Unknown landscape layer {layer!r}")
    slot_names = {"base_color": "BaseColor", "normal": "Normal", "orm": "ORM", "height": "Height"}
    out_tex = {f"{layer}_{slot_names[k]}": v for k, v in textures.items() if k in slot_names and v}
    from_orm = displacement_source == "orm_b"
    if from_orm or displacement_source != "height_map" or f"{layer}_Height" not in out_tex:
        out_tex.pop(f"{layer}_Height", None)
    scalars = {f"{layer}_Tiling": float(tiling)} if tiling else {}
    return {"textures": out_tex, "scalars": scalars,
            "switches": {f"{layer}_{HEIGHT_SWITCH_SUFFIX}": from_orm, f"{layer}_{LAYER_TEXTURED_SUFFIX}": True},
            "reset_height": not from_orm and f"{layer}_Height" not in out_tex}


def _rgb(value: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
    try:
        r, g, b = (min(1.0, max(0.0, float(c))) for c in list(value)[:3])
        return (r, g, b)
    except (TypeError, ValueError):
        return default


def _hsv_adjust(rgb: tuple[float, float, float], sat: float, val: float) -> tuple[float, float, float]:
    h, s, v = colorsys.rgb_to_hsv(*rgb)
    return colorsys.hsv_to_rgb(h, min(1.0, s * sat), min(1.0, v * val))


def _multiply_mix(rgb: tuple[float, float, float], factor: float, other: tuple[float, float, float]):
    return tuple(c * (1.0 - factor + factor * o) for c, o in zip(rgb, other))


def biome_layer_tints(biome_spec: dict[str, Any] | None) -> dict[str, tuple[float, float, float]]:
    """Linear layer tints derived from BiomeSpec exactly like the Blender terrain shader.

    Ground = lowland albedo, Cliff = cliff albedo, Path = the compacted trail tread
    (lowland desaturated x0.58, value x0.72, multiplied by warm earth at 0.58) and
    Shoreline = the damp lakeside loam (lowland * 0.56 + 0.02, clamped 0.035..0.46).
    """
    material = (biome_spec or {}).get("material") or {}
    low = _rgb(material.get("lowland_color"), DEFAULT_LOWLAND)
    cliff = _rgb(material.get("cliff_color"), DEFAULT_CLIFF)
    path = _multiply_mix(_hsv_adjust(low, 0.58, 0.72), 0.58, (0.58, 0.52, 0.46))
    shore = tuple(max(0.035, min(0.46, c * 0.56 + 0.020)) for c in low)
    return {"Ground": low, "Cliff": cliff, "Path": tuple(path), "Shoreline": shore}


def biome_water_type(biome_spec: dict[str, Any] | None, layout_water: dict[str, Any] | None = None) -> str:
    atmosphere = (biome_spec or {}).get("atmosphere") or {}
    return str(atmosphere.get("water_type") or (layout_water or {}).get("type") or "NONE").upper()


def shoreline_wetness_for(biome_spec: dict[str, Any] | None, layout_water: dict[str, Any] | None = None) -> float:
    """Glossy wet band only next to real water (lava/ice shores and dry biomes stay dry)."""
    return DEFAULT_SHORELINE_WETNESS if biome_water_type(biome_spec, layout_water) == "WATER" else 0.0


def landscape_material_parameters() -> list[dict[str, Any]]:
    """Every parameter of the master material: name, kind, group, default, sort priority."""
    params: list[dict[str, Any]] = []

    def add(name: str, kind: str, group: str, default: Any, priority: int, slot: str | None = None) -> None:
        params.append({"name": name, "kind": kind, "group": group, "default": default, "priority": priority,
                       "slot": slot})

    add("LandscapeOriginXY", "vector", GROUP_BOUNDS, (0.0, 0.0, 0.0, 0.0), 0)
    add("LandscapeExtentXY", "vector", GROUP_BOUNDS, (10000.0, 10000.0, 0.0, 0.0), 1)
    for i, name in enumerate(MASK_PARAMS.values()):
        add(name, "texture", GROUP_BOUNDS, "mask", 2 + i, slot="mask")
    tints = biome_layer_tints(None)
    for layer in LAYERS:
        group = layer_group(layer)
        add(f"{layer}_BaseColor", "texture", group, "color", 0, slot="color")
        add(f"{layer}_Normal", "texture", group, "normal", 1, slot="normal")
        add(f"{layer}_ORM", "texture", group, "orm", 2, slot="orm")
        add(f"{layer}_Height", "texture", group, "height", 3, slot="height")
        add(f"{layer}_{HEIGHT_SWITCH_SUFFIX}", "switch", group, True, 4)
        add(f"{layer}_{LAYER_TEXTURED_SUFFIX}", "switch", group, True, 5)
        add(f"{layer}_Tint", "vector", group, (*tints[layer], 1.0), 6)
        add(f"{layer}_Tiling", "scalar", group, DEFAULT_LAYER_TILING, 7)
        add(f"{layer}_RoughnessMult", "scalar", group, 1.0, 8)
    for i, (name, value) in enumerate(BLEND_SCALARS):
        add(name, "scalar", GROUP_BLEND, value, i)
    add(USE_TEXTURES_PARAM, "switch", GROUP_BLEND, False, len(BLEND_SCALARS))
    add(ENABLE_RVT_PARAM, "switch", GROUP_BLEND, False, len(BLEND_SCALARS) + 1)
    return params


def mask_projection_params(actor_location_cm: Any, scale_cm: Any, resolution: int) -> dict[str, tuple[float, float]]:
    """LandscapeOriginXY / LandscapeExtentXY so that mask texel i lands exactly on vertex i.

    Landscape vertex i sits at ``actor + i * scale``; the shader computes
    ``uv = (world - origin) / extent`` and texel i is centred at ``(i + 0.5) / res``.
    Solving both gives ``origin = actor - scale / 2`` and ``extent = res * scale``:
    the masks cover each vertex's texel footprint, half a quad beyond the outer vertices.
    """
    res = int(resolution)
    sx, sy = float(scale_cm[0]), float(scale_cm[1])
    return {
        "origin": (float(actor_location_cm[0]) - 0.5 * sx, float(actor_location_cm[1]) - 0.5 * sy),
        "extent": (res * sx, res * sy),
    }


def mask_uv(world_xy: Any, projection: dict[str, tuple[float, float]]) -> tuple[float, float]:
    """Python mirror of the shader's mask UV (for tests and debugging)."""
    ox, oy = projection["origin"]
    ex, ey = projection["extent"]
    u = (float(world_xy[0]) - ox) / max(ex, 1.0)
    v = (float(world_xy[1]) - oy) / max(ey, 1.0)
    return (min(1.0, max(0.0, u)), min(1.0, max(0.0, v)))


def active_instance_updates(biome_spec: dict[str, Any] | None, layout_water: dict[str, Any] | None,
                            projection: dict[str, tuple[float, float]],
                            mask_assets: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The only values an import writes onto MI_AIBiome_Landscape_Active."""
    ox, oy = projection["origin"]
    ex, ey = projection["extent"]
    vectors: dict[str, tuple[float, ...]] = {
        "LandscapeOriginXY": (ox, oy, 0.0, 0.0),
        "LandscapeExtentXY": (ex, ey, 0.0, 0.0),
    }
    for layer, rgb in biome_layer_tints(biome_spec).items():
        vectors[f"{layer}_Tint"] = (*rgb, 1.0)
    textures = {MASK_PARAMS[stem]: path for stem, path in mask_assets.items() if stem in MASK_PARAMS}
    return {
        "vectors": vectors,
        "scalars": {"ShorelineWetness": shoreline_wetness_for(biome_spec, layout_water)},
        "textures": textures,
    }


def encode_png_rgb(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Solid-colour 8-bit RGB PNG (used for the default slot textures)."""

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * width
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(row * height, 9)) + chunk(b"IEND", b"")


def default_texture_is_stale(kind: str, recorded_rgb_tag: str) -> bool:
    """True when an existing default texture holds old pixels.

    Defaults made before the colour was recorded carry no tag; their pixels still match
    except the ORM default, whose B channel moved from 0 (metal) to 128 (neutral height).
    The height default has always been tagged, so an untagged one is treated as stale.
    """
    current = ",".join(str(c) for c in DEFAULT_TEXTURES[kind]["rgb"])
    if recorded_rgb_tag == current:
        return False
    return bool(recorded_rgb_tag) or kind in ("orm", "height")


def needs_rebuild(recorded_version: str) -> bool:
    """Rebuild only an older (or untagged) master: a newer one, built by a newer copy of this
    script (e.g. ue5_catalog_wirer.py next to an old pack's importer), is never downgraded."""
    try:
        return int(recorded_version) < int(MATERIAL_BUILD_VERSION)
    except (TypeError, ValueError):
        return True


def mask_asset_name(slug: str, stem: str) -> str:
    return f"T_{slug}_Mask_{stem.title()}"


# ---- Unreal side ----

def _log(message: str) -> None:
    line = f"[AI Biome] {message}"
    print(line)
    try:
        import unreal
        unreal.log(line)
    except Exception:
        pass


def _configure_texture(unreal: Any, tex: Any, *, srgb: bool, compression: str, clamp: bool = False,
                       stretch_pot: bool = False) -> bool:
    wanted: dict[str, Any] = {
        "srgb": srgb,
        "compression_settings": getattr(unreal.TextureCompressionSettings, compression),
    }
    if clamp:
        wanted["address_x"] = unreal.TextureAddress.TA_CLAMP
        wanted["address_y"] = unreal.TextureAddress.TA_CLAMP
    if stretch_pot:  # 505/1009/2017 masks -> power of two so they get mips (no shimmer at distance)
        wanted["power_of_two_mode"] = unreal.TexturePowerOfTwoSetting.STRETCH_TO_POWER_OF_TWO
    changed = False
    for key, value in wanted.items():
        if tex.get_editor_property(key) != value:
            tex.set_editor_property(key, value)
            changed = True
    return changed


CONTENT_TAG = "AIBiome.Content"


def signature(value: Any) -> str:
    """A short fingerprint of file bytes or plain settings, to skip work that would change nothing."""
    data = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:24]


def import_if_changed(unreal: Any, source: Path, folder: str, name: str, **settings: Any) -> Any:
    """Like ``_import_texture``, but leaves a texture alone that already holds this file.

    Replacing one that the open level is drawing, in the middle of other work, has crashed the graphics driver.
    """
    eal, stamp = unreal.EditorAssetLibrary, signature(Path(source).read_bytes())
    if eal.does_asset_exist(f"{folder}/{name}"):
        tex = eal.load_asset(f"{folder}/{name}")
        if eal.get_metadata_tag(tex, CONTENT_TAG) == stamp:
            return tex
    tex = _import_texture(unreal, source, folder, name, **settings)
    eal.set_metadata_tag(tex, CONTENT_TAG, stamp)
    eal.save_loaded_asset(tex, False)
    return tex


def _import_texture(unreal: Any, source: Path, folder: str, name: str, **settings: Any) -> Any:
    task = unreal.AssetImportTask()
    task.set_editor_property("filename", str(source))
    task.set_editor_property("destination_path", folder)
    task.set_editor_property("destination_name", name)
    task.set_editor_property("replace_existing", True)
    task.set_editor_property("automated", True)
    task.set_editor_property("save", False)
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    asset_path = f"{folder}/{name}"
    tex = unreal.EditorAssetLibrary.load_asset(asset_path)
    if tex is None:
        raise RuntimeError(f"Texture import failed: {source} -> {asset_path}")
    _configure_texture(unreal, tex, **settings)
    unreal.EditorAssetLibrary.save_loaded_asset(tex, False)
    return tex


def ensure_default_textures(unreal: Any) -> dict[str, Any]:
    """Neutral defaults per slot kind: white sRGB, flat normal, ORDp (AO 1, rough 0.88, height 0.5), black mask."""
    scratch = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome" / "defaults"
    out: dict[str, Any] = {}
    for kind, info in DEFAULT_TEXTURES.items():
        settings = {"srgb": info["srgb"], "compression": info["compression"]}
        asset_path = f"{DEFAULTS_FOLDER}/{info['name']}"
        rgb_tag = ",".join(str(c) for c in info["rgb"])
        tex = None
        if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
            tex = unreal.EditorAssetLibrary.load_asset(asset_path)
            if default_texture_is_stale(kind, unreal.EditorAssetLibrary.get_metadata_tag(tex, DEFAULT_RGB_TAG)):
                tex = None  # pixels changed between builder versions: re-import over it
            elif _configure_texture(unreal, tex, **settings):
                unreal.EditorAssetLibrary.save_loaded_asset(tex, False)
        if tex is None:
            scratch.mkdir(parents=True, exist_ok=True)
            png = scratch / f"{info['name']}.png"
            png.write_bytes(encode_png_rgb(DEFAULT_TEXTURE_SIZE, DEFAULT_TEXTURE_SIZE, info["rgb"]))
            tex = _import_texture(unreal, png, DEFAULTS_FOLDER, info["name"], **settings)
            unreal.EditorAssetLibrary.set_metadata_tag(tex, DEFAULT_RGB_TAG, rgb_tag)
            unreal.EditorAssetLibrary.save_loaded_asset(tex, False)
        out[kind] = tex
    return out


def import_mask_textures(unreal: Any, mask_files: dict[str, str], slug: str,
                         mask_params: dict[str, str] = MASK_PARAMS) -> dict[str, Any]:
    """Import (or re-import over) the Blender masks as linear, clamped TC_MASKS textures."""
    folder = f"{CONTENT_ROOT}/{slug}"
    out: dict[str, Any] = {}
    for stem in mask_params:
        source = mask_files.get(stem)
        if not source or not Path(source).is_file():
            continue
        out[stem] = _import_texture(unreal, Path(source), folder, mask_asset_name(slug, stem), srgb=False,
                                    compression="TC_MASKS", clamp=True, stretch_pot=True)
    return out


class _Graph:
    """Small helper over MaterialEditingLibrary that lays nodes out in columns."""

    COL_W = 340
    ROW_H = 150

    def __init__(self, unreal: Any, material: Any, defaults: dict[str, Any]) -> None:
        self.u = unreal
        self.mat = material
        self.mel = unreal.MaterialEditingLibrary
        self.defaults = defaults
        self.rows: dict[int, int] = {}
        self.params = {p["name"]: p for p in landscape_material_parameters()}
        self.params.update({name: {"name": name, "kind": kind, "group": group, "default": default, "priority": i, "slot": None}
                            for i, (name, kind, group, default) in enumerate(GROUND_EXTRAS)})
        self.params.update({name: {"name": name, "kind": kind, "group": GROUP_GROUND_BLEND, "default": default,
                                   "priority": i, "slot": slot}
                            for i, (name, kind, default, slot) in enumerate(GROUND_BLEND_PARAMS)})
        self.cache: dict[Any, Any] = {}

    def node(self, cls: str, col: int, **props: Any) -> Any:
        y = self.rows.get(col, 0)
        self.rows[col] = y + self.ROW_H
        expr = self.mel.create_material_expression(self.mat, getattr(self.u, cls), -5200 + col * self.COL_W, y - 2400)
        for key, value in props.items():
            expr.set_editor_property(key, value)
        return expr

    def pin(self, value: Any, col: int) -> tuple[Any, str]:
        if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], str):
            return value
        if isinstance(value, (int, float)):
            key = ("const", float(value), col)
            if key not in self.cache:
                self.cache[key] = (self.node("MaterialExpressionConstant", col, r=float(value)), "")
            return self.cache[key]
        return (value, "")

    def link(self, src: Any, dst: Any, input_name: str, col: int) -> None:
        node, output = self.pin(src, col)
        if not self.mel.connect_material_expressions(node, output, dst, input_name):
            raise RuntimeError(f"Could not connect {node.get_name()}.{output!r} -> {dst.get_name()}.{input_name!r}")

    def op(self, cls: str, col: int, inputs: dict[str, Any], **props: Any) -> tuple[Any, str]:
        expr = self.node(cls, col, **props)
        for name, src in inputs.items():
            self.link(src, expr, name, col - 1)
        return (expr, "")

    def mul(self, a, b, col): return self.op("MaterialExpressionMultiply", col, {"A": a, "B": b})
    def add(self, a, b, col): return self.op("MaterialExpressionAdd", col, {"A": a, "B": b})
    def sub(self, a, b, col): return self.op("MaterialExpressionSubtract", col, {"A": a, "B": b})
    def div(self, a, b, col): return self.op("MaterialExpressionDivide", col, {"A": a, "B": b})
    def max(self, a, b, col): return self.op("MaterialExpressionMax", col, {"A": a, "B": b})
    def dot(self, a, b, col): return self.op("MaterialExpressionDotProduct", col, {"A": a, "B": b})
    def lerp(self, a, b, t, col): return self.op("MaterialExpressionLinearInterpolate", col, {"A": a, "B": b, "Alpha": t})
    def sat(self, x, col): return self.op("MaterialExpressionSaturate", col, {"Input": x})

    def clamp(self, x, lo: float, hi: float, col: int):
        return self.op("MaterialExpressionClamp", col, {"Input": x}, min_default=float(lo), max_default=float(hi))

    def mask(self, x, channels: str, col: int):
        flags = {c: c in channels for c in "rgba"}
        return self.op("MaterialExpressionComponentMask", col, {"Input": x}, **flags)

    def const3(self, rgb, col: int):
        return (self.node("MaterialExpressionConstant3Vector", col, constant=self.u.LinearColor(*rgb, 0.0)), "")

    def noise(self, position, scale: float, levels: int, col: int):
        return self.op("MaterialExpressionNoise", col, {"World Position": position}, scale=float(scale),
                       levels=int(levels), output_min=0.0, output_max=1.0, turbulence=False, quality=1,
                       noise_function=self.u.NoiseFunction.NOISEFUNCTION_SIMPLEX_TEX)

    def param(self, name: str):
        """Scalar/vector parameter node from the table (one node per name)."""
        if name in self.cache:
            return self.cache[name]
        p = self.params[name]
        common = {"parameter_name": name, "group": p["group"], "sort_priority": p["priority"]}
        if p["kind"] == "scalar":
            pin = (self.node("MaterialExpressionScalarParameter", 0, default_value=float(p["default"]), **common), "")
        elif p["kind"] == "vector":
            pin = (self.node("MaterialExpressionVectorParameter", 0, default_value=self.u.LinearColor(*p["default"]),
                             **common), "RGB")
        else:
            raise KeyError(f"{name} is not a scalar/vector parameter")
        self.cache[name] = pin
        return pin

    def texture(self, name: str, uv, col: int, clamp: bool = False) -> Any:
        """TextureSampleParameter2D with the slot's default texture, sampler type and shared sampler."""
        p = self.params[name]
        expr = self.node(
            "MaterialExpressionTextureSampleParameter2D", col,
            parameter_name=name, group=p["group"], sort_priority=p["priority"],
            texture=self.defaults[p["slot"]],
            sampler_type=getattr(self.u.MaterialSamplerType, SAMPLER_TYPES[p["slot"]]),
            # Shared world-group samplers lift the 16-sampler limit (up to 35 samples here).
            sampler_source=(self.u.SamplerSourceMode.SSM_CLAMP_WORLD_GROUP_SETTINGS if clamp
                            else self.u.SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS),
        )
        self.link(uv, expr, "UVs", col - 1)
        return expr

    # -- texturing that does not repeat --

    def cut(self, xyz, scale: float):
        """Offsets for two copies of a texture and the share of the second one, from slow noise.

        Each copy jumps to a new offset only where the other one fully covers it, so no seam ever shows.
        """
        key = ("cut", scale)
        if key not in self.cache:
            level = self.mul(self.noise(xyz, scale, 2, 1), 9.0, 2)
            even = self.mul(self.op("MaterialExpressionFloor", 4, {"Input": self.add(self.mul(level, 0.5, 2), 0.5, 3)}), 2.0, 5)
            odd = self.add(self.mul(self.op("MaterialExpressionFloor", 4, {"Input": self.mul(level, 0.5, 3)}), 2.0, 5), 1.0, 6)
            far = self.op("MaterialExpressionAbs", 8, {"Input": self.sub(level, odd, 7)})
            share = self.sat(self.add(self.mul(self.sub(0.5, far, 9), 1.8, 10), 0.5, 11), 12)
            step = (self.node("MaterialExpressionConstant2Vector", 1, r=0.371, g=0.613), "")
            self.cache[key] = (self.mul(even, step, 6), self.mul(odd, step, 7), share)
        return self.cache[key]

    def free(self, make, uv, cut, channel: str, col: int):
        """A texture sampled twice with ``cut`` offsets. ``make(uv, col)`` returns the sample node."""
        one, two, share = cut
        return self.lerp((make(self.add(uv, one, col - 1), col), channel), (make(self.add(uv, two, col - 1), col), channel),
                         share, col + 1)

    def free_tex(self, name: str, uv, cut, channel: str, col: int):
        return self.free(lambda at, c: self.texture(name, at, c), uv, cut, channel, col)

    def switch(self, true_pin, false_pin, col: int, name: str = USE_TEXTURES_PARAM):
        p = self.params[name]
        return self.op("MaterialExpressionStaticSwitchParameter", col, {"True": true_pin, "False": false_pin},
                       parameter_name=name, group=p["group"], sort_priority=p["priority"],
                       default_value=bool(p["default"]))

    def output(self, pin, prop: str) -> None:
        node, out = pin
        if not self.mel.connect_material_property(node, out, getattr(self.u.MaterialProperty, prop)):
            raise RuntimeError(f"Could not connect material output {prop}")


def _build_graph(unreal: Any, material: Any, defaults: dict[str, Any]) -> int:
    g = _Graph(unreal, material, defaults)
    world = g.node("MaterialExpressionWorldPosition", 0)
    world_xy, world_xyz = (world, "XY"), (world, "XYZ")

    # Shared low-frequency fields
    noise_macro = g.noise(world_xyz, MACRO_NOISE_SCALE, 3, 1)
    noise_detail = g.noise(world_xyz, DETAIL_NOISE_SCALE, 2, 1)
    macro_alpha = g.sat(g.mul(noise_macro, g.param("MacroBlendStrength"), 2), 3)
    variation = g.mul(g.lerp(0.80, 1.15, noise_macro, 2), g.lerp(0.93, 1.06, noise_detail, 2), 3)

    # Ground vs cliff: world normal Z with noise breakup so the transition is not a ruler line
    normal_z = g.mask((g.node("MaterialExpressionVertexNormalWS", 0), ""), "b", 1)
    breakup = g.mul(g.sub(noise_detail, 0.5, 2), CLIFF_BREAKUP, 3)
    slope_t = g.sat(g.mul(g.sub(g.param("RockStartNormalZ"), g.add(normal_z, breakup, 4), 5),
                          g.param("RockSharpness"), 6), 7)

    # World-aligned mask projection: uv = (world.xy - origin) / max(extent, 1), clamped
    origin = g.mask(g.param("LandscapeOriginXY"), "rg", 1)
    extent = g.max(g.mask(g.param("LandscapeExtentXY"), "rg", 1), 1.0, 2)
    mask_uv_pin = g.sat(g.div(g.sub(world_xy, origin, 2), extent, 3), 4)
    m_path = (g.texture("Mask_Path", mask_uv_pin, 5, clamp=True), "R")
    m_shore = (g.texture("Mask_Shoreline", mask_uv_pin, 5, clamp=True), "R")
    m_moist = (g.texture("Mask_Moisture", mask_uv_pin, 5, clamp=True), "R")
    m_flow = (g.texture("Mask_Flow", mask_uv_pin, 5, clamp=True), "R")
    m_talus = (g.texture("Mask_Talus", mask_uv_pin, 5, clamp=True), "R")
    pixel_depth = (g.node("MaterialExpressionPixelDepth", 0), "")
    far_fade = g.sat(
        g.div(
            g.sub(pixel_depth, g.param("FarBlendStartCm"), 2),
            g.max(g.sub(g.param("FarBlendEndCm"), g.param("FarBlendStartCm"), 2), 100.0, 3),
            4,
        ),
        5,
    )
    far_alpha = g.sat(g.lerp(macro_alpha, 0.85, g.mul(far_fade, g.param("MacroBlendStrength"), 6), 7), 8)

    luma = g.const3(LUMA, 1)
    macro_tiling = g.param("MacroTilingScale")
    tint_strength = g.param("TextureTintStrength")
    flat_normal = g.const3((0.0, 0.0, 1.0), 9)

    layer_out: dict[str, dict[str, Any]] = {}
    for layer in LAYERS:
        tint = g.param(f"{layer}_Tint")
        rough_mult = g.param(f"{layer}_RoughnessMult")
        uv_near = g.mul(world_xy, g.param(f"{layer}_Tiling"), 2)
        uv_far = g.mul(uv_near, g.mul(macro_tiling, g.lerp(1.0, g.param("FarTilingScale"), far_fade, 3), 3), 4)

        bc_near = g.texture(f"{layer}_BaseColor", uv_near, 4)
        bc_far = g.texture(f"{layer}_BaseColor", uv_far, 4)
        n_near = g.texture(f"{layer}_Normal", uv_near, 4)
        n_far = g.texture(f"{layer}_Normal", uv_far, 4)
        orm = g.texture(f"{layer}_ORM", uv_near, 4)
        orm_far = g.texture(f"{layer}_ORM", uv_far, 4)

        # Textured: dual-scale samples blended by macro noise + camera distance fade; tint is luminance-normalised
        tint_hue = g.div(tint, g.max(g.dot(tint, luma, 5), 0.02, 6), 7)
        tint_factor = g.lerp(1.0, tint_hue, tint_strength, 8)
        bc_tex = g.mul(g.lerp((bc_near, "RGB"), (bc_far, "RGB"), far_alpha, 5), tint_factor, 9)
        n_tex = g.lerp((n_near, "RGB"), (n_far, "RGB"), far_alpha, 5)
        r_tex = g.mul(g.lerp((orm, "G"), (orm_far, "G"), far_alpha, 5), rough_mult, 6)
        ao_tex = g.lerp((orm, "R"), (orm_far, "R"), far_alpha, 5)
        # Height, same macro blend as BaseColor: ORDp B channel, or the layer's own _H map (R).
        h_orm = g.lerp((orm, "B"), (orm_far, "B"), far_alpha, 5)
        h_near = g.texture(f"{layer}_Height", uv_near, 4)
        h_far = g.texture(f"{layer}_Height", uv_far, 4)
        h_map = g.lerp((h_near, "R"), (h_far, "R"), far_alpha, 5)
        h_tex = g.switch(h_orm, h_map, 6, name=f"{layer}_{HEIGHT_SWITCH_SUFFIX}")

        # Untextured fallback: BiomeSpec tint with procedural macro/detail variation
        bc_flat = g.mul(tint, variation, 5)
        r_flat = g.mul(UNTEXTURED_ROUGHNESS[layer], rough_mult, 5)

        # Textured only when both the global UseTextures and this layer's <Layer>_UseTextures are on.
        textured = f"{layer}_{LAYER_TEXTURED_SUFFIX}"
        pairs = {"bc": (bc_tex, bc_flat), "n": (n_tex, flat_normal), "r": (r_tex, r_flat),
                 "ao": (ao_tex, 1.0), "h": (h_tex, NEUTRAL_HEIGHT)}
        layer_out[layer] = {key: g.switch(g.switch(tex, flat, 9, name=textured), flat, 10)
                            for key, (tex, flat) in pairs.items()}

    # Layer stack: Ground -> Cliff (slope + talus apron) -> Path (mask) -> Shoreline (mask)
    rock_mix = g.sat(g.add(slope_t, g.mul(m_talus, g.param("TalusBlendStrength"), 9), 10), 10)
    blended: dict[str, Any] = {}
    for key in ("bc", "n", "r", "ao", "h"):
        v = g.lerp(layer_out["Ground"][key], layer_out["Cliff"][key], rock_mix, 11)
        v = g.lerp(v, layer_out["Path"][key], m_path, 12)
        blended[key] = g.lerp(v, layer_out["Shoreline"][key], m_shore, 13)

    # Shoreline wetness + damp/flow pockets
    wet = g.mul(m_shore, g.param("ShorelineWetness"), 12)
    damp_mask = g.sat(g.add(m_moist, g.mul(m_flow, g.param("FlowWetnessStrength"), 11), 12), 12)
    wet_darken = g.lerp(1.0, g.param("WetDarkenFactor"), wet, 13)
    moist_darken = g.lerp(1.0, g.param("MoistureDarken"), damp_mask, 13)
    base_color = g.mul(g.mul(blended["bc"], wet_darken, 14), moist_darken, 15)
    damp_rough = g.mul(blended["r"], g.lerp(1.0, g.param("MoistureRoughnessMult"), damp_mask, 13), 14)
    dry_rough = g.max(damp_rough, g.param("DryRoughnessMin"), 14)
    roughness = g.clamp(g.lerp(dry_rough, g.param("WetRoughness"), wet, 15), *ROUGHNESS_CLAMP, 16)
    specular = g.lerp(g.param("DrySpecular"), 0.5, wet, 15)
    displacement = g.lerp(NEUTRAL_HEIGHT, blended["h"], g.param("DisplacementStrength"), 14)

    g.output(base_color, "MP_BASE_COLOR")
    g.output(blended["n"], "MP_NORMAL")
    g.output(roughness, "MP_ROUGHNESS")
    g.output(specular, "MP_SPECULAR")
    g.output(blended["ao"], "MP_AMBIENT_OCCLUSION")
    g.output(displacement, "MP_DISPLACEMENT")
    rvt_cls = getattr(unreal, "MaterialExpressionRuntimeVirtualTextureOutput", None)
    if rvt_cls is not None:
        try:
            rvt_out = g.node("MaterialExpressionRuntimeVirtualTextureOutput", 18)
            g.link(g.switch(base_color, g.const3((0.0, 0.0, 0.0), 17), 17, name=ENABLE_RVT_PARAM), rvt_out, "BaseColor")
            g.link(specular, rvt_out, "Specular")
            g.link(roughness, rvt_out, "Roughness")
            g.link(blended["n"], rvt_out, "Normal")
        except Exception:
            pass
    return unreal.MaterialEditingLibrary.get_num_material_expressions(material)


def ground_fields(g: _Graph, world: Any, *, ecology=False) -> dict[str, Any]:
    """Noise, slope and distance that the ground shaders share. Same numbers everywhere, so neighbours agree."""
    xyz = (world, "XYZ")
    patch_xyz = g.mul(xyz, g.max(g.param("EcologyMacroScale"), 0.05, 1), 2) if ecology else xyz
    depth = (g.node("MaterialExpressionPixelDepth", 0), "")
    return {"xy": (world, "XY"), "xyz": xyz, "up": g.mask((g.node("MaterialExpressionVertexNormalWS", 0), ""), "b", 1),
            "broad": g.noise(xyz, 0.00022, 3, 1), "patch": g.noise(patch_xyz, 0.0011, 3, 1), "fine": g.noise(xyz, 0.006, 3, 1),
            "off": g.sat(g.div(depth, 7000.0, 1), 2), "cut": g.cut(xyz, 0.0009), "cut_mid": g.cut(xyz, 0.00025)}


def tone(g: _Graph, f: dict[str, Any], col: int) -> Any:
    """Slow drifts of light, dark, warm and cool, so no two places look the same."""
    light = g.mul(g.lerp(0.74, 1.24, f["broad"], 2), g.mul(g.lerp(0.84, 1.15, f["patch"], 2), g.lerp(0.92, 1.08, f["fine"], 2), 3), 4)
    warm = g.lerp(g.const3((1.07, 1.0, 0.90), 1), g.const3((0.94, 1.0, 1.06), 1), f["patch"], 2)
    return g.lerp(1.0, g.mul(light, warm, 5), g.param("VariationStrength"), col)


def tinted(g: _Graph, layer: str) -> Any:
    tint = g.param(f"{layer}_Tint")
    hue = g.div(tint, g.max(g.dot(tint, g.const3(LUMA, 1), 5), 0.02, 6), 7)
    return g.lerp(1.0, hue, g.param("TextureTintStrength"), 8)


def flat_layer(g: _Graph, f: dict[str, Any], layer: str, *, mid: bool, height: bool = True) -> dict[str, Any]:
    """One surface laid over the land from above, without visible repeats."""
    uv = g.mul(f["xy"], g.param(f"{layer}_Tiling"), 2)
    out = {"bc": g.free_tex(f"{layer}_BaseColor", uv, f["cut"], "RGB", 4), "n": g.free_tex(f"{layer}_Normal", uv, f["cut"], "RGB", 4)}
    if mid:  # a larger copy takes over with distance and in patches
        # Recognisable leaves need a much smaller scale change than generic soil.
        wide = g.mul(uv, g.param("GroundB_MacroScale") if layer == GROUND_BLEND_LAYER else 0.23, 3)
        share = g.sat(g.add(g.mul(f["off"], 0.5, 3), g.mul(f["patch"], g.param("MacroBlendStrength"), 3), 4), 5)
        for key, slot in (("bc", "BaseColor"), ("n", "Normal")):
            out[key] = g.lerp(out[key], g.free_tex(f"{layer}_{slot}", wide, f["cut_mid"], "RGB", 4), share, 6)
    orm = f"{layer}_ORM"
    out["r"], out["ao"] = g.free_tex(orm, uv, f["cut"], "G", 4), g.free_tex(orm, uv, f["cut"], "R", 4)
    if height:
        out["h"] = g.switch(g.free_tex(orm, uv, f["cut"], "B", 4), g.free_tex(f"{layer}_Height", uv, f["cut"], "R", 4), 6,
                            name=f"{layer}_{HEIGHT_SWITCH_SUFFIX}")
    out["bc"] = g.mul(out["bc"], tinted(g, layer), 9)
    out["r"] = g.mul(out["r"], g.param(f"{layer}_RoughnessMult"), 7)
    return out


def side_layer(g: _Graph, f: dict[str, Any], layer: str) -> dict[str, Any]:
    """A steep surface textured from the side: laid from above it would smear down the slope."""
    facing = (g.node("MaterialExpressionVertexNormalWS", 0), "")
    ax, ay = (g.op("MaterialExpressionAbs", 2, {"Input": g.mask(facing, c, 1)}) for c in "rg")
    turn = g.sat(g.add(g.mul(g.sub(ax, ay, 3), 4.0, 4), 0.5, 5), 6)
    tiling, z = g.param(f"{layer}_Tiling"), g.mask(f["xyz"], "b", 1)

    def both(slot: str, channel: str) -> Any:
        sides = [g.free_tex(f"{layer}_{slot}", g.mul(g.op("MaterialExpressionAppendVector", 2, {
            "A": g.mask(f["xyz"], axis, 1), "B": z}), tiling, 3), f["cut"], channel, 4) for axis in "rg"]
        return g.lerp(sides[0], sides[1], turn, 7)

    return {"bc": g.mul(both("BaseColor", "RGB"), tinted(g, layer), 9), "n": both("Normal", "RGB"),
            "r": g.mul(both("ORM", "G"), g.param(f"{layer}_RoughnessMult"), 8), "ao": both("ORM", "R"),
            "h": g.switch(both("ORM", "B"), both("Height", "R"), 8, name=f"{layer}_{HEIGHT_SWITCH_SUFFIX}")}


def covered(g: _Graph, f: dict[str, Any], color: Any, col: int) -> Any:
    """Tint the ground like the plants on it, more with distance, so nothing changes where they stop being drawn."""
    level = g.sat(g.mul(g.sub(f["up"], 0.76, 2), 6.0, 3), 4)
    share = g.mul(g.mul(level, g.param("CoverAmount"), 5), g.mul(g.lerp(0.45, 1.0, f["off"], 3), g.lerp(0.55, 1.0, f["patch"], 2), 4), 6)
    plants = g.mul(g.param("CoverColor"), g.mul(g.lerp(0.55, 1.45, f["fine"], 2), g.lerp(0.75, 1.25, f["broad"], 2), 3), 4)
    return g.lerp(color, plants, share, col)


def _mpc_param(g: _Graph, param_name: str) -> Any | None:
    """Read a scalar parameter from MPC_AIBiome_SeasonSnow when the asset exists."""
    key = ("mpc", param_name)
    if key in g.cache:
        return g.cache[key]
    expr_cls = getattr(g.u, "MaterialExpressionCollectionParameter", None)
    if expr_cls is None or not g.u.EditorAssetLibrary.does_asset_exist(SEASON_MPC_PATH):
        g.cache[key] = None
        return None
    mpc = g.u.EditorAssetLibrary.load_asset(SEASON_MPC_PATH)
    if mpc is None:
        g.cache[key] = None
        return None
    try:
        node = g.node("MaterialExpressionCollectionParameter", 0, collection=mpc, parameter_name=g.u.Name(param_name))
        g.cache[key] = (node, "")
    except Exception:
        g.cache[key] = None
    return g.cache[key]


def weathered(g: _Graph, f: dict[str, Any], s: dict[str, Any], col: int, *, puddles: bool = True) -> dict[str, Any]:
    """Rain darkens and glosses, puddles fill level ground, snow settles on what faces up, dust dulls. ``s``: bc, n, r, spec."""
    wet, snow, dust, up = g.param("Wetness"), g.param("Snow"), g.param("Dust"), f["up"]
    mpc_snow = _mpc_param(g, "SnowAmount")
    mpc_wet = _mpc_param(g, "Wetness")
    mpc_dust = _mpc_param(g, "DustAmount")
    if mpc_snow is not None:
        snow = g.max(snow, mpc_snow, 1)
    if mpc_wet is not None:
        wet = g.max(wet, mpc_wet, 1)
    if mpc_dust is not None:
        dust = g.max(dust, mpc_dust, 1)
    flat = g.const3((0.0, 0.0, 1.0), 2)
    out = dict(s)
    haze = g.mul(g.mul(dust, 0.75, 1), g.mul(g.sat(g.mul(g.sub(up, 0.35, 2), 1.8, 3), 4), g.lerp(0.5, 1.0, f["patch"], 2), 5), 6)
    out["bc"] = g.lerp(out["bc"], g.mul(g.param("DustColor"), g.lerp(0.8, 1.15, f["fine"], 2), 3), haze, col)
    out["r"] = g.lerp(out["r"], 0.95, haze, col)
    out["bc"] = g.mul(out["bc"], g.lerp(1.0, 0.52, wet, 2), col + 1)
    out["r"] = g.lerp(out["r"], g.mul(out["r"], 0.45, col), wet, col + 1)
    if puddles:
        low = g.add(g.mul(f["patch"], 0.65, 2), g.mul(f["broad"], 0.35, 2), 3)
        pool = g.mul(g.sat(g.mul(g.sub(low, g.lerp(0.95, 0.56, wet, 2), 4), 14.0, 5), 6), g.sat(g.mul(g.sub(up, 0.965, 2), 60.0, 3), 4), 7)
        pool = g.mul(pool, g.sat(g.mul(wet, 5.0, 2), 3), 8)
        out["bc"] = g.lerp(out["bc"], g.mul(out["bc"], 0.45, col + 1), pool, col + 2)
        out["r"], out["n"] = g.lerp(out["r"], 0.06, pool, col + 2), g.lerp(out["n"], flat, pool, col + 2)
    # Snow starts in patches on level ground, then joins up and climbs steeper faces.
    grip = g.sat(g.mul(g.sub(up, g.lerp(0.86, 0.52, snow, 2), 3), 7.0, 4), 5)
    patches = g.add(g.mul(f["patch"], 0.6, 2), g.mul(f["fine"], 0.4, 2), 3)
    white = g.mul(g.sat(g.mul(g.sub(patches, g.lerp(0.95, -0.15, snow, 2), 4), 6.0, 5), 6), grip, 7)
    dry = g.sat(g.div(g.sub(g.mask(f["xyz"], "b", 1), g.param("SnowFloor"), 2), 25.0, 3), 4)
    white = g.mul(white, g.mul(g.sat(g.mul(snow, 8.0, 2), 3), dry, 5), 8)
    out["bc"] = g.lerp(out["bc"], g.mul(g.const3((0.78, 0.82, 0.88), 1), g.lerp(0.93, 1.05, f["fine"], 2), 3), white, col + 3)
    out["r"], out["n"] = g.lerp(out["r"], 0.72, white, col + 3), g.lerp(out["n"], flat, g.mul(white, 0.75, 9), col + 3)
    return out


def _surface_response(g, uv, moisture, flow, ragged, distance):
    """Reuse the two ground scans and patch field. Clearing falloff approximates woodland shade."""
    for i, name in enumerate(ECOLOGY_MASKS.values()):
        g.params[name] = dict(group=GROUP_BOUNDS, priority=7 + i, slot="mask")
    clearing = (g.texture("Mask_Clearing", uv, 5, clamp=True), "R")
    curvature = (g.texture("Mask_Curvature", uv, 5, clamp=True), "R")
    # The exported Laplacian is positive in a bowl, with flat encoded at 0.5.
    dip = g.sat(g.mul(g.sub(curvature, 0.5, 6), 2.0, 7), 8)
    water = g.sat(g.add(moisture, g.mul(g.max(flow, dip, 9), 0.45, 10), 11), 12)
    patch = g.sat(g.mul(g.sub(ragged, 0.20, 5), 1.7, 6), 7)
    woodland = g.sub(1.0, clearing, 6)
    edge = g.mul(g.mul(clearing, woodland, 7), 4.0, 8)
    shade = g.sat(g.add(g.mul(woodland, g.lerp(0.52, 1.0, patch, 8), 9),
                        g.mul(edge, g.sub(patch, 0.35, 8), 9), 10), 11)
    strength = g.sat(g.param("EcologyStrength"), 1)
    damp = g.sat(g.add(water, g.mul(shade, 0.70, 12), 13), 14)
    humus = g.mul(g.sat(g.param("HumusStrength"), 1), g.max(damp, shade, 15), 16)
    # Recolour the scan by luminance so orange soil cannot dominate the distant
    # meadow. Keep more of the original colour and leaf detail close to the lens.
    olive = g.lerp(g.const3(MEADOW_TURF, 1), g.const3(WOODLAND_MOSS, 1), humus, 17)
    wet = g.mul(g.sat(g.param("DampPatchStrength"), 1), damp, 15)
    tint = g.mul(olive, g.lerp(1.0, 0.68, wet, 16), 18)
    coverage = g.lerp(0.42, 0.84, distance, 6)
    blend = g.mul(strength, g.max(coverage, humus, 17), 18)
    leaves = g.mul(g.sub(shade, 0.38, 12), g.mul(strength, g.param("LeafAccumulationStrength"), 2), 13)
    return leaves, tint, blend, g.mul(g.mul(wet, strength, 16), 0.18, 17)


def _build_ground(unreal: Any, material: Any, defaults: dict[str, Any], ecology=None, stream=False) -> int:
    """The material of generated landscapes: the same layers, masks and parameters as the master, better shaded."""
    g = _Graph(unreal, material, defaults)
    world = g.node("MaterialExpressionWorldPosition", 0)
    for i, (name, value) in enumerate((ecology or {}).items()):
        g.params[name] = dict(kind="scalar", group="10. Surface Ecology", priority=i, default=value)
    f = ground_fields(g, world, ecology=bool(ecology))
    breakup = g.add(g.mul(g.sub(f["fine"], 0.5, 2), 0.14, 3), g.mul(g.sub(f["patch"], 0.5, 2), 0.16, 3), 4)
    slope_t = g.sat(g.mul(g.sub(g.param("RockStartNormalZ"), g.add(f["up"], breakup, 5), 6), g.param("RockSharpness"), 7), 8)
    origin = g.mask(g.param("LandscapeOriginXY"), "rg", 1)
    extent = g.max(g.mask(g.param("LandscapeExtentXY"), "rg", 1), 1.0, 2)
    uv = g.sat(g.div(g.sub(f["xy"], origin, 2), extent, 3), 4)
    m_path, m_shore, m_moist, m_flow, m_talus = (
        (g.texture(n, uv, 5, clamp=True), "R")
        for n in ("Mask_Path", "Mask_Shoreline", "Mask_Moisture", "Mask_Flow", "Mask_Talus")
    )

    flat_normal, variation = g.const3((0.0, 0.0, 1.0), 9), tone(g, f, 6)
    layers: dict[str, dict[str, Any]] = {}
    for layer in LAYERS:
        tex = side_layer(g, f, layer) if layer == "Cliff" else flat_layer(g, f, layer, mid=layer == "Ground")
        plain = {"bc": g.param(f"{layer}_Tint"), "n": flat_normal, "ao": 1.0, "h": NEUTRAL_HEIGHT,
                 "r": g.mul(UNTEXTURED_ROUGHNESS[layer], g.param(f"{layer}_RoughnessMult"), 5)}
        layers[layer] = {k: g.switch(g.switch(tex[k], plain[k], 10, name=f"{layer}_{LAYER_TEXTURED_SUFFIX}"), plain[k], 11)
                         for k in plain}
    soil = layers["Ground"]
    grey = g.dot(soil["bc"], g.const3(LUMA, 1), 11)
    soil["bc"] = g.mul(g.lerp(soil["bc"], grey, g.param("SoilDesaturation"), 11), g.param("SoilValue"), 12)
    # Patches a few metres wide, computed in world space so they hold at any distance.
    second = flat_layer(g, f, GROUND_BLEND_LAYER, mid=True, height=False)
    ragged = g.add(f["patch"], g.mul(g.sub(f["fine"], 0.5, 2), 0.5, 3), 4)
    amount = g.param("GroundB_Amount")
    if ecology:
        leaves, tint, blend, soften = _surface_response(g, uv, m_moist, m_flow, ragged, f["off"])
        amount = g.sat(g.add(amount, leaves, 14), 15)
    share = g.sat(g.add(g.mul(g.sub(ragged, g.sub(1.0, amount, 4), 5), 4.0, 6), 0.5, 7), 8)
    if stream:
        # Suppress dry fallen-leaf secondary layer (GroundB) inside the wet creek bed so it doesn't tile underwater.
        share = g.mul(share, g.sub(1.0, g.mul(m_shore, 0.85, 8), 8), 9)
    for key in ("bc", "n", "r", "ao"):
        soil[key] = g.switch(g.lerp(soil[key], second[key], share, 12), soil[key], 12, name=GROUND_BLEND_SWITCH)
    soil["bc"] = covered(g, f, g.mul(soil["bc"], variation, 12), 13)
    if ecology:
        value = g.dot(soil["bc"], g.const3(LUMA, 1), 14)
        soil["bc"] = g.lerp(soil["bc"], g.mul(value, tint, 19), blend, 20)
    for layer in ("Cliff", "Path"):
        layers[layer]["bc"] = g.mul(layers[layer]["bc"], variation, 12)

    mix = {}
    rock_mix = g.sat(g.add(slope_t, g.mul(m_talus, g.param("TalusBlendStrength"), 9), 10), 10)
    for key in ("bc", "n", "r", "ao", "h"):
        v = g.lerp(layers["Ground"][key], layers["Cliff"][key], rock_mix, 14)
        base_mix = g.lerp(v, layers["Path"][key], m_path, 15)
        # Beside a stream the Shoreline layer is unwired: keep the textured forest floor and let
        # Mask_Shoreline darken and polish it instead of painting a flat sand tint.
        mix[key] = base_mix if stream else g.lerp(base_mix, layers["Shoreline"][key], m_shore, 16)
    if stream:
        # Organic ragged wet-shoreline transition driven by Mask_Shoreline (water_proximity) + existing ragged noise.
        wet_edge = g.sat(g.add(m_shore, g.mul(g.sub(ragged, 0.5, 11), g.mul(m_shore, 0.45, 11), 12), 12), 12)
        wet = g.mul(wet_edge, g.param("ShorelineWetness"), 13)
    else:
        wet = g.mul(m_shore, g.param("ShorelineWetness"), 12)
    damp_mask = g.sat(g.add(m_moist, g.mul(m_flow, g.param("FlowWetnessStrength"), 11), 12), 12)
    damp = g.mul(g.lerp(1.0, g.param("WetDarkenFactor"), wet, 13), g.lerp(1.0, g.param("MoistureDarken"), damp_mask, 13), 14)
    rough = g.max(g.mul(mix["r"], g.lerp(1.0, g.param("MoistureRoughnessMult"), damp_mask, 13), 17), g.param("DryRoughnessMin"), 18)
    if ecology:
        soil_weight = g.mul(g.sub(1.0, rock_mix, 11), g.sub(1.0, m_path, 6), 12)
        rough = g.sub(rough, g.mul(soften, soil_weight, 18), 19)
    s = weathered(g, f, {"bc": g.mul(mix["bc"], damp, 17), "n": mix["n"], "r": g.lerp(rough, g.param("WetRoughness"), wet, 19)}, 20)
    g.output(s["bc"], "MP_BASE_COLOR")
    g.output(s["n"], "MP_NORMAL")
    g.output(g.clamp(s["r"], *ROUGHNESS_CLAMP, 24), "MP_ROUGHNESS")
    g.output(g.pin(0.5, 24), "MP_SPECULAR")
    g.output(mix["ao"], "MP_AMBIENT_OCCLUSION")
    g.output(g.lerp(NEUTRAL_HEIGHT, mix["h"], g.param("DisplacementStrength"), 17), "MP_DISPLACEMENT")
    return unreal.MaterialEditingLibrary.get_num_material_expressions(material)


def ensure_ground_material(unreal: Any, defaults: dict[str, Any] | None = None, force: bool = False) -> Any:
    """Create or update the landscape material of generated biomes."""
    return _ensure_ground(unreal, defaults, force, GROUND_MATERIAL_NAME, GROUND_BUILD_VERSION, None)[0]


def ensure_reference_ground(unreal, defaults, ecology, force=False, stream=False):
    name, version = ((STREAM_GROUND_NAME, STREAM_GROUND_VERSION) if stream
                     else (REFERENCE_GROUND_NAME, REFERENCE_GROUND_VERSION))
    return _ensure_ground(unreal, defaults, force, name, version, ecology, stream)


def _ensure_ground(unreal, defaults, force, name, version, ecology, stream=False):
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    mat, created = _get_or_create(unreal, name, unreal.Material, unreal.MaterialFactoryNew())
    if not created and not force and eal.get_metadata_tag(mat, VERSION_TAG) == version:
        return mat, False
    mel.delete_all_material_expressions(mat)
    configure_tessellation(unreal, mat)
    count = _build_ground(unreal, mat, defaults or ensure_default_textures(unreal), ecology, stream)
    errors = list(mel.recompile_material(mat) or []) if ecology else compile_errors(unreal, mat)
    LAST_COMPILE_ERRORS[:] = errors
    if ecology and (errors or mel.get_material_error_expressions(mat)):
        raise RuntimeError(f"{name} failed to compile: {errors}")
    eal.set_metadata_tag(mat, VERSION_TAG, version)
    eal.save_loaded_asset(mat, False)
    _log(f"Built {name} v{version} ({count} expressions, {len(errors)} compile errors).")
    for err in errors:
        _log(f"  material error: {err}")
    return mat, True


def copy_ground(unreal: Any, source: Any, target: Any) -> None:
    """Give another material instance everything the ground next to it is shaded with."""
    mel = unreal.MaterialEditingLibrary
    for name in SHARED_TEXTURES:
        tex = mel.get_material_instance_texture_parameter_value(source, name)
        if tex is not None:
            mel.set_material_instance_texture_parameter_value(target, name, tex)
    for name in SHARED_SCALARS:
        mel.set_material_instance_scalar_parameter_value(target, name, mel.get_material_instance_scalar_parameter_value(source, name))
    for name in SHARED_VECTORS:
        mel.set_material_instance_vector_parameter_value(target, name, mel.get_material_instance_vector_parameter_value(source, name))


def _get_or_create(unreal: Any, name: str, cls: Any, factory: Any) -> tuple[Any, bool]:
    path = f"{CONTENT_ROOT}/{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        return unreal.EditorAssetLibrary.load_asset(path), False
    return unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, CONTENT_ROOT, cls, factory), True


def configure_tessellation(unreal: Any, mat: Any) -> bool:
    """Nanite tessellation + displacement scaling (UE 5.4+). Returns False on engines without it."""
    try:
        mat.set_editor_property("enable_tessellation", True)
        scaling = mat.get_editor_property("displacement_scaling")
        scaling.set_editor_property("magnitude", DISPLACEMENT_MAGNITUDE_CM)
        scaling.set_editor_property("center", DISPLACEMENT_CENTER)
        mat.set_editor_property("displacement_scaling", scaling)
        return True
    except Exception as exc:
        _log(f"Nanite tessellation settings unavailable on this engine ({exc}); displacement output is ignored.")
        return False


def build_master_material(unreal: Any, defaults: dict[str, Any] | None = None, force: bool = False) -> tuple[Any, bool]:
    """Create or rebuild M_AIBiome_Landscape_Auto. Returns (material, rebuilt)."""
    mat, created = _get_or_create(unreal, MASTER_MATERIAL_NAME, unreal.Material, unreal.MaterialFactoryNew())
    eal = unreal.EditorAssetLibrary
    recorded = eal.get_metadata_tag(mat, VERSION_TAG)
    if not created and not force and not needs_rebuild(recorded):
        if recorded != MATERIAL_BUILD_VERSION:
            _log(f"{MASTER_MATERIAL_NAME} is v{recorded}, newer than this script (v{MATERIAL_BUILD_VERSION}); "
                 f"kept as is. Re-export the pack to update its scripts.")
        return mat, False
    defaults = defaults or ensure_default_textures(unreal)
    mel = unreal.MaterialEditingLibrary
    mel.delete_all_material_expressions(mat)
    mat.set_editor_property("use_material_attributes", False)
    configure_tessellation(unreal, mat)
    count = _build_graph(unreal, mat, defaults)
    eal.set_metadata_tag(mat, VERSION_TAG, MATERIAL_BUILD_VERSION)
    errors = compile_errors(unreal, mat)
    LAST_COMPILE_ERRORS[:] = errors
    eal.save_loaded_asset(mat, False)
    _log(f"Built {MASTER_MATERIAL_NAME} v{MATERIAL_BUILD_VERSION} ({count} expressions, {len(errors)} compile errors).")
    for err in errors:
        _log(f"  material error: {err}")
    return mat, True


def compile_errors(unreal: Any, mat: Any) -> list[str]:
    """Recompile and return error strings (UE 5.9 returns them from recompile_material)."""
    mel = unreal.MaterialEditingLibrary
    try:
        result = mel.recompile_material(mat)
    except Exception as exc:  # e.g. -nullrhi: the editor compiles it on first use instead
        _log(f"{mat.get_name()} will compile on first use ({exc}).")
        return []
    errors = [str(e) for e in (result or [])]
    try:
        nodes = mel.get_material_error_expressions(mat)
        errors = [f"{n.get_name() if n else 'material'}: {e}" for n, e in zip(nodes, errors)] or errors
    except Exception:
        pass
    return errors


def ensure_active_instance(unreal: Any, master: Any) -> Any:
    mi, _ = _get_or_create(unreal, ACTIVE_INSTANCE_NAME, unreal.MaterialInstanceConstant,
                           unreal.MaterialInstanceConstantFactoryNew())
    if mi.get_editor_property("parent") != master:
        unreal.MaterialEditingLibrary.set_material_instance_parent(mi, master)
    return mi


def biome_instance_path(slug: str) -> str:
    return f"{CONTENT_ROOT}/{slug}/MI_{slug}_Landscape"


def ensure_biome_instance(unreal: Any, master: Any, slug: str, *, reference=False) -> Any:
    """This biome's own landscape instance, so biomes in other levels keep their look.

    A new one starts as a copy of the shared instance, which carries the surfaces already wired in this project.
    Only reference imports pass an isolated ground master directly.
    """
    if not reference:
        master = ensure_ground_material(unreal)
    eal = unreal.EditorAssetLibrary
    path = biome_instance_path(slug)
    if eal.does_asset_exist(path):
        mi = eal.load_asset(path)
    elif eal.does_asset_exist(f"{CONTENT_ROOT}/{ACTIVE_INSTANCE_NAME}"):
        mi = eal.duplicate_asset(f"{CONTENT_ROOT}/{ACTIVE_INSTANCE_NAME}", path)
    else:
        folder, name = path.rsplit("/", 1)
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    if mi is None:
        raise RuntimeError(f"Could not create {path}.")
    if mi.get_editor_property("parent") != master:
        unreal.MaterialEditingLibrary.set_material_instance_parent(mi, master)
    return mi


def landscape_instance(unreal: Any, landscape: Any) -> Any:
    """The material instance a landscape uses right now, or None."""
    mat = landscape.get_editor_property("landscape_material") if landscape is not None else None
    return mat if isinstance(mat, unreal.MaterialInstanceConstant) else None


def layer_texture_overrides(mi: Any) -> dict[str, str]:
    """Layer texture slots the user has overridden on the instance (e.g. Megascans from Fab)."""
    names = set(layer_texture_parameter_names())
    out: dict[str, str] = {}
    for value in mi.get_editor_property("texture_parameter_values"):
        name = str(value.get_editor_property("parameter_info").get_editor_property("name"))
        tex = value.get_editor_property("parameter_value")
        if name in names and tex is not None:
            out[name] = tex.get_path_name()
    return out


def layer_switch_overrides(unreal: Any, mi: Any) -> dict[str, bool]:
    """Current value of every per-layer switch (HeightFromORM, UseTextures) on the instance."""
    mel = unreal.MaterialEditingLibrary
    out: dict[str, bool] = {}
    for name in layer_switch_parameter_names():
        try:
            out[name] = bool(mel.get_material_instance_static_switch_parameter_value(mi, name))
        except Exception:
            pass
    return out


def layer_unwired_updates(layer: str) -> dict[str, dict[str, Any]]:
    """A layer the catalog has no surface for: keep it procedural (tinted) even with UseTextures on."""
    return {"textures": {}, "scalars": {}, "switches": {f"{layer}_{LAYER_TEXTURED_SUFFIX}": False}, "reset_height": False}


def apply_layer_wiring(unreal: Any, mi: Any, wiring: dict[str, dict[str, Any]],
                       defaults: dict[str, Any] | None = None) -> None:
    """Write one layer's textures, tiling and height switch (from layer_wiring_updates)."""
    mel = unreal.MaterialEditingLibrary
    for name, path in wiring["textures"].items():
        tex = unreal.EditorAssetLibrary.load_asset(path) if isinstance(path, str) else path
        if tex is None:
            raise RuntimeError(f"Texture {path} not found for {name}")
        mel.set_material_instance_texture_parameter_value(mi, name, tex)
    for name, value in wiring["scalars"].items():
        mel.set_material_instance_scalar_parameter_value(mi, name, float(value))
    for name, value in wiring["switches"].items():
        mel.set_material_instance_static_switch_parameter_value(mi, name, bool(value))
        if wiring.get("reset_height") and name.endswith(HEIGHT_SWITCH_SUFFIX):
            layer = name[: -len(HEIGHT_SWITCH_SUFFIX) - 1]
            neutral = (defaults or {}).get("height")
            if neutral is not None:  # forget a previous surface's _H map
                mel.set_material_instance_texture_parameter_value(mi, f"{layer}_Height", neutral)


def apply_instance_updates(unreal: Any, mi: Any, updates: dict[str, dict[str, Any]],
                           textures: dict[str, Any]) -> dict[str, Any]:
    """Write bounds, masks, tints and wetness; never touches layer texture slots or height switches."""
    mel = unreal.MaterialEditingLibrary
    before = layer_texture_overrides(mi)
    switches_before = layer_switch_overrides(unreal, mi)
    for name, value in updates["vectors"].items():
        mel.set_material_instance_vector_parameter_value(mi, name, unreal.LinearColor(*value))
    for name, value in updates["scalars"].items():
        mel.set_material_instance_scalar_parameter_value(mi, name, float(value))
    for name, tex in textures.items():
        mel.set_material_instance_texture_parameter_value(mi, name, tex)
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)
    after = layer_texture_overrides(mi)
    switches_after = layer_switch_overrides(unreal, mi)
    try:
        use_textures = bool(mel.get_material_instance_static_switch_parameter_value(mi, USE_TEXTURES_PARAM))
    except Exception:
        use_textures = None
    if after and use_textures is False:
        _log(f"Textures are assigned to {', '.join(sorted(after))} but {USE_TEXTURES_PARAM} is off on "
             f"{ACTIVE_INSTANCE_NAME}; tick it to see them.")
    return {"user_texture_slots": sorted(after), "megascans_slots_preserved": before == after,
            "height_switches": switches_after, "height_switches_preserved": switches_before == switches_after,
            "use_textures": use_textures}


if __name__ == "__main__":
    import sys

    import unreal  # noqa: F401  (only inside the Unreal Editor)

    _mat, _rebuilt = build_master_material(unreal, force="--keep" not in sys.argv[1:])
    _log(f"{MASTER_MATERIAL_NAME}: {'rebuilt' if _rebuilt else 'already current'}")

"""Recolour the project's own plants per biome: autumn leaves, dry desert grass, evergreens that stay green far away.

The plant packs are never changed. Weather versions of their materials live in ``/Game/AIBiome/Plants``: a copy of the
pack's master material with snow, rain and dust added in front of its outputs, read from the values Ultra Dynamic Sky
publishes for the open level. Each look is a small instance on top, kept in the biome's folder. Names and numbers are for the packs this project uses (Project Nature, Megaplants, Megascans);
plants from elsewhere simply keep their own colours.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
LEAVES_MATERIAL = "M_AIBiome_Leaves"
LEAVES_VERSION = "1"
VERSION_TAG = "AIBiomeLeavesGraph"
AUTUMN_TINTS = ((3.2, 1.25, 0.35), (2.2, 1.5, 0.35), (2.9, 0.75, 0.30))  # orange, gold, russet, over green leaves
# What ground and hills look like where plants cover them: (colour, how much of the ground it hides).
COVER = {None: ((0.046, 0.052, 0.022), 0.55), "autumn": ((0.085, 0.058, 0.022), 0.55)}
WOODS = {None: (0.022, 0.034, 0.014), "autumn": (0.105, 0.046, 0.012)}


def edits(material: str, base: str, season: str | None, variant: int) -> dict[str, dict[str, Any]] | None:
    """Parameters to change on one material, by its name and the name of the pack material behind it, or None."""
    if base == "MA_Imposter":  # the flat stand-in for distant spruces is far brighter than the tree it replaces
        return {"scalars": {"Brightness": 0.55}, "vectors": {"Tint": (0.70, 1.0, 0.82)}}
    if base == "MA_Summer" and material.lower().endswith("_leaf"):
        return {"scalars": {"Leaf Brightness": 0.75, "Leaf SS Saturation": 0.7}, "vectors": {"Leaf Tint": (0.60, 1.0, 0.80)}}
    if base in ("MA_Grass", "MA_GroundPlants") and season in ("autumn", "dry"):
        tint, saturation = ((1.5, 1.05, 0.55), 0.85) if season == "autumn" else ((2.2, 1.45, 0.75), 0.5)
        return {"scalars": {"Saturation": saturation, "Subsurface Saturation": saturation * 0.6}, "vectors": {"Tint": tint}}
    if season != "autumn":
        return None
    m_low = material.lower()
    if any(k in m_low for k in ("spruce", "pine", "fir", "conifer", "cedar", "picea", "abies")):
        return None  # conifers keep rich dark evergreen needles for autumn contrast
    tint = AUTUMN_TINTS[variant % len(AUTUMN_TINTS)]
    if base == "MA_Foliage" and material.endswith("_TwoSided"):
        return {"switches": {"Tint BaseColor": True, "Split Albedo Controls": True}, "vectors": {"Albedo Tint Leaves": tint}}
    if base == "MA_Impostor_SimpleOffset_MS":
        return {"vectors": {"Albedo Tint": tint}}
    if base == "MA_Foliage_Trees" and ("foliage" in m_low or "twosided" in m_low) and "dead" not in m_low:
        return {"switches": {"Tint BaseColor": True}, "vectors": {"BaseColor Tint": tuple(0.34 * c for c in tint)}}
    return None


PLANTS_FOLDER = f"{CONTENT_ROOT}/Plants"
WEATHER_VERSION = "2"
WEATHER_TAG = "AIBiomePlantWeather"
LOOK_TAG = "AIBiomePlantLook"
MADE = [0]  # materials written since this file was loaded
WEATHER_PARAMS = {"Wet": "Wetness", "Snowy": "Snow", "Dusty": "Dust"}
SET_BY_HAND_TAG = "AIBiomePlantWeatherByHand"
WEATHER_VALUES = "/Game/UltraDynamicSky/Materials/Weather/UltraDynamicWeather_Parameters"
SMALL_PLANTS = {"M_MS_Foliage", "MA_Grass", "MA_GroundPlants", "MA_Fern_06"}
GREEN_IN_AUTUMN = (("willow", (2.2, 1.10, 0.40)), ("fern", (1.75, 1.05, 0.45)), ("", (1.30, 0.98, 0.60)))
BROKEN_OUT = ("BaseColor", "Metallic", "Specular", "Roughness", "Anisotropy", "EmissiveColor", "Opacity", "OpacityMask",
              "Normal", "Tangent", "WorldPositionOffset", "SubsurfaceColor", "ClearCoat", "ClearCoatRoughness",
              "AmbientOcclusion", "Refraction", "PixelDepthOffset", "ShadingModel", "Displacement")


def is_dry(path: str) -> bool:
    """Straw-coloured scans, which must not be mistaken for green grass. Some are only told apart by their id."""
    low = str(path).lower()
    return any(k in low for k in ("dry_grass", "dead_", "vdilbaiia", "vczndjqja"))


def plant_settings(path: str, base: str, season: str | None) -> dict[str, Any]:
    """Values for the parameters that the weather versions add."""
    small = base in SMALL_PLANTS
    recolor = small and season == "autumn" and base not in ("MA_Grass", "MA_GroundPlants") and not is_dry(path)
    tint = next(color for word, color in GREEN_IN_AUTUMN if word in path.lower())
    return {"PlantTint": tint if recolor else (1.0, 1.0, 1.0), "Glow": 0.7 if small else 1.0,
            "Patchiness": 0.0 if not small or is_dry(path) else 0.5}


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def _asset(unreal: Any, folder: str, name: str, cls: Any, factory: Any) -> Any:
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(f"{folder}/{name}"):
        return eal.load_asset(f"{folder}/{name}")
    return unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, cls, factory)


def _leaves_material(unreal: Any) -> Any:
    """Fallen leaves with their scanned colours; the glTF import of them renders teal."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    mat = _asset(unreal, CONTENT_ROOT, LEAVES_MATERIAL, unreal.Material, unreal.MaterialFactoryNew())
    if eal.get_metadata_tag(mat, VERSION_TAG) == LEAVES_VERSION:
        return mat
    mel.delete_all_material_expressions(mat)
    for prop in ("used_with_instanced_static_meshes", "used_with_nanite", "two_sided"):
        mat.set_editor_property(prop, True)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    white = eal.load_asset("/Engine/EngineResources/WhiteSquareTexture")
    tex = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -700, 0)
    tex.set_editor_property("parameter_name", "BaseColorTexture")
    tex.set_editor_property("texture", white)
    tint = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -700, 300)
    tint.set_editor_property("parameter_name", "Tint")
    tint.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
    mul = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -350, 100)
    rough = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -350, 350)
    rough.set_editor_property("r", 0.8)
    mel.connect_material_expressions(tex, "RGB", mul, "A")
    mel.connect_material_expressions(tint, "RGB", mul, "B")
    mel.connect_material_property(mul, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(tex, "A", unreal.MaterialProperty.MP_OPACITY_MASK)
    mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.recompile_material(mat)
    eal.set_metadata_tag(mat, VERSION_TAG, LEAVES_VERSION)
    eal.save_loaded_asset(mat, False)
    return mat


def _add_weather(unreal: Any, mat_mod: Any, mat: Any, values: Any) -> None:
    """Put weather in front of a plant material's colour, glow and roughness.

    ``values`` is Ultra Dynamic Sky's live collection, or None to add plain parameters that the Studio tab sets.
    """
    g, mel, prop = mat_mod._Graph(unreal, mat, {}), unreal.MaterialEditingLibrary, unreal.MaterialProperty

    def live(name: str) -> Any:
        if values is None:
            return number(WEATHER_PARAMS[name], 0.0)
        node = g.node("MaterialExpressionCollectionParameter", 0)
        node.set_editor_property("collection", values)
        node.set_editor_property("parameter_name", name)
        return (node, "")

    def number(name: str, default: float) -> Any:
        return (g.node("MaterialExpressionScalarParameter", 0, parameter_name=name, default_value=default, group="AI Biome"), "")

    attributes = bool(mat.get_editor_property("use_material_attributes"))
    if attributes:
        source = (mel.get_material_property_input_node(mat, prop.MP_MATERIAL_ATTRIBUTES),
                  mel.get_material_property_input_node_output_name(mat, prop.MP_MATERIAL_ATTRIBUTES))
        broken = g.node("MaterialExpressionBreakMaterialAttributes", 1)
        mel.connect_material_expressions(source[0], source[1], broken, "")
        pins = {name: (broken, name) for name in ("BaseColor", "SubsurfaceColor", "Roughness")}
    else:
        pins = {}
        for name, key in (("BaseColor", prop.MP_BASE_COLOR), ("SubsurfaceColor", prop.MP_SUBSURFACE_COLOR), ("Roughness", prop.MP_ROUGHNESS)):
            node = mel.get_material_property_input_node(mat, key)
            if node is not None:
                pins[name] = (node, mel.get_material_property_input_node_output_name(mat, key))
    if "BaseColor" not in pins:
        raise RuntimeError(f"{mat.get_name()} has no colour to add weather to.")

    wet, snowy, dusty = live("Wet"), live("Snowy"), live("Dusty")
    xyz = (g.node("MaterialExpressionWorldPosition", 0), "XYZ")
    clump, drift = g.noise(xyz, 0.02, 2, 1), g.noise(xyz, 0.0011, 2, 1)
    up = g.mask((g.node("MaterialExpressionPixelNormalWS", 0), ""), "b", 1)
    tint = (g.node("MaterialExpressionVectorParameter", 0, parameter_name="PlantTint", group="AI Biome",
                   default_value=unreal.LinearColor(1.0, 1.0, 1.0, 1.0)), "RGB")
    # Whole patches run drier and yellower than their neighbours.
    dry = g.mul(g.sat(g.mul(g.sub(drift, 0.45, 2), 3.0, 3), 4), number("Patchiness", 0.0), 5)
    shade = g.mul(tint, g.lerp(1.0, g.const3((1.30, 1.02, 0.62), 1), dry, 6), 7)
    # Mostly what faces up, so trunks stay bare.
    white = g.sat(g.mul(g.sub(g.add(g.mul(clump, 0.45, 2), g.mul(up, 0.90, 2), 3), g.lerp(1.45, 0.42, snowy, 2), 4), 5.0, 5), 6)
    white = g.mul(g.mul(white, g.sat(g.mul(snowy, 8.0, 2), 3), 7), 0.92, 8)
    dust = g.mul(g.mul(dusty, 0.6, 1), g.lerp(0.6, 1.0, clump, 2), 3)

    def coat(pin: Any, snow: tuple[float, float, float], dirt: tuple[float, float, float], gain: Any) -> Any:
        color = g.lerp(g.mul(g.mul(pin, shade, 8), gain, 9), g.const3(dirt, 1), dust, 10)
        return g.lerp(g.mul(color, g.lerp(1.0, 0.68, wet, 2), 11), g.const3(snow, 1), white, 12)

    out = {"BaseColor": coat(pins["BaseColor"], (0.74, 0.78, 0.84), (0.30, 0.23, 0.15), 1.0)}
    if "SubsurfaceColor" in pins:
        out["SubsurfaceColor"] = coat(pins["SubsurfaceColor"], (0.16, 0.18, 0.20), (0.06, 0.045, 0.03), number("Glow", 1.0))
    if "Roughness" in pins:
        out["Roughness"] = g.lerp(g.lerp(g.sat(pins["Roughness"], 8), 0.28, g.mul(wet, 0.75, 2), 9), 0.8, g.max(white, dust, 9), 12)
    if attributes:
        made = g.node("MaterialExpressionMakeMaterialAttributes", 13)
        for name in BROKEN_OUT:
            node, output = out.get(name) or (broken, name)
            mel.connect_material_expressions(node, output, made, name)  # names an engine version lacks are left alone
        g.output((made, ""), "MP_MATERIAL_ATTRIBUTES")
    else:
        for name, key in (("BaseColor", "MP_BASE_COLOR"), ("SubsurfaceColor", "MP_SUBSURFACE_COLOR"), ("Roughness", "MP_ROUGHNESS")):
            if name in out:
                g.output(out[name], key)


def _copy_name(path: str) -> str:
    """A name for the copy of a pack asset. Packs reuse names, so part of the path's hash goes on the end."""
    return f"{path.rsplit('/', 1)[-1]}_{hashlib.sha256(path.encode('utf-8')).hexdigest()[:6]}"


def weathered(unreal: Any, mat_mod: Any, source: Any, values: Any, failed: set[str]) -> Any:
    """The weather version of a pack's material or instance, made on first use. The source itself when that fails."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    path = source.get_path_name().split(".", 1)[0]
    if path.startswith(PLANTS_FOLDER) or path in failed:
        return source
    target = f"{PLANTS_FOLDER}/{_copy_name(path)}"
    if isinstance(source, unreal.MaterialInstanceConstant):
        parent = weathered(unreal, mat_mod, source.get_editor_property("parent"), values, failed)
        if not parent.get_path_name().startswith(PLANTS_FOLDER):
            return source
        copy = eal.load_asset(target) if eal.does_asset_exist(target) else eal.duplicate_asset(path, target)
        if copy.get_editor_property("parent") == parent:
            return copy
        mel.set_material_instance_parent(copy, parent)
        mel.update_material_instance(copy)
        MADE[0] += 1
        eal.save_loaded_asset(copy, False)
        return copy
    if not isinstance(source, unreal.Material) or path.startswith("/Engine/"):
        return source
    target += f"_v{WEATHER_VERSION}"  # a new version gets a new name; instances move over to it above
    if eal.does_asset_exist(target):
        return eal.load_asset(target)
    problem = ""
    # A material may read two shared collections. Some packs use both for wind, so they get parameters instead.
    for live_values in (values, None):
        if problem:  # start again from the pack's own graph
            eal.delete_asset(target)
        copy = eal.duplicate_asset(path, target)
        try:
            _add_weather(unreal, mat_mod, copy, live_values)
            problem = "; ".join([str(e) for e in (mel.recompile_material(copy) or [])][:3])
        except Exception as exc:
            problem = str(exc)
        if not problem:
            break
    if problem:
        unreal.log_warning(f"[AI Biome] {source.get_name()} keeps its own look in bad weather ({problem}).")
        failed.add(path)
        eal.delete_asset(target)
        return source
    eal.set_metadata_tag(copy, SET_BY_HAND_TAG, "1" if live_values is None else "")
    eal.set_metadata_tag(copy, WEATHER_TAG, WEATHER_VERSION)
    eal.save_loaded_asset(copy, False)
    return copy


def _instance(unreal: Any, slug: str, source: Any, change: dict[str, dict[str, Any]], variant: int) -> str:
    mel = unreal.MaterialEditingLibrary
    folder = f"{CONTENT_ROOT}/{slug}/Looks"
    name = f"MI_{source.get_name().removeprefix('MI_')}_{variant}"
    eal, stamp = unreal.EditorAssetLibrary, hashlib.sha256(
        json.dumps([source.get_path_name(), change], sort_keys=True).encode("utf-8")).hexdigest()[:24]
    if eal.does_asset_exist(f"{folder}/{name}") and eal.get_metadata_tag(eal.load_asset(f"{folder}/{name}"), LOOK_TAG) == stamp:
        return f"{folder}/{name}"
    mi = _asset(unreal, folder, name, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    mel.set_material_instance_parent(mi, source)
    for key, value in change.get("switches", {}).items():
        if bool(mel.get_material_instance_static_switch_parameter_value(mi, key)) != value:
            mel.set_material_instance_static_switch_parameter_value(mi, key, value)
    for key, value in change.get("scalars", {}).items():
        mel.set_material_instance_scalar_parameter_value(mi, key, float(value))
    for key, value in change.get("vectors", {}).items():
        mel.set_material_instance_vector_parameter_value(mi, key, unreal.LinearColor(*value, 1.0))
    mel.update_material_instance(mi)
    MADE[0] += 1
    eal.set_metadata_tag(mi, LOOK_TAG, stamp)
    eal.save_loaded_asset(mi, False)
    return f"{folder}/{name}"


def build_looks(unreal: Any, slug: str, meshes: list[str], season: str | None, mat_mod: Any = None,
                deadline: float | None = None) -> dict[str, list[str]] | None:
    """{mesh: [material per slot]} for the meshes that look different in this biome.

    With ``mat_mod`` (ue5_landscape_material) and Ultra Dynamic Sky in the project, every plant also takes on weather.
    Making hundreds of materials in one frozen frame has crashed the graphics driver. With ``deadline``
    (``time.monotonic``) this stops then and returns None: call it again a little later to carry on.
    """
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    out: dict[str, list[str]] = {}
    values = eal.load_asset(WEATHER_VALUES) if mat_mod is not None and eal.does_asset_exist(WEATHER_VALUES) else None
    failed: set[str] = set()
    before = MADE[0]  # every call gets something done, however slow the checking is
    for number, path in enumerate(sorted(set(meshes))):
        if deadline is not None and MADE[0] > before and time.monotonic() > deadline:
            return None
        mesh = eal.load_asset(path)
        if not isinstance(mesh, unreal.StaticMesh):
            continue
        slots, changed = [], False
        for slot in mesh.static_materials:
            material = slot.material_interface
            if material is None:
                slots.append("")
                continue
            base, chosen = material.get_base_material().get_name(), material.get_path_name().split(".", 1)[0]
            if "fallen_leaves" in path.lower() and isinstance(material, unreal.MaterialInstanceConstant):
                scan = mel.get_material_instance_texture_parameter_value(material, "BaseColorTexture")
                name = f"MI_{slug}_Leaves"
                target = f"{CONTENT_ROOT}/{slug}/Looks/{name}"
                stamp = f"{scan.get_path_name() if scan else ''} {WEATHER_VERSION if values else 0} {LEAVES_VERSION}"
                if not (eal.does_asset_exist(target) and eal.get_metadata_tag(eal.load_asset(target), LOOK_TAG) == stamp):
                    mi = _asset(unreal, f"{CONTENT_ROOT}/{slug}/Looks", name, unreal.MaterialInstanceConstant,
                                unreal.MaterialInstanceConstantFactoryNew())
                    leaves = _leaves_material(unreal)
                    mel.set_material_instance_parent(mi, weathered(unreal, mat_mod, leaves, values, failed) if values else leaves)
                    if scan is not None:
                        mel.set_material_instance_texture_parameter_value(mi, "BaseColorTexture", scan)
                    mel.update_material_instance(mi)
                    eal.set_metadata_tag(mi, LOOK_TAG, stamp)
                    eal.save_loaded_asset(mi, False)
                    MADE[0] += 1
                chosen, changed = f"{CONTENT_ROOT}/{slug}/Looks/{name}", True
            else:
                change = edits(material.get_name(), base, season, number)
                source = weathered(unreal, mat_mod, material, values, failed) if values else material
                variant = number % len(AUTUMN_TINTS) if change and season == "autumn" else 0
                if source is not material:
                    extra, change = plant_settings(path, base, season), change or {}
                    change = {**change, "scalars": {**change.get("scalars", {}), "Glow": extra["Glow"], "Patchiness": extra["Patchiness"]},
                              "vectors": {**change.get("vectors", {}), "PlantTint": extra["PlantTint"]}}
                if change:
                    chosen, changed = _instance(unreal, slug, source, change, variant), True
            slots.append(chosen)
        if changed:
            out[path] = slots
    return out

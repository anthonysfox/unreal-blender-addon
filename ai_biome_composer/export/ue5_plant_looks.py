"""Recolour the project's own plants per biome: autumn leaves, dry desert grass, evergreens that stay green far away.

The plant packs are never changed. Each look is a small material instance on top of the pack's own material, kept in
the biome's folder. Names and numbers are for the packs this project uses (Project Nature, Megaplants, Megascans);
plants from elsewhere simply keep their own colours.
"""

from __future__ import annotations

from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
LEAVES_MATERIAL = "M_AIBiome_Leaves"
LEAVES_VERSION = "1"
VERSION_TAG = "AIBiomeLeavesGraph"
AUTUMN_TINTS = ((3.2, 1.25, 0.35), (2.2, 1.5, 0.35), (2.9, 0.75, 0.30))  # orange, gold, russet, over green leaves
# What ground and hills look like where plants cover them: (colour, how much of the ground it hides).
COVER = {None: ((0.040, 0.055, 0.020), 0.55), "autumn": ((0.085, 0.058, 0.022), 0.55)}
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
    tint = AUTUMN_TINTS[variant % len(AUTUMN_TINTS)]
    if base == "MA_Foliage" and material.endswith("_TwoSided"):
        return {"switches": {"Tint BaseColor": True, "Split Albedo Controls": True}, "vectors": {"Albedo Tint Leaves": tint}}
    if base == "MA_Impostor_SimpleOffset_MS":
        return {"vectors": {"Albedo Tint": tint}}
    if base == "MA_Foliage_Trees" and "foliage" in material.lower() and "dead" not in material.lower():
        return {"switches": {"Tint BaseColor": True}, "vectors": {"BaseColor Tint": tuple(0.34 * c for c in tint)}}
    return None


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


def _instance(unreal: Any, slug: str, source: Any, change: dict[str, dict[str, Any]], variant: int) -> str:
    mel = unreal.MaterialEditingLibrary
    folder = f"{CONTENT_ROOT}/{slug}/Looks"
    name = f"MI_{source.get_name().removeprefix('MI_')}_{variant}"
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
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)
    return f"{folder}/{name}"


def build_looks(unreal: Any, slug: str, meshes: list[str], season: str | None) -> dict[str, list[str]]:
    """{mesh: [material per slot]} for the meshes that look different in this biome."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    out: dict[str, list[str]] = {}
    for number, path in enumerate(sorted(set(meshes))):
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
                mi = _asset(unreal, f"{CONTENT_ROOT}/{slug}/Looks", name, unreal.MaterialInstanceConstant,
                            unreal.MaterialInstanceConstantFactoryNew())
                mel.set_material_instance_parent(mi, _leaves_material(unreal))
                if scan is not None:
                    mel.set_material_instance_texture_parameter_value(mi, "BaseColorTexture", scan)
                mel.update_material_instance(mi)
                eal.save_loaded_asset(mi, False)
                chosen, changed = f"{CONTENT_ROOT}/{slug}/Looks/{name}", True
            else:
                change = edits(material.get_name(), base, season, number)
                if change:
                    chosen, changed = _instance(unreal, slug, material, change, number % len(AUTUMN_TINTS)), True
            slots.append(chosen)
        if changed:
            out[path] = slots
    return out

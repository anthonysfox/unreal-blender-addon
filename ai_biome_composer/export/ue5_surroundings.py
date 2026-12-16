"""Build the distant land around a biome as one static mesh. Loaded by ``ue5_import.py`` from the same folder."""

from __future__ import annotations

import struct
import sys
from array import array
from pathlib import Path
from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
MATERIAL_NAME = "M_AIBiome_Surroundings"
GRAPH_VERSION = "1"
VERSION_TAG = "AIBiomeSurroundingsGraph"
TREE_KINDS = 5
TREE_MIN_HEIGHT_CM = 900.0
LABEL_END = "_Surroundings"


def read_pack(path: Path) -> dict[str, Any]:
    """Rings and tree spots from the pack file; see core/surroundings.py for the layout."""
    raw = Path(path).read_bytes()
    rings, segments, trees = struct.unpack_from("<iii", raw)
    count = rings * segments * 3
    if rings < 2 or segments < 3 or trees < 0 or len(raw) != 12 + count * 8 + trees * 24:
        raise ValueError(f"{Path(path).name} is damaged. Re-export the pack.")
    values = array("f")
    values.frombytes(raw[12:])
    if sys.byteorder == "big":
        values.byteswap()
    spots = values[count * 2:]
    return {"rings": rings, "segments": segments, "positions": values[:count], "normals": values[count:count * 2],
            "trees": [tuple(spots[i:i + 6]) for i in range(0, len(spots), 6)]}


def ring_triangles(rings: int, segments: int) -> list[tuple[int, int, int]]:
    """Two triangles per cell, facing up in Unreal, wrapping round at the last segment."""
    out = []
    for r in range(rings - 1):
        for s in range(segments):
            a, b = r * segments + s, r * segments + (s + 1) % segments
            c, d = a + segments, b + segments
            out += [(a, c, b), (b, c, d)]
    return out


def build_mesh(unreal: Any, pack: dict[str, Any], slug: str, material: Any) -> Any:
    """Create this biome's surroundings mesh, or refill it when it already exists."""
    rings, segments, pos, nrm = (pack[k] for k in ("rings", "segments", "positions", "normals"))
    vec = unreal.Vector
    buffers = unreal.GeometryScriptSimpleMeshBuffers()
    buffers.set_editor_property("vertices", [vec(*pos[i:i + 3]) for i in range(0, len(pos), 3)])
    buffers.set_editor_property("normals", [vec(*nrm[i:i + 3]) for i in range(0, len(nrm), 3)])
    buffers.set_editor_property("uv0", [unreal.Vector2D(pos[i] / 1000.0, pos[i + 1] / 1000.0)
                                        for i in range(0, len(pos), 3)])
    buffers.set_editor_property("triangles", [unreal.IntVector(*t) for t in ring_triangles(rings, segments)])
    dynamic = unreal.DynamicMesh()
    unreal.GeometryScript_MeshEdits.append_buffers_to_mesh(dynamic, buffers)

    eal = unreal.EditorAssetLibrary
    asset = f"{CONTENT_ROOT}/{slug}/SM_{slug}_Surroundings"
    if eal.does_asset_exist(asset):
        mesh = eal.load_asset(asset)
        options = unreal.GeometryScriptCopyMeshToAssetOptions()
        options.set_editor_property("enable_recompute_normals", False)
        options.set_editor_property("enable_recompute_tangents", True)
        unreal.GeometryScript_AssetUtils.copy_mesh_to_static_mesh(
            dynamic, mesh, options, unreal.GeometryScriptMeshWriteLOD())
    else:
        options = unreal.GeometryScriptCreateNewStaticMeshAssetOptions()
        options.set_editor_property("enable_recompute_normals", False)
        options.set_editor_property("enable_recompute_tangents", True)
        options.set_editor_property("enable_nanite", False)
        options.set_editor_property("enable_collision", False)
        mesh = unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(dynamic, asset, options)
        mesh = mesh[0] if isinstance(mesh, tuple) else mesh
    if mesh is None:
        raise RuntimeError("Unreal could not build the surroundings mesh.")
    mesh.set_material(0, material)
    eal.save_loaded_asset(mesh, False)
    return mesh


def spawn(unreal: Any, mesh: Any, plan: dict[str, Any]) -> Any:
    actor = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).spawn_actor_from_class(
        unreal.StaticMeshActor, unreal.Vector(0.0, 0.0, 0.0))
    comp = actor.static_mesh_component
    comp.set_static_mesh(mesh)
    comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    actor.set_actor_label(f"AI_Biome_{plan['slug']}{LABEL_END}")
    actor.set_editor_property("tags", [unreal.Name(plan["tag"])])
    actor.set_folder_path(plan["folder"])
    return actor


# -- material --


def _build_graph(unreal: Any, mat_mod: Any, mat: Any) -> None:
    """The tile's own ground next to the tile, fading to the recipe's lowland, rock and peak colours."""
    g = mat_mod._Graph(unreal, mat, mat_mod.ensure_default_textures(unreal))

    def scalar(name: str, default: float) -> Any:
        return (g.node("MaterialExpressionScalarParameter", 0, parameter_name=name, default_value=float(default)), "")

    def vector(name: str, rgb: tuple[float, float, float]) -> Any:
        return (g.node("MaterialExpressionVectorParameter", 0, parameter_name=name,
                       default_value=unreal.LinearColor(*rgb, 1.0)), "RGB")

    world = g.node("MaterialExpressionWorldPosition", 0)
    xy, xyz = (world, "XY"), (world, "XYZ")
    height = g.mask((world, ""), "b", 1)
    broad, fine = g.noise(xyz, 0.00012, 4, 1), g.noise(xyz, 0.0016, 3, 1)

    tiling = g.param("Ground_Tiling")
    uv_near, uv_far = g.mul(xy, tiling, 2), g.mul(g.mul(xy, tiling, 2), 0.11, 3)
    near_tex, far_tex = g.texture("Ground_BaseColor", uv_near, 4), g.texture("Ground_BaseColor", uv_far, 4)
    normal_tex = g.texture("Ground_Normal", uv_near, 4)
    tint = g.param("Ground_Tint")
    hue = g.div(tint, g.max(g.dot(tint, g.const3(mat_mod.LUMA, 1), 5), 0.02, 6), 7)
    tex = g.lerp((near_tex, "RGB"), (far_tex, "RGB"), 0.4, 5)
    ground = g.mul(tex, g.lerp(1.0, hue, g.param("TextureTintStrength"), 8), 9)

    # 0 at the tile edge, 1 well outside it.
    centre = g.mask(vector("TileCentre", (0.0, 0.0, 0.0)), "rg", 1)
    away = g.op("MaterialExpressionDistance", 2, {"A": xy, "B": centre})
    fade = g.sat(g.div(g.sub(away, scalar("TileRadius", 11000.0), 3), scalar("FadeLength", 22000.0), 4), 5)

    vary = g.lerp(0.72, 1.22, fine, 2)
    land = g.mul(g.lerp(vector("Lowland", (0.06, 0.09, 0.04)), vector("Midland", (0.12, 0.13, 0.08)), broad, 3), vary, 4)
    peak_t = g.sat(g.div(g.sub(g.add(height, g.mul(g.sub(g.noise(xyz, 0.00045, 4, 1), 0.5, 2), 9000.0, 3), 4), scalar("PeakStart", 20000.0), 5),
                         2600.0, 6), 7)
    far_color = g.lerp(land, vector("Peak", (0.5, 0.5, 0.5)), peak_t, 8)
    color = g.lerp(ground, far_color, fade, 10)

    up = g.mask((g.node("MaterialExpressionVertexNormalWS", 0), ""), "b", 1)
    steep = g.sat(g.mul(g.sub(0.80, g.add(up, g.mul(g.sub(fine, 0.5, 2), 0.16, 3), 4), 5), 9.0, 6), 7)
    rock = g.mul(vector("Rock", (0.2, 0.2, 0.2)), g.lerp(0.55, 1.35, g.noise(xyz, 0.0045, 4, 1), 2), 3)
    color = g.lerp(color, rock, steep, 11)

    g.output(color, "MP_BASE_COLOR")
    g.output(g.lerp((normal_tex, "RGB"), g.const3((0.0, 0.0, 1.0), 4), fade, 10), "MP_NORMAL")
    g.output(g.lerp(0.92, 0.78, peak_t, 8), "MP_ROUGHNESS")
    g.output(g.lerp(0.18, 0.3, peak_t, 8), "MP_SPECULAR")


def ensure_material(unreal: Any, mat_mod: Any, *, force: bool = False) -> Any:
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
    _build_graph(unreal, mat_mod, mat)
    mel.recompile_material(mat)
    eal.set_metadata_tag(mat, VERSION_TAG, GRAPH_VERSION)
    eal.save_loaded_asset(mat, False)
    return mat


def color_params(spec: dict[str, Any], top_z_cm: float, base_z_cm: float, wooded: bool,
                 bright: bool = False) -> dict[str, Any]:
    """Recipe colours for the far hills. Wooded land is darkened, since from afar you see canopy, not grass.

    ``bright`` is for tiles with ground of their own; stand-in forest soil is dark, so the hills follow it.
    """
    material = spec.get("material") or {}

    def color(key: str, fallback: list[float], gain: float = 1.0) -> tuple[float, ...]:
        return tuple(float(c) * gain for c in (material.get(key) or fallback)[:3])

    ratio = float(material.get("peak_height_ratio") or 0.7)
    return {
        "Lowland": color("lowland_color", [0.12, 0.16, 0.08], 0.30 if wooded else 0.9 if bright else 0.45),
        "Midland": color("midland_color", [0.18, 0.18, 0.12], 0.42 if wooded else 0.9 if bright else 0.5),
        "Rock": color("cliff_color", [0.2, 0.2, 0.2], 0.8),
        "Peak": color("peak_color", [0.5, 0.5, 0.5], 0.8),
        "PeakStart": base_z_cm + (top_z_cm - base_z_cm) * ratio,
    }


def ensure_instance(unreal: Any, mat_mod: Any, slug: str, landscape_mi: Any, spec: dict[str, Any],
                    pack: dict[str, Any]) -> Any:
    """This biome's hills material: ground copied from its landscape, far colours from its recipe."""
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    folder, name = f"{CONTENT_ROOT}/{slug}", f"MI_{slug}_Surroundings"
    master = ensure_material(unreal, mat_mod)
    if eal.does_asset_exist(f"{folder}/{name}"):
        mi = eal.load_asset(f"{folder}/{name}")
    else:
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    mel.set_material_instance_parent(mi, master)
    set_far_colors(unreal, mi, spec, pack)
    match_ground(unreal, mi, landscape_mi)
    return mi


def set_far_colors(unreal: Any, mi: Any, spec: dict[str, Any], pack: dict[str, Any], *, bright: bool = False) -> None:
    mel = unreal.MaterialEditingLibrary
    heights = pack["positions"][2::3]
    for key, value in color_params(spec, max(heights), min(heights), bool(pack["trees"]), bright).items():
        if isinstance(value, tuple):
            mel.set_material_instance_vector_parameter_value(mi, key, unreal.LinearColor(*value, 1.0))
        else:
            mel.set_material_instance_scalar_parameter_value(mi, key, value)
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)


def match_ground(unreal: Any, mi: Any, landscape_mi: Any) -> None:
    """Copy the tile's ground texture and tint, so the two meet without a visible line."""
    mel = unreal.MaterialEditingLibrary
    if landscape_mi is not None:
        for name in ("Ground_BaseColor", "Ground_Normal"):
            tex = mel.get_material_instance_texture_parameter_value(landscape_mi, name)
            if tex is not None:
                mel.set_material_instance_texture_parameter_value(mi, name, tex)
        for name in ("Ground_Tiling", "TextureTintStrength"):
            mel.set_material_instance_scalar_parameter_value(
                mi, name, mel.get_material_instance_scalar_parameter_value(landscape_mi, name))
        mel.set_material_instance_vector_parameter_value(
            mi, "Ground_Tint", mel.get_material_instance_vector_parameter_value(landscape_mi, "Ground_Tint"))
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)


# -- trees --


def pick_trees(candidates: list[tuple[str, float, float, int]]) -> list[str]:
    """The few full-size trees that cover most ground per vertex, from (path, height cm, width cm, vertices)."""
    tall = [c for c in candidates if c[1] >= TREE_MIN_HEIGHT_CM]
    return [c[0] for c in sorted(tall, key=lambda c: (c[3] / max(c[1] * c[2], 1.0), c[0]))[:TREE_KINDS]]


def _foliage_folder(slug: str) -> str:
    return f"{CONTENT_ROOT}/{slug}/Distant"


def clear_trees(unreal: Any, slug: str) -> None:
    eal = unreal.EditorAssetLibrary
    if not eal.does_directory_exist(_foliage_folder(slug)):
        return
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    for path in eal.list_assets(_foliage_folder(slug), recursive=False):
        unreal.InstancedFoliageActor.remove_all_instances(world, eal.load_asset(path))


def plant_trees(unreal: Any, slug: str, spots: list[tuple[float, ...]], tree_paths: list[str]) -> int:
    """Plant the hills with the biome's own trees as ordinary foliage instances."""
    clear_trees(unreal, slug)
    eal = unreal.EditorAssetLibrary
    candidates = []
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    for path in tree_paths:
        mesh = eal.load_asset(path)
        if isinstance(mesh, unreal.StaticMesh):
            size = mesh.get_bounds().box_extent
            candidates.append((path, size.z * 2.0, size.x + size.y, stats.get_number_verts(mesh, 0)))
    kinds = pick_trees(candidates)
    if not kinds or not spots:
        return 0
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    groups: list[list[Any]] = [[] for _ in kinds]
    for x, y, z, yaw, scale, pick in spots:
        groups[min(int(pick * len(kinds)), len(kinds) - 1)].append(unreal.Transform(
            unreal.Vector(x, y, z), unreal.Rotator(roll=0.0, pitch=0.0, yaw=yaw), unreal.Vector(scale, scale, scale)))
    for i, (path, transforms) in enumerate(zip(kinds, groups)):
        name = f"FT_{slug}_Tree_{i}"
        asset = f"{_foliage_folder(slug)}/{name}"
        kind = eal.load_asset(asset) if eal.does_asset_exist(asset) else \
            unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                name, _foliage_folder(slug), unreal.FoliageType_InstancedStaticMesh, None)
        kind.set_editor_property("mesh", eal.load_asset(path))
        kind.set_editor_property("world_position_offset_disable_distance", 9000)
        eal.save_loaded_asset(kind, False)
        unreal.InstancedFoliageActor.add_instances(world, kind, transforms)
    return len(spots)

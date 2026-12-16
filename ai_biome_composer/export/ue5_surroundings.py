"""Build the distant land around a biome as one static mesh. Loaded by ``ue5_import.py`` from the same folder."""

from __future__ import annotations

import struct
import sys
from array import array
from pathlib import Path
from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
MATERIAL_NAME = "M_AIBiome_Surroundings"
GRAPH_VERSION = "7"
VERSION_TAG = "AIBiomeSurroundingsGraph"
TREE_KINDS = 5
TREE_MIN_HEIGHT_CM = 900.0
LABEL_END = "_Surroundings"
PACK_MAGIC = b"AIH2"


def read_pack(path: Path) -> dict[str, Any]:
    """Rings, masks, near heights and tree spots from the pack file; see core/surroundings.py for the layout."""
    raw = Path(path).read_bytes()

    def floats(start: int, count: int) -> array:
        values = array("f")
        values.frombytes(raw[start:start + count * 4])
        if sys.byteorder == "big":
            values.byteswap()
        return values

    modern = raw[:4] == PACK_MAGIC  # older packs have no magic, masks or near heights
    grid, half, at = 0, 0.0, 12
    if modern:
        rings, segments, trees, grid = struct.unpack_from("<iiii", raw, 4)
        half, at = struct.unpack_from("<f", raw, 20)[0], 24
    else:
        rings, segments, trees = struct.unpack_from("<iii", raw)
    count = rings * segments
    masks = count * 4 if modern else 0
    if rings < 2 or segments < 3 or trees < 0 or len(raw) != at + count * 24 + masks + grid * grid * 4 + trees * 24:
        raise ValueError(f"{Path(path).name} is damaged. Re-export the pack.")
    near_at = at + count * 24 + masks
    spots = floats(near_at + grid * grid * 4, trees * 6)
    return {"rings": rings, "segments": segments, "positions": floats(at, count * 3),
            "normals": floats(at + count * 12, count * 3), "masks": raw[at + count * 24:near_at],
            "near": {"size": grid, "half": half, "z": floats(near_at, grid * grid)} if grid else None,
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
    masks = pack["masks"] or bytes((0, 128, 0, 0)) * (rings * segments)
    level = [v / 255.0 for v in range(256)]
    buffers.set_editor_property("vertex_colors", [
        unreal.LinearColor(level[masks[i]], level[masks[i + 1]], level[masks[i + 2]], level[masks[i + 3]])
        for i in range(0, len(masks), 4)])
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
        options.set_editor_property("enable_nanite", True)
        options.set_editor_property("enable_collision", False)
        mesh = unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(dynamic, asset, options)
        mesh = mesh[0] if isinstance(mesh, tuple) else mesh
    if mesh is None:
        raise RuntimeError("Unreal could not build the surroundings mesh.")
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    nanite = stats.get_nanite_settings(mesh)
    if not nanite.get_editor_property("enabled"):  # meshes made before the land had this much detail
        nanite.set_editor_property("enabled", True)
        stats.set_nanite_settings(mesh, nanite, apply_changes=True)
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
    masks = g.node("MaterialExpressionVertexColor", 0)
    streams, hollow, woods, bare = ((masks, c) for c in "RGBA")
    facing = (g.node("MaterialExpressionVertexNormalWS", 0), "")
    up = g.mask(facing, "b", 1)
    broad, middle, fine = g.noise(xyz, 0.00004, 4, 1), g.noise(xyz, 0.0004, 4, 1), g.noise(xyz, 0.0016, 3, 1)
    depth = (g.node("MaterialExpressionPixelDepth", 0), "")
    off = g.sat(g.div(depth, 9000.0, 1), 2)                                   # 0 by the camera, 1 from 90 m
    distant = g.sat(g.div(g.sub(depth, 25000.0, 1), 90000.0, 2), 3)           # 1 from about a kilometre

    # 0 at the tile edge, 1 well outside it.
    centre = g.mask(vector("TileCentre", (0.0, 0.0, 0.0)), "rg", 1)
    away = g.op("MaterialExpressionDistance", 2, {"A": xy, "B": centre})
    fade = g.sat(g.div(g.sub(away, scalar("TileRadius", 11000.0), 3), scalar("FadeLength", 9000.0), 4), 5)

    # The tile's ground at three sizes, so neither the texel grid nor the repeat shows from any height.
    luma = g.const3(mat_mod.LUMA, 1)
    uv = g.mul(xy, g.param("Ground_Tiling"), 2)
    uv_mid, uv_far = g.mul(uv, 0.13, 3), g.mul(uv, 0.021, 3)
    sizes = [(g.texture("Ground_BaseColor", at, 4), "RGB") for at in (uv, uv_mid, uv_far)]
    tint = g.param("Ground_Tint")
    hue = g.div(tint, g.max(g.dot(tint, luma, 5), 0.02, 6), 7)
    tex = g.lerp(g.lerp(sizes[0], sizes[1], g.lerp(0.35, 0.7, off, 3), 5), sizes[2], g.mul(distant, 0.6, 4), 6)
    # Right at the tile, its exact surface: same texture mix, sheen and shading, so no outline shows in flat light.
    uv_tile = g.mul(uv, g.param("MacroTilingScale"), 3)
    patch = g.sat(g.mul(g.noise(xyz, mat_mod.MACRO_NOISE_SCALE, 3, 1), g.param("MacroBlendStrength"), 2), 3)

    def like_tile(name: str, channel: str) -> Any:
        return g.lerp((g.texture(name, uv, 4), channel), (g.texture(name, uv_tile, 4), channel), patch, 5)

    tex = g.lerp(like_tile("Ground_BaseColor", "RGB"), tex, fade, 7)
    sheen = g.max(g.mul(like_tile("Ground_ORM", "G"), g.param("Ground_RoughnessMult"), 6), g.param("DryRoughnessMin"), 7)
    shade = like_tile("Ground_ORM", "R")
    ground = g.mul(tex, g.lerp(1.0, hue, g.param("TextureTintStrength"), 8), 9)
    land = g.lerp(vector("Lowland", (0.06, 0.09, 0.04)), vector("Midland", (0.12, 0.13, 0.08)), broad, 3)
    color = g.lerp(ground, g.mul(land, g.lerp(0.75, 1.25, fine, 2), 4), g.mul(fade, scalar("FarMix", 0.5), 6), 10)

    # Weathering: pale ridges, dark hollows and stream beds, slow drifts of tone.
    weather = g.mul(g.lerp(1.22, 0.70, hollow, 2), g.mul(g.lerp(1.0, 0.66, streams, 2), g.mul(
        g.lerp(0.80, 1.18, broad, 2), g.lerp(0.88, 1.12, middle, 2), 3), 4), 5)
    color = g.mul(color, g.lerp(1.0, weather, fade, 6), 11)

    # Woodland seen from afar: dark, mottled canopy between and beyond the planted trees.
    canopy = g.mul(vector("Woods", (0.022, 0.034, 0.014)), g.mul(g.lerp(0.45, 1.6, fine, 2), g.lerp(0.75, 1.25, middle, 2), 3), 4)
    color = g.lerp(color, canopy, g.mul(woods, g.lerp(0.25, 0.92, g.sat(g.div(away, 80000.0, 3), 4), 5), 6), 12)

    # Bare rock takes the recipe's colour and the cliff texture's detail, projected from the side.
    # Two sizes that do not line up, swapped by patches of noise, so the repeat never shows as a grid.
    def side(axis: str, size: float) -> Any:
        steep_uv = g.mul(g.param("Cliff_Tiling"), size, 2)
        at = g.op("MaterialExpressionAppendVector", 4, {"A": g.mul(g.mask((world, ""), axis, 1), steep_uv, 3),
                                                        "B": g.mul(height, steep_uv, 3)})
        return g.dot((g.texture("Cliff_BaseColor", at, 5), "RGB"), luma, 6)

    turn = g.op("MaterialExpressionAbs", 2, {"Input": g.mask(facing, "r", 1)})
    other = g.op("MaterialExpressionAbs", 2, {"Input": g.mask(facing, "g", 1)})
    facing_t = g.sat(g.add(g.mul(g.sub(turn, other, 3), 4.0, 4), 0.5, 5), 6)
    small, large = (g.lerp(side("r", size), side("g", size), facing_t, 7) for size in (0.31, 0.043))
    grain = g.lerp(small, large, g.sat(g.add(g.mul(distant, 0.5, 4), g.mul(middle, 0.7, 4), 5), 6), 8)
    slot = g.params["Cliff_BaseColor"]["slot"]
    average = (g.node("MaterialExpressionTextureSampleParameter2D", 4, parameter_name="Cliff_BaseColor",
                      texture=g.defaults[slot], mip_value_mode=unreal.TextureMipValueMode.TMVM_MIP_LEVEL, const_mip_value=11,
                      sampler_type=getattr(unreal.MaterialSamplerType, mat_mod.SAMPLER_TYPES[slot]),
                      sampler_source=unreal.SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS), "RGB")
    detail = g.clamp(g.div(grain, g.max(g.dot(average, luma, 5), 0.02, 6), 8), 0.35, 1.9, 9)
    detail = g.lerp(detail, g.lerp(0.72, 1.28, g.noise(xyz, 0.0007, 5, 1), 2), g.lerp(0.25, 0.85, distant, 4), 10)
    beds = g.noise(g.mul(xyz, g.const3((0.02, 0.02, 1.0), 1), 2), 0.0011, 4, 3)  # level bands through the whole land
    # Beside the tile it is the tile's own cliff colour; the recipe's takes over with distance.
    cliff_tint = g.param("Cliff_Tint")
    cliff_hue = g.div(cliff_tint, g.max(g.dot(cliff_tint, luma, 5), 0.02, 6), 7)
    tile_rock = g.mul(average, g.lerp(1.0, cliff_hue, g.param("TextureTintStrength"), 8), 9)
    tone = g.lerp(tile_rock, vector("Rock", (0.2, 0.2, 0.2)), g.sat(g.div(g.sub(away, 15000.0, 3), 110000.0, 4), 5), 10)
    rock = g.mul(g.mul(tone, detail, 10),
                 g.lerp(1.0, g.lerp(0.55, 1.5, beds, 4), scalar("Strata", 0.35), 5), 11)
    rock = g.mul(rock, g.lerp(1.15, 0.7, hollow, 2), 12)
    bare_t = g.sat(g.mul(g.sub(g.add(bare, g.mul(g.sub(fine, 0.5, 2), 0.5, 3), 4), 0.35, 5), 3.0, 6), 7)
    color = g.lerp(color, rock, bare_t, 13)

    # Snow or pale summits: only high up, and not on faces too steep to hold it.
    high = g.sat(g.div(g.sub(g.add(height, g.mul(g.sub(middle, 0.5, 2), 9000.0, 3), 4), scalar("PeakStart", 20000.0), 5),
                       4500.0, 6), 7)
    # Peaks are nearly all steep, so snow also clings in gullies and in broken streaks across the faces.
    hold = g.add(up, g.mul(g.sub(g.noise(g.mul(xyz, g.const3((1.0, 1.0, 2.6), 1), 2), 0.0006, 5, 3), 0.5, 4), 0.55, 5), 6)
    peak = g.mul(high, g.sat(g.mul(g.sub(hold, g.lerp(0.50, 0.16, hollow, 2), 7), 4.0, 8), 9), 10)
    color = g.lerp(color, vector("Peak", (0.5, 0.5, 0.5)), peak, 14)

    bumps = g.lerp((g.texture("Ground_Normal", uv, 4), "RGB"), (g.texture("Ground_Normal", uv_mid, 4), "RGB"), off, 5)
    flat = g.max(g.mul(distant, 0.7, 4), g.max(g.mul(bare_t, 0.8, 8), peak, 9), 10)
    g.output(color, "MP_BASE_COLOR")
    bumps = g.lerp(like_tile("Ground_Normal", "RGB"), bumps, fade, 6)
    g.output(g.lerp(bumps, g.const3((0.0, 0.0, 1.0), 4), flat, 11), "MP_NORMAL")
    g.output(g.lerp(g.lerp(sheen, 0.92, g.max(fade, bare_t, 8), 9), 0.7, peak, 11), "MP_ROUGHNESS")
    # Measured in the editor: the landscape renders with 0.5 whatever its DrySpecular says, so the edge must too.
    g.output(g.lerp(0.5, 0.3, g.max(fade, peak, 10), 11), "MP_SPECULAR")
    g.output(g.lerp(shade, 1.0, fade, 9), "MP_AMBIENT_OCCLUSION")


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
        "Peak": color("peak_color", [0.5, 0.5, 0.5], 0.95),
        "PeakStart": base_z_cm + (top_z_cm - base_z_cm) * ratio * 0.6,
        "FadeLength": 9000.0,
        "FarMix": 0.7 if wooded else 0.45 if not bright else 0.28 if spec.get("groundcover_style") == "VOLCANIC_RUBBLE" else 0.2,
        "Strata": 0.8 if spec.get("groundcover_style") == "ARID_SCRUB_PEBBLES" else 0.3,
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
        for name in ("Ground_BaseColor", "Ground_Normal", "Ground_ORM", "Cliff_BaseColor"):
            tex = mel.get_material_instance_texture_parameter_value(landscape_mi, name)
            if tex is not None:
                mel.set_material_instance_texture_parameter_value(mi, name, tex)
        for name in ("Ground_Tiling", "Cliff_Tiling", "TextureTintStrength", "MacroTilingScale", "MacroBlendStrength",
                     "Ground_RoughnessMult", "DryRoughnessMin"):
            mel.set_material_instance_scalar_parameter_value(
                mi, name, mel.get_material_instance_scalar_parameter_value(landscape_mi, name))
        for name in ("Ground_Tint", "Cliff_Tint"):
            mel.set_material_instance_vector_parameter_value(
                mi, name, mel.get_material_instance_vector_parameter_value(landscape_mi, name))
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)


# -- trees and rocks --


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


def near_heights(placement: Any, pack: dict[str, Any]) -> Any:
    """The land near the tile as a HeightField, or None for packs made before it was stored."""
    near = pack.get("near")
    if not near:
        return None
    step = 2.0 * near["half"] / (near["size"] - 1)
    return placement.HeightField((-near["half"], -near["half"]), (step, step), (near["size"], near["size"]), near["z"])


def tile_half_cm(pack: dict[str, Any]) -> float:
    n = pack["segments"] * 3
    return max(abs(v) for v in pack["positions"][n:2 * n:3])


def rock_spots(placement: Any, heights: Any, tile: float, shapes: dict[str, dict[str, Any]],
               slots: dict[str, list[tuple[str, int]]], water_z: float | None, seed: int, wooded: bool) -> dict[str, list[Any]]:
    """Seated rocks outside the tile: plenty beside it, then fewer and larger ones, and outcrops on steep ground."""
    def outside(x: float, y: float) -> float | None:
        return None if abs(x) < tile + 100.0 and abs(y) < tile + 100.0 else heights(x, y)

    out: dict[str, list[Any]] = {}
    share = 0.5 if wooded else 1.0
    passes = (("FarBoulders", "BoulderMeshes", 0.009 * share, (0.6, 2.0), tile * 3.0, (0.72, 1.0)),
              ("FarBoulders", "BoulderMeshes", 0.0009 * share, (1.6, 4.0), 85000.0, (0.66, 1.0)),
              ("FarCliffs", "CliffMeshes", 0.00007, (0.9, 2.0), 85000.0, (0.0, 0.80)))
    for k, (kind, slot, density, scale, reach, slope) in enumerate(passes):
        entries = [e for e in slots.get(slot, []) if e[0] in shapes]
        if not entries:
            continue
        rule = {"seed": seed + 31 * k, "density": density, "scale": ((scale[0],) * 3, (scale[1],) * 3), "normal_z": slope}
        found = placement.place(outside, (-reach, -reach, reach, reach), shapes, entries, rule, kind, water_z=water_z)
        for mesh, places in found.items():
            out.setdefault(mesh, []).extend(places)
    return out


def plant_rocks(unreal: Any, slug: str, spots: dict[str, list[Any]], materials: dict[str, str]) -> int:
    """Add seated rocks as foliage, next to the trees (``clear_trees`` removes both)."""
    eal, total = unreal.EditorAssetLibrary, 0
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    for i, (path, places) in enumerate(sorted(spots.items())):
        if not places:
            continue
        name = f"FT_{slug}_Rock_{i}"
        asset = f"{_foliage_folder(slug)}/{name}"
        kind = eal.load_asset(asset) if eal.does_asset_exist(asset) else \
            unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                name, _foliage_folder(slug), unreal.FoliageType_InstancedStaticMesh, None)
        kind.set_editor_property("mesh", eal.load_asset(path))
        kind.set_editor_property("override_materials", [eal.load_asset(materials[path])] if materials.get(path) else [])
        eal.save_loaded_asset(kind, False)
        unreal.InstancedFoliageActor.add_instances(world, kind, [unreal.Transform(
            unreal.Vector(*p["at"]), unreal.MathLibrary.make_rot_from_zx(unreal.Vector(*p["z"]), unreal.Vector(*p["x"])),
            unreal.Vector(p["scale"], p["scale"], p["scale"])) for p in places])
        total += len(places)
    return total

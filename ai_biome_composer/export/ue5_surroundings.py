"""Build the distant land around a biome as one static mesh. Loaded by ``ue5_import.py`` from the same folder."""

from __future__ import annotations

import math
import random
import struct
import sys
from array import array
from bisect import bisect_left
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

CONTENT_ROOT = "/Game/AIBiome"
MATERIAL_NAME = "M_AIBiome_Surroundings"
GRAPH_VERSION = "9"
VERSION_TAG = "AIBiomeSurroundingsGraph"
TREE_KINDS = 8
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


def tile_half_cm(pack: dict[str, Any]) -> float:
    n = pack["segments"] * 3
    return max(abs(v) for v in pack["positions"][n:2 * n:3])


def ring_height_sampler(pack: dict[str, Any]):
    """Interpolate exported triangles in local UE cm, including the wraparound cell."""
    n, rings, p = pack["segments"], pack["rings"], pack["positions"]

    def height(x, y, *, with_vertex=False):
        # _perimeter starts at (-half, +half) after the UE Y flip.
        if not x and not y:
            raise ValueError("The tile centre has no surrounding triangle")
        if abs(y) >= abs(x):
            side, fraction = (0, x / y) if y > 0 else (2, x / y)
        else:
            side, fraction = (1, -y / x) if x > 0 else (3, -y / x)
        s = int((side + (fraction + 1) / 2) * (n // 4)) % n
        t = (s + 1) % n
        lo, hi = 1, rings - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            a, b = 3 * (mid * n + s), 3 * (mid * n + t)
            if (p[b] - p[a]) * (y - p[a+1]) > (p[b+1] - p[a+1]) * (x - p[a]):
                lo = mid
            else:
                hi = mid
        a, b = 3 * (lo * n + s), 3 * (lo * n + t)
        c, d = a + 3*n, b + 3*n
        for i, j, k in ((a, c, b), (b, c, d)):
            ax, ay = p[i], p[i+1]
            ux, uy, vx, vy = p[j]-ax, p[j+1]-ay, p[k]-ax, p[k+1]-ay
            det = ux * vy - uy * vx
            u = ((x-ax)*vy - (y-ay)*vx) / det
            v = ((y-ay)*ux - (x-ax)*uy) / det
            if min(u, v, 1-u-v) >= -1e-4:
                z = p[i+2] * (1-u-v) + p[j+2] * u + p[k+2] * v
                return (z, i//3) if with_vertex else z
        raise ValueError(f"No surrounding triangle at {x:.1f}, {y:.1f} cm")

    return height


TRANSITION_LIMITS = {"GrassMeshes": 450000, "FernMeshes": 85000, "ShrubMeshes": 18000,
                     "BoulderMeshes": 12000, "LitterMeshes": 35000, "DeadwoodMeshes": 1500}


def gravel_pockets(creek, ends, seed):
    """Sparse bars separated by at least 23 m of channel. Leave the pool mouth open."""
    rng = random.Random(seed+3161)
    arc = creek["arc_lengths_m"]
    selected = []
    for i in rng.sample(ends, len(ends)):
        if 10 < arc[i] < arc[-1]-27 and all(abs(arc[i]-arc[j]) >= 23 for j in selected):
            selected.append(i)
            if len(selected) == 12:
                break
    return selected


def bank_candidate(rng, creek, ends, stone):
    # A loose fan of larger stones shelters each rounded water cap.
    terminal = rng.random() < (.045 if stone else .002)
    i = rng.choice((0, len(creek["points_m"])-1)) if terminal else rng.choice(ends)
    x, y = creek["points_m"][i]
    nx, ny = creek["normals"][i]
    offset = creek["half_widths_m"][i] + .6 + min(55., rng.expovariate(.38 if stone else .12))
    if terminal:
        angle = rng.uniform(-1.45, 1.45)
        along = (-1 if i == 0 else 1) * offset * math.cos(angle)
        offset *= math.sin(angle)
    else:
        if stone:
            # Scatter around the shelf with a broad inland tail rather than tracing its edge.
            sign = 1 if math.sin(creek["arc_lengths_m"][i]/14) > 0 else -1
            offset = sign*(creek["half_widths_m"][i] + rng.triangular(-.4, 5., 1.4))
            along = rng.triangular(-4., 4., 0.)
        else:
            offset *= rng.choice((-1, 1))
            along = rng.uniform(-3.5, 3.5)
    return (100*(x+nx*offset+ny*along), 100*(y+ny*offset-nx*along), terminal, i)


def pool_rushes(creek, levels, height, blocked, seed, budget):
    """Broken colonies above the waterline, with open gaps across the pool."""
    rng = random.Random(seed+616)
    cx, cy = creek["points_m"][-1]
    nx, ny = creek["normals"][-1]
    radius = creek["half_widths_m"][-1]
    cells = set()
    for attempt in range(min(2048, budget*32)):
        if attempt % 96 == 0:
            yield None
        angle = rng.choice((-1.69, -.52, .92, 1.98)) + rng.triangular(-.38, .38, 0.)
        r = radius + rng.uniform(.55, 3.8)
        across, along = r*math.sin(angle), r*math.cos(angle)
        x = 100*(cx + nx*across + ny*along)
        y = 100*(cy + ny*across - nx*along)
        key = (x//32, y//32)
        if key in cells:
            continue
        z = height(x, y)-2
        if not 14 <= z-levels[-1] <= 60 or blocked(x, y, z-1):
            continue
        cells.add(key)
        yield (x, y, z, rng.uniform(0, 360), rng.uniform(.72, 1.32))
        if len(cells) >= budget:
            return


def transition_batches(pack, slots, rules, seed, blocked=None, *, creek=None, levels=None, rush_path=None):
    """Yield bounded planning work and then one mesh group per frame, in UE cm."""
    n, p, masks = pack["segments"], pack["positions"], pack["masks"]
    tile = tile_half_cm(pack)
    # Rings are radial offsets from the square perimeter. Draw directly on
    # their two triangles so even sloping banks use the rendered elevation.
    radii = [math.hypot(p[i]-p[3*n], p[i+1]-p[3*n+1])
             for i in range(3*n, len(p), 3*n)]
    height = ring_height_sampler(pack)
    ends = [i for i, xy in enumerate(creek["points_m"]) if max(map(abs, xy))*100 >= tile] if creek else []
    pockets = gravel_pockets(creek, ends, seed) if ends else []
    for slot, budget in TRANSITION_LIMITS.items():
        paths = slots.get(slot)
        if not paths:
            continue
        if slot == "GrassMeshes" and rush_path and ends and levels and blocked:
            rushes = []
            for item in pool_rushes(creek, levels, height, blocked, seed, min(120, budget)):
                if item is None:
                    yield None
                else:
                    rushes.append(item)
            if rushes:
                yield (slot, rush_path), rushes
                budget -= len(rushes)
        rule = rules[slot]
        fern = slot == "FernMeshes"
        rng = random.Random(seed + rule["seed"])
        groups = {path: [] for path in paths}
        count = 0
        stone = slot == "BoulderMeshes"
        shrubs = slot == "ShrubMeshes"
        wood = slot == "DeadwoodMeshes"
        occupied = set()
        wet_counts = {}
        for attempt in range(budget * 8):
            if attempt % 512 == 0:
                yield None
            # Dense first metres, interleaved longer tails rather than a second hard edge.
            # Retain the first metres, shift the additional budget into broad meadows.
            reach = rng.expovariate(1 / (19500 if rng.random() < .72 else 3000))
            if reach >= min(47500, radii[-1]):
                continue
            ring = max(1, bisect_left(radii, reach))
            s = rng.randrange(n)
            a, b = ring*n + s, ring*n + (s+1) % n
            u, v = rng.random(), rng.random()
            if u + v > 1:
                a, b, c = b+n, b, a+n
                u, v = 1-u, 1-v
            else:
                c = a+n
            x, y, z = (p[3*a+k]*(1-u-v) + p[3*b+k]*u + p[3*c+k]*v for k in range(3))
            candidates = pockets if stone else ends
            bank = candidates and rng.random() < (.045 if stone else .23 if fern else .10)
            terminal = False
            if bank:
                x, y, terminal, station = bank_candidate(rng, creek, candidates, stone)
                if max(abs(x), abs(y)) <= tile + 8:
                    continue
                z, a = height(x, y, with_vertex=True)
            sink = -6 if stone else -2 if wood else rng.uniform(*rule["sink"])
            if max(abs(x), abs(y)) <= tile + (200 if wood else 8):
                continue
            wet_stone = False
            if blocked and blocked(x, y, z + sink - 1):
                if not (stone and bank and levels and -10 <= z-levels[station] <= 5):
                    continue
                if wet_counts.get(station, 0) >= 3:
                    continue
                wet_stone = True
            if wood and (pack["normals"][3*a+2] < .97 or
                         (blocked and any(blocked(x+dx, y+dy, z-12) for dx, dy in
                                          ((170, 0), (-170, 0), (0, 170), (0, -170))))):
                continue
            if pack["normals"][3*a+2] < rule["normal_z"][0]:
                continue
            hollow, woods, rock = (masks[4*a+k] / 255 for k in (1, 2, 3))
            patch = 0.5 + 0.25 * (math.sin(x*.0021 + math.sin(y*.0017)) + math.cos(y*.0033 - x*.0011))
            patch = .7*patch + .3*(.5 + .5*math.sin(x*.00059 + math.cos(y*.00083) + y*.00032))
            if fern:
                habitat = .2 + .46*hollow + .34*woods
            elif shrubs:
                habitat = .28 + 2.5*woods*(1-woods)
            elif stone:
                habitat = .42 + .58*rock
            elif wood or slot == "LitterMeshes":
                habitat = .24 + .76*woods
            else:
                habitat = 1 - .63*woods
            if bank:
                habitat = max(habitat, .86)
            probability = habitat * (1 if stone else 1-rock) * (.14 + 1.35*patch**1.6)
            if not terminal and rng.random() > probability:
                continue
            if shrubs or stone or wood:
                cell = 270 if wood else 140 if shrubs else 85 if terminal else 55
                key = (x//cell, y//cell)
                if key in occupied:
                    continue
                occupied.add(key)
            if wet_stone:
                wet_counts[station] = wet_counts.get(station, 0)+1
            scale = rng.uniform(*rule["scale"]) * (.94 + .31*patch)
            if stone:
                # Desired diameter in cm, normalized to each scanned mesh at import.
                scale = (rng.uniform(65, 155) if terminal else rng.uniform(60, 95) if wet_stone
                         else rng.uniform(9, 32) if bank else rng.uniform(16, 55))
            path = rng.choice(paths)
            groups[path].append((x, y, z + sink, rng.uniform(0, 360), scale))
            # Drain full batches incrementally so the generator never holds
            # hundreds of thousands of transforms until the end of the slot.
            if len(groups[path]) == 4096:
                yield (slot, path), groups[path]
                groups[path] = []
            count += 1
            if count == budget:
                break
        for path, places in groups.items():
            if places:
                yield (slot, path), places


def rush_geometry(seed):
    """Tapered, curved two-sided blades in cm with root-to-tip coloration."""
    rng = random.Random(seed + 9901)
    vertices, colors, uv, faces = [], [], [], []
    for i in range(52):
        theta = i*2.39996
        dx, dy = math.cos(theta), math.sin(theta)
        r = 13*math.sqrt(rng.random())
        h = rng.uniform(65, 117) - 2*r
        lean = rng.uniform(.65, 1.6)*r
        width = rng.uniform(.48, 1.1)
        hue = rng.uniform(.75, 1.2)
        base = len(vertices)
        for k in range(5):
            t = k/4
            reach = r + lean*t*t
            for side in (-1, 1):
                w = side*width*(1-.96*t*t)
                vertices.append((dx*reach-dy*w, dy*reach+dx*w, h*t))
                colors.append((hue*(.022+.12*t*t), hue*(.041+.17*t), .012+.024*t, 1.))
                uv.append(((side+1)/2, t))
            if k:
                a = base+2*(k-1)
                faces.extend(((a, a+1, a+2), (a+1, a+3, a+2)))
    return vertices, colors, uv, faces


# ---- Unreal side ----


def create_rush_mesh(ue, slug, seed):
    """Build a local opaque two-sided tuft without editing scanned assets."""
    folder = f"{CONTENT_ROOT}/{slug}"
    path = f"{folder}/SM_PoolRush"
    eal, mel = ue.EditorAssetLibrary, ue.MaterialEditingLibrary
    if eal.does_asset_exist(path) or eal.does_asset_exist(f"{folder}/M_PoolRush"):
        raise RuntimeError("Pool rush assets require a fresh level")
    mat = ue.AssetToolsHelpers.get_asset_tools().create_asset("M_PoolRush", folder, ue.Material, ue.MaterialFactoryNew())
    mat.set_editor_property("two_sided", True)
    color = mel.create_material_expression(mat, ue.MaterialExpressionVertexColor, -400, 0)
    if not mel.connect_material_property(color, "", ue.MaterialProperty.MP_BASE_COLOR):
        raise RuntimeError("Could not connect pool rush vertex color")
    mel.recompile_material(mat)
    if mel.get_material_error_expressions(mat):
        raise RuntimeError("Pool rush material failed to compile")
    eal.save_loaded_asset(mat, False)
    vertices, colors, uv, faces = rush_geometry(seed)
    buffers = ue.GeometryScriptSimpleMeshBuffers()
    buffers.set_editor_property("vertices", [ue.Vector(*p) for p in vertices])
    buffers.set_editor_property("vertex_colors", [ue.LinearColor(*c) for c in colors])
    buffers.set_editor_property("uv0", [ue.Vector2D(*p) for p in uv])
    buffers.set_editor_property("triangles", [ue.IntVector(*f) for f in faces])
    dynamic = ue.DynamicMesh()
    ue.GeometryScript_MeshEdits.append_buffers_to_mesh(dynamic, buffers)
    options = ue.GeometryScriptCreateNewStaticMeshAssetOptions()
    options.set_editor_property("enable_recompute_normals", True)
    options.set_editor_property("enable_recompute_tangents", True)
    options.set_editor_property("enable_nanite", False)
    options.set_editor_property("enable_collision", False)
    mesh = ue.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(dynamic, path, options)
    mesh = mesh[0] if isinstance(mesh, tuple) else mesh
    if mesh is None:
        raise RuntimeError("Could not build pool rush geometry")
    mesh.set_material(0, mat)
    eal.save_loaded_asset(mesh, False)
    return path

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
        options.set_editor_property("enable_collision", True)
        mesh = unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(dynamic, asset, options)
        mesh = mesh[0] if isinstance(mesh, tuple) else mesh
    if mesh is None:
        raise RuntimeError("Unreal could not build the surroundings mesh.")
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    nanite = stats.get_nanite_settings(mesh)
    nanite.set_editor_property("enabled", True)
    try:
        nanite.set_editor_property("fallback_target", unreal.NaniteFallbackTarget.PERCENT_TRIANGLES)
        nanite.set_editor_property("fallback_percent_triangles", 1.0)
    except Exception:
        pass
    stats.set_nanite_settings(mesh, nanite, apply_changes=True)
    body_setup = mesh.get_editor_property("body_setup")
    if body_setup is not None:
        body_setup.set_editor_property("collision_trace_flag", unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE)
    mesh.set_material(0, material)
    eal.save_loaded_asset(mesh, False)
    return mesh


def let_light_through(comp: Any) -> None:
    """Keep the land out of Lumen. Its stand-in for a mesh this size has cells many metres wide, which bury the tile
    in the middle: every shadow there turned black."""
    comp.set_editor_property("affect_distance_field_lighting", False)
    comp.set_editor_property("affect_dynamic_indirect_lighting", False)


def spawn(unreal: Any, mesh: Any, plan: dict[str, Any]) -> Any:
    actor = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).spawn_actor_from_class(
        unreal.StaticMeshActor, unreal.Vector(0.0, 0.0, 0.0))
    comp = actor.static_mesh_component
    comp.set_static_mesh(mesh)
    comp.set_collision_enabled(unreal.CollisionEnabled.QUERY_AND_PHYSICS)
    comp.set_collision_profile_name("BlockAll")
    let_light_through(comp)
    # Coarse shadows from the distant ring produce stair steps on Single Layer Water.
    # Keep local landscape and foliage shadows, including those on the shoreline.
    if plan.get("water"):
        comp.set_cast_shadow(False)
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

    # Noise sits on a lattice; seen square on over a whole mountain it looks woven, so far noise uses a tilted one.
    tilted = g.op("MaterialExpressionAppendVector", 3, {
        "A": g.op("MaterialExpressionAppendVector", 2, {"A": g.dot(xyz, g.const3((0.36, 0.48, -0.80), 0), 1),
                                                        "B": g.dot(xyz, g.const3((-0.80, 0.60, 0.0), 0), 1)}),
        "B": g.dot(xyz, g.const3((0.48, 0.64, 0.60), 0), 1)})
    vast, rugged = g.noise(tilted, 0.00001, 4, 4), g.noise(tilted, 0.00007, 7, 4)

    # 0 at the tile edge, 1 well outside it.
    centre = g.mask(vector("TileCentre", (0.0, 0.0, 0.0)), "rg", 1)
    away = g.op("MaterialExpressionDistance", 2, {"A": xy, "B": centre})
    fade = g.sat(g.div(g.sub(away, scalar("TileRadius", 11000.0), 3), scalar("FadeLength", 9000.0), 4), 5)

    # Right at the tile, its exact surface, so no outline shows. Further out, larger copies take over.
    f = mat_mod.ground_fields(g, world)
    near = mat_mod.flat_layer(g, f, "Ground", mid=True, height=False)
    wide_cut = g.cut(xyz, 0.00003)
    luma = g.const3(mat_mod.LUMA, 1)
    uv = g.mul(xy, g.param("Ground_Tiling"), 2)
    uv_mid, uv_far = g.mul(uv, 0.13, 3), g.mul(uv, 0.021, 3)
    larger = g.lerp(g.free_tex("Ground_BaseColor", uv_mid, f["cut_mid"], "RGB", 4),
                    g.free_tex("Ground_BaseColor", uv_far, wide_cut, "RGB", 4), g.mul(distant, 0.8, 4), 6)
    tex = g.lerp(near["bc"], g.mul(larger, mat_mod.tinted(g, "Ground"), 9), g.mul(fade, g.lerp(0.35, 0.85, off, 3), 6), 10)
    sheen, shade = g.max(near["r"], g.param("DryRoughnessMin"), 8), near["ao"]
    ground = mat_mod.covered(g, f, g.mul(tex, mat_mod.tone(g, f, 6), 10), 11)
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
    # Two sizes that do not line up, each cut into shifted patches, so the repeat never shows as a grid.
    cuts = {0.31: g.cut(xyz, 0.00016), 0.043: wide_cut}

    def side(axis: str, size: float, param: str = "Cliff_BaseColor", out_pin: str = "RGB") -> Any:
        steep_uv = g.mul(g.param("Cliff_Tiling"), size, 2)
        at = g.op("MaterialExpressionAppendVector", 4, {"A": g.mul(g.mask((world, ""), axis, 1), steep_uv, 3),
                                                        "B": g.mul(height, steep_uv, 3)})
        return g.free_tex(param, at, cuts[size], out_pin, 5)

    def side_luma(axis: str, size: float) -> Any:
        return g.dot(side(axis, size, "Cliff_BaseColor", "RGB"), luma, 7)

    turn = g.op("MaterialExpressionAbs", 2, {"Input": g.mask(facing, "r", 1)})
    other = g.op("MaterialExpressionAbs", 2, {"Input": g.mask(facing, "g", 1)})
    facing_t = g.sat(g.add(g.mul(g.sub(turn, other, 3), 4.0, 4), 0.5, 5), 6)
    small, large = (g.lerp(side_luma("r", size), side_luma("g", size), facing_t, 7) for size in (0.31, 0.043))
    grain = g.lerp(small, large, g.sat(g.add(g.mul(distant, 0.5, 4), g.mul(middle, 0.7, 4), 5), 6), 8)
    cliff_n = g.lerp(side("r", 0.31, "Cliff_Normal", "RGB"), side("g", 0.31, "Cliff_Normal", "RGB"), facing_t, 7)
    cliff_r = g.max(g.lerp(side("r", 0.31, "Cliff_ORM", "G"), side("g", 0.31, "Cliff_ORM", "G"), facing_t, 7), g.param("DryRoughnessMin"), 9)
    slot = g.params["Cliff_BaseColor"]["slot"]
    average = (g.node("MaterialExpressionTextureSampleParameter2D", 4, parameter_name="Cliff_BaseColor",
                      texture=g.defaults[slot], mip_value_mode=unreal.TextureMipValueMode.TMVM_MIP_LEVEL, const_mip_value=11,
                      sampler_type=getattr(unreal.MaterialSamplerType, mat_mod.SAMPLER_TYPES[slot]),
                      sampler_source=unreal.SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS), "RGB")
    detail = g.clamp(g.div(grain, g.max(g.dot(average, luma, 5), 0.02, 6), 8), 0.35, 1.9, 9)
    detail = g.lerp(detail, g.lerp(0.55, 1.45, rugged, 5), g.lerp(0.2, 0.9, distant, 4), 10)
    # Cracks: thin dark lines where two noises cross their middle, large ones and small ones.
    grit = g.noise(tilted, 0.0007, 5, 4)

    def crack(field: Any, sharp: float) -> Any:
        return g.sat(g.mul(g.op("MaterialExpressionAbs", 6, {"Input": g.sub(field, 0.5, 5)}), sharp, 7), 8)

    lines = g.mul(g.lerp(0.62, 1.0, crack(g.noise(tilted, 0.00011, 6, 4), 26.0), 9), g.lerp(0.74, 1.0, crack(grit, 12.0), 9), 10)
    detail = g.mul(detail, g.mul(lines, g.lerp(0.70, 1.36, grit, 5), 11), 12)
    # Water stains run down the faces, and whole faces differ in tone.
    stains = g.noise(g.mul(xyz, g.const3((1.0, 1.0, 0.12), 1), 2), 0.00028, 5, 3)
    detail = g.mul(detail, g.mul(g.lerp(1.0, g.lerp(0.62, 1.22, stains, 4), g.lerp(0.35, 0.8, vast, 5), 6), g.lerp(0.72, 1.24, vast, 5), 7), 11)
    # Level bands through the whole land, bent and uneven like real layers.
    bent = g.add(height, g.mul(g.sub(g.noise(tilted, 0.00004, 3, 4), 0.5, 5), 9000.0, 6), 7)
    beds = g.noise(g.op("MaterialExpressionAppendVector", 8, {"A": g.mul(xy, 0.012, 2), "B": bent}), 0.00022, 6, 9)
    # Beside the tile it is the tile's own cliff colour; the recipe's takes over with distance.
    cliff_tint = g.param("Cliff_Tint")
    cliff_hue = g.div(cliff_tint, g.max(g.dot(cliff_tint, luma, 5), 0.02, 6), 7)
    tile_rock = g.mul(average, g.lerp(1.0, cliff_hue, g.param("TextureTintStrength"), 8), 9)
    tone = g.lerp(tile_rock, vector("Rock", (0.2, 0.2, 0.2)), g.sat(g.div(g.sub(away, 15000.0, 3), 110000.0, 4), 5), 10)
    rock = g.mul(g.mul(tone, detail, 10),
                 g.lerp(1.0, g.lerp(0.55, 1.5, beds, 10), g.mul(scalar("Strata", 0.35), g.lerp(0.4, 1.0, rugged, 5), 6), 11), 12)
    rock = g.mul(rock, g.lerp(1.15, 0.7, hollow, 2), 12)
    bare_t = g.sat(g.mul(g.sub(g.add(bare, g.mul(g.sub(fine, 0.5, 2), 0.5, 3), 4), 0.35, 5), 3.0, 6), 7)
    color = g.lerp(color, rock, bare_t, 13)

    # Snow or pale summits: only high up, and not on faces too steep to hold it.
    high = g.sat(g.div(g.sub(g.add(height, g.mul(g.sub(middle, 0.5, 2), 9000.0, 3), 4), scalar("PeakStart", 20000.0), 5),
                       4500.0, 6), 7)
    # Peaks are nearly all steep, so snow also clings in gullies and in broken streaks across the faces.
    hold = g.add(up, g.mul(g.sub(g.noise(g.mul(tilted, g.const3((1.0, 1.0, 1.5), 1), 4), 0.00022, 7, 5), 0.5, 6), 0.75, 7), 8)
    hold = g.add(hold, g.mul(g.sub(grit, 0.5, 5), 0.55, 6), 9)
    peak = g.mul(high, g.sat(g.mul(g.sub(hold, g.lerp(0.50, 0.16, hollow, 2), 7), 4.0, 8), 9), 10)
    color = g.lerp(color, vector("Peak", (0.5, 0.5, 0.5)), peak, 14)

    # World-Z wet river/lake cobble & mud shoreline band so outer banks match the hero shoreline seamlessly.
    shore_uv = g.mul(xy, g.param("Shoreline_Tiling"), 2)
    shore_bc = g.mul(g.free_tex("Shoreline_BaseColor", shore_uv, f["cut_mid"], "RGB", 4), mat_mod.tinted(g, "Shoreline"), 8)
    shore_n = g.free_tex("Shoreline_Normal", shore_uv, f["cut_mid"], "RGB", 5)
    shore_r = g.max(g.free_tex("Shoreline_ORM", shore_uv, f["cut_mid"], "G", 5), g.param("DryRoughnessMin"), 7)
    water_z = scalar("WaterLevelZ", -100000.0)
    above_w = g.sub(height, water_z, 5)
    shore_band = g.max(scalar("ShorelineBandCm", 95.0), 10.0, 3)
    shore_hi = g.sat(g.sub(1.0, g.div(g.sub(above_w, g.mul(g.sub(fine, 0.5, 2), 45.0, 3), 6), shore_band, 7), 8), 9)
    shore_lo = g.sat(g.div(g.add(above_w, 160.0, 6), 45.0, 7), 8)
    shore_t = g.mul(g.mul(shore_hi, shore_lo, 9), g.sat(g.mul(g.sub(up, 0.45, 3), 3.5, 4), 6), 10)
    wet_edge = g.sat(g.sub(1.0, g.div(above_w, 38.0, 6), 7), 8)
    wet_edge = g.mul(wet_edge, shore_lo, 9)
    shore_bc = g.mul(shore_bc, g.lerp(1.0, 0.52, g.mul(wet_edge, g.param("ShorelineWetness"), 8), 9), 10)
    shore_r = g.lerp(shore_r, 0.18, g.mul(wet_edge, g.param("ShorelineWetness"), 8), 10)
    color = g.lerp(color, shore_bc, shore_t, 14)

    surf_n = g.lerp(near["n"], cliff_n, g.mul(bare_t, g.sub(1.0, g.mul(distant, 0.65, 3), 4), 9), 11)
    surf_n = g.lerp(surf_n, shore_n, shore_t, 12)
    surf_n = g.lerp(surf_n, g.const3((0.0, 0.0, 1.0), 4), g.max(g.mul(distant, 0.7, 4), peak, 9), 13)
    surf_r = g.lerp(g.lerp(sheen, cliff_r, bare_t, 8), 0.92, g.mul(fade, g.sub(1.0, bare_t, 4), 7), 9)
    surf_r = g.lerp(surf_r, shore_r, shore_t, 10)
    surf_r = g.lerp(surf_r, 0.7, peak, 11)
    s = mat_mod.weathered(g, f, {"bc": color, "n": surf_n, "r": surf_r}, 15)
    g.output(s["bc"], "MP_BASE_COLOR")
    g.output(s["n"], "MP_NORMAL")
    g.output(s["r"], "MP_ROUGHNESS")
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
                 bright: bool = False, woods: tuple[float, float, float] | None = None) -> dict[str, Any]:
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
        "Woods": tuple(woods or (0.022, 0.034, 0.014)),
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
    match_ground(unreal, mat_mod, mi, landscape_mi)
    return mi


def set_far_colors(unreal: Any, mi: Any, spec: dict[str, Any], pack: dict[str, Any], *, bright: bool = False,
                   woods: tuple[float, float, float] | None = None) -> None:
    mel = unreal.MaterialEditingLibrary
    heights = pack["positions"][2::3]
    for key, value in color_params(spec, max(heights), min(heights), bool(pack["trees"]), bright, woods).items():
        if isinstance(value, tuple):
            mel.set_material_instance_vector_parameter_value(mi, key, unreal.LinearColor(*value, 1.0))
        else:
            mel.set_material_instance_scalar_parameter_value(mi, key, value)
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)


def match_ground(unreal: Any, mat_mod: Any, mi: Any, landscape_mi: Any, *,
                 water_z_cm: float | None = None) -> None:
    """Copy the tile's ground, cliff and shoreline textures/tints so the two meet without a visible line."""
    mel = unreal.MaterialEditingLibrary
    if landscape_mi is not None:
        mat_mod.copy_ground(unreal, landscape_mi, mi)
        for tex_param in ("Cliff_BaseColor", "Cliff_Normal", "Cliff_ORM",
                          "Shoreline_BaseColor", "Shoreline_Normal", "Shoreline_ORM"):
            tex = mel.get_material_instance_texture_parameter_value(landscape_mi, tex_param)
            if tex is not None:
                mel.set_material_instance_texture_parameter_value(mi, tex_param, tex)
        for sc_param in ("Cliff_Tiling", "Shoreline_Tiling", "ShorelineWetness"):
            try:
                mel.set_material_instance_scalar_parameter_value(
                    mi, sc_param, mel.get_material_instance_scalar_parameter_value(landscape_mi, sc_param))
            except Exception:
                pass
        for vec_param in ("Cliff_Tint", "Shoreline_Tint"):
            try:
                mel.set_material_instance_vector_parameter_value(
                    mi, vec_param, mel.get_material_instance_vector_parameter_value(landscape_mi, vec_param))
            except Exception:
                pass
    if water_z_cm is not None:
        mel.set_material_instance_scalar_parameter_value(mi, "WaterLevelZ", float(water_z_cm))
    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, False)


# -- trees and rocks --


def _tree_species(path: str) -> str:
    low = str(path).lower().replace("_", "")
    for sp in (
        "europeanbeech", "blackalder", "norwaymaple", "aspen", "hornbeam",
        "spruce", "pine", "fir", "cedar", "larch", "hazel", "birch", "englishoak",
    ):
        if sp in low:
            return "english_oak" if sp == "englishoak" else sp
    parts = [p for p in str(path).split("/") if p]
    return parts[1].lower() if len(parts) > 1 else low


def _set_foliage_collision(unreal: Any, kind: Any, solid: bool) -> None:
    try:
        bi = kind.get_editor_property("body_instance")
        if bi is None:
            return
        bi.set_editor_property("collision_profile_name", "BlockAll" if solid else "NoCollision")
        bi.set_editor_property(
            "collision_enabled",
            unreal.CollisionEnabled.QUERY_AND_PHYSICS if solid else unreal.CollisionEnabled.NO_COLLISION,
        )
        kind.set_editor_property("body_instance", bi)
    except Exception:
        pass


def pick_trees(candidates: list[tuple[str, float, float, int]], *,
               nanite_flags: dict[str, bool] | None = None,
               voxel_flags: dict[str, bool] | None = None,
               limit: int | None = None) -> list[str]:
    """Choose tall valley trees.

    Prefers PVE / Nanite Voxel and full-canopy Nanite Megascans/Megaplants trees diversified across species
    so distant hills do not suffer LOD pop-in or fall back to sparse low-poly trunks.
    """
    tall = [c for c in candidates if c[1] >= TREE_MIN_HEIGHT_CM]
    if not tall:
        return []
    max_kinds = int(limit or (TREE_KINDS if nanite_flags is not None else min(5, TREE_KINDS)))
    rich_paths = any(
        any(k in c[0].lower() for k in (
            "europeanbeech", "blackalder", "norwaymaple", "norway_maple",
            "european_aspen", "aspen", "hornbeam", "megaplants", "megascans",
            "/bakedtrees/", "pve_",
        ))
        for c in tall
    )
    if nanite_flags is None and voxel_flags is None and not rich_paths:
        return [c[0] for c in sorted(tall, key=lambda c: (c[3] / max(c[1] * c[2], 1.0), c[0]))[:max_kinds]]
    if nanite_flags is not None:
        nanite_tall = [c for c in tall if nanite_flags.get(c[0], False)]
        if len(nanite_tall) >= 3:
            tall = nanite_tall
    if voxel_flags is not None:
        voxel_tall = [c for c in tall if voxel_flags.get(c[0], False)]
        if len(voxel_tall) >= 2:
            tall = voxel_tall

    def _is_conifer_path(path: str) -> bool:
        return any(k in path.lower() for k in ("spruce", "pine", "fir", "conifer", "cedar"))

    def _is_voxel_path(path: str) -> bool:
        low_p = path.lower()
        return bool((voxel_flags or {}).get(path, False)) or any(
            k in low_p for k in ("/bakedtrees/", "megaplants", "megaplant_library", "pve_")
        )

    def score(item: tuple[str, float, float, int]) -> tuple[Any, ...]:
        path, h, w, verts = item
        low = path.lower()
        is_nanite = bool((nanite_flags or {}).get(path, True))
        is_voxel = _is_voxel_path(path)
        is_rich = verts >= 8000 or any(k in low for k in (
            "europeanbeech", "blackalder", "norwaymaple", "norway_maple",
            "norway_spruce", "european_aspen", "megaplants", "/bakedtrees/",
        ))
        sweet_budget = 0 if verts <= 600000 else 1  # Nanite streams clusters, but moderate counts keep VRAM lean
        crown_ratio = w / max(h, 1.0)
        return (
            0 if is_nanite else 1,
            0 if is_voxel else 1,
            0 if is_rich else 1,
            sweet_budget,
            -round(crown_ratio * 100.0 + h / 120.0, 2),
            verts,
            path,
        )

    buckets: dict[str, list[tuple[str, float, float, int]]] = {}
    for item in sorted(tall, key=score):
        buckets.setdefault(_tree_species(item[0]), []).append(item)

    picks: list[str] = []
    # Guarantee conifer contrast alongside deciduous species when Nanite conifers are present and limit allows
    order = sorted(buckets.keys(), key=lambda sp: score(buckets[sp][0]))
    if max_kinds >= 4:
        conifer_buckets = [sp for sp in order if _is_conifer_path(buckets[sp][0][0])]
        for sp in conifer_buckets:
            while buckets[sp] and sum(1 for p in picks if _is_conifer_path(p)) < min(2, max_kinds // 3):
                picks.append(buckets[sp].pop(0)[0])
                break
    while len(picks) < max_kinds:
        progressed = False
        for sp in order:
            if buckets[sp] and len(picks) < max_kinds:
                picks.append(buckets[sp].pop(0)[0])
                progressed = True
        if not progressed:
            break
    return picks


def grove_species_index(x: float, y: float, count: int, *, seed: int = 0) -> int:
    """Cluster nearby trees gently into natural species groves while retaining organic edge mixing."""
    if count <= 1:
        return 0
    wave = (
        math.sin(x * 0.00028 + seed * 0.37) * 0.42
        + math.cos(y * 0.00031 - seed * 0.53) * 0.38
        + math.sin((x + y) * 0.00019 + seed * 0.19) * 0.20
    )
    band = max(0.0, min(0.9999, 0.5 + 0.48 * wave))
    return min(count - 1, int(band * count))


def _foliage_folder(slug: str) -> str:
    return f"{CONTENT_ROOT}/{slug}/Distant"


@contextmanager
def foliage_cells(unreal: Any):
    """Hold saved foliage actors while removing and repopulating their instances.

    UE 5.9 RemoveAllInstances visits only resident actors. AddInstancesInternal
    dereferences the cell actor even when a saved but unloaded cell returns null.
    ActorInstanceGuid can be zero in the editor, so match level actors by ActorGuid.
    """
    library = unreal.WorldPartitionBlueprintLibrary
    descriptors = library.get_actor_descs()
    if not descriptors:  # Non-partitioned level or a new, empty world.
        yield
        return
    foliage = unreal.InstancedFoliageActor
    cls = foliage.static_class()
    saved = {desc.guid.to_string(): desc.guid for desc in descriptors
             if desc.native_class == cls and desc.guid == desc.instance_guid}
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

    def resident():
        return {actor.actor_guid.to_string() for actor in actors.get_all_level_actors()
                if isinstance(actor, foliage)}

    missing = saved.keys() - resident()
    if not missing:
        yield
        return
    requested = [saved[key] for key in missing]
    try:
        library.load_actors(requested)
        unavailable = saved.keys() - resident()
        if unavailable:
            raise RuntimeError(f"Cannot update foliage. Unavailable partition cells: {len(unavailable)}.")
        yield
    finally:
        library.unload_actors(requested)


def _with_foliage_cells(operation):
    @wraps(operation)
    def guarded(unreal, *args, **kwargs):
        with foliage_cells(unreal):
            return operation(unreal, *args, **kwargs)
    return guarded


@_with_foliage_cells
def clear_trees(unreal: Any, slug: str) -> None:
    eal = unreal.EditorAssetLibrary
    if not eal.does_directory_exist(_foliage_folder(slug)):
        return
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    for path in eal.list_assets(_foliage_folder(slug), recursive=False):
        kind = eal.load_asset(path)
        if isinstance(kind, unreal.FoliageType_InstancedStaticMesh):
            unreal.InstancedFoliageActor.remove_all_instances(world, kind)


@_with_foliage_cells
def plant_trees(unreal: Any, slug: str, spots: list[tuple[float, ...]], tree_paths: list[str],
                looks: dict[str, list[str]] | None = None, *, water_z_cm: float | None = None,
                tree_limit: int | None = None) -> int:
    """Plant the hills with the biome's own trees as solid foliage instances, staying clear of flood sandbars."""
    clear_trees(unreal, slug)
    eal = unreal.EditorAssetLibrary
    candidates = []
    nanite_flags: dict[str, bool] = {}
    voxel_flags: dict[str, bool] = {}
    vox_enum = getattr(getattr(unreal, "NaniteShapePreservation", None), "VOXELIZE", None)
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    for path in tree_paths:
        mesh = eal.load_asset(path)
        if isinstance(mesh, unreal.StaticMesh):
            size = mesh.get_bounds().box_extent
            candidates.append((path, size.z * 2.0, size.x + size.y, stats.get_number_verts(mesh, 0)))
            is_nanite = False
            is_vox = "/bakedtrees/" in path.lower()
            try:
                ns = stats.get_nanite_settings(mesh)
                is_nanite = bool(ns.get_editor_property("enabled"))
                if not is_vox and is_nanite:
                    if vox_enum is not None:
                        try:
                            is_vox = ns.get_editor_property("shape_preservation") == vox_enum
                        except Exception:
                            pass
                    if not is_vox:
                        try:
                            asm = ns.get_editor_property("nanite_assembly_data")
                            is_vox = asm is not None and len(asm.get_editor_property("parts")) > 0
                        except Exception:
                            pass
            except Exception:
                is_nanite = False
            nanite_flags[path] = is_nanite
            voxel_flags[path] = is_vox
    kinds = pick_trees(candidates, nanite_flags=nanite_flags, voxel_flags=voxel_flags)
    if not kinds or not spots:
        return 0
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    groups: list[list[Any]] = [[] for _ in kinds]
    min_tree_z = (float(water_z_cm) + 150.0) if water_z_cm is not None else -1.0e9
    kept = 0
    # Full PVE assemblies overflow the visible part buffer at the old 30k valley density.
    # Subsample deterministically across the entire valley, leaving the hero tile alone.
    limit = tree_limit or (8000 if any(voxel_flags.get(path) for path in kinds) else len(spots))
    if len(spots) > limit:
        rng = random.Random(1907)
        if tree_limit and tree_limit > 8000:
            # Keep a valley-wide population and spend the increase near the flight.
            base = rng.sample(range(len(spots)), 8000)
            used = set(base)
            near = [i for i, spot in enumerate(spots)
                    if i not in used and max(abs(spot[0]), abs(spot[1])) < 60000]
            extra = rng.sample(near, min(len(near), limit-len(base)))
            used.update(extra)
            if len(used) < limit:
                extra.extend(rng.sample([i for i in range(len(spots)) if i not in used], limit-len(used)))
            spots = [spots[i] for i in base+extra]
        else:
            spots = rng.sample(spots, limit)
    for x, y, z, yaw, scale, pick in spots:
        if z < min_tree_z:
            continue
        grove = grove_species_index(x, y, len(kinds), seed=int(abs(x + y) * 0.01) % 7)
        idx = grove if (pick * 10.0) % 1.0 < 0.72 else min(int(pick * len(kinds)), len(kinds) - 1)
        groups[idx].append(unreal.Transform(
            unreal.Vector(x, y, z), unreal.Rotator(roll=0.0, pitch=0.0, yaw=yaw), unreal.Vector(scale, scale, scale)))
        kept += 1
    for i, (path, transforms) in enumerate(zip(kinds, groups)):
        if not transforms:
            continue
        name = f"FT_{slug}_Tree_{i}"
        asset = f"{_foliage_folder(slug)}/{name}"
        kind = eal.load_asset(asset) if eal.does_asset_exist(asset) else \
            unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                name, _foliage_folder(slug), unreal.FoliageType_InstancedStaticMesh, None)
        kind.set_editor_property("mesh", eal.load_asset(path))
        # Long low-angle shadows from the backdrop streak across Single Layer Water.
        kind.set_editor_property("cast_shadow", water_z_cm is None)
        cull = unreal.Int32Interval()
        cull.set_editor_property("min", 0)
        cull.set_editor_property("max", 0)
        kind.set_editor_property("cull_distance", cull)
        kind.set_editor_property("world_position_offset_disable_distance", 5000)
        # Swaying trees redraw their shadows every frame. Out here nobody sees that, and it cost 5 ms.
        kind.set_editor_property("shadow_cache_invalidation_behavior", unreal.ShadowCacheInvalidationBehavior.STATIC)
        kind.set_editor_property("override_materials", [eal.load_asset(m) if m else None for m in (looks or {}).get(path, [])])
        _set_foliage_collision(unreal, kind, True)
        eal.save_loaded_asset(kind, False)
        unreal.InstancedFoliageActor.add_instances(world, kind, transforms)
    return kept


def near_heights(placement: Any, pack: dict[str, Any]) -> Any:
    """The land near the tile as a HeightField, or None for packs made before it was stored."""
    near = pack.get("near")
    if not near:
        return None
    step = 2.0 * near["half"] / (near["size"] - 1)
    return placement.HeightField((-near["half"], -near["half"]), (step, step), (near["size"], near["size"]), near["z"])


def rock_spots(placement: Any, heights: Any, tile: float, shapes: dict[str, dict[str, Any]],
               slots: dict[str, list[tuple[str, int]]], water_z: float | None, seed: int, wooded: bool) -> dict[str, list[Any]]:
    """Seated rocks outside the tile: plenty beside it, then fewer and larger ones, and outcrops on steep ground."""
    def outside(x: float, y: float) -> float | None:
        return None if abs(x) < tile + 100.0 and abs(y) < tile + 100.0 else heights(x, y)

    out: dict[str, list[Any]] = {}
    share = 0.5 if wooded else 1.0
    passes = (("FarBoulders", "BoulderMeshes", 0.009 * share, (0.6, 2.0), tile * 3.0, (0.72, 1.0)),
              ("FarBoulders", "BoulderMeshes", 0.0009 * share, (1.6, 4.0), 85000.0, (0.66, 1.0)),
              ("FarCliffs", "CliffMeshes", 0.00035, (0.8, 1.8), tile * 3.5, (0.0, 0.84)),
              ("FarCliffs", "CliffMeshes", 0.00028, (0.9, 2.1), 85000.0, (0.0, 0.82)))
    for k, (kind, slot, density, scale, reach, slope) in enumerate(passes):
        entries = [e for e in slots.get(slot, []) if e[0] in shapes]
        if not entries:
            continue
        rule = {"seed": seed + 31 * k, "density": density, "scale": ((scale[0],) * 3, (scale[1],) * 3), "normal_z": slope}
        found = placement.place(outside, (-reach, -reach, reach, reach), shapes, entries, rule, kind, water_z=water_z)
        for mesh, places in found.items():
            out.setdefault(mesh, []).extend(places)
    return out


NEAR_REACH_CM = 12000.0  # inner transition band right outside the hero tile
WALK_REACH_CM = 55000.0  # full walkable surroundings groundcover & props reach (~1.3 km across)
NEAR_KINDS: dict[str, tuple[float, int, int]] = {  # (per m^2 near edge, kind count, max instances across valley)
    "GrassMeshes": (2.2, 8, 55000),
    "FernMeshes": (0.42, 5, 22000),
    "PlantMeshes": (0.38, 6, 20000),
    "PebbleMeshes": (0.34, 4, 16000),
    "LeafMeshes": (0.14, 3, 10000),
    "ShrubMeshes": (0.04, 6, 4200),
    "ScrubMeshes": (0.03, 3, 3000),
    "DeadwoodMeshes": (0.01, 3, 2000),
    "LitterMeshes": (0.016, 3, 2200),
}
WALK_COLLIDING_SLOTS = {"DeadwoodMeshes"}


def near_spots(placement: Any, heights: Any, tile: float, slots: dict[str, dict[str, Any]], rules: dict[str, dict[str, Any]],
               water_z: float | None, seed: int, *, density_scale: float = 1.0) -> dict[tuple[str, str], list[tuple[float, ...]]]:
    """{(slot, mesh): [(x, y, z, yaw, scale)]} blending seamlessly past the tile and across the walkable valley."""
    inner_reach = tile + NEAR_REACH_CM
    walk_reach = tile + WALK_REACH_CM
    out: dict[tuple[str, str], list[tuple[float, ...]]] = {}
    shore_slots = {"PebbleMeshes", "FernMeshes", "PlantMeshes", "DeadwoodMeshes"}
    scale_f = max(0.1, float(density_scale))
    for number, (slot, (density, kinds, cap)) in enumerate(NEAR_KINDS.items()):
        cap = max(1, int(round(cap * scale_f)))
        info = slots.get(slot) or {}
        meshes = [m for m, _w in info.get("entries", [])]
        if not meshes or info.get("proxy"):
            continue
        meshes = [meshes[i * len(meshes) // min(kinds, len(meshes))] for i in range(min(kinds, len(meshes)))]
        rng, rule = random.Random(seed + 101 * number), rules[slot]
        lowest = max(rule["normal_z"][0], 0.72)
        slot_density = max(0.05, float(info.get("density", 1.0)) * scale_f)
        placed = 0
        bare = [(rng.uniform(-walk_reach, walk_reach), rng.uniform(-walk_reach, walk_reach), rng.uniform(300.0, 1200.0))
                for _ in range(110)]

        def _try_point(x: float, y: float, outer: bool) -> bool:
            nonlocal placed
            if placed >= cap:
                return False
            beyond = max(abs(x), abs(y)) - tile
            if beyond < 30.0:
                return False
            if not outer:
                keep_prob = (1.0 - max(0.0, min(1.0, beyond / NEAR_REACH_CM))) ** 1.5
                if rng.random() > keep_prob:
                    return False
            if any((x - a) ** 2 + (y - b) ** 2 < r * r for a, b, r in bare):
                return False
            z, east, north = heights(x, y), heights(x + 60.0, y), heights(x, y + 60.0)
            if z is None or east is None or north is None or (water_z is not None and z < water_z + 12.0):
                return False
            nz = 1.0 / math.sqrt(1.0 + ((east - z) / 60.0) ** 2 + ((north - z) / 60.0) ** 2)
            if nz < lowest:
                return False
            if outer:
                # Riverbanks and low valley flats stay richly detailed; upper hills carry natural glades/clusters.
                glade = 0.5 + 0.5 * math.sin(x * 0.00055 + seed) * math.cos(y * 0.00062 - seed * 0.5)
                near_shore = water_z is not None and z <= water_z + 320.0
                in_valley = water_z is None or z <= water_z + 2200.0
                p_keep = (0.95 if (near_shore and slot in shore_slots) else 0.72 if in_valley else 0.38) * (0.45 + 0.55 * glade)
                if rng.random() > p_keep:
                    return False
            scale = rng.uniform(*(info.get("scale") or rule["scale"]))
            if outer and water_z is not None and slot in shore_slots and z <= water_z + 220.0:
                scale *= rng.uniform(0.95, 1.25)
            out.setdefault((slot, meshes[int(rng.random() * len(meshes))]), []).append(
                (x, y, z + rng.uniform(*rule["sink"]), rng.uniform(0.0, 360.0), scale))
            placed += 1
            return True

        # Pass 1: seamless transition band right outside the hero tile
        inner_cap = int(cap * 0.45)
        inner_tries = min(inner_cap * 4, int((2.0 * inner_reach / 100.0) ** 2 * density * slot_density))
        for _ in range(inner_tries):
            if placed >= inner_cap:
                break
            _try_point(rng.uniform(-inner_reach, inner_reach), rng.uniform(-inner_reach, inner_reach), False)

        # Pass 2: extended walkable valley floor, riverbanks, and forested hillsides
        outer_tries = min((cap - placed) * 5, max(2000, int((2.0 * walk_reach / 100.0) ** 2 * density * 0.08 * slot_density)))
        for _ in range(outer_tries):
            if placed >= cap:
                break
            x, y = rng.uniform(-walk_reach, walk_reach), rng.uniform(-walk_reach, walk_reach)
            if max(abs(x), abs(y)) <= inner_reach * 0.92:
                continue
            _try_point(x, y, True)
    return out


@_with_foliage_cells
def plant_near(unreal: Any, slug: str, spots: dict[tuple[str, str], list[tuple[float, ...]]], rules: dict[str, dict[str, Any]],
               looks: dict[str, Any], *, transition_index: int | None = None) -> int:
    """Add full-valley small plants & shrubs as HISM foliage (``clear_trees`` removes it with the rest)."""
    eal, total = unreal.EditorAssetLibrary, 0
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    tiered_slots = {"GrassMeshes", "FernMeshes", "PlantMeshes", "PebbleMeshes"}
    for i, ((slot, path), places) in enumerate(sorted(spots.items())):
        if not places:
            continue
        rule = rules[slot]
        solid = slot in WALK_COLLIDING_SLOTS
        wanted = looks.get(path) or []
        mats = [eal.load_asset(m) if m else None for m in ([wanted] if isinstance(wanted, str) else wanted)]
        mesh = eal.load_asset(path)
        pitch = 86.0 if rule.get("lay") else 0.0

        # Split dense groundcover into near-detail and mid-carpet cull tiers so walking runs fast and renders reach far.
        if transition_index is not None:
            name = f"FT_{slug}_Transition_{transition_index}"
            split = int(len(places) * 0.6)
            if slot == "DeadwoodMeshes":
                # Scanned branches already lie flat. Rotate only upright source meshes.
                box = mesh.get_bounding_box()
                pitch = 90. if box.max.z-box.min.z > max(box.max.x-box.min.x, box.max.y-box.min.y) else 0.
                base = box.min.x if pitch else box.min.z
                places = [(x, y, z-base*scale, yaw, scale) for x, y, z, yaw, scale in places]
            if slot == "BoulderMeshes":
                box = mesh.get_bounding_box()
                span = max(1., box.max.x-box.min.x, box.max.y-box.min.y)
                places = [(x, y, z+6-(box.min.z+.22*(box.max.z-box.min.z))*d/span, yaw, d/span)
                          for x, y, z, yaw, d in places]
            # Interleave nearby and persistent specimens, then sort within each
            # tier for spatial locality. Stagger end distances even on non-fading materials.
            drift = (transition_index * 1597) % 6000
            chunks = ((name, (14500+drift, 22500+drift), places[:split]),
                      (name + "_Far", (26000+drift, 36500+drift), places[split:]))
            for _, _, chunk in chunks:
                chunk.sort(key=lambda p: (p[0]//5000, p[1]//5000))
        elif slot in tiered_slots and len(places) >= 20:
            split = int(len(places) * 0.55)
            chunks = (
                (f"FT_{slug}_Near_{i}", (5500, 10500), places[:split]),
                (f"FT_{slug}_Near_{i}_Far", (11000, 20000), places[split:]),
            )
        else:
            start, end = max(((a, b) for _part, a, b in rule.get("tiers", ())), default=rule["cull_distance"])
            chunks = ((f"FT_{slug}_Near_{i}", (start, max(end, 22000 if solid else end)), places),)

        for name, (start, end), chunk in chunks:
            if not chunk:
                continue
            asset = f"{_foliage_folder(slug)}/{name}"
            kind = eal.load_asset(asset) if eal.does_asset_exist(asset) else \
                unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                    name, _foliage_folder(slug), unreal.FoliageType_InstancedStaticMesh, None)
            cull = unreal.Int32Interval()
            cull.set_editor_property("min", int(start))
            cull.set_editor_property("max", int(end))
            for key, value in {
                "mesh": mesh,
                "cull_distance": cull,
                "cast_shadow": bool(rule["cast_shadow"]),
                "world_position_offset_disable_distance": int(rule["wpo_disable_distance"]),
                "override_materials": mats,
            }.items():
                kind.set_editor_property(key, value)
            if rule["cast_shadow"]:
                try:
                    kind.set_editor_property("shadow_cache_invalidation_behavior", unreal.ShadowCacheInvalidationBehavior.STATIC)
                except Exception:
                    pass
            _set_foliage_collision(unreal, kind, solid)
            eal.save_loaded_asset(kind, False)
            unreal.InstancedFoliageActor.add_instances(world, kind, [unreal.Transform(
                unreal.Vector(x, y, z), unreal.Rotator(roll=0.0, pitch=pitch, yaw=yaw), unreal.Vector(scale, scale, scale))
                for x, y, z, yaw, scale in chunk])
            total += len(chunk)
    return total


@_with_foliage_cells
def plant_rocks(unreal: Any, slug: str, spots: dict[str, list[Any]], materials: dict[str, str]) -> int:
    """Add seated rocks as solid foliage, next to the trees (``clear_trees`` removes both)."""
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
        _set_foliage_collision(unreal, kind, True)
        eal.save_loaded_asset(kind, False)
        unreal.InstancedFoliageActor.add_instances(world, kind, [unreal.Transform(
            unreal.Vector(*p["at"]), unreal.MathLibrary.make_rot_from_zx(unreal.Vector(*p["z"]), unreal.Vector(*p["x"])),
            unreal.Vector(p["scale"], p["scale"], p["scale"])) for p in places])
        total += len(places)
    return total

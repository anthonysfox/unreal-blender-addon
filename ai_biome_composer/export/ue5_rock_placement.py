"""Seat boulders and cliffs in the terrain, instead of dropping them at one point with a fixed sink.

Scanned rocks are usually shells: open underneath, or at the back for a cliff. Each one is turned, tilted and
lowered until its whole open edge (or, for a closed rock, the lower edge of its outline) is under the ground,
and is left out where that would bury it. The results are exact transforms that the PCG graph spawns.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal). Units are cm.
"""

from __future__ import annotations

import math
import random
from array import array
from typing import Any, Callable

Vec = tuple[float, float, float]
Height = Callable[[float, float], "float | None"]

EDGE_POINTS = 48
BODY_POINTS = 72
RIM_CELLS = 20
# width: largest footprint in cm. lean: how far it follows the slope (0 upright, 1 lies on it).
# showing: least share of the rock that must stay above ground. turns: headings tried per spot.
# shrink: sizes tried per spot. tries/most: extra spots per wanted rock and the share of them kept, because steep
# ground that suits a cliff is rare on some terrains and everywhere on others.
RULES: dict[str, dict[str, Any]] = {
    "BoulderMeshes": {"width": 560.0, "lean": 0.75, "jitter": 7.0, "showing": 0.45, "turns": 3, "spacing": 0.55,
                      "gaps": (0.008, 450.0), "shrink": (1.0,), "tries": 1, "most": 1.0},
    "CliffMeshes": {"width": 2600.0, "lean": 0.2, "jitter": 3.0, "showing": 0.28, "turns": 16, "spacing": 0.42,
                    "gaps": None, "shrink": (1.0, 0.75, 0.55), "tries": 8, "most": 0.25},
    # The land outside the tile, seen from above: larger rocks, further apart.
    "FarBoulders": {"width": 1300.0, "lean": 0.75, "jitter": 7.0, "showing": 0.45, "turns": 2, "spacing": 0.6,
                    "gaps": None, "shrink": (1.0,), "tries": 1, "most": 1.0, "clump": 1900.0},
    "FarCliffs": {"width": 4500.0, "lean": 0.2, "jitter": 3.0, "showing": 0.28, "turns": 10, "spacing": 0.45,
                  "gaps": None, "shrink": (1.0, 0.7), "tries": 6, "most": 0.35},
}
COMMON_WIDTH = 200.0  # boulders wider than this get rarer in proportion


class HeightField:
    """Bilinear terrain heights on a regular grid; None outside it."""

    def __init__(self, origin: tuple[float, float], step: tuple[float, float], size: tuple[int, int], values: Any) -> None:
        self.ox, self.oy = origin
        self.sx, self.sy = step
        self.nx, self.ny = size
        self.z = values
        if len(values) != self.nx * self.ny:
            raise ValueError(f"expected {self.nx * self.ny} heights, got {len(values)}")

    def __call__(self, x: float, y: float) -> float | None:
        u, v = (x - self.ox) / self.sx, (y - self.oy) / self.sy
        if not (0.0 <= u <= self.nx - 1 and 0.0 <= v <= self.ny - 1):
            return None
        i, j = min(int(u), self.nx - 2), min(int(v), self.ny - 2)
        fu, fv, k, z = u - i, v - j, j * self.nx + i, self.z
        top = z[k] * (1 - fu) + z[k + 1] * fu
        low = z[k + self.nx] * (1 - fu) + z[k + self.nx + 1] * fu
        return top * (1 - fv) + low * fv


def _unit(v: Vec) -> Vec:
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def axes(up: Vec, heading_deg: float) -> tuple[Vec, Vec, Vec]:
    """X, Y and Z axes of a rock standing along ``up`` and turned to ``heading_deg``."""
    z = _unit(up)
    a = math.radians(heading_deg)
    flat = (math.cos(a), math.sin(a), 0.0)
    y = _unit(_cross(z, flat))
    return _cross(y, z), y, z


def silhouette_box(bounds, place):
    """World XY centre, half sizes and yaw of the entire tilted box, including overhangs."""
    lo, hi = bounds
    x, z = place["x"], place["z"]
    frame = (x, _cross(z, x), z)
    scale = place["scale"]
    centre = [(a + b) * scale / 2 for a, b in zip(lo, hi)]
    radii = [(b - a) * scale / 2 for a, b in zip(lo, hi)]
    xy = [place["at"][i] + sum(c * axis[i] for c, axis in zip(centre, frame)) for i in (0, 1)]
    yaw = math.atan2(x[1], x[0])
    u, v = math.cos(yaw), math.sin(yaw)

    def extent(dx, dy):
        return sum(r * abs(dx * axis[0] + dy * axis[1]) for r, axis in zip(radii, frame))

    return (*xy, extent(u, v), extent(-v, u), math.degrees(yaw))


def ground_normal(height: Height, x: float, y: float, radius: float) -> Vec | None:
    """Slope of the ground averaged over a footprint, so a ripple under its centre cannot tip a big rock."""
    sxz = syz = sxx = 0.0
    for ring in (0.5, 1.0):
        for k in range(8):
            a = k * math.pi / 4.0
            dx, dy = math.cos(a) * radius * ring, math.sin(a) * radius * ring
            z = height(x + dx, y + dy)
            if z is None:
                return None
            sxz += dx * z
            syz += dy * z
            sxx += dx * dx
    return _unit((-sxz / sxx, -syz / sxx, 1.0))


def _spread(items: list[Any], count: int) -> list[Any]:
    return items if len(items) <= count else [items[int(i * len(items) / count)] for i in range(count)]


def _rim(points: list[Vec], x0: float, y0: float, width: float) -> list[Vec]:
    """A closed rock's lower rim: the lowest point near each stretch of its outline, seen from above.

    Looking only a little way in keeps a round boulder's curve visible but catches arches and overhangs.
    """
    lowest: dict[tuple[int, int], Vec] = {}
    for p in points:
        cell = (int((p[0] - x0) / width * RIM_CELLS), int((p[1] - y0) / width * RIM_CELLS))
        if cell not in lowest or p[2] < lowest[cell][2]:
            lowest[cell] = p
    rim = []
    for i, j in sorted(lowest):
        if all((i + di, j + dj) in lowest for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1))):
            continue
        near = (lowest.get((i + di, j + dj)) for di in (-2, -1, 0, 1, 2) for dj in (-2, -1, 0, 1, 2))
        rim.append((lowest[i, j][0], lowest[i, j][1], min(p[2] for p in near if p)))
    return rim


def describe_shape(points: list[Vec], triangles: list[tuple[int, int, int]]) -> dict[str, Any]:
    """The parts of a mesh that matter for seating it: ``edge`` must end up underground, ``body`` is what shows."""
    # Render meshes split vertices at texture seams; merge them back, or every seam would look like an open edge.
    ids: dict[tuple[int, int, int], int] = {}
    merged: list[Vec] = []
    remap = []
    for p in points:
        key = (round(p[0] * 10), round(p[1] * 10), round(p[2] * 10))
        if key not in ids:
            ids[key] = len(merged)
            merged.append(p)
        remap.append(ids[key])
    uses: dict[tuple[int, int], int] = {}
    for tri in triangles:
        a, b, c = (remap[i] for i in tri)
        if a == b or b == c or c == a:
            continue
        for e in ((a, b), (b, c), (c, a)):
            e = e if e[0] < e[1] else (e[1], e[0])
            uses[e] = uses.get(e, 0) + 1
    xs, ys, zs = (sorted(p[i] for p in merged) for i in range(3))
    centre = ((xs[0] + xs[-1]) / 2.0, (ys[0] + ys[-1]) / 2.0)
    width = max(xs[-1] - xs[0], ys[-1] - ys[0], 1.0)
    loose = sorted({i for e, n in uses.items() if n == 1 for i in e})
    edge = [merged[i] for i in loose]
    spans = max(max(p[i] for p in edge) - min(p[i] for p in edge) for i in (0, 1)) if edge else 0.0
    is_open = spans > 0.35 * width  # smaller holes are scan defects, not the open side
    body = merged
    if not is_open:
        edge = _rim(merged, xs[0], ys[0], width)
        # The underside never shows, so it must not count as "buried".
        body = [p for p in merged if p[2] > zs[0] + 0.4 * (zs[-1] - zs[0])]
    edge.sort(key=lambda p: math.atan2(p[1] - centre[1], p[0] - centre[0]))
    return {"edge": _spread(edge, EDGE_POINTS), "body": _spread(body, BODY_POINTS), "open": is_open,
            "width": width, "tall": zs[-1] - zs[0], "centre": centre}


def _turn(frame: tuple[Vec, Vec, Vec], p: Vec, scale: float) -> Vec:
    x, y, z = frame
    return tuple((x[i] * p[0] + y[i] * p[1] + z[i] * p[2]) * scale for i in range(3))  # type: ignore[return-value]


def seat(height: Height, shape: dict[str, Any], x: float, y: float, frame: tuple[Vec, Vec, Vec],
         scale: float) -> tuple[float, float] | None:
    """(z, share still showing) that puts the rock's edge just under the ground, or None off the terrain."""
    lifts = []
    for p in shape["edge"]:
        q = _turn(frame, p, scale)
        ground = height(x + q[0], y + q[1])
        if ground is None:
            return None
        lifts.append(ground - q[2])
    lifts.sort()
    # One stray edge vertex may peek out; the margin then covers it.
    z = lifts[min(1, len(lifts) - 1)] - (4.0 + 0.04 * shape["tall"] * scale)
    showing = 0
    for p in shape["body"]:
        q = _turn(frame, p, scale)
        ground = height(x + q[0], y + q[1])
        showing += ground is None or z + q[2] > ground
    return z, showing / len(shape["body"])


def floating_cm(height: Height, shape: dict[str, Any], x: float, y: float, z: float, frame: tuple[Vec, Vec, Vec],
                scale: float) -> float:
    """How far the worst part of the rock's edge hangs above the ground (negative: all of it is under)."""
    gaps = []
    for p in shape["edge"]:
        q = _turn(frame, p, scale)
        ground = height(x + q[0], y + q[1])
        if ground is not None:
            gaps.append(z + q[2] - ground)
    gaps.sort()
    return gaps[-2] if len(gaps) > 1 else gaps[0] if gaps else 0.0


def place(height: Height, area: tuple[float, float, float, float], shapes: dict[str, dict[str, Any]],
          entries: list[tuple[str, int]], rule: dict[str, Any], slot: str, *, water_z: float | None = None
          ) -> dict[str, list[dict[str, Any]]]:
    """Seated rocks per mesh: {"at": (x, y, z), "x": axis, "z": axis, "scale": s}. Same input, same result."""
    cfg = RULES[slot]
    rng = random.Random(int(rule["seed"]))
    x0, y0, x1, y1 = area
    square_m = (x1 - x0) * (y1 - y0) / 1.0e4
    usable = [(m, w) for m, w in entries if m in shapes]
    out: dict[str, list[dict[str, Any]]] = {m: [] for m, _ in usable}
    if not usable:
        return out
    weights = [w * (min(1.0, COMMON_WIDTH / shapes[m]["width"]) if "Boulder" in slot else 1.0) for m, w in usable]
    gaps = []
    if cfg["gaps"]:
        density, radius = cfg["gaps"]
        gaps = [(rng.uniform(x0, x1), rng.uniform(y0, y1), radius * rng.uniform(0.8, 1.6)) for _ in range(int(square_m * density))]
    lo, hi = float(rule["scale"][0][0]), float(rule["scale"][1][0])
    spots = []
    clump = cfg.get("clump")  # from the air, even spacing looks like polka dots: gather rocks in loose groups
    homes = [(rng.uniform(x0, x1), rng.uniform(y0, y1), clump * rng.uniform(0.3, 1.8) ** 2)
             for _ in range(max(1, int(square_m * float(rule["density"]) / 12)))] if clump else []

    def spot() -> tuple[float, float]:
        if not homes or rng.random() < 0.15:
            return rng.uniform(x0, x1), rng.uniform(y0, y1)
        hx, hy, spread = homes[min(int(rng.random() ** 1.7 * len(homes)), len(homes) - 1)]
        return rng.gauss(hx, spread), rng.gauss(hy, spread)

    wanted = square_m * float(rule["density"])
    for _ in range(int(round(wanted * cfg["tries"]))):
        mesh = rng.choices([m for m, _ in usable], weights)[0]
        width = shapes[mesh]["width"]
        top = max(min(hi, cfg["width"] / width), min(lo, cfg["width"] / width))
        spots.append((*spot(), mesh, rng.uniform(min(lo, top), top), rng.random()))
    spots.sort(key=lambda s: -shapes[s[2]]["width"] * s[3])  # large first, so small ones fit around them
    taken: list[tuple[float, float, float]] = []
    steep_lo, steep_hi = rule["normal_z"]
    for x, y, mesh, scale, turn in [(*s[:3], s[3] * k, s[4]) for k in cfg["shrink"] for s in spots]:
        if len(taken) >= max(1, round(wanted * cfg["most"])):
            break
        shape = shapes[mesh]
        reach = shape["width"] * scale
        if any((x - gx) ** 2 + (y - gy) ** 2 < r * r for gx, gy, r in gaps):
            continue
        if any((x - tx) ** 2 + (y - ty) ** 2 < (cfg["spacing"] * (reach + t)) ** 2 for tx, ty, t in taken):
            continue
        normal = ground_normal(height, x, y, reach * 0.5)
        here = height(x, y)
        if normal is None or here is None or not steep_lo <= normal[2] <= steep_hi:
            continue
        if water_z is not None and here < water_z - 0.35 * shape["tall"] * scale:
            continue  # it would be almost entirely under water
        lean = cfg["lean"]
        tip, way = math.radians(rng.uniform(0.0, cfg["jitter"])), rng.uniform(0.0, 2.0 * math.pi)
        up = _unit((normal[0] * lean + math.sin(tip) * math.cos(way), normal[1] * lean + math.sin(tip) * math.sin(way),
                    normal[2] * lean + 1.0 - lean))
        best = None
        for k in range(cfg["turns"]):
            frame = axes(up, (turn + k / cfg["turns"]) * 360.0)
            seated = seat(height, shape, x, y, frame, scale)
            if seated and seated[1] >= cfg["showing"] and (best is None or seated[1] > best[1]):
                best = (seated[0], seated[1], frame)
        if best is None:
            continue
        taken.append((x, y, reach))
        out[mesh].append({"at": (round(x, 1), round(y, 1), round(best[0], 1)), "scale": round(scale, 3),
                          "x": tuple(round(v, 5) for v in best[2][0]), "z": tuple(round(v, 5) for v in best[2][2])})
    return out


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def read_heights(unreal: Any, landscape: Any) -> HeightField:
    """The finished terrain, including an import or sculpt that Unreal has not applied to collision yet."""
    sub = unreal.get_editor_subsystem(unreal.LandscapeEditorSubsystem)
    size = sub.get_landscape_resolution(landscape)
    values = array("d", sub.get_heightmap_data(landscape, ""))
    at, scale = landscape.get_actor_location(), landscape.get_actor_scale3d()
    return HeightField((at.x, at.y), (scale.x, scale.y), (int(size.x), int(size.y)), values)


def read_shape(unreal: Any, mesh: Any) -> dict[str, Any]:
    dynamic = unreal.DynamicMesh()
    lod = unreal.GeometryScriptMeshReadLOD()
    lod.set_editor_property("lod_type", unreal.GeometryScriptLODType.RENDER_DATA)
    unreal.GeometryScript_AssetUtils.copy_mesh_from_static_mesh_v2(
        mesh, dynamic, unreal.GeometryScriptCopyMeshFromAssetOptions(), lod)
    query, lists = unreal.GeometryScript_MeshQueries, unreal.GeometryScript_List
    points = lists.convert_vector_list_to_array(query.get_all_vertex_positions(dynamic, False)[1])
    triangles = lists.convert_triangle_list_to_array(query.get_all_triangle_indices(dynamic, False)[1])
    return describe_shape([(p.x, p.y, p.z) for p in points], [(t.x, t.y, t.z) for t in triangles])


def bake(unreal: Any, heights: HeightField, branches: list[dict[str, Any]], water_z: float | None
         ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """({slot: {mesh: [placement, ...]}}, {mesh: shape}) for every rock branch."""
    area = (heights.ox, heights.oy, heights.ox + heights.sx * (heights.nx - 1), heights.oy + heights.sy * (heights.ny - 1))
    out: dict[str, dict[str, Any]] = {}
    every: dict[str, dict[str, Any]] = {}
    for branch in branches:
        if branch["slot"] not in RULES:
            continue
        shapes = {}
        for path, _weight in branch["entries"]:
            mesh = unreal.EditorAssetLibrary.load_asset(path)
            if isinstance(mesh, unreal.StaticMesh):
                shapes[path] = read_shape(unreal, mesh)
        every.update(shapes)
        out[branch["slot"]] = place(heights, area, shapes, branch["entries"], branch, branch["slot"], water_z=water_z)
    return out, every

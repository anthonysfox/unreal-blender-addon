"""Poly Haven 3D photogrammetry scan importer (.blend / .gltf), normalizer, and footprint measurement."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import bpy
from mathutils import Matrix, Vector

from ..materials.scan_calibration import calibrate_imported_scan_materials
from ..node_graph import link_object_exclusively, logger
from ...core.schema import TerrainMaterialSpec


_FOLIAGE_SCAN_HINTS = ("fern", "grass", "leaf", "plant", "shrub", "bush", "moss", "clover", "herb", "weed", "branch", "ivy")


def _is_open_backed_shell(mesh: bpy.types.Mesh, obj_name: str = "") -> bool:
    """Return True if a bulky 3D scan mesh is a hollow / open-backed 2.5D shell rather than a closed solid.

    Intentionally thin botanical leaf/fern cards (which are open flat sheets by design) are exempted.
    """
    if mesh is None or not hasattr(mesh, "polygons") or not hasattr(mesh, "vertices"):
        return False
    n_polys = len(mesh.polygons)
    if n_polys < 40:
        return False
    low_name = f"{getattr(mesh, 'name', '')} {obj_name}".lower()
    if any(hint in low_name for hint in _FOLIAGE_SCAN_HINTS):
        return False

    edge_counts: dict[tuple[int, int], int] = {}
    avg_nx = avg_ny = avg_nz = 0.0
    for poly in mesh.polygons:
        n = poly.normal
        avg_nx += float(n.x)
        avg_ny += float(n.y)
        avg_nz += float(n.z)
        verts = poly.vertices
        nv = len(verts)
        for i in range(nv):
            a = int(verts[i])
            b = int(verts[(i + 1) % nv])
            key = (a, b) if a < b else (b, a)
            edge_counts[key] = edge_counts.get(key, 0) + 1

    total_edges = len(edge_counts)
    if total_edges == 0:
        return False
    boundary_edges = sum(1 for c in edge_counts.values() if c == 1)
    if boundary_edges < 10:
        return False

    xs = [float(v.co.x) for v in mesh.vertices]
    ys = [float(v.co.y) for v in mesh.vertices]
    zs = [float(v.co.z) for v in mesh.vertices]
    dims = sorted((max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)))
    max_dim = max(dims[2], 1e-4)
    thickness_ratio = dims[0] / max_dim
    if thickness_ratio < 0.14:
        return False

    boundary_ratio = boundary_edges / float(total_edges)
    mean_normal_len = ((avg_nx / n_polys) ** 2 + (avg_ny / n_polys) ** 2 + (avg_nz / n_polys) ** 2) ** 0.5
    return (boundary_ratio >= 0.04 and mean_normal_len >= 0.42) or (boundary_ratio >= 0.12 and boundary_edges >= 24)


def import_polyhaven_model_into_collection(
    model_info: tuple[str, Path],
    prop_col: bpy.types.Collection,
    target_height: float = 1.6,
    terrain_mat_spec: TerrainMaterialSpec | None = None,
    is_wet_shore: bool = False,
) -> bool:
    """Append a real Poly Haven photogrammetry 3D model (.blend/.gltf), normalize physical scale, and ground materials."""
    fmt_key, model_path = model_info
    if not model_path.is_file():
        return False

    imported_meshes: list[bpy.types.Object] = []

    if fmt_key == "blend":
        try:
            with bpy.data.libraries.load(str(model_path), link=False) as (data_from, data_to):
                data_to.objects = list(data_from.objects)
            for obj in data_to.objects:
                if obj is None:
                    continue
                if obj.type == "MESH":
                    link_object_exclusively(obj, prop_col)
                    imported_meshes.append(obj)
                else:
                    bpy.data.objects.remove(obj, do_unlink=True)
        except Exception as exc:
            logger.warning("Failed loading .blend model %s: %s", model_path, exc)
            return False
    elif fmt_key == "gltf":
        try:
            before = set(bpy.data.objects)
            bpy.ops.import_scene.gltf(filepath=str(model_path))
            after = [obj for obj in bpy.data.objects if obj not in before]
            for obj in after:
                if obj.type == "MESH":
                    link_object_exclusively(obj, prop_col)
                    imported_meshes.append(obj)
                else:
                    bpy.data.objects.remove(obj, do_unlink=True)
        except Exception as exc:
            logger.warning("Failed importing .gltf model %s: %s", model_path, exc)
            return False

    if not imported_meshes:
        return False

    # Guard against hollow / open-backed 2.5D cliff shells on non-rock scans
    valid_meshes: list[bpy.types.Object] = []
    for obj in imported_meshes:
        if _is_open_backed_shell(getattr(obj, "data", None), obj_name=getattr(obj, "name", "")):
            logger.info("Rejected open-backed 2.5D scan shell '%s' (%s)", getattr(obj, "name", ""), model_path.name)
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
        else:
            valid_meshes.append(obj)
    imported_meshes = valid_meshes
    if not imported_meshes:
        return False

    all_pts: list[Vector] = []
    for obj in imported_meshes:
        try:
            mw = obj.matrix_world
            all_pts.extend(mw @ Vector(corner) for corner in obj.bound_box)
        except Exception as exc:
            logger.debug("Could not read bound_box for imported scan %s: %s", obj.name, exc)

    if all_pts:
        xs = [p.x for p in all_pts]
        ys = [p.y for p in all_pts]
        zs = [p.z for p in all_pts]
        span_x = max(xs) - min(xs)
        span_y = max(ys) - min(ys)
        span_z = max(zs) - min(zs)
        ref_dim = max(span_z, max(span_x, span_y) * 0.85, 0.001)
        scale_fac = max(0.02, min(40.0, float(target_height) / ref_dim))
        cx = (min(xs) + max(xs)) * 0.5
        cy = (min(ys) + max(ys)) * 0.5
        min_z = min(zs)
        embed_z = -min(0.22, max(0.05, float(target_height) * 0.12))
        mat_world_norm = (
            Matrix.Translation((0.0, 0.0, embed_z))
            @ Matrix.Diagonal((scale_fac, scale_fac, scale_fac, 1.0))
            @ Matrix.Translation((-cx, -cy, -min_z))
        )
        for obj in imported_meshes:
            try:
                mesh_xf = mat_world_norm @ obj.matrix_world
                obj.data.transform(mesh_xf)
                obj.location = (0.0, 0.0, 0.0)
                obj.scale = (1.0, 1.0, 1.0)
                obj.rotation_euler = (0.0, 0.0, 0.0)
            except Exception as exc:
                logger.debug("Failed normalizing imported scan mesh %s: %s", obj.name, exc)

    calibrate_imported_scan_materials(
        imported_meshes,
        terrain_mat_spec=terrain_mat_spec,
        is_wet_shore=is_wet_shore,
    )
    return True


def measure_collection_footprint_radius(prop_col: Any) -> float:
    """Measure average horizontal XY footprint radius from MESH bound_boxes or hybrid CURVE tree skeletons."""
    radii: list[float] = []
    for obj in getattr(prop_col, "objects", ()):
        otype = getattr(obj, "type", "")
        if otype == "CURVE":
            trunk_r = obj.get("ai_tree_trunk_radius") if hasattr(obj, "get") else None
            crown_r = obj.get("ai_tree_crown_radius") if hasattr(obj, "get") else None
            if trunk_r is not None or crown_r is not None:
                tr = float(trunk_r or 0.32)
                cr = float(crown_r or 3.5)
                radii.append(max(tr * 3.0, cr * 0.42))
                continue
            splines = getattr(getattr(obj, "data", None), "splines", ())
            xs = [float(pt.co.x) for sp in splines for pt in sp.points]
            ys = [float(pt.co.y) for sp in splines for pt in sp.points]
            if xs and ys:
                r = max(max(xs) - min(xs), max(ys) - min(ys)) * 0.25
                if r > 0.05:
                    radii.append(r)
                    continue
        if otype != "MESH":
            continue
        bbox = getattr(obj, "bound_box", None)
        if bbox:
            xs = [float(p[0]) for p in bbox]
            ys = [float(p[1]) for p in bbox]
            dx = max(xs) - min(xs)
            dy = max(ys) - min(ys)
            r = max(dx, dy) * 0.5
            if r > 0.01:
                radii.append(r)
                continue
        mesh = getattr(obj, "data", None)
        verts = getattr(mesh, "vertices", None)
        if verts:
            xs = [float(v.co.x) for v in verts]
            ys = [float(v.co.y) for v in verts]
            r = max(max(xs) - min(xs), max(ys) - min(ys)) * 0.5
            if r > 0.01:
                radii.append(r)
    if not radii:
        return 0.65
    return sum(radii) / len(radii)

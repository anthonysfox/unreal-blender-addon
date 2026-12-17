"""Frame-spread Nanite foliage copy planner & converter.

Never modifies original ``/Game/Fab/`` or ``/Game/BiomeLibrary/`` assets. Instead duplicates
high-overdraw grass, fern, and small-plant StaticMeshes into ``/Game/AIBiome/NaniteFoliage/``
and enables Nanite Preserve Area across yielded editor ticks so GPU memory never spikes.

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

import asyncio
from typing import Any

NANITE_FOLIAGE_FOLDER = "/Game/AIBiome/NaniteFoliage"


def nanite_copy_path(src_path: str, dest_folder: str = NANITE_FOLIAGE_FOLDER) -> str:
    """Return the package path for a project-local Nanite foliage copy."""
    clean = str(src_path).split(".", 1)[0].rstrip("/")
    leaf = clean.rsplit("/", 1)[-1]
    folder = str(dest_folder).rstrip("/")
    return f"{folder}/{leaf}_Nanite"


def plan_nanite_copies(
    mesh_paths: list[str],
    nanite_flags: dict[str, bool] | None = None,
    *,
    dest_folder: str = NANITE_FOLIAGE_FOLDER,
    limit: int | None = None,
) -> list[tuple[str, str]]:
    """Return ``[(source_path, dest_path)]`` pairs for non-Nanite foliage meshes needing Nanite copies."""
    flags = nanite_flags or {}
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in mesh_paths:
        src = str(raw).split(".", 1)[0]
        if not src or src in seen or flags.get(src, False) or flags.get(raw, False):
            continue
        if src.startswith("/Engine/") or "_Nanite" in src:
            continue
        seen.add(src)
        pairs.append((src, nanite_copy_path(src, dest_folder)))
        if limit is not None and len(pairs) >= int(limit):
            break
    return pairs


def resolve_nanite_override(mesh_path: str, existing_copies: set[str], dest_folder: str = NANITE_FOLIAGE_FOLDER) -> str:
    """Return the Nanite copy path when it exists in ``existing_copies``, otherwise ``mesh_path``."""
    candidate = nanite_copy_path(mesh_path, dest_folder)
    return candidate if candidate in existing_copies else mesh_path


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def list_existing_copies(unreal: Any, dest_folder: str = NANITE_FOLIAGE_FOLDER) -> set[str]:
    eal = unreal.EditorAssetLibrary
    if not eal.does_directory_exist(dest_folder):
        return set()
    return {str(a).split(".", 1)[0] for a in eal.list_assets(dest_folder, recursive=False)}


def ensure_nanite_copy(unreal: Any, src_path: str, dst_path: str) -> str | None:
    """Duplicate ``src_path`` to ``dst_path`` (leaving source untouched) and enable Nanite Preserve Area."""
    eal = unreal.EditorAssetLibrary
    src_pkg = str(src_path).split(".", 1)[0]
    dst_pkg = str(dst_path).split(".", 1)[0]
    if not eal.does_asset_exist(src_pkg):
        return None
    if eal.does_asset_exist(dst_pkg):
        mesh = eal.load_asset(dst_pkg)
    else:
        mesh = eal.duplicate_asset(src_pkg, dst_pkg)
    if mesh is None:
        return None
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    ns = stats.get_nanite_settings(mesh)
    if not ns.get_editor_property("enabled"):
        ns.set_editor_property("enabled", True)
        for prop, val in (
            ("preserve_area", True),
            ("fallback_percent_triangles", 0.25),
        ):
            try:
                ns.set_editor_property(prop, val)
            except Exception:
                pass
        stats.set_nanite_settings(mesh, ns, apply_changes=True)
        eal.save_loaded_asset(mesh, False)
    return dst_pkg


async def convert_foliage_spread(
    unreal: Any,
    mesh_paths: list[str],
    *,
    limit: int = 24,
    yield_seconds: float = 0.20,
    dest_folder: str = NANITE_FOLIAGE_FOLDER,
) -> dict[str, Any]:
    """Convert non-Nanite foliage meshes asynchronously, yielding between builds to protect the GPU."""
    eal = unreal.EditorAssetLibrary
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    flags: dict[str, bool] = {}
    for p in mesh_paths:
        pkg = str(p).split(".", 1)[0]
        m = eal.load_asset(pkg) if eal.does_asset_exist(pkg) else None
        if isinstance(m, unreal.StaticMesh):
            try:
                flags[pkg] = bool(stats.get_nanite_settings(m).get_editor_property("enabled"))
            except Exception:
                flags[pkg] = False
    plan = plan_nanite_copies(list(flags.keys()), flags, dest_folder=dest_folder, limit=limit)
    converted: list[str] = []
    for src, dst in plan:
        res = ensure_nanite_copy(unreal, src, dst)
        if res:
            converted.append(res)
        await asyncio.sleep(max(0.05, float(yield_seconds)))
    return {"planned": len(plan), "converted": len(converted), "paths": converted}

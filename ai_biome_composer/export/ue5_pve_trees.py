"""UE 5.9 Procedural Vegetation Editor (PVE) & Megaplants Nanite Voxel tree auto-baker.

Discovers PVE tree graphs (Quixel Megaplants under ``/Game/Megaplant_Library/`` or engine
samples when no project trees exist), exports them into ``/Game/AIBiome/BakedTrees/`` with
``create_nanite_foliage=True`` and ``NaniteShapePreservation.VOXELIZE``, and never mutates
original ``/Game/Megaplant_Library/``, ``/Game/Fab/``, or ``/ProceduralVegetationEditor/`` assets.

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

BAKED_TREES_FOLDER = "/Game/AIBiome/BakedTrees"
PVE_WORK_FOLDER = "/Game/AIBiome/PVE_Work"
PVE_SAMPLE_ROOT = "/ProceduralVegetationEditor/SampleAssets"
EXPORT_TIMEOUT_SECONDS = 180.0

_NON_TREE_TOKENS = (
    "plant_",
    "fern",
    "reed",
    "grass",
    "shrub",
    "bush",
    "sapling",
    "preset",
    "_data",
    "_skeleton",
    "branch_",
    "twig_",
)
_CONIFER_TOKENS = ("spruce", "pine", "fir", "conifer", "cedar", "larch", "cypress", "abies", "picea")


def is_pve_tree_asset(asset_path: str) -> bool:
    """True when ``asset_path`` points to a full-canopy PVE tree asset (not plants/presets/twigs)."""
    pkg = str(asset_path or "").split(".", 1)[0].strip().rstrip("/")
    if not pkg or "/" not in pkg:
        return False
    low = pkg.lower()
    if "/instances/" in low or "/presets/" in low:
        return False
    stem = low.rsplit("/", 1)[-1]
    if not stem or not stem.startswith("pve_"):
        return False
    if any(tok in stem for tok in _NON_TREE_TOKENS):
        return False
    return True


def is_conifer_pve(asset_path: str) -> bool:
    """True when a PVE tree path names a conifer species."""
    low = str(asset_path or "").lower()
    return any(tok in low for tok in _CONIFER_TOKENS)


def baked_tree_mesh_name(pve_asset_path: str) -> str:
    """Return canonical ``SM_*`` asset name inside ``/Game/AIBiome/BakedTrees/`` for a PVE graph."""
    pkg = str(pve_asset_path or "").split(".", 1)[0].strip().rstrip("/")
    stem = pkg.rsplit("/", 1)[-1]
    stem = re.sub(r"^pve_(?:sample_)?", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", stem).strip("_") or "Tree"
    if not stem.upper().startswith("SM_"):
        stem = f"SM_{stem}"
    return stem


def baked_tree_package_path(pve_asset_path: str, dest_folder: str = BAKED_TREES_FOLDER) -> str:
    """Return target Unreal package path for a baked PVE Nanite voxel StaticMesh."""
    return f"{str(dest_folder or BAKED_TREES_FOLDER).rstrip('/')}/{baked_tree_mesh_name(pve_asset_path)}"


def pve_export_config(mesh_name: str, dest_folder: str = BAKED_TREES_FOLDER) -> dict[str, Any]:
    """Return canonical UE 5.9 PVExportParams settings enabling Nanite Foliage + Voxels."""
    return {
        "content_browser_folder": str(dest_folder or BAKED_TREES_FOLDER).rstrip("/"),
        "mesh_name": str(mesh_name or "SM_Tree"),
        "export_mesh_type": "STATIC_MESH",
        "replace_policy": "REPLACE",
        "create_nanite_foliage": True,
        "nanite_shape_preservation": "VOXELIZE",
        "collision_generation": "TRUNK_ONLY",
    }


def _source_priority(pkg_path: str) -> tuple[int, str]:
    low = pkg_path.lower()
    if low.startswith("/game/megaplant_library/"):
        rank = 0
    elif low.startswith("/game/fab/"):
        rank = 1
    elif low.startswith("/game/"):
        rank = 2
    else:
        rank = 3
    return (rank, low)


def plan_pve_tree_bakes(
    pve_asset_paths: list[str],
    existing_baked_paths: set[str] | list[str],
    *,
    wants_conifer: bool | None = None,
    dest_folder: str = BAKED_TREES_FOLDER,
    max_bakes: int = 8,
) -> list[dict[str, Any]]:
    """Build an ordered queue of PVE tree bakes skipping already-baked meshes/variants."""
    existing = {str(p).split(".", 1)[0].strip().rstrip("/").lower() for p in existing_baked_paths if p}
    existing_stems = {p.rsplit("/", 1)[-1] for p in existing}

    candidates = []
    seen_sources: set[str] = set()
    for raw in pve_asset_paths:
        pkg = str(raw or "").split(".", 1)[0].strip().rstrip("/")
        if not pkg or pkg.lower() in seen_sources or not is_pve_tree_asset(pkg):
            continue
        seen_sources.add(pkg.lower())
        candidates.append(pkg)

    if wants_conifer is not None and candidates:
        matching = [p for p in candidates if is_conifer_pve(p) == bool(wants_conifer)]
        if matching:
            candidates = matching

    candidates.sort(key=_source_priority)
    folder = str(dest_folder or BAKED_TREES_FOLDER).rstrip("/")
    plan: list[dict[str, Any]] = []
    planned_dests: set[str] = set()

    for pkg in candidates:
        mesh_name = baked_tree_mesh_name(pkg)
        dest_path = f"{folder}/{mesh_name}"
        stem_low = mesh_name.lower()
        if dest_path.lower() in existing or dest_path.lower() in planned_dests:
            continue
        if any(ex == stem_low or ex.startswith(stem_low + "_") for ex in existing_stems):
            continue
        planned_dests.add(dest_path.lower())
        plan.append({
            "source": pkg,
            "mesh_name": mesh_name,
            "dest_folder": folder,
            "dest_path": dest_path,
            "is_engine_sample": pkg.startswith("/ProceduralVegetationEditor/"),
        })
        if max_bakes > 0 and len(plan) >= int(max_bakes):
            break
    return plan


def describe_export_support(support: Any) -> dict[str, Any]:
    """Summarize UE 5.9 PVE export support flags with actionable guidance if voxels are off."""
    nanite = bool(getattr(support, "nanite_supported", False))
    foliage = bool(getattr(support, "nanite_foliage_supported", False))
    voxels = bool(getattr(support, "nanite_voxels_supported", False))
    warning = ""
    if nanite and (not foliage or not voxels):
        missing = "Nanite Foliage & Nanite Voxels" if (not foliage and not voxels) else (
            "Nanite Foliage" if not foliage else "Nanite Voxels"
        )
        warning = (
            f"{missing} disabled in Project Settings -> Rendering; "
            "enable both and restart Unreal for crisp distant voxel trees."
        )
    return {
        "nanite_supported": nanite,
        "nanite_foliage_supported": foliage,
        "nanite_voxels_supported": voxels,
        "warning": warning,
    }


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def is_pve_available(unreal: Any) -> bool:
    """True when the ProceduralVegetationEditor plugin and its subsystem are loaded."""
    cls = getattr(unreal, "ProceduralVegetationEditorSubsystem", None)
    if cls is None:
        return False
    try:
        return unreal.get_editor_subsystem(cls) is not None
    except Exception:
        return False


def list_existing_baked_trees(unreal: Any, dest_folder: str = BAKED_TREES_FOLDER) -> set[str]:
    """Return package paths already present in ``dest_folder``."""
    eal = unreal.EditorAssetLibrary
    folder = str(dest_folder or BAKED_TREES_FOLDER).rstrip("/")
    if not eal.does_directory_exist(folder):
        return set()
    return {str(a).split(".", 1)[0] for a in eal.list_assets(folder, recursive=False)}


def discover_pve_tree_assets(unreal: Any, *, include_engine_samples: bool = False) -> list[str]:
    """Discover PVE tree assets in the project (and optionally PVE StarterContent samples)."""
    if not is_pve_available(unreal):
        return []
    subsystem = unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)
    paths: list[str] = []
    seen: set[str] = set()
    roots = ["/Game"] + ([PVE_SAMPLE_ROOT] if include_engine_samples else [])
    for root in roots:
        try:
            listed = list(subsystem.list_assets(root))
        except Exception:
            listed = []
        for raw in listed:
            pkg = str(raw).split(".", 1)[0]
            if pkg.lower() not in seen and is_pve_tree_asset(pkg):
                seen.add(pkg.lower())
                paths.append(pkg)
    return paths


def ensure_static_mesh_voxel_nanite(unreal: Any, mesh_path: str) -> bool:
    """Ensure baked ``/Game/AIBiome/BakedTrees/`` meshes enable Nanite + Voxelize."""
    pkg = str(mesh_path or "").split(".", 1)[0]
    if not pkg.startswith(f"{BAKED_TREES_FOLDER}/"):
        return False
    eal = unreal.EditorAssetLibrary
    if not eal.does_asset_exist(pkg):
        return False
    mesh = eal.load_asset(pkg)
    if not isinstance(mesh, unreal.StaticMesh):
        return False
    stats = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    ns = stats.get_nanite_settings(mesh)
    changed = False
    if not ns.get_editor_property("enabled"):
        ns.set_editor_property("enabled", True)
        changed = True
    vox_enum = getattr(getattr(unreal, "NaniteShapePreservation", None), "VOXELIZE", None)
    if vox_enum is not None:
        try:
            if ns.get_editor_property("shape_preservation") != vox_enum:
                ns.set_editor_property("shape_preservation", vox_enum)
                changed = True
        except Exception:
            pass
    if changed:
        stats.set_nanite_settings(mesh, ns, apply_changes=True)
        eal.save_loaded_asset(mesh, False)
    return changed


def _apply_pv_export_settings(unreal: Any, settings: Any, cfg: dict[str, Any]) -> Any:
    copied = settings.copy()
    folder = unreal.DirectoryPath()
    folder.set_editor_property("path", cfg["content_browser_folder"])
    copied.set_editor_property("content_browser_folder", folder)
    copied.set_editor_property("mesh_name", cfg["mesh_name"])
    copied.set_editor_property("export_mesh_type", unreal.PVExportMeshType.STATIC_MESH)
    copied.set_editor_property("replace_policy", unreal.PVAssetReplacePolicy.REPLACE)
    copied.set_editor_property("create_nanite_foliage", bool(cfg["create_nanite_foliage"]))
    vox_enum = getattr(getattr(unreal, "NaniteShapePreservation", None), "VOXELIZE", None)
    if vox_enum is not None:
        copied.set_editor_property("nanite_shape_preservation", vox_enum)
    coll_enum = getattr(getattr(unreal, "PVCollisionGeneration", None), "TRUNK_ONLY", None)
    if coll_enum is not None:
        try:
            copied.set_editor_property("collision_generation", coll_enum)
        except Exception:
            pass
    return copied


def bake_pve_trees_async(
    unreal: Any,
    on_done: Callable[[list[str], list[str], str], None],
    *,
    wants_conifer: bool | None = None,
    on_progress: Callable[[str], None] | None = None,
    dest_folder: str = BAKED_TREES_FOLDER,
    max_bakes: int = 8,
) -> None:
    """Asynchronously bake PVE/Megaplants trees to Nanite Voxel StaticMeshes on Slate ticks."""
    if not is_pve_available(unreal):
        on_done([], [], "")
        return

    subsystem = unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)
    support_info = describe_export_support(subsystem.get_export_support())
    warnings: list[str] = [support_info["warning"]] if support_info["warning"] else []

    existing = list_existing_baked_trees(unreal, dest_folder)
    project_pve = discover_pve_tree_assets(unreal, include_engine_samples=False)

    has_matching_existing = (
        any(is_conifer_pve(p) == bool(wants_conifer) for p in existing)
        if wants_conifer is not None
        else bool(existing)
    )
    has_matching_project = (
        any(is_conifer_pve(p) == bool(wants_conifer) for p in project_pve)
        if wants_conifer is not None
        else bool(project_pve)
    )
    include_samples = (not has_matching_existing) and (not has_matching_project)
    candidates = discover_pve_tree_assets(unreal, include_engine_samples=include_samples)
    queue = plan_pve_tree_bakes(
        candidates, existing, wants_conifer=wants_conifer, dest_folder=dest_folder, max_bakes=max_bakes
    )
    if not queue:
        for mesh_pkg in sorted(existing):
            try:
                ensure_static_mesh_voxel_nanite(unreal, mesh_pkg)
            except Exception:
                pass
        on_done([], warnings, "")
        return

    unreal.EditorAssetLibrary.make_directory(str(dest_folder or BAKED_TREES_FOLDER).rstrip("/"))
    state: dict[str, Any] = {"queue": list(queue), "item": None, "graph": None, "result": None, "started": 0.0}
    baked: list[str] = []
    handle: list[Any] = []

    def _finish(err: str = "") -> None:
        if handle:
            try:
                unreal.unregister_slate_post_tick_callback(handle[0])
            except Exception:
                pass
        state["graph"] = None
        state["result"] = None
        on_done(baked, warnings, err)

    def _tick(_delta: float) -> None:
        try:
            if state["result"] is not None:
                res = state["result"]
                if not res.is_complete:
                    if time.monotonic() - state["started"] > EXPORT_TIMEOUT_SECONDS:
                        item = state["item"]
                        if state["graph"] is not None:
                            try:
                                subsystem.cancel_export(state["graph"])
                                subsystem.cancel_execution(state["graph"])
                            except Exception:
                                pass
                        warnings.append(f"Timed out baking PVE tree {item['mesh_name']}")
                        state.update(item=None, graph=None, result=None)
                    return
                if res.error:
                    warnings.append(f"{state['item']['mesh_name']}: {res.error}")
                elif res.value is not None:
                    for w in list(getattr(res.value, "warnings", ()) or ()):
                        warnings.append(str(w))
                    for node in list(getattr(res.value, "nodes", ()) or ()):
                        for created in list(getattr(node, "created_assets", ()) or ()):
                            pkg = str(created).split(".", 1)[0]
                            if isinstance(unreal.EditorAssetLibrary.load_asset(pkg), unreal.StaticMesh):
                                baked.append(pkg)
                state.update(item=None, graph=None, result=None)

            while state["result"] is None:
                if not state["queue"]:
                    _finish("")
                    return
                item = state["queue"].pop(0)
                if on_progress:
                    on_progress(f"Baking PVE Nanite voxel tree {item['mesh_name']}...")
                asset = unreal.EditorAssetLibrary.load_asset(item["source"])
                if asset is None:
                    warnings.append(f"Could not load PVE asset {item['source']}")
                    continue
                if item["is_engine_sample"]:
                    unreal.EditorAssetLibrary.make_directory(PVE_WORK_FOLDER)
                    graph = subsystem.create_graph(f"Work_{item['mesh_name']}", PVE_WORK_FOLDER, asset)
                else:
                    graph = subsystem.get_graph(asset)
                entries = list(subsystem.get_export_settings(graph) or ())
                if not entries:
                    warnings.append(f"PVE graph {item['source']} has no Export node")
                    continue
                entry = entries[0]
                cfg = pve_export_config(item["mesh_name"], item["dest_folder"])
                settings = _apply_pv_export_settings(unreal, entry.settings, cfg)
                subsystem.execute_graph(graph)
                res = subsystem.export_with_settings(graph, entry.node_name, settings, overwrite_existing=True, save=True)
                state.update(item=item, graph=graph, result=res, started=time.monotonic())
        except Exception as exc:
            _finish(str(exc) or type(exc).__name__)

    handle.append(unreal.register_slate_post_tick_callback(_tick))

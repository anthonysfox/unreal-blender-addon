"""Phase 4 open-world World Partition & runtime PCG streaming setup for multi-kilometer biomes.

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

from typing import Any

WORLD_SIZES: tuple[str, ...] = (
    "Single Tile",
    "Large Valley (1 km)",
    "Open World (2 km)",
    "Vast World (4 km)",
)
OPEN_WORLD_TEMPLATE = "/Engine/Maps/Templates/OpenWorld"

_SIZE_SPECS: dict[str, dict[str, Any]] = {
    "Single Tile": {
        "world_partition": False,
        "extent_cm": 18000.0,
        "landscape_components": 8,
        "cell_size_cm": 12800,
        "loading_range_cm": 32000,
        "pcg_grid": "GRID128",
        "pcg_radius_cm": 14000.0,
        "generate_at_runtime": False,
    },
    "Large Valley (1 km)": {
        "world_partition": True,
        "extent_cm": 100000.0,
        "landscape_components": 16,
        "cell_size_cm": 12800,
        "loading_range_cm": 38400,
        "pcg_grid": "GRID128",
        "pcg_radius_cm": 22000.0,
        "generate_at_runtime": True,
    },
    "Open World (2 km)": {
        "world_partition": True,
        "extent_cm": 200000.0,
        "landscape_components": 32,
        "cell_size_cm": 25600,
        "loading_range_cm": 51200,
        "pcg_grid": "GRID256",
        "pcg_radius_cm": 25600.0,
        "generate_at_runtime": True,
    },
    "Vast World (4 km)": {
        "world_partition": True,
        "extent_cm": 400000.0,
        "landscape_components": 32,
        "cell_size_cm": 25600,
        "loading_range_cm": 64000,
        "pcg_grid": "GRID256",
        "pcg_radius_cm": 28000.0,
        "generate_at_runtime": True,
    },
}


def normalize_world_size(label: str | None) -> str:
    if label in _SIZE_SPECS:
        return str(label)
    return WORLD_SIZES[0]


def plan_world_partition(size_label: str | None = None) -> dict[str, Any]:
    """Return landscape scale, World Partition streaming cell sizes, and runtime PCG settings."""
    chosen = normalize_world_size(size_label)
    return {"label": chosen, **dict(_SIZE_SPECS[chosen])}


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def create_world_partition_level(unreal: Any, slug: str, plan: dict[str, Any], *, dest_folder: str = "/Game/AIBiome/Levels") -> str:
    """Create a World Partition map for multi-kilometer biomes using UE's OpenWorld template."""
    eal = unreal.EditorAssetLibrary
    les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    level_path = f"{dest_folder.rstrip('/')}/{slug}"
    if eal.does_asset_exist(level_path):
        les.load_level(level_path)
    elif eal.does_asset_exist(OPEN_WORLD_TEMPLATE):
        les.new_level_from_template(level_path, OPEN_WORLD_TEMPLATE)
    else:
        les.new_level(level_path)

    # Clear template starter geometry while leaving WorldSettings / Sky / WorldPartition intact
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for actor in list(eas.get_all_level_actors()):
        lbl = actor.get_actor_label()
        cls = actor.__class__.__name__
        if cls in ("Landscape", "LandscapeStreamingProxy", "StaticMeshActor") and "AIBiome" not in lbl:
            try:
                eas.destroy_actor(actor)
            except Exception:
                pass
    try:
        world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
        ws = world.get_world_settings() if world else None
        wp = ws.get_editor_property("world_partition") if ws else None
        if wp is not None:
            rh = wp.get_editor_property("runtime_hash")
            if rh is not None:
                for prop, val in (
                    ("cell_size", int(plan.get("cell_size_cm", 12800))),
                    ("loading_range", int(plan.get("loading_range_cm", 38400))),
                ):
                    try:
                        rh.set_editor_property(prop, val)
                    except Exception:
                        pass
    except Exception:
        pass
    return level_path


def configure_runtime_pcg(unreal: Any, volume: Any, graph: Any, plan: dict[str, Any]) -> bool:
    """Switch a partitioned PCGVolume & graph to runtime generation for World Partition maps."""
    if volume is None or graph is None or not plan.get("world_partition"):
        return False
    comp = volume.get_editor_property("pcg_component")
    if comp is None:
        return False
    grid_name = str(plan.get("pcg_grid") or "GRID128")
    try:
        graph.set_editor_property("use_hierarchical_generation", True)
        graph.set_editor_property("use2d_grid", True)
        grid_enum = getattr(unreal.PCGHiGenGrid, grid_name, None)
        if grid_enum is not None:
            graph.set_editor_property("hi_gen_grid_size", grid_enum)
    except Exception:
        pass
    try:
        comp.set_editor_property("is_component_partitioned", True)
        trig = getattr(unreal.PCGComponentGenerationTrigger, "GENERATE_AT_RUNTIME", None)
        if trig is not None:
            comp.set_editor_property("generation_trigger", trig)
        return True
    except Exception:
        return False

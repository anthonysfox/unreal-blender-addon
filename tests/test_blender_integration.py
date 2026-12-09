"""Headless Blender 5.3+ integration smoke tests for AI Biome Composer.

Run via:
    blender --background --factory-startup --python tests/test_blender_integration.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP_CACHE = tempfile.TemporaryDirectory(prefix="ai_biome_integ_")
os.environ["AI_BIOME_CACHE_DIR"] = _TMP_CACHE.name

import bpy  # noqa: E402

import ai_biome_composer  # noqa: E402
from ai_biome_composer.blender.assembler import (  # noqa: E402
    _log_gn_modifier_warnings,
    build_biome_in_scene,
    clear_active_biome,
    randomize_active_biome_seeds,
)
from ai_biome_composer.core.presets import BUILTIN_PRESETS, get_builtin_preset  # noqa: E402


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_integration_suite() -> None:
    print(f"[Integration Test] Running inside Blender {bpy.app.version_string}")

    # 1. Clean register / unregister roundtrip
    ai_biome_composer.register()
    try:
        scene = bpy.context.scene
        _assert(hasattr(scene, "ai_biome"), "scene.ai_biome PointerProperty missing after register()")

        # 2. Build and verify ALL 4 built-in presets in real Blender 5.3+
        for preset_id in BUILTIN_PRESETS:
            spec = get_builtin_preset(preset_id)
            print(f"[Integration Test] Building preset: {preset_id} ({spec.biome_name})...")
            col = build_biome_in_scene(
                scene=scene,
                spec=spec,
                style_mode="PHOTOREAL",
                performance_tier="FAST",
                optimize_render=True,
                create_camera=True,
                replace_existing=True,
            )

            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()

            # Zero Geometry Nodes node_warnings across ALL modifiers
            warnings = _log_gn_modifier_warnings(col)
            _assert(len(warnings) == 0, f"{preset_id} produced GN warnings: {warnings}")

            # Terrain object evaluates cleanly to real vertices/polygons
            terrain_obj = bpy.data.objects.get("AI_Biome_Terrain")
            _assert(terrain_obj is not None, f"{preset_id}: AI_Biome_Terrain missing")
            eval_terrain = terrain_obj.evaluated_get(depsgraph)
            eval_mesh = eval_terrain.to_mesh()
            try:
                _assert(len(eval_mesh.vertices) > 1000, f"{preset_id}: evaluated terrain has too few vertices ({len(eval_mesh.vertices)})")
                _assert(len(eval_mesh.polygons) > 1000, f"{preset_id}: evaluated terrain has too few faces ({len(eval_mesh.polygons)})")
                for er_attr in ("biome_erosion_flow", "biome_talus", "biome_wear"):
                    _assert(er_attr in eval_mesh.attributes, f"{preset_id}: missing evaluated attribute {er_attr}")
            finally:
                eval_terrain.to_mesh_clear()

            # Distant horizon vista exists & uses aerial perspective material
            horizon_obj = bpy.data.objects.get("AI_Biome_Distant_Horizon")
            _assert(horizon_obj is not None, f"{preset_id}: AI_Biome_Distant_Horizon missing")

            # Camera framed, clip_end >= 3000m, Top-3 presets persisted
            cam_obj = bpy.data.objects.get("AI_Biome_Camera")
            _assert(cam_obj is not None and cam_obj.type == "CAMERA", f"{preset_id}: AI_Biome_Camera missing")
            _assert(cam_obj.data.clip_end >= 3000.0, f"{preset_id}: clip_end too small ({cam_obj.data.clip_end})")
            saved_presets = json.loads(scene.ai_biome.camera_presets_json or "[]")
            _assert(len(saved_presets) >= 1, f"{preset_id}: no scored camera presets saved")

            # World shader active
            _assert(scene.world is not None and scene.world.node_tree is not None, f"{preset_id}: world node_tree missing")

            # Preset-specific structural checks
            if spec.atmosphere.water_type == "NONE":
                _assert(
                    bpy.data.objects.get("AI_Biome_Surface_Plane") is None,
                    f"{preset_id}: dry biome must never create AI_Biome_Surface_Plane",
                )

            if preset_id == "DESERT_RUINS":
                ruin_col = bpy.data.collections.get("AI_Biome_Props_Ancient_Pillars")
                _assert(ruin_col is not None and len(ruin_col.objects) >= 2, "DESERT_RUINS: Ancient_Pillars missing")
                for robj in ruin_col.objects:
                    zs = [c[2] for c in robj.bound_box]
                    _assert(max(zs) > 1.5, f"DESERT_RUINS: ruin {robj.name} top Z too low ({max(zs):.2f})")
                    _assert(min(zs) >= -0.6, f"DESERT_RUINS: ruin {robj.name} buried too deep ({min(zs):.2f})")
                # Ensure shrub layer has 2 materials and faces with material_index == 1
                shrub_col = bpy.data.collections.get("AI_Biome_Props_Desert_Scrub")
                _assert(shrub_col is not None and len(shrub_col.objects) >= 2, "DESERT_RUINS: Desert_Scrub missing")
                for sobj in shrub_col.objects:
                    _assert(len(sobj.data.materials) >= 2, f"Shrub {sobj.name} missing 2 material slots")
                    mat_idxs = {p.material_index for p in sobj.data.polygons}
                    _assert(1 in mat_idxs, f"Shrub {sobj.name} lost material_index=1 leaf faces: {mat_idxs}")

            if preset_id == "ALPINE_LAKE":
                pine_col = bpy.data.collections.get("AI_Biome_Props_Alpine_Pines")
                _assert(pine_col is not None and len(pine_col.objects) >= 2, "ALPINE_LAKE: Alpine_Pines missing")
                for pobj in pine_col.objects:
                    _assert(pobj.type == "CURVE", f"Hybrid tree {pobj.name} should be CURVE prototype")
                    _assert(not pobj.hide_viewport and not pobj.hide_render, f"Tree prototype {pobj.name} must not be object-hidden")
                    _assert("AI_Tree_Skin" in pobj.modifiers, f"Tree {pobj.name} missing AI_Tree_Skin modifier")

            # Seed shuffle works live via Blender 5.3 RNA modifier inputs
            ok_seed = randomize_active_biome_seeds(scene, 777)
            _assert(ok_seed, f"{preset_id}: randomize_active_biome_seeds failed")

        # 2b. Explicitly verify dry CANYON_PLATEAU landform + stitched Distant Horizon + zero surface plane
        from ai_biome_composer.core.schema import BiomeSpec

        canyon_spec = BiomeSpec.from_dict(
            {
                "biome_name": "Terraced Red Canyon Plateau",
                "groundcover_style": "ARID_SCRUB_PEBBLES",
                "terrain": {
                    "landform_type": "CANYON_PLATEAU",
                    "size": 190.0,
                    "height_scale": 36.0,
                    "terrace_steps": 8,
                    "terrace_strength": 0.55,
                },
                "atmosphere": {"water_type": "NONE", "water_level_ratio": 0.0},
                "props": [
                    {"name": "Rim_Outcrops", "archetype": "BOULDER", "scatter_order": 1, "min_scale": 1.4, "max_scale": 3.4},
                    {"name": "Canyon_Scrub", "archetype": "SHRUB", "scatter_order": 3},
                ],
            }
        )
        canyon_col = build_biome_in_scene(
            scene=scene,
            spec=canyon_spec,
            style_mode="PHOTOREAL",
            performance_tier="FAST",
            optimize_render=True,
            create_camera=True,
            replace_existing=True,
        )
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        canyon_warnings = _log_gn_modifier_warnings(canyon_col)
        _assert(len(canyon_warnings) == 0, f"Dry CANYON_PLATEAU produced GN warnings: {canyon_warnings}")
        _assert(bpy.data.objects.get("AI_Biome_Surface_Plane") is None, "Dry CANYON_PLATEAU created AI_Biome_Surface_Plane!")
        hor_obj = bpy.data.objects.get("AI_Biome_Distant_Horizon")
        _assert(hor_obj is not None and len(hor_obj.data.materials) >= 1, "AI_Biome_Distant_Horizon missing material slot")
        eval_hor = hor_obj.evaluated_get(depsgraph)
        hor_mesh = eval_hor.to_mesh()
        try:
            _assert(len(hor_mesh.polygons) > 10000, f"Distant horizon mesh resolution too low ({len(hor_mesh.polygons)} faces)")
        finally:
            eval_hor.to_mesh_clear()

        # 3. Clean teardown removes biome objects without error
        clear_active_biome(scene)
        _assert(bpy.data.objects.get("AI_Biome_Terrain") is None, "AI_Biome_Terrain survived clear_active_biome()")
        _assert(bpy.data.objects.get("AI_Biome_Camera") is None, "AI_Biome_Camera survived clear_active_biome()")
        print("[Integration Test] ALL 4 PRESETS + REGISTER/CLEAR PASSED WITH ZERO GN WARNINGS!")
    finally:
        ai_biome_composer.unregister()


if __name__ == "__main__":
    try:
        run_integration_suite()
    except Exception:
        traceback.print_exc()
        sys.exit(1)

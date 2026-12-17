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
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP_CACHE = tempfile.TemporaryDirectory(prefix="ai_biome_integ_")
os.environ["AI_BIOME_CACHE_DIR"] = _TMP_CACHE.name

try:
    import bpy  # noqa: E402
except ImportError as exc:  # pragma: no cover - integration suite runs inside Blender
    raise unittest.SkipTest("Headless Blender integration tests require Blender 'bpy'.") from exc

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

        # 2c. Verify 360-degree procedural rock_builder produces 100% watertight manifold meshes across all 5 ROCK_GEOLOGIES
        import random
        import bmesh
        from ai_biome_composer.blender.props.rock_builder import (
            build_geology_boulder_mesh,
            build_geology_spire_mesh,
        )
        from ai_biome_composer.blender.props.scan_importer import _is_open_backed_shell
        from ai_biome_composer.core.schema import ROCK_GEOLOGIES

        for idx, geol in enumerate(ROCK_GEOLOGIES):
            for kind, fn in (("boulder", build_geology_boulder_mesh), ("spire", build_geology_spire_mesh)):
                rng = random.Random(500 + idx * 31 + (0 if kind == "boulder" else 17))
                rock_mesh = fn(
                    f"Test_{geol}_{kind}",
                    rng,
                    rock_geology=geol,
                    angularity=0.75 if geol in {"VOLCANIC_BASALT", "SHARP_SLATE"} else 0.45,
                    stratification=0.80 if geol == "SEDIMENTARY_LAYERED" else 0.30,
                    is_stylized=False,
                    performance_tier="BALANCED",
                )
                _assert(len(rock_mesh.polygons) > 20, f"{geol} {kind} has too few faces ({len(rock_mesh.polygons)})")
                bm_chk = bmesh.new()
                bm_chk.from_mesh(rock_mesh)
                open_edges = sum(1 for e in bm_chk.edges if e.is_boundary)
                zs = [v.co.z for v in bm_chk.verts]
                bm_chk.free()
                _assert(open_edges == 0, f"{geol} {kind} is NOT watertight: {open_edges} open boundary edges!")
                _assert(min(zs) < -0.10, f"{geol} {kind} not slope-grounded below Z=0 (min_z={min(zs):.3f})")
                _assert(max(zs) > 0.35, f"{geol} {kind} too flat above ground (max_z={max(zs):.3f})")
                _assert(not _is_open_backed_shell(rock_mesh), f"Closed {geol} {kind} falsely flagged as open-backed shell")
                bpy.data.meshes.remove(rock_mesh)

        # Verify _is_open_backed_shell detects a synthetic hollow 2.5D half-sphere shell
        bm_shell = bmesh.new()
        bmesh.ops.create_icosphere(bm_shell, subdivisions=3, radius=1.5)
        bmesh.ops.delete(bm_shell, geom=[f for f in bm_shell.faces if f.calc_center_median().y < 0.0], context="FACES")
        shell_mesh = bpy.data.meshes.new("Test_Hollow_Cliff_Shell")
        bm_shell.to_mesh(shell_mesh)
        bm_shell.free()
        _assert(_is_open_backed_shell(shell_mesh, obj_name="cliff_scan_01"), "Hollow half-sphere shell was NOT rejected!")
        bpy.data.meshes.remove(shell_mesh)

        # 2d. Verify spatial composition: PATH spline, HERO_CLEARING zone, SINGLE_HERO placement, and zero GN warnings
        composed_spec = BiomeSpec.from_dict(
            {
                "biome_name": "Forest Trail Shrine",
                "groundcover_style": "FOREST_MOSS_FERNS",
                "terrain": {"landform_type": "ROLLING_PLAINS", "size": 160.0, "height_scale": 18.0},
                "atmosphere": {"water_type": "NONE", "water_level_ratio": 0.0},
                "splines": [
                    {"role": "PATH", "points_xy": [[0.0, -0.75], [0.06, -0.35], [0.0, 0.05]], "width_m": 4.0, "carve_depth": 0.35},
                ],
                "zones": [
                    {"role": "HERO_CLEARING", "center_xy": [0.0, 0.05], "radius_m": 13.0, "flatten_strength": 0.65},
                ],
                "composition": {
                    "focal_point_xy": [0.0, 0.05],
                    "camera_approach_xy": [0.0, -0.60],
                    "camera_style": "LOW_ANGLE_HERO",
                    "lighting_relation": "SIDE_RAKING",
                },
                "props": [
                    {"name": "HeroShrine", "archetype": "RUIN_PILLAR", "scatter_order": 1, "placement_rule": "SINGLE_HERO"},
                    {"name": "ForestTrees", "archetype": "BROADLEAF_TREE", "scatter_order": 2, "density": 0.015},
                ],
            }
        )
        comp_col = build_biome_in_scene(
            scene=scene,
            spec=composed_spec,
            style_mode="PHOTOREAL",
            performance_tier="FAST",
            optimize_render=True,
            create_camera=True,
            replace_existing=True,
        )
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        comp_warnings = _log_gn_modifier_warnings(comp_col)
        _assert(len(comp_warnings) == 0, f"Composed spline/SINGLE_HERO biome produced GN warnings: {comp_warnings}")
        _assert(bpy.data.objects.get("AI_Biome_Spline_Path") is not None, "AI_Biome_Spline_Path curve missing")
        _assert(bpy.data.objects.get("AI_Biome_Hero_Clearing") is not None, "AI_Biome_Hero_Clearing empty missing")
        t_eval = bpy.data.objects["AI_Biome_Terrain"].evaluated_get(depsgraph)
        t_mesh = t_eval.to_mesh()
        try:
            _assert("biome_path_mask" in t_mesh.attributes, "Missing evaluated biome_path_mask attribute")
            _assert("biome_clearing_mask" in t_mesh.attributes, "Missing evaluated biome_clearing_mask attribute")
        finally:
            t_eval.to_mesh_clear()

        # 2e. Verify surface_story GN sockets + UE5 Pack Export (16-bit PNG, masks, layout.json)
        import struct
        from ai_biome_composer.blender.node_graph import get_modifier_input
        from ai_biome_composer.export.ue5_exporter import export_ue5_pack

        eco_mod = bpy.data.objects["AI_Biome_Terrain"].modifiers.get("AI_Biome_Ecosystem")
        _assert(eco_mod is not None and eco_mod.node_group is not None, "AI_Biome_Ecosystem modifier missing")
        iface_names = {
            item.name
            for item in eco_mod.node_group.interface.items_tree
            if getattr(item, "item_type", "") == "SOCKET"
        }
        for sock_name in ("Wind Direction Deg", "Wind Strength", "Patch Dryness", "Decay Ratio"):
            _assert(sock_name in iface_names, f"Missing surface_story GN socket: {sock_name}")
            _assert(get_modifier_input(eco_mod, sock_name) is not None, f"Unreadable surface_story GN socket: {sock_name}")

        ue5_out = Path(_TMP_CACHE.name) / "ue5_pack_smoke"
        ue5_summary = export_ue5_pack(output_dir=str(ue5_out), resolution=505, spec=composed_spec)
        expected_files = (
            "heightmap.png",
            "mask_path.png",
            "mask_shoreline.png",
            "mask_clearing.png",
            "mask_slope.png",
            "mask_moisture.png",
            "layout.json",
            "biome_spec.json",
            "import_to_unreal.py",
            "ue5_landscape_material.py",
        )
        for fname in expected_files:
            fpath = ue5_out / fname
            _assert(fpath.is_file() and fpath.stat().st_size > 0, f"UE5 export missing or empty file: {fname}")

        png_bytes = (ue5_out / "heightmap.png").read_bytes()
        _assert(png_bytes[:8] == b"\x89PNG\r\n\x1a\n", "heightmap.png invalid PNG signature")
        _assert(png_bytes[12:16] == b"IHDR", "heightmap.png missing IHDR chunk")
        w, h, bit_depth, color_type = struct.unpack(">IIBB", png_bytes[16:26])
        _assert((w, h, bit_depth, color_type) == (505, 505, 16, 0), f"Unexpected heightmap IHDR: {(w, h, bit_depth, color_type)}")

        layout = json.loads(Path(ue5_summary["layout_path"]).read_text(encoding="utf-8"))
        _assert(layout["format"] == "ai_biome_composer.ue5_landscape_pack", f"Unexpected UE5 layout format: {layout.get('format')}")
        _assert(layout["landscape"]["scale_z_cm"] > 0.0, "UE5 layout scale_z_cm must be positive")
        _assert(len(layout.get("splines") or []) >= 1, "UE5 layout missing exported PATH spline")
        _assert(layout.get("hero_clearing") is not None, "UE5 layout missing exported hero_clearing")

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

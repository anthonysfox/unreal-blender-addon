"""Offline P2 checks. Load the shared package without Blender's entry point."""

import importlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


package = ModuleType("reference_test_package")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[package.__name__] = package
reference = importlib.import_module(f"{package.__name__}.export.ue5_reference_biome")
pipeline = reference._load_sibling("ue5_build_pipeline")
scatter = reference._load_sibling("ue5_pcg_scatter")


class ReferenceBiomeTests(unittest.TestCase):
    def test_reference_spec(self):
        spec = reference.get_builtin_preset(reference.PRESET)
        self.assertEqual(spec.biome_id, "temperate_deciduous_forest")
        self.assertEqual(spec.terrain.size, 250)
        half = spec.terrain.size * 50
        self.assertEqual(half, 12500)
        self.assertFalse(scatter.is_partitioned_extent(half, half))
        self.assertTrue(scatter.is_partitioned_extent(15000, half))
        self.assertEqual(spec.terrain.seed, 50501)
        self.assertEqual(spec.zones[0].radius_m, 22)
        self.assertEqual(spec.atmosphere.water_type, "NONE")
        self.assertEqual(spec.to_dict(), reference.get_builtin_preset(reference.PRESET).to_dict())
        spec.terrain.seed = 1
        self.assertEqual(reference.get_builtin_preset(reference.PRESET).terrain.seed, reference.REFERENCE_SEED)

    def test_camera_recipe(self):
        views = reference.reference_cameras()
        self.assertEqual([v["id"] for v in views], [
            "wide_establishing", "clearing_canopy", "forest_edge", "trunk_contact", "rock_foliage"])
        self.assertEqual([v["focal_length_mm"] for v in views], [24, 35, 40, 50, 50])
        self.assertEqual([v["look_at_m"] for v in views[-2:]], [[23, 7, 0.35], [-12, 14, 0.4]])
        for view in views:
            self.assertEqual(view["sensor_width_mm"], 36)
            for key in ("position_m", "look_at_m"):
                x, y, z = view[key]
                self.assertLess(max(abs(x), abs(y)), 125)
                self.assertGreater(z, 0)
        views[0]["position_m"][0] = 0
        self.assertEqual(reference.reference_cameras()[0]["position_m"], [-65, -50, 18])

    def test_local_palette_order_limits_and_matching_maps(self):
        paths = ["/Game/Trees/Oak_" + s for s in "DCBAA"] + [
            "/Game/Boulder_A", "/Game/Boulder_B", "/Game/Fern", "/Game/Grass",
            "/Game/Debris", "/Game/Fallen_Leaves", "/Engine/Oak", "D:/Tree", "/Game/Oak_LOD1"]
        textures = ["/Game/Forest/T_Soil_" + suffix for suffix in ("B", "N", "ORM")]
        usable = Mock(return_value=True)
        palette = reference.select_assets(paths, textures, usable)
        self.assertFalse(palette["missing"])
        self.assertEqual(palette["slots"]["TreeMeshes"], ["/Game/Trees/Oak_" + s for s in "ABC"])
        self.assertEqual(palette, reference.select_assets(reversed(paths), reversed(textures), usable))
        self.assertTrue(all(c.args[1].startswith("/Game/") for c in usable.call_args_list))
        mixed = reference.select_assets([], textures[:2] + ["/Game/Forest/T_Other_ORM"], usable)
        self.assertIn("Ground", mixed["missing"])

    def test_ground_prefers_surfaces_over_prop_textures(self):
        def maps(prefix):
            return [f"{prefix}_{suffix}" for suffix in ("B", "N", "ORM")]
        prop = maps("/Game/Fab/Megascans/3D/Forest_Boulder_a/T_Forest_Ground")
        surface = maps("/Game/Fab/Megascans/Surfaces/Soil_b/T_Soil")
        ground = next(reference._ground_sets(prop + surface))
        self.assertTrue(all("/Surfaces/" in path for path in ground.values()))
        self.assertEqual(list(reference._ground_sets(prop)), [])

    def test_packs_group_by_folder_and_match_on_full_path(self):
        root = "/Game/Fab/Megascans/Plants/"
        ferns = [f"{root}Silvery_Fern_a/Medium/SM_a_Var{v}" for v in "ABCDEFGH"]
        other = [f"{root}Wood_Fern_b/Medium/SM_b_VarA"]
        self.assertEqual(reference._pack_key(ferns[0]), root + "Silvery_Fern_a")
        self.assertEqual(reference._group_by_pack(ferns[:2] + other), [ferns[:2], other])
        chosen = reference.select_assets(ferns + other, [], lambda *_: True)["slots"]["FernMeshes"]
        self.assertEqual(chosen, ferns[:reference.MAX_VARIANTS_PER_PACK] + other)

    def test_megaplant_parts_never_enter_the_palette(self):
        parts = ["/Game/Megaplant_Library/Plant_Bracken_Fern/Instances/Branch_Bracken_Fern_01",
                 "/Game/Megaplant_Library/Shrub_Greasewood/SM_Greasewood_Bush",
                 "/Game/Elsewhere/Instances/Fern_Frond"]
        usable = Mock(return_value=True)
        palette = reference.select_assets(parts, [], usable)
        self.assertEqual(palette["slots"], {})
        usable.assert_not_called()

    def test_optional_deadwood_and_shrubs(self):
        root = "/Game/Fab/Megascans/"
        branch = root + "3D/Grassland_English_Tree_Branch_Wood_Medium_02_v/Medium/v_tier_2/StaticMeshes/v_tier_2"
        stump = root + "3D/Forest_American_Tree_Stump_Wood_Medium_01_w/Medium/w_tier_2"
        locust = root + "Plants/Black_Locust_w/Medium/SM_w_VarA"
        spindle = root + "Plants/European_Spindle_w/Medium/SM_s_VarA"
        palette = reference.select_assets([branch, stump, locust, spindle], [], lambda *_: True)
        self.assertEqual(palette["slots"], {"DeadwoodMeshes": sorted([branch, stump]),
                                            "ShrubMeshes": [locust, spindle]})
        self.assertEqual(palette["missing"], [*reference.LIMITS, "Ground"])
        self.assertEqual(reference.select_assets([], [], lambda *_: True)["missing"], palette["missing"])

    def test_deciduous_scatter_seating(self):
        rules = scatter.biome_slot_rules("temperate_deciduous_forest")
        self.assertEqual(rules["BoulderMeshes"]["normal_z"][1], 1.0)
        self.assertLessEqual(max(map(abs, rules["LitterMeshes"]["sink"])), 1.0)
        mesh = "/Game/Fab/Megascans/3D/Branch_a/SM_a"
        def deadwood(path):
            plan = scatter.scatter_plan("t", {"DeadwoodMeshes": {"entries": [(path, 60)]}}, water_z_cm=None,
                                        path_mask=None, projection=None, z_range_cm=(0, 100),
                                        biome_id="temperate_deciduous_forest")
            return plan["branches"][0]
        scanned = deadwood(mesh)
        self.assertEqual((scanned["sink"], scanned["lay"]), ((-2.0, 0.0), False))
        self.assertTrue(deadwood("/Game/PVE/Branch_Dead_01")["lay"])

    def test_dead_leaves_are_flat_leaf_mats_not_deadwood(self):
        mesh = "/Game/Fab/Megascans/Plants/Dead_Leaves_rbtnZ/High/rbtnZ_tier_1/StaticMeshes/SM_rbtnZ_VarA"
        ue = Mock()
        ue.StaticMesh = type("StaticMesh", (), {})
        flat = ue.StaticMesh()
        flat.get_bounding_box = lambda: SimpleNamespace(
            min=SimpleNamespace(x=0, y=0, z=0), max=SimpleNamespace(x=40, y=30, z=0.5))
        registry = ue.AssetRegistryHelpers.get_asset_registry.return_value
        registry.is_loading_assets.return_value = False
        registry.get_assets_by_path.return_value = [
            SimpleNamespace(package_name=mesh, asset_class_path=SimpleNamespace(asset_name="StaticMesh"))]
        ue.EditorAssetLibrary.load_asset.return_value = flat
        with patch.dict(sys.modules, unreal=ue):
            self.assertEqual(reference._project_palette()["slots"], {"LeafMeshes": [mesh]})

    def test_secondary_surface_and_single_surface_fallback(self):
        def maps(pack):
            return [f"/Game/Fab/Megascans/Surfaces/{pack}/T_x_{suffix}" for suffix in ("B", "N", "ORM")]
        floor, leaves = maps("Forest_Floor_a"), maps("Fallen_Leaves_b")
        both = reference.select_assets([], leaves + floor, lambda *_: True)
        self.assertIn("Forest_Floor", both["ground"]["base_color"])
        self.assertIn("Fallen_Leaves", both["ground_secondary"]["base_color"])
        single = reference.select_assets([], floor, lambda *_: True)
        self.assertEqual(single["ground"], both["ground"])
        self.assertEqual(single["ground_secondary"], {})
        material = reference._load_sibling("ue5_landscape_material")
        on = material.ground_blend_updates(both["ground_secondary"])
        self.assertTrue(on["switches"]["GroundB_UseTextures"])
        self.assertEqual(sorted(on["textures"]), ["GroundB_BaseColor", "GroundB_Normal", "GroundB_ORM"])
        self.assertFalse(material.ground_blend_updates({})["switches"]["GroundB_UseTextures"])

    def test_camera_sightlines_are_kept_clear(self):
        cameras = [{"position_cm": [-6500, -5000, 1900]}, {"position_cm": [800, -1400, 170]}]
        boxes = reference.camera_exclusions(cameras)
        self.assertEqual(boxes, [(-6500, -5000, 450.0), (800, -1400, 450.0)])
        slots = {"TreeMeshes": {"entries": [("/Game/Oak", 60)]}}
        plan = scatter.scatter_plan("t", slots, water_z_cm=None, path_mask=None, projection=None,
                                    z_range_cm=(0, 100), exclusions=boxes)
        self.assertEqual(plan["exclusions"], [[-6500, -5000, 450], [800, -1400, 450]])

    def test_reference_groundcover_reaches_the_wide_shot(self):
        rules = scatter.biome_slot_rules("temperate_deciduous_forest")
        for slot in ("GrassMeshes", "FernMeshes"):
            self.assertTrue(all(14000 <= end <= 20000 for _, _, end in rules[slot]["tiers"]), slot)
        for slot in ("LeafMeshes", "LitterMeshes"):
            self.assertGreaterEqual(rules[slot]["cull_distance"][1], 14000)
        self.assertEqual(rules["LeafMeshes"]["sink"], (-0.3, 0.2))
        # The sampler cannot place more than one point per cell; keep the configured densities reachable.
        for slot in ("GrassMeshes", "FernMeshes", "LitterMeshes", "LeafMeshes", "ShrubMeshes"):
            rule = rules[slot]
            cell_m = 2 * rule["extent"] * (1 + rule["looseness"]) / 100
            share = max((part for part, _, _ in rule.get("tiers", ())), default=1.0)
            self.assertLessEqual(rule["density"] * share, 1 / cell_m ** 2, slot)

    def test_registry_missing_and_unloadable_assets(self):
        ue = Mock()
        ue.StaticMesh = type("StaticMesh", (), {})
        tree = ue.StaticMesh()
        tree.get_bounding_box = lambda: SimpleNamespace(
            min=SimpleNamespace(x=0, y=0, z=0), max=SimpleNamespace(x=200, y=200, z=900))
        registry = ue.AssetRegistryHelpers.get_asset_registry.return_value
        registry.is_loading_assets.return_value = False
        registry.get_assets_by_path.return_value = [
            SimpleNamespace(package_name=p, asset_class_path=SimpleNamespace(asset_name=kind))
            for p, kind in [("/Game/Trees/Oak", "StaticMesh"), ("/Game/Trees/Birch", "StaticMesh"),
                            ("/Game/Boulder", "Material"), ("/Engine/Fern", "StaticMesh")]]
        ue.EditorAssetLibrary.load_asset.side_effect = lambda path: tree if path.endswith("Oak") else None
        with patch.dict(sys.modules, unreal=ue):
            palette = reference._project_palette()
        registry.get_assets_by_path.assert_called_once_with("/Game", recursive=True)
        self.assertEqual(palette["slots"], {"TreeMeshes": ["/Game/Trees/Oak"]})
        self.assertEqual(palette["missing"], [*reference.LIMITS, "Ground"])

    def test_reserved_subjects_follow_available_slots(self):
        ue, placement = Mock(), Mock()
        placement.seat.return_value = (75, 0.8)
        ue.EditorAssetLibrary.load_asset.return_value.get_bounding_box.return_value.min.z = -5
        views = [{"id": "trunk_contact", "look_at_cm": [2300, 700, 135]},
                 {"id": "rock_foliage", "look_at_cm": [-1200, 1400, 140]}]
        for slot, name, pos in [("TreeMeshes", "trunk_contact", [2300, 700, 100]),
                                ("BoulderMeshes", "rock_foliage", [-1200, 1400, 75])]:
            placed = reference._place_subjects(ue, "tile", {slot: ["/Game/Subject"]},
                                               lambda x, y: 100, placement, views)
            self.assertEqual(placed, {name: {"mesh": "/Game/Subject", "location_cm": pos}})
        self.assertEqual(ue.get_editor_subsystem.return_value.spawn_actor_from_object.call_count, 2)

    def test_pipeline_with_and_without_scatter(self):
        for available in (False, True):
            with self.subTest(available=available):
                self._run_mock_build(available)

    def _run_mock_build(self, available):
        ue = Mock()
        ue.EditorAssetLibrary.does_directory_exist.return_value = False
        ue.EditorAssetLibrary.does_asset_exist.return_value = False
        ue.get_editor_subsystem.return_value.get_all_level_actors.return_value = []
        session = SimpleNamespace(has_unsaved_level=lambda: False, _create_level=Mock(),
                                  _write_recipe=Mock(), save_level=Mock(),
                                  generate_pack_async=Mock(side_effect=lambda **kw: kw["on_done"]("pack", "")))
        spec = reference.get_builtin_preset(reference.PRESET).to_dict()
        layout = {"biome_name": spec["biome_name"], "biome_spec": spec, "surroundings": None}
        palette = reference.select_assets(["/Game/Fern"] if available else [], [], lambda *_: True)
        importer = reference._load_sibling("ue5_import")
        wirer = reference._load_sibling("ue5_fab_wirer")
        rocks = reference._load_sibling("ue5_rock_placement")
        pipe_mod = reference._load_sibling("ue5_build_pipeline")
        heights = rocks.HeightField((-12500, -12500), (25000, 25000), (2, 2), [100] * 4)
        results, stages = [], []
        with (patch.dict(sys.modules, unreal=ue),
              patch.object(importer, "load_layout", return_value=layout),
              patch.object(importer, "run", return_value={}),
              patch.object(reference, "_project_palette", return_value=palette),
              patch.object(wirer, "find_landscape", return_value=(Mock(), "reference_clearing")),
              patch.object(wirer, "wire_scatter", return_value={}) as wire,
              patch.object(rocks, "read_heights", return_value=heights),
              patch.object(reference, "_lighting", lambda ctx: {}),
              patch.object(pipe_mod, "watch_scatter_async") as watch):
            job = reference.run_reference_biome(session, on_done=results.append,
                                                on_stage=lambda stage, ctx: stages.append(stage))
            if available:
                self.assertFalse(results)
                self.assertFalse(wire.call_args.kwargs["tree_proxy"])
                watch.call_args.args[2](12)
            else:
                wire.assert_not_called()
                watch.assert_not_called()
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.assertEqual(result["job_id"], job)
        self.assertEqual(stages, list(pipeline.PIPELINE_STAGES))
        self.assertEqual(result["missing_asset_slots"], palette["missing"])
        self.assertTrue(result["preview"]["skipped"] and result["validation"]["skipped"])
        request = session.generate_pack_async.call_args.kwargs
        self.assertEqual((request["preset"], request["seed"], request["world_size"], request["resolution"]),
                         ("REFERENCE_CLEARING", 50501, "Single Tile", 1009))
        recipe = result["recipe"]
        self.assertEqual(recipe["placements"], {})
        self.assertEqual(recipe["cameras"][0]["position_cm"], [-6500, -5000, 1900])
        self.assertEqual(recipe["assets"], palette)
        json.dumps(recipe)
        session._write_recipe.assert_called_once_with(session.slug, recipe)
        session.save_level.assert_called_once()

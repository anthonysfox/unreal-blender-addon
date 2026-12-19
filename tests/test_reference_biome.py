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

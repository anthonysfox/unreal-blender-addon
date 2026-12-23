"""Offline P2 checks. Load the shared package without Blender's entry point."""

import importlib
import json
import tempfile
from copy import deepcopy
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
        self.assertEqual(reference.reference_cameras()[0]["position_m"], [-65, -50, 12])
        self.assertEqual(reference.reference_cameras()[-1]["position_m"], [-15, 12, 0.85])
        self.assertEqual(reference.BASELINE_WIDE, ("wide_establishing", (-65, -50, 18), (0, 0, 3), 24))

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

    def test_reference_leaf_repeats_and_soil(self):
        for surface, repeat, macro in (("Fallen_Leaves_rmqljcp0", 60, 75), ("Other", 200, 200 / 0.23)):
            ue = Mock()
            palette = {"ground": {}, "ground_secondary": {"base_color": surface}, "missing": []}
            with patch.dict(sys.modules, unreal=ue), patch.object(reference, "_project_palette", return_value=palette):
                reference._materials({"slug": "tile", "recipe": {}})
            calls = ue.MaterialEditingLibrary.set_material_instance_scalar_parameter_value.call_args_list
            values = {call.args[1]: call.args[2] for call in calls}
            self.assertAlmostEqual(1 / values["GroundB_Tiling"], repeat)
            self.assertAlmostEqual(repeat / values["GroundB_MacroScale"], macro)
            self.assertEqual(values["GroundB_Amount"], 0.50)
            self.assertLess(values["SoilValue"], 0.70)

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

    def test_rock_projection_includes_tilt_pivot_and_scale(self):
        placement = reference._load_sibling("ue5_rock_placement")
        # Local Z projects along world X. A contact-only box misses this overhang.
        box = placement.silhouette_box(((-10, -20, 0), (10, 20, 100)),
                                       {"x": (0, 1, 0), "z": (0.6, 0, 0.8),
                                        "at": (10, 20, 30), "scale": 2})
        for value, expected in zip(box, (70, 20, 20, 92, 90)):
            self.assertAlmostEqual(value, expected)
        small = reference._padded_box((0, 0, 15, 15, 0), 100, 13.5)
        self.assertEqual(small[2:4], (15, 15))
        large = reference._padded_box((0, 0, 90, 80, 0), 60, 13.5)
        self.assertEqual(large[2:4], (136.5, 126.5))

    def test_reference_masks_and_bounds_calibration(self):
        heights = {"tuft": 26, "wild": 65, "tall": 155, "fern": 35, "rock": 120}
        bounds = {p: ((-30, -30, 0), (30, 30, h)) for p, h in heights.items()}
        slots = {"GrassMeshes": ["tuft", "wild", "tall"], "FernMeshes": ["fern"],
                 "BoulderMeshes": ["rock"], "TreeMeshes": ["Conifer", "Deciduous"],
                 "LeafMeshes": ["mat"], "LitterMeshes": ["twig"], "ShrubMeshes": ["bush"]}
        plan = scatter.scatter_plan("test", {s: {"entries": [(p, 60) for p in paths]}
                                             for s, paths in slots.items()}, water_z_cm=None,
                                    path_mask=None, projection=None, z_range_cm=(0, 100),
                                    biome_id="temperate_deciduous_forest")
        plan["seated"] = {"BoulderMeshes": {"rock": [
            {"at": (500, 0, 0), "x": (1, 0, 0), "z": (0, 0, 1), "scale": 1.5}]}}
        recipe = {"placements": {"rock_foliage": {"mesh": "rock", "location_cm": (100, 0, 0)}},
                  "cameras": [{"id": name, "position_cm": (-300, 0, 80), "look_at_cm": (100, 0, 40)}
                              for name in ("wide_establishing", "rock_foliage", "trunk_contact")]}
        original = [(b["density"], b["cull_distance"], b["scale"]) for b in plan["branches"]]
        reference._configure_scatter(plan, recipe, bounds, (0, 0))
        masks = plan["exclusion_boxes"]
        self.assertEqual(len(masks["foreground"]), 8)
        self.assertEqual(masks["foreground"][0], (-270, 0, 65, 45, 0))
        self.assertEqual(masks["foreground"][1][2], 80)
        self.assertEqual([box[3] for box in masks["wide"]], [250, 375, 500])
        self.assertEqual(masks["wide"][-1][0] + masks["wide"][-1][2], -300 + 1800)
        by_slot = {b["slot"]: b for b in plan["branches"]}
        for b, (density, cull, scale) in zip(plan["branches"], original):
            slot = b["slot"]
            factor = {"GrassMeshes": 1.55, "FernMeshes": 1.8, "LeafMeshes": 1.2}.get(slot, 1)
            self.assertAlmostEqual(b["density"], density * factor, places=6)
            expected = (9500, 13000) if slot in ("LeafMeshes", "LitterMeshes") else cull
            if slot in ("GrassMeshes", "FernMeshes"):
                expected = (cull[0] + 2500, cull[1] + 3000)
            self.assertEqual(b["cull_distance"], expected)
            if slot in scatter.REFERENCE_LOD_SCALES:
                self.assertGreater(b["instance_lod_distance_scale"], 1)
            else:
                self.assertNotIn("instance_lod_distance_scale", b)
            if slot == "LeafMeshes":
                for old, new in zip(scale, b["scale"]):
                    self.assertEqual(new, tuple(v * 1.45 for v in old))
            if b["slot"] in ("GrassMeshes", "FernMeshes"):
                cell_m = 2 * b["extent"] * (1 + b["looseness"]) / 100
                self.assertLessEqual(b["density"] * cell_m ** 2, 1)
                self.assertEqual([box[0] for box in masks[b["exclude"][1]]], [500, 100])
                scattered, hero = masks[b["exclude"][1]]
                self.assertEqual(scattered, reference._padded_box((500, 0, 45, 45, 0), b["reach_cm"], b["extent"]))
                self.assertGreaterEqual(hero[2], 30)
                path = b["entries"][0][0]
                self.assertLessEqual(b["scale"][1][0] * heights[path], 72.001)
                if path == "tuft":
                    self.assertEqual(b["scale"][1][0], 1.35)
        self.assertEqual(by_slot["FernMeshes"]["scale"][0][0], 0.85)
        self.assertEqual(by_slot["LeafMeshes"]["sink"], (0.65, 1.15))
        self.assertNotIn("exclude", by_slot["LeafMeshes"])
        self.assertNotIn("exclude", by_slot["LitterMeshes"])
        self.assertEqual(by_slot["TreeMeshes"]["entries"], [("Conifer", 60), ("Deciduous", 120)])
        self.assertTrue(by_slot["ShrubMeshes"]["ignore_corridor"])
        self.assertEqual(set(by_slot["ShrubMeshes"]["exclude"]),
                         {"interior", "shrub_local", "wide", "foreground"})
        self.assertTrue(all(min(box[2:4]) >= 1000 for box in masks["interior"]))
        self.assertEqual(masks["shrub_local"], [(-300, 0, 500, 500, 0)])
        restored, _ = scatter.slots_from_record(scatter.slots_record(plan))
        self.assertEqual([p for p, _ in restored["GrassMeshes"]["entries"]], slots["GrassMeshes"])
        self.assertNotEqual(plan["signature"], scatter.plan_signature(plan))
        self.assertEqual(reference._rock_boxes({"seated": {}}, None, {}), [])

    def test_lod_scale_only_applies_to_the_reference_volume_and_selected_meshes(self):
        ue, volume, other = Mock(), Mock(), Mock()
        volume.get_actor_label.return_value = scatter.volume_label("tile")
        other.get_actor_label.return_value = scatter.volume_label("other")
        grass, fern, tree = Mock(), Mock(), Mock()
        volume.get_components_by_class.return_value = [grass, fern, tree]
        for component, path in ((grass, "/Game/Tuft.Tuft"), (fern, "/Game/Fern.Fern"), (tree, "/Game/Oak.Oak")):
            component.get_editor_property.return_value.get_path_name.return_value = path
            component.get_lod_distance_scale.return_value = 1.0
        with patch.object(reference._load_sibling("ue5_pcg_scatter"), "find_tagged", return_value=[volume, other]):
            reference._apply_cover_lods(ue, "tile", {"GrassMeshes": ["/Game/Tuft"], "FernMeshes": ["/Game/Fern"],
                                                      "TreeMeshes": ["/Game/Oak"]})
        grass.set_lod_distance_scale.assert_called_once_with(1.65)
        fern.set_lod_distance_scale.assert_called_once_with(1.75)
        tree.set_lod_distance_scale.assert_not_called()
        other.get_components_by_class.assert_not_called()

    def test_rich_visibility_targets_only_cover_and_keeps_planting(self):
        slots = {key: {"entries": [(key, 60)]} for key in
                 ("GrassMeshes", "FernMeshes", "LeafMeshes", "LitterMeshes", "TreeMeshes")}
        plan = scatter.scatter_plan("tile", slots, water_z_cm=None, path_mask=None, projection=None,
                                    z_range_cm=(0, 500), biome_id="temperate_deciduous_forest")
        before = deepcopy(plan["branches"])
        scatter.tune_reference_groundcover(plan["branches"], rich=True)
        for old, b in zip(before, plan["branches"], strict=True):
            slot = b["slot"]
            self.assertEqual(b["seed"], old["seed"])
            if slot in ("GrassMeshes", "FernMeshes"):
                self.assertEqual(b["instance_lod_distance_scale"], scatter.RICH_COVER_LODS[slot])
                self.assertEqual(b["wpo_disable_distance"], scatter.RICH_COVER_WPO_DISABLE_CM[slot])
                self.assertGreaterEqual(b["cull_distance"][1], 20000)
            else:
                self.assertEqual(b["wpo_disable_distance"], old["wpo_disable_distance"])
        ue, grass, leaf, parent_mi, child_mi, bpo = Mock(), Mock(), Mock(), Mock(), Mock(), Mock()
        ue.EditorAssetLibrary.does_asset_exist.return_value = False
        ue.EditorAssetLibrary.does_directory_exist.return_value = True
        ue.AssetToolsHelpers.get_asset_tools.return_value.create_asset.return_value = child_mi
        parent_mi.get_path_name.return_value = "/Game/Fab/MI_Grass.MI_Grass"
        parent_mi.get_name.return_value = "MI_Grass"
        child_mi.get_editor_property.return_value = bpo
        grass.get_editor_property.side_effect = {"world_position_offset_disable_distance": 0,
                                                "evaluate_world_position_offset": False}.get
        grass.get_lod_distance_scale.return_value = 2.8
        grass.get_num_materials.return_value = 1
        grass_mesh, leaf_mesh = Mock(), Mock()
        grass_mesh.get_path_name.return_value = "/Game/Fab/SM_Grass.SM_Grass"
        leaf_mesh.get_path_name.return_value = "/Game/Fab/SM_Leaf.SM_Leaf"
        child_mi.get_path_name.return_value = "/Game/AIBiome/tile/Materials/MI_Grass.MI_Grass"
        materials = [parent_mi]
        grass.get_material.side_effect = materials.__getitem__
        grass.set_material.side_effect = materials.__setitem__
        leaf.get_lod_distance_scale.return_value = 1.4
        with patch.object(reference, "_cover_components", return_value=[
                ("GrassMeshes", grass_mesh, grass), ("LeafMeshes", leaf_mesh, leaf)]):
            looks = reference._apply_cover_lods(ue, "tile", {}, {
                "lod_scales": scatter.RICH_COVER_LODS,
                "wpo_disable_cm": scatter.RICH_COVER_WPO_DISABLE_CM,
                "opacity_mask_clip": scatter.RICH_COVER_CLIP_VALUES,
            })
        grass.set_lod_distance_scale.assert_called_once_with(1.65)
        grass.set_evaluate_world_position_offset.assert_called_once_with(True)
        grass.set_world_position_offset_disable_distance.assert_called_once_with(3000)
        bpo.set_editor_property.assert_any_call("override_opacity_mask_clip_value", True)
        bpo.set_editor_property.assert_any_call("opacity_mask_clip_value", 0.14)
        grass.set_material.assert_called_once_with(0, child_mi)
        self.assertEqual(looks, {"/Game/Fab/SM_Grass": [child_mi.get_path_name()]})
        leaf.set_world_position_offset_disable_distance.assert_not_called()
        leaf.set_lod_distance_scale.assert_not_called()
        leaf.set_material.assert_not_called()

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
                                ("BoulderMeshes", "rock_foliage", [-1200, 1400, 63])]:
            placed = reference._place_subjects(ue, "tile", {slot: ["/Game/Subject"]},
                                               lambda x, y: 100, placement, views)
            self.assertEqual(placed, {name: {"mesh": "/Game/Subject", "location_cm": pos}})
        self.assertEqual(ue.get_editor_subsystem.return_value.spawn_actor_from_object.call_count, 2)

    def test_pipeline_with_and_without_scatter(self):
        for available in (False, True):
            for water in (False, True):
                with self.subTest(available=available, water=water):
                    self._run_mock_build(available, water)

    def test_required_environment_import(self):
        importer = reference._load_sibling("ue5_import")
        spec = reference.get_builtin_preset(reference.PRESET).to_dict()
        layout = dict(biome_name=spec["biome_name"], biome_spec=spec, environment_mode="full_environment")
        ctx = dict(request={"pack_options": {"environment_mode": "full_environment"}}, session=Mock())
        ctx["session"].has_unsaved_level.return_value = False
        ue = Mock()
        ue.EditorAssetLibrary.does_directory_exist.return_value = False
        ue.EditorAssetLibrary.does_asset_exist.return_value = False
        with (tempfile.TemporaryDirectory() as root, patch.dict(sys.modules, unreal=ue),
              patch.object(importer, "load_layout", return_value=layout),
              patch.object(importer, "run", return_value={}) as run):
            ctx["pack_dir"] = root
            with self.assertRaisesRegex(ValueError, "surroundings.bin"):
                reference._import_tile(ctx)
            layout["surroundings"] = {"file": "surroundings.bin"}
            with self.assertRaisesRegex(ValueError, "surroundings.bin"):
                reference._import_tile(ctx)
            run.assert_not_called()
            (Path(root) / "surroundings.bin").touch()
            with self.assertRaisesRegex(RuntimeError, "failed to import"):
                reference._import_tile(ctx)
        with self.assertRaises(ValueError):
            reference.run_reference_biome(environment_mode="typo")

    def test_full_reference_control(self):
        session = SimpleNamespace(_reference_pipeline=Mock())
        reference.run_reference_biome(session, environment_mode="full_environment", ground_detail="reference")
        self.assertEqual(session._reference_pipeline.run.call_args.kwargs["state"]["ground_detail"], "reference")
        self.assertNotIn("natural_reaches", session._reference_pipeline.run.call_args.kwargs["pack_options"])
        reference.run_reference_biome(session, environment_mode="full_environment", terrain_nanite=True)
        opts = session._reference_pipeline.run.call_args.kwargs
        self.assertTrue(opts["pack_options"]["natural_reaches"])
        self.assertTrue(opts["state"]["terrain_nanite"])
        self.assertTrue(opts["new_level"])
        with self.assertRaises(ValueError):
            reference.run_reference_biome(session, ground_detail="rich")

    def test_full_environment_build(self):
        self._run_mock_build(True, True, full=True)

    def test_pool_rushes_and_gravel_are_bounded_and_repeatable(self):
        hills = reference._load_sibling("ue5_surroundings")
        creek = dict(arc_lengths_m=list(range(0, 501, 5)), points_m=[(400., 0.)],
                     normals=[(0., 1.)], half_widths_m=[6.7])
        ends = list(range(101))
        pockets = sorted(hills.gravel_pockets(creek, ends, 50501))
        self.assertEqual(len(pockets), 12)
        self.assertTrue(all(5*(b-a) >= 23 for a, b in zip(pockets, pockets[1:])))
        self.assertLess(5*pockets[-1], 473)
        def places(z, blocked):
            return [p for p in hills.pool_rushes(creek, [100], lambda x, y: z, blocked, 50501, 40) if p]
        dry = lambda x, y, z: False
        self.assertFalse(places(99, dry))
        self.assertFalse(places(128, lambda x, y, z: True))
        group = places(128, dry)
        self.assertEqual(group, places(128, dry))
        self.assertEqual(len(group), 40)
        self.assertEqual(len({(x//32, y//32) for x, y, *_ in group}), 40)
        vertices, colors, uv, faces = hills.rush_geometry(50501)
        self.assertEqual(len(vertices), len(colors))
        self.assertEqual(len(uv), len(vertices))
        self.assertTrue(all(0 <= i < len(vertices) for face in faces for i in face))
        self.assertEqual(min(v[2] for v in vertices), 0)

    def test_transition_ticks_complete_and_cancel(self):
        ue, hills = Mock(), Mock()
        done, fail = Mock(), Mock()
        slots = {"GrassMeshes": ["g"], "FernMeshes": ["f"]}
        hills.TRANSITION_LIMITS = dict.fromkeys(slots, 10)
        hills.transition_batches.return_value = iter([None, (("GrassMeshes", "g"), [1]),
                                                     (("FernMeshes", "f"), [1])])
        hills.plant_near.return_value = 1
        recipe = dict(seed=50501, assets=dict(slots=slots), surroundings={})
        ctx = dict(recipe=recipe, slug="tile", _guard_error=Mock(return_value=None), _cancel=Mock())
        reference._transition_async(ue, ctx, hills, {}, {"g": [], "f": []}, done, fail)
        tick = ue.register_slate_post_tick_callback.call_args.args[0]
        for _ in range(4):
            tick(0)
        done.assert_called_once()
        fail.assert_not_called()
        self.assertEqual(recipe["surroundings"]["transition"], dict.fromkeys(slots, 1))
        ue.unregister_slate_post_tick_callback.assert_called_once()
        ctx["_guard_error"].return_value = "Map changed"
        reference._transition_async(ue, ctx, hills, {}, {}, done, fail)
        ue.register_slate_post_tick_callback.call_args.args[0](0)
        ctx["_cancel"].assert_called_once_with("pcg_scatter", "Map changed")
        self.assertEqual(ue.unregister_slate_post_tick_callback.call_count, 2)

    def _run_mock_build(self, available, water, full=False):
        ue = Mock()
        ue.EditorAssetLibrary.does_directory_exist.return_value = False
        ue.EditorAssetLibrary.does_asset_exist.return_value = False
        ue.get_editor_subsystem.return_value.get_all_level_actors.return_value = []
        session = SimpleNamespace(has_unsaved_level=lambda: False, _create_level=Mock(),
                                  _write_recipe=Mock(), save_level=Mock(),
                                  generate_pack_async=Mock(side_effect=lambda **kw: kw["on_done"]("pack", "")))
        spec = reference.get_builtin_preset(reference.PRESET).to_dict()
        layout = {"biome_name": spec["biome_name"], "biome_spec": spec, "surroundings": None}
        mode = "full_environment" if full else "isolated_reference"
        hills = reference._load_sibling("ue5_surroundings")
        imported_scene = {}
        if full:
            session._keep_hills = Mock()
            session._hills_file = Mock()
            layout.update(environment_mode=mode, surroundings={"file": "surroundings.bin"})
            imported_scene.update(surroundings="AI_Biome_reference_clearing_Surroundings",
                                  landscape={"location_ok": True})
        palette = reference.select_assets(["/Game/Fern"] if available else [], [], lambda *_: True)
        importer = reference._load_sibling("ue5_import")
        wirer = reference._load_sibling("ue5_fab_wirer")
        rocks = reference._load_sibling("ue5_rock_placement")
        pipe_mod = reference._load_sibling("ue5_build_pipeline")
        heights = rocks.HeightField((-12500, -12500), (25000, 25000), (2, 2), [100] * 4)
        water_mod = reference._load_sibling("ue5_water")
        if water:   # the mock landscape is flat at 100 cm
            spec_w = reference.REFERENCE_WOODLAND_STREAM
            creek = water_mod.generate_creek_path(spec_w, 250.0, num_samples=15)
            layout["height_samples"] = [[0.0, 0.0, 1.0]]
            layout["stream"] = {"spec": spec_w.to_dict(), "creek_path": creek,
                                "water_z_samples_m": [0.8] * 15, "cut_exceeded": False}
        results, stages = [], []
        with (patch.dict(sys.modules, unreal=ue),
              patch.object(importer, "load_layout", return_value=layout),
              patch.object(importer, "run", return_value=imported_scene) as imported,
              patch.object(Path, "is_file", return_value=True),
              patch.object(hills, "match_ground"),
              patch.object(hills, "read_pack", return_value={"trees": [(14000, 0, 0, 0, 1, 0)]}),
              patch.object(hills, "plant_trees", return_value=1) as plant,
              patch.object(reference, "_transition_async",
                           side_effect=lambda ue, ctx, hills, pack, looks, complete, fail: complete()) as transition,
              patch.object(water_mod, "spawn_stream", return_value={"spawned": True}) as spawn,
              patch.object(reference, "_project_palette", return_value=palette),
              patch.object(wirer, "find_landscape", return_value=(Mock(), "reference_clearing")),
              patch.object(wirer, "wire_scatter", return_value={}) as wire,
              patch.object(rocks, "read_heights", return_value=heights),
              patch.object(reference, "_lighting", lambda ctx: {}),
              patch.object(pipe_mod, "watch_scatter_async") as watch):
            job = reference.run_reference_biome(session, water=water, on_done=results.append,
                                                on_stage=lambda stage, ctx: stages.append(stage),
                                                **({"environment_mode": mode} if full else {}))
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
        options = session.generate_pack_async.call_args.kwargs["pack_options"]
        self.assertEqual((options["surroundings"], "water_spec" in options), (full, water))
        self.assertEqual(options["environment_mode"], mode)
        self.assertEqual(result["recipe"]["environment_mode"], mode)
        self.assertEqual(result["recipe"]["ground_detail"], "rich" if full else "reference")
        self.assertEqual(plant.call_count, int(full))
        self.assertEqual(transition.call_count, int(full))
        self.assertEqual("cover_visibility" in result["recipe"], full)
        if full:
            self.assertEqual(result["recipe"]["cover_visibility"]["lod_scales"], scatter.RICH_COVER_LODS)
            self.assertEqual(result["recipe"]["cover_visibility"]["wpo_disable_cm"], scatter.RICH_COVER_WPO_DISABLE_CM)
            self.assertEqual(result["recipe"]["cover_visibility"]["opacity_mask_clip"], scatter.RICH_COVER_CLIP_VALUES)
            self.assertEqual(result["recipe"]["cover_visibility"]["cover_amount"], 0.42)
        self.assertEqual(imported.call_args.kwargs["stream_materials"], water)
        self.assertEqual(spawn.call_count, int(water))
        if water:
            self.assertEqual(spawn.call_args.args[5], [80.0] * 15)
        self.assertEqual(result["missing_asset_slots"], palette["missing"])
        self.assertTrue(result["preview"]["skipped"] and result["validation"]["skipped"])
        request = session.generate_pack_async.call_args.kwargs
        self.assertEqual((request["preset"], request["seed"], request["world_size"], request["resolution"]),
                         ("REFERENCE_CLEARING", 50501, "Single Tile", 1009))
        recipe = result["recipe"]
        self.assertEqual(recipe["placements"], {})
        self.assertEqual(recipe["cameras"][0]["position_cm"], [-6500, -5000, 1300])
        self.assertEqual(recipe["assets"], palette)
        json.dumps(recipe)
        session._write_recipe.assert_called_once_with(session.slug, recipe)
        session.save_level.assert_called_once()


class ReferencePackTests(unittest.TestCase):
    def test_carved_grid_and_surroundings_round_trip(self):
        import numpy as np

        native = importlib.import_module(package.__name__ + ".export.ue5_native_pack")
        core = importlib.import_module(package.__name__ + ".core.surroundings")
        reader = reference._load_sibling("ue5_surroundings")
        importer = reference._load_sibling("ue5_import")
        spec = native.get_builtin_preset(reference.PRESET)
        field = native.generate_biome_heightfield(spec, performance_tier="BALANCED")
        # Exercise the real carve, resampling, mesh join and serialization. Skip regional erosion.
        flat = np.zeros((33, 33))
        region = (flat, flat, flat + 1, flat + 1)
        with (tempfile.TemporaryDirectory() as root,
              patch.object(native, "generate_biome_heightfield", side_effect=lambda spec, **k: deepcopy(field)),
              patch.object(core, "_regional", return_value=region),
              patch.object(core, "NEAR_GRID", 33),
              patch.object(native, "build_surroundings", wraps=core.build_surroundings) as build):
            def export(mode):
                folder = Path(root) / mode
                native.export_native_ue5_pack(spec, folder, resolution=1009, environment_mode=mode,
                                            natural_reaches=mode == "full_environment",
                                            water_spec=reference.REFERENCE_WOODLAND_STREAM.to_dict(),
                                            avoid_points_m=reference.reference_avoid_points())
                return folder, importer.load_layout(folder)

            first, isolated = export("isolated_reference")
            build.assert_not_called()
            self.assertIsNone(isolated["surroundings"])
            second, full = export("full_environment")
            build.assert_called_once()
            grid = build.call_args.args[1]
            self.assertEqual(grid.shape, (1009, 1009))
            self.assertEqual(full["environment_mode"], "full_environment")
            for key in ("landscape", "height_samples", "masks"):
                self.assertEqual(isolated[key], full[key])
            self.assertEqual(isolated["stream"], {k: v for k, v in full["stream"].items()
                                                  if k not in ("extended_creek_path", "extended_water_z_samples_m")})
            creek = full["stream"]["extended_creek_path"]
            self.assertTrue(creek["rounded_ends"])
            self.assertTrue(creek["natural_reaches"])
            self.assertGreater(creek["half_widths_m"][-1], 2.5*full["stream"]["creek_path"]["half_widths_m"][-1])
            self.assertEqual(full["stream"]["max_cut_m"], 3.0818)
            for png in first.glob("*.png"):
                self.assertEqual(png.read_bytes(), (second / png.name).read_bytes(), png.name)
            plan = importer.build_import_plan(full, second)
            self.assertEqual(list(plan["landscape"]["location_cm"][:2]), [0, 0])
            self.assertAlmostEqual(plan["landscape"]["scale_cm"][0], 25000 / 1008)
            data = reader.read_pack(plan["surroundings"])
            ground = reader.ring_height_sampler(data)
            for end in (0, -1):
                x, y = creek["points_m"][end]
                wz = full["stream"]["extended_water_z_samples_m"][end]
                self.assertLess(ground(x*100, y*100), wz*100 - 15)
            slots = {"GrassMeshes": ["g"], "FernMeshes": ["f"]}
            blocked = reference._load_sibling("ue5_water").exterior_water_guard({
                "extended_creek_path": creek,
                "extended_water_z_samples_cm": [z*100 for z in full["stream"]["extended_water_z_samples_m"]]})
            with patch.object(reader, "TRANSITION_LIMITS", dict.fromkeys(slots, 80)):
                def batches():
                    return [b for b in reader.transition_batches(data, slots, scatter.SLOT_RULES, 50501, blocked) if b]
                groups = batches()
                self.assertEqual(groups, batches())
            self.assertEqual({k for (k, _), _places in groups}, set(slots))
            for (slot, _), places in groups:
                self.assertLessEqual(len(places), 80)
                for x, y, z, *_ in places:
                    self.assertGreater(max(abs(x), abs(y)), 12500)
                    self.assertLess(z, ground(x, y))
                    self.assertGreaterEqual(z, ground(x, y) + scatter.SLOT_RULES[slot]["sink"][0] - 0.01)
                    dist, i, _ = native.point_to_creek_distance(x/100, y/100, creek["points_m"])
                    self.assertGreater(dist, creek["half_widths_m"][i])
            self.assertEqual(sum(reader.TRANSITION_LIMITS.values()), 601500)
            self.assertIn("DeadwoodMeshes", reader.TRANSITION_LIMITS)
            all_slots = {key: [key] for key in reader.TRANSITION_LIMITS}
            with patch.object(reader, "TRANSITION_LIMITS", dict.fromkeys(all_slots, 128)):
                def riparian():
                    return [b for b in reader.transition_batches(data, all_slots, scatter.SLOT_RULES,
                                                                50501, blocked, creek=creek) if b]
                exterior = riparian()
                self.assertEqual(exterior, riparian())
            self.assertEqual({slot for (slot, _), _ in exterior}, set(all_slots))
            for (slot, _), places in exterior:
                self.assertLessEqual(len(places), 128)
                for x, y, z, yaw, scale in places:
                    self.assertFalse(blocked(x, y, z))
                    self.assertGreater(scale, 0)
                    self.assertLessEqual(z, ground(x, y) + .25)
            self.assertTrue(data["trees"])
            self.assertTrue(all(max(abs(x), abs(y)) >= 13500 for x, y, *_ in data["trees"]))
            pos = np.asarray(data["positions"]).reshape(data["rings"], -1, 3) / 100
            edge = core._perimeter(125)
            np.testing.assert_allclose(pos[1, :, :2], edge * [1, -1], atol=1e-5)
            expected = core._sample(grid, 125, edge)
            np.testing.assert_allclose(pos[1, :, 2], expected - 0.04, atol=1e-5)
            inner = pos[0, :, :2] * [1, -1]
            np.testing.assert_allclose(pos[0, :, 2], core._sample(grid, 125, inner) - 0.8, atol=2e-5)
            # Ordinary native callers retain the default optional hills path, even on unsupported landforms.
            build.side_effect = lambda *args: None
            ordinary = native.get_builtin_preset(next(k for k in native.BUILTIN_PRESETS if k != reference.PRESET))
            with self.assertRaisesRegex(ValueError, "requires surrounding terrain"):
                native.export_native_ue5_pack(spec, root, resolution=505, environment_mode="full_environment")
            native.export_native_ue5_pack(ordinary, root, resolution=505)
            self.assertIs(build.call_args.args[0], ordinary)
            self.assertNotIn("environment_mode", importer.load_layout(Path(root)))

    def test_broad_slope_and_seed(self):
        import numpy as np

        core = importlib.import_module(package.__name__ + ".core.surroundings")
        spec = reference.get_builtin_preset(reference.PRESET)
        x, y = core._grid(125, 101)
        plane = 4 + 0.06 * x - 0.03 * y
        flat = np.zeros((33, 33))
        with (patch.object(core, "_regional", return_value=(flat, flat, flat + 1, flat + 1)),
              patch.object(core, "_tile_bumps", return_value=0),
              patch.object(core, "NEAR_GRID", 33)):
            a = core.build_surroundings(spec, plane, None)
            b = core.build_surroundings(spec, plane, None)
        np.testing.assert_array_equal(a["positions"], b["positions"])
        np.testing.assert_array_equal(core.tree_spots(spec, a, None), core.tree_spots(spec, b, None))
        # Use production perimeter resolution. Coarsening it changes the spectral slope filter.
        edge, outer = a["positions"][1:3]
        delta = outer[:, :2] - edge[:, :2]
        # Remove the 4 cm tuck. The low-pass bend carries broad slopes, smoothing corners.
        error = (outer[:, 2] - edge[:, 2] - 0.04 - delta @ [0.06, -0.03]) / np.linalg.norm(delta, axis=1)
        self.assertLess(np.sqrt(np.mean(error ** 2)), 0.02)  # <2 cm/m RMS on this 6.7% grade

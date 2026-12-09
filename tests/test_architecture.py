"""Architecture, schema parity, pure-Python ecology rules, and modular-boundary tests."""

from __future__ import annotations

import ast
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "ai_biome_composer"


def _load(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


if "ai_biome_composer" not in sys.modules:
    pkg_shell = type(sys)("ai_biome_composer")
    pkg_shell.__path__ = [str(PKG_DIR)]
    pkg_shell.__package__ = "ai_biome_composer"
    sys.modules["ai_biome_composer"] = pkg_shell

schema = _load("ai_biome_composer.schema", PKG_DIR / "schema.py")
presets = _load("ai_biome_composer.presets", PKG_DIR / "presets.py")
ecology_rules = _load("ai_biome_composer.ecology_rules", PKG_DIR / "ecology_rules.py")
camera_builder = _load("ai_biome_composer.camera_builder", PKG_DIR / "camera_builder.py")


class TestArchitectureAndBoundaries(unittest.TestCase):
    def test_schema_dataclass_parity_zero_drift(self):
        errors = schema.validate_schema_parity()
        self.assertEqual(errors, [], f"Schema/dataclass drift detected: {errors}")

    def test_pure_python_ecology_rules_directly_importable_without_bpy(self):
        # Collar gating
        for non_forest in ("ARID_SCRUB_PEBBLES", "SNOW_ICE_SHARDS", "VOLCANIC_RUBBLE"):
            self.assertEqual(ecology_rules.get_trunk_collar_asset_kinds(non_forest), ("stone", "twig"))
        self.assertEqual(ecology_rules.get_trunk_collar_asset_kinds("NONE"), ())
        self.assertIn("fern", ecology_rules.get_trunk_collar_asset_kinds("FOREST_MOSS_FERNS"))
        self.assertIn("leaf_litter", ecology_rules.get_trunk_collar_asset_kinds("AUTUMN_LEAF_LITTER"))

        # Weathering profiles
        desert_w = ecology_rules.get_biome_weathering_profile(
            "ARID_SCRUB_PEBBLES",
            schema.TerrainMaterialSpec(lowland_color=(0.56, 0.36, 0.18)),
        )
        self.assertFalse(desert_w["is_vegetated"])
        self.assertGreater(desert_w["ruin_accent_color"][0], desert_w["ruin_accent_color"][1])

        snow_w = ecology_rules.get_biome_weathering_profile(
            "SNOW_ICE_SHARDS",
            schema.TerrainMaterialSpec(peak_color=(0.88, 0.91, 0.96)),
        )
        self.assertTrue(snow_w["stone_top_accent"])
        self.assertGreater(snow_w["ruin_accent_color"][2], 0.80)

        # Size-based order-2 effective spacing
        big_tree = schema.PropLayerSpec.from_dict({"archetype": "BROADLEAF_TREE", "scatter_order": 2, "min_distance": 2.5, "min_scale": 0.8, "max_scale": 1.2})
        compact_shrub = schema.PropLayerSpec.from_dict({"archetype": "SHRUB", "scatter_order": 2, "min_distance": 2.0, "min_scale": 0.8, "max_scale": 1.2})
        self.assertGreater(ecology_rules.compute_layer_effective_spacing(big_tree, measured_r=3.2), 3.0)
        self.assertEqual(ecology_rules.compute_layer_effective_spacing(compact_shrub, measured_r=0.7), 2.0)

        # Poly Haven 3D groundcover scan routing (dry vs liquid water)
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("mossy_rock_01", has_liquid_water=True)[0], "shore")
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("red_sandstone_rock_01", has_liquid_water=False)[0], "gc_debris")
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("woodland_fern_01", has_liquid_water=False)[0], "gc_shade")
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("fallen_log_01", has_liquid_water=False)[0], "gc_logs")

    def test_modular_split_and_no_dead_legacy_tree_builders(self):
        expected_modules = (
            "presets.py",
            "camera_builder.py",
            "ecology_rules.py",
            "prop_meshes.py",
            "scan_importer.py",
            "pbr_sampling.py",
            "terrain_materials.py",
            "prop_materials.py",
            "material_builder.py",
        )
        for mod_name in expected_modules:
            p = PKG_DIR / mod_name
            self.assertTrue(p.is_file(), f"Missing modular file: {mod_name}")
            ast.parse(p.read_text(encoding="utf-8"), filename=mod_name)

        # Dead legacy BMesh tree builders removed cleanly
        for fname in ("prop_builder.py", "prop_meshes.py"):
            src = (PKG_DIR / fname).read_text(encoding="utf-8")
            for dead_fn in ("def _build_broadleaf_tree_mesh", "def _build_conifer_tree_mesh", "def _build_dead_tree_mesh"):
                self.assertNotIn(dead_fn, src, f"Dead legacy builder '{dead_fn}' still present in {fname}")

        # NodeGraph DSL, logging, and datablock sweeper present in node_utils.py
        nu_src = (PKG_DIR / "node_utils.py").read_text(encoding="utf-8")
        for sym in ("class NodeGraph", "def mix_shader(", "def sweep_orphaned_biome_datablocks(", "logging.getLogger"):
            self.assertIn(sym, nu_src)

        # Presets extracted cleanly and re-exported by schema
        self.assertEqual(set(presets.BUILTIN_PRESETS.keys()), set(schema.BUILTIN_PRESETS.keys()))

        # Integration test script parses cleanly
        integ_path = ROOT / "tests" / "test_blender_integration.py"
        self.assertTrue(integ_path.is_file())
        ast.parse(integ_path.read_text(encoding="utf-8"), filename=str(integ_path))


if __name__ == "__main__":
    unittest.main()

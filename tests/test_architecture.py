"""Architecture, schema parity, pure-Python core/ purity, and modular-boundary tests."""

from __future__ import annotations

import ast
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "ai_biome_composer"
CORE_DIR = PKG_DIR / "core"
BLENDER_DIR = PKG_DIR / "blender"


def _ensure_pkg_shell(name: str, path: Path) -> None:
    if name not in sys.modules:
        shell = type(sys)(name)
        shell.__path__ = [str(path)]
        shell.__package__ = name
        sys.modules[name] = shell


def _load(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_ensure_pkg_shell("ai_biome_composer", PKG_DIR)
_ensure_pkg_shell("ai_biome_composer.core", CORE_DIR)

schema = _load("ai_biome_composer.core.schema", CORE_DIR / "schema.py")
presets = _load("ai_biome_composer.core.presets", CORE_DIR / "presets.py")
ecology_rules = _load("ai_biome_composer.core.ecology_rules", CORE_DIR / "ecology_rules.py")
camera_scoring = _load("ai_biome_composer.core.camera_scoring", CORE_DIR / "camera_scoring.py")
tree_skeleton = _load("ai_biome_composer.core.tree_skeleton", CORE_DIR / "tree_skeleton.py")


class TestArchitectureAndBoundaries(unittest.TestCase):
    def test_schema_dataclass_parity_zero_drift(self):
        errors = schema.validate_schema_parity()
        self.assertEqual(errors, [], f"Schema/dataclass drift detected: {errors}")

    def test_core_package_has_zero_top_level_bpy_or_bmesh_imports(self):
        core_files = sorted(CORE_DIR.glob("*.py"))
        self.assertGreaterEqual(len(core_files), 9)
        for py_path in core_files:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(
                            alias.name.split(".")[0],
                            {"bpy", "bmesh"},
                            f"Top-level Blender import '{alias.name}' found in pure-Python core/{py_path.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(
                        node.module.split(".")[0],
                        {"bpy", "bmesh"},
                        f"Top-level Blender import '{node.module}' found in pure-Python core/{py_path.name}",
                    )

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
        big_tree = schema.PropLayerSpec.from_dict(
            {"archetype": "BROADLEAF_TREE", "scatter_order": 2, "min_distance": 2.5, "min_scale": 0.8, "max_scale": 1.2}
        )
        compact_shrub = schema.PropLayerSpec.from_dict(
            {"archetype": "SHRUB", "scatter_order": 2, "min_distance": 2.0, "min_scale": 0.8, "max_scale": 1.2}
        )
        self.assertGreater(ecology_rules.compute_layer_effective_spacing(big_tree, measured_r=3.2), 3.0)
        self.assertEqual(ecology_rules.compute_layer_effective_spacing(compact_shrub, measured_r=0.7), 2.0)

        # Poly Haven 3D groundcover scan routing (dry vs liquid water)
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("mossy_rock_01", has_liquid_water=True)[0], "shore")
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("red_sandstone_rock_01", has_liquid_water=False)[0], "gc_debris")
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("woodland_fern_01", has_liquid_water=False)[0], "gc_shade")
        self.assertEqual(ecology_rules.select_groundcover_scan_bucket("fallen_log_01", has_liquid_water=False)[0], "gc_logs")

    def test_nested_directory_structure_and_no_dead_legacy_tree_builders(self):
        expected_files = (
            "__init__.py",
            "blender_manifest.toml",
            "operators.py",
            "ui.py",
            "core/__init__.py",
            "core/schema.py",
            "core/spec_validator.py",
            "core/presets.py",
            "core/ai_client.py",
            "core/polyhaven_client.py",
            "core/asset_loader.py",
            "core/ambientcg_client.py",
            "core/biome_reference.py",
            "core/biome_reference_db.json",
            "core/reference_fetcher.py",
            "core/botanical_textures.py",
            "core/ecology_rules.py",
            "core/erosion_solver.py",
            "core/terrain_heightfield.py",
            "core/tree_skeleton.py",
            "core/camera_scoring.py",
            "core/index_nas_assets.py",
            "blender/__init__.py",
            "blender/node_graph.py",
            "blender/terrain.py",
            "blender/atmosphere.py",
            "blender/camera.py",
            "blender/assembler.py",
            "blender/materials/__init__.py",
            "blender/materials/pbr_sampling.py",
            "blender/materials/moss_mask.py",
            "blender/materials/terrain_shader.py",
            "blender/materials/prop_shaders.py",
            "blender/materials/scan_calibration.py",
            "blender/props/__init__.py",
            "blender/props/meshes.py",
            "blender/props/rock_builder.py",
            "blender/props/scan_importer.py",
            "blender/props/tree_skin_gn.py",
            "blender/props/ecosystem_gn.py",
            "export/__init__.py",
            "export/ue5_format.py",
            "export/ue5_exporter.py",
            "export/ue5_native_pack.py",
            "export/ue5_bridge_worker.py",
            "export/ue5_import.py",
            "export/ue5_landscape_material.py",
            "export/ue5_lighting.py",
            "export/ue5_catalog_wirer.py",
            "export/ue5_fab_wirer.py",
            "export/ue5_pcg_scatter.py",
            "export/ue5_studio_controller.py",
            "export/ue5_studio_ui.py",
        )
        for rel_path in expected_files:
            p = PKG_DIR / rel_path
            self.assertTrue(p.is_file(), f"Missing expected package file: {rel_path}")
            if rel_path.endswith(".py"):
                ast.parse(p.read_text(encoding="utf-8"), filename=rel_path)

        # Dead legacy BMesh tree builders removed cleanly
        for rel_path in ("blender/props/ecosystem_gn.py", "blender/props/meshes.py"):
            src = (PKG_DIR / rel_path).read_text(encoding="utf-8")
            for dead_fn in ("def _build_broadleaf_tree_mesh", "def _build_conifer_tree_mesh", "def _build_dead_tree_mesh"):
                self.assertNotIn(dead_fn, src, f"Dead legacy builder '{dead_fn}' still present in {rel_path}")

        # NodeGraph DSL, logging, and datablock sweeper present in blender/node_graph.py
        ng_src = (BLENDER_DIR / "node_graph.py").read_text(encoding="utf-8")
        for sym in ("class NodeGraph", "def mix_shader(", "def sweep_orphaned_biome_datablocks(", "logging.getLogger"):
            self.assertIn(sym, ng_src)

        # Presets extracted cleanly and re-exported by schema
        self.assertEqual(set(presets.BUILTIN_PRESETS.keys()), set(schema.BUILTIN_PRESETS.keys()))

        # Integration test script parses cleanly
        integ_path = ROOT / "tests" / "test_blender_integration.py"
        self.assertTrue(integ_path.is_file())
        ast.parse(integ_path.read_text(encoding="utf-8"), filename=str(integ_path))


if __name__ == "__main__":
    unittest.main()

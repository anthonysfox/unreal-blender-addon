"""Unit tests for asset_catalog.json v2, legacy migration, and PVE parametric tree factory."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent


def _bootstrap_package() -> None:
    if "ai_biome_composer" not in sys.modules:
        pkg = types.ModuleType("ai_biome_composer")
        pkg.__path__ = [str(ROOT / "ai_biome_composer")]
        sys.modules["ai_biome_composer"] = pkg


_bootstrap_package()

from ai_biome_composer.export import ue5_asset_catalog as catalog_mod  # noqa: E402
from ai_biome_composer.export import ue5_pve_trees as pve_mod  # noqa: E402


class _FakeDirectoryPath:
    def __init__(self) -> None:
        self.path = ""

    def set_editor_property(self, key: str, val) -> None:
        setattr(self, key, val)


class _FakeExportSettings:
    def __init__(self) -> None:
        self.props: dict[str, object] = {}

    def copy(self):
        c = _FakeExportSettings()
        c.props = dict(self.props)
        return c

    def set_editor_property(self, key: str, val) -> None:
        self.props[key] = val


class _FakeUnrealForPVE:
    class ProceduralVegetationEditorSubsystem:
        pass

    class StaticMesh:
        pass

    class SkeletalMesh:
        pass

    class DirectoryPath(_FakeDirectoryPath):
        pass

    class PVExportMeshType:
        STATIC_MESH = "STATIC_MESH"
        SKELETAL_MESH = "SKELETAL_MESH"

    class PVAssetReplacePolicy:
        REPLACE = "REPLACE"

    class NaniteShapePreservation:
        VOXELIZE = "VOXELIZE"

    class PVCollisionGeneration:
        TRUNK_ONLY = "TRUNK_ONLY"

    @staticmethod
    def Name(val: str) -> str:
        return str(val)

    def __init__(self, saved_dir: Path, subsystem: MagicMock, *, existing_assets: set[str] | None = None) -> None:
        self._saved_dir = saved_dir
        self._subsystem = subsystem
        self._existing = set(existing_assets or set())
        self.tick_callbacks: dict[int, object] = {}
        self.unregistered: list[int] = []
        self._next_handle = 1

        self.Paths = MagicMock()
        self.Paths.project_saved_dir.return_value = str(saved_dir)
        self.Paths.convert_relative_path_to_full.side_effect = lambda p: p

        self.EditorAssetLibrary = MagicMock()
        self.EditorAssetLibrary.does_asset_exist.side_effect = lambda p: p in self._existing
        self.EditorAssetLibrary.load_asset.side_effect = lambda p: SimpleNamespace(name=p) if p in self._existing else None
        self.EditorAssetLibrary.duplicate_asset.side_effect = lambda src, dst: SimpleNamespace(name=dst)

    def get_editor_subsystem(self, cls):
        if cls is self.ProceduralVegetationEditorSubsystem:
            return self._subsystem
        return MagicMock()

    def register_slate_post_tick_callback(self, cb):
        hid = self._next_handle
        self._next_handle += 1
        self.tick_callbacks[hid] = cb
        return hid

    def unregister_slate_post_tick_callback(self, hid):
        self.unregistered.append(hid)
        self.tick_callbacks.pop(hid, None)


class TestAssetCatalog(unittest.TestCase):
    def test_v2_save_load_and_upsert(self):
        with tempfile.TemporaryDirectory() as td:
            saved = Path(td)
            cat = catalog_mod.empty_catalog()
            catalog_mod.upsert_catalog_entry(
                cat,
                asset_path="/Game/Megascans/3D/Mossy_Rock_01.Mossy_Rock_01",
                slot="rocks_cliffs",
                source="megascans",
                bounds_cm=[120.5, 95.2, 80.1],
            )
            path = catalog_mod.save_catalog(saved, cat)
            self.assertTrue(path.is_file())
            loaded = catalog_mod.load_catalog(saved)
            self.assertEqual(loaded["schema_version"], 2)
            self.assertIn("/Game/Megascans/3D/Mossy_Rock_01", loaded["slots"]["rocks_cliffs"])
            entry = loaded["entries"]["/Game/Megascans/3D/Mossy_Rock_01"]
            self.assertEqual(entry["source"], "megascans")
            self.assertEqual(entry["bounds_cm"], [120.5, 95.2, 80.1])

    def test_legacy_project_asset_index_migration(self):
        with tempfile.TemporaryDirectory() as td:
            saved = Path(td)
            legacy_dir = saved / "AIBiome"
            legacy_dir.mkdir(parents=True)
            legacy_payload = {
                "schema_version": 1,
                "slots": {
                    "TreeMeshes": ["/Game/Trees/SM_Oak"],
                    "ShrubMeshes": ["/Game/Shrubs/SM_Hazel"],
                    "GrassMeshes": ["/Game/Plants/SM_Grass"],
                    "BoulderMeshes": ["/Game/Rocks/SM_Boulder"],
                },
                "surfaces": [{"path": "/Game/Surfaces/MI_Forest"}],
                "bounds_cm": {"/Game/Trees/SM_Oak": [800, 600, 1200]},
            }
            (legacy_dir / catalog_mod.LEGACY_INDEX_FILENAME).write_text(json.dumps(legacy_payload), encoding="utf-8")

            migrated = catalog_mod.load_catalog(saved)
            self.assertEqual(migrated["schema_version"], 2)
            self.assertIn("/Game/Trees/SM_Oak", migrated["slots"]["trees"])
            self.assertIn("/Game/Shrubs/SM_Hazel", migrated["slots"]["shrubs"])
            self.assertIn("/Game/Plants/SM_Grass", migrated["slots"]["ground_cover"])
            self.assertIn("/Game/Rocks/SM_Boulder", migrated["slots"]["rocks_cliffs"])
            self.assertIn("/Game/Surfaces/MI_Forest", migrated["slots"]["terrain_materials"])
            self.assertEqual(migrated["entries"]["/Game/Trees/SM_Oak"]["bounds_cm"], [800.0, 600.0, 1200.0])

    def test_register_pve_assets(self):
        cat = catalog_mod.empty_catalog()
        catalog_mod.register_pve_assets(
            cat,
            ["/Game/AIBiome/BakedTrees/SM_PVE_oak_winter_s1.SM_PVE_oak_winter_s1"],
            family="broadleaf",
            species="oak",
            biome_id="temperate_deciduous_forest",
            season="winter",
            seed=1337,
            mesh_type="STATIC_MESH",
            source_graph="/Game/AIBiome/PVE/Masters/PVG_Broadleaf_Master",
        )
        self.assertIn("/Game/AIBiome/BakedTrees/SM_PVE_oak_winter_s1", cat["slots"]["trees"])
        rec = cat["entries"]["/Game/AIBiome/BakedTrees/SM_PVE_oak_winter_s1"]
        self.assertEqual(rec["source"], "pve")
        self.assertEqual(rec["seed"], 1337)
        self.assertEqual(rec["season"], "winter")


class TestPVEParametricFactory(unittest.TestCase):
    def test_pve_warning_identifies_ue59_renderer_setting(self):
        flags = SimpleNamespace(nanite_supported=True, nanite_foliage_supported=False, nanite_voxels_supported=False)
        self.assertIn("Nanite Foliage (Experimental)", pve_mod.describe_export_support(flags)["warning"])
        flags.nanite_foliage_supported = flags.nanite_voxels_supported = True
        self.assertFalse(pve_mod.describe_export_support(flags)["warning"])

    def test_parametric_plan_seeds_winter_bare_and_material_overrides(self):
        jobs = pve_mod.build_parametric_tree_plan(
            {"biome_id": "temperate_deciduous_forest", "season": "winter"},
            species_overrides={
                "broadleaf": {
                    "BarkMaterial": "/Game/Fab/M_OakBark",
                    "FoliagePalette": "/Game/Fab/DA_OakPalette",
                },
                "conifer": {
                    "BarkMaterial": "/Game/Fab/M_PineBark",
                    "FoliagePalette": "/Game/Fab/DA_PinePalette",
                },
            },
            seeds=(101, 202),
            max_species=2,
            include_shrubs=False,
        )
        self.assertGreaterEqual(len(jobs), 2)
        broadleaf_jobs = [j for j in jobs if j["family"] == "broadleaf"]
        self.assertTrue(broadleaf_jobs)
        for j in broadleaf_jobs:
            params = j["user_parameters"]
            self.assertTrue(params["bDisableFoliage"])
            self.assertEqual(params["FoliageDensity"], 0.0)
            self.assertEqual(params["BarkMaterial"], "/Game/Fab/M_OakBark")
            self.assertEqual(params["FoliagePalette"], "/Game/Fab/DA_OakPalette")
            self.assertIn(params["Seed"], (101, 202))

    def test_inspect_export_result_failed_and_skipped_fallback(self):
        failed_res = SimpleNamespace(
            succeeded=True,
            warnings=[],
            nodes=[
                SimpleNamespace(node_name="Export0", status="Failed", message="No geometry", warnings=["empty"], created_assets=[]),
            ],
        )
        parsed_fail = pve_mod.inspect_export_result(failed_res)
        self.assertFalse(parsed_fail["succeeded"])
        self.assertTrue(parsed_fail["needs_static_fallback"])
        self.assertEqual(len(parsed_fail["failed_nodes"]), 1)

        skipped_res = SimpleNamespace(
            succeeded=True,
            warnings=[],
            nodes=[
                SimpleNamespace(node_name="Export0", status="Skipped", message="Skipped", warnings=[], created_assets=[]),
            ],
        )
        parsed_skip = pve_mod.inspect_export_result(skipped_res)
        self.assertTrue(parsed_skip["needs_static_fallback"])

        ok_res = SimpleNamespace(
            succeeded=True,
            warnings=[],
            nodes=[
                SimpleNamespace(
                    node_name="Export0",
                    status="Succeeded",
                    message="",
                    warnings=[],
                    created_assets=["/Game/AIBiome/BakedTrees/SM_PVE_oak_summer_s1"],
                ),
            ],
        )
        parsed_ok = pve_mod.inspect_export_result(ok_res)
        self.assertTrue(parsed_ok["succeeded"])
        self.assertFalse(parsed_ok["needs_static_fallback"])
        self.assertEqual(parsed_ok["created_assets"], ["/Game/AIBiome/BakedTrees/SM_PVE_oak_summer_s1"])

    def test_slate_tick_async_completion_registers_catalog_and_unregisters(self):
        with tempfile.TemporaryDirectory() as td:
            saved = Path(td)
            async_states: list[SimpleNamespace] = []

            def _mock_export(_graph, _node_name, settings, overwrite_existing=True, save=True):
                mesh_name = settings.props.get("mesh_name", "SM_PVE_test")
                st = SimpleNamespace(
                    is_complete=True,
                    error="",
                    value=SimpleNamespace(
                        succeeded=True,
                        warnings=[],
                        nodes=[
                            SimpleNamespace(
                                node_name="Export0",
                                status="Succeeded",
                                message="",
                                warnings=[],
                                created_assets=[f"/Game/AIBiome/BakedTrees/{mesh_name}"],
                            )
                        ],
                    ),
                )
                if not async_states:
                    # Keep the first export pending so we explicitly verify non-blocking Slate ticking.
                    st.is_complete = False
                async_states.append(st)
                return st

            subsystem = MagicMock()
            subsystem.get_export_support.return_value = SimpleNamespace(
                nanite_supported=True, nanite_foliage_supported=True, nanite_voxels_supported=True
            )
            subsystem.get_graph.return_value = MagicMock(name="Graph")
            subsystem.get_export_settings.return_value = [SimpleNamespace(node_name="Export0", settings=_FakeExportSettings())]
            subsystem.export_with_settings.side_effect = _mock_export

            unreal = _FakeUnrealForPVE(
                saved,
                subsystem,
                existing_assets=set(pve_mod.MASTER_GRAPHS.values()),
            )
            done_payload: list[dict] = []
            pve_mod.bake_parametric_trees_async(
                unreal,
                {"biome_id": "temperate_deciduous_forest", "season": "summer"},
                done_payload.append,
                seeds=(1337,),
                register_catalog=True,
            )
            self.assertEqual(len(unreal.tick_callbacks), 1)
            handle, cb = next(iter(unreal.tick_callbacks.items()))

            # First tick kicks off export and keeps waiting
            cb(0.016)
            self.assertEqual(done_payload, [])
            self.assertIn(handle, unreal.tick_callbacks)

            # Complete exports across ticks until finished
            async_states[0].is_complete = True
            for _ in range(10):
                if not unreal.tick_callbacks:
                    break
                cb(0.016)

            self.assertIn(handle, unreal.unregistered)
            self.assertEqual(len(done_payload), 1)
            self.assertTrue(done_payload[0]["baked"])
            cat = catalog_mod.load_catalog(saved)
            self.assertIn("/Game/AIBiome/BakedTrees/SM_PVE_oak_summer_s1", cat["slots"]["trees"])

    def test_slate_tick_async_timeout_cancels_and_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            saved = Path(td)
            async_state = SimpleNamespace(is_complete=False, error="", value=None)
            subsystem = MagicMock()
            subsystem.get_export_support.return_value = SimpleNamespace(
                nanite_supported=True, nanite_foliage_supported=True, nanite_voxels_supported=True
            )
            subsystem.get_graph.return_value = MagicMock(name="Graph")
            subsystem.get_export_settings.return_value = [SimpleNamespace(node_name="Export0", settings=_FakeExportSettings())]
            subsystem.export_with_settings.return_value = async_state

            unreal = _FakeUnrealForPVE(
                saved,
                subsystem,
                existing_assets=set(pve_mod.MASTER_GRAPHS.values()),
            )
            done_payload: list[dict] = []
            clock = [100.0]
            with patch.object(pve_mod.time, "monotonic", side_effect=lambda: clock[0]):
                pve_mod.bake_parametric_trees_async(
                    unreal,
                    {"biome_id": "temperate_deciduous_forest", "season": "summer"},
                    done_payload.append,
                    seeds=(1337,),
                    register_catalog=False,
                )
                handle, cb = next(iter(unreal.tick_callbacks.items()))
                cb(0.016)  # start job 1
                for _ in range(10):
                    if not unreal.tick_callbacks:
                        break
                    clock[0] += pve_mod.EXPORT_TIMEOUT_SECONDS + 10.0
                    cb(0.016)

            self.assertIn(handle, unreal.unregistered)
            self.assertEqual(len(done_payload), 1)
            self.assertTrue(done_payload[0]["used_static_fallback"])
            self.assertTrue(any("Timed out" in w for w in done_payload[0]["warnings"]))
            subsystem.cancel_export.assert_called()


if __name__ == "__main__":
    unittest.main()

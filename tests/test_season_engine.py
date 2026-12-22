"""Unit tests for biome-gated Season Engine (all 10 biomes x 4 seasons, MPC & Global Foliage payloads)."""

from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent


def _bootstrap_package() -> None:
    if "ai_biome_composer" not in sys.modules:
        pkg = types.ModuleType("ai_biome_composer")
        pkg.__path__ = [str(ROOT / "ai_biome_composer")]
        sys.modules["ai_biome_composer"] = pkg


_bootstrap_package()

from ai_biome_composer.core import biome_rules  # noqa: E402
from ai_biome_composer.export import ue5_season_engine as season_mod  # noqa: E402


class _FakeParam:
    def __init__(self, name: str = "", default_value=None) -> None:
        self._props = {"parameter_name": name, "default_value": default_value}

    def get_editor_property(self, key: str):
        return self._props[key]

    def set_editor_property(self, key: str, value) -> None:
        self._props[key] = value


class _FakeMPC:
    def __init__(self) -> None:
        self._props = {"scalar_parameters": [], "vector_parameters": []}

    def get_editor_property(self, key: str):
        return list(self._props.get(key, []))

    def set_editor_property(self, key: str, value) -> None:
        self._props[key] = list(value)


class _FakeGlobalFoliageActor:
    def __init__(self, label: str = "GlobalFoliageActor_0") -> None:
        self._label = label
        self.props: dict[str, object] = {}

    def get_class(self):
        cls = MagicMock()
        cls.get_name.return_value = "BP_GlobalFoliageActor_C"
        return cls

    def get_actor_label(self) -> str:
        return self._label

    def set_editor_property(self, key: str, value) -> None:
        self.props[key] = value


class _FakeLinearColor:
    def __init__(self, r: float, g: float, b: float, a: float = 1.0) -> None:
        self.r, self.g, self.b, self.a = r, g, b, a


def _make_fake_unreal(mpc: _FakeMPC | None = None, gf_actor: _FakeGlobalFoliageActor | None = None):
    unreal = MagicMock()
    unreal.Name = lambda x: str(x)
    unreal.LinearColor = _FakeLinearColor
    unreal.CollectionScalarParameter = _FakeParam
    unreal.CollectionVectorParameter = _FakeParam
    unreal.MaterialParameterCollection = _FakeMPC
    unreal.MaterialParameterCollectionFactoryNew = MagicMock

    created_mpc = mpc or _FakeMPC()
    unreal.EditorAssetLibrary.does_asset_exist.return_value = mpc is not None
    unreal.EditorAssetLibrary.load_asset.return_value = created_mpc
    unreal.AssetToolsHelpers.get_asset_tools.return_value.create_asset.return_value = created_mpc

    world = MagicMock(name="EditorWorld")
    editor_sub = MagicMock()
    editor_sub.get_editor_world.return_value = world
    actor_sub = MagicMock()
    actor_sub.get_all_level_actors.return_value = [gf_actor] if gf_actor else []

    def _get_sub(cls):
        if cls is unreal.UnrealEditorSubsystem:
            return editor_sub
        if cls is unreal.EditorActorSubsystem:
            return actor_sub
        return MagicMock()

    unreal.get_editor_subsystem.side_effect = _get_sub
    return unreal, created_mpc, world


class TestSeasonEngine(unittest.TestCase):
    def test_studio_importer_loads_season_with_package_context(self):
        from ai_biome_composer.export import ue5_studio_controller as controller

        importer = controller._load_sibling("ue5_import.py", "aibiome_test_import")
        self.addCleanup(sys.modules.pop, "aibiome_test_import", None)
        loaded = importer.load_optional_module(Path(importer.__file__).parent, importer.SEASON_MODULE_FILE)
        self.assertEqual(loaded.__package__, "ai_biome_composer.export")
        self.assertIs(loaded.match_biome_id, biome_rules.match_biome_id)
        self.assertEqual(loaded.match_biome_id("Icelandic black sand volcanic basalt highlands"),
                         "volcanic_highlands")

    def test_matrix_has_all_10_biomes_with_4_seasons(self):
        biome_ids = biome_rules.list_biome_ids()
        self.assertEqual(len(biome_ids), 10)
        for bid in biome_ids:
            profile = biome_rules.get_seasonal_profile(bid)
            self.assertIn("mode", profile, bid)
            seasons = profile.get("seasons") or {}
            for s in biome_rules.VALID_SEASONS:
                self.assertIn(s, seasons, f"{bid} missing season {s}")

    def test_all_10_biomes_x_4_seasons_gating(self):
        no_snow_biomes = {"arid_desert", "tropical_rainforest", "mediterranean_chaparral"}
        four_season_biomes = {
            "temperate_deciduous_forest",
            "temperate_grassland_savanna",
            "coastal_cliffs",
            "temperate_conifer_forest",
            "boreal_taiga",
            "alpine_tundra",
        }
        for bid in biome_rules.list_biome_ids():
            for season in biome_rules.VALID_SEASONS:
                plan = season_mod.build_season_plan({"biome_id": bid, "season": season}, water_z_cm=120.0)
                self.assertEqual(plan["biome_id"], bid)
                self.assertEqual(plan["season"], season)
                self.assertEqual(plan["mpc_path"], season_mod.MPC_ASSET_PATH)

                scalars = plan["snow_mpc_scalars"]
                self.assertEqual(scalars["SnowFloorZ"], 120.0)
                self.assertGreaterEqual(scalars["SnowAmount"], 0.0)
                self.assertLessEqual(scalars["SnowAmount"], 1.0)
                self.assertGreaterEqual(scalars["Wetness"], 0.0)
                self.assertLessEqual(scalars["Wetness"], 1.0)
                self.assertEqual(len(plan["snow_mpc_vectors"]["SeasonFoliageTint"]), 4)

                # Ground MI stays locked to MPC scalars
                self.assertEqual(plan["ground_mi_scalars"]["Snow"], scalars["SnowAmount"])
                self.assertEqual(plan["ground_mi_scalars"]["Wetness"], scalars["Wetness"])
                self.assertEqual(plan["ground_mi_scalars"]["Dust"], scalars["DustAmount"])
                self.assertEqual(plan["ground_mi_scalars"]["SnowFloor"], scalars["SnowFloorZ"])

                if bid in no_snow_biomes:
                    self.assertEqual(scalars["SnowAmount"], 0.0, f"{bid}/{season} must suppress snow")
                    self.assertFalse(plan["pve_modifiers"]["bare_winter_broadleaf"], f"{bid}/{season} must not drop broadleaf")
                if bid in four_season_biomes and season == "winter":
                    self.assertTrue(plan["supports_snow"], f"{bid} should support winter snow")
                    self.assertGreater(scalars["SnowAmount"], 0.0, f"{bid}/winter should have snow > 0")
                    self.assertTrue(plan["pve_modifiers"]["bare_winter_broadleaf"], f"{bid}/winter should toggle bare broadleaf")
                if season != "winter":
                    self.assertFalse(plan["pve_modifiers"]["bare_winter_broadleaf"], f"{bid}/{season} must not be bare winter")

    def test_infer_season_and_fall_alias(self):
        self.assertEqual(biome_rules.normalize_season("fall"), "autumn")
        self.assertEqual(biome_rules.normalize_season("unknown"), "summer")
        self.assertEqual(biome_rules.infer_season_from_text("Snowy alpine pass"), "winter")
        self.assertEqual(biome_rules.infer_season_from_text("Crimson autumn oak grove"), "autumn")
        self.assertEqual(biome_rules.infer_season_from_text("Spring meadow in bloom"), "spring")
        self.assertEqual(biome_rules.infer_season_from_text("Quiet pine ridge"), "summer")

    def test_apply_season_creates_mpc_and_updates_global_foliage_and_mi(self):
        gf = _FakeGlobalFoliageActor()
        unreal, mpc, world = _make_fake_unreal(mpc=None, gf_actor=gf)
        landscape_mi = MagicMock(name="MI_Test_Landscape")

        res = season_mod.apply_season(
            unreal,
            {"biome_id": "boreal_taiga", "season": "winter", "surface_story": {"wind_strength": 0.4}},
            water_z_cm=50.0,
            landscape_mi=landscape_mi,
        )
        self.assertEqual(res["biome_id"], "boreal_taiga")
        self.assertEqual(res["season"], "winter")
        self.assertTrue(res["mpc"]["mpc_updated"])
        self.assertEqual(res["global_foliage"]["global_foliage_actors"], ["GlobalFoliageActor_0"])
        self.assertTrue(res["landscape_mi_synced"])

        scalar_names = {p.get_editor_property("parameter_name") for p in mpc.get_editor_property("scalar_parameters")}
        expected_scalars = {name for name, _ in season_mod.MPC_SCALAR_DEFAULTS}
        self.assertEqual(scalar_names, expected_scalars)

        # Live world MPC push happened
        self.assertGreaterEqual(unreal.MaterialLibrary.set_scalar_parameter_value.call_count, 6)
        self.assertGreaterEqual(unreal.MaterialLibrary.set_vector_parameter_value.call_count, 1)

        # Default SnowAmount updated on MPC asset
        snow_param = next(p for p in mpc.get_editor_property("scalar_parameters") if p.get_editor_property("parameter_name") == "SnowAmount")
        self.assertGreater(snow_param.get_editor_property("default_value"), 0.5)

        # GlobalFoliageActor updated
        self.assertIn("wind_strength", gf.props)
        self.assertIn("wind_noise", gf.props)
        self.assertIn("wind_speed", gf.props)
        self.assertEqual(gf.props["snow_amount"], snow_param.get_editor_property("default_value"))

        # Landscape MI synced
        unreal.MaterialEditingLibrary.update_material_instance.assert_called_once_with(landscape_mi)

    def test_single_source_of_truth_matrix_exists(self):
        core_matrix = ROOT / "ai_biome_composer" / "core" / "biome_rules_matrix.json"
        stale_matrix = ROOT / "docs" / "research" / "biome_rules_matrix.json"
        self.assertTrue(core_matrix.is_file())
        self.assertFalse(stale_matrix.exists())
        data = json.loads(core_matrix.read_text(encoding="utf-8"))
        self.assertEqual(len(data.get("biomes") or []), 10)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for ue5_lighting.py canonical 5 PBL presets, unclamped pitches, and 60-120 deg cross-light yaw."""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _bootstrap_package() -> None:
    if "ai_biome_composer" not in sys.modules:
        pkg = types.ModuleType("ai_biome_composer")
        pkg.__path__ = [str(ROOT / "ai_biome_composer")]
        sys.modules["ai_biome_composer"] = pkg


_bootstrap_package()

from ai_biome_composer.export import ue5_lighting as light_mod  # noqa: E402


class TestUE5Lighting(unittest.TestCase):
    def test_all_five_canonical_pbl_presets(self):
        expected = {
            "golden_hour_crosslit",
            "crisp_morning",
            "clear_midday",
            "overcast_moody",
            "blue_hour_twilight",
        }
        self.assertEqual(set(light_mod.PBL_PRESETS.keys()), expected)

        for name in expected:
            plan = light_mod.lighting_plan({"biome_name": "Test"}, preset=name)
            self.assertEqual(plan["pbl_preset"], name)
            self.assertEqual(plan["sun_intensity_lux"], light_mod.PBL_PRESETS[name]["sun_lux"])
            self.assertEqual(plan["sun_pitch_deg"], light_mod.PBL_PRESETS[name]["sun_pitch_deg"])
            self.assertEqual(plan["volumetric_fog"], light_mod.PBL_PRESETS[name]["volumetric_fog"])
            self.assertLessEqual(plan["exposure_min_ev100"], plan["exposure_max_ev100"])

    def test_clear_midday_disables_volumetric_fog_and_midday_twilight_pitches_unclamped(self):
        midday = light_mod.lighting_plan({"biome_name": "Noon"}, preset="clear_midday")
        self.assertFalse(midday["volumetric_fog"])
        self.assertEqual(midday["sun_pitch_deg"], -55.0)

        twilight = light_mod.lighting_plan({"biome_name": "Dusk"}, preset="blue_hour_twilight")
        self.assertTrue(twilight["volumetric_fog"])
        self.assertEqual(twilight["sun_pitch_deg"], -1.0)

        # Also verify custom atmosphere elevation passes through beyond legacy [8, 38] bounds
        high = light_mod.lighting_plan({"atmosphere": {"sun_elevation_deg": 58.0}})
        self.assertEqual(high["sun_pitch_deg"], -58.0)
        low = light_mod.lighting_plan({"atmosphere": {"sun_elevation_deg": 1.5}})
        self.assertEqual(low["sun_pitch_deg"], -1.5)

    def test_cross_light_yaw_clamped_60_to_120_deg(self):
        self.assertEqual(light_mod.compute_cross_light_yaw(0.0, side=1, offset_deg=90.0), 90.0)
        self.assertEqual(light_mod.compute_cross_light_yaw(0.0, side=-1, offset_deg=90.0), 270.0)
        # Below 60 clamps up to 60; above 120 clamps down to 120
        self.assertEqual(light_mod.compute_cross_light_yaw(10.0, side=1, offset_deg=20.0), 70.0)
        self.assertEqual(light_mod.compute_cross_light_yaw(10.0, side=1, offset_deg=160.0), 130.0)

        plan = light_mod.lighting_plan({"biome_name": "Test"}, preset="golden_hour_crosslit", camera_look_yaw_deg=30.0)
        self.assertEqual(plan["sun_yaw_deg"], 120.0)


if __name__ == "__main__":
    unittest.main()

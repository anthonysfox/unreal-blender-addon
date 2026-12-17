"""Unit tests for cinematic flyover archetypes, 4-band speeds, telephoto damping, lens presets, and 3-layer clearance."""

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

from ai_biome_composer.export import ue5_flyover as fly_mod  # noqa: E402


def _flat_ground(_x: float, _y: float) -> float:
    return 0.0


def _bounded_ground(half: float):
    def _h(x: float, y: float) -> float | None:
        return 0.0 if abs(x) <= half and abs(y) <= half else None
    return _h


class TestUE5Flyover(unittest.TestCase):
    def test_four_canonical_lens_presets_and_aliases(self):
        self.assertEqual(
            set(fly_mod.LENS_PRESETS.keys()),
            {
                "grounded_wide_establishing",
                "low_hero_reveal",
                "cinematic_aerial_standard",
                "compressed_telephoto_vista",
            },
        )
        self.assertEqual(fly_mod.resolve_lens_preset("grounded_wide_establishing"), ("grounded_wide_establishing", 24.0, 8.0))
        self.assertEqual(fly_mod.resolve_lens_preset("low_hero_reveal"), ("low_hero_reveal", 21.0, 11.0))
        self.assertEqual(fly_mod.resolve_lens_preset("cinematic_aerial_standard"), ("cinematic_aerial_standard", 35.0, 5.6))
        self.assertEqual(fly_mod.resolve_lens_preset("compressed_telephoto_vista"), ("compressed_telephoto_vista", 85.0, 4.5))
        # Legacy aliases still resolve cleanly
        self.assertEqual(fly_mod.resolve_lens_preset("telephoto")[0], "compressed_telephoto_vista")
        self.assertEqual(fly_mod.resolve_lens_preset("ultra_wide")[0], "low_hero_reveal")

    def test_four_altitude_speed_bands_and_telephoto_damping(self):
        low_ground = fly_mod.cinematic_speed_cm_s(250.0, focal_mm=24.0)
        low_canopy = fly_mod.cinematic_speed_cm_s(1200.0, focal_mm=24.0)
        mid_aerial = fly_mod.cinematic_speed_cm_s(5000.0, focal_mm=35.0)
        high_aerial = fly_mod.cinematic_speed_cm_s(15000.0, focal_mm=35.0)

        self.assertTrue(80.0 <= low_ground <= 250.0, low_ground)
        self.assertTrue(300.0 <= low_canopy <= 800.0, low_canopy)
        self.assertTrue(800.0 <= mid_aerial <= 2000.0, mid_aerial)
        self.assertTrue(2000.0 <= high_aerial <= 4500.0, high_aerial)
        self.assertLess(low_ground, low_canopy)
        self.assertLess(low_canopy, mid_aerial)
        self.assertLess(mid_aerial, high_aerial)

        # Telephoto damping: 35 / focal_mm for focal_mm >= 50 mm
        base_85 = fly_mod.cinematic_speed_cm_s(5000.0, focal_mm=35.0)
        damped_85 = fly_mod.cinematic_speed_cm_s(5000.0, focal_mm=85.0)
        self.assertAlmostEqual(damped_85, round(base_85 * (35.0 / 85.0), 2), places=2)

    def test_all_four_flyover_archetypes_roll_locked_zero(self):
        archetypes = (
            "establishing reveal",
            "parallax lateral truck",
            "controlled partial orbit",
            "leading-line river/valley glide",
        )
        for style in archetypes:
            keys = fly_mod.flyover(_flat_ground, style, seconds=8.0, reach=50000.0, tile=10000.0, water_z=None)
            self.assertGreaterEqual(len(keys), 8, style)
            for _t, _pos, (roll, _pitch, _yaw) in keys:
                self.assertEqual(roll, 0.0, f"{style} roll must be locked 0")

    def test_dynamic_focus_clamped_minimum_500cm(self):
        keys = [(0.0, (0.0, 0.0, 500.0), (0.0, 0.0, 0.0))]
        rig = fly_mod.build_rail_rig_data(keys, look_distance_cm=120.0)
        self.assertEqual(rig["focus_distances_cm"][0][1], fly_mod.MIN_FOCUS_DISTANCE_CM)

        rig_far = fly_mod.build_rail_rig_data(keys, look_distance_cm=6500.0)
        self.assertAlmostEqual(rig_far["focus_distances_cm"][0][1], 6500.0, places=1)

    def test_three_layer_clearance_and_horizon_check(self):
        safe_keys = [
            (0.0, (0.0, 0.0, 500.0), (0.0, 0.0, 0.0)),
            (1.0, (500.0, 0.0, 500.0), (0.0, 0.0, 0.0)),
        ]
        res_ok = fly_mod.validate_flight_clearance(safe_keys, _flat_ground, reach=50000.0, focal_mm=24.0)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["collisions"], 0)
        self.assertFalse(res_ok["horizon_edge_exposed"])

        # Low terrain collision detected
        low_keys = [
            (0.0, (0.0, 0.0, 50.0), (0.0, 0.0, 0.0)),
            (1.0, (300.0, 0.0, 50.0), (0.0, 0.0, 0.0)),
        ]
        res_low = fly_mod.validate_flight_clearance(low_keys, _flat_ground, reach=50000.0, low_hero=False)
        self.assertFalse(res_low["ok"])
        self.assertGreater(res_low["terrain_collisions"], 0)

        # Foreground canopy collision detected
        canopy = lambda _x, _y: 450.0
        res_fg = fly_mod.validate_flight_clearance(safe_keys, _flat_ground, reach=50000.0, canopy_height=canopy)
        self.assertFalse(res_fg["ok"])
        self.assertGreater(res_fg["foreground_collisions"], 0)

        # Horizon void exposure detected near boundary
        edge_keys = [
            (0.0, (48000.0, 0.0, 800.0), (0.0, 0.0, 0.0)),
            (1.0, (49000.0, 0.0, 800.0), (0.0, 0.0, 0.0)),
        ]
        res_void = fly_mod.validate_flight_clearance(edge_keys, _bounded_ground(50000.0), reach=50000.0)
        self.assertFalse(res_void["ok"])
        self.assertTrue(res_void["horizon_edge_exposed"])

    def test_camera_corridor_exclusion_tag_constant(self):
        self.assertEqual(fly_mod.CAMERA_CORRIDOR_EXCLUSION_TAG, "PCG_CameraCorridor_Exclusion")


if __name__ == "__main__":
    unittest.main()

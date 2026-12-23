"""Growth recipes combine into the same forest rules that used to be hardcoded, and reach only biomes that list them."""
import copy
import importlib
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

package = ModuleType("growth_recipes_test_package")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[package.__name__] = package
rules = importlib.import_module(package.__name__ + ".core.biome_rules")
scatter = importlib.import_module(package.__name__ + ".export.ue5_pcg_scatter")
FOREST = "temperate_deciduous_forest"

# The forest values as they were before the recipes were split out. Update only for a deliberate retune.
HABITAT = {
    "edge_jitter_cm": 300, "young_fraction": .15, "young_scale": [.68, .84], "wood_nurse_fraction": .18,
    "guilds": {
        "GrassMeshes": {"fraction": .22, "radius_cm": 390, "spacing_cm": 15, "open_cm": 420,
                        "growth": [1.14, 1.24], "targets": ["drifts"]},
        "FernMeshes": {"fraction": .42, "local_fraction": .32, "radius_cm": 520, "spacing_cm": 23, "draw_scale": 1.9,
                       "growth": [1.15, 1.23], "skirt_cm": 130, "targets": ["trees", "dips", "rocks", "wood"]},
        "LeafMeshes": {"fraction": .3, "radius_cm": 500, "spacing_cm": 24, "draw_scale": 1.35, "skirt_cm": 120,
                       "targets": ["trees", "dips", "rocks", "wood"]},
        "LitterMeshes": {"fraction": .3, "radius_cm": 500, "spacing_cm": 32, "draw_scale": 1.35, "skirt_cm": 120,
                         "targets": ["trees", "dips", "rocks", "wood"]},
        "ShrubMeshes": {"fraction": .32, "radius_cm": 360, "spacing_cm": 95, "draw_scale": 2.6, "tree_fraction": .12,
                        "skirt_cm": 270, "targets": ["edge", "wood"]},
        "DeadwoodMeshes": {"fraction": .3, "radius_cm": 520, "spacing_cm": 165, "open_cm": 135, "draw_scale": 1.4,
                           "skirt_cm": 460, "targets": ["trees", "edge"]},
    },
}
SCATTER = {
    "TreeMeshes": {"canopy_halo": 1.3},
    "GrassMeshes": {"density": 7.0, "scale": (1.3, 1.7), "gap_layers": ((.0015, 110.0, .6, 1.1),),
                    "tiers": ((.45, 10000, 14000), (.30, 13000, 17000), (.25, 16000, 20000))},
    "FernMeshes": {"density": 1.2, "extent": 24.0, "scale": (1.0, 1.7), "gap_layers": ((.003, 200.0, .6, 1.1),),
                   "tiers": ((.5, 11000, 15000), (.5, 15000, 20000))},
    "ShrubMeshes": {"density": .065, "extent": 70.0, "scale": (.75, 1.35), "gap_layers": ((.004, 350.0, .8, 1.6),)},
    "LitterMeshes": {"density": .45, "extent": 22.0, "cull_distance": (12000, 16000)},
    "LeafMeshes": {"density": .8, "extent": 18.0, "sink": (-.3, .2), "cull_distance": (12000, 16000)},
    "DeadwoodMeshes": {"density": .035, "extent": 90.0},
}


class GrowthRecipeTests(unittest.TestCase):
    def matrix_with(self, growth):
        matrix = copy.deepcopy(rules.load_biome_matrix())
        next(b for b in matrix["biomes"] if b["id"] == "boreal_taiga")["growth"] = growth
        return patch.object(rules, "load_biome_matrix", return_value=matrix)

    def test_forest_is_unchanged(self):
        self.assertEqual(rules.growth_profile(FOREST), {"habitat": HABITAT, "scatter": SCATTER})
        slots = scatter.biome_slot_rules(FOREST)
        for slot, expected in SCATTER.items():
            self.assertEqual({k: slots[slot][k] for k in expected}, expected)

    def test_other_and_unknown_biomes_get_nothing(self):
        for biome in ("boreal_taiga", "arid_desert", "unknown", "", None):
            self.assertEqual(rules.growth_profile(biome), {"habitat": {}, "scatter": {}})

    def test_biome_takes_only_listed_recipes_with_its_own_adjustments(self):
        growth = {"recipes": ["fern_understory"],
                  "adjust": {"habitat": {"guilds": {"FernMeshes": {"radius_cm": 700}}},
                             "scatter": {"FernMeshes": {"scale": [0.5, 0.9]}}}}
        with self.matrix_with(growth):
            profile = rules.growth_profile("boreal_taiga")
            self.assertEqual(profile["habitat"], {"guilds": {"FernMeshes": {
                **HABITAT["guilds"]["FernMeshes"], "radius_cm": 700}}})
            self.assertEqual(profile["scatter"], {"FernMeshes": {**SCATTER["FernMeshes"], "scale": (.5, .9)}})
            self.assertEqual(rules.growth_profile(FOREST)["habitat"], HABITAT)

    def test_callers_cannot_change_shared_recipes(self):
        rules.growth_profile(FOREST)["habitat"]["guilds"]["FernMeshes"]["targets"].clear()
        self.assertEqual(rules.growth_profile(FOREST)["habitat"], HABITAT)

    def test_unknown_recipe_is_reported(self):
        with self.matrix_with({"recipes": ["fern_typo"]}), self.assertRaisesRegex(ValueError, "fern_typo"):
            rules.growth_profile("boreal_taiga")


if __name__ == "__main__":
    unittest.main()

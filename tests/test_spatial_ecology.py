"""Pure planning, native PCG graph contracts and Phase 3 report compatibility."""
import copy
import importlib
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

package = ModuleType("ecology_test_package")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[package.__name__] = package
core = importlib.import_module(package.__name__ + ".core.spatial_ecology")
pcg = importlib.import_module(package.__name__ + ".export.ue5_pcg_ecology")
ref = importlib.import_module(package.__name__ + ".export.ue5_reference_biome")
scatter = importlib.import_module(package.__name__ + ".export.ue5_pcg_scatter")
reports = importlib.import_module(package.__name__ + ".export.ue5_validation_report")
BIOME = "temperate_deciduous_forest"


def plan(seed=50501, biome=BIOME, height=None):
    return core.plan_ecology(biome, seed, (0, 0), 12500, 2200, (-1500, 1200),
                             [(200, 400, 60, 85, 45)], height)


class Planning(unittest.TestCase):
    def test_repeatable_spatial_fields(self):
        a = plan()
        self.assertEqual(a, plan())
        self.assertNotEqual(a["boxes"]["drifts"], plan(123)["boxes"]["drifts"])
        self.assertNotEqual(a["boxes"]["edge"], plan(123)["boxes"]["edge"])
        self.assertEqual(scatter.plan_signature(a), scatter.plan_signature(plan()))
        self.assertNotEqual(scatter.plan_signature(a), scatter.plan_signature(plan(123)))

    def test_concavity_and_missing_height_fallback(self):
        self.assertEqual(core.depression(lambda x, y: x + y, 10, 50), 0)
        self.assertEqual(core.depression(lambda x, y: None, 0, 0), 0)
        self.assertEqual(plan()["boxes"]["dips"], [])
        self.assertEqual(plan(height=lambda x, y: 100)["boxes"]["dips"], [])
        self.assertTrue(plan(height=lambda x, y: (x*x+y*y) / 10000)["boxes"]["dips"])

    def test_edge_and_cluster_scales(self):
        boxes = plan()["boxes"]
        guilds = plan()["profile"]["guilds"]
        self.assertEqual(guilds["GrassMeshes"]["radius_cm"], 390)
        fern = guilds["FernMeshes"]
        self.assertEqual((fern["fraction"], fern["local_fraction"], fern["draw_scale"]), (.42, .32, 1.90))
        shrubs = guilds["ShrubMeshes"]
        self.assertEqual((shrubs["spacing_cm"], shrubs["fraction"], shrubs["draw_scale"]), (95, .32, 2.6))
        radii = [math.hypot(x, y) for x, y, *_ in boxes["edge"]]
        self.assertGreater(len(radii), 10)
        self.assertTrue(1900 <= min(radii) < 2200 < max(radii) <= 2500)
        drifts = boxes["drifts"]
        self.assertTrue(drifts)
        for i in range(0, len(drifts), 3):
            self.assertLess(math.dist(drifts[i][:2], drifts[i+1][:2]), 520)
        x, y, w, h, _ = boxes["local"][0]
        self.assertEqual((x, y), (-1500, 1200))
        self.assertGreater(min(w, h), 500)
        _, _, w, h, _ = boxes["inner"][0]
        self.assertLess(math.hypot(w + 5, h + 5), 500)

    def test_opt_in_and_partition_guard(self):
        for biome in ("arid_desert", "unknown", "boreal_taiga"):
            self.assertIsNone(plan(biome=biome))
        data = {"partitioned": True}
        ref._configure_ecology(data, {}, {}, (0, 0), 12500, None)
        self.assertEqual(data, {"partitioned": True})
        self.assertNotIn("ecology", scatter.scatter_plan(
            "other", {}, water_z_cm=None, path_mask=None, projection=None,
            z_range_cm=(0, 0), biome_id=BIOME))

    def test_surroundings_do_not_remove_reference_cover(self):
        slots = {name: {"entries": [(name, 60)]} for name in
                 ("GrassMeshes", "FernMeshes", "LeafMeshes", "LitterMeshes", "TreeMeshes")}
        bounds = {name: ((-20, -25, 0), (20, 25, 45)) for name in slots}
        plans = []
        for area in (None, (-12500, -12500, 12500, 12500)):
            data = scatter.scatter_plan("tile", slots, water_z_cm=None, path_mask=None, area=area,
                                        projection=None, z_range_cm=(0, 500), biome_id=BIOME)
            self.assertEqual(len(data["border"]), 384 if area else 0)
            recipe = {"seed": 50501, "spec": {"zones": [{"radius_m": 22}]}, "placements": {},
                      "environment_mode": "full_environment" if area else "isolated_reference",
                      "cameras": [dict(v, position_cm=[100*m for m in v["position_m"]],
                                       look_at_cm=[100*m for m in v["look_at_m"]]) for v in ref.reference_cameras()]}
            ref._configure_scatter(data, recipe, bounds, (0, 0))
            ref._configure_ecology(data, recipe, bounds, (0, 0), 12500, None)
            self.assertEqual(data["border"], [])
            plans.append(scatter.plan_signature(data))
        self.assertEqual(*plans)

    def test_rich_cover_preserves_gaps_and_sampler_capacity(self):
        slots = {name: {"entries": [(name, 60)]} for name in
                 ("GrassMeshes", "FernMeshes", "LeafMeshes", "LitterMeshes", "TreeMeshes", "ShrubMeshes")}
        raw = scatter.scatter_plan("tile", slots, water_z_cm=None, path_mask=None,
                                   projection=None, z_range_cm=(0, 500), biome_id=BIOME)["branches"]
        control, rich = copy.deepcopy(raw), copy.deepcopy(raw)
        scatter.tune_reference_groundcover(control)
        scatter.tune_reference_groundcover(rich, rich=True)
        for a, b in zip(control, rich, strict=True):
            if a["slot"] in ("TreeMeshes", "ShrubMeshes"):
                self.assertEqual(a, b)
                continue
            self.assertGreater(b["density"], a["density"])
            for key in ("extent", "seed", "gap_seed", "gap_layers", "normal_z", "scale", "sink"):
                self.assertEqual(a.get(key), b.get(key))
            cell = 2 * b["extent"] * (1 + b["looseness"]) / 100
            self.assertLessEqual(cell ** 2 * b["density"], 1.000001)
            start, end = b["cull_distance"]
            far_start, far_end = b["far_cull_distance"]
            self.assertLess(a["cull_distance"][1], end)
            self.assertTrue(start < far_start < end < far_end <= 31000)

    def test_original_cohorts_and_rock_protection(self):
        slots = {name: {"entries": [(name, 60)]} for name in
                 ("TreeMeshes", "GrassMeshes", "FernMeshes", "DeadwoodMeshes", "LitterMeshes", "ShrubMeshes")}
        data = scatter.scatter_plan("test", slots, water_z_cm=None, path_mask=None,
                                    projection=None, z_range_cm=(0, 100), biome_id=BIOME)
        recipe = {"seed": 50501, "spec": {"zones": [{"radius_m": 22}]},
                  "placements": {"rock_foliage": {"mesh": "hero", "location_cm": (0, 0, 0)}},
                  "cameras": [dict(v, position_cm=[100*m for m in v["position_m"]],
                                   look_at_cm=[100*m for m in v["look_at_m"]]) for v in ref.reference_cameras()]}
        bounds = {name: ((-20, -25, 0), (20, 25, 45)) for name in slots}
        bounds["hero"] = ((-55, -55, 0), (55, 55, 120))
        ref._configure_scatter(data, recipe, bounds, (0, 0))
        original = copy.deepcopy(data)
        ref._configure_ecology(data, recipe, bounds, (0, 0), 12500, None)
        close = next(v for v in recipe["cameras"] if v["id"] == "rock_foliage")
        self.assertEqual(data["ecology"]["boxes"]["frame"], [ref._forward_box(close, 350, 1200, 600)])
        for k, v in original["exclusion_boxes"].items():
            self.assertEqual(data["exclusion_boxes"][k], v)
        self.assertEqual([b["slot"] for b in data["branches"][:2]], ["TreeMeshes", "DeadwoodMeshes"])
        for b in data["branches"]:
            old = next(o for o in original["branches"] if o["seed"] == b["seed"])
            self.assertEqual({k: b[k] for k in old}, old)
            alt = pcg.candidate_branch(b, data["ecology"])
            self.assertNotEqual(alt["seed"], b["seed"])
            self.assertEqual(alt["gap_seed"], b["gap_seed"])
            if b["slot"] in ("FernMeshes", "LitterMeshes", "DeadwoodMeshes", "LeafMeshes", "ShrubMeshes"):
                self.assertGreater(alt["density"], b["density"])
                cell = 2 * alt["extent"] * (1 + alt["looseness"]) / 100
                self.assertLessEqual(alt["density"] * cell**2, 1.000001)
            if b["slot"] in ("GrassMeshes", "FernMeshes"):
                factor = 1.24 if b["slot"] == "GrassMeshes" else 1.23
                self.assertAlmostEqual(b["growth_reach_cm"], math.hypot(20, 25, 45) * b["scale"][1][0] * factor)
            if b["slot"] == "GrassMeshes":
                self.assertEqual(alt["density"], b["density"])
                mask = data["exclusion_boxes"][b["candidate_exclude"][0]]
                self.assertAlmostEqual(mask[0][2], 55 + b["growth_reach_cm"])


class Graph:
    """Record the pin-level contract without loading UE."""
    def __init__(self):
        self.u = SimpleNamespace(PCGDistanceShape=SimpleNamespace(CENTER="centre", BOX_BOUNDS="box"),
                                 PCGAttributeNoiseMode=SimpleNamespace(ADD="add"),
                                 Vector=lambda *xyz: xyz)
        self.nodes = {}
        self.edges = []

    def node(self, kind, col, row, **props):
        key = len(self.nodes)
        self.nodes[key] = kind, props
        return key, Mock()

    def edge(self, src, dst, pin, output=None):
        self.edges.append((src, dst, pin, output))

    def find(self, kind):
        return [k for k, (name, _) in self.nodes.items() if name == kind]

    def inputs(self, node, pin="In"):
        return [src for src, dst, label, _ in self.edges if dst == node and label == pin]

    def ancestors(self, node):
        seen = set()
        todo = [node]
        while todo:
            current = todo.pop()
            for src, dst, _, _ in self.edges:
                if dst == current and src not in seen:
                    seen.add(src)
                    todo.append(src)
        return seen


class Wiring(unittest.TestCase):
    def setUp(self):
        self.graph = Graph()
        self.plan = plan(height=lambda x, y: (x*x+y*y) / 10000)
        self.eco = pcg.EcologyGraph(self.graph, self.plan, lambda boxes, row: str(row))

    def test_guild_targets_and_scale(self):
        self.eco.apply({"slot": "TreeMeshes"}, "pruned_trees", None, 1)
        self.eco.apply({"slot": "DeadwoodMeshes", "seed": 3}, "wood", lambda _: "new_wood", 2)
        self.assertIn("wood", self.eco.targets)
        for slot in ("FernMeshes", "LitterMeshes", "LeafMeshes", "ShrubMeshes", "GrassMeshes"):
            start = len(self.graph.edges)
            draw = Mock(return_value="filtered_alternate")
            branch = {"slot": slot, "seed": 17}
            if slot in ("GrassMeshes", "FernMeshes"):
                branch["growth_reach_cm"] = 95
            self.eco.apply(branch, "pruned", draw, 4)
            targets = [src for src, _, pin, _ in self.graph.edges[start:] if pin == "Target"]
            guild = self.plan["profile"]["guilds"][slot]
            self.assertTrue(0 < guild["fraction"] <= .42)
            for name in guild["targets"]:
                self.assertIn(self.eco.targets[name], targets)
            if "rocks" in guild["targets"]:
                self.assertIn(self.eco.targets["inner"], targets)
                self.assertEqual(draw.call_args.args[0], [] if slot == "FernMeshes" else [self.eco.targets["rocks"]])
            else:
                self.assertIn(self.eco.targets["local"], draw.call_args.args[0])
            if slot == "GrassMeshes":
                self.assertIn(self.eco.targets["centre"], draw.call_args.args[0])
                self.assertIn("pruned_trees", targets)
        young, fern, grass = self.graph.find("PCGTransformPointsSettings")
        self.assertLess(self.graph.nodes[young][1]["scale_max"][2], 1)
        props = self.graph.nodes[grass][1]
        self.assertFalse(props["uniform_scale"])
        self.assertEqual(props["scale_min"], (1.14, 1.14, 1))
        self.assertEqual(props["scale_max"], (1.24, 1.24, 1))
        self.assertTrue(self.graph.nodes[fern][1]["uniform_scale"])
        self.assertEqual(self.graph.nodes[fern][1]["scale_max"], (1.23,) * 3)
        for grown in (fern, grass):
            clear, = self.graph.inputs(grown)
            distance, = self.graph.inputs(clear)
            self.assertTrue(self.graph.nodes[clear][1]["invert_filter"])
            self.assertEqual(self.graph.inputs(distance, "Target"),
                             [self.eco.targets["local"], self.eco.targets["rocks"]])
            radius = self.graph.nodes[distance][1]["maximum_distance"]
            self.assertAlmostEqual(radius * self.graph.nodes[clear][1]["upper_bound"], 95)

    def test_shrub_islands_use_sparse_tree_hosts_and_disjoint_edge_candidates(self):
        self.eco.targets["trees"] = "canopy"
        result = self.eco.apply({"slot": "ShrubMeshes", "seed": 4}, "old", lambda _: "new", 0)
        graph = self.graph
        hosts, = graph.find("PCGSelectPointsSettings")
        self.assertEqual(graph.inputs(hosts), ["canopy"])
        self.assertEqual(graph.nodes[hosts][1]["ratio"], .12)
        self.assertIn(hosts, graph.ancestors(result))
        skirt, = [n for n in graph.find("PCGDistanceSettings") if graph.inputs(n, "Target") == [hosts]]
        self.assertEqual(graph.nodes[skirt][1]["maximum_distance"], 270)
        outside, = graph.inputs(skirt, "Source")
        self.assertTrue(graph.nodes[outside][1]["invert_filter"])
        edge, = graph.inputs(outside)
        self.assertEqual(graph.nodes[edge][1]["maximum_distance"], 360)

    def test_woodland_rejects_open_candidates_and_retires_only_open_originals(self):
        for slot in ("FernMeshes", "LeafMeshes", "LitterMeshes", "DeadwoodMeshes"):
            with self.subTest(slot=slot):
                graph = Graph()
                eco = pcg.EcologyGraph(graph, self.plan, lambda boxes, row: str(row))
                eco.targets["trees"] = "canopy"
                result = eco.apply({"slot": slot, "seed": 123}, "old", lambda guards: "alternate", 2)
                guild = self.plan["profile"]["guilds"][slot]
                # Trace the actual accepted stream back from the final merge. Merely
                # finding a noise node somewhere in the graph cannot catch a bypass.
                merge, = graph.inputs(result)
                accepted = [src for src, dst, _, pin in graph.edges if dst == merge and pin == "Chosen"]
                self.assertEqual(len(accepted), 1 if slot == "DeadwoodMeshes" else 2)
                take = accepted[-1]
                pool, = graph.inputs(take)
                combined, = graph.inputs(pool)
                canopy, pocket = graph.inputs(combined)
                self.assertIn("alternate", graph.ancestors(pocket))
                noise, = graph.inputs(canopy)
                partition, = graph.inputs(noise)
                distance, = graph.inputs(partition)
                self.assertEqual(graph.inputs(distance, "Target"), ["canopy"])
                self.assertIn("alternate", graph.ancestors(distance))
                self.assertTrue(graph.nodes[distance][1]["set_density"])
                self.assertEqual(graph.nodes[distance][1]["target_shape"], "centre")
                self.assertEqual(graph.nodes[distance][1]["maximum_distance"], guild["radius_cm"])
                self.assertEqual(graph.nodes[noise][0], "PCGAttributeNoiseSettings")
                props = graph.nodes[noise][1]
                self.assertEqual(props["mode"], "add")
                self.assertGreater(props["noise_max"], props["noise_min"])
                self.assertEqual(graph.nodes[canopy][0], "PCGDensityFilterSettings")
                bounds = graph.nodes[canopy][1]
                self.assertFalse(bounds["invert_filter"])
                cutoff = bounds["upper_bound"]
                self.assertLess(props["noise_max"], cutoff)
                self.assertLess(cutoff, graph.nodes[partition][1]["upper_bound"])
                self.assertLess(cutoff, 1)
                # Exercise both sides and the tapered transition with the wired parameters.
                def passes(d, jitter):
                    return bounds["lower_bound"] <= min(1, d + jitter) <= cutoff
                self.assertTrue(passes(.2, props["noise_max"]))
                self.assertTrue(passes(.85, 0))
                self.assertFalse(passes(.85, props["noise_max"]))
                self.assertFalse(passes(1, 0))
                count, = graph.inputs(take, "Overrides")
                budget, = graph.inputs(count)
                donors, = graph.inputs(budget)
                self.assertTrue(graph.nodes[donors][1]["invert_filter"])
                lookup, = graph.inputs(donors)
                self.assertEqual(graph.inputs(lookup, "Target"), ["canopy"])
                self.assertIn("old", graph.ancestors(lookup))

    def test_tree_wedge_and_all_camera_boxes_precede_young_selection(self):
        data = scatter.scatter_plan("tile", {"TreeMeshes": {"entries": [("tree", 60)]}},
                                    water_z_cm=None, path_mask=None, projection=None,
                                    z_range_cm=(0, 500), biome_id=BIOME)
        cameras = [dict(v, position_cm=[100*m for m in v["position_m"]],
                        look_at_cm=[100*m for m in v["look_at_m"]]) for v in ref.reference_cameras()]
        ref._configure_scatter(data, {"placements": {}, "cameras": cameras}, {}, (0, 0))
        data["exclusions"] = ref.camera_exclusions(cameras)
        data["ecology"] = plan()
        data["ecology"]["boxes"] = {k: data["ecology"]["boxes"][k] for k in ("edge", "local")}
        wide = data["exclusion_boxes"]["wide"]
        self.assertEqual(wide, [ref._forward_box(cameras[0], a, b, w) for a, b, w in
                                ((300, 800, 250), (800, 1300, 375), (1300, 1800, 500))])
        self.assertEqual(len(data["exclusions"]), 5)
        ue, graph = Mock(), self.graph
        graph.u = ue
        with (patch.object(scatter, "_PCG", return_value=graph),
              patch.object(scatter, "_camera_corridor_exclusion_node", return_value="corridor"),
              patch.object(scatter, "_spawner") as spawn):
            scatter._build_graph(ue, Mock(), data)
        diff, = graph.find("PCGDifferenceSettings")
        masks = graph.inputs(diff, "Differences")
        self.assertEqual(len(masks), 4)
        wedge, corridor, cameras_node, local = masks
        self.assertEqual(corridor, "corridor")
        self.assertNotEqual(local, cameras_node)
        young, = graph.find("PCGRandomChoiceSettings")
        self.assertIn(diff, graph.ancestors(young))
        checks = [graph.inputs(n, "Target") for n in graph.find("PCGDistanceSettings")
                  if n in graph.ancestors(young)]
        self.assertEqual(checks[:2], [[wedge], [cameras_node]])
        self.assertIn(young, graph.ancestors(spawn.call_args.args[5]))

    def test_shrub_frame_is_retained_and_excluded_from_new_draw(self):
        self.eco.targets["frame"] = "behind_rock"
        draw = Mock(return_value="alternate")
        self.eco.apply({"slot": "ShrubMeshes", "seed": 1}, "original", draw, 0)
        guards = [self.eco.targets["local"], "behind_rock"]
        self.assertEqual(self.graph.inputs(self.graph.find("PCGDistanceSettings")[0], "Target"), guards)
        draw.assert_called_once_with(guards)

    def test_budget_uses_surviving_count_before_retiring_originals(self):
        self.eco.apply({"slot": "GrassMeshes", "seed": 2}, "pruned", lambda _: "alternate", 2)
        graph = self.graph
        budget, accepted, retire = graph.find("PCGRandomChoiceSettings")
        requested, actual = graph.find("PCGNumberOfElementsSettings")
        merge, = graph.find("PCGMergeSettings")
        self.assertEqual(graph.nodes[budget][1]["ratio"], .22)
        for src, count, dst in ((budget, requested, accepted), (accepted, actual, retire)):
            self.assertIn((src, count, "In", "Chosen"), graph.edges)
            self.assertEqual(graph.nodes[count][1]["output_attribute_name"], "FixedNumber")
            self.assertIn((count, dst, "Overrides", None), graph.edges)
            self.assertEqual(graph.nodes[dst][1]["fixed_number"], 0)
        self.assertIn((retire, merge, "In", "Discarded"), graph.edges)
        self.assertIn((accepted, merge, "In", "Chosen"), graph.edges)
        self.assertEqual(sum(dst == merge for _, dst, _, _ in graph.edges), 3)

    def test_unconfigured_slot_passes_through(self):
        self.assertEqual(self.eco.apply({"slot": "Other"}, "original", None, 1), "original")
        self.assertFalse(self.graph.nodes)

    def test_rich_distance_groups_partition_the_same_filtered_stream(self):
        graph, ue = self.graph, Mock()
        br = {"slot": "GrassMeshes", "seed": 5501, "cull_distance": (14000, 20000),
              "far_cull_distance": (16700, 24200)}
        scatter._spawner(ue, graph, br, [("grass", 60)], {}, "filtered", 2)
        split, = graph.find("PCGRandomChoiceSettings")
        self.assertEqual(graph.inputs(split), ["filtered"])
        self.assertEqual(graph.nodes[split][1]["ratio"], 0.4)
        a, b = graph.find("PCGStaticMeshSpawnerSettings")
        self.assertEqual(graph.edges[1:], [(split, a, "In", "Chosen"), (split, b, "In", "Discarded")])
        desc = ue.PCGMeshSelectorWeightedEntry.return_value.get_editor_property.return_value
        self.assertEqual([c.args[1] for c in desc.set_editor_property.call_args_list
                          if c.args[0] == "instance_end_cull_distance"], [24200, 20000])

    def test_reference_graph_filters_both_draws_before_single_spawner(self):
        data = scatter.scatter_plan("tile", {"FernMeshes": {"entries": [("fern", 60)]}},
                                    water_z_cm=None, path_mask=None, projection=None,
                                    z_range_cm=(0, 500), biome_id=BIOME)
        data["ecology"] = plan()
        data["ecology"]["boxes"] = {"local": [(-1500, 1200, 600, 600, 0)],
                                    "rocks": [(300, 400, 55, 55, 0)]}
        graph = self.graph
        ue = Mock()
        graph.u = ue
        with (patch.object(scatter, "_PCG", return_value=graph),
              patch.object(scatter, "_camera_corridor_exclusion_node", return_value=None),
              patch.object(scatter, "_spawner") as spawn):
            self.assertEqual(scatter._build_graph(ue, Mock(), data), len(data["branches"]))
        self.assertEqual(spawn.call_count, len(data["branches"]))
        self.assertEqual(len(graph.find("PCGNormalToDensitySettings")), 2 * len(data["branches"]))
        self.assertEqual(len(graph.find("PCGMergeSettings")), len(data["branches"]))
        for src, dst, pin, _ in graph.edges:
            if pin == "Source" and graph.nodes[dst][0] == "PCGDistanceSettings":
                self.assertNotIn(graph.nodes[src][0], ("PCGSurfaceSamplerSettings", "PCGNormalToDensitySettings"))
        for call in spawn.call_args_list:
            self.assertEqual(graph.nodes[call.args[5]][0], "PCGAttributeNoiseSettings")


def survey():
    data = core.SpatialSurvey(100, 200)
    data.add("FernMeshes", 102, 220)
    data.add("DeadwoodMeshes", 140, 215)
    data.add("ShrubMeshes", 1950, 200)
    data.add("GrassMeshes", 3100, 200)
    data.add("TreeMeshes", 100, 200)
    data.add("TreeMeshes", 100, 200)
    data.add("TreeMeshes", 15000, 200)
    return (yield from data.measure())


def measure(task=None):
    if task is None:
        task = survey()
    try:
        for _ in range(100):
            next(task)
    except StopIteration as done:
        return done.value
    raise AssertionError("Survey did not finish")


class Diagnostics(unittest.TestCase):
    def test_canopy_to_open_ratio_is_area_normalized(self):
        data = core.SpatialSurvey(0, 0)
        data.add("TreeMeshes", 0, 0)
        data.add("FernMeshes", 10, 10)
        data.add("FernMeshes", 900, 900)
        row = measure(data.measure())["associations"]["FernMeshes"]
        self.assertEqual(row["canopy_to_open"], (62500 - 80) / 80)

    def test_grid_uses_union_and_empty_cells(self):
        data = measure()
        self.assertEqual(data["total_instances"], 6)
        self.assertEqual(data["canopy_area_m2"], 80)
        self.assertEqual(data["associations"]["FernMeshes"]["near_tree_fraction"], 1)
        self.assertEqual(data["associations"]["GrassMeshes"]["near_tree_fraction"], 0)
        self.assertEqual(data["associations"]["DeadwoodMeshes"]["near_tree_fraction"], 1)
        self.assertEqual(data["shrub_bands_m"]["16–22"]["count"], 1)
        self.assertEqual(sum(b["area_m2"] for b in data["shrub_bands_m"].values()), 62500)
        self.assertEqual(data["cover_5m"]["empty_cells"], 2498)
        self.assertEqual(data["cover_5m"]["centre_empty_cells"], 15)

    def test_legacy_comparison_is_unmodified(self):
        baseline = dict(run_id="phase3", missing_asset_slots=[], megaplant_selected=[], megaplant_spawned=[],
                        shaders={k: dict(errors=0, pixel=300, vertex=100, version="5") for k in reports.SHADERS},
                        slots={slot: {k: dict(count=100, per_m2=100/a) for k, a in reports.AREAS.items()}
                               for slot in reports.REQUIRED_SLOTS},
                        performance={k: dict(ms=20, fps=50) for k in reports.TIMED},
                        clearance={k: reports.clearance([(0, 0, 100)], [(105, 0)]) for k in ("hero", "scatter")})
        candidate = copy.deepcopy(baseline)
        candidate["spatial"] = measure()
        candidate["slots"]["GrassMeshes"]["median_height_cm"] = 60
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            status, gates = reports.publish(folder, candidate, baseline)
            self.assertEqual(status, "PASS")
            self.assertEqual(gates, reports.evaluate_gates(baseline))
            self.assertEqual(reports.compare_validation_runs(baseline, candidate),
                             reports.compare_validation_runs(baseline, baseline))
            self.assertNotIn("spatial", baseline)
            self.assertEqual(len(candidate["spatial"]["notes"]), 3)
            self.assertIn("Spatial diagnostics", (folder/"summary.md").read_text(encoding="utf-8"))
            candidate["slots"]["GrassMeshes"]["local"].update(count=121, per_m2=121/reports.AREAS["local"])
            self.assertEqual(reports.publish(folder, candidate, baseline)[0], "FAIL")
            self.assertIn("rock_foliage", candidate["spatial"]["notes"][-1])

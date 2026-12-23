"""Phase 4H.1b cedar structural variation experiment: offline tests with a fake Unreal adapter."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import random
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "ai_biome_composer" / "export" / "ue5_tree_lab.py"
_spec = importlib.util.spec_from_file_location("ue5_tree_lab_under_test", PATH)
lab = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = lab
_spec.loader.exec_module(lab)  # standalone: no package, no unreal

SOURCE_PKG = "/Game/Megaplant_Library/Tree_Himalayan_Cedar/Tree_Himalayan_Cedar_01/PVE_Himalayan_Cedar_01"
MEGA = "/Game/Megaplant_Library/Tree_Himalayan_Cedar/Tree_Himalayan_Cedar_01"
PRESET = "/ProceduralVegetationEditor/SampleAssets/StarterContent/Presets/PVE_Preset_Spruce_02.PVE_Preset_Spruce_02"


# ---------------------------------------------------------------- fake reflected objects

class FakeParams:
    """FPVGrowerParams (or a nested struct) as Python sees it: a detached copy; nested structs come back as copies."""

    def __init__(self, values, fail_set=False):
        self.values, self.fail_set = copy.deepcopy(dict(values)), fail_set

    def get_editor_property(self, name):
        value = self.values[name]
        return FakeParams(value, self.fail_set) if isinstance(value, dict) else value

    def set_editor_property(self, name, value):
        if self.fail_set:
            raise RuntimeError("property is read-only")
        self.values[name] = copy.deepcopy(value.values) if isinstance(value, FakeParams) else value

    def export_text(self):
        def text(value):
            if isinstance(value, dict):
                return "(" + ",".join(f"{lab._pascal(k)}={text(v)}" for k, v in sorted(value.items())) + ")"
            return str(value)
        return text(self.values)


class FakeSettings:
    def __init__(self, path, values, mode="normal"):
        self.path, self.values, self.mode = path, values, mode

    def get_editor_property(self, name):
        assert name == "grower_params"
        return FakeParams(self.values, fail_set=self.mode == "raise")

    def set_editor_property(self, name, params):
        assert name == "grower_params"
        if self.mode == "ignore":
            return
        self.values.clear()
        self.values.update(params.values)
        if self.mode == "clobber":
            self.values["growth_cycles"] += 1


def grower(seed=7023, cycles=35, **inputs):
    return {"class": lab.GROWER, "inputs": inputs, "grower": {
        "random_seed": seed, "growth_cycles": cycles, "preset": PRESET,
        "trunk_growth": {"plant_target_length": 12.0, "segment_length": 0.25},
        "phyllotaxy": {"axil_angle": 35.0, "flatten": 0.0}, "branch_phyllotaxy": {"axil_angle": 35.0},
        "gravity_params": {"gravitational_force": 9.8, "cell_weight": 0.05}}}


def node(cls, **inputs):
    return {"class": cls, "inputs": inputs}


def mini_cedar():
    """Two exports. Node names deliberately don't match the meshes they write."""
    return {
        "G_trunk": grower(cycles=75),
        "G_crown": grower(cycles=35, In=[["G_trunk", "Out"]], Gravity=[["Grav", "Out"]]),
        "Grav": node("PVGravitySettings"),
        "Decl": node("PCGNamedRerouteDeclarationSettings", In=[["G_crown", "Out"]]),
        "Use": {**node("PCGNamedRerouteUsageSettings", InvisiblePin=[["Decl", "InvisiblePin"]]), "declaration": "Decl"},
        "Fol": {**node(lab.FOLIAGE_DISTRIBUTOR, In=[["Use", "Out"]]), "random_seed": 123456},
        "G_side": grower(cycles=19),
        "GraftPal": node("PVGraftPaletteSettings", In=[["G_side", "Out"]]),
        # Real Graft Distributor pins (PVGraftDistributorSettings.cpp): Skeleton is the tree, Graft the twig. No "In".
        "Graft": {**node(lab.GRAFT_DISTRIBUTOR, Skeleton=[["Fol", "Out"]], Graft=[["GraftPal", "Out"]], ParametricSettings=[]),
                  "random_seed": 123456},
        "Mesh": node("PVMeshBuilderSettings", In=[["Graft", "Out"]]),
        "Tree_X_D_2": node("PVExportSettings", In=[["Mesh", "Out"]]),
        "G_other": grower(cycles=27),
        "GraftPal2": node("PVGraftPaletteSettings", In=[["G_side", "Out"]]),
        "Mesh2": node("PVMeshBuilderSettings", In=[["G_other", "Out"]], Graft=[["GraftPal2", "Out"]]),
        "Tree_X_E_0": node("PVExportSettings", In=[["Mesh2", "Out"]]),
    }


EXPORTS = [
    {"node": "Tree_X_D_2", "mesh_name": "Tree_A", "mesh_type": "SKELETAL_MESH", "nanite_foliage": True,
     "shape_preservation": "VOXELIZE", "folder": MEGA},
    {"node": "Tree_X_E_0", "mesh_name": "Tree_B", "mesh_type": "SKELETAL_MESH", "nanite_foliage": True,
     "shape_preservation": "VOXELIZE", "folder": MEGA},
]


def snapshot_of(nodes, package=SOURCE_PKG):
    out = {}
    for name, row in nodes.items():
        row = copy.deepcopy(row)
        row.setdefault("declaration", None)
        row["settings_path"] = f"{package}.X:Graph.{name}.Settings"
        out[name] = row
    return {"package": package, "path": package + ".X", "nodes": out}


# ---------------------------------------------------------------- fake Unreal adapter

class FakeGraph:
    def __init__(self, package, nodes):
        self.package = package
        self.nodes = copy.deepcopy(nodes)
        self.settings = {name: FakeSettings(f"{package}.X:Graph.{name}.Settings", row["grower"])
                         for name, row in self.nodes.items() if row.get("grower")}


class FakeResult:
    def __init__(self, ticks, value=None, error=""):
        self.ticks, self._value, self._error = ticks, value, error

    @property
    def is_complete(self):
        return self.ticks <= 0

    @property
    def error(self):
        return self._error

    @property
    def value(self):
        return self._value

    def advance(self):
        self.ticks -= 1


class NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def tree_points(seed):
    """Deterministic fake woody mesh: a fixed trunk plus seeded branches."""
    pts = [(10 * math.cos(i), 10 * math.sin(i), i * 1.0) for i in range(1500)]
    rng = random.Random(seed)
    for _ in range(30):
        z0, ang, length = rng.uniform(200, 1400), rng.uniform(0, math.tau), rng.uniform(150, 300)
        pts += [(s * math.cos(ang), s * math.sin(ang), z0 + 0.3 * s) for s in range(0, int(length), 2)]
    return pts


class FakeOps:
    def __init__(self, tmp, **opts):
        self.tmp, self.opts = Path(tmp), opts
        nodes = mini_cedar()
        for name, cycles in opts.get("grower_cycles", {}).items():
            nodes[name]["grower"]["growth_cycles"] = cycles
        self.source = FakeGraph(SOURCE_PKG, nodes)
        self.graphs, self.calls, self.results, self.ticks = {}, [], [], {}
        self.dirty = list(opts.get("dirty_before", []))
        self.handle = None
        self.saved = []

    # lifecycle
    def engine_version(self):
        return "5.9.0-test"

    def export_support(self):
        return {"nanite_supported": True, "nanite_foliage_supported": True, "nanite_voxels_supported": True}

    def saved_dir(self):
        return self.tmp

    def register_tick(self, fn):
        self.handle = ("handle", fn)
        return self.handle

    def unregister_tick(self, handle):
        assert handle is self.handle
        self.calls.append("unregister")
        self.handle = None

    def log(self, _msg):
        pass

    # graphs
    def load_graph(self, package):
        assert package == SOURCE_PKG
        return self.source

    def graph_info(self, graph):
        return {"package": graph.package, "path": graph.package + ".X"}

    def snapshot(self, graph):
        snap = snapshot_of(graph.nodes, graph.package)
        for name, settings in graph.settings.items():
            snap["nodes"][name]["grower"] = copy.deepcopy(settings.values)
            snap["nodes"][name]["settings_path"] = settings.path
        return snap

    def export_entries(self, graph):
        return copy.deepcopy(EXPORTS)

    def grower_settings(self, graph, name):
        return graph.settings[name]

    def delete_lab_folder(self, folder):
        lab.require_lab_path(folder)
        self.calls.append(("delete", folder))
        return not self.opts.get("delete_fails")

    def create_work_graph(self, name, folder, source):
        lab.require_lab_path(f"{folder}/{name}")
        package = f"{folder}/{name}" + ("_1" if self.opts.get("rename") else "")
        graph = FakeGraph(package, self.source.nodes)
        if self.opts.get("share_settings"):
            graph.settings = self.source.settings
        for settings in graph.settings.values():
            settings.mode = self.opts.get("write_mode", "normal")
        self.graphs[name] = graph
        self.calls.append(("create", package))
        return graph

    def execute(self, graph):
        self.calls.append(("execute", graph.package))
        res = FakeResult(self.opts.get("exec_ticks", 2), NS(succeeded=True, is_out_of_date=False, messages=[]))
        self.results.append(res)
        return res

    def execution_state(self, graph):
        return {"running": False, "has_result": True, "out_of_date": False}

    def export(self, graph, node, cfg):
        self.calls.append(("export", graph.package, node, dict(cfg)))
        mesh = f"{cfg['folder']}/{cfg['mesh_name']}"
        created = [f"{mesh}.{cfg['mesh_name']}"] + self.opts.get("extra_created", [])
        warnings = []
        if self.opts.get("parts"):
            warnings.append(f"The exported mesh uses Nanite foliage part meshes that the export created or rebuilt next "
                            f"to the foliage meshes they come from: {', '.join(self.opts['parts'])}. They aren't in CreatedAssets.")
            self.dirty = sorted(set(self.dirty) | set(self.opts["parts"]))
        self.dirty = sorted(set(self.dirty) | {mesh} | set(self.opts.get("dirty_protected", [])))
        # The fake tree depends on every G_trunk value, so seeds and growth styles both change it.
        seed = zlib.crc32(json.dumps(graph.settings["G_trunk"].values, sort_keys=True, default=str).encode())
        self.meshes = getattr(self, "meshes", {})
        self.meshes[mesh] = seed
        value = NS(succeeded=True, warnings=[], nodes=[NS(node_name=node, status="Exported", message="",
                                                           created_assets=created, warnings=warnings)])
        res = FakeResult(self.opts.get("export_ticks", 2), value)
        self.results.append(res)
        return res

    def cancel_execution(self, graph):
        self.calls.append(("cancel_execution", graph.package))
        return True

    def cancel_export(self, graph):
        self.calls.append(("cancel_export", graph.package))
        return True

    def inspect_mesh(self, path):
        self.calls.append(("inspect", path))
        seed = 1 if self.opts.get("seed_ignored") else self.meshes[path]
        pts = tree_points(seed)
        info = {"path": path, "class": self.opts.get("mesh_class", "StaticMesh"), "points": pts,
                "vertices": len(pts), "triangles": 2 * len(pts), "materials": [], "nanite": {"enabled": True}}
        if info["class"] == "SkeletalMesh":
            info["wind"] = {"dynamic_wind_data": self.opts.get("wind", True)}
        return info

    def dirty_packages(self):
        return list(self.dirty)

    def save_assets(self, paths):
        for p in paths:
            lab.require_lab_path(p)
        self.saved.extend(paths)
        return {p: True for p in paths}


def drive(exp, ops, clock, *, max_ticks=500, step=1.0, before_tick=None):
    for _ in range(max_ticks):
        if exp.finished:
            return
        if before_tick:
            before_tick()
        clock[0] += step
        for res in ops.results:
            res.advance()
        exp.tick(step)
    raise AssertionError(f"experiment did not finish; stuck at {exp.stage}")


def run(tmp, plan=None, **opts):
    ops = FakeOps(tmp, **opts)
    clock = [0.0]
    done = []
    exp = lab.CedarExperiment(ops, plan or lab.plan_cedar_experiment("Tree_A", source=SOURCE_PKG),
                              clock=lambda: clock[0], on_done=done.append, run_id="test").start()
    return exp, ops, clock, done


# ---------------------------------------------------------------- tests

class PlanAndGuardTests(unittest.TestCase):
    def test_plan_is_deterministic_and_lab_scoped(self):
        a, b = lab.plan_cedar_experiment(), lab.plan_cedar_experiment()
        self.assertEqual(a, b)
        self.assertEqual([(s["label"], s["seed"]) for s in a["specimens"]], [("A", 1337), ("B", 2049), ("C", 1337)])
        for spec in a["specimens"]:
            self.assertTrue(lab.is_lab_path(spec["work_path"]) and lab.is_lab_path(spec["mesh_path"]))
        self.assertEqual(a["mesh_type"], "STATIC_MESH")

    def test_plan_rejects_pairs_that_cannot_isolate_structure(self):
        with self.assertRaises(ValueError):
            lab.plan_cedar_experiment(specimens=(("A", 1), ("B", 1), ("C", 1)))
        with self.assertRaises(ValueError):
            lab.plan_cedar_experiment(specimens=(("A", 1), ("B", 2), ("C", 3)))
        with self.assertRaises(ValueError):
            lab.plan_cedar_experiment(specimens=(("A", -1), ("B", 2), ("C", -1)))

    def test_target_and_shape_preservation_options(self):
        plan = lab.plan_cedar_experiment()
        self.assertEqual(plan["shape_preservation"], "VOXELIZE")
        self.assertEqual(lab.plan_cedar_experiment(shape_preservation="NONE")["shape_preservation"], "NONE")
        self.assertEqual(lab.plan_cedar_experiment(targets=("G_side",))["targets"], ["G_side"])
        self.assertIsNone(lab.plan_cedar_experiment(shape_preservation=None)["shape_preservation"])
        for bad in ({"targets": "everything"}, {"targets": []}, {"targets": ["G", "G"]},
                    {"shape_preservation": "FAST"}):
            with self.assertRaises(ValueError, msg=bad):
                lab.plan_cedar_experiment(**bad)

    def test_paths_outside_the_lab_are_refused(self):
        for path in (SOURCE_PKG, "/Game/AIBiome/TreeLabX/Work", "/Game/AIBiome/TreeLab/../BakedTrees/SM", "/Engine/X"):
            with self.assertRaises(PermissionError):
                lab.require_lab_path(path)
        self.assertEqual(lab.require_lab_path("/Game/AIBiome/TreeLab/Meshes/A/SM.SM"), "/Game/AIBiome/TreeLab/Meshes/A/SM")


class TopologyTests(unittest.TestCase):
    def test_export_resolved_by_mesh_name_and_growers_traced_through_reroutes(self):
        res = lab.resolve_export_growers(snapshot_of(mini_cedar()), EXPORTS, "Tree_A")
        self.assertTrue(res["ok"], res["diagnostics"])
        self.assertEqual(res["export"]["node"], "Tree_X_D_2")
        rows = {g["node"]: g for g in res["growers"]}
        self.assertEqual(set(rows), {"G_trunk", "G_crown", "G_side"})
        self.assertEqual(res["primary"], "G_trunk")
        self.assertEqual((rows["G_trunk"]["role"], rows["G_trunk"]["stage"]), ("primary", 1))
        self.assertEqual((rows["G_crown"]["role"], rows["G_crown"]["stage"]), ("chain_stage", 2))
        self.assertEqual(rows["G_side"]["role"], "side")
        self.assertEqual(rows["G_side"]["entered_via"], "Graft.Graft")
        self.assertEqual(rows["G_side"]["shared_with"], ["Tree_B"])
        self.assertEqual(rows["G_crown"]["param_inputs"], ["Gravity"])
        self.assertEqual(set(res["foliage_seeds"]), {"Fol"})
        self.assertEqual(set(res["graft_seeds"]), {"Graft"})

    def test_graft_distributor_skeleton_carries_the_main_chain(self):
        """Regression for run 20261222T231635: the chain stopped at GraftDistributor_11 and every Grower was 'side'."""
        res = lab.resolve_export_growers(snapshot_of(mini_cedar()), EXPORTS, "Tree_A")
        self.assertEqual(res["primary"], "G_trunk")
        self.assertFalse(res["warnings"], res["warnings"])
        self.assertFalse(res["diagnostics"], res["diagnostics"])
        roles = {g["node"]: g["role"] for g in res["growers"]}
        self.assertEqual(roles, {"G_trunk": "primary", "G_crown": "chain_stage", "G_side": "side"})

    def test_real_cedar_shape_two_stages_on_skeleton_and_twig_on_graft(self):
        """Mirrors PVE_Himalayan_Cedar_01: Grower_57 (75 cycles) -> Grower_52 (1) -> Skeleton, Grower_56 (1) -> Graft."""
        nodes = {
            "G57": grower(cycles=75),
            "G52": grower(cycles=1, In=[["G57", "Out"]]),
            "G56": grower(cycles=1),
            "Graft": {**node(lab.GRAFT_DISTRIBUTOR, Skeleton=[["G52", "Out"]], Graft=[["G56", "Out"]]), "random_seed": 123456},
            "Fol": {**node(lab.FOLIAGE_DISTRIBUTOR, In=[["Graft", "Out"]], Foliage=[]), "random_seed": 123456},
            "Mesh": node("PVMeshBuilderSettings", In=[["Fol", "Out"]], Profile=[]),
            "Exp": node("PVExportSettings", In=[["Mesh", "Out"]]),
        }
        exports = [dict(EXPORTS[0], node="Exp")]
        res = lab.resolve_export_growers(snapshot_of(nodes), exports, "Tree_A")
        rows = {g["node"]: g for g in res["growers"]}
        self.assertEqual(res["primary"], "G57")
        self.assertEqual((rows["G57"]["role"], rows["G57"]["stage"]), ("primary", 1))
        self.assertEqual((rows["G52"]["role"], rows["G52"]["stage"]), ("chain_stage", 2))
        self.assertEqual((rows["G56"]["role"], rows["G56"]["entered_via"]), ("side", "Graft.Graft"))
        self.assertEqual(lab.target_growers(res, "primary"), ["G57"])
        self.assertEqual(lab.target_growers(res, "main"), ["G57", "G52"])
        self.assertEqual(lab.target_growers(res, ["G56"]), ["G56"])
        with self.assertRaises(LookupError):
            lab.target_growers(res, ["G99"])

    def test_unknown_multi_input_node_reports_where_the_chain_stops(self):
        nodes = mini_cedar()
        nodes["Graft"]["class"] = "PVFutureCombinerSettings"
        res = lab.resolve_export_growers(snapshot_of(nodes), EXPORTS, "Tree_A")
        self.assertIsNone(res["primary"])
        self.assertTrue(all(g["role"] == "side" for g in res["growers"]))
        self.assertTrue(any("Main chain stops at Graft" in d and "Graft" in d and "Skeleton" in d
                            for d in res["diagnostics"]), res["diagnostics"])
        with self.assertRaises(LookupError):
            lab.target_growers(res, "main")

    def test_named_reroute_followed_by_declaration_when_no_edge_is_visible(self):
        nodes = mini_cedar()
        nodes["Use"]["inputs"] = {}
        res = lab.resolve_export_growers(snapshot_of(nodes), EXPORTS, "Tree_A")
        self.assertIn("G_trunk", [g["node"] for g in res["growers"]])
        self.assertEqual(res["primary"], "G_trunk")

    def test_high_cycle_count_does_not_pick_the_primary(self):
        nodes = mini_cedar()
        nodes["G_side"]["grower"]["growth_cycles"] = 500
        res = lab.resolve_export_growers(snapshot_of(nodes), EXPORTS, "Tree_A")
        self.assertEqual(res["primary"], "G_trunk")

    def test_missing_or_duplicate_mesh_is_reported_not_guessed(self):
        snap = snapshot_of(mini_cedar())
        res = lab.resolve_export_growers(snap, EXPORTS, "Tree_Z")
        self.assertFalse(res["ok"])
        self.assertIn("0 Export nodes write", res["diagnostics"][0])
        res = lab.resolve_export_growers(snap, EXPORTS + [dict(EXPORTS[0], node="Tree_X_D_9")], "Tree_A")
        self.assertFalse(res["ok"])

    def test_export_without_growers_gives_a_targeted_diagnostic(self):
        nodes = mini_cedar()
        nodes["Tree_X_D_2"]["inputs"] = {"In": []}
        res = lab.resolve_export_growers(snapshot_of(nodes), EXPORTS, "Tree_A")
        self.assertFalse(res["ok"])
        self.assertIn("No Grower feeds Tree_X_D_2", res["diagnostics"][-1])

    def test_dangling_edge_and_ambiguous_primary(self):
        nodes = mini_cedar()
        nodes["Mesh"]["inputs"]["In"].append(["G_other", "Out"])
        nodes["Mesh"]["inputs"]["In"].append(["Ghost", "Out"])
        res = lab.resolve_export_growers(snapshot_of(nodes), EXPORTS, "Tree_A")
        self.assertIsNone(res["primary"])
        self.assertTrue(any("ambiguous" in w for w in res["warnings"]))
        self.assertTrue(any("Ghost" in d for d in res["diagnostics"]))
        with self.assertRaises(LookupError):
            lab.target_growers(res, "primary")
        self.assertEqual(len(lab.target_growers(res, "upstream")), 4)

    def test_unknown_connected_input_is_flagged_as_possible_override(self):
        nodes = mini_cedar()
        nodes["G_trunk"]["inputs"]["Growth Cycles"] = [["Grav", "Out"]]
        res = lab.resolve_export_growers(snapshot_of(nodes), EXPORTS, "Tree_A")
        row = next(g for g in res["growers"] if g["node"] == "G_trunk")
        self.assertEqual(row["unknown_inputs"], ["Growth Cycles"])
        self.assertTrue(any("RandomSeed is not overridable" in w for w in res["warnings"]))


class WriteTests(unittest.TestCase):
    def pair(self, mode="normal", shared=False):
        source = FakeSettings("src", {"random_seed": 7023, "growth_cycles": 35})
        work = source if shared else FakeSettings("dup", {"random_seed": 7023, "growth_cycles": 35}, mode)
        return work, source

    def test_nested_write_is_read_back_and_source_untouched(self):
        work, source = self.pair()
        rec = lab.write_grower_field(work, "random_seed", 1337, source_settings=source, node="G")
        self.assertTrue(rec["ok"], rec)
        self.assertEqual((rec["original"], rec["requested"], rec["readback"]), (7023, 1337, 1337))
        self.assertEqual((rec["source_before"], rec["source_after"]), (7023, 7023))
        self.assertTrue(rec["source_unchanged"] and rec["other_fields_unchanged"])
        rec = lab.write_grower_field(work, "growth_cycles", 40, source_settings=source)
        self.assertTrue(rec["ok"])

    def test_silently_ignored_write_fails(self):
        work, source = self.pair("ignore")
        rec = lab.write_grower_field(work, "random_seed", 1337, source_settings=source)
        self.assertFalse(rec["ok"])
        self.assertIn("readback 7023 != requested 1337", rec["error"])

    def test_setter_exception_is_recorded(self):
        work, source = self.pair("raise")
        rec = lab.write_grower_field(work, "random_seed", 1337, source_settings=source)
        self.assertFalse(rec["ok"])
        self.assertIn("read-only", rec["error"])

    def test_write_reaching_the_source_fails(self):
        work, source = self.pair(shared=True)
        rec = lab.write_grower_field(work, "random_seed", 1337, source_settings=source)
        self.assertFalse(rec["ok"])
        self.assertFalse(rec["source_unchanged"])

    def test_side_effect_on_other_fields_fails(self):
        work, source = self.pair("clobber")
        rec = lab.write_grower_field(work, "random_seed", 1337, source_settings=source)
        self.assertFalse(rec["ok"])
        self.assertFalse(rec["other_fields_unchanged"])

    def test_writing_the_existing_value_proves_nothing(self):
        work, source = self.pair()
        self.assertFalse(lab.write_grower_field(work, "random_seed", 7023, source_settings=source)["ok"])


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.src = snapshot_of(mini_cedar())
        self.work = "/Game/AIBiome/TreeLab/Work/PVE_CedarLab_A"
        self.dup = snapshot_of(mini_cedar(), self.work)

    def check(self, copy_pkg=None, dup=None):
        return lab.verify_isolation({"package": SOURCE_PKG}, {"package": copy_pkg or self.work}, self.src,
                                    dup or self.dup, ["G_trunk", "G_crown"], self.work)

    def test_isolated_copy_passes(self):
        self.assertTrue(self.check()["ok"])

    def test_failures_are_specific(self):
        self.assertIn("same package", " ".join(self.check(SOURCE_PKG, self.src)["problems"]))
        self.assertIn("unique name", " ".join(self.check(self.work + "_1")["problems"]))
        self.assertIn("outside", " ".join(self.check("/Game/Other/PVE_CedarLab_A")["problems"]))
        shared = copy.deepcopy(self.dup)
        shared["nodes"]["G_trunk"]["settings_path"] = self.src["nodes"]["G_trunk"]["settings_path"]
        self.assertFalse(self.check(dup=shared)["ok"])


class StructureTests(unittest.TestCase):
    def test_reproduction_and_variation_verdicts(self):
        a, b, c = (lab.describe_structure(tree_points(s)) for s in (1337, 2049, 1337))
        mesh = {"vertices": a["points"], "triangles": 2 * a["points"]}
        result, _ = lab.classify_reproduction(lab.compare_structures(a, c), mesh, dict(mesh))
        self.assertEqual(result, "PASS")
        cmp = lab.compare_structures(a, b)
        self.assertEqual(lab.classify_variation(cmp)[0], "PASS", cmp)
        self.assertEqual(lab.classify_variation(lab.compare_structures(a, c))[0], "FAIL")

    def test_vertex_order_and_float_noise_do_not_break_reproduction(self):
        pts = tree_points(7)
        rng = random.Random(1)
        noisy = [(x + rng.uniform(-0.001, 0.001), y, z) for x, y, z in reversed(pts)]
        a, c = lab.describe_structure(pts), lab.describe_structure(noisy)
        mesh = {"vertices": len(pts), "triangles": 1}
        cmp = lab.compare_structures(a, c)
        self.assertGreaterEqual(cmp["coverage"], 0.999)
        self.assertEqual(lab.classify_reproduction(cmp, mesh, mesh)[0], "PASS")

    def test_too_little_geometry_is_inconclusive(self):
        a = lab.describe_structure(tree_points(1)[:50])
        cmp = lab.compare_structures(a, a)
        self.assertEqual(lab.classify_variation(cmp)[0], "INCONCLUSIVE")
        self.assertEqual(lab.classify_reproduction(cmp, {}, {})[0], "INCONCLUSIVE")


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def finish(self, **opts):
        exp, ops, clock, done = run(self.tmp.name, **opts)
        drive(exp, ops, clock)
        return exp, ops, done[0]

    def test_full_run_passes_and_cleans_up(self):
        exp, ops, report = self.finish(parts=[MEGA + "/SM_Needles_Part"])
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        self.assertEqual(report["reproduction"]["result"], "PASS")
        self.assertEqual(report["variation"]["result"], "PASS")
        self.assertEqual(report["protection"]["status"], "WARN")
        self.assertIsNone(ops.handle)
        self.assertEqual(ops.calls.count("unregister"), 1)
        self.assertEqual([c[1] for c in ops.calls if c[0] == "create"],
                         [f"{lab.WORK_FOLDER}/PVE_CedarLab_{x}" for x in "ABC"])
        for c in (c for c in ops.calls if c[0] == "export"):
            self.assertEqual(c[2], "Tree_X_D_2")
            self.assertEqual(c[3]["mesh_type"], "STATIC_MESH")
            self.assertTrue(lab.is_lab_path(c[3]["folder"] + "/x"))
        self.assertTrue(all(lab.is_lab_path(p) for p in ops.saved))
        self.assertEqual(lab.seed_table(ops.snapshot(ops.source)), lab.seed_table(snapshot_of(mini_cedar())))
        writes = report["specimens"][1]["writes"]
        self.assertEqual({w["node"] for w in writes}, {"G_trunk", "G_crown", "G_side"})
        self.assertTrue(all(w["readback"] == 2049 for w in writes))
        saved = Path(self.tmp.name, "AIBiome", "TreeLab", "cedar_ab_test.json")
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["verdict"], "PASS")
        self.assertTrue(saved.with_suffix(".md").exists())
        self.assertIn(("delete", lab.WORK_FOLDER), ops.calls)
        self.assertIn("SM_Needles_Part", " ".join(report["protection"]["warnings"]))
        self.assertTrue(any(k.startswith("B.await_export") for k in report["timings_s"]))
        self.assertTrue(all(c[3]["shape_preservation"] == "VOXELIZE" for c in ops.calls if c[0] == "export"))

    def test_primary_only_run_writes_only_the_chain_root(self):
        plan = lab.plan_cedar_experiment("Tree_A", targets="primary", source=SOURCE_PKG)
        exp, ops, report = self.finish(plan=plan)
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        self.assertEqual(report["targets"], ["G_trunk"])
        self.assertEqual({w["node"] for w in report["specimens"][1]["writes"]}, {"G_trunk"})

    def test_unknown_explicit_target_is_inconclusive_before_any_copy(self):
        plan = lab.plan_cedar_experiment("Tree_A", targets=["G_missing"], source=SOURCE_PKG)
        exp, ops, report = self.finish(plan=plan)
        self.assertEqual(report["verdict"], "INCONCLUSIVE")
        self.assertEqual(report["error"]["kind"], "topology")
        self.assertFalse([c for c in ops.calls if c[0] == "create"])
        self.assertIsNone(ops.handle)

    def test_rejected_write_stops_before_execution(self):
        exp, ops, report = self.finish(write_mode="ignore")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["error"]["kind"], "write")
        self.assertIn("capability_gap", report)
        self.assertFalse([c for c in ops.calls if c[0] == "execute"])
        self.assertIsNone(ops.handle)

    def test_isolation_failure_stops_before_writes(self):
        for opts in ({"rename": True}, {"share_settings": True}):
            exp, ops, report = self.finish(**opts)
            self.assertEqual(report["error"]["kind"], "isolation", opts)
            self.assertNotIn("writes", report["specimens"][0])
            self.assertEqual(ops.source.settings["G_trunk"].values["random_seed"], 7023)

    def test_execution_timeout_cancels_and_releases_the_tick(self):
        exp, ops, clock, done = run(self.tmp.name, exec_ticks=10 ** 9)
        drive(exp, ops, clock, step=60.0, max_ticks=100)
        report = done[0]
        self.assertEqual(report["status"], "timed_out")
        self.assertEqual(report["verdict"], "INCONCLUSIVE")
        self.assertIn(("cancel_execution", f"{lab.WORK_FOLDER}/PVE_CedarLab_A"), ops.calls)
        self.assertIsNone(ops.handle)

    def test_cancel_during_export(self):
        exp, ops, clock, done = run(self.tmp.name, export_ticks=10 ** 9)
        drive(exp, ops, clock, before_tick=lambda: exp.stage == "await_export" and exp.cancel("stop"))
        report = done[0]
        self.assertEqual(report["status"], "cancelled")
        self.assertIn(("cancel_export", f"{lab.WORK_FOLDER}/PVE_CedarLab_A"), ops.calls)
        self.assertIsNone(ops.handle)

    def test_skeletal_result_is_not_silently_accepted(self):
        exp, ops, report = self.finish(mesh_class="SkeletalMesh")
        self.assertEqual(report["error"]["kind"], "mesh_type")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(len([c for c in ops.calls if c[0] == "inspect"]), 1)

    def test_assets_created_outside_the_lab_fail_the_export(self):
        exp, ops, report = self.finish(extra_created=[MEGA + "/M_Leak.M_Leak"])
        self.assertEqual(report["error"]["kind"], "export")
        self.assertIn("outside", report["error"]["message"])
        self.assertNotIn(MEGA + "/M_Leak", ops.saved)

    def test_seed_without_effect_fails_variation(self):
        exp, ops, report = self.finish(seed_ignored=True)
        self.assertEqual(report["variation"]["result"], "FAIL")
        self.assertEqual(report["verdict"], "FAIL")

    def test_protected_package_change_fails(self):
        exp, ops, report = self.finish(dirty_protected=[MEGA + "/Tree_A"])
        self.assertEqual(report["protection"]["status"], "FAIL")
        self.assertEqual(report["verdict"], "FAIL")

    def test_stale_lab_folder_stops_the_run(self):
        exp, ops, report = self.finish(delete_fails=True)
        self.assertEqual(report["error"]["stage"], "prepare")
        self.assertFalse([c for c in ops.calls if c[0] == "create"])

    def test_cleanup_can_delete_work_copies(self):
        plan = lab.plan_cedar_experiment("Tree_A", source=SOURCE_PKG, keep_work=False)
        exp, ops, clock, done = run(self.tmp.name, plan=plan)
        drive(exp, ops, clock)
        self.assertTrue(done[0]["work_deleted"])
        self.assertNotIn(f"{lab.WORK_FOLDER}/PVE_CedarLab_A", ops.saved)

    def test_reentrant_tick_is_ignored(self):
        exp, ops, clock, done = run(self.tmp.name)
        exp._busy = True
        exp.tick(1.0)
        self.assertEqual(exp.stage, "prepare")



class SweepPlanAndCliTests(unittest.TestCase):
    def test_sweep_plan_gives_each_seed_its_own_lab_folders(self):
        plan = lab.plan_seed_sweep([1337, 1338, 2049])
        self.assertEqual(plan, lab.plan_seed_sweep([1337, 1338, 2049]))
        self.assertEqual((plan["mode"], plan["targets"], plan["keep_work"]), ("sweep", "primary", False))
        self.assertEqual([s["label"] for s in plan["specimens"]], ["S1337", "S1338", "S2049"])
        spec = plan["specimens"][0]
        self.assertEqual(spec["mesh_path"], f"{lab.SWEEP_ROOT}/Meshes/S1337/SM_CedarSweep_S1337")
        self.assertEqual(spec["work_path"], f"{lab.SWEEP_ROOT}/Work/S1337/PVE_CedarSweep_S1337")
        for spec in plan["specimens"]:
            self.assertTrue(lab.is_lab_path(spec["work_path"]) and lab.is_lab_path(spec["mesh_path"]))
        # Only the named seeds are cleared; never the A/B/A folders or the whole sweep root.
        self.assertEqual(len(plan["clear_folders"]), 6)
        self.assertTrue(all("/S1337" in f or "/S1338" in f or "/S2049" in f for f in plan["clear_folders"]))
        self.assertNotIn(lab.MESH_FOLDER, plan["clear_folders"])
        self.assertEqual(plan["run_timeout_s"], lab.RUN_TIMEOUT_S)
        self.assertEqual(lab.plan_seed_sweep(range(1, 13))["run_timeout_s"], 12 * lab.SPECIMEN_BUDGET_S)
        self.assertEqual(len(lab.plan_seed_sweep([7])["specimens"]), 1)

    def test_sweep_plan_rejects_bad_seed_lists(self):
        for seeds in ([], [5, 5], list(range(13)), [-1], [lab.UINT32_MAX + 1]):
            with self.assertRaises(ValueError, msg=seeds):
                lab.plan_seed_sweep(seeds)

    def test_aba_plan_still_clears_its_own_folders(self):
        plan = lab.plan_cedar_experiment()
        self.assertEqual(plan["mode"], "aba")
        self.assertEqual(plan["clear_folders"], [lab.WORK_FOLDER, lab.MESH_FOLDER])

    def test_parse_seeds(self):
        self.assertEqual(lab.parse_seeds("1337, 2049"), [1337, 2049])
        self.assertEqual(lab.parse_seeds("1337-1339,9001"), [1337, 1338, 1339, 9001])
        for bad in ("", "12a", "9-3", "1-20"):
            with self.assertRaises(ValueError, msg=bad):
                lab.parse_seeds(bad)

    def test_parse_cli(self):
        self.assertEqual(lab.parse_cli([]), {"action": "aba", "kwargs": {"mesh_name": lab.DEFAULT_MESH,
                                                                         "shape_preservation": "VOXELIZE"}})
        cmd = lab.parse_cli(["--sweep", "1337-1339", "--fast"])
        self.assertEqual((cmd["action"], cmd["seeds"]), ("sweep", [1337, 1338, 1339]))
        self.assertEqual(cmd["kwargs"]["shape_preservation"], "NONE")
        self.assertNotIn("targets", cmd["kwargs"])
        self.assertEqual(lab.parse_cli(["--sweep", "1", "--targets", "main"])["kwargs"]["targets"], "main")
        self.assertEqual(lab.parse_cli(["--sweep", "1", "--targets", "G_a, G_b"])["kwargs"]["targets"], ["G_a", "G_b"])
        self.assertEqual(lab.parse_cli(["--cancel"]), {"action": "cancel"})
        for bad in (["--sweep", "1,1"], ["--keep-work"], ["--bogus"], ["--sweep", "x"]):
            with self.assertRaises(ValueError, msg=bad):
                lab.parse_cli(bad)

    def test_summarize_sweep_and_verdict(self):
        def pair(a, b, result, coverage):
            return {"seeds": [a, b], "result": result, "metrics": {"coverage": coverage}}
        pairs = [pair(1337, 1338, "INCONCLUSIVE", 0.9), pair(1337, 2049, "PASS", 0.46), pair(1338, 2049, "PASS", 0.5)]
        summary = lab.summarize_sweep(pairs)
        self.assertEqual((summary["distinct"], summary["in_between"], summary["near_identical"]), (2, 1, []))
        self.assertEqual(summary["closest"]["seeds"], [1337, 1338])
        self.assertEqual(summary["adjacent"], [{"seeds": [1337, 1338], "result": "INCONCLUSIVE", "coverage": 0.9}])
        report = {"plan": {"mode": "sweep"}, "sweep": {"pairs": pairs}, "protection": {"status": "PASS"}}
        self.assertEqual(lab.overall_verdict(report), "INCONCLUSIVE")
        pairs[0]["result"] = "PASS"
        self.assertEqual(lab.overall_verdict(report), "PASS")
        pairs[1]["result"] = "FAIL"
        self.assertEqual(lab.overall_verdict(report), "FAIL")
        self.assertEqual(lab.summarize_sweep([])["closest"], None)


class SweepRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def finish(self, seeds, plan_kw=None, **opts):
        plan = lab.plan_seed_sweep(seeds, "Tree_A", source=SOURCE_PKG, **(plan_kw or {}))
        exp, ops, clock, done = run(self.tmp.name, plan=plan, **opts)
        drive(exp, ops, clock, max_ticks=2000)
        return exp, ops, done[0]

    def test_sweep_compares_every_pair_and_touches_only_its_seeds(self):
        exp, ops, report = self.finish([1337, 1338, 2049])
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        self.assertEqual(report["phase"], "4H.1c")
        self.assertEqual(report["targets"], ["G_trunk"])
        self.assertEqual([r["seeds"] for r in report["sweep"]["pairs"]], [[1337, 1338], [1337, 2049], [1338, 2049]])
        self.assertEqual(report["sweep"]["distinct"], 3)
        self.assertEqual(report["sweep"]["adjacent"][0]["seeds"], [1337, 1338])
        deleted = [c[1] for c in ops.calls if c[0] == "delete"]
        self.assertNotIn(lab.WORK_FOLDER, deleted)
        self.assertNotIn(lab.MESH_FOLDER, deleted)
        self.assertTrue(all(lab.is_lab_path(f) and f.startswith(lab.SWEEP_ROOT) for f in deleted))
        self.assertEqual([c[1] for c in ops.calls if c[0] == "create"],
                         [f"{lab.SWEEP_ROOT}/Work/S{s}/PVE_CedarSweep_S{s}" for s in (1337, 1338, 2049)])
        self.assertTrue(report["work_deleted"])
        self.assertFalse([p for p in ops.saved if "/Work/" in p])
        self.assertIsNone(ops.handle)
        saved = Path(self.tmp.name, "AIBiome", "TreeLab", "cedar_sweep_test.json")
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["verdict"], "PASS")
        md = saved.with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn("Cedar seed sweep", md)
        self.assertIn("| tree | S1337 | S1338 | S2049 |", md)
        self.assertNotIn("reproduction", report)

    def test_fast_sweep_warns_that_meshes_are_measurement_only(self):
        exp, ops, report = self.finish([1, 2], plan_kw={"shape_preservation": "NONE"})
        self.assertIn(lab.FAST_WARNING, report["warnings"])
        self.assertTrue(all(c[3]["shape_preservation"] == "NONE" for c in ops.calls if c[0] == "export"))

    def test_seeds_without_effect_fail_as_near_identical(self):
        exp, ops, report = self.finish([1, 2, 3], seed_ignored=True)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(len(report["sweep"]["near_identical"]), 3)

    def test_single_seed_re_export(self):
        exp, ops, report = self.finish([4096])
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        self.assertEqual(report["sweep"]["pairs"], [])
        self.assertNotIn(lab.FAST_WARNING, report["warnings"])

    def test_sweep_accepts_the_graphs_own_seed_as_a_baseline(self):
        """Regression for sweep 20261223T004051: seed 7023 (the source's own) stopped the whole sweep."""
        exp, ops, report = self.finish([1337, 7023, 2049])
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        row = next(r for r in report["specimens"] if r["seed"] == 7023)
        self.assertEqual([(w["baseline"], w["ok"]) for w in row["writes"]], [(True, True)])
        self.assertEqual(len(report["sweep"]["pairs"]), 3)
        self.assertNotIn("capability_gap", report)

    def test_aba_with_the_graphs_own_seed_is_a_plan_error_not_a_capability_gap(self):
        plan = lab.plan_cedar_experiment("Tree_A", specimens=(("A", 7023), ("B", 2049), ("C", 7023)), source=SOURCE_PKG)
        exp, ops, clock, done = run(self.tmp.name, plan=plan)
        drive(exp, ops, clock)
        self.assertEqual(done[0]["error"]["kind"], "plan")
        self.assertNotIn("capability_gap", done[0])

    def test_sweep_keep_work_saves_working_graphs(self):
        exp, ops, report = self.finish([1, 2], plan_kw={"keep_work": True})
        self.assertNotIn("work_deleted", report)
        self.assertIn(f"{lab.SWEEP_ROOT}/Work/S1/PVE_CedarSweep_S1", ops.saved)



class NestedWriteTests(unittest.TestCase):
    def pair(self, mode="normal"):
        values = {"random_seed": 7023, "growth_cycles": 35, "phyllotaxy": {"axil_angle": 35.0, "flatten": 0.0}}
        return FakeSettings("dup", copy.deepcopy(values), mode), FakeSettings("src", copy.deepcopy(values))

    def test_nested_float_write_is_assigned_back_and_proven(self):
        work, source = self.pair()
        rec = lab.write_grower_field(work, "phyllotaxy.axil_angle", 21.0, source_settings=source, node="G")
        self.assertTrue(rec["ok"], rec)
        self.assertEqual((rec["original"], rec["requested"], rec["readback"]), (35.0, 21.0, 21.0))
        self.assertTrue(rec["source_unchanged"] and rec["other_fields_unchanged"])
        self.assertEqual(lab.read_grower_value(work, "phyllotaxy.axil_angle"), 21.0)
        self.assertEqual(lab.read_grower_value(source, "phyllotaxy.axil_angle"), 35.0)

    def test_integer_fields_round_and_side_effects_fail(self):
        work, source = self.pair()
        self.assertEqual(lab.write_grower_field(work, "growth_cycles", 44.6, source_settings=source)["requested"], 45)
        work, source = self.pair("clobber")
        rec = lab.write_grower_field(work, "phyllotaxy.axil_angle", 21.0, source_settings=source)
        self.assertFalse(rec["ok"])
        self.assertFalse(rec["other_fields_unchanged"])

    def test_missing_field_is_a_read_error(self):
        work, source = self.pair()
        rec = lab.write_grower_field(work, "phyllotaxy.no_such_field", 1.0, source_settings=source)
        self.assertFalse(rec["ok"])
        self.assertIn("read before write", rec["error"])

    def test_style_targets_scale_clamp_and_skip_no_ops(self):
        changed, unchanged = lab.style_targets(
            {"growth_cycles": 0.6, "phyllotaxy.axil_angle": 1.4, "gravity_params.gravitational_force": 1.8},
            {"growth_cycles": 75, "phyllotaxy.axil_angle": 80.0, "gravity_params.gravitational_force": 9.8})
        self.assertEqual(changed, {"growth_cycles": 45, "phyllotaxy.axil_angle": 90.0,
                                   "gravity_params.gravitational_force": 17.64})
        self.assertEqual(unchanged, [])
        changed, unchanged = lab.style_targets({"growth_cycles": 0.6}, {"growth_cycles": 1})
        self.assertEqual((changed, unchanged), ({}, ["growth_cycles"]))
        self.assertIsInstance(lab.style_targets({"growth_cycles": 1.25}, {"growth_cycles": 75})[0]["growth_cycles"], int)


class StylePlanAndCliTests(unittest.TestCase):
    def test_styles_multiply_seeds_and_label_deterministically(self):
        plan = lab.plan_seed_sweep([2049, 3001], styles=["base", "young", "old"])
        self.assertEqual([s["label"] for s in plan["specimens"]],
                         ["S2049", "S2049Young", "S2049Old", "S3001", "S3001Young", "S3001Old"])
        young = plan["specimens"][1]
        self.assertEqual(young["style_fields"], lab.STYLES["young"])
        self.assertTrue(lab.is_lab_path(young["mesh_path"]))
        for bad in (["tall"], ["base", "base"]):
            with self.assertRaises(ValueError, msg=bad):
                lab.plan_seed_sweep([1], styles=bad)
        with self.assertRaises(ValueError):
            lab.plan_seed_sweep(range(1, 5), styles=["base", "young", "old", "droopy"])  # 16 trees

    def test_every_style_field_has_limits(self):
        for style, fields in lab.STYLES.items():
            for path in fields:
                self.assertIn(path, lab.FIELD_LIMITS, (style, path))

    def test_cli_styles_skeletal_promote(self):
        cmd = lab.parse_cli(["--sweep", "2049", "--styles", "Base, young", "--skeletal", "--fast"])
        self.assertEqual(cmd["kwargs"]["styles"], ["base", "young"])
        self.assertEqual(cmd["kwargs"]["mesh_type"], "SKELETAL_MESH")
        self.assertEqual(lab.parse_cli(["--skeletal"])["kwargs"]["mesh_type"], "SKELETAL_MESH")
        self.assertEqual(lab.parse_cli(["--promote", "S2049, S3001Young"]),
                         {"action": "promote", "labels": ["S2049", "S3001Young"]})
        self.assertEqual(lab.parse_cli(["--unpromote", "all"]), {"action": "unpromote", "labels": "all"})
        self.assertEqual(lab.parse_cli(["--unpromote", "S2049"]), {"action": "unpromote", "labels": ["S2049"]})
        for bad in (["--styles", "young"], ["--promote", "A"], ["--promote", "S1", "--sweep", "1"],
                    ["--promote", "S1", "--cancel"], ["--sweep", "1", "--styles", "giant"]):
            with self.assertRaises(ValueError, msg=bad):
                lab.parse_cli(bad)


class PromotionTests(unittest.TestCase):
    def test_promotion_plan_is_deterministic_and_lands_in_baked_trees(self):
        plan = lab.plan_promotion(["S2049", "S3001Young"])
        self.assertEqual(plan[0], {"label": "S2049", "src": f"{lab.SWEEP_ROOT}/Meshes/S2049/SM_CedarSweep_S2049",
                                   "dst": "/Game/AIBiome/BakedTrees/SM_Himalayan_Cedar_01_Lab_S2049"})
        self.assertTrue(all(lab.is_lab_path(item["src"]) for item in plan))
        self.assertTrue(all(lab.is_promoted_lab_asset(item["dst"]) for item in plan))
        for bad in ([], ["A"], ["S1", "S1"], ["S1/../x"]):
            with self.assertRaises(ValueError, msg=bad):
                lab.plan_promotion(bad)

    def test_only_tagged_baked_trees_count_as_promoted(self):
        self.assertFalse(lab.is_promoted_lab_asset("/Game/AIBiome/BakedTrees/SM_Himalayan_Cedar_01"))
        self.assertFalse(lab.is_promoted_lab_asset("/Game/AIBiome/BakedTrees/Sub/SM_X_Lab_S1"))
        self.assertFalse(lab.is_promoted_lab_asset("/Game/Elsewhere/SM_X_Lab_S1"))

    def test_only_voxelized_static_meshes_are_promotable(self):
        good = {"class": "StaticMesh", "nanite": {"shape_preservation": "<NaniteShapePreservation.VOXELIZE: 2>"}}
        self.assertEqual(lab.check_promotable(good), [])
        fast = {"class": "StaticMesh", "nanite": {"shape_preservation": "<NaniteShapePreservation.NONE: 0>"}}
        self.assertIn("--fast", lab.check_promotable(fast)[0])
        skel = {"class": "SkeletalMesh", "nanite": good["nanite"]}
        self.assertIn("--skeletal", lab.check_promotable(skel)[0])

    def test_manifest_add_and_remove(self):
        m = lab.update_manifest({}, [{"dst": "/Game/AIBiome/BakedTrees/SM_X_Lab_S2", "label": "S2"}])
        m = lab.update_manifest(m, [{"dst": "/Game/AIBiome/BakedTrees/SM_X_Lab_S1", "label": "S1"}])
        self.assertEqual(list(m["promoted"]), ["/Game/AIBiome/BakedTrees/SM_X_Lab_S1", "/Game/AIBiome/BakedTrees/SM_X_Lab_S2"])
        m = lab.update_manifest(m, removed=["/Game/AIBiome/BakedTrees/SM_X_Lab_S1"])
        self.assertEqual(m["promoted"], {"/Game/AIBiome/BakedTrees/SM_X_Lab_S2": {"label": "S2"}})

    def test_promoted_names_are_scattered_as_conifer_pve_trees(self):
        root = Path(__file__).resolve().parents[1] / "ai_biome_composer" / "export"
        mods = {}
        for name in ("ue5_biome_assets", "ue5_asset_catalog"):
            spec = importlib.util.spec_from_file_location(f"tree_lab_test_{name}", root / f"{name}.py")
            mods[name] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mods[name])
        dst = lab.plan_promotion(["S3001Young"])[0]["dst"]
        self.assertTrue(mods["ue5_biome_assets"].is_conifer(dst))
        self.assertTrue(mods["ue5_biome_assets"].is_procedural_tree(dst))
        self.assertEqual(mods["ue5_asset_catalog"].classify_asset_slot(dst, "StaticMesh"), "trees")


class StyleAndSkeletalRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def finish(self, seeds, plan_kw=None, **opts):
        plan = lab.plan_seed_sweep(seeds, "Tree_A", source=SOURCE_PKG, **(plan_kw or {}))
        exp, ops, clock, done = run(self.tmp.name, plan=plan, **opts)
        drive(exp, ops, clock, max_ticks=3000)
        return exp, ops, done[0]

    def test_style_sweep_writes_and_proves_growth_fields(self):
        exp, ops, report = self.finish([1, 2], plan_kw={"styles": ["base", "young"]})
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        young = next(r for r in report["specimens"] if r["label"] == "S1Young")
        fields = {w["field"]: w for w in young["writes"]}
        self.assertEqual(set(fields), {"random_seed", "growth_cycles", "trunk_growth.plant_target_length"})
        self.assertEqual((fields["growth_cycles"]["original"], fields["growth_cycles"]["readback"]), (75, 45))
        self.assertAlmostEqual(fields["trunk_growth.plant_target_length"]["readback"], 7.2)
        self.assertTrue(all(w["ok"] and w["source_unchanged"] for w in young["writes"]))
        self.assertTrue(young["verified"]["ok"])
        effects = report["sweep"]["style_effects"]
        self.assertEqual([e["pair"] for e in effects], [["S1", "S1Young"], ["S2", "S2Young"]])
        self.assertEqual(ops.source.settings["G_trunk"].values["growth_cycles"], 75)
        md = Path(self.tmp.name, "AIBiome", "TreeLab", "cedar_sweep_test.md").read_text(encoding="utf-8")
        self.assertIn("Style change S1 -> S1Young", md)
        self.assertIn("style young", md)

    def test_style_on_one_cycle_growers_is_recorded_as_unchanged(self):
        """Like the cedar's Grower_52/_56: 1 cycle x 0.6 still rounds to 1, so it is skipped, not 'unproven'."""
        exp, ops, report = self.finish([5], plan_kw={"styles": ["young"], "targets": "upstream"},
                                       grower_cycles={"G_side": 1})
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        row = report["specimens"][0]
        self.assertEqual(row["style_unchanged"], {"G_trunk": [], "G_crown": [], "G_side": ["growth_cycles"]})
        side = {w["field"] for w in row["writes"] if w["node"] == "G_side"}
        self.assertEqual(side, {"random_seed", "trunk_growth.plant_target_length"})

    def test_skeletal_sweep_reads_back_and_checks_wind(self):
        exp, ops, report = self.finish([1, 2], plan_kw={"mesh_type": "SKELETAL_MESH"}, mesh_class="SkeletalMesh")
        self.assertEqual(report["verdict"], "PASS", report.get("error"))
        self.assertTrue(all(c[3]["mesh_type"] == "SKELETAL_MESH" for c in ops.calls if c[0] == "export"))
        self.assertEqual([r["label"] for r in report["specimens"]], ["S1Skel", "S2Skel"])
        self.assertFalse([w for w in report["warnings"] if "Dynamic Wind" in w])
        md = Path(self.tmp.name, "AIBiome", "TreeLab", "cedar_sweep_test.md").read_text(encoding="utf-8")
        self.assertIn("wind yes", md)

    def test_skeletal_without_wind_is_flagged(self):
        exp, ops, report = self.finish([1], plan_kw={"mesh_type": "SKELETAL_MESH"}, mesh_class="SkeletalMesh", wind=False)
        self.assertTrue(any(lab.WIND_MISSING in w for w in report["warnings"]))


if __name__ == "__main__":
    unittest.main()

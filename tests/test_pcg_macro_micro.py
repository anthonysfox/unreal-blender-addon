"""Unit tests for 1 km+ PCG Macro/Micro split, Lumen DF guards, and runtime viewport generation."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_module(rel_path: str, mod_name: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


scatter = _load_module("ai_biome_composer/export/ue5_pcg_scatter.py", "aibiome_test_pcg_scatter_mm")
wp = _load_module("ai_biome_composer/export/ue5_world_partition.py", "aibiome_test_wp_mm")


class _FakeEnum:
    def __init__(self, **values):
        for k, v in values.items():
            setattr(self, k, v)


class _FakeRadii:
    def __init__(self):
        self.props = {}

    def set_editor_property(self, name, value):
        self.props[name] = value


class _FakeComp:
    def __init__(self, partitioned=False, fail_props=()):
        self.props = {"is_component_partitioned": partitioned, "generation_radii": _FakeRadii()}
        self.fail_props = set(fail_props)
        self.graph = None
        self.cleaned = 0

    def get_editor_property(self, name):
        return self.props.get(name)

    def set_editor_property(self, name, value):
        if name in self.fail_props:
            raise RuntimeError(f"unsupported prop: {name}")
        self.props[name] = value

    def cleanup(self, _flag):
        self.cleaned += 1

    def get_graph(self):
        return self.graph

    def set_graph(self, g):
        self.graph = g


class _FakeGraph:
    def __init__(self):
        self.props = {}

    def set_editor_property(self, name, value):
        self.props[name] = value


class _FakeActor:
    def __init__(self, label, tags=(), class_name="Actor", fail_props=(), comp=None):
        self._label = label
        self.tags = list(tags)
        self._class_name = class_name
        self.props = {}
        self.fail_props = set(fail_props)
        self._comp = comp
        self.location = None
        self.scale = None
        self.folder = None

    def get_actor_label(self):
        return self._label

    def set_actor_label(self, label):
        self._label = label

    def set_folder_path(self, folder):
        self.folder = folder

    def set_actor_location(self, loc, _sweep=False, _teleport=False):
        self.location = loc

    def set_actor_scale3d(self, scale):
        self.scale = scale

    def get_editor_property(self, name):
        if name == "pcg_component":
            return self._comp
        return self.props.get(name)

    def set_editor_property(self, name, value):
        if name in self.fail_props:
            raise RuntimeError(f"unsupported prop: {name}")
        self.props[name] = value
        if name == "tags":
            self.tags = list(value)


class _FakeActorSub:
    def __init__(self, actors):
        self.actors = list(actors)

    def get_all_level_actors(self):
        return list(self.actors)

    def spawn_actor_from_class(self, cls, loc):
        actor = _FakeActor("spawned", comp=_FakeComp())
        actor._spawn_cls = cls
        actor.location = loc
        self.actors.append(actor)
        return actor


class _FakeUnreal:
    def __init__(self, actors, *, has_grid64=True):
        self.EditorActorSubsystem = object
        self._actor_sub = _FakeActorSub(actors)
        self.PCGVolume = _FakeActor
        self.PCGWorldActor = type("PCGWorldActor", (), {})
        grid_vals = {"GRID128": "GRID128", "GRID256": "GRID256"}
        if has_grid64:
            grid_vals["GRID64"] = "GRID64"
        self.PCGHiGenGrid = _FakeEnum(**grid_vals)
        self.PCGComponentGenerationTrigger = _FakeEnum(
            GENERATE_ON_LOAD="GENERATE_ON_LOAD",
            GENERATE_AT_RUNTIME="GENERATE_AT_RUNTIME",
        )
        self.Vector = lambda x, y, z: (x, y, z)
        self.Name = lambda s: s

    def get_editor_subsystem(self, _cls):
        return self._actor_sub


class TestPCGMacroMicro(unittest.TestCase):
    def test_quality_level_radii_for_runtime_grids(self):
        comp = _FakeComp()
        radii = comp.props["generation_radii"]
        radii.radius6400 = _FakeRadii()
        radii.radius12800 = _FakeRadii()
        radii.get_editor_property = lambda name: getattr(radii, name)
        scatter._configure_runtime_generation_radius(comp, 14000)
        self.assertTrue(comp.props["override_generation_radii"])
        for name in ("radius6400", "radius12800"):
            self.assertEqual(radii.props[name].props["default"], 14000)

    def test_extent_threshold_single_tile_vs_1km(self):
        self.assertFalse(scatter.is_partitioned_extent(9000.0, 9000.0))
        self.assertFalse(scatter.is_partitioned_extent(14999.0, 14999.0))
        self.assertTrue(scatter.is_partitioned_extent(15000.0, 10000.0))
        self.assertTrue(scatter.is_partitioned_extent(50000.0, 50000.0))

    def test_split_macro_micro_slots(self):
        slots = {
            "TreeMeshes": {"entries": [("/Game/Trees/Spruce", 60)]},
            "CliffMeshes": {"entries": [("/Game/Rocks/Cliff", 60)]},
            "BoulderMeshes": {"entries": [("/Game/Rocks/Boulder", 60)]},
            "GrassMeshes": {"entries": [("/Game/Plants/Grass", 60)]},
            "FernMeshes": {"entries": [("/Game/Plants/Fern", 60)]},
            "ShrubMeshes": {"entries": [("/Game/Plants/Shrub", 60)]},
            "PebbleMeshes": {"entries": [("/Game/Rocks/Pebble", 60)]},
            "DebrisMeshes": {"entries": [("/Game/Rocks/Debris", 60)]},
            "DeadwoodMeshes": {"entries": [("/Game/Trees/Log", 60)]},
        }
        macro, micro = scatter.split_macro_micro_slots(slots)
        self.assertEqual(set(macro.keys()), {"TreeMeshes", "CliffMeshes", "BoulderMeshes"})
        self.assertEqual(
            set(micro.keys()),
            {"GrassMeshes", "FernMeshes", "ShrubMeshes", "PebbleMeshes", "DebrisMeshes", "DeadwoodMeshes"},
        )
        for slot in macro:
            self.assertFalse(scatter.is_micro_slot(slot))
        for slot in micro:
            self.assertTrue(scatter.is_micro_slot(slot))

    def test_ground_detail_naming(self):
        self.assertEqual(scatter.ground_detail_graph_name("alpine_valley"), "PCG_alpine_valley_GroundDetail")
        self.assertEqual(scatter.ground_detail_volume_label("alpine_valley"), "AI_Biome_alpine_valley_PCG_GroundDetail")

    def test_scatter_plan_single_tile_unchanged_and_micro_df_disabled(self):
        slots = {
            "TreeMeshes": {"entries": [("/Game/Trees/Spruce", 60)]},
            "GrassMeshes": {"entries": [("/Game/Plants/Grass", 60)]},
        }
        single_plan = scatter.scatter_plan(
            "demo", slots, water_z_cm=None, path_mask=None, projection=None, z_range_cm=(0.0, 1000.0)
        )
        self.assertTrue(single_plan["graph"].endswith("/PCG_demo_Scatter"))
        self.assertFalse(single_plan["partitioned"])
        macro = scatter.scatter_plan(
            "demo", slots, water_z_cm=None, path_mask=None, projection=None,
            z_range_cm=(0.0, 1000.0), partitioned=True,
        )
        self.assertTrue(macro["partitioned"])
        self.assertNotEqual(macro["signature"], single_plan["signature"])
        by_slot = {}
        for br in single_plan["branches"]:
            by_slot.setdefault(br["slot"], []).append(br)
        self.assertTrue(all(br["affect_distance_field"] for br in by_slot["TreeMeshes"]))
        self.assertTrue(all(not br["affect_distance_field"] for br in by_slot["GrassMeshes"]))

        micro_plan = scatter.scatter_plan(
            "demo",
            {"GrassMeshes": slots["GrassMeshes"], "PebbleMeshes": {"entries": [("/Game/Rocks/Pebble", 60)]}},
            water_z_cm=None,
            path_mask=None,
            projection=None,
            z_range_cm=(0.0, 1000.0),
            graph_name_override=scatter.ground_detail_graph_name("demo"),
            micro_only=True,
        )
        self.assertTrue(micro_plan["graph"].endswith("/PCG_demo_GroundDetail"))
        self.assertTrue(micro_plan["partitioned"])
        for br in micro_plan["branches"]:
            self.assertFalse(br["affect_distance_field"])
            self.assertGreater(br["cull_distance"][1], 0)

    def test_enable_editor_viewport_generation_source_and_guards(self):
        class PCGWorldActor(_FakeActor):
            pass

        world_actor = PCGWorldActor("PCGWorldActor")
        fake_u = _FakeUnreal([world_actor])
        fake_u.PCGWorldActor = PCGWorldActor
        self.assertTrue(scatter.enable_editor_viewport_generation_source(fake_u))
        self.assertTrue(world_actor.props.get("b_treat_editor_viewport_as_generation_source"))

        # Property failure must not raise
        bad_actor = PCGWorldActor(
            "PCGWorldActor",
            fail_props=("b_treat_editor_viewport_as_generation_source", "treat_editor_viewport_as_generation_source"),
        )
        fake_u_bad = _FakeUnreal([bad_actor])
        fake_u_bad.PCGWorldActor = PCGWorldActor
        self.assertFalse(scatter.enable_editor_viewport_generation_source(fake_u_bad))

    def test_ensure_volume_excludes_ground_detail_and_uses_grid256(self):
        tag = "AIBiome:demo"
        gd = _FakeActor("AI_Biome_demo_PCG_GroundDetail", tags=[tag], comp=_FakeComp(partitioned=True))
        vd = _FakeActor("AI_Biome_demo_PCG_ValleyDetail", tags=[tag], comp=_FakeComp(partitioned=True))
        fake_u = _FakeUnreal([gd, vd])
        graph = _FakeGraph()
        plan = {"slug": "demo", "tag": tag}
        vol = scatter.ensure_volume(fake_u, plan, graph, ((0.0, 0.0, 0.0), (50000.0, 50000.0, 5000.0)))
        self.assertEqual(vol.get_actor_label(), "AI_Biome_demo_PCG_Scatter")
        self.assertNotEqual(vol, gd)
        self.assertNotEqual(vol, vd)
        self.assertEqual(graph.props.get("hi_gen_grid_size"), "GRID256")
        self.assertEqual(vol._comp.props.get("generation_trigger"), "GENERATE_ON_LOAD")

    def test_ensure_ground_detail_volume_runtime_and_grid64_fallback(self):
        class PCGWorldActor(_FakeActor):
            pass

        wa = PCGWorldActor("PCGWorldActor")
        fake_u = _FakeUnreal([wa], has_grid64=True)
        fake_u.PCGWorldActor = PCGWorldActor
        graph = _FakeGraph()
        plan = {"slug": "demo", "tag": "AIBiome:demo"}
        vol = scatter.ensure_ground_detail_volume(
            fake_u, plan, graph, ((0.0, 0.0, 0.0), (50000.0, 50000.0, 5000.0)), radius_cm=14000.0
        )
        self.assertEqual(vol.get_actor_label(), "AI_Biome_demo_PCG_GroundDetail")
        self.assertEqual(graph.props.get("hi_gen_grid_size"), "GRID64")
        self.assertEqual(vol._comp.props.get("generation_trigger"), "GENERATE_AT_RUNTIME")
        self.assertTrue(vol._comp.props.get("is_component_partitioned"))
        self.assertEqual(vol._comp.props["generation_radii"].props.get("generation_radius"), 14000.0)
        self.assertTrue(wa.props.get("b_treat_editor_viewport_as_generation_source"))

        # Fallback to GRID128 when GRID64 is unavailable
        wa2 = PCGWorldActor("PCGWorldActor")
        fake_u_fb = _FakeUnreal([wa2], has_grid64=False)
        fake_u_fb.PCGWorldActor = PCGWorldActor
        graph_fb = _FakeGraph()
        scatter.ensure_ground_detail_volume(
            fake_u_fb, plan, graph_fb, ((0.0, 0.0, 0.0), (50000.0, 50000.0, 5000.0))
        )
        self.assertEqual(graph_fb.props.get("hi_gen_grid_size"), "GRID128")

    def test_configure_runtime_pcg_sets_radius_and_viewport_source(self):
        class PCGWorldActor(_FakeActor):
            pass

        wa = PCGWorldActor("PCGWorldActor")
        fake_u = _FakeUnreal([wa], has_grid64=False)
        fake_u.PCGWorldActor = PCGWorldActor
        vol = _FakeActor("vol", comp=_FakeComp(partitioned=False))
        graph = _FakeGraph()
        ok = wp.configure_runtime_pcg(
            fake_u, vol, graph, {"world_partition": True, "pcg_grid": "GRID64", "pcg_radius_cm": 13500.0}
        )
        self.assertTrue(ok)
        self.assertEqual(graph.props.get("hi_gen_grid_size"), "GRID128")
        self.assertEqual(vol._comp.props.get("generation_trigger"), "GENERATE_AT_RUNTIME")
        self.assertEqual(vol._comp.props["generation_radii"].props.get("generation_radius"), 13500.0)
        self.assertTrue(wa.props.get("b_treat_editor_viewport_as_generation_source"))


if __name__ == "__main__":
    unittest.main()

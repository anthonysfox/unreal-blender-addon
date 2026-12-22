"""Trace the actual expression graphs without the editor or third-party packages."""
import importlib
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from tests.test_reference_validation import report, worst

pkg = ModuleType("surface_test_package")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[pkg.__name__] = pkg
v = importlib.import_module(pkg.__name__ + ".export.ue5_reference_validation")
ground = importlib.import_module(pkg.__name__ + ".export.ue5_landscape_material")
rock = importlib.import_module(pkg.__name__ + ".export.ue5_rock_material")
rules = v.reference.REFERENCE_SURFACE
r = v.reports


class Expression:
    def __init__(self, kind):
        self.kind, self.props, self.inputs = kind, {}, {}

    def set_editor_property(self, key, value):
        self.props[key] = value

    def nodes(self):
        seen, todo = set(), [self]
        while todo:
            node = todo.pop()
            if node not in seen:
                seen.add(node)
                todo.extend(src for src, _ in node.inputs.values())
        return seen

    def params(self):
        return {n.props["parameter_name"] for n in self.nodes() if "parameter_name" in n.props}


def graph(reference, stone=False):
    ue = Mock()
    ue.LinearColor.side_effect = lambda *rgba: rgba
    mel = ue.MaterialEditingLibrary
    ue.EditorAssetLibrary.does_asset_exist.return_value = False
    outputs, nodes = {}, []

    def create(_mat, kind, *_position):
        nodes.append(Expression(kind._mock_name))
        return nodes[-1]

    def connect(src, channel, target, key):
        target.inputs[key] = (src, channel)
        return True

    def output(src, _channel, key):
        outputs[key._mock_name] = src
        return True

    mel.create_material_expression.side_effect = create
    mel.connect_material_expressions.side_effect = connect
    mel.connect_material_property.side_effect = output
    defaults = {slot: object() for slot in ground.DEFAULT_TEXTURES}
    if stone:
        with patch.object(ground, "ensure_default_textures", return_value=defaults):
            rock._build_graph(ue, ground, object(), object(), reference=reference)
    else:
        ground._build_ground(ue, object(), defaults, rules if reference else None)
    return outputs, nodes


class Materials(unittest.TestCase):
    def test_surface_v2_uses_distant_turf_and_darker_humus(self):
        self.assertEqual((ground.REFERENCE_GROUND_VERSION, rock.REFERENCE_ROCK_VERSION), ("3", "3"))
        self.assertEqual([rules[k] for k in ("EcologyStrength", "HumusStrength", "DampPatchStrength")],
                         [0.95, 0.88, 0.78])
        revised, _ = graph(True)
        color = revised["MP_BASE_COLOR"].nodes()
        for rgb in (ground.MEADOW_TURF, ground.WOODLAND_MOSS):
            self.assertIn((*rgb, 0.0), {n.props.get("constant") for n in color})
            self.assertGreater(rgb[1], rgb[0])
            self.assertGreater(rgb[0], rgb[2])
        self.assertTrue(all(a < b for a, b in zip(ground.WOODLAND_MOSS, ground.MEADOW_TURF)))
        ramps = [n for n in color if n.kind == "MaterialExpressionLinearInterpolate"
                 and n.inputs["A"][0].props.get("r") == .42 and n.inputs["B"][0].props.get("r") == .84]
        self.assertEqual(len(ramps), 1)
        self.assertIn("MaterialExpressionPixelDepth", {n.kind for n in ramps[0].inputs["Alpha"][0].nodes()})
        self.assertIn(.18, {n.props.get("r") for n in revised["MP_ROUGHNESS"].nodes()})

    def test_ground_signals_reach_outputs_without_extra_noise(self):
        base, old = graph(False)
        revised, new = graph(True)
        params = revised["MP_BASE_COLOR"].params()
        self.assertTrue(set(rules) <= params)
        self.assertFalse(set(rules) & base["MP_BASE_COLOR"].params())
        for output in ("MP_ROUGHNESS", "MP_BASE_COLOR"):
            self.assertTrue({"Mask_Moisture", "Mask_Flow", "Mask_Clearing", "Mask_Curvature",
                             "DampPatchStrength", "EcologyStrength"} <= revised[output].params())
        self.assertIn("LeafAccumulationStrength", revised["MP_NORMAL"].params())
        self.assertIn("GroundB_BaseColor", params)
        self.assertEqual(sum(n.kind == "MaterialExpressionNoise" for n in old),
                         sum(n.kind == "MaterialExpressionNoise" for n in new))
        self.assertEqual(sum(n.props.get("parameter_name") == "Mask_Moisture" for n in new), 1)
        self.assertEqual({n.props["parameter_name"]: n.props["default_value"] for n in new
                          if n.props.get("parameter_name") in rules}, rules)

    def test_scan_weathering_is_separate_from_contact(self):
        base, _ = graph(False, True)
        revised, _ = graph(True, True)
        normal = revised["MP_NORMAL"]
        self.assertIn((*rock.MOSS_TINT, 0.0), {n.props.get("constant") for n in revised["MP_BASE_COLOR"].nodes()})
        self.assertIn(.17, {n.props.get("r") for n in revised["MP_ROUGHNESS"].nodes()})
        self.assertNotIn((*rock.MOSS_TINT, 0.0), {n.props.get("constant") for n in normal.nodes()})
        self.assertEqual(base["MP_NORMAL"].params(), normal.params())
        self.assertTrue({"GroundHeight", "BlendHeight", "Rock_Normal"} <= normal.params())
        self.assertTrue({0.30, 2.5, 0.92} <= {n.props.get("r") for n in normal.nodes()})
        self.assertTrue(any(n.kind == "MaterialExpressionVertexNormalWS" for n in normal.nodes()))
        self.assertTrue(any(n.kind == "MaterialExpressionNoise" and n.props["scale"] == 0.03
                            for n in normal.nodes()))
        for name in ("ShadeDirection", "Mask_Moisture"):
            self.assertNotIn(name, normal.params())
            self.assertIn(name, revised["MP_BASE_COLOR"].params())
            self.assertIn(name, revised["MP_ROUGHNESS"].params())

    def test_only_variant_assets_are_rebuilt(self):
        self.assertEqual((ground.GROUND_MATERIAL_NAME, ground.GROUND_BUILD_VERSION), ("M_AIBiome_Ground", "5"))
        self.assertEqual((rock.MATERIAL_NAME, rock.GRAPH_VERSION), ("M_AIBiome_GroundedRock", "6"))
        ue = Mock()
        eal, mel = ue.EditorAssetLibrary, ue.MaterialEditingLibrary
        mel.recompile_material.return_value = []
        mel.get_material_error_expressions.return_value = []
        with (patch.object(ground, "_build_ground"), patch.object(rock, "_build_graph"),
              patch.object(ground, "_log")):
            master, rebuilt = ground.ensure_reference_ground(ue, {"mask": object()}, rules, True)
            self.assertTrue(rebuilt)
            rock.ensure_material(ue, ground, None, reference=True, force=True)
            ground.ensure_biome_instance(ue, master, "tile", reference=True)
        self.assertEqual([c.args[0] for c in eal.load_asset.call_args_list],
                         ["/Game/AIBiome/M_AIBiome_Ground_Phase4D",
                          "/Game/AIBiome/M_AIBiome_GroundedRock_Phase4D", ground.biome_instance_path("tile")])
        self.assertEqual(mel.delete_all_material_expressions.call_count, 2)

    def test_reference_recipe_opts_in(self):
        recipe = v.reference._reference_recipe({}, dict(resolution=1009, tier="test", world_size="Single Tile"))
        self.assertEqual(recipe["validation_profile"], "walkable_cinematic")
        self.assertEqual(recipe["surface_ecology"], rules)


class Validation(unittest.TestCase):
    def test_live_assignments_and_failure(self):
        ue, land, soil, stone = Mock(), Mock(), Mock(), Mock()
        land.get_editor_property.return_value = soil
        for mi, name in ((soil, "SoilAlt"), (stone, "StoneAlt")):
            mat = mi.get_base_material.return_value
            mat.get_name.return_value = name
            mat.get_path_name.return_value = "/Game/" + name
        mel = ue.MaterialEditingLibrary
        mel.get_material_error_expressions.side_effect = [[], [object()]]
        mel.get_statistics.return_value = Mock(num_pixel_shader_instructions=315, num_vertex_shader_instructions=86)
        ue.EditorAssetLibrary.get_metadata_tag.return_value = "9"
        data = report()
        data["shaders"] = v._shaders(ue, land, [stone, stone])
        self.assertEqual(set(data["shaders"]), {"/Game/SoilAlt", "/Game/StoneAlt"})
        row = data["shaders"]["/Game/StoneAlt"]
        self.assertEqual((row["errors"], row["version"], row["pixel"], row["vertex"]), (1, "9", 315, 86))
        ue.EditorAssetLibrary.load_asset.assert_not_called()
        for profile in r.PROFILES:
            self.assertEqual(worst(r.evaluate_gates(data, profile)), "FAIL")
        row["errors"] = 0
        self.assertEqual(worst(r.evaluate_gates(data)), "PASS")
        del data["shaders"]["/Game/StoneAlt"]
        self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")

    def test_technical_gates(self):
        for profile in r.PROFILES:
            data = report()
            del data["slots"]["ShrubMeshes"]
            self.assertEqual(worst(r.evaluate_gates(data, profile)), "FAIL")
            data = report()
            data["clearance"]["scatter"]["deep_pairs"] = 1
            self.assertEqual(worst(r.evaluate_gates(data, profile)), "FAIL")
            for key in ("megaplant_selected", "megaplant_spawned", "missing_asset_slots"):
                self.assertEqual(worst(r.evaluate_gates(dict(report(), **{key: ["bad"]}), profile)), "FAIL")

    def test_budgets_and_signed_diffs(self):
        old, data = report(), report()
        for key, speed in zip(r.TIMED, (90, 114)):
            old["performance"][key] = dict(fps=speed, ms=1000 / speed)
        for fps, expected in ((45, "PASS"), (44.9, "WARN"), (30, "WARN"), (29.9, "FAIL")):
            data["performance"] = {k: dict(fps=fps, ms=1000 / fps) for k in r.TIMED}
            data["profile"] = "walkable_cinematic"
            rows = r.compare_validation_runs(old, data)
            self.assertEqual(worst(rows), expected)
            self.assertEqual(worst(r.compare_validation_runs(old, data, "realtime_strict")), "FAIL")
            deltas = {row["metric"]: row["delta"] for row in rows if "delta" in row}
            self.assertAlmostEqual(deltas["wide_establishing.fps"], fps - 90)
            self.assertAlmostEqual(deltas["wide_establishing.ms"], 1000 / fps - 1000 / 90)
        with self.assertRaises(ValueError):
            r.evaluate_gates(data, "unknown")

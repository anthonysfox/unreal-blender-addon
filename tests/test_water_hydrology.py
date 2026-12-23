"""Phase 4E offline hydrology, riparian ecology, wet-shoreline, and validation tests (stdlib-only)."""

from __future__ import annotations

import importlib
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

pkg = ModuleType("water_test_package")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[pkg.__name__] = pkg

water_spec_mod = importlib.import_module(pkg.__name__ + ".core.water_spec")
water_mod = importlib.import_module(pkg.__name__ + ".export.ue5_water")
ecology_mod = importlib.import_module(pkg.__name__ + ".export.ue5_pcg_ecology")
reference_mod = importlib.import_module(pkg.__name__ + ".export.ue5_reference_biome")
validation_mod = importlib.import_module(pkg.__name__ + ".export.ue5_reference_validation")
reports_mod = importlib.import_module(pkg.__name__ + ".export.ue5_validation_report")
cine_mod = importlib.import_module(pkg.__name__ + ".export.ue5_cinematic_render")
ground_mod = importlib.import_module(pkg.__name__ + ".export.ue5_landscape_material")
rock_mod = importlib.import_module(pkg.__name__ + ".export.ue5_rock_material")

WaterSpec = water_spec_mod.WaterSpec
REFERENCE_WOODLAND_STREAM = water_spec_mod.REFERENCE_WOODLAND_STREAM


class _Expr:
    def __init__(self, kind: str):
        self.kind = kind
        self.props: dict = {}
        self.inputs: dict = {}

    def set_editor_property(self, key: str, value):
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


def _trace_shader(reference: bool, *, stone: bool = False, stream: bool = False):
    ue = Mock()
    ue.LinearColor.side_effect = lambda *rgba: rgba
    mel = ue.MaterialEditingLibrary
    ue.EditorAssetLibrary.does_asset_exist.return_value = False
    outputs, nodes = {}, []

    def create(_mat, kind, *_position):
        nodes.append(_Expr(kind._mock_name))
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
    defaults = {slot: object() for slot in ground_mod.DEFAULT_TEXTURES}
    if stone:
        with patch.object(ground_mod, "ensure_default_textures", return_value=defaults):
            rock_mod._build_graph(ue, ground_mod, object(), object(), reference=reference, stream=stream)
    else:
        ground_mod._build_ground(
            ue, object(), defaults,
            reference_mod.REFERENCE_SURFACE if reference else None,
            stream,
        )
    return outputs, nodes


def _base_report():
    return {
        "run_id": "phase4e_test",
        "profile": "walkable_cinematic",
        "missing_asset_slots": [],
        "megaplant_selected": [],
        "megaplant_spawned": [],
        "shaders": {k: {"errors": 0, "pixel": 310, "vertex": 90, "version": "2"} for k in reports_mod.SHADERS},
        "slots": {
            slot: {scope: {"count": 100, "per_m2": 100 / area} for scope, area in reports_mod.AREAS.items()}
            for slot in reports_mod.REQUIRED_SLOTS
        },
        "performance": {k: {"ms": 18.0, "fps": 1000.0 / 18.0} for k in reports_mod.TIMED},
        "clearance": {k: reports_mod.clearance([(0, 0, 100)], [(105, 0)]) for k in ("hero", "scatter")},
    }


class WaterSpecAndHydrologyTests(unittest.TestCase):
    def test_water_spec_roundtrip_and_validation(self):
        spec = REFERENCE_WOODLAND_STREAM
        self.assertTrue(spec.is_active)
        self.assertEqual(spec.kind, "stream")
        self.assertGreaterEqual(spec.width_m, 3.5)
        self.assertLessEqual(spec.width_m, 5.0)
        self.assertGreaterEqual(spec.depth_m, 0.4)
        self.assertLessEqual(spec.depth_m, 0.7)
        rebuilt = WaterSpec.from_dict(spec.to_dict())
        self.assertEqual(rebuilt.to_dict(), spec.to_dict())
        self.assertFalse(WaterSpec(kind="none").is_active)
        with self.assertRaises(ValueError):
            WaterSpec(kind="geyser")

    def test_deterministic_creek_path_clears_reference_anchors(self):
        avoid = reference_mod.reference_avoid_points()
        creek_a = water_mod.generate_creek_path(REFERENCE_WOODLAND_STREAM, 250.0, avoid_points_m=avoid)
        creek_b = water_mod.generate_creek_path(REFERENCE_WOODLAND_STREAM, 250.0, avoid_points_m=avoid)
        self.assertEqual(creek_a, creek_b)
        self.assertTrue(creek_a["active"])
        self.assertEqual(len(creek_a["points_m"]), 161)

        # Must stay clear of hero boulder (-12, 14), trunk_contact (23, 7), and wide camera (-65, -50)
        for ax, ay, clearance in avoid:
            dist, seg_i, _ = water_mod.point_to_creek_distance(ax, ay, creek_a["points_m"])
            hw = creek_a["half_widths_m"][seg_i]
            self.assertGreaterEqual(dist, clearance + hw - 0.5)

    def test_creek_runs_off_the_tile_at_both_ends(self):
        for offset in ((-20.0, -42.0), (60.0, 30.0), (0.0, 0.0)):
            spec = WaterSpec.from_dict(dict(REFERENCE_WOODLAND_STREAM.to_dict(), offset_xy_m=list(offset)))
            points = water_mod.generate_creek_path(spec, 250.0)["points_m"]
            for end in (points[0], points[-1]):
                self.assertGreaterEqual(max(map(abs, end)), 125.0, offset)

    def test_water_surface_stops_at_the_tile_border(self):
        creek = water_mod.generate_creek_path(REFERENCE_WOODLAND_STREAM, 250.0)
        data = water_mod.ribbon_mesh_data(creek, REFERENCE_WOODLAND_STREAM, [200.0] * len(creek["points_m"]))
        used = {i for triangle in data["triangles"] for i in triangle}
        reach = [max(abs(data["vertices"][i][0]), abs(data["vertices"][i][1])) for i in used]
        self.assertAlmostEqual(max(reach), 12500.0, places=3)
        for a, b, c in data["triangles"]:
            (ax, ay, _), (bx, by, _), (cx, cy, _) = (data["vertices"][i] for i in (a, b, c))
            self.assertLess((bx - ax) * (cy - ay) - (by - ay) * (cx - ax), 0)

    def test_wide_view_gap_reaches_the_creek(self):
        creek = water_mod.generate_creek_path(REFERENCE_WOODLAND_STREAM, 250.0,
                                              avoid_points_m=reference_mod.reference_avoid_points())
        boxes = water_mod.creek_view_boxes(creek, (-6500, -5000), (0, 0), 24)
        self.assertTrue(boxes)
        for x, y, half_length, _, yaw in boxes:
            # Each box starts at the camera and ends on the creek.
            rad = math.radians(yaw)
            self.assertAlmostEqual(x - half_length * math.cos(rad), -6500, delta=1)
            self.assertAlmostEqual(y - half_length * math.sin(rad), -5000, delta=1)
            end = ((x + half_length * math.cos(rad)) / 100, (y + half_length * math.sin(rad)) / 100)
            self.assertLess(water_mod.point_to_creek_distance(*end, creek["points_m"])[0], 0.1)
        self.assertEqual(water_mod.creek_view_boxes(creek, (-6500, -5000), (-6500, 5000), 24), [])

    def test_stream_water_is_olive_and_calm(self):
        params = water_mod.water_material_params(REFERENCE_WOODLAND_STREAM)
        red, green, blue = params["water_absorption"]
        self.assertGreater(blue, green)
        self.assertLess(params["water_scalars"]["FoamRadiusCm"], REFERENCE_WOODLAND_STREAM.depth_m * 50)
        pond = water_mod.water_material_params(WaterSpec(kind="pond"))
        self.assertEqual(tuple(pond["water_absorption"]), water_mod.ABSORPTION_PER_CM)

    def test_carve_creek_into_heightfield_stdlib(self):
        spec = REFERENCE_WOODLAND_STREAM
        creek = water_mod.generate_creek_path(spec, 250.0, num_samples=41, avoid_points_m=reference_mod.reference_avoid_points())
        # 101x101 pure-Python grid spanning [-125..125] m (2.5 m spacing)
        res = 101
        xs = [-125.0 + 250.0 * i / (res - 1) for i in range(res)]
        ys = [125.0 - 250.0 * i / (res - 1) for i in range(res)]  # Blender +Y top row
        z_flat = [[3.0 for _ in range(res)] for _ in range(res)]

        carved = water_mod.carve_creek_into_heightfield(xs, ys, z_flat, spec, creek)
        z_out = carved["z"]
        wet = carved["water_proximity"]

        # Midpoint on creek centerline must be carved noticeably below bank (3.0 m) and wet == 1.0
        mid_x, mid_y = creek["points_m"][len(creek["points_m"]) // 2]
        ci = min(range(res), key=lambda i: abs(xs[i] - mid_x))
        ri = min(range(res), key=lambda i: abs(-ys[i] - mid_y))
        self.assertLess(z_out[ri][ci], 3.0 - 0.30)
        self.assertGreater(wet[ri][ci], 0.90)

        # Hero rock (-12, 14) far from creek must remain undisturbed and dry
        r_hero = min(range(res), key=lambda i: abs(-ys[i] - 14.0))
        c_hero = min(range(res), key=lambda i: abs(xs[i] - (-12.0)))
        self.assertAlmostEqual(z_out[r_hero][c_hero], 3.0, places=5)
        self.assertAlmostEqual(wet[r_hero][c_hero], 0.0, places=5)


class RiparianEcologyTests(unittest.TestCase):
    def test_creek_pcg_boxes_and_riparian_boulders(self):
        spec = REFERENCE_WOODLAND_STREAM
        creek = water_mod.generate_creek_path(spec, 250.0, num_samples=31, avoid_points_m=reference_mod.reference_avoid_points())
        boxes = water_mod.creek_pcg_boxes(creek, spec, centre_cm=(1000.0, 2000.0))
        self.assertEqual(len(boxes["water_channel"]), 30)
        self.assertEqual(len(boxes["water_bank"]), 60)  # left + right bank strips

        boulders = water_mod.plan_riparian_boulders(
            creek, spec, ["/Game/Rock_A", "/Game/Rock_B"], lambda _x, _y: 300.0, seed=50501,
            centre_cm=(1000.0, 2000.0), count=12,
        )
        total_boulders = sum(len(v) for v in boulders.values())
        self.assertGreaterEqual(total_boulders, 6)
        for places in boulders.values():
            for p in places:
                self.assertLess(p["at"][2], 300.0)  # partially seated into bank

    def test_ecology_graph_wires_water_exclusion_and_bank_clustering(self):
        created = []
        edges = []

        class FakeGraph:
            def __init__(self):
                self.u = Mock()
                self.u.Vector = lambda *a: a

            def node(self, kind, col, row, **settings):
                n = SimpleNamespace(kind=kind, col=col, row=row, settings=settings)
                created.append(n)
                return n, n

            def edge(self, src, dst, pin, out_pin=None):
                edges.append((src, dst, pin, out_pin))

        g = FakeGraph()
        water_channel_node = SimpleNamespace(kind="WaterChannelBoxes")
        water_bank_node = SimpleNamespace(kind="WaterBankBoxes")
        local_node = SimpleNamespace(kind="LocalBoxes")
        trees_node = SimpleNamespace(kind="TreePoints")

        def make_boxes(boxes, _idx):
            return boxes[0]

        ecology = {
            "seed": 50501,
            "profile": {
                "young_fraction": 0.25,
                "young_scale": [0.6, 0.8],
                "wood_nurse_fraction": 0.4,
                "guilds": {
                    "FernMeshes": {"targets": ["trees"], "radius_cm": 550, "skirt_cm": 280, "spacing_cm": 120, "fraction": 0.5},
                    "DeadwoodMeshes": {"targets": ["trees"], "radius_cm": 600, "skirt_cm": 300, "spacing_cm": 200, "fraction": 0.5},
                },
            },
            "boxes": {
                "local": [local_node],
                "water_channel": [water_channel_node],
                "water_bank": [water_bank_node],
            },
        }
        eg = ecology_mod.EcologyGraph(g, ecology, make_boxes)
        eg.targets["trees"] = trees_node

        fern_branch = {"slot": "FernMeshes", "seed": 11, "entries": [("/Game/Fern", 60)], "scale": ((1, 1, 1), (1, 1, 1))}
        orig_pts = SimpleNamespace(kind="OriginalFerns")
        eg.apply(fern_branch, orig_pts, lambda _ex: SimpleNamespace(kind="CandFerns"), row=2)

        # Verify water_channel was connected as a PCGDistance Target (hard underwater exclusion)
        self.assertTrue(any(src is water_channel_node and pin == "Target" for src, _dst, pin, _ in edges))
        # Verify water_bank was connected as a PCGDistance Target (riparian bank clustering)
        self.assertTrue(any(src is water_bank_node and pin == "Target" for src, _dst, pin, _ in edges))


class WetShorelineShaderAndSpawnTests(unittest.TestCase):
    def test_placement_plane_does_not_wet_every_rock_at_that_elevation(self):
        wirer = importlib.import_module(pkg.__name__ + ".export.ue5_fab_wirer")
        for label, expected in ((None, None), ("Tile_Stream", None), ("Tile_Water", 0.0),
                                ("Tile_Water", 125.0)):
            with self.subTest(label=label, level=expected):
                ue, scatter, placement, rocks = Mock(), Mock(), Mock(), Mock()
                ue.Paths.convert_relative_path_to_full.return_value = "Saved"
                actor = Mock()
                actor.get_actor_label.return_value = label
                actor.get_actor_location.return_value.z = expected if expected is not None else 321.0
                scatter.find_tagged.return_value = [actor] if label else []
                placement.RULES = {"BoulderMeshes": {}}
                placement.bake.return_value = ([], {"rock": {"tall": 100}})
                plan = {"water_z_cm": wirer._water_z(ue, scatter, "Tile"), "branches": [
                    {"slot": "BoulderMeshes", "entries": [("rock", 1)]},
                    {"slot": "PebbleMeshes", "entries": [("stone", 1)]},
                ]}
                with patch.object(wirer, "_load_sibling", side_effect=[placement, rocks]), \
                        patch.object(wirer, "_mesh_size", return_value=(10, 20)):
                    wirer._seat_rocks(ue, scatter, Mock(), Mock(), "Tile", plan)
                self.assertEqual(placement.bake.call_args.args[3], expected)
                calls = rocks.ground_rocks.call_args_list
                self.assertEqual([call.args[4] for call in calls], [{"rock": 100}, {"stone": 4}])
                for call in calls:
                    self.assertIsNone(call.kwargs.get("water_z_cm"))

    def test_phase4d_wet_shoreline_wiring_keeps_locked_masters_intact(self):
        # Locked masters remain untouched
        self.assertEqual((ground_mod.GROUND_MATERIAL_NAME, ground_mod.GROUND_BUILD_VERSION), ("M_AIBiome_Ground", "5"))
        self.assertEqual((rock_mod.MATERIAL_NAME, rock_mod.GRAPH_VERSION), ("M_AIBiome_GroundedRock", "6"))

        base_g, old_g = _trace_shader(False, stone=False)
        dry_g, _ = _trace_shader(True, stone=False)
        ref_g, new_g = _trace_shader(True, stone=False, stream=True)
        # The Phase 4D graph still blends its shoreline layer; only the 4E variant drops it.
        self.assertIn("Shoreline_Tint", dry_g["MP_BASE_COLOR"].params())
        self.assertEqual(ground_mod.STREAM_GROUND_NAME, "M_AIBiome_Ground_Phase4E")
        self.assertNotEqual(ground_mod.STREAM_GROUND_NAME, ground_mod.REFERENCE_GROUND_NAME)
        self.assertEqual(rock_mod.STREAM_ROCK_NAME, "M_AIBiome_GroundedRock_Phase4E")
        # No extra MaterialExpressionNoise nodes on ground
        self.assertEqual(
            sum(n.kind == "MaterialExpressionNoise" for n in old_g),
            sum(n.kind == "MaterialExpressionNoise" for n in new_g),
        )
        for out_pin in ("MP_BASE_COLOR", "MP_ROUGHNESS"):
            self.assertTrue({"Mask_Shoreline", "ShorelineWetness"} <= ref_g[out_pin].params())
        # Phase 4D ecology ground must NOT blend untextured Shoreline_Tint sand over the woodland floor
        self.assertNotIn("Shoreline_Tint", ref_g["MP_BASE_COLOR"].params())

        base_r, _ = _trace_shader(False, stone=True)
        dry_r, _ = _trace_shader(True, stone=True)
        self.assertNotIn("Mask_Shoreline", dry_r["MP_BASE_COLOR"].params())
        ref_r, _ = _trace_shader(True, stone=True, stream=True)
        # Rock wet-shoreline reaches BaseColor & Roughness without touching Normal
        self.assertEqual(base_r["MP_NORMAL"].params(), ref_r["MP_NORMAL"].params())
        for out_pin in ("MP_BASE_COLOR", "MP_ROUGHNESS"):
            self.assertTrue({"Mask_Shoreline", "WaterLevelZ", "WetBandCm"} <= ref_r[out_pin].params())
        self.assertNotIn("Mask_Shoreline", ref_r["MP_NORMAL"].params())

    def test_bank_material_rebuilds_old_graph_with_scalar_axes(self):
        ue = Mock()
        assets, mel = ue.EditorAssetLibrary, ue.MaterialEditingLibrary
        assets.get_metadata_tag.return_value = water_mod.GRAPH_VERSION
        mel.get_material_error_expressions.return_value = []
        masks = []

        def create(material, kind, x, y):
            expr = Mock()
            if kind is ue.MaterialExpressionComponentMask:
                channels = dict(r=True, g=True, b=False, a=False)
                expr.set_editor_property.side_effect = channels.__setitem__
                masks.append(channels)
            return expr

        mel.create_material_expression.side_effect = create
        master = water_mod.build_material(ue, Path("."), exterior_slug="tile")
        mel.delete_all_material_expressions.assert_called_once_with(master)
        self.assertEqual(masks[:2], [dict(r=True, g=False, b=False, a=False),
                                     dict(r=False, g=True, b=False, a=False)])
        assets.set_metadata_tag.assert_called_once_with(master, water_mod.VERSION_TAG, water_mod.BANK_GRAPH_VERSION)
        assets.reset_mock()
        mel.get_material_error_expressions.return_value = [Mock()]
        with self.assertRaisesRegex(RuntimeError, "Stream shader"):
            water_mod.build_material(ue, Path("."), exterior_slug="tile")
        assets.set_metadata_tag.assert_not_called()
        assets.save_loaded_asset.assert_not_called()

    def test_stream_spawns_one_mesh_and_never_uses_the_water_plugin(self):
        spec = REFERENCE_WOODLAND_STREAM
        creek = water_mod.generate_creek_path(spec, 250.0, num_samples=15)
        wz = [250.0] * len(creek["points_m"])
        # A strict fake: WaterZone, WaterBodyRiver and anything else unlisted raise AttributeError.
        ue = Mock(spec=["EditorAssetLibrary", "EditorActorSubsystem", "get_editor_subsystem", "StaticMeshActor",
                        "Vector", "Vector2D", "IntVector", "DynamicMesh", "CollisionEnabled",
                        "GeometryScriptSimpleMeshBuffers", "GeometryScript_MeshEdits",
                        "GeometryScript_NewAssetUtils", "GeometryScriptCreateNewStaticMeshAssetOptions"])
        ue.Vector = ue.Vector2D = ue.IntVector = lambda *a: a
        actor = ue.get_editor_subsystem.return_value.spawn_actor_from_class.return_value
        with patch.object(water_mod, "ensure_stream_material_instance", return_value=Mock()):
            result = water_mod.spawn_stream(ue, Path("."), "tile", spec, creek, wz)
            self.assertEqual((result["mode"], len(result["actors"])), ("ribbon_mesh", 1))
            ue.get_editor_subsystem.return_value.spawn_actor_from_class.assert_called_once()
            actor.static_mesh_component.set_static_mesh.return_value = False
            with self.assertRaisesRegex(RuntimeError, "stream mesh"):
                water_mod.spawn_stream(ue, Path("."), "tile", spec, creek, wz)

    def test_ribbon_is_continuous_and_faces_up(self):
        creek = water_mod.generate_creek_path(REFERENCE_WOODLAND_STREAM, 250.0, num_samples=15)
        data = water_mod.ribbon_mesh_data(creek, REFERENCE_WOODLAND_STREAM, [200.0] * 15)
        self.assertEqual(len(data["vertices"]), 15 * 5)
        self.assertEqual(len(data["triangles"]), 14 * 4 * 2)
        for a, b, c in data["triangles"]:
            (ax, ay, _), (bx, by, _), (cx, cy, _) = (data["vertices"][i] for i in (a, b, c))
            self.assertLess((bx - ax) * (cy - ay) - (by - ay) * (cx - ax), 0)   # Unreal's front face, seen from +Z


class BuiltSceneTests(unittest.TestCase):
    """Carve sloped ground, then check it the way the live gates do."""

    def setUp(self):
        self.res = 251
        self.xs = [-125.0 + i for i in range(self.res)]
        self.ys = [125.0 - i for i in range(self.res)]
        # Rolling ground falling towards -X, so the flow has to be turned round.
        rows = [[3.0 + 0.008 * x + 0.3 * math.sin(x / 17.0) for x in self.xs] for _ in self.ys]
        self.spec = REFERENCE_WOODLAND_STREAM
        self.path = water_mod.generate_creek_path(self.spec, 250.0, num_samples=161)
        self.carved = water_mod.carve_creek_into_heightfield(self.xs, self.ys, rows, self.spec, self.path)
        self.water_cm = [z * 100.0 for z in self.carved["water_z_samples_m"]]

    def height(self, x_cm, y_cm):   # row index runs with UE +Y
        fx = min(max(x_cm / 100.0 + 125.0, 0.0), self.res - 1.001)
        fy = min(max(y_cm / 100.0 + 125.0, 0.0), self.res - 1.001)
        i, j, z = int(fx), int(fy), self.carved["z"]
        a, b = fx - i, fy - j
        return 100.0 * ((z[j][i] * (1 - a) + z[j][i + 1] * a) * (1 - b)
                        + (z[j + 1][i] * (1 - a) + z[j + 1][i + 1] * a) * b)

    def test_water_flows_downhill_between_buried_edges(self):
        found = water_mod.evaluate_stream_geometry(self.carved["creek_path"], self.spec, self.water_cm, self.height)
        self.assertGreater(found.pop("checked"), 100)
        self.assertEqual(found, {"dry_bed": 0, "floating_edges": 0, "uphill_steps": 0})
        self.assertLess(self.carved["creek_path"]["points_m"][0][0] * -1, 0)   # now starts at +X

    def test_flattened_landscape_is_detected(self):
        samples = [[0.0, 0.0, self.height(0, 0) / 100.0], [50.0, 50.0, self.height(5000, 5000) / 100.0]]
        self.assertAlmostEqual(water_mod.terrain_error_cm(samples, self.height), 0.0, places=6)
        self.assertGreater(water_mod.terrain_error_cm(samples, lambda _x, _y: 576.0), 15.0)
        flat = water_mod.evaluate_stream_geometry(self.carved["creek_path"], self.spec, self.water_cm,
                                                  lambda _x, _y: 576.0)
        self.assertEqual(flat["dry_bed"], flat["checked"])

    def test_scene_gates_fail_what_reference_clearing_18_did(self):
        good = {"terrain_error_cm": 0.1, "cameras_below_ground": [], "surroundings": [], "water_requested": True,
                "stream": {"mesh_present": True, "checked": 100, "dry_bed": 0, "floating_edges": 0,
                           "uphill_steps": 0, "max_cut_m": 2.4, "cut_exceeded": False}}
        report = _base_report()
        report["scene_integrity"] = good
        names = ("terrain_matches_heightmap", "cameras_above_ground", "no_surroundings", "stream_present",
                 "stream_dry_bed", "stream_floating_edges", "stream_uphill_steps", "stream_excavation_m")

        def status():
            return {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(report)}

        self.assertEqual({status()[n] for n in names}, {"PASS"})
        report["scene_integrity"] = dict(good, terrain_error_cm=345.0, cameras_below_ground=["stream_bank"],
                                         surroundings=["AI_Biome_x_Surroundings"], stream=None)
        result = status()
        self.assertEqual({result[n] for n in names[:-1]}, {"FAIL"})

    def test_requested_stream_cannot_silently_build_dry(self):
        layout = {"biome_spec": {"terrain": {"size": 250, "seed": reference_mod.REFERENCE_SEED}},
                  "surroundings": None, "stream": None}
        importer = SimpleNamespace(load_layout=lambda _pack: dict(layout))
        ctx = {"session": Mock(), "pack_dir": ".", "water_spec": REFERENCE_WOODLAND_STREAM}
        with patch.dict(sys.modules, unreal=Mock()), patch.object(
                reference_mod, "_load_sibling", lambda name: importer if name == "ue5_import" else Mock()):
            with self.assertRaisesRegex(RuntimeError, "stream was requested"):
                reference_mod._import_tile(ctx)

    def test_pack_options_reach_the_generator_command(self):
        studio = importlib.import_module(pkg.__name__ + ".export.ue5_studio_controller")
        options = {"surroundings": False, "water_spec": REFERENCE_WOODLAND_STREAM.to_dict()}
        cmd = studio.build_native_pack_command("py", ".", "out", preset="REFERENCE_CLEARING", pack_options=options)
        self.assertEqual(json.loads(cmd[cmd.index("--pack-options") + 1]), options)
        self.assertNotIn("--pack-options", studio.build_native_pack_command("py", ".", "out"))


class ValidationAndStreamBankCameraTests(unittest.TestCase):
    def test_stream_report_publishes_against_a_dry_baseline(self):
        baseline = dict(_base_report(), slug="dry", clearance=_base_report()["clearance"])
        report = _base_report()
        report["performance"]["stream_bank"] = {"ms": 18.0, "fps": 1000.0 / 18.0}
        with TemporaryDirectory() as folder:
            reports_mod.publish(Path(folder), report, baseline)
            summary = (Path(folder) / "summary.md").read_text(encoding="utf-8")
        self.assertIn("- stream_bank 18.00 ms / 55.56 FPS\n", summary)

    def test_water_integrity_gate_pass_warn_fail_and_fps(self):
        spec = REFERENCE_WOODLAND_STREAM
        creek = water_mod.generate_creek_path(spec, 250.0, num_samples=21)
        wz = [300.0] * len(creek["points_m"])
        px, py = creek["points_m"][10]

        # 1. Clean: all instances on dry bank above water -> PASS
        clean = water_mod.evaluate_water_integrity(
            [("TreeMeshes", (px + 15.0) * 100.0, (py + 15.0) * 100.0, 350.0)],
            creek, spec, wz,
        )
        rep = _base_report()
        rep["water_integrity"] = clean
        rep["performance"]["stream_bank"] = {"ms": 1000.0 / 50.0, "fps": 50.0}
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["water_integrity"], "PASS")
        self.assertEqual(gates["stream_bank"], "PASS")

        # 2. Minor stray litter underwater -> WARN
        litter = water_mod.evaluate_water_integrity(
            [("LitterMeshes", px * 100.0, py * 100.0, 280.0)],
            creek, spec, wz,
        )
        rep["water_integrity"] = litter
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["water_integrity"], "WARN")

        # 3. Underwater tree or grass -> FAIL
        underwater_tree = water_mod.evaluate_water_integrity(
            [("TreeMeshes", px * 100.0, py * 100.0, 270.0)],
            creek, spec, wz,
        )
        rep["water_integrity"] = underwater_tree
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["water_integrity"], "FAIL")

        # 4. walkable_cinematic FPS check on stream_bank: <45 WARN, <30 FAIL
        rep["water_integrity"] = clean
        rep["performance"]["stream_bank"] = {"ms": 1000.0 / 40.0, "fps": 40.0}
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["stream_bank"], "WARN")
        rep["performance"]["stream_bank"] = {"ms": 1000.0 / 28.0, "fps": 28.0}
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["stream_bank"], "FAIL")

    def test_stream_bank_camera_in_validation_and_mrq(self):
        creek = water_mod.generate_creek_path(
            REFERENCE_WOODLAND_STREAM, 250.0, avoid_points_m=reference_mod.reference_avoid_points()
        )
        water_meta = {"spec": REFERENCE_WOODLAND_STREAM.to_dict(), "creek_path": creek}
        views = reference_mod.reference_cameras(water=water_meta)
        self.assertEqual(len(views), 6)
        self.assertEqual(views[-1]["id"], "stream_bank")
        self.assertGreaterEqual(views[-1]["focal_length_mm"], 35)
        self.assertLessEqual(views[-1]["focal_length_mm"], 40)

        for v in views:
            v["position_cm"] = [p * 100.0 for p in v["position_m"]]
            v["look_at_cm"] = [p * 100.0 for p in v["look_at_m"]]
        recipe = {"preset": reference_mod.PRESET, "cameras": views, "water": water_meta}
        validated = validation_mod._views(recipe)
        self.assertIn("stream_bank", validated)
        plans = cine_mod.camera_plans(recipe)
        self.assertIn("stream_bank", plans)
        self.assertEqual(plans["stream_bank"]["aperture"], cine_mod.WATER_APERTURES["stream_bank"])


class ExteriorCreekExtensionTests(unittest.TestCase):
    """Phase 4G.3: exterior creek continuation preserves inner tile and carves surroundings."""

    def test_extend_creek_path_preserves_inner_and_never_rises_downstream(self):
        spec = REFERENCE_WOODLAND_STREAM
        inner = water_mod.generate_creek_path(spec, 250.0, num_samples=41)
        # Synthetic monotonically falling inner water profile
        inner_wz = [round(2.5 - 0.025 * i, 4) for i in range(len(inner["points_m"]))]
        ext = water_mod.extend_creek_path(
            inner, spec, inner_wz,
            lambda x, y: 3.2 - 0.002 * x,
            upstream_m=150.0, downstream_m=200.0, step_m=10.0,
        )
        creek = ext["creek_path"]
        wz = ext["water_z_samples_m"]
        n_up = ext["upstream_count"]
        n_dn = ext["downstream_count"]
        self.assertGreater(n_up, 0)
        self.assertGreater(n_dn, 0)
        self.assertIsNone(creek["tile_half_m"])
        self.assertTrue(creek["extended"])
        # Inner points and water heights are preserved verbatim
        self.assertEqual(creek["points_m"][n_up:len(creek["points_m"]) - n_dn], inner["points_m"])
        self.assertEqual(wz[n_up:len(wz) - n_dn], inner_wz)
        # Never rises downstream across the entire extended profile
        for a, b in zip(wz, wz[1:]):
            self.assertLessEqual(b, a + 1e-4)
        # Ribbon builds cleanly without clipping to +-125 m
        mesh = water_mod.ribbon_mesh_data(creek, spec, [z * 100.0 for z in wz])
        max_abs_cm = max(max(abs(v[0]), abs(v[1])) for v in mesh["vertices"])
        self.assertGreater(max_abs_cm, 20000.0)

    def test_natural_reaches_preserve_inner_water_and_vary_outer_widths(self):
        spec = REFERENCE_WOODLAND_STREAM
        inner = water_mod.generate_creek_path(spec, 250., num_samples=41)
        samples = [3.-i*.025 for i in range(41)]
        def extend(natural):
            return water_mod.extend_creek_path(inner, spec, samples, lambda x, y: 3.,
                                               natural_reaches=natural)
        original = extend(False)["creek_path"]
        result = extend(True)
        self.assertEqual(result, extend(True))
        path = result["creek_path"]
        levels = result["water_z_samples_m"]
        start, end = path["upstream_count"], -path["downstream_count"]
        for key in ("points_m", "half_widths_m", "shoulders_m"):
            self.assertEqual(path[key][start:end], original[key][start:end])
        self.assertEqual(levels[start:end], [round(s, 4) for s in samples])
        self.assertTrue(all(a >= b for a, b in zip(levels, levels[1:])))
        self.assertNotEqual(path["points_m"][:start], original["points_m"][:start])
        self.assertNotEqual(path["points_m"][end:], original["points_m"][end:])
        self.assertGreater(len(set(path["half_widths_m"][:start])), 10)
        self.assertGreater(path["half_widths_m"][-1], 3*original["half_widths_m"][-1])
        self.assertNotIn("natural_reaches", original)

    def test_exterior_checks_beyond_300m_and_under_caps(self):
        path = dict(points_m=[(-360, 0), (0, 0), (380, 0)], normals=[(0, 1)] * 3,
                    half_widths_m=[2]*3, shoulders_m=[4]*3, arc_lengths_m=[0, 360, 740], rounded_ends=True)
        def evaluate(ground):
            return water_mod.evaluate_exterior_ribbon(path, REFERENCE_WOODLAND_STREAM, [0]*3, ground, 12500)

        def bed(x, y):
            return -50 if -36000 <= x <= 38000 and abs(y) < 300 else 25

        self.assertEqual(evaluate(bed), dict(checked=4, dry_bed=0, floating_edges=0, exposed_ends=0, uphill_steps=0))
        damaged = evaluate(lambda x, y: 50 if x == 38000 else -50 if x <= -36000 else bed(x, y))
        self.assertEqual((damaged["dry_bed"], damaged["floating_edges"], damaged["exposed_ends"]), (1, 1, 1))

    def test_stream_extension_gates(self):
        rep = _base_report()
        rep["scene_integrity"] = {
            "terrain_error_cm": 0.1, "cameras_below_ground": [], "surroundings": [], "water_requested": True,
            "stream": {"mesh_present": True, "checked": 100, "dry_bed": 0, "floating_edges": 0,
                       "uphill_steps": 0, "max_cut_m": 3.08, "cut_exceeded": False},
            "stream_extension": {"checked": 50, "dry_bed": 0, "floating_edges": 0, "uphill_steps": 0, "exposed_ends": 0},
        }
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["stream_ext_dry_bed"], "PASS")
        self.assertEqual(gates["stream_ext_floating_edges"], "PASS")
        self.assertEqual(gates["stream_ext_uphill_steps"], "PASS")
        self.assertEqual(gates["stream_ext_ends"], "PASS")
        rep["scene_integrity"]["stream_extension"]["dry_bed"] = 3
        rep["scene_integrity"]["stream_extension"]["floating_edges"] = 2
        gates = {g["metric"]: g["status"] for g in reports_mod.evaluate_gates(rep)}
        self.assertEqual(gates["stream_ext_dry_bed"], "FAIL")
        self.assertEqual(gates["stream_ext_floating_edges"], "FAIL")


if __name__ == "__main__":
    unittest.main()

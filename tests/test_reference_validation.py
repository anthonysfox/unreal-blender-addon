"""Offline reference validation checks, including simulated Slate callbacks."""
import importlib
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

package = ModuleType("validation_test_package")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[package.__name__] = package
v = importlib.import_module(package.__name__ + ".export.ue5_reference_validation")
r = v.reports


def report():
    return dict(run_id="original", missing_asset_slots=[], megaplant_selected=[], megaplant_spawned=[],
                shaders={k: dict(errors=0, pixel=300, vertex=100, version="5") for k in r.SHADERS},
                slots={slot: {k: dict(count=100, per_m2=100 / area) for k, area in r.AREAS.items()}
                       for slot in r.REQUIRED_SLOTS},
                performance={k: dict(ms=20, fps=50) for k in r.TIMED},
                clearance={k: r.clearance([(0, 0, 100)], [(105, 0)]) for k in ("hero", "scatter")})


def worst(rows):
    return max((row["status"] for row in rows), key=r.ORDER.index)


class Gates(unittest.TestCase):
    def test_environment_gates_and_baseline_compatibility(self):
        legacy = report()
        self.assertEqual(r.env.environment_mode(legacy), "isolated_reference")
        scene = dict(terrain_error_cm=0, cameras_below_ground=[], surroundings=[])
        full = dict(legacy, environment_mode="full_environment", slug="level", scene_integrity=scene)
        self.assertEqual(worst(r.evaluate_gates(full)), "FAIL")
        scene["surroundings"] = ["AI_Biome_level_Surroundings"]
        self.assertEqual(worst(r.evaluate_gates(full)), "FAIL")
        scene.update(surroundings_mesh=True, distant_trees=50)
        full["spatial"] = {"cover_5m": {"empty_cells": 298}}  # _24 with border thinning
        self.assertEqual(worst(r.evaluate_gates(full)), "FAIL")
        full["spatial"]["cover_5m"]["empty_cells"] = 1  # _23
        self.assertEqual(worst(r.evaluate_gates(full)), "PASS")
        self.assertEqual(worst(r.evaluate_gates(dict(legacy, scene_integrity=scene))), "FAIL")
        with self.assertRaisesRegex(ValueError, "ground detail"):
            r.compare_validation_runs(full, dict(full, ground_detail="rich"))
        for a, b in ((legacy, full), (full, legacy)):
            with self.assertRaisesRegex(ValueError, "environment"):
                r.compare_validation_runs(a, b)
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "run" / "report.json"
            file.parent.mkdir()
            r._write(file, dict(full, status="PASS"))
            with self.assertRaisesRegex(ValueError, "full_environment"):
                r.promote_baseline(file, "reference_clearing_22")
            path = r.promote_baseline(file, "full_environment_test")
            self.assertEqual(r.read(path)["environment_mode"], "full_environment")

    def test_rich_aerial_budget_and_live_components(self):
        scales = {"GrassMeshes": 1.65, "FernMeshes": 1.75}
        wpos = {"GrassMeshes": 3000, "FernMeshes": 3500}
        clips = {"GrassMeshes": 0.14, "FernMeshes": 0.18}
        data = dict(report(), profile="walkable_cinematic",
                    cover_visibility={"lod_scales": scales, "wpo_disable_cm": wpos, "opacity_mask_clip": clips},
                    cover_components=[dict(slot=k, count=100, evaluate_wpo=True, wpo_disable_cm=wpos[k],
                                           lod_scale=s, opacity_mask_clip=clips[k])
                                      for k, s in scales.items()])
        self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")
        for name in r.AERIAL_HEIGHTS:
            data["performance"][name] = dict(ms=1000/45, fps=45)
        self.assertEqual(worst(r.evaluate_gates(data)), "PASS")
        for key, value in (("count", 80), ("evaluate_wpo", False), ("wpo_disable_cm", 0),
                           ("lod_scale", 2.8), ("opacity_mask_clip", 0.3333)):
            with patch.dict(data["cover_components"][0], {key: value}):
                self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")
        for name in data["performance"]:
            with patch.dict(data["performance"][name], ms=1000/44, fps=44):
                self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")

    def test_creek_stations_and_sequence(self):
        path = dict(points_m=[(-350, 0), (0, 0), (380, 0)], arc_lengths_m=[0, 350, 730])
        water = dict(extended_creek_path=path, extended_water_z_samples_cm=[500, 300, 100])
        stations = v.creek_stations(path)
        self.assertEqual((stations[0], stations[-1]), (0, 730))
        for seam in (225, 475):
            self.assertTrue(any(abs(s-seam) < .001 for s in stations))
        self.assertLessEqual(max(b-a for a, b in zip(stations, stations[1:])), 50)
        keys = v.creek_keys(water)
        self.assertAlmostEqual(keys[-1][0], 730/28)
        self.assertEqual(keys[-1][1][:2], (34800, 0))
        self.assertTrue(all(turn[1] < 0 and turn[2] == 0 for _, _, turn in keys))

    def test_render_audit_separates_jobs_and_rejects_overflow(self):
        from tools.audit_creek_render import render_events
        start = "MoviePipelineLinearExecutorBase starting job [1/1]"
        apply = 'Applying CVar "r.RayTracing.Nanite.Mode" PreviousValue: 0 NewValue: 0.0'
        end = "Creek render success=True C:/validation/run/creek_flight"
        issue = "Nanite Ray Tracing vertex buffer overflow detected"
        entries = list(render_events([issue, start, apply, end, start, apply, issue, end,
                                      start, apply, 'r.RayTracing.Nanite.Mode = "1"', end,
                                      start, apply, end.replace("/run/", "/other/")], "run"))
        self.assertEqual([item["ok"] for item in entries], [True, False, False])

    def test_creek_mrq_owns_ray_tracing_mode(self):
        fly = importlib.import_module(package.__name__ + ".export.ue5_flyover")
        quality = fly._quality_module()
        name = "r.RayTracing.Nanite.Mode"
        self.assertEqual(fly.render_cvar_map(v.CREEK_RENDER_CVARS)[name], 0)
        self.assertEqual(fly.render_cvar_map()[name], 1)
        ue = Mock()
        with patch.object(quality, "set_valley_pcg_radius", return_value=False):
            quality.apply_quality_mode(ue, "Cinematic", world=Mock(), managed_cvars=v.CREEK_RENDER_CVARS)
        commands = [call.args[1] for call in ue.SystemLibrary.execute_console_command.call_args_list]
        self.assertTrue(commands)
        self.assertFalse(any(cmd.startswith(name+" ") for cmd in commands))

    def test_terrain_comparison_restores_mode_when_cancelled(self):
        ue, actor = Mock(), Mock()
        ue.get_editor_subsystem.return_value.get_all_level_actors.return_value = [actor]
        actor.get_actor_label.return_value = "AI_Biome_test_Surroundings"
        comp = actor.static_mesh_component
        comp.get_editor_property.return_value = True
        water = dict(extended_creek_path=dict(points_m=[(-350, 0), (350, 0)], arc_lengths_m=[0, 700]),
                     extended_water_z_samples_cm=[500, 100])
        def settled(*args):
            yield
            return lambda: True
        with patch.object(v, "_settle", settled), patch.object(v.time, "perf_counter", side_effect=[0., 5.]):
            checks = v._terrain_comparison(ue, None, None, dict(slug="test"), water, {})
            for _ in range(3):
                next(checks)
            comp.set_editor_property.assert_called_with("disallow_nanite", False)
            checks.close()
        comp.set_editor_property.assert_called_with("disallow_nanite", True)

    def test_cinematic_keeps_benchmark_and_sequence_separate(self):
        fly = importlib.import_module(package.__name__ + ".export.ue5_flyover")
        self.assertEqual(fly.sequence_path("tile"), "/Game/AIBiome/tile/LS_tile_Flyover")
        self.assertNotEqual(fly.sequence_path("tile"), fly.sequence_path("tile", creek_cinematic=True))
        water = dict(extended_creek_path=dict(points_m=[(-420, 0), (420, 0)], arc_lengths_m=[0, 840]),
                     extended_water_z_samples_cm=[0, 0])
        benchmark = v.creek_keys(water)
        movie = v.cinematic_creek_keys(water)
        self.assertEqual(benchmark, v.creek_keys(water))
        self.assertEqual(benchmark[-1][0], 30)
        self.assertTrue(all(pos[2] == 6000 for _, pos, _ in benchmark))
        self.assertEqual(movie, v.cinematic_creek_keys(water))
        self.assertEqual(movie[-1][0], 72)
        self.assertTrue(all(turn[0] == 0 and turn[1] < 0 for _, _, turn in movie))
        self.assertTrue(all(a[1][0] < b[1][0] for a, b in zip(movie, movie[1:])))
        heights = [pos[2] for _, pos, _ in movie]
        self.assertGreaterEqual(min(heights), 799)
        self.assertLess(min(heights), 900)
        self.assertGreater(max(heights), 4200)

    def test_probe_cancellation_restores_stream_and_terrain(self):
        ue, terrain, stream = Mock(), Mock(), Mock()
        terrain.get_actor_label.return_value = "AI_Biome_test_Surroundings"
        stream.get_actor_label.return_value = "AI_Biome_test_Stream"
        terrain.static_mesh_component.get_editor_property.return_value = True
        stream.static_mesh_component.is_visible.return_value = True
        ue.get_editor_subsystem.return_value.get_all_level_actors.return_value = [terrain, stream]
        water = dict(extended_creek_path=dict(points_m=[(-350, 0), (350, 0)], arc_lengths_m=[0, 700]),
                     extended_water_z_samples_cm=[500, 100])
        with patch.object(v, "_capture", side_effect=lambda *args: iter([args[-2].stem])):
            probes = v._creek_probes(ue, None, None, Path("."), dict(slug="test", survey_bands=True), water, {})
            self.assertTrue(next(probes).endswith("_high"))
            self.assertTrue(next(probes).endswith("_low"))
            self.assertTrue(next(probes).endswith("_dry"))
            self.assertTrue(next(probes).endswith("_legacy_optics"))
            self.assertTrue(next(probes).endswith("_nanite"))
            probes.close()
        stream.static_mesh_component.set_visibility.assert_called_with(True)
        stream.static_mesh_component.set_material.assert_called_once()
        terrain.static_mesh_component.set_editor_property.assert_called_with("disallow_nanite", True)

    def test_moving_flight_and_frame_budget(self):
        water = dict(extended_creek_path=dict(points_m=[(-360, 0), (0, 0), (380, 0)], arc_lengths_m=[0, 360, 740]),
                     extended_water_z_samples_cm=[500, 300, 100])
        self.assertEqual(v._flight_view(water, {}, 360)["look_at_cm"], [0, 0, 300])
        end = v._flight_view(water, {}, 740)
        self.assertEqual(end["look_at_cm"], [38000, 0, 100])
        self.assertEqual(end["position_cm"][:2], [34800, 0])
        # The eye is 32 m upstream on a reach that drops 200 cm over 380 m.
        self.assertAlmostEqual(end["position_cm"][2], 6000 + 100 + 200 * 32 / 380)
        data = dict(report(), flight_required=True)
        metrics = v._flight_metrics([0.02]*99 + [0.1])
        self.assertAlmostEqual(metrics["low_1pct_fps"], 10)
        self.assertAlmostEqual(metrics["p95_ms"], 20)
        for timing, expected in ((metrics, "PASS"), (v._flight_metrics([0.025]*100), "FAIL")):
            data["performance"]["creek_flight"] = timing
            gates = {g["metric"]: g["status"] for g in r.evaluate_gates(data)}
            self.assertEqual(gates["creek_flight"], expected)

    def test_integrity(self):
        self.assertEqual(worst(r.evaluate_gates(report())), "PASS")
        for field in ("missing_asset_slots", "megaplant_selected", "megaplant_spawned"):
            data = report()
            data[field].append("bad")
            self.assertEqual(worst(r.compare_validation_runs(report(), data)), "FAIL")
        for name in r.SHADERS:
            data = report()
            data["shaders"][name]["errors"] = 1
            self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")
            del data["shaders"][name]
            self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")

    def test_palette(self):
        bad = "/Game/Megaplant_Library/Branch"
        missing, selected = v._palette(dict(slots={"GrassMeshes": ["/lost"]}, missing=[],
                                            ground={"base_color": bad}), lambda p: p == bad)
        self.assertEqual(selected, [bad])
        self.assertIn("GrassMeshes", missing)
        self.assertIn("TreeMeshes", missing)

    def test_density(self):
        for count, expected in [(0, "FAIL"), (100, "PASS"), (6250001, "WARN")]:
            data = report()
            data["slots"]["GrassMeshes"]["tile"].update(count=count, per_m2=count / 62500)
            self.assertEqual(worst(r.evaluate_gates(data)), expected)
        data["slots"]["GrassMeshes"]["tile"]["per_m2"] = -1
        self.assertEqual(worst(r.evaluate_gates(data)), "FAIL")

    def test_count_drift(self):
        for scope in r.AREAS:
            for count, expected in [(110, "PASS"), (80, "WARN"), (121, "FAIL")]:
                data = report()
                data["slots"]["GrassMeshes"][scope].update(count=count, per_m2=count / r.AREAS[scope])
                self.assertEqual(worst(r.compare_validation_runs(report(), data)), expected)
        data["slots"].clear()
        self.assertEqual(worst(r.compare_validation_runs(report(), data)), "FAIL")

    def test_timing(self):
        for ms, absolute, relative in [(21, "PASS", "PASS"), (22, "PASS", "WARN"),
                                       (22.1, "PASS", "FAIL"), (40, "WARN", "FAIL"), (80, "FAIL", "FAIL")]:
            data = report()
            data["performance"]["rock_foliage"].update(ms=ms, fps=1000/ms)
            self.assertEqual(worst(r.evaluate_gates(data)), absolute)
            self.assertEqual(worst(r.compare_validation_runs(report(), data)), relative)

    def test_clearance(self):
        for n, status in [(0, "PASS"), (1, "FAIL"), (3, "FAIL")]:
            sample = r.clearance([(0, 0, 100)], [(65, 0), (0, 99)] + [(3, 4)] * n)
            self.assertEqual(sample["deep_pairs"], n)
            self.assertEqual(sample["min_cm"], -95 if n else -35)
            data = report()
            data["clearance"]["hero"] = sample
            self.assertEqual(worst(r.evaluate_gates(data)), status)
            self.assertEqual(worst(r.compare_validation_runs(report(), data)), "FAIL")

    def test_lock_and_publish(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "run"
            folder.mkdir()
            file = folder / "report.json"
            data = report()
            data["status"], data["gates"] = r.publish(folder, data)
            r._write(file, data)
            path = r.promote_baseline(file, "original")
            with self.assertRaises(FileExistsError):
                r.promote_baseline(file, "original")
            data["missing_asset_slots"] = ["Ground"]
            r._write(file, data)
            with self.assertRaises(ValueError):
                r.promote_baseline(file, "bad")
            r.publish(folder, data, r.read(path))
            self.assertEqual(r.read(folder / "diff.json")["status"], "FAIL")
            self.assertIn("missing_asset_slots", (folder / "summary.md").read_text(encoding="utf-8"))
            self.assertEqual(r.read(path)["missing_asset_slots"], [])


def editor_mock():
    editor = Mock()
    editor.get_pilot_level_actor.return_value = None
    editor.get_level_viewport_camera_info.return_value = ("original", "rotation")
    editor.get_level_viewport_fov.return_value = 70
    editor.editor_get_game_view.return_value = False
    editor.get_active_viewport_config_key.return_value = "view"
    return editor


class Viewport(unittest.TestCase):
    def test_restore_even_if_pose_restore_raises(self):
        editor = editor_mock()
        editor.set_level_viewport_camera_info.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            with v._game_view(editor, "view"):
                pass
        editor.set_level_viewport_fov.assert_called_once_with(70, "view")
        editor.editor_set_game_view.assert_called_with(False, "view")

    def test_tick_abort(self):
        ue, editor = Mock(), editor_mock()
        ue.get_editor_subsystem.return_value = editor
        editor.get_editor_world.return_value.get_name.return_value = "level"
        session = Mock(slug="level")
        views = v.reference.reference_cameras()
        for view in views:
            view.update(position_cm=[0, 0, 0], look_at_cm=[100, 0, 0])
        session.read_recipe.return_value = dict(preset=v.reference.PRESET, cameras=views)
        with (tempfile.TemporaryDirectory() as root, patch.dict(sys.modules, unreal=ue),
              patch.object(v, "_foreground", side_effect=[True, False])):
            ue.Paths.convert_relative_path_to_full.return_value = root
            results = []
            v.run_reference_validation(session, on_done=results.append)
            tick = ue.register_slate_post_tick_callback.call_args.args[0]
            tick(.01)
            self.assertAlmostEqual(editor.set_level_viewport_fov.call_args.args[0], 73.739795, places=4)
            tick(.01)
            editor.set_level_viewport_camera_info.assert_called_with("original", "rotation", "view")
            editor.set_level_viewport_fov.assert_called_with(70, "view")
            editor.editor_set_game_view.assert_called_with(False, "view")
            ue.unregister_slate_post_tick_callback.assert_called_once()
            self.assertIsNone(v._active)
            self.assertEqual(results[0]["environment_mode"], "isolated_reference")

    def test_aerial_camera_offsets_and_probe_restore(self):
        wide = dict(v.reference.reference_cameras()[0], position_cm=[-6500, -5000, 1500],
                    look_at_cm=[0, 0, 530])
        views = v._aerial_views(wide)
        self.assertEqual(views["aerial_60m"]["position_cm"], [-6500, -5000, 6300])
        self.assertEqual(views["aerial_120m"]["position_cm"], [-6500, -5000, 12300])
        self.assertEqual(wide["position_cm"][2], 1500)
        comp, leaf, child_mi, parent_mi = Mock(), Mock(), Mock(), Mock()
        comp.get_editor_property.return_value = 0
        comp.get_lod_distance_scale.return_value = 2.8
        comp.get_num_materials.return_value = 1
        comp.get_material.return_value = child_mi
        child_mi.get_editor_property.return_value = parent_mi
        with patch.object(v.reference, "_cover_components", return_value=[
                ("GrassMeshes", None, comp), ("LeafMeshes", None, leaf)]):
            for key in ("wpo", "lod", "clip"):
                with self.assertRaises(TimeoutError):
                    with v._legacy_cover_setting(Mock(), "level", {}, key):
                        raise TimeoutError()
        self.assertEqual([c.args[0] for c in comp.set_world_position_offset_disable_distance.call_args_list],
                         [3000, 0])
        self.assertEqual([c.args[0] for c in comp.set_lod_distance_scale.call_args_list], [1.65, 2.8])
        self.assertEqual([c.args for c in comp.set_material.call_args_list], [(0, parent_mi), (0, child_mi)])
        self.assertFalse(leaf.mock_calls)

    def test_rich_capture_and_probes_before_timing(self):
        ue, editor, comp, mesh = Mock(), editor_mock(), Mock(), Mock()
        wide = dict(v.reference.reference_cameras()[0], position_cm=[-6500, -5000, 1500],
                    look_at_cm=[0, 0, 530])
        views = {x["id"]: x for x in v.reference.reference_cameras()}
        views["wide_establishing"] = wide
        data = dict(slug="tile", cameras=views, aerial_views=v._aerial_views(wide),
                    performance={}, probe_cover=True, cover_visibility={"lod_scales": {"GrassMeshes": 2.8}})
        comp.get_lod_distance_scale.return_value = 2.8
        comp.get_instance_count.return_value = 123
        comp.get_cull_distances.return_value = (16700, 24200)
        comp.get_editor_property.side_effect = {"world_position_offset_disable_distance": 0,
                                              "evaluate_world_position_offset": True}.get
        mesh.get_name.return_value = "Grass"

        def settle(*args):
            yield
            return lambda: True

        with (patch.object(v.reference, "_cover_components", return_value=[("GrassMeshes", mesh, comp)]),
              patch.object(v, "_settle", settle), patch.object(v, "_inspect", return_value=iter(())),
              patch.object(v, "_png_ready", return_value=True),
              patch.object(v.time, "perf_counter", side_effect=range(40))):
            list(v._passes(ue, editor, "view", Path("run"), {"assets": {"slots": {}}}, data))
        shots = [Path(c.args[2]).stem for c in ue.AutomationLibrary.take_high_res_screenshot.call_args_list]
        self.assertEqual(shots, [*views, "aerial_60m", "aerial_120m", "wide_legacy_wpo", "wide_legacy_lod"])
        self.assertEqual(list(data["performance"]), [*r.TIMED, "aerial_60m", "aerial_120m"])
        self.assertEqual(data["cover_components"][0]["count"], 123)
        self.assertEqual(data["cover_components"][0]["cull_cm"], [16700, 24200])

    def test_separate_passes(self):
        ue, editor = Mock(), editor_mock()
        moves = []

        def settle(_ue, _editor, _key, view):
            moves.append(view["id"])
            yield
            return lambda: True

        data = dict(slug="level", cameras={x["id"]: x for x in v.reference.reference_cameras()}, performance={})
        with (patch.object(v, "_settle", settle), patch.object(v, "_inspect", return_value=iter(())),
              patch.object(v, "_png_ready", return_value=True),
              patch.object(v.time, "perf_counter", side_effect=range(20))):
            list(v._passes(ue, editor, "view", Path("run"), {"assets": {}}, data))
        self.assertEqual(moves, list(data["cameras"]) + list(r.TIMED))
        calls = ue.AutomationLibrary.take_high_res_screenshot.call_args_list
        self.assertEqual([c.args for c in calls], [(1920, 1080, str(Path("run") / (k+".png"))) for k in data["cameras"]])
        self.assertEqual(list(data["performance"]), list(r.TIMED))
        editor.set_level_viewport_camera_info.assert_called_once_with("original", "rotation", "view")

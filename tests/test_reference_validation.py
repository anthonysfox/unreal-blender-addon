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
            v.run_reference_validation(session)
            tick = ue.register_slate_post_tick_callback.call_args.args[0]
            tick(.01)
            self.assertAlmostEqual(editor.set_level_viewport_fov.call_args.args[0], 73.739795, places=4)
            tick(.01)
            editor.set_level_viewport_camera_info.assert_called_with("original", "rotation", "view")
            editor.set_level_viewport_fov.assert_called_with(70, "view")
            editor.editor_set_game_view.assert_called_with(False, "view")
            ue.unregister_slate_post_tick_callback.assert_called_once()
            self.assertIsNone(v._active)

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

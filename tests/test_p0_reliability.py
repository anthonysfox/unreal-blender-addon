"""Offline Slate, toolset and vision regression tests."""
import importlib.util
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def load(name):
    path = Path(__file__).resolve().parents[1] / "ai_biome_composer" / "export" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vision = load("ue5_critique")
studio = load("ue5_studio_controller")
sky = load("ue5_sky")


class Reliability(unittest.TestCase):
    def setUp(self):
        self.ue = Mock()
        self.enterContext(patch.dict(sys.modules, unreal=self.ue))
        self.ticks = []
        self.ue.register_slate_post_tick_callback.side_effect = lambda fn: self.ticks.append(fn) or fn
        self.ue.unregister_slate_post_tick_callback.side_effect = self.ticks.remove
        self.done = Mock()
        self.clock = self.enterContext(patch.object(studio.time, "monotonic", return_value=0))
        self.session = studio.StudioSession("wood")

    def test_optional_sky_uses_registry_without_unmounted_asset_errors(self):
        lookup = self.ue.AssetRegistryHelpers.get_asset_registry.return_value.get_assets_by_package_name
        lookup.side_effect = [[], [], [], [object()], [object()]]
        self.assertFalse(sky.is_installed(self.ue))
        self.assertEqual(sky.class_path(self.ue, sky.SKY_CLASS), f"/UltraDynamicSky/Blueprints/{sky.SKY_CLASS}")
        self.assertEqual(sky.class_path(self.ue, sky.SKY_CLASS), f"/Game/UltraDynamicSky/Blueprints/{sky.SKY_CLASS}")
        self.ue.EditorAssetLibrary.does_asset_exist.assert_not_called()

    def capture(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ue.Paths.convert_relative_path_to_full.return_value = str(root)
        self.session.scan_level = Mock(return_value={"slug": "wood", "state": {"water_opacity": 0.6}})
        self.session.sky_state = Mock(return_value={"sky": {"hour": 9, "fog": 1}})
        self.session.set_sky = Mock()
        self.session.apply_water_patch = Mock()
        self.http = self.enterContext(patch.object(vision.urllib.request, "urlopen"))
        self.shot = self.ue.AutomationLibrary.take_high_res_screenshot
        self.shot.return_value = None
        vision.capture_and_critique(self.ue, self.session, "wood", "test", self.done, is_current=lambda: True)
        return Path(self.shot.call_args.args[2])

    def test_fresh_complete_frame_and_slate_only_apply(self):
        image = self.capture()
        image.with_name("critique_frame.png").write_bytes(b"old")
        tick = self.ticks[0]
        tick(0)
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        tick(0)
        self.http.assert_not_called()
        image.write_bytes(image.read_bytes() + b"IEND\xaeB\x60\x82")
        response = self.http.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"choices": [{"message": {
            "content": '{"sky":{"hour":11},"lookdev":{"water_opacity":0.8}}'
        }}]}).encode()
        threads = []
        thread = threading.Thread

        def launch(**kwargs):
            threads.append(thread(**kwargs))
            return threads[-1]

        with patch.object(threading, "Thread", side_effect=launch):
            tick(0)
            threads[0].join(3)
        self.session.set_sky.assert_not_called()
        self.assertIn('"water_opacity": 0.6', json.loads(self.http.call_args.args[0].data)["messages"][0]["content"][0]["text"])
        tick(0)
        self.session.set_sky.assert_called_once_with({"hour": 11, "fog": 1})
        self.session.apply_water_patch.assert_called_once_with("wood", {"water_opacity": 0.8})
        self.assertFalse(image.exists())
        self.assertFalse(self.ticks)
        self.assertEqual(self.done.call_args.args[1], "")

    def test_capture_timeout(self):
        image = self.capture()
        self.clock.return_value = 21
        with patch.object(threading, "Thread") as thread:
            self.ticks[0](0)
            thread.assert_called_once_with(target=vision._discard_late_capture, args=(image,), daemon=True)
            thread.return_value.start.assert_called_once()
        self.assertIn("timed out", self.done.call_args.args[1])
        self.http.assert_not_called()
        self.assertFalse(self.ticks)

    def test_delayed_capture_cleanup_only_removes_its_own_file(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        image = folder / "late.png"
        other = folder / "other.png"
        other.touch()
        with patch.object(threading, "Event") as event:
            wait = event.return_value.wait
            wait.side_effect = lambda seconds: image.touch() if wait.call_count == 2 else None
            vision._discard_late_capture(image)
            self.assertEqual(wait.call_count, 2)
        self.assertFalse(image.exists())
        self.assertTrue(other.exists())

    def test_changed_biome_discards_capture(self):
        self.capture()
        self.session.slug = "other"
        with patch.object(threading, "Thread"):
            self.ticks[0](0)
        self.assertIn("discarded", self.done.call_args.args[1])
        self.http.assert_not_called()
        self.assertFalse(self.ticks)

    def test_water_patch_only_touches_requested_scalar(self):
        water = Mock()
        self.session._biome_materials = Mock(return_value=(None, water))
        self.ue.ScopedEditorTransaction.return_value = unittest.mock.MagicMock()
        self.session.apply_water_patch("wood", {"water_opacity": 0.5, "density_scale": 2})
        self.ue.MaterialEditingLibrary.set_material_instance_scalar_parameter_value.assert_called_once_with(
            water, "Opacity", 0.5)

    def test_toolset_timeout_and_bad_handle_do_not_drop_success(self):
        stalled, broken, good = Mock(), Mock(), Mock()
        stalled.get_editor_property.return_value = False
        broken.get_editor_property.side_effect = RuntimeError("bad handle")
        good.get_editor_property.side_effect = [True, "ready", ""]
        self.ue.ToolsetRegistry.execute_tool.side_effect = [stalled, broken, good]
        runner = studio.ToolsetAsyncRunner(timeout_seconds=10)
        for _ in range(3):
            runner.run("Fab", "Search", {}, self.done)
        self.ticks[0](0)
        self.assertIn("bad handle", self.done.call_args_list[0].args[1])
        self.done.assert_called_with("ready", "")
        self.clock.return_value = 11
        self.ticks[0](0)
        self.assertIn("timed out", self.done.call_args.args[1])
        self.assertFalse(self.ticks)

    def test_scatter_error_and_empty_generation_are_unconfirmed(self):
        for status in (Mock(side_effect=RuntimeError("deleted")), Mock(return_value=("pcg", True, 0))):
            self.clock.return_value = 0
            self.session._scatter_status = status
            self.session.watch_scatter("wood", self.done)
            self.clock.return_value = 50
            self.ticks[0](0)
            self.done.assert_called_once_with(None)
            self.done.reset_mock()
            self.assertFalse(self.ticks)

    def test_partitioned_generation_has_no_volume_count(self):
        component = Mock()
        component.get_editor_property.return_value = True
        self.session._scatter_status = Mock(return_value=(component, True, 0))
        self.session.watch_scatter("wood", self.done)
        self.ticks[0](0)
        self.clock.return_value = 10
        self.ticks[0](0)
        self.done.assert_called_once_with(0)
        self.assertFalse(self.ticks)

    def test_overlapping_background_results_keep_tick_alive(self):
        with patch.object(studio.threading, "Thread"):
            for _ in range(2):
                self.session._run_background([], "", {}, "", self.done)
        for name in ("first", "second"):
            self.session._bg_done.append((self.done, name, ""))
            self.ticks[0](0)
            self.done.assert_called_with(name, "")
        self.assertFalse(self.ticks)

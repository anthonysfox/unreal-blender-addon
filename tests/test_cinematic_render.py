"""Offline CineCamera, Sequencer and MRQ tests using simulated UE editor APIs."""
import importlib
import math
from pathlib import Path
import struct
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

pkg = ModuleType("cine_test_package")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "ai_biome_composer")]
sys.modules[pkg.__name__] = pkg
cine = importlib.import_module(pkg.__name__ + ".export.ue5_cinematic_render")


def recipe():
    reference = cine.validation.reference
    views = reference.reference_cameras()
    for v in views:
        v["position_cm"] = [p * 100 for p in v["position_m"]]
        v["look_at_cm"] = [p * 100 for p in v["look_at_m"]]
        v["look_at_cm"][2] += 85  # Target terrain is higher than camera terrain.
    return dict(preset=reference.PRESET, cameras=views)


def editor():
    ue = Mock()
    ue.CineCameraActor = type("CineCameraActor", (), {})
    ue.Vector = lambda *args: args
    ue.IntPoint = lambda *args: args
    ue.SoftObjectPath = lambda path: path
    ue.DirectoryPath = SimpleNamespace
    ue.get_editor_subsystem.return_value.is_rendering.return_value = False
    ue.get_editor_subsystem.return_value.get_all_level_actors.return_value = []
    ue.get_editor_subsystem.return_value.get_editor_world.return_value.get_name.return_value = "tile"
    ue.EditorAssetLibrary.does_asset_exist.return_value = False
    jobs = []

    def allocate(cls):
        job = Mock()
        job.settings = {getattr(ue, key): Mock() for key in cine.MRQ_CLASSES}
        job.get_configuration.return_value.find_or_add_setting_by_class.side_effect = job.settings.__getitem__
        jobs.append(job)
        return job

    ue.MoviePipelineQueue.return_value.allocate_new_job.side_effect = allocate
    return ue, jobs


class Cameras(unittest.TestCase):
    def test_lenses_and_terrain_relative_focus(self):
        data = recipe()
        plans = cine.camera_plans(data)
        self.assertEqual([p["focal_length_mm"] for p in plans.values()], [24, 35, 40, 50, 50])
        self.assertEqual([p["aperture"] for p in plans.values()], [8, 8, 5.6, 3.5, 4])
        wide = plans["wide_establishing"]
        self.assertEqual(wide["position_cm"], [-6500, -5000, 1200])
        self.assertAlmostEqual(wide["focus_cm"], math.sqrt(6500**2 + 5000**2 + 815**2))
        data["cameras"][0]["focal_length_mm"] = 50
        with self.assertRaises(ValueError):
            cine.camera_plans(data)

    def test_spawn_and_reuse(self):
        ue, _ = editor()
        actors = Mock()
        plan = cine.camera_plans(recipe())["rock_foliage"]
        actor = cine._camera(ue, actors, {}, "tile", plan)
        actor.set_actor_label.assert_called_once_with("AIBiome_tile_rock_foliage")
        lens = actor.get_cine_camera_component.return_value
        props = lens.get_editor_property.return_value
        props.set_editor_property.assert_has_calls([call("sensor_width", 36.), call("sensor_height", 24.),
                                                   call("focus_method", ue.CameraFocusMethod.MANUAL),
                                                   call("manual_focus_distance", plan["focus_cm"])])
        lens.set_editor_property.assert_any_call("current_focal_length", 50.)
        lens.set_editor_property.assert_any_call("current_aperture", 4.)
        cine._camera(ue, actors, {"AIBiome_tile_rock_foliage": actor}, "tile", plan)
        self.assertEqual(actors.spawn_actor_from_class.call_count, 1)
        actor.set_actor_location_and_rotation.assert_called_once()


class Stills(unittest.TestCase):
    def test_preflight_before_spawn(self):
        with patch.dict(sys.modules, unreal=SimpleNamespace()):
            with self.assertRaisesRegex(RuntimeError, "Edit > Plugins.*Movie Render Queue.*restart"):
                cine.render_reference_stills()
        ue, jobs = editor()
        ue.get_editor_subsystem.return_value.is_rendering.return_value = True
        with patch.dict(sys.modules, unreal=ue), self.assertRaisesRegex(RuntimeError, "Wait"):
            cine.render_reference_stills()
        self.assertFalse(jobs)

    def test_queue_and_completion(self):
        for resolution, size in (("1080p", (1920, 1080)), ("4k", (3840, 2160))):
            with self.subTest(resolution=resolution), tempfile.TemporaryDirectory() as tmp:
                ue, jobs = editor()
                session = Mock(slug="tile")
                session.read_recipe.return_value = recipe()
                ue.Paths.convert_relative_path_to_full.return_value = tmp
                seq = ue.AssetToolsHelpers.get_asset_tools.return_value.create_asset.return_value
                binding = seq.add_spawnable_from_instance.return_value
                track = binding.add_track.return_value.add_section.return_value
                track.get_all_channels.return_value = [Mock() for _ in range(9)]
                camera = ue.get_editor_subsystem.return_value.spawn_actor_from_class.return_value
                camera.get_actor_location.return_value = SimpleNamespace(x=1, y=2, z=3)
                camera.get_actor_rotation.return_value = SimpleNamespace(roll=0, yaw=4, pitch=5)
                with patch.dict(sys.modules, unreal=ue), patch.object(cine, "_active", None):
                    folder = cine.render_reference_stills("test", resolution=resolution, session=session)
                    self.assertEqual(folder, Path(tmp) / "AIBiome" / "validation" / "test" / "mrq")
                    self.assertEqual(seq.set_playback_end.call_args_list, [call(1)] * 5)
                    cut = seq.add_track.return_value.add_section.return_value
                    self.assertEqual(cut.set_range.call_args_list, [call(0, 1)] * 5)
                    self.assertEqual(cut.set_camera_binding_id.call_count, 5)
                    self.assertEqual([job.job_name for job in jobs], list(cine.APERTURES))
                    self.assertIsNotNone(cine._active)
                    subsystem = ue.get_editor_subsystem.return_value
                    executor = ue.MoviePipelinePIEExecutor.return_value
                    subsystem.render_queue_instance_with_executor_instance.assert_called_once_with(
                        ue.MoviePipelineQueue.return_value, executor)
                    subsystem.get_queue.assert_not_called()
                    ue.SystemLibrary.execute_console_command.assert_not_called()
                    for job in jobs:
                        output = job.settings[ue.MoviePipelineOutputSetting]
                        self.assertEqual(output.output_resolution, size)
                        self.assertEqual(output.output_directory.path, folder.as_posix())
                        self.assertEqual(output.file_name_format, job.job_name + ".{frame_number}")
                        aa = job.settings[ue.MoviePipelineAntiAliasingSetting]
                        values = dict(c.args for c in aa.set_editor_property.call_args_list)
                        self.assertEqual(values["spatial_sample_count"], 8)
                        self.assertEqual(values["temporal_sample_count"], 1)
                        self.assertTrue(values["render_warm_up_frames"])
                        self.assertEqual(values["engine_warm_up_count"], 32)
                        self.assertEqual(values["render_warm_up_count"], 32)
                        cv = job.settings[ue.MoviePipelineConsoleVariableSetting]
                        overrides = dict(c.args for c in cv.add_or_update_console_variable.call_args_list)
                        self.assertEqual(overrides["r.ViewDistanceScale"], 1.2)
                        self.assertEqual(overrides["r.ForceLOD"], 0)
                        self.assertEqual(overrides["foliage.ForceLOD"], 0)
                        self.assertEqual(overrides["foliage.DitheredLOD"], 0)
                        self.assertEqual(overrides["r.StaticMeshLODDistanceScale"], 0.5)
                        self.assertEqual(overrides["foliage.LODDistanceScale"], 2)
                        self.assertEqual(overrides["r.Nanite"], 1)
                        self.assertEqual(overrides["r.Nanite.MaxPixelsPerEdge"], 0.65)
                        self.assertNotIn("r.Nanite.ProxyRenderMode", overrides)
                        self.assertNotIn("r.Nanite.Foliage", overrides)
                        self.assertFalse(job.settings[ue.MoviePipelineGameOverrideSetting].use_lod_zero)
                        self.assertLess(overrides["r.Shadow.Virtual.ResolutionLodBiasDirectional"], 0)
                        self.assertIn("r.Lumen.Reflections.DownsampleFactor", overrides)
                        self.assertIn("r.Lumen.ScreenProbeGather.DownsampleFactor", overrides)
                        header = b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", *size)
                        (folder / (job.job_name + ".0000.png")).write_bytes(header + b"IEND" + bytes(4))
                    finish = executor.on_executor_finished_delegate.add_callable_unique.call_args.args[0]
                    finish(executor, True)
                    ue.log_error.assert_not_called()
                    self.assertIsNone(cine._active)
                    self.assertEqual({p.name for p in folder.iterdir()}, {n + ".png" for n in cine.APERTURES})

    def test_no_overwrite_of_unrelated_sequence(self):
        ue, _ = editor()
        ue.EditorAssetLibrary.does_asset_exist.return_value = True
        with self.assertRaisesRegex(RuntimeError, "unmarked"):
            cine._still_sequence(ue, "tile", "forest_edge", Mock())
        ue.EditorAssetLibrary.save_loaded_asset.assert_not_called()

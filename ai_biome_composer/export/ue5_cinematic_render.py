"""Reference clearing cameras and asynchronous, isolated UE 5.9 MRQ still jobs."""

from datetime import datetime, timezone
import math
from pathlib import Path
import re

from . import ue5_reference_validation as validation

APERTURES = {"wide_establishing": 8.0, "clearing_canopy": 8.0, "forest_edge": 5.6,
             "trunk_contact": 3.5, "rock_foliage": 4.0}
WATER_APERTURES = {"stream_bank": 4.0}
RESOLUTIONS = {"1080p": (1920, 1080), "4k": (3840, 2160)}
SAMPLES = dict(spatial_sample_count=8, temporal_sample_count=1, engine_warm_up_count=32,
               render_warm_up_count=32, render_warm_up_frames=True, use_camera_cut_for_warm_up=False)
RENDER_CVARS = {
    "r.Shadow.Virtual.ResolutionLodBiasDirectional": -2.0,
    "r.Lumen.ScreenProbeGather.DownsampleFactor": 8.0,
    "r.Lumen.Reflections.DownsampleFactor": 1.0,
    # ISM/HISM end cull distance uses ViewDistanceScale. Foliage CullDistanceScale caps at 1.
    "r.ViewDistanceScale": 1.2,
    # UE 5.9 discrete meshes and HISM use opposite distance scale conventions.
    "r.ForceLOD": 0.0,
    "foliage.ForceLOD": 0.0,
    "foliage.DitheredLOD": 0.0,
    "r.StaticMeshLODDistanceScale": 0.5,
    "foliage.LODDistanceScale": 2.0,
    # Nanite has its own screen-space error target. ProxyRenderMode would
    # hide unsupported meshes, and r.Nanite.Foliage is read-only at runtime.
    "r.Nanite": 1.0,
    "r.Nanite.MaxPixelsPerEdge": 0.65,
}
MRQ_CLASSES = ("MoviePipelineQueueSubsystem", "MoviePipelinePIEExecutor", "MoviePipelineQueue",
               "MoviePipelineExecutorJob", "MoviePipelineOutputSetting", "MoviePipelineDeferredPassBase",
               "MoviePipelineImageSequenceOutput_PNG", "MoviePipelineAntiAliasingSetting",
               "MoviePipelineConsoleVariableSetting", "MoviePipelineGameOverrideSetting",
               "MoviePipelineTextureStreamingMethod")
PLUGIN_HELP = ("Movie Render Queue is unavailable. In Unreal Editor, open Edit > Plugins, "
               "enable Movie Render Queue (MovieRenderPipeline), restart the editor, "
               "then run render_reference_stills() again.")
SEQUENCE_TAG = "AIBiome.GeneratedStill"
_active = None


def camera_plans(recipe):
    """Use the tile's saved world anchors, including the terrain height at each endpoint."""
    plans = {}
    for name, view in validation._views(recipe).items():
        distance = math.dist(view["position_cm"], view["look_at_cm"])
        if not math.isfinite(distance) or distance <= 0:
            raise ValueError(f"Invalid focus anchor for {name}")
        aperture = APERTURES.get(name, WATER_APERTURES.get(name, 4.0))
        plans[name] = dict(view, focus_cm=distance, aperture=aperture, sensor_height_mm=24.0)
    return plans


def _publish_stills(folder, names, size):
    # UE requires a frame token even on one-frame PNG jobs. Publish only complete batches.
    files = []
    for name in names:
        frames = list(folder.glob(name + ".*.png"))
        if len(frames) != 1 or not validation._png_ready(frames[0], size):
            raise RuntimeError(f"Expected one complete {size} PNG for {name} in {folder}")
        files.append((frames[0], folder / (name + ".png")))
    for src, dst in files:
        src.rename(dst)


# ---- Unreal side ----

def _preflight(ue):
    if any(getattr(ue, name, None) is None for name in MRQ_CLASSES):
        raise RuntimeError(PLUGIN_HELP)
    subsystem = ue.get_editor_subsystem(ue.MoviePipelineQueueSubsystem)
    if not subsystem:
        raise RuntimeError(PLUGIN_HELP)
    if not hasattr(ue, "MovieSceneSequenceExtensions"):
        raise RuntimeError("Enable Sequencer Scripting in Edit > Plugins and restart Unreal Editor.")
    if subsystem.is_rendering() or _active is not None or validation._active is not None:
        raise RuntimeError("Wait for the active render or reference validation to finish.")
    return subsystem


def _camera(ue, actors, existing, slug, plan):
    label = f"AIBiome_{slug}_{plan['id']}"
    location = ue.Vector(*plan["position_cm"])
    rotation = ue.MathLibrary.find_look_at_rotation(location, ue.Vector(*plan["look_at_cm"]))
    actor = existing.get(label)
    if actor is None:
        actor = actors.spawn_actor_from_class(ue.CineCameraActor, location, rotation)
        actor.set_actor_label(label)
        actor.set_folder_path(f"AI_Biome/{slug}/Cameras")
    else:
        actor.set_actor_location_and_rotation(location, rotation, False, True)
    lens = actor.get_cine_camera_component()
    film = lens.get_editor_property("filmback")
    film.set_editor_property("sensor_width", float(plan["sensor_width_mm"]))
    film.set_editor_property("sensor_height", plan["sensor_height_mm"])
    lens.set_editor_property("filmback", film)
    # Preserve horizontal field of view while cropping 3:2 to the 16:9 output.
    lens.set_editor_property("constrain_aspect_ratio", False)
    lens.set_editor_property("override_aspect_ratio_axis_constraint", True)
    lens.set_editor_property("current_focal_length", float(plan["focal_length_mm"]))
    lens.set_editor_property("current_aperture", plan["aperture"])
    focus = lens.get_editor_property("focus_settings")
    focus.set_editor_property("focus_method", ue.CameraFocusMethod.MANUAL)
    focus.set_editor_property("manual_focus_distance", plan["focus_cm"])
    focus.set_editor_property("focus_offset", 0.0)
    focus.set_editor_property("smooth_focus_changes", False)
    lens.set_editor_property("focus_settings", focus)
    return actor


def _still_sequence(ue, slug, name, camera):
    """One generated cut per job. A spawnable copy works without saving the editor level."""
    folder = f"/Game/AIBiome/{slug}/Stills"
    asset = f"LS_{slug}_{name}"
    path = f"{folder}/{asset}"
    eal = ue.EditorAssetLibrary
    if eal.does_asset_exist(path):
        sequence = eal.load_asset(path)
        if not sequence or eal.get_metadata_tag(sequence, SEQUENCE_TAG) != name:
            raise RuntimeError(f"Refusing to replace an unmarked sequence at {path}")
        for track in sequence.get_tracks():
            sequence.remove_track(track)
        for binding in sequence.get_bindings():
            binding.remove()
    else:
        sequence = ue.AssetToolsHelpers.get_asset_tools().create_asset(
            asset, folder, ue.LevelSequence, ue.LevelSequenceFactoryNew())
        if not sequence:
            raise RuntimeError(f"Cannot create {path}")
        eal.set_metadata_tag(sequence, SEQUENCE_TAG, name)
    sequence.set_display_rate(ue.FrameRate(24, 1))
    sequence.set_playback_start(0)
    sequence.set_playback_end(1)
    # The 5.9 editor subsystem equivalent requires opening a Sequencer tab.
    binding = sequence.add_spawnable_from_instance(camera)
    transform = binding.add_track(ue.MovieScene3DTransformTrack).add_section()
    transform.set_range(0, 1)
    p, r = camera.get_actor_location(), camera.get_actor_rotation()
    for channel, value in zip(transform.get_all_channels(), (p.x, p.y, p.z, r.roll, r.pitch, r.yaw, 1., 1., 1.)):
        channel.set_default(float(value))
    cut = sequence.add_track(ue.MovieSceneCameraCutTrack).add_section()
    cut.set_range(0, 1)
    cut.set_camera_binding_id(sequence.get_binding_id(binding))
    if not eal.save_loaded_asset(sequence, False):
        raise RuntimeError(f"Cannot save {path}")
    return sequence.get_path_name()


def _queue(ue, map_path, sequences, folder, size):
    queue = ue.MoviePipelineQueue()
    for name, path in sequences.items():
        job = queue.allocate_new_job(ue.MoviePipelineExecutorJob)
        job.job_name = name
        job.map = ue.SoftObjectPath(map_path)
        job.sequence = ue.SoftObjectPath(path)
        setting = job.get_configuration().find_or_add_setting_by_class
        output = setting(ue.MoviePipelineOutputSetting)
        output.output_directory = ue.DirectoryPath(path=folder.as_posix())
        output.output_resolution = ue.IntPoint(*size)
        output.file_name_format = name + ".{frame_number}"
        output.flush_disk_writes_per_shot = True
        setting(ue.MoviePipelineDeferredPassBase)
        setting(ue.MoviePipelineImageSequenceOutput_PNG)
        aa = setting(ue.MoviePipelineAntiAliasingSetting)
        for key, value in SAMPLES.items():
            aa.set_editor_property(key, value)
        aa.override_anti_aliasing = True
        aa.anti_aliasing_method = ue.AntiAliasingMethod.AAM_NONE
        # Keep streaming on. Only the CVar setting should save/restore ForceLOD,
        # since the Game Overrides LOD-zero switch also writes those variables.
        game = setting(ue.MoviePipelineGameOverrideSetting)
        game.texture_streaming = ue.MoviePipelineTextureStreamingMethod.NONE
        game.cinematic_quality_settings = False
        game.use_lod_zero = False
        game.override_view_distance_scale = False
        game.use_high_quality_shadows = False
        cvars = setting(ue.MoviePipelineConsoleVariableSetting)
        for key, value in RENDER_CVARS.items():
            if not cvars.add_or_update_console_variable(key, value):
                raise RuntimeError(f"Cannot configure MRQ override {key}")
    return queue


def render_reference_stills(run_id=None, *, resolution="1080p", session=None):
    """Return the output directory immediately. Optionally share a completed validation run ID."""
    import unreal as ue
    global _active
    subsystem = _preflight(ue)
    if resolution not in RESOLUTIONS:
        raise ValueError("resolution must be '1080p' or '4k'")
    size = RESOLUTIONS[resolution]
    world = ue.get_editor_subsystem(ue.UnrealEditorSubsystem).get_editor_world()
    slug = world.get_name()
    if session is None:
        session = validation.reference._load_sibling("ue5_studio_controller").StudioSession(slug)
    if session.slug and session.slug != slug:
        raise ValueError("Studio selection differs from the open level")
    plans = camera_plans(session.read_recipe(slug) or {})
    if run_id is None:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    if not re.fullmatch(r"[\w-]+", run_id):
        raise ValueError("Use a simple validation run ID")
    saved = Path(ue.Paths.convert_relative_path_to_full(ue.Paths.project_saved_dir()))
    folder = saved / "AIBiome" / "validation" / run_id / "mrq"
    report = folder.parent / "report.json"
    if report.exists() and validation.reports.read(report)["slug"] != slug:
        raise ValueError("Validation run belongs to a different level")
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError(f"Use a new run ID to preserve existing captures in {folder}")
    actors = ue.get_editor_subsystem(ue.EditorActorSubsystem)
    existing = {a.get_actor_label(): a for a in actors.get_all_level_actors() if isinstance(a, ue.CineCameraActor)}
    sequences = {}
    for name, plan in plans.items():
        camera = _camera(ue, actors, existing, slug, plan)
        sequences[name] = _still_sequence(ue, slug, name, camera)
    queue = _queue(ue, world.get_path_name(), sequences, folder, size)
    folder.mkdir(parents=True, exist_ok=True)
    executor = ue.MoviePipelinePIEExecutor(subsystem)

    def finished(_executor, success):
        global _active
        try:
            if not success:
                raise RuntimeError("MRQ failed or was cancelled")
            _publish_stills(folder, plans, size)
            ue.log(f"Reference stills complete — {folder}")
        except Exception as exc:
            ue.log_error(f"Reference stills failed — {exc} ({folder})")
        finally:
            _active = None

    executor.on_executor_finished_delegate.add_callable_unique(finished)
    _active = (queue, executor, finished)
    try:
        subsystem.render_queue_instance_with_executor_instance(queue, executor)
    except Exception:
        _active = None
        raise
    return folder

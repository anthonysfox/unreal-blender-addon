"""Animated camera flights over a biome, as a Level Sequence that can be played, edited and rendered.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal). Units are cm and degrees.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable

Height = Callable[[float, float], "float | None"]
Key = tuple[float, tuple[float, float, float], tuple[float, float, float]]  # seconds, place, (roll, pitch, yaw)

STYLES = ("Sweep in", "Orbit", "Follow the valley")
FPS = 30
KEY_SECONDS = 0.5
CLEARANCE_CM = 1800.0  # above the ground, and above the trees where there are any
TREE_CM = 2300.0
FOCAL_MM = 22.0
VALLEY_CM_PER_S = 1500.0  # an unhurried drone; faster smears what is near and outruns falling snow and rain


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _smooth(values: list[float], radius: int) -> list[float]:
    n = len(values)
    out = []
    for i in range(n):
        near = values[max(0, i - radius):min(n, i + radius + 1)]
        out.append(sum(near) / len(near))
    return out


def ground_below(height: Height, x: float, y: float, radius: float, floor: float) -> float:
    """Highest ground or water in a small circle, so a ridge beside the camera counts too."""
    top = floor
    for ring, count in ((0.0, 1), (0.5, 6), (1.0, 8)):
        for k in range(count):
            a = 2.0 * math.pi * k / count
            z = height(x + math.cos(a) * radius * ring, y + math.sin(a) * radius * ring)
            if z is not None and z > top:
                top = z
    return top


def valley_line(height: Height, reach: float, floor: float) -> list[tuple[float, float]]:
    """The lowest smooth way across the land through the tile: along a river where there is one."""
    steps, lanes = 41, 33
    best: tuple[float, list[tuple[float, float]]] | None = None
    for turn in range(4):
        a = math.pi * turn / 4.0
        along, side = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))

        def at(i: int, j: int) -> tuple[float, float]:
            u, v = reach * (2.0 * i / (steps - 1) - 1.0), 0.55 * reach * (2.0 * j / (lanes - 1) - 1.0)
            return along[0] * u + side[0] * v, along[1] * u + side[1] * v

        def price(i: int, j: int) -> float:
            x, y = at(i, j)
            z = height(x, y)
            # Stay near the tile halfway through, whatever the rest of the route does.
            pull = 0.22 * abs(2.0 * j / (lanes - 1) - 1.0) * reach * math.exp(-((i - steps // 2) / 4.0) ** 2)
            return (1.0e6 if z is None else max(z, floor) - floor) + pull

        cost = [price(0, j) for j in range(lanes)]
        back: list[list[int]] = []
        for i in range(1, steps):
            row, came = [], []
            for j in range(lanes):
                k = min(range(max(0, j - 2), min(lanes, j + 3)), key=lambda q: cost[q] + 260.0 * abs(q - j))
                row.append(cost[k] + 260.0 * abs(k - j) + price(i, j))
                came.append(k)
            cost = row
            back.append(came)
        j = min(range(lanes), key=lambda q: cost[q])
        total, line = cost[j], [j]
        for came in reversed(back):
            line.append(came[line[-1]])
        line.reverse()
        if best is None or total < best[0]:
            best = (total, [at(i, lane) for i, lane in enumerate(line)])
    assert best is not None
    xs, ys = (_smooth(_smooth([p[k] for p in best[1]], 2), 2) for k in (0, 1))
    return list(zip(xs, ys))


def _along(line: list[tuple[float, float]], t: float) -> tuple[float, float]:
    """Point at share ``t`` of a polyline's length, rounded with Catmull-Rom."""
    f = max(0.0, min(1.0, t)) * (len(line) - 1)
    i = min(int(f), len(line) - 2)
    u = f - i
    p = [line[max(0, min(len(line) - 1, i + k))] for k in (-1, 0, 1, 2)]
    return tuple(0.5 * (2 * p[1][a] + (p[2][a] - p[0][a]) * u + (2 * p[0][a] - 5 * p[1][a] + 4 * p[2][a] - p[3][a]) * u * u  # type: ignore[return-value]
                        + (3 * p[1][a] - p[0][a] - 3 * p[2][a] + p[3][a]) * u ** 3) for a in (0, 1))


def _stretch(line: list[tuple[float, float]], length: float) -> tuple[float, float]:
    """Shares of the line where a piece this long starts and ends, with the tile's middle just past halfway."""
    runs = [0.0]
    for a, b in zip(line, line[1:]):
        runs.append(runs[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    if length >= runs[-1]:
        return 0.0, 1.0
    near = runs[min(range(len(line)), key=lambda i: math.hypot(*line[i]))]
    start = max(0.0, min(runs[-1] - length, near - 0.55 * length))

    def share(run: float) -> float:
        i = max(k for k in range(len(runs) - 1) if runs[k] <= run)
        return (i + (run - runs[i]) / ((runs[i + 1] - runs[i]) or 1.0)) / (len(line) - 1)

    return share(start), share(start + length)


def flyover(height: Height, style: str, seconds: float, *, reach: float, tile: float, water_z: float | None = None,
            wooded: bool = False, heading: float = 45.0) -> list[Key]:
    """Camera keys for one flight. ``reach``: how far out the land is known. ``tile``: half the tile's width."""
    if style not in STYLES:
        raise ValueError(f"Unknown flight: {style}")
    floor = water_z if water_z is not None else -1.0e9
    middle = ground_below(height, 0.0, 0.0, tile * 0.4, floor)
    clear = CLEARANCE_CM + (TREE_CM if wooded else 0.0)
    count = max(8, int(round(seconds / KEY_SECONDS)) + 1)
    far = reach * 0.9
    a0 = math.radians(heading)
    line: list[tuple[float, float]] = []
    first, last = 0.0, 1.0
    if style == "Follow the valley":
        line = valley_line(height, far, floor)
        first, last = _stretch(line, VALLEY_CM_PER_S * seconds)
    elif style == "Sweep in":
        ahead, side = (math.cos(a0), math.sin(a0)), (-math.sin(a0), math.cos(a0))
        line = [(ahead[0] * u * far + side[0] * v * far, ahead[1] * u * far + side[1] * v * far)
                for u, v in ((-1.0, 0.16), (-0.72, 0.2), (-0.42, 0.06), (-0.16, -0.05), (0.1, 0.0), (0.4, 0.12), (0.72, 0.1))]

    flat, want = [], []
    for k in range(count + 2):  # two more than needed, so the last key still has something to look toward
        t = k / (count - 1)
        if style == "Orbit":
            turn, out = a0 + math.pi + math.radians(300.0) * t, min(far, max(tile * 1.5, reach * (0.42 - 0.17 * _ease(t))))
            flat.append((math.cos(turn) * out, math.sin(turn) * out))
            want.append(middle + tile * (1.5 - 0.75 * _ease(t)))
        else:
            flat.append(_along(line, first + (last - first) * t * 0.97))
            if style == "Sweep in":
                low = 1.0 - _ease(abs(t - 0.56) / 0.5)
                want.append(middle + tile * (2.3 * (1.0 - low) + 0.42 * low))
            else:
                want.append(-1.0e9)  # as low as the ground allows
    need = [ground_below(height, x, y, 2200.0, floor) + (clear if style != "Follow the valley" else clear * 0.75) for x, y in flat]
    # Rise before a ridge rather than at it, then take the bumps out without dipping below what is needed.
    ahead_of = [max(need[max(0, i - 2):i + 3]) for i in range(len(need))]
    z = [max(w, n) for w, n in zip(want, ahead_of)]
    z = [max(s, n) for s, n in zip(_smooth(_smooth(z, 3), 2), need)]
    z = [max(s, n) for s, n in zip(_smooth(z, 1), need)]
    place = [(x, y, h) for (x, y), h in zip(flat, z)]

    yaw, pitch = [], []
    for k, (x, y, h) in enumerate(place[:count]):
        t = k / (count - 1)
        nx, ny, nz = place[min(len(place) - 1, k + 2)]
        step = math.hypot(nx - x, ny - y) or 1.0
        fx, fy = x + (nx - x) / step * 12000.0, y + (ny - y) / step * 12000.0
        gz = max(height(fx, fy) or middle, floor)
        fz = 0.55 * gz + 0.45 * h
        if style == "Orbit":
            mix = 1.0
        else:  # the subject on the way in, the way ahead once there
            mix = (1.0 - _ease((t - 0.18) / 0.3)) * (0.9 if style == "Sweep in" else 0.35)
        tx, ty, tz = fx * (1 - mix), fy * (1 - mix), fz * (1 - mix) + middle * mix
        yaw.append(math.degrees(math.atan2(ty - y, tx - x)))
        pitch.append(max(-55.0, min(12.0, math.degrees(math.atan2(tz - h, math.hypot(tx - x, ty - y))))))
    for k in range(1, count):  # no jumps from 179 to -181
        yaw[k] = yaw[k - 1] + (yaw[k] - yaw[k - 1] + 180.0) % 360.0 - 180.0
    yaw, pitch = _smooth(_smooth(yaw, 2), 2), _smooth(_smooth(pitch, 2), 2)
    roll = _smooth([max(-9.0, min(9.0, (yaw[min(count - 1, k + 1)] - yaw[max(0, k - 1)]) / (2 * KEY_SECONDS) * 0.45))
                    if style != "Orbit" else 0.0 for k in range(count)], 3)
    real = seconds / (count - 1)
    return [(round(k * real, 4), place[k], (roll[k], pitch[k], yaw[k])) for k in range(count)]


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def sequence_path(slug: str) -> str:
    return f"/Game/AIBiome/{slug}/LS_{slug}_Flyover"


def build_sequence(unreal: Any, slug: str, keys: list[Key], *, sky_actor: Any = None,
                   hours: tuple[float, float] | None = None) -> Any:
    """Create (or refill) the biome's flyover sequence: a camera, its moves, and optionally a passing day."""
    eal, path = unreal.EditorAssetLibrary, sequence_path(slug)
    folder, name = path.rsplit("/", 1)
    if eal.does_asset_exist(path):
        seq = eal.load_asset(path)
        for binding in seq.get_bindings():
            binding.remove()
        for track in seq.get_tracks():
            seq.remove_track(track)
    else:
        seq = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
    end = int(round(keys[-1][0] * FPS))
    seq.set_display_rate(unreal.FrameRate(FPS, 1))
    seq.set_playback_start(0)
    seq.set_playback_end(end)
    seq.set_view_range_start(0.0)
    seq.set_view_range_end(keys[-1][0])

    camera = seq.add_spawnable_from_class(unreal.CineCameraActor)
    camera.set_display_name("Flyover Camera")
    lens = camera.get_object_template().get_editor_property("camera_component")
    lens.set_editor_property("current_focal_length", FOCAL_MM)
    focus = lens.get_editor_property("focus_settings")
    focus.set_editor_property("focus_method", unreal.CameraFocusMethod.DISABLE)
    lens.set_editor_property("focus_settings", focus)
    section = camera.add_track(unreal.MovieScene3DTransformTrack).add_section()
    section.set_range(0, end)
    channels = section.get_all_channels()
    for seconds, place, turn in keys:
        frame = unreal.FrameNumber(int(round(seconds * FPS)))
        for channel, value in zip(channels, (*place, *turn)):
            channel.add_key(frame, float(value), 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE, unreal.MovieSceneKeyInterpolation.AUTO)

    cut = seq.add_track(unreal.MovieSceneCameraCutTrack).add_section()
    cut.set_range(0, end)
    cut.set_camera_binding_id(seq.get_binding_id(camera))

    if sky_actor is not None and hours:
        binding = seq.add_possessable(sky_actor)
        track = binding.add_track(unreal.MovieSceneDoubleTrack)
        track.set_property_name_and_path("TimeOfDay", "TimeOfDay")
        day = track.add_section()
        day.set_range(0, end)
        for frame, hour in ((0, hours[0]), (end, hours[1])):  # past 24 simply runs into the next day
            day.get_all_channels()[0].add_key(unreal.FrameNumber(frame), hour * 100.0, 0.0, unreal.MovieSceneTimeUnit.DISPLAY_RATE,
                                              unreal.MovieSceneKeyInterpolation.LINEAR)
    eal.save_loaded_asset(seq, False)
    return seq


def play(unreal: Any, slug: str, sky_actor: Any = None) -> bool:
    """Open the flight in Sequencer and play it through its camera."""
    path, lib = sequence_path(slug), unreal.LevelSequenceEditorBlueprintLibrary
    if not unreal.EditorAssetLibrary.does_asset_exist(path):
        return False
    lib.open_level_sequence(unreal.load_asset(path))
    lib.set_lock_camera_cut_to_viewport(True)
    unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).editor_set_viewport_realtime(True)
    if sky_actor is not None:
        _follow_time(unreal, path, sky_actor)
    lib.set_current_time(0)
    lib.play()
    return True


def _follow_time(unreal: Any, path: str, sky_actor: Any) -> None:
    """In the editor the sky ignores a time that Sequencer sets, so nudge it until the flight is closed.

    Renders and Play In Editor do not need this.
    """
    state: dict[str, Any] = {"hour": None, "handle": None}

    def _tick(_delta: float) -> None:
        try:
            hour = sky_actor.get_editor_property("TimeOfDay")
            if hour != state["hour"]:
                state["hour"] = hour
                sky_actor.call_method("UserConstructionScript")
            current = unreal.LevelSequenceEditorBlueprintLibrary.get_current_level_sequence()
            if current is None or not current.get_path_name().startswith(path):
                stop()
        except Exception:  # the level or the sky went away
            stop()

    def stop() -> None:
        unreal.unregister_slate_post_tick_callback(state["handle"])
        if _follow_time.stop is stop:  # type: ignore[attr-defined]
            _follow_time.stop = None  # type: ignore[attr-defined]

    previous = getattr(_follow_time, "stop", None)
    if previous:
        previous()
    _follow_time.stop = stop  # type: ignore[attr-defined]
    state["handle"] = unreal.register_slate_post_tick_callback(_tick)


def render(unreal: Any, slug: str, folder: Path, on_done: Callable[[bool], None]) -> str:
    """Render the flight with Movie Render Queue. Returns what it writes ("mp4" or "png frames")."""
    queue_system = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem)
    if queue_system.is_rendering():
        raise RuntimeError("A render is already running.")
    queue = queue_system.get_queue()
    for old in list(queue.get_jobs()):
        if str(old.job_name).startswith("AI Biome "):
            queue.delete_job(old)
    if list(queue.get_jobs()):
        raise RuntimeError("Movie Render Queue already has other jobs in it. Render or clear those first.")
    job = queue.allocate_new_job(unreal.MoviePipelinePIEExecutorJob if hasattr(unreal, "MoviePipelinePIEExecutorJob")
                                 else unreal.MoviePipelineExecutorJob)
    job.job_name = f"AI Biome {slug}"
    job.sequence = unreal.SoftObjectPath(f"{sequence_path(slug)}.LS_{slug}_Flyover")
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    job.map = unreal.SoftObjectPath(world.get_path_name())
    config = job.get_configuration()
    config.find_or_add_setting_by_class(unreal.MoviePipelineDeferredPassBase)
    movie = getattr(unreal, "MoviePipelineMP4EncoderOutput", None)
    config.find_or_add_setting_by_class(movie or unreal.MoviePipelineImageSequenceOutput_PNG)
    output = config.find_or_add_setting_by_class(unreal.MoviePipelineOutputSetting)
    output.output_directory = unreal.DirectoryPath(str(folder).replace("\\", "/"))
    output.file_name_format = f"{slug}_flyover" if movie else f"{slug}_flyover.{{frame_number}}"
    output.output_resolution = unreal.IntPoint(1920, 1080)
    smooth = config.find_or_add_setting_by_class(unreal.MoviePipelineAntiAliasingSetting)
    smooth.spatial_sample_count = 1
    smooth.temporal_sample_count = 4
    smooth.engine_warm_up_count = 64  # lets clouds, grass and streaming settle before the first frame
    smooth.render_warm_up_count = 64
    executor = unreal.MoviePipelinePIEExecutor()
    executor.on_executor_finished_delegate.add_callable_unique(lambda _executor, success: on_done(bool(success)))
    queue_system.render_queue_with_executor_instance(executor)
    render.keep = executor  # type: ignore[attr-defined]  # Unreal holds Python callbacks weakly
    return "mp4" if movie else "png frames"

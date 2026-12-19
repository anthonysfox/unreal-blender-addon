"""Vision-guided "Critique & Refine" loop for AI Biome Composer Studio (UE 5.9).

Captures a screenshot of the live scene, sends it with the current lighting/water/scatter settings
to the user's in-memory vision API key (never logged or saved), parses bounded adjustments, and
applies them through ``StudioSession``.

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
"""

from __future__ import annotations

import base64
import json
import re
import urllib.request
from pathlib import Path
from typing import Any, Callable
import queue
import threading
import time
import uuid

DEFAULT_CRITIQUE_MODEL = "google/gemini-2.5-flash"
VERCEL_AI_GATEWAY_URL = "https://ai-gateway.vercel.sh/v1/chat/completions"

SKY_BOUNDS: dict[str, tuple[float, float]] = {
    "hour": (0.0, 23.95),
    "clouds": (0.0, 10.0),
    "fog": (0.0, 10.0),
    "wind": (0.0, 10.0),
    "brightness": (0.2, 2.5),
    "saturation": (0.4, 1.8),
    "sun_yaw": (0.0, 360.0),
}
LOOKDEV_BOUNDS: dict[str, tuple[float, float]] = {
    "water_roughness": (0.02, 0.35),
    "water_opacity": (0.2, 1.0),
    "water_ripple_strength": (0.04, 0.65),
    "density_scale": (0.4, 2.0),
}


def build_critique_prompt(context: dict[str, Any] | None = None) -> str:
    """Build a concise vision critique prompt requesting bounded JSON adjustments."""
    ctx = json.dumps(context or {}, sort_keys=True)
    return (
        "You are an Unreal Engine environment lookdev director reviewing a live viewport frame.\n"
        f"Current state: {ctx}\n"
        "Check sky/highlight clipping, water realism, fog balance, and lighting contrast.\n"
        "Respond with ONLY a single JSON object matching this shape:\n"
        '{"summary": "<1-2 sentence critique>", "sky": {"hour": ..., "clouds": ..., "fog": ..., '
        '"brightness": ..., "saturation": ...}, "lookdev": {"water_roughness": ..., '
        '"water_opacity": ..., "water_ripple_strength": ...}, '
        '"auto_exposure_bias": <float in -1.2..0.8>}\n'
        "Skip sky if inactive. Only include keys that genuinely need improvement."
    )


def parse_critique_adjustments(raw_text: str) -> dict[str, Any]:
    """Extract and clamp structured sky/lookdev/exposure adjustments from an LLM response."""
    text = str(raw_text or "").strip()
    m = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not m:
        return {"summary": text[:200], "sky": {}, "lookdev": {}}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"summary": text[:200], "sky": {}, "lookdev": {}}
    if not isinstance(data, dict):
        return {"summary": "", "sky": {}, "lookdev": {}}

    sky_out: dict[str, float] = {}
    for k, (lo, hi) in SKY_BOUNDS.items():
        val = (data.get("sky") or {}).get(k)
        if isinstance(val, (int, float)):
            sky_out[k] = round(max(lo, min(hi, float(val))), 3)

    look_out: dict[str, float] = {}
    for k, (lo, hi) in LOOKDEV_BOUNDS.items():
        val = (data.get("lookdev") or {}).get(k)
        if isinstance(val, (int, float)):
            look_out[k] = round(max(lo, min(hi, float(val))), 3)

    bias = data.get("auto_exposure_bias")
    out: dict[str, Any] = {
        "summary": str(data.get("summary") or "Critique complete."),
        "sky": sky_out,
        "lookdev": look_out,
    }
    if isinstance(bias, (int, float)):
        out["auto_exposure_bias"] = round(max(-1.2, min(0.8, float(bias))), 3)
    return out


def _request(frame: bytes, prompt: str, key: str, model: str) -> dict[str, Any]:
    b64 = base64.b64encode(frame).decode("ascii")
    payload = {
        "model": model,
        "max_tokens": 512,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
    }
    req = urllib.request.Request(
        VERCEL_AI_GATEWAY_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45.0) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    content = str((((raw.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
    if not content.strip():
        raise ValueError("Empty vision response")
    return parse_critique_adjustments(content)


def _discard_late_capture(image: Path) -> None:
    """A minimized editor can write its uncancellable screenshot after Slate times out.

    Only the unique path crosses to this worker. Never retain the request or API key.
    """
    delay = threading.Event()
    for _ in range(120):
        delay.wait(1.0)
        try:
            image.unlink()
            return
        except (FileNotFoundError, PermissionError):
            continue
        except OSError:
            return


# ---- Unreal side ----

def _apply(unreal: Any, session: Any, slug: str, parsed: dict[str, Any]) -> None:
    sky = session.sky_state()["sky"]
    if parsed["sky"] and sky:
        session.set_sky({**sky, **parsed["sky"]})
    if parsed["lookdev"]:
        session.apply_water_patch(slug, parsed["lookdev"])
    if "auto_exposure_bias" in parsed:
        actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
        label = f"AI_Biome_{slug}_" + ("LookGrade" if sky else "PostProcess")
        for actor in actors:
            if isinstance(actor, unreal.PostProcessVolume) and actor.get_actor_label() == label:
                actor.modify()
                settings = actor.get_editor_property("settings")
                settings.set_editor_property("override_auto_exposure_bias", True)
                settings.set_editor_property("auto_exposure_bias", parsed["auto_exposure_bias"])
                actor.set_editor_property("settings", settings)
                break


def capture_and_critique(
    unreal: Any, session: Any, slug: str, api_key: str,
    on_done: Callable[[dict[str, Any], str], None], *,
    is_current: Callable[[], bool], model: str = DEFAULT_CRITIQUE_MODEL,
) -> None:
    """Only Slate touches the editor. Each request owns a fresh capture and result queue."""
    key = api_key.strip()
    if not key:
        raise ValueError("Enter an API key first.")
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    scan = session.scan_level(slug)
    if scan["slug"] != slug:
        raise RuntimeError("Selected biome is no longer available.")
    prompt = build_critique_prompt({
        "slug": slug, "sky": session.sky_state()["sky"],
        "lookdev": {k: scan["state"].get(k) for k in LOOKDEV_BOUNDS},
    })
    folder = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome"
    folder.mkdir(parents=True, exist_ok=True)
    image = folder / f"critique_{uuid.uuid4().hex}.png"
    task = unreal.AutomationLibrary.take_high_res_screenshot(1280, 720, str(image))
    results = queue.SimpleQueue()
    deadline = time.monotonic() + 20
    requesting = False

    def worker(frame: bytes) -> None:
        try:
            results.put((_request(frame, prompt, key, model), ""))
        except Exception as exc:
            results.put(({}, f"Vision request failed ({type(exc).__name__})."))

    def tick(_delta: float) -> None:
        nonlocal deadline, requesting
        result, error = {}, ""
        try:
            if (not is_current() or session.slug != slug or
                    unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world() != world):
                raise RuntimeError("Scene changed. Critique discarded.")
            if time.monotonic() >= deadline:
                raise TimeoutError("Vision request timed out." if requesting else
                                   "Screenshot timed out. Bring the level viewport to the foreground and retry.")
            if not requesting:
                if hasattr(task, "is_task_done") and not task.is_task_done():
                    return
                try:
                    frame = image.read_bytes()
                except (FileNotFoundError, PermissionError):
                    return
                if not frame.startswith(b"\x89PNG\r\n\x1a\n") or not frame.endswith(b"IEND\xaeB\x60\x82"):
                    return
                requesting = True
                deadline = time.monotonic() + 60
                threading.Thread(target=worker, args=(frame,), daemon=True).start()
                return
            try:
                result, error = results.get_nowait()
            except queue.Empty:
                return
            if not error:
                _apply(unreal, session, slug, result)
        except Exception as exc:
            result, error = {}, str(exc) or type(exc).__name__
        unreal.unregister_slate_post_tick_callback(handle)
        try:
            image.unlink()
        except (FileNotFoundError, PermissionError) as exc:
            if not requesting or isinstance(exc, PermissionError):
                try:
                    threading.Thread(target=_discard_late_capture, args=(image,), daemon=True).start()
                except RuntimeError:
                    unreal.log_warning("Could not schedule temporary screenshot cleanup.")
        except OSError:
            unreal.log_warning("Could not remove temporary critique screenshot.")
        on_done(result, error)

    handle = unreal.register_slate_post_tick_callback(tick)

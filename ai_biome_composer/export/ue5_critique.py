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
from typing import Any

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
        "Check sky/highlight clipping, water realism, foliage density, fog balance, and lighting contrast.\n"
        "Respond with ONLY a single JSON object matching this shape:\n"
        '{"summary": "<1-2 sentence critique>", "sky": {"hour": ..., "clouds": ..., "fog": ..., '
        '"brightness": ..., "saturation": ...}, "lookdev": {"water_roughness": ..., '
        '"water_opacity": ..., "water_ripple_strength": ..., "density_scale": ...}, '
        '"auto_exposure_bias": <float in -1.2..0.8>}\n'
        "Only include keys that genuinely need improvement."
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


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def capture_and_critique(
    unreal: Any,
    session: Any,
    slug: str,
    api_key: str,
    *,
    model: str = DEFAULT_CRITIQUE_MODEL,
) -> dict[str, Any]:
    """Capture the current editor viewport, ask the vision model, and apply bounded refinements.

    ``api_key`` stays strictly in memory in the HTTPS request header and is never written or logged.
    """
    key = str(api_key or "").strip()
    if not key:
        raise RuntimeError("Enter an API key first to run Critique & Refine (the key is kept in memory only).")
    out_img = Path(unreal.Paths.project_saved_dir()) / "AIBiome" / "critique_frame.png"
    out_img.parent.mkdir(parents=True, exist_ok=True)
    # Use UE5 high-res screenshot helper cleanly via console command / AutomationLibrary
    try:
        unreal.AutomationLibrary.take_high_res_screenshot(1280, 720, str(out_img), None, False, False)
    except Exception:
        pass
    if not out_img.is_file():
        raise RuntimeError("Could not capture viewport image for Critique & Refine.")

    b64 = base64.b64encode(out_img.read_bytes()).decode("ascii")
    state = session.scan_level(slug)
    sky_state = {}
    try:
        sky_state = session.read_sky() or {}
    except Exception:
        pass
    prompt = build_critique_prompt({"slug": slug, "sky": sky_state, "lookdev": {k: state.get(k) for k in LOOKDEV_BOUNDS}})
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
    parsed = parse_critique_adjustments(content)
    if parsed["sky"]:
        merged_sky = {**sky_state, **parsed["sky"]}
        session.apply_sky(merged_sky)
    if parsed["lookdev"]:
        session.apply_lookdev(parsed["lookdev"])
    if "auto_exposure_bias" in parsed:
        eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        for a in eas.get_all_level_actors():
            if isinstance(a, unreal.PostProcessVolume) and f"AI_Biome_{slug}_LookGrade" in a.get_actor_label():
                s = a.get_editor_property("settings")
                s.set_editor_property("override_auto_exposure_bias", True)
                s.set_editor_property("auto_exposure_bias", float(parsed["auto_exposure_bias"]))
                a.set_editor_property("settings", s)
    return parsed

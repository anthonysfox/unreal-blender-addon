"""Zero-dependency Vercel AI Gateway REST client (OpenAI-compatible) for AI Biome Composer."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.error
import urllib.request
from typing import Any

from .schema import (
    AtmosphereSpec,
    BiomeSpec,
    VisionCritiqueSpec,
    get_atmosphere_response_schema,
    get_biome_response_schema,
    get_vision_critique_response_schema,
    to_standard_json_schema,
)

DEFAULT_VERCEL_BASE_URL = "https://ai-gateway.vercel.sh/v1"
DEFAULT_VERCEL_MODEL = "google/gemini-2.5-flash"

RECOMMENDED_MODELS = (
    ("google/gemini-2.5-flash", "Google Gemini 2.5 Flash (Fast, Recommended)", "Fast multimodal biome generation via Vercel AI Gateway"),
    ("google/gemini-2.5-pro", "Google Gemini 2.5 Pro (Higher Detail)", "Richer artistic reasoning via Vercel AI Gateway"),
    ("openai/gpt-4o-mini", "OpenAI GPT-4o Mini", "Fast OpenAI model via Vercel AI Gateway"),
    ("openai/gpt-4o", "OpenAI GPT-4o", "Flagship OpenAI multimodal model via Vercel AI Gateway"),
    ("anthropic/claude-sonnet-4", "Anthropic Claude Sonnet 4", "Strong structured art direction via Vercel AI Gateway"),
)

BIOME_SYSTEM_PROMPT = """You are an expert 3D environment artist, geologist, and lighting director designing photorealistic Blender 5.0 Cycles environments.
Before finalizing numeric values, fill `art_direction_notes` with a brief sanity check verifying geological plausibility, scale, seasonal foliage vibrancy, water-to-land balance, hero prop visibility, and lighting contrast.

1. GEOLOGICAL PLAUSIBILITY:
- Match `landform_type` strictly to the prompt's geology:
  * VALLEY_RIVER: meandering river valley or fjord flanked by forested hills/mountains
  * BASIN_POND: tranquil pond, lake, tarn, or oasis basin surrounded by dry rolling banks & enclosing hills
  * CANYON_PLATEAU: steep-walled canyon, gorge, or terraced desert mesa plateau
  * CRATER_CALDERA: circular volcanic crater rim overlooking a sunken caldera or lava pool
  * RIDGE_PEAKS: dramatic alpine mountain passes and towering jagged ridges
  * ROLLING_PLAINS: open meadows, rolling hills, savannas, or wind-sculpted sand dunes
  * COAST_ISLAND: rocky island headland or coastal cliffs rising out of surrounding water
- Match `noise_type` & strata: RIDGED_MULTIFRACTAL (alpine/canyons), FBM (hills/dunes/meadows), HYBRID_MULTIFRACTAL (volcanic/craggy cliffs), HETERO_TERRAIN (eroded valleys/badlands). Use `terrace_steps` (5-12) & `terrace_strength` (0.3-0.7) for sedimentary canyons/basalt; 0 for smooth alpine/dunes.
- Water ONLY sits in natural drainage basins (`water_level_ratio` 0.16..0.28 for ponds/rivers/lakes so 72-84% of the tile remains dry habitable terrain; `water_type: "NONE"` and `water_level_ratio: 0.0` when dry).
- Keep terrain monumental and true-to-life (`size` 160..220m, `height_scale` 24..42m, `ground_tile_meters` 2.5..4.5m so ground details aren't oversized).
- Ensure hero anchors (`RUIN_PILLAR`, `ROCK_SPIRE`, `BOULDER`) use accessible dry height ranges (`min_height_ratio >= water_level_ratio + 0.06`, `max_slope_deg <= 26` for ruins) so they stand visibly on flat dry banks.
- Keep architectural hero ruins (`RUIN_PILLAR`) genuinely SPARSE and proportional (`density` 0.002..0.005, `min_distance` 12.0..20.0m, `min_scale` 0.75..0.90, `max_scale` 1.05..1.20) so 2-4 ancient 3.5-5.8m ruins nestle beneath towering 11-15m canopy trees.
- Keep canopy tree layers (`BROADLEAF_TREE`, `CONIFER_TREE`, `DEAD_TREE`) naturally spaced (`density` 0.022..0.045, `min_distance` 4.8..7.0m, `collision_padding` 1.25..1.50, `min_scale` 0.55..0.72, `max_scale` 1.08..1.25 — prototypes are already real-world 10.5-15.5m mature heights!) and explicitly select the matching `crown_shape` (`BROADLEAF_DOME`, `JAPANESE_MAPLE`, `CONIFER_SPIRE`, `WEEPING`, `GNARLED_ANCIENT`, or `DEAD_SNAG`) for the prompt's tree species.
- For forested valleys, ponds, and hills, set canopy tree `max_height_ratio` high (`0.90..0.98`) so trees organically crest the tops of surrounding ridges instead of stopping in a straight line halfway up a naked slope, and keep `peak_height_ratio` high (`0.86..0.96`) with natural forested/rocky `peak_color` unless snow or desert sand peaks are explicitly requested.

2. DATA-DRIVEN ECOLOGICAL LAYERING & VIBRANT PALETTES:
- Design 1 to 4 prop layers and explicitly set their spatial/ecological fields using real geology & botany:
  * `scatter_order`: `1` for primary focal landmarks (ruins, monoliths, spires, hero boulders), `2` for main canopy trees/mid-scale features, `3` for understory shrubs/ferns/detail props.
  * `placement_rule`: `"OPEN"` (open dry ground), `"SHORELINE"` (waterline band), `"NEAR_PRIMARY"` (rubble/accents clustered 0.8-4m around order-1 landmarks), `"UNDER_CANOPY"` (shade-loving understory biased under order-2 trees & moist gullies), `"MOIST_HOLLOWS"` (wet drainage depressions).
  * `collision_padding`: `1.0` default (`1.2-1.6` for hero landmarks needing breathing room; `0.6-0.9` for tight clusters).
  * `thin_view_corridor`: `true` on dense tall canopy trees so the camera sightline frames the scene instead of hitting a wall of trunks; `false` on low rocks/understory/focal landmarks.
  * `scale_with_terrain`: `true` on trees/shrubs (sturdier in lowlands, stunted on high steep ridges); `false` on architectural ruins/spires.
  * `min_water_clearance`: `0.45+` for dry landmarks/ruins, `0.20` for trees/shrubs, `-0.2` for `"SHORELINE"` rocks.
  * Set `align_to_normal <= 0.05` on upright architectural ruins/pillars and tall trees; `0.4-0.8` on boulders/shrubs.
- Pick `groundcover_style` faithfully (`FOREST_MOSS_FERNS`, `MEADOW_GRASS`, `AUTUMN_LEAF_LITTER`, `ARID_SCRUB_PEBBLES`, `SNOW_ICE_SHARDS`, `VOLCANIC_RUBBLE`, or `NONE`) to complete canopy -> understory -> groundcover -> shoreline layering.
- Choose physically believable linear-sRGB ground/rock albedos (0.04..0.55; snow/bright sand up to 0.85).
- Make foliage `secondary_color` genuinely vivid and true to the season/species (NEVER muddy dark brown):
  * Peak autumn crimson/maple: [0.62, 0.04, 0.015] or fiery amber/gold: [0.76, 0.26, 0.02]
  * Lush spring/summer broadleaf: [0.07, 0.30, 0.045]
  * Alpine conifer needles: [0.045, 0.16, 0.055]
  * Cherry blossom: [0.80, 0.36, 0.46]
- In `art_direction_notes`, explicitly verify that every landmark, vegetation tier, groundcover layer, water body, and lighting setup makes physical and visual sense for the requested biome.

3. CINEMATIC LIGHTING CONTRAST:
- NEVER produce flat grey overcast lighting unless the user explicitly asks for overcast/storm/rain!
- Match sun elevation, warm/cool color contrast, sky tint, and subtle valley mist (`fog_density` 0.004..0.012) to the requested time of day and weather so sky color gradients, sunlit highlights, and crisp shadows pop in Cycles.
- When selecting `assets.hdri_id` from the shortlist, strongly prefer sunlit, golden-hour, morning, or partly-cloudy skies with clear directional light over dull grey overcast HDRIs (unless overcast/storm is explicitly requested).
- Return ONLY valid JSON matching the required schema."""

RELIGHT_SYSTEM_PROMPT = """You are a senior 3D lighting director and lookdev artist for Blender 5.0.
Given a lighting/atmosphere prompt (and optional reference image) plus a summary of the current biome, design new physical sky, volumetric fog, cloud shadow gobo, water tint, and exposure settings.
Choose dramatic, cinematic lighting that enhances terrain depth and silhouette.
Return ONLY valid JSON matching the required schema."""

VISION_CRITIQUE_SYSTEM_PROMPT = """You are a demanding Senior VFX Environment Artist & Lookdev Supervisor performing a harsh Quality Control (QC) review on a live Blender 5.0 Cycles render.
Be brutally honest and inspect the render (plus optional target reference photo) specifically for these real-world CG failure modes:
1. FLAT / GREY LIGHTING & SKY: Is the sky a dull flat grey void, washed out by fog, or lacking directional raking sunlight and warm/cool shadow contrast? Rotate HDRI/sun azimuth for cross-lighting, lower sun elevation for richer relief, dial back fog washout, and balance exposure.
2. BARE / POLKA-DOT GROUND & PROP DENSITY: Does the ground look naked, sparse, or evenly dotted? Are tree bases exposed, or are trees blocking the camera sightline? Adjust `prop_density_multiplier`, `prop_scale_multiplier`, and `texture_scale_multiplier`.
3. AWKWARD WATER & SHORELINE: Is water flooding too much terrain, hidden below ground, or looking like murky flat oil? Adjust `water_level_ratio` to keep natural 15-30% water framing dry banks.
4. MUDDY COLORS & MISSING PROMPT ELEMENTS: Call out clearly in `critique_summary` if seasonal foliage colors look muddy/brown, hero structures (ruins/spires/boulders) are missing or buried, or framing fails to showcase the main subject, and adjust camera height/pitch to frame hero landmarks cleanly.
Return ONLY valid JSON with decisive numerical refinements and a sharp, actionable `critique_summary`."""


class AIClientError(RuntimeError):
    """Raised when a Vercel AI Gateway request fails or returns unparseable output."""


def _detect_mime_type(image_path: str) -> str:
    guessed, _ = mimetypes.guess_type(image_path)
    if guessed in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
        return guessed
    ext = os.path.splitext(image_path)[1].lower()
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    return "image/png"


def _encode_image_part(image_path: str, max_bytes: int = 12 * 1024 * 1024) -> dict[str, Any]:
    if not os.path.isfile(image_path):
        raise AIClientError(f"Reference image not found: {image_path}")
    file_size = os.path.getsize(image_path)
    if file_size > max_bytes:
        raise AIClientError(
            f"Reference image is too large ({file_size / (1024 * 1024):.1f} MB). "
            "Please choose an image under 12 MB."
        )
    with open(image_path, "rb") as fh:
        encoded = base64.b64encode(fh.read()).decode("ascii")
    mime = _detect_mime_type(image_path)
    return {
        "type": "image_url",
        "image_url": {
            "url": f"data:{mime};base64,{encoded}",
        },
    }


def build_chat_payload(
    prompt: str,
    system_instruction: str,
    model: str,
    response_schema: dict[str, Any],
    schema_name: str = "biome_response",
    reference_image_path: str = "",
    temperature: float = 0.7,
    use_json_schema: bool = True,
) -> dict[str, Any]:
    """Build an OpenAI-compatible Chat Completions payload for Vercel AI Gateway."""
    std_schema = to_standard_json_schema(response_schema)
    clean_model = (model or DEFAULT_VERCEL_MODEL).strip()

    if reference_image_path and reference_image_path.strip():
        user_content: Any = [
            _encode_image_part(reference_image_path.strip()),
            {"type": "text", "text": prompt.strip()},
        ]
    else:
        user_content = prompt.strip()

    system_text = system_instruction
    if use_json_schema:
        response_format: dict[str, Any] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "schema": std_schema,
                "strict": False,
            },
        }
    else:
        system_text = (
            f"{system_instruction}\n\n"
            f"Return ONLY a JSON object conforming to this JSON Schema:\n{json.dumps(std_schema)}"
        )
        response_format = {"type": "json_object"}

    return {
        "model": clean_model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system_text},
            {"role": "user", "content": user_content},
        ],
        "response_format": response_format,
    }


def _extract_json_from_chat_response(response_data: dict[str, Any]) -> dict[str, Any]:
    choices = response_data.get("choices")
    if not choices or not isinstance(choices, list):
        err = response_data.get("error", {})
        if isinstance(err, dict) and err.get("message"):
            raise AIClientError(f"Vercel AI Gateway error: {err['message']}")
        raise AIClientError("Vercel AI Gateway returned no choices.")

    message = choices[0].get("message", {})
    content = message.get("content", "")

    if isinstance(content, list):
        chunks = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("text")
        ]
        raw_text = "\n".join(chunks).strip()
    else:
        raw_text = str(content or "").strip()

    if not raw_text:
        finish_reason = choices[0].get("finish_reason", "unknown")
        raise AIClientError(f"Model returned an empty response (finish_reason={finish_reason}).")

    # Strip accidental markdown code fences if a provider wraps JSON.
    if raw_text.startswith("```"):
        lines = raw_text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw_text = "\n".join(lines).strip()

    # If the model included brief prose around JSON, isolate the outermost JSON object.
    if not raw_text.startswith("{"):
        start = raw_text.find("{")
        end = raw_text.rfind("}")
        if start != -1 and end != -1 and end > start:
            raw_text = raw_text[start : end + 1]

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise AIClientError(f"Failed to parse JSON from model response: {exc}") from exc

    if not isinstance(parsed, dict):
        raise AIClientError("Model JSON response was not a JSON object.")
    return parsed


def _post_chat_completions(
    api_key: str,
    payload: dict[str, Any],
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise AIClientError(
            "No Vercel AI Gateway API key configured. "
            "Add your key in Edit > Preferences > Add-ons > AI Biome Composer."
        )

    clean_base = (base_url or DEFAULT_VERCEL_BASE_URL).strip().rstrip("/")
    url = f"{clean_base}/chat/completions"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {clean_key}",
            "User-Agent": "Blender-AIBiomeComposer/0.1",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        detail = err_body
        try:
            err_json = json.loads(err_body)
            detail = err_json.get("error", {}).get("message", err_body)
        except Exception:
            pass
        raise AIClientError(f"Vercel AI HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError) or "timed out" in str(exc.reason).lower():
            raise AIClientError(
                f"Timed out after {int(timeout_sec)}s waiting for {payload.get('model', 'model')}. "
                "Try increasing Request Timeout in Add-on Preferences or switching to a faster model like google/gemini-2.5-flash."
            ) from exc
        raise AIClientError(f"Network error contacting Vercel AI Gateway: {exc.reason}") from exc
    except TimeoutError as exc:
        raise AIClientError(
            f"Timed out after {int(timeout_sec)}s waiting for {payload.get('model', 'model')}. "
            "Try increasing Request Timeout in Add-on Preferences or switching to google/gemini-2.5-flash."
        ) from exc


def _call_structured_json(
    prompt: str,
    system_instruction: str,
    response_schema: dict[str, Any],
    schema_name: str,
    api_key: str,
    model: str,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    reference_image_path: str = "",
    temperature: float = 0.7,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    """Call Vercel AI Gateway with json_schema and fall back cleanly to json_object if unsupported."""
    payload = build_chat_payload(
        prompt=prompt,
        system_instruction=system_instruction,
        model=model,
        response_schema=response_schema,
        schema_name=schema_name,
        reference_image_path=reference_image_path,
        temperature=temperature,
        use_json_schema=True,
    )
    try:
        response_data = _post_chat_completions(
            api_key=api_key,
            payload=payload,
            base_url=base_url,
            timeout_sec=timeout_sec,
        )
    except AIClientError as exc:
        msg = str(exc).lower()
        if "http 400" in msg and ("response_format" in msg or "json_schema" in msg or "schema" in msg):
            fallback_payload = build_chat_payload(
                prompt=prompt,
                system_instruction=system_instruction,
                model=model,
                response_schema=response_schema,
                schema_name=schema_name,
                reference_image_path=reference_image_path,
                temperature=temperature,
                use_json_schema=False,
            )
            response_data = _post_chat_completions(
                api_key=api_key,
                payload=fallback_payload,
                base_url=base_url,
                timeout_sec=timeout_sec,
            )
        else:
            raise
    return _extract_json_from_chat_response(response_data)


def _format_candidates_for_prompt(candidates: dict[str, list[dict[str, Any]]]) -> str:
    lines = ["\nAvailable Poly Haven CC0 Assets (ONLY pick exact 'id' strings from these lists):"]
    for group_name, items in candidates.items():
        if not items:
            continue
        compact = ", ".join(
            f"{it['id']} ({'/'.join(it.get('tags', [])[:3]) or it.get('name', '')})"
            for it in items[:12]
        )
        lines.append(f"- {group_name}: {compact}")
    lines.append(
        "Fill `assets` with the best matching exact IDs from above (and set `polyhaven_model_id` on boulder/rock/fern/shrub/stump prop layers when a real 3D model fits; leave `polyhaven_model_id` empty '' for broadleaf/conifer trees unless a matching tree model is listed)."
    )
    return "\n".join(lines)


def _sanitize_selected_asset_ids(spec: BiomeSpec, candidates: dict[str, list[dict[str, Any]]] | None) -> None:
    """Drop any hallucinated Poly Haven IDs that aren't in the provided shortlist."""
    if not candidates:
        return
    valid_tex = {
        it["id"]
        for key in ("ground_textures", "cliff_textures", "bark_textures", "ruin_textures")
        for it in candidates.get(key, [])
    }
    valid_hdris = {it["id"] for it in candidates.get("hdris", [])}
    valid_models = {it["id"] for it in candidates.get("models", [])}

    if spec.assets.lowland_texture_id not in valid_tex:
        spec.assets.lowland_texture_id = candidates.get("ground_textures", [{}])[0].get("id", "") if candidates.get("ground_textures") else ""
    if spec.assets.cliff_texture_id not in valid_tex:
        spec.assets.cliff_texture_id = candidates.get("cliff_textures", [{}])[0].get("id", "") if candidates.get("cliff_textures") else ""
    if spec.assets.peak_texture_id and spec.assets.peak_texture_id not in valid_tex:
        spec.assets.peak_texture_id = ""
    if spec.assets.bark_texture_id not in valid_tex:
        spec.assets.bark_texture_id = candidates.get("bark_textures", [{}])[0].get("id", "") if candidates.get("bark_textures") else ""
    if spec.assets.ruin_texture_id not in valid_tex:
        spec.assets.ruin_texture_id = candidates.get("ruin_textures", [{}])[0].get("id", "") if candidates.get("ruin_textures") else ""
    if spec.assets.hdri_id not in valid_hdris:
        spec.assets.hdri_id = candidates.get("hdris", [{}])[0].get("id", "") if candidates.get("hdris") else ""

    for layer in spec.props:
        if layer.polyhaven_model_id and layer.polyhaven_model_id not in valid_models:
            layer.polyhaven_model_id = ""

    # Sanitize & auto-curate up to 3 real Poly Haven 3D groundcover/nature scans for rich floor/shoreline detail
    spec.assets.groundcover_model_ids = [
        mid for mid in spec.assets.groundcover_model_ids if mid in valid_models
    ][:3]
    if not spec.assets.groundcover_model_ids and candidates.get("models"):
        used_layer_models = {layer.polyhaven_model_id for layer in spec.props if layer.polyhaven_model_id}
        auto_picks = [
            it["id"]
            for it in candidates.get("models", [])
            if it.get("id") and it["id"] not in used_layer_models
        ][:3]
        spec.assets.groundcover_model_ids = auto_picks


def generate_biome_spec(
    prompt: str,
    api_key: str,
    model: str = DEFAULT_VERCEL_MODEL,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    reference_image_path: str = "",
    style_mode: str = "PHOTOREAL",
    terrain_size_hint: float | None = None,
    seed_hint: int | None = None,
    polyhaven_candidates: dict[str, list[dict[str, Any]]] | None = None,
    timeout_sec: float = 120.0,
) -> BiomeSpec:
    """Call Vercel AI Gateway to generate a complete validated BiomeSpec + curated Poly Haven assets."""
    if not prompt or not prompt.strip():
        raise AIClientError("Please enter a biome description prompt first.")

    clean_style = (style_mode or "PHOTOREAL").strip().upper()
    user_prompt = f"Create a Blender 5.0 procedural biome for: {prompt.strip()}"
    if clean_style == "STYLIZED":
        user_prompt += (
            "\nArt Direction: STYLIZED (painterly Ghibli / Firewatch aesthetic: harmonious rich colors, "
            "bold readable terrain silhouettes, expressive atmospheric tinting, clean dramatic lighting)."
        )
    else:
        user_prompt += (
            "\nArt Direction: PHOTOREAL (pick the exact landform_type and groundcover_style fitting the prompt; "
            "grounded natural PBR ground albedos 0.04..0.24, rock/cliffs 0.05..0.18, snow/sand 0.65..0.85; "
            "vivid seasonal foliage secondary_color such as autumn crimson [0.58, 0.04, 0.02], amber [0.72, 0.24, 0.02], "
            "summer emerald [0.06, 0.28, 0.04], or conifer pine [0.04, 0.14, 0.05]; "
            "realistic forest density 0.022..0.045 with min_distance 4.8..7.0m, min_scale 0.55..0.72, max_scale 1.08..1.25, "
            "and species-accurate crown_shape (e.g. JAPANESE_MAPLE, BROADLEAF_DOME, CONIFER_SPIRE, WEEPING, GNARLED_ANCIENT, DEAD_SNAG); "
            "monumental terrain size 160..220m, height_scale 24..42m, ground_tile_meters 2.5..4.5m; "
            "high tree max_height_ratio 0.90..0.98 and peak_height_ratio 0.86..0.96 (no bald pale ridge berms unless snow/sand requested); "
            "sparse proportional ruins (RUIN_PILLAR density 0.002..0.005, min_distance 12..20m, max_scale <= 1.20); "
            "subtle valley mist density 0.004..0.012; water_level_ratio 0.16..0.28 for ponds/rivers or 0.0 when dry)."
        )
    if terrain_size_hint is not None:
        user_prompt += f"\nPreferred terrain size: ~{terrain_size_hint:.0f} meters."
    if seed_hint is not None:
        user_prompt += f"\nUse seed={seed_hint} for terrain."
    if reference_image_path and reference_image_path.strip():
        user_prompt += (
            "\nMatch the geological mood, color palette, atmosphere, and lighting direction "
            "of the attached reference image."
        )
    if polyhaven_candidates:
        user_prompt += _format_candidates_for_prompt(polyhaven_candidates)

    parsed = _call_structured_json(
        prompt=user_prompt,
        system_instruction=BIOME_SYSTEM_PROMPT,
        response_schema=get_biome_response_schema(),
        schema_name="blender_biome_spec",
        api_key=api_key,
        model=model,
        base_url=base_url,
        reference_image_path=reference_image_path,
        temperature=0.72,
        timeout_sec=timeout_sec,
    )
    spec = BiomeSpec.from_dict(parsed)
    spec.style_mode = clean_style if clean_style in {"PHOTOREAL", "STYLIZED"} else "PHOTOREAL"
    _sanitize_selected_asset_ids(spec, polyhaven_candidates)
    return spec


def critique_and_refine_render(
    render_image_path: str,
    current_spec: BiomeSpec,
    original_prompt: str,
    api_key: str,
    model: str = DEFAULT_VERCEL_MODEL,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    reference_image_path: str = "",
    timeout_sec: float = 120.0,
) -> VisionCritiqueSpec:
    """Send the actual Blender preview render (and optional reference image) to AI for visual critique & tuning."""
    parts: list[dict[str, Any]] = [
        _encode_image_part(render_image_path),
    ]
    ref_note = ""
    if reference_image_path and reference_image_path.strip() and os.path.isfile(reference_image_path.strip()):
        parts.append(_encode_image_part(reference_image_path.strip()))
        ref_note = "\nThe SECOND image is the target reference photo—match its mood, contrast, and composition."

    text_prompt = (
        f"The FIRST image is our current Blender 5.0 render for prompt: '{original_prompt}'.{ref_note}\n"
        f"Current biome settings summary:\n"
        f"- Style: {current_spec.style_mode}\n"
        f"- Sun elevation: {current_spec.atmosphere.sun_elevation_deg:.1f} deg, rotation: {current_spec.atmosphere.sun_rotation_deg:.1f} deg\n"
        f"- HDRI: {current_spec.assets.hdri_id or 'Physical Sky'} (rot={current_spec.assets.hdri_rotation_deg:.1f}, strength={current_spec.assets.hdri_strength:.2f})\n"
        f"- Exposure: {current_spec.atmosphere.exposure:.2f}, Fog density: {current_spec.atmosphere.fog_density:.4f}\n"
        f"- Water: {current_spec.atmosphere.water_type} at level {current_spec.atmosphere.water_level_ratio:.2f}\n"
        f"- Ground tile: {current_spec.assets.ground_tile_meters:.1f}m, Cliff tile: {current_spec.assets.cliff_tile_meters:.1f}m\n"
        f"- Props: {', '.join(f'{p.name} ({p.archetype}, density={p.density:.3f})' for p in current_spec.props)}\n\n"
        "Critique the render honestly and return concrete adjustments to improve realism, framing, lighting, and texture scale."
    )
    parts.append({"type": "text", "text": text_prompt})

    std_schema = to_standard_json_schema(get_vision_critique_response_schema())
    payload = {
        "model": (model or DEFAULT_VERCEL_MODEL).strip(),
        "temperature": 0.4,
        "messages": [
            {"role": "system", "content": VISION_CRITIQUE_SYSTEM_PROMPT},
            {"role": "user", "content": parts},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "vision_critique",
                "schema": std_schema,
                "strict": False,
            },
        },
    }
    try:
        response_data = _post_chat_completions(api_key=api_key, payload=payload, base_url=base_url, timeout_sec=timeout_sec)
    except AIClientError as exc:
        if "http 400" in str(exc).lower() and "schema" in str(exc).lower():
            payload["messages"][0]["content"] += f"\nReturn ONLY JSON matching:\n{json.dumps(std_schema)}"
            payload["response_format"] = {"type": "json_object"}
            response_data = _post_chat_completions(api_key=api_key, payload=payload, base_url=base_url, timeout_sec=timeout_sec)
        else:
            raise

    parsed = _extract_json_from_chat_response(response_data)
    return VisionCritiqueSpec.from_dict(parsed)


def generate_atmosphere_spec(
    lighting_prompt: str,
    api_key: str,
    model: str = DEFAULT_VERCEL_MODEL,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    reference_image_path: str = "",
    current_biome_summary: str = "",
    timeout_sec: float = 120.0,
) -> AtmosphereSpec:
    """Call Vercel AI Gateway to generate updated lighting/atmosphere settings for an existing biome."""
    if not lighting_prompt or not lighting_prompt.strip():
        raise AIClientError("Please enter a lighting mood prompt first.")

    user_prompt = f"Relight this environment for the mood: {lighting_prompt.strip()}"
    if current_biome_summary:
        user_prompt += f"\nCurrent biome context: {current_biome_summary}"
    if reference_image_path and reference_image_path.strip():
        user_prompt += "\nMatch the sky color, sun angle, fog mood, and exposure of the attached reference image."

    parsed = _call_structured_json(
        prompt=user_prompt,
        system_instruction=RELIGHT_SYSTEM_PROMPT,
        response_schema=get_atmosphere_response_schema(),
        schema_name="blender_atmosphere_spec",
        api_key=api_key,
        model=model,
        base_url=base_url,
        reference_image_path=reference_image_path,
        temperature=0.65,
        timeout_sec=timeout_sec,
    )
    return AtmosphereSpec.from_dict(parsed)


def test_connection(
    api_key: str,
    model: str = DEFAULT_VERCEL_MODEL,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    timeout_sec: float = 45.0,
) -> str:
    """Verify Vercel AI Gateway API key & model access with a minimal request."""
    parsed = _call_structured_json(
        prompt="Respond with status ok.",
        system_instruction="Return JSON with key status set to ok.",
        response_schema={
            "type": "OBJECT",
            "properties": {"status": {"type": "STRING"}},
            "required": ["status"],
        },
        schema_name="health_check",
        api_key=api_key,
        model=model,
        base_url=base_url,
        temperature=0.0,
        timeout_sec=timeout_sec,
    )
    return str(parsed.get("status", "ok"))

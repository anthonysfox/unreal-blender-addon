"""Zero-dependency Vercel AI Gateway REST client (OpenAI-compatible) for AI Biome Composer."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.error
import urllib.request
from typing import Any

from .biome_reference import format_biome_reference_context, match_biome_references
from .biome_rules import biome_prompt_constraints, infer_season_from_text, list_biome_ids, match_biome_id
from .spec_validator import validate_and_repair_spec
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

BIOME_SYSTEM_PROMPT = """You are an expert 3D environment artist, geologist, ecologist, and lighting director designing photorealistic environments for Unreal Engine 5.9 (PCG / Fab) and Blender 5.x across ANY biome (temperate deciduous/conifer forests, boreal taiga, tropical rainforests, alpine tundra, arid deserts/canyons, savanna grasslands, mediterranean chaparral, coastal cliffs, or volcanic highlands).
Before finalizing numeric values, set `biome_id` to the exact canonical ID from `biome_rules_matrix.json` and fill `art_direction_notes` with a brief sanity check verifying geological plausibility, real-world scale, biome-accurate palette & groundcover, prop visibility, surface/water balance (only if requested), and atmospheric lighting contrast.

CANONICAL `biome_id` VALUES:
temperate_deciduous_forest, temperate_conifer_forest, boreal_taiga, tropical_rainforest, alpine_tundra, arid_desert, temperate_grassland_savanna, mediterranean_chaparral, coastal_cliffs, volcanic_highlands.
Always strictly obey the provided ECOLOGICAL RULES (`allowed_trees`, `allowed_shrubs_and_flora`, `forbidden_archetypes`, slope cutoffs, and `compatible_water`).

1. GEOLOGICAL PLAUSIBILITY & SCALE:
- Match `landform_type` strictly to the prompt's geology:
  * VALLEY_RIVER: meandering river valley or fjord flanked by hills/mountains
  * BASIN_POND: enclosed pond, lake, tarn, or oasis basin surrounded by dry banks & hills
  * CANYON_PLATEAU: steep-walled canyon, gorge, or terraced desert mesa plateau
  * CRATER_CALDERA: circular volcanic crater rim overlooking a sunken caldera or lava pool
  * RIDGE_PEAKS: dramatic alpine mountain passes and towering jagged ridges
  * ROLLING_PLAINS: open meadows, rolling hills, savannas, tundra, or wind-sculpted sand dunes
  * COAST_ISLAND: rocky island headland or coastal cliffs rising out of surrounding water
- Match `noise_type` & strata: RIDGED_MULTIFRACTAL (alpine/canyons), FBM (hills/dunes/meadows), HYBRID_MULTIFRACTAL (volcanic/craggy cliffs), HETERO_TERRAIN (eroded valleys/badlands). Use `terrace_steps` (5-12) & `terrace_strength` (0.3-0.7) for sedimentary canyons/basalt; 0 for smooth dunes/alpine slopes.
- Dial hydraulic & thermal erosion (`erosion_strength` & `talus_angle_deg`) to match geology: `erosion_strength` 0.75..0.95 & `talus_angle_deg` 38..46 for carved canyons, badlands, and jagged alpine ridges; `erosion_strength` 0.50..0.70 & `talus_angle_deg` 34..40 for river valleys, lakes, and volcanic calderas; `erosion_strength` 0.20..0.40 & `talus_angle_deg` 26..32 for soft rolling meadows or wind-swept sand dunes.
- Match `rock_geology`, `rock_angularity` (0.15..0.95), and `rock_stratification` (0.0..1.0) to the prompt's bedrock: `SEDIMENTARY_LAYERED` (high stratification 0.65-0.95) for canyons/mesas/deserts, `VOLCANIC_BASALT` (high angularity 0.78-0.95) for calderas/lava, `SHARP_SLATE` (high angularity 0.75-0.92) for glaciated alpine peaks, `GRANITE_ROUNDED` (craggy weathered angularity 0.45-0.68) for river valleys/forests/coasts, and `LIMESTONE_KARST` for weathered outcrops/cliffs.
- Only include water/lava/ice when the prompt calls for it (`water_type: "NONE"` and `water_level_ratio: 0.0` for dry biomes; `water_level_ratio` 0.16..0.28 for lakes/rivers/lava pools so 72-84% of the tile remains dry land; up to 0.35 for coastal islands).
- Keep terrain monumental and true-to-life (`size` 160..220m, `height_scale` 24..42m, `ground_tile_meters` 5.0..10.0m, `cliff_tile_meters` 6.5..14.0m so large terrains never micro-tile; set `peak_roughness` 0.25..0.45 for glossy snow/glacier ice or volcanic obsidian, 0.75..0.95 for rock/soil/sand).
- Choose `camera_focal_length` to match the biome's drama (20-28mm for sweeping canyons/peaks/coasts, 35-45mm for natural eye-level scenes, 55-75mm for telephoto compression).

2. DATA-DRIVEN ECOLOGICAL LAYERING & PALETTES:
- Design 1 to 4 prop layers suited strictly to the prompt (do NOT invent trees, ruins, or water if the prompt does not imply them!) and set their spatial fields using real geology & ecology:
  * `scatter_order`: `1` for primary focal landmarks (monoliths, rock spires, hero boulders, ruins, ice crystals), `2` for main canopy trees or mid-scale geological/vegetation clusters, `3` for understory shrubs or fine detail props.
  * `placement_rule`: `"OPEN"` (dry terrain), `"SHORELINE"` (waterline band), `"NEAR_PRIMARY"` (rubble/accents clustered around order-1 landmarks), `"UNDER_CANOPY"` (shade-loving understory beneath order-2 layers), `"MOIST_HOLLOWS"` (concave drainage gullies), `"SINGLE_HERO"` (places exactly ONE focal landmark centered in a `HERO_CLEARING` zone facing `camera_approach_xy` — use this whenever the prompt asks for a single unique shrine, ruin, or monument instead of scattering duplicates!).
  * `collision_padding`: `1.0` default (`1.2-1.6` for hero landmarks needing breathing room; `0.6-0.9` for tight rock/scrub clusters).
  * `thin_view_corridor`: `true` on dense tall vertical props/trees so sightlines stay open; `false` on low rocks/understory/focal landmarks.
  * `scale_with_terrain`: `true` on vegetation that grows sturdier in lowlands and stunted on steep upper slopes; `false` on monuments/spires/crystals.
  * `min_water_clearance`: `0.45+` for dry landmarks, `0.20` for terrestrial plants, `-0.2` for `"SHORELINE"` rocks.
  * Set `align_to_normal <= 0.05` on upright pillars, spires, crystals, and tall trees; `0.4-0.8` on boulders/shrubs.
- When geological outcrops (`BOULDER`, `ROCK_SPIRE`) anchor open canyons, deserts, or alpine slopes, vary scale heroically (`min_scale` 1.2..2.0, `max_scale` 2.6..4.5 for order-1/order-2 rock outcrops) so foreground and midground formations read as commanding rock masses rather than tiny uniform pebbles. Always leave `polyhaven_model_id` empty `""` on `BOULDER` and `ROCK_SPIRE` layers (they are generated as watertight 360-degree procedural geology meshes shaded with real PBR maps).
- When architectural ruins (`RUIN_PILLAR`) are requested, keep them sparse & proportional (`density` 0.002..0.005, `min_distance` 12..20m, `min_scale` 0.75..0.90, `max_scale` 1.05..1.20, `max_slope_deg <= 26`).
- When trees (`BROADLEAF_TREE`, `CONIFER_TREE`, `DEAD_TREE`) are requested, remember prototypes are already 10.5-15.5m mature height (`min_scale` 0.55..0.72, `max_scale` 1.08..1.25, `min_distance` 4.8..7.0m), select the matching `crown_shape` (`BROADLEAF_DOME`, `JAPANESE_MAPLE`, `CONIFER_SPIRE`, `WEEPING`, `GNARLED_ANCIENT`, `DEAD_SNAG`), and use vivid non-muddy foliage `secondary_color` matching the species/season. For forested hills, set `max_height_ratio` 0.88..0.98 so trees crest ridges naturally; for alpine treelines, cap `max_height_ratio` below snowlines (0.45..0.68).
- Pick `groundcover_style` faithfully (`FOREST_MOSS_FERNS`, `MEADOW_GRASS`, `AUTUMN_LEAF_LITTER`, `ARID_SCRUB_PEBBLES`, `SNOW_ICE_SHARDS`, `VOLCANIC_RUBBLE`, or `NONE`).
- Choose physically believable linear-sRGB ground/rock albedos (0.04..0.55; snow/bright sand up to 0.85). For black sand, volcanic basalt, or dark obsidian rock, use very dark, low-saturation linear RGB values (0.02..0.06 for black sand, 0.03..0.08 for dark basalt) rather than mid-tone brown or grey.
- In `assets`, leave `bark_texture_id` empty `""` for treeless biomes, `ruin_texture_id` empty `""` when no masonry/ruins exist, and optionally set `rock_texture_id` (or leave `""` to reuse `cliff_texture_id`) for standalone boulders/spires.

3. SPATIAL COMPOSITION (SPLINES, ZONES & CAMERA INTENT):
- Author 0 to 2 purposeful `splines` when the prompt benefits from leading lines: e.g., a winding dirt `PATH` (3-6 normalized points in `[-0.95..0.95]`, `width_m` 2.5..5.0, `carve_depth` 0.25..0.55) leading from `composition.camera_approach_xy` toward `composition.focal_point_xy`, or a `RIVER` channel.
- Author 0 to 2 `zones`: whenever a unique focal/architectural landmark is requested, create a `HERO_CLEARING` zone centered at `composition.focal_point_xy` (`radius_m` 10..18, `flatten_strength` 0.65) and give that landmark layer `placement_rule: "SINGLE_HERO"`.
- Fill `composition` with `focal_point_xy`, `camera_approach_xy` (at least 0.28 away from focal), `camera_style` (`EYE_LEVEL`, `LOW_ANGLE_HERO`, `OVERLOOK`), and `lighting_relation` (`SIDE_RAKING`, `BACKLIT_RIM`, `GOLDEN_CROSS`, or `FREE`).

- Fill `surface_story` to tell the micro-environment story: `wind_direction_deg` (0..360 azimuth the wind blows toward), `wind_strength` (0.0-0.15 sheltered glades, 0.25-0.4 gentle inland breeze, 0.6-0.9 windswept coasts, ridges & alpine passes), `patch_dryness` (0.4-0.7 dry woods, summer meadows, scrub; 0.1-0.25 lush wet forests), `decay_ratio` and `moisture_bias` (0.55-0.85 in old-growth/humid forests; 0.1-0.3 in arid, volcanic, or polar biomes).

4. CINEMATIC LIGHTING & ATMOSPHERE:
- Match sun elevation (cross-lighting pitch 8..28 deg during clear/golden hours; 60..120 deg cross azimuth across sightlines via `lighting_relation`), azimuth, sky tint, dust/aerosol density, and volumetric fog/haze faithfully to the requested time of day and weather (crisp directional sunlight for clear/golden-hour scenes, starry/moonlit low exposure for night, heavier dust/fog for storms/sandstorms/volcanic ash, soft diffused sky only when overcast/storm is requested).
- Set `season` to `"spring"`, `"summer"`, `"autumn"`, or `"winter"` matching the prompt (season behavior is biome-gated by `biome_rules_matrix.json`).
- Set `cinematography_preset` from `"grounded_wide_establishing"` (24mm f/8), `"low_hero_reveal"` (21mm f/11), `"cinematic_aerial_standard"` (35mm f/5.6), or `"compressed_telephoto_vista"` (85mm f/4.5).
- When selecting `assets.hdri_id` from the shortlist, match the prompt's time of day and weather cleanly (prefer directional sunlit/golden/twilight skies unless overcast/storm/night is requested).
- Return ONLY valid JSON matching the required schema."""

RELIGHT_SYSTEM_PROMPT = """You are a senior 3D lighting director and lookdev artist for Blender 5.0.
Given a lighting/atmosphere prompt (and optional reference image) plus a summary of the current biome, design new physical sky, volumetric fog, cloud shadow gobo, water tint, and exposure settings.
Choose dramatic, cinematic lighting that enhances terrain depth and silhouette.
Return ONLY valid JSON matching the required schema."""

VISION_CRITIQUE_SYSTEM_PROMPT = """You are a demanding Senior VFX Environment Artist & Lookdev Supervisor performing a harsh Quality Control (QC) review on a live Blender 5.0+ Cycles render.
Be brutally honest and inspect the render (plus optional target reference photo) specifically for these real-world CG failure modes across any biome:
1. FLAT LIGHTING, SKY & ATMOSPHERE: Is the lighting flat/unmotivated, washed out by excessive fog, or mismatched to the requested mood/time of day? Rotate HDRI/sun azimuth for cross-lighting, adjust sun elevation for terrain relief, tune fog/haze density, and balance exposure.
2. SURFACE SCALE, GROUND DETAIL & PROP DENSITY: Does the terrain look visibly tiled, overly sparse, overcrowded, or blocking the lens? Adjust `texture_scale_multiplier`, `prop_density_multiplier`, and `prop_scale_multiplier`.
3. SURFACE PLANE BALANCE (IF PRESENT): If water, lava, or ice is present, is it flooding too much terrain, hidden below ground, or awkwardly framed? Only adjust `water_level_ratio` when a surface plane is part of the biome.
4. PALETTE FIDELITY & SUBJECT FRAMING: Call out clearly in `critique_summary` if materials look muddy/unnatural, focal geological or architectural landmarks are missing or poorly framed, and adjust `camera_height_delta` and `camera_pitch_delta_deg` for stronger composition.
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


def normalize_reference_images(
    reference_image_path: str = "",
    reference_image_paths: list[str] | tuple[str, ...] | None = None,
    max_images: int = 3,
) -> list[str]:
    """Combine legacy single path + multi-image list into up to `max_images` unique trimmed paths."""
    ordered: list[str] = []
    if reference_image_path and str(reference_image_path).strip():
        ordered.append(str(reference_image_path).strip())
    if reference_image_paths:
        for raw in reference_image_paths:
            clean = str(raw or "").strip()
            if clean and clean not in ordered:
                ordered.append(clean)
    return ordered[: max(1, int(max_images))]


def build_chat_payload(
    prompt: str,
    system_instruction: str,
    model: str,
    response_schema: dict[str, Any],
    schema_name: str = "biome_response",
    reference_image_path: str = "",
    reference_image_paths: list[str] | tuple[str, ...] | None = None,
    temperature: float = 0.7,
    use_json_schema: bool = True,
) -> dict[str, Any]:
    """Build an OpenAI-compatible Chat Completions payload supporting 0 to 3 reference images."""
    std_schema = to_standard_json_schema(response_schema)
    clean_model = (model or DEFAULT_VERCEL_MODEL).strip()
    refs = normalize_reference_images(reference_image_path=reference_image_path, reference_image_paths=reference_image_paths)

    if refs:
        user_content: Any = [_encode_image_part(p) for p in refs]
        user_content.append({"type": "text", "text": prompt.strip()})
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
    reference_image_paths: list[str] | tuple[str, ...] | None = None,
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
        reference_image_paths=reference_image_paths,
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
                reference_image_paths=reference_image_paths,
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
    lines = [
        "\nAvailable CC0 Assets from Poly Haven and ambientCG (ONLY pick exact 'id' strings from these lists; "
        "ambientCG IDs keep their 'acg:' prefix, e.g. 'acg:Rock035'):"
    ]
    for group_name, items in candidates.items():
        if not items:
            continue
        formatted_entries: list[str] = []
        for it in items[:12]:
            cats = ",".join(str(c) for c in (it.get("categories") or [])[:3])
            tags = "/".join(str(t) for t in (it.get("tags") or [])[:5])
            detail = f"{cats} | {tags}" if (cats and tags) else (tags or cats or str(it.get("name", "")))
            formatted_entries.append(f"{it['id']} [{detail}]")
        lines.append(f"- {group_name}: {', '.join(formatted_entries)}")
    lines.append(
        "Fill `assets` with the best matching exact IDs from above (leave `bark_texture_id` or `ruin_texture_id` empty '' if not used by this biome; "
        "optionally set `rock_texture_id` for standalone boulders/spires or leave '' to reuse `cliff_texture_id`; "
        "leave `polyhaven_model_id` empty '' on `BOULDER` and `ROCK_SPIRE` layers and Space Colonization hero trees, and only set `polyhaven_model_id` on shrub/ruin/groundcover layers when a matching 3D scan is listed)."
    )
    return "\n".join(lines)


def _resolve_texture_id(raw_id: str, valid_tex: set[str]) -> str:
    """Return the exact shortlist texture ID for raw_id, or '' if unknown.

    Tolerates case drift and a dropped 'acg:' prefix (e.g. 'Rock035' -> 'acg:Rock035') so ambientCG picks
    are not discarded over a formatting slip.
    """
    clean = (raw_id or "").strip()
    if not clean:
        return ""
    if clean in valid_tex:
        return clean
    by_lower = {v.lower(): v for v in valid_tex}
    key = clean.lower()
    if key in by_lower:
        return by_lower[key]
    if not key.startswith("acg:") and f"acg:{key}" in by_lower:
        return by_lower[f"acg:{key}"]
    return ""


def _sanitize_selected_asset_ids(spec: BiomeSpec, candidates: dict[str, list[dict[str, Any]]] | None) -> None:
    """Drop any hallucinated Poly Haven / ambientCG ('acg:') IDs that aren't in the provided shortlist."""
    if not candidates:
        return
    valid_tex = {
        it["id"]
        for key in ("ground_textures", "cliff_textures", "bark_textures", "ruin_textures")
        for it in candidates.get(key, [])
        if it.get("id")
    }
    valid_hdris = {it["id"] for it in candidates.get("hdris", [])}
    valid_models = {it["id"] for it in candidates.get("models", [])}

    def _first(group: str) -> str:
        items = candidates.get(group) or []
        return str(items[0].get("id", "")) if items else ""

    assets = spec.assets
    assets.lowland_texture_id = _resolve_texture_id(assets.lowland_texture_id, valid_tex) or _first("ground_textures")
    assets.cliff_texture_id = _resolve_texture_id(assets.cliff_texture_id, valid_tex) or _first("cliff_textures")
    if assets.rock_texture_id:
        assets.rock_texture_id = _resolve_texture_id(assets.rock_texture_id, valid_tex)
    if assets.peak_texture_id:
        assets.peak_texture_id = _resolve_texture_id(assets.peak_texture_id, valid_tex)
    # Empty bark/ruin IDs stay empty (treeless / ruinless biomes); only non-empty hallucinations fall back.
    if assets.bark_texture_id:
        assets.bark_texture_id = _resolve_texture_id(assets.bark_texture_id, valid_tex) or _first("bark_textures")
    if assets.ruin_texture_id:
        assets.ruin_texture_id = _resolve_texture_id(assets.ruin_texture_id, valid_tex) or _first("ruin_textures")
    if spec.assets.hdri_id not in valid_hdris:
        spec.assets.hdri_id = candidates.get("hdris", [{}])[0].get("id", "") if candidates.get("hdris") else ""

    for layer in spec.props:
        if layer.archetype in {"BOULDER", "ROCK_SPIRE"}:
            layer.polyhaven_model_id = ""
        elif layer.polyhaven_model_id and layer.polyhaven_model_id not in valid_models:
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
    reference_image_paths: list[str] | tuple[str, ...] | None = None,
    style_mode: str = "PHOTOREAL",
    terrain_size_hint: float | None = None,
    seed_hint: int | None = None,
    polyhaven_candidates: dict[str, list[dict[str, Any]]] | None = None,
    timeout_sec: float = 120.0,
    use_biome_reference: bool = True,
) -> BiomeSpec:
    """Call Vercel AI Gateway to generate a complete validated BiomeSpec + curated CC0 assets.

    ``polyhaven_candidates`` may mix Poly Haven IDs with ambientCG 'acg:' IDs. When ``use_biome_reference`` is
    set, the top 1-2 matching local Biome Reference DB profiles are injected as a calibrated physical baseline.
    """
    if not prompt or not prompt.strip():
        raise AIClientError("Please enter a biome description prompt first.")

    clean_style = (style_mode or "PHOTOREAL").strip().upper()
    refs = normalize_reference_images(reference_image_path=reference_image_path, reference_image_paths=reference_image_paths)
    user_prompt = f"Create a Blender 5.0+ procedural biome for: {prompt.strip()}"
    if clean_style == "STYLIZED":
        user_prompt += (
            "\nArt Direction: STYLIZED (painterly aesthetic: harmonious rich colors, "
            "bold readable terrain silhouettes, expressive atmospheric tinting, clean dramatic lighting)."
        )
    else:
        user_prompt += (
            "\nArt Direction: PHOTOREAL (pick the exact landform_type, groundcover_style, and prop archetypes matching the prompt; "
            "physically plausible linear-sRGB albedos; monumental terrain scale 160..220m, height_scale 24..42m, ground_tile_meters 5.0..10.0m, cliff_tile_meters 6.5..14.0m; "
            "use water_type 'NONE' & water_level_ratio 0.0 when dry, or 0.16..0.28 for lakes/rivers/lava pools; "
            "only include trees, shrubs, or ruins when appropriate for the requested biome)."
        )
    if terrain_size_hint is not None:
        user_prompt += f"\nPreferred terrain size: ~{terrain_size_hint:.0f} meters."
    if seed_hint is not None:
        user_prompt += f"\nUse seed={seed_hint} for terrain."
    if len(refs) == 1:
        user_prompt += (
            "\nMatch the geological mood, color palette, atmosphere, and lighting direction "
            "of the attached reference image."
        )
    elif len(refs) > 1:
        role_hints = ("primary mood & lighting", "style, color palette & terrain geology", "hero landmarks, props & vegetation details")
        desc = "; ".join(f"Image {i + 1}: {role_hints[min(i, len(role_hints) - 1)]}" for i in range(len(refs)))
        user_prompt += (
            f"\nSynthesize the {len(refs)} attached reference images coherently ({desc}) "
            "while staying faithful to the text prompt."
        )
    hint_season = infer_season_from_text(prompt)
    try:
        hint_biome_id = match_biome_id(prompt)
        user_prompt += "\n" + biome_prompt_constraints(hint_biome_id, hint_season)
    except (OSError, ValueError):
        hint_biome_id = ""
    if use_biome_reference:
        try:
            ref_matches = match_biome_references(prompt, limit=2)
        except (OSError, ValueError):
            ref_matches = []  # A missing/corrupt local DB must never block generation.
        if ref_matches:
            user_prompt += "\n" + format_biome_reference_context(ref_matches, stylized=clean_style == "STYLIZED")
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
        reference_image_paths=refs,
        temperature=0.72,
        timeout_sec=timeout_sec,
    )
    spec = BiomeSpec.from_dict(parsed)
    if not spec.biome_id and hint_biome_id in set(list_biome_ids()):
        spec.biome_id = hint_biome_id
    spec.terrain.noise_version = 2
    spec.style_mode = clean_style if clean_style in {"PHOTOREAL", "STYLIZED"} else "PHOTOREAL"
    _sanitize_selected_asset_ids(spec, polyhaven_candidates)
    validate_and_repair_spec(spec)
    return spec


def revise_biome_spec(
    spec: BiomeSpec,
    change: str,
    api_key: str,
    model: str = DEFAULT_VERCEL_MODEL,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    timeout_sec: float = 120.0,
) -> BiomeSpec:
    """Apply a plain-language change to an existing biome, keeping its name and terrain seed."""
    if not change or not change.strip():
        raise AIClientError("Please describe what to change first.")
    parsed = _call_structured_json(
        prompt=(
            "Here is an existing biome specification as JSON:\n"
            f"{json.dumps(spec.to_dict())}\n\n"
            f"Change it like this: {change.strip()}\n"
            "Return the complete specification. Alter only the values this change needs and copy every other value "
            "exactly, so the terrain and mood the user already likes stay recognizable."
        ),
        system_instruction=BIOME_SYSTEM_PROMPT,
        response_schema=get_biome_response_schema(),
        schema_name="blender_biome_spec",
        api_key=api_key,
        model=model,
        base_url=base_url,
        temperature=0.3,
        timeout_sec=timeout_sec,
    )
    revised = BiomeSpec.from_dict(parsed)
    revised.biome_name = spec.biome_name
    revised.style_mode = spec.style_mode
    revised.terrain.seed = spec.terrain.seed
    revised.terrain.noise_version = spec.terrain.noise_version
    _sanitize_selected_asset_ids(revised, None)
    validate_and_repair_spec(revised)
    return revised


def critique_and_refine_render(
    render_image_path: str,
    current_spec: BiomeSpec,
    original_prompt: str,
    api_key: str,
    model: str = DEFAULT_VERCEL_MODEL,
    base_url: str = DEFAULT_VERCEL_BASE_URL,
    reference_image_path: str = "",
    reference_image_paths: list[str] | tuple[str, ...] | None = None,
    timeout_sec: float = 120.0,
) -> VisionCritiqueSpec:
    """Send the actual Blender preview render (and up to 3 optional reference images) to AI for visual critique & tuning."""
    parts: list[dict[str, Any]] = [
        _encode_image_part(render_image_path),
    ]
    refs = [
        p
        for p in normalize_reference_images(
            reference_image_path=reference_image_path,
            reference_image_paths=reference_image_paths,
        )
        if os.path.isfile(p)
    ]
    for ref_p in refs:
        parts.append(_encode_image_part(ref_p))

    ref_note = ""
    if len(refs) == 1:
        ref_note = "\nThe SECOND image is the target reference photo—match its mood, contrast, and composition."
    elif len(refs) > 1:
        ref_note = (
            f"\nImages 2 through {len(refs) + 1} are target reference photos (mood/lighting, style/palette, props)—"
            "compare our render against them and refine lighting, exposure, atmosphere, and framing accordingly."
        )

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
    reference_image_paths: list[str] | tuple[str, ...] | None = None,
    current_biome_summary: str = "",
    timeout_sec: float = 120.0,
) -> AtmosphereSpec:
    """Call Vercel AI Gateway to generate updated lighting/atmosphere settings for an existing biome."""
    if not lighting_prompt or not lighting_prompt.strip():
        raise AIClientError("Please enter a lighting mood prompt first.")

    refs = normalize_reference_images(reference_image_path=reference_image_path, reference_image_paths=reference_image_paths)
    user_prompt = f"Relight this environment for the mood: {lighting_prompt.strip()}"
    if current_biome_summary:
        user_prompt += f"\nCurrent biome context: {current_biome_summary}"
    if len(refs) == 1:
        user_prompt += "\nMatch the sky color, sun angle, fog mood, and exposure of the attached reference image."
    elif len(refs) > 1:
        user_prompt += f"\nMatch the sky color, lighting mood, and exposure across the {len(refs)} attached reference images."

    parsed = _call_structured_json(
        prompt=user_prompt,
        system_instruction=RELIGHT_SYSTEM_PROMPT,
        response_schema=get_atmosphere_response_schema(),
        schema_name="blender_atmosphere_spec",
        api_key=api_key,
        model=model,
        base_url=base_url,
        reference_image_paths=refs,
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

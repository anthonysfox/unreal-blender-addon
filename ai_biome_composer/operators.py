"""Blender 5.0 operators (Poly Haven + ambientCG PBR/HDRI/3D curation, Vercel AI generation, Vision Critique & Polish)."""

from __future__ import annotations

import json
import os
import random
import threading
from pathlib import Path
from typing import Any

import bpy
from bpy_extras.io_utils import ExportHelper, ImportHelper

from .core.ai_client import (
    AIClientError,
    DEFAULT_VERCEL_BASE_URL,
    DEFAULT_VERCEL_MODEL,
    critique_and_refine_render,
    generate_atmosphere_spec,
    generate_biome_spec,
    test_connection,
)
from .core.asset_loader import DownloadedAssetBundle, download_biome_assets
from .blender.camera import apply_camera_preset
from .blender.assembler import (
    TERRAIN_OBJECT_NAME,
    apply_atmosphere_only,
    apply_vision_critique,
    build_biome_in_scene,
    clear_active_biome,
    randomize_active_biome_seeds,
    render_preview_for_critique,
    sync_camera_keepout,
)
from .blender.node_graph import logger
from .core.ambientcg_client import build_ambientcg_candidates, merge_ambientcg_candidates
from .core.polyhaven_client import build_candidate_shortlist
from .core.reference_fetcher import fetch_wikimedia_reference_photos
from .core.schema import AtmosphereSpec, BiomeSpec, CameraPresetSpec, VisionCritiqueSpec, get_builtin_preset
from .export.ue5_exporter import export_ue5_pack, format_landscape_report, resolve_export_dir, spec_from_scene


def _get_addon_prefs(context: bpy.types.Context):
    addon = context.preferences.addons.get(__package__)
    return addon.preferences if addon else None


def _resolve_model(prefs: Any) -> str:
    if prefs is None:
        return DEFAULT_VERCEL_MODEL
    custom = (getattr(prefs, "custom_model", "") or "").strip()
    if custom:
        return custom
    return getattr(prefs, "model", DEFAULT_VERCEL_MODEL) or DEFAULT_VERCEL_MODEL


def _resolve_base_url(prefs: Any) -> str:
    if prefs is None:
        return DEFAULT_VERCEL_BASE_URL
    url = (getattr(prefs, "base_url", "") or "").strip()
    return url or DEFAULT_VERCEL_BASE_URL


def _resolve_timeout(prefs: Any) -> float:
    if prefs is None:
        return 120.0
    return float(max(30, getattr(prefs, "request_timeout", 120) or 120))


def _resolve_abs_path(raw_path: str) -> str:
    if not raw_path or not raw_path.strip():
        return ""
    return bpy.path.abspath(raw_path.strip())


def _collect_reference_images(props: Any) -> list[str]:
    """Collect up to 3 resolved, deduplicated reference image paths from scene.ai_biome."""
    paths: list[str] = []
    for attr in ("reference_image", "reference_image_2", "reference_image_3"):
        resolved = _resolve_abs_path(getattr(props, attr, ""))
        if resolved and resolved not in paths:
            paths.append(resolved)
    return paths[:3]


def _with_auto_reference(ref_imgs: list[str], auto_path: str) -> list[str]:
    """Append the auto-fetched Wikimedia photo (if it still exists) after user references, capped at 3."""
    clean = (auto_path or "").strip()
    if clean and os.path.isfile(clean) and clean not in ref_imgs and len(ref_imgs) < 3:
        return [*ref_imgs, clean]
    return list(ref_imgs)


def _tag_redraw_view3d(context: bpy.types.Context) -> None:
    if context.screen is None:
        return
    for area in context.screen.areas:
        if area.type == "VIEW_3D":
            area.tag_redraw()


class _AsyncAIBaseOperator(bpy.types.Operator):
    """Modal timer base class running network & Poly Haven downloads off Blender's UI thread."""

    _timer: Any = None
    _thread: threading.Thread | None = None
    _result: Any = None
    _error: str | None = None
    _live_status: str = ""

    def _validate_and_start(self, context: bpy.types.Context) -> set[str]:
        raise NotImplementedError

    def _on_complete(self, context: bpy.types.Context, result: Any) -> None:
        raise NotImplementedError

    def _set_progress(self, text: str) -> None:
        self._live_status = text

    def _start_worker(self, context: bpy.types.Context, status_text: str, target_fn) -> set[str]:
        props = context.scene.ai_biome
        if props.is_busy:
            self.report({"WARNING"}, "An AI request is already running.")
            return {"CANCELLED"}

        if not getattr(bpy.app, "online_access", True):
            self.report(
                {"ERROR"},
                "Online access is disabled in Blender Preferences (System > Network > Allow Online Access).",
            )
            return {"CANCELLED"}

        self._result = None
        self._error = None
        self._live_status = status_text
        props.is_busy = True
        props.status_message = status_text
        _tag_redraw_view3d(context)

        def _runner():
            try:
                self._result = target_fn()
            except Exception as exc:
                self._error = str(exc)

        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()

        wm = context.window_manager
        self._timer = wm.event_timer_add(0.12, window=context.window)
        wm.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        if event.type != "TIMER":
            return {"PASS_THROUGH"}

        props = context.scene.ai_biome
        if self._live_status and props.status_message != self._live_status:
            props.status_message = self._live_status
            _tag_redraw_view3d(context)

        if self._thread is not None and self._thread.is_alive():
            return {"PASS_THROUGH"}

        wm = context.window_manager
        if self._timer is not None:
            wm.event_timer_remove(self._timer)
            self._timer = None

        props.is_busy = False

        if self._error:
            props.status_message = f"Error: {self._error[:120]}"
            self.report({"ERROR"}, self._error)
            _tag_redraw_view3d(context)
            return {"CANCELLED"}

        try:
            self._on_complete(context, self._result)
        except Exception as exc:
            props.status_message = f"Build error: {str(exc)[:120]}"
            self.report({"ERROR"}, f"Failed to build biome in Blender: {exc}")
            _tag_redraw_view3d(context)
            return {"CANCELLED"}

        _tag_redraw_view3d(context)
        return {"FINISHED"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        return self._validate_and_start(context)


class AIBIOME_OT_generate(_AsyncAIBaseOperator):
    """Curate real Poly Haven PBR textures/HDRI/3D models via Vercel AI and build the biome"""

    bl_idname = "aibiome.generate"
    bl_label = "Generate Biome"
    bl_options = {"REGISTER", "UNDO"}

    def _validate_and_start(self, context: bpy.types.Context) -> set[str]:
        prefs = _get_addon_prefs(context)
        api_key = getattr(prefs, "api_key", "") if prefs else ""
        model = _resolve_model(prefs)
        base_url = _resolve_base_url(prefs)
        timeout_sec = _resolve_timeout(prefs)
        props = context.scene.ai_biome

        prompt = props.prompt.strip()
        if not prompt:
            self.report({"ERROR"}, "Enter an environment prompt first.")
            return {"CANCELLED"}

        ref_imgs = _collect_reference_images(props)
        style_mode = props.style_mode
        perf_tier = props.performance_tier
        use_ph = props.use_polyhaven_assets and style_mode == "PHOTOREAL"
        use_hdri = props.use_real_hdri and style_mode == "PHOTOREAL"
        size_hint = float(props.terrain_size_override) if props.use_size_override else None
        seed_hint = random.randint(1, 99999) if props.randomize_seed else int(props.seed)
        auto_fetch_ref = bool(getattr(props, "auto_fetch_reference_photo", False)) and len(ref_imgs) < 3

        def _task() -> tuple[BiomeSpec, DownloadedAssetBundle, str]:
            gen_refs = list(ref_imgs)
            auto_ref_path = ""
            if auto_fetch_ref:
                self._set_progress("Fetching Wikimedia reference photo...")
                photos = fetch_wikimedia_reference_photos(prompt, max_images=1)  # returns [] on any failure
                if photos:
                    auto_ref_path = str(photos[0])
                    gen_refs = _with_auto_reference(gen_refs, auto_ref_path)

            candidates = None
            if use_ph or use_hdri:
                self._set_progress("Searching Poly Haven CC0 catalog...")
                try:
                    candidates = build_candidate_shortlist(prompt)
                except Exception as exc:
                    logger.warning("Poly Haven catalog lookup failed, continuing procedurally: %s", exc)
                    candidates = None
            if use_ph:
                self._set_progress("Searching ambientCG CC0 materials...")
                try:
                    acg_candidates = build_ambientcg_candidates(prompt)
                    if any(acg_candidates.values()):
                        candidates = merge_ambientcg_candidates(candidates, acg_candidates)
                except Exception as exc:
                    logger.warning("ambientCG lookup failed, continuing with Poly Haven only: %s", exc)

            self._set_progress(f"Designing biome with {model}...")
            spec = generate_biome_spec(
                prompt=prompt,
                api_key=api_key,
                model=model,
                base_url=base_url,
                reference_image_paths=gen_refs,
                style_mode=style_mode,
                terrain_size_hint=size_hint,
                seed_hint=seed_hint,
                polyhaven_candidates=candidates,
                timeout_sec=timeout_sec,
            )

            bundle = DownloadedAssetBundle()
            if use_ph or use_hdri:
                bundle = download_biome_assets(
                    spec,
                    performance_tier=perf_tier,
                    use_hdri=use_hdri,
                    use_models=use_ph,
                    progress_cb=self._set_progress,
                )
            self._set_progress("Assembling Blender scene...")
            return spec, bundle, auto_ref_path

        return self._start_worker(context, "Starting biome generation...", _task)

    def _on_complete(self, context: bpy.types.Context, result: tuple[BiomeSpec, DownloadedAssetBundle, str]) -> None:
        spec, bundle, auto_ref_path = result
        props = context.scene.ai_biome
        # Always overwrite so Vision Critique never reuses a photo fetched for an earlier prompt.
        props.last_auto_reference_path = auto_ref_path
        if props.use_size_override:
            spec.terrain.size = float(props.terrain_size_override)

        build_biome_in_scene(
            scene=context.scene,
            spec=spec,
            style_mode=props.style_mode,
            performance_tier=props.performance_tier,
            optimize_render=props.auto_optimize_render,
            create_camera=props.create_camera,
            replace_existing=True,
            asset_bundle=bundle,
            use_hdri=props.use_real_hdri,
        )
        pbr_count = len(bundle.pbr)
        model_count = len(bundle.models)
        hdri_tag = "+HDRI" if bundle.hdri_path else ""
        props.status_message = f"Built: {spec.biome_name} ({pbr_count} PBR, {model_count} 3D{hdri_tag})"
        props.last_critique_notes = ""
        self.report({"INFO"}, f"Generated '{spec.biome_name}' with {pbr_count} PBR sets & {model_count} 3D scans.")


class AIBIOME_OT_vision_polish(_AsyncAIBaseOperator):
    """Render a quick preview of the current scene, let Vercel AI visually critique it, and auto-polish"""

    bl_idname = "aibiome.vision_polish"
    bl_label = "Vision Critique & Polish (AI)"
    bl_options = {"REGISTER", "UNDO"}

    def _validate_and_start(self, context: bpy.types.Context) -> set[str]:
        prefs = _get_addon_prefs(context)
        api_key = getattr(prefs, "api_key", "") if prefs else ""
        model = _resolve_model(prefs)
        base_url = _resolve_base_url(prefs)
        timeout_sec = _resolve_timeout(prefs)
        props = context.scene.ai_biome

        if not props.last_spec_json:
            self.report({"ERROR"}, "Generate or apply a biome before running Vision Critique.")
            return {"CANCELLED"}

        try:
            spec = BiomeSpec.from_dict(json.loads(props.last_spec_json))
        except Exception as exc:
            self.report({"ERROR"}, f"Could not parse active biome spec: {exc}")
            return {"CANCELLED"}

        # Render fast 640x360 preview on the main thread (Blender render requires main thread)
        props.status_message = "Rendering 640x360 preview for AI..."
        _tag_redraw_view3d(context)
        try:
            preview_path = render_preview_for_critique(context.scene)
        except Exception as exc:
            self.report({"ERROR"}, f"Preview render failed: {exc}")
            return {"CANCELLED"}

        # Reuse the exact Wikimedia photo the biome was generated against, alongside user references.
        ref_imgs = _with_auto_reference(_collect_reference_images(props), getattr(props, "last_auto_reference_path", ""))
        orig_prompt = props.prompt.strip() or spec.biome_name
        perf_tier = props.performance_tier
        use_hdri = props.use_real_hdri and spec.style_mode == "PHOTOREAL"
        use_ph = props.use_polyhaven_assets and spec.style_mode == "PHOTOREAL"

        def _task() -> tuple[BiomeSpec, VisionCritiqueSpec, DownloadedAssetBundle]:
            self._set_progress(f"AI inspecting render ({model})...")
            critique = critique_and_refine_render(
                render_image_path=str(preview_path),
                current_spec=spec,
                original_prompt=orig_prompt,
                api_key=api_key,
                model=model,
                base_url=base_url,
                reference_image_paths=ref_imgs,
                timeout_sec=timeout_sec,
            )
            # Re-resolve cached Poly Haven files quickly (no redownload if cached)
            bundle = DownloadedAssetBundle()
            if use_ph or use_hdri:
                bundle = download_biome_assets(
                    spec,
                    performance_tier=perf_tier,
                    use_hdri=use_hdri,
                    use_models=False,
                )
            return spec, critique, bundle

        return self._start_worker(context, "Sending render to AI critic...", _task)

    def _on_complete(
        self,
        context: bpy.types.Context,
        result: tuple[BiomeSpec, VisionCritiqueSpec, DownloadedAssetBundle],
    ) -> None:
        spec, critique, bundle = result
        props = context.scene.ai_biome
        apply_vision_critique(
            scene=context.scene,
            spec=spec,
            critique=critique,
            asset_bundle=bundle,
            use_hdri=props.use_real_hdri,
        )
        props.status_message = "Vision polish applied!"
        self.report({"INFO"}, f"AI Critique: {critique.critique_summary}")


class AIBIOME_OT_relight(_AsyncAIBaseOperator):
    """Keep terrain and props, and use Vercel AI to relight the sky, fog, and water"""

    bl_idname = "aibiome.relight"
    bl_label = "Relight Atmosphere"
    bl_options = {"REGISTER", "UNDO"}

    def _validate_and_start(self, context: bpy.types.Context) -> set[str]:
        prefs = _get_addon_prefs(context)
        api_key = getattr(prefs, "api_key", "") if prefs else ""
        model = _resolve_model(prefs)
        base_url = _resolve_base_url(prefs)
        timeout_sec = _resolve_timeout(prefs)
        props = context.scene.ai_biome

        lighting_prompt = (props.relight_prompt or props.prompt).strip()
        if not lighting_prompt:
            self.report({"ERROR"}, "Enter a lighting mood prompt first.")
            return {"CANCELLED"}

        ref_imgs = _collect_reference_images(props)
        summary = f"{props.last_biome_name}: {props.last_mood_summary}".strip(": ")
        spec = BiomeSpec.from_dict(json.loads(props.last_spec_json)) if props.last_spec_json else BiomeSpec()
        perf_tier = props.performance_tier
        use_ph = props.use_polyhaven_assets and props.style_mode == "PHOTOREAL"

        def _task() -> tuple[AtmosphereSpec, DownloadedAssetBundle]:
            atmo = generate_atmosphere_spec(
                lighting_prompt=lighting_prompt,
                api_key=api_key,
                model=model,
                base_url=base_url,
                reference_image_paths=ref_imgs,
                current_biome_summary=summary,
                timeout_sec=timeout_sec,
            )
            bundle = DownloadedAssetBundle()
            if use_ph:
                bundle = download_biome_assets(spec, performance_tier=perf_tier, use_hdri=False, use_models=False)
            return atmo, bundle

        return self._start_worker(context, f"Relighting via {model}...", _task)

    def _on_complete(self, context: bpy.types.Context, result: tuple[AtmosphereSpec, DownloadedAssetBundle]) -> None:
        atmo, bundle = result
        props = context.scene.ai_biome
        spec = BiomeSpec.from_dict(json.loads(props.last_spec_json)) if props.last_spec_json else BiomeSpec()
        # Use physical sky for relighting so custom sun angle & sky tint apply directly
        apply_atmosphere_only(
            context.scene,
            spec,
            atmo,
            style_mode=props.style_mode,
            asset_bundle=bundle,
            use_hdri=False,
        )
        props.status_message = "Updated atmosphere & lighting."
        self.report({"INFO"}, "Relit biome atmosphere with Vercel AI.")


class AIBIOME_OT_apply_preset(bpy.types.Operator):
    """Build one of the built-in procedural biome presets offline (no API key needed)"""

    bl_idname = "aibiome.apply_preset"
    bl_label = "Apply Built-in Preset"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        props = context.scene.ai_biome
        spec = get_builtin_preset(props.builtin_preset)
        if props.use_size_override:
            spec.terrain.size = float(props.terrain_size_override)
        if props.randomize_seed:
            spec.terrain.seed = random.randint(1, 99999)
        build_biome_in_scene(
            scene=context.scene,
            spec=spec,
            style_mode=props.style_mode,
            performance_tier=props.performance_tier,
            optimize_render=props.auto_optimize_render,
            create_camera=props.create_camera,
            replace_existing=True,
        )
        props.status_message = f"Preset ({props.style_mode.title()}): {spec.biome_name}"
        self.report({"INFO"}, f"Applied built-in preset '{spec.biome_name}'.")
        return {"FINISHED"}


class AIBIOME_OT_apply_style_quality(_AsyncAIBaseOperator):
    """Rebuild the active biome with the selected Style, Performance Tier, and PBR/HDRI toggles"""

    bl_idname = "aibiome.apply_style_quality"
    bl_label = "Re-Apply Style & Quality"
    bl_options = {"REGISTER", "UNDO"}

    def _validate_and_start(self, context: bpy.types.Context) -> set[str]:
        props = context.scene.ai_biome
        if not props.last_spec_json:
            self.report({"WARNING"}, "Generate or apply a biome first.")
            return {"CANCELLED"}
        try:
            spec = BiomeSpec.from_dict(json.loads(props.last_spec_json))
        except Exception as exc:
            self.report({"ERROR"}, f"Could not read active biome spec: {exc}")
            return {"CANCELLED"}

        style_mode = props.style_mode
        perf_tier = props.performance_tier
        use_ph = props.use_polyhaven_assets and style_mode == "PHOTOREAL"
        use_hdri = props.use_real_hdri and style_mode == "PHOTOREAL"

        # If Stylized or offline, rebuild synchronously with zero network wait
        if not (use_ph or use_hdri) or not getattr(bpy.app, "online_access", True):
            build_biome_in_scene(
                scene=context.scene,
                spec=spec,
                style_mode=style_mode,
                performance_tier=perf_tier,
                optimize_render=props.auto_optimize_render,
                create_camera=False,
                replace_existing=True,
                asset_bundle=DownloadedAssetBundle(),
                use_hdri=False,
            )
            props.status_message = f"Applied {style_mode.title()} / {perf_tier.title()}"
            return {"FINISHED"}

        def _task() -> tuple[BiomeSpec, DownloadedAssetBundle]:
            bundle = download_biome_assets(
                spec,
                performance_tier=perf_tier,
                use_hdri=use_hdri,
                use_models=use_ph,
                progress_cb=self._set_progress,
            )
            return spec, bundle

        return self._start_worker(context, "Loading cached Poly Haven assets...", _task)

    def _on_complete(self, context: bpy.types.Context, result: tuple[BiomeSpec, DownloadedAssetBundle]) -> None:
        spec, bundle = result
        props = context.scene.ai_biome
        build_biome_in_scene(
            scene=context.scene,
            spec=spec,
            style_mode=props.style_mode,
            performance_tier=props.performance_tier,
            optimize_render=props.auto_optimize_render,
            create_camera=False,
            replace_existing=True,
            asset_bundle=bundle,
            use_hdri=props.use_real_hdri,
        )
        props.status_message = f"Applied {props.style_mode.title()} / {props.performance_tier.title()}"


class AIBIOME_OT_shuffle_seed(bpy.types.Operator):
    """Randomize the terrain and prop scatter seeds instantaneously without calling AI"""

    bl_idname = "aibiome.shuffle_seed"
    bl_label = "New Seed"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        new_seed = random.randint(1, 99999)
        if not randomize_active_biome_seeds(context.scene, new_seed):
            self.report({"WARNING"}, "No active AI Biome terrain found.")
            return {"CANCELLED"}
        context.scene.ai_biome.seed = new_seed
        context.scene.ai_biome.status_message = f"Shuffled biome seed -> {new_seed}"
        return {"FINISHED"}


class AIBIOME_OT_toggle_helper(bpy.types.Operator):
    """Toggle viewport/render visibility of Fog Domain or Cloud Gobo"""

    bl_idname = "aibiome.toggle_helper"
    bl_label = "Toggle Atmosphere Helper"
    bl_options = {"REGISTER", "UNDO"}

    object_name: bpy.props.StringProperty(default="AI_Biome_Fog_Domain")

    def execute(self, context: bpy.types.Context) -> set[str]:
        obj = bpy.data.objects.get(self.object_name)
        if obj is None:
            self.report({"WARNING"}, f"{self.object_name} is not present in the current biome.")
            return {"CANCELLED"}
        new_hidden = not obj.hide_viewport
        obj.hide_viewport = new_hidden
        obj.hide_render = new_hidden
        state = "Hidden" if new_hidden else "Visible"
        context.scene.ai_biome.status_message = f"{self.object_name}: {state}"
        return {"FINISHED"}


class AIBIOME_OT_view_camera(bpy.types.Operator):
    """Switch the active 3D Viewport to the generated AI Biome Camera"""

    bl_idname = "aibiome.view_camera"
    bl_label = "View Camera"

    def execute(self, context: bpy.types.Context) -> set[str]:
        cam = bpy.data.objects.get("AI_Biome_Camera")
        if cam is None or cam.type != "CAMERA":
            self.report({"WARNING"}, "AI_Biome_Camera not found.")
            return {"CANCELLED"}
        context.scene.camera = cam
        sync_camera_keepout(context.scene, tuple(cam.location))
        if context.space_data and context.space_data.type == "VIEW_3D":
            context.space_data.region_3d.view_perspective = "CAMERA"
        return {"FINISHED"}


class AIBIOME_OT_cycle_camera(bpy.types.Operator):
    """Cycle through the top 3 scored camera compositions and sync the GN keepout bubble"""

    bl_idname = "aibiome.cycle_camera"
    bl_label = "Cycle Camera"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        props = context.scene.ai_biome
        cam = bpy.data.objects.get("AI_Biome_Camera")
        if cam is None or cam.type != "CAMERA":
            self.report({"WARNING"}, "AI_Biome_Camera not found. Generate or apply a biome first.")
            return {"CANCELLED"}

        raw = getattr(props, "camera_presets_json", "") or ""
        presets: list[CameraPresetSpec] = []
        if raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    presets = [CameraPresetSpec.from_dict(item) for item in parsed if isinstance(item, dict)]
            except Exception:
                presets = []

        if not presets:
            self.report({"WARNING"}, "No scored camera presets saved yet. Re-generate or apply a biome.")
            return {"CANCELLED"}

        next_idx = (int(getattr(props, "active_camera_index", 0)) + 1) % len(presets)
        preset = presets[next_idx]
        apply_camera_preset(context.scene, cam, preset)
        props.active_camera_index = next_idx
        sync_camera_keepout(context.scene, tuple(cam.location))

        if context.space_data and context.space_data.type == "VIEW_3D":
            context.space_data.region_3d.view_perspective = "CAMERA"

        msg = f"Shot {next_idx + 1}/{len(presets)}: {preset.label}"
        props.status_message = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class AIBIOME_OT_clear(bpy.types.Operator):
    """Remove all objects in the AI_Biome collection"""

    bl_idname = "aibiome.clear"
    bl_label = "Clear Biome"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        if clear_active_biome(context.scene):
            context.scene.ai_biome.status_message = "Cleared AI_Biome collection."
            self.report({"INFO"}, "Cleared AI_Biome collection.")
        else:
            self.report({"INFO"}, "Nothing to clear.")
        return {"FINISHED"}


class AIBIOME_OT_test_connection(bpy.types.Operator):
    """Test your Vercel AI Gateway API key and selected model"""

    bl_idname = "aibiome.test_connection"
    bl_label = "Test Vercel AI Connection"

    def execute(self, context: bpy.types.Context) -> set[str]:
        if not getattr(bpy.app, "online_access", True):
            self.report({"ERROR"}, "Enable 'Allow Online Access' in Blender Preferences > System > Network.")
            return {"CANCELLED"}

        prefs = _get_addon_prefs(context)
        api_key = getattr(prefs, "api_key", "") if prefs else ""
        model = _resolve_model(prefs)
        base_url = _resolve_base_url(prefs)
        timeout_sec = min(60.0, _resolve_timeout(prefs))
        try:
            status = test_connection(api_key=api_key, model=model, base_url=base_url, timeout_sec=timeout_sec)
            self.report({"INFO"}, f"Connected to {model} via Vercel AI Gateway (status={status}).")
            return {"FINISHED"}
        except AIClientError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class AIBIOME_OT_export_json(bpy.types.Operator, ExportHelper):
    """Export the current biome recipe to a JSON file"""

    bl_idname = "aibiome.export_json"
    bl_label = "Export Biome JSON"
    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context: bpy.types.Context) -> set[str]:
        raw = context.scene.ai_biome.last_spec_json
        if not raw:
            self.report({"WARNING"}, "Generate or apply a biome before exporting.")
            return {"CANCELLED"}
        with open(self.filepath, "w", encoding="utf-8") as fh:
            fh.write(raw)
        self.report({"INFO"}, f"Exported biome JSON to {self.filepath}")
        return {"FINISHED"}


class AIBIOME_OT_import_json(bpy.types.Operator, ImportHelper):
    """Import a saved biome JSON file and build it in the scene"""

    bl_idname = "aibiome.import_json"
    bl_label = "Import Biome JSON"
    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json", options={"HIDDEN"})
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        try:
            with open(self.filepath, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            spec = BiomeSpec.from_dict(data)
        except Exception as exc:
            self.report({"ERROR"}, f"Could not load biome JSON: {exc}")
            return {"CANCELLED"}

        props = context.scene.ai_biome
        build_biome_in_scene(
            scene=context.scene,
            spec=spec,
            style_mode=spec.style_mode,
            performance_tier=props.performance_tier,
            optimize_render=props.auto_optimize_render,
            create_camera=props.create_camera,
            replace_existing=True,
        )
        props.style_mode = spec.style_mode
        props.status_message = f"Imported: {spec.biome_name}"
        self.report({"INFO"}, f"Imported biome '{spec.biome_name}'.")
        return {"FINISHED"}


def ue5_import_command(script_path: str) -> str:
    """Output Log command that runs a pack's import script inside the Unreal Editor."""
    return f'py "{Path(script_path).as_posix()}"'


class AIBIOME_OT_copy_ue5_import_command(bpy.types.Operator):
    """Copy the Unreal Output Log command that imports the last exported UE5 pack"""

    bl_idname = "aibiome.copy_ue5_import_command"
    bl_label = "Copy Unreal Import Command"

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return bool(context.scene.ai_biome.ue5_last_import_script)

    def execute(self, context: bpy.types.Context) -> set[str]:
        command = ue5_import_command(context.scene.ai_biome.ue5_last_import_script)
        context.window_manager.clipboard = command
        self.report({"INFO"}, f"Copied: {command}")
        return {"FINISHED"}


class AIBIOME_OT_export_ue5_pack(bpy.types.Operator):
    """Export a UE5 Landscape pack: 16-bit heightmap, 8-bit masks and layout.json with exact import settings"""

    bl_idname = "aibiome.export_ue5_pack"
    bl_label = "Export UE5 Pack"

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return bpy.data.objects.get(TERRAIN_OBJECT_NAME) is not None

    def execute(self, context: bpy.types.Context) -> set[str]:
        props = context.scene.ai_biome
        spec = spec_from_scene(context.scene)
        biome_name = spec.biome_name if spec is not None else (props.last_biome_name or "biome")
        out_dir = resolve_export_dir(props.ue5_export_dir, biome_name)
        try:
            summary = export_ue5_pack(str(out_dir), resolution=int(props.ue5_resolution), spec=spec, context=context)
        except Exception as exc:
            logger.exception("UE5 pack export failed")
            self.report({"ERROR"}, f"UE5 export failed: {exc}")
            return {"CANCELLED"}
        s = summary["landscape"]
        loc = s["location_cm"]
        props.ue5_last_export_report = "\n".join(
            (
                f"Resolution {s['resolution']} ({s['components']}x{s['components']} comp, 63 quads, 2x2 sect)",
                f"Scale X {s['scale_x_cm']:.4f}  Y {s['scale_y_cm']:.4f}  Z {s['scale_z_cm']:.4f}",
                f"Location X {loc[0]:.1f}  Y {loc[1]:.1f}  Z {s['location_z_cm']:.2f}",
            )
        )
        script = summary["files"].get("unreal_import_script")
        props.ue5_last_import_script = str(Path(summary["output_dir"]) / script) if script else ""
        props.status_message = f"UE5 pack exported: {out_dir.name}"
        self.report({"INFO"}, format_landscape_report(summary))
        return {"FINISHED"}


class AIBIOME_OT_uninstall(bpy.types.Operator):
    """Uninstall the AI Biome Composer extension from Blender"""

    bl_idname = "aibiome.uninstall"
    bl_label = "Uninstall AI Biome Composer"
    bl_description = "Disable and remove the AI Biome Composer extension from Blender"

    remove_scene_biome: bpy.props.BoolProperty(
        name="Also Clear AI_Biome Objects in Current Scene",
        description="Delete generated AI_Biome objects from the open scene before uninstalling",
        default=False,
    )

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        return context.window_manager.invoke_props_dialog(self, width=340)

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        layout.label(text="Uninstall AI Biome Composer from Blender?", icon="ERROR")
        layout.prop(self, "remove_scene_biome")

    def execute(self, context: bpy.types.Context) -> set[str]:
        if self.remove_scene_biome:
            clear_active_biome(context.scene)

        pkg_name = __package__ or ""
        parts = pkg_name.split(".")
        repo_index = -1
        pkg_id = "ai_biome_composer"

        if len(parts) >= 3 and parts[0] == "bl_ext":
            repo_module = parts[1]
            pkg_id = parts[2]
            ext_prefs = getattr(context.preferences, "extensions", None)
            if ext_prefs is not None:
                for idx, repo in enumerate(ext_prefs.repos):
                    if repo.module == repo_module:
                        repo_index = idx
                        break

        def _deferred_uninstall():
            try:
                if repo_index >= 0 and hasattr(bpy.ops, "extensions") and hasattr(bpy.ops.extensions, "package_uninstall"):
                    bpy.ops.extensions.package_uninstall(repo_index=repo_index, pkg_id=pkg_id)
                elif hasattr(bpy.ops.preferences, "addon_remove"):
                    bpy.ops.preferences.addon_remove(module=pkg_name or pkg_id)
            except Exception as exc:
                print(f"[AI Biome Composer] Uninstall error: {exc}")
            return None

        bpy.app.timers.register(_deferred_uninstall, first_interval=0.05)
        self.report({"INFO"}, "Uninstalling AI Biome Composer...")
        return {"FINISHED"}


OPERATOR_CLASSES = (
    AIBIOME_OT_generate,
    AIBIOME_OT_vision_polish,
    AIBIOME_OT_relight,
    AIBIOME_OT_apply_preset,
    AIBIOME_OT_apply_style_quality,
    AIBIOME_OT_shuffle_seed,
    AIBIOME_OT_toggle_helper,
    AIBIOME_OT_view_camera,
    AIBIOME_OT_cycle_camera,
    AIBIOME_OT_clear,
    AIBIOME_OT_test_connection,
    AIBIOME_OT_export_json,
    AIBIOME_OT_import_json,
    AIBIOME_OT_export_ue5_pack,
    AIBIOME_OT_copy_ue5_import_command,
    AIBIOME_OT_uninstall,
)

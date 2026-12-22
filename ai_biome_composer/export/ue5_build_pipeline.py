"""Unified unattended UE5 biome build pipeline and async stage coordinator.

Provides a pure-Python 10-stage linear pipeline runner (above the "Unreal side" banner)
that advances asynchronous stages via explicit continuation callbacks without ever
blocking the Unreal Editor Game Thread, plus Unreal-side coordinator helpers delegated
to by ``StudioSession`` and ``StudioUI``.

Stages:
  1. preflight
  2. resolve
  3. generate_pack
  4. import_landscape
  5. materials_and_season
  6. pcg_scatter
  7. lighting
  8. validate   (pluggable no-op hook for P3)
  9. preview    (pluggable no-op hook for P3)
 10. save_recipe
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

PIPELINE_STAGES: tuple[str, ...] = (
    "preflight",
    "resolve",
    "generate_pack",
    "import_landscape",
    "materials_and_season",
    "pcg_scatter",
    "lighting",
    "validate",
    "preview",
    "save_recipe",
)

DEFAULT_SCATTER_RETRY_SECONDS = (2.0, 8.0, 20.0)
DEFAULT_SCATTER_GIVE_UP_SECONDS = 45.0
DEFAULT_SCATTER_SETTLE_SECONDS = 3.0
DEFAULT_PREPARE_SECONDS = 1.5
DEFAULT_PREPARE_FRAMES = 4
DEFAULT_PREPARE_SETTLE_FRAMES = 60
DEFAULT_PREPARE_TIMEOUT_SECONDS = 300.0
DEFAULT_PLANT_SLOTS = (
    "TreeMeshes",
    "ShrubMeshes",
    "ScrubMeshes",
    "DeadwoodMeshes",
    "LeafMeshes",
    "ReedMeshes",
    "FernMeshes",
    "PlantMeshes",
    "GrassMeshes",
)


def _load_sibling(filename: str, module_name: str) -> Any:
    export_dir = Path(__file__).resolve().parent
    python_root = export_dir.parent.parent
    if str(python_root) not in sys.path:
        sys.path.insert(0, str(python_root))

    try:
        importlib.import_module("ai_biome_composer.export")
    except Exception:
        pass

    path = export_dir / filename
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "ai_biome_composer.export"
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def default_validate_hook(_context: dict[str, Any]) -> dict[str, Any]:
    """Default no-op validation hook (replaced by P3 automated checks)."""
    return {"ok": True, "skipped": True, "checks": []}


def default_preview_hook(_context: dict[str, Any]) -> dict[str, Any]:
    """Default no-op preview hook (replaced by P3 viewport capture)."""
    return {"captured": False, "skipped": True, "artifacts": []}


def normalize_missing_slots(unsuited: list[str] | tuple[str, ...] | None) -> list[str]:
    """Return deduplicated missing/unsuited slot names in stable order."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in unsuited or ():
        name = str(raw or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def build_pipeline_result(
    job_id: str,
    status: str,
    *,
    validation: dict[str, Any] | None = None,
    missing_asset_slots: list[str] | None = None,
    preview: dict[str, Any] | None = None,
    recipe: dict[str, Any] | None = None,
    failed_stage: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Build the compact result contract shared by Studio and future P5 MCP tools."""
    val = dict(validation) if isinstance(validation, dict) else {
        "ok": status == "succeeded",
        "skipped": True,
        "checks": [],
    }
    prev = dict(preview) if isinstance(preview, dict) else {
        "captured": False,
        "skipped": True,
        "artifacts": [],
    }
    result: dict[str, Any] = {
        "job_id": str(job_id),
        "status": str(status),
        "validation": val,
        "missing_asset_slots": normalize_missing_slots(missing_asset_slots),
        "preview": prev,
        "recipe": recipe,
    }
    if failed_stage is not None:
        result["failed_stage"] = str(failed_stage)
    if error is not None:
        result["error"] = str(error)
    return result


def _callable_arity(fn: Callable[..., Any]) -> int:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return 1
    params = [
        p for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(params)


class BuildPipeline:
    """Linear 10-stage build pipeline with explicit async continuation chaining.

    Never uses blocking waits (``while`` / ``time.sleep``). Stages advance only when the
    previous stage invokes its continuation callback. Supports synchronous offline execution
    when all stage callables complete inline.
    """

    def __init__(self) -> None:
        self._active_job_seq = 0
        self._active_job_id: str | None = None

    @property
    def active_job_id(self) -> str | None:
        return self._active_job_id

    def cancel_active(self) -> None:
        """Invalidate any in-flight job so pending callbacks halt cleanly."""
        self._active_job_seq += 1
        self._active_job_id = None

    def run(
        self,
        session: Any,
        *,
        prompt: str = "",
        preset: str = "",
        pack_dir: str = "",
        out_root: str = "",
        spec_path: str = "",
        change: str = "",
        seed: int | None = None,
        resolution: int = 1009,
        tier: str = "BALANCED",
        world_size: str = "Single Tile",
        new_level: bool = True,
        api_key: str = "",
        season: str | None = None,
        lighting_preset: str | None = None,
        sky: dict[str, float] | None = None,
        density_scale: float = 1.0,
        state: dict[str, Any] | None = None,
        pack_options: dict[str, Any] | None = None,
        job_id: str | None = None,
        validate_hook: Callable[..., Any] | None = None,
        preview_hook: Callable[..., Any] | None = None,
        stage_overrides: dict[str, Callable[..., Any]] | None = None,
        is_current: Callable[[], bool] | None = None,
        on_stage: Callable[[str, dict[str, Any]], None] | None = None,
        on_done: Callable[[dict[str, Any]], None] | None = None,
    ) -> str:
        """Start the 10-stage pipeline and invoke ``on_done(result)`` when finished."""
        self._active_job_seq += 1
        job_seq = self._active_job_seq
        resolved_job_id = str(job_id or f"build_{uuid.uuid4().hex[:12]}")
        self._active_job_id = resolved_job_id

        ctx: dict[str, Any] = {
            "job_id": resolved_job_id,
            "session": session,
            "request": {
                "prompt": str(prompt or ""),
                "preset": str(preset or ""),
                "pack_dir": str(pack_dir or ""),
                "out_root": str(out_root or ""),
                "spec_path": str(spec_path or ""),
                "change": str(change or ""),
                "seed": seed,
                "resolution": int(resolution),
                "tier": str(tier or "BALANCED"),
                "world_size": str(world_size or "Single Tile"),
                "new_level": bool(new_level),
                "api_key": str(api_key or ""),
                "season": str(season).strip().lower() if season else None,
                "lighting_preset": str(lighting_preset).strip() if lighting_preset else None,
                "sky": dict(sky) if isinstance(sky, dict) else None,
                "density_scale": float(density_scale),
                "state": dict(state) if isinstance(state, dict) else {},
                "pack_options": dict(pack_options or {}),
            },
            "pack_dir": str(pack_dir or ""),
            "slug": None,
            "resolved": {},
            "import_result": None,
            "scatter_result": None,
            "scatter_count": None,
            "missing_asset_slots": [],
            "validation": None,
            "preview": None,
            "recipe": None,
            "recipe_dirty": False,
            "completed_stages": [],
            "stage_outputs": {},
        }

        overrides = dict(stage_overrides or {})
        val_hook = validate_hook or default_validate_hook
        prev_hook = preview_hook or default_preview_hook
        finished = False

        def _finish(status: str, *, failed_stage: str | None = None, error: str | None = None) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            if self._active_job_seq == job_seq:
                self._active_job_id = None
            result = build_pipeline_result(
                resolved_job_id,
                status,
                validation=ctx["validation"],
                missing_asset_slots=ctx["missing_asset_slots"],
                preview=ctx["preview"],
                recipe=ctx["recipe"],
                failed_stage=failed_stage,
                error=error,
            )
            ctx["result"] = result
            if on_done is not None:
                on_done(result)

        def _guard_error(stage: str) -> str | None:
            if job_seq != self._active_job_seq:
                return "Build superseded by a newer job."
            if is_current is not None:
                try:
                    if not is_current():
                        return "Build cancelled because the active editor context changed."
                except Exception as exc:
                    return f"Context guard failed: {exc}"
            slug = ctx.get("slug")
            if slug and stage not in ("preflight", "resolve", "generate_pack", "import_landscape"):
                level_biomes_fn = getattr(session, "level_biomes", None)
                if callable(level_biomes_fn):
                    try:
                        biomes = level_biomes_fn()
                    except Exception:
                        biomes = None
                    if isinstance(biomes, (list, tuple, set)) and slug not in biomes:
                        return f"Active level changed mid-run: '{slug}' is no longer in the open level."
            return None

        ctx["_guard_error"] = _guard_error
        ctx["_cancel"] = lambda stage, msg: _finish("cancelled", failed_stage=stage, error=msg)

        def _invoke_callable(
            fn: Callable[..., Any],
            stage: str,
            done: Callable[[Any], None],
            fail: Callable[[str], None],
        ) -> None:
            arity = _callable_arity(fn)
            try:
                if arity >= 3:
                    fn(ctx, done, fail)
                elif arity == 2:
                    fn(ctx, done)
                else:
                    output = fn(ctx)
                    done(output)
            except Exception as exc:
                fail(str(exc) or type(exc).__name__)

        def _run_stage(index: int) -> None:
            if finished:
                return
            if index >= len(PIPELINE_STAGES):
                _finish("succeeded")
                return

            stage = PIPELINE_STAGES[index]
            guard_msg = _guard_error(stage)
            if guard_msg:
                _finish("cancelled", failed_stage=stage, error=guard_msg)
                return

            stage_done = False

            def _complete(output: Any = None) -> None:
                nonlocal stage_done
                if stage_done or finished:
                    return
                stage_done = True
                post_guard = _guard_error(stage)
                if post_guard:
                    _finish("cancelled", failed_stage=stage, error=post_guard)
                    return
                ctx["stage_outputs"][stage] = output
                ctx["completed_stages"].append(stage)
                if stage == "validate":
                    if isinstance(output, dict):
                        ctx["validation"] = output
                        if output.get("ok") is False:
                            err = str(output.get("error") or "Validation failed.")
                            _finish("failed", failed_stage="validate", error=err)
                            return
                elif stage == "preview" and isinstance(output, dict):
                    ctx["preview"] = output
                elif stage == "save_recipe" and isinstance(output, dict):
                    ctx["recipe"] = output
                if on_stage is not None:
                    try:
                        on_stage(stage, ctx)
                    except Exception as exc:
                        _finish("failed", failed_stage=stage, error=str(exc) or type(exc).__name__)
                        return
                _run_stage(index + 1)

            def _fail(error_msg: str) -> None:
                nonlocal stage_done
                if stage_done or finished:
                    return
                stage_done = True
                _finish("failed", failed_stage=stage, error=str(error_msg or f"Stage '{stage}' failed."))

            if stage in overrides:
                _invoke_callable(overrides[stage], stage, _complete, _fail)
                return

            if stage == "validate":
                _invoke_callable(val_hook, stage, _complete, _fail)
                return
            if stage == "preview":
                _invoke_callable(prev_hook, stage, _complete, _fail)
                return

            handler = self._builtin_stage(stage)
            try:
                handler(ctx, _complete, _fail)
            except Exception as exc:
                _fail(str(exc) or type(exc).__name__)

        _run_stage(0)
        return resolved_job_id

    def run_sync(self, session: Any, **kwargs: Any) -> dict[str, Any]:
        """Run the pipeline synchronously (for offline tests or sync callables) and return the result dict."""
        captured: list[dict[str, Any]] = []
        user_on_done = kwargs.pop("on_done", None)

        def _done(result: dict[str, Any]) -> None:
            captured.append(result)
            if user_on_done is not None:
                user_on_done(result)

        self.run(session, on_done=_done, **kwargs)
        if not captured:
            raise RuntimeError("Pipeline did not complete synchronously; use run(..., on_done=...) for async stages.")
        return captured[0]

    def _builtin_stage(
        self, stage: str
    ) -> Callable[[dict[str, Any], Callable[[Any], None], Callable[[str], None]], None]:
        return {
            "preflight": self._stage_preflight,
            "resolve": self._stage_resolve,
            "generate_pack": self._stage_generate_pack,
            "import_landscape": self._stage_import_landscape,
            "materials_and_season": self._stage_materials_and_season,
            "pcg_scatter": self._stage_pcg_scatter,
            "lighting": self._stage_lighting,
            "save_recipe": self._stage_save_recipe,
        }[stage]

    @staticmethod
    def _stage_preflight(ctx: dict[str, Any], done: Callable[[Any], None], fail: Callable[[str], None]) -> None:
        session = ctx["session"]
        req = ctx["request"]
        if session is None:
            fail("A valid StudioSession is required.")
            return
        if req["new_level"] and callable(getattr(session, "has_unsaved_level", None)):
            if session.has_unsaved_level():
                fail("The open level has unsaved changes. Save it first before generating a new level.")
                return
        if req["prompt"].strip() and not req["api_key"].strip() and not req["pack_dir"] and not req["spec_path"]:
            fail("A prompt requires an API key unless a pack_dir or spec_path is supplied.")
            return
        done({"ok": True})

    @staticmethod
    def _stage_resolve(ctx: dict[str, Any], done: Callable[[Any], None], _fail: Callable[[str], None]) -> None:
        req = ctx["request"]
        wp_plan: dict[str, Any] = {"label": req["world_size"], "world_partition": False}
        try:
            wp_mod = _load_sibling("ue5_world_partition.py", "aibiome_world_partition_pipe")
            wp_plan = wp_mod.plan_world_partition(req["world_size"])
        except Exception:
            pass
        resolved = {
            "preset": req["preset"] or "ALPINE_LAKE",
            "prompt": req["prompt"],
            "resolution": req["resolution"],
            "tier": req["tier"],
            "world_size": wp_plan.get("label", req["world_size"]),
            "world_partition": bool(wp_plan.get("world_partition", False)),
            "season": req["season"],
            "lighting_preset": req["lighting_preset"],
            "density_scale": req["density_scale"],
        }
        ctx["resolved"] = resolved
        done(resolved)

    @staticmethod
    def _stage_generate_pack(ctx: dict[str, Any], done: Callable[[Any], None], fail: Callable[[str], None]) -> None:
        if ctx["pack_dir"]:
            done({"pack_dir": ctx["pack_dir"], "reused": True})
            return
        session = ctx["session"]
        req = ctx["request"]

        def _on_pack(pack_dir: str, error: str) -> None:
            if error:
                fail(error)
                return
            if not pack_dir:
                fail("Terrain pack generator returned no pack directory.")
                return
            ctx["pack_dir"] = str(pack_dir)
            done({"pack_dir": ctx["pack_dir"], "reused": False})

        extra = {"pack_options": req["pack_options"]} if req["pack_options"] else {}
        session.generate_pack_async(
            **extra,
            prompt=req["prompt"],
            preset=ctx["resolved"].get("preset", req["preset"]),
            out_root=req["out_root"],
            resolution=req["resolution"],
            tier=req["tier"],
            world_size=req["world_size"],
            api_key=req["api_key"],
            spec_path=req["spec_path"],
            change=req["change"],
            seed=req["seed"],
            on_done=_on_pack,
        )

    @staticmethod
    def _stage_import_landscape(ctx: dict[str, Any], done: Callable[[Any], None], fail: Callable[[str], None]) -> None:
        session = ctx["session"]
        req = ctx["request"]
        result = session.import_new(
            ctx["pack_dir"],
            new_level=req["new_level"],
            resolution=req["resolution"],
            tier=req["tier"],
            world_size=req["world_size"],
        )
        if not isinstance(result, dict) or not result.get("slug"):
            fail("Landscape import did not return a valid biome slug.")
            return
        slug = str(result["slug"])
        ctx["slug"] = slug
        ctx["import_result"] = result
        # ue5_import.run + StudioSession.import_new already dress ground, apply initial season/sky, and write recipe.
        read_fn = getattr(session, "read_recipe", None)
        if callable(read_fn):
            try:
                ctx["recipe"] = read_fn(slug)
            except Exception:
                pass
        done(result)

    @staticmethod
    def _stage_materials_and_season(ctx: dict[str, Any], done: Callable[[Any], None], _fail: Callable[[str], None]) -> None:
        session = ctx["session"]
        slug = ctx["slug"]
        requested_season = ctx["request"].get("season")
        current_season = str(((ctx.get("recipe") or {}).get("spec") or {}).get("season") or "").strip().lower()
        if requested_season and requested_season != current_season and callable(getattr(session, "apply_season", None)):
            season_res = session.apply_season(slug, requested_season)
            read_fn = getattr(session, "read_recipe", None)
            if callable(read_fn):
                try:
                    ctx["recipe"] = read_fn(slug)
                except Exception:
                    pass
            done({"applied": True, "season": requested_season, "result": season_res})
            return
        done({"applied": False, "skipped": True, "reason": "already_applied_on_import"})

    @staticmethod
    def _stage_pcg_scatter(ctx: dict[str, Any], done: Callable[[Any], None], fail: Callable[[str], None]) -> None:
        session = ctx["session"]
        slug = ctx["slug"]
        req = ctx["request"]
        guard_fn = ctx.get("_guard_error")
        cancel_fn = ctx.get("_cancel")

        def _guard_msg() -> str | None:
            return guard_fn("pcg_scatter") if callable(guard_fn) else None

        def _is_valid() -> bool:
            return _guard_msg() is None

        def _cancel_if_invalid() -> bool:
            msg = _guard_msg()
            if msg:
                if callable(cancel_fn):
                    cancel_fn("pcg_scatter", msg)
                else:
                    fail(msg)
                return True
            return False

        def _call_with_validity(fn: Callable[..., Any], *args: Any) -> None:
            accepts_is_valid = False
            try:
                sig = inspect.signature(fn)
                accepts_is_valid = "is_valid" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                pass
            had_guard = hasattr(session, "_pipeline_is_valid")
            prev_guard = getattr(session, "_pipeline_is_valid", None)
            set_ok = False
            try:
                setattr(session, "_pipeline_is_valid", _is_valid)
                set_ok = True
            except Exception:
                pass
            try:
                if accepts_is_valid:
                    fn(*args, is_valid=_is_valid)
                else:
                    fn(*args)
            finally:
                if set_ok:
                    if had_guard:
                        setattr(session, "_pipeline_is_valid", prev_guard)
                    else:
                        try:
                            delattr(session, "_pipeline_is_valid")
                        except Exception:
                            pass

        def _after_watch(count: int | None) -> None:
            if _cancel_if_invalid():
                return
            ctx["scatter_count"] = count
            if count is None:
                fail("PCG scatter completion could not be confirmed.")
                return
            done({
                "slug": slug,
                "count": count,
                "missing_asset_slots": list(ctx["missing_asset_slots"]),
                "scatter": ctx["scatter_result"],
            })

        def _after_prepare(error: str) -> None:
            if _cancel_if_invalid():
                return
            if error:
                fail(f"Could not prepare scatter assets: {error}")
                return
            try:
                scatter_state = {**req["state"], "slug": slug, "density_scale": req["density_scale"]}
                scatter_res = session.auto_discover_and_scatter(scatter_state)
            except Exception as exc:
                fail(str(exc) or type(exc).__name__)
                return
            ctx["scatter_result"] = scatter_res if isinstance(scatter_res, dict) else {}
            ctx["missing_asset_slots"] = normalize_missing_slots(
                ctx["scatter_result"].get("unsuited")
            )
            watch_fn = getattr(session, "watch_scatter", None)
            if callable(watch_fn):
                _call_with_validity(watch_fn, slug, _after_watch)
            else:
                _after_watch(None)

        prepare_fn = getattr(session, "prepare_scatter", None)
        if callable(prepare_fn):
            _call_with_validity(prepare_fn, _after_prepare)
        else:
            _after_prepare("")

    @staticmethod
    def _stage_lighting(ctx: dict[str, Any], done: Callable[[Any], None], _fail: Callable[[str], None]) -> None:
        session = ctx["session"]
        slug = ctx["slug"]
        req = ctx["request"]
        if req.get("sky") and callable(getattr(session, "set_sky", None)):
            applied_sky = session.set_sky(req["sky"])
            done({"applied": True, "mode": "sky", "sky": applied_sky})
            return
        preset = req.get("lighting_preset")
        if preset and callable(getattr(session, "apply_pbl_lighting", None)):
            sky_state = session.sky_state() if callable(getattr(session, "sky_state", None)) else {}
            if not (isinstance(sky_state, dict) and sky_state.get("active")):
                res = session.apply_pbl_lighting(slug, preset)
                done({"applied": True, "mode": "pbl_preset", "preset": preset, "result": res})
                return
        done({"applied": False, "skipped": True, "reason": "already_applied_on_import"})

    @staticmethod
    def _stage_save_recipe(ctx: dict[str, Any], done: Callable[[Any], None], _fail: Callable[[str], None]) -> None:
        session = ctx["session"]
        slug = ctx["slug"]
        req = ctx["request"]
        recipe = ctx.get("recipe")
        if recipe is None and slug and callable(getattr(session, "read_recipe", None)):
            recipe = session.read_recipe(slug)
        if recipe is not None and ctx.get("recipe_dirty") and slug and callable(getattr(session, "_write_recipe", None)):
            session._write_recipe(slug, recipe)
            ctx["recipe_dirty"] = False
        if req.get("new_level") and ctx.get("scatter_count") is not None and callable(getattr(session, "save_level", None)):
            biomes = session.level_biomes() if callable(getattr(session, "level_biomes", None)) else None
            if biomes is None or slug in biomes:
                session.save_level()
        ctx["recipe"] = recipe
        done(recipe)


def run_build_pipeline(session: Any, **kwargs: Any) -> str:
    """Convenience entrypoint that creates a ``BuildPipeline`` and starts an async run."""
    return BuildPipeline().run(session, **kwargs)


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def start_pack_generation(
    session: Any,
    *,
    prompt: str = "",
    preset: str = "",
    out_root: str = "",
    resolution: int = 1009,
    tier: str = "BALANCED",
    world_size: str = "Single Tile",
    api_key: str = "",
    spec_path: str = "",
    change: str = "",
    seed: int | None = None,
    on_done: Callable[[str, str], None] | None = None,
    editor_python_fn: Callable[[], tuple[str, str]] | None = None,
    find_python_fn: Callable[[], str | None] | None = None,
    build_cmd_fn: Callable[..., list[str]] | None = None,
    env_fn: Callable[..., dict[str, str]] | None = None,
    pack_options: dict[str, Any] | None = None,
) -> None:
    """Coordinate background UE5 Landscape Pack generation through ``session._run_background``."""
    import unreal

    ctrl = None
    if not (editor_python_fn and find_python_fn and build_cmd_fn and env_fn):
        ctrl = _load_sibling("ue5_studio_controller.py", "aibiome_studio_controller_pipe")
    py_exe, numpy_path = (editor_python_fn or ctrl.editor_numpy_python)()
    py_exe = py_exe or (find_python_fn or ctrl.find_numpy_python)() or ""
    if not py_exe:
        if on_done:
            on_done("", "No Python executable with NumPy found.")
        return
    repo_root = str(Path(__file__).resolve().parents[2])
    saved = unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())
    target_root = out_root or str(Path(saved) / "AIBiome" / "packs")
    wp_plan = _load_sibling("ue5_world_partition.py", "aibiome_world_partition_studio").plan_world_partition(world_size)
    size_m = float(wp_plan["extent_cm"]) / 100.0 if wp_plan.get("world_partition") else None
    cmd = (build_cmd_fn or ctrl.build_native_pack_command)(
        py_exe,
        repo_root,
        target_root,
        prompt=prompt,
        preset=preset,
        resolution=resolution,
        tier=tier,
        spec_path=spec_path,
        change=change,
        seed=seed,
        size_m=size_m,
        **({"pack_options": pack_options} if pack_options else {}),
    )
    env = (env_fn or ctrl.native_pack_environment)(api_key, python_path=numpy_path)

    def _built(found: str, error: str) -> None:
        if on_done:
            on_done("" if error else found or target_root, error)

    session._run_background(cmd, repo_root, env, r"->\s*(.+)$", _built)


def prepare_scatter_async(
    session: Any,
    on_ready: Callable[[str], None],
    *,
    prepare_seconds: float = DEFAULT_PREPARE_SECONDS,
    prepare_frames: int = DEFAULT_PREPARE_FRAMES,
    prepare_settle_frames: int = DEFAULT_PREPARE_SETTLE_FRAMES,
    prepare_timeout_seconds: float = DEFAULT_PREPARE_TIMEOUT_SECONDS,
    monotonic: Callable[[], float] | None = None,
    is_valid: Callable[[], bool] | None = None,
) -> None:
    """Bake any PVE voxel trees and build plant materials across Slate frames, then call ``on_ready(error)``."""
    import unreal

    clock = monotonic or time.monotonic
    validity_guard = is_valid if is_valid is not None else getattr(session, "_pipeline_is_valid", None)
    wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")
    pve = _load_sibling("ue5_pve_trees.py", "aibiome_pve_trees_studio")
    assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
    state: dict[str, Any] = {"chosen": None, "wait": 0, "done": False, "started": None, "finished": False}
    handle: list[Any] = []

    def _finish(error: str) -> None:
        if state["finished"]:
            return
        state["finished"] = True
        if handle:
            unreal.unregister_slate_post_tick_callback(handle[0])
            handle.clear()
        on_ready(error)

    def _is_cancelled() -> bool:
        if validity_guard is None:
            return False
        try:
            return not bool(validity_guard())
        except Exception:
            return True

    def _tick(_delta: float) -> None:
        if _is_cancelled():
            _finish("Build cancelled.")
            return
        if state["started"] is not None and clock() - state["started"] >= prepare_timeout_seconds:
            _finish("Scatter preparation timed out.")
            return
        state["wait"] -= 1
        if state["wait"] > 0:
            return
        if state["done"]:
            _finish("")
            return
        try:
            if state["chosen"] is None:
                _, slug = wirer.find_landscape(unreal, session.slug)
                picked = session._choose_meshes(slug)
                state["chosen"] = (slug, picked[0], picked[4])
            state["done"] = session._plant_looks(*state["chosen"], seconds=prepare_seconds) is not None
            state["wait"] = prepare_settle_frames if state["done"] else prepare_frames
        except Exception as exc:
            _finish(str(exc) or type(exc).__name__)

    def _start_looks() -> None:
        if _is_cancelled():
            _finish("Build cancelled.")
            return
        state["started"] = clock()
        handle.append(unreal.register_slate_post_tick_callback(_tick))

    if not pve.is_pve_available(unreal):
        _start_looks()
        return

    spec = (session.read_recipe(session.slug) or {}).get("spec") if session.slug else None
    wants_conifer = assets.wants_conifers(spec) if spec else None

    def _after_bake(baked: list[str], warnings: list[str], err: str) -> None:
        for w in warnings:
            unreal.log_warning(f"[AI Biome] PVE bake: {w}")
        if err:
            unreal.log_warning(f"[AI Biome] PVE bake skipped: {err}")
        elif baked:
            unreal.log(f"[AI Biome] Baked {len(baked)} PVE Nanite voxel trees into {pve.BAKED_TREES_FOLDER}.")
        _start_looks()

    pve.bake_pve_trees_async(unreal, _after_bake, wants_conifer=wants_conifer)


def watch_scatter_async(
    session: Any,
    slug: str,
    on_done: Callable[[int | None], None],
    *,
    retry_seconds: tuple[float, ...] = DEFAULT_SCATTER_RETRY_SECONDS,
    give_up_seconds: float = DEFAULT_SCATTER_GIVE_UP_SECONDS,
    settle_seconds: float = DEFAULT_SCATTER_SETTLE_SECONDS,
    monotonic: Callable[[], float] | None = None,
    is_valid: Callable[[], bool] | None = None,
) -> None:
    """Watch PCG scatter completion via Slate post-tick and report count, 0 (partitioned), or None."""
    import unreal

    clock = monotonic or time.monotonic
    validity_guard = is_valid if is_valid is not None else getattr(session, "_pipeline_is_valid", None)

    def _is_cancelled() -> bool:
        if validity_guard is None:
            return False
        try:
            return not bool(validity_guard())
        except Exception:
            return True

    if _is_cancelled():
        on_done(None)
        return

    session._watch_id += 1
    watch_id, started, retries = session._watch_id, clock(), list(retry_seconds)
    handle: list[Any] = []
    steady: list[Any] = [None, started]
    finished = False

    def _finish(result: int | None, *, notify: bool) -> None:
        nonlocal finished
        if finished:
            return
        finished = True
        if handle:
            unreal.unregister_slate_post_tick_callback(handle[0])
            handle.clear()
        if notify:
            on_done(result)

    def _tick(_delta: float) -> None:
        if _is_cancelled():
            _finish(None, notify=True)
            return
        now = clock()
        elapsed = now - started
        result: int | None = None
        if watch_id == session._watch_id:
            try:
                comp, generated, count = session._scatter_status(slug)
                partitioned = False
                if generated and not count and hasattr(comp, "get_editor_property"):
                    try:
                        partitioned = bool(comp.get_editor_property("is_component_partitioned"))
                    except Exception:
                        pass
                if comp is not None and (not generated or (not count and not partitioned)):
                    steady[:] = [None, now]
                    if not generated and retries and elapsed >= retries[0]:
                        retries.pop(0)
                        unreal.get_editor_subsystem(unreal.PCGEditorSubsystem).execute_graph_instance(comp)
                    if elapsed < give_up_seconds:
                        return
                if generated and (count > 0 or partitioned):
                    if steady[0] != count:
                        steady[:] = [count, now]
                    if now - steady[1] < settle_seconds and elapsed < give_up_seconds:
                        return
                    result = count
            except Exception as exc:
                unreal.log_warning(f"[AI Biome] Scatter watch failed: {exc}")
        _finish(result, notify=(watch_id == session._watch_id or validity_guard is not None))

    handle.append(unreal.register_slate_post_tick_callback(_tick))


def run_auto_discover_and_scatter(
    session: Any,
    state: dict[str, Any] | None = None,
    *,
    default_state_fn: Callable[[str], dict[str, Any]] | None = None,
    plant_slots: tuple[str, ...] = DEFAULT_PLANT_SLOTS,
) -> dict[str, Any]:
    """Auto-discover StaticMeshes and surfaces under /Game/ and rebuild PCG scatter cleanly."""
    import unreal

    fab_wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_fab_wirer_ctrl")
    wirer = _load_sibling("ue5_fab_wirer.py", "aibiome_wirer_studio")
    if default_state_fn is None:
        default_state_fn = _load_sibling("ue5_studio_controller.py", "aibiome_studio_controller_pipe").default_studio_state

    merged = {**default_state_fn(session.slug or "sunken_forest_relic"), **(state or {})}
    _, slug = wirer.find_landscape(unreal, session.slug or merged["slug"])
    session.slug = slug

    classified, amounts, unsuited, skipped, season, spec = session._choose_meshes(slug)
    assets = _load_sibling("ue5_biome_assets.py", "aibiome_assets_studio")
    layers, _suits = session._surface_layers(spec, merged)
    made = session._plant_looks(slug, classified, season) or {}
    options: dict[str, dict[str, Any]] = {slot: {"density": amount} for slot, amount in amounts.items()}
    for slot in plant_slots:
        own = {m: made[m] for m in classified.get(slot, []) if m in made}
        if own:
            options.setdefault(slot, {})["looks"] = own
    if any("/megascans/" in m.lower() for m in classified.get("ScrubMeshes", [])):
        options.setdefault("ScrubMeshes", {})["scale"] = assets.DEAD_BUSH_SCALE
    session._set_cover(slug, bool(classified.get("GrassMeshes")) and season != "dry", season, spec)
    plan = fab_wirer.build_fab_wire_plan(
        slug,
        layers=layers,
        slots=classified,
        tree_proxy="TreeMeshes" not in skipped,
        density_scale=float(merged["density_scale"]),
        disable_foliage_nanite=True,
        slot_options=options,
    )
    res = fab_wirer.apply_fab_scene(unreal, plan, landscape_slug=slug, lighting=False, biome_spec=spec)

    session._rebind_scatter(slug)
    valley = session.rebuild_valley_detail(slug, density_scale=float(merged["density_scale"]))
    distant = session._plant_hills(slug)
    session.weather_on_ground(session.sky_state()["sky"])
    try:
        session._apply_water_flow(slug)
    except Exception:
        pass
    try:
        session.make_walkable(slug)
    except Exception:
        pass
    try:
        session._ensure_fx(slug, spec)
    except Exception:
        pass
    return {
        "slug": slug,
        "slot_counts": {k: len(v) for k, v in classified.items()},
        "result": res,
        "skipped": skipped,
        "unsuited": unsuited,
        "distant_trees": distant,
        "valley_detail": valley,
    }


def import_biome_pack(
    session: Any,
    pack_dir: str,
    *,
    new_level: bool,
    resolution: int,
    tier: str,
    world_size: str = "Single Tile",
) -> dict[str, Any]:
    """Session-level import step used by StudioUI._import_new without UI widget coupling."""
    return session.import_new(
        pack_dir,
        new_level=new_level,
        resolution=resolution,
        tier=tier,
        world_size=world_size,
    )


def plant_biome_scatter(
    session: Any,
    slug: str,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Session-level scatter step used by StudioUI._plant_new without UI widget coupling."""
    merged_state = {**(state or {}), "slug": slug, "density_scale": 1.0}
    return session.auto_discover_and_scatter(merged_state)

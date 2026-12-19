"""Offline unit tests for P1 unified unattended UE5 build pipeline (ue5_build_pipeline.py)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest.mock import Mock, patch


def _load_export(name: str):
    path = Path(__file__).resolve().parents[1] / "ai_biome_composer" / "export" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_p1_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"test_p1_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


pipeline_mod = _load_export("ue5_build_pipeline")
controller_mod = _load_export("ue5_studio_controller")
ui_mod = _load_export("ue5_studio_ui")


class _StubSession:
    """In-memory StudioSession double supporting both sync and deferred async callbacks."""

    def __init__(self, *, async_mode: bool = False) -> None:
        self.async_mode = async_mode
        self.slug: str | None = None
        self.biomes: list[str] = []
        self.unsaved = False
        self.uds_active = False
        self.recipes: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.pending: dict[str, Callable[..., Any]] = {}
        self.unsuited_slots: list[str] = ["FernMeshes", "GrassMeshes"]
        self.scatter_count: int | None = 420
        self.fail_on: dict[str, str] = {}

    def has_unsaved_level(self) -> bool:
        return self.unsaved

    def level_biomes(self) -> list[str]:
        return list(self.biomes)

    def read_recipe(self, slug: str) -> dict[str, Any] | None:
        rec = self.recipes.get(slug)
        return dict(rec) if isinstance(rec, dict) else None

    def _write_recipe(self, slug: str, recipe: dict[str, Any]) -> None:
        self.calls.append(("_write_recipe", (slug, recipe)))
        self.recipes[slug] = dict(recipe)

    def save_level(self) -> bool:
        self.calls.append(("save_level", self.slug))
        return True

    def sky_state(self) -> dict[str, Any]:
        return {"installed": self.uds_active, "active": self.uds_active, "sky": {"hour": 10.0} if self.uds_active else None}

    def set_sky(self, sky: dict[str, float]) -> dict[str, float]:
        self.calls.append(("set_sky", dict(sky)))
        return dict(sky)

    def apply_season(self, slug: str, season: str) -> dict[str, Any]:
        self.calls.append(("apply_season", (slug, season)))
        if "apply_season" in self.fail_on:
            raise RuntimeError(self.fail_on["apply_season"])
        rec = self.recipes.get(slug) or {"spec": {}}
        spec = {**(rec.get("spec") or {}), "season": season}
        self.recipes[slug] = {**rec, "spec": spec}
        return {"season": season}

    def apply_pbl_lighting(self, slug: str, preset: str, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append(("apply_pbl_lighting", (slug, preset)))
        return {"preset": preset}

    def generate_pack_async(self, *, on_done: Callable[[str, str], None] | None = None, **kwargs: Any) -> None:
        self.calls.append(("generate_pack_async", kwargs))

        def _finish(pack: str = "/tmp/fake_pack", err: str = "") -> None:
            if on_done:
                on_done(pack, err)

        if self.async_mode:
            self.pending["generate_pack"] = _finish
        else:
            err = self.fail_on.get("generate_pack", "")
            _finish("" if err else "/tmp/fake_pack", err)

    def import_new(self, pack_dir: str, *, new_level: bool, resolution: int, tier: str,
                   world_size: str = "Single Tile") -> dict[str, Any]:
        self.calls.append(("import_new", (pack_dir, new_level, resolution, tier, world_size)))
        if "import_landscape" in self.fail_on:
            raise RuntimeError(self.fail_on["import_landscape"])
        slug = "alpine_lake"
        self.slug = slug
        if slug not in self.biomes:
            self.biomes.append(slug)
        self.recipes[slug] = {
            "spec": {"biome_name": "Alpine Lake", "season": "summer"},
            "resolution": resolution,
            "tier": tier,
            "world_size": world_size,
            "history": [],
        }
        return {"slug": slug, "name": "Alpine Lake", "new_level": new_level, "world_size": world_size}

    def prepare_scatter(self, on_ready: Callable[[str], None]) -> None:
        self.calls.append(("prepare_scatter", self.slug))

        def _finish(err: str = "") -> None:
            on_ready(err)

        if self.async_mode:
            self.pending["prepare_scatter"] = _finish
        else:
            _finish(self.fail_on.get("prepare_scatter", ""))

    def auto_discover_and_scatter(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append(("auto_discover_and_scatter", state))
        if "pcg_scatter" in self.fail_on:
            raise RuntimeError(self.fail_on["pcg_scatter"])
        return {
            "slug": (state or {}).get("slug") or self.slug or "alpine_lake",
            "slot_counts": {"TreeMeshes": 4, "BoulderMeshes": 3},
            "unsuited": list(self.unsuited_slots),
            "skipped": [],
            "distant_trees": 120,
            "valley_detail": {"instances": 0},
            "result": {"ok": True},
        }

    def watch_scatter(self, slug: str, on_done: Callable[[int | None], None]) -> None:
        self.calls.append(("watch_scatter", slug))

        def _finish(count: int | None = None) -> None:
            on_done(self.scatter_count if count is None else count)

        if self.async_mode:
            self.pending["watch_scatter"] = _finish
        else:
            _finish(self.scatter_count)


class TestBuildPipeline(unittest.TestCase):
    def test_linear_stage_order_idempotency_and_compact_result(self) -> None:
        session = _StubSession(async_mode=False)
        seen_stages: list[str] = []
        pipe = pipeline_mod.BuildPipeline()

        result = pipe.run_sync(
            session,
            preset="ALPINE_LAKE",
            resolution=1009,
            tier="BALANCED",
            world_size="Single Tile",
            new_level=True,
            job_id="job_linear_01",
            on_stage=lambda stage, _ctx: seen_stages.append(stage),
        )

        self.assertEqual(tuple(seen_stages), pipeline_mod.PIPELINE_STAGES)
        self.assertEqual(
            set(result.keys()),
            {"job_id", "status", "validation", "missing_asset_slots", "preview", "recipe"},
        )
        self.assertEqual(result["job_id"], "job_linear_01")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["validation"], {"ok": True, "skipped": True, "checks": []})
        self.assertEqual(result["preview"], {"captured": False, "skipped": True, "artifacts": []})
        self.assertEqual(result["missing_asset_slots"], ["FernMeshes", "GrassMeshes"])
        self.assertEqual(result["recipe"]["spec"]["biome_name"], "Alpine Lake")

        # Materials/season and lighting already ran on import: no duplicate rebuilds.
        call_names = [name for name, _ in session.calls]
        self.assertNotIn("apply_season", call_names)
        self.assertNotIn("apply_pbl_lighting", call_names)
        self.assertIn("save_level", call_names)

    def test_async_stage_chaining_blocks_downstream_until_callbacks_fire(self) -> None:
        session = _StubSession(async_mode=True)
        seen_stages: list[str] = []
        finished: list[dict[str, Any]] = []
        pipe = pipeline_mod.BuildPipeline()

        job_id = pipe.run(
            session,
            preset="ALPINE_LAKE",
            new_level=True,
            on_stage=lambda stage, _ctx: seen_stages.append(stage),
            on_done=finished.append,
        )

        # Halted at generate_pack waiting for background callback: stages 4-10 must not have run.
        self.assertEqual(seen_stages, ["preflight", "resolve"])
        self.assertIn("generate_pack", session.pending)
        self.assertEqual(finished, [])

        # Complete terrain generation -> advances through import_landscape & materials_and_season, stops at prepare_scatter.
        session.pending.pop("generate_pack")("/tmp/alpine_pack", "")
        self.assertEqual(seen_stages, ["preflight", "resolve", "generate_pack", "import_landscape", "materials_and_season"])
        self.assertIn("prepare_scatter", session.pending)
        self.assertEqual(finished, [])

        # Complete prepare_scatter -> runs auto_discover_and_scatter and stops at watch_scatter.
        session.pending.pop("prepare_scatter")("")
        self.assertIn("watch_scatter", session.pending)
        self.assertEqual(seen_stages, ["preflight", "resolve", "generate_pack", "import_landscape", "materials_and_season"])
        self.assertEqual(finished, [])

        # Complete watch_scatter -> advances through lighting, validate, preview, save_recipe.
        session.pending.pop("watch_scatter")(1250)
        self.assertEqual(tuple(seen_stages), pipeline_mod.PIPELINE_STAGES)
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["job_id"], job_id)
        self.assertEqual(finished[0]["status"], "succeeded")

    def test_failure_halts_cleanly_and_preserves_existing_recipe(self) -> None:
        session = _StubSession(async_mode=False)
        session.fail_on["pcg_scatter"] = "PCG volume missing"
        seen_stages: list[str] = []
        pipe = pipeline_mod.BuildPipeline()

        result = pipe.run_sync(
            session,
            preset="ALPINE_LAKE",
            on_stage=lambda stage, _ctx: seen_stages.append(stage),
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_stage"], "pcg_scatter")
        self.assertIn("PCG volume missing", result["error"])
        self.assertEqual(
            seen_stages,
            ["preflight", "resolve", "generate_pack", "import_landscape", "materials_and_season"],
        )
        # Existing saved recipe from import_new must NOT be overwritten on failure.
        write_calls = [c for c in session.calls if c[0] == "_write_recipe"]
        self.assertEqual(write_calls, [])
        self.assertEqual(session.recipes["alpine_lake"]["spec"]["biome_name"], "Alpine Lake")

    def test_mid_run_level_change_halts_without_overwriting_recipe(self) -> None:
        session = _StubSession(async_mode=True)
        finished: list[dict[str, Any]] = []
        pipe = pipeline_mod.BuildPipeline()

        pipe.run(session, preset="ALPINE_LAKE", on_done=finished.append)
        session.pending.pop("generate_pack")("/tmp/alpine_pack", "")
        # Simulate user switching levels while scatter preparation is in flight.
        session.biomes = ["some_other_level"]
        session.pending.pop("prepare_scatter")("")

        # watch_scatter -> completion triggers mid-run level guard before lighting/save_recipe.
        if "watch_scatter" in session.pending:
            session.pending.pop("watch_scatter")(50)

        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["status"], "cancelled")
        self.assertIn("Active level changed", finished[0]["error"])
        self.assertNotIn("save_level", [c[0] for c in session.calls])
        self.assertNotIn("_write_recipe", [c[0] for c in session.calls])

    def test_superseded_job_halts_cleanly(self) -> None:
        session = _StubSession(async_mode=True)
        done_first: list[dict[str, Any]] = []
        done_second: list[dict[str, Any]] = []
        pipe = pipeline_mod.BuildPipeline()

        pipe.run(session, preset="ALPINE_LAKE", job_id="job_1", on_done=done_first.append)
        first_cb = session.pending.pop("generate_pack")

        # Start a second job before the first finishes -> supersedes job_1.
        pipe.run(session, preset="DESERT_RUINS", job_id="job_2", on_done=done_second.append)
        second_cb = session.pending.pop("generate_pack")

        first_cb("/tmp/old_pack", "")
        self.assertEqual(len(done_first), 1)
        self.assertEqual(done_first[0]["status"], "cancelled")
        self.assertEqual(done_first[0]["failed_stage"], "generate_pack")
        self.assertIn("superseded", done_first[0]["error"].lower())

        # Second job still completes normally.
        second_cb("/tmp/new_pack", "")
        session.pending.pop("prepare_scatter")("")
        session.pending.pop("watch_scatter")(300)
        self.assertEqual(len(done_second), 1)
        self.assertEqual(done_second[0]["status"], "succeeded")

    def test_pluggable_validate_and_preview_hooks(self) -> None:
        session = _StubSession(async_mode=False)
        pipe = pipeline_mod.BuildPipeline()

        result = pipe.run_sync(
            session,
            preset="ALPINE_LAKE",
            validate_hook=lambda ctx: {"ok": True, "skipped": False, "checks": [{"name": "pcg", "slug": ctx["slug"]}]},
            preview_hook=lambda ctx: {"captured": True, "skipped": False, "artifacts": [f"{ctx['slug']}_hero.png"]},
        )

        self.assertEqual(result["status"], "succeeded")
        self.assertFalse(result["validation"]["skipped"])
        self.assertEqual(result["validation"]["checks"][0]["slug"], "alpine_lake")
        self.assertTrue(result["preview"]["captured"])
        self.assertEqual(result["preview"]["artifacts"], ["alpine_lake_hero.png"])

        # Failing validate hook halts before preview and save_recipe.
        preview_called = False

        def _preview(_ctx: dict[str, Any]) -> dict[str, Any]:
            nonlocal preview_called
            preview_called = True
            return {"captured": True, "skipped": False, "artifacts": []}

        failed = pipe.run_sync(
            session,
            preset="ALPINE_LAKE",
            validate_hook=lambda _ctx: {"ok": False, "skipped": False, "checks": [], "error": "Zero trees placed"},
            preview_hook=_preview,
        )
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["failed_stage"], "validate")
        self.assertEqual(failed["error"], "Zero trees placed")
        self.assertFalse(preview_called)

    def test_explicit_season_and_lighting_overrides(self) -> None:
        session = _StubSession(async_mode=False)
        pipe = pipeline_mod.BuildPipeline()

        result = pipe.run_sync(
            session,
            preset="ALPINE_LAKE",
            season="winter",
            lighting_preset="golden_hour_crosslit",
        )
        self.assertEqual(result["status"], "succeeded")
        self.assertIn(("apply_season", ("alpine_lake", "winter")), session.calls)
        self.assertIn(("apply_pbl_lighting", ("alpine_lake", "golden_hour_crosslit")), session.calls)

        # When Ultra Dynamic Sky is active, PBL lighting preset is skipped.
        session_uds = _StubSession(async_mode=False)
        session_uds.uds_active = True
        pipe.run_sync(session_uds, preset="ALPINE_LAKE", lighting_preset="golden_hour_crosslit")
        self.assertNotIn("apply_pbl_lighting", [c[0] for c in session_uds.calls])

    def test_studio_session_and_ui_delegation(self) -> None:
        fake_pipe = Mock()
        fake_pipe.run_auto_discover_and_scatter.return_value = {"slug": "alpine_lake", "slot_counts": {}}
        fake_pipe.import_biome_pack.return_value = {"slug": "alpine_lake", "name": "Alpine Lake"}
        fake_pipe.plant_biome_scatter.return_value = {"slug": "alpine_lake", "unsuited": ["FernMeshes"]}

        session = controller_mod.StudioSession("alpine_lake")
        with patch.object(controller_mod, "_load_sibling", return_value=fake_pipe):
            session.generate_pack_async(preset="ALPINE_LAKE")
            session.prepare_scatter(lambda _err: None)
            session.watch_scatter("alpine_lake", lambda _cnt: None)
            out = session.auto_discover_and_scatter({"density_scale": 1.2})

        self.assertEqual(out["slug"], "alpine_lake")
        fake_pipe.start_pack_generation.assert_called_once()
        fake_pipe.prepare_scatter_async.assert_called_once()
        fake_pipe.watch_scatter_async.assert_called_once()
        fake_pipe.run_auto_discover_and_scatter.assert_called_once()

        # Verify StudioUI._import_new and _plant_new delegate to pipeline helpers while keeping UI methods on StudioUI.
        ui = object.__new__(ui_mod.StudioUI)
        ui.session = session
        ui._scan = Mock()
        ui.say = Mock()
        ui._set_generating = Mock()
        ui._after_preparing = Mock()
        ui._current_state = Mock(return_value={"ground_tiling": 0.004})
        ui._report_scatter = Mock()

        with patch.object(ui_mod, "_load_sibling", return_value=fake_pipe):
            ui._import_new("/tmp/pack", True, 1009, "BALANCED", "Single Tile")
            ui._plant_new("Alpine Lake is ready.", "alpine_lake", True)

        fake_pipe.import_biome_pack.assert_called_once_with(
            session, "/tmp/pack", new_level=True, resolution=1009, tier="BALANCED", world_size="Single Tile"
        )
        fake_pipe.plant_biome_scatter.assert_called_once_with(session, "alpine_lake", {"ground_tiling": 0.004})
        ui._scan.assert_called_once_with("alpine_lake")
        ui._after_preparing.assert_called_once()
        ui._report_scatter.assert_called_once()
        ui._set_generating.assert_called_once_with(False)

    def test_cancelled_and_superseded_prepare_and_watch_unregister_and_finalize_once(self) -> None:
        # Part A: Cancelled during prepare_scatter_async unregisters tick, skips scene mutation, finalizes once.
        ticks: dict[int, Callable[[float], None]] = {}
        unregistered: list[int] = []
        next_handle = [0]

        fake_unreal = Mock()
        fake_unreal.register_slate_post_tick_callback.side_effect = lambda cb: (
            next_handle.__setitem__(0, next_handle[0] + 1) or ticks.__setitem__(next_handle[0], cb) or next_handle[0]
        )
        fake_unreal.unregister_slate_post_tick_callback.side_effect = lambda h: (
            unregistered.append(h),
            ticks.pop(h, None),
        )

        fake_wirer = Mock()
        fake_wirer.find_landscape.return_value = (object(), "alpine_lake")
        fake_pve = Mock()
        fake_pve.is_pve_available.return_value = False
        fake_assets = Mock()

        def _fake_sibling(filename: str, _mod_name: str) -> Any:
            return {
                "ue5_fab_wirer.py": fake_wirer,
                "ue5_pve_trees.py": fake_pve,
                "ue5_biome_assets.py": fake_assets,
            }[filename]

        class _SlateSession(_StubSession):
            def __init__(self) -> None:
                super().__init__(async_mode=False)
                self._watch_id = 0

            def _choose_meshes(self, _slug: str) -> tuple[Any, ...]:
                return ({}, {}, [], [], "summer", {})

            def _plant_looks(self, *_args: Any, **_kwargs: Any) -> Any:
                return None

            def _scatter_status(self, _slug: str) -> tuple[Any, bool, int]:
                return (object(), False, 0)

            def prepare_scatter(self, on_ready: Callable[[str], None]) -> None:
                self.calls.append(("prepare_scatter", self.slug))
                pipeline_mod.prepare_scatter_async(self, on_ready, prepare_frames=1, monotonic=lambda: 0.0)

            def watch_scatter(self, slug: str, on_done: Callable[[int | None], None]) -> None:
                self.calls.append(("watch_scatter", slug))
                pipeline_mod.watch_scatter_async(self, slug, on_done, monotonic=lambda: 0.0)

        with patch.dict(sys.modules, {"unreal": fake_unreal}), patch.object(
            pipeline_mod, "_load_sibling", side_effect=_fake_sibling
        ):
            session = _SlateSession()
            finished_prep: list[dict[str, Any]] = []
            pipe = pipeline_mod.BuildPipeline()
            pipe.run(session, preset="ALPINE_LAKE", job_id="job_prep_cancel", on_done=finished_prep.append)

            self.assertEqual(len(ticks), 1)
            prep_handle = next(iter(ticks))
            pipe.cancel_active()
            ticks[prep_handle](0.016)

            self.assertEqual(unregistered, [prep_handle])
            self.assertEqual(ticks, {})
            self.assertNotIn("auto_discover_and_scatter", [c[0] for c in session.calls])
            self.assertEqual(len(finished_prep), 1)
            self.assertEqual(finished_prep[0]["status"], "cancelled")

            # Part B: Superseded during watch_scatter_async unregisters tick and finalizes old job once.
            session2 = _SlateSession()
            session2.prepare_scatter = lambda on_ready: on_ready("")  # type: ignore[method-assign]
            finished_watch_1: list[dict[str, Any]] = []
            finished_watch_2: list[dict[str, Any]] = []
            pipe2 = pipeline_mod.BuildPipeline()
            pipe2.run(session2, preset="ALPINE_LAKE", job_id="job_watch_1", on_done=finished_watch_1.append)

            self.assertEqual(len(ticks), 1)
            watch_handle_1 = next(iter(ticks))
            # Start a second job on the same pipeline + session, superseding both job_seq and _watch_id.
            pipe2.run(session2, preset="ALPINE_LAKE", job_id="job_watch_2", on_done=finished_watch_2.append)
            self.assertEqual(len(ticks), 2)

            ticks[watch_handle_1](0.016)
            self.assertIn(watch_handle_1, unregistered)
            self.assertNotIn(watch_handle_1, ticks)
            self.assertEqual(len(finished_watch_1), 1)
            self.assertEqual(finished_watch_1[0]["status"], "cancelled")
            self.assertEqual(finished_watch_2, [])

    def test_unconfirmed_scatter_fails_while_partitioned_zero_succeeds(self) -> None:
        # Unconfirmed scatter (None) must fail pcg_scatter and not advance downstream.
        session_none = _StubSession(async_mode=False)
        session_none.scatter_count = None
        seen_none: list[str] = []
        pipe = pipeline_mod.BuildPipeline()

        failed = pipe.run_sync(
            session_none,
            preset="ALPINE_LAKE",
            on_stage=lambda stage, _ctx: seen_none.append(stage),
        )
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["failed_stage"], "pcg_scatter")
        self.assertEqual(
            seen_none,
            ["preflight", "resolve", "generate_pack", "import_landscape", "materials_and_season"],
        )
        self.assertNotIn("save_level", [c[0] for c in session_none.calls])

        # Partitioned completion (0) must remain a valid success.
        session_zero = _StubSession(async_mode=False)
        session_zero.scatter_count = 0
        seen_zero: list[str] = []
        succeeded = pipe.run_sync(
            session_zero,
            preset="ALPINE_LAKE",
            on_stage=lambda stage, _ctx: seen_zero.append(stage),
        )
        self.assertEqual(succeeded["status"], "succeeded")
        self.assertEqual(tuple(seen_zero), pipeline_mod.PIPELINE_STAGES)
        self.assertIn("save_level", [c[0] for c in session_zero.calls])

    def test_prepare_scatter_async_deadline_unregisters_and_reports_timeout(self) -> None:
        ticks: dict[int, Callable[[float], None]] = {}
        unregistered: list[int] = []
        now = [0.0]

        fake_unreal = Mock()
        fake_unreal.register_slate_post_tick_callback.side_effect = lambda cb: (ticks.__setitem__(1, cb) or 1)
        fake_unreal.unregister_slate_post_tick_callback.side_effect = lambda h: (
            unregistered.append(h),
            ticks.pop(h, None),
        )

        fake_wirer = Mock()
        fake_wirer.find_landscape.return_value = (object(), "alpine_lake")
        fake_pve = Mock()
        fake_pve.is_pve_available.return_value = False
        fake_assets = Mock()

        def _fake_sibling(filename: str, _mod_name: str) -> Any:
            return {
                "ue5_fab_wirer.py": fake_wirer,
                "ue5_pve_trees.py": fake_pve,
                "ue5_biome_assets.py": fake_assets,
            }[filename]

        session = Mock()
        session.slug = "alpine_lake"
        session._pipeline_is_valid = None
        session._choose_meshes.return_value = ({}, {}, [], [], "summer", {})
        session._plant_looks.return_value = None

        errors: list[str] = []
        with patch.dict(sys.modules, {"unreal": fake_unreal}), patch.object(
            pipeline_mod, "_load_sibling", side_effect=_fake_sibling
        ):
            pipeline_mod.prepare_scatter_async(
                session,
                errors.append,
                prepare_frames=2,
                prepare_timeout_seconds=10.0,
                monotonic=lambda: now[0],
            )
            self.assertIn(1, ticks)
            ticks[1](0.016)
            self.assertEqual(errors, [])

            now[0] = 10.5
            ticks[1](0.016)

        self.assertEqual(unregistered, [1])
        self.assertEqual(ticks, {})
        self.assertEqual(len(errors), 1)
        self.assertIn("timed out", errors[0].lower())

    def test_on_stage_callback_exception_fails_job_instead_of_stranding(self) -> None:
        session = _StubSession(async_mode=False)
        seen_stages: list[str] = []
        pipe = pipeline_mod.BuildPipeline()

        def _boom(stage: str, _ctx: dict[str, Any]) -> None:
            seen_stages.append(stage)
            if stage == "import_landscape":
                raise RuntimeError("UI stage listener crashed")

        result = pipe.run_sync(session, preset="ALPINE_LAKE", on_stage=_boom)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_stage"], "import_landscape")
        self.assertEqual(result["error"], "UI stage listener crashed")
        self.assertEqual(seen_stages, ["preflight", "resolve", "generate_pack", "import_landscape"])
        self.assertIsNone(pipe.active_job_id)


if __name__ == "__main__":
    unittest.main()

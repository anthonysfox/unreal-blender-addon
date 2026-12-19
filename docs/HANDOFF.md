# AI Biome Composer — P2 Pass 1 handoff

**P2 Pass 1 passed offline checks and built successfully in CodexBuilding on UE 5.9.** Visual sign-off across all five views remains pending until local Fab assets fill six missing slots under `/Game/`. P2 is on `p2-reference-biome` from `main`. P0 and P1 were reviewed and verified in UE 5.9. Read AGENTS.md first.
Use low-usage mode. Prefer one local check, short failure summaries and targeted
source lookups. Avoid autonomous review loops and subagents.

## P2 Pass 1 scope and verification status

- `REFERENCE_CLEARING` uses a 250 × 250 m single tile, 1009 × 1009 heightmap, 6 m height scale and 22 m central clearing. The schema and native CLI cap seeds at 99999, so both the preset and build use **50501**. The native worker may produce a surroundings file, but the reference import disables it in the generated layout.
- Use `run_reference_biome` for the full reference build. It keeps the P1 contract and uses the existing PCG exclusion corridor for the clearing. Native `crisp_morning` lighting uses 55000 lux, 4800 K, 0.010 fog and 0.15 bloom. P3 validation and capture remain skipped.
- Only registry packages under `/Game/` are eligible. Targets are 2–3 `TreeMeshes`, 2 `BoulderMeshes`, 1–2 each of `FernMeshes` and `GrassMeshes`, one each of `LitterMeshes` and `LeafMeshes`, and one `Ground` set with matching base color, normal and ORM maps. Selection depends on names, bounds and loadability. Underfilled slots appear in `missing_asset_slots`. Use available variants, omit absent meshes and keep procedural ground when maps are incomplete. No acquisition or baking.
- **Verification passed offline and in UE 5.9.** `compileall`, `tests/test_reference_biome.py`, `tests/test_build_pipeline.py`, `tests/test_p0_reliability.py` and `tests/test_architecture.py` passed after `tests/test_reference_biome.py` moved `pipe_mod = reference._load_sibling("ue5_build_pipeline")` inside `_run_mock_build` so the test patches `watch_scatter_async` on the active module object.
  - In `CodexBuilding`, `run_reference_biome` succeeded with seed `50501`, terrain size `250.0` m and `Single Tile`. The recipe retained all five terrain-sampled camera views. `TreeMeshes` resolved to `/Game/AIBiome/BakedTrees/SM_Conifer_Tree_01` and `/Game/AIBiome/BakedTrees/SM_Deciduous_Tree_01`. The build placed the `trunk_contact` anchor.
  - The build reported six gaps in `missing_asset_slots` without failing. Full visual sign-off across all five views remains pending until local Fab assets under `/Game/` fill `BoulderMeshes`, `FernMeshes`, `GrassMeshes`, `LitterMeshes`, `LeafMeshes` and `Ground`.

### Windows UE 5.9 verification in CodexBuilding

1. From the repository root in PowerShell, recheck the final code once when authorized.

```powershell
$python = "$HOME/AppData/Local/Python/pythoncore-3.14-64/python.exe"
& $python -m compileall -q ai_biome_composer tools build_unreal_plugin.py
& $python -m unittest tests/test_reference_biome.py tests/test_build_pipeline.py tests/test_p0_reliability.py -v
```

2. After both checks pass, close CodexBuilding and install the Python plugin from the same PowerShell session.

```powershell
& $python build_unreal_plugin.py --install "$HOME/OneDrive/Documents/Unreal Projects/CodexBuilding"
```

3. Open CodexBuilding in UE 5.9 Win64. Save pending work and wait for the Asset Registry scan to finish. The next step creates a fresh level and generated assets under `/Game/AIBiome/`. In **Output Log → Python**, enter each line separately.

```python
from ai_biome_composer.export.ue5_reference_biome import run_reference_biome
from ai_biome_composer.export.ue5_studio_controller import StudioSession
p2_session, p2_results = StudioSession(), []
p2_job = run_reference_biome(p2_session, on_done=p2_results.append, on_stage=lambda stage, ctx: print(stage))
```

4. Keep the level open and let Slate advance through `save_recipe`. After completion, inspect the result. If the build stops early, inspect `failed_stage` and `error` before continuing.

```python
p2 = p2_results[-1]
print(p2["job_id"] == p2_job, p2["status"], p2["missing_asset_slots"], p2.get("failed_stage"), p2.get("error"))
print(p2_session.slug, p2["validation"], p2["preview"])
```

5. For `succeeded`, reopen the generated level in `/Game/AIBiome/Levels/` using the printed slug. Read the persisted recipe and inspect its five views. Confirm seed 50501, size 250, Single Tile, local package paths and no split ground-detail volume. If all meshes are absent, expect no scatter volume. Record any gaps before judging visual quality.

```python
r = p2_session.read_recipe(p2_session.slug)
print(r["seed"], r["spec"]["terrain"]["size"], r["world_size"], r["assets"], r["placements"])
print([(v["id"], v["position_cm"], v["look_at_cm"], v["focal_length_mm"]) for v in r["cameras"]])
```

6. For manual framing, use a temporary CineCameraActor with 36 mm sensor width. Set its location to each `position_cm`, aim at `look_at_cm` with zero roll and apply the printed focal length. Pilot it to inspect the wide silhouette, canopy opening, forest edge, trunk contact and rock seating with layered foliage. The last two subjects should exist only when their respective slots resolved. Remove the temporary camera before saving. No automated captures, PVE library expansion, micro-detail pass, spatial ecology or MCP registration in this pass.

## P1 summary (verified)

- Added `ai_biome_composer/export/ue5_build_pipeline.py` with the 10-stage linear coordinator (`preflight -> resolve -> generate_pack -> import_landscape -> materials_and_season -> pcg_scatter -> lighting -> validate -> preview -> save_recipe`), explicit async continuation chaining (never blocking Game Thread), mid-run level-change and superseded-job guards, pluggable no-op `validate`/`preview` hooks for P3, and compact result dict (`job_id`, `status`, `validation`, `missing_asset_slots`, `preview`, `recipe`, plus optional `failed_stage`/`error` on failure without overwriting previously saved recipes).
- Delegated `StudioSession.generate_pack_async`, `prepare_scatter`, `watch_scatter`, and `auto_discover_and_scatter` in `ue5_studio_controller.py`, plus `StudioUI._import_new` and `_plant_new` in `ue5_studio_ui.py`, to `ue5_build_pipeline.py` as thin wrappers while keeping UI widget state on `StudioUI` and preserving all P0 reliability fixes.
- Added offline unit tests in `tests/test_build_pipeline.py` and updated `docs/REPO_MAP.md`.

## Current setup

- UE 5.9.0-61469031 on Win64, project `~/OneDrive/Documents/Unreal Projects/CodexBuilding`.
- Unreal MCP starts at `http://127.0.0.1:8001/mcp`. Port 8000 belongs to Blender.
  The repository bridge still defaults to 8000, so supply 8001 explicitly when using it directly.
- Project plugin installed in `Plugins/AIBiomeComposer`. The editor installed NumPy 2.5.5.
  PVE and experimental Nanite Foliage are enabled. Both assembly and voxel support returned true.
  Ultra Dynamic Sky is absent. Native lighting is available.
- Preserve local work. Studio, critique, sky and PVE fixes were
  synced to the installed plugin. An earlier targeted offline run passed 113 tests.

## Recheck locally

Run from the repository root with CodexBuilding open and idle. Use Python 3.10+.
If the Windows Python alias fails, use `& "$HOME/AppData/Local/Python/pythoncore-3.14-64/python.exe"`
in place of `python` in PowerShell.

```powershell
python tools/verify_ue5.py --p0
python tools/verify_ue5.py --p0 --smoke --verbose
```

The first command checks the installed Studio session, NumPy worker discovery,
PVE flags and tree availability, transient PCG graph connections, MRQ subsystem
and frame timing callbacks. The optional smoke check generates a temporary Alpine Lake
pack and tests local capture with a simulated vision response. Keep the level viewport
in front or capture can time out after 20 seconds. No AI requests or saved UE assets.
Exit codes are 0 for success, 1 for failed checks and 2 for setup or connection errors.
The script reads only new matching records from the project log. Use `--project` for
a different project directory and `--url` for a different loopback MCP endpoint.

## P0 verification results

The user authorized Unreal-generated P0 test assets in
`/Game/AIBiome/` and its corresponding external actor and object folders only.
Preserve unsaved work. Keep paid acquisition and external vision requests out of tests.

- Studio compiled and bound. Both PVE sample trees baked. A fresh Alpine Lake
  import saved its recipe and applied the season without manual recovery.
- Single tile `alpine_lake_dawn_3` has 77 PCG trees and 7,996 distant trees.
  The verified two-second video is in the project under
  `Saved/AIBiome/renders/P0_verified/alpine_lake_dawn_3_flyover.mp4`.
- The 1 km `alpine_lake_dawn_2` map reopened with 85 of 339 foliage actors loaded.
  The foliage guard loads missing actors, verifies residency before native writes,
  and releases only its own requests. Two updates across a reload each produced
  7,797 distant trees. The saved map has 2,540 macro trees. Moving the editor
  camera west to east replaced 31,450 western plants with 13,324 eastern plants.
- Previews in `Saved/Screenshots/WindowsEditor/` include `P0_SingleSaved.png`,
  `P0_ReloadWest.png`, `P0_ReloadEast.png` and `P0_GroundSaved.png`.
  Streaming was verified in the editor only. Fab authentication and live installation remain unverified.
- At the same ground-level camera on `alpine_lake_dawn_3`, shoreline tuning increased
  fallback plant instances within 5 m of the target from 8 to 13 and across the tile
  from 3,695 to 4,429. All 4,429 plant origins were above lake level. Compare
  `alpine_lake_dawn_3_ground_v23.png` (before) and `alpine_lake_dawn_3_shore_patches.png`
  (after) in the screenshot folder above.
- The foreground patch filled in, but bare soil remains between groups. The fallback
  repeats the same PVE tip cluster. Visual verification covered one shoreline viewpoint.
  All 15 targeted scatter and streaming regression tests passed after tuning.
- 90 targeted offline tests passed with UE Python 3.13 and the project's NumPy.

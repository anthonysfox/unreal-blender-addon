# AI Biome Composer — P0 handoff, 2026-12-19

**P0 visual verification is complete. P1 is on hold.** Read AGENTS.md first.
Use low-usage mode. Prefer one local check, short failure summaries and targeted
source lookups. Avoid autonomous review loops and subagents.

## Current setup

- UE 5.9.0-61469031 on Win64, project `~/OneDrive/Documents/Unreal Projects/CodexBuilding`.
- Unreal MCP starts at `http://127.0.0.1:8001/mcp`. Port 8000 belongs to Blender.
  The repository bridge still defaults to 8000, so supply 8001 explicitly when using it directly.
- Project plugin installed in `Plugins/AIBiomeComposer`. The editor installed NumPy 2.5.5.
  PVE and experimental Nanite Foliage are enabled. Both assembly and voxel support returned true.
  Ultra Dynamic Sky is absent. Native lighting is available.
- P0 changes are uncommitted. Preserve local work. Studio, critique, sky and PVE fixes were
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

P1 remains on hold. The user authorized Unreal-generated P0 test assets in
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

---

# Historical pre-install notes

The following earlier checklist predates the Windows verification above.

This handoff summarizes the wiring sanity check, pure-Python unit test coverage written on macOS, and the exact verification steps to run once pulled onto **Windows 64-bit (`Win64`) with Unreal Engine 5.9 (`5.9.0`)**.

## 1. Wiring Sanity Check Results

1. **`StudioSession.find_missing()` -> `ue5_fab_pipeline.py` + `asset_catalog.json`:** Verified wired in `ai_biome_composer/export/ue5_studio_controller.py`. It calls `ue5_asset_catalog.reindex_project_catalog()`, `ue5_fab_pipeline.check_bom_gaps()`, `build_search_sellers_request()`, `build_my_library_request()`, `build_megascans_search_request()`, `build_third_party_fallback_request()`, `build_listing_details_request()`, `classify_listing_acquisition()`, and persists `pending_build_state.json`. It does **not** call legacy `ue5_biome_assets.find_gaps()`. No code change required.
2. **`build_unreal_plugin.py` packaging:** Verified `build()` copies all of `ai_biome_composer/core` and `ai_biome_composer/export` (ignoring only `__pycache__`, `.pyc`, `.pyo`, and Blender-only files), so `ai_biome_composer/core/biome_rules_matrix.json` is automatically packaged into the plugin zip and installed folder. No code change required.
3. **Single source of truth for `biome_rules_matrix.json`:** Confirmed only `ai_biome_composer/core/biome_rules_matrix.json` exists; no stale `docs/research/biome_rules_matrix.json` duplicate is present.

## 2. Files Added / Modified in This Pass

- **Added:** `tests/test_season_engine.py` (5 tests) — All 10 biomes × 4 seasons gating (`SnowAmount=0.0` on `arid_desert`, `tropical_rainforest`, `mediterranean_chaparral`; bare-winter broadleaf toggle on 4-season biomes; `infer_season_from_text` / `fall` alias; mocked `MPC_AIBiome_SeasonSnow`, `GlobalFoliageActor`, and landscape MI sync; single-source-of-truth matrix check).
- **Added:** `tests/test_asset_catalog_and_pve.py` (7 tests) — `asset_catalog.json` v2 save/load/upsert, legacy `project_asset_index.json` migration, `register_pve_assets()`, PVE parametric planning (seed loops, winter bare toggle, `BarkMaterial` / `FoliagePalette` overrides), `PVEExportedNode.status` (`Failed`/`Skipped`) static-mesh fallback, and non-blocking `register_slate_post_tick_callback` completion & timeout cancellation/unregistration.
- **Added:** `tests/test_fab_pipeline.py` (7 tests) — `SearchFabSellers` `sellerId` resolution, Megascans-first → third-party fallback (`minAverageRating=4`, `assetFormats="unreal-engine"`), candidate ranking, `InstallFabListing` UE format preference & `fileId` passthrough, install status handling (`handed-to-editor`, `already-in-progress`, `choose-file`), paid/search-only pause to `pending_build_state.json` with verbatim `fabUrl`, and `reindex_and_evaluate_pending()`.
- **Added:** `tests/test_ue5_flyover.py` (6 tests) — 4 canonical full-frame lens presets + aliases, 4 altitude speed bands + telephoto damping (`35 / focal_mm` for `>= 50 mm`), 4 flyover archetypes with locked `roll=0.0`, dynamic focus clamped `>= 500 cm`, 3-layer clearance check (terrain, foreground canopy ray, `±HFOV/2` horizon void), and `PCG_CameraCorridor_Exclusion` tag constant.
- **Added:** `tests/test_ue5_lighting.py` (3 tests) — All 5 canonical PBL presets, `volumetric_fog=False` on `clear_midday`, unclamped midday (`-55°`) / twilight (`-1°`) and custom atmosphere pitches, and `60°–120°` cross-light yaw clamping.
- **Modified:** `tests/test_sky_and_flyover.py` — Updated 4 stale/broken assertions to match the v11 UI, 4-band flyover speed (`cinematic_speed_cm_s`), canonical lens preset names, and package-stub loading for `ue5_pve_trees.py`.
- **Modified:** `docs/PLAN.md` — Checked off all 4 completed unit test entries.
- **Added:** `docs/HANDOFF.md` — This document.

## 3. Unit Test Results (macOS, Pure Python)

Command:

```bash
python3 -m unittest tests/test_season_engine.py tests/test_asset_catalog_and_pve.py tests/test_fab_pipeline.py tests/test_ue5_flyover.py tests/test_ue5_lighting.py tests/test_sky_and_flyover.py -v
```

Result: **61/61 passed (`OK`) in `5.050s`.**

## 4. Windows Pull & UE 5.9 First-Run Verification Checklist

On your Windows machine:

```powershell
git pull
python build_unreal_plugin.py --install "C:\Path\To\YourUE59Project"
```

Then open the project in **Unreal Engine 5.9** and verify these 5 engine-side assumptions:

1. **Master PVE Graphs & `FoliagePalette` Pin Type**
   - Ensure `ProceduralVegetationEditor` is enabled under **Edit → Plugins**.
   - Confirm `/Game/AIBiome/PVE/Masters/` contains `PVG_Conifer_Master`, `PVG_Broadleaf_Master`, and `PVG_Shrub_Master`.
   - Verify exposed `user_parameters` names (case-sensitive): `HeightScale`, `CrownTrim`, `BranchAngle`, `WindLeanStrength`, `WindDirectionDeg`, `FoliageDensity`, `bDisableFoliage`, `Seed`, `BarkMaterial`, and `FoliagePalette` (generic `UObject` / `FSoftObjectPath` — works whether your graph expects a `DataAsset`, `MaterialInterface`, or Foliage Palette asset).
   - Confirm each master graph ends in a valid Export node configured for Static Mesh / Nanite Foliage output.

2. **`register_slate_post_tick_callback` Async Export Test**
   - Trigger a single parametric PVE export from **AI Biome Composer Studio** (or call `ue5_pve_trees.bake_parametric_trees_async()` in the UE Python console).
   - Confirm the editor UI stays responsive (non-blocking Slate ticks), `PVEExportedNode.status` is parsed cleanly, successful `created_assets` appear in `<Project>/Saved/AIBiome/asset_catalog.json`, and any missing/failed export cleanly falls back to static meshes without freezing or crashing.

3. **`MPC_AIBiome_SeasonSnow` Auto-Creation & `GlobalFoliageActor` Properties**
   - Apply a biome season (`winter` on `boreal_taiga` or `temperate_deciduous_forest`) from the Studio **Generate** tab.
   - Verify `/Game/AIBiome/MPC_AIBiome_SeasonSnow` is created (or updated) with exact scalar parameters (`SnowAmount`, `SnowSlopeThreshold`, `SnowFloorZ`, `Wetness`, `DustAmount`, `FoliageDesaturation`) and vector parameter (`SeasonFoliageTint`).
   - If using a `GlobalFoliageActor` in the level, check the Output Log for any property name mismatches on `wind_strength`, `wind_noise`, `wind_speed`, `season_tint`/`foliage_tint`, or `snow_amount`.

4. **`sphere_trace_single` / `PCGGetSplineSettings` Tag Filter (`PCG_CameraCorridor_Exclusion`)**
   - Generate a flyover from **Sky & Camera** with `CineCameraRigs` enabled and inspect the spawned `<slug>_CameraCorridorExclusion` spline actor for tag `PCG_CameraCorridor_Exclusion`.
   - Rebuild PCG scatter and confirm `PCGGetSplineSettings` filters by `ALL_WORLD_ACTORS` + `BY_TAG` (`PCG_CameraCorridor_Exclusion`) without errors in the Output Log, keeping trees/shrubs/scrub/deadwood clear of the camera corridor.
   - Confirm clearance checks (`validate_flight_clearance()`) report zero terrain/foreground/horizon violations.

5. **Optional `AIBiomeComposerBridge` C++ Compilation (Only If Python Node Mutation Is Insufficient)**
   - By default, `unreal/AIBiomeComposer/AIBiomeComposer.uplugin` intentionally omits `"Modules"` so the plugin loads as Python-only without blocking editor startup.
   - If UE 5.9 Python cannot mutate `FInstancedPropertyBag` `user_parameters` on your master PVE graphs, add this block to `unreal/AIBiomeComposer/AIBiomeComposer.uplugin`:
     ```json
     "Modules": [
         {
             "Name": "AIBiomeComposerBridge",
             "Type": "Editor",
             "LoadingPhase": "Default",
             "PlatformAllowList": ["Win64"]
         }
     ]
     ```
   - Right-click the `.uproject` → **Generate Visual Studio project files**, open the `.sln`, build **Development Editor | Win64**, and restart UE 5.9. `ue5_pve_trees.apply_pve_user_parameters()` will automatically detect and prefer `unreal.PVEParameterBridge`.

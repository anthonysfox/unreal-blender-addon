# AI Biome Composer — Phase 4F stabilisation

**Current baseline is `reference_clearing_22`** on `phase4e-woodland-stream` at Phase 4E commit `3d72f95`. Read [AGENTS.md](../AGENTS.md) first. Preserve the promoted level, locked masters and all promoted JSON files. Use fresh slugs and output directories for experiments.

## Phase 4E evidence and Phase 4F decisions

Under CodexBuilding's `Saved/AIBiome/validation/`, `baselines/reference_clearing_22.json` matches `20261222T023326_750918Z/report.json` byte for byte. The same run's `summary.md` records **38/38 PASS** against the previous `_14` baseline. The earlier `_21` warning is superseded.

- UE 5.9 Win64, `walkable_cinematic`, seed 50501, 250 m single tile, 1009 × 1009 heightmap. Foreground Game View measured 92.24 FPS wide, 98.85 FPS at rock foliage and 80.23 FPS at the stream bank.
- 302,279 instances checked, zero underwater planting errors, floating edges, uphill steps or shader errors. Maximum excavation was 3.0818 m against the 3.5 m limit.
- **MRQ complete.** All six views were reviewed at preview scale from both `20261222T023326_750918Z/mrq/` (1920 × 1080) and `20261222T023326_750918Z_4k/mrq/` (3840 × 2160). The foreground water meets the banks and boulders convincingly in `stream_bank` and `forest_edge`. The distant bank looks abrupt. Check that sightline when extending the creek. Stills cannot establish motion continuity or foliage popping. Preserve both batches.
- Lake rock wetness is deferred. The tagged plane also represents lava and ice. A world-height band alone can wet unrelated rocks at the same elevation. Keep plane height for placement and the stream shoreline mask for wetness. Require liquid type and spatial shoreline coverage before enabling a lake band.
- **Phase 4G handoff.** The isolated creek ends at the tile boundary and the route is specific to seed 50501. Keep this isolated comparison profile. In a separate full-environment profile restore the 8 km surroundings, extend the creek downhill and check seams, elevation, carve preservation, water integrity and the 45 FPS target. No surroundings changes in 4F.

**Do not use `reference_clearing_15` to `_18` as evidence.** An audit of `_18` found the landscape flat at 576 cm, five of six cameras underground, no usable water surface and the distant hills restored. The likely cause of the flattening is the Water plugin's brush, added when `WaterBodyRiver` was spawned. Do not save `_18`.

### Stream implementation

- `core/water_spec.py` defines `REFERENCE_WOODLAND_STREAM`: seed 50501, 4.2 m wide, 0.68 m deep, 0.85 m wet band, `max_cut_m` 3.5.
- The pack is generated once. `run_reference_biome` sends `pack_options` to `ue5_native_pack.py`, which carves the channel, exports the stream metadata and height samples, and omits surroundings. A requested stream missing from the pack fails the build.
- `export/ue5_water.py` computes one never-rising water line, in whichever direction needs less digging, and widens the banks where the cut is deep. The same heights drive the carve, the water mesh and validation. The reference route was chosen on the seed 50501 terrain for the least digging.
- The water is one ribbon static mesh with Single Layer Water. `WaterBodyRiver`, `WaterZone` and the Water plugin are not used.
- Stream builds use `M_AIBiome_Ground_Phase4E` v1 and `M_AIBiome_GroundedRock_Phase4E` v1. The Phase 4D graphs and the locked v5 and v6 masters are unchanged. Early 4E builds overwrote the two Phase 4D material assets in CodexBuilding, so both are now v3 with the v2 graph. A `water=False` build restores them; do that before comparing against `_14`.

## Verified Phase 4D baseline

The promoted `walkable_cinematic` report for **`reference_clearing_14` passed 28/28 gates**. It used `REFERENCE_CLEARING`, seed 50501, a 250 m single tile, a 1009 × 1009 heightmap, a 22 m clearing radius and `crisp_morning` lighting. The earlier six missing asset slots were resolved. All eight mesh slots were active, with no missing slots, Megaplant leaks, shader errors or deep penetrations in the hero and sampled boulder checks.

| Foreground editor view | FPS | Frame time |
|---|---:|---:|
| `wide_establishing` | 94.18 | 10.62 ms |
| `rock_foliage` | 106.55 | 9.39 ms |

These timings measure foreground Game View cadence. MRQ runs separately. The walkable target is **at least 45 FPS**. The profile warns from 30 to below 45 FPS and fails below 30 FPS. The legacy `realtime_strict` profile retains its tighter regression tolerances.

- **Groundcover** — 307,565 instances, including 199,115 grass and 61,516 ferns. Median heights were 48.75 cm and 33.82 cm respectively. No shrubs occupied the central 10 m or the 5 m rock camera survey.
- **Materials** — `M_AIBiome_Ground_Phase4D` v2 measured 934 pixel and 147 vertex instructions. `M_AIBiome_GroundedRock_Phase4D` v2 measured 864 and 153. The ground uses meadow and woodland color matching. The rock keeps the scanned normals and slope-masked contact seam.
- **Cameras** — The five terrain-relative views use a 36 × 24 mm filmback and manual anchor focus. Lenses are 24 mm wide, 35 mm canopy, 40 mm edge and 50 mm for both close-ups. Phase 4E adds `stream_bank` at 38 mm and f/4.
- **Rendering** — The isolated MRQ queue uses eight spatial samples, one temporal sample and 32 engine and render warmup frames each. LOD0, Nanite detail, shadows and Lumen overrides belong in MRQ. Keep the realtime PCG cull distances and instance LOD scales separate.

The following paths are relative to CodexBuilding's `Saved/AIBiome/validation/`. The files live outside Git.

| Evidence | Path |
|---|---|
| Locked comparison report | `baselines/reference_clearing_14.json` |
| Original report and viewport captures | `20261221T162014_903570Z/` |
| Five 4K MRQ stills | `20261221T162014_903570Z_4k/mrq/` |

## CodexBuilding workflow

Use **Window → Output Log → Python**. Run each line separately. In **Cmd** mode, prefix each line with `py `. Wait for each asynchronous operation to finish before starting the next.

### Inspect the open level without rebuilding

```python
import unreal
from ai_biome_composer.export.ue5_studio_controller import StudioSession
slug = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world().get_name()
recipe = StudioSession(slug).read_recipe(slug) or {}
water = recipe.get("water") or {}
spawn = water.get("spawn") or {}
print(slug, recipe.get("seed"), [v["id"] for v in recipe.get("cameras", [])])
print(spawn.get("spawned"), spawn.get("mode"), water.get("max_cut_m"), len(water.get("water_z_samples_cm", [])))
```

### Validate and compare

Use an unpiloted realtime Lit perspective viewport. Keep Unreal in the foreground and avoid moving the camera during capture. The function returns a folder immediately. Wait for the completion log and `report.json`, then review `summary.md` and `diff.json` for absolute gates and baseline differences.

```python
import unreal
from pathlib import Path
from ai_biome_composer.export.ue5_reference_validation import run_reference_validation
root = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome" / "validation"
run = run_reference_validation(profile="walkable_cinematic", baseline=root / "baselines" / "reference_clearing_22.json")
print(run)
```

### Render stills

Enable Movie Render Queue and Sequencer Scripting. The runner creates or updates named CineCamera actors and generated one-frame sequences. Use the completed validation run's name for 1080p. The optional 4K batch uses a separate folder. Wait for the first queue to finish before starting the second. Existing nonempty output folders are protected.

```python
from ai_biome_composer.export.ue5_cinematic_render import render_reference_stills
run_id = run.name  # Use a fresh completed run. Both _22 output folders are occupied.
render_reference_stills(run_id=run_id)
render_reference_stills(run_id=run_id + "_4k", resolution="4k")
```

### Build a fresh level only when needed

Save pending work and wait for the Asset Registry scan. Phase 4E defaults to a stream. Pass `water=False` for a dry control. The committed Phase 4D entry point takes no `water` argument. Each build creates a new slug and generated assets. Wait for `save_recipe` before reading the result, then repeat the inspection with the new level open.

```python
from ai_biome_composer.export.ue5_reference_biome import run_reference_biome
results = []
job = run_reference_biome(water=True, on_done=results.append)
```

After completion, check the build status before running validation.

```python
result = results[-1]
print(result["job_id"] == job, result["status"], result["missing_asset_slots"], result.get("failed_stage"), result.get("error"))
```

## Offline checks and installation

Run from the repository root in PowerShell when requested. The default Windows Python lacked NumPy during Phase 4D. The installed Blender 5.3 Python includes it for the native terrain and packaging tests.

```powershell
$python = "C:/Program Files/Blender Foundation/Blender 5.3/5.3/python/bin/python.exe"
& $python -m compileall -q ai_biome_composer tools build_unreal_plugin.py
& $python -m unittest tests/test_addon.py tests/test_season_engine.py tests/test_water_hydrology.py tests/test_reference_biome.py tests/test_spatial_ecology.py tests/test_reference_material_ecology.py tests/test_reference_validation.py tests/test_cinematic_render.py -v
& $python -m unittest discover -s tests
```

Phase 4F targeted verification passed 175/175 tests in 329.992 s (`test_addon.py`, `test_season_engine.py`, `test_water_hydrology.py`). Full discovery ran 348 tests in 381.664 s with 347 passes and one skip. Blender integration requires `bpy`. All three historical regressions passed. The 13 built-ins include the dedicated reference preset. Studio exposes 12 general presets. The test bootstrap reuses the biome rules module loaded by the validator so the season importer can check function identity across the full suite.

To install the current working tree, close CodexBuilding first. This replaces the project's plugin copy.

```powershell
& $python build_unreal_plugin.py --install "$HOME/OneDrive/Documents/Unreal Projects/CodexBuilding"
```

## Editor setup and earlier verification

- UE 5.9.0-61469031 on Win64, project `~/OneDrive/Documents/Unreal Projects/CodexBuilding`.
- Unreal MCP and `tools/unreal_mcp_bridge.py` use `http://127.0.0.1:8001/mcp`. Port 8000 belongs to Blender.
- Project plugin installed in `Plugins/AIBiomeComposer`. The editor installed NumPy 2.5.5.
  PVE and experimental Nanite Foliage are enabled. Both assembly and voxel support returned true.
  Ultra Dynamic Sky is absent. Native lighting is available.
- The P1 coordinator in `export/ue5_build_pipeline.py` runs asynchronously and guards against level changes and superseded jobs. Its reference build ends at `save_recipe`. Run validation and MRQ separately after it succeeds.

### Optional P0 diagnostics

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

### Historical P0 results

The P0 checks used `/Game/AIBiome/` and its corresponding external actor and object folders. Preserve unsaved work. Keep paid acquisition and external vision requests out of tests.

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

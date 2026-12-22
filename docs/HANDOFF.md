# AI Biome Composer — Antigravity handoff, Phase 4G Complete

## Start here

**Phase 4G (4G.1–4G.3) is verified in Unreal 5.9 on Windows** (`reference_clearing_31` / `20261222T070213_969031Z`, **46/46 PASS**, 73.48–96.58 FPS across all five timed views, zero exterior `dry_bed`, `floating_edges`, or `uphill_steps`).

**Next tasks:**
1. Promote `20261222T070213_969031Z` to the `full_environment_reference_clearing_31` baseline in CodexBuilding.
2. Render 1080p / 4K MRQ stills (`render_reference_stills`) and build/preview the Sequencer cinematic flyover (`StudioSession.make_flyover` / `play_flyover` / `render_flyover`) on `reference_clearing_31`.
3. Clean up intermediate builds (`reference_clearing_15`–`_21`, `_23`–`_30`) while preserving `_14`, `_22`, and `_31`.

### Working tree map

| Files under `ai_biome_composer/export/` | Responsibility |
|---|---|
| `ue5_environment.py`, `ue5_native_pack.py`, `ue5_import.py` | Mode defaults, carved terrain export, surroundings and required mesh import |
| `ue5_reference_biome.py` | Fresh-level orchestration, border-mask fix, recipe, cover tint, component LOD and WPO |
| `ue5_pcg_scatter.py` | Rich density, staggered culling and visibility settings in the PCG graph |
| `ue5_reference_validation.py`, `ue5_validation_report.py` | Asynchronous captures, diagnostic restoration, component audit, performance gates and baseline compatibility |

Tests are in `tests/test_reference_biome.py`, `tests/test_reference_validation.py` and `tests/test_spatial_ecology.py`. See [offline results and commands](#offline-checks-and-installation) and [project status](PROJECT_STATUS.md). No Studio UI or C++ bridge changes.

### Protected reference

**Current baseline is `reference_clearing_22`** on `phase4e-woodland-stream` at Phase 4E commit `3d72f95`. Read [AGENTS.md](../AGENTS.md) first. Preserve the promoted level, locked masters and all promoted JSON files. Use fresh slugs and output directories for experiments.

## Phase 4G.2b elevated groundcover (verified in `reference_clearing_29`)

**Diagnostic probe (`reference_clearing_27` in `20261222T044530_868908Z`):** Passed 43/43 gates, but `wide_legacy_wpo.png` and `wide_legacy_lod.png` were visually indistinguishable from `wide_establishing.png` while `wpo_disable_cm=0` + LOD 2.8/3.0 cost −9.12 FPS on `stream_bank` (65.13 FPS vs 74.25 in `_26`). Auditing the 14 Fab grass/fern assets (`cover_material_audit.json`) showed billboard LODs switch at screen size `0.05` (beyond the wide foreground), `alpha_coverage_thresholds` were already `0.333`, and sub-pixel blade mip thinning was clipping against `OpacityMaskClipValue = 0.3333`.

**Root-cause fix & verification (`reference_clearing_29` in `20261222T063324_651664Z`):**
- Reverted rich LOD scales to `1.65 / 1.75` and WPO disable distances to `3000 / 3500 cm`.
- Added non-destructive per-level child `MaterialInstanceConstant` overrides under `/Game/AIBiome/{slug}/Materials/` setting `OpacityMaskClipValue` to `0.14` (grass) and `0.18` (ferns), leaving `/Game/Fab/...` untouched.
- Tuned rich ground `CoverAmount = 0.42` and `CoverColor = (0.032, 0.058, 0.022)` to preserve scanned soil/leaf micro-contrast.
- Replaced box-shaped `PCGDifference` tree-canopy grass cutouts in `ue5_pcg_scatter.py` with radial `PCGDistanceSettings` + `PCGAttributeNoiseSettings` + `PCGDensityFilterSettings` feathering, eliminating square grass holes around trees.
- **Results:** **43/43 PASS** with 303,191 grass, 69,194 ferns, 428,951 water-checked instances (`hard=0, litter=0`), 8,000 distant trees, 1 empty 5 m cell (CV `0.317`), and **73.65–98.20 FPS** across all five timed views (`wide_establishing` 83.81, `rock_foliage` 94.22, `stream_bank` 73.65, `aerial_60m` 94.73, `aerial_120m` 98.20). A/B comparison of `wide_establishing.png` vs `wide_legacy_clip.png` confirmed `OpacityMaskClipValue` as the primary visual driver; close-ups showed crisp blade tips with no alpha haloing. *(Static averages do not measure motion continuity during flight.)*

### Verify a fresh rich level

Close CodexBuilding and [install the working tree](#offline-checks-and-installation). Restart Unreal, save pending work and wait for Asset Registry scanning to finish. The earlier levels retain their own graph settings. Use Python mode in the Output Log.

```python
from ai_biome_composer.export.ue5_reference_biome import run_reference_biome
from ai_biome_composer.export.ue5_reference_validation import run_reference_validation
results = []
job = run_reference_biome(environment_mode="full_environment", ground_detail="rich", water=True, on_done=results.append)
```

After the callback check `print(results[-1]["status"], results[-1].get("error"), results[-1]["missing_asset_slots"])`. On success keep an unpiloted realtime Lit viewport active in the foreground and run the diagnostic capture.

```python
run = run_reference_validation(profile="walkable_cinematic", probe_cover=True)
print(run)
```

- Compare `wide_establishing.png` with `wide_legacy_wpo.png` and `wide_legacy_lod.png`. Each extra screenshot restores one previous setting temporarily on this tile's grass and fern instances. The other settings, including ground tint, stay fixed. A loss in only one of the two identifies that setting's contribution. If both look unchanged, inspect masked texture mip coverage and material opacity next. The optional probe restores component state before timing and on abort. It does not save assets.
- Review `aerial_60m.png` and `aerial_120m.png` and the six usual views. The high views rise above the same wide camera XY with the same lens and target. Check that grass beds still read as vegetation, the creek remains legible and open soil retains variation. Look for cards turning edge-on or appearing oversized during a manual climb and return.
- Inspect `report.json` for `cover_components`, including actual WPO settings, LOD scales, cull ranges and counts. Check five timed views against the 45 FPS floor. Four-second averages do not measure motion hitches. Confirm the original rich counts and water gates. Do not promote this intermediate build.

## Groundcover and flight visibility

The original `_23` isolated report (`20261222T034658_935190Z`) counted 197,164 grass and 59,789 fern instances. The original `_24` full report (`20261222T035308_086220Z`) counted 150,165 grass and 44,629 ferns. The remaining six slots matched. Both passed the gates available at capture time.

The generic Fab wirer detects the surroundings actor and requests a ragged border. Its 384 exclusion boxes cover 15,688 m² of the 62,500 m² tile. Only grass and ferns from this palette use that mask. The reference callback now clears this mask before graph signing. Ordinary Studio builds keep their edge treatment. The new full-environment gate permits up to 25 empty 5 m cells out of 2,500. Re-evaluating `_24` in memory fails that gate with 298 empty cells. The isolated control had one. Keep both runs for diagnosis.

The full reference now defaults to `ground_detail="rich"`. The isolated reference keeps the original detail. The recipe, validation report and summary identify the selected detail. Reports without this field use `reference`. Compare baselines only within matching environment and ground detail settings.

| Ground layer | Rich sampler increase | Reference maximum draw distance | Rich maximum draw distance |
|---|---:|---:|---:|
| Grass | 18% | 230 m | 302 m |
| Ferns | 15% | 230 m | 310 m |
| Leaf mats | 25% | 130 m | 185 m |
| Litter | 30% | 130 m | 172 m |

These are requested densities before pruning and maximum distances for the farthest group. Habitat selection, planted gaps, rock clearance, stream exclusions and height limits remain active. Each existing cover tier splits its filtered points into two seeded groups, with 40% assigned to the longer distance. Materials without distance fade may still show discrete steps. The additional spawners and visible instances may increase cost. The exterior hills still use the existing distant woodland system.

## Optional three-build regression workflow

Branch `phase4g-environmental-depth` starts at `af2fc5b`. The changes after `_26` need fresh levels. Do not promote these experiments. Close CodexBuilding before the [next installation](#offline-checks-and-installation). Save pending work and wait for the Asset Registry before each build. Use the Python mode of the Output Log. Run one build at a time and validate the open level before switching.

```python
import unreal
from pathlib import Path
from ai_biome_composer.export.ue5_reference_biome import run_reference_biome
from ai_biome_composer.export.ue5_reference_validation import run_reference_validation
root = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome" / "validation"
isolated = []
job_i = run_reference_biome(environment_mode="isolated_reference", water=True, on_done=isolated.append)
```

Wait for the callback and check the job ID, status, errors and missing slots. Only validate a successful build. Keep a realtime Lit unpiloted perspective viewport in the foreground throughout capture.

```python
print(isolated[-1]["job_id"] == job_i, isolated[-1]["status"], isolated[-1].get("error"), isolated[-1]["missing_asset_slots"])
run_i = run_reference_validation(profile="walkable_cinematic", baseline=root / "baselines" / "reference_clearing_22.json")
```

Wait for the isolated report. First run a full control to check the border fix independently of the density change.

```python
control = []
job_c = run_reference_biome(environment_mode="full_environment", ground_detail="reference", on_done=control.append)
```

After a successful callback run the absolute gates.

```python
print(control[-1]["status"], control[-1].get("error"))
run_c = run_reference_validation(profile="walkable_cinematic")
```

Wait for the report. With the same assets and seed check for the original 197,164 grass, 59,789 ferns, 302,279 water checks and one empty cell. Inspect the tile perimeter from above for any straight cutoff against the hills. Then generate the richer level.

```python
full = []
job_f = run_reference_biome(environment_mode="full_environment", ground_detail="rich", water=True, on_done=full.append)
```

After the callback, review the result before running the absolute gates. Omit both baseline and promotion for this intermediate build.

```python
print(full[-1]["job_id"] == job_f, full[-1]["status"], full[-1].get("error"), full[-1]["missing_asset_slots"])
print(full[-1]["recipe"]["surroundings"], full[-1]["recipe"]["water"]["creek_path"] == isolated[-1]["recipe"]["water"]["creek_path"], full[-1]["recipe"]["water"]["water_z_samples_cm"] == isolated[-1]["recipe"]["water"]["water_z_samples_cm"])
run_f = run_reference_validation(profile="walkable_cinematic")
```

After validation, fly the same route on both full levels. Use a fixed lens and speed, start low over the rocks and stream, climb to 80 m, then pull back through 130–320 m from the clearing and return. Watch for sudden loss of entire plant layers, bare strips, waving foliage freezing and frame-time spikes. Check ground-level views for crowded rocks and planted water. Record the worst frame times and verify the 45 FPS target. Static screenshots alone cannot verify motion.

### Scope and verification

- The reference request carries `environment_mode` in `pack_options`. Layout, recipe, report and summary record it. The default and legacy reference records are `isolated_reference`. Ordinary packs retain their optional surroundings flag. Both reference modes retain `walkable_cinematic`. Cross-mode comparison raises an error. Future full baselines require a fresh `full_environment_` name. All promotions remain exclusive creates.
- The existing generator consumes the final carved, resampled grid in metres. `ROLLING_PLAINS` uses the 130 m regional relief parameter, 4 km reach and a low-detail horizon apron to 15 km. The mesh is centred at world zero with absolute centimetre heights and inverted Y. The native Landscape alone supplies PCG bounds. The full build matches the hills material after ground wiring and plants the palette’s trees after PCG. The square tree exclusion extends 10 m past the tile. No Studio near scatter or additional water actor is created.
- In Unreal check `no_surroundings` for isolated and `surroundings_required` for full (correct actor, mesh and distant foliage). Verify the 250 m Landscape, single PCG volume mode, seed, terrain samples, ecology counts, stream gates, shader errors and 45 FPS target in all three timed views. Review all six views and walk the four edges and corners for cracks, raised rims, floating trees, shadows and abrupt transitions. Inspect both creek mouths from ground height. Reopen the saved level to check foliage persistence. Record new results separately. Visual quality, runtime cost and editor import responsiveness still need verification.
- Offline at 1009 × 1009 with seed 50501, both heightmap PNGs had SHA-256 `a48ef8e38cb598e579ce4de82b1bfd2bcb31bb67c18dc15f35296ec22fdd51f6`. Stream metadata matched, including 3.0818 m maximum excavation. The full pack had 29,883 candidate tree spots before Unreal filtering. Ring 0 tucks 80 cm below the inner terrain and ring 1 is 4 cm below the sampled edge. The synthetic 6.7% grade test checks the first outer ring after compensating for the tuck.

### Phase 4G.3 exterior creek continuation (verified in `reference_clearing_31`)

Previously the surrounding mesh overtopped the upstream (+0.56 m) and downstream (+1.76 m) ribbon tips. Phase 4G.3 extends the creek seamlessly into the surroundings in `full_environment` while preserving the inner 250 m tile, inner `creek_path`, `water_z_samples_cm`, and `3.0818 m` excavation limit byte-for-byte:

- `ue5_water.extend_creek_path(...)` extends the downstream-ordered path C1-smoothly 220 m upstream and 280 m downstream, sampling the lowest of centerline and both banks against the surroundings `near` height grid to maintain a monotonic never-rising water line, and sets `tile_half_m=None` so `ribbon_mesh_data(...)` builds one continuous Single Layer Water ribbon without border clipping.
- `core/surroundings.carve_creek_into_surroundings(...)` carves the matching U-trough and bank shoulders into rings ≥ 2 (keeping rings 0–1 stitched to the tile edge), applies a subtle bank-lip containment floor (`water_z + 0.30 m`) on low cross-slopes so outer ribbon edges stay buried, refreshes normals and `near` heights, clears the woodland mask along the exterior corridor, and `ue5_native_pack.py` filters distant tree spots clear of the extended banks.
- `ue5_reference_biome.py` spawns the extended ribbon when present; `ue5_reference_validation.py` + `ue5_validation_report.py` evaluate `scene_integrity["stream_extension"]` (`stream_ext_dry_bed`, `stream_ext_floating_edges`, `stream_ext_uphill_steps`).
- **Verified in `reference_clearing_31` (`20261222T070213_969031Z`):** **46/46 PASS** — 73 exterior samples with `dry_bed=0`, `floating_edges=0`, `uphill_steps=0`; inner tile `0.01 cm` error, `max_cut_m=3.0818`, 428,951 water-checked instances (`hard=0, litter=0`), 8,000 distant trees, and **73.48–96.58 FPS** across all five timed views (`wide_establishing` 82.90, `rock_foliage` 86.10, `stream_bank` 73.48, `aerial_60m` 93.40, `aerial_120m` 96.58).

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
- The pack is generated once. `run_reference_biome` sends `pack_options` to `ue5_native_pack.py`, which carves the channel, exports the stream metadata and height samples, and omits surroundings by default. A requested stream missing from the pack fails the build.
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

### Validate and compare an isolated reference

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
& $python -m unittest tests/test_reference_biome.py tests/test_reference_validation.py tests/test_water_hydrology.py tests/test_spatial_ecology.py tests/test_reference_material_ecology.py tests/test_cinematic_render.py tests/test_pcg_macro_micro.py
& $python -m unittest discover -s tests
```

Phase 4G.2b targeted verification passed 101 tests in 33.836 s. Full discovery ran 361 tests in 401.167 s with 360 passes, one Blender integration skip and zero failures or errors. The updated evaluator also rechecked the original `_25` and `_26` reports at 39/39 each.

Groundcover follow-up targeted verification passed 97 tests in 55.681 s. Full discovery ran 357 tests in 647.453 s with 356 passes, one Blender integration skip and zero failures or errors.

Phase 4G.1–4G.2 targeted verification passed all 84 tests in 33.193 s. Full discovery ran 353 tests in 335.736 s with 352 passes, one Blender integration skip (no `bpy`) and zero failures or errors. Re-evaluating the saved legacy `_22` report offline passed all 38 gates and classified it as isolated.

Phase 4F targeted verification passed 175/175 tests in 329.992 s (`test_addon.py`, `test_season_engine.py`, `test_water_hydrology.py`). Full discovery ran 348 tests in 381.664 s with 347 passes and one skip. Blender integration requires `bpy`. All three historical regressions passed. The 13 built-ins include the dedicated reference preset. Studio exposes 12 general presets. The test bootstrap reuses the biome rules module loaded by the validator so the season importer can check function identity across the full suite.

To install the current working tree, close CodexBuilding first. This replaces the project's plugin copy.

```powershell
$python = "C:/Program Files/Blender Foundation/Blender 5.3/5.3/python/bin/python.exe"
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

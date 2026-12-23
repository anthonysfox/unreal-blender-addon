# AI Biome Composer — Phase 4G.4d cinematic polish and rendering stability

## 4G.4d verification

Offline and Unreal verification are pending. Keep `reference_clearing_5` and `20261222T205938_337234Z` intact, along with all earlier protected levels and promoted files. Build a new rich full level. No baseline promotion.

The _5 run passed 58 gates, 45 comparisons with _31 and 66 with _4. Flight performance was 82.72 FPS, 58.22 FPS 1% low, 14.61 ms p95 and 20.70 ms worst. MRQ then set `r.RayTracing.Nanite.Mode` to 1 and logged three vertex and three index buffer overflows during the successful benchmark render. The 72 s movie was absent at review time.

Creek MRQ jobs now request mode 0, using fallback geometry for ray tracing. The PIE quality pass leaves the override to MRQ. Check shadows and reflections because the fallback can diverge from detailed raster geometry. The terrain Nanite switch is independent. The previous 613,500 exterior budget includes up to 120 generated rush clumps charged to the grass category. Review the new shelves, shoreline gaps, rushes, meadow shading and stone clusters, particularly beyond the second seam.

Use the build and generation steps below. Include `tests/test_sky_and_flyover.py` in the offline tests. Once the fresh build succeeds, use this comparison in place of the historical _4 comparison.

```python
run = run_reference_validation(profile="walkable_cinematic", baseline=root / "baselines" / "full_environment_reference_clearing_31.json", comparison=root / "20261222T205938_337234Z" / "report.json", probe_creek=True)
print(run)
```

Check `pool_rushes`, the 23 cinematic previews and the paired upstream and pool timings under `terrain_comparison`. The pairs run after the original benchmark and restore the terrain component flag. Keep the full-detail fallback as the initial setting. Repeat with `terrain_nanite=True` on another fresh level if comparing a complete Nanite flight. Inspect the 72 s film for canopy intersections, foliage LOD changes and camera motion. See [movie commands](#two-independent-movies).

After rendering, replace the timestamp with the new validation folder name in PowerShell.

```powershell
& $python tools/audit_creek_render.py "$HOME/OneDrive/Documents/Unreal Projects/CodexBuilding/Saved/AIBiome/validation/<timestamp>"
```

The audit checks matching completed jobs in Saved/Logs. Verify both routes appear with mode 0, zero vertex and index overflows and ok true. Missing log evidence requires review. The editor validation pass precedes MRQ and cannot certify the movie.

## 4G.4c verification

Historical 4G.4c workflow. Preserve `reference_clearing_4` and all outputs under `20261222T202008_068566Z`, including its benchmark movie. Preserve `_31`, `_2` and the promoted JSON files. Generate a fresh level for every experiment. No baseline promotion.

The verified 4G.4b run on `_4` passed 56 gates, 45 comparisons against `_31` and 51 against `_2`. The corrected bank shader compiled with zero reported errors. The 28 m/s flight averaged 87.29 FPS, with 56.17 FPS 1% low, 14.38 ms p95 and 19.82 ms worst frame. The movie showed bare terrain outside the tile, especially after the second seam, and a straight downstream reach.

### Build and compare

Close CodexBuilding before installation. From the repository root in PowerShell run

```powershell
$python = "C:/Program Files/Blender Foundation/Blender 5.3/5.3/python/bin/python.exe"
& $python -m unittest tests/test_reference_biome.py tests/test_reference_validation.py tests/test_water_hydrology.py tests/test_spatial_ecology.py tests/test_reference_material_ecology.py tests/test_cinematic_render.py tests/test_ue5_flyover.py tests/test_unreal_plugin.py
& $python build_unreal_plugin.py --install "$HOME/OneDrive/Documents/Unreal Projects/CodexBuilding"
```

Restart Unreal, wait for the Asset Registry and start from a saved map. Use Output Log Python mode.

```python
import unreal
from pathlib import Path
from ai_biome_composer.export.ue5_reference_biome import run_reference_biome
from ai_biome_composer.export.ue5_reference_validation import run_reference_validation, render_creek_flight
root = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome" / "validation"
results = []
job = run_reference_biome(environment_mode="full_environment", ground_detail="rich", water=True, terrain_nanite=False, on_done=results.append)
```

After completion check `print(results[-1]["status"], results[-1].get("error"))`. Keep the new level active in a realtime unpiloted Lit viewport. Wait for validation to finish in the foreground.

```python
run = run_reference_validation(profile="walkable_cinematic", baseline=root / "baselines" / "full_environment_reference_clearing_31.json", comparison=root / "20261222T202008_068566Z" / "report.json", probe_creek=True)
print(run)
```

Review `diff.json` for the protected baseline and `comparison.json` for the separate comparison with `_4`. Inspect the six density bands, especially 40–300 m. Verify unchanged 303,191 interior grass and 69,194 ferns, dry roots, grounded props, continuous water and at least 45 FPS. Exterior ceilings are 450,000 grass, 85,000 ferns, 18,000 shrubs, 12,000 stones, 35,000 litter, 1,500 deadwood and 12,000 trees. Check for PVE visible-part buffer warnings. Inspect both banks, gravel shelves, the narrower spring and the wider, deeper pool. The shader gain changes only on the new stream instance.

The benchmark still runs at 28 m/s with a 60 m height and 32 m look-ahead. The new meanders change the measured arc length and duration. Compare by station and seam, using `flight_route` and `creek_stations`. The default uses the same full-detail terrain fallback as `_4`. For a timed Nanite experiment repeat the build on another fresh level with `terrain_nanite=True`. The paired diagnostic screenshots temporarily switch renderers before timing.

### Two independent movies

Review the seven `cinematic_*s.png` previews before rendering. The 72 s cinematic uses a 28 mm lens, three low passes, higher canopy reveals and a pool approach. Terrain clearance is checked at 433 keys. Check branches and between-key clearance visually. Enable Movie Render Queue and Sequencer Scripting. Save the fresh map and start each command with an empty queue. Run one at a time, waiting for the editor to return to the fresh map between renders.

```python
print(render_creek_flight(run))
```

```python
print(render_creek_flight(run, cinematic=True))
```

The benchmark uses `LS_<slug>_Flyover` and `creek_flight/`. The cinematic uses `LS_<slug>_CreekCinematic` and `creek_cinematic/`. Neither replaces an existing sequence or creates a camera exclusion. Review 1080p MP4 or PNG frames for canopy clipping, water tint, visible density changes and abrupt culling. MRQ output does not measure realtime frame cadence.

## 4G.4b verification

Historical workflow for the verified 4G.4b run. Use the 4G.4c commands above for new builds.

The saved 4G.4 pack and cached `reference_clearing_2.bin` have identical SHA-256 hashes. At 11 exterior transects spaced about 50 m apart, the exported bed was 41–56 cm below water at the centre. Sampling every 10 cm across the local normal gave 5.7–7.7 m of submerged ground. The terminal cameras target the correct XY from 60 m above and 32 m back. Both show brown terrain in the channel. The old run lacks intermediate exterior captures, so it cannot establish the first lost frame or prove a Nanite failure. The stream is a non-Nanite ribbon. Pixel depth softens reflections, opacity controls foam coverage and the original absorption preferentially removes blue.

The new reference uses the existing full triangle fallback on the surroundings component. A per-level Single Layer Water master increases optical density and red absorption over the first 60 m beyond the square. Interior coefficients, ribbon, excavation and heightmap are unchanged. Both changes are experiments. The detailed terrain costs more to draw. Check the actual imported LOD0 count against 1,041,984 triangles (604 rings × 864 segments, 603 strips).

Exterior budgets are 180,000 grass, 35,000 ferns, 8,000 shrubs, 3,500 scaled stones and 11,500 litter. Sample the ring triangles and extra bank corridors with deterministic masks and patches. Larger stones frame the rounded ends. The old 160 m limit excluded both tips. The new long tail reaches about 410 m radially. Staggered foliage culling and spatial sorting spread transitions. Actual fading depends on the asset material. Rich clip, LOD and WPO settings on the tile stay unchanged.

Run the [offline checks and installation](#offline-checks-and-installation) below. Restart Unreal on a saved map. Wait for Asset Registry scanning. Use the generation block in [Verify 4G.4](#verify-4g4) below. On success keep the fresh level active, unpiloted, realtime Lit and foreground. Use this validation block in place of the historical one.

```python
from ai_biome_composer.export.ue5_reference_validation import render_creek_flight
run = run_reference_validation(profile="walkable_cinematic", baseline=root / "baselines" / "full_environment_reference_clearing_31.json", comparison=root / "20261222T194004_702701Z" / "report.json", probe_creek=True)
print(run)
```

Allow several minutes. `diff.json` controls regression status against the promoted baseline. `comparison.json` separately tracks _2. Require 303,191 grass and 69,194 ferns inside, zero wet and floating roots, no lost channel sections and at least 45 FPS in each static view and flight. Floating checks use exported triangle heights with 2 cm tolerance, and mesh bottoms for stones. Inspect the actual rendered contact too. Review `slow_frames` by arc distance against p95, worst and 1% low.

Read `reach_*` images in order, every 50 m plus seams and tips. High uses the benchmark framing, low aims from approximately 9 m up and 12 m back. Compare low against dry (hidden water), legacy_optics (original absorption and density), and nanite (alternate terrain). Compare high against nanite_high. A change only with terrain rendering implicates simplification. A weak low/dry difference with visible water under another material implicates optics. Use overlapping views and video to narrow any loss to a frame. Timing and bounds alone cannot certify visibility.

After completion save the fresh map if dirty. Start with an empty Movie Render Queue and no existing flyover on that level. Enable Movie Render Queue and Sequencer Scripting.

```python
print(render_creek_flight(run))
```

This creates the new level's sequence and writes 1080p MP4 or PNG frames to `run/creek_flight` at 24 fps. Inspect at normal speed and frame by frame near both seams. Use frame × 28/24 for approximate arc metres. MRQ cinematic quality and warmup differ from editor cadence. The render helper refuses to overwrite an existing sequence.

## 4G.4 evidence and original brief

**Start 4G.4b by diagnosing exterior creek visibility.** 4G.4 passed Unreal validation, but neither endpoint screenshot shows a clearly identifiable water surface. Both show extensive bare ground. The cause is still unknown. Read [AGENTS.md](../AGENTS.md) and [PROJECT_STATUS.md](PROJECT_STATUS.md), then inspect the working tree on `phase4g-environmental-depth`. Preserve the uncommitted 4G.4 changes.

Open the evidence under `C:/Users/owner/OneDrive/Documents/Unreal Projects/CodexBuilding/Saved/AIBiome/validation/`. Each run folder contains `report.json`, `summary.md` and screenshots. The latest also contains `diff.json`.

| Role | Level | Run folder | Result |
|---|---|---|---|
| Promoted full baseline | `reference_clearing_31` | `20261222T070213_969031Z` | 46/46 gates, static views only |
| Latest 4G.4 comparison | `reference_clearing_2` | `20261222T194004_702701Z` | 51/51 gates and 40/40 comparisons against `_31` passed |

Keep both levels, their outputs and the promoted JSON untouched. The lower suffix belongs to the newer build. Use a fresh level for every experiment. Only promote a baseline with explicit user approval. The existing 1080p and 4K stills and flyover MP4 belong to `_31`. The 4G.4 moving benchmark recorded timings without recording video.

### Verified 4G.4 results

The old exterior checks stopped at 300 m. Of 33 more distant samples on the exported `_31` triangles, 11 had insufficient bed clearance and three had floating edges.

4G.4 keeps full channel depth through both tips, rounds the excavation beyond each endpoint and carries the water surface under the terminal banks. Validation samples exported triangles along the entire exterior ribbon, including midpoints and end caps. Rich full builds inherit the tile's grass and fern materials on a thinning band extending about 160 m into the hills. Budgets are 52,000 grass and 10,000 ferns, with 60% culled by 205 m and the remainder by 320 m. The central tile survey remains separate.

The latest run checked 153 interior and 212 exterior sections with zero dry beds, floating edges, exposed ends or uphill steps. Interior terrain error was 0.01 cm and maximum excavation was 3.0818 m. These checks establish sampled geometry. Rendered water visibility still needs direct inspection.

Interior counts held at 303,191 grass and 69,194 ferns. All 428,951 interior water checks were clean. The exterior survey found 52,000 grass, 10,000 ferns, zero wet roots and 8,000 distant trees. The matched aerials show only a modest improvement near the edges. The central clearing and stream bank remain strong.

| Foreground Game View | `_31` FPS | 4G.4 FPS |
|---|---:|---:|
| Wide establishing | 82.90 | 81.00 |
| Rock foliage | 86.10 | 86.13 |
| Stream bank | 73.48 | 72.91 |
| Aerial 60 m | 93.40 | 90.66 |
| Aerial 120 m | 96.58 | 93.90 |
| Moving creek flight | — | 89.38 |

The flight measured 2,631 frames over 29.44 seconds. Mean frame time was 11.19 ms, p95 was 14.38 ms, the 1% low was 54.82 FPS and the worst frame took 44.30 ms. The average cleared the target, with at least one noticeable frame-time spike.

### Phase 4G.4b original objectives

1. **Find where the water disappears.** Review `upstream_end.png`, `downstream_end.png`, `aerial_60m.png`, `aerial_120m.png`, `stream_bank.png` and `wide_establishing.png`. Add matched low oblique and aerial captures at regular intervals along both reaches, crossing both tile seams. Verify camera placement and compare the exported triangles, imported surroundings and rendered ribbon. Isolate Nanite simplification, water material visibility and depth or occlusion with controlled comparisons before changing generation. Inspect `core/surroundings.py` and `export/ue5_{surroundings,water,reference_validation}.py` under `ai_biome_composer/`. Once diagnosed, make both ends read naturally, considering a sheltered spring and a receiving pool. Preserve the interior creek and heightmap.
2. **Fill the exterior selectively.** Trial total exterior budgets of 180,000 grass, 35,000 ferns, 8,000 shrubs and 15,000 small rocks or debris. These are experimental ceilings, not quotas. Extend coverage along banks and into woodland with irregular fern colonies, understory, stone clusters, varied grass and natural gaps. Improve distant soil shading. Reuse project assets, existing biome rules and the rich clip overrides of 0.14 for grass and 0.18 for ferns. Preserve interior density, LOD and WPO settings. Keep the change scoped to rich full builds.
3. **Verify flight continuity.** Retain the existing 28 m/s benchmark and all meaningful gates. Add density measurements by distance from the tile, per-category exterior counts and checks for floating or submerged placements. Inspect a continuous creek flyover video for popping, streaming hitches and hard boundaries. Tune staggered culling, supported fades and foliage grouping based on evidence. Target at least 45 average FPS in every view and flight, investigate p95 above 22.22 ms and track 1% lows and worst frames.
4. **Deliver the implementation and verification steps.** Add focused offline tests, update both status documents and provide exact PowerShell and Unreal Python commands for installation, fresh generation, comparison, diagnostic captures and a cinematic creek render. The user runs tests and Unreal validation and returns the timestamp. Separate measured outcomes from changes still awaiting verification.

### Verify 4G.4

Reuse this workflow for 4G.4b. Compare the fresh run against the promoted `_31` JSON below and use `20261222T194004_702701Z/report.json` for the 4G.4 flight and exterior comparison. Inspect the new metrics directly because the existing baseline diff covers only a subset of measurements.

Run the [offline checks and installation](#offline-checks-and-installation), then restart CodexBuilding. Save pending work and wait for the Asset Registry. In Output Log Python mode run the following lines on a saved level. The build allocates a fresh level name.

```python
import unreal
from pathlib import Path
from ai_biome_composer.export.ue5_reference_biome import run_reference_biome
from ai_biome_composer.export.ue5_reference_validation import run_reference_validation
root = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome" / "validation"
results = []
job = run_reference_biome(environment_mode="full_environment", ground_detail="rich", water=True, on_done=results.append)
```

Wait for completion. Check `print(results[-1]["status"], results[-1].get("error"))`. After success keep the new level open with an unpiloted realtime Lit viewport in the foreground throughout the run.

```python
run = run_reference_validation(profile="walkable_cinematic", baseline=root / "baselines" / "full_environment_reference_clearing_31.json")
print(run)
```

Review `upstream_end.png`, `downstream_end.png`, both aerials and the five original timed views. Check exterior counts, zero wet roots and all stream gates. The new `creek_flight` moves at 28 m/s across both boundaries and logs viewport cadence, p95 frame time, 1% low FPS and worst frame. Require at least 45 average FPS per view and flight. Investigate p95 above 22.22 ms and visible popping. There is no matching moving measurement in the original baseline. Keep the new run separate.

### Working tree map

| Files under `ai_biome_composer/export/` | Responsibility |
|---|---|
| `ue5_environment.py`, `ue5_native_pack.py`, `ue5_import.py` | Mode defaults, carved terrain export, surroundings and required mesh import |
| `ue5_reference_biome.py` | Fresh-level orchestration, border-mask fix, recipe, cover tint, component LOD and WPO |
| `ue5_pcg_scatter.py` | Rich density, staggered culling and visibility settings in the PCG graph |
| `ue5_reference_validation.py`, `ue5_validation_report.py` | Asynchronous captures, diagnostic restoration, component audit, performance gates and baseline compatibility |

Tests are in `tests/test_reference_biome.py`, `tests/test_reference_validation.py` and `tests/test_spatial_ecology.py`. See [offline results and commands](#offline-checks-and-installation) and [project status](PROJECT_STATUS.md). No Studio UI or C++ bridge changes.

### Protected reference

Use `reference_clearing_22` for isolated references and `reference_clearing_31` for rich full environments. Read [AGENTS.md](../AGENTS.md) first. Preserve the promoted levels, locked masters and all promoted JSON files. Use fresh slugs and output directories for experiments.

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

Previously the surrounding mesh overtopped the upstream (+0.56 m) and downstream (+1.76 m) ribbon tips. Phase 4G.3 extends the creek seamlessly into the surroundings in `full_environment` while preserving the inner 250 m tile, inner `creek_path`, `water_z_samples_cm`, and measured maximum excavation of `3.0818 m` byte-for-byte.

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
& $python build_unreal_plugin.py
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

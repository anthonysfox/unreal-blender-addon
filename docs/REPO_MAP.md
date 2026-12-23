# Repository Map — AI Biome Composer

Source-verified map of the repository (excluding `.git/`, `__pycache__/`, `dist/`, and binary assets).

---

## 1. Directory Layout

```
.
├── AGENTS.md                          # Fast onboarding entry point (<150 lines)
├── build_unreal_plugin.py             # Packages & installs Unreal plugin (dist/unreal/)
├── build_zip.py                       # Packages legacy Blender 5.0 extension zip
├── README.md                          # User-facing overview
├── unreal/AIBiomeComposer/            # Unreal Engine 5.9 plugin template
│   ├── AIBiomeComposer.uplugin        # Plugin descriptor (UE 5.9.0, Win64, Python-first)
│   ├── Content/Python/init_unreal.py  # UE Editor startup hook -> ue5_studio_ui.startup()
│   └── Source/AIBiomeComposerBridge/  # Opt-in C++ PCG/PVE parameter bridge
│       ├── AIBiomeComposerBridge.Build.cs
│       ├── Public/PVEParameterBridge.h
│       └── Private/PVEParameterBridge.cpp
├── tools/                             # Standalone CLI & bridge utilities
│   ├── unreal_mcp_bridge.py           # Stdio-to-HTTP MCP bridge for UE 5.9
│   └── make_water_waves.py            # Tileable wave normal PNG generator
├── ai_biome_composer/
│   ├── core/                          # Pure-Python domain logic (zero unreal/bpy imports)
│   ├── export/                        # UE5 runtime/editor builders & Studio UI/Controller
│   ├── blender/                       # Legacy Blender 5.0 GN/shader/camera adapters
│   ├── __init__.py, operators.py, ui.py, blender_manifest.toml  # Blender extension entry
├── tests/                             # Pure-Python unittest suite
└── docs/                              # Architecture, workflows, plans, research specs
    ├── ARCHITECTURE.md, REPO_MAP.md, TOOL_REFERENCE.md, PROJECT_STATUS.md, WORKFLOWS.md
    ├── HANDOFF.md
    └── research/                      # Verified API dumps & ecological/cinematography specs
```

---

## 2. Unreal Plugin Entry & C++ Bridge

| Path | Role & Key Symbols |
|---|---|
| `unreal/AIBiomeComposer/AIBiomeComposer.uplugin` | Plugin manifest (`VersionName: "0.1.0"`, `EngineVersion: "5.9.0"`, `Win64`, `numpy==2.5.5`). `"Modules"` intentionally omitted by default. |
| `unreal/AIBiomeComposer/Content/Python/init_unreal.py` | Editor boot hook; skips `is_unattended()`, loads `ue5_studio_ui.py` as `aibiome_studio_ui`, calls `startup()`. |
| `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/Public/PVEParameterBridge.h` & `Private/PVEParameterBridge.cpp` | `UPVEParameterBridge` (`UBlueprintFunctionLibrary`): `SetGraphScalarParam`, `SetGraphIntParam`, `SetGraphBoolParam`, `SetGraphSoftObjectParam` mutating `UPCGGraph::GetUserParametersStruct()` `FInstancedPropertyBag`. |
| `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/AIBiomeComposerBridge.Build.cs` | UBT module rules (`Core`, `CoreUObject`, `Engine`, `PCG`, `StructUtils`). |
| `build_unreal_plugin.py` | `build()`, `install(project_dir)`, `main()`. Copies `core/` (including `.json`) + `export/` (excluding `BLENDER_ONLY = {"ue5_exporter.py", "ue5_bridge_worker.py"}`). |

---

## 3. UE5 Export & Studio Modules (`ai_biome_composer/export/`)

Modules marked `[UE-SPLIT]` follow the `# ---- Unreal side ----` pure-Python / `unreal` split.

| File | Lines | Split | Responsibility & Key Symbols |
|---|---:|---|---|
| `ue5_studio_ui.py` | 1898 | `[UE-SPLIT]` | Dockable EUW tab (`Tools -> AI Biome Composer`). `StudioUI` (`_import_new` and `_plant_new` delegate to `ue5_build_pipeline`), `StudioVerifier`, `build_layout`, `summarize_gaps`, `interpret_install`, `median_timings`, `STUDIO_UI_VERSION`. |
| `ue5_studio_controller.py` | 2120 | `[UE-SPLIT]` | Backend session orchestrator. `ToolsetAsyncRunner`, `StudioSession` (`scan_level`, `find_missing`, `add_listings`, `auto_discover_and_scatter`, `bake_pve_trees`, `prepare_scatter`, `rescatter`, `watch_scatter`, `generate_pack_async`, `make_flyover`, `get_pending_build_state`), `STUDIO_VERSION`. |
| `ue5_build_pipeline.py` | 485 | `[UE-SPLIT]` | Unified unattended 10-stage linear build coordinator (P1). `PIPELINE_STAGES`, `BuildPipeline` (`run`, `run_sync`, `cancel_active`), `run_build_pipeline`, `build_pipeline_result`, `default_validate_hook`, `default_preview_hook`, `start_pack_generation`, `prepare_scatter_async`, `watch_scatter_async`, `run_auto_discover_and_scatter`, `import_biome_pack`, `plant_biome_scatter`. |
| `ue5_reference_biome.py` | — | `[UE-SPLIT]` | P2 Pass 1. `run_reference_biome` uses P1 stage overrides for a 250 m single tile. `select_assets` filters the local /Game registry palette. `reference_cameras` defines five recipe views. Offline recheck and UE verification pending. |
| `ue5_pcg_scatter.py` | 1367 | `[UE-SPLIT]` | PCG graph & volume builder (`SCATTER_BUILD_VERSION = "21"`). `MACRO_SLOTS`, `MICRO_SLOTS`, `PARTITIONED_HALF_EXTENT_CM`, `split_macro_micro_slots`, `is_partitioned_extent`, `is_micro_slot`, `GROUND_DETAIL_DEFAULT_RADIUS_CM`, `MICRO_DEFAULT_CULL_DISTANCE`. |
| `ue5_fab_wirer.py` | 459 | `[UE-SPLIT]` | Wires project/Fab textures & meshes into Landscape + PCG. `build_fab_wire_plan`, `wire_surfaces`, `wire_scatter` (1 km+ Macro/Micro split), `apply_fab_scene`. |
| `ue5_fab_pipeline.py` | 537 | `[UE-SPLIT]` | 10-biome Fab BOM gap checker & Megascans-first download/resume state machine. `required_bom_slots`, `check_bom_gaps`, `build_search_sellers_request`, `build_my_library_request`, `build_megascans_search_request`, `build_install_request`, `PENDING_STATE_FILENAME`. |
| `ue5_asset_catalog.py` | 331 | `[UE-SPLIT]` | Unified `asset_catalog.json` (schema v2) manager. `classify_asset_slot`, `upsert_catalog_entry`, `register_pve_assets`, `migrate_legacy_index`, `reindex_project_catalog`. |
| `ue5_biome_assets.py` | 706 | Pure Py | Pure-Python heuristic matcher for project meshes/ground textures (`pick_meshes`, `pick_surfaces`, `dress_scene`, `find_gaps`). |
| `ue5_pve_trees.py` | 821 | `[UE-SPLIT]` | UE 5.9 PVE / Megaplants parametric tree factory. `build_parametric_tree_plan`, `plan_pve_tree_bakes`, `apply_pve_user_parameters`, `start_pve_export_async`, `inspect_export_result`, `EXPORT_TIMEOUT_SECONDS`. |
| `ue5_landscape_material.py` | 1102 | `[UE-SPLIT]` | Master landscape material + active MIC builder (`MATERIAL_BUILD_VERSION`, `SEASON_MPC_PATH`, `biome_layer_tints`, `shoreline_wetness_for`, `mask_projection_params`). |
| `ue5_import.py` | 565 | `[UE-SPLIT]` | One-click Landscape pack importer (`load_layout`, `build_import_plan`, `run`, `main`). |
| `ue5_world_partition.py` | 200 | `[UE-SPLIT]` | 1 km+ open-world World Partition & runtime PCG setup (`normalize_world_size`, `plan_world_partition`, `create_world_partition_level`, `configure_runtime_pcg`, `enable_editor_viewport_generation_source`). |
| `ue5_native_pack.py` | 283 | Pure Py | Blender-free UE5 Landscape & Mask Pack generator (`export_native_ue5_pack`, `main`). |
| `ue5_format.py` | 485 | Pure Py | PNG 16/8-bit codec, Epic Landscape scale math, Blender<->UE5 coordinate conversion (`compute_ue5_landscape_settings`, `encode_heightmap_uint16`, `encode_mask_uint8`). |
| `ue5_flyover.py` | 977 | `[UE-SPLIT]` | Sequencer flyovers (`resolve_lens_preset`, `validate_flight_clearance`, `build_rail_rig_data`, `spawn_camera_corridor_exclusion`, `build_sequence`, `play`, `render_cvar_map`). |
| `ue5_lighting.py` | 358 | `[UE-SPLIT]` | Physically Based Lighting presets & exposure lock (`resolve_pbl_preset`, `compute_cross_light_yaw`, `ev100_from_lux`, `lighting_plan`, `apply_scene_lighting`). |
| `ue5_season_engine.py` | 293 | `[UE-SPLIT]` | Biome-gated Season Engine (`build_season_plan`, `ensure_season_mpc`, `apply_season_mpc`, `apply_global_foliage_season`, `apply_season`). |
| `ue5_sky.py` | 440 | `[UE-SPLIT]` | Ultra Dynamic Sky (UDS) adapter (`sky_settings`, `weather_settings`, `install_actors`, `apply`, `weather_for_flight`). |
| `ue5_surroundings.py` | 821 | `[UE-SPLIT]` | 8 km distant terrain mesh + distant tree groves (`read_pack`, `build_mesh`, `spawn`, `match_ground`, `plant_trees`). |
| `ue5_water.py` | 261 | `[UE-SPLIT]` | Single Layer Water shader & plane builder (`build_material`, `material_for`). |
| `ue5_rock_placement.py` | 308 | `[UE-SPLIT]` | Multi-point terrain-conforming rock seating (`HeightField`, `seat`, `floating_cm`, `place`, `bake`). |
| `ue5_rock_material.py` | 215 | UE | Ground-blended rock material (`ensure_material`, `ground_rocks`). |
| `ue5_plant_looks.py` | 324 | `[UE-SPLIT]` | Per-biome foliage & bark recoloring (`edits`, `plant_settings`, `build_looks`). |
| `ue5_nanite_foliage.py` | 124 | `[UE-SPLIT]` | Frame-spread Nanite foliage copy planner (`plan_nanite_copies`, `ensure_nanite_copy`). |
| `ue5_walk.py` | 291 | `[UE-SPLIT]` | Walkable level setup across hero tile + 8 km surroundings (`pick_spawn_point`, `enable_level_collision`, `setup_walkable_biome`). |
| `ue5_quality.py` | 134 | `[UE-SPLIT]` | `walk` vs `cinematic` CVar profiles (`normalize_mode`, `cvar_map`, `apply_quality_mode`). |
| `ue5_fx.py` | 133 | `[UE-SPLIT]` | Biome-aware ambient FX (`fx_profile`, `ensure_ambient_fx`). |
| `ue5_critique.py` | 162 | `[UE-SPLIT]` | Vision-guided Critique & Refine loop (`build_critique_prompt`, `parse_critique_adjustments`, `capture_and_critique`). |
| `ue5_exporter.py` | 431 | Blender | Blender-only pack exporter (excluded from UE plugin build). |
| `ue5_bridge_worker.py` | 182 | Blender | Headless Blender CLI worker (excluded from UE plugin build). |

---

## 4. Pure-Python Core Modules (`ai_biome_composer/core/`)

| File | Responsibility & Key Symbols |
|---|---|
| `schema.py` | `BiomeSpec`, `TerrainSpec`, `PropLayerSpec`, `AtmosphereSpec`, `CompositionSpec`, `SurfaceStorySpec`, JSON schema generators (`get_biome_response_schema`, `to_standard_json_schema`, `validate_schema_parity`). |
| `growth_recipes.json` | Reusable growth rules (`meadow_drifts`, `fern_understory`, `leaf_litter`, `forest_edge`, `nurse_logs`). Biomes list them under `growth.recipes` in the matrix; `biome_rules.growth_profile` combines them. |
| `biome_rules.py` + `biome_rules_matrix.json` | Single source of truth for 10 biomes (`load_biome_matrix`, `growth_profile`, `match_biome_id`, `biome_element_manifest`, `resolve_season_modifiers`, `is_archetype_forbidden`, `slope_deg_to_normal_z_range`). |
| `spec_validator.py` | Contradiction validator & auto-repair (`validate_and_repair_spec`, `compute_camera_relative_sun_azimuth`, `compute_sun_direction`, `compute_wind_lean_axis`). |
| `terrain_heightfield.py` + `erosion_solver.py` + `noise.py` | Pure-NumPy heightfield & mask synthesis (`generate_biome_heightfield`, `solve_terrain_erosion`, `apply_hydraulic_erosion`, `apply_thermal_erosion`, `turned_fbm`). |
| `surroundings.py` | 8 km surrounding terrain generator (`build_surroundings`, `encode_surroundings`, `tree_spots`). |
| `sky.py` | Plain sky dict model (`clean_sky`, `sky_for_biome`, `sky_from_words`, `ask_ai`). |
| `presets.py` | Offline built-in biome presets (`get_builtin_preset`), including `REFERENCE_CLEARING` with `REFERENCE_SEED = 50501`. |
| `ai_client.py` | Vercel AI Gateway REST client (`generate_biome_spec`, `revise_biome_spec`, `critique_and_refine_render`, `generate_atmosphere_spec`). |
| `biome_reference.py` + `biome_reference_db.json` | Calibrated physical-baseline albedo/roughness DB for prompt grounding. |
| `ecology_rules.py`, `tree_skeleton.py`, `camera_scoring.py`, `botanical_textures.py` | Biome-agnostic ecology rules, Space Colonization tree skeletons, 15-ray camera scoring, botanical cutout PNGs. |
| `polyhaven_client.py`, `ambientcg_client.py`, `asset_loader.py`, `reference_fetcher.py` | Optional CC0 texture/model/HDRI/Wikimedia reference downloaders (primarily used by Blender pipeline). |

---

## 5. Tools, Legacy Blender Adapter & Tests

- **Tools (`tools/`):** `tools/unreal_mcp_bridge.py` (`Bridge`, `serve`, `check_local_url`, `clean_message`, `iter_sse_json`), `tools/make_water_waves.py`.
- **Legacy Blender 5.0 Adapter (`ai_biome_composer/blender/`, `operators.py`, `ui.py`, `__init__.py`):** Only inspect if explicitly modifying the Blender extension; excluded from UE5 plugin builds.
- **Tests (`tests/`):** `test_reference_biome.py` covers P2 dimensions, seed, cameras, local asset selection, optional subjects and mocked P1 execution. Other suites include `test_addon.py`, `test_architecture.py`, `test_asset_catalog_and_pve.py`, `test_blender_integration.py`, `test_build_pipeline.py`, `test_fab_pipeline.py`, `test_p0_reliability.py`, `test_pcg_macro_micro.py`, `test_rock_placement.py`, `test_season_engine.py`, `test_sky_and_flyover.py`, `test_ue5_flyover.py`, `test_ue5_lighting.py`, `test_unreal_mcp_bridge.py`, `test_unreal_plugin.py`.
- **Research Docs (`docs/research/`):** `fab_mcp_tools.json` (verified Fab MCP schema), `ue_pve_api_check.json` (verified UE 5.9 PVE Python reflection dump), `nature_and_ecology_laws.md`, `cinematography_and_flyovers.md`.

---

## 6. Which Files to Inspect for Specific Tasks

- **Build and inspect the P2 reference clearing:** `core/presets.py` → `export/ue5_reference_biome.py` → `tests/test_reference_biome.py`. Follow the CodexBuilding instructions in [HANDOFF.md](HANDOFF.md) to run the dedicated Python entry point and inspect the saved recipe.

- **Fix GPU/Lumen overflow or PCG scatter rules:** `export/ue5_pcg_scatter.py` -> `export/ue5_fab_wirer.py` -> `export/ue5_world_partition.py` -> `tests/test_pcg_macro_micro.py`.
- **Add or tune a growth recipe:** `core/growth_recipes.json` -> `growth` entry in `core/biome_rules_matrix.json` -> `tests/test_growth_recipes.py`.
- **Add or tune a biome / season rule:** `core/biome_rules_matrix.json` -> `core/biome_rules.py` -> `export/ue5_season_engine.py` -> `tests/test_season_engine.py`.
- **Change Fab gap detection or Megascans ranking:** `export/ue5_fab_pipeline.py` -> `export/ue5_asset_catalog.py` -> `export/ue5_studio_controller.py` (`find_missing`, `add_listings`) -> `tests/test_fab_pipeline.py`.
- **Debug PVE Megaplants baking or C++ parameter writes:** `export/ue5_pve_trees.py` -> `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/Private/PVEParameterBridge.cpp` -> `tests/test_asset_catalog_and_pve.py`.
- **Adjust lighting, exposure, or UDS weather:** `export/ue5_lighting.py`, `export/ue5_sky.py`, `core/sky.py` -> `tests/test_ue5_lighting.py`, `tests/test_sky_and_flyover.py`.
- **Modify flyover camera paths or Sequencer export:** `export/ue5_flyover.py` -> `tests/test_ue5_flyover.py`.
- **Change external MCP bridge behavior:** `tools/unreal_mcp_bridge.py` -> `tests/test_unreal_mcp_bridge.py`.
- **Update plugin dependencies or packaging:** `unreal/AIBiomeComposer/AIBiomeComposer.uplugin`, `build_unreal_plugin.py` -> `tests/test_unreal_plugin.py`.

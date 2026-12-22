# Project Status — AI Biome Composer

For the current UE 5.9 reference and verification workflow see [HANDOFF.md](HANDOFF.md).

---

## 1. Implemented & Verified in Code

- **Pure-Python Biome & Terrain Core:** 10-biome rules matrix (`ai_biome_composer/core/biome_rules_matrix.json`), `BiomeSpec` schema & validator (`schema.py`, `spec_validator.py`), NumPy heightfield + hydraulic/thermal erosion (`terrain_heightfield.py`, `erosion_solver.py`), 8 km surroundings generator (`surroundings.py`), offline presets (`presets.py`), and Blender-free pack generator (`export/ue5_native_pack.py`).
- **UE5 Studio UI & Controller:** Dockable EUW tab (`ue5_studio_ui.py`), `StudioSession` + non-blocking `ToolsetAsyncRunner` (`ue5_studio_controller.py`), `init_unreal.py` boot hook, and `build_unreal_plugin.py` packager/installer.
- **1 km+ World Partition & Macro/Micro PCG Split (`SCATTER_BUILD_VERSION = "21"`):**
  - Landscapes with `half_extent >= 15000 cm` (`300 m+`, e.g., `Large Valley (1 km)`) automatically split scatter into Macro (`PCG_Scatter`, `GRID256`, `GENERATE_ON_LOAD`) and Micro (`PCG_GroundDetail`, `GRID64`/`GRID128` fallback, `GENERATE_AT_RUNTIME`, `14000 cm` radius, `affect_distance_field_lighting = False`, default cull distance).
  - Skips legacy `440 m` `PCG_ValleyDetail` on 1 km+ landscapes and auto-enables `PCGWorldActor.b_treat_editor_viewport_as_generation_source = True`.
  - `Single Tile` behavior remains unchanged.
- **Materials, Water, Surroundings & Walkability:** Master landscape material with `MPC_BiomeSeason` snow (`ue5_landscape_material.py`), Single Layer Water (`ue5_water.py`), ground-blended & terrain-seated rocks (`ue5_rock_material.py`, `ue5_rock_placement.py`), 8 km surroundings (`ue5_surroundings.py`), walkable pawn/collision (`ue5_walk.py`), and `walk`/`cinematic` quality profiles (`ue5_quality.py`).
- **Season Engine:** Biome-gated seasonal profiles driving `MPC_BiomeSeason` + Global Foliage Actor parameters (`ue5_season_engine.py`).
- **Unified Asset Catalog & Fab Pipeline:** Schema v2 `asset_catalog.json` (`ue5_asset_catalog.py`) and 10-biome Megascans-first gap checker + pause/resume state (`ue5_fab_pipeline.py`), wired into `StudioSession.find_missing()`.
- **PVE Parametric Tree Factory:** Non-blocking Slate post-tick async export state machine (`ue5_pve_trees.py`) targeting verified UE 5.9 `ProceduralVegetationEditorSubsystem` methods.
- **Lighting, Sky & Flyovers:** Physically Based Lighting presets + EV100 lock (`ue5_lighting.py`), Ultra Dynamic Sky adapter (`ue5_sky.py`), ambient FX (`ue5_fx.py`), and clearance-validated `CineCameraRigRail` Sequencer flyovers (`ue5_flyover.py`).
- **External MCP Bridge:** Loopback stdio-to-HTTP bridge with auto-reconnect and SSE support (`tools/unreal_mcp_bridge.py`).

---

## 2. Opt-In / Manual Windows UE 5.9 Setup (Not Enabled by Default)

1. **C++ `AIBiomeComposerBridge` Module:** Source files exist under `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/`, but `"Modules"` is intentionally omitted from `AIBiomeComposer.uplugin` so Python-only installs do not block editor launch. To enable direct `FInstancedPropertyBag` writes for PVE graphs, add the `"Modules"` entry documented in `docs/PLAN.md` / `docs/HANDOFF.md` and compile in Visual Studio on Windows.
2. **PVE Master Template Graphs:** `ue5_pve_trees.py` expects authored master graphs (`PVG_Conifer_Master`, `PVG_Broadleaf_Master`, `PVG_Shrub_Master`) under `/Game/AIBiomeComposer/PVE/Masters/` (or project PVE sample assets) with matching exposed `user_parameters`. Without them, PVE baking gracefully skips and falls back to project/Fab Static Meshes.
3. **Ultra Dynamic Sky (UDS):** Optional Fab asset; `ue5_sky.py` detects whether UDS is installed (`is_installed()`) before driving sky/weather properties.
4. **Vision Critique (`ue5_critique.py`) & AI Prompts (`core/ai_client.py`):** Require `VERCEL_AI_GATEWAY_API_KEY` (or `AI_GATEWAY_API_KEY`) in the environment. Offline presets work with zero API key.

---

## 3. Reference verification status

- CodexBuilding's promoted `reference_clearing_22` passed 38/38 gates against `_14` in `20261222T023326_750918Z`. The isolated woodland stream uses a carved channel, downhill ribbon mesh, Single Layer Water and riparian exclusions. The creek stops at the tile edge. All six Phase 4E MRQ views are present at 1080p and 4K.
- Phase 4F verified 13 built-ins, 12 Studio choices, canonical season imports and rock placement. All 175 targeted tests passed. Full discovery recorded 347 passes, one Blender integration skip (`bpy` unavailable) and zero failures or errors.
- Lake rock wetness remains disabled pending a spatial mask and liquid-type check. Phase 4G.1–4G.2 keeps the isolated comparison separate.
- `run_reference_biome` defaults to `isolated_reference`. Explicit `full_environment` restores the rolling 8 km surroundings, horizon apron and distant tree pass using the same carved tile. Both retain `walkable_cinematic`. Recipes and validation reports carry the mode. Missing required scenery fails the build or validation. Cross-mode comparisons are rejected.
- **Groundcover follow-up.** Original `_24` passed 38 gates with 8,000 distant trees, but lost 62,159 tile instances against `_23` due to the generic border mask. Reference builds now bypass that mask. Full builds default to richer, staggered groundcover. Pass `ground_detail="reference"` for a control. The new coverage gate catches the original loss. See [verification instructions](HANDOFF.md#groundcover-and-flight-visibility). Control `_25` restored all 62,159 missing instances. Rich `_26` passed 39/39 with 358,075 checked instances and 74.25–93.83 FPS in the three timed views, but the wide screenshot still looked sparse.
- **4G.2b (verified in `reference_clearing_29` / `20261222T063324_651664Z`).** Paired WPO/LOD probes in `_27` proved WPO disable distance and LOD 2.8/3.0 did not explain elevated sparsity while costing −9.12 FPS on `stream_bank`. Auditing the Fab foliage assets identified `OpacityMaskClipValue = 0.3333` sub-pixel clipping as the primary cause. Reverting LOD/WPO to `1.65/1.75` and `3000/3500 cm`, adding per-level child MI `OpacityMaskClipValue` overrides (`0.14` grass, `0.18` ferns), tuning `CoverAmount = 0.42`, and replacing square `PCGDifference` tree cutouts with radial feathered distance passed **43/43 gates** at **73.65–98.20 FPS** across all five timed views (`wide_establishing` 83.81, `rock_foliage` 94.22, `stream_bank` 73.65, `aerial_60m` 94.73, `aerial_120m` 98.20) with 303,191 grass, 69,194 ferns, and 0 underwater errors across 428,951 instances.
- **4G.3 Creek continuation (verified in `reference_clearing_31` / `20261222T070213_969031Z`).** `ue5_water.extend_creek_path`, `core/surroundings.carve_creek_into_surroundings`, and `ue5_native_pack.py` extend the creek 220 m upstream and 280 m downstream into a carved surroundings channel with cross-slope bank containment, distant-tree exclusion, and a continuous water ribbon, while preserving the inner 250 m tile and `3.0818 m` excavation limit. Passed **46/46 gates** (`stream_ext_dry_bed=0`, `stream_ext_floating_edges=0`, `stream_ext_uphill_steps=0` across 73 exterior samples; **73.48–96.58 FPS** across all five timed views). Keep `_22` as the isolated reference baseline; `_31` is ready for `full_environment_` baseline promotion, MRQ stills, and flyover verification.

---

## 4. Known Limitations, Technical Debt & Windows-Unverified Assumptions

- **Large monolithic files:** `ue5_studio_controller.py` (2200L), `ue5_studio_ui.py` (1889L), `ue5_pcg_scatter.py` (1367L), and `tests/test_addon.py` (4480L) concentrate many concerns; inspect targeted symbol ranges instead of reading whole files.
- **Dual asset-matching paths:** `ue5_biome_assets.py` (legacy 4-climate pure-Python heuristics) coexists with `ue5_fab_pipeline.py` (10-biome BOM gap pipeline) and `ue5_asset_catalog.py` (schema v2). `StudioSession.find_missing()` is wired to `ue5_fab_pipeline.py`, while mesh/surface dressing still calls helpers in `ue5_biome_assets.py`.
- **Windows UE 5.9 runtime assumptions to verify on live hardware (see `docs/HANDOFF.md`):**
  - Exact UE 5.9 Python property names on `PCGWorldActor` (`b_treat_editor_viewport_as_generation_source`), `PCGComponent` (`generation_radii`, `is_component_partitioned`), and `PCGStaticMeshSpawner` templates (`affect_distance_field_lighting`) — all writes are defensively guarded with `try/except` or fallbacks.
  - Global Foliage Actor class/property names in `ue5_season_engine.py` vary across Megaplants/Fab packs.
  - `CineCameraRigRail` spline/keyframing behavior in `ue5_flyover.py` requires the optional `CineCameraRigs` plugin enabled in UE 5.9.
  - `ProceduralVegetationEditorSubsystem.export_with_settings(...)` end-to-end bake times and Nanite foliage assembly output paths on Windows GPU hardware.

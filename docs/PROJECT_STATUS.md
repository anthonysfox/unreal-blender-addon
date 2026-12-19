# Project Status — AI Biome Composer

Source-verified snapshot of implemented features, opt-in Windows setup, known bugs, technical debt, and pre-existing test suite drift (as of HEAD `856db3d`).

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

## 3. Known Pre-Existing Test Suite Failures & Drift

Running `python3 -m unittest discover -s tests` (240 tests) currently has **5 pre-existing failures/errors** unrelated to recent PCG/pipeline work:

1. `tests/test_addon.py::TestResearchMatrixAndFabBOM::test_biome_rules_matrix_units_and_matching` — Still reads the deleted duplicate `docs/research/biome_rules_matrix.json` instead of the single source of truth `ai_biome_composer/core/biome_rules_matrix.json`.
2. `tests/test_addon.py::TestUE5StudioUI::test_flyover_buttons_follow_the_flight` — Test double `_FakeSession.make_flyover()` does not accept the newer `lens_preset` keyword argument.
3. `tests/test_addon.py::TestUE5StudioUI::test_find_missing_then_remove_one_then_add_and_scatter` — Test double `_FakeSession` is missing `get_pending_build_state`.
4. `tests/test_addon.py::TestUE5WirerAndScatter::test_ue5_lighting_plan_and_cli_flags` — Asserts `sun_pitch_deg == -20.0`, whereas `ue5_lighting.py` now defaults to `-26.0`.
5. `tests/test_unreal_mcp_bridge.py::TestUnrealMcpBridge::test_handshake_calls_and_editor_restart` — Binds a local HTTP test server on `127.0.0.1:0`; fails with `PermissionError` inside restricted sandboxes that disallow local socket binds, passes when loopback sockets are permitted.

---

## 4. Known Limitations, Technical Debt & Windows-Unverified Assumptions

- **Large monolithic files:** `ue5_studio_controller.py` (2200L), `ue5_studio_ui.py` (1889L), `ue5_pcg_scatter.py` (1367L), and `tests/test_addon.py` (4480L) concentrate many concerns; inspect targeted symbol ranges instead of reading whole files.
- **Dual asset-matching paths:** `ue5_biome_assets.py` (legacy 4-climate pure-Python heuristics) coexists with `ue5_fab_pipeline.py` (10-biome BOM gap pipeline) and `ue5_asset_catalog.py` (schema v2). `StudioSession.find_missing()` is wired to `ue5_fab_pipeline.py`, while mesh/surface dressing still calls helpers in `ue5_biome_assets.py`.
- **Windows UE 5.9 runtime assumptions to verify on live hardware (see `docs/HANDOFF.md`):**
  - Exact UE 5.9 Python property names on `PCGWorldActor` (`b_treat_editor_viewport_as_generation_source`), `PCGComponent` (`generation_radii`, `is_component_partitioned`), and `PCGStaticMeshSpawner` templates (`affect_distance_field_lighting`) — all writes are defensively guarded with `try/except` or fallbacks.
  - Global Foliage Actor class/property names in `ue5_season_engine.py` vary across Megaplants/Fab packs.
  - `CineCameraRigRail` spline/keyframing behavior in `ue5_flyover.py` requires the optional `CineCameraRigs` plugin enabled in UE 5.9.
  - `ProceduralVegetationEditorSubsystem.export_with_settings(...)` end-to-end bake times and Nanite foliage assembly output paths on Windows GPU hardware.

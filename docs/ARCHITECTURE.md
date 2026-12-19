# Architecture — AI Biome Composer

This document explains how the AI Biome Composer plugin is structured, how external agents and Unreal Engine 5.9 communicate, how threading/Game Thread safety is enforced, and how the procedural environment pipeline works end to end.

---

## 1. High-Level Layering

The repository shares one Python package (`ai_biome_composer/`) across two runtime targets, with strict boundary isolation:

```
External MCP Client (Codex / Claude Desktop)
        │  stdio JSON-RPC 2.0 (2025-11-25)
        ▼
tools/unreal_mcp_bridge.py  (loopback HTTP -> http://127.0.0.1:8000/mcp)
        │
        ▼
Unreal Engine 5.9 Editor (Win64, Game Thread + Slate UI)
  ├── Content/Python/init_unreal.py  ──► ue5_studio_ui.py (EUW Tab)
  ├── ue5_studio_controller.py (StudioSession, ToolsetAsyncRunner)
  │     ├── In-Editor Toolsets: unreal.ToolsetRegistry.execute_tool(...)
  │     │     ├── FabToolset.FabToolset (search/details/install/sign-in)
  │     │     └── PerfToolset.StatsToolset (GetFrameTimings)
  │     ├── Export & World Builders: ai_biome_composer/export/ue5_*.py
  │     ├── Pure-Python Core: ai_biome_composer/core/*.py (NumPy only)
  │     ├── Optional Background Worker: ue5_native_pack.py (or Blender ue5_bridge_worker.py)
  │     └── Optional C++ Bridge: Source/AIBiomeComposerBridge (UPVEParameterBridge)
  └── Legacy Blender 5.0 Extension (excluded from UE plugin builds):
        ai_biome_composer/__init__.py, operators.py, ui.py, blender/*, export/ue5_exporter.py
```

### Packaging Boundary (`build_unreal_plugin.py`)
`build_unreal_plugin.py` copies `unreal/AIBiomeComposer/` plus `ai_biome_composer/core/` (including `.json` data files) and `ai_biome_composer/export/` into `dist/unreal/AIBiomeComposer/Content/Python/ai_biome_composer/`.
- Writes a minimal `bpy`-free `__init__.py` inside the packaged plugin.
- Excludes `BLENDER_ONLY = {"ue5_exporter.py", "ue5_bridge_worker.py"}`, `ai_biome_composer/blender/`, `operators.py`, `ui.py`, and `__pycache__/`.
- Target descriptor (`unreal/AIBiomeComposer/AIBiomeComposer.uplugin`): UE `5.9.0`, `Win64`, `PythonRequirements: numpy==2.5.5`. Required plugins: `PythonScriptPlugin`, `EditorScriptingUtilities`, `PCG`, `GeometryScripting`. Optional plugins: `Fab`, `ToolsetRegistry`, `PerfToolset`, `ProceduralVegetationEditor`, `CineCameraRigs`.

---

## 2. The Pure-Python vs. Unreal Split (`# ---- Unreal side ----`)

Almost every `ai_biome_composer/export/ue5_*.py` module is split into two sections separated by `# ---- Unreal side ----`:
- **Above the banner:** 100% pure Python (stdlib + optional `numpy`). Holds planning, math, naming, slot classification, JSON schema parsing, coordinate conversions, and request builders. Fully testable via `python3 -m unittest` without Unreal or Blender installed.
- **Below the banner:** Imports `unreal` lazily inside functions and mutates UE5 assets/actors/components on the Editor Game Thread.

Sibling imports inside `export/` frequently use a `_load_sibling(...)` helper (or relative fallback) because `ue5_import.py` and `ue5_studio_ui.py` can be loaded dynamically by path via `importlib.util.spec_from_file_location` inside UE's Python interpreter.

---

## 3. Threading, Async Execution & Editor/Runtime Restrictions

### UE5 Game Thread Rules
- **Never block the Game Thread:** Long polling loops (`while` + `time.sleep()`) freeze the Unreal Editor UI and deadlock async subsystems.
- **Slate Post-Tick State Machines:** All asynchronous UE5 operations register a callback via `unreal.register_slate_post_tick_callback(...)` and unregister it via `unreal.unregister_slate_post_tick_callback(handle)` on completion, error, or timeout:
  1. `ToolsetAsyncRunner.run()` (`ue5_studio_controller.py`) — calls `unreal.ToolsetRegistry.execute_tool(toolset, tool, json.dumps(payload))`, polls `is_complete`, and invokes `on_done(result, error)` on the Game Thread.
  2. `StudioSession._run_background()` (`ue5_studio_controller.py`) — runs heavy CPU/network work (native pack generation, Blender subprocess, AI sky queries) in a daemon `threading.Thread`, pushes `(callback, result, error)` to a thread-safe `queue.Queue`, and drains it on the Game Thread via `_poll_bg_queue`.
  3. `start_pve_export_async()` (`ue5_pve_trees.py`) — triggers `ProceduralVegetationEditorSubsystem.export_with_settings(...)` / `export(...)` and polls `PVEExportAsyncResult.is_complete()` / `get_export_state()` on Slate post-tick with `EXPORT_TIMEOUT_SECONDS = 180.0`.
  4. `StudioSession.watch_scatter()` and Fab download settlement watchers (`ADD_POLL_SECONDS`, `ADD_SETTLE_SECONDS`, `ADD_GIVE_UP_SECONDS`) — poll PCG generation and Asset Registry additions without blocking.

### Editor-Only & Unattended Restrictions
- `unreal/AIBiomeComposer/Content/Python/init_unreal.py` checks `unreal.SystemLibrary.is_unattended()` and exits early during headless builds, cooking, or commandlets.
- All plugin code is **Editor-only** (relies on `EditorAssetLibrary`, `EditorActorSubsystem`, `EditorLevelLibrary`, `PCGEditor`, `LevelSequenceEditorBlueprintLibrary`, `ToolsetRegistry`). It is not packaged for Shipping/runtime game builds.
- The optional C++ module `AIBiomeComposerBridge` (`Source/AIBiomeComposerBridge/`) is **not** listed under `"Modules"` in `AIBiomeComposer.uplugin` by default so Python-only installations do not fail editor launch when Visual Studio hasn't compiled the binary.

---

## 4. Communication Between External Agents and Unreal Engine

### External Stdio-to-HTTP MCP Bridge (`tools/unreal_mcp_bridge.py`)
- External MCP clients (Codex, Claude Desktop) communicate over **stdio** (newline-delimited JSON-RPC 2.0).
- Unreal Editor 5.9 exposes an unauthenticated local HTTP MCP endpoint at `http://127.0.0.1:8000/mcp`.
- `tools/unreal_mcp_bridge.py` (`Bridge` class):
  - Enforces loopback-only URLs (`check_local_url()` allows only `127.0.0.1`, `localhost`, `::1`).
  - Negotiates `PROTOCOL_VERSION = "2025-11-25"` and tracks `Mcp-Session-Id` + `MCP-Protocol-Version` headers.
  - Strips `io.modelcontextprotocol/*` keys from `params._meta` (`clean_message()`), and answers `server/discover` with `-32601` (`METHOD_NOT_FOUND`).
  - Supports both `application/json` and `text/event-stream` (`iter_sse_json()`), with `TIMEOUT_SECONDS = 900.0`.
  - Automatically re-initializes the session on HTTP `404` (`SessionLost` -> `Bridge._reconnect()`), recovering transparently across Unreal Editor restarts.
  - Runs each non-`initialize` request with an `id` in its own daemon thread so cancellation notifications can overtake long-running tool calls, serializing stdout writes with `write_lock`.

### In-Editor Toolsets & AI Gateway
- **In-Editor Toolsets:** `StudioSession` invokes `FabToolset.FabToolset` and `PerfToolset.StatsToolset` directly inside Unreal via `unreal.ToolsetRegistry.execute_tool(...)` through `ToolsetAsyncRunner`.
- **LLM / Vision Critique:** `ai_biome_composer/core/ai_client.py` and `export/ue5_critique.py` call the Vercel AI Gateway REST API (`https://ai-gateway.vercel.sh/v1/chat/completions`, OpenAI-compatible JSON schema responses) using stdlib `urllib.request` with `VERCEL_AI_GATEWAY_API_KEY` (or `AI_GATEWAY_API_KEY`).

---

## 5. Procedural Generation & Environment-Building Pipeline

### Stage A — Biome Spec, Rules & Terrain Pack
1. **Spec & Validation:** `core/schema.py` (`BiomeSpec`) + `core/biome_rules.py` (`core/biome_rules_matrix.json`, 10 biomes with seasonal profiles and forbidden-archetype rules) + `core/spec_validator.py` (`validate_and_repair_spec()`).
2. **Heightfield & Masks:** `core/terrain_heightfield.py` + `core/erosion_solver.py` (NumPy hydraulic droplet + vectorized thermal talus erosion) + `core/surroundings.py` (8 km horizon skirt).
3. **Pack Export:** `export/ue5_native_pack.py` (pure Python + NumPy, no Blender required) or `export/ue5_bridge_worker.py` (optional headless Blender) writes a UE5 Landscape Pack (`heightmap.png` 16-bit grayscale, 8-bit `mask_*.png` layers, `surroundings.bin`, and `layout.json`).

### Stage B — Landscape, World Partition & Materials
4. **Import (`ue5_import.py` & `ue5_world_partition.py`):** Imports the heightmap and masks into a UE5 `Landscape` actor using Epic's exact scale math (`ue5_format.py`). For `Large Valley (1 km)` / `world_size` >= 300 m, `ue5_world_partition.py` plans World Partition levels (`OPEN_WORLD_TEMPLATE`).
5. **Materials & Water:**
   - `ue5_landscape_material.py` (`MATERIAL_BUILD_VERSION`): Builds master landscape material + active `MaterialInstanceConstant`, driving slope/height/mask blending, shoreline wetness, and `MPC_BiomeSeason` Z-up snow.
   - `ue5_water.py`: Single Layer Water shader with tileable wave normal map.
   - `ue5_surroundings.py`: Spawns the 8 km distant terrain static mesh and distant tree groves synced to ground tint and snow.
   - `ue5_rock_material.py` & `ue5_rock_placement.py`: Ground-blended rock shader and multi-point terrain-conforming rock seating.

### Stage C — Asset Discovery, Fab BOM & PVE Tree Factory
6. **Unified Asset Catalog (`ue5_asset_catalog.py`):** Maintains `Saved/AIBiomeComposer/asset_catalog.json` (schema v2), classifying project Static Meshes and textures into ecological slots (`tree`, `conifer`, `shrub`, `grass`, `fern`, `boulder`, `cliff`, `debris`, `surface_*`, etc.).
7. **Fab Gap Pipeline (`ue5_fab_pipeline.py`):** Computes biome BOM gaps (`required_bom_slots`, `check_bom_gaps`), prioritizes Quixel Megascans (`QUIXEL_SELLER_QUERY`), supports third-party fallback, persists pause/resume state (`pending_build.json`), and installs via `FabToolset.FabToolset`.
8. **PVE Parametric Tree Factory (`ue5_pve_trees.py` + optional `UPVEParameterBridge`):** Discovers or configures master PVE graphs (`PVG_Conifer_Master`, `PVG_Broadleaf_Master`, `PVG_Shrub_Master`), maps biome + season parameters (height, branch angle, wind lean, foliage density, winter bare toggle, seed) onto `user_parameters` (using `UPVEParameterBridge` when compiled, or Python fallbacks), and asynchronously bakes Nanite-ready Static Meshes via `ProceduralVegetationEditorSubsystem`.

### Stage D — PCG Ecosystem Scatter (Single Tile vs. 1 km+ Macro/Micro Split)
9. **Scatter (`ue5_pcg_scatter.py` `SCATTER_BUILD_VERSION = "21"` & `ue5_fab_wirer.py`):**
   - **Single Tile (`half_extent < 15000 cm`):** Single `AI_Biome_<slug>_PCG_Scatter` volume + optional `PCG_ValleyDetail`.
   - **1 km+ Worlds (`half_extent >= 15000 cm`, `want_partitioned = True`):**
     - **Macro (`AI_Biome_<slug>_PCG_Scatter`):** Trees, conifers, cliffs, large boulders (`MACRO_SLOTS`). Partitioned with `GRID256` and `GENERATE_ON_LOAD` so silhouettes remain visible across 1 km+ with zero pop-in.
     - **Micro (`AI_Biome_<slug>_PCG_GroundDetail`):** Grass, ferns, shrubs/seedlings, pebbles, small debris (`MICRO_SLOTS`). Partitioned with `GRID64` (falling back to `GRID128`), `GENERATE_AT_RUNTIME`, default radius `14000 cm` (`GROUND_DETAIL_DEFAULT_RADIUS_CM`), `affect_distance_field_lighting = False` (prevents Lumen surface cache atlas overflow), and default cull distance (`MICRO_DEFAULT_CULL_DISTANCE`) to avoid UE5's 16M GPU-Scene instance cap.
     - Skips legacy `440 m` `PCG_ValleyDetail` on 1 km+ landscapes.
     - Enables `PCGWorldActor.b_treat_editor_viewport_as_generation_source = True` (`enable_editor_viewport_generation_source`) so runtime cells populate immediately in the editor viewport.
   - `ue5_nanite_foliage.py` & `ue5_plant_looks.py`: Frame-spread Nanite foliage copies and per-biome foliage/bark recoloring.

### Stage E — Season, Atmosphere, Walkability & Cinematography
10. **Season Engine (`ue5_season_engine.py`):** Updates `MPC_BiomeSeason` (Z-up snow coverage, roughness, wind, foliage tint) and Global Foliage Actor seasonal parameters gated by each biome's `seasonal_profile`.
11. **Lighting, Sky & FX:** `ue5_lighting.py` (Physically Based Lighting presets, EV100 exposure lock, cross-light yaw), `ue5_sky.py` + `core/sky.py` (drives Ultra Dynamic Sky if installed), `ue5_fx.py` (biome-aware Niagara/ambient FX), `ue5_quality.py` (`walk` vs `cinematic` CVar profiles).
12. **Walkability & Flyovers:** `ue5_walk.py` (collision, walkable pawn/gamemode across hero tile + 8 km surroundings) and `ue5_flyover.py` (ground-clearance-validated `CineCameraRigRail` + Level Sequence with lens presets, camera corridor PCG exclusion, and Movie Render Queue CVar map).

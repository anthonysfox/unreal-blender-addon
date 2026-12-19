# AGENTS.md — AI Biome Composer (Unreal Engine 5.9 Plugin)

AI Biome Composer is a Python-first Unreal Engine 5.9 (`Win64`) plugin (with a shared pure-Python core and legacy Blender 5.0 extension adapter) that turns natural-language prompts or offline presets into procedural UE5 landscapes, materials, PCG ecosystems, PVE trees, seasonal states, lighting, walkable terrain, and Sequencer flyovers.

## Token, Test & MCP Discipline

- **Offline-first (P1–P4):** Do not call Unreal MCP tools for pure-Python edits or refactoring.
- **No autonomous test loops:** Make the requested code edits, list the exact `unittest` or `tools/verify_ue5.py` command for the user to run in PowerShell, and stop. Do not run test/fix retry loops unless explicitly asked.
- **Targeted reads only:** Never read whole monolithic files (`ue5_studio_controller.py`, `ue5_studio_ui.py`, `ue5_pcg_scatter.py`, `tests/test_addon.py`); inspect only the specific symbol or line range needed.
- **Direct Unreal MCP calls (when connected):** Tool Search is enabled, but do NOT call `list_toolsets` or `describe_toolsets` to explore. Call `PythonScriptingTools.execute_python` directly (and `ConsoleToolset.LogsToolset.GetLogEntries` only if needed).
- **No raw dumps in chat:** When querying Unreal state, write large outputs to a local file in `Saved/AIBiome/` and return only the file path and a short summary.

**Read this file first, then load only the specific `docs/*.md` file(s) needed for your task.**

## Progressive Disclosure Map

- `docs/ARCHITECTURE.md` — Module layers, pure-Python vs UE5 split, Game Thread / Slate tick async rules, MCP communication, procedural & 1 km+ World Partition PCG architecture.
- `docs/REPO_MAP.md` — Source-verified directory tree, key classes/functions/constants per file, and task-to-file routing table.
- `docs/TOOL_REFERENCE.md` — External `tools/unreal_mcp_bridge.py` (stdio-to-HTTP), `FabToolset.FabToolset` (6 tools), `PerfToolset.StatsToolset`, PVE subsystem API, optional C++ `UPVEParameterBridge`, and MCP call-batching patterns.
- `docs/PROJECT_STATUS.md` — Implemented vs opt-in Windows features, known bugs/limitations, technical debt, and the 5 pre-existing unit-test failures.
- `docs/WORKFLOWS.md` — Build/install commands, targeted & full test commands, headless CLIs, end-to-end UE5 pipelines, and safe agent editing checklist.

## Non-Negotiable Constraints

1. **Windows UE 5.9 target, cross-platform paths:** Never hardcode macOS paths. Use `pathlib.Path`, repo-relative paths, or UE `/Game/...` package paths.
2. **Text files only:** Never create or edit binary Unreal assets (`.uasset`, `.umap`). Edit only `.py`, `.cpp`, `.h`, `.cs`, `.uplugin`, `.json`, `.md`.
3. **Strict `# ---- Unreal side ----` split:** In `ai_biome_composer/export/ue5_*.py`, keep pure-Python planning/math above the banner (importable without `unreal` or `bpy`) and `import unreal` calls below it.
4. **Never block UE5's Game Thread:** Never poll async toolsets, PVE exports, or background jobs with `while` + `time.sleep()`. Use `unreal.register_slate_post_tick_callback(...)` (`ToolsetAsyncRunner`, `_poll_bg_queue`, `start_pve_export_async`) and unregister cleanly on completion, error, or timeout.
5. **Single source of truth for biome rules:** Use `ai_biome_composer/core/biome_rules_matrix.json` (10 biomes). Do not duplicate it into `docs/research/`.
6. **C++ bridge is opt-in:** `unreal/AIBiomeComposer/AIBiomeComposer.uplugin` intentionally omits `"Modules"` so Python-only installs launch without Visual Studio. Do not register `AIBiomeComposerBridge` in `.uplugin` unless explicitly asked.
7. **No external network calls during tests:** All unit tests run offline with mocked HTTP/toolsets.

## Architecture at a Glance

- **Startup:** `unreal/AIBiomeComposer/Content/Python/init_unreal.py` (skips unattended/commandlet runs) dynamically loads `ai_biome_composer/export/ue5_studio_ui.py` and calls `startup()`, registering the dockable EUW tab (`Tools -> AI Biome Composer`).
- **Controller:** `ai_biome_composer/export/ue5_studio_controller.py` (`StudioSession`, `ToolsetAsyncRunner`) orchestrates generation (native pure-Python pack or optional Blender headless worker), import, Fab BOM gap checks/installs, PVE tree baking, PCG scatter, seasons, sky/UDS, lighting, walkability, and flyovers.
- **Pure-Python Core:** `ai_biome_composer/core/` (`schema.py`, `biome_rules.py`, `spec_validator.py`, `terrain_heightfield.py`, `erosion_solver.py`, `surroundings.py`, `sky.py`, `presets.py`, `ai_client.py`) has zero `unreal` or `bpy` imports.
- **External MCP Bridge:** `tools/unreal_mcp_bridge.py` bridges stdio MCP clients to UE 5.9's loopback HTTP MCP server (`http://127.0.0.1:8001/mcp`).
- **In-Editor Toolsets:** `unreal.ToolsetRegistry.execute_tool(...)` invokes `FabToolset.FabToolset` and `PerfToolset.StatsToolset` asynchronously via `ToolsetAsyncRunner`.
- **1 km+ World Partition PCG Split (`SCATTER_BUILD_VERSION = "21"`):** For landscapes with `half_extent >= 15000 cm` (`300 m+`), `ue5_fab_wirer.py` + `ue5_pcg_scatter.py` split scatter into Macro (`PCG_Scatter`, `GRID256`, `GENERATE_ON_LOAD`) and Micro (`PCG_GroundDetail`, `GRID64`/`GRID128`, `GENERATE_AT_RUNTIME`, `affect_distance_field_lighting = False`), skip `PCG_ValleyDetail`, and enable `PCGWorldActor.b_treat_editor_viewport_as_generation_source = True`. `Single Tile` behavior is unchanged.

## Task-to-File Fast Routing

| Task                                                  | Primary Files to Inspect                                                                                                                |
| ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| Studio UI / EUW layout / buttons / sliders            | `ai_biome_composer/export/ue5_studio_ui.py`                                                                                             |
| Session orchestration / async jobs / Fab pause-resume | `ai_biome_composer/export/ue5_studio_controller.py`                                                                                     |
| Biome schema / 10-biome matrix / validation           | `ai_biome_composer/core/schema.py`, `core/biome_rules.py`, `core/biome_rules_matrix.json`, `core/spec_validator.py`                     |
| Terrain heightfield / hydraulic & thermal erosion     | `ai_biome_composer/core/terrain_heightfield.py`, `core/erosion_solver.py`, `export/ue5_native_pack.py`                                  |
| Landscape import / World Partition / 1 km+ worlds     | `ai_biome_composer/export/ue5_import.py`, `export/ue5_world_partition.py`, `export/ue5_format.py`                                       |
| PCG scatter / Macro-Micro split / Lumen & GPU caps    | `ai_biome_composer/export/ue5_pcg_scatter.py`, `export/ue5_fab_wirer.py`                                                                |
| Landscape & rock materials / water / plant looks      | `ai_biome_composer/export/ue5_landscape_material.py`, `export/ue5_rock_material.py`, `export/ue5_water.py`, `export/ue5_plant_looks.py` |
| Fab MCP BOM gap check / Megascans search & install    | `ai_biome_composer/export/ue5_fab_pipeline.py`, `export/ue5_asset_catalog.py`, `export/ue5_biome_assets.py`                             |
| PVE Megaplants parametric trees & C++ param bridge    | `ai_biome_composer/export/ue5_pve_trees.py`, `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/`                                     |
| Seasons / snow MPC / Global Foliage Actor             | `ai_biome_composer/export/ue5_season_engine.py`, `core/biome_rules.py`                                                                  |
| Lighting (PBL) / Ultra Dynamic Sky / ambient FX       | `ai_biome_composer/export/ue5_lighting.py`, `export/ue5_sky.py`, `core/sky.py`, `export/ue5_fx.py`                                      |
| Flyovers / Sequencer / CineCameraRigRail              | `ai_biome_composer/export/ue5_flyover.py`                                                                                               |
| Walkable hero + 8 km surroundings / quality modes     | `ai_biome_composer/export/ue5_walk.py`, `export/ue5_surroundings.py`, `core/surroundings.py`, `export/ue5_quality.py`                   |
| External MCP stdio-to-HTTP bridge                     | `tools/unreal_mcp_bridge.py`                                                                                                            |
| Plugin packaging & installation                       | `build_unreal_plugin.py`, `unreal/AIBiomeComposer/AIBiomeComposer.uplugin`                                                              |

## Quick Commands

```bash
# Run targeted fast tests (recommended for focused changes)
python3 -m unittest tests/test_pcg_macro_micro.py tests/test_fab_pipeline.py tests/test_asset_catalog_and_pve.py tests/test_season_engine.py tests/test_ue5_flyover.py tests/test_ue5_lighting.py tests/test_unreal_plugin.py

# Run full pure-Python test suite (note: 5 known pre-existing failures; see docs/PROJECT_STATUS.md)
python3 -m unittest discover -s tests

# Package Unreal plugin -> dist/unreal/AIBiomeComposer + .zip
python3 build_unreal_plugin.py

# Package and install directly into a Windows UE 5.9 project
python build_unreal_plugin.py --install "C:/Path/To/UEProject"
```

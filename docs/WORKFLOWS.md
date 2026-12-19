# Workflows — Build, Test, Run & Safe Editing

Concrete commands and procedures for developing, testing, packaging, and operating AI Biome Composer.

---

## 1. Testing Procedures

All pure-Python and mocked UE5 tests run offline on macOS, Linux, or Windows using Python 3.10+ (`unittest`, zero Blender or Unreal installation required).

### Fast Targeted Tests (Recommended During Iteration)
```bash
# 1 km+ Macro/Micro PCG split, Lumen guard, World Partition
python3 -m unittest tests/test_pcg_macro_micro.py -v

# 10-biome Fab BOM gap checker, Megascans ranking, pause/resume
python3 -m unittest tests/test_fab_pipeline.py -v

# Unified asset_catalog.json v2 + PVE parametric tree factory
python3 -m unittest tests/test_asset_catalog_and_pve.py -v

# Biome-gated Season Engine + MPC_BiomeSeason
python3 -m unittest tests/test_season_engine.py -v

# Flyover rail/clearance/lens presets & PBL lighting
python3 -m unittest tests/test_ue5_flyover.py tests/test_ue5_lighting.py -v

# Plugin packaging & architecture boundaries
python3 -m unittest tests/test_unreal_plugin.py tests/test_architecture.py -v
```

### Full Pure-Python Suite
```bash
python3 -m unittest discover -s tests
```
*(Expect 5 known pre-existing failures/drift documented in `docs/PROJECT_STATUS.md`; verify your changes introduce zero new failures.)*

### Syntax Check Across All Python Files
```bash
python3 -m compileall -q ai_biome_composer tools build_unreal_plugin.py
```

---

## 2. Building & Installing the Unreal Engine 5.9 Plugin

```bash
# Build plugin folder + distributable zip into dist/unreal/
python3 build_unreal_plugin.py
# Outputs:
#   dist/unreal/AIBiomeComposer/
#   dist/unreal/AIBiomeComposer-0.1.0.zip

# Build and install directly into a UE 5.9 project (replaces Plugins/AIBiomeComposer)
python build_unreal_plugin.py --install "C:/Path/To/YourUEProject"
```

What `build_unreal_plugin.py` packages:
- Copies `unreal/AIBiomeComposer/` (`.uplugin`, `Content/Python/init_unreal.py`, `Source/AIBiomeComposerBridge/`).
- Copies `ai_biome_composer/core/` (including `biome_rules_matrix.json` and `biome_reference_db.json`) and `ai_biome_composer/export/` into `Content/Python/ai_biome_composer/`.
- Writes a `bpy`-free `__init__.py` and excludes `ue5_exporter.py`, `ue5_bridge_worker.py`, `blender/`, and `__pycache__/`.

### Optional: Enabling the C++ `AIBiomeComposerBridge` Module on Windows
1. Add the `"Modules"` entry for `AIBiomeComposerBridge` (`"Type": "Editor"`, `"LoadingPhase": "Default"`) to `AIBiomeComposer.uplugin` inside the installed Windows UE project.
2. Right-click the `.uproject` -> **Generate Visual Studio project files**, then build **Development Editor | Win64**.
3. Do **not** commit `"Modules"` back into the repo's default `.uplugin` unless explicitly requested.

---

## 3. Headless Pack Generation & External MCP Bridge

### Generate a UE5 Landscape Pack Without Blender (Pure Python + NumPy)
```bash
python3 -m ai_biome_composer.export.ue5_native_pack --preset alpine_meadow --out ./tmp_pack
```

### Run the External Stdio-to-HTTP MCP Bridge
```bash
# Connects stdio MCP client to UE 5.9's local HTTP MCP server (default http://127.0.0.1:8000/mcp)
python3 tools/unreal_mcp_bridge.py
```

---

## 4. End-to-End In-Editor Studio Workflow (UE 5.9)

1. **Open Tab:** Launch UE 5.9 -> `init_unreal.py` registers **Tools -> AI Biome Composer** (`StudioUI`).
2. **Generate or Load Biome:** User enters a prompt or selects a preset + world size (`Single Tile` vs `Large Valley (1 km)`) + season. `StudioSession` runs `ue5_native_pack.py` on a background thread and marshals import onto the Game Thread via `_poll_bg_queue`.
3. **Import & Dress:** `ue5_import.py` builds the Landscape (or World Partition level via `ue5_world_partition.py`), master landscape material + snow MPC (`ue5_landscape_material.py`), water (`ue5_water.py`), and 8 km surroundings (`ue5_surroundings.py`).
4. **Asset Audit & Fab Pause/Resume:** `StudioSession.find_missing()` checks `asset_catalog.json` against the 10-biome BOM (`ue5_fab_pipeline.py`), searches `FabToolset.FabToolset` (library first, then Megascans, then third-party fallback), saves `pending_build.json`, and installs user-approved listings via `InstallFabListing`.
5. **PVE Tree Baking (Optional):** `StudioSession.bake_pve_trees()` configures master PVE graphs and runs non-blocking async exports (`ue5_pve_trees.py`), registering output meshes in `asset_catalog.json`.
6. **PCG Scatter:** `ue5_fab_wirer.wire_scatter()` wires Static Meshes into `PCG_Scatter` (plus `PCG_GroundDetail` runtime volume on 1 km+ landscapes) with Lumen/GPU-Scene safeguards.
7. **Season, Lighting, Walk & Flyover:** Apply season (`ue5_season_engine.py`), PBL lighting / UDS (`ue5_lighting.py`, `ue5_sky.py`), walkable collision (`ue5_walk.py`), and Sequencer flyovers (`ue5_flyover.py`).

---

## 5. Safe Editing Checklist for AI Coding Agents

Before finishing any code change:
1. **Check the `# ---- Unreal side ----` boundary:** No top-level `import unreal` or `import bpy` in pure-Python sections.
2. **Check Game Thread safety:** Zero `time.sleep()` loops on UE's Game Thread; use `register_slate_post_tick_callback` with guaranteed unregister.
3. **Check Windows compatibility:** Use `pathlib.Path` / relative paths; zero hardcoded `/Users/...` or OS-specific separators.
4. **Check `SCATTER_BUILD_VERSION` / `MATERIAL_BUILD_VERSION`:** Bump the version constant whenever changing generated PCG graph topology or master material node graphs so existing UE projects rebuild stale assets automatically.
5. **Check packaging impact:** If you add a new subpackage or non-`.py` data file under `ai_biome_composer/core/` or `export/`, verify `build_unreal_plugin.py` copies it and `tests/test_unreal_plugin.py` passes.
6. **Run targeted unit tests** and confirm `git status -s` contains only intended text-file changes.

# AI Biome Composer — UE5 Photorealism & Pipeline Upgrade Plan

> **Status:** Stages 1–4 Core Plugin Code Implemented (unit tests & `docs/HANDOFF.md` deferred to next pass).  
> **Target Runtime:** Windows 64-bit (`Win64`) + Unreal Engine 5.9 (`5.9.0`).  
> **Portability & Safety Rules:** All code uses `pathlib`, relative repo paths, or Unreal project config keys (never hardcoded macOS paths). Only text source files (`.py`, `.cpp`, `.h`, `.cs`, `.uplugin`, `.json`, `.md`) are edited; binary Unreal assets (`.uasset`, `.umap`) are created/edited exclusively inside UE5 on Windows.
> **Approved Adjustments Applied:** (1) `AIBiomeComposerBridge` is NOT registered under `"Modules"` in `AIBiomeComposer.uplugin` by default (see opt-in snippet in Section 4); (2) PVE async export uses non-blocking `unreal.register_slate_post_tick_callback(...)` instead of `while`/`time.sleep`; (3) `FoliagePalette` is generic `UObject` / `FSoftObjectPath` (not hardcoded to `UMaterialInterface`); (4) `ai_biome_composer/core/biome_rules_matrix.json` is the single source of truth (no duplication into `docs/research/`).

---

## 1. Audit Summary & Mismatches Found

Cross-checking `docs/research/` against `ai_biome_composer/` and `unreal/AIBiomeComposer/` surfaced six concrete mismatches that this plan resolves:

| # | Area | `docs/research/` Requirement | Current Codebase State | Resolution in Plan |
|---|---|---|---|---|
| 1 | **Asset Catalog Schema** | Persistent `asset_catalog.json` tracking indexed project assets, PVE exports, and Fab downloads across biome BOM slots. | Zero references to `asset_catalog.json` exist. `ue5_studio_controller.py` walks `AssetRegistry` live (`_classify_project`) and has an unwired `project_asset_index.json` helper (`schema_version: 1`). | Standardize `<Project>/Saved/AIBiome/asset_catalog.json` (`schema_version: 2`, with read fallback to `project_asset_index.json`), unified across AssetRegistry scan, PVE export registration, and Fab re-indexing. |
| 2 | **Season Modifier & Biome Gating** | Explicit `season` (`spring` \| `summer` \| `autumn` \| `winter`) gated by biome class (4-season deciduous/boreal vs. wet/dry tropical vs. subtle arid), driving Global Foliage Actor & Z-up snow MPC. | `BiomeSpec` (`core/schema.py`) and `biome_rules_matrix.json` have no `season` field. `ue5_biome_assets.py` infers `"autumn" \| "dry" \| None` via regex and collapses 10 biomes into 4 climates. `ue5_landscape_material.py` uses per-MI scalars (`Snow`, `Wetness`, `Dust`, `SnowFloor`), not a shared Z-up snow MPC. | Add `season` to `BiomeSpec`, `biome_rules_matrix.json` (synced between `docs/research/` and `core/`), `spec_validator.py`, and `ai_client.py`. Drive Global Foliage Actor + `MPC_AIBiome_SeasonSnow` (while keeping per-MI scalars synced for backwards compatibility). |
| 3 | **PVE Parametric Tree Factory & API Gap** | Drive 3 master PVE graphs (`PVG_Conifer_Master`, `PVG_Broadleaf_Master`, `PVG_Shrub_Master`) via exposed `user_parameters` (growth/shape, winter bare toggle, seed loops, `BarkMaterial`, `FoliagePalette`), auto-register `created_assets`, and fall back on `Failed`/`Skipped`. | `ue5_pve_trees.py` only discovers existing `pve_*` assets and bakes with defaults. It does not drive master templates, mutate `user_parameters`, inspect `PVEExportedNode.status`, support `SKELETAL_MESH`, or register into `asset_catalog.json`. **API nuance from `ue_pve_api_check.json`:** `ProceduralVegetationEditorSubsystem` DOES expose headless export (`execute_graph`, `export`, `export_with_settings`, `get_export_settings`, `PVEExportResult`/`PVEExportedNode`), **but** typed `user_parameters` (`FInstancedPropertyBag`) setters are NOT listed on `ProceduralVegetationGraph` or the subsystem. | Implement master-graph parametric factory in `ue5_pve_trees.py` using verified `ue_pve_api_check.json` symbols; attempt PCG graph parameter / node-settings mutation in Python first, and include a minimal optional C++ `UBlueprintFunctionLibrary` (`UPVEParameterBridge`) to mutate `FInstancedPropertyBag` `user_parameters` (including `SoftObjectPath` for `BarkMaterial` / `FoliagePalette`) if UE 5.9 Python cannot. |
| 4 | **Fab MCP BOM & Download/Resume** | Megascans-first BOM gap checker using `SearchFabSellers` → `SearchFabMyLibrary` → `SearchFabListings` → `GetFabListingDetails` → `InstallFabListing`, with pending state + clickable `fabUrl` pause for paid/unclaimed/search-only items and a single **Re-index & Resume** flow. | `ue5_biome_assets.py` has `build_biome_bom()` / `build_bom_fab_queries()`, **but** `StudioSession.find_missing()` still calls the legacy 4-climate `find_gaps()` / `gap_searches()` / `rank_listings()` (hardcoding `TRUSTED_SELLERS = {"Quixel Megascans", "Project Nature"}`), only supports `bFreeOnly=True`, has no `pending_build_state.json`, and no Re-index & Resume entry point. | Replace `StudioSession.find_missing()` with the 10-biome Megascans-first BOM pipeline (`asset_catalog.json` + `fab_mcp_tools.json`), add `pending_build_state.json` persistence, and expose a single `reindex_and_resume()` + Studio UI button. |
| 5 | **Flyover Camera, Speed & Clearance** | `ACineCameraRigRail` + `LookAtTarget`, 4 trajectory archetypes, 4 altitude speed bands (`150–400 cm` → `80–250 cm/s` up to `>10,000 cm` → `2,000–4,500 cm/s`) + telephoto damping (`35 / focal_mm`), 4 full-frame lens presets (`36.0 x 20.25 mm`), focus bound to `LookAtTarget` (`>= 500 cm`), and 3 clearance checks (terrain, `150 cm` sphere sweep + `250–500 cm` foreground ray, `±HFOV/2` horizon frustum). | `ue5_flyover.py` uses a single linear speed formula clamped `[400, 4200]` and `flyover()` hardcodes `VALLEY_CM_PER_S = 1500.0`. `LENS_PRESETS` names/values diverge (`establishing`/`ultra_wide`/`natural`/`telephoto`), `focus_distance_cm` is hardcoded to `6500.0`, `validate_flight_clearance()` only checks terrain + single center ray, and `StudioSession.make_flyover()` never calls clearance validation or enforces cross-light yaw. | Align `ue5_flyover.py` to all 4 archetypes, 4 altitude bands, telephoto damping, 4 canonical lens presets, dynamic `LookAtTarget` focus (`>= 500 cm`), 3-layer clearance check with PCG camera-corridor spline exclusion, and wire into `StudioSession.make_flyover()`. |
| 6 | **PBL Lighting Presets & `.uplugin` Deps** | 5 canonical PBL presets (`golden_hour_crosslit`, `crisp_morning`, `clear_midday`, `overcast_moody`, `blue_hour_twilight`) with exact Lux/pitch/Kelvin/source angle/fog/volumetric/EV100 values and `60°–120°` cross-lighting yaw. | `ue5_lighting.py` uses different preset names/values, clamps `sun_elevation_deg` to `[8.0, 38.0]` (breaking `clear_midday` `-50°..-60°` and `blue_hour_twilight` `-2°..2°`), and forces `volumetric_fog=True` even on `clear_midday`. `AIBiomeComposer.uplugin` does not declare optional dependencies on `ProceduralVegetationEditor` or `CineCameraRigs`. | Replace `PBL_PRESETS` with the 5 canonical presets, remove the `[8, 38]` clamp in favor of preset-aware pitch bounds, honor per-preset `volumetric_fog` and `60°–120°` cross-light yaw, and add optional plugin entries in `AIBiomeComposer.uplugin`. |

---

## 2. Detailed Module Designs

### Module 1: Biome & Season Engine
1. **Schema & Matrix (`core/schema.py`, `core/biome_rules_matrix.json`, `docs/research/biome_rules_matrix.json`, `core/biome_rules.py`):**
   - Add `season: str = "summer"` (`"spring" | "summer" | "autumn" | "winter"`) to `BiomeSpec` and `get_biome_response_schema()`, plus prompt instructions in `core/ai_client.py` (`BIOME_SYSTEM_PROMPT`).
   - Extend `biome_rules_matrix.json` (keeping `docs/research/biome_rules_matrix.json` and `ai_biome_composer/core/biome_rules_matrix.json` byte-identical) with a `seasonal_profile` per biome:
     - **`four_season_deciduous`** (`temperate_deciduous_forest`, `temperate_grassland_savanna`, `coastal_cliffs`): spring fresh buds + wet soil, summer lush canopy, autumn warm foliage palette + high leaf-litter debris, winter bare deciduous foliage (`disable_broadleaf_foliage=True`) + Z-up snow (`0.65–0.85`).
     - **`four_season_boreal`** (`temperate_conifer_forest`, `boreal_taiga`, `alpine_tundra`, `volcanic_highlands` upper elevation): conifers retain needles in winter (`disable_broadleaf_foliage=True`, conifers stay active), heavy Z-up snow (`0.80–0.95`), low `SnowSlopeThreshold` (`0.55`), elevated wind.
     - **`wet_dry_tropical`** (`tropical_rainforest`): gates `spring`/`autumn`/`winter` into wet-monsoon vs. dry-season modifiers (no snow, no bare leaf drop; adjusts `Wetness`, fog/mist, and foliage vibrancy).
     - **`mediterranean_wet_dry`** (`mediterranean_chaparral`): dry golden summer (`patch_dryness` high, `Wetness=0.0`, `Dust=0.25`) vs. mild green wet winter (`Snow=0.0`, `Wetness=0.35`, no bare evergreens).
     - **`subtle_arid`** (`arid_desert`): suppresses snow (`Snow=0.0`) and deciduous leaf drop in all seasons; applies subtle seasonal dust/temperature/sun-angle shifts only.
2. **Deterministic Validator (`core/spec_validator.py`):**
   - Add `resolve_season_modifiers(biome_id, season)` returning a deterministic `SeasonRuntimeParams` dict:
     - `effective_season_mode` (`"four_season" | "wet_dry" | "subtle_arid"`)
     - `global_foliage`: `wind_strength`, `wind_noise`, `wind_speed`, `foliage_tint_rgb`, `foliage_desaturation`
     - `snow_mpc`: `SnowAmount`, `SnowSlopeThreshold`, `SnowFloorZ`, `Wetness`, `DustAmount`, `SeasonFoliageTint`
     - `pve_modifiers`: `foliage_density_mult`, `bare_winter_broadleaf` (bool), `palette_variant` (`"spring" | "summer" | "autumn" | "winter"`), `wind_lean_mult`
   - Enforce biome-season gating in `validate_and_repair_spec()` (e.g., clamp `SnowAmount=0.0` on `arid_desert` / `tropical_rainforest` / `mediterranean_chaparral`, force `AUTUMN_LEAF_LITTER` or `SNOW_ICE_SHARDS` groundcover alignment when appropriate without violating `forbidden_archetypes`).
3. **UE5 Runtime Wiring (`export/ue5_season_engine.py`, `export/ue5_landscape_material.py`, `export/ue5_studio_controller.py`):**
   - Create `export/ue5_season_engine.py` (pure planning helpers + Unreal applier):
     - Creates/updates `/Game/AIBiome/MPC_AIBiome_SeasonSnow` (`MaterialParameterCollection`) if missing, setting scalar parameters (`SnowAmount`, `SnowSlopeThreshold`, `SnowFloorZ`, `Wetness`, `DustAmount`, `FoliageDesaturation`) and vector parameter (`SeasonFoliageTint`) via `unreal.MaterialParameterCollection` / `unreal.MaterialLibrary.set_scalar_parameter_value` & `set_vector_parameter_value`.
     - Updates any `GlobalFoliageActor` in the level (`wind_strength`, `wind_noise`, `wind_speed`, plus safe property checks for seasonal tint/snow).
     - Syncs `Snow`, `Wetness`, `Dust`, `SnowFloor` on `MI_<slug>_Landscape` and surroundings/rock MIs so both MPC-driven materials (Megaplants/foliage/rocks) and `M_AIBiome_Ground` stay locked together.
   - Update `ue5_landscape_material.py` (`GROUND_BUILD_VERSION = "3"`) so `weathered()` optionally blends `MPC_AIBiome_SeasonSnow` with local MI overrides (`Max(MI.Snow, MPC.SnowAmount)` and `MPC.SnowSlopeThreshold`).

---

### Module 2: Megaplants / PVE Parametric Tree Factory
All Unreal API calls are grounded strictly in `docs/research/ue_pve_api_check.json` (`UE 5.9.0-61469031`):
- **Verified Subsystem & Export Symbols:** `unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)` → `get_graph`, `create_graph`, `execute_graph`, `get_execution_state`, `get_export_settings`, `export`, `export_with_settings`, `get_export_state`, `get_export_support`, `cancel_export`, `list_assets`, `list_data_assets`, `list_node_types`, `describe_node`, `get_node_schema`.
- **Verified Structs & Enums:** `PVEExportResult` (`nodes`, `succeeded`, `warnings`), `PVEExportedNode` (`created_assets`, `message`, `node_name`, `status`, `warnings`), `PVEExportNodeSettings`, `PVEExportAsyncResult`, `PVEExportState`, `PVEExportSupport`, `PVExportMeshType` (`STATIC_MESH`, `SKELETAL_MESH`), `PVExportParams`.
- **Master PVE Template Graphs (expected under `/Game/AIBiome/PVE/Masters/` or configurable path):**
  - `PVG_Conifer_Master` (conifers: spruce, pine, fir, cedar, hemlock)
  - `PVG_Broadleaf_Master` (broadleaf: oak, birch, maple, beech, acacia, tropical canopy)
  - `PVG_Shrub_Master` (woody shrubs & understory bushes)
- **Exposed `user_parameters` Contract (mapped from Biome + Season + Species preset):**
  - **Shape & Growth:** `HeightScale` (float), `CrownTrim` (float), `BranchAngle` (float, deg), `WindLeanStrength` (float), `WindDirectionDeg` (float), `FoliageDensity` (float, 0.0–1.5), `bDisableFoliage` (bool — bare-winter foliage disable / null-mask toggle for deciduous broadleaf in `winter`), `Seed` (int — looped across `N` variants, e.g. 3 seeds per species for natural variation).
  - **Species Swapping:** `BarkMaterial` (`SoftObjectPath` / `UMaterialInterface`), `FoliagePalette` (`SoftObjectPath` / `UMaterialInterface` or `UTexture2D` palette/atlas), allowing one master graph per botanical family to produce multiple distinct Megaplant species.
- **Parameter Mutation Strategy (Addressing the `ue_pve_api_check.json` Gap):**
  - Because `ue_pve_api_check.json` does **not** expose `set_user_parameter_*` directly on `ProceduralVegetationGraph` or `ProceduralVegetationEditorSubsystem`, `ue5_pve_trees.py` will use a 3-step verified strategy:
    1. **C++ Bridge First (if compiled):** Call `unreal.PVEParameterBridge` (minimal `UBlueprintFunctionLibrary` in `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/`) which mutates `UPCGGraph::GetUserParametersStruct()` (`FInstancedPropertyBag`) cleanly for `float`, `int32`, `bool`, and `FSoftObjectPath` (`BarkMaterial`, `FoliagePalette`).
    2. **Python PCG Graph / Node-Settings Fallback:** If the C++ module is not compiled yet, call `graph.get_mutable_pcg_graph()` and inspect/mutate matching `graph.nodes` (`node.get_settings().set_editor_property(...)`) or `PVExportParams` (`get_editor_property`/`set_editor_property`).
    3. **Clean Static-Mesh Fallback:** If `ProceduralVegetationEditor` is disabled, master graphs do not exist, parameter binding fails, or any `PVEExportedNode.status` reports `Failed` or `Skipped`, log the node `message`/`warnings`, skip the failed variant without crashing, and fall back to matching static meshes from `asset_catalog.json` (and record a BOM gap if none exist).
- **Export & Auto-Registration:**
  - Export via `sub.export_with_settings(graph, export_settings)` supporting both `PVExportMeshType.STATIC_MESH` (default for Nanite/PCG) and `PVExportMeshType.SKELETAL_MESH` (optional for hero wind-rigged trees), verifying `get_export_support()` (`nanite_foliage_supported`, `nanite_voxels_supported`).
  - Poll `get_export_state()` / `PVEExportAsyncResult.is_complete` cleanly; on completion, inspect `result.succeeded` and each `node` in `result.nodes` (`node.status`, `node.created_assets`, `node.warnings`).
  - Auto-register every successfully created asset path in `node.created_assets` into `<Project>/Saved/AIBiome/asset_catalog.json` with `source="pve"`, `family`, `species`, `biome_ids`, `season`, `seed`, `mesh_type`, and `bounds_cm`.

---

### Module 3: Fab MCP Asset Gap Checker & Download/Resume Pipeline (Megascans-First)
All Fab tool calls are grounded strictly in `docs/research/fab_mcp_tools.json` (`FabToolset.FabToolset` v1.0):
- **Verified Tools:** `SearchFabSellers`, `SearchFabMyLibrary`, `SearchFabListings`, `GetFabListingDetails`, `InstallFabListing`, `FabSignIn`.
- **Unified Catalog (`export/ue5_asset_catalog.py`):**
  - Owns `<Project>/Saved/AIBiome/asset_catalog.json` (`schema_version: 2`) storing categorized entries for all 7 required biome slots:
    1. `trees` (Megaplants tree kits / PVE exports / tree static meshes)
    2. `shrubs` (woody shrubs & bushes)
    3. `ground_cover` (grasses, ferns, moss, heather, desert scrub)
    4. `debris_decals` (fallen logs, twigs, leaf litter, pine needles, forest decals)
    5. `rocks_cliffs` (boulders, rock formations, cliff assemblies)
    6. `terrain_materials` (PBR ground/cliff/path/shoreline surfaces)
    7. `water_shoreline` (shoreline rocks, reeds, drift, water surfaces)
  - Supports incremental re-indexing of UE `AssetRegistry` (`/Game/Megascans`, `/Game/Fab`, `/Game/AIBiome/PVE`, `/Game/...`), preserving PVE metadata and reading legacy `project_asset_index.json` if present.
- **Megascans-First BOM Gap Checker (`export/ue5_biome_assets.py` + `export/ue5_fab_pipeline.py`):**
  - Compares `build_biome_bom(biome_id, season)` against `asset_catalog.json` to emit a structured `BomGapReport`.
  - **Resolution Order per Missing Slot:**
    1. **Seller Resolution:** Call `SearchFabSellers(query="Quixel Megascans")` once per session (cached) to obtain the exact `sellerId` (never pass display names to `sellers`).
    2. **Owned Library Check:** Call `SearchFabMyLibrary(query=slot_query, assetFormats=["unreal-engine"])` to reuse already-owned Megascans / UE packs immediately.
    3. **Priority 1 (Quixel Megascans):** Call `SearchFabListings(query=slot_query, sellers=[quixel_seller_id], assetFormats=["unreal-engine", "gltf", "glb"], sortBy="relevance")`.
    4. **Priority 2 (Third-Party UE Photogrammetry Fallback):** If P1 yields no usable match, call `SearchFabListings(query=slot_query, excludedSellers=[quixel_seller_id], assetFormats=["unreal-engine"], minAverageRating=4.0, sortBy="rating")`.
    5. **License & Pricing Check:** Call `GetFabListingDetails(listingUid=uid)` to inspect `licenses` (`price`, `discountedPrice`, `limitedTimeFree`, `freeUntil`) and verify verbatim `fabUrl`.
- **Download & Resume State Machine (`export/ue5_fab_pipeline.py` + `export/ue5_studio_controller.py`):**
  - **Auto-Installable Items (owned in library OR free `price == 0` / `limitedTimeFree`):**
    - Invoke `InstallFabListing(listingUid=uid, assetFormat=best_format, quality="high")` (handling `"handed-to-editor"`, `"already-in-progress"`, and `"choose-file"`).
    - Watch `AssetRegistry` for imported assets, re-index into `asset_catalog.json`, and mark slot resolved.
  - **Unclaimed / Paid Listings or Search-Only / Signed-Out Mode:**
    - Persist `<Project>/Saved/AIBiome/pending_build_state.json` containing: `biome_spec`, `slug`, `season`, `pack_dir`, `resolved_slots`, `pending_slots` (each with `slot`, `label`, `candidates: [{uid, title, seller, price_display, fabUrl}]`), and `resume_stage` (`"scatter_and_finish"`).
    - Pause cleanly and surface clickable `fabUrl` links in both the Studio UI (`Fab Assets` tab) and Markdown summary log so the user can purchase/download manually via Fab.
  - **Single "Re-index & Resume" Entry Point:**
    - `StudioSession.reindex_and_resume()` (and Studio UI button `btn_reindex_resume` + CLI/Python callable `resume_pending_biome()`):
      1. Loads `pending_build_state.json`.
      2. Re-scans `AssetRegistry` into `asset_catalog.json` (detecting newly downloaded Fab assets).
      3. Runs any pending PVE tree generation (Module 2) for remaining tree/shrub slots.
      4. Wires new terrain materials (`ue5_fab_wirer.py`), applies Season MPC/Global Foliage (Module 1), runs PCG scatter (`ue5_pcg_scatter.py`), and clears/archives `pending_build_state.json`.

---

### Module 4: Cinematic Flyover & Lighting Upgrade
Grounded strictly in `docs/research/cinematography_and_flyovers.md`:
1. **Camera Rig, Archetypes, Speed & Lens Presets (`export/ue5_flyover.py`):**
   - **Decoupled Rig:** `CineCameraActor` attached to `ACineCameraRigRail` (`CurrentPositionOnRail` 0→1 with cubic ease-in/ease-out, `bLockOrientationToRail=False`) + `LookatTrackingSettings` targeting `LookAtTarget` actor (`bEnableLookAtTracking=True`), camera roll locked `0°`, 6–12s default @ 24fps (configurable).
   - **4 Trajectory Archetypes:**
     1. `establishing_reveal` (low start → gentle rise over foreground toward hero landmark)
     2. `parallax_lateral_truck` (sideways rail sweep across mid-distance terrain)
     3. `controlled_partial_orbit` (45°–120° arc around focal point; replaces full 360° spin default)
     4. `leading_line_glide` (follows river/valley spline looking 15,000–40,000 cm ahead along the tangent)
   - **4 Altitude-Scaled Speed Bands + Telephoto Damping:**
     - Replace linear `cinematic_speed_cm_s()` and remove hardcoded `VALLEY_CM_PER_S = 1500.0`:
       - Low Ground (`150–400 cm` AGL): `80–250 cm/s`
       - Low Canopy (`600–2,000 cm` AGL): `300–800 cm/s`
       - Mid-Aerial (`2,500–8,000 cm` AGL): `800–2,000 cm/s`
       - High Aerial (`>10,000 cm` AGL): `2,000–4,500 cm/s`
     - Apply telephoto damping factor `35.0 / focal_length_mm` whenever `focal_length_mm >= 50.0`.
   - **4 Full-Frame (`36.0 x 20.25 mm`) Lens Presets:**
     - `grounded_wide_establishing`: `24mm`, `f/8.0`, target height `170 cm`
     - `low_hero_reveal`: `21mm`, `f/11.0`, target height `85–120 cm`
     - `cinematic_aerial_standard`: `35mm`, `f/5.6`, target height `1,500–5,000 cm`
     - `compressed_telephoto_vista`: `85mm`, `f/4.5`, target height `500–4,000 cm`
     - Bind `manual_focus_distance` per keyframe/frame to `max(500.0, distance(camera, LookAtTarget))` (removing hardcoded `6500.0`).
   - **3-Layer Flight Clearance Validation (sampled every `100 cm`):**
     1. **Terrain Clearance:** `>= 80 cm` for `low_hero_reveal`, `>= 150 cm` for all other presets; auto-lift rail control points if violated.
     2. **Foliage / Mesh Collision & Foreground Ray:** `150 cm` sphere sweep (`SystemLibrary.sphere_trace_single` / bounds check against placed actors & PCG ISMCs) along rail + `250–500 cm` ray along camera-to-`LookAtTarget` vector; auto-offset rail point or spawn a `PCG_CameraCorridor_Exclusion` spline tag consumed by `ue5_pcg_scatter.py` to keep the corridor clear.
     3. **Horizon-Edge Frustum Check:** Cast/project `±HFOV/2` rays at rail samples to verify the camera does not clip into the landscape boundary void; clamp/inward-shift rail waypoints if boundary void enters the frustum.
2. **Physically Based Lighting Presets (`export/ue5_lighting.py`):**
   - Replace `PBL_PRESETS` with the 5 canonical presets from `cinematography_and_flyovers.md`:
     - `golden_hour_crosslit`: `25,000 Lux`, pitch `-10°..-16°`, `3500K`, source angle `0.8°`, fog `0.014`, volumetric `True`, EV100 `9.5–11.5`
     - `crisp_morning`: `55,000 Lux`, pitch `-22°..-30°`, `4800K`, source angle `0.535°`, fog `0.010`, volumetric `True`, EV100 `11.0–13.0`
     - `clear_midday`: `110,000 Lux`, pitch `-50°..-60°`, `5800K`, source angle `0.535°`, fog `0.004`, volumetric `False`, EV100 `13.5–15.5`
     - `overcast_moody`: `12,000 Lux`, pitch `-40°`, `6800K`, source angle `4.5°`, fog `0.025`, volumetric `True`, EV100 `8.0–10.0`
     - `blue_hour_twilight`: `1,200 Lux`, pitch `-2°..2°`, `7500K`, source angle `1.5°`, fog `0.020`, volumetric `True`, EV100 `4.5–6.5`
   - Remove the `[8.0, 38.0]` elevation clamp in `lighting_plan()` so midday and twilight pitches pass through intact.
   - Add `compute_cross_light_yaw(camera_look_yaw_deg, side=1)` enforcing `60°–120°` off the camera look-at vector, wired into both `ue5_import.py` and `StudioSession.make_flyover()`.
   - Honor per-preset `volumetric_fog` flag (turning volumetric fog off for `clear_midday`) and `EV100 = log2(Lux / pi)` auto-exposure clamping.

---

## 3. Staged File-by-File Implementation Plan

### Stage 1: Biome & Season Engine (Core Schema, Matrix, Validator & UE5 Season/MPC Applier)
- [x] **Modify `ai_biome_composer/core/biome_rules_matrix.json` (single source of truth; `docs/research/biome_rules_matrix.json` not duplicated):** Bumped `schema_version` to `"1.1"` and added consistent `seasonal_profile` blocks (`spring`, `summer`, `autumn`, `winter`) across all 10 biomes.
- [x] **Modify `ai_biome_composer/core/schema.py`:** Added `SEASONS`, `season` (`spring | summer | autumn | winter`) to `BiomeSpec`, `get_biome_response_schema()`, and canonical lens preset schema description.
- [x] **Modify `ai_biome_composer/core/biome_rules.py`:** Wired single-source-of-truth matrix loading, `resolve_season_modifiers(biome_id, season)`, `infer_season_from_text()`, and updated `biome_prompt_constraints()`.
- [x] **Modify `ai_biome_composer/core/spec_validator.py`:** Added deterministic biome-gated season normalization and groundcover checks (`SNOW_ICE_SHARDS` / `AUTUMN_LEAF_LITTER`).
- [x] **Modify `ai_biome_composer/core/ai_client.py`:** Updated `BIOME_SYSTEM_PROMPT` with `season` + 4 canonical lens presets and wired `infer_season_from_text()` into prompt constraints.
- [x] **Create `ai_biome_composer/export/ue5_season_engine.py`:** Pure `build_season_plan()` mapper + Unreal runtime applier for `MPC_AIBiome_SeasonSnow`, `GlobalFoliageActor`, and landscape MI sync.
- [x] **Modify `ai_biome_composer/export/ue5_landscape_material.py`:** Bumped `GROUND_BUILD_VERSION` to `"3"`, wired `MPC_AIBiome_SeasonSnow` (`SnowAmount`, `Wetness`, `DustAmount`) into `weathered()`.
- [x] **Modify `ai_biome_composer/export/ue5_import.py`:** Wired `ue5_season_engine.apply_season()` during pack import.
- [x] **Create `tests/test_season_engine.py`:** Added pure-Python unit tests covering all 10 biomes x 4 seasons, MPC/GlobalFoliage payloads, and single-source-of-truth matrix check (5/5 passing).

### Stage 2: Unified Asset Catalog & Megaplants / PVE Parametric Tree Factory
- [x] **Create `ai_biome_composer/export/ue5_asset_catalog.py`:** Schema v2 `asset_catalog.json` manager (load/save, `AssetRegistry` scan into 7 BOM slots, PVE registration, legacy `project_asset_index.json` migration/fallback).
- [x] **Modify `ai_biome_composer/export/ue5_pve_trees.py`:**
  - Added master template mapping (`PVG_Conifer_Master`, `PVG_Broadleaf_Master`, `PVG_Shrub_Master`), species recipes (`BarkMaterial`, generic `UObject`/`FSoftObjectPath` `FoliagePalette`, growth/shape params), seasonal bare-winter toggle, and multi-seed loop.
  - Strictly uses verified `ue_pve_api_check.json` calls (`execute_graph`, `get_export_settings`, `export_with_settings`, `get_export_support`, `get_export_state`, `PVExportMeshType`) with non-blocking `unreal.register_slate_post_tick_callback(...)` polling (no `while`/`time.sleep`).
  - Inspects `PVEExportedNode.status` for `Failed`/`Skipped`, auto-registers `created_assets` into `asset_catalog.json`, and falls back cleanly to static meshes.
- [x] **Create (Optional C++ Helper for `FInstancedPropertyBag` `user_parameters`):**
  - `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/AIBiomeComposerBridge.Build.cs`
  - `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/Public/PVEParameterBridge.h`
  - `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/Private/PVEParameterBridge.cpp`
  - Minimal `UBlueprintFunctionLibrary` exposing `SetGraphScalarParam`, `SetGraphIntParam`, `SetGraphBoolParam`, `SetGraphSoftObjectParam` (generic `FSoftObjectPath` / `UObject*` for `BarkMaterial` & `FoliagePalette`) to Python via `UPCGGraph::GetUserParametersStruct()`.
- [x] **Modify `unreal/AIBiomeComposer/AIBiomeComposer.uplugin`:** Added optional plugin dependencies (`ProceduralVegetationEditor`, `CineCameraRigs`); intentionally omitted `"Modules"` by default so uncompiled installs do not block UE5 launch (opt-in JSON snippet in Section 4).
- [x] **Create `tests/test_asset_catalog_and_pve.py`:** Added unit tests covering `asset_catalog.json` v2 save/load, legacy migration, PVE parametric planning, `Failed`/`Skipped` fallback, and async Slate-tick completion/timeout (7/7 passing).

### Stage 3: Fab MCP Asset Gap Checker & Download/Resume Pipeline
- [x] **Create `ai_biome_composer/export/ue5_fab_pipeline.py`:**
  - Pure request builders & parsers strictly matching `docs/research/fab_mcp_tools.json` (`SearchFabSellers`, `SearchFabMyLibrary`, `SearchFabListings`, `GetFabListingDetails`, `InstallFabListing`, `FabSignIn`).
  - Megascans-first (`sellerId` lookup) → third-party UE photogrammetry fallback (`minAverageRating=4.0`, `assetFormats=["unreal-engine"]`) orchestrator.
  - `pending_build_state.json` persistence with verbatim `fabUrl` links and `reindex_and_evaluate_pending()` state machine.
- [x] **Modify `ai_biome_composer/export/ue5_studio_controller.py`:**
  - Added `season`/`lens_preset`/`lighting_preset` state defaults, `apply_season()`, `apply_pbl_lighting()`, `get_pending_build_state()`, `save_pending_fab_pause()`, and `reindex_and_resume()`.
- [x] **Modify `ai_biome_composer/export/ue5_studio_ui.py`:**
  - Bumped `STUDIO_UI_VERSION` to `"11"`.
  - Added **Season** selector (`cmb_season` + `btn_season_apply`) on Generate tab, **Re-index & Resume** button (`btn_reindex_resume`) + pending clickable `fabUrl` summary (`txt_pending`) on Fab Assets tab.
- [x] **Create `tests/test_fab_pipeline.py`:** Added unit tests covering `SearchFabSellers` `sellerId` resolution, Megascans-first -> third-party fallback, install statuses, paid/search-only `pending_build_state.json` pause, and `reindex_and_evaluate_pending()` (7/7 passing).

### Stage 4: Cinematic Flyover & Lighting Upgrade + Packaging Sync
- [x] **Modify `ai_biome_composer/export/ue5_flyover.py`:**
  - Implemented canonical 4 full-frame (`36.0 x 20.25 mm`) lens presets + legacy aliases, 4 altitude speed bands + telephoto damping (`35 / focal_mm`), dynamic `LookAtTarget` focus (`>= 500 cm`), and 3-layer `100 cm`-sampled clearance validator (`validate_flight_clearance()`) + `spawn_camera_corridor_exclusion()` (`PCG_CameraCorridor_Exclusion`).
- [x] **Modify `ai_biome_composer/export/ue5_lighting.py`:**
  - Updated `PBL_PRESETS` to the 5 canonical presets + legacy aliases, removed `[8.0, 38.0]` elevation clamp (`-5..65`), honored per-preset `volumetric_fog`, and added `compute_cross_light_yaw()` (`60°–120°`).
- [x] **Modify `ai_biome_composer/export/ue5_pcg_scatter.py`:** Added `_camera_corridor_exclusion_node()` (`PCG_CameraCorridor_Exclusion` spline) wired into `_build_graph()` for trees, shrubs, scrub, and deadwood.
- [x] **Modify `ai_biome_composer/export/ue5_studio_controller.py` & `ai_biome_composer/export/ue5_studio_ui.py`:** Added lens preset & lighting preset selectors (`cmb_fly_lens`, `cmb_light_preset`, `btn_light_preset`) on Sky & Camera tab; wired `validate_flight_clearance()` and `compute_cross_light_yaw()` into `StudioSession.make_flyover()`.
- [x] **Verify `build_unreal_plugin.py`:** Confirmed existing packager already copies all of `ai_biome_composer/core`, `ai_biome_composer/export`, and `unreal/AIBiomeComposer/` (including `Source/AIBiomeComposerBridge/`).
- [x] **Update/Create Tests (`tests/test_ue5_flyover.py`, `tests/test_ue5_lighting.py`):** Added unit tests covering 4 flyover archetypes, 4 altitude speed bands + telephoto damping, 4 canonical lens presets, 500 cm focus clamp, 3-layer clearance, 5 PBL presets, and 60°-120° cross-light yaw (9/9 passing).

---

## 4. Required Windows UE5 Manual Setup Steps (Post-Implementation)

Because binary `.uasset` / `.umap` files cannot be authored on macOS, perform these one-time setup steps in **Unreal Engine 5.9 on Windows** after the code stages are merged:

1. **Enable Required Plugins & Restart Editor:**
   - Open **Edit → Plugins** and ensure these are enabled: `Python Editor Script Plugin`, `Editor Scripting Utilities`, `PCG`, `Procedural Vegetation Editor` (`ProceduralVegetationEditor`), `Cine Camera Rigs` (`CineCameraRigs`), `Fab`, and `Geometry Script`.
   - **Optional C++ Bridge (`AIBiomeComposerBridge`) — Opt-In Only:** By default, `unreal/AIBiomeComposer/AIBiomeComposer.uplugin` intentionally omits `"Modules"` so the Python-only plugin loads cleanly without blocking UE5 editor startup. When you are ready to compile the optional C++ `FInstancedPropertyBag` bridge in Visual Studio (**Development Editor / Win64**), add the following block to `unreal/AIBiomeComposer/AIBiomeComposer.uplugin`, regenerate Visual Studio project files, and compile:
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
2. **Verify `MPC_AIBiome_SeasonSnow` (Auto-Created or Manual Check):**
   - Run the plugin once (or create `/Game/AIBiome/MPC_AIBiome_SeasonSnow` manually in Content Browser → Materials → Material Parameter Collection) and confirm these exact parameter names:
     - **Scalars:** `SnowAmount` (default `0.0`), `SnowSlopeThreshold` (default `0.70`), `SnowFloorZ` (default `-1000000.0`), `Wetness` (default `0.0`), `DustAmount` (default `0.0`), `FoliageDesaturation` (default `0.0`).
     - **Vectors:** `SeasonFoliageTint` (default `(1.0, 1.0, 1.0, 1.0)`).
   - For any custom Megaplants or Megascans foliage master materials, optionally multiply BaseColor by `MPC_AIBiome_SeasonSnow.SeasonFoliageTint` and add a World-Aligned Z-up snow blend driven by `SnowAmount` and `SnowSlopeThreshold`.
3. **Author & Wire the 3 Master PVE Template Graphs in Content Browser:**
   - Create folder `/Game/AIBiome/PVE/Masters/` and place (or duplicate from Megaplants starter graphs) three `ProceduralVegetationGraph` assets named exactly:
     - `PVG_Conifer_Master`
     - `PVG_Broadleaf_Master`
     - `PVG_Shrub_Master`
   - Open each master graph in the Procedural Vegetation Editor, open **Graph Settings → User Parameters**, and add these exact exposed `user_parameters` (case-sensitive):
     - `HeightScale` (`Float`, default `1.0`) → wire into trunk/skeleton height scale node.
     - `CrownTrim` (`Float`, default `0.0`) → wire into crown trim / pruning node.
     - `BranchAngle` (`Float`, default `45.0`) → wire into primary/secondary branch pitch angle.
     - `WindLeanStrength` (`Float`, default `0.0`) & `WindDirectionDeg` (`Float`, default `0.0`) → wire into gravity/wind tropism force node.
     - `FoliageDensity` (`Float`, default `1.0`) → wire into foliage distribution density/scale pin.
     - `bDisableFoliage` (`Boolean`, default `false`) → wire to a branch/switch or null-mask toggle before the foliage distributor so `winter` broadleaf exports generate clean bare branches.
     - `Seed` (`Integer`, default `1337`) → wire into the root skeleton/branching random seed pin.
     - `BarkMaterial` (`Soft Object Reference → MaterialInterface` or `Object`) → wire into the trunk/branch material override pin.
     - `FoliagePalette` (`Soft Object Reference → Object` / `DataAsset` / `MaterialInterface` — kept generic as `UObject`/`FSoftObjectPath`) → wire into the Megaplants foliage palette, DataAsset, or leaf/needle material override pin.
   - Ensure each graph ends with a valid **PVE Output / Export** node configured for Nanite Foliage / Static Mesh export, then save all 3 assets.
4. **Sign In to Fab & Run Initial Index:**
   - Sign into the Fab plugin in UE5 (or trigger via `FabSignIn` MCP tool).
   - Open **Tools → AI Biome Composer Studio**, click **Auto-Discover & Scatter** (or **Re-index & Resume**) once to generate the initial `<Project>/Saved/AIBiome/asset_catalog.json`.

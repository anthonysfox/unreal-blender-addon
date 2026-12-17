# Fab MCP Sourcing & Automated Bill of Materials (BOM) Specification

**Status:** Approved Design Spec (100% Unreal + Free Fab Marketplace, UE 5.9 `FabToolset.FabToolset` v1.0)
**Target Consumers:** `ai_biome_composer/export/ue5_biome_assets.py`, `ai_biome_composer/export/ue5_studio_controller.py`, `ai_biome_composer/export/ue5_fab_wirer.py`, and external MCP agents (Antigravity / Claude via `tools/unreal_mcp_bridge.py`).

---

## 1. Verified UE 5.9 Fab MCP Server Specification (`FabToolset.FabToolset`)

All tool names, parameters, defaults, constraints, and JSON response shapes below are verified directly against Unreal Engine 5.9's `FabToolset` plugin implementation:
- `D:\UE_5.9\Engine\Plugins\Fab\Source\FabToolset\Private\FabToolset.h`
- `D:\UE_5.9\Engine\Plugins\Fab\Source\FabToolset\Private\FabToolset.cpp`
- `D:\UE_5.9\Engine\Plugins\Fab\Source\FabToolset\Private\FabToolsetJson.cpp`
- Live Unreal MCP `describe_toolsets(include_schemas=True)` schema for `FabToolset.FabToolset` (v1.0).

### Invocation Paths

| Transport | Invocation |
|---|---|
| **External MCP Client** (`tools/unreal_mcp_bridge.py` -> `http://127.0.0.1:8000/mcp`) | Call tool `FabToolset.FabToolset.<ToolName>` with JSON payload matching the camelCase schema below. |
| **In-Editor UE Python** (`ue5_studio_controller.py`) | `unreal.ToolsetRegistry.execute_tool("FabToolset.FabToolset", "<ToolName>", json.dumps(payload))` dispatched asynchronously via `ToolsetAsyncRunner`. |

> Every tool returns a JSON-serialized string wrapped in `{"returnValue": "<json_string>"}` when invoked via Unreal MCP / `ToolsetRegistry`. Parse `returnValue` as JSON when present.

---

### 1.1 `FabToolset.FabToolset.SearchFabSellers`
- **Access Mode:** `read` | **Auth:** No sign-in required.
- **Purpose:** Resolves a human-readable seller display name to canonical `sellerId` values required by `sellers` and `excludedSellers` filters (listing/library search **never** accepts display names).
- **Parameters:**

| Parameter | Type | Default | Constraints & Notes |
|---|---|---|---|
| `sellerName` | `string` | **Required** | 3–250 characters. Pass name only (no `"by"` or `"seller"`). Case-insensitive partial/fuzzy match; exact matches sort first. |
| `count` | `integer` | `12` | `1..24`. |
| `cursor` | `string` | `""` | Opaque `nextCursor` from previous page. |

- **Response JSON:**
```json
{
  "query": "Quixel Megascans",
  "results": [
    {
      "sellerId": "string",
      "sellerName": "string",
      "traderStatus": "trader | non-trader | undeclared (optional)",
      "profileUrl": "https://www.fab.com/... (optional)"
    }
  ],
  "nextCursor": "string (omitted on final page)"
}
```
- **Pipeline Rule:** One brand may sell under multiple accounts. Cache **all** matching `"Quixel Megascans"` / `"Quixel"` `sellerId`s once per editor/MCP session instead of hardcoding display names.

---

### 1.2 `FabToolset.FabToolset.SearchFabListings`
- **Access Mode:** `read` | **Auth:** No sign-in required.
- **Purpose:** Searches the entire Fab marketplace across installable editor formats. Does **not** report library ownership, full descriptions, or exact paid prices.
- **Parameters:**

| Parameter | Type | Default | Constraints & Allowed Values |
|---|---|---|---|
| `keywords` | `string` | `""` | Concise nouns/adjectives only (e.g., `"sandstone boulder"`). Do **not** pass full sentences. |
| `sortBy` | `string` | `""` | `"relevance"` (default), `"newest"`, `"oldest"`, `"rating"`, `"title"`, `"title-desc"`, `"last-updated"`. *(Fab cannot sort by price.)* |
| `bFreeOnly` | `boolean` | `false` | `true` returns only listings with at least one free license. **Always `true` in AI Biome Composer automated BOM queries.** |
| `assetFormats` | `string` | `"unreal-engine,glb,gltf,fbx,converted-files,metahuman"` | Comma-separated codes from: `unreal-engine`, `glb`, `gltf`, `fbx`, `converted-files`, `metahuman`, `uefn`, `uefn-source`, `unity`, `obj`, `usd`, `usdz`, `3ds-max`, `blender`, `cinema-4d`, `maya`, `z-brush`, `texture-set`, `additional-files`. Server automatically appends `converted-files` whenever `glb` or `gltf` is requested. Unknown format strings return an explicit error. |
| `count` | `integer` | `12` | `1..24`. Request `6..10` during BOM batching to keep context lean. |
| `cursor` | `string` | `""` | Opaque `nextCursor` from previous result. |
| `listingTypes` | `string` | `""` | Comma-separated from: `3d-model`, `material`, `animation`, `sprites-and-flipbooks`, `decal`, `brush`, `ui`, `audio`, `vfx`, `hdri`, `game-system`, `game-template`, `tool-and-plugin`, `tutorials-examples`. |
| `categories` | `string` | `""` | Comma-separated Fab category slugs (e.g., `"environments"`). |
| `sellers` | `string` | `""` | Comma-separated `sellerId`s (from `SearchFabSellers` or previous results — **never** seller names). |
| `excludedSellers` | `string` | `""` | Comma-separated `sellerId`s to exclude. |
| `licenses` | `string` | `""` | Comma-separated from: `personal`, `professional`, `cc-0`, `cc-by`, `uefn-reference-only`, `legacy-uem`. |
| `minAverageRating` | `integer` | `0` | Whole integers `0..5` only (`0` = no filter). For fractional thresholds (e.g., `>= 4.2`), pass `4` and filter client-side using returned `rating`. |
| `tags` | `string` | `""` | Comma-separated lowercase single-word Fab tags (AND-matched). |

- **Response JSON (`results[]` item fields):**

| Field | Type | Notes |
|---|---|---|
| `listingId` | `string` | Pass unchanged to `GetFabListingDetails` or `InstallFabListing`. |
| `title` | `string` | Listing title. |
| `seller` | `string` | Seller display name. |
| `sellerId` | `string?` | Canonical seller ID (omitted only if empty). |
| `listingType` | `string` | Matches `listingTypes` enum. |
| `category` | `string?` | Category display name when present. |
| `fabUrl` | `string?` | Exact listing page URL. **Never** synthesize from `listingId`. |
| `free` | `boolean` | `true` if at least one license costs nothing (`free: true` installs directly via `InstallFabListing` without adding to library, except `limitedTimeFree`). |
| `discounted` | `boolean?` | Present (`true`) when on sale; `discounted: true` + `free: false` may mean `limitedTimeFree`. |
| `mature` | `boolean?` | Present (`true`) when 18+. Skip in automated BOM sourcing unless user opts in. |
| `rating` | `number?` | **Omitted completely when unrated** (`ratingCount <= 0`). Do **not** coerce missing rating to `0.0`. |
| `ratingCount` | `integer?` | Number of ratings when `rating` is present. |
| `licenses` | `array?` | `[{ "name": "...", "licenseId": "..." }]` (search does not return prices). |
| `assetFormats` | `string[]?` | Available format codes. |
| `engineVersions` | `string[]?` | Lifted from `unreal-engine` format when present (e.g., `"UE_5.5"`). |
| `targetPlatforms` | `string[]?` | Lifted from `unreal-engine` format when reported by Fab. |
| `distributionMethod` | `string?` | `"asset_pack"`, `"code_plugin"`, `"complete_project"`, or `"engine"`. |
| `thumbnailUrl` | `string?` | Clear first thumbnail (or 144px blurred copy if `mature`). |
| `installOptions` | `array` | Always emitted (possibly `[]`). Sorted in preference order: `unreal-engine` > `glb` > `gltf` > `fbx` > `converted-files` > `metahuman`. Each item: `{ "assetFormat", "engineVersion"?, "distributionMethod"? }`. For Quixel listings that offer `gltf`, `FabToolsetJson::GetInstallOptions` automatically strips `fbx`/`glb`/`converted-files`. |

---

### 1.3 `FabToolset.FabToolset.SearchFabMyLibrary`
- **Access Mode:** `read` | **Auth:** **Requires signed-in Fab session.**
- **Purpose:** Searches assets the user already owns (licenses across all formats) so owned packs/scans can be reused at zero additional cost before searching the public catalog.
- **Parameters:** Same filters as `SearchFabListings` (`keywords`, `assetFormats` default `""`, `sortBy`, `count` `1..24`, `cursor`, `listingTypes`, `categories`, `sellers`, `excludedSellers`, `licenses`, `tags`, `minAverageRating`), plus `addedSince` (`YYYY-MM-DD`). Note: owned items omit `rating`; inspect via `GetFabListingDetails` if rating verification is needed.
- **Response JSON (`results[]` item fields):**
  `listingId`, `title`, `seller`, `sellerId?`, `listingType`, `fabUrl?`, `licenses?` (`string[]`), `acquiredVia?`, `addedAt?`, `assetFormats?`, `engineVersions?`, `targetPlatforms?`, `distributionMethod?`, `thumbnailUrl?`, `owned: true`, `installable: bool`, and either `installOptions: [...]` or `notInstallableReason: string`.

---

### 1.4 `FabToolset.FabToolset.GetFabListingDetails`
- **Access Mode:** `read` | **Auth:** **Requires signed-in Fab session.**
- **Purpose:** Fetches full description (max 1500 chars), tags, license pricing, `limitedTimeFree`, `aiGenerated`, and physical scale text (`"Physical size: W x D x H"`) before recommending third-party fallback packs or checking Megascans bounds.
- **Parameters:** `{ "listingId": "<string>" }`.

---

### 1.5 `FabToolset.FabToolset.InstallFabListing`
- **Access Mode:** `write` | **Auth:** **Requires signed-in Fab session. ONLY call after explicit user confirmation.**
- **Parameters:** `listingId` (required), `assetFormat` (required: `unreal-engine`, `glb`, `gltf`, `fbx`, `converted-files`, `metahuman`), `engineVersion` (required for `unreal-engine`), `distributionMethod` (`"asset_pack"` or `"code_plugin"`, required for `unreal-engine`), `title`, `fileId` (only for `"choose-file"` follow-ups).
- **Response JSON:**
  - `status`: `"handed-to-editor"` (`kind`: `"content"` or `"plugin"`), `"already-in-progress"`, or `"choose-file"` (`files: [{ "fileId", "fileName" }]`). Fire-and-forget — never returns `"installed"`.

---

### 1.6 `FabToolset.FabToolset.FabSignIn`
- **Access Mode:** `write` | Opens system browser for Epic/Fab sign-in (`{ "status": "browser-opened", "message" }`).

---

## 2. Automated 8-Group Bill of Materials (BOM) & Project Inventory Audit

All biomes are sourced **100% natively inside Unreal Engine + Fab** (zero external NAS catalog). Given a resolved `biome_id` from `docs/research/biome_rules_matrix.json` and optional `BiomeSpec`:

### 2.1 Dynamic 8-Group BOM Slot Mapping

| BOM Group | Canonical UE Slot(s) | Matrix / Spec Source | Fab `listingTypes` | Target Min Variants |
|---|---|---|---|---|
| **1. Trees / Canopy** | `TreeMeshes` | `canopy` role (`density_per_100m2 > 0`) + `allowed_trees` | `3d-model` | 3 species/variants (`0` if `allowed_trees` empty) |
| **2. Shrubs / Succulents** | `ShrubMeshes` / `ScrubMeshes` | `shrub` role (`density_per_100m2 > 0`) + `allowed_shrubs_and_flora` (shrubs, cacti, heather, juniper) | `3d-model` | 2–3 species |
| **3. Ground Cover** | `GrassMeshes`, `FernMeshes`, `PlantMeshes` | `ground_cover` role (`density_per_100m2 > 0`) + `allowed_shrubs_and_flora` | `3d-model` | 3–6 clumps/patches (exclude flat discs) |
| **4. Debris & Decals** | `DeadwoodMeshes`, `LitterMeshes`, `DebrisMeshes`, `LeafMeshes`, `PebbleMeshes`, `DecalMeshes` | `ground_debris` role + `allowed_debris` (logs, twigs, leaf litter, scree gravel, snow drifts, ash/soil decals) | `3d-model`, `decal` | 2–4 types |
| **5. Rocks / Cliffs / Geology** | `BoulderMeshes`, `CliffMeshes` | `rocks` role + `allowed_rocks_and_materials` (sandstone buttes, basalt ridges, granite erratics, karst ledges) | `3d-model` | `>= 3` boulders + `>= 2` cliffs/outcrops |
| **6. PBR Terrain Materials** | `Surface_Ground`, `Surface_Cliff`, `Surface_Path`, `Surface_Shoreline` | `allowed_rocks_and_materials` + `terrain_and_blending` (4-map PBR: BaseColor, Normal, ORM/ORDp, Height) | `material` | 1 per active layer (`Ground`, `Cliff`, optional `Path`/`Shoreline`) |
| **7. Water & Shoreline Assets** | `ReedMeshes`, `ShorelineRocks` | `compatible_water` (when water active) + riparian elements (`reeds`, `sedges`, `wet cobbles`) | `3d-model` | 1–2 riparian assets (`0` if dry) |
| **8. Hero Landmark / Story Props** | `HeroLandmark` *(dynamic)* | Prompt-requested focal props (`placement_rule == "SINGLE_HERO"` in `BiomeSpec.props`, e.g. ancient ruin, stone arch, wooden dock, cairn) | `3d-model` | `1` per `SINGLE_HERO` prop (`0` if none requested) |

### 2.2 Live UE Project Asset Registry Scan (Zero Network Calls First)

Before querying Fab, inspect Unreal's own `AssetRegistry` across `/Game/Fab/`, `/Game/Megaplant_Library/`, `/Game/AIBiome/`, and `/Game/` project content (optionally cached in `<Project>/Saved/AIBiome/project_asset_index.json` using Z-up `bounds_cm`):
1. Classify Static Meshes and Surface Texture sets into slots via `ue5_studio_controller.auto_classify_project_assets()` + `ue5_biome_assets.pick_meshes()` / `pick_surfaces()`.
2. Filter against `biome["element_manifest"]` (`allowed_*` tokens) and **hard-reject**:
   - Any asset matching `forbidden_archetypes` (via `core/biome_rules.is_archetype_forbidden()`),
   - LOD/helper meshes (`LOD_OR_HELPER_RE`),
   - Hovering flat ground-patch cutouts (`height/span <= 0.14` and `bottom_z >= -2 cm`),
   - Out-of-bounds physical sizes (`BoulderMeshes`: `50..500 cm`, `CliffMeshes`: `400..4000 cm`, `DebrisMeshes`/`PebbleMeshes`: `15..80 cm`, `GrassMeshes`: height `<= 65 cm`).
3. Classify each BOM slot: `LOCAL_OK` (`>= target_min`), `LOCAL_PARTIAL` (`1 <= have < target_min`), or `MISSING` (`0`).

---

## 3. Two-Tier Free-Only Fab MCP Query & Ranking Pipeline

Run Fab queries only for `LOCAL_PARTIAL` and `MISSING` slots, always enforcing **`bFreeOnly = True`** on marketplace searches:

### Step 0 — Session Bootstrap & Owned Library Check
1. Resolve Quixel seller ID(s) via `SearchFabSellers(sellerName="Quixel Megascans")` once per session.
2. If signed in, check `SearchFabMyLibrary` (`keywords=<archetype_noun>`, `sellers=quixel_ids` first, then unfiltered) so owned installable packs/scans satisfy gaps immediately (`OWNED_FAB`).

### Step 1 — Priority 1: Free Quixel Megascans First
- Query `SearchFabListings`:
  - `keywords`: 2–4 concise tokens from `element_manifest` + slot noun
  - `sellers`: `",".join(QUIXEL_SELLER_IDS)`
  - `bFreeOnly`: `True`
  - `assetFormats`: `"gltf,unreal-engine"`
  - `listingTypes`: `"material"` for Terrain Materials, `"decal"` for decals, `"3d-model"` for all meshes/flora/rocks/landmarks
  - `sortBy`: `"relevance"` (or `"rating"`)
  - `count`: `8`
- Filter out: empty `installOptions`, `distributionMethod in {"complete_project", "engine", "code_plugin"}`, `mature == True`, `UNWANTED_WORDS`, and `forbidden_archetypes`.
- Rank by: `+3` archetype match + `+1` `unreal-engine` over `gltf` + `0.5 * (rating or 4.0)`.

### Step 2 — Priority 2: Free High-Rated UE-Compatible Third-Party Fallback
Triggered **only** when Owned + Priority 1 return `0` valid installable matches for a slot (typical for hero trees like boreal spruce, palms, cacti, or custom `HeroLandmark` architecture):
- Query `SearchFabListings`:
  - `keywords`: `"<archetype_keyword> realistic"` or `"<archetype_keyword>"`
  - `excludedSellers`: `",".join(QUIXEL_SELLER_IDS)`
  - `bFreeOnly`: `True`
  - `assetFormats`: `"unreal-engine,gltf,converted-files"`
  - `listingTypes`: matching slot
  - `minAverageRating`: `4` *(whole int server filter)*
  - `sortBy`: `"rating"`
  - `count`: `8`
- Client-side filter: require `rating >= 4.2` (allow unrated `rating is None` only when no rated candidate exists, explicitly labeled `"Unrated"`). Call `GetFabListingDetails(listingId)` on top 1–2 Priority 2 candidates to verify `free == True`, `limitedTimeFree`, tags, and UE5 `engineVersions`.

### Step 3 — Strict URL & Install Safety
- Always copy `fabUrl` verbatim from the Fab MCP result (`—` when absent). **Never** construct URLs from `listingId`.
- Never call `InstallFabListing` without explicit user approval from the BOM table.

---

## 4. User-Facing BOM & Gap Report Output Format

### 4.1 Markdown BOM Table
Columns: `Slot | Matrix Role | Biome Tag | Coverage | Source Tier | Candidate Title & Seller | Format / Rating / License | Fab Link`

*(Illustrative layout; live runs populate real `listingId` and verbatim `fabUrl` fields returned by `FabToolset`)*:

| Slot | Matrix Role | Biome Tag | Coverage | Source Tier | Asset / Pack Candidate (Seller) | Format / Rating / License | Fab Link |
|---|---|---|---|---|---|---|---|
| `TreeMeshes` | `canopy_trees` | `boreal_taiga` (`spruce`, `pine`) | `MISSING` (0 / 3) | **P2: Fallback** | `<Free Unreal Conifer Pack> (<Verified Seller>)` | `unreal-engine` · `4.8★ (42)` · `Free` | `<verbatim fabUrl>` |
| `ShrubMeshes` | `low_shrub_and_ground_layer` | `boreal_taiga` (`juniper`) | `LOCAL_PARTIAL` (1 / 2) | **P1: Megascans** | `<Quixel Shrub Scan> (Quixel Megascans)` | `gltf` · `Unrated` · `Free` | `<verbatim fabUrl>` |
| `GrassMeshes` | `low_shrub_and_ground_layer` | `boreal_taiga` (`feather_moss`) | `LOCAL_OK` (4 / 3) | **Local UE** | `/Game/Fab/Megascans/Tundra_Grass_*` | `Local StaticMesh` | — |
| `DebrisMeshes` | `ground_debris` | `boreal_taiga` (`fallen_conifer_logs`) | `MISSING` (0 / 2) | **Owned Fab** | `<Owned Deadwood Log> (Quixel Megascans)` | `gltf` · `Owned` | `<verbatim fabUrl>` |
| `Surface_Ground` | `terrain_material` | `boreal_taiga` (`needle_litter_soil`) | `MISSING` (0 / 1) | **P1: Megascans** | `<Forest Needle Floor Surface> (Quixel Megascans)` | `gltf` · `4.9★` · `Free` | `<verbatim fabUrl>` |
| `Surface_Cliff` | `terrain_material` | `boreal_taiga` (`dark_granite_cliff`) | `MISSING` (0 / 1) | **P1: Megascans** | `<Mossy Granite Cliff> (Quixel Megascans)` | `gltf` · `4.7★` · `Free` | `<verbatim fabUrl>` |
| `HeroLandmark` | `story_prop` | `SINGLE_HERO` (`stone cairn`) | `MISSING` (0 / 1) | **P1: Megascans** | `<Weathered Stone Cairn> (Quixel Megascans)` | `gltf` · `4.6★` · `Free` | `<verbatim fabUrl>` |

### 4.2 Machine-Readable BOM Report Schema (`bom_report.json`)
```json
{
  "schema_version": 2,
  "biome_id": "boreal_taiga",
  "quixel_seller_ids": ["..."],
  "free_only": true,
  "summary": {
    "total_slots": 7,
    "local_ok": 1,
    "owned_fab": 1,
    "megascans_p1": 3,
    "fallback_p2": 1,
    "missing": 1
  },
  "items": [
    {
      "slot": "Surface_Cliff",
      "matrix_role": "boulders_and_glacial_erratics",
      "biome_tag": "boreal_taiga",
      "archetype_keywords": ["dark_granite_cliff", "granite"],
      "listing_type": "material",
      "coverage": "MISSING",
      "have_count": 0,
      "want_count": 1,
      "source_tier": "P1_MEGASCANS",
      "candidate": {
        "listingId": "...",
        "title": "...",
        "seller": "Quixel Megascans",
        "sellerId": "...",
        "listingType": "material",
        "fabUrl": "https://www.fab.com/listings/...",
        "free": true,
        "limitedTimeFree": false,
        "owned": false,
        "rating": 4.7,
        "ratingCount": 18,
        "installOption": {
          "assetFormat": "gltf"
        }
      },
      "alternates": []
    }
  ]
}
```

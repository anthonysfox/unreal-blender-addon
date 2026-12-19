# Tool & API Reference — AI Biome Composer

Source-verified reference for external MCP bridging, in-editor UE 5.9 ToolsetRegistry tools, PVE APIs, the optional C++ bridge, and call-batching strategies.

---

## 1. External MCP Bridge (`tools/unreal_mcp_bridge.py`)

Bridges stdio MCP clients (Codex, Claude Desktop) to Unreal Editor 5.9's local HTTP MCP server.

- **Invocation:** `python3 tools/unreal_mcp_bridge.py [http://127.0.0.1:8000/mcp]` (or `UNREAL_MCP_URL` env var; default `http://127.0.0.1:8000/mcp`).
- **Security Guard:** `check_local_url()` rejects any host other than `127.0.0.1`, `localhost`, or `::1` because UE 5.9's local MCP server has no authentication.
- **Protocol:** JSON-RPC 2.0, `PROTOCOL_VERSION = "2025-11-25"`, `TIMEOUT_SECONDS = 900.0`.
- **Quirks Handled Automatically:**
  - Strips `io.modelcontextprotocol/*` keys from `params._meta` (`clean_message()`).
  - Returns JSON-RPC `-32601` (`METHOD_NOT_FOUND`) for `server/discover`.
  - Parses both `application/json` and `text/event-stream` SSE payloads (`iter_sse_json()`).
  - Tracks `Mcp-Session-Id` and `MCP-Protocol-Version` headers; on HTTP `404` (`SessionLost`), calls `Bridge._reconnect()` to re-run `initialize` + `notifications/initialized` and retry once.
  - Dispatches non-`initialize` requests with an `id` on daemon worker threads so cancellations can bypass long calls.

---

## 2. In-Editor Toolsets (`unreal.ToolsetRegistry.execute_tool`)

Executed asynchronously on the UE5 Game Thread via `ToolsetAsyncRunner.run(toolset_name, tool_name, payload, on_done)` in `ai_biome_composer/export/ue5_studio_controller.py`.

### A. `FabToolset.FabToolset` (v1.0 — verified in `docs/research/fab_mcp_tools.json`)
All tool responses are wrapped as `{"returnValue": "<JSON-encoded string>"}`. Parse with `ue5_fab_pipeline.parse_tool_json()`.

| Tool Name | Mode | Sign-In | Parameters | Response Fields & Behavior |
|---|---|---|---|---|
| `SearchFabSellers` | Read | No | `sellerName` (req, 3–250 chars), `count` (1–24, def 24), `cursor` | `count`, `nextCursor`, `sellers[]` (`sellerId`, `name`, `description`). Use to resolve `"Quixel"` -> `sellerId` for Megascans filtering. |
| `SearchFabMyLibrary` | Read | **Yes** | `keywords`, `assetFormats`, `sortBy` (`relevance`/`newest`/`oldest`/`name_asc`/`name_desc`), `count` (1–24), `cursor`, `listingTypes`, `categories`, `sellers` (`sellerId` only), `excludedSellers`, `licenses`, `tags`, `addedSince` (ISO-8601), `minAverageRating` (0–5) | `count`, `nextCursor`, `listings[]` (`listingId`, `title`, `seller`, `listingType`, `category`, `assetFormats`, `averageRating`, `ratingCount`, `licenses`, `addedAt`, `isFree`). **Always check user's library before marketplace search.** |
| `SearchFabListings` | Read | No | Same filters as `SearchFabMyLibrary` plus `bFreeOnly` (bool) | `count`, `nextCursor`, `listings[]` (`listingId`, `title`, `seller`, `listingType`, `category`, `assetFormats`, `averageRating`, `ratingCount`, `isFree`, `price` USD). Note: does **not** return `tags`, `description`, or `limitedTimeFree`. |
| `GetFabListingDetails` | Read | **Yes** | `listingId` (req, UUID from search) | Full metadata: `title`, `description`, `seller`, `tags`, `licenses[]` (full pricing), `assetFormats`, `limitedTimeFree`, `freeUntil`, `publishedAt`, `updatedAt`. |
| `InstallFabListing` | Write | **Yes** | `listingId` (req), `assetFormat` (e.g. `"unreal-engine"`), `engineVersion` (e.g. `"5.9"`), `distributionMethod` (`"asset_pack"` \| `"code_plugin"`), `title`, `fileId` | **Fire-and-forget.** Returns `status`: `"handed-to-editor"` \| `"already-in-progress"` \| `"choose-file"` (if `"choose-file"`, returns `files[]` to re-call with `fileId`). |
| `FabSignIn` | Write | No | None (`{}`) | Opens browser sign-in flow; returns `{"status": "browser-opened"}`. |

**Critical Fab Constraints:**
- `sellers` filter requires `sellerId` (from `SearchFabSellers`), **not** a display name.
- `InstallFabListing` is asynchronous inside the editor; wait for Asset Registry additions using Slate post-tick polling (`StudioSession` uses `ADD_POLL_SECONDS`, `ADD_SETTLE_SECONDS`, `ADD_GIVE_UP_SECONDS`).

### B. `PerfToolset.StatsToolset`
- `GetFrameTimings` (`{}`): Returns live frame/game/render/GPU timing metrics. Summarized in `ue5_studio_ui.py` (`median_timings`, `format_timings`).

---

## 3. UE 5.9 Procedural Vegetation Editor (PVE) API

Verified against UE `5.9.0-61469031` in `docs/research/ue_pve_api_check.json` and wrapped in `ai_biome_composer/export/ue5_pve_trees.py`:

- **Subsystem:** `unreal.get_editor_subsystem(unreal.ProceduralVegetationEditorSubsystem)`
- **Key Methods:** `list_assets`, `list_data_assets`, `get_graph`, `create_graph`, `execute_graph`, `get_execution_state`, `cancel_execution`, `get_export_support`, `get_export_settings`, `export`, `export_with_settings`, `get_export_state`, `cancel_export`.
- **Key Structs/Classes:**
  - `PVEExportSupport`: `nanite_foliage_supported`, `nanite_supported`, `nanite_voxels_supported`.
  - `PVEExportAsyncResult`: `is_complete()`, `is_canceled()`, `value`, `error`.
  - `PVEExportState`: `is_exporting`, `is_waiting_for_execution`, `has_result`, `num_nodes`, `num_nodes_done`, `current_node`, `result`.
  - `PVEExportResult`: `succeeded`, `nodes` (`PVEExportedNode`: `node_name`, `status`, `created_assets`, `message`, `warnings`), `warnings`.
  - `PVExportMeshType`: `STATIC_MESH`, `SKELETAL_MESH`.

---

## 4. Optional C++ Bridge (`UPVEParameterBridge`)

Defined in `unreal/AIBiomeComposer/Source/AIBiomeComposerBridge/Public/PVEParameterBridge.h` (opt-in; requires Visual Studio build):

- `SetGraphScalarParam(UPCGGraph* Graph, FName ParamName, float Value) -> bool`
- `SetGraphIntParam(UPCGGraph* Graph, FName ParamName, int32 Value) -> bool`
- `SetGraphBoolParam(UPCGGraph* Graph, FName ParamName, bool Value) -> bool`
- `SetGraphSoftObjectParam(UPCGGraph* Graph, FName ParamName, const FSoftObjectPath& AssetPath) -> bool`

Mutates `UPCGGraph::GetUserParametersStruct()` (`FInstancedPropertyBag`) directly and marks the graph dirty. `ue5_pve_trees.py` (`apply_pve_user_parameters`) uses `unreal.PVEParameterBridge` automatically when compiled and falls back to Python property access otherwise.

---

## 5. Batching & Minimizing MCP Tool Calls

When driving Unreal Engine or Fab from an external agent or script:
1. **Resolve Quixel `sellerId` once per session:** Cache `SearchFabSellers(sellerName="Quixel")` instead of re-querying per biome slot.
2. **Audit local catalog before any Fab call:** Read `Saved/AIBiomeComposer/asset_catalog.json` (`ue5_asset_catalog.load_catalog`) and run `check_bom_gaps()` locally first; only query Fab for missing slots.
3. **Query `SearchFabMyLibrary` with `count=24` and broad keywords once** before running per-slot `SearchFabListings` queries; owned assets avoid license/price ambiguity.
4. **Skip `GetFabListingDetails` unless required:** Only call `GetFabListingDetails` on the top 1–2 shortlisted candidates when you need `tags`, full license terms, or `limitedTimeFree` status—never on all 24 search results.
5. **Batch `InstallFabListing` calls, then settle once:** Trigger `InstallFabListing` for all chosen missing slots together (fire-and-forget), then run a single Asset Registry settle + `reindex_project_catalog()` pass instead of re-indexing after each download.
6. **Batch Unreal Python mutations into one script/call:** When using UE's MCP Python execution tool, combine actor spawns, material parameter updates, and PCG wiring into a single idempotent Python call (e.g., `apply_fab_scene(...)` or `StudioSession` methods) rather than calling separate MCP tools per actor or property.
7. **Avoid unnecessary PCG rebuilds:** `ue5_pcg_scatter.py` stamps `SCATTER_BUILD_VERSION` and slot signatures (`SIGNATURE_TAG`, `SLOTS_TAG`) onto generated graphs so unchanged graphs are reused without recompiling.

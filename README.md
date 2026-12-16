# AI Biome Composer (Blender 5.0 Extension)

Generate complete, non-destructive 3D environments in **Blender 5.0** using **Vercel AI Gateway** (routing to Google Gemini, OpenAI, Anthropic, and more via text prompts + optional reference photos) or built-in offline presets.

## What It Generates

Every generated biome is 100% native, editable Blender data organized inside an `AI_Biome` collection:

- **Real Poly Haven CC0 PBR Textures, 3D Photogrammetry Scans & 360° HDRIs (Free, No Extra API Key)**:
  - Queries Poly Haven's live catalog and lets Vercel AI automatically curate real 2K/1K PBR textures (ground, cliffs, peaks, tree bark, weathered stone) applied with seamless **Box/Triplanar projection** (`Diffuse`, `Roughness`/`ARM`, `Displacement` bump).
  - Auto-downloads & scatters real Poly Haven **3D photogrammetry models** (mossy boulders, rocks, ferns, shrubs, logs) via `.blend`/`.gltf` into a persistent local cache.
  - Auto-downloads matching **360° photographed outdoor HDRIs** for natural reflections & sky fill in Photoreal mode.
- **Hybrid Procedural Tree Generator (Space Colonization + Geometry Nodes)**:
  - Generates mature real-world forest trees (`10.5–15.5m`) via pure-Python Space Colonization (`mathutils.kdtree.KDTree`) and Leonardo's Pipe Model ($r_{\text{parent}}^{2.3} = \sum r_{\text{child}}^{2.3}$) across 6 species silhouettes (`BROADLEAF_DOME`, `JAPANESE_MAPLE`, `CONIFER_SPIRE`, `WEEPING`, `GNARLED_ANCIENT`, `DEAD_SNAG`).
  - Skins curve skeletons non-destructively via `AI_Tree_Skin_GN` with continuous spline-aligned `"bark_uv"` + `nor_gl` normal maps, fluted root-base flares, dense 3D crossed botanical sprig cards (`_sprig_v7.png`), and smooth Convex Hull `"canopy_normal"` transfer while keeping outer forest scattering as unrealized GPU instances.
- **Multi-Species Botanical Groundcover & Poly Haven 3D Scans**:
  - Generates cached `768×768` RGBA botanical cutout + roughness pairs (`broadleaf`, `conifer`, `fern`, `grass`, `herb`, `_sprig_v7.png`) for ankle/knee-height arching 3-segment ferns, wispy grass drifts, low woodland herbs, woody branching shrubs, and weathered fallen mossy logs, blended automatically with curated Poly Haven 3D photogrammetry scans.
- **Closed-Loop AI Vision Critique & Auto-Polish (`Inspect Render & Auto-Polish`)**:
  - Renders a fast `640×360` preview from your scene camera (restoring all user render settings), sends the actual render + optional reference photo to Vercel AI, and automatically refines texture scale, HDRI/sun angle, exposure, fog, water level, prop density/scale, and camera framing while displaying the AI's critique notes.
- **Photoreal vs. Stylized Mode Toggle**:
  - **Photoreal**: Multi-scale PBR terrain (world-space rock strata, Voronoi cliff cracks, ambient occlusion crevice darkening, automatic wet glossy shorelines near water, dynamic roughness & layered bump), branching conifer/broadleaf trees with bark striations, subsurface foliage translucency, per-instance `Object Info` color variation, and `AgX - Medium High Contrast`.
  - **Stylized**: Painterly color bands, clean sculpted canopies & faceted rocks, sunlit top-to-shadow canopy gradients, richer color harmonies, and `AgX - Punchy` look.
  - Flip any existing biome between **Photoreal** and **Stylized** in 1 click using **Re-Apply** (no extra AI call needed).
- **Viewport & Render Optimization (`Fast` | `Balanced` | `Cinematic`)**:
  - **Automatic Geometry Nodes LOD**: Uses `Is Viewport` + `Switch` so the terrain uses a lighter grid (`96`–`160`) and scaled scatter density (`35%`–`85%`) while orbiting smoothly in the viewport, then automatically jumps to full resolution (`180`–`288`) and `100%` prop density on F12 render.
  - **Unrealized GPU Instancing**: Keeps scattered trees/rocks as lightweight instances with zero-cost per-instance shader color variation.
  - **Auto-Optimize Render**: Configures Cycles adaptive sampling, denoising, balanced bounces, indirect firefly clamping, and fast volumetric fog step rates (plus EEVEE volumetric tile optimization).
- **Non-Destructive Geometry Nodes Terrain (`AI_Biome_Terrain`)**:
  - Multi-layer fractal terrain (`FBM`, `RIDGED_MULTIFRACTAL`, `HYBRID_MULTIFRACTAL`, `MULTIFRACTAL`, `HETERO_TERRAIN`) with optional geological terracing and central valley/basin/peak carving.
  - Live modifier sliders (`Size`, `Resolution`, `Height Scale`, `Macro Scale`, `Detail Strength`, `Terrace Steps`, `Terrace Strength`, `Valley Depth`, `Seed`) so you can tweak the landscape anytime.
- **Slope & Elevation PBR Terrain Shader**:
  - Automatically blends lowland ground, midland slopes, steep cliff rock (from surface normal), and high-altitude peaks/snow caps (from stored `biome_height_norm`), plus micro-bump and roughness variation.
- **Procedural Biome Props & Poisson Disk Scattering**:
  - 8 procedural BMesh prop archetypes (`BOULDER`, `ROCK_SPIRE`, `CONIFER_TREE`, `BROADLEAF_TREE`, `SHRUB`, `RUIN_PILLAR`, `DEAD_TREE`, `ICE_CRYSTAL`), 3 random mesh variations per layer, scattered via live Geometry Nodes modifiers with slope and altitude masks.
- **Seamless Distant Horizon Vista Skirt (`AI_Biome_Distant_Horizon`)**:
  - Surrounds the hero terrain tile with a lightweight `96×96` outer mountain/hill ring (`7x–9x` hero tile footprint, interior hero-tile cutout for zero Z-fighting) shaded with biome-matched canopy mottling and `ShaderNodeCameraData` distance-driven aerial perspective dissolving smoothly into the sky.
- **Depsgraph-Aware Auto-Framing Camera, Keepout Bubble & Top-3 Switcher**:
  - Automatically evaluates 24–36 depsgraph candidates across **Hero Landmark (Rule of Thirds)**, **Shoreline Eye-Level**, and **Valley Overlook** using a 15-ray frustum probe, auto-focuses Depth of Field from real raycast hits, clears tall props near the lens via a live Geometry Nodes `Camera Keepout Bubble` (leaving ankle-high groundcover intact), and stores the Top 3 distinct angles for one-click **Cycle Camera** switching in the N-Panel.
- **Blender 5.0–5.3+ Physical Sky, Volumetric Fog, Cloud Gobos & Surface Plane**:
  - Physical sky (`MULTIPLE_SCATTERING` / `NISHITA`) with sun elevation, azimuth, air/dust/ozone scattering, artistic sky tint, and AgX exposure.
  - Wireframe **Volumetric Fog Domain** with valley-hugging height falloff and wispy mist variation.
  - Shadow-only overhead **Cloud Gobo** plane for dappled environmental sunlight.
  - Optional procedural **Water / Lava / Ice** surface plane + auto-framed **Hero Camera** raycasted safely above the terrain.
- **Relight Only Mode**:
  - Keep your terrain and props while asking Vercel AI (with text or a reference photo) to transform the time of day, weather, fog, and lighting mood.
- **Geology-Driven 360° Procedural Rocks & ambientCG / Wikimedia References**:
  - Generates 100% watertight 360° procedural rock boulders, spires, and cliff ledges across 5 geological profiles (`SEDIMENTARY_LAYERED`, `VOLCANIC_BASALT`, `GRANITE_ROUNDED`, `SHARP_SLATE`, `LIMESTONE_KARST`) with real PBR maps (Poly Haven + ambientCG) and up to 3 mood/style reference images (or fetched Wikimedia Commons references).
- **Spatial Composition & Micro-Environment `surface_story`**:
  - Supports live `PATH` / `RIVER` / `RIDGE` splines, `HERO_CLEARING` zones with `SINGLE_HERO` landmark placement, pure-Python hydraulic & thermal terrain erosion, sapling/mature/veteran tree age classes, shared directional wind lean, patchy dry groundcover breaks, decay pockets, and directional shaded moss.
- **Unreal Engine 5 Bridge & NAS Asset Pipeline**:
  - Exports true 16-bit grayscale `heightmap.png`, 8-bit linear `mask_*.png` maps (`path`, `shoreline`, `clearing`, `slope`, `moisture`), exact UE5 landscape scale/location transforms in `layout.json`, `biome_spec.json`, and self-contained UE5 Python importers (`import_to_unreal.py` + `ue5_landscape_material.py`) via the N-Panel or headless `ue5_bridge_worker.py`.
  - Includes a read-only Fab/Megascans NAS indexer (`core/index_nas_assets.py`) and UE5 catalog/PCG scatter wirer (`export/ue5_catalog_wirer.py`).

---

## Installation in Blender 5.0

1. Build (or use the prebuilt) zip archive:
   ```powershell
   python build_zip.py
   ```
   This outputs `dist/ai_biome_composer-1.4.0-blender5.zip`.
2. In **Blender 5.0–5.3+**:
   - Open **Edit → Preferences → Get Extensions**.
   - Click the top-right dropdown (`⌄`) and choose **Install from Disk...**.
   - Select `dist/ai_biome_composer-1.4.0-blender5.zip`.
3. Enable online access (needed for Vercel AI Gateway calls):
   - Go to **Edit → Preferences → System → Network** and check **Allow Online Access**.
4. Configure your Vercel AI Gateway API key:
   - Go to **Edit → Preferences → Add-ons → AI Biome Composer**.
   - Paste your **Vercel AI Gateway API Key** (from your Vercel Dashboard → AI Gateway → API Keys).
   - Pick any model (`google/gemini-2.5-flash`, `google/gemini-2.5-pro`, `openai/gpt-4o`, `anthropic/claude-sonnet-4`, or enter any `provider/model-name` in **Custom Model Override**).
   - Click **Test Vercel AI Connection**.

## Uninstalling

- Open **Edit → Preferences → Add-ons → AI Biome Composer** and click **Uninstall Extension** (includes an option to also clear `AI_Biome` objects from the current scene), **or**
- Open **Edit → Preferences → Get Extensions**, locate **AI Biome Composer**, and click Blender's built-in **Uninstall** button.

---

## Usage

1. In the **3D Viewport**, press `N` to open the sidebar and select the **AI Biome** tab.
2. **Test immediately offline** (no API key needed): pick a preset under **Instant Offline Presets** (e.g. *Misty Basalt Canyon* or *Alpine Lake Dawn*) and click **Apply**.
3. **Generate with Vercel AI**:
   - Enter any environment description (e.g. *"Overcast Scottish highlands with mossy boulders, misty loch, and dramatic sun breaks"*).
   - Optionally select a **Ref Image** (landscape photo or movie still) to match color palette and lighting.
   - Click **Generate Biome (Vercel AI)** (runs asynchronously without freezing Blender).
4. **Iterate fast**:
   - Switch to **Rendered** shading (Cycles or EEVEE) and click **Camera** to inspect the framed shot.
   - Use **Relight Atmosphere (Vercel AI)** to try different times of day/moods without changing your geometry.
   - Click **New Seed** to shuffle terrain & scatter layouts instantaneously.
   - Tweak the terrain or scatter sliders directly in the **Modifiers** tab on `AI_Biome_Terrain`.
   - Use **Export JSON** / **Import JSON** to save and share biome recipes.

---

## Unreal Engine 5 Export & Import Workflow

1. **Export a Pack from Blender (UI or Headless):**
   - **In Blender N-Panel:** Expand **Unreal Engine 5 Export**, choose `Resolution` (`505×505`, `1009×1009`, or `2017×2017`), set `Export Directory`, and click **Export UE5 Pack**.
   - **Headless CLI:**
     ```powershell
     blender --background --python ai_biome_composer/export/ue5_bridge_worker.py -- --prompt "misty fjord coast" --out "C:/ue5_exports/fjord" --res 1009
     blender --background --python ai_biome_composer/export/ue5_bridge_worker.py -- --spec "C:/ue5_exports/fjord/biome_spec.json" --out "C:/ue5_exports/fjord_rebake"
     blender --background --python ai_biome_composer/export/ue5_bridge_worker.py -- --preset ALPINE_LAKE --out "C:/ue5_exports/alpine" --res 505
     ```
2. **One-Click Import in Unreal Engine 5:**
   - Ensure the **Python Editor Script Plugin** is enabled in your UE5 project.
   - Run **Tools → Execute Python Script...** and select `<pack>/import_to_unreal.py` (or run `py "C:/path/to/pack/import_to_unreal.py"` in the UE5 Output Log `Cmd` box).
   - This creates the exact-scale Landscape (`MI_AIBiome_Landscape_Active` wired to your exported masks), water plane, CineCamera, and spline/clearing `TargetPoint` markers.
3. **Optional — Auto-Wire a NAS Fab/Megascans Library & PCG Scatter:**
   - Scan your read-only NAS library once to generate `catalog/asset_catalog.json`:
     ```powershell
     python ai_biome_composer/core/index_nas_assets.py --root Z:\Megascans
     ```
   - In the UE5 Output Log (`Cmd`), preview with `--dry-run` or wire surfaces & PCG scatter directly:
     ```text
     py "C:/path/to/blender-addon/ai_biome_composer/export/ue5_catalog_wirer.py" --biome woodland --dry-run
     py "C:/path/to/blender-addon/ai_biome_composer/export/ue5_catalog_wirer.py" --biome woodland
     ```
   - Drop baked tree Static Meshes into `/Game/BiomeLibrary/<domain>/<biome>/Trees/` and re-run `ue5_catalog_wirer.py` to swap them in for placeholder cones.

4. **AI Biome Composer Studio (dockable Unreal Editor tab):**
   - Open it once from the Output Log (`Cmd`). This builds `/Game/AIBiome/UI/EUW_AIBiomeComposer` and adds **Tools → AI Biome Composer Studio**:
     ```text
     py "C:/path/to/blender-addon/ai_biome_composer/export/ue5_studio_ui.py"
     ```
   - Add `--install-startup` to keep the menu entry after an editor restart (writes a marked block to `<Project>/Content/Python/init_unreal.py`).
   - Add `--verify` for a self-test that writes `<Project>/Saved/AIBiome/studio_verify.json` and `studio_preview.png`; `--verify --scatter` also rebuilds the PCG scatter.
   - **Build it in** picks where a generated biome goes: *A new level* (saved under `/Game/AIBiome/Levels`) or *This level*, which replaces its biome after a second click and leaves your other actors alone. Every biome gets its own material instances in `/Game/AIBiome/<biome>/`.
   - **Change the biome in this level:** *Update Biome* takes a description (needs an AI key), *New Variation* rolls new terrain from the same recipe (no key), and *Back to Previous* undoes up to five versions. Materials, scatter meshes and density are kept, and lighting is kept unless the change altered the atmosphere. Only biomes generated from this tab can be changed this way.
   - **Water and surroundings:** generated lakes and rivers use Unreal's Single Layer Water shading; lava and ice get their own materials. The tile sits in about 8 km of matching land for wide shots and flyovers: water-carved mountains, dune fields with mesas, or cones and lava flows, with far ranges on the horizon. It joins the tile's edge and gets the biome's own trees, boulders and cliffs when you scatter (coasts stay in open water). It has no collision, so it is for looking at, not walking on. Plants that do not suit the recipe are left out, such as trees in a desert. `python tools/make_water_waves.py` regenerates the wave texture.
   - **Each biome picks its own assets** from the whole project by name: a desert takes sand, sandstone and desert rocks, conifer recipes take spruces and pines, and other biomes' assets stay out. If nothing suits a slot, the status line says so. Biomes made in Blender keep the woodland set.
   - **New landscapes arrive planted:** *Generate* scatters what the project has as soon as the land is in, then saves a level made for it. Each kind of land gets its own small things: saplings, ground plants, leaf litter, root patches and fallen branches in woods; pebbles, dead bushes and dry tufts in a desert; rubble on a volcano. Recipes that mention autumn get autumn trees. Plants thin out in steps up to about 200 m instead of stopping in a line, and the ground is tinted like its plants beyond that.
   - **No visible repeats:** generated biomes use their own ground material (`M_AIBiome_Ground`), which cuts every texture into shifted patches, textures cliffs from the side and varies colour at several sizes. `M_AIBiome_Landscape_Auto` and levels that use it are unchanged.
   - **Weather on the ground:** rain, snow and dust on the Sky & Camera tab also wet, whiten or dust the ground, rocks, hills, plants and trees. Plants use copies of their packs' materials in `/Game/AIBiome/Plants` with weather added, read live from Ultra Dynamic Sky; the packs themselves are never changed. The first scatter takes a few minutes while Unreal compiles them, and they are made a few at a time because doing it in one go crashed the graphics driver.
   - **Megascans plants first:** once a project has three or more Megascans meshes for grass, ferns or ground plants, only those are used. Straw-coloured scans are kept apart: a few in green land, half the grass in autumn, all of it in a desert.
   - **API key:** kept in memory until Unreal closes once it has been used, so opening a level does not lose it; it is never written to disk. Clear the box and press a button that uses it to forget it sooner.
   - **Rocks sit in the ground:** boulders and cliffs are turned, tilted and lowered until no edge shows, using the real shape of the mesh and the terrain. Single-material scanned rocks also get a per-biome material that blends the ground up their base. After sculpting under rocks by hand, press *Re-Scatter* to seat them again.
   - **Sky (Sky & Camera tab):** drives [Ultra Dynamic Sky](https://www.fab.com/listings/84fda27a-c79f-49c9-8458-82401fb37cfb), a paid Fab asset you need to own; nothing of it ships here. Describe the sky in words (common ones work without an API key), pick a look, or use the sliders. New biomes get a fitting sky by themselves, and *Update Biome* prompts can change it too. The level's own lights are switched off, not deleted, and *Back to the Level's Own Lights* restores them.
   - **Flyover (Sky & Camera tab):** *Make Flyover* plans a camera flight that keeps clear of the ground and saves it as `LS_<biome>_Flyover`, an ordinary Level Sequence. *Play* shows it through the camera; *Render Video* writes a 1080p MP4 to `Saved/AIBiome/renders` with Movie Render Queue. With Ultra Dynamic Sky, hours can pass during the flight, and rendered snow and rain fill the view. *Follow the valley* flies at about 15 m per second, so a longer flight goes further rather than slower.
   - **Find Missing Assets** (Fab Assets tab) lists free Fab assets for whatever the biome has no match for, checking climate and real size. It only looks at Quixel Megascans and Project Nature. Nothing downloads until you press **Add These & Scatter**, which adds the High quality builds, waits for the import and rebuilds the scatter.
   - The tab needs the **Python Editor Script Plugin** and **Geometry Script**; Fab search and frame timings also need the Fab, Toolset Registry and PerfToolset plugins.

## Unreal Plugin (no Blender needed)

Builds a self-contained `AIBiomeComposer` plugin from the shared `core/` and `export/` code:

```text
python build_unreal_plugin.py --install "C:/path/to/YourUnrealProject"
```

Restart the editor afterwards. The first start downloads a pinned NumPy into the project's `Intermediate/PipInstall`, then **Tools → AI Biome Composer Studio** is there on every start. Edit the code in this repo, not in the project's `Plugins` folder: each install replaces that copy.

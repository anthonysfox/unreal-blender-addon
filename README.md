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

---

## Installation in Blender 5.0

1. Build (or use the prebuilt) zip archive:
   ```powershell
   python build_zip.py
   ```
   This outputs `dist/ai_biome_composer-1.2.1-blender5.zip`.
2. In **Blender 5.0–5.3+**:
   - Open **Edit → Preferences → Get Extensions**.
   - Click the top-right dropdown (`⌄`) and choose **Install from Disk...**.
   - Select `dist/ai_biome_composer-1.2.1-blender5.zip`.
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

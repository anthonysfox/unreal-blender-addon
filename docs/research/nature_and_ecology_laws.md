# Laws of Nature, Geology & Plant Ecology for UE5 Landscape Generation

This reference defines the physical, geological, hydrological, and ecological constraints that prevent procedural UE5 landscapes from looking synthetic. All spatial units use **Unreal Engine centimeters (`cm`)** and **degrees (`deg`)** unless noted as standard climatic units (`°C`, `mm/yr`, `m`). Engineering defaults tuned for PCG are marked `[Heuristic]`.

---

## 1. Macro Climate, Moisture Balance & Altitudinal Zonation

Real-world biome boundaries are controlled primarily by **mean annual temperature (MAT)**, **mean annual precipitation (MAP)**, and **moisture balance** rather than arbitrary regions.

* **Whittaker Climate Space & Moisture Index ($MI = P / PET$):**
  * $MI > 1.0$: Closed-canopy forest biomes dominate.
  * $0.2 < MI < 1.0$: Grasslands, savannas, and open shrublands dominate (moisture stress limits continuous canopy).
  * $MI < 0.2$: Arid deserts dominate (evapotranspiration far exceeds precipitation).
* **Environmental Lapse Rate:** Air temperature drops by approximately **6.5 °C per 1,000 m** (`100,000 cm`) of elevation gain. Ascending a mountain compresses latitudinal biome belts into vertical bands (e.g., temperate forest → subalpine conifer → alpine tundra → bare nival rock/snow).
* **Global Climatic Treeline:** Independent of tree species, trees cease to form closed forest where the growing-season mean soil/air temperature falls to **6.7 ± 0.8 °C** (ranging ~5.5 °C near the equator to ~7.5 °C in temperate zones). Below ~6 °C root-zone temperature, woody tissue synthesis halts.
  * *UE5 Rule:* Never stop trees at a hard horizontal Z-plane. Apply a **treeline ecotone band** (`15,000–35,000 cm` vertical transition `[Heuristic]`) modulated by slope aspect (sun-facing slopes support higher treelines than shaded slopes) and wind exposure, transitioning from full canopy → stunted/krummholz trees → dwarf shrubs → bare scree.
* **Orographic Lift & Rain Shadows:** Windward mountain slopes force moist air upward, cooling it and increasing rainfall (lush vegetation, denser fog). Leeward slopes sit in a dry rain shadow (sparser flora, exposed rock, higher erosion visibility).
* **Ecotones (Biome Transitions):** Natural biomes never meet along sharp borders. Transition widths should span **5,000–20,000 cm** (`50–200 m`) `[Heuristic]`, mixing assets from both adjacent biomes via low-frequency Perlin/Simplex noise masks.

---

## 2. Geomorphology, Erosion & Terrain Weightmaps

Landforms are shaped by **hydraulic erosion** (water carving channels and depositing sediment) and **thermal erosion / mass wasting** (gravity fracturing cliffs and shedding rock). Terrain materials and PCG masks must follow these physical zones:

| Terrain Zone | Typical Slope (`deg`) | Physical Mechanism | Expected Surface & Scatter |
| :--- | :--- | :--- | :--- |
| **Alluvial Basin / Valley Floor** | `0°–8°` | Hydraulic deposition of fine silt, clay, and organic topsoil; highest soil moisture. | Deep soil/grass/moss materials; densest canopy or wetland/riparian flora. |
| **Gentle to Moderate Hillslope** | `8°–25°` | Stable weathered regolith and soil creep; well-drained. | Primary forest/shrubland growth zone; root-stabilized slopes. |
| **Talus / Scree Apron** | `25°–38°` | **Angle of repose** for loose angular rockfall averages **~35°** (30°–38° depending on particle size/angularity). | Loose rockfall, boulders, gravel scree at cliff bases; sparse hardy shrubs/tufts only. |
| **Exposed Bedrock / Cliff Face** | `> 40°–45°` | Exceeds soil retention and angle of repose; gravity strips regolith down to bedrock. | Tri-planar or slope-blended cliff rock material; cliff meshes sunk into slope; zero tall trees. |

* **Talus Sorting Rule:** In real rockfall aprons, **larger boulders roll farther downslope** (higher momentum) while finer gravel/scree stays closer to the cliff base `[Heuristic: invert size gradient away from high-curvature cliff bases]`.
* **Curvature & Flow Masks:**
  * **Convexity (Ridges/Crests):** Thin, wind-scoured, dry soil → exposed rock, lower/stunted vegetation, lighter dry grasses.
  * **Concavity (Gullies/Flow Channels):** Thick soil, trapped water, organic wash → lush ferns, moss, darker wet soil, deadfall accumulation.

---

## 3. How Plants Grow, Compete & Cluster

Uniform random scattering (pure white noise or jittered grids) immediately reads as artificial. Real vegetation obeys biological competition and dispersal rules:

1. **Vertical Ecological Stratification & Canopy Suppression:**
   * Ecosystems organize into discrete tiers: **Emergent / Upper Canopy → Sub-Canopy → Understory Shrubs → Forest Floor / Ground Cover → Deadfall & Leaf Litter**.
   * **Light Competition:** Closed-canopy broadleaf and conifer forests block 80–98% of direct sunlight. Under dense canopy crowns, sun-loving grass dies out and is replaced by **shade-tolerant ferns, mosses, and thick leaf/needle litter**. Conversely, **canopy gaps** (windthrow clearings, forest edges, stream corridors) trigger explosive understory shrub and sapling growth.
2. **Self-Thinning & Asymmetric Competition:**
   * Larger, older trees dominate light and soil nutrients, creating an exclusion zone around their trunks proportional to crown radius (`1.1x–1.5x` canopy bounds `[Heuristic]`).
   * *Global Tree Density Benchmark (Crowther et al., 2015, stems >10 cm DBH):* Highest stem densities occur in **Boreal/Taiga** coniferous stands (narrow crowns, high stem counts), followed by **Tropical Rainforest** and **Temperate** forests, dropping sharply in savannas and arid biomes.
3. **Seed Dispersal & Organic Clustering:**
   * Most plants reproduce locally (gravity, root suckers, short-range wind). This produces **clumped spatial distributions**: a mature "mother" tree surrounded by smaller saplings of the same species, or shrubs grouped into dense patches separated by open clearings.
   * *PCG Implementation Rule `[Heuristic]`:* Drive primary tree/shrub density with multi-octave noise + secondary point-generation passes around hero points (radius `300–1,200 cm`) rather than uniform Poisson disk sampling alone.
4. **Gravitropism & Phototropism vs. Surface Alignment:**
   * **Trees** exhibit strong negative gravitropism (growing vertically against gravity) and phototropism (reaching toward light), even on 25° hillsides. Set PCG normal alignment weight low (`0.05–0.20` `[Heuristic]`).
   * **Shrubs** align moderately (`0.25–0.45` `[Heuristic]`).
   * **Ground cover, grass, moss, leaf litter, and talus rocks** conform closely to terrain normals (`0.75–1.0` `[Heuristic]`).
5. **Ground Debris & Micro-Detail (Breaking the "Clean Floor" Look):**
   * Real ground is never bare material + upright grass. Every biome requires an overlapping debris layer (fallen logs, twigs, bark, pine needles, leaf litter, pebbles, driftwood, or ash/scoria) concentrated at **concavities, tree bases, cliff toes, and shorelines**.

---

## 4. Hydrology, Water Bodies & Shoreline Zonation

Water physically reshapes terrain and creates sharp micro-biomes along its edges:

### A. Rivers & Streams (Leopold & Wolman Channel Patterns)
* **Steep Mountain / Headwater Streams:** Narrow, high-gradient, straight-to-step-pool channels lined with large boulders, cobbles, whitewater rapids, and mossy spray-zone rocks.
* **Braided Rivers (Glacial / High-Sediment Valleys):** Wide, shallow, multi-thread channels splitting around elongated gravel/cobble bars. Active bars are bare stone; older stabilized islands get colonized first at their upstream tips by pioneer shrubs (e.g., young willows).
* **Meandering Lowland Rivers:** Low-gradient, sinuous S-curves.
  * **Outer Bend (Cut Bank):** Fast water erodes a steep, undercut dirt/clay bank with exposed roots and fallen trees.
  * **Inner Bend (Point Bar):** Slow water deposits gently sloping sand, gravel, or pebble beaches colonized by reeds and shrubs.
* **Arid Washes / Arroyos:** Dry sandy/gravelly incised channels that stay dry most of the year, lined with hardy deep-rooted scrub (mesquite, tamarisk, cottonwood) along the banks.
* **Riparian Buffers:** Water corridors sustain lush moisture-loving flora (**willows, alders, cottonwoods, reeds, sedges, ferns**) within **300–5,000 cm** of the water edge—even inside dry grasslands, chaparral, or deserts.

### B. Oceans & Coastlines
* **Intertidal Wet-Rock Band:** Wave splash and tidal range create a darkened, low-roughness (wet) rock/sand zone extending **150–400 cm** vertically above mean water level `[Heuristic]`, transitioning into barnacle/kelp/algae decals near the waterline.
* **Salt-Spray Vegetation Zonation:** Windborne salt kills standard inland trees near exposed coastlines. Vegetation steps back in clear bands from the shore:
  1. Bare wet rock / wet sand (`0–500 cm` from waterline)
  2. Dry sand / shingle / driftwood debris line (`500–2,000 cm`)
  3. Salt-tolerant pioneer dune grasses, sedges, and low wind-sheared coastal scrub (`2,000–6,000 cm`)
  4. Wind-sculpted coastal trees (flagged canopies leaning inland) and full inland forest (`> 6,000 cm`).
* **Shoreline Geometry:** Avoid flat planes clipping straight into uniform terrain. Cliffs drop into wave-cut notches, sea stacks, and boulder talus; sandy beaches have gentle slopes (`2°–8°`) backed by wind-formed dunes.

### C. Lakes & Wetlands
* **Lakes:** Calm margins accumulate fine silt, pebbles, submerged logs, and emergent vegetation rings (cattails, reeds, water lilies) in shallow water (`0–120 cm` depth), transitioning to moist meadow or forest edge.
* **Wetlands / Bogs / Mangroves:** Low-relief basins with high water tables (`0–50 cm` above/below ground); standing dark water, peat/moss hummocks, buttressed/prop roots (mangroves in tropical coasts, cypress knees in warm swamps), and high humidity/low-lying fog.

---

## Sources
1. Whittaker, R. H. (1967 / 1975). *Communities and Ecosystems* — Biome classification by temperature, precipitation, moisture index, and environmental lapse rate (`~6.5 °C / 1,000 m`). Summary reference: https://www.varsitytutors.com/practice/lessons/biology/biome-distribution
2. Körner, C., & Paulsen, J. (2004). "A world-wide study of high altitude treeline temperatures." *Journal of Biogeography*, 31(5), 713–732. https://www.researchgate.net/publication/227903896_World-wide_study_of_high_altitude_treeline_temperatures
3. Crowther, T. W., et al. (2015). "Mapping tree density at a global scale." *Nature*, 525, 201–205. https://cdanfort.w3.uvm.edu/csc-reading-group/crowther-nature-2015.pdf
4. Carson, M. A. (1977). "Angles of repose, angles of shearing resistance and angles of talus slopes." *Earth Surface Processes*, 2(4), 363–380. https://oadoi.org/10.1002/esp.3290020408
5. Leopold, L. B., & Wolman, M. G. (1957). *River Channel Patterns: Braided, Meandering, and Straight*. U.S. Geological Survey Professional Paper 282-B. https://pubs.usgs.gov/publication/pp282B
6. Deussen, O., Hanrahan, P., Lintermann, B., Mech, R., Pharr, M., & Prusinkiewicz, P. (1998). "Realistic modeling and rendering of plant ecosystems." *ACM SIGGRAPH 1998*, pp. 275–286. https://algorithmicbotany.org/papers/ecosys.sig98.html
7. Makowski, M., Hädrich, T., Scheffczyk, J., Michels, D. L., Pirk, S., & Palubicki, W. (2019). "Synthetic silviculture: multi-scale modeling of plant ecosystems." *ACM Transactions on Graphics (SIGGRAPH 2019)*, 38(4), 1–14. https://storage.googleapis.com/pirk.io/papers/Makowski.etal-2019-Synthetic-Silviculture.pdf
8. Epic Games. *PCG Biome Core and Sample Plugins Overview Guide (Unreal Engine 5)*. https://dev.epicgames.com/documentation/unreal-engine/procedural-content-generation-pcg-biome-core-and-sample-plugins-overview-guide-in-unreal-engine
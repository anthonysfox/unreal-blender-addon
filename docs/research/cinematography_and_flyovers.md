# Landscape Cinematography, Lighting & UE5 Sequencer Flyover Rules

This reference translates real-world landscape cinematography and aerial drone discipline into deterministic parameters for Unreal Engine 5 (`CineCameraActor`, `ACineCameraRigRail`, `LevelSequence`, `DirectionalLight`, `SkyAtmosphere`, and `ExponentialHeightFog`). Engineering defaults for UE5 automation are marked `[Heuristic]`.

---

## 1. Path vs. Look-At Separation (Core Flyover Rule)

The #1 cause of robotic AI flyovers is locking the camera's forward vector straight along its movement spline. Real aerial cinematography decouples **translation (flight path)** from **orientation (look-at target)**:

* **UE5 Rig Pattern:** Attach a `CineCameraActor` to an `ACineCameraRigRail` (`CurrentPositionOnRail` animated in Level Sequencer from `0.0` to `1.0`) and drive orientation via **Lookat Tracking Settings** targeting a separate invisible `Actor` (`LookAtTarget`) that either stays fixed on a landmark or glides slowly along its own gentle secondary spline.
* **Approved Trajectory Archetypes:**
  1. **Establishing Reveal (Crane-Up / Crest Push-In):** Camera starts low behind a foreground silhouette (ridge, boulder, or clearing edge) and rises/pushes smoothly forward while the look-at target tilts gently toward the distant vista.
  2. **Parallax Lateral Truck:** Camera moves along a nearly straight horizontal rail parallel to the landscape while the look-at target sits on a midground hero feature (peak, waterfall, river bend), maximizing relative speed separation between foreground, midground, and background.
  3. **Controlled Partial Orbit (45°–120°):** Curved spline arcing smoothly around a hero landmark with the look-at target pinned to the landmark's upper-third mass. Never execute full 360° spins unless specifically requested.
  4. **Leading-Line River / Valley Glide:** Camera follows a smoothed, low-curvature offset of a river or canyon spline (never hugging sharp micro-bends) while looking **15,000–40,000 cm ahead** along the channel `[Heuristic]`.

---

## 2. Movement Discipline, Pacing & Speed Formulas

* **One Dominant Move Per Shot:** Combine at most one primary translation and subtle look-at tracking. **Never stack simultaneous zoom + roll + fast pan + altitude oscillation**—it feels artificial and triggers motion sickness.
* **Keep Horizon Level:** Lock camera roll (`0°`) across all landscape flyovers unless explicitly mimicking banked aircraft flight.
* **Easing & Shot Duration `[Heuristic]`:**
  * Shot length: **6–12 seconds** at **24 fps** (`144–288` frames).
  * Curve interpolation: Prefer **linear** velocity for seamless aerial cuts, or gentle **cubic ease-in/ease-out** only for single standalone showcase clips. Avoid aggressive speed ramps.
* **Altitude-Scaled Speed Formula `[Heuristic]`:** Perceived ground speed scales inversely with altitude and directly with focal length. Keep camera velocity proportional to Height Above Ground Level ($H_{\text{AGL}}$ in `cm`):
  * **Low Ground / Forest Floor (`H = 150–400 cm`):** `80–250 cm/s` (`0.8–2.5 m/s`)
  * **Low Canopy / River Glide (`H = 600–2,000 cm`):** `300–800 cm/s` (`3–8 m/s`)
  * **Mid-Aerial Vista (`H = 2,500–8,000 cm`):** `800–2,000 cm/s` (`8–20 m/s`)
  * **High Establishing Aerial (`H > 10,000 cm`):** `2,000–4,500 cm/s` (`20–45 m/s`)
  * *Telephoto Damping:* If `focal_length_mm >= 50`, multiply translation speed by `35 / focal_length_mm` to prevent background strobing.

---

## 3. Composition, Depth & Full-Frame Lens Presets

Configure `CineCameraActor` with a **35mm Full-Frame Sensor (`36.0 mm × 20.25 mm`, 16:9)** or **2.39:1 Anamorphic crop (`36.0 mm × 15.06 mm`)**.

* **Three-Layer Depth Rule:** Every camera start and end frame must read clearly across three depth planes:
  1. **Foreground (`300–2,500 cm`):** Darkened rock outcrop, grass bank, tree framing edge, or ridge shoulder (establishes scale and parallax).
  2. **Midground (`2,500–25,000 cm`):** Primary subject (river bend, waterfall, forest valley, canyon wall).
  3. **Background (`> 25,000 cm`):** Atmospheric mountain silhouettes or ocean horizon softened by `SkyAtmosphere` aerial perspective.
* **Rule of Thirds & Horizon Placement:** Never bisect the frame at 50/50. Place the horizon near the **lower third** (emphasizing dramatic sky/clouds/peaks) or **upper third** (emphasizing foreground rivers, canyons, and foliage detail).

| Preset | Focal Length (`mm`) | Aperture (`f-stop`) | Height Above Terrain (`cm`) | Best Use Case |
| :--- | :--- | :--- | :--- | :--- |
| `grounded_wide_establishing` | `24` | `f/8.0` | `170` | Human eye-level immersion; wide valley or forest clearing. |
| `low_hero_reveal` | `21` | `f/11.0` | `85–120` | Dramatic foreground rocks/water leading into cliffs or peaks. |
| `cinematic_aerial_standard` | `35` | `f/5.6` | `1,500–5,000` | Natural perspective drone flyover without wide-angle edge distortion. |
| `compressed_telephoto_vista` | `85` | `f/4.0–f/5.6` | `500–4,000` | Compresses distant mountain ridges and atmospheric fog layers; emphasizes monumental scale. |

* **Focus Distance:** For wide/aerial shots, focus at hyperfocal distance or bind `ManualFocusDistance` to the distance to `LookAtTarget` (clamped `>= 500 cm` so the scene never blurs unintentionally).

---

## 4. Physically Based Lighting & Atmosphere (UE5)

UE5 lighting must obey real-world **Physically Based Lighting (PBL)** relationships rather than arbitrary intensity multipliers.

* **Lux-to-Exposure Calibration Formula:**
  $$EV_{100} = \log_2\!\left(\frac{\text{Lux}}{\pi}\right)$$
  * Direct bright midday sun (`100,000–120,000 Lux`) corresponds to `EV100 ≈ 15`.
  * Set `SkyLight` Mobility to **Movable** and enable **Real Time Capture** so shadowed areas receive accurate sky-bounce color instead of turning black.
  * Set `DirectionalLight` **Atmosphere Sun Light** to `true`. Remember only light **rotation** (`Pitch`, `Yaw`) affects sunlight; world translation is ignored.
* **Cross-Lighting Rule for Terrain Relief:** Flat overhead midday light (`Pitch = -75° to -90°`) erases terrain micro-relief and makes heightmaps look smooth and fake. Default landscape renders to **cross-lighting or 3/4 backlighting** (`Pitch = -8° to -28°`, sun yaw `60°–120°` off the camera look-at vector) so ridges, dunes, and foliage cast long sculptural shadows.
* **Aerial Perspective (`SkyAtmosphere` + `ExponentialHeightFog`):**
  * Enable **Support Sky Atmosphere Affecting Height Fog** in Project Settings so distant fog automatically tints from the physical sky instead of a flat single color.
  * For **Volumetric Fog**, keep `ScatteringDistribution` around `0.5–0.75` for golden-hour god rays when looking toward the sun, or `0.1–0.3` for even side-lit mist (at `0.9` light scatters almost strictly forward). Note that Volumetric Fog ignores `StartDistance` and `FogMaxOpacity`—control near-camera haze via `FogDensity` and `FogHeightFalloff`.

### Reference UE5 Lighting Presets

| Mood Preset | Sun Intensity (`Lux`) | Sun Pitch (`deg`) | Color Temp (`K`) | Source Angle (`deg`) | Fog Density | Volumetric Fog | `PostProcess` `EV100` (`Min / Max`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `golden_hour_crosslit` | `25,000` | `-10` to `-16` | `3,500` | `0.8` | `0.014` | `true` | `9.5 / 11.5` |
| `crisp_morning` | `55,000` | `-22` to `-30` | `4,800` | `0.535` | `0.010` | `true` | `11.0 / 13.0` |
| `clear_midday` | `110,000` | `-50` to `-60` | `5,800` | `0.535` | `0.004` | `false` | `13.5 / 15.5` |
| `overcast_moody` | `12,000` | `-40` | `6,800` | `4.5` | `0.025` | `true` | `8.0 / 10.0` |
| `blue_hour_twilight` | `1,200` | `-2` to `2` | `7,500` | `1.5` | `0.020` | `true` | `4.5 / 6.5` |

---

## 5. Automated Clearance & Horizon-Seam Safety Rules `[Heuristic]`

Before finalizing any `CineCameraRigRail` spline in Python, run deterministic geometry checks along sampled points (every `100 cm` along the rail):

1. **Terrain Clearance Check:** Line-trace downward from every spline sample point. Enforce `camera_z >= terrain_z + min_agl_cm` (`min_agl_cm >= 80 cm` for low hero shots, `>= 150 cm` for standard ground shots).
2. **Foliage & Mesh Collision Sphere:** Sweep a `150 cm` radius sphere along the flight spline against placed static meshes/PCG instances. If an obstacle intersects the path or sits within `min_foreground_clearance_cm` (`250–500 cm`) directly along the look-at ray, either offset the spline upward/laterally or mark a PCG camera-corridor exclusion spline so leaves never clip the lens.
3. **Horizon-Edge Protection:** Compute the horizontal ray from camera start/end poses along the camera frustum edges (`±HFOV/2`). Never aim the camera where the bare edge of the landscape tile falls inside the frustum without either:
   * Intervening terrain ridges blocking line-of-sight,
   * Dedicated **distant backdrop meshes** placed outside the playable tile, or
   * Ocean water plane extending to the far clip / fog horizon.

---

## Sources
1. Epic Games. *Physical Based Lighting Fundamentals* (EV100 / Lux calibration & 18% gray workflow). https://dev.epicgames.com/community/learning/tutorials/VLkWq/unreal-engine-physical-based-lighting-fundamentals
2. Epic Games. *Exponential Height Fog & Volumetric Fog in Unreal Engine*. https://dev.epicgames.com/documentation/unreal-engine/exponential-height-fog-in-unreal-engine
3. Epic Games. *Cinematic Cameras in Unreal Engine (`CineCameraActor`)*. https://dev.epicgames.com/documentation/unreal-engine/cinematic-cameras-in-unreal-engine
4. Epic Games. *`ACineCameraRigRail` API Reference (Unreal Engine 5.9)*. https://dev.epicgames.com/documentation/en-us/unreal-engine/API/Plugins/CineCameraRigs/ACineCameraRigRail
5. EV100 physical lighting calibration formula ($EV_{100} = \log_2(\text{Lux}/\pi)$, real-time SkyLight capture). https://dev.to/taku25/balancing-physically-accurate-lighting-and-symbolic-vfx-in-unreal-engine-3fn3
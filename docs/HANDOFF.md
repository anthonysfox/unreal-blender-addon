# AI Biome Composer — P0 handoff, 2026-12-19

**P0 visual verification is complete. P1 is on hold.** Read AGENTS.md first.
Use low-usage mode. Prefer one local check, short failure summaries and targeted
source lookups. Avoid autonomous review loops and subagents.

## Current setup

- UE 5.9.0-61469031 on Win64, project `~/OneDrive/Documents/Unreal Projects/CodexBuilding`.
- Unreal MCP starts at `http://127.0.0.1:8001/mcp`. Port 8000 belongs to Blender.
  The repository bridge still defaults to 8000, so supply 8001 explicitly when using it directly.
- Project plugin installed in `Plugins/AIBiomeComposer`. The editor installed NumPy 2.5.5.
  PVE and experimental Nanite Foliage are enabled. Both assembly and voxel support returned true.
  Ultra Dynamic Sky is absent. Native lighting is available.
- P0 changes are uncommitted. Preserve local work. Studio, critique, sky and PVE fixes were
  synced to the installed plugin. An earlier targeted offline run passed 113 tests.

## Recheck locally

Run from the repository root with CodexBuilding open and idle. Use Python 3.10+.
If the Windows Python alias fails, use `& "$HOME/AppData/Local/Python/pythoncore-3.14-64/python.exe"`
in place of `python` in PowerShell.

```powershell
python tools/verify_ue5.py --p0
python tools/verify_ue5.py --p0 --smoke --verbose
```

The first command checks the installed Studio session, NumPy worker discovery,
PVE flags and tree availability, transient PCG graph connections, MRQ subsystem
and frame timing callbacks. The optional smoke check generates a temporary Alpine Lake
pack and tests local capture with a simulated vision response. Keep the level viewport
in front or capture can time out after 20 seconds. No AI requests or saved UE assets.
Exit codes are 0 for success, 1 for failed checks and 2 for setup or connection errors.
The script reads only new matching records from the project log. Use `--project` for
a different project directory and `--url` for a different loopback MCP endpoint.

## P0 verification results

P1 remains on hold. The user authorized Unreal-generated P0 test assets in
`/Game/AIBiome/` and its corresponding external actor and object folders only.
Preserve unsaved work. Keep paid acquisition and external vision requests out of tests.

- Studio compiled and bound. Both PVE sample trees baked. A fresh Alpine Lake
  import saved its recipe and applied the season without manual recovery.
- Single tile `alpine_lake_dawn_3` has 77 PCG trees and 7,996 distant trees.
  The verified two-second video is in the project under
  `Saved/AIBiome/renders/P0_verified/alpine_lake_dawn_3_flyover.mp4`.
- The 1 km `alpine_lake_dawn_2` map reopened with 85 of 339 foliage actors loaded.
  The foliage guard loads missing actors, verifies residency before native writes,
  and releases only its own requests. Two updates across a reload each produced
  7,797 distant trees. The saved map has 2,540 macro trees. Moving the editor
  camera west to east replaced 31,450 western plants with 13,324 eastern plants.
- Previews in `Saved/Screenshots/WindowsEditor/` include `P0_SingleSaved.png`,
  `P0_ReloadWest.png`, `P0_ReloadEast.png` and `P0_GroundSaved.png`.
  Streaming was verified in the editor only. Fab authentication and live installation remain unverified.
- At the same ground-level camera on `alpine_lake_dawn_3`, shoreline tuning increased
  fallback plant instances within 5 m of the target from 8 to 13 and across the tile
  from 3,695 to 4,429. All 4,429 plant origins were above lake level. Compare
  `alpine_lake_dawn_3_ground_v23.png` (before) and `alpine_lake_dawn_3_shore_patches.png`
  (after) in the screenshot folder above.
- The foreground patch filled in, but bare soil remains between groups. The fallback
  repeats the same PVE tip cluster. Visual verification covered one shoreline viewpoint.
  All 15 targeted scatter and streaming regression tests passed after tuning.
- 90 targeted offline tests passed with UE Python 3.13 and the project's NumPy.

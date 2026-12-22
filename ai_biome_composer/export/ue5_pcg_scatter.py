"""PCG scatter graph builder for AI Biome Composer landscapes (UE 5.9, PCG plugin).

Loaded by ``ue5_catalog_wirer.py`` from its own folder. It owns, per imported landscape:

  * ``/Game/AIBiome/<slug>/PCG_<slug>_Scatter``  a PCG graph rebuilt idempotently whenever
    its build version or inputs (slot meshes, water level, path mask, projection) change
  * a ``PCGVolume`` actor ``AI_Biome_<slug>_PCG_Scatter`` tagged ``AIBiome:<slug>`` over the landscape,
    so ``import_to_unreal.py`` removes it with the rest of that landscape on a re-import

Graph, one branch per slot (TreeMeshes, CliffMeshes, BoulderMeshes, DebrisMeshes, GrassMeshes):

    Get Landscape Data (tag AIBiome:<slug>) -> Surface Sampler (unbounded, per-slot density)
      -> Difference (Mask_Path texture, below-water box) -> Density Filter (keep >= 0.5)
      -> Normal To Density (Set) -> Density Filter (slope window)
      -> Transform Points (yaw, scale, sink) -> Self Pruning -> Static Mesh Spawner

Boulders and cliffs are seated by ``ue5_rock_placement.py`` instead: their branch is Create Points (exact
transforms) -> Difference (path) -> Static Mesh Spawner, one per mesh. Re-scatter after sculpting under them.

Each slot's meshes are written straight into its Static Mesh Spawner's weighted entries
(PCG graph parameters cannot hold mesh arrays from Python), so a slot change means re-running
the wirer, which rebuilds the graph and regenerates in seconds.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import random
import sys
from pathlib import Path
from typing import Any

SCATTER_BUILD_VERSION = "23"
SOLID_SLOTS = {"TreeMeshes", "CliffMeshes", "BoulderMeshes", "DeadwoodMeshes"}
MACRO_SLOTS = ("TreeMeshes", "CliffMeshes", "BoulderMeshes")
MICRO_SLOTS = (
    "LitterMeshes", "DeadwoodMeshes", "ScrubMeshes", "ShrubMeshes", "DebrisMeshes",
    "PebbleMeshes", "LeafMeshes", "ReedMeshes", "FernMeshes", "PlantMeshes", "GrassMeshes",
)
VALLEY_DETAIL_SLOTS = (
    "ShrubMeshes", "ScrubMeshes", "DeadwoodMeshes", "LitterMeshes", "DebrisMeshes",
    "PebbleMeshes", "LeafMeshes", "ReedMeshes", "FernMeshes", "PlantMeshes", "GrassMeshes",
)
PARTITIONED_HALF_EXTENT_CM = 15000.0   # >= 300 m landscape width triggers Macro/Micro split
GROUND_DETAIL_DEFAULT_RADIUS_CM = 14000.0
MICRO_DEFAULT_CULL_DISTANCE = (9000, 13000)
SIGNATURE_TAG = "AIBiome.ScatterSignature"
SLOTS_TAG = "AIBiome.ScatterSlots"   # what the graph was built from; seated rocks have no sampler to read it back from
CONTENT_ROOT = "/Game/AIBiome"
ACTOR_TAG_PREFIX = "AIBiome:"
SLOT_ORDER = ("TreeMeshes", "CliffMeshes", "BoulderMeshes", "LitterMeshes", "DeadwoodMeshes", "ScrubMeshes", "ShrubMeshes",
              "DebrisMeshes", "PebbleMeshes", "LeafMeshes", "ReedMeshes", "FernMeshes", "PlantMeshes", "GrassMeshes")
WEIGHT_UNIT = 60                     # per-asset weight, split evenly across its variants (60 = lcm 1..6)
WATER_MARGIN_CM = 15.0               # points this close above the water plane count as underwater
TREE_WATER_MARGIN_CM = 150.0         # keep tall trees back off flood sandbars so reeds/cobbles own the shoreline
PATH_KEEP_THRESHOLD = 0.5            # density after subtracting the path mask
THINNED_SLOTS = ("FernMeshes", "PlantMeshes", "GrassMeshes")   # these thin out at the tile edge, where the sparser land begins

# Per-slot scatter rules. density = points per m^2 before filtering; normal_z = allowed window of
# the landscape normal's Z (1 = flat); extent = half-size of a point for self-pruning (cm);
# sink = Z offset along the point's up axis (cm); upright = ignore the landscape tilt.
# tiers = (share of the plants, distance where they start to fade, distance where they are gone) in cm. Cover thins out
# bit by bit that way instead of ending in a line. Measured in the lake scene: drawing all of it costs under 1 ms.
SLOT_RULES: dict[str, dict[str, Any]] = {
    "TreeMeshes": {"density": 0.036, "normal_z": (0.77, 1.0), "extent": 155.0, "scale": (0.75, 1.40),
                   "sink": (-25.0, -8.0), "looseness": 1.1, "self_prune": True, "tilt_deg": 0.0,
                   "cull_distance": (0, 0), "cast_shadow": True, "affect_distance_field": True,
                   "wpo_disable_distance": 6000, "visible_in_ray_tracing": True,
                   "affect_dynamic_indirect_lighting": True, "collision": True,
                   "water_margin_cm": TREE_WATER_MARGIN_CM,
                   "upright": True, "avoid_path": True, "avoid_water": True, "seed": 1101},
    "CliffMeshes": {"density": 0.0088, "normal_z": (0.0, 0.72), "extent": 320.0, "scale": (0.55, 1.15),
                    "sink": (-180.0, -80.0), "looseness": 1.2, "self_prune": True, "tilt_deg": 8.0,
                    "cull_distance": (0, 0), "cast_shadow": True, "affect_distance_field": True,
                    "wpo_disable_distance": 0, "visible_in_ray_tracing": True,
                    "affect_dynamic_indirect_lighting": True, "collision": True,
                    "upright": False, "avoid_path": True, "avoid_water": False, "seed": 2203},
    "BoulderMeshes": {"density": 0.045, "normal_z": (0.68, 1.0), "extent": 85.0, "scale": (0.55, 1.85),
                      "sink": (-45.0, -15.0), "looseness": 1.6, "self_prune": True, "tilt_deg": 14.0,
                      "cull_distance": (0, 0), "cast_shadow": True, "affect_distance_field": True,
                      "wpo_disable_distance": 0, "visible_in_ray_tracing": True,
                      "affect_dynamic_indirect_lighting": True, "collision": True,
                      "gap_layers": ((0.008, 450.0, 0.8, 1.6),),
                      "upright": False, "avoid_path": True, "avoid_water": False, "seed": 3307},
    "DebrisMeshes": {"density": 0.35, "normal_z": (0.93, 1.0), "extent": 38.0, "scale": (0.75, 1.35),
                     "sink": (-16.0, -6.0), "looseness": 1.3, "self_prune": True, "tilt_deg": 5.0,
                     "cull_distance": (9000, 14000), "cast_shadow": False, "affect_distance_field": False,
                     "wpo_disable_distance": 0, "visible_in_ray_tracing": False,
                     "affect_dynamic_indirect_lighting": False,
                     "gap_layers": ((0.012, 340.0, 0.75, 1.55),),
                     "upright": False, "avoid_path": True, "avoid_water": True, "seed": 4409},
    "FernMeshes": {"density": 0.9, "normal_z": (0.78, 1.0), "extent": 28.0, "scale": (0.70, 1.25),
                   "sink": (-6.0, -2.0), "looseness": 1.1, "self_prune": True, "tilt_deg": 8.0,
                   "cull_distance": (6000, 9000), "tiers": ((0.5, 7000, 11000), (0.5, 13000, 20000)), "cast_shadow": False, "affect_distance_field": False,
                   "wpo_disable_distance": 3500, "visible_in_ray_tracing": False,
                   "affect_dynamic_indirect_lighting": False,
                   "gap_layers": ((0.006, 240.0, 0.7, 1.4),),
                   "upright": False, "avoid_path": True, "avoid_water": True, "seed": 4951},
    "GrassMeshes": {"density": 6.0, "normal_z": (0.73, 1.0), "extent": 13.5, "scale": (1.05, 1.55),
                    "sink": (-4.0, -1.0), "looseness": 1.0, "self_prune": False, "tilt_deg": 7.0,
                    "cull_distance": (6000, 9000),
                    "tiers": ((0.45, 5500, 8500), (0.30, 9000, 13500), (0.25, 14000, 21000)), "cast_shadow": False, "affect_distance_field": False,
                    "wpo_disable_distance": 3000, "visible_in_ray_tracing": False,
                    "affect_dynamic_indirect_lighting": False,
                    "clearing_gaps": True, "gap_layers": ((0.003, 130.0, 0.7, 1.2),),
                    "upright": False, "avoid_path": True, "avoid_water": True, "seed": 5501},
}


def _small(density: float, normal_z: tuple[float, float], extent: float, scale: tuple[float, float], sink: tuple[float, float],
           cull: tuple[int, int], seed: int, **more: Any) -> dict[str, Any]:
    """Rule for a smaller prop; only what differs from the usual has to be given."""
    return {"density": density, "normal_z": normal_z, "extent": extent, "scale": scale, "sink": sink, "looseness": 1.4,
            "self_prune": True, "tilt_deg": 5.0, "cull_distance": cull, "cast_shadow": False, "affect_distance_field": False,
            "wpo_disable_distance": 3000, "visible_in_ray_tracing": False, "affect_dynamic_indirect_lighting": False,
            "upright": False, "avoid_path": True, "avoid_water": True, "seed": seed, **more}


SLOT_RULES.update({
    "ShrubMeshes": _small(0.06, (0.80, 1.0), 85.0, (0.8, 1.6), (-8.0, -3.0), (15000, 22000), 1601, upright=True, cast_shadow=True,
                          gap_layers=((0.005, 500.0, 0.7, 1.5),)),
    "ScrubMeshes": _small(0.035, (0.80, 1.0), 80.0, (0.35, 0.95), (-12.0, -4.0), (15000, 22000), 1709, upright=True, cast_shadow=True,
                          gap_layers=((0.005, 600.0, 0.7, 1.6),)),
    "DeadwoodMeshes": _small(0.014, (0.84, 1.0), 130.0, (0.7, 1.35), (12.0, 26.0), (12000, 18000), 1811, lay=True, cast_shadow=True, collision=True),
    "LitterMeshes": _small(0.25, (0.82, 1.0), 35.0, (1.1, 2.2), (-0.4, 0.2), (7000, 11000), 1907),
    "PebbleMeshes": _small(0.9, (0.74, 1.0), 9.0, (0.10, 0.34), (-4.0, -1.0), (6000, 9000), 4201, self_prune=False, tilt_deg=25.0,
                           avoid_water=False, tiers=((0.6, 4500, 7500), (0.4, 10000, 15000)), gap_layers=((0.006, 320.0, 0.7, 1.6),)),
    "LeafMeshes": _small(0.45, (0.80, 1.0), 45.0, (0.40, 0.75), (0.0, 1.0), (6000, 9000), 4603, self_prune=False, tilt_deg=1.0),
    "ReedMeshes": _small(1.4, (0.76, 1.0), 32.0, (0.75, 1.35), (-8.0, -2.0), (14000, 22000), 4817,
                         upright=True, avoid_water=False, water_band=(-18.0, 115.0),
                         tiers=((0.6, 6000, 10500), (0.4, 11000, 18000)), gap_layers=((0.015, 220.0, 0.7, 1.5),)),
    "PlantMeshes": _small(1.0, (0.78, 1.0), 18.0, (0.8, 1.5), (-3.0, 0.0), (6000, 9000), 5107,
                          tiers=((0.6, 4500, 7500), (0.4, 9000, 14000)), gap_layers=((0.010, 300.0, 0.7, 1.5),)),
})
# Engine proxy for an empty Trees folder: the 100 cm cone stretched to a ~3.5 m x 10 m conifer.
TREE_PROXY_MESH = "/Engine/BasicShapes/Cone"
TREE_PROXY_SCALE = ((3.0, 3.0, 8.0), (4.0, 4.0, 12.0))

_SLOT_TO_BUCKET = {
    "TreeMeshes": "canopy_trees",
    "ShrubMeshes": "shrubs",
    "ScrubMeshes": "shrubs",
    "BoulderMeshes": "boulders_and_outcrops",
    "CliffMeshes": "boulders_and_outcrops",
    "GrassMeshes": "ground_cover",
    "FernMeshes": "ground_cover",
    "PlantMeshes": "ground_cover",
    "ReedMeshes": "ground_cover",
    "DebrisMeshes": "ground_debris",
    "DeadwoodMeshes": "ground_debris",
    "LitterMeshes": "ground_debris",
    "LeafMeshes": "ground_debris",
    "PebbleMeshes": "ground_debris",
}


# Ground-layer tuning applied over the biome matrix, so beds overlap instead of dotting bare soil.
BIOME_RULE_OVERRIDES: dict[str, dict[str, dict[str, Any]]] = {
    "temperate_deciduous_forest": {
        # Grass grows up to this multiple of a tree's footprint (1.8 elsewhere), which left most of the floor bare.
        "TreeMeshes": {"canopy_halo": 1.3},
        "GrassMeshes": {"density": 7.0, "scale": (1.3, 1.7), "gap_layers": ((0.0015, 110.0, 0.6, 1.1),),
                        "tiers": ((0.45, 10000, 14000), (0.30, 13000, 17000), (0.25, 16000, 20000))},
        # The sampler places at most one point per 2 * extent * (1 + looseness) square, so a large extent
        # caps the density before self-pruning (extent * bounds_multiplier) ever does.
        "FernMeshes": {"density": 1.2, "extent": 24.0, "scale": (1.0, 1.7), "gap_layers": ((0.003, 200.0, 0.6, 1.1),),
                       "tiers": ((0.5, 11000, 15000), (0.5, 15000, 20000))},
        "ShrubMeshes": {"density": 0.065, "extent": 70.0, "scale": (0.75, 1.35), "gap_layers": ((0.004, 350.0, 0.8, 1.6),)},
        "LitterMeshes": {"density": 0.45, "extent": 22.0, "cull_distance": (12000, 16000)},
        # Flat leaf mats rest on the soil.
        "LeafMeshes": {"density": 0.8, "extent": 18.0, "sink": (-0.3, 0.2), "cull_distance": (12000, 16000)},
        "DeadwoodMeshes": {"density": 0.035, "extent": 90.0},
    },
}
# Megascans branches and stumps are authored the way they rest, unlike upright PVE branches.
SCANNED_DEADWOOD_RULE = {"lay": False, "upright": False, "tilt_deg": 4.0, "sink": (-2.0, 0.0)}


REFERENCE_LOD_SCALES = {"GrassMeshes": 1.65, "FernMeshes": 1.75, "LeafMeshes": 1.4, "LitterMeshes": 1.4}


# Phase 4G.2b probes proved 2.8/3.0 LOD scales and wpo_disable_distance=0 gave no
# visible gain in wide_establishing while costing ~9 FPS on stream_bank. Keep the
# proven reference LOD/WPO budgets and fight sub-pixel thinning via opacity clip.
RICH_COVER_LODS = {"GrassMeshes": 1.65, "FernMeshes": 1.75}
RICH_COVER_WPO_DISABLE_CM = {slot: SLOT_RULES[slot]["wpo_disable_distance"] for slot in RICH_COVER_LODS}
RICH_COVER_CLIP_VALUES = {"GrassMeshes": 0.14, "FernMeshes": 0.18}


# Sampler demand and two overlapping cull intervals per existing size tier (cm).
# Separate endpoints also work with opaque materials that lack a distance fade.
_RICH_COVER = {
    "GrassMeshes": (1.18, (1500, 3000), (4200, 7200)),
    "FernMeshes": (1.15, (1800, 3500), (4800, 8000)),
    "LeafMeshes": (1.25, (1000, 2200), (3200, 5500)),
    "LitterMeshes": (1.30, (800, 1500), (2600, 4200)),
}


def tune_reference_groundcover(branches: list[dict[str, Any]], *, rich: bool = False) -> None:
    """Adjust only the reference tile, preserving tier shares and plant heights."""
    # Measured post-filter densities were 2.06 and 0.55 per m². Smaller
    # sampler cells keep the increased requests below one point per cell.
    cover = {"GrassMeshes": (1.55, 11.0), "FernMeshes": (1.80, 19.0)}
    for branch in branches:
        slot = branch["slot"]
        if slot in REFERENCE_LOD_SCALES:
            branch["instance_lod_distance_scale"] = REFERENCE_LOD_SCALES[slot]
        if slot in cover:
            factor, extent = cover[slot]
            branch.update(density=round(branch["density"] * factor, 6), extent=extent)
            start, end = branch["cull_distance"]
            branch["cull_distance"] = (start + 2500, end + 3000)
        elif slot in ("LeafMeshes", "LitterMeshes"):
            branch["cull_distance"] = (9500, 13000)
            if slot == "LeafMeshes":
                branch.update(density=round(branch["density"] * 1.2, 6),
                              scale=tuple(tuple(v * 1.45 for v in xyz) for xyz in branch["scale"]),
                              sink=(0.65, 1.15), tilt_deg=0.0, upright=False)
        if rich and slot in RICH_COVER_LODS:
            branch.update(
                instance_lod_distance_scale=RICH_COVER_LODS[slot],
                wpo_disable_distance=RICH_COVER_WPO_DISABLE_CM[slot],
            )
        if rich and slot in _RICH_COVER:
            boost, near, far = _RICH_COVER[slot]
            density = branch["density"] = round(branch["density"] * boost, 6)
            # One sample per cell at most. Keep physical extents and exclusion
            # widths intact, tightening only the sampling grid where necessary.
            if density > 0:
                limit = 50 / (branch["extent"] * density ** .5) - 1
                branch["looseness"] = max(0.0, min(branch["looseness"], limit))
            start, end = branch["cull_distance"]
            branch["cull_distance"] = (start + near[0], end + near[1])
            branch["far_cull_distance"] = (start + far[0], end + far[1])


def _load_biome_rules() -> Any | None:
    name = "aibiome_core_biome_rules"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[1] / "core" / "biome_rules.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def biome_slot_rules(biome_id: str | None, base_rules: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Derive per-slot PCG scatter rules from ai_biome_composer/core/biome_rules_matrix.json for `biome_id`."""
    out = {slot: dict(rule) for slot, rule in (base_rules or SLOT_RULES).items()}
    if not biome_id:
        return out
    br = _load_biome_rules()
    if br is None:
        return out
    layer_map = br.biome_layer_map(biome_id)
    for slot, rule in out.items():
        rule.setdefault("bounds_multiplier", 1.0)
        rule.setdefault("align_to_normal", 0.1 if rule.get("upright") else 0.7)
        rule.setdefault("canopy_suppress", slot == "GrassMeshes")
        bucket = _SLOT_TO_BUCKET.get(slot)
        mat_layer = layer_map.get(bucket) if bucket else None
        if not mat_layer:
            continue
        dens_100 = float(mat_layer.get("density_per_100m2") or 0.0)
        raw_per_m2 = br.density_per_100m2_to_per_m2(dens_100)
        if slot == "TreeMeshes":
            rule["density"] = round(max(0.002, min(0.08, raw_per_m2 * 3.5)), 6) if raw_per_m2 > 0 else 0.0
        elif slot in ("ShrubMeshes", "ScrubMeshes"):
            rule["density"] = round(max(0.004, min(0.18, raw_per_m2 * 1.4)), 6) if raw_per_m2 > 0 else 0.0
        elif slot == "BoulderMeshes":
            rule["density"] = round(max(0.005, min(0.12, raw_per_m2 * 2.5)), 6)
        elif slot == "CliffMeshes":
            rule["density"] = round(max(0.004, min(0.04, raw_per_m2)), 6)
        elif slot == "GrassMeshes":
            # Keep grass visually rich while bounded for 12 GB GPUs (~1.5..8.5 pts/m2)
            rule["density"] = round(max(0.15, min(8.5, raw_per_m2 * 18.0)), 6)
        elif slot in ("FernMeshes", "PlantMeshes"):
            rule["density"] = round(max(0.08, min(2.2, raw_per_m2 * 3.0)), 6)
        elif slot in ("DebrisMeshes", "LitterMeshes", "PebbleMeshes"):
            rule["density"] = round(max(0.04, min(1.8, raw_per_m2 * 1.6)), 6)

        slope_rng = mat_layer.get("slope_range_deg")
        if isinstance(slope_rng, (list, tuple)) and len(slope_rng) >= 2 and slot != "CliffMeshes":
            lo_nz, hi_nz = br.slope_deg_to_normal_z_range(slope_rng)
            rule["normal_z"] = (lo_nz, 1.0) if slot == "BoulderMeshes" else (lo_nz, hi_nz)

        if "water_clearance_cm" in mat_layer and slot not in ("ReedMeshes", "BoulderMeshes", "PebbleMeshes"):
            wc = max(0.0, float(mat_layer["water_clearance_cm"]))
            if wc > 0.0:
                rule["water_margin_cm"] = wc

        bm = float(mat_layer.get("bounds_multiplier") or 1.0)
        rule["bounds_multiplier"] = max(0.25, min(2.5, bm))
        align = max(0.0, min(1.0, float(mat_layer.get("align_to_normal") or (0.1 if rule.get("upright") else 0.7))))
        rule["align_to_normal"] = align
        rule["upright"] = align <= 0.25
        if align <= 0.25 and slot in ("TreeMeshes", "ShrubMeshes", "ScrubMeshes"):
            rule["tilt_deg"] = max(float(rule.get("tilt_deg") or 0.0), round(align * 16.0, 2))
        cluster_note = str(mat_layer.get("clustering") or "").lower()
        rule["canopy_suppress"] = slot == "GrassMeshes"
        if slot == "TreeMeshes" and "sapling" in cluster_note:
            rule["sapling_halo_cm"] = (300.0, 1200.0)
        if slot in ("BoulderMeshes", "PebbleMeshes"):
            rule["talus_boost"] = "talus" in cluster_note or "cliff" in cluster_note
        if slot in ("ReedMeshes", "FernMeshes"):
            rule["flow_boost"] = "drain" in cluster_note or "stream" in cluster_note or "canopy" in cluster_note
    for slot, override in BIOME_RULE_OVERRIDES.get(biome_id, {}).items():
        if slot in out:
            out[slot].update(override)
    return out


def graph_name(slug: str) -> str:
    return f"PCG_{slug}_Scatter"


def ground_detail_graph_name(slug: str) -> str:
    return f"PCG_{slug}_GroundDetail"


def valley_graph_name(slug: str) -> str:
    return f"PCG_{slug}_ValleyDetail"


def graph_folder(slug: str) -> str:
    return f"{CONTENT_ROOT}/{slug}"


def volume_label(slug: str) -> str:
    return f"AI_Biome_{slug}_PCG_Scatter"   # same naming/folder as ue5_import.py's actors


def ground_detail_volume_label(slug: str) -> str:
    return f"AI_Biome_{slug}_PCG_GroundDetail"


def valley_volume_label(slug: str) -> str:
    return f"AI_Biome_{slug}_PCG_ValleyDetail"


def is_partitioned_extent(half_x: float, half_y: float) -> bool:
    """True when landscape half-extents correspond to >= 300 m width (1 km, 2 km, 4 km)."""
    return max(float(half_x), float(half_y)) >= PARTITIONED_HALF_EXTENT_CM


def is_micro_slot(slot: str) -> bool:
    """True for ground-clutter / micro slots that should run at runtime with Lumen DF disabled."""
    return slot not in MACRO_SLOTS


def split_macro_micro_slots(
    slots: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Split scatter slots into (macro_slots, micro_slots) for 1 km+ partitioned worlds."""
    macro: dict[str, dict[str, Any]] = {}
    micro: dict[str, dict[str, Any]] = {}
    for slot, info in (slots or {}).items():
        if not info:
            continue
        if slot in MACRO_SLOTS:
            macro[slot] = info
        else:
            micro[slot] = info
    return macro, micro


def weighted_entries(groups: list[list[str]]) -> list[tuple[str, int]]:
    """[(mesh_path, weight)] where every asset (a group of variant meshes) weighs WEIGHT_UNIT in total."""
    out: list[tuple[str, int]] = []
    for meshes in groups:
        meshes = [m for m in meshes if m]
        if not meshes:
            continue
        w = max(1, WEIGHT_UNIT // len(meshes))
        out.extend((m, w) for m in meshes)
    return out


def mask_texture_transform(projection: dict[str, tuple[float, float]]) -> dict[str, tuple[float, float, float]]:
    """World transform for PCG texture data covering the mask projection (PCG textures span local -1..1)."""
    ox, oy = projection["origin"]
    ex, ey = projection["extent"]
    return {"location": (ox + ex / 2.0, oy + ey / 2.0, 0.0), "scale": (ex / 2.0, ey / 2.0, 1.0)}


def projection_from_bounds(min_xy: Any, max_xy: Any, scale_xy: Any) -> dict[str, tuple[float, float]]:
    """Same texel-exact projection as ue5_landscape_material.mask_projection_params, from actor bounds.

    Landscape vertices span ``min .. max``; mask texel i is centred on vertex i, so the
    projection starts half a quad before the first vertex and spans one quad more.
    """
    sx, sy = float(scale_xy[0]), float(scale_xy[1])
    return {"origin": (float(min_xy[0]) - sx / 2.0, float(min_xy[1]) - sy / 2.0),
            "extent": (float(max_xy[0]) - float(min_xy[0]) + sx, float(max_xy[1]) - float(min_xy[1]) + sy)}


def ragged_border(x0: float, y0: float, x1: float, y1: float, seed: int = 5) -> list[tuple[float, float, float, float]]:
    """Bare patches (x, y, half width, half depth) along a tile's border, so its plants do not end in a straight line.

    Most bite only a metre or two in; a few reach well inside.
    """
    rng, out = random.Random(seed), []
    reach = 0.14 * min(x1 - x0, y1 - y0)
    for side in range(4):
        along = (x1 - x0) if side < 2 else (y1 - y0)
        for k in range(max(1, int(along / 260.0))):
            at, deep, wide = (k + rng.random()) * 260.0, reach * (0.06 + rng.random() ** 2.6), rng.uniform(120.0, 420.0)
            if side < 2:
                out.append((x0 + at, y0 if side == 0 else y1, wide, deep))
            else:
                out.append((x0 if side == 2 else x1, y0 + at, deep, wide))
    return [tuple(round(v, 1) for v in row) for row in out]  # type: ignore[misc]


def scatter_plan(slug: str, slots: dict[str, dict[str, Any]], *, water_z_cm: float | None,
                 path_mask: str | None, projection: dict[str, tuple[float, float]] | None,
                 z_range_cm: tuple[float, float], density_scale: float = 1.0,
                 area: tuple[float, float, float, float] | None = None,
                 biome_id: str | None = None,
                 flow_mask: str | None = None,
                 talus_mask: str | None = None,
                 graph_name_override: str | None = None,
                 micro_only: bool = False, partitioned: bool = False,
                 exclusions: list[tuple[float, float, float]] | None = None) -> dict[str, Any]:
    """Everything the graph builder needs, as plain data (also hashed into the signature).

    ``slots`` maps slot name -> {"entries": [(mesh, weight)], "proxy": bool}. Empty slots are dropped.
    """
    active_rules = biome_slot_rules(biome_id) if biome_id else SLOT_RULES
    branches = []
    for slot in SLOT_ORDER:
        info = slots.get(slot) or {}
        entries = [(str(m), int(w)) for m, w in info.get("entries", []) if m]
        if not entries:
            continue
        rule = dict(active_rules[slot])
        depth = info.get("plant_depth")
        if slot == "PlantMeshes" and depth is not None:
            rule.update(sink=(depth, depth), upright=False, tilt_deg=0.0,
                        gap_layers=((0.012, 135.0, 0.7, 1.4),))
        if slot == "DeadwoodMeshes" and all(m.startswith("/Game/Fab/Megascans/") for m, _ in entries):
            rule.update(SCANNED_DEADWOOD_RULE)
        if is_micro_slot(slot):
            rule["affect_distance_field"] = False
            cull = rule.get("cull_distance") or (0, 0)
            if micro_only and int(cull[1]) <= 0:
                rule["cull_distance"] = MICRO_DEFAULT_CULL_DISTANCE
        share = max(0.0, float(info.get("density", 1.0)))
        rule["density"] = round(rule["density"] * share * max(0.0, float(density_scale)), 6)
        rule["extent"] = max(rule["extent"], float(info.get("min_extent", 0.0)))
        proxy = bool(info.get("proxy"))
        if proxy:
            rule["scale"] = TREE_PROXY_SCALE
        else:
            lo, hi = info.get("scale") or rule["scale"]
            rule["scale"] = ((lo, lo, lo), (hi, hi, hi))
        rule["avoid_path"] = rule["avoid_path"] and bool(path_mask)
        rule["avoid_water"] = rule["avoid_water"] and water_z_cm is not None
        tiers = rule.pop("tiers", None) or ((1.0, *rule["cull_distance"]),)
        extra = {**({"plant_depth": depth} if depth is not None else {}),
                 "slot_density": share, "looks": dict(info.get("looks") or {}),
                 "slot_scale": list(info["scale"]) if info.get("scale") else None, "gap_seed": rule["seed"]}
        for k, (part, start, end) in enumerate(tiers):
            branches.append({"slot": slot, "entries": entries, "proxy": proxy, **rule, **extra, "cull_distance": (start, end),
                             "density": round(rule["density"] * part, 6), "seed": rule["seed"] + 17 * k})
        if slot == "PlantMeshes" and depth is not None and water_z_cm is not None and not (partitioned or micro_only):
            # Fill dry banks inside the near cull tier. Leave open pockets between
            # drifts and use smaller sampler bounds for the closely spaced stems.
            branches.append({**branches[-len(tiers)], "shore_top_cm": water_z_cm + 350.0,
                             "density": rule["density"] * 2.0, "extent": rule["extent"] * 0.55,
                             "seed": rule["seed"] + 101, "gap_seed": rule["seed"] + 311,
                             "gap_layers": ((0.045, 175.0, 0.75, 1.55),)})
    gname = graph_name_override or graph_name(slug)
    plan = {
        "version": SCATTER_BUILD_VERSION,
        "partitioned": partitioned or micro_only,
        "slug": slug,
        "biome_id": biome_id,
        "tag": f"{ACTOR_TAG_PREFIX}{slug}",
        "graph": f"{graph_folder(slug)}/{gname}",
        "water_z_cm": None if water_z_cm is None else round(float(water_z_cm), 3),
        "path_mask": path_mask,
        "flow_mask": flow_mask,
        "talus_mask": talus_mask,
        "border": ragged_border(*area) if area else [],
        "mask_transform": mask_texture_transform(projection) if (projection and (path_mask or flow_mask or talus_mask)) else None,
        "z_range_cm": (round(float(z_range_cm[0]), 3), round(float(z_range_cm[1]), 3)),
        "density_scale": float(density_scale),
        "branches": branches,
        "seated": {},            # {slot: {mesh: [placement]}} from ue5_rock_placement
        "materials": {},         # {mesh: material} overrides from ue5_rock_material
    }
    if exclusions:  # (x, y, half width) boxes kept free of trees and shrubs
        plan["exclusions"] = [[round(float(v), 1) for v in box] for box in exclusions]
    plan["signature"] = plan_signature(plan)
    return plan


def slots_from_nodes(nodes: list[tuple[str, Any]]) -> dict[str, dict[str, Any]]:
    """Recover ``scatter_plan``'s ``slots`` from a built graph's nodes, in creation order.

    ``nodes`` holds ("sampler", seed) and ("spawner", [(mesh, weight), ...]). Each branch starts with a sampler
    that carries its slot's seed; gap samplers use other seeds and are ignored.
    """
    by_seed = {rule["seed"]: slot for slot, rule in SLOT_RULES.items()}
    slots: dict[str, dict[str, Any]] = {}
    current = None
    for kind, value in nodes:
        if kind == "sampler":
            current = by_seed.get(int(value), current)
        elif kind == "spawner" and current is not None:
            entries = [(str(mesh).split(".", 1)[0], int(weight)) for mesh, weight in value if mesh]
            if entries:
                slots[current] = {"entries": entries, "proxy": [m for m, _ in entries] == [TREE_PROXY_MESH]}
            current = None
    return slots


def slots_record(plan: dict[str, Any]) -> str:
    return json.dumps({"density": plan["density_scale"],
                       "slots": {b["slot"]: {"entries": b.get("slot_entries", b["entries"]), "proxy": b["proxy"], "density": b["slot_density"],
                                             "looks": b["looks"], "scale": b["slot_scale"],
                                             **({"plant_depth": b["plant_depth"]} if "plant_depth" in b else {})}
                                 for b in plan["branches"]}})


def slots_from_record(raw: str) -> tuple[dict[str, dict[str, Any]], float] | None:
    """(slots, density scale) from a graph's record, or None for graphs built before it existed."""
    if not str(raw or "").strip():
        return None
    data = json.loads(str(raw))
    return ({slot: {"entries": [(str(m), int(w)) for m, w in info["entries"]], "proxy": bool(info["proxy"]),
                    "density": float(info.get("density", 1.0)), "looks": dict(info.get("looks") or {}),
                    "scale": tuple(info["scale"]) if info.get("scale") else None,
                    **({"plant_depth": float(info["plant_depth"])} if "plant_depth" in info else {})}
             for slot, info in data["slots"].items()}, float(data["density"]))


def density_from_samplers(samplers: list[tuple[int, float]]) -> float | None:
    """The density scale a graph was built with, from its (seed, points per m^2) samplers."""
    rules = {rule["seed"]: rule["density"] for rule in SLOT_RULES.values()}
    found = [(rules[seed], points / rules[seed]) for seed, points in samplers if seed in rules]
    return round(max(found)[1], 3) if found else None


def plan_signature(plan: dict[str, Any]) -> str:
    body = {k: v for k, v in plan.items() if k != "signature"}
    return "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True, default=list).encode("utf-8")).hexdigest()[:24]


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def _log(message: str) -> None:
    line = f"[AI Biome] {message}"
    print(line)
    try:
        import unreal
        unreal.log(line)
    except Exception:
        pass


def _enum(unreal: Any, enum_name: str, *candidates: str) -> Any:
    enum = getattr(unreal, enum_name)
    for name in candidates:
        if hasattr(enum, name):
            return getattr(enum, name)
    raise AttributeError(f"{enum_name} has none of {candidates}")


def _set_first_property(obj: Any, candidates: tuple[str, ...], value: Any) -> str:
    last_exc: Exception | None = None
    for name in candidates:
        try:
            obj.set_editor_property(name, value)
            return name
        except Exception as exc:
            last_exc = exc
    raise RuntimeError(f"{type(obj).__name__} has none of properties {candidates}: {last_exc}")


class _PCG:
    """Thin helper over UPCGGraph: add nodes in columns, connect pins by label with clear errors."""

    COL_W = 420
    ROW_H = 260

    def __init__(self, unreal: Any, graph: Any) -> None:
        self.u = unreal
        self.graph = graph

    def node(self, cls_name: str, col: int, row: int, **props: Any) -> tuple[Any, Any]:
        node, settings = self.graph.add_node_of_type(getattr(self.u, cls_name))
        node.set_node_position(col * self.COL_W, row * self.ROW_H)
        for key, value in props.items():
            settings.set_editor_property(key, value)
        return node, settings

    @staticmethod
    def labels(pins: Any) -> list[str]:
        return [str(p.get_editor_property("properties").get_editor_property("label")) for p in pins]

    def edge(self, src: Any, dst: Any, dst_pin: str, src_pin: str | None = None) -> None:
        outs = self.labels(src.get_editor_property("output_pins"))
        src_pin = src_pin or outs[0]
        if dst_pin not in self.labels(dst.get_editor_property("input_pins")):
            raise RuntimeError(f"{dst.get_name()} has no input pin {dst_pin!r}")
        if self.graph.add_edge(src, src_pin, dst, dst_pin) is not None:
            return
        # Some UE5 PCG nodes (e.g. Difference in Spatial/Inferred mode) need an explicit ToPoint bridge for Point-only filters
        for conv_cls_name in ("PCGCollapseSettings", "PCGConvertToPointDataSettings"):
            conv_cls = getattr(self.u, conv_cls_name, None)
            if conv_cls is None:
                continue
            conv, _ = self.graph.add_node_of_type(conv_cls)
            conv_in = self.labels(conv.get_editor_property("input_pins"))
            conv_out = self.labels(conv.get_editor_property("output_pins"))
            if conv_in and conv_out:
                e1 = self.graph.add_edge(src, src_pin, conv, conv_in[0])
                e2 = self.graph.add_edge(conv, conv_out[0], dst, dst_pin)
                if e1 is not None and e2 is not None:
                    return
            if hasattr(self.graph, "remove_node"):
                self.graph.remove_node(conv)
        detail = ""
        try:
            src_t = next(
                p.get_editor_property("properties").get_editor_property("allowed_types")
                for p in src.get_editor_property("output_pins")
                if str(p.get_editor_property("properties").get_editor_property("label")) == src_pin
            )
            dst_t = next(
                p.get_editor_property("properties").get_editor_property("allowed_types")
                for p in dst.get_editor_property("input_pins")
                if str(p.get_editor_property("properties").get_editor_property("label")) == dst_pin
            )
            detail = f" (src_types={src_t}, dst_types={dst_t})"
        except Exception:
            pass
        raise RuntimeError(f"Could not connect {src.get_name()}.{src_pin} -> {dst.get_name()}.{dst_pin}{detail}")


def _clear_graph(graph: Any) -> None:
    keep = {graph.get_input_node(), graph.get_output_node()}
    nodes = [n for n in list(graph.get_editor_property("nodes")) if n not in keep]
    if not nodes:
        return
    if hasattr(graph, "remove_node"):
        for node in nodes:
            graph.remove_node(node)
    else:
        graph.remove_nodes()


def _get_or_create_graph(unreal: Any, plan: dict[str, Any]) -> tuple[Any, bool]:
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(plan["graph"]):
        return eal.load_asset(plan["graph"]), False
    folder, name = plan["graph"].rsplit("/", 1)
    graph = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, unreal.PCGGraph, unreal.PCGGraphFactory())
    return graph, True


def _vec(unreal: Any, xyz: Any) -> Any:
    return unreal.Vector(float(xyz[0]), float(xyz[1]), float(xyz[2]))


def _wire_branch_pipeline(
    unreal: Any,
    g: _PCG,
    surface_source: Any,
    bounding_node: Any,
    water_box: Any,
    extra_diffs: tuple[Any, ...],
    br: dict[str, Any],
    materials: dict[str, Any],
    row: float,
    *,
    unbounded: bool,
    spawn: bool = True,
    canopy_avoid: tuple[Any, float] | None = None,
) -> Any:
    """Wire one scatter branch from surface sampling through pruning and spawner."""
    sampler, ss = g.node(
        "PCGSurfaceSamplerSettings", 1, row,
        points_per_squared_meter=float(br["density"]),
        point_extents=_vec(unreal, (br["extent"], br["extent"], br["extent"])),
        looseness=float(br.get("looseness", 1.0)),
        unbounded=bool(unbounded),
    )
    ss.set_editor_property("seed", int(br["seed"]))
    g.edge(surface_source, sampler, "Surface")
    if bounding_node is not None:
        g.edge(bounding_node, sampler, "Bounding Shape")
    current = sampler
    diffs = list(extra_diffs)
    if water_box is not None and br["avoid_water"]:
        margin_cm = float(br.get("water_margin_cm", WATER_MARGIN_CM))
        if abs(margin_cm - WATER_MARGIN_CM) > 1.0 and water_box is not None:
            w_z = _water_exclusion_z(water_box)
            if w_z is not None:
                diffs.append(_make_z_box(unreal, g, -10000.0 + min(w_z, 0.0), w_z + margin_cm, row + 0.4, br["seed"]))
            else:
                diffs.append(water_box)
        else:
            diffs.append(water_box)
    elif br.get("water_band") and water_box is not None:
        w_z = _water_exclusion_z(water_box)
        if w_z is not None:
            lo_rel, hi_rel = br["water_band"]
            diffs.append(_make_z_box(unreal, g, w_z - 12000.0, w_z + float(lo_rel), row + 0.35, br["seed"] + 3))
            diffs.append(_make_z_box(unreal, g, w_z + float(hi_rel), w_z + 25000.0, row + 0.65, br["seed"] + 7))
    gap_layers = list(br.get("gap_layers") or ())
    if not gap_layers and br.get("clearing_gaps"):
        gap_layers = [(0.012, 220.0, 0.65, 1.55)]
    for idx, (gap_dens, gap_ext, s_lo, s_hi) in enumerate(gap_layers):
        # Multi-scale gap cutters carve bare-earth/leaf-litter pockets so plants form organic drifts and clusters.
        gap_sampler, gss = g.node(
            "PCGSurfaceSamplerSettings", 1, row + 1 + idx,
            points_per_squared_meter=float(gap_dens),
            point_extents=_vec(unreal, (gap_ext, gap_ext, 500.0)),
            looseness=2.4,
            unbounded=bool(unbounded),
        )
        gss.set_editor_property("seed", int(br.get("gap_seed", br["seed"])) + 777 + idx * 131)
        g.edge(surface_source, gap_sampler, "Surface")
        if bounding_node is not None:
            g.edge(bounding_node, gap_sampler, "Bounding Shape")
        gap_xform, _ = g.node(
            "PCGTransformPointsSettings", 2, row + 1 + idx,
            rotation_min=unreal.Rotator(roll=0.0, pitch=0.0, yaw=0.0),
            rotation_max=unreal.Rotator(roll=0.0, pitch=0.0, yaw=360.0),
            scale_min=unreal.Vector(float(s_lo), float(s_lo), 1.0),
            scale_max=unreal.Vector(float(s_hi), float(s_hi), 1.0),
            uniform_scale=False,
        )
        g.edge(gap_sampler, gap_xform, "In")
        diffs.append(gap_xform)
    if diffs:
        diff, ds = g.node("PCGDifferenceSettings", 2, row)
        try:
            ds.set_editor_property("mode", _enum(unreal, "PCGDifferenceMode", "DISCRETE"))
        except Exception:
            pass
        try:
            ds.set_editor_property("keep_zero_density_points", False)
        except Exception:
            pass
        ds.set_editor_property(
            "density_function",
            _enum(unreal, "PCGDifferenceDensityFunction", "CLAMPED_SUBSTRACTION", "CLAMPED_SUBTRACTION"),
        )
        g.edge(current, diff, "Source")
        for d in diffs:
            g.edge(d, diff, "Differences")
        keep, _ = g.node("PCGDensityFilterSettings", 3, row, lower_bound=PATH_KEEP_THRESHOLD, upper_bound=1.0)
        points, _ = g.node("PCGCollapseSettings", 2.5, row)
        g.edge(diff, points, "In")
        g.edge(points, keep, "In")
        current = keep
    if canopy_avoid is not None:
        tree_pts, radius_cm = canopy_avoid
        dist_cls = getattr(unreal, "PCGDistanceSettings", None)
        shape = getattr(unreal, "PCGDistanceShape", None)
        noise_mode = getattr(unreal, "PCGAttributeNoiseMode", None)
        if dist_cls is not None and shape is not None and noise_mode is not None:
            # Radial Euclidean distance + seeded noise replaces box-shaped PCGDifference
            # cutouts so grass feathers organically around tree trunks instead of squares.
            dist_node, _ = g.node(
                "PCGDistanceSettings", 3.25, row,
                maximum_distance=float(radius_cm),
                set_density=True,
                output_to_attribute=False,
                source_shape=shape.CENTER,
                target_shape=shape.CENTER,
            )
            g.edge(current, dist_node, "Source")
            g.edge(tree_pts, dist_node, "Target")
            noisy, _ = g.node(
                "PCGAttributeNoiseSettings", 3.5, row,
                mode=noise_mode.ADD,
                noise_min=-0.35,
                noise_max=0.35,
                seed=int(br["seed"]) + 4219,
            )
            g.edge(dist_node, noisy, "In")
            keep_c, _ = g.node(
                "PCGDensityFilterSettings", 3.75, row,
                lower_bound=0.50,
                upper_bound=1.0,
            )
            g.edge(noisy, keep_c, "In")
            current = keep_c
    n2d, _ = g.node("PCGNormalToDensitySettings", 4, row, normal=unreal.Vector(0.0, 0.0, 1.0), offset=0.0,
                    strength=1.0, density_mode=_enum(unreal, "PCGNormalToDensityMode", "SET"))
    g.edge(current, n2d, "In")
    lo, hi = br["normal_z"]
    slope, _ = g.node("PCGDensityFilterSettings", 5, row, lower_bound=float(lo), upper_bound=float(hi))
    g.edge(n2d, slope, "In")
    (smin, smax), (zmin, zmax) = br["scale"], br["sink"]
    tilt = float(br.get("tilt_deg", 0.0))
    pitch = (80.0, 92.0) if br.get("lay") else (-tilt, tilt)  # a fallen branch lies on its side
    xform, _ = g.node(
        "PCGTransformPointsSettings", 6, row,
        offset_min=unreal.Vector(0.0, 0.0, float(zmin)), offset_max=unreal.Vector(0.0, 0.0, float(zmax)),
        rotation_min=unreal.Rotator(roll=-tilt, pitch=pitch[0], yaw=0.0),
        rotation_max=unreal.Rotator(roll=tilt, pitch=pitch[1], yaw=360.0),
        absolute_rotation=bool(br["upright"]),
        scale_min=_vec(unreal, smin), scale_max=_vec(unreal, smax),
        uniform_scale=not br["proxy"],
    )
    g.edge(slope, xform, "In")
    spawner_src = xform
    bm = float(br.get("bounds_multiplier") or 1.0)
    bm_cls = getattr(unreal, "PCGBoundsModifierSettings", None)
    if abs(bm - 1.0) > 0.02 and bm_cls is not None and br.get("self_prune", True):
        try:
            bmod, bms = g.node("PCGBoundsModifierSettings", 6.5, row)
            bms.set_editor_property("bounds_min", unreal.Vector(bm, bm, 1.0))
            bms.set_editor_property("bounds_max", unreal.Vector(bm, bm, 1.0))
            bms.set_editor_property("mode", _enum(unreal, "PCGBoundsModifierMode", "SCALE"))
            g.edge(spawner_src, bmod, "In")
            spawner_src = bmod
        except Exception:
            pass
    if br.get("self_prune", True):
        prune, ps = g.node("PCGSelfPruningSettings", 7, row)
        prune_type = _enum(unreal, "PCGSelfPruningType", "LARGE_TO_SMALL")
        try:
            params = ps.get_editor_property("parameters")
            params.set_editor_property("pruning_type", prune_type)
            params.set_editor_property("randomized_pruning", True)
            ps.set_editor_property("parameters", params)
        except Exception:
            ps.set_editor_property("pruning_type", prune_type)
            ps.set_editor_property("randomized_pruning", True)
        g.edge(spawner_src, prune, "In")
        spawner_src = prune
    if spawn:
        _spawner(unreal, g, br, br["entries"], materials, spawner_src, row)
    return spawner_src


def _make_z_box(unreal: Any, g: _PCG, z_lo: float, z_hi: float, row: float, seed: int = 0) -> Any:
    point = unreal.PCGPoint()
    point.set_editor_property("transform", unreal.Transform(unreal.Vector(0.0, 0.0, (z_lo + z_hi) / 2.0)))
    point.set_editor_property("bounds_min", unreal.Vector(-1.0e7, -1.0e7, -(z_hi - z_lo) / 2.0))
    point.set_editor_property("bounds_max", unreal.Vector(1.0e7, 1.0e7, (z_hi - z_lo) / 2.0))
    point.set_editor_property("steepness", 1.0)
    point.set_editor_property("density", 1.0)
    if seed:
        point.set_editor_property("seed", int(seed))
    box, bs = g.node("PCGCreatePointsSettings", 0, row)
    _set_first_property(bs, ("points_to_create", "points"), [point])
    try:
        bs.set_editor_property("coordinate_space", _enum(unreal, "PCGCoordinateSpace", "WORLD"))
        bs.set_editor_property("cull_points_outside_volume", False)
    except Exception as exc:
        _log(f"PCG: z box coordinate space not set ({exc}).")
    return box


def _water_exclusion_z(water_box: Any) -> float | None:
    return getattr(water_box, "_aibiome_water_z", None)


def _water_exclusion_node(unreal: Any, g: _PCG, plan: dict[str, Any], row: float) -> Any:
    if plan["water_z_cm"] is None:
        return None
    z_lo = min(plan["z_range_cm"][0], plan["water_z_cm"]) - 10000.0
    z_hi = plan["water_z_cm"] + WATER_MARGIN_CM
    water_box = _make_z_box(unreal, g, z_lo, z_hi, row)
    try:
        water_box._aibiome_water_z = float(plan["water_z_cm"])
    except Exception:
        pass
    return water_box


def _camera_corridor_exclusion_node(
    unreal: Any,
    g: _PCG,
    *,
    row: float = 3.5,
    tag: str = "PCG_CameraCorridor_Exclusion",
    corridor_half_width_cm: float = 250.0,
) -> Any:
    """Create a PCG GetSplineData -> SplineSampler exclusion node for tagged camera corridors if present."""
    spline_cls = getattr(unreal, "PCGGetSplineSettings", None)
    sampler_cls = getattr(unreal, "PCGSplineSamplerSettings", None)
    if spline_cls is None or sampler_cls is None:
        return None
    try:
        actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        tag_name = unreal.Name(tag)
        has_corridor = any(tag_name in list(a.tags) for a in actor_sub.get_all_level_actors())
        if not has_corridor:
            return None
        sp_node, sp_settings = g.node("PCGGetSplineSettings", 0, row)
        sel = sp_settings.get_editor_property("actor_selector")
        sel.set_editor_property("actor_filter", _enum(unreal, "PCGActorFilter", "ALL_WORLD_ACTORS"))
        sel.set_editor_property("actor_selection", _enum(unreal, "PCGActorSelection", "BY_TAG"))
        sel.set_editor_property("actor_selection_tag", tag)
        sp_settings.set_editor_property("actor_selector", sel)

        samp_node, samp_settings = g.node("PCGSplineSamplerSettings", 1, row)
        try:
            params = samp_settings.get_editor_property("spline_sampler_params")
            params.set_editor_property("distance_increment", 150.0)
            samp_settings.set_editor_property("spline_sampler_params", params)
        except Exception:
            pass
        g.edge(sp_node, samp_node, "Spline")

        bm_cls = getattr(unreal, "PCGBoundsModifierSettings", None)
        if bm_cls is not None:
            bmod, bms = g.node("PCGBoundsModifierSettings", 1.5, row)
            bms.set_editor_property("bounds_min", unreal.Vector(-corridor_half_width_cm, -corridor_half_width_cm, -300.0))
            bms.set_editor_property("bounds_max", unreal.Vector(corridor_half_width_cm, corridor_half_width_cm, 300.0))
            bms.set_editor_property("mode", _enum(unreal, "PCGBoundsModifierMode", "SET"))
            g.edge(samp_node, bmod, "In")
            return bmod
        return samp_node
    except Exception as exc:
        _log(f"PCG: camera corridor exclusion skipped ({exc}).")
        return None


def _build_graph(unreal: Any, graph: Any, plan: dict[str, Any]) -> int:
    g = _PCG(unreal, graph)
    landscape, ls = g.node("PCGGetLandscapeSettings", 0, 0)
    try:  # only this import's landscape, even if the level holds others
        sel = ls.get_editor_property("actor_selector")
        sel.set_editor_property("actor_filter", _enum(unreal, "PCGActorFilter", "ALL_WORLD_ACTORS"))
        sel.set_editor_property("actor_selection", _enum(unreal, "PCGActorSelection", "BY_TAG"))
        sel.set_editor_property("actor_selection_tag", plan["tag"])
        ls.set_editor_property("actor_selector", sel)
    except Exception as exc:
        _log(f"PCG: could not restrict Get Landscape Data to {plan['tag']} ({exc}); using every landscape.")

    path_tex = None
    if plan["mask_transform"] and plan.get("path_mask"):
        tex = unreal.EditorAssetLibrary.load_asset(plan["path_mask"])
        mt = plan["mask_transform"]
        path_tex, ts = g.node("PCGTextureSamplerSettings", 0, 2)
        ts.set_editor_property("texture", tex)
        ts.set_editor_property("use_absolute_transform", True)
        ts.set_editor_property("transform", unreal.Transform(_vec(unreal, mt["location"]), unreal.Rotator(0, 0, 0),
                                                             _vec(unreal, mt["scale"])))
        ts.set_editor_property("color_channel", _enum(unreal, "PCGTextureColorChannel", "RED"))
        ts.set_editor_property("density_function", _enum(unreal, "PCGTextureDensityFunction", "MULTIPLY"))
        ts.set_editor_property("filter", _enum(unreal, "PCGTextureFilter", "BILINEAR"))
        for key, value in (("force_editor_only_cpu_sampling", True),):
            try:
                ts.set_editor_property(key, value)
            except Exception:
                pass

    water_box = _water_exclusion_node(unreal, g, plan, 3)

    corridor_exclusion = _camera_corridor_exclusion_node(unreal, g, row=3.5)

    border = None
    if plan["border"]:
        points = []
        for x, y, wide, deep in plan["border"]:
            point = unreal.PCGPoint()
            point.set_editor_property("transform", unreal.Transform(unreal.Vector(x, y, sum(plan["z_range_cm"]) / 2.0)))
            point.set_editor_property("bounds_min", unreal.Vector(-wide, -deep, -1.0e5))
            point.set_editor_property("bounds_max", unreal.Vector(wide, deep, 1.0e5))
            point.set_editor_property("steepness", 1.0)
            point.set_editor_property("density", 1.0)
            points.append(point)
        border, bs = g.node("PCGCreatePointsSettings", 0, 4)
        _set_first_property(bs, ("points_to_create", "points"), points)
        bs.set_editor_property("coordinate_space", _enum(unreal, "PCGCoordinateSpace", "WORLD"))
        bs.set_editor_property("cull_points_outside_volume", False)

    def exclusion_node(boxes, row):
        points = []
        for x, y, wide, deep, yaw in boxes:
            point = unreal.PCGPoint()
            origin = unreal.Vector(x, y, sum(plan["z_range_cm"]) / 2.0)
            point.set_editor_property("transform", unreal.Transform(origin, unreal.Rotator(yaw=yaw)))
            point.set_editor_property("bounds_min", unreal.Vector(-wide, -deep, -1.0e5))
            point.set_editor_property("bounds_max", unreal.Vector(wide, deep, 1.0e5))
            point.set_editor_property("steepness", 1.0)
            point.set_editor_property("density", 1.0)
            points.append(point)
        keep_out, ks = g.node("PCGCreatePointsSettings", 0, row)
        _set_first_property(ks, ("points_to_create", "points"), points)
        ks.set_editor_property("coordinate_space", _enum(unreal, "PCGCoordinateSpace", "WORLD"))
        ks.set_editor_property("cull_points_outside_volume", False)
        return keep_out

    cameras = [(x, y, half, half, 0) for x, y, half in plan.get("exclusions", ())]
    keep_out = exclusion_node(cameras, 5) if cameras else None
    masks = {name: exclusion_node(boxes, 6 + i)
             for i, (name, boxes) in enumerate(plan.get("exclusion_boxes", {}).items()) if boxes}

    ecology = None
    if plan.get("ecology") and not plan.get("partitioned"):
        # The Fab wirer also loads scatter by filename without a parent package.
        path = Path(__file__).with_name("ue5_pcg_ecology.py")
        spec = importlib.util.spec_from_file_location("aibiome_pcg_ecology", path)
        companion = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(companion)
        ecology = companion.EcologyGraph(g, plan["ecology"], exclusion_node)

    spawned = 0
    canopy_node = None
    canopy_radius_cm = 0.0
    for row, br in enumerate(plan["branches"]):
        r = row * 2
        materials = {**plan["materials"], **br.get("looks", {})}
        if br["slot"] in plan["seated"]:
            for k, (mesh, places) in enumerate(sorted(plan["seated"][br["slot"]].items())):
                if places:
                    _seated_branch(unreal, g, br, mesh, places, materials.get(mesh), path_tex, r + k * 0.5)
            spawned += 1
            continue
        extra_list = [n for n, use in ((path_tex, br["avoid_path"]), (border, br["slot"] in THINNED_SLOTS))
                      if n is not None and use]
        if "shore_top_cm" in br and plan["z_range_cm"][1] > br["shore_top_cm"]:
            extra_list.append(_make_z_box(unreal, g, br["shore_top_cm"], plan["z_range_cm"][1] + 1000.0, r + 0.5))
        extra_list.extend(masks[name] for name in br.get("exclude", ()) if name in masks)
        if (corridor_exclusion is not None and not br.get("ignore_corridor")
                and br["slot"] in ("TreeMeshes", "ShrubMeshes", "ScrubMeshes", "DeadwoodMeshes")):
            extra_list.append(corridor_exclusion)
        if keep_out is not None and br["slot"] in ("TreeMeshes", "ShrubMeshes", "ScrubMeshes"):
            extra_list.append(keep_out)
        # Preserve the original shrub sampler/pruning neighbourhood. Only its
        # alternate draw excludes the wider local and framing masks.
        if ecology and br["slot"] == "TreeMeshes":
            extra_list.append(ecology.targets["local"])
        canopy_avoid = (canopy_node, canopy_radius_cm) if (canopy_node is not None and br.get("canopy_suppress")) else None
        # Unbounded sampling repeats the entire landscape in each partition cell.
        bounds = graph.get_input_node() if plan.get("partitioned") else None
        pts_out = _wire_branch_pipeline(unreal, g, landscape, bounds, water_box, tuple(extra_list), br,
                                        materials, r, unbounded=bounds is None, spawn=ecology is None,
                                        canopy_avoid=canopy_avoid)
        if ecology:
            if br["slot"] == "TreeMeshes":
                pts_out = ecology.screen_trees(pts_out, masks["wide"], keep_out, r)

            def draw(guards):
                extra = [masks[k] for k in br.get("candidate_exclude", ()) if k in masks]
                if keep_out is not None and br["slot"] == "DeadwoodMeshes":
                    extra.append(keep_out)
                return _wire_branch_pipeline(
                    unreal, g, landscape, bounds, water_box, (*extra_list, *guards, *extra),
                    companion.candidate_branch(br, plan["ecology"]), materials, r + 1, unbounded=True, spawn=False,
                    canopy_avoid=canopy_avoid)

            source = ecology.apply(br, pts_out, draw, r)
            _spawner(unreal, g, br, br["entries"], materials, source, r, column=ecology.column)
        if br["slot"] == "TreeMeshes" and pts_out is not None and canopy_node is None:
            canopy_node = pts_out
            halo = float(br.get("canopy_halo", 1.8))
            canopy_radius_cm = max(240.0, float(br.get("extent", 155.0)) * halo * 1.7)
        spawned += 1
    return spawned


def _seated_branch(unreal: Any, g: _PCG, br: dict[str, Any], mesh: str, places: list[dict[str, Any]],
                   material: str | None, path_tex: Any, row: float) -> None:
    """Spawn one rock mesh at exact transforms, still keeping it off the path."""
    points = []
    for i, place in enumerate(places):
        rot = unreal.MathLibrary.make_rot_from_zx(_vec(unreal, place["z"]), _vec(unreal, place["x"]))
        point = unreal.PCGPoint()
        point.set_editor_property("transform", unreal.Transform(_vec(unreal, place["at"]), rot, _vec(unreal, [place["scale"]] * 3)))
        half = 25.0
        point.set_editor_property("bounds_min", unreal.Vector(-half, -half, -half))
        point.set_editor_property("bounds_max", unreal.Vector(half, half, half))
        point.set_editor_property("density", 1.0)
        point.set_editor_property("seed", int(br["seed"]) + i)
        points.append(point)
    source, ps = g.node("PCGCreatePointsSettings", 1, row)
    _set_first_property(ps, ("points_to_create", "points"), points)
    ps.set_editor_property("coordinate_space", _enum(unreal, "PCGCoordinateSpace", "WORLD"))
    ps.set_editor_property("cull_points_outside_volume", False)
    if path_tex is not None and br["avoid_path"]:
        diff, ds = g.node("PCGDifferenceSettings", 2, row)
        ds.set_editor_property("mode", _enum(unreal, "PCGDifferenceMode", "DISCRETE"))
        ds.set_editor_property("density_function", _enum(unreal, "PCGDifferenceDensityFunction", "CLAMPED_SUBSTRACTION",
                                                         "CLAMPED_SUBTRACTION"))
        g.edge(source, diff, "Source")
        g.edge(path_tex, diff, "Differences")
        keep, _ = g.node("PCGDensityFilterSettings", 3, row, lower_bound=PATH_KEEP_THRESHOLD, upper_bound=1.0)
        points, _ = g.node("PCGCollapseSettings", 2.5, row)
        g.edge(diff, points, "In")
        g.edge(points, keep, "In")
        source = keep
    _spawner(unreal, g, br, [(mesh, WEIGHT_UNIT)], {mesh: material} if material else {}, source, row)


def _spawner(unreal: Any, g: _PCG, br: dict[str, Any], meshes: list[tuple[str, int]], materials: dict[str, Any],
             source: Any, row: float, column: int = 8) -> None:
    if br.get("far_cull_distance"):
        # Partition the final approved points once, after pruning and habitat
        # selection. Neither half draws new points or bypasses water exclusion.
        split, _ = g.node("PCGRandomChoiceSettings", column, row, fixed_mode=False,
                          ratio=0.4, seed=br["seed"] + 31013)
        g.edge(source, split, "In")
        for pin, key, offset in (("Chosen", "far_cull_distance", 0.5), ("Discarded", "cull_distance", 0)):
            _spawn_meshes(unreal, g, br, meshes, materials, split, row + offset, column + 1, br[key], pin)
    else:
        _spawn_meshes(unreal, g, br, meshes, materials, source, row, column, br.get("cull_distance", (0, 0)))


def _spawn_meshes(unreal, g, br, meshes, materials, source, row, column, cull, pin=None):
    spawner, sps = g.node("PCGStaticMeshSpawnerSettings", column, row)
    selector = sps.get_editor_property("mesh_selector_parameters")
    slot_name = str(br.get("slot") or "")
    micro = is_micro_slot(slot_name)
    cull_start, cull_end = cull
    if micro and int(cull_end) <= 0:
        cull_start, cull_end = MICRO_DEFAULT_CULL_DISTANCE
    affect_df = False if micro else bool(br.get("affect_distance_field", True))
    desc_props = (
        ("instance_start_cull_distance", int(cull_start)),
        ("instance_end_cull_distance", int(cull_end)),
        ("cast_shadow", bool(br.get("cast_shadow", True))),
        ("cast_dynamic_shadow", bool(br.get("cast_shadow", True))),
        ("affect_distance_field_lighting", affect_df),
        ("world_position_offset_disable_distance", int(br.get("wpo_disable_distance", 0))),
        ("visible_in_ray_tracing", bool(br.get("visible_in_ray_tracing", True))),
        ("affect_dynamic_indirect_lighting", bool(br.get("affect_dynamic_indirect_lighting", True))),
    )
    if "instance_lod_distance_scale" in br:
        desc_props += (("instance_lod_distance_scale", br["instance_lod_distance_scale"]),)
    solid = bool(br.get("collision") or slot_name in SOLID_SLOTS)
    entries = []
    for mesh_path, weight in meshes:
        mesh = unreal.EditorAssetLibrary.load_asset(mesh_path)
        if mesh is None:
            _log(f"PCG: {slot_name}: mesh {mesh_path} not found, skipped.")
            continue
        entry = unreal.PCGMeshSelectorWeightedEntry()
        desc = entry.get_editor_property("descriptor")
        desc.set_editor_property("static_mesh", mesh)
        for prop, val in desc_props:
            try:
                desc.set_editor_property(prop, val)
            except Exception as exc:
                _log(f"PCG warning: {slot_name} descriptor.{prop}={val!r} failed ({exc}).")
        try:
            desc.set_editor_property("use_default_collision", False)
            bi = desc.get_editor_property("body_instance")
            bi.set_editor_property("collision_profile_name", "BlockAll" if solid else "NoCollision")
            bi.set_editor_property(
                "collision_enabled",
                unreal.CollisionEnabled.QUERY_AND_PHYSICS if solid else unreal.CollisionEnabled.NO_COLLISION,
            )
            desc.set_editor_property("body_instance", bi)
        except Exception as exc:
            _log(f"PCG warning: {slot_name} collision setup failed ({exc}).")
        if materials.get(mesh_path):
            wanted = materials[mesh_path] if isinstance(materials[mesh_path], (list, tuple)) else [materials[mesh_path]]
            desc.set_editor_property("override_materials", [unreal.EditorAssetLibrary.load_asset(m) if m else None for m in wanted])
        entry.set_editor_property("descriptor", desc)
        entry.set_editor_property("weight", int(weight))
        entries.append(entry)
    selector.set_editor_property("mesh_entries", entries)
    g.edge(source, spawner, "In", pin)


def ensure_scatter_graph(unreal: Any, plan: dict[str, Any], force: bool = False) -> tuple[Any, bool]:
    """Create or rebuild the graph when its signature changed. Returns (graph, rebuilt)."""
    eal = unreal.EditorAssetLibrary
    graph, created = _get_or_create_graph(unreal, plan)
    if not created and not force and eal.get_metadata_tag(graph, SIGNATURE_TAG) == plan["signature"]:
        return graph, False
    _clear_graph(graph)
    count = _build_graph(unreal, graph, plan)
    eal.set_metadata_tag(graph, SIGNATURE_TAG, plan["signature"])
    eal.set_metadata_tag(graph, SLOTS_TAG, slots_record(plan))
    if not eal.save_loaded_asset(graph, False):
        eal.remove_metadata_tag(graph, SIGNATURE_TAG)
        raise RuntimeError(f"Could not save rebuilt scatter graph {plan['graph']}")
    _log(f"Built {plan['graph']} v{SCATTER_BUILD_VERSION} ({count} slot branches).")
    return graph, True


def read_scatter_slots(unreal: Any, slug: str) -> dict[str, dict[str, Any]]:
    """The meshes and weights the landscape's current scatter graph uses, per slot ({} when there is no graph)."""
    path = f"{graph_folder(slug)}/{graph_name(slug)}"
    if not unreal.EditorAssetLibrary.does_asset_exist(path):
        return {}
    record = slots_from_record(unreal.EditorAssetLibrary.get_metadata_tag(unreal.EditorAssetLibrary.load_asset(path), SLOTS_TAG))
    if record:
        slots = record[0]
        detail = f"{graph_folder(slug)}/{ground_detail_graph_name(slug)}"
        if unreal.EditorAssetLibrary.does_asset_exist(detail):
            asset = unreal.EditorAssetLibrary.load_asset(detail)
            micro = slots_from_record(unreal.EditorAssetLibrary.get_metadata_tag(asset, SLOTS_TAG))
            if micro:
                slots.update(micro[0])
        return slots
    nodes: list[tuple[str, Any]] = []
    for node in unreal.EditorAssetLibrary.load_asset(path).get_editor_property("nodes"):
        settings = node.get_settings()
        if isinstance(settings, unreal.PCGSurfaceSamplerSettings):
            nodes.append(("sampler", settings.get_editor_property("seed")))
        elif isinstance(settings, unreal.PCGStaticMeshSpawnerSettings):
            entries = []
            selector = settings.get_editor_property("mesh_selector_parameters")
            for entry in selector.get_editor_property("mesh_entries"):
                mesh = entry.get_editor_property("descriptor").get_editor_property("static_mesh")
                if mesh is not None:
                    entries.append((mesh.get_path_name(), entry.get_editor_property("weight")))
            nodes.append(("spawner", entries))
    return slots_from_nodes(nodes)


def read_density(unreal: Any, slug: str) -> float | None:
    path = f"{graph_folder(slug)}/{graph_name(slug)}"
    if not unreal.EditorAssetLibrary.does_asset_exist(path):
        return None
    record = slots_from_record(unreal.EditorAssetLibrary.get_metadata_tag(unreal.EditorAssetLibrary.load_asset(path), SLOTS_TAG))
    if record:
        return record[1]
    samplers = []
    for node in unreal.EditorAssetLibrary.load_asset(path).get_editor_property("nodes"):
        settings = node.get_settings()
        if isinstance(settings, unreal.PCGSurfaceSamplerSettings):
            samplers.append((int(settings.get_editor_property("seed")),
                             float(settings.get_editor_property("points_per_squared_meter"))))
    return density_from_samplers(samplers)


def find_tagged(unreal: Any, tag: str, cls: Any) -> list[Any]:
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    name = unreal.Name(tag)
    out = []
    for actor in actor_sub.get_all_level_actors():
        try:
            if isinstance(actor, cls) and name in list(actor.tags):
                out.append(actor)
        except Exception:
            continue
    return out


def enable_editor_viewport_generation_source(unreal: Any) -> bool:
    """Enable b_treat_editor_viewport_as_generation_source on PCGWorldActor so runtime PCG spawns in-editor."""
    try:
        actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        actors = list(actor_sub.get_all_level_actors())
    except Exception as exc:
        _log(f"PCG warning: could not query actors for PCGWorldActor ({exc}).")
        return False
    world_actor_cls = getattr(unreal, "PCGWorldActor", None)
    for actor in actors:
        is_match = (world_actor_cls is not None and isinstance(actor, world_actor_cls)) or (
            actor.__class__.__name__ == "PCGWorldActor"
        )
        if not is_match:
            continue
        for prop in ("b_treat_editor_viewport_as_generation_source", "treat_editor_viewport_as_generation_source"):
            try:
                actor.set_editor_property(prop, True)
                return True
            except Exception as exc:
                last_error = exc
        _log(f"PCG warning: could not enable viewport generation ({last_error}).")
        return False
    _log("PCG warning: no PCGWorldActor found in level to enable editor viewport generation source.")
    return False


def _configure_runtime_generation_radius(comp: Any, radius_cm: float) -> None:
    """Set runtime generation radius on a PCGComponent with UE 5.9 property guards."""
    try:
        radii = comp.get_editor_property("generation_radii")
        if radii is not None:
            # UE 5.9 exposes PerQualityLevelFloat; GenerationRadius6400 is protected.
            if hasattr(radii, "radius6400"):
                for field in ("radius6400", "radius12800"):
                    value = radii.get_editor_property(field)
                    value.set_editor_property("default", float(radius_cm))
                    radii.set_editor_property(field, value)
            else:
                radii.set_editor_property("generation_radius", float(radius_cm))
            comp.set_editor_property("generation_radii", radii)
            comp.set_editor_property("override_generation_radii", True)
            return
    except Exception as exc:
        _log(f"PCG warning: generation_radii not set ({exc}).")


def ensure_volume(unreal: Any, plan: dict[str, Any], graph: Any, bounds: tuple[Any, Any]) -> Any:
    """Reuse or spawn the hero PCG Volume covering the landscape and point it at the graph."""
    target_label = volume_label(plan["slug"])
    excluded_labels = {valley_volume_label(plan["slug"]), ground_detail_volume_label(plan["slug"])}
    vols = [v for v in find_tagged(unreal, plan["tag"], unreal.PCGVolume) if v.get_actor_label() not in excluded_labels]
    (cx, cy, cz), (ex, ey, ez) = bounds
    vol = next((v for v in vols if v.get_actor_label() == target_label), vols[0] if vols else None)
    if vol is None:
        actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        vol = actor_sub.spawn_actor_from_class(unreal.PCGVolume, unreal.Vector(cx, cy, cz))
        vol.set_actor_label(target_label)
        vol.set_editor_property("tags", [unreal.Name(plan["tag"])])
        vol.set_folder_path(f"AI_Biome/{plan['slug']}")
    vol.set_actor_location(unreal.Vector(cx, cy, cz), False, False)
    # Default PCG Volume brush is a 200 cm cube; sampling is unbounded, so this only frames it in the editor.
    vol.set_actor_scale3d(unreal.Vector(max(ex, 100.0) / 100.0, max(ey, 100.0) / 100.0, max(ez + 2000.0, 100.0) / 100.0))

    comp = vol.get_editor_property("pcg_component")
    want_partitioned = is_partitioned_extent(float(ex), float(ey))
    if want_partitioned:
        try:
            graph.set_editor_property("use_hierarchical_generation", True)
            graph.set_editor_property("use2d_grid", True)
            hi_gen_enum = getattr(unreal, "PCGHiGenGrid", None)
            grid_enum = getattr(hi_gen_enum, "GRID256", None) if hi_gen_enum is not None else None
            if grid_enum is not None:
                graph.set_editor_property("hi_gen_grid_size", grid_enum)
        except Exception as exc:
            _log(f"PCG warning: macro hierarchical generation settings failed ({exc}).")
    try:
        if bool(comp.get_editor_property("is_component_partitioned")) != want_partitioned:
            comp.cleanup(True)
            comp.set_editor_property("is_component_partitioned", want_partitioned)
        if want_partitioned:
            comp.set_editor_property("generation_trigger", _enum(unreal, "PCGComponentGenerationTrigger", "GENERATE_ON_LOAD"))
    except Exception as exc:
        _log(f"PCG warning: macro component partition/trigger settings failed ({exc}).")

    if comp.get_graph() != graph:
        comp.set_graph(graph)
    return vol


def ensure_ground_detail_volume(
    unreal: Any,
    plan: dict[str, Any],
    graph: Any,
    bounds: tuple[Any, Any],
    *,
    radius_cm: float = GROUND_DETAIL_DEFAULT_RADIUS_CM,
) -> Any:
    """Reuse or spawn the partitioned runtime PCG_GroundDetail volume for 1 km+ micro clutter."""
    target_label = ground_detail_volume_label(plan["slug"])
    vols = [v for v in find_tagged(unreal, plan["tag"], unreal.PCGVolume) if v.get_actor_label() == target_label]
    (cx, cy, cz), (ex, ey, ez) = bounds
    vol = vols[0] if vols else None
    if vol is None:
        actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        vol = actor_sub.spawn_actor_from_class(unreal.PCGVolume, unreal.Vector(cx, cy, cz))
        vol.set_actor_label(target_label)
        vol.set_editor_property("tags", [unreal.Name(plan["tag"])])
        vol.set_folder_path(f"AI_Biome/{plan['slug']}")
    vol.set_actor_location(unreal.Vector(cx, cy, cz), False, False)
    vol.set_actor_scale3d(unreal.Vector(max(ex, 100.0) / 100.0, max(ey, 100.0) / 100.0, max(ez + 2000.0, 100.0) / 100.0))

    try:
        graph.set_editor_property("use_hierarchical_generation", True)
        graph.set_editor_property("use2d_grid", True)
        hi_gen_enum = getattr(unreal, "PCGHiGenGrid", None)
        grid_enum = (getattr(hi_gen_enum, "GRID64", None) or getattr(hi_gen_enum, "GRID128", None)) if hi_gen_enum is not None else None
        if grid_enum is not None:
            graph.set_editor_property("hi_gen_grid_size", grid_enum)
    except Exception as exc:
        _log(f"PCG warning: ground detail hierarchical generation settings failed ({exc}).")

    comp = vol.get_editor_property("pcg_component")
    try:
        if not bool(comp.get_editor_property("is_component_partitioned")):
            comp.cleanup(True)
            comp.set_editor_property("is_component_partitioned", True)
    except Exception as exc:
        _log(f"PCG warning: ground detail is_component_partitioned failed ({exc}).")
    try:
        runtime = _enum(unreal, "PCGComponentGenerationTrigger", "GENERATE_AT_RUNTIME")
        # UE's property change handler cleans local runtime cells even on reassignment.
        if comp.get_editor_property("generation_trigger") != runtime:
            comp.set_editor_property("generation_trigger", runtime)
    except Exception as exc:
        _log(f"PCG warning: ground detail generation_trigger failed ({exc}).")
    _configure_runtime_generation_radius(comp, radius_cm)
    enable_editor_viewport_generation_source(unreal)

    if comp.get_graph() != graph:
        comp.set_graph(graph)
    return vol


def generate(unreal: Any, volume: Any) -> dict[str, Any]:
    """Request regeneration and report the instances currently present on the volume."""
    comp = volume.get_editor_property("pcg_component")
    result: dict[str, Any] = {"generated": False}
    try:
        sub_cls = getattr(unreal, "PCGEditorSubsystem", None)
        sub = unreal.get_editor_subsystem(sub_cls) if sub_cls is not None else None
        if sub is not None and hasattr(sub, "execute_graph_instance"):
            request = sub.execute_graph_instance(comp)
            if request.is_complete and request.error:
                raise RuntimeError(request.error)
            # This schedules forced regeneration. Cleanup is also asynchronous
            # and can remove the replacement instances if submitted alongside it.
            result["pending"] = True
        elif hasattr(comp, "generate_local"):
            comp.generate_local(True)
            result["generated"] = True
        elif hasattr(comp, "generate"):
            comp.generate(True)
            result["generated"] = True
        else:
            raise RuntimeError("No Python trigger found on PCGEditorSubsystem or PCGComponent")
    except Exception as exc:
        result["error"] = str(exc)
        _log(f"PCG: generate the volume from the editor (Details > Generate): {exc}")

    counts: dict[str, int] = {}
    for c in volume.get_components_by_class(unreal.InstancedStaticMeshComponent):
        mesh = c.get_editor_property("static_mesh")
        key = mesh.get_path_name() if mesh else "None"
        counts[key] = counts.get(key, 0) + int(c.get_instance_count())

    # Partitioned PCG spawns ISMs on PCGPartitionActor grid cells rather than the volume itself.
    is_partitioned = False
    try:
        is_partitioned = bool(comp.get_editor_property("is_component_partitioned"))
    except Exception:
        pass
    if is_partitioned and not counts:
        actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        for actor in actor_sub.get_all_level_actors():
            if actor.__class__.__name__ == "PCGPartitionActor":
                for c in actor.get_components_by_class(unreal.InstancedStaticMeshComponent):
                    mesh = c.get_editor_property("static_mesh")
                    key = mesh.get_path_name() if mesh else "None"
                    counts[key] = counts.get(key, 0) + int(c.get_instance_count())
        if not counts and not result.get("pending") and hasattr(unreal, "register_slate_post_tick_callback"):
            pending = getattr(generate, "_pending", [])
            handle_box: list[Any] = []

            def _deferred_exec(_delta: float) -> None:
                try:
                    sub = unreal.get_editor_subsystem(unreal.PCGEditorSubsystem)
                    if sub is not None and comp is not None:
                        sub.execute_graph_instance(comp)
                except Exception:
                    pass
                finally:
                    for h in handle_box:
                        try:
                            unreal.unregister_slate_post_tick_callback(h)
                        except Exception:
                            pass

            handle_box.append(unreal.register_slate_post_tick_callback(_deferred_exec))
            pending.append(handle_box)
            generate._pending = pending

    result["instances"] = sum(counts.values())
    result["instances_by_mesh"] = counts
    return result


def ensure_valley_detail(
    unreal: Any,
    slug: str,
    plan: dict[str, Any],
    *,
    tile_bounds: tuple[Any, Any],
    reach_cm: float = 22000.0,
    z_range_cm: tuple[float, float] = (-1000.0, 14000.0),
) -> dict[str, Any]:
    """Partitioned PCG groundcover & floor detail across the surrounding terrain mesh (skipping the hero tile)."""
    eal = unreal.EditorAssetLibrary
    folder = graph_folder(slug)
    name = valley_graph_name(slug)
    graph_path = f"{folder}/{name}"
    if eal.does_asset_exist(graph_path):
        graph = eal.load_asset(graph_path)
    else:
        graph = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.PCGGraph, unreal.PCGGraphFactory()
        )
    graph.set_editor_property("use_hierarchical_generation", True)
    graph.set_editor_property("use2d_grid", True)
    graph.set_editor_property("hi_gen_grid_size", _enum(unreal, "PCGHiGenGrid", "GRID128"))

    _clear_graph(graph)
    g = _PCG(unreal, graph)
    n_in = graph.get_input_node()
    ray_node, ray_settings = g.node("PCGWorldRayHitSettings", 0, 0)
    qp = ray_settings.get_editor_property("query_params")
    qp.set_editor_property("actor_tag_filter", _enum(unreal, "PCGWorldQueryFilter", "INCLUDE"))
    qp.set_editor_property("actor_tags_list", f"{ACTOR_TAG_PREFIX}{slug}")
    qp.set_editor_property("select_landscape_hits", _enum(unreal, "PCGWorldQuerySelectLandscapeHits", "EXCLUDE"))
    qp.set_editor_property("ignore_pcg_hits", True)
    qp.set_editor_property("ignore_self_hits", True)
    qp.set_editor_property("trace_complex", True)
    ray_settings.set_editor_property("query_params", qp)

    water_box = _water_exclusion_node(unreal, g, plan, 2)

    (hx, hy, hz), (hex_x, hex_y, _hex_z) = tile_bounds
    hero_pt = unreal.PCGPoint()
    hero_pt.set_editor_property("transform", unreal.Transform(unreal.Vector(float(hx), float(hy), 0.0)))
    hero_pt.set_editor_property("bounds_min", unreal.Vector(-max(100.0, float(hex_x) - 40.0), -max(100.0, float(hex_y) - 40.0), -1.0e5))
    hero_pt.set_editor_property("bounds_max", unreal.Vector(max(100.0, float(hex_x) - 40.0), max(100.0, float(hex_y) - 40.0), 1.0e5))
    hero_pt.set_editor_property("steepness", 1.0)
    hero_pt.set_editor_property("density", 1.0)
    hero_box, hb_s = g.node("PCGCreatePointsSettings", 0, 4)
    _set_first_property(hb_s, ("points_to_create", "points"), [hero_pt])
    hb_s.set_editor_property("coordinate_space", _enum(unreal, "PCGCoordinateSpace", "WORLD"))
    hb_s.set_editor_property("cull_points_outside_volume", False)

    branches = 0
    fine_slots = {"GrassMeshes", "LeafMeshes", "PebbleMeshes", "PlantMeshes", "FernMeshes"}
    for row, br in enumerate(plan["branches"]):
        if br["slot"] not in VALLEY_DETAIL_SLOTS or br["slot"] in plan.get("seated", {}):
            continue
        valley_br = dict(br)
        if br["slot"] in fine_slots:
            end_c = int((br.get("cull_distance") or (0, 0))[1])
            valley_br["cull_distance"] = (4200, 7500) if end_c <= 9500 else (8000, 14000)
        materials = {**plan["materials"], **valley_br.get("looks", {})}
        _wire_branch_pipeline(
            unreal, g, ray_node, n_in, water_box, (hero_box,), valley_br, materials, row * 2, unbounded=False
        )
        branches += 1
    eal.set_metadata_tag(graph, SIGNATURE_TAG, f"valley:{plan['signature']}")
    eal.save_loaded_asset(graph, False)

    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    vlabel = valley_volume_label(slug)
    vol = next((a for a in actor_sub.get_all_level_actors()
                if isinstance(a, unreal.PCGVolume) and a.get_actor_label() == vlabel), None)
    if vol is None:
        vol = actor_sub.spawn_actor_from_class(unreal.PCGVolume, unreal.Vector(float(hx), float(hy), 0.0))
        vol.set_actor_label(vlabel)
        vol.set_editor_property("tags", [unreal.Name(f"{ACTOR_TAG_PREFIX}{slug}")])
        vol.set_folder_path(f"AI_Biome/{slug}")
    z_mid = (float(z_range_cm[0]) + float(z_range_cm[1])) * 0.5
    z_half = max(2500.0, (float(z_range_cm[1]) - float(z_range_cm[0])) * 0.5 + 1500.0)
    vol.set_actor_location(unreal.Vector(float(hx), float(hy), z_mid), False, False)
    vol.set_actor_scale3d(unreal.Vector(float(reach_cm) / 100.0, float(reach_cm) / 100.0, z_half / 100.0))

    comp = vol.get_editor_property("pcg_component")
    comp.cleanup(True)
    comp.set_editor_property("is_component_partitioned", True)
    comp.set_editor_property("generation_trigger", _enum(unreal, "PCGComponentGenerationTrigger", "GENERATE_ON_LOAD"))
    comp.set_graph(graph)
    res = generate(unreal, vol)
    total_part = 0
    for actor in actor_sub.get_all_level_actors():
        if actor.__class__.__name__ == "PCGPartitionActor":
            for c in actor.get_components_by_class(unreal.InstancedStaticMeshComponent):
                total_part += int(c.get_instance_count())
    if total_part == 0 and hasattr(unreal, "register_slate_post_tick_callback"):
        pending = getattr(ensure_valley_detail, "_pending", [])
        handle_box: list[Any] = []

        def _deferred_exec(_delta: float) -> None:
            try:
                sub = unreal.get_editor_subsystem(unreal.PCGEditorSubsystem)
                if sub is not None and comp is not None:
                    sub.execute_graph_instance(comp)
            except Exception:
                pass
            finally:
                for h in handle_box:
                    try:
                        unreal.unregister_slate_post_tick_callback(h)
                    except Exception:
                        pass
                    if h in pending:
                        pending.remove(h)

        handle = unreal.register_slate_post_tick_callback(_deferred_exec)
        handle_box.append(handle)
        pending.append(handle)
        ensure_valley_detail._pending = pending
    return {"graph": graph_path, "volume": vlabel, "branches": branches, "instances": total_part or res.get("instances", 0)}

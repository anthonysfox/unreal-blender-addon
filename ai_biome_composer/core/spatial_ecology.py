"""Deterministic woodland habitat anchors. All world coordinates and distances are cm."""

import math
import random
from bisect import bisect_right
from collections import Counter, defaultdict
from statistics import pstdev

from .biome_rules import get_biome_rule


def depression(height, x, y, step=350):
    """Positive relief deficit relative to opposing neighbours, insensitive to planar slopes."""
    z = height(x, y)
    rim = [height(x + dx, y + dy) for dx, dy in ((step, 0), (-step, 0), (0, step), (0, -step))]
    if z is None or None in rim:
        return 0.0
    return max(0.0, sum(rim) / 4 - z)


def habitat_boxes(centre, half, radius, jitter, seed, height):
    """Return upright XY footprints for PCG Distance. No texture import or scene sampling."""
    cx, cy = centre
    rng = random.Random(seed)
    edge, drifts, dips = [], [], []
    phase = rng.random() * math.tau
    # Uneven scallops, with breaks between groups of younger trees and shrubs.
    for i in range(36):
        angle = (i + rng.random()) * math.tau / 36
        if rng.random() < .23:
            continue
        r = radius + jitter * (.65 * math.sin(5 * angle + phase) + .35 * rng.uniform(-1, 1))
        edge.append((cx + r * math.cos(angle), cy + r * math.sin(angle), 80, 80, 0))

    def location():
        return cx + rng.uniform(-half, half), cy + rng.uniform(-half, half)

    # Each broad meadow drift consists of several overlapping, off-axis beds.
    area_m2 = (2 * half / 100) ** 2
    for _ in range(round(area_m2 / 220)):
        x, y = location()
        angle = rng.random() * math.tau
        for offset in (-260, 0, 260):
            drifts.append((x + offset * math.cos(angle) + rng.uniform(-90, 90),
                           y + offset * math.sin(angle) + rng.uniform(-90, 90),
                           rng.uniform(45, 125), rng.uniform(25, 85), math.degrees(angle)))
    if height is not None:
        # A local moisture proxy from the imported heightfield, including erosion.
        # Keep only genuine depressions, never classify a flat plane as wet.
        samples = [location() for _ in range(round(area_m2 / 45))]
        ranked = sorted(((depression(height, x, y), x, y) for x, y in samples), reverse=True)
        dips = [(x, y, 60, 60, 0) for depth, x, y in ranked[:round(area_m2 / 420)] if depth > 2]
    return {"edge": edge, "drifts": drifts, "dips": dips}


def plan_ecology(biome_id, seed, centre, half, radius, local_xy, rocks, height=None):
    """Opt in explicitly. Unknown biomes must not inherit the default forest profile."""
    rule = get_biome_rule(biome_id)
    profile = rule.get("spatial_ecology")
    if rule["id"] != biome_id or not profile:
        return None
    boxes = habitat_boxes(centre, half, radius, profile["edge_jitter_cm"], seed, height)
    boxes["rocks"] = list(rocks)
    # A square encloses the entire 5 m validation disk, with extra room for sampler jitter.
    boxes["local"] = [(*local_xy, 600, 600, 0)]
    # Even the corners of the inner exchange region are inside the measured disk.
    boxes["inner"] = [(*local_xy, 340, 340, 0)]
    boxes["centre"] = [(*centre, radius * .38, radius * .38, 0)]
    return {"version": 3, "seed": seed, "profile": profile, "boxes": boxes}


class SpatialSurvey:
    """Accumulate the 250 m reference tile on a 1 m grid, independent of actor order."""

    def __init__(self, cx, cy):
        self.centre = cx, cy
        self.trees = []
        self.cells = defaultdict(Counter)
        self.cover = Counter()

    def add(self, slot, x, y):
        u, v = (x - self.centre[0]) / 100, (y - self.centre[1]) / 100
        if max(abs(u), abs(v)) > 125:
            return
        if slot == "TreeMeshes":
            self.trees.append((u, v))
        i, j = min(124, math.floor(u)), min(124, math.floor(v))
        self.cells[slot][i, j] += 1
        if slot in ("GrassMeshes", "FernMeshes"):
            self.cover[i // 5, j // 5] += 1

    def measure(self):
        """Yield between batches so the editor never has to scan 62,500 cells in one tick."""
        canopy = set()
        for index, (u, v) in enumerate(self.trees):
            for i in range(math.floor(u)-5, math.floor(u)+6):
                for j in range(math.floor(v)-5, math.floor(v)+6):
                    if -125 <= i < 125 and -125 <= j < 125 and (i+.5-u)**2 + (j+.5-v)**2 <= 25:
                        canopy.add((i, j))
            if index % 50 == 0:
                yield

        def density(count, area):
            return round(count / area, 5) if area else None

        associations = {}
        for slot, cells in sorted(self.cells.items()):
            near = sum(cells[cell] for cell in canopy)
            total = sum(cells.values())
            open_count = total - near
            associations[slot] = {"canopy_per_m2": density(near, len(canopy)),
                                  "open_per_m2": density(open_count, 62500 - len(canopy)),
                                  "canopy_to_open": density(near * (62500 - len(canopy)), open_count * len(canopy)),
                                  "near_tree_fraction": density(near, total)}
            yield
        labels = ("0–10", "10–16", "16–22", "22–30", "30+")
        bands = {k: {"area_m2": 0, "count": 0} for k in labels}
        shrubs = self.cells.get("ShrubMeshes", Counter())
        for i in range(-125, 125):
            for j in range(-125, 125):
                r = math.hypot(i + .5, j + .5)
                row = bands[labels[bisect_right((10, 16, 22, 30), r)]]
                row["area_m2"] += 1
                row["count"] += shrubs[i, j]
            if i % 20 == 0:
                yield
        for row in bands.values():
            row["per_m2"] = density(row["count"], row["area_m2"])
        values = sorted(self.cover[i, j] for i in range(-25, 25) for j in range(-25, 25))
        centre = [self.cover[i, j] for i in range(-2, 2) for j in range(-2, 2)]
        return {
            "total_instances": sum(sum(c.values()) for c in self.cells.values()),
            "canopy_area_m2": len(canopy), "associations": associations,
            "shrub_bands_m": bands,
            "cover_5m": {"cv": density(pstdev(values), sum(values) / len(values)),
                         "p95": values[math.ceil(.95 * len(values))-1], "max": values[-1],
                         "empty_cells": values.count(0), "centre_empty_cells": centre.count(0),
                         "centre_per_m2": sum(centre) / 400},
        }

"""Reference-only habitat selection on native PCG point streams, after exclusions and pruning."""


def candidate_branch(branch, ecology):
    """Second draw from the same sampler rules. Keep the original gap, slope and cull cohorts."""
    alt = {**branch, "seed": branch["seed"] + ecology["seed"] + 10007}
    guild = ecology["profile"]["guilds"].get(branch["slot"], {})
    if "draw_scale" in guild:
        # Only oversample the alternate pool. Allow enough cells for the request
        # on legacy surface samplers without shrinking the exclusion footprint.
        density = alt["density"] = branch["density"] * guild["draw_scale"]
        if density > 0:
            max_looseness = 50 / (branch["extent"] * density**.5) - 1
            alt["looseness"] = max(0, min(branch["looseness"], max_looseness))
    return alt


# ---- Unreal side ----

class EcologyGraph:
    def __init__(self, graph, ecology, make_boxes):
        self.g = graph
        self.ue = graph.u
        self.config = ecology["profile"]
        self.seed = ecology["seed"]
        self.targets = {key: make_boxes(boxes, -1 - i)
                        for i, (key, boxes) in enumerate(ecology["boxes"].items()) if boxes}

    def _node(self, kind, source=None, **settings):
        node, _ = self.g.node(kind, self.column, self.row, **settings)
        self.column += 1
        if source is not None:
            self.g.edge(source, node, "In")
        return node

    def _distance(self, points, targets, radius, *, boxes=True):
        shape = self.ue.PCGDistanceShape
        node = self._node("PCGDistanceSettings", maximum_distance=float(radius), set_density=True,
                          output_to_attribute=False, source_shape=shape.CENTER,
                          target_shape=shape.BOX_BOUNDS if boxes else shape.CENTER)
        self.g.edge(points, node, "Source")
        for target in targets:
            self.g.edge(target, node, "Target")
        return node

    def _filter(self, points, maximum, invert=False):
        return self._node("PCGDensityFilterSettings", points, lower_bound=0.0, upper_bound=maximum,
                          invert_filter=invert)

    def _split(self, points, maximum):
        return self._filter(points, maximum), self._filter(points, maximum, True)

    def _merge(self, *streams):
        node = self._node("PCGMergeSettings")
        for points, pin in streams:
            self.g.edge(points, node, "In", pin)
        # Distance is a temporary selection channel. Never feed zero-density points to a spawner.
        return self._node("PCGAttributeNoiseSettings", node, noise_min=1.0, noise_max=1.0)

    def _limit(self, points, budget, seed):
        count = self._node("PCGNumberOfElementsSettings", output_attribute_name="FixedNumber")
        self.g.edge(budget, count, "In", "Chosen")
        take = self._node("PCGRandomChoiceSettings", points, fixed_mode=True, fixed_number=0, seed=seed)
        self.g.edge(count, take, "Overrides")
        return take

    def exclude_water_channel(self, points):
        """Hard underwater exclusion: drop any point inside the wet stream channel."""
        if "water_channel" not in self.targets:
            return points
        dist = self._distance(points, [self.targets["water_channel"]], 100)
        return self._filter(dist, .05, True)

    def screen_trees(self, points, wide, cameras, row):
        """Check final pivots once, before the mature/young split and canopy tap."""
        self.column, self.row = 8, row
        # The sampler already avoids the wedge. Allow for crowns extending
        # into the 18 m sightline from a pivot just outside its far end.
        points = self._filter(self._distance(points, [wide], 500), .90, True)
        if cameras is not None:
            points = self._filter(self._distance(points, [cameras], 100), .01, True)
        return self.exclude_water_channel(points)

    def _taper(self, distance, seed, jitter=.26, cutoff=.96):
        # Distance writes d / radius to $Density. Addition clamps to [0, 1].
        # A point at the radius always fails and one in the inner core always passes.
        noisy = self._node("PCGAttributeNoiseSettings", distance, mode=self.ue.PCGAttributeNoiseMode.ADD,
                           noise_min=0.0, noise_max=jitter, seed=seed)
        return self._filter(noisy, cutoff)

    def _exchange(self, available, candidates, fraction, seed):
        budget = self._node("PCGRandomChoiceSettings", available, fixed_mode=False,
                            ratio=fraction, seed=seed)
        # Count the actual survivors. A sparse or empty pool cannot thin the original bed.
        accepted = self._limit(candidates, budget, seed + 3)
        retire = self._limit(available, accepted, seed + 4)
        return (retire, "Discarded"), (accepted, "Chosen")

    def _woodland(self, slot, original, draw, guild, trees, secondary, seed):
        """Move open-ground donors into canopy beds, with a separate narrow skirt preference."""
        local = [self.targets["local"]]
        allow_inner = "inner" in self.targets and "rocks" in self.targets and "rocks" in guild["targets"]
        protected, outside = self._split(self._distance(original, local, 100), .05)
        # Groundcover already has tier-specific padded exclusions. Debris needs
        # the raw rock silhouettes too, or a zero-distance hit can be buried.
        exclusions = [] if allow_inner else local
        if allow_inner and slot in ("LeafMeshes", "LitterMeshes"):
            exclusions.append(self.targets["rocks"])
        candidates = draw(exclusions)
        if guild.get("open_cm"):
            clearance = self._distance(candidates, trees, guild["open_cm"], boxes=False)
            candidates = self._filter(clearance, .94, True)
        spacing = self._distance(candidates, [original], guild["spacing_cm"], boxes=False)
        candidates = self._filter(spacing, .99, True)

        streams = []
        if allow_inner:
            # Trade inside the inscribed square separately. Freeze its outer belt,
            # so neither the 5 m count nor the scatter budget can leak across it.
            inner = [self.targets["inner"]]
            donors, protected = self._split(self._distance(protected, inner, 100), .05)
            close = self._filter(self._distance(candidates, inner, 100), .05)
            skirt = self._distance(close, [self.targets["rocks"]], 320)
            close = self._taper(skirt, seed + 7)
            local_fraction = guild.get("local_fraction", guild["fraction"])
            streams.extend(self._exchange(donors, close, local_fraction, seed + 10))
            candidates = self._filter(self._distance(candidates, local, 100), .05, True)

        # Existing shade plants are never donors. Match the validation canopy proxy
        # with centre distances instead of expanding each tree by its pruning bounds.
        shade, donors = self._split(self._distance(outside, trees, 520, boxes=False), .98)
        distance = self._distance(candidates, trees, guild["radius_cm"], boxes=False)
        if secondary:
            # Partition before filtering so a point near both targets can only spawn once.
            distance, other = self._split(distance, .98)
            pocket = self._taper(self._distance(other, secondary, guild["skirt_cm"]), seed + 2)
            if "edge" not in guild["targets"]:
                pocket = self._node("PCGSelectPointsSettings", pocket, ratio=.35, seed=seed + 6)
            canopy = self._taper(distance, seed + 1)
            candidates = self._merge((canopy, None), (pocket, None))
        else:
            candidates = self._taper(distance, seed + 1)
        streams.extend(self._exchange(donors, candidates, guild["fraction"], seed))
        return self._merge((protected, None), (shade, None), *streams)

    def _grow_cover(self, points, branch, guild, seed):
        """Scale in place after exchange, preserving near-rock plants and camera framing."""
        reach = branch.get("growth_reach_cm")
        if not reach:
            return points
        guards = [self.targets[k] for k in ("local", "rocks") if k in self.targets]
        distance = self._distance(points, guards, reach + 1)
        original, clear = self._split(distance, reach / (reach + 1))
        lo, hi = guild["growth"]
        fern = branch["slot"] == "FernMeshes"
        grown = self._node("PCGTransformPointsSettings", clear, uniform_scale=fern,
                           scale_min=self.ue.Vector(lo, lo, lo if fern else 1),
                           scale_max=self.ue.Vector(hi, hi, hi if fern else 1), seed=seed + 2)
        return self._merge((original, None), (grown, None))

    def _edge_trees(self, points):
        self.targets["trees"] = points
        if "edge" not in self.targets:
            return points
        edge = self._distance(points, [self.targets["edge"]], 870)
        near, far = self._split(edge, .92)
        subset = self._node("PCGRandomChoiceSettings", near, fixed_mode=False,
                            ratio=self.config["young_fraction"], seed=self.seed)
        lo, hi = self.config["young_scale"]
        small = self._node("PCGTransformPointsSettings", scale_min=self.ue.Vector(lo, lo, lo),
                           scale_max=self.ue.Vector(hi, hi, hi), uniform_scale=True, seed=self.seed + 1)
        self.g.edge(subset, small, "In", "Chosen")
        # The original points still drive canopy suppression. No tree is moved or added.
        return self._merge((far, None), (subset, "Discarded"), (small, None))

    def apply(self, branch, original, draw, row):
        """Exchange only as many original placements as there are valid alternatives."""
        slot = branch["slot"]
        self.column = 13 if slot == "TreeMeshes" else 9
        self.row = row
        if slot == "TreeMeshes":
            return self.exclude_water_channel(self._edge_trees(original))
        guild = self.config["guilds"].get(slot)
        if not guild:
            return self.exclude_water_channel(original)
        trees = [self.targets[k] for k in ("trees", "trunk") if k in self.targets]
        targets = [self.targets[k] for k in guild["targets"] if k != "trees" and k in self.targets]
        if "water_bank" in self.targets and slot in ("FernMeshes", "DeadwoodMeshes"):
            targets.append(self.targets["water_bank"])
        seed = self.seed + branch["seed"]
        if "trees" in guild["targets"] and trees:
            result = self._woodland(slot, original, draw, guild, trees, targets, seed)
            result = self.exclude_water_channel(result)
            if slot == "DeadwoodMeshes":
                self.targets["wood"] = self._node("PCGRandomChoiceSettings", result, fixed_mode=False,
                                                  ratio=self.config["wood_nurse_fraction"], seed=seed + 5)
            return self._grow_cover(result, branch, guild, seed)
        if not targets:
            return self.exclude_water_channel(original)
        guards = [self.targets["local"]]
        if slot == "GrassMeshes":
            guards.append(self.targets["centre"])
        if slot == "ShrubMeshes" and "frame" in self.targets:
            guards.append(self.targets["frame"])
        protected, available = self._split(self._distance(original, guards, 100), .05)
        candidates = draw(guards)
        if guild.get("open_cm") and trees:
            distance = self._distance(candidates, trees, guild["open_cm"], boxes=False)
            candidates = self._filter(distance, .94, True)

        # Add seeded jitter to normalized distance. Acceptance tapers continuously
        # from full strength at 40% of the radius to zero at 95%.
        distance = self._distance(candidates, targets, guild["radius_cm"])
        if slot == "ShrubMeshes" and "trees" in self.targets:
            # Only a seeded subset of trees hosts secondary islands. Separate
            # the streams before testing skirts so overlapping beds never double-spawn.
            edge, outside = self._split(distance, .98)
            hosts = self._node("PCGSelectPointsSettings", self.targets["trees"],
                               ratio=guild["tree_fraction"], seed=seed + 5)
            skirt = self._distance(outside, [hosts], guild["skirt_cm"], boxes=False)
            candidates = self._merge((self._taper(edge, seed + 1), None),
                                     (self._taper(skirt, seed + 6), None))
        else:
            candidates = self._taper(distance, seed + 1, .55, .95)
        spacing = self._distance(candidates, [original], guild["spacing_cm"], boxes=False)
        candidates = self._filter(spacing, .99, True)
        result = self._merge((protected, None), *self._exchange(available, candidates, guild["fraction"], seed))
        return self._grow_cover(self.exclude_water_channel(result), branch, guild, seed)

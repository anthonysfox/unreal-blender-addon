"""Standalone offline CLI: python ue5_validation_report.py REPORT (--promote NAME | --compare BASELINE_JSON)."""

import argparse
import json
import math
from pathlib import Path
import re

if __package__:
    from . import ue5_environment as env
else:  # Standalone report CLI
    import ue5_environment as env


def check_environment(baseline, current):
    if env.environment_mode(baseline) != env.environment_mode(current):
        raise ValueError("Cannot compare different reference environment modes")
    if baseline.get("ground_detail", "reference") != current.get("ground_detail", "reference"):
        raise ValueError("Cannot compare different ground detail settings")


TIMED = ("wide_establishing", "rock_foliage")
AERIAL_HEIGHTS = {"aerial_60m": 60, "aerial_120m": 120}
SHADERS = ("M_AIBiome_Ground", "M_AIBiome_GroundedRock")
LEGACY_ROLES = dict(zip(SHADERS, ("ground", "rock")))
REQUIRED_SLOTS = frozenset(("TreeMeshes", "BoulderMeshes", "FernMeshes", "GrassMeshes",
                            "LitterMeshes", "LeafMeshes", "DeadwoodMeshes", "ShrubMeshes"))
PROFILES = {"realtime_strict": (15, 30), "walkable_cinematic": (30, 45)}
AREAS = {"tile": 62500, "local": math.pi * 25}
ORDER = ("PASS", "WARN", "FAIL")


def clearance(rocks, plants):
    """Signed cm from plant pivots to inscribed XY circles (cx, cy, radius in cm)."""
    worst = None
    deep = 0
    for x, y, radius in rocks:
        for px, py in plants:
            gap = math.hypot(px - x, py - y) - radius
            worst = gap if worst is None else min(worst, gap)
            deep += gap < -max(20, radius * .35)
    return dict(rocks=len(rocks), plants=len(plants), min_cm=worst, deep_pairs=deep)


def profile_name(report, profile=None):
    name = profile if profile is not None else report.get("profile", "realtime_strict")
    if name not in PROFILES:
        raise ValueError(f"Expected one of {tuple(PROFILES)}, got {name!r}")
    return name


def evaluate_gates(report, profile=None):
    rows = []
    fail_fps, warn_fps = PROFILES[profile_name(report, profile)]

    def gate(name, value, rule, fail, warn=False):
        rows.append(dict(metric=name, value=value, threshold=rule,
                         status="FAIL" if fail else "WARN" if warn else "PASS"))

    for key in ("missing_asset_slots", "megaplant_selected", "megaplant_spawned"):
        gate(key, report.get(key), "must be empty", report.get(key) != [])
    shaders = report.get("shaders", {})
    # Reports from 4B/4C used asset names as keys without an explicit role.
    roles = {row.get("role", LEGACY_ROLES.get(name)) for name, row in shaders.items()}
    for role in ("ground", "rock"):
        if role not in roles:
            gate(role, None, "assigned material required", True)
    for name, shader in shaders.items():
        errors = shader.get("errors")
        gate(name, errors, "0 error expressions", errors != 0)
        gate(name + " metadata", shader.get("version"), "warn if version or instruction counts unavailable",
             False, not shader.get("version") or any(shader.get(k) is None for k in ("pixel", "vertex")))
    slots = report.get("slots", {})
    active = {k for k, s in slots.items() if s.get("tile", {}).get("count", 0) > 0}
    gate("active slots", len(active), "all eight reference slots active", active != REQUIRED_SLOTS)
    for slot, data in slots.items():
        for scope, area in AREAS.items():
            item = data.get(scope, {})
            count, density = item.get("count", -1), item.get("per_m2", -1)
            invalid = count < 0 or not math.isclose(count / area, density, rel_tol=1e-5)
            if scope == "tile":
                invalid |= count == 0
            gate(f"{slot}.{scope}", density, "consistent density, tile >0, local >=0, warn >100/m²",
                 invalid, density > 100)
    for group in ("hero", "scatter"):
        sample = report.get("clearance", {}).get(group, {})
        deep = sample.get("deep_pairs")
        gate("clearance." + group, deep, "zero deep pairs, nonempty sample",
             deep != 0 or not sample.get("rocks") or not sample.get("plants"))
    timed = list(TIMED)
    if "stream_bank" in report.get("performance", {}) or (
            "cover_visibility" in report and (report.get("scene_integrity") or {}).get("water_requested")):
        timed.append("stream_bank")
    if "cover_visibility" in report:
        timed.extend(AERIAL_HEIGHTS)
        fail_fps = max(45, fail_fps)
    for name in timed:
        timing = report.get("performance", {}).get(name, {})
        fps, ms = timing.get("fps", 0), timing.get("ms", 0)
        gate(name, fps, f"valid reciprocal ms/FPS, fail <{fail_fps} FPS, warn <{warn_fps}",
             fps < fail_fps or not math.isclose(fps * ms, 1000, rel_tol=.001), fps < warn_fps)
    if "cover_visibility" in report:
        vis = report["cover_visibility"]
        components = report.get("cover_components", [])
        wpo_cfg = vis.get("wpo_disable_cm", 0)
        clip_cfg = vis.get("opacity_mask_clip") or {}
        for slot, scale in vis["lod_scales"].items():
            actual = [c for c in components if c["slot"] == slot]
            count = sum(c["count"] for c in actual)
            expected_wpo = wpo_cfg.get(slot, 0) if isinstance(wpo_cfg, dict) else int(wpo_cfg)
            expected_clip = clip_cfg.get(slot)
            invalid = not actual or count != slots.get(slot, {}).get("tile", {}).get("count")
            invalid |= any(
                not c["evaluate_wpo"]
                or c["wpo_disable_cm"] != expected_wpo
                or not math.isclose(c["lod_scale"], scale, abs_tol=1e-5)
                or (expected_clip is not None and (
                    c.get("opacity_mask_clip") is None
                    or not math.isclose(c["opacity_mask_clip"], expected_clip, abs_tol=1e-4)
                ))
                for c in actual
            )
            rule = f"all tile instances at LOD scale {scale}, WPO disable {expected_wpo} cm"
            if expected_clip is not None:
                rule += f", opacity clip {expected_clip}"
            gate(slot + ".visibility", count, rule, invalid)
    water = report.get("water_integrity")
    if isinstance(water, dict) and water.get("water_active"):
        hard_fail = int(water.get("hard_fail_total", 0))
        minor_litter = int(water.get("minor_litter_total", 0))
        gate("water_integrity",
             f"hard={hard_fail}, litter={minor_litter}",
             "0 underwater trees/shrubs/grass/ferns/deadwood; warn on stray litter",
             hard_fail > 0, minor_litter > 0)
    scene = report.get("scene_integrity")
    if env.environment_mode(report) == env.FULL:
        evidence = scene or {}
        expected = f"AI_Biome_{report.get('slug')}_Surroundings"
        gate("surroundings_required", evidence.get("surroundings"), "matching terrain mesh and distant woodland",
             evidence.get("surroundings") != [expected] or not evidence.get("surroundings_mesh")
             or not evidence.get("distant_trees"))
        # 50 x 50 cells. Allow natural gaps and the creek, but catch a stripped perimeter.
        empty = report.get("spatial", {}).get("cover_5m", {}).get("empty_cells")
        gate("groundcover_empty_cells", empty, "at most 1% of 5 m cells without grass or ferns",
             empty is None or not 0 <= empty <= 25)
    if isinstance(scene, dict):
        error = scene.get("terrain_error_cm")
        gate("terrain_matches_heightmap", error, "within 15 cm of the pack heightmap",
             error is None or error > 15)
        gate("cameras_above_ground", scene.get("cameras_below_ground"), "no camera below the landscape",
             scene.get("cameras_below_ground") != [])
        if env.environment_mode(report) == env.ISOLATED:
            gate("no_surroundings", scene.get("surroundings"), "single tile without distant hills",
                 scene.get("surroundings") != [])
        if scene.get("water_requested"):
            stream = scene.get("stream") or {}
            gate("stream_present", stream.get("mesh_present", False), "water mesh in the level",
                 not stream.get("mesh_present"))
            for key, rule in (("dry_bed", "bed below the water"), ("floating_edges", "mesh edges buried in banks"),
                              ("uphill_steps", "water never rises downstream")):
                gate("stream_" + key, stream.get(key), rule, stream.get(key) != 0 or not stream.get("checked"))
            gate("stream_excavation_m", stream.get("max_cut_m"), "warn over the WaterSpec max_cut_m",
                 False, bool(stream.get("cut_exceeded")))
            ext = scene.get("stream_extension")
            if isinstance(ext, dict):
                gate("stream_ext_dry_bed", ext.get("dry_bed"), "exterior surroundings channel carved below water",
                     ext.get("dry_bed") != 0 or not ext.get("checked"))
                gate("stream_ext_floating_edges", ext.get("floating_edges"),
                     "exterior ribbon edges buried in surroundings banks", ext.get("floating_edges") != 0)
                gate("stream_ext_uphill_steps", ext.get("uphill_steps"), "extended water never rises downstream",
                     ext.get("uphill_steps") != 0)
    return rows


def compare_validation_runs(baseline, current, profile=None):
    """Return absolute gate issues and relative changes with strict tolerance boundaries."""
    check_environment(baseline, current)
    profile = profile_name(current, profile)
    rows = [dict(row, baseline=None) for row in evaluate_gates(current, profile) if row["status"] != "PASS"]

    def compare(key, old, new, rule, fail, warn=False):
        rows.append(dict(metric=key, baseline=old, value=new, threshold=rule,
                         status="FAIL" if fail else "WARN" if warn else "PASS"))

    for slot in sorted(baseline["slots"].keys() | current["slots"].keys()):
        if slot not in baseline["slots"] or slot not in current["slots"]:
            compare(slot, slot in baseline["slots"], slot in current["slots"], "same active slots", True)
            continue
        for scope in AREAS:
            for field in ("count", "per_m2"):
                a, b = (r["slots"][slot][scope][field] for r in (baseline, current))
                # Counts share a fixed area. Division can put exactly 20% one ULP over.
                drift = round(abs(b - a) / a, 12) if a else (1 if b else 0)
                compare(f"{slot}.{scope}.{field}", a, b, "warn >10%, fail >20% (zero must stay zero)",
                        drift > .20, drift > .10)
    for group in ("hero", "scatter"):
        a, b = (r["clearance"][group] for r in (baseline, current))
        compare(group + ".deep_pairs", a["deep_pairs"], b["deep_pairs"], "no increase",
                b["deep_pairs"] > a["deep_pairs"])
        x, y = a["min_cm"], b["min_cm"]
        compare(group + ".min_cm", x, y, "warn >10 cm worse, fail >20 cm worse",
                y is None or y < x - 20, y < x - 10 if y is not None else False)
    for name in TIMED:
        for field, sign in (("fps", -1), ("ms", 1)):
            a, b = (r["performance"][name][field] for r in (baseline, current))
            delta = sign * (b - a) / a
            if profile == "walkable_cinematic":
                # Compare both units against the same budget. A fast close-up
                # must not turn 45 FPS into a failure via reciprocal ms drift.
                old = baseline["performance"][name]["fps"]
                fps = current["performance"][name]["fps"]
                budget = min(old, 90.0)
                compare(name + "." + field, a, b, "90 FPS cap, warn below half, fail below one third",
                        fps < budget / 3, fps < budget / 2)
            else:
                compare(name + "." + field, a, b, "warn >5% worse, fail >10% worse",
                        delta > .10 + 1e-9, delta > .05 + 1e-9)
            rows[-1].update(delta=b - a, delta_percent=100 * (b - a) / a)
    return rows


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write(path, data, mode="w"):
    payload = json.dumps(data, indent=2, allow_nan=False)
    with path.open(mode, encoding="utf-8") as stream:
        stream.write(payload + "\n")


def promote_baseline(report_path, name):
    """Lock a reviewed PASS report once, alongside the run directories."""
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError("Use a simple baseline name")
    report = read(report_path)
    if env.environment_mode(report) == env.FULL and not name.startswith("full_environment_"):
        raise ValueError("Full environment baseline names must start with full_environment_")
    if env.environment_mode(report) == env.ISOLATED and name.startswith("full_environment_"):
        raise ValueError("Reserved full_environment_ baseline name")
    if report.get("status") != "PASS" or any(g["status"] != "PASS" for g in evaluate_gates(report)):
        raise ValueError("Only passing reports can be promoted")
    path = Path(report_path).parent.parent / "baselines" / (name + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, report, "x")
    return path


def _spatial_summary(report, diff):
    data = report.get("spatial")
    if not data:
        return []
    cover = data["cover_5m"]
    lines = ["", "## Spatial diagnostics (unscored)", "",
             f"{data['total_instances']:,} instances. Canopy proxy covers {data['canopy_area_m2']:,} m² "
             "(1 m cells within 5 m of an instanced tree). Open means outside that radius.", "",
             "| Slot | Canopy / m² | Open / m² | Canopy / open | Fraction near trees |", "|---|---:|---:|---:|---:|"]
    for slot, row in data["associations"].items():
        ratio = row.get("canopy_to_open")
        if ratio is None and row["canopy_per_m2"] is not None and row["open_per_m2"]:
            ratio = row["canopy_per_m2"] / row["open_per_m2"]
        contrast = f"{ratio:.2f}×" if ratio is not None else "—"
        lines.append(f"| {slot} | {row['canopy_per_m2']} | {row['open_per_m2']} | {contrast} | {row['near_tree_fraction']} |")
    lines += ["", "Shrubs per m² by distance from clearing centre", ""]
    for band, row in data["shrub_bands_m"].items():
        lines.append(f"- {band} m — {row['per_m2']} ({row['count']} shrubs)")
    lines += ["", f"Grass and ferns per 5 m square — coefficient of variation {cover['cv']}, "
              f"95th percentile {cover['p95']}, peak {cover['max']}, empty cells {cover['empty_cells']}.",
              f"Central 20 × 20 m — {cover['centre_per_m2']:.2f}/m², {cover['centre_empty_cells']} of 16 cells empty."]
    notes = []
    if not 300000 <= data["total_instances"] <= 318000:
        notes.append("Outside the 300k–318k reference budget")
    height = report["slots"].get("GrassMeshes", {}).get("median_height_cm")
    if height is not None and abs(height - 48.75) > 48.75 * .05:
        notes.append(f"Grass median {height} cm outside ±5% of 48.75 cm")
    target = 45 if profile_name(report) == "walkable_cinematic" else 83
    if report["performance"]["wide_establishing"]["fps"] < target:
        notes.append(f"Wide cadence below {target} FPS")
    for entry in diff:
        if entry["metric"].endswith(".local.count") and entry["status"] == "FAIL":
            notes.append(f"5 m rock_foliage drift in {entry['metric']} ({entry['baseline']} → {entry['value']})")
    data["notes"] = notes
    return lines + [""] + [f"- **Review** {note}" for note in notes]


def publish(folder, report, baseline=None):
    gates = evaluate_gates(report)
    diff = compare_validation_runs(baseline, report) if baseline else []
    status = max((g["status"] for g in gates + diff), key=ORDER.index)
    lines = [f"# {report['run_id']} — {status}", "",
             f"Foreground Game View · editor viewport cadence · {profile_name(report)} "
             f"· {env.environment_mode(report)} · ground {report.get('ground_detail', 'reference')}", ""]
    if baseline:
        lines.append(f"Compared with {baseline.get('slug', '')} ({baseline['run_id']})")
    for name, t in report["performance"].items():
        change = ""
        if baseline and name in baseline["performance"]:  # A dry baseline has no stream_bank view.
            old = baseline["performance"][name]
            change = f" (Δ {t['ms']-old['ms']:+.3f} ms / {t['fps']-old['fps']:+.3f} FPS)"
        lines.append(f"- {name} {t['ms']:.2f} ms / {t['fps']:.2f} FPS{change}")
    for name, s in report["shaders"].items():
        lines.append(f"- {s.get('name', name)} v{s.get('version')} · {s.get('errors')} errors · "
                     f"pixel / vertex instructions {s.get('pixel')} / {s.get('vertex')}")
    water = report.get("water_integrity")
    if isinstance(water, dict) and water.get("water_active"):
        lines.append(f"- water_integrity · checked {water.get('checked_instances', 0):,} instances · "
                     f"underwater hard={water.get('hard_fail_total', 0)} · "
                     f"litter={water.get('minor_litter_total', 0)}")
    lines += ["", "| Slot | Tile count | Local count | Median height cm |", "|---|---:|---:|---:|"]
    for name, s in report["slots"].items():
        lines.append(f"| {name} | {s['tile']['count']} | {s['local']['count']} | {s.get('median_height_cm', '—')} |")
    lines.extend(_spatial_summary(report, diff))
    for name, rows in (("Gates", gates), ("Regression", diff)):
        if not rows:
            continue
        lines += ["", "## " + name, "", "| Metric | Baseline | Current | Rule | Status |", "|---|---|---|---|---|"]
        for g in rows:
            if rows is diff and g["status"] == "PASS":
                continue
            lines.append(f"| {g['metric']} | {g.get('baseline', '—')} | {g['value']} | {g['threshold']} | {g['status']} |")
        if rows is diff and all(g["status"] == "PASS" for g in rows):
            lines.append("| All comparisons | | | Within tolerance | PASS |")
    if baseline:
        _write(folder / "diff.json", dict(baseline=baseline["run_id"], status=status, entries=diff))
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return status, gates


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--promote")
    action.add_argument("--compare", type=Path)
    args = parser.parse_args()
    if args.promote:
        print(promote_baseline(args.report, args.promote))
    else:
        result, _ = publish(args.report.parent, read(args.report), read(args.compare))
        print(result)
        raise SystemExit(int(result == "FAIL"))

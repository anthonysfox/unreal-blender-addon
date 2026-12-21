"""Standalone offline CLI: python ue5_validation_report.py REPORT (--promote NAME | --compare BASELINE_JSON)."""

import argparse
import json
import math
from pathlib import Path
import re

TIMED = ("wide_establishing", "rock_foliage")
SHADERS = ("M_AIBiome_Ground", "M_AIBiome_GroundedRock")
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


def evaluate_gates(report):
    rows = []

    def gate(name, value, rule, fail, warn=False):
        rows.append(dict(metric=name, value=value, threshold=rule,
                         status="FAIL" if fail else "WARN" if warn else "PASS"))

    for key in ("missing_asset_slots", "megaplant_selected", "megaplant_spawned"):
        gate(key, report.get(key), "must be empty", report.get(key) != [])
    for name in SHADERS:
        shader = report.get("shaders", {}).get(name, {})
        errors = shader.get("errors")
        gate(name, errors, "0 error expressions", errors != 0)
        gate(name + " metadata", shader.get("version"), "warn if version or instruction counts unavailable",
             False, not shader.get("version") or any(shader.get(k) is None for k in ("pixel", "vertex")))
    slots = report.get("slots", {})
    gate("active slots", len(slots), "at least one", not slots)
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
        gate("clearance." + group, deep, "depth >max(20 cm, 35% radius): warn 1–2 pairs, fail ≥3 or no sample",
             deep is None or deep >= 3 or not sample.get("rocks") or not sample.get("plants"), bool(deep))
    for name in TIMED:
        timing = report.get("performance", {}).get(name, {})
        fps, ms = timing.get("fps", 0), timing.get("ms", 0)
        gate(name, fps, "valid reciprocal ms/FPS, fail <15 FPS, warn <30",
             fps < 15 or not math.isclose(fps * ms, 1000, rel_tol=.001), fps < 30)
    return rows


def compare_validation_runs(baseline, current):
    """Return absolute gate issues and relative changes with strict tolerance boundaries."""
    rows = [dict(row, baseline=None) for row in evaluate_gates(current) if row["status"] != "PASS"]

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
            compare(name + "." + field, a, b, "warn >5% worse, fail >10% worse",
                    delta > .10 + 1e-9, delta > .05 + 1e-9)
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
    if report.get("status") != "PASS" or any(g["status"] != "PASS" for g in evaluate_gates(report)):
        raise ValueError("Only passing reports can be promoted")
    path = Path(report_path).parent.parent / "baselines" / (name + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, report, "x")
    return path


def publish(folder, report, baseline=None):
    gates = evaluate_gates(report)
    diff = compare_validation_runs(baseline, report) if baseline else []
    status = max((g["status"] for g in gates + diff), key=ORDER.index)
    lines = [f"# {report['run_id']} — {status}", "", "Foreground Game View · editor viewport cadence", ""]
    for name, t in report["performance"].items():
        lines.append(f"- {name} {t['ms']:.2f} ms / {t['fps']:.2f} FPS")
    for name, s in report["shaders"].items():
        lines.append(f"- {name} v{s.get('version')} · pixel / vertex instructions {s.get('pixel')} / {s.get('vertex')}")
    lines += ["", "| Slot | Tile count | Local count | Median height cm |", "|---|---:|---:|---:|"]
    for name, s in report["slots"].items():
        lines.append(f"| {name} | {s['tile']['count']} | {s['local']['count']} | {s.get('median_height_cm', '—')} |")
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

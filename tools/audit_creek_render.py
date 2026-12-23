"""Check completed creek MRQ jobs against the project's editor logs, offline."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


def render_events(lines, run_id):
    """Ignore warnings outside the selected job, including earlier benchmark runs."""
    job = None
    for line in lines:
        if "MoviePipelineLinearExecutorBase starting job [" in line:
            job = dict(mode=None, vertex_overflows=0, index_overflows=0)
        if job is None:
            continue
        if 'Applying CVar "r.RayTracing.Nanite.Mode"' in line:
            match = re.search(r"NewValue:\s*([\d.]+)", line)
            if match:
                job["mode"] = float(match[1])
        override = re.search(r'r\.RayTracing\.Nanite\.Mode\s*=\s*"?([0-9.]+)', line)
        if override and float(override[1]) != 0:
            job["mode"] = float(override[1])
        for kind in ("vertex", "index"):
            if f"Nanite Ray Tracing {kind} buffer overflow" in line:
                job[kind+"_overflows"] += 1
        if "Creek render success=" in line:
            path = line.strip().replace("\\", "/")
            if f"/{run_id}/" in path:
                job["route"] = path.rsplit("/", 1)[-1]
                job["ok"] = ("Creek render success=True" in line and job["mode"] == 0
                             and not job["vertex_overflows"] and not job["index_overflows"])
                yield job
            job = None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Saved/AIBiome/validation/<timestamp>")
    run = parser.parse_args().run.resolve()
    if not (run/"report.json").is_file():
        parser.error("Expected a validation folder with report.json")
    logs = run.parents[2]/"Logs"
    results = {}
    for log in sorted(logs.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
        with log.open(encoding="utf-8", errors="replace") as stream:
            for row in reversed(list(render_events(stream, run.name))):
                results.setdefault(row["route"], dict(row, log=log.name))
    for route in ("creek_flight", "creek_cinematic"):
        if (run/route).is_dir() and route not in results:
            results[route] = dict(ok=False, reason="No matching completion record")
    print(json.dumps(results or {"error": "No creek renders found"}, indent=2))
    return 0 if results and all(r["ok"] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())

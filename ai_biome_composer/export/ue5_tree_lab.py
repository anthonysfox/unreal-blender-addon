"""Phase 4H.1b: procedural cedar structural variation experiment (opt-in, isolated).

Proves or disproves that Python can grow genuinely different PVE trees: three working copies
of the Himalayan Cedar graph, structural seeds A=1337, B=2049, C=1337, everything else fixed.
A and C must reproduce each other; B must differ in branch structure.

Self-contained (stdlib only) so it can be loaded straight from the repository without
rebuilding the plugin:

    import importlib.util as u, sys
    s = u.spec_from_file_location("ue5_tree_lab", r"<repo>/ai_biome_composer/export/ue5_tree_lab.py")
    lab = u.module_from_spec(s); sys.modules["ue5_tree_lab"] = lab; s.loader.exec_module(lab)
    lab.run_cedar_experiment()

Safety rules enforced here, not left to the caller:
- The source graph, its presets and the supplied A-H meshes are only read. Every write goes to a
  working copy made with ProceduralVegetationEditorSubsystem.CreateGraph, and the copy's
  isolation is verified before any write. There is no fallback to the original.
- Exports use ExportWithSettings into /Game/AIBiome/TreeLab only, with saving off; only lab
  assets are saved afterwards. Nothing is registered in the production asset catalog.
- Setter calls are never trusted: each write is read back, and the source is re-read.
- Waiting uses Slate post-tick callbacks with explicit stages, timeouts and cancellation.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

LAB_ROOT = "/Game/AIBiome/TreeLab"
WORK_FOLDER = f"{LAB_ROOT}/Work"
MESH_FOLDER = f"{LAB_ROOT}/Meshes"
REPORT_SUBDIR = ("AIBiome", "TreeLab")

SOURCE_ASSET = "/Game/Megaplant_Library/Tree_Himalayan_Cedar/Tree_Himalayan_Cedar_01/PVE_Himalayan_Cedar_01"
DEFAULT_MESH = "Tree_Himalayan_Cedar_01_A"
DEFAULT_SPECIMENS = (("A", 1337), ("B", 2049), ("C", 1337))
REPRODUCE_PAIR = ("A", "C")
VARIATION_PAIR = ("A", "B")

GROWER = "PVGrowerSettings"
FOLIAGE_DISTRIBUTOR = "PVFoliageDistributorSettings"
GRAFT_DISTRIBUTOR = "PVGraftDistributorSettings"
MAIN_PIN = "In"
# Nodes whose main data input isn't "In". The Graft Distributor grafts its "Graft" input (a separately grown
# twig) onto its "Skeleton" input (the tree being built): PVGraftDistributorSettings.cpp, InputPinProperties.
MAIN_PIN_BY_CLASS = {GRAFT_DISTRIBUTOR: "Skeleton"}
TARGET_MODES = ("upstream", "main", "primary")
# Nanite shape preservation for lab exports. VOXELIZE matches the supplied cedars and holds the crown's volume
# at a distance, but its Nanite build is ~85% of each export (~200 s vs ~35 s with NONE). The comparison reads
# the source model, which this setting doesn't change, so pass "NONE" for measurement-only seed sweeps.
SHAPE_PRESERVATION = ("NONE", "PRESERVE_AREA", "VOXELIZE")
LAB_SHAPE_PRESERVATION = "VOXELIZE"
# Standalone override inputs on a Grower. Each replaces one parameter group; none carries RandomSeed
# or GrowthCycles (PVGrowerSettings.cpp, FPVGrowerElement::ExecuteInternal).
GROWER_PARAM_INPUTS = frozenset(("Phyllotaxy", "Phototropism", "Bifurcation", "AgeSenescence", "LightSenescence",
                                 "Guide", "Gravity", "Foliage", "Growth", "Auxin", "Directional"))
STRUCT_FIELD_TEXT = {"random_seed": "RandomSeed", "growth_cycles": "GrowthCycles"}
UINT32_MAX = 2 ** 32 - 1

EXECUTION_TIMEOUT_S = 900.0
EXPORT_TIMEOUT_S = 1200.0
RUN_TIMEOUT_S = 3600.0

# Structural comparison. All lengths in cm, on the woody mesh's own vertices.
VOXEL_CM = 10.0
BANDS = 10
NEAREST_SAMPLE = 1500
NEAREST_MAX_SHELL = 4  # voxels; farther is reported as the cap
MIN_POINTS = 1000
TOLERANCES = {
    "reproduce": {"coverage_min": 0.995, "jaccard_min": 0.98, "bounds_cm_max": 1.0, "count_rel_max": 0.001,
                  "fail_coverage_below": 0.95},
    "variation": {"coverage_max": 0.80, "nearest_p95_cm_min": 15.0,
                  "identical_coverage_min": 0.99, "identical_jaccard_min": 0.97},
}

STAGES = ("prepare", "copy", "apply", "verify", "execute", "await_execution", "export", "await_export",
          "inspect", "compare", "protect", "save", "report", "cleanup")


# ---------------------------------------------------------------- planning and guards

def package_of(path: str) -> str:
    """'/Game/A/B.B:Sub' -> '/Game/A/B'."""
    return str(path or "").split(":", 1)[0].split(".", 1)[0].rstrip("/")


def is_lab_path(path: str) -> bool:
    pkg = package_of(path)
    return pkg.startswith(LAB_ROOT + "/") and ".." not in pkg


def require_lab_path(path: str) -> str:
    if not is_lab_path(path):
        raise PermissionError(f"Refusing to touch {path!r}: outside {LAB_ROOT}.")
    return package_of(path)


def plan_cedar_experiment(mesh_name: str = DEFAULT_MESH, specimens: Iterable[tuple[str, int]] = DEFAULT_SPECIMENS, *,
                          targets: str | Iterable[str] = "upstream", mesh_type: str = "STATIC_MESH",
                          nanite_foliage: bool | None = None, shape_preservation: str | None = LAB_SHAPE_PRESERVATION,
                          keep_work: bool = True, save: bool = True, source: str = SOURCE_ASSET) -> dict[str, Any]:
    """Deterministic experiment plan. Raises ValueError for a plan that can't isolate structure."""
    rows = [(str(label), int(seed)) for label, seed in specimens]
    labels = [label for label, _ in rows]
    if len(set(labels)) != len(labels) or not all(re.fullmatch(r"[A-Za-z0-9]+", label) for label in labels):
        raise ValueError("Specimen labels must be unique and alphanumeric.")
    if not all(0 <= seed <= UINT32_MAX for _, seed in rows):
        raise ValueError("Seeds must fit RandomSeed (uint32).")
    seeds = dict(rows)
    for pair in (REPRODUCE_PAIR, VARIATION_PAIR):
        if not set(pair) <= set(seeds):
            raise ValueError(f"Specimens {pair} are required.")
    if seeds[REPRODUCE_PAIR[0]] != seeds[REPRODUCE_PAIR[1]]:
        raise ValueError("The reproduction pair must share a seed.")
    if seeds[VARIATION_PAIR[0]] == seeds[VARIATION_PAIR[1]]:
        raise ValueError("The variation pair must use different seeds.")
    if isinstance(targets, str):
        if targets not in TARGET_MODES:
            raise ValueError(f"targets must be one of {TARGET_MODES} or a list of Grower node names.")
    else:
        targets = [str(t) for t in targets]
        if not targets or len(set(targets)) != len(targets) or not all(targets):
            raise ValueError("An explicit targets list needs unique, non-empty Grower node names.")
    if shape_preservation is not None and shape_preservation not in SHAPE_PRESERVATION:
        raise ValueError(f"shape_preservation must be None or one of {SHAPE_PRESERVATION}.")
    if mesh_type not in ("STATIC_MESH", "SKELETAL_MESH"):
        raise ValueError("mesh_type must be 'STATIC_MESH' or 'SKELETAL_MESH'.")
    out = []
    for label, seed in rows:
        folder = f"{MESH_FOLDER}/{label}"
        name = f"SM_CedarLab_{label}"
        out.append({"label": label, "seed": seed, "work_name": f"PVE_CedarLab_{label}",
                    "work_path": f"{WORK_FOLDER}/PVE_CedarLab_{label}", "mesh_folder": folder,
                    "mesh_name": name, "mesh_path": f"{folder}/{name}"})
    return {"source": package_of(source), "mesh_name": str(mesh_name), "targets": targets, "mesh_type": mesh_type,
            "nanite_foliage": nanite_foliage, "shape_preservation": shape_preservation, "keep_work": bool(keep_work),
            "save": bool(save), "specimens": out}


# ---------------------------------------------------------------- graph topology (read-only)
#
# A snapshot is plain data: {"package", "path", "nodes": {name: {"class", "settings_path", "inputs":
# {pin_label: [[upstream_node, upstream_pin_label], ...]}, "declaration", "grower", "random_seed"}}}.

def _is_reroute(node: dict[str, Any]) -> bool:
    return "Reroute" in str(node.get("class", ""))


def _main_pins(node: dict[str, Any]) -> set[str]:
    inputs = node.get("inputs") or {}
    if _is_reroute(node):
        return set(inputs)
    special = MAIN_PIN_BY_CLASS.get(str(node.get("class", "")))
    if special and special in inputs:
        return {special}
    if MAIN_PIN in inputs:
        return {MAIN_PIN}
    connected = [label for label, edges in inputs.items() if edges]
    return set(connected) if len(connected) == 1 else set()


def _upstream_edges(snapshot: dict[str, Any], name: str) -> list[tuple[str, str]]:
    """(pin_label, upstream_node) pairs, including a named reroute's declaration when no edge shows it."""
    node = snapshot["nodes"][name]
    edges = [(label, up[0]) for label, ups in (node.get("inputs") or {}).items() for up in ups]
    declaration = node.get("declaration")
    if declaration and not any(up == declaration for _, up in edges):
        edges.append((MAIN_PIN, declaration))
    return edges


def trace_upstream(snapshot: dict[str, Any], start: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Every node feeding ``start``: depth, whether it is on the main data chain, and the side pin it entered by."""
    nodes = snapshot["nodes"]
    seen: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    queue = [(start, 0, True, None)]
    while queue:
        name, depth, main, via = queue.pop(0)
        node = nodes[name]
        mains = _main_pins(node)
        connected = sorted(label for label, ups in (node.get("inputs") or {}).items() if ups)
        if main and not mains and len(connected) > 1:
            problems.append(f"Main chain stops at {name} ({node.get('class')}): none of its inputs {connected} is a "
                            "known main pin, so Growers above it are labelled side. Add its class to MAIN_PIN_BY_CLASS.")
        for label, up in _upstream_edges(snapshot, name):
            if up not in nodes:
                problems.append(f"{name}.{label} is connected to {up!r}, which is not in the graph snapshot")
                continue
            up_main = main and (label in mains or (label == MAIN_PIN and _is_reroute(node)))
            up_via = via if via or up_main else f"{name}.{label}"
            old = seen.get(up)
            if old is None or (up_main and not old["main"]):
                seen[up] = {"depth": depth + 1, "main": up_main, "via": None if up_main else up_via}
                queue.append((up, depth + 1, up_main, None if up_main else up_via))
    seen.pop(start, None)
    return seen, problems


def resolve_export_growers(snapshot: dict[str, Any], exports: list[dict[str, Any]], mesh_name: str) -> dict[str, Any]:
    """Find the Export node that writes ``mesh_name`` and the Growers it depends on, without guessing."""
    out: dict[str, Any] = {"ok": False, "mesh_name": mesh_name, "export": None, "growers": [], "primary": None,
                           "foliage_seeds": {}, "graft_seeds": {}, "warnings": [], "diagnostics": [],
                           "export_map": {e["mesh_name"]: e["node"] for e in exports}}
    matches = [e for e in exports if e.get("mesh_name") == mesh_name]
    if len(matches) != 1:
        out["diagnostics"].append(f"{len(matches)} Export nodes write {mesh_name!r}. Exports: {out['export_map']}")
        return out
    export = out["export"] = matches[0]
    nodes = snapshot["nodes"]
    if export["node"] not in nodes:
        out["diagnostics"].append(f"Export node {export['node']!r} is not among the graph's nodes; "
                                  "check node names against get_export_settings().node_name.")
        return out
    upstream, problems = trace_upstream(snapshot, export["node"])
    out["diagnostics"].extend(problems)
    reach = {e["mesh_name"]: trace_upstream(snapshot, e["node"])[0] for e in exports
             if e["node"] in nodes and e["mesh_name"] != mesh_name}
    growers = [name for name in upstream if nodes[name].get("class") == GROWER]
    if not growers:
        pins = {label: edges for label, edges in (nodes[export["node"]].get("inputs") or {}).items()}
        out["diagnostics"].append(f"No Grower feeds {export['node']}. Its input pins and edges: {pins}")
        return out
    main = [g for g in growers if upstream[g]["main"]]
    roots = [g for g in main if not any(nodes[n].get("class") == GROWER and info["main"]
                                         for n, info in trace_upstream(snapshot, g)[0].items())]
    if len(roots) == 1:
        out["primary"] = roots[0]
    else:
        out["warnings"].append(f"Primary structural Grower is ambiguous: {len(roots)} chain roots {sorted(roots)}.")
    order = sorted(main, key=lambda g: -upstream[g]["depth"])
    for name in sorted(growers, key=lambda g: (not upstream[g]["main"], -upstream[g]["depth"], g)):
        node = nodes[name]
        params = dict(node.get("grower") or {})
        connected = {label for label, edges in (node.get("inputs") or {}).items() if edges and label != MAIN_PIN}
        out["growers"].append({
            "node": name, "settings_path": node.get("settings_path", ""), "depth": upstream[name]["depth"],
            "role": ("primary" if name == out["primary"] else "chain_stage") if upstream[name]["main"] else "side",
            "stage": order.index(name) + 1 if name in order else None, "entered_via": upstream[name]["via"],
            "random_seed": params.get("random_seed"), "growth_cycles": params.get("growth_cycles"),
            "preset": params.get("preset", ""),
            "param_inputs": sorted(connected & GROWER_PARAM_INPUTS),
            "unknown_inputs": sorted(connected - GROWER_PARAM_INPUTS),
            "shared_with": sorted(m for m, ups in reach.items() if name in ups),
        })
        if connected - GROWER_PARAM_INPUTS:
            out["warnings"].append(f"{name} has connected inputs {sorted(connected - GROWER_PARAM_INPUTS)} that may "
                                   "override PCG-overridable fields such as GrowthCycles. RandomSeed is not overridable.")
    for name, info in upstream.items():
        cls = nodes[name].get("class")
        if cls in (FOLIAGE_DISTRIBUTOR, GRAFT_DISTRIBUTOR):
            key = "foliage_seeds" if cls == FOLIAGE_DISTRIBUTOR else "graft_seeds"
            out[key][name] = nodes[name].get("random_seed")
    out["ok"] = True
    return out


def target_growers(resolution: dict[str, Any], mode: str | list[str]) -> list[str]:
    """'upstream': every Grower feeding the export. 'main': the main-chain stages. 'primary': the chain root.
    A list names Growers explicitly; each must be one the export actually depends on."""
    rows = resolution["growers"]
    if not isinstance(mode, str):
        known = [g["node"] for g in rows]
        missing = [name for name in mode if name not in known]
        if missing:
            raise LookupError(f"Targets {missing} do not feed {resolution['export']['node']}; its Growers are {known}.")
        return list(mode)
    if mode == "primary":
        if not resolution.get("primary"):
            raise LookupError("targets='primary' needs an unambiguous primary Grower; use targets='upstream'.")
        return [resolution["primary"]]
    if mode == "main":
        chain = [g["node"] for g in rows if g["role"] in ("primary", "chain_stage")]
        if not chain:
            raise LookupError("targets='main' found no main-chain Grower; use targets='upstream'.")
        return chain
    return [g["node"] for g in rows]


# ---------------------------------------------------------------- isolation and nested writes

def verify_isolation(source_info: dict[str, str], copy_info: dict[str, str], source_snap: dict[str, Any],
                     copy_snap: dict[str, Any], targets: list[str], expected_path: str) -> dict[str, Any]:
    problems = []
    copy_pkg, source_pkg = package_of(copy_info.get("package", "")), package_of(source_info.get("package", ""))
    if copy_pkg != package_of(expected_path):
        problems.append(f"Working copy is {copy_pkg!r}, expected {package_of(expected_path)!r} "
                        "(CreateGraph picks a unique name when the requested one is taken).")
    if not is_lab_path(copy_pkg):
        problems.append(f"Working copy {copy_pkg!r} is outside {LAB_ROOT}.")
    if copy_pkg == source_pkg:
        problems.append("Working copy and source are the same package.")
    src_nodes, copy_nodes = source_snap["nodes"], copy_snap["nodes"]
    if set(src_nodes) != set(copy_nodes):
        problems.append(f"Node sets differ: {len(src_nodes)} source vs {len(copy_nodes)} copy.")
    for name in targets:
        src, dup = src_nodes.get(name), copy_nodes.get(name)
        if not src or not dup:
            problems.append(f"Target {name} missing from {'source' if not src else 'copy'}.")
            continue
        if package_of(dup.get("settings_path", "")) != copy_pkg:
            problems.append(f"{name} settings live in {package_of(dup.get('settings_path', ''))!r}, not the copy.")
        if dup.get("settings_path") == src.get("settings_path"):
            problems.append(f"{name} settings object is shared with the source.")
        if (dup.get("grower") or {}) != (src.get("grower") or {}):
            problems.append(f"{name} copy starts from different Grower values than the source.")
    return {"ok": not problems, "problems": problems, "copy_package": copy_pkg, "source_package": source_pkg}


def _call(value: Any) -> Any:
    return value() if callable(value) else value


def _struct_text(struct: Any, field: str) -> str | None:
    """export_text() with the written field masked, to prove nothing else in the struct changed."""
    export = getattr(struct, "export_text", None)
    if export is None:
        return None
    try:
        text = str(export())
    except Exception:
        return None
    return re.sub(rf"\b{STRUCT_FIELD_TEXT.get(field, field)}=[^,)]*", "", text)


def write_grower_field(settings: Any, field: str, value: int, *, source_settings: Any = None, node: str = "") -> dict[str, Any]:
    """Copy FPVGrowerParams, change one field, assign it back, then prove it with readbacks."""
    record: dict[str, Any] = {"node": node, "field": field, "requested": int(value), "original": None, "readback": None,
                              "ok": False, "error": "", "source_before": None, "source_after": None,
                              "source_unchanged": None, "other_fields_unchanged": None}
    try:
        before = settings.get_editor_property("grower_params")
        record["original"] = int(before.get_editor_property(field))
        before_text = _struct_text(before, field)
        if source_settings is not None:
            record["source_before"] = int(source_settings.get_editor_property("grower_params").get_editor_property(field))
    except Exception as exc:
        record["error"] = f"read before write: {type(exc).__name__}: {exc}"
        return record
    try:
        params = settings.get_editor_property("grower_params")
        params.set_editor_property(field, int(value))
        settings.set_editor_property("grower_params", params)
    except Exception as exc:
        record["error"] = f"write: {type(exc).__name__}: {exc}"
    try:
        after = settings.get_editor_property("grower_params")
        record["readback"] = int(after.get_editor_property(field))
        after_text = _struct_text(after, field)
        if before_text is not None and after_text is not None:
            record["other_fields_unchanged"] = before_text == after_text
        if source_settings is not None:
            record["source_after"] = int(source_settings.get_editor_property("grower_params").get_editor_property(field))
            record["source_unchanged"] = record["source_after"] == record["source_before"]
    except Exception as exc:
        record["error"] = (record["error"] + "; " if record["error"] else "") + f"readback: {type(exc).__name__}: {exc}"
    problems = []
    if record["original"] == record["requested"]:
        problems.append("requested value equals the original, so the write is unproven")
    if record["readback"] != record["requested"]:
        problems.append(f"readback {record['readback']} != requested {record['requested']}")
    if record["source_unchanged"] is False:
        problems.append("the source graph changed")
    if record["other_fields_unchanged"] is False:
        problems.append("other Grower fields changed")
    if problems and not record["error"]:
        record["error"] = "; ".join(problems)
    record["ok"] = not record["error"]
    return record


# ---------------------------------------------------------------- async result parsing

def async_status(result: Any) -> dict[str, Any]:
    complete = bool(_call(getattr(result, "is_complete", False)))
    return {"complete": complete, "error": str(_call(getattr(result, "error", "")) or "") if complete else "",
            "cancelled": bool(_call(getattr(result, "is_canceled", False))),
            "value": getattr(result, "value", None) if complete else None}


def parse_execution_value(value: Any) -> dict[str, Any]:
    messages = [{"node": str(getattr(m, "node_name", "")), "severity": str(getattr(m, "severity", "")),
                 "message": str(getattr(m, "message", ""))} for m in list(getattr(value, "messages", ()) or ())]
    return {"succeeded": bool(getattr(value, "succeeded", False)),
            "out_of_date": bool(getattr(value, "is_out_of_date", False)), "messages": messages}


_PART_RE = re.compile(r"come from: (.+?)\. They aren't in CreatedAssets")


def parse_export_value(value: Any) -> dict[str, Any]:
    nodes, parts = [], []
    for node in list(getattr(value, "nodes", ()) or ()):
        warnings = [str(w) for w in list(getattr(node, "warnings", ()) or ())]
        for w in warnings:
            match = _PART_RE.search(w)
            if match:
                parts.extend(p.strip() for p in match.group(1).split(","))
        nodes.append({"node": str(getattr(node, "node_name", "")), "status": str(getattr(node, "status", "")),
                      "message": str(getattr(node, "message", "")), "warnings": warnings,
                      "created": [package_of(str(a)) for a in list(getattr(node, "created_assets", ()) or ())]})
    return {"succeeded": bool(getattr(value, "succeeded", False)), "nodes": nodes, "part_packages": sorted(set(parts)),
            "warnings": [str(w) for w in list(getattr(value, "warnings", ()) or ())]}


def validate_export(parsed: dict[str, Any], node: str, expected_mesh: str) -> list[str]:
    problems = []
    if not parsed["succeeded"]:
        problems.append("export reported failure")
    rows = [n for n in parsed["nodes"] if n["node"] == node]
    if len(rows) != 1 or rows[0]["status"] != "Exported":
        problems.append(f"node {node} status {[n['status'] for n in rows] or 'missing'}: "
                        f"{'; '.join(n['message'] for n in rows if n['message'])}")
    created = [c for n in rows for c in n["created"]]
    if package_of(expected_mesh) not in created:
        problems.append(f"{expected_mesh} is not among the created assets {created}")
    outside = [c for c in created if not is_lab_path(c)]
    if outside:
        problems.append(f"export created assets outside {LAB_ROOT}: {outside}")
    return problems


# ---------------------------------------------------------------- structural measurement

def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))]


def describe_structure(points: list[tuple[float, float, float]]) -> dict[str, Any]:
    """Order-independent summary of a mesh's vertices: voxels, bounds, crown profile and trunk line."""
    if not points:
        return {"points": 0, "voxels": set(), "bounds": None, "bands": [], "signature": ""}
    xs, ys, zs = zip(*points)
    lo, hi = (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))
    voxels = {(math.floor(x / VOXEL_CM), math.floor(y / VOXEL_CM), math.floor(z / VOXEL_CM)) for x, y, z in points}
    span = max(hi[2] - lo[2], 1e-6)
    by_band: list[list[tuple[float, float]]] = [[] for _ in range(BANDS)]
    for x, y, z in points:
        by_band[min(BANDS - 1, int((z - lo[2]) / span * BANDS))].append((x, y))
    bands = []
    for i, pts in enumerate(by_band):
        radii = [math.hypot(x, y) for x, y in pts]
        inner = _percentile(radii, 0.10)
        core = [(x, y) for (x, y), r in zip(pts, radii) if r <= inner] or pts
        bands.append({"z_cm": round(lo[2] + span * (i + 0.5) / BANDS, 1), "points": len(pts),
                      "radius_p95_cm": round(_percentile(radii, 0.95), 2),
                      "centroid_cm": [round(sum(p[0] for p in pts) / len(pts), 2), round(sum(p[1] for p in pts) / len(pts), 2)] if pts else None,
                      "trunk_cm": [round(_percentile([p[0] for p in core], 0.5), 2), round(_percentile([p[1] for p in core], 0.5), 2)] if core else None})
    digest = hashlib.sha256()
    for p in sorted((round(x, 1), round(y, 1), round(z, 1)) for x, y, z in points):
        digest.update(repr(p).encode())
    return {"points": len(points), "voxels": voxels, "bounds": [list(map(lambda v: round(v, 2), lo)), list(map(lambda v: round(v, 2), hi))],
            "height_cm": round(span, 2), "bands": bands, "voxel_count": len(voxels), "signature": digest.hexdigest()}


def _coverage(a: set, b: set) -> float:
    if not a:
        return 0.0
    hit = 0
    for x, y, z in a:
        if (x, y, z) in b or any((x + i, y + j, z + k) in b for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)):
            hit += 1
    return hit / len(a)


def _nearest_cm(a: set, b: set) -> list[float]:
    ordered = sorted(a)
    step = max(1, len(ordered) // NEAREST_SAMPLE)
    out = []
    for x, y, z in ordered[::step]:
        found = None
        for shell in range(NEAREST_MAX_SHELL + 1):
            best = None
            for i in range(-shell, shell + 1):
                for j in range(-shell, shell + 1):
                    for k in range(-shell, shell + 1):
                        if max(abs(i), abs(j), abs(k)) == shell and (x + i, y + j, z + k) in b:
                            d = math.sqrt(i * i + j * j + k * k)
                            best = d if best is None else min(best, d)
            if best is not None:
                found = best
                break
        out.append(VOXEL_CM * (found if found is not None else NEAREST_MAX_SHELL + 1))
    return out


def compare_structures(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    va, vb = a.get("voxels") or set(), b.get("voxels") or set()
    union = va | vb
    nearest = _nearest_cm(va, vb) + _nearest_cm(vb, va)
    bands = []
    for ba, bb in zip(a.get("bands") or (), b.get("bands") or ()):
        ra, rb = ba["radius_p95_cm"], bb["radius_p95_cm"]
        bands.append(round(abs(ra - rb) / max(ra, rb, 1.0), 4))
    bounds = None
    if a.get("bounds") and b.get("bounds"):
        bounds = round(max(abs(p - q) for side in (0, 1) for p, q in zip(a["bounds"][side], b["bounds"][side])), 2)
    return {"points": [a.get("points", 0), b.get("points", 0)],
            "jaccard": round(len(va & vb) / len(union), 5) if union else 0.0,
            "coverage": round(min(_coverage(va, vb), _coverage(vb, va)), 5),
            "nearest_mean_cm": round(sum(nearest) / len(nearest), 2) if nearest else None,
            "nearest_p95_cm": round(_percentile(nearest, 0.95), 2) if nearest else None,
            "bounds_delta_cm": bounds, "crown_profile_delta_max": max(bands) if bands else None,
            "crown_profile_delta": bands, "same_signature": bool(a.get("signature")) and a.get("signature") == b.get("signature")}


def _count_delta(ma: dict[str, Any], mb: dict[str, Any]) -> float | None:
    deltas = []
    for key in ("vertices", "triangles"):
        x, y = ma.get(key), mb.get(key)
        if not isinstance(x, int) or not isinstance(y, int):
            return None
        deltas.append(abs(x - y) / max(x, y, 1))
    return max(deltas)


def classify_reproduction(cmp: dict[str, Any], mesh_a: dict[str, Any], mesh_c: dict[str, Any]) -> tuple[str, str]:
    t = TOLERANCES["reproduce"]
    if min(cmp["points"]) < MIN_POINTS:
        return "INCONCLUSIVE", f"fewer than {MIN_POINTS} vertices read back"
    counts = _count_delta(mesh_a, mesh_c)
    if cmp["coverage"] < t["fail_coverage_below"]:
        return "FAIL", f"coverage {cmp['coverage']} < {t['fail_coverage_below']}: same seed, different structure"
    ok = (cmp["coverage"] >= t["coverage_min"] and cmp["jaccard"] >= t["jaccard_min"]
          and cmp["bounds_delta_cm"] is not None and cmp["bounds_delta_cm"] <= t["bounds_cm_max"]
          and counts is not None and counts <= t["count_rel_max"])
    if ok:
        return "PASS", "reproduced within tolerance" + (" (identical vertex signature)" if cmp["same_signature"] else "")
    return "INCONCLUSIVE", (f"between tolerances: coverage {cmp['coverage']}, jaccard {cmp['jaccard']}, "
                            f"bounds {cmp['bounds_delta_cm']} cm, count delta {counts}")


def classify_variation(cmp: dict[str, Any]) -> tuple[str, str]:
    t = TOLERANCES["variation"]
    if min(cmp["points"]) < MIN_POINTS:
        return "INCONCLUSIVE", f"fewer than {MIN_POINTS} vertices read back"
    if cmp["coverage"] >= t["identical_coverage_min"] and cmp["jaccard"] >= t["identical_jaccard_min"]:
        return "FAIL", "different seeds produced the same structure"
    if cmp["coverage"] <= t["coverage_max"] and (cmp["nearest_p95_cm"] or 0) >= t["nearest_p95_cm_min"]:
        return "PASS", f"{round(100 * (1 - cmp['coverage']))}% of woody structure has no counterpart within {VOXEL_CM:g} cm"
    return "INCONCLUSIVE", f"partial difference: coverage {cmp['coverage']}, nearest p95 {cmp['nearest_p95_cm']} cm"


# ---------------------------------------------------------------- source protection

def protected_packages(source_pkg: str, snapshot: dict[str, Any], exports: list[dict[str, Any]]) -> list[str]:
    presets = {package_of(n["grower"]["preset"]) for n in snapshot["nodes"].values()
               if n.get("grower") and n["grower"].get("preset")}
    meshes = {package_of(f"{e.get('folder', '').rstrip('/')}/{e['mesh_name']}") for e in exports if e.get("folder")}
    return sorted({source_pkg} | presets | meshes)


def evaluate_protection(before: dict[str, Any], after: dict[str, Any], protected: list[str],
                        part_packages: list[str]) -> dict[str, Any]:
    out = {"status": "PASS", "problems": [], "warnings": [], "newly_dirty_outside_lab": []}
    already = sorted(set(before.get("dirty") or ()) & set(protected))
    if already:
        out["warnings"].append(f"Protected packages were already unsaved before the run, so changes to them "
                               f"can't be attributed: {already}")
    if before.get("dirty") is None or after.get("dirty") is None:
        out["status"] = "INCONCLUSIVE"
        out["warnings"].append("Dirty package list unavailable.")
    else:
        new = sorted(set(after["dirty"]) - set(before["dirty"]))
        outside = [p for p in new if not is_lab_path(p)]
        out["newly_dirty_outside_lab"] = outside
        hit = sorted(set(outside) & set(protected))
        if hit:
            out["problems"].append(f"Protected packages changed in memory: {hit}")
        rest = [p for p in outside if p not in hit]
        if rest:
            parts = [p for p in rest if p in set(part_packages)]
            other = [p for p in rest if p not in set(part_packages)]
            if parts:
                out["warnings"].append(f"Export rebuilt Nanite foliage part meshes outside the lab (left unsaved; "
                                       f"do not save them): {parts}")
            if other:
                out["problems"].append(f"Unexpected packages changed outside the lab: {other}")
    if before.get("seeds") != after.get("seeds"):
        out["problems"].append("Source Grower or distributor seeds changed.")
    if before.get("exports") != after.get("exports"):
        out["problems"].append("Source Export node settings changed.")
    if out["problems"]:
        out["status"] = "FAIL"
    elif out["warnings"] and out["status"] == "PASS":
        out["status"] = "WARN"
    return out


def seed_table(snapshot: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for name, node in snapshot["nodes"].items():
        if node.get("grower"):
            out[name] = [node["grower"].get("random_seed"), node["grower"].get("growth_cycles")]
        elif node.get("class") in (FOLIAGE_DISTRIBUTOR, GRAFT_DISTRIBUTOR):
            out[name] = node.get("random_seed")
    return out


def overall_verdict(report: dict[str, Any]) -> str:
    error = report.get("error") or {}
    if error.get("kind") in ("cancelled", "timeout", "readback", "topology"):
        return "INCONCLUSIVE"
    if error:
        return "FAIL"
    results = [report.get("reproduction", {}).get("result"), report.get("variation", {}).get("result")]
    if report.get("protection", {}).get("status") == "FAIL" or "FAIL" in results:
        return "FAIL"
    if results == ["PASS", "PASS"] and report.get("protection", {}).get("status") in ("PASS", "WARN"):
        return "PASS"
    return "INCONCLUSIVE"


UNSUPPORTED = [
    "Branch topology and attachment points are not exposed to Python for exported Static Meshes; structure is "
    "measured from the woody mesh's vertices (voxel occupancy, nearest-surface distance, crown profile, trunk line).",
    "STATIC_MESH lab exports have no bones, so no Dynamic Wind; the source nodes export SKELETAL_MESH with wind.",
    "With Nanite foliage on, the export rebuilds foliage part meshes next to the source foliage meshes, outside the "
    "lab. They are reported and never saved by this experiment.",
]
CPP_GAP = ("If nested writes fail: add one UFUNCTION to the opt-in AIBiomeComposerBridge, e.g. "
           "SetGrowerRandomSeed(UPCGNode* Node, int64 Seed), that finds FProperty 'GrowerParams' on the node's "
           "settings by name (UPVGrowerSettings is in a Private header), sets its inner 'RandomSeed' with "
           "Modify()/PostEditChangeProperty, and returns the read-back value. Not enabled here.")


# ---------------------------------------------------------------- experiment runner (pure state machine)

class CedarExperiment:
    """Drives one A/B/A run one stage per Slate tick. ``ops`` adapts Unreal (UnrealOps below) or a test fake."""

    def __init__(self, ops: Any, plan: dict[str, Any], *, clock: Callable[[], float] = time.monotonic,
                 on_done: Callable[[dict[str, Any]], None] | None = None, run_id: str | None = None):
        self.ops, self.plan, self.clock, self.on_done = ops, plan, clock, on_done
        self.run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        self.stage, self.index, self.handle = "prepare", 0, None
        self.finished, self.cancel_reason, self._busy = False, "", False
        self.graph = self.pending = None
        self.started = self.stage_started = 0.0
        self.structures: dict[str, dict[str, Any]] = {}
        self.report: dict[str, Any] = {"run_id": self.run_id, "phase": "4H.1b", "plan": plan, "status": "running",
                                       "timings_s": {}, "specimens": [], "warnings": [], "unsupported": list(UNSUPPORTED),
                                       "tolerances": TOLERANCES, "voxel_cm": VOXEL_CM}
        self.report_path: Path | None = None

    # -- lifecycle
    def start(self) -> "CedarExperiment":
        self.started = self.stage_started = self.clock()
        self.handle = self.ops.register_tick(self.tick)
        return self

    def cancel(self, reason: str = "cancelled by user") -> None:
        self.cancel_reason = reason or "cancelled"

    def tick(self, _delta: float = 0.0) -> None:
        if self.finished or self._busy:
            return
        self._busy = True
        try:
            if self.cancel_reason and self.stage not in ("report", "cleanup"):
                self._abort("cancelled", self.cancel_reason)
            elif self.clock() - self.started > RUN_TIMEOUT_S and self.stage not in ("report", "cleanup"):
                self._abort("timeout", f"run exceeded {RUN_TIMEOUT_S:.0f} s")
            else:
                getattr(self, "_" + self.stage)()
        except Exception as exc:
            kind = getattr(exc, "kind", self.stage)
            self._abort(kind, f"{type(exc).__name__}: {exc}")
        finally:
            self._busy = False

    def _goto(self, stage: str) -> None:
        now = self.clock()
        key = self.stage if self.stage in ("prepare", "compare", "protect", "save", "report") else f"{self._label()}.{self.stage}"
        self.report["timings_s"][key] = round(self.report["timings_s"].get(key, 0.0) + now - self.stage_started, 3)
        self.stage, self.stage_started = stage, now

    def _label(self) -> str:
        return self.plan["specimens"][min(self.index, len(self.plan["specimens"]) - 1)]["label"]

    def _spec(self) -> dict[str, Any]:
        return self.plan["specimens"][self.index]

    def _row(self) -> dict[str, Any]:
        return self.report["specimens"][self.index]

    @staticmethod
    def _error(kind: str, message: str) -> Exception:
        exc = RuntimeError(message)
        exc.kind = kind  # type: ignore[attr-defined]
        return exc

    # -- stages
    def _prepare(self) -> None:
        ops, plan = self.ops, self.plan
        self.report.update(engine=ops.engine_version(), export_support=ops.export_support())
        self.source = ops.load_graph(plan["source"])
        self.source_info = ops.graph_info(self.source)
        self.source_snap = ops.snapshot(self.source)
        self.source_exports = ops.export_entries(self.source)
        res = resolve_export_growers(self.source_snap, self.source_exports, plan["mesh_name"])
        self.report.update(source={"graph": self.source_info, "nodes": len(self.source_snap["nodes"]),
                                   "exports": self.source_exports}, topology=res)
        if not res["ok"]:
            raise self._error("topology", "Could not resolve the selected export's Growers: " + " | ".join(res["diagnostics"]))
        try:
            self.targets = target_growers(res, plan["targets"])
        except LookupError as exc:
            raise self._error("topology", str(exc)) from exc
        self.report["targets"] = self.targets
        self.export_node = res["export"]["node"]
        self.protected = protected_packages(package_of(self.source_info["package"]), self.source_snap, self.source_exports)
        self.before = {"dirty": ops.dirty_packages(), "seeds": seed_table(self.source_snap), "exports": self.source_exports}
        for folder in (WORK_FOLDER, MESH_FOLDER):
            if not ops.delete_lab_folder(folder):
                raise self._error("prepare", f"Could not clear {folder} from an earlier run; close any open lab assets.")
        self._goto("copy")

    def _copy(self) -> None:
        spec = self._spec()
        self.report["specimens"].append({"label": spec["label"], "seed": spec["seed"], "work_graph": spec["work_path"],
                                         "mesh": spec["mesh_path"]})
        self.graph = self.ops.create_work_graph(spec["work_name"], WORK_FOLDER, self.plan["source"])
        if self.graph is None:
            raise self._error("isolation", "CreateGraph returned nothing.")
        info = self.ops.graph_info(self.graph)
        self.copy_snap = self.ops.snapshot(self.graph)
        iso = verify_isolation(self.source_info, info, self.source_snap, self.copy_snap, self.targets, spec["work_path"])
        self._row()["isolation"] = iso
        if not iso["ok"]:
            raise self._error("isolation", "Working copy is not isolated: " + "; ".join(iso["problems"]))
        self._goto("apply")

    def _apply(self) -> None:
        seed = self._spec()["seed"]
        writes = [write_grower_field(self.ops.grower_settings(self.graph, name), "random_seed", seed,
                                     source_settings=self.ops.grower_settings(self.source, name), node=name)
                  for name in self.targets]
        self._row()["writes"] = writes
        bad = [w for w in writes if not w["ok"]]
        if bad:
            raise self._error("write", f"{len(bad)} of {len(writes)} RandomSeed writes failed: {bad[0]['node']}: {bad[0]['error']}")
        self._goto("verify")

    def _verify(self) -> None:
        seed = self._spec()["seed"]
        copy_snap, source_snap = self.ops.snapshot(self.graph), self.ops.snapshot(self.source)
        problems = []
        for name, node in copy_snap["nodes"].items():
            src = self.source_snap["nodes"].get(name, {})
            if name in self.targets:
                if node["grower"]["random_seed"] != seed:
                    problems.append(f"{name} RandomSeed reads {node['grower']['random_seed']}, not {seed}")
                if node["grower"]["growth_cycles"] != src["grower"]["growth_cycles"]:
                    problems.append(f"{name} GrowthCycles changed")
            elif node.get("grower") != src.get("grower") or node.get("random_seed") != src.get("random_seed"):
                problems.append(f"{name} changed although it was not a target")
        if seed_table(source_snap) != self.before["seeds"]:
            problems.append("source graph seeds changed")
        self._row()["verified"] = {"ok": not problems, "problems": problems}
        if problems:
            raise self._error("verify", "; ".join(problems))
        self._goto("execute")

    def _execute(self) -> None:
        self.pending = self.ops.execute(self.graph)
        self.pending_started = self.clock()
        self._goto("await_execution")

    def _await_execution(self) -> None:
        status = async_status(self.pending)
        if not status["complete"]:
            if self.clock() - self.pending_started > EXECUTION_TIMEOUT_S:
                raise self._error("timeout", f"execution exceeded {EXECUTION_TIMEOUT_S:.0f} s")
            return
        self.pending = None
        if status["error"]:
            raise self._error("execution", f"execution failed: {status['error']}")
        parsed = parse_execution_value(status["value"])
        self._row()["execution"] = parsed
        if not parsed["succeeded"] or parsed["out_of_date"]:
            errors = [m["message"] for m in parsed["messages"] if m["severity"] == "Error"][:3]
            raise self._error("execution", f"execution unsuccessful (out of date: {parsed['out_of_date']}): {errors}")
        self._goto("export")

    def _export(self) -> None:
        state = self.ops.execution_state(self.graph)
        if not state.get("has_result") or state.get("out_of_date"):
            raise self._error("execution", f"no current execution to export: {state}")
        spec = self._spec()
        cfg = {"folder": require_lab_path(spec["mesh_path"]).rsplit("/", 1)[0], "mesh_name": spec["mesh_name"],
               "mesh_type": self.plan["mesh_type"], "nanite_foliage": self.plan["nanite_foliage"],
               "shape_preservation": self.plan.get("shape_preservation")}
        self._row()["export_config"] = cfg
        self.pending = self.ops.export(self.graph, self.export_node, cfg)
        self.pending_started = self.clock()
        self._goto("await_export")

    def _await_export(self) -> None:
        status = async_status(self.pending)
        if not status["complete"]:
            if self.clock() - self.pending_started > EXPORT_TIMEOUT_S:
                raise self._error("timeout", f"export exceeded {EXPORT_TIMEOUT_S:.0f} s")
            return
        self.pending = None
        if status["error"]:
            raise self._error("export", f"export failed: {status['error']}")
        parsed = parse_export_value(status["value"])
        self._row()["export"] = parsed
        problems = validate_export(parsed, self.export_node, self._spec()["mesh_path"])
        if problems:
            raise self._error("export", "; ".join(problems))
        self._goto("inspect")

    def _inspect(self) -> None:
        spec = self._spec()
        mesh = self.ops.inspect_mesh(spec["mesh_path"])
        points = mesh.pop("points", None)
        self._row()["mesh"] = mesh
        expected = "StaticMesh" if self.plan["mesh_type"] == "STATIC_MESH" else "SkeletalMesh"
        if mesh.get("class") != expected:
            raise self._error("mesh_type", f"{spec['mesh_path']} is {mesh.get('class')!r}, expected {expected}; no fallback is used.")
        if points is None:
            raise self._error("readback", f"vertex readback unavailable for {spec['mesh_path']}: {mesh.get('readback_error')}")
        structure = describe_structure(points)
        self.structures[spec["label"]] = structure
        self._row()["structure"] = {k: v for k, v in structure.items() if k != "voxels"}
        self._goto("copy" if self.index + 1 < len(self.plan["specimens"]) else "compare")
        self.index += 1

    def _compare(self) -> None:
        """One pair per tick: each comparison can take a second or two of Python on large meshes."""
        if "reproduction" not in self.report:
            meshes = {row["label"]: row["mesh"] for row in self.report["specimens"]}
            a, c = REPRODUCE_PAIR
            cmp_ac = compare_structures(self.structures[a], self.structures[c])
            result, why = classify_reproduction(cmp_ac, meshes[a], meshes[c])
            self.report["reproduction"] = {"pair": [a, c], "result": result, "reason": why, "metrics": cmp_ac}
            return
        a, b = VARIATION_PAIR
        cmp_ab = compare_structures(self.structures[a], self.structures[b])
        result, why = classify_variation(cmp_ab)
        self.report["variation"] = {"pair": [a, b], "result": result, "reason": why, "metrics": cmp_ab}
        self._goto("protect")

    def _protect(self) -> None:
        self._check_protection()
        self._goto("save")

    def _check_protection(self) -> None:
        snap = self.ops.snapshot(self.source)
        after = {"dirty": self.ops.dirty_packages(), "seeds": seed_table(snap), "exports": self.ops.export_entries(self.source)}
        parts = sorted({p for row in self.report["specimens"] for p in (row.get("export") or {}).get("part_packages", [])})
        self.report["protection"] = evaluate_protection(self.before, after, self.protected, parts)
        self.report["protection"]["protected_packages"] = self.protected

    def _save(self) -> None:
        if self.plan["save"]:
            paths = [row["mesh"] for row in self.report["specimens"]]
            paths += [p for row in self.report["specimens"] for n in (row.get("export") or {}).get("nodes", []) for p in n["created"]]
            paths += [s["work_path"] for s in self.plan["specimens"]] if self.plan["keep_work"] else []
            lab = sorted({package_of(p) for p in paths if is_lab_path(p)})
            self.report["saved"] = self.ops.save_assets(lab)
        self._goto("report")

    def _report(self) -> None:
        self.report["status"] = "completed" if "error" not in self.report else self.report["status"]
        self.report["verdict"] = overall_verdict(self.report)
        if self.report.get("error", {}).get("kind") == "write":
            self.report["capability_gap"] = CPP_GAP
        self.report["timings_s"]["total"] = round(self.clock() - self.started, 3)
        self.report_path = self._write_report()
        self._goto("cleanup")

    def _cleanup(self) -> None:
        self.finished = True
        if self.handle is not None:
            handle, self.handle = self.handle, None
            self.ops.unregister_tick(handle)
        if not self.plan["keep_work"]:
            self.report["work_deleted"] = self.ops.delete_lab_folder(WORK_FOLDER)
        self.graph = self.source = self.pending = None
        self.ops.log(f"Cedar lab {self.report.get('verdict')}: {self.report_path}")
        if self.on_done:
            try:
                self.on_done(self.report)
            except Exception as exc:
                self.ops.log(f"Cedar lab on_done failed: {exc}")

    def _abort(self, kind: str, message: str) -> None:
        """Stop pending work, record why, keep source protection evidence, write the report, release the tick."""
        self.report["error"] = {"kind": kind, "stage": self.stage, "specimen": self._label() if self.report["specimens"] else None,
                                "message": message}
        self.report["status"] = {"cancelled": "cancelled", "timeout": "timed_out"}.get(kind, "failed")
        if self.graph is not None and self.stage in ("await_execution", "export", "await_export"):
            for name in ("cancel_export", "cancel_execution"):
                try:
                    getattr(self.ops, name)(self.graph)
                except Exception as exc:
                    self.report["warnings"].append(f"{name}: {exc}")
        self.pending = None
        if hasattr(self, "before"):
            try:
                self._check_protection()
            except Exception as exc:
                self.report["warnings"].append(f"protection check: {exc}")
        try:
            self._report()
        except Exception as exc:
            self.report["warnings"].append(f"report: {exc}")
        self.stage = "cleanup"
        self._cleanup()

    def _write_report(self) -> Path:
        folder = Path(self.ops.saved_dir()).joinpath(*REPORT_SUBDIR)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"cedar_ab_{self.run_id}.json"
        path.write_text(json.dumps(self.report, indent=2, default=str), encoding="utf-8")
        (folder / f"cedar_ab_{self.run_id}.md").write_text(summarize(self.report), encoding="utf-8")
        return path


def summarize(report: dict[str, Any]) -> str:
    lines = [f"# Cedar A/B/A {report.get('run_id')}: {report.get('verdict', '?')}", "",
             f"Status {report.get('status')} · engine {report.get('engine', '?')} · export "
             f"{((report.get('topology') or {}).get('export') or {}).get('node')}"]
    if report.get("error"):
        e = report["error"]
        lines.append(f"Error ({e['kind']} at {e['stage']}): {e['message']}")
    lines.append(f"Targets: {len(report.get('targets', []))} Growers; primary "
                 f"{(report.get('topology') or {}).get('primary')}")
    for key in ("reproduction", "variation"):
        if key in report:
            r, m = report[key], report[key]["metrics"]
            lines.append(f"- {key} {'/'.join(r['pair'])}: {r['result']} ({r['reason']}); coverage {m['coverage']}, "
                         f"jaccard {m['jaccard']}, nearest p95 {m['nearest_p95_cm']} cm")
    if "protection" in report:
        lines.append(f"- source protection: {report['protection']['status']} {report['protection']['problems'] + report['protection']['warnings']}")
    for row in report.get("specimens", []):
        mesh = row.get("mesh") or {}
        lines.append(f"- {row['label']} seed {row['seed']}: {mesh.get('class', '—')} {mesh.get('vertices', '—')} verts "
                     f"{mesh.get('triangles', '—')} tris · {row['mesh']}")
    if report.get("capability_gap"):
        lines += ["", report["capability_gap"]]
    return "\n".join(lines) + "\n"


# ---- Unreal side ----

class UnrealOps:
    """The only place that calls Unreal. Every write path is guarded to the lab namespace."""

    def __init__(self, ue: Any):
        self.ue = ue
        self.eal = ue.EditorAssetLibrary
        self.sub = ue.get_editor_subsystem(ue.ProceduralVegetationEditorSubsystem)

    def engine_version(self) -> str:
        return str(self.ue.SystemLibrary.get_engine_version())

    def saved_dir(self) -> Path:
        return Path(self.ue.Paths.convert_relative_path_to_full(self.ue.Paths.project_saved_dir()))

    def export_support(self) -> dict[str, bool]:
        s = self.sub.get_export_support()
        return {k: bool(getattr(s, k, False)) for k in ("nanite_supported", "nanite_foliage_supported", "nanite_voxels_supported")}

    def register_tick(self, fn: Callable[[float], None]) -> Any:
        return self.ue.register_slate_post_tick_callback(fn)

    def unregister_tick(self, handle: Any) -> None:
        self.ue.unregister_slate_post_tick_callback(handle)

    def log(self, message: str) -> None:
        self.ue.log(message)

    def load_graph(self, package: str) -> Any:
        asset = self.eal.load_asset(package)
        if asset is None:
            raise FileNotFoundError(f"Could not load {package}")
        return self.sub.get_graph(asset)

    def graph_info(self, graph: Any) -> dict[str, str]:
        return {"path": graph.get_path_name(), "package": graph.get_outermost().get_name()}

    def _nodes(self, graph: Any) -> list[Any]:
        return [n for n in list(graph.get_editor_property("nodes") or ()) if n is not None]

    def snapshot(self, graph: Any) -> dict[str, Any]:
        nodes = {}
        for node in self._nodes(graph):
            settings = node.get_settings()
            if settings is None:
                continue
            cls = settings.get_class().get_name()
            row: dict[str, Any] = {"class": cls, "settings_path": settings.get_path_name(), "inputs": {}, "declaration": None}
            for pin in list(node.get_editor_property("input_pins") or ()):
                label = str(pin.get_editor_property("properties").get_editor_property("label"))
                ups = []
                for edge in list(pin.get_editor_property("edges") or ()):
                    up = edge.get_editor_property("input_pin") if edge else None
                    up_node = up.get_editor_property("node") if up else None
                    if up_node is not None:
                        ups.append([up_node.get_name(), str(up.get_editor_property("properties").get_editor_property("label"))])
                row["inputs"][label] = ups
            if cls == "PCGNamedRerouteUsageSettings":
                decl = settings.get_editor_property("declaration")
                row["declaration"] = decl.get_outer().get_name() if decl is not None else None
            if cls == GROWER:
                params = settings.get_editor_property("grower_params")
                preset = settings.get_editor_property("preset")
                row["grower"] = {"random_seed": int(params.get_editor_property("random_seed")),
                                 "growth_cycles": int(params.get_editor_property("growth_cycles")),
                                 "preset": preset.get_path_name() if preset is not None else ""}
            elif cls in (FOLIAGE_DISTRIBUTOR, GRAFT_DISTRIBUTOR):
                row["random_seed"] = int(settings.get_editor_property("random_seed"))
            nodes[node.get_name()] = row
        info = self.graph_info(graph)
        return {"package": info["package"], "path": info["path"], "nodes": nodes}

    def export_entries(self, graph: Any) -> list[dict[str, Any]]:
        out = []
        for entry in list(self.sub.get_export_settings(graph) or ()):
            s = entry.settings
            out.append({"node": str(entry.node_name), "mesh_name": str(s.get_editor_property("mesh_name")),
                        "mesh_type": str(s.get_editor_property("export_mesh_type")),
                        "nanite_foliage": bool(s.get_editor_property("create_nanite_foliage")),
                        "shape_preservation": str(s.get_editor_property("nanite_shape_preservation")),
                        "folder": str(s.get_editor_property("content_browser_folder").get_editor_property("path"))})
        return out

    def grower_settings(self, graph: Any, name: str) -> Any:
        for node in self._nodes(graph):
            if node.get_name() == name:
                return node.get_settings()
        raise LookupError(f"Grower {name} not found in {graph.get_path_name()}")

    def delete_lab_folder(self, folder: str) -> bool:
        folder = require_lab_path(folder)
        if not self.eal.does_directory_exist(folder):
            return True
        deleted = bool(self.eal.delete_directory(folder))
        return deleted and (not self.eal.does_directory_exist(folder) or not self.eal.list_assets(folder, True, False))

    def create_work_graph(self, name: str, folder: str, source: str) -> Any:
        require_lab_path(f"{folder}/{name}")
        self.eal.make_directory(folder)
        return self.sub.create_graph(name, folder, self.eal.load_asset(source))

    def execute(self, graph: Any) -> Any:
        require_lab_path(graph.get_outermost().get_name())
        return self.sub.execute_graph(graph)

    def execution_state(self, graph: Any) -> dict[str, bool]:
        s = self.sub.get_execution_state(graph)
        return {"running": bool(s.is_running), "has_result": bool(s.has_result), "out_of_date": bool(s.is_out_of_date)}

    def export(self, graph: Any, node: str, cfg: dict[str, Any]) -> Any:
        ue = self.ue
        require_lab_path(graph.get_outermost().get_name())
        require_lab_path(f"{cfg['folder']}/{cfg['mesh_name']}")
        settings = self.sub.get_export_settings(graph, node)[0].settings.copy()
        settings.set_editor_property("content_browser_folder", ue.DirectoryPath(path=cfg["folder"]))
        settings.set_editor_property("mesh_name", cfg["mesh_name"])
        settings.set_editor_property("export_mesh_type", getattr(ue.PVExportMeshType, cfg["mesh_type"]))
        settings.set_editor_property("replace_policy", ue.PVAssetReplacePolicy.REPLACE)
        if cfg.get("nanite_foliage") is not None:
            settings.set_editor_property("create_nanite_foliage", bool(cfg["nanite_foliage"]))
        if cfg.get("shape_preservation"):
            settings.set_editor_property("nanite_shape_preservation",
                                         getattr(ue.NaniteShapePreservation, cfg["shape_preservation"]))
        # bSave False: with it the export would also save rebuilt foliage parts outside the lab.
        return self.sub.export_with_settings(graph, node, settings, False, True)

    def cancel_execution(self, graph: Any) -> bool:
        return bool(self.sub.cancel_execution(graph))

    def cancel_export(self, graph: Any) -> bool:
        return bool(self.sub.cancel_export(graph))

    def inspect_mesh(self, path: str) -> dict[str, Any]:
        ue = self.ue
        mesh = self.eal.load_asset(path)
        out: dict[str, Any] = {"path": path, "class": mesh.get_class().get_name() if mesh is not None else None}
        if not isinstance(mesh, ue.StaticMesh):
            return out
        box = mesh.get_bounding_box()
        out["bounds"] = [[box.min.x, box.min.y, box.min.z], [box.max.x, box.max.y, box.max.z]]
        out["materials"] = [{"slot": str(m.get_editor_property("material_slot_name")),
                             "material": m.get_editor_property("material_interface").get_path_name()
                             if m.get_editor_property("material_interface") else None}
                            for m in list(mesh.get_editor_property("static_materials") or ())]
        try:
            nanite = mesh.get_editor_property("nanite_settings")
            out["nanite"] = {"enabled": bool(nanite.get_editor_property("enabled")),
                             "shape_preservation": str(nanite.get_editor_property("shape_preservation")),
                             "assembly_parts": len(nanite.get_editor_property("nanite_assembly_data").get_editor_property("parts"))}
        except Exception as exc:
            out["nanite"] = {"error": str(exc)}
        try:
            dynamic = ue.DynamicMesh()
            lod = ue.GeometryScriptMeshReadLOD()
            lod.set_editor_property("lod_type", ue.GeometryScriptLODType.MAX_AVAILABLE)
            ue.GeometryScript_AssetUtils.copy_mesh_from_static_mesh_v2(
                mesh, dynamic, ue.GeometryScriptCopyMeshFromAssetOptions(), lod)
            query, lists = ue.GeometryScript_MeshQueries, ue.GeometryScript_List
            points = lists.convert_vector_list_to_array(query.get_all_vertex_positions(dynamic, False)[1])
            tris = lists.convert_triangle_list_to_array(query.get_all_triangle_indices(dynamic, False)[1])
            out["points"] = [(p.x, p.y, p.z) for p in points]
            out["vertices"], out["triangles"] = len(out["points"]), len(tris)
            out["readback_lod"] = "MAX_AVAILABLE (source model)"
        except Exception as exc:
            out["readback_error"] = f"{type(exc).__name__}: {exc}"
        return out

    def dirty_packages(self) -> list[str] | None:
        try:
            return sorted(p.get_name() for p in self.ue.EditorLoadingAndSavingUtils.get_dirty_content_packages())
        except Exception:
            return None

    def save_assets(self, paths: list[str]) -> dict[str, bool]:
        return {p: bool(self.eal.save_asset(require_lab_path(p), False)) for p in paths if self.eal.does_asset_exist(p)}


_ACTIVE: CedarExperiment | None = None


def run_cedar_experiment(mesh_name: str = DEFAULT_MESH, *, targets: str | list[str] = "upstream",
                         mesh_type: str = "STATIC_MESH", nanite_foliage: bool | None = None,
                         shape_preservation: str | None = LAB_SHAPE_PRESERVATION, keep_work: bool = True,
                         save: bool = True, on_done: Callable[[dict[str, Any]], None] | None = None) -> CedarExperiment:
    """Start the A/B/A experiment on Slate ticks and return at once. The report path is logged when it ends.

    targets: "upstream" (every Grower feeding the export), "main" (main-chain stages), "primary" (chain root),
    or a list of Grower node names. Keep nanite_foliage on: with it off, the export merges every foliage
    instance into the mesh, which is slower and puts foliage into the structural comparison."""
    import unreal

    global _ACTIVE
    if _ACTIVE is not None and not _ACTIVE.finished:
        raise RuntimeError("A cedar experiment is already running; call cancel_cedar_experiment() first.")
    if not hasattr(unreal, "ProceduralVegetationEditorSubsystem"):
        raise RuntimeError("Enable the Procedural Vegetation Editor plugin.")
    plan = plan_cedar_experiment(mesh_name, targets=targets, mesh_type=mesh_type, nanite_foliage=nanite_foliage,
                                 shape_preservation=shape_preservation, keep_work=keep_work, save=save)
    _ACTIVE = CedarExperiment(UnrealOps(unreal), plan, on_done=on_done).start()
    unreal.log(f"Cedar lab started ({_ACTIVE.run_id}): {mesh_name}, seeds "
               + ", ".join(f"{s['label']}={s['seed']}" for s in plan["specimens"]))
    return _ACTIVE


def cancel_cedar_experiment(reason: str = "cancelled by user") -> bool:
    if _ACTIVE is None or _ACTIVE.finished:
        return False
    _ACTIVE.cancel(reason)
    return True

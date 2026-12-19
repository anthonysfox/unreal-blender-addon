"""Run local P0 checks against a running UE 5.9 editor. No AI or saved UE assets."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import uuid

if __package__:
    from . import unreal_mcp_bridge as bridge
else:
    import unreal_mcp_bridge as bridge


# UE's execute_python returns no stdout. Use unique log records for both immediate
# checks and Slate callbacks, and wait only in the external CLI process.
PROBE = r'''
import unreal as u
import sys, json, pathlib, tempfile, struct, threading
from pathlib import Path

def emit(name, ok, detail=""):
    u.log(marker + json.dumps([name, bool(ok), str(detail)[:240]]))

def check(name, fn):
    try:
        value = fn()
        emit(name, value, value)
    except Exception as exc:
        emit(name, False, exc)

def terrain(path, error, tmp):
    try:
        if error:
            raise RuntimeError(error[-220:])
        folder = Path(path)
        assert folder.resolve().is_relative_to(Path(tmp.name).resolve())
        imp = controller._load_sibling("ue5_import.py", "p0_import")
        imp.build_import_plan(imp.load_layout(folder), folder)
        with (folder / "heightmap.png").open("rb") as f:
            size = struct.unpack(">IIB", f.read(25)[16:25])
        masks = len(list(folder.glob("mask_*.png")))
        emit("terrain", size == (505,505,16) and masks > 0, (size,masks))
    except Exception as exc:
        emit("terrain", False, exc)
    finally:
        tmp.cleanup()

def preview():
    # Load an isolated copy. Never replace the Studio session's real request handler.
    crit = controller._load_sibling("ue5_critique.py", "p0_local_capture")
    editor = threading.get_ident()
    def local(frame, prompt, key, model):
        assert threading.get_ident() != editor
        assert struct.unpack(">II", frame[16:24]) == (1280,720)
        return dict(sky={}, lookdev={}, summary="1280x720")
    crit._request = local
    test = controller.StudioSession("p0_check")
    test.scan_level = lambda slug: dict(slug=slug, state={})
    def done(result, error):
        emit("capture", not error and threading.get_ident() == editor, error or result.get("summary"))
    crit.capture_and_critique(u, test, "p0_check", "local-only", done, is_current=lambda: True)

def pcg():
    mod = controller._load_sibling("ue5_pcg_scatter.py", "p0_scatter")
    counts = []
    for micro, slot in [(False,"TreeMeshes"), (True,"GrassMeshes")]:
        plan = mod.scatter_plan("p0", {slot:{"entries":[("/Engine/BasicShapes/Cube",1)]}},
            water_z_cm=None, path_mask=None, projection=None, z_range_cm=(0,500),
            biome_id="temperate_deciduous_forest", micro_only=micro)
        graph = u.PCGGraph()
        assert graph.get_path_name().startswith("/Engine/Transient.")
        count = mod._build_graph(u,graph,plan)
        spawners = [n for n in graph.get_editor_property("nodes")
                    if isinstance(n.get_settings(), u.PCGStaticMeshSpawnerSettings)]
        assert count and len(spawners) == count
        assert all(any(p.get_editor_property("edges") for p in n.get_editor_property("input_pins"))
                   for n in spawners)
        counts.append(count)
    return counts

def trees():
    pve = controller._load_sibling("ue5_pve_trees.py", "p0_pve")
    support = u.get_editor_subsystem(u.ProceduralVegetationEditorSubsystem).get_export_support()
    flags = pve.describe_export_support(support)
    missing = [key for key,value in flags.items() if key.endswith("_supported") and not value]
    if missing:
        raise RuntimeError(", ".join(missing))
    return len(pve.discover_pve_tree_assets(u, include_engine_samples=True))

try:
    project = Path(u.Paths.project_dir()).resolve()
    if project != Path(expected).resolve():
        raise RuntimeError("Wrong editor project")
    runtime = sys.modules["aibiome_studio_runtime"].ui
    controller = runtime.controller
    assert Path(controller.__file__).resolve().is_relative_to(project/"Plugins"/"AIBiomeComposer")
    if runtime.generating or runtime.rendering or runtime.critiquing:
        raise RuntimeError("Studio busy. Retry when idle.")
    emit("studio", True, controller.__file__)
    check("numpy", lambda: controller.editor_numpy_python()[0])
    check("pve", trees)
    check("pcg", pcg)
    check("mrq", lambda: bool(u.get_editor_subsystem(u.MoviePipelineQueueSubsystem)))
    session = controller.StudioSession()
    session.profile_frame(lambda data,err: emit("timings", "frameMs" in data and not err, err or data.get("frameMs")))
    if smoke:
        tmp = tempfile.TemporaryDirectory(prefix="AIBiome-P0-")
        session.generate_pack_async(preset="ALPINE_LAKE", out_root=tmp.name, resolution=505,
            tier="FAST", seed=48291, on_done=lambda path,err: terrain(path,err,tmp))
        preview()
except Exception as exc:
    emit("fatal", False, repr(exc))
'''


def dispatch(url, script):
    replies = []
    client = bridge.Bridge(url, replies.append)
    bridge.TIMEOUT_SECONDS = 25

    def rpc(method, params):
        message = dict(jsonrpc="2.0", method=method, params=params)
        if not method.startswith("notifications/"):
            message["id"] = len(replies) + 1
        start = len(replies)
        client.handle(message)
        if "id" not in message:
            return
        for reply in replies[start:]:
            if reply.get("id") == message["id"]:
                if "error" in reply:
                    raise RuntimeError(reply["error"]["message"])
                return reply["result"]
        raise RuntimeError(f"No response to {method}")

    server = rpc("initialize", dict(protocolVersion=bridge.PROTOCOL_VERSION, capabilities={},
                 clientInfo=dict(name="P0", version="1")))["serverInfo"]
    if server["name"] != "unreal-mcp" or not server["version"].startswith("5.9."):
        raise RuntimeError(f"Expected Unreal 5.9 MCP, got {server['name']} {server['version']}")
    rpc("notifications/initialized", {})
    result = rpc("tools/call", dict(name="call_tool", arguments=dict(
        toolset_name="editor_toolset.toolsets.python_scripting.PythonScriptingTools",
        tool_name="execute_python", arguments={"script": {"content": script}})))
    body = result["content"][0]["text"]
    if result.get("isError") or not body.lstrip().startswith("{"):
        raise RuntimeError(body[:350])
    return server["version"]


def verify(args):
    project = args.project.resolve()
    logs_dir = project / "Saved" / "Logs"
    candidates = [
        p for p in logs_dir.glob(f"{project.name}*.log")
        if "-backup-" not in p.name
    ]
    log = (
        max(candidates, key=lambda p: p.stat().st_mtime_ns)
        if candidates
        else logs_dir / f"{project.name}.log"
    )
    marker = "P0_" + uuid.uuid4().hex + " "
    script = f"marker={marker!r}\nexpected={str(project)!r}\nsmoke={args.smoke!r}\n" + PROBE
    pending = {"studio", "numpy", "pve", "pcg", "mrq", "timings"}
    if args.smoke:
        pending.update(("terrain", "capture"))
    failed = []
    with log.open("rb") as stream:
        stream.seek(0, 2)
        version = dispatch(args.url, script)
        print(f"Unreal {version} | {project.name} | {args.url}", flush=True)
        deadline = time.monotonic() + args.timeout
        buffer = b""
        while pending and time.monotonic() < deadline:
            lines = (buffer + stream.read()).split(b"\n")
            buffer = lines.pop()
            for raw in lines:
                line = raw.decode("utf-8", "replace")
                if "LogPython: " + marker not in line:
                    continue
                name, ok, detail = json.loads(line.split(marker, 1)[1])
                if name == "fatal":
                    raise RuntimeError(detail)
                if name in pending:
                    pending.remove(name)
                    if not ok:
                        failed.append(f"{name}: {detail}")
                    elif args.verbose:
                        print(f"OK {name}: {detail}")
            if pending:
                time.sleep(0.25)
    failed.extend(f"{name}: no result before timeout" for name in sorted(pending))
    total = 8 if args.smoke else 6
    print(f"{total-len(failed)}/{total} passed")
    for message in failed:
        print("FAIL", message)
    return int(bool(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--p0", action="store_true", help="Run the default P0 checks")
    parser.add_argument("--project", type=Path, default=Path.home() / "OneDrive/Documents/Unreal Projects/CodexBuilding")
    parser.add_argument("--url", default=os.getenv("UNREAL_MCP_URL", "http://127.0.0.1:8001/mcp"))
    parser.add_argument("--smoke", action="store_true", help="Also generate a temporary terrain pack and capture the active viewport locally")
    parser.add_argument("--timeout", type=int, default=150, help="Seconds to wait for callbacks")
    parser.add_argument("--verbose", action="store_true")
    try:
        return verify(parser.parse_args())
    except (OSError, ValueError, RuntimeError, KeyError, IndexError) as exc:
        print(f"P0 unavailable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

"""Runs the Unreal MCP bridge as a real process against a server with Unreal 5.9's request rules."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent / "tools" / "unreal_mcp_bridge.py"
CLIENT_META = {"io.modelcontextprotocol/clientInfo": {"name": "c", "version": "1"}, "progressToken": 7}


class _FakeUnreal(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _reply(self, code, payload=None, *, sse=False, session=None):
        body = b"" if payload is None else json.dumps(payload).encode()
        if sse:
            body = b"event: message\ndata: " + body + b"\n\n"
        self.send_response(code)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.send_header("Content-Length", str(len(body)))
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        server = self.server
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server.seen.append(message)
        meta = message.get("params", {}).get("_meta", {})
        if any(k.startswith("io.modelcontextprotocol/") for k in meta) or self.headers.get("Mcp-Method"):
            return self._reply(400, {"jsonrpc": "2.0", "id": message.get("id"),
                                     "error": {"code": -32602, "message": "Expected protocolVersion string"}})
        if message["method"] == "initialize":
            server.sessions += 1
            server.session = f"s{server.sessions}"
            return self._reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-11-25"}},
                               session=server.session)
        if self.headers.get("Mcp-Session-Id") != server.session:
            return self._reply(404)
        if "id" not in message:
            return self._reply(202)
        self._reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": {"tools": ["é"]}}, sse=True)


class TestUnrealMcpBridge(unittest.TestCase):
    def _start(self, url):
        proc = subprocess.Popen([sys.executable, str(BRIDGE), url], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)

        def _stop():
            proc.stdin.close()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()

        self.addCleanup(_stop)

        def call(message, reply=True):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline()) if reply else None

        return call

    def test_handshake_calls_and_editor_restart(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeUnreal)
        server.seen, server.sessions, server.session = [], 0, ""
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        call = self._start(f"http://127.0.0.1:{server.server_port}/mcp")

        self.assertEqual(call({"id": 1, "method": "server/discover"})["error"]["code"], -32601)
        self.assertIn("result", call({"id": 2, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}))
        call({"method": "notifications/initialized"}, reply=False)
        reply = call({"id": 3, "method": "tools/list", "params": {"_meta": CLIENT_META}})
        self.assertEqual((reply["id"], reply["result"]["tools"]), (3, ["é"]))
        self.assertEqual(server.seen[-1]["params"], {"_meta": {"progressToken": 7}})

        server.session = "gone"  # the editor restarted
        self.assertIn("result", call({"id": 4, "method": "tools/list"}))
        self.assertEqual(server.sessions, 2)

    def test_editor_closed_gives_a_clear_error(self):
        reply = self._start("http://127.0.0.1:9/mcp")({"id": 1, "method": "initialize", "params": {}})
        self.assertIn("Is the editor open", reply["error"]["message"])

    def test_refuses_other_computers(self):
        proc = subprocess.run([sys.executable, str(BRIDGE), "http://example.com/mcp"], input=b"", capture_output=True)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()

"""Connect Claude Desktop (stdio MCP) to the MCP server inside Unreal Editor 5.9 (HTTP on this computer).

Claude Desktop starts local servers as a process and talks over stdin/stdout; Unreal only speaks HTTP. A plain
proxy is not enough on 5.9: its server applies the 2026-07-28 rules to any request that carries one of that
revision's fields, even in a session negotiated as 2025-11-25, and refuses it. This bridge forwards requests
without those fields and keeps the session headers itself.

Standard library only, so any Python 3.10+ works. Usage: python unreal_mcp_bridge.py [http://127.0.0.1:8001/mcp]
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, BinaryIO, Callable, Iterator

DEFAULT_URL = "http://127.0.0.1:8001/mcp"
PROTOCOL_VERSION = "2025-11-25"
RESERVED_META_PREFIX = "io.modelcontextprotocol/"
TIMEOUT_SECONDS = 900.0
METHOD_NOT_FOUND = -32601
INTERNAL_ERROR = -32603


def check_local_url(url: str) -> str:
    """Unreal's server has no authentication, so only ever talk to this computer."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"Expected a http://127.0.0.1 address, got {url}")
    return url


def clean_message(message: dict[str, Any]) -> dict[str, Any]:
    """Drop the per-request fields of revision 2026-07-28; keep everything else, such as progressToken."""
    params = message.get("params")
    if not isinstance(params, dict) or not isinstance(params.get("_meta"), dict):
        return message
    meta = {k: v for k, v in params["_meta"].items() if not k.startswith(RESERVED_META_PREFIX)}
    params = {k: v for k, v in params.items() if k != "_meta"}
    if meta:
        params["_meta"] = meta
    return {**message, "params": params}


def iter_sse_json(stream: Any) -> Iterator[dict[str, Any]]:
    data: list[str] = []
    for raw in stream:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            text, data = "\n".join(data), []
            if text.strip():
                yield json.loads(text)
    if data and "".join(data).strip():
        yield json.loads("\n".join(data))


class SessionLost(Exception):
    """Unreal no longer knows our session, for example after an editor restart."""


class Bridge:
    def __init__(self, url: str, send: Callable[[dict[str, Any]], None]) -> None:
        self.url = check_local_url(url)
        self.send = send
        self.session_id = ""
        self.version = ""
        self.initialize: dict[str, Any] | None = None
        self.lock = threading.Lock()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def handle(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        try:
            if message.get("method") == "server/discover":
                # Newer clients try this first and fall back to the handshake when it is not available.
                self._error(request_id, METHOD_NOT_FOUND, "Method not found")
                return
            message = clean_message(message)
            if message.get("method") == "initialize":
                self.initialize = message
                self.session_id = self.version = ""
                self._post(message, self.send)
                return
            used = self.session_id
            try:
                self._post(message, self.send)
            except SessionLost:
                self._reconnect(used)
                self._post(message, self.send)
        except urllib.error.URLError as exc:
            self._error(request_id, INTERNAL_ERROR,
                        f"Can't reach Unreal at {self.url}. Is the editor open with its MCP server running? ({exc.reason})")
        except Exception as exc:
            self._error(request_id, INTERNAL_ERROR, f"Unreal bridge: {type(exc).__name__}: {exc}")

    def _reconnect(self, used_session: str) -> None:
        with self.lock:
            if self.session_id != used_session or self.initialize is None:
                return  # another request already reconnected
            self.session_id = self.version = ""
            self._post({**self.initialize, "id": "bridge-reconnect"}, lambda _reply: None)
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, lambda _reply: None)

    def _post(self, message: dict[str, Any], deliver: Callable[[dict[str, Any]], None]) -> None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
            headers["MCP-Protocol-Version"] = self.version or PROTOCOL_VERSION
        is_initialize = message.get("method") == "initialize"
        request = urllib.request.Request(self.url, json.dumps(message).encode("utf-8"), headers, method="POST")
        try:
            response = self.opener.open(request, timeout=TIMEOUT_SECONDS)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                reply = json.loads(body)
            except ValueError:
                reply = None
            if not isinstance(reply, dict) or "error" not in reply:
                if exc.code == 404 and self.session_id:
                    raise SessionLost from None
                raise RuntimeError(f"HTTP {exc.code} {body[:300]}".strip()) from None
            if "id" in message:
                deliver({**reply, "id": message["id"]})
            else:
                print(f"Unreal refused {message.get('method')}: {reply['error']}", file=sys.stderr, flush=True)
            return
        with response:
            if is_initialize:
                self.session_id = response.headers.get("Mcp-Session-Id", "")
            if response.headers.get_content_type() == "text/event-stream":
                replies: Any = iter_sse_json(response)
            else:
                body = response.read()
                replies = [json.loads(body)] if body.strip() else []
            for reply in replies:
                if is_initialize and isinstance(reply.get("result"), dict):
                    self.version = str(reply["result"].get("protocolVersion") or PROTOCOL_VERSION)
                deliver(reply)

    def _error(self, request_id: Any, code: int, text: str) -> None:
        if request_id is None:
            print(text, file=sys.stderr, flush=True)
        else:
            self.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}})


def serve(url: str, stdin: BinaryIO, stdout: BinaryIO) -> None:
    write_lock = threading.Lock()

    def _send(message: dict[str, Any]) -> None:
        with write_lock:
            stdout.write(json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n")
            stdout.flush()

    bridge = Bridge(url, _send)
    workers: list[threading.Thread] = []
    for raw in stdin:
        if not raw.strip():
            continue
        message = json.loads(raw)
        if "id" in message and message.get("method") not in (None, "initialize"):
            # Requests run side by side so a cancel can overtake a long tool call.
            worker = threading.Thread(target=bridge.handle, args=(message,), daemon=True)
            worker.start()
            workers = [w for w in workers if w.is_alive()] + [worker]
        else:
            bridge.handle(message)
    for worker in workers:
        worker.join(timeout=5.0)


if __name__ == "__main__":
    serve(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL, sys.stdin.buffer, sys.stdout.buffer)

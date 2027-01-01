"""A stand-in for the model API behind Claude Code, on this machine only. It is no model.

It answers each request with the next tool call of a fixed list and keeps the tools that the client sent. So the real
client program sends, checks and carries out the calls, and nothing leaves the machine. It also refuses what the real
API refuses, as reported in https://github.com/anthropics/claude-code/issues/4886.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

Json = dict[str, Any]
REFUSED = ("oneOf", "allOf", "anyOf")
WAIT_TOOL = "WaitForMcpServers"
WAIT_ID = "toolu_mcp_ready"


def refused(tools: list[Json]) -> str | None:
    for index, tool in enumerate(tools):
        if any(rule in tool.get("input_schema", {}) for rule in REFUSED):
            return f"tools.{index}.custom.input_schema: input_schema does not support {', '.join(REFUSED)} at the top"
    return None


def events(block: Json | None) -> Iterator[Json]:
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": "msg_0", "type": "message", "role": "assistant", "model": "scripted", "content": []}
    yield {"type": "message_start", "message": message | {"stop_reason": None, "stop_sequence": None, "usage": usage}}
    if block is None:
        yield {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}
        yield {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "done"}}
    else:
        start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        yield {"type": "content_block_start", "index": 0, "content_block": start}
        yield {"type": "content_block_delta", "index": 0, "delta": delta}
    yield {"type": "content_block_stop", "index": 0}
    reason = "end_turn" if block is None else "tool_use"
    yield {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None}, "usage": usage}
    yield {"type": "message_stop"}


class ScriptedApi:
    """`calls` are (tool name, arguments). `results` holds what the client sent back for each, in order."""

    def __init__(self, calls: list[tuple[str, Json]], *, wait_for: str | None = None) -> None:
        self.calls = calls
        self.tools: list[Json] = []
        self.results: list[Json] = []
        self.refusals: list[str] = []
        self.wait_for = wait_for
        self.waited = False
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def answer(self, status: int, kind: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_HEAD(self) -> None:
                self.answer(200, "text/plain", b"")

            def do_GET(self) -> None:
                self.answer(404, "application/json", b"{}")

            def do_POST(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                if "count_tokens" in self.path:
                    return self.answer(200, "application/json", b'{"input_tokens": 1}')
                status, found = api.next(sent)
                if status != 200:
                    error = {"type": "error", "error": {"type": "invalid_request_error", "message": found}}
                    return self.answer(status, "application/json", json.dumps(error).encode())
                lines = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events(found))
                return self.answer(200, "text/event-stream", lines.encode())

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._lock = threading.Lock()
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def next(self, sent: Json) -> tuple[int, Any]:
        with self._lock:
            mine = [tool for tool in sent.get("tools", []) if tool["name"].startswith("mcp__")]
            if not mine:
                # Claude may start local MCP servers asynchronously. Wait once for the configured fixture only.
                if self.wait_for is not None and any(tool["name"] == WAIT_TOOL for tool in sent.get("tools", [])):
                    if self.waited:
                        missing = "MCP tools unavailable after readiness wait"
                        self.refusals.append(missing)
                        return 400, missing
                    self.waited = True
                    return 200, {"id": WAIT_ID, "name": WAIT_TOOL, "input": {"servers": [self.wait_for]}}
                # A request of the client for itself, such as one for a title.
                return 200, None
            self.tools = mine
            if (why := refused(sent["tools"])) is not None:
                self.refusals.append(why)
                return 400, why
            parts = [p for m in sent["messages"] if isinstance(m["content"], list) for p in m["content"]]
            self.results = [
                part for part in parts if part.get("type") == "tool_result" and part.get("tool_use_id") != WAIT_ID
            ]
            at = len(self.results)
            if at >= len(self.calls):
                return 200, None
            name, arguments = self.calls[at]
            return 200, {"id": f"toolu_{at}", "name": name, "input": arguments}

    def __enter__(self) -> ScriptedApi:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def text(result: Json) -> str:
    content = result.get("content", "")
    return content if isinstance(content, str) else "".join(part.get("text", "") for part in content)

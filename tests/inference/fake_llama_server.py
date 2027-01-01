"""Stand-in for llama-server v1.2.0: same flags, endpoints and event shapes, no model. The prompt selects a fault."""

from __future__ import annotations

import argparse
import base64
import json
import os
import socketserver
import time
from array import array
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

parser = argparse.ArgumentParser()
for name in ("model", "host", "api-key-file", "ctx-size", "parallel", "fit", "cache-ram", "cors-origins", "gpu-layers"):
    parser.add_argument(f"--{name}", required=True)
for name in ("batch-size", "ubatch-size"):
    parser.add_argument(f"--{name}")
for name in ("offline", "no-context-shift", "no-ui", "no-slots", "jinja", "embedding", "reranking"):
    parser.add_argument(f"--{name}", action="store_true")
args = parser.parse_args()
assert args.offline
assert args.no_ui
assert args.cache_ram == "0"
assert args.fit == "off"
assert args.parallel == "1"
assert os.environ["HF_HUB_OFFLINE"] == "1"
assert not any("proxy" in name.lower() for name in os.environ)
KEY = Path(args.api_key_file).read_text().strip()
FAULT = Path(args.model).read_text().strip()  # the fake weight file names a load fault
if FAULT == "exit":
    raise SystemExit(1)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_: Any) -> None:
        pass

    def reply(self, status: Any, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> Any:
        if self.path == "/health":
            return self.reply(503, {"error": {}}) if FAULT == "loading" else self.reply(200, {"status": "ok"})
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.reply(401, {"error": {}})
        if FAULT == "slow_props":
            time.sleep(2)
        self.reply(
            200,
            {
                "default_generation_settings": {"n_ctx": int(args.ctx_size)},
                "total_slots": 1,
                "build_info": "b1-fake",
                "model_path": "/elsewhere.gguf" if FAULT == "other" else args.model,
                "chat_template": "synthetic-template",
            },
        )

    def do_POST(self) -> Any:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.reply(401, {"error": {}})
        if self.path == "/apply-template":
            return self.reply(200, {"prompt": " ".join(m["content"] for m in body["messages"])})
        if self.path == "/tokenize":
            return self.reply(200, {"tokens": list(range(len(body["content"].split())))})
        if self.path == "/v1/embeddings":
            assert body["encoding_format"] == "base64"
            assert not args.embedding or args.batch_size == args.ubatch_size == args.ctx_size
            rows = [base64.b64encode(array("f", [len(t) / 10, -0.5]).tobytes()).decode() for t in body["input"]]
            return self.reply(200, {"data": [{"index": i, "embedding": row} for i, row in enumerate(rows)]})
        if self.path == "/v1/rerank":
            return self.reply(
                200, {"results": [{"index": i, "relevance_score": -float(i)} for i in range(len(body["documents"]))]}
            )
        self.chat(body)

    def event(self, raw: Any) -> None:
        self.wfile.write(raw if isinstance(raw, bytes) else b"data: " + json.dumps(raw).encode() + b"\n\n")
        self.wfile.flush()

    def chat(self, body: Any) -> None:
        assert body["stream"]
        assert body["temperature"] == 0
        assert body["cache_prompt"] is False
        fault = body["messages"][-1]["content"]
        if fault == "redirect":
            self.send_response(302)
            self.send_header("Location", "http://example.invalid/")
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            return
        self.send_response(500 if fault == "status" else 200)
        self.send_header("Content-Type", "text/html" if fault == "html" else "text/event-stream")
        self.end_headers()

        def delta(finish: Any = None, **fields: Any) -> None:
            self.event({"choices": [{"index": 0, "delta": fields, "finish_reason": finish}]})

        if fault in ("hang", "hang_after_text"):
            if fault == "hang_after_text":
                delta(content="pending")
            while True:  # comments keep the socket busy but carry no event
                self.event(b": ping\n\n")
                time.sleep(0.05)
        delta(role="assistant", content=None)
        delta(reasoning_content="thinking")
        if fault == "benchmark":
            for _ in range(200):
                delta(content=" synthetic")
            delta("stop")
        elif fault == "tool":
            for part in ('{"pa', 'th":"src/a.py"}'):
                delta(
                    tool_calls=[
                        {"index": 0, "function": {"name": "read_file" if part[0] == "{" else None, "arguments": part}}
                    ]
                )
            delta("tool_calls")
        else:
            delta(content="Hello")
            if fault == "die":
                os._exit(3)
            if fault == "cut":
                return
            if fault == "nan":
                self.event(b'data: {"usage": NaN}\n\n')
            if fault == "shape":
                self.event({"choices": [{"index": 0, "delta": {"content": ["x"]}}]})
            if fault == "list":
                self.event({"choices": {"index": 0}})
            if fault == "second":
                self.event({"choices": [{"index": 1, "delta": {"content": "other reply"}}]})
            if fault == "error":
                self.event({"error": {"message": "x"}})
            if fault == "huge":
                self.event(b"data: " + b"x" * (2 << 20) + b"\n\n")
            delta(content=" there")
            delta("stop")
        if fault != "nousage":
            count = 201 if fault == "benchmark" else 2  # includes the reasoning event
            self.event({"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": count}})
        self.event(b"data: [DONE]\n\n")
        if fault == "duplicate_done":
            self.event(b"data: [DONE]\n\n")
        if fault == "after_done":
            delta(content="late")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def get_request(self) -> Any:
        link, _ = super().get_request()
        return link, ("local", 0)


Server(args.host, Handler).serve_forever()

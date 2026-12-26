"""llama.cpp `llama-server` backend, checked against the v1.2.0 server.

Two ways to connect:

- `executable=`: launch the approved binary on a private UNIX socket with a random key. Only this mode counts as a
  measured run, because the binary and weights were hashed just before the process started.
- `endpoint=`: attach to a server someone else started. Its `/props` must match, but nothing proves which bytes it
  loaded, so runs are labelled `attached`.

Defaults this launcher changes on purpose: `--fit` (would silently shrink an unset context), the 8 GiB host prompt
cache, automatic slot count, the web UI and open CORS. Router mode, `-hf` downloads and built-in tools are never used.
"""

from __future__ import annotations

import hashlib
import subprocess
import time
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.contract import wire_message, wire_tools
from gefi_model.adapters.inference.launch import RuntimeProcess
from gefi_model.adapters.inference.profiling.canon import Record, Refusal
from gefi_model.adapters.inference.profiling.hardware import process_peak_bytes
from gefi_model.adapters.inference.transport import Endpoint, HttpTransport


class LlamaCppBackend:
    def __init__(
        self,
        *,
        models_dir: str | Path,
        executable: str | Path | None = None,
        endpoint: Endpoint | None = None,
        runtime_dir: str | Path | None = None,
        transport: HttpTransport | None = None,
    ) -> None:
        if (executable is None) == (endpoint is None and transport is None):
            raise Refusal("llama_backend_needs_exactly_one_of_executable_or_endpoint")
        self.models_dir, self.executable, self.runtime_dir = Path(models_dir), executable, runtime_dir
        self.transport = transport or (HttpTransport(endpoint) if endpoint else None)
        self.measurement = "measured" if executable else "attached"
        self.hold: tuple[int, ...] = ()
        self.process: RuntimeProcess | None = None
        self.child: subprocess.Popen[bytes] | None = None

    def arguments(
        self, profile: Record, entry: Record, model_path: str | Path, socket_path: str | Path, key_path: str | Path
    ) -> Any:
        limits = profile["limits"]
        mode = {"chat": ["--jinja"], "embedding": ["--embedding"], "reranking": ["--reranking"]}[entry["task"]]
        return [
            "--model",
            str(model_path),
            "--host",
            str(socket_path),
            "--api-key-file",
            str(key_path),
            "--offline",
            "--ctx-size",
            str(limits["context_tokens"]),
            "--parallel",
            "1",
            "--fit",
            "off",
            "--cache-ram",
            "0",
            "--no-context-shift",
            "--no-ui",
            "--no-slots",
            "--cors-origins",
            "localhost",
            "--gpu-layers",
            "all" if profile["runtime"]["backend"] == "metal" else "0",
            *mode,
        ]

    def _link(self) -> HttpTransport:
        if self.transport is None:
            raise Refusal("transport_unavailable")
        return self.transport

    def open(self, profile: Record, entry: Record, timeout: float) -> Record:
        deadline = time.monotonic() + timeout
        shards = [item["path"] for item in entry["files"] if item["path"].endswith(".gguf")]
        if not shards:
            raise Refusal("gguf_file_missing")
        model_path = (self.models_dir / shards[0]).resolve()  # llama.cpp finds the later shards from the first
        if self.executable:
            self.process = RuntimeProcess(self.executable, profile["runtime"]["artifact_sha256"], self.runtime_dir)
            socket_path, key_path = self.process.socket_and_key()
            self.child = self.process.start(
                self.arguments(profile, entry, model_path, socket_path, key_path), hold=self.hold
            )
            self.transport = HttpTransport(Endpoint(f"unix:{socket_path}", key_path))
        while True:
            if self.process and not self.process.running:
                raise Refusal("runtime_exited_during_load")
            try:
                status, _ = self._link().call("GET", "/health", timeout=2)
                if status == 200:
                    break
            except Refusal as refusal:
                if not self.process or not refusal.reason.startswith("transport_"):
                    raise
            if time.monotonic() >= deadline:
                raise Refusal("load_timeout")
            time.sleep(0.05)
        status, props = self._link().call("GET", "/props", timeout=10)
        if status != 200 or not isinstance(props, dict):
            raise Refusal("runtime_properties_unavailable")
        if Path(str(props.get("model_path"))).resolve() != model_path:
            raise Refusal("runtime_serves_other_model")
        if props.get("total_slots") != 1:
            raise Refusal("runtime_slot_count")
        template = props.get("chat_template") or ""
        return {
            "runtime_version": props.get("build_info"),
            "context_tokens": (props.get("default_generation_settings") or {}).get("n_ctx"),
            "template_sha256": hashlib.sha256(template.encode()).hexdigest() if template else None,
            "identity": "launched_verified" if self.process else "attached_path_match",
        }

    def count_prompt(self, req: Record, tools: Sequence[Any], timeout: float) -> int:
        """Exact prompt size: render the server's own template, then tokenize it."""
        body = {"messages": [wire_message(m) for m in req["messages"]]}
        if tools:
            body["tools"] = wire_tools(tools)
        status, rendered = self._link().call("POST", "/apply-template", body, timeout=timeout)
        if status != 200 or not isinstance(rendered.get("prompt"), str):
            raise Refusal("prompt_template_failed")
        status, tokens = self._link().call(
            "POST", "/tokenize", {"content": rendered["prompt"], "add_special": True}, timeout=timeout
        )
        if status != 200 or not isinstance(tokens.get("tokens"), list):
            raise Refusal("prompt_tokenize_failed")
        return len(tokens["tokens"])

    def stream(self, req: Record, tools: Sequence[Any], timeout: float) -> Generator[Record]:
        body = {
            "messages": [wire_message(m) for m in req["messages"]],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": req["max_output_tokens"],
            "seed": req["seed"],
            "temperature": 0,
            "cache_prompt": False,
        }
        if tools:
            body.update(tools=wire_tools(tools), tool_choice="auto", parallel_tool_calls=False)
        if req["response_schema"] is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "strict": True, "schema": req["response_schema"]},
            }
        calls: dict[int, Record] = {}
        finish, usage = None, None
        for event in self._link().events("/v1/chat/completions", body, timeout=timeout):
            usage = event.get("usage") or usage
            for choice in event.get("choices", []):
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    yield {"type": "reasoning", "text": delta["reasoning_content"]}
                if delta.get("content"):
                    yield {"type": "text", "text": delta["content"]}
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(part.get("index", 0), {"name": "", "arguments": ""})
                    for name in ("name", "arguments"):
                        call[name] += (part.get("function") or {}).get(name) or ""
                    yield {"type": "progress"}
                finish = choice.get("finish_reason") or finish
        if not usage or finish is None:
            raise Refusal("usage_or_finish_reason_missing")
        for index in sorted(calls):
            yield {"type": "call", **calls[index]}
        yield {
            "type": "end",
            "finish_reason": finish,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
        }

    def embed(self, texts: Sequence[str], timeout: float) -> list[list[int]]:
        """One vector per text, as scaled integers so that results can be digested."""
        status, reply = self._link().call("POST", "/v1/embeddings", {"input": list(texts)}, timeout=timeout)
        rows = sorted(reply.get("data", []), key=lambda r: r["index"]) if status == 200 else []
        if [row["index"] for row in rows] != list(range(len(texts))):
            raise Refusal("embedding_response_malformed")
        return [[round(value * 10**6) for value in row["embedding"]] for row in rows]

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> list[int]:
        status, reply = self._link().call(
            "POST", "/v1/rerank", {"query": query, "documents": list(documents)}, timeout=timeout
        )
        rows = {row["index"]: row["relevance_score"] for row in reply.get("results", [])} if status == 200 else {}
        if set(rows) != set(range(len(documents))):
            raise Refusal("rerank_response_malformed")
        return [round(rows[index] * 10**6) for index in range(len(documents))]

    def cancel(self) -> None:
        if self.transport:
            self.transport.cancel()

    def memory(self) -> tuple[int | None, str | None]:
        """Linux peak RSS covers a CPU run. With Metal the figure would omit GPU buffers, so none is given."""
        peak = process_peak_bytes(self.child.pid) if self.child and self.process and self.process.running else None
        return peak, "linux_vmhwm" if peak is not None else None

    def close(self) -> None:
        if self.process:
            self.process.stop()
            self.process = None
            self.transport = self.child = None

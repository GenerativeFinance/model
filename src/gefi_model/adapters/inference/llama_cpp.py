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

import base64
import hashlib
import math
import subprocess
import time
from array import array
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.batches import MAX_DIMENSIONS, Rows, in_order
from gefi_model.adapters.inference.contract import wire_message, wire_tools
from gefi_model.adapters.inference.launch import RuntimeProcess
from gefi_model.adapters.inference.profiling.canon import Record, Refusal
from gefi_model.adapters.inference.profiling.hardware import process_peak_bytes
from gefi_model.adapters.inference.protocol import Fragments, max_events
from gefi_model.adapters.inference.transport import Endpoint, HttpTransport

_VECTOR_BYTES = 4 * MAX_DIMENSIONS
_VECTOR_BASE64 = 4 * ((_VECTOR_BYTES + 2) // 3)


def _rows(value: Any) -> list[Record]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise Refusal("transport_event_malformed")
    return value


def _table(value: Any) -> Record:
    return _rows([value])[0] if value is not None else {}


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise Refusal("transport_event_malformed")
    return value


def _remaining(deadline: float, reason: str) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise Refusal(reason)
    return left


def _scaled(value: Any) -> int:
    if type(value) not in (int, float) or not math.isfinite(value):  # 1e999 is valid JSON and reads as infinity
        raise ValueError("score")
    scaled: int = round(value * 10**6)
    return scaled


def _vector(value: Any) -> list[int]:
    """32-bit numbers in the byte order of this machine, which is also that of the server."""
    if not isinstance(value, str) or not 0 < len(value) <= _VECTOR_BASE64:
        raise ValueError("embedding size")
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= _VECTOR_BYTES or len(raw) % 4:
        raise ValueError("embedding size")
    # Array elements are floats. Rounding already rejects NaN and infinity.
    try:
        return [round(number * 1_000_000) for number in array("f", raw)]
    except OverflowError as error:
        raise ValueError("embedding value") from error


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
        self.answers_as: Any = None  # the name of the model in its first reply

    def arguments(
        self, profile: Record, entry: Record, model_path: str | Path, socket_path: str | Path, key_path: str | Path
    ) -> Any:
        limits = profile["limits"]
        # A text for a vector or a score is read in one piece. The server's default of 512 tokens refuses longer ones.
        whole = ["--batch-size", str(limits["context_tokens"]), "--ubatch-size", str(limits["context_tokens"])]
        mode = {
            "chat": ["--jinja"],
            "embedding": ["--embedding", *whole],
            "reranking": ["--reranking", *whole],
        }[entry["task"]]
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
        self.answers_as, deadline = None, time.monotonic() + timeout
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
            left = _remaining(deadline, "load_timeout")
            try:
                status, _ = self._link().call("GET", "/health", timeout=min(left, 2))
                if status == 200:
                    break
            except Refusal as refusal:
                if not self.process or not refusal.reason.startswith("transport_"):
                    raise
            time.sleep(min(0.05, _remaining(deadline, "load_timeout")))
        try:
            status, props = self._link().call("GET", "/props", timeout=_remaining(deadline, "load_timeout"))
        except Refusal:
            _remaining(deadline, "load_timeout")
            raise
        _remaining(deadline, "load_timeout")
        if status != 200 or not isinstance(props, dict):
            raise Refusal("runtime_properties_unavailable")
        if Path(str(props.get("model_path"))).resolve() != model_path:
            raise Refusal("runtime_serves_other_model")
        if props.get("total_slots") != 1:
            raise Refusal("runtime_slot_count")
        template = props.get("chat_template")
        settings = props.get("default_generation_settings")
        if (template is not None and not isinstance(template, str)) or not isinstance(settings, dict):
            raise Refusal("runtime_properties_unavailable")
        return {
            "runtime_version": props.get("build_info"),
            "context_tokens": settings.get("n_ctx"),
            "template_sha256": hashlib.sha256(template.encode()).hexdigest() if template else None,
            "identity": "launched_verified" if self.process else "attached_path_match",
        }

    def count_prompt(self, req: Record, tools: Sequence[Any], timeout: float) -> int:
        """Exact prompt size: render the server's own template, then tokenize it."""
        body = {"messages": [wire_message(m) for m in req["messages"]]}
        if tools:
            body["tools"] = wire_tools(tools)
        deadline = time.monotonic() + timeout
        status, rendered = self._link().call("POST", "/apply-template", body, timeout=timeout)
        if status != 200 or not isinstance(rendered, dict) or not isinstance(rendered.get("prompt"), str):
            raise Refusal("prompt_template_failed")
        status, tokens = self._link().call(
            "POST",
            "/tokenize",
            {"content": rendered["prompt"], "add_special": True},
            timeout=_remaining(deadline, "request_timeout"),
        )
        if status != 200 or not isinstance(tokens, dict) or not isinstance(tokens.get("tokens"), list):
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
        calls = Fragments(req["max_output_tokens"])
        finish, usage, reply_id = None, None, None
        allowed = max_events(req["max_output_tokens"])
        for number, event in enumerate(self._link().events("/v1/chat/completions", body, timeout=timeout)):
            if number >= allowed:  # also of events that carry nothing
                raise Refusal("transport_response_too_large")
            event_id = event.get("id")
            if event_id is not None and (not isinstance(event_id, str) or not event_id):
                raise Refusal("transport_event_malformed")
            if number == 0:
                reply_id = event_id
            if event_id != reply_id or usage is not None:  # a part of another reply, or one after the usage
                raise Refusal("transport_event_malformed")
            usage = event.get("usage")
            choices = _rows(event.get("choices"))
            if len(choices) > 1:
                raise Refusal("transport_event_malformed")
            for choice in choices:
                if finish is not None:
                    raise Refusal("transport_event_after_end")
                index = choice.get("index", 0)
                if type(index) is not int or index != 0:  # one reply was asked for; two would be woven into each other
                    raise Refusal("transport_event_malformed")
                delta = _table(choice.get("delta"))
                for name, kind in (("reasoning_content", "reasoning"), ("content", "text")):
                    text = delta.get(name)
                    if text is not None:
                        text = _text(text)
                        if text:
                            yield {"type": kind, "text": text}
                for part in _rows(delta.get("tool_calls")):
                    function = _table(part.get("function"))
                    tool_name, arguments = function.get("name"), function.get("arguments")
                    calls.add(
                        part.get("index"),
                        "" if tool_name is None else tool_name,
                        "" if arguments is None else arguments,
                    )
                    yield {"type": "fragment"}
                finish = choice.get("finish_reason")
        if not isinstance(usage, dict) or not isinstance(finish, str):
            raise Refusal("usage_or_finish_reason_missing")
        for call in calls.calls:
            yield {"type": "call", **call}
        yield {
            "type": "end",
            "finish_reason": finish,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
        }

    def _items(self, path: str, body: Record, name: str, count: int, timeout: float) -> tuple[list[Any], int | None]:
        """The items of a reply in the order of the texts, and the tokens that the server counted for them."""
        status, reply = self._link().call("POST", path, body, timeout=timeout)
        if 400 <= status < 500:  # the server is well and does not take this input
            raise Refusal(f"batch_refused_by_runtime:{status}")
        if status != 200:
            raise Refusal(f"transport_status:{status}")
        # The name proves nothing, but one that changes means that another model answers.
        self.answers_as = self.answers_as or reply.get("model")
        if reply.get("model") != self.answers_as:
            raise Refusal("runtime_serves_other_model")
        usage = reply.get("usage")
        return list(in_order(reply[name], count)), usage.get("prompt_tokens") if isinstance(usage, dict) else None

    def embed(self, texts: Sequence[str], timeout: float) -> Rows:
        """One vector per text, as scaled integers so that results can be digested."""
        body = {"input": list(texts), "encoding_format": "base64"}  # a quarter of the size of decimal numbers
        try:
            items, counted = self._items("/v1/embeddings", body, "data", len(texts), timeout)
            return Rows([_vector(item["embedding"]) for item in items], counted)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise Refusal("embedding_response_malformed") from error

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> Rows:
        body = {"query": query, "documents": list(documents)}
        try:
            items, counted = self._items("/v1/rerank", body, "results", len(documents), timeout)
            return Rows([_scaled(item["relevance_score"]) for item in items], counted)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise Refusal("rerank_response_malformed") from error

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

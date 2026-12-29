"""MLX-LM backend over a private pipe to `mlx_worker.py`. There is no socket for another process to reach."""

from __future__ import annotations

import contextlib
import hashlib
import json
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.batches import Rows
from gefi_model.adapters.inference.contract import wire_message, wire_tools
from gefi_model.adapters.inference.launch import RuntimeProcess
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, need_int
from gefi_model.adapters.inference.profiling.hardware import binary_identity
from gefi_model.adapters.inference.transport import wire_loads

WORKER = Path(__file__).with_name("mlx_worker.py")
MAX_LINE = 1 << 20
MAX_PENDING = 8
CANCEL_GRACE = 5  # seconds a cancelled worker has to acknowledge before it is killed
WORKER_ERROR = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


class _Reply(dict[str, Any]):
    """What the worker wrote. A field that is absent is a broken worker, not a defect here."""

    def __missing__(self, name: str) -> Any:
        raise Refusal("transport_event_malformed")


class MlxBackend:
    """`python` is the interpreter of the approved MLX environment.

    `artifact_check` returns the SHA-256 identity of the installed packages; it must equal the approved runtime
    artifact. The interpreter hash alone would not notice a changed `mlx-lm`.
    """

    measurement = "measured"

    def __init__(
        self,
        *,
        python: str | Path,
        models_dir: str | Path,
        artifact_check: Callable[[], str],
        runtime_dir: str | Path | None = None,
    ) -> None:
        self.python, self.models_dir, self.artifact_check = Path(python), Path(models_dir), artifact_check
        self.runtime_dir, self._write = runtime_dir, threading.Lock()
        self.hold: tuple[int, ...] = ()
        self.process: RuntimeProcess | None = None
        self.child: subprocess.Popen[bytes] | None = None
        self.lines: queue.Queue[bytes] = queue.Queue(MAX_PENDING)
        self._pump_stop = threading.Event()
        self.peak: int | None = None
        self._stop_by: float | None = None
        self._last = 0  # the number of the command that runs or ran last

    def _send(self, op: str, **command: Any) -> None:
        """A cancel names the command that was sent last. Everything else is a new command."""
        with self._write:
            if op == "cancel":
                if self._stop_by is not None or not self._last:
                    return
                self._stop_by = time.monotonic() + CANCEL_GRACE
            else:  # together with its number, so that a cancel of the command before cannot count for this one
                self._last, self._stop_by = self._last + 1, None
            command = {"op": op, "id": self._last, **command}
            if self.child is None or self.child.stdin is None:
                raise Refusal("transport_unavailable")
            try:
                self.child.stdin.write(json.dumps(command).encode() + b"\n")
                self.child.stdin.flush()
            except (OSError, ValueError) as error:
                raise Refusal("transport_unavailable") from error

    @staticmethod
    def _pump(stream: Any, lines: queue.Queue[bytes], stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                line = stream.readline(MAX_LINE + 1)
            except (OSError, ValueError):
                line = b""
            while not stop.is_set():
                try:
                    lines.put(line, timeout=0.1)
                    break
                except queue.Full:
                    continue
            if not line or len(line) > MAX_LINE:
                return

    def _receive(self, deadline: float) -> Record:
        while True:
            limit = deadline if self._stop_by is None else min(deadline, self._stop_by)
            left = limit - time.monotonic()
            if left <= 0:
                raise Refusal("transport_timeout")
            try:
                line = self.lines.get(timeout=min(0.2, left))
                break
            except queue.Empty:
                if time.monotonic() >= limit:  # `cancel` can move the limit while this waits
                    raise Refusal("transport_timeout") from None
        if len(line) > MAX_LINE:
            raise Refusal("transport_response_too_large")
        if not line.endswith(b"\n"):
            raise Refusal("transport_interrupted")
        reply = wire_loads(line)
        if not isinstance(reply, dict):
            raise Refusal("transport_event_malformed")
        if (
            type(reply.get("id")) is not int or reply["id"] != self._last
        ):  # left over from an earlier command, or made up
            raise Refusal("transport_reply_of_other_request")
        if reply.get("ok") is False:
            error = reply.get("error")  # may quote a prompt if the worker is not ours any more
            if error == "mlx_package_missing":
                raise Refusal("runtime_absent")
            if error == "mlx_version_unsupported":
                raise Refusal("runtime_version_mismatch")
            if error == "model_directory_missing":
                raise Refusal("model_directory_missing")
            named = isinstance(error, str) and WORKER_ERROR.fullmatch(error)
            raise Refusal(f"runtime_error:{error if named else 'unnamed'}")
        return _Reply(reply)

    def open(self, profile: Record, entry: Record, timeout: float) -> Record:
        deadline = time.monotonic() + timeout
        if not self.models_dir.is_dir():
            raise Refusal("model_directory_missing")
        if self.artifact_check() != profile["runtime"]["artifact_sha256"]:
            raise Refusal("runtime_changed")
        # -I ignores PYTHON* variables and the working directory.
        self.process = RuntimeProcess(self.python, binary_identity(self.python), self.runtime_dir)
        self.child = child = self.process.start(
            ["-I", str(WORKER)], hold=self.hold, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.lines = queue.Queue(MAX_PENDING)
        self._pump_stop = threading.Event()
        threading.Thread(target=self._pump, args=(child.stdout, self.lines, self._pump_stop), daemon=True).start()
        self._send("load", path=str(self.models_dir.resolve(strict=True)))
        try:
            reply = self._receive(deadline)
        except Refusal as error:
            if error.reason == "transport_timeout":
                raise Refusal("load_timeout") from error
            raise
        self.peak = need_int(reply["peak_memory_bytes"], "peak_memory_bytes")
        return {
            "runtime_version": reply["runtime_version"],
            "context_tokens": profile["limits"]["context_tokens"],
            "template_sha256": hashlib.sha256(reply["template"].encode()).hexdigest() if reply["template"] else None,
            "identity": "launched_verified",
        }

    @staticmethod
    def _body(req: Record, tools: Sequence[Any]) -> Record:
        messages = [wire_message(m) for m in req["messages"]]
        for item in messages:  # Hugging Face templates expect argument objects, not JSON text
            for call in item.get("tool_calls", []):
                call["function"]["arguments"] = json.loads(call["function"]["arguments"])
        return {"messages": messages, "tools": wire_tools(tools) or None}

    def count_prompt(self, req: Record, tools: Sequence[Any], timeout: float) -> int:
        deadline = time.monotonic() + timeout
        self._send("count", **self._body(req, tools))
        reply = self._receive(deadline)
        if reply.keys() != {"id", "ok", "tokens"} or reply["ok"] is not True:
            raise Refusal("transport_event_malformed")
        return need_int(reply["tokens"], "usage_prompt_tokens", 1)

    def stream(self, req: Record, tools: Sequence[Any], timeout: float) -> Generator[Record]:
        deadline, called = time.monotonic() + timeout, False
        self._send("generate", max_tokens=req["max_output_tokens"], seed=req["seed"], **self._body(req, tools))
        try:
            while True:
                event = self._receive(deadline)
                kind = event["event"]
                if kind == "end":
                    self._finish(event, deadline)
                    if event["finish_reason"] == "cancelled":
                        raise Refusal("transport_interrupted")
                    finish = "tool_calls" if called and event["finish_reason"] == "stop" else event["finish_reason"]
                    yield {
                        "type": "end",
                        "finish_reason": finish,
                        "prompt_tokens": event["prompt_tokens"],
                        "completion_tokens": event["completion_tokens"],
                    }
                    return
                if kind == "call":
                    called = True
                    if type(event["malformed"]) is not bool or event.keys() != {
                        "id",
                        "event",
                        "name",
                        "arguments",
                        "malformed",
                    }:
                        raise Refusal("transport_event_malformed")
                    if event["malformed"]:
                        raise Refusal("tool_arguments_malformed")
                    yield {"type": "call", "name": event["name"], "arguments": event["arguments"]}
                else:
                    yield {"type": kind, **{k: v for k, v in event.items() if k not in ("event", "id")}}
        except GeneratorExit:
            if kind != "end":
                self._drain()
            raise
        except Refusal as error:
            if error.reason == "tool_arguments_malformed":
                self._drain()
            raise

    def _finish(self, event: Record, deadline: float) -> None:
        fields = {"id", "event", "finish_reason", "prompt_tokens", "completion_tokens", "peak_memory_bytes"}
        if event.keys() - {"elapsed_us"} != fields:
            raise Refusal("transport_event_malformed")
        if self._receive(deadline) != {"id": self._last, "event": "done"}:
            raise Refusal("transport_event_after_end")
        peak = event["peak_memory_bytes"]
        if type(peak) is not int or peak < 0:
            raise Refusal("transport_event_malformed")
        self.peak = peak

    def _drain(self) -> None:
        """A cancelled command is reusable only after its end and closing frame."""
        self.cancel()
        deadline = time.monotonic() + CANCEL_GRACE
        while True:
            event = self._receive(deadline)
            if event["event"] == "end":
                self._finish(event, deadline)
                return

    def cancel(self) -> None:
        with contextlib.suppress(Refusal):
            self._send("cancel")

    def memory(self) -> tuple[int | None, str | None]:
        return self.peak, "mlx_peak_memory"

    def close(self) -> None:
        self._pump_stop.set()
        if self.process:
            self.process.stop()
            self.process = self.child = None

    def embed(self, texts: Sequence[str], timeout: float) -> Rows:
        raise Refusal("runtime_cannot_embed")

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> Rows:
        raise Refusal("runtime_cannot_rerank")

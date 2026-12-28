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
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.peak: int | None = None
        self._stop_by: float | None = None
        self._last = 0  # the number of the command that runs or ran last

    def _send(self, op: str, **command: Any) -> None:
        """A cancel names the command that was sent last. Everything else is a new command."""
        with self._write:
            if op == "cancel":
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

    def _pump(self, stream: Any, lines: queue.Queue[bytes]) -> None:
        while True:
            try:
                line = stream.readline(MAX_LINE)
            except (OSError, ValueError):
                line = b""
            lines.put(line)
            if not line:
                return

    def _receive(self, deadline: float) -> Record:
        while True:
            limit = deadline if self._stop_by is None else min(deadline, self._stop_by)
            try:
                line = self.lines.get(timeout=min(0.2, max(0.0, limit - time.monotonic())))
                break
            except queue.Empty:
                if time.monotonic() >= limit:  # `cancel` can move the limit while this waits
                    raise Refusal("transport_timeout") from None
        if not line.endswith(b"\n"):
            raise Refusal("transport_interrupted")
        reply = wire_loads(line)
        if not isinstance(reply, dict):
            raise Refusal("transport_event_malformed")
        if reply.get("id") != self._last:  # left over from an earlier command, or made up
            raise Refusal("transport_reply_of_other_request")
        if reply.get("ok") is False:
            error = reply.get("error")  # may quote a prompt if the worker is not ours any more
            named = isinstance(error, str) and WORKER_ERROR.fullmatch(error)
            raise Refusal(f"runtime_error:{error if named else 'unnamed'}")
        return _Reply(reply)

    def open(self, profile: Record, entry: Record, timeout: float) -> Record:
        if self.artifact_check() != profile["runtime"]["artifact_sha256"]:
            raise Refusal("runtime_changed")
        # -I ignores PYTHON* variables and the working directory.
        self.process = RuntimeProcess(self.python, binary_identity(self.python), self.runtime_dir)
        self.child = child = self.process.start(
            ["-I", str(WORKER)], hold=self.hold, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.lines = queue.Queue()
        threading.Thread(target=self._pump, args=(child.stdout, self.lines), daemon=True).start()
        self._send("load", path=str(self.models_dir.resolve(strict=True)))
        reply = self._receive(time.monotonic() + timeout)
        self.peak = reply["peak_memory_bytes"]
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
        self._send("count", **self._body(req, tools))
        return need_int(self._receive(time.monotonic() + timeout)["tokens"], "prompt_tokens")

    def stream(self, req: Record, tools: Sequence[Any], timeout: float) -> Generator[Record]:
        deadline, ended, called = time.monotonic() + timeout, False, False
        self._send("generate", max_tokens=req["max_output_tokens"], seed=req["seed"], **self._body(req, tools))
        try:
            while True:
                event = self._receive(deadline)
                kind = event["event"]
                if kind == "end":
                    ended, self.peak = True, event["peak_memory_bytes"]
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
                    if event["malformed"]:
                        raise Refusal("tool_arguments_malformed")
                    yield {"type": "call", "name": event["name"], "arguments": event["arguments"]}
                else:
                    yield {"type": kind, **{k: v for k, v in event.items() if k not in ("event", "id")}}
        finally:
            if not ended:
                self._drain()

    def _drain(self) -> None:
        """Stop the worker's current reply so its leftovers cannot be read as the next one. Kill it if it does not."""
        self.cancel()
        try:
            while self._receive(time.monotonic() + CANCEL_GRACE).get("event") != "end":
                pass
        except Refusal:
            self.close()

    def cancel(self) -> None:
        if self._stop_by is not None:
            return  # already asked; the session may repeat a cancel
        with contextlib.suppress(Refusal):
            self._send("cancel")

    def memory(self) -> tuple[int | None, str | None]:
        return self.peak, "mlx_peak_memory"

    def close(self) -> None:
        if self.process:
            self.process.stop()
            self.process = self.child = None

    def embed(self, texts: Sequence[str], timeout: float) -> Rows:
        raise Refusal("runtime_cannot_embed")

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> Rows:
        raise Refusal("runtime_cannot_rerank")

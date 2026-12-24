"""One guarded inference session: checks before load, limits during generation, a receipt after every attempt.

Order of checks: approval and identity, files on disk, live memory pressure, the host lock, then the runtime itself.
Any failure is a named refusal. There is no fallback to another model, backend or host.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from gefi_model.adapters.inference.contract import (
    REQUEST_SCHEMA,
    RESPONSE_SCHEMA,
    interpret,
    offered_tools,
    validate_request,
)
from gefi_model.adapters.inference.profiling.approval import check, pressure_reasons
from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    check_seal,
    digest,
    need_int,
    seal,
    strict_loads,
)
from gefi_model.adapters.inference.profiling.models import verify_files
from gefi_model.adapters.inference.transport import private_path

RECEIPT_SCHEMA = "gefi.model.generation-receipt.v1"
WATCH_SECONDS = 1.0


class Budget:
    """Whole-session allowance. The worst case is reserved first, so a request that could overrun never starts."""

    def __init__(self, *, calls: int, tokens: int, time_us: int) -> None:
        self.limits = {
            "calls": need_int(calls, "budget_calls"),
            "tokens": need_int(tokens, "budget_tokens"),
            "time_us": need_int(time_us, "budget_time_us"),
        }
        self.spent = dict.fromkeys(self.limits, 0)

    def reserve(self, tokens: int, time_us: int) -> None:
        for name, cost in (("calls", 1), ("tokens", tokens), ("time_us", time_us)):
            if self.spent[name] + cost > self.limits[name]:
                raise Refusal(f"budget_exhausted:{name}")

    def charge(self, tokens: int, time_us: int) -> None:
        for name, cost in (("calls", 1), ("tokens", tokens), ("time_us", time_us)):
            self.spent[name] += cost


class HostLock:
    """One active model per host, across processes. The kernel releases it if the holder dies."""

    def __init__(self, directory: str | Path) -> None:
        self.path = private_path(directory, directory=True) / "inference.lock"
        self.handle: int | None = None

    def acquire(self) -> None:
        self.handle = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.release()
            raise Refusal("host_busy") from None

    def release(self) -> None:
        if self.handle is not None:
            os.close(self.handle)
            self.handle = None


class ReceiptLog:
    """Append-only JSON lines, each bound to the one before. Holds digests and counts, never prompts or replies."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        private_path(self.path.parent, directory=True)
        self.last: str | None = None
        if self.path.exists():
            for line in private_path(self.path).read_bytes().splitlines():
                self.last = self._follow(strict_loads(line))

    def _follow(self, receipt: Record) -> str:
        check_seal(receipt, RECEIPT_SCHEMA)
        if receipt["previous"] != self.last:
            raise Refusal("receipt_chain_broken")
        return str(receipt["digest"])

    def append(self, body: Record) -> Record:
        receipt = seal({**body, "previous": self.last})
        handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(handle, "wb") as stream:
            stream.write(json.dumps(receipt, sort_keys=True).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.last = receipt["digest"]
        return receipt


class Backend(Protocol):
    """One runtime. `stream` yields `text`, `reasoning`, `progress`, `call` and one final `end` event."""

    measurement: str

    def open(self, profile: Record, entry: Record, timeout: float) -> Record: ...
    def count_prompt(self, req: Record, tools: Sequence[Any], timeout: float) -> int: ...
    def stream(self, req: Record, tools: Sequence[Any], timeout: float) -> Generator[Record]: ...
    def embed(self, texts: Sequence[str], timeout: float) -> list[list[int]]: ...
    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> list[int]: ...
    def cancel(self) -> None: ...
    def memory(self) -> tuple[int | None, str | None]: ...
    def close(self) -> None: ...


class InferenceSession:
    """`describe`, `load` and `generate` follow the INT-09 `InferenceAdapter`; the rest extends it."""

    def __init__(
        self,
        *,
        profile: Record,
        entry: Record,
        hardware: Record,
        revocations: Callable[[], Record],
        backend: Backend,
        budget: Budget,
        state_dir: str | Path,
        sample: Callable[[], Record],
        now: Callable[[], str],
        models_dir: str | Path | None = None,
        clock_us: Callable[[], int] | None = None,
        watch_seconds: float = WATCH_SECONDS,
    ) -> None:
        self.profile, self.entry, self.hardware, self.revocations = profile, entry, hardware, revocations
        self.backend, self.budget, self.sample, self.now, self.models_dir = backend, budget, sample, now, models_dir
        self.clock_us = clock_us or (lambda: time.monotonic_ns() // 1000)
        self.lock, self.log = HostLock(state_dir), ReceiptLog(Path(state_dir) / "receipts.jsonl")
        self.loaded: Record | None = None
        self.watch_seconds = watch_seconds
        self._active = threading.Lock()
        self._interrupt: str | None = None
        self._swap: int | None = None

    def describe(self) -> Record:
        return {
            "adapter": type(self.backend).__name__,
            "runtime": self.profile["runtime"],
            "loaded": self.loaded is not None,
            "measurement": self.backend.measurement,
            "profile_digest": self.profile["digest"],
            "limits": self.profile["limits"],
            "hosted_fallback": False,
        }

    def _admit(self) -> None:
        reasons = check(
            self.profile, entry=self.entry, hardware=self.hardware, revocations=self.revocations(), now=self.now()
        )
        if reasons:
            raise Refusal(reasons[0] if len(reasons) == 1 else "refused:" + ",".join(reasons))

    def _pressure(self) -> Record:
        reading = self.sample()
        reasons = pressure_reasons(self.profile["stop"], reading, self._swap)
        if reasons:
            raise Refusal(reasons[0])
        return reading

    def load(self) -> Record:
        if self.loaded:
            raise Refusal("already_loaded")
        self._admit()
        if self.backend.measurement != "simulated":
            if self.models_dir is None:
                raise Refusal("weights_unverified")
            verify_files(self.entry, self.models_dir)
        # The planned GPU bytes must be free now, not only on paper. Other apps may hold the memory.
        self._swap = None
        reading = self._pressure()
        if reading["available_bytes"] < self.profile["memory_plan"]["gpu_required_bytes"]:
            raise Refusal("insufficient_available_memory")
        self.lock.acquire()
        started = self.clock_us()
        try:
            identity = self.backend.open(self.profile, self.entry, self.profile["limits"]["load_timeout_ms"] / 1000)
            if identity["runtime_version"] != self.profile["runtime"]["version"]:
                raise Refusal("runtime_version_mismatch")
            if identity["context_tokens"] != self.profile["limits"]["context_tokens"]:
                raise Refusal("runtime_context_mismatch")
            if self.entry["task"] == "chat" and identity["template_sha256"] != self.profile["template_sha256"]:
                raise Refusal(
                    "chat_template_missing" if identity["template_sha256"] is None else "chat_template_mismatch"
                )
            self._swap = reading["swap_used_bytes"]
            self._pressure()
        except BaseException:
            self._drop()
            raise
        peak, source = self.backend.memory()
        self.loaded = {
            "load_us": self.clock_us() - started,
            "peak_memory_bytes": peak,
            "peak_memory_source": source,
            "identity": identity["identity"],
        }
        return dict(self.loaded)

    def unload(self) -> None:
        if self._active.locked():
            raise Refusal("session_busy")
        self._drop()

    def _drop(self) -> None:
        self.loaded = None
        try:
            self.backend.close()
        finally:
            self.lock.release()

    def cancel(self) -> None:
        """Stop the running request. Safe from any thread; does nothing when idle."""
        self._stop("cancelled")

    def _stop(self, reason: str) -> None:
        if self._active.locked() and self._interrupt is None:
            self._interrupt = reason
            self.backend.cancel()

    def _watch(self, finished: threading.Event, deadline: float) -> None:
        while not finished.wait(self.watch_seconds):
            if time.monotonic() >= deadline:
                self._stop("request_timeout")
                return
            try:
                self._pressure()
            except Refusal as refusal:
                self._stop(refusal.reason)
                return

    def generate(self, raw: Record, *, max_total_tokens: int | None = None) -> Record:
        """Run one request to its validated response."""
        for event in self.stream(raw, max_total_tokens=max_total_tokens):
            if "response" in event:
                response: Record = event["response"]
        return response

    def stream(self, raw: Record, *, max_total_tokens: int | None = None) -> Generator[Record]:
        """Yield `{"provisional": text}` while the model writes, then `{"response": ...}` once it is validated.

        Provisional text has passed no check: show it, never act on it. Closing the iterator cancels the request.
        """
        if not self._active.acquire(blocking=False):
            raise Refusal("session_busy")
        outcome, started = "refused:closed_by_caller", self.clock_us()
        usage: Record | None = None
        req: Record | None = None
        response: Record | None = None
        sent: int | None = None
        finished, unload = threading.Event(), False
        self._interrupt = None
        try:
            try:
                req = validate_request(raw)
                if not self.loaded:
                    raise Refusal("model_not_loaded")
                self._admit()
                tools, limits = offered_tools(req), self.profile["limits"]
                timeout = limits["request_timeout_ms"] / 1000
                if req["max_output_tokens"] > limits["max_output_tokens"]:
                    raise Refusal("output_limit_exceeded")
                try:
                    self._pressure()
                except Refusal:
                    unload = True
                    raise
                prompt = need_int(self.backend.count_prompt(req, tools, timeout), "prompt_token_count", 1)
                if prompt + req["max_output_tokens"] > limits["context_tokens"]:
                    raise Refusal("context_exceeded")
                if max_total_tokens is not None and prompt + req["max_output_tokens"] > max_total_tokens:
                    raise Refusal("budget_exceeded:model_tokens")
                self.budget.reserve(prompt + req["max_output_tokens"], limits["request_timeout_ms"] * 1000)
                threading.Thread(target=self._watch, args=(finished, time.monotonic() + timeout), daemon=True).start()
                text: list[str] = []
                calls: list[Record] = []
                end: Record | None = None
                first: int | None = None
                sent = self.clock_us()
                source = self.backend.stream(req, tools, timeout)
                try:
                    for event in source:
                        if self._interrupt:
                            raise Refusal(self._interrupt)
                        first = first if first is not None else self.clock_us()
                        if event["type"] == "text":
                            text.append(event["text"])
                            yield {"provisional": event["text"]}
                        elif event["type"] == "call":
                            calls.append(event)
                        elif event["type"] == "end":
                            end = event
                finally:
                    with suppress(Refusal):
                        source.close()
                finished.set()
                if end is None or first is None:
                    raise Refusal("transport_interrupted")
                peak, peak_source = self.backend.memory()
                usage = {
                    "prompt_tokens": need_int(end["prompt_tokens"], "usage_prompt_tokens", 1),
                    "completion_tokens": need_int(end["completion_tokens"], "usage_completion_tokens"),
                    "counted_prompt_tokens": prompt,
                    "first_token_us": first - sent,
                    "latency_us": self.clock_us() - sent,
                    "peak_memory_bytes": peak,
                    "peak_memory_source": peak_source,
                }
                self.budget.charge(usage["prompt_tokens"] + usage["completion_tokens"], usage["latency_us"])
                if (
                    usage["completion_tokens"] > req["max_output_tokens"]
                    or usage["prompt_tokens"] + usage["completion_tokens"] > limits["context_tokens"]
                ):
                    raise Refusal("runtime_exceeded_limits")
                result = interpret(req, text="".join(text), calls=calls, finish_reason=end["finish_reason"])
                response = {
                    "schema": RESPONSE_SCHEMA,
                    "result": result,
                    "finish_reason": end["finish_reason"],
                    "usage": usage,
                    "measurement": self.backend.measurement,
                    "profile_digest": self.profile["digest"],
                    "digests": {k: self.profile[k] for k in ("weight_digest", "template_sha256", "tokenizer_sha256")}
                    | {"runtime_artifact_sha256": self.profile["runtime"]["artifact_sha256"]},
                }
                outcome = f"completed:{result['kind']}"
            except Refusal as refusal:
                # A watchdog stop surfaces as a broken stream; report the cause, not the symptom.
                reason = self._interrupt or refusal.reason
                outcome = f"refused:{reason}"
                # After pressure or a transport fault the runtime's state is unknown, so drop it. Reload is explicit.
                unload = unload or reason.startswith(
                    (
                        "memory_",
                        "available_memory",
                        "swap_",
                        "thermal_",
                        "transport_",
                        "request_timeout",
                        "runtime_error",
                    )
                )
                if req is not None and sent is not None and usage is None:
                    # It reached the runtime, so charge the reserved worst case.
                    self.budget.charge(prompt + req["max_output_tokens"], self.clock_us() - sent)
                raise Refusal(reason) from refusal
        finally:
            finished.set()
            try:
                self._record(
                    raw if req is None else req,
                    req is not None,
                    outcome,
                    usage,
                    self.clock_us() - started,
                    response["result"] if response else None,
                )
            finally:
                if unload:
                    self._drop()
                self._active.release()
        yield {"response": response}

    def embed(self, texts: Sequence[str]) -> list[list[int]]:
        """Vectors as integers scaled by 10^6, one per text."""
        vectors: list[list[int]] = self._batch(
            "embedding", list(texts), lambda timeout: self.backend.embed(texts, timeout)
        )
        return vectors

    def rerank(self, query: str, documents: Sequence[str]) -> list[int]:
        """Relevance scores as integers scaled by 10^6, in document order."""
        scores: list[int] = self._batch(
            "reranking", [query, *documents], lambda timeout: self.backend.rerank(query, documents, timeout)
        )
        return scores

    def _batch(self, task: str, texts: Sequence[str], call: Callable[[float], Any]) -> Any:
        if not self._active.acquire(blocking=False):
            raise Refusal("session_busy")
        self._interrupt, outcome = None, "refused:internal"
        started, finished = self.clock_us(), threading.Event()
        try:
            if self.entry["task"] != task:
                raise Refusal(f"model_is_not_for_{task}")
            if not self.loaded:
                raise Refusal("model_not_loaded")
            self._admit()
            self._pressure()
            if not texts or not all(isinstance(t, str) and t for t in texts):
                raise Refusal("batch_malformed")
            # A token covers at least one byte, so bytes bound tokens without a tokenizer round trip.
            sizes, limits = [len(t.encode()) for t in texts], self.profile["limits"]
            widest = max(sizes) if task == "embedding" else sizes[0] + max(sizes[1:], default=0)
            if widest > limits["context_tokens"]:
                raise Refusal("context_exceeded")
            self.budget.reserve(sum(sizes), limits["request_timeout_ms"] * 1000)
            deadline = time.monotonic() + limits["request_timeout_ms"] / 1000
            threading.Thread(target=self._watch, args=(finished, deadline), daemon=True).start()
            try:
                result = call(limits["request_timeout_ms"] / 1000)
            finally:
                self.budget.charge(sum(sizes), self.clock_us() - started)
            outcome = f"completed:{task}"
            return result
        except Refusal as refusal:
            reason = self._interrupt or refusal.reason
            outcome = f"refused:{reason}"
            raise Refusal(reason) from refusal
        finally:
            finished.set()
            try:
                self._record(None, False, outcome, None, self.clock_us() - started, None)
            finally:
                self._active.release()

    def _record(self, req: Any, valid: bool, outcome: str, usage: Record | None, elapsed: int, result: Any) -> None:
        self.log.append(
            {
                "schema": RECEIPT_SCHEMA,
                "at": self.now(),
                "outcome": outcome,
                "measurement": self.backend.measurement,
                "identity": self.loaded["identity"] if self.loaded else None,
                "profile_digest": self.profile["digest"],
                "entry_digest": self.profile["entry_digest"],
                "weight_digest": self.profile["weight_digest"],
                "template_sha256": self.profile["template_sha256"],
                "runtime": self.profile["runtime"],
                "request_digest": digest(REQUEST_SCHEMA, req) if valid else None,
                "result_sha256": hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
                if result
                else None,
                "usage": usage,
                "elapsed_us": elapsed,
                "budget_spent": dict(self.budget.spent),
            }
        )

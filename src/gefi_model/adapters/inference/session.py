"""One guarded inference session: checks before load, limits during generation, a receipt after every attempt.

Order of checks: approval and identity, files on disk, live memory pressure, the host lock, then the runtime itself.
A refused load is recorded too.
Any failure is a named refusal. There is no fallback to another model, backend or host.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import re
import threading
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Protocol

from gefi_model.adapters.inference.clearance import permit
from gefi_model.adapters.inference.contract import (
    REQUEST_SCHEMA,
    RESPONSE_SCHEMA,
    interpret,
    offered_tools,
    validate_request,
)
from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.profiling.approval import check, pressure_reasons
from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    check_seal,
    digest,
    need_int,
    need_str,
    seal,
    strict_loads,
)
from gefi_model.adapters.inference.profiling.models import file_marks, verify_files
from gefi_model.adapters.inference.protocol import Reply
from gefi_model.adapters.inference.transport import private_path

RECEIPT_SCHEMA = "gefi.model.generation-receipt.v1"
WATCH_SECONDS = 1.0
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# After one of these the runtime's state is unknown, so it is stopped. Reloading is an explicit step.
UNLOAD_AFTER = (
    "memory_",
    "available_memory",
    "swap_",
    "thermal_",
    "transport_",
    "request_timeout",
    "runtime_error",
    "internal_error",
)


def _state_unknown(reason: str) -> bool:
    """Whatever may be retried is retried on a fresh runtime, so it has to be stopped here."""
    return reason.startswith(UNLOAD_AFTER) or classify(reason).retry


def host_lock_directory() -> Path:
    """One fixed place per account. It ignores $HOME and $TMPDIR, so two sessions cannot end up with two locks."""
    path = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".gefi-model"
    try:
        path.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        raise Refusal("host_lock_unavailable") from error
    return path


def _named(error: Exception) -> Refusal:
    """A defect in a backend or sensor must end like any other failure: named, recorded, and with the model unloaded.
    Only the type is kept, because the text of an exception may quote a prompt or a reply."""
    return error if isinstance(error, Refusal) else Refusal(f"internal_error:{type(error).__name__}")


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
    """One active model per account on a host, across processes and state directories.

    The runtime inherits `handle`, so the kernel frees the lock only when the session and its runtime are both gone.
    """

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
        self.size = 0
        if self.path.exists():
            private_path(self.path)
            with self._open() as stream:
                self._catch_up(stream)

    @contextmanager
    def _open(self) -> Iterator[Any]:
        """The file under an exclusive lock, which closing it releases."""
        handle = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(handle, "r+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield stream

    def _catch_up(self, stream: Any) -> None:
        """Follow what other sessions wrote since the last look."""
        size = os.fstat(stream.fileno()).st_size
        if size < self.size:
            raise Refusal("receipt_chain_broken")
        stream.seek(self.size)
        for line in stream.read(size - self.size).splitlines(keepends=True):
            receipt = check_seal(strict_loads(line), RECEIPT_SCHEMA)
            if not line.endswith(b"\n") or receipt["previous"] != self.last:
                raise Refusal("receipt_chain_broken")
            self.last = str(receipt["digest"])
        self.size = size

    def append(self, body: Record) -> Record:
        with self._open() as stream:
            self._catch_up(stream)
            receipt = seal({**body, "previous": self.last})
            line = json.dumps(receipt, sort_keys=True).encode() + b"\n"
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
            self.last, self.size = receipt["digest"], self.size + len(line)
        return receipt


class Backend(Protocol):
    """One runtime. `stream` yields the events of `protocol`, and `protocol.Reply` checks every one of them.

    `hold` lists descriptors that a launched runtime must inherit. `cancel` may be called more than once.
    """

    measurement: str
    hold: tuple[int, ...]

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
        lock_dir: str | Path | None = None,
        clearance: Callable[[], Record | None] = lambda: None,
    ) -> None:
        self.profile, self.entry, self.hardware, self.revocations = profile, entry, hardware, revocations
        self.backend, self.budget, self.sample, self.now, self.models_dir = backend, budget, sample, now, models_dir
        self.clock_us = clock_us or (lambda: time.monotonic_ns() // 1000)
        self.clearance = clearance  # read again for every request, so that withdrawing it works at once
        self.lock = HostLock(lock_dir or host_lock_directory())
        self.log = ReceiptLog(Path(state_dir) / "receipts.jsonl")
        self.loaded: Record | None = None
        self.watch_seconds = watch_seconds
        self._active = threading.Lock()
        self._gate = threading.Lock()  # orders interrupts against the end of a request
        self._interrupt: str | None = None
        self._stopped_us: int | None = None  # when the interrupt came, to see how long the runtime needs to obey
        self._request: str | None = None  # the name of the request that runs, if its caller gave one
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

    def _permit(self, data_class: str | None) -> str:
        return permit(
            self.clearance(),
            profile=self.profile,
            measurement=self.backend.measurement,
            data_class=data_class,
            now=self.now(),
        )

    def _peak(self) -> tuple[int | None, str | None]:
        """Peak memory of the runtime. More than was planned means that the approval rests on a wrong estimate."""
        peak, source = self.backend.memory()
        plan = self.profile["memory_plan"]
        if peak is not None and peak > plan["gpu_required_bytes"] + plan["workload"]["margin_bytes"]:
            raise Refusal("memory_plan_exceeded")
        return peak, source

    def load(self) -> Record:
        started = self.clock_us()
        try:
            return self._load()
        except Exception as error:
            refusal = _named(error)
            self._record(None, False, f"load_refused:{refusal.reason}", None, self.clock_us() - started, None)
            raise refusal from error

    def _load(self) -> Record:
        if self.loaded:
            raise Refusal("already_loaded")
        self._admit()
        marks: list[tuple[int, ...]] = []
        if self.backend.measurement != "simulated":
            if self.models_dir is None:
                raise Refusal("weights_unverified")
            marks = file_marks(self.entry, self.models_dir)
            verify_files(self.entry, self.models_dir)
        # The planned GPU bytes must be free now, not only on paper. Other apps may hold the memory.
        self._swap = None
        reading = self._pressure()
        if reading["available_bytes"] < self.profile["memory_plan"]["gpu_required_bytes"]:
            raise Refusal("insufficient_available_memory")
        self.lock.acquire()
        started = self.clock_us()
        self.backend.hold = () if self.lock.handle is None else (self.lock.handle,)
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
            if self.models_dir is not None and marks and file_marks(self.entry, self.models_dir) != marks:
                raise Refusal("weights_changed_during_load")
            self._swap = reading["swap_used_bytes"]
            self._pressure()
            peak, source = self._peak()
        except BaseException:
            self._drop()
            raise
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

    def cancel(self, request_id: str | None = None) -> None:
        """Stop the running request. Safe from any thread; does nothing when idle.

        With `request_id` it stops only the request of that name, so a cancel that comes late cannot reach the request
        of someone else. Without one it stops whatever runs."""
        with self._gate:
            if self._active.locked() and request_id in (None, self._request):
                self._stop("cancelled")

    def _stop(self, reason: str) -> None:
        """The caller holds the gate."""
        if self._interrupt is None:
            self._interrupt, self._stopped_us = reason, self.clock_us()
        self.backend.cancel()

    def _acquire(self, request_id: str | None) -> None:
        if request_id is not None:
            need_str(request_id, "request_id", REQUEST_ID)
        with self._gate:  # together, so that no cancel sees the new request under the old name
            if not self._active.acquire(blocking=False):
                raise Refusal("session_busy")
            self._request = request_id

    def _release(self) -> None:
        """End the request. An interrupt that comes later finds the session idle instead of hitting the next request."""
        with self._gate:
            self._interrupt = self._stopped_us = self._request = None
            self._active.release()

    def _go_on(self) -> None:
        if self._interrupt:
            raise Refusal(self._interrupt)

    def _watch(self, finished: threading.Event, deadline: float) -> None:
        """Interrupt on timeout or pressure, and repeat an interrupt until the request ends: the first may have come
        when the backend had nothing open that it could cancel."""
        while not finished.wait(self.watch_seconds):
            reason = self._interrupt
            if reason is None and time.monotonic() >= deadline:
                reason = "request_timeout"
            if reason is None:
                try:
                    self._pressure()
                except Exception as error:  # noqa: BLE001 - a watchdog that dies would leave the request unwatched
                    reason = _named(error).reason
            if reason:
                with self._gate:
                    if finished.is_set():
                        return
                    self._stop(reason)

    def generate(
        self,
        raw: Record,
        *,
        max_total_tokens: int | None = None,
        data_class: str | None = None,
        request_id: str | None = None,
    ) -> Record:
        """Run one request to its validated response. `data_class` is that of the most sensitive text in it."""
        for event in self.stream(raw, max_total_tokens=max_total_tokens, data_class=data_class, request_id=request_id):
            if "response" in event:
                response: Record = event["response"]
        return response

    def stream(
        self,
        raw: Record,
        *,
        max_total_tokens: int | None = None,
        data_class: str | None = None,
        request_id: str | None = None,
    ) -> Generator[Record]:
        """Yield `{"provisional": text}` while the model writes, then `{"response": ...}` once it is validated.

        Provisional text has passed no check: show it, never act on it. Closing the iterator cancels the request.
        `request_id` is for `cancel` and for the receipt. Whoever makes it keeps it unique.
        """
        self._acquire(request_id)
        outcome, started = "refused:closed_by_caller", self.clock_us()
        usage: Record | None = None
        req: Record | None = None
        response: Record | None = None
        reply: Reply | None = None
        sent: int | None = None
        reserved = 0
        finished, unload = threading.Event(), False
        try:
            try:
                req = validate_request(raw)
                if not self.loaded:
                    raise Refusal("model_not_loaded")
                self._admit()
                self._permit(data_class)
                tools, limits = offered_tools(req), self.profile["limits"]
                timeout = limits["request_timeout_ms"] / 1000
                if req["max_output_tokens"] > limits["max_output_tokens"]:
                    raise Refusal("output_limit_exceeded")
                try:
                    self._pressure()
                except Refusal:
                    unload = True
                    raise
                threading.Thread(target=self._watch, args=(finished, time.monotonic() + timeout), daemon=True).start()
                prompt = need_int(self.backend.count_prompt(req, tools, timeout), "prompt_token_count", 1)
                if prompt + req["max_output_tokens"] > limits["context_tokens"]:
                    raise Refusal("context_exceeded")
                if max_total_tokens is not None and prompt + req["max_output_tokens"] > max_total_tokens:
                    raise Refusal("budget_exceeded:model_tokens")
                reserved = prompt + req["max_output_tokens"]
                self.budget.reserve(reserved, limits["request_timeout_ms"] * 1000)
                self._go_on()
                reply = Reply(req["max_output_tokens"])
                sent = self.clock_us()
                source = self.backend.stream(req, tools, timeout)
                try:
                    for event in source:
                        self._go_on()
                        text = reply.take(event, self.clock_us())
                        if text is not None:
                            yield {"provisional": text}
                finally:
                    with suppress(Refusal):
                        source.close()
                finished.set()
                end = reply.end()
                peak, peak_source = self._peak()
                usage = {
                    "prompt_tokens": end["prompt_tokens"],
                    "completion_tokens": end["completion_tokens"],
                    "counted_prompt_tokens": prompt,
                    # None: the runtime never said when it generated something.
                    "first_token_us": None if reply.first_token_us is None else reply.first_token_us - sent,
                    "latency_us": self.clock_us() - sent,
                    "peak_memory_bytes": peak,
                    "peak_memory_source": peak_source,
                }
                # A runtime that reports fewer prompt tokens than it was given does not make the request cheaper.
                used = max(prompt, usage["prompt_tokens"]) + usage["completion_tokens"]
                self.budget.charge(used, usage["latency_us"])
                if usage["completion_tokens"] > req["max_output_tokens"] or used > limits["context_tokens"]:
                    raise Refusal("runtime_exceeded_limits")
                if max_total_tokens is not None and used > max_total_tokens:
                    raise Refusal("budget_exceeded:model_tokens")
                self._go_on()  # a stop that came with the last event still counts
                result = interpret(req, text=reply.text, calls=reply.calls, finish_reason=end["finish_reason"])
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
            except Exception as error:
                refusal = _named(error)
                # A watchdog stop surfaces as a broken stream; report the cause, not the symptom.
                reason = self._interrupt or refusal.reason
                outcome = f"refused:{reason}"
                unload = unload or _state_unknown(reason)
                raise Refusal(reason) from error
        finally:
            finished.set()
            if sent is not None and usage is None:
                # It reached the runtime but did not finish, also when the caller closed it: charge the worst case.
                self.budget.charge(reserved, self.clock_us() - sent)
            try:
                self._record(
                    raw if req is None else req,
                    req is not None,
                    outcome,
                    usage,
                    self.clock_us() - started,
                    response["result"] if response else None,
                    data_class,
                    request_id=request_id,
                    stream=None if reply is None or sent is None else self._seen(reply, sent),
                )
            finally:
                try:
                    if unload:
                        self._drop()
                finally:
                    self._release()
        yield {"response": response}

    def _seen(self, reply: Reply, sent: int) -> Record:
        """What arrived, counted here. It holds for a reply that was refused too, for which there is no usage."""
        return {
            "events": reply.events,
            "bytes": reply.bytes,
            "first_token_us": None if reply.first_token_us is None else reply.first_token_us - sent,
            "first_text_us": None if reply.first_text_us is None else reply.first_text_us - sent,
            "stop_us": None if self._stopped_us is None else max(0, self.clock_us() - self._stopped_us),
        }

    def count(self, raw: Record, *, data_class: str | None = None, request_id: str | None = None) -> int:
        """Exact prompt size of a request, with the runtime's own template and tokenizer. It generates nothing."""
        req = validate_request(raw)
        size: int = self._short("chat", "count", data_class, 0, lambda t: self._count(req, t), request_id)
        return size

    def _count(self, req: Record, timeout: float) -> int:
        return need_int(self.backend.count_prompt(req, offered_tools(req), timeout), "prompt_token_count", 1)

    def embed(self, texts: Sequence[str], *, data_class: str | None = None) -> list[list[int]]:
        """Vectors as integers scaled by 10^6, one per text."""
        size = self._batch_size(texts, lambda sizes: max(sizes))
        vectors: list[list[int]] = self._short(
            "embedding", "embedding", data_class, size, lambda timeout: self.backend.embed(texts, timeout)
        )
        return vectors

    def rerank(self, query: str, documents: Sequence[str], *, data_class: str | None = None) -> list[int]:
        """Relevance scores as integers scaled by 10^6, in document order."""
        size = self._batch_size([query, *documents], lambda sizes: sizes[0] + max(sizes[1:], default=0))
        scores: list[int] = self._short(
            "reranking", "reranking", data_class, size, lambda timeout: self.backend.rerank(query, documents, timeout)
        )
        return scores

    def _batch_size(self, texts: Sequence[str], widest: Callable[[list[int]], int]) -> int | Refusal:
        """Bytes to charge. A token covers at least one byte, so bytes bound tokens without a tokenizer round trip."""
        if not texts or not all(isinstance(t, str) and t for t in texts):
            return Refusal("batch_malformed")
        sizes = [len(t.encode("utf-8", "surrogatepass")) for t in texts]
        return Refusal("context_exceeded") if widest(sizes) > self.profile["limits"]["context_tokens"] else sum(sizes)

    def _short(
        self,
        task: str,
        label: str,
        data_class: str | None,
        size: int | Refusal,
        call: Callable[[float], Any],
        request_id: str | None = None,
    ) -> Any:
        """One call that returns no generated text, under the same checks, watchdog, budget and receipt."""
        self._acquire(request_id)
        outcome, unload = "refused:internal", False
        started, finished = self.clock_us(), threading.Event()
        try:
            if self.entry["task"] != task:
                raise Refusal(f"model_is_not_for_{task}")
            if not self.loaded:
                raise Refusal("model_not_loaded")
            self._admit()
            self._permit(data_class)
            self._pressure()
            if isinstance(size, Refusal):
                raise size
            timeout_ms = self.profile["limits"]["request_timeout_ms"]
            self.budget.reserve(size, timeout_ms * 1000)
            deadline = time.monotonic() + timeout_ms / 1000
            threading.Thread(target=self._watch, args=(finished, deadline), daemon=True).start()
            self._go_on()
            try:
                result = call(timeout_ms / 1000)
            finally:
                self.budget.charge(size, self.clock_us() - started)
            self._go_on()
            self._peak()
            outcome = f"completed:{label}"
            return result
        except Exception as error:
            reason = self._interrupt or _named(error).reason
            outcome, unload = f"refused:{reason}", _state_unknown(reason)
            raise Refusal(reason) from error
        finally:
            finished.set()
            try:
                self._record(
                    None, False, outcome, None, self.clock_us() - started, None, data_class, request_id=request_id
                )
            finally:
                try:
                    if unload:
                        self._drop()
                finally:
                    self._release()

    def _record(
        self,
        req: Any,
        valid: bool,
        outcome: str,
        usage: Record | None,
        elapsed: int,
        result: Any,
        data_class: str | None = None,
        *,
        request_id: str | None = None,
        stream: Record | None = None,
    ) -> None:
        self.log.append(
            {
                "schema": RECEIPT_SCHEMA,
                "at": self.now(),
                "outcome": outcome,
                "data_class": data_class,  # None: the caller gave no label, so it counted as restricted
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
                "request_id": request_id,
                "usage": usage,
                "stream": stream,
                "elapsed_us": elapsed,
                "budget_spent": dict(self.budget.spent),
            }
        )

"""One runtime for every specialist: `gefi.model.specialist-result.v1`.

It holds no model and starts none. `choose` is a prepared `select.select`, and `connect` lends a loaded, guarded
session for one route. Both runtimes and the mock stand behind that session, so nothing here depends on which it is.

The order of the checks: the binding, its knowledge, its tools and its evaluations; then the model; then the context;
then the answer. Whatever fails ends in an abstention that names the reason. Another qualified model may be tried after
an output or runtime fault, within one allowance of tokens and time for all attempts.

Before a session sees any text, one sealed record, the authority, names everything that this attempt stands on: the
request, the specialist, the scope, the tools, the model, its runtime, the selection and the evaluations. The answer
has to come from exactly that model, and `verify` checks a result against the request and the binding it is for.

A result is a draft or a proposal. `executed` and `authoritative` are always false. `qualified` is true only when the
model was measured and no declared evaluation is open. A rehearsal skips the evaluations, says which are open, and runs
on a simulated session only, so it can never answer a real question with an unqualified model.
"""

from __future__ import annotations

import itertools
import json
import re
import threading
import time
import uuid
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import AbstractContextManager, closing, contextmanager, suppress
from decimal import Decimal
from typing import Any, Protocol

from gefi_model.adapters.inference.clearance import highest
from gefi_model.adapters.inference.context import fit_session, segment
from gefi_model.adapters.inference.context import source as fence
from gefi_model.adapters.inference.contract import request as model_request
from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, digest, need_int, need_keys, seal
from gefi_model.errors import GefiModelError
from gefi_model.routing import engine, select, specialists
from gefi_model.routing.capability import demand as estimate
from gefi_model.routing.figures import amounts, invented, states_figure

SCHEMA = "gefi.model.specialist-result.v1"
AUTHORITY_SCHEMA = "gefi.model.inference-authority.v1"
READINESS_SCHEMA = "gefi.model.specialist-readiness.v1"
NARROW = ("max_total_tokens", "max_wall_ms", "max_attempts")  # limits that a caller may make smaller, never larger
MAX_RETRIES = 2
WATCH_SECONDS = 0.05
STATES = ("completed", "proposed", "calculation", "abstained", "cancelled")
CLAIMS = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "sources"],
                "properties": {
                    "text": {"type": "string", "minLength": 1, "maxLength": 1000},
                    "sources": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 8,
                        "items": {"type": "string", "minLength": 1, "maxLength": 128},
                    },
                },
            },
        }
    },
}
BARE = re.compile(r"-?[0-9]{1,30}(?:\.[0-9]{1,30})?")
RULES = {
    "free": "",
    "quoted": " Copy figures exactly as they stand in a source that you name. An empty list means that the sources do "
    "not answer the question.",
    "none": " Write no figure and no number word. A registered calculation gives the figures.",
}


def _written(value: Any, schema: Record) -> Generator[str]:
    """What the model wrote itself in a tool's arguments. A text that the schema lists is a choice, not writing."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _written(item, schema.get("properties", {}).get(name, {}))
    elif isinstance(value, list):
        for item in value:
            yield from _written(item, schema.get("items", {}))
    elif isinstance(value, str):
        if value not in schema.get("enum", ()):
            yield value
    elif value is not None and not isinstance(value, bool):
        yield json.dumps(value)


class Session(Protocol):
    """The part of `InferenceSession` that is used here."""

    profile: Record
    backend: Any
    budget: Any

    def stream(
        self,
        raw: Record,
        *,
        max_total_tokens: int | None = None,
        data_class: str | None = None,
        request_id: str | None = None,
    ) -> Generator[Record]: ...
    def count(self, raw: Record, *, data_class: str | None = None, request_id: str | None = None) -> int: ...
    def cancel(self, request_id: str | None = None) -> None: ...


class Cancel:
    """Ends one run from any thread, whichever model it is using at that moment."""

    def __init__(self) -> None:
        self._gate, self._asked = threading.Lock(), False
        self._running: tuple[Any, str] | None = None

    def __call__(self) -> None:
        with self._gate:  # held to the end, so that this run cannot give the session back in between
            self._asked = True
            if self._running is not None:
                session, request_id = self._running
                session.cancel(request_id)

    def _use(self, running: tuple[Any, str] | None) -> None:
        with self._gate:
            self._running = running

    @property
    def asked(self) -> bool:
        return self._asked

    def check(self) -> None:
        if self._asked:
            raise Refusal("cancelled")


# What identifies a model besides its profile. The session repeats it in every answer.
IDENTITY = ("weight_digest", "template_sha256", "tokenizer_sha256")
EASIEST = {"files": 1, "changed_lines": 0, "languages": 1, "steps": 1}


def _name(error: Exception) -> str:
    """The text of an unexpected exception may quote a prompt or a path, so only its type is kept."""
    return error.reason if isinstance(error, Refusal) else f"internal_error:{type(error).__name__}"


Choose = Callable[[Record, Record, int | None], Record]  # route task, demand, latency limit -> select.select(...)
Connect = Callable[[str], AbstractContextManager[Session]]  # route_id -> a loaded session


class SpecialistRuntime:
    def __init__(
        self,
        bindings: Mapping[tuple[str, str], Record],
        *,
        choose: Choose,
        connect: Connect,
        now: Callable[[], str],
        receipts: Callable[[str, str], Mapping[str, Record]] = lambda *_: {},
        rehearsal: bool = False,
        clock_us: Callable[[], int] = lambda: time.monotonic_ns() // 1000,
        retries: int = 0,
        new_name: Callable[[], str] | None = None,
    ) -> None:
        """`retries` is how often one route may be asked again after its runtime broke. Every attempt counts against
        the limits of the specialist, and `connect` has to lend a session that is loaded again. `new_name` names each
        attempt for its session. No name may come twice, or a stop could reach the request of someone else. So names are
        random, except in a rehearsal, which counts them so that it gives the same record every time."""
        count = itertools.count(1)
        self.new_name = new_name or ((lambda: f"rehearsal-{next(count)}") if rehearsal else (lambda: uuid.uuid4().hex))
        self.retries = need_int(retries, "retries", 0, MAX_RETRIES)
        self.bindings, self.choose, self.connect, self.now = bindings, choose, connect, now
        self.receipts, self.rehearsal, self.clock_us = receipts, rehearsal, clock_us

    def run(self, asked: Record, *, cancel: Cancel | None = None, within: Mapping[str, int] | None = None) -> Record:
        """`within` narrows the limits of the specialist for this request, for a caller with an allowance of its own."""
        specialists.validate_request(asked)
        binding = self.bindings.get((asked["specialist_id"], asked["version"]))
        if binding is None:
            raise Refusal("specialist_unknown")
        now = self.now()
        tools, reasons = specialists.granted_tools(binding, asked)
        receipts = self._receipts(asked)
        waiting = specialists.open_evaluations(binding, receipts, now)
        reasons += specialists.knowledge_problems(binding, asked, now)
        if binding["status"] != "rehearsal":
            reasons.append("specialist_withdrawn")
        if not self.rehearsal:
            reasons += waiting
        limits = dict(binding["limits"])
        for name, value in need_keys(dict(within or {}), "within", (), NARROW).items():
            limits[name] = min(limits[name], need_int(value, name, 1))
        run = _Run(self, asked, binding, tools, waiting, receipts, cancel or Cancel(), limits)
        return run.result("abstained", sorted(reasons)) if reasons else run.go()

    def _receipts(self, asked: Record) -> Mapping[str, Record]:
        return self._ask_receipts(asked["specialist_id"], asked["version"])

    def _ask_receipts(self, name: str, version: str) -> Mapping[str, Record]:
        try:
            return self.receipts(name, version)
        except GefiModelError:
            return {}  # a store that does not answer has not confirmed anything

    def readiness(self, *, project: str, data_class: str | None = None, connect: bool = False) -> Record:
        """What each specialist still needs before it can answer the easiest task of its kind here and now.

        `connect` also opens a session of the first route that qualifies, to see that it loads and is the approved one.
        No text reaches a model. A host that is ready in this record may still refuse a harder or longer task."""
        rows = {}
        for (name, version), binding in sorted(self.bindings.items()):
            now = self.now()
            waiting = specialists.open_evaluations(binding, self._ask_receipts(name, version), now)
            asked = specialists.request(
                binding, "-", request_id="readiness", project=project, data_class=data_class, facts=EASIEST
            )
            if binding["skill"] == "code-review":
                asked["author_weights"] = "0" * 64
            run = _Run(self, asked, binding, [], waiting, {}, Cancel(), binding["limits"])
            reasons = ["specialist_withdrawn"] if binding["status"] != "rehearsal" else []
            rows[f"{name}@{version}"] = {
                "area": binding["area"],
                "binding_digest": specialists.binding_digest(binding),
                "knowledge": sorted(kind for kind, spec in binding["knowledge"].items() if spec["required"]),
                "tools": sorted(tool for tool, needed in binding["tools"].items() if needed == "required"),
                "open_evaluations": waiting,
                **run.probe(reasons, connect),
            }
        return seal(
            {
                "schema": READINESS_SCHEMA,
                "at": self.now(),
                "rehearsal": self.rehearsal,
                "connected": connect,
                "specialists": rows,
                "ready": sorted(name for name, row in rows.items() if row["state"] == "ready"),
            }
        )


class _Run:
    """The state of one request. A new one is made for every request, so nothing is carried from one to the next."""

    def __init__(
        self,
        runtime: SpecialistRuntime,
        asked: Record,
        binding: Record,
        tools: list[Record],
        waiting: list[str],
        receipts: Mapping[str, Record],
        cancel: Cancel,
        limits: Record,
    ) -> None:
        self.runtime, self.asked, self.binding, self.tools = runtime, asked, binding, tools
        self.waiting, self.receipts, self.cancel, self.limits = waiting, receipts, cancel, limits
        self.started = runtime.clock_us()
        self.tokens = self.calls = 0
        self.peak: int | None = None
        self.authority: Record | None = None
        self.request_id: str | None = None
        self.timing: Record = {}
        self.plan: Record | None = None
        self.selection: Record | None = None
        self.attempts: list[Record] = []
        self.segments = self._segments()

    def _segments(self) -> list[Record]:
        binding, asked = self.binding, self.asked
        rules = (
            f"{binding['instruction']}{RULES[binding['figures']]} You propose and never act. If something that you "
            "need is missing, say so instead of guessing."
        )
        parts = [segment("instruction", [{"role": "system", "content": rules}], data_class="public")]
        parts += [
            fence(item["source_id"], item["text"], data_class=item["data_class"], priority=item["priority"])
            for item in sorted(asked["sources"], key=lambda s: s["source_id"])
        ]
        task = [{"role": "user", "content": asked["text"]}]
        return [*parts, segment("task", task, data_class=asked["data_class"])]

    def _wanted(self) -> tuple[Record, Record]:
        asked, limits = self.asked, self.limits
        needed = [item for item in self.segments if item["priority"] is None]
        size = sum(len(m["content"].encode("utf-8", "surrogatepass")) for item in needed for m in item["messages"])
        size += len(json.dumps(self.tools).encode())
        job = engine.task(
            task_id=asked["request_id"],
            skill=self.binding["skill"],
            # Optional sources count too: whether they fit is only known later, and by then they were shown.
            data_class=highest(item["data_class"] for item in self.segments),
            # An estimate on the safe side for ordinary text. `fit_session` counts exactly before anything is sent.
            prompt_tokens=max(1, size // 2),
            output_tokens=limits["max_output_tokens"],
            tools=[tool["name"] for tool in self.tools],
            author_weights=asked["author_weights"],
        )
        wanted = estimate(
            self.binding["skill"],
            {"context_tokens": job["prompt_tokens"], **asked["facts"]},
            numeric_result=asked["numeric_result"],
            structured=self.binding["output"] == "claims",
        )
        return job, wanted

    def _choose(self, _: Any = None) -> Record:
        """The selection for exactly this task. One that was made for another task, or altered, selects nothing."""
        job, wanted = self._wanted()
        found = check_seal(self.runtime.choose(job, wanted, self.limits["latency_p95_us"]), select.SCHEMA)
        if (found["task_digest"], found["demand_digest"]) != (digest(engine.TASK_SCHEMA, job), wanted["digest"]):
            raise Refusal("selection_of_other_task")
        self.selection = found
        return found

    def go(self) -> Record:
        try:
            done = select.run(self._choose, lambda: ({}, {}, ""), self._attempt)
        except Exception as error:  # noqa: BLE001 - only the host's own selection can still raise here
            return self.result("abstained", [_name(error)])
        receipt, answer = done["receipt"], done["result"]
        if answer is not None:
            why = ["model_abstained"] if answer["state"] == "abstained" else []
            return self.result(answer["state"], why, answer["output"])
        if self.selection is not None and self.selection["status"] == "calculation":
            return self.result("calculation", [], {"kind": "calculation", "operation": self.selection["calculation"]})
        if self.attempts and self.attempts[-1]["outcome"] == "cancelled":
            return self.result("cancelled", ["cancelled"])
        return self.result("abstained", receipt["abstention"])

    def probe(self, reasons: list[str], connect: bool) -> Record:
        """One row of the readiness record."""
        routes: list[str] = []
        load_us = None
        try:
            found = self._choose()
            routes = list(found["routes"])
            reasons = reasons + found["abstention"]
            if routes and not self.waiting and not self.runtime.rehearsal:
                receipts = self.runtime._receipts(self.asked)
                if not any(specialists.evaluated(self.binding, receipts, p) for p in self._profiles(routes[0])):
                    reasons = [*reasons, "profile_not_evaluated_with_specialist"]
            if connect and routes and not reasons:
                started = self.runtime.clock_us()
                with self.runtime.connect(routes[0]) as session:
                    load_us = self.runtime.clock_us() - started
                    self._authorize(routes[0], session)
        except Exception as error:  # noqa: BLE001 - every failure is a reason why it is not ready
            reasons = [*reasons, _name(error)]
        state = (
            "blocked" if reasons or not routes else "rehearsal" if self.waiting or self.runtime.rehearsal else "ready"
        )
        return {"state": state, "reasons": sorted(set(reasons)), "routes": routes, "connect_us": load_us}

    def _late(self) -> bool:
        return self.runtime.clock_us() - self.started >= int(self.limits["max_wall_ms"]) * 1000

    def _go_on(self) -> None:
        self.cancel.check()
        if self._late():
            raise Refusal("budget_exceeded:wall_ms")

    @contextmanager
    def _watched(self, session: Session, request_id: str) -> Iterator[None]:
        """End the request of a runtime that says nothing. The stop is repeated until the request ends, because the
        first one may come at a moment when the session has nothing open that it could stop."""
        done = threading.Event()

        def watch() -> None:
            while not done.wait(WATCH_SECONDS):
                if self.cancel.asked or self._late():
                    with suppress(Exception):
                        session.cancel(request_id)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        self.cancel._use((session, request_id))
        try:
            yield
        finally:
            self.cancel._use(None)
            done.set()
            watcher.join()  # so that no stop can reach the next user of this session

    def _attempt(self, route_id: str) -> Record:
        """One route, asked again only after a fault of its runtime and only while it still qualifies."""
        for left in reversed(range(self.runtime.retries + 1)):
            try:
                return self._once(route_id)
            except Refusal as refusal:
                if not left or not classify(refusal.reason).retry:
                    raise
                if route_id not in select.eligible(self._choose()):
                    raise
        raise AssertionError  # pragma: no cover - the last round returns or raises

    def _once(self, route_id: str) -> Record:
        """One attempt and its line in the accounts, whatever way it ends."""
        started, tokens, outcome = self.runtime.clock_us(), self.tokens, "completed"
        self.authority, self.timing, self.request_id = None, {}, None
        try:
            return self._connected(route_id)
        except Exception as error:
            outcome = _name(error)
            if classify(outcome).kind in ("stopped", "runtime"):  # the symptom of a stop is a broken stream
                if self.cancel.asked:
                    outcome = "cancelled"
                elif self._late():
                    outcome = "budget_exceeded:wall_ms"
            raise Refusal(outcome) from error
        finally:
            self.attempts.append(
                {
                    "route_id": route_id,
                    "outcome": outcome,
                    "kind": None if outcome == "completed" else classify(outcome).kind,
                    "authority_digest": self.authority and self.authority["digest"],
                    # The name of this attempt in the receipts of the session. None: the session was never asked.
                    "session_request_id": self.request_id,
                    "model_tokens": self.tokens - tokens,
                    "wall_us": self.runtime.clock_us() - started,
                    **{name: self.timing.get(name) for name in ("connect_us", "first_token_us", "peak_memory_bytes")},
                }
            )

    def _connected(self, route_id: str) -> Record:
        self._go_on()
        left = int(self.limits["max_total_tokens"]) - self.tokens
        if self.calls >= self.limits["max_attempts"] or left <= 0:
            raise Refusal(f"budget_exceeded:{'model_tokens' if left <= 0 else 'attempts'}")
        self.calls += 1  # before it starts, so that a failure counts too
        started = self.runtime.clock_us()
        with self.runtime.connect(route_id) as session:
            self.timing["connect_us"] = self.runtime.clock_us() - started
            self.authority = self._authorize(route_id, session)
            self._go_on()  # loading takes time, and nobody could stop it
            before = session.budget.spent["tokens"]
            try:
                # New for every attempt, so that a stop of this one can never reach another user of the session.
                self.request_id = name = self.runtime.new_name()
                with self._watched(session, name):
                    answer = self._ask(session, left, name)
                self._standing(session)  # an answer takes minutes, and what was withdrawn meanwhile counts
                return answer
            finally:
                self.tokens += session.budget.spent["tokens"] - before

    def _standing(self, session: Session) -> None:
        """Whether the specialist and its evaluations still hold now, or a refusal."""
        runtime, binding = self.runtime, self.binding
        current = runtime.bindings.get((binding["specialist_id"], binding["version"]))
        if current is None or specialists.binding_digest(current) != specialists.binding_digest(binding):
            raise Refusal("specialist_changed")
        if not runtime.rehearsal:
            self.receipts = runtime._receipts(self.asked)
            self.waiting = specialists.open_evaluations(binding, self.receipts, runtime.now())
            if self.waiting:
                raise Refusal(self.waiting[0])
            if not specialists.evaluated(binding, self.receipts, session.profile["digest"]):
                raise Refusal("profile_not_evaluated_with_specialist")

    def _authorize(self, route_id: str, session: Session) -> Record:
        """The record of what this attempt may use, or a refusal. Whatever can be withdrawn is read again."""
        runtime, asked, binding, profile = self.runtime, self.asked, self.binding, session.profile
        measured = session.backend.measurement
        if runtime.rehearsal and measured != "simulated":
            raise Refusal("clearance_rehearsal_needs_simulated_session")
        if self.selection is None or profile["digest"] not in self._profiles(route_id):
            raise Refusal("profile_of_other_route")
        self._standing(session)
        names = [] if runtime.rehearsal else binding["evaluations"]
        return seal(
            {
                "schema": AUTHORITY_SCHEMA,
                "at": runtime.now(),
                "request_digest": digest(specialists.REQUEST_SCHEMA, asked),
                "specialist": self._specialist(),
                "scope": {
                    "project": asked["project"],
                    "data_class": highest(item["data_class"] for item in self.segments),
                },
                "permissions": {
                    "tools": sorted(tool["name"] for tool in self.tools),
                    "tools_digest": digest("gefi.model.tool-definitions.v1", self.tools),
                    "execute": False,
                    "state_figures": binding["figures"],
                },
                "model": {
                    "route_id": route_id,
                    "profile_digest": profile["digest"],
                    "measurement": measured,
                    **{name: profile[name] for name in IDENTITY},
                },
                "runtime": {
                    **{name: profile["runtime"][name] for name in ("kind", "version", "artifact_sha256")},
                    "limits": profile["limits"],
                },
                "limits": self.limits,
                "selection_digest": self.selection["digest"],
                "evaluation_digests": [self.receipts[name]["receipt_digest"] for name in names],
                "rehearsal": runtime.rehearsal,
            }
        )

    def _specialist(self) -> Record:
        return {
            "id": self.binding["specialist_id"],
            "version": self.binding["version"],
            "area": self.binding["area"],
            "binding_digest": specialists.binding_digest(self.binding),
        }

    def _profiles(self, route_id: str) -> set[Any]:
        """A selection that names the profile of its route binds the session to it."""
        found = [item for item in (self.selection or {}).get("considered", []) if item["route_id"] == route_id]
        return {item["profile_digest"] for item in found}

    def _ask(self, session: Session, left: int, request_id: str) -> Record:
        binding = self.binding
        claims = binding["output"] == "claims"
        empty = model_request(
            [{"role": "user", "content": "-"}],
            max_output_tokens=self.limits["max_output_tokens"],
            tools=self.tools,
            response_schema=CLAIMS if claims else None,
            seed=self.asked["seed"],
        )
        body, self.plan = fit_session(session, empty, self.segments, max_total_tokens=left, request_id=request_id)
        if missing := specialists.left_out(binding, self.asked, self.plan["kept"]):
            raise Refusal(f"context_lacks_knowledge:{missing[0]}")
        self._go_on()
        response: Record | None = None
        options: Record = {"max_total_tokens": left, "data_class": self.plan["data_class"], "request_id": request_id}
        with closing(session.stream(body, **options)) as events:
            for event in events:  # provisional text is dropped here; only the one validated response is used
                self._go_on()
                if response is not None:
                    raise Refusal("transport_event_after_end")
                response = event.get("response")
        if response is None:
            raise Refusal("transport_interrupted")
        self._same_model(response)
        for name in ("first_token_us", "peak_memory_bytes"):
            self.timing[name] = response["usage"][name]
        self.peak = max(filter(None, (self.peak, response["usage"]["peak_memory_bytes"])), default=None)
        return self._judge(response["result"])

    def _same_model(self, response: Record) -> None:
        """The answer names the model that gave it. It has to be the one that was authorized for this request."""
        model = (self.authority or {})["model"]
        said = {
            "profile_digest": response["profile_digest"],
            "measurement": response["measurement"],
            **{name: response["digests"][name] for name in IDENTITY},
        }
        if any(model[name] != value for name, value in said.items()):
            raise Refusal("profile_of_other_answer")

    def _shown(self) -> dict[str, str]:
        kept = set((self.plan or {})["kept"])
        return {item["source_id"]: item["text"] for item in self.asked["sources"] if item["source_id"] in kept}

    def _check_arguments(self, proposal: Record) -> None:
        """A financial specialist passes on only figures that a source or the person gave.

        An argument is a bare number, so it is compared by its value: 500 stands for `$500`. Whether the currency is
        right is for the engine that gets the proposal; it states its unit."""
        schema = next(tool["parameters"] for tool in self.tools if tool["name"] == proposal["tool"])
        known = [self.asked["text"], *self._shown().values()]
        values = set().union(*map(amounts, known))
        for text in _written(proposal["arguments"], schema):
            if BARE.fullmatch(text) and Decimal(text) in values:
                continue
            if invented(text, known):
                raise Refusal("tool_argument_figure_not_given")

    def _judge(self, result: Record) -> Record:
        """What the specialist's own rules say about an answer that already has the right form."""
        kind, figures = result["kind"], self.binding["figures"]
        if kind == "abstention":
            if figures != "free" and states_figure(result["reason"]):
                result = {**result, "reason": "withheld_because_it_states_a_figure"}
            return {"state": "abstained", "output": result}
        if kind == "tool_proposal":
            if figures != "free":
                self._check_arguments(result)
            return {"state": "proposed", "output": result}
        if self.binding["output"] == "tool":
            raise Refusal("tool_call_missing")
        if kind == "structured":
            found = result["value"]["claims"]
            if not found:
                return {"state": "abstained", "output": {"kind": "abstention", "reason": "no_supported_claim"}}
            texts = self._shown()
            for claim in found:
                if set(claim["sources"]) - set(texts):  # one that was dropped cannot be cited either
                    raise Refusal("value_source_unknown")
                if invented(claim["text"], (texts[name] for name in claim["sources"])):
                    raise Refusal("value_figure_not_in_source")
            return {"state": "completed", "output": {"kind": "claims", "claims": found, "checked": "quotes_only"}}
        if result["truncated"]:
            raise Refusal("response_truncated")
        if figures == "none" and states_figure(result["text"]):
            raise Refusal("value_figure_stated_by_model")
        return {"state": "completed", "output": {"kind": "text", "text": result["text"]}}

    def result(self, state: str, reasons: list[str], output: Record | None = None) -> Record:
        authority = self.authority if state in ("completed", "proposed") else None
        model = authority["model"] if authority else None
        measured = self.authority is not None and self.authority["model"]["measurement"] == "measured"
        return seal(
            {
                "schema": SCHEMA,
                "at": self.runtime.now(),
                "request_digest": digest(specialists.REQUEST_SCHEMA, self.asked),
                "specialist": self._specialist(),
                "state": state,
                "reasons": reasons,
                "output": output,
                "model": model
                and {name: model[name] for name in ("route_id", "profile_digest", "weight_digest", "measurement")},
                "authority": authority,
                "attempts": self.attempts,
                "selection_digest": self.selection and self.selection["digest"],
                "context": self.plan
                and {name: self.plan[name] for name in ("digest", "kept", "dropped", "complete", "data_class")},
                "usage": {
                    "model_tokens": self.tokens,
                    "wall_us": self.runtime.clock_us() - self.started,
                    "peak_memory_bytes": self.peak,
                    "calls": self.calls,
                    "cost_microusd": None,
                },
                "open_evaluations": self.waiting,
                "integration": "integrated" if measured else "mock",
                "qualified": measured and not self.waiting and state in ("completed", "proposed"),
                "executed": False,
                "authoritative": False,
            }
        )


def verify(result: Any, asked: Record, binding: Record) -> Record:
    """Check a result before it is used: that it is whole, answers this request, comes from this specialist, and
    claims no more than its own record supports. It needs no session and no store, so any caller can do it."""
    check_seal(result, SCHEMA)
    if result["request_digest"] != digest(specialists.REQUEST_SCHEMA, asked):
        raise Refusal("result_of_other_request")
    if (result["specialist"]["id"], result["specialist"]["binding_digest"]) != (
        binding["specialist_id"],
        specialists.binding_digest(binding),
    ):
        raise Refusal("result_of_other_specialist")
    if result["state"] not in STATES or result["executed"] is not False or result["authoritative"] is not False:
        raise Refusal("result_claims_authority")
    attempts, answered = result["attempts"], result["state"] in ("completed", "proposed")
    if sum(item["model_tokens"] for item in attempts) != result["usage"]["model_tokens"]:
        raise Refusal("result_accounts_differ")
    if not answered:
        if result["authority"] is not None or result["model"] is not None or result["qualified"]:
            raise Refusal("result_claims_authority")
        return dict(result)
    authority = check_seal(result["authority"], AUTHORITY_SCHEMA)
    tools, _ = specialists.granted_tools(binding, asked)
    permissions = authority["permissions"]
    if (
        authority["request_digest"] != result["request_digest"]
        or authority["specialist"] != result["specialist"]
        or authority["scope"]["project"] != asked["project"]
        or authority["selection_digest"] != result["selection_digest"]
        or any(authority["model"][name] != value for name, value in result["model"].items())
        or permissions["tools"] != sorted(tool["name"] for tool in tools)
        or permissions["tools_digest"] != digest("gefi.model.tool-definitions.v1", tools)
        or permissions["execute"] is not False
        or not attempts
        or (attempts[-1]["outcome"], attempts[-1]["authority_digest"]) != ("completed", authority["digest"])
    ):
        raise Refusal("result_authority_mismatch")
    if result["state"] == "proposed" and result["output"]["tool"] not in permissions["tools"]:
        raise Refusal("result_tool_not_granted")
    measured = authority["model"]["measurement"] == "measured"
    qualified = measured and not authority["rehearsal"] and not result["open_evaluations"]
    if (result["integration"], result["qualified"]) != ("integrated" if measured else "mock", qualified):
        raise Refusal("result_claims_qualification")
    return dict(result)

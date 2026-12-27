"""One runtime for every specialist: `gefi.model.specialist-result.v1`.

It holds no model and starts none. `choose` is a prepared `select.select`, and `connect` lends a loaded, guarded
session for one route. Both runtimes and the mock stand behind that session, so nothing here depends on which it is.

The order of the checks: the binding, its knowledge, its tools and its evaluations; then the model; then the context;
then the answer. Whatever fails ends in an abstention that names the reason. Another qualified model may be tried after
an output or runtime fault, within one allowance of tokens and time for all attempts.

A result is a draft or a proposal. `executed` and `authoritative` are always false. `qualified` is true only when the
model was measured and no declared evaluation is open. A rehearsal skips the evaluations, says which are open, and runs
on a simulated session only, so it can never answer a real question with an unqualified model.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, closing
from decimal import Decimal
from typing import Any, Protocol

from gefi_model.adapters.inference.clearance import highest
from gefi_model.adapters.inference.context import fit_session, segment
from gefi_model.adapters.inference.context import source as fence
from gefi_model.adapters.inference.contract import request as model_request
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, seal
from gefi_model.errors import GefiModelError
from gefi_model.routing import engine, select, specialists
from gefi_model.routing.capability import demand as estimate
from gefi_model.routing.figures import amounts, invented, states_figure

SCHEMA = "gefi.model.specialist-result.v1"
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
        self, raw: Record, *, max_total_tokens: int | None = None, data_class: str | None = None
    ) -> Generator[Record]: ...
    def count(self, raw: Record, *, data_class: str | None = None) -> int: ...
    def cancel(self) -> None: ...


class Cancel:
    """Ends one run from any thread, whichever model it is using at that moment."""

    def __init__(self) -> None:
        self._gate, self._asked, self._session = threading.Lock(), False, None

    def __call__(self) -> None:
        with self._gate:
            self._asked = True
            session: Any = self._session
        if session is not None:
            session.cancel()

    def _use(self, session: Any) -> None:
        with self._gate:
            self._session = session

    def check(self) -> None:
        if self._asked:
            raise Refusal("cancelled")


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
    ) -> None:
        self.bindings, self.choose, self.connect, self.now = bindings, choose, connect, now
        self.receipts, self.rehearsal, self.clock_us = receipts, rehearsal, clock_us

    def run(self, asked: Record, *, cancel: Cancel | None = None) -> Record:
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
        run = _Run(self, asked, binding, tools, waiting, receipts, cancel or Cancel())
        return run.result("abstained", sorted(reasons)) if reasons else run.go()

    def _receipts(self, asked: Record) -> Mapping[str, Record]:
        try:
            return self.receipts(asked["specialist_id"], asked["version"])
        except GefiModelError:
            return {}  # a store that does not answer has not confirmed anything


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
    ) -> None:
        self.runtime, self.asked, self.binding, self.tools = runtime, asked, binding, tools
        self.waiting, self.receipts, self.cancel, self.limits = waiting, receipts, cancel, binding["limits"]
        self.started = runtime.clock_us()
        self.tokens = self.calls = 0
        self.peak: int | None = None
        self.model: Record | None = None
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

    def go(self) -> Record:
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
        facts = {"context_tokens": job["prompt_tokens"], **asked["facts"]}
        wanted = estimate(
            self.binding["skill"],
            facts,
            numeric_result=asked["numeric_result"],
            structured=self.binding["output"] == "claims",
        )

        def choose(_: Any) -> Record:
            self.selection = self.runtime.choose(job, wanted, limits["latency_p95_us"])
            return self.selection

        done = select.run(choose, lambda: ({}, {}, ""), self._attempt)
        receipt, answer = done["receipt"], done["result"]
        self.attempts = receipt["attempts"]
        if answer is not None:
            why = ["model_abstained"] if answer["state"] == "abstained" else []
            return self.result(answer["state"], why, answer["output"])
        if self.selection is not None and self.selection["status"] == "calculation":
            return self.result("calculation", [], {"kind": "calculation", "operation": self.selection["calculation"]})
        if self.attempts and self.attempts[-1]["outcome"] == "cancelled":
            return self.result("cancelled", ["cancelled"])
        return self.result("abstained", receipt["abstention"])

    def _go_on(self) -> None:
        self.cancel.check()
        if self.runtime.clock_us() - self.started >= self.limits["max_wall_ms"] * 1000:
            raise Refusal("budget_exceeded:wall_ms")

    def _attempt(self, route_id: str) -> Record:
        self._go_on()
        left = int(self.limits["max_total_tokens"]) - self.tokens
        if self.calls >= self.limits["max_attempts"] or left <= 0:
            raise Refusal(f"budget_exceeded:{'model_tokens' if left <= 0 else 'attempts'}")
        self.calls += 1  # before it starts, so that a failure counts too
        with self.runtime.connect(route_id) as session:
            measured = session.backend.measurement
            if self.runtime.rehearsal and measured != "simulated":
                raise Refusal("clearance_rehearsal_needs_simulated_session")
            if self.selection is None or session.profile["digest"] not in self._profiles(route_id):
                raise Refusal("profile_of_other_route")
            if not self.runtime.rehearsal and not specialists.evaluated(
                self.binding, self.receipts, session.profile["digest"]
            ):
                raise Refusal("profile_not_evaluated_with_specialist")
            self.model = {
                "route_id": route_id,
                "profile_digest": session.profile["digest"],
                "weight_digest": session.profile["weight_digest"],
                "measurement": measured,
            }
            before = session.budget.spent["tokens"]
            self.cancel._use(session)
            try:
                return self._ask(session, left)
            finally:
                self.cancel._use(None)
                self.tokens += session.budget.spent["tokens"] - before

    def _profiles(self, route_id: str) -> set[Any]:
        """A selection that names the profile of its route binds the session to it."""
        found = [item for item in (self.selection or {}).get("considered", []) if item["route_id"] == route_id]
        return {item["profile_digest"] for item in found}

    def _ask(self, session: Session, left: int) -> Record:
        binding = self.binding
        claims = binding["output"] == "claims"
        empty = model_request(
            [{"role": "user", "content": "-"}],
            max_output_tokens=self.limits["max_output_tokens"],
            tools=self.tools,
            response_schema=CLAIMS if claims else None,
            seed=self.asked["seed"],
        )
        body, self.plan = fit_session(session, empty, self.segments, max_total_tokens=left)
        if missing := specialists.left_out(binding, self.asked, self.plan["kept"]):
            raise Refusal(f"context_lacks_knowledge:{missing[0]}")
        response: Record | None = None
        with closing(session.stream(body, max_total_tokens=left, data_class=self.plan["data_class"])) as events:
            for event in events:
                self._go_on()
                response = event.get("response", response)
        if response is None:
            raise Refusal("transport_interrupted")
        self.peak = max(filter(None, (self.peak, response["usage"]["peak_memory_bytes"])), default=None)
        return self._judge(response["result"])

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
        measured = self.model is not None and self.model["measurement"] == "measured"
        return seal(
            {
                "schema": SCHEMA,
                "at": self.runtime.now(),
                "request_digest": digest(specialists.REQUEST_SCHEMA, self.asked),
                "specialist": {
                    "id": self.binding["specialist_id"],
                    "version": self.binding["version"],
                    "area": self.binding["area"],
                    "binding_digest": specialists.binding_digest(self.binding),
                },
                "state": state,
                "reasons": reasons,
                "output": output,
                "model": self.model if state in ("completed", "proposed") else None,
                "attempts": self.attempts,
                "selection_digest": self.selection and self.selection["digest"],
                "context": self.plan
                and {name: self.plan[name] for name in ("digest", "kept", "dropped", "complete", "data_class")},
                "usage": {
                    "model_tokens": self.tokens,
                    "wall_us": self.runtime.clock_us() - self.started,
                    "peak_memory_bytes": self.peak,
                    "cost_microusd": None,
                },
                "open_evaluations": self.waiting,
                "integration": "integrated" if measured else "mock",
                "qualified": measured and not self.waiting and state in ("completed", "proposed"),
                "executed": False,
                "authoritative": False,
            }
        )

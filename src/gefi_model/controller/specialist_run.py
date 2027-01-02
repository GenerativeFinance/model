"""One supervised, read-only question to a financial specialist, from its task to an answer that a person can check.

The deterministic engine gives every amount. A model only explains, and its explanation is shown only when an
independent check accepted it. Otherwise the engine's answer stands alone.

What the run keeps to:

- An operator authorizes each start, once and for a limited time. Going on after an interruption is a start too.
- Identity, rights, clearance, budget and the authorization are looked up again right before the engine is called, right
  before the model is called and right before anything is handed over. Nothing that was true earlier counts.
- A call is written down before it is made. If its answer was not written down as well, nobody knows whether it took
  place, so the run ends there and never calls twice.
- The record holds digests, codes and counts. The question, the amounts and the texts stay in the private store.

The store finds rows that were damaged or edited by accident. It is no protection against the user who owns the file.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Protocol, Self

from pydantic import Field, model_validator

from gefi_model import private
from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model, inconsistent
from gefi_model.controller.trace import NamedDigest, Reason, Scope
from gefi_model.errors import GefiModelError

Json = dict[str, Any]
Step = Literal["identity", "rights", "selection", "calculation", "inference", "explanation", "delivery"]
STEPS: tuple[Step, ...] = (
    "identity", "rights", "selection", "calculation", "inference", "explanation", "delivery",
)  # fmt: skip
CALLS: Mapping[str, str] = {"calculation": "engine_calls", "inference": "model_calls"}
Count = Annotated[int, Field(ge=0, le=10_000_000)]
Names = Annotated[tuple[NamedDigest, ...], Field(max_length=32)]
MAX_GRANT_SECONDS = 86_400


class RunBudget(Model):
    """Ceilings of the whole run, over all its starts."""

    engine_calls: Annotated[int, Field(ge=0, le=8)]
    model_calls: Annotated[int, Field(ge=0, le=8)]
    model_tokens: Annotated[int, Field(ge=0, le=200_000)]
    output_bytes: Annotated[int, Field(ge=1, le=1_048_576)]
    wall_ms: Annotated[int, Field(ge=1, le=3_600_000)]


class SpecialistTask(Contract):
    """What an operator is asked to authorize. It holds the question, so it is private."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-task.v1"
    contract: Literal["gefi.model.specialist-task.v1"] = "gefi.model.specialist-task.v1"

    run_key: Identifier = Field(description="Names this run. The same key with another task is refused.")
    scope: Scope
    product_sha: GitSha = Field(description="The product commit whose register entry the task rests on.")
    question: Annotated[str, Field(min_length=1, max_length=2_000)]
    entity: Identifier
    period: Identifier
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    specialist: Identifier
    pins: Names = Field(description="Digests of profile, engine, policy and model that the operator has seen.")
    evidence: Names = Field(default=(), description="Opaque references. The texts are not part of the task.")
    budget: RunBudget

    @model_validator(mode="after")
    def _names_once(self) -> Self:
        if {pin.name for pin in self.pins} != {"profile", "engine", "policy", "model"} or len(self.pins) != 4:
            raise inconsistent("the pins are profile, engine, policy and model, each once")
        if len({item.name for item in self.evidence}) != len(self.evidence):
            raise inconsistent("each piece of evidence is named once")
        return self

    def pin(self, name: str) -> str:
        return next(pin.digest for pin in self.pins if pin.name == name)


class RunStep(Model):
    step: Step
    state: Literal["held", "open", "refused", "not_reached"]
    evidence: Names = ()
    refused: Annotated[tuple[Reason, ...], Field(max_length=64)] = ()
    unavailable: Annotated[tuple[Reason, ...], Field(max_length=64)] = ()
    integration: Integration | None = None

    @model_validator(mode="after")
    def _says_why(self) -> Self:
        if (self.state == "refused") != bool(self.refused) or (self.state == "open") != bool(self.unavailable):
            raise inconsistent("a refused step and an open step each say why, and no other does")
        if self.state == "not_reached" and (self.evidence or self.integration):
            raise inconsistent("a step that was not reached did nothing")
        return self


class Consumed(Model):
    engine_calls: Count = 0
    model_calls: Count = 0
    model_tokens: Count = 0
    unknown_calls: Count = Field(default=0, description="Calls that were begun and never answered. Counted as made.")


class SpecialistRun(Contract):
    """The end of one run. It names no amount and no text, and no outcome lets anybody use the specialist."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-run.v1"
    contract: Literal["gefi.model.specialist-run.v1"] = "gefi.model.specialist-run.v1"

    run_key: Identifier
    task_digest: Digest
    scope: Scope
    product_sha: GitSha
    steps: Annotated[tuple[RunStep, ...], Field(min_length=len(STEPS), max_length=len(STEPS))]
    consumed: Consumed
    outcome: Literal["refused", "calculation_only", "explained"]
    delivered: Digest | None = Field(description="Digest of the private answer that was handed over.")
    integration: Integration
    qualifies: Literal["nothing"] = "nothing"

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if tuple(step.step for step in self.steps) != STEPS:
            raise inconsistent("the steps have one order")
        states = [step.state for step in self.steps]
        end = states.index("refused") if "refused" in states else len(states)
        if any(state != "not_reached" for state in states[end + 1 :]) or "not_reached" in states[:end]:
            raise inconsistent("nothing is asked after a refusal, and nothing is left out before one")
        if (self.outcome == "refused") != ("refused" in states) or (self.delivered is None) != ("refused" in states):
            raise inconsistent("the outcome does not match the steps")
        if self.outcome != "refused" and (self.outcome == "explained") != (
            states[STEPS.index("explanation")] == "held"
        ):
            raise inconsistent("only an accepted explanation counts as one")
        if self.integration is Integration.INTEGRATED and any(
            step.integration is Integration.MOCK for step in self.steps
        ):
            raise inconsistent("one mock makes the whole run a mock")
        return self


SPECIALIST_CONTRACTS: tuple[type[Contract], ...] = (SpecialistTask, SpecialistRun)


@dataclass(frozen=True)
class Found:
    """What one part said. `output` is private and goes to the next part."""

    evidence: Mapping[str, str] = field(default_factory=dict)
    refused: Sequence[str] = ()
    unavailable: Sequence[str] = ()
    output: Any = field(default=None, repr=False)
    model_tokens: int = 0


class Parts(Protocol):
    """The components behind a run. A plugin joins them. Only `calculation` and `inference` may cost anything."""

    @property
    def integration(self) -> Integration: ...

    def identity(self, task: SpecialistTask, now: str) -> Found: ...

    def rights(self, task: SpecialistTask, now: str) -> Found:
        """Data, evidence and the clearance of the model for them, all as of now."""
        ...

    def selection(self, task: SpecialistTask, now: str) -> Found: ...

    def calculation(self, task: SpecialistTask, key: str) -> Found:
        """Output: what the engine answered, with its receipt."""
        ...

    def inference(self, task: SpecialistTask, calculated: Any, key: str, tokens: int) -> Found:
        """Output: an explanation. `tokens` is what is left of the budget."""
        ...

    def explanation(self, task: SpecialistTask, calculated: Any, explained: Any, now: str) -> Found:
        """Held only when an independent check accepted it whole. Otherwise it is open."""
        ...


class Interrupted(GefiModelError):
    """The run stopped without an end. A new authorization lets it go on."""


# ---------------------------------------------------------------- the private store

SCHEMA = """
CREATE TABLE IF NOT EXISTS grants(
  id TEXT PRIMARY KEY, task TEXT NOT NULL, operator TEXT NOT NULL, issued TEXT NOT NULL, expires TEXT NOT NULL,
  used INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0) STRICT;
CREATE TABLE IF NOT EXISTS runs(
  run TEXT PRIMARY KEY, task_digest TEXT NOT NULL, task BLOB NOT NULL, attempt INTEGER NOT NULL,
  cancelled INTEGER NOT NULL DEFAULT 0, head TEXT NOT NULL, record BLOB) STRICT;
CREATE TABLE IF NOT EXISTS events(
  run TEXT NOT NULL, seq INTEGER NOT NULL, step TEXT NOT NULL, state TEXT NOT NULL, body BLOB NOT NULL,
  digest TEXT NOT NULL, PRIMARY KEY(run, seq)) STRICT;
CREATE TABLE IF NOT EXISTS control(name TEXT PRIMARY KEY, value INTEGER NOT NULL) STRICT;
"""


@dataclass(frozen=True)
class Event:
    step: str
    state: str
    body: Json


class RunStore:
    """Grants, runs and their steps. Rows of a run are only added, and each binds the ones before it."""

    def __init__(self, path: Path) -> None:
        identity = private.prepare(path)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        try:
            private.same(path, identity)
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA temp_store=MEMORY")
            self.db.executescript(f"BEGIN IMMEDIATE;{SCHEMA}COMMIT;")
        except sqlite3.DatabaseError:
            self.db.close()
            raise GefiModelError("run_store_unreadable", "the store of the runs cannot be read") from None
        except GefiModelError:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def writing(self) -> Iterator[None]:
        """All or nothing. A reader can hold up the last step too, so that one is undone like the others."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
            yield
            self.db.execute("COMMIT")
        except sqlite3.OperationalError:
            raise Interrupted("run_store_busy", "the store of the runs could not be written") from None
        finally:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")

    @contextmanager
    def reading(self) -> Iterator[None]:
        """One moment for all reads, or a writer in between would look like an edit."""
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.execute("ROLLBACK")

    # Operators

    def authorize(self, task: SpecialistTask, operator: str, now: str, expires: str, nonce: str) -> str:
        """One start of exactly this task. Who may be an operator is the caller's question."""
        if operator == task.scope.principal:
            raise GefiModelError("self_authorization", "who asks does not authorize the run")
        if not now < expires:
            raise GefiModelError("grant_expired", "the authorization would have ended already")
        task_digest = task.digest()
        grant = digest([task_digest, operator, now, expires, nonce])
        with self.writing():
            self.db.execute(
                "INSERT INTO grants(id, task, operator, issued, expires) VALUES(?,?,?,?,?)",
                (grant, task_digest, operator, now, expires),
            )
        return grant

    def revoke(self, grant: str) -> None:
        with self.writing():
            if not self.db.execute("UPDATE grants SET revoked=1 WHERE id=?", (grant,)).rowcount:
                raise GefiModelError("grant_unknown", "there is no such authorization")

    def disable(self, off: bool) -> None:
        with self.writing():
            self.db.execute("INSERT OR REPLACE INTO control VALUES('disabled', ?)", (int(off),))

    def cancel(self, run: str) -> None:
        with self.writing():
            row = self.db.execute("SELECT record FROM runs WHERE run=?", (run,)).fetchone()
            if row is None:
                raise GefiModelError("run_unknown", "there is no such run")
            if row[0] is not None:
                raise GefiModelError("run_ended", "the run has ended already")
            self.db.execute("UPDATE runs SET cancelled=1 WHERE run=?", (run,))

    # The run

    def ended(self, task: SpecialistTask) -> SpecialistRun | None:
        with self.reading():
            row = self.db.execute("SELECT task_digest, record FROM runs WHERE run=?", (task.run_key,)).fetchone()
            if row is None:
                return None
            if row[0] != task.digest():
                raise GefiModelError("run_key_taken", "another task has this run key")
            self._events(task.run_key)
        return None if row[1] is None else SpecialistRun.model_validate(strict_loads(row[1]), strict=False)

    def begin(self, task: SpecialistTask, grant: str, now: str) -> int:
        """Use up the authorization. Whoever started this run before can write nothing any more."""
        task_digest = task.digest()
        with self.writing():
            self._usable(grant, task_digest, now)
            if self.db.execute("SELECT used FROM grants WHERE id=?", (grant,)).fetchone()[0]:
                raise GefiModelError("grant_used", "an authorization is good for one start")
            self.db.execute("UPDATE grants SET used=1 WHERE id=?", (grant,))
            row = self.db.execute("SELECT task_digest, record FROM runs WHERE run=?", (task.run_key,)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO runs(run, task_digest, task, attempt, head) VALUES(?,?,?,1,?)",
                    (task.run_key, task_digest, task.canonical(), task_digest),
                )
                return 1
            if row[0] != task_digest:
                raise GefiModelError("run_key_taken", "another task has this run key")
            if row[1] is not None:
                raise GefiModelError("run_ended", "the run has ended already")
            self.db.execute("UPDATE runs SET attempt=attempt+1 WHERE run=?", (task.run_key,))
            found = self.db.execute("SELECT attempt FROM runs WHERE run=?", (task.run_key,)).fetchone()
            return int(found[0])

    def _usable(self, grant: str, task_digest: str, now: str) -> None:
        if self.disabled():
            raise Interrupted("specialist_runs_disabled", "an operator has switched specialist runs off")
        row = self.db.execute("SELECT task, issued, expires, revoked FROM grants WHERE id=?", (grant,)).fetchone()
        if row is None:
            raise GefiModelError("grant_unknown", "there is no such authorization")
        if row[0] != task_digest:
            raise GefiModelError("grant_of_another_task", "the authorization names another task")
        if row[3]:
            raise Interrupted("grant_revoked", "the authorization was taken back")
        if not row[1] <= now < row[2]:
            raise Interrupted("grant_expired", "the authorization is not valid at this time")

    def disabled(self) -> bool:
        row = self.db.execute("SELECT value FROM control WHERE name='disabled'").fetchone()
        return bool(row and row[0])

    def still(self, task: SpecialistTask, attempt: int, grant: str, now: str) -> None:
        """Whether this start may go on. `run_cancelled` ends the run, everything else only interrupts it."""
        self._current(task.run_key, attempt)
        if self.db.execute("SELECT cancelled FROM runs WHERE run=?", (task.run_key,)).fetchone()[0]:
            raise GefiModelError("run_cancelled", "an operator cancelled the run")
        self._usable(grant, task.digest(), now)

    def _current(self, run: str, attempt: int) -> None:
        row = self.db.execute("SELECT attempt, record FROM runs WHERE run=?", (run,)).fetchone()
        if row is None or row[0] != attempt or row[1] is not None:
            raise Interrupted("run_superseded", "a later start has this run")

    def add(self, run: str, attempt: int, step: str, state: str, body: Json) -> None:
        with self.writing():
            self._add(run, attempt, step, state, body)

    def arm(self, run: str, attempt: int, step: str, key: str, check_allowed: Callable[[], None]) -> None:
        """Authorize and reserve a call in the same transaction."""
        with self.writing():
            check_allowed()
            self._add(run, attempt, step, "begun", {"key": key})

    def _add(self, run: str, attempt: int, step: str, state: str, body: Json) -> None:
        self._current(run, attempt)
        (head,) = self.db.execute("SELECT head FROM runs WHERE run=?", (run,)).fetchone()
        (seq,) = self.db.execute("SELECT count(*) FROM events WHERE run=?", (run,)).fetchone()
        made = digest([head, run, seq, step, state, body])
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)", (run, seq, step, state, canonical_bytes(body), made))
        self.db.execute("UPDATE runs SET head=? WHERE run=?", (made, run))

    def events(self, run: str) -> list[Event]:
        """All steps so far, after a check that they are the ones that were written."""
        with self.reading():
            return self._events(run)

    def status(self, run: str) -> tuple[list[Event], Json | None]:
        """Read the verified steps and terminal record from the same snapshot."""
        with self.reading():
            events = self._events(run)
            (raw,) = self.db.execute("SELECT record FROM runs WHERE run=?", (run,)).fetchone()
            return events, None if raw is None else strict_loads(raw)

    def _events(self, run: str) -> list[Event]:
        row = self.db.execute("SELECT task_digest, task, head, record FROM runs WHERE run=?", (run,)).fetchone()
        if row is None:
            raise GefiModelError("run_unknown", "there is no such run")
        rows = self.db.execute("SELECT seq, step, state, body, digest FROM events WHERE run=? ORDER BY seq", (run,))
        found: list[Event] = []
        try:
            head = row[0]
            good = digest(strict_loads(row[1])) == head
            for place, (seq, step, state, raw, made) in enumerate(rows):
                body = strict_loads(raw)
                good = good and seq == place and digest([head, run, seq, step, state, body]) == made
                head = made
                found.append(Event(step, state, body))
            good = good and head == row[2]
            kept = None if row[3] is None else {"record": digest(strict_loads(row[3]))}
            good = good and kept == next((event.body for event in found if event.step == "end"), None)
        except GefiModelError:
            good = False
        if not good:
            raise GefiModelError("run_record_altered", "the stored run is not what was written")
        return found

    def end(self, record: SpecialistRun, attempt: int, check_delivery: Callable[[], None] | None = None) -> None:
        with self.writing():
            if check_delivery is not None:
                check_delivery()
            self._add(record.run_key, attempt, "end", record.outcome, {"record": record.digest()})
            self.db.execute("UPDATE runs SET record=? WHERE run=?", (record.canonical(), record.run_key))


# ---------------------------------------------------------------- the run


@dataclass(frozen=True)
class Outcome:
    record: SpecialistRun
    attempts: int
    repeated: bool
    """The run had ended before. Nothing was called or handed over now."""
    answer: Json | None = field(default=None, repr=False)
    """Private: the engine's answer, and the explanation if it was accepted."""
    stage_ms: Mapping[str, int] = field(default_factory=dict)


class _Refused(Exception):
    def __init__(self, reasons: Sequence[str], evidence: Mapping[str, str] | None = None) -> None:
        super().__init__(*reasons)
        self.reasons, self.evidence = tuple(dict.fromkeys(reasons)), dict(evidence or {})


def perform(
    store: RunStore,
    task: SpecialistTask,
    grant: str,
    parts: Parts,
    *,
    now: Callable[[], str],
    clock: Callable[[], float] = time.monotonic,
) -> Outcome:
    """Start a run, or go on with it. A run that has ended gives its record again and does nothing."""
    if ended := store.ended(task):
        return Outcome(ended, _attempts(store, task.run_key), repeated=True)
    attempt = store.begin(task, grant, now())
    return _Run(store, task, grant, parts, attempt, now, clock).go()


def _attempts(store: RunStore, run: str) -> int:
    return int(store.db.execute("SELECT attempt FROM runs WHERE run=?", (run,)).fetchone()[0])


class _Run:
    def __init__(
        self,
        store: RunStore,
        task: SpecialistTask,
        grant: str,
        parts: Parts,
        attempt: int,
        now: Callable[[], str],
        clock: Callable[[], float],
    ) -> None:
        self.store, self.task, self.grant, self.parts = store, task, grant, parts
        self.attempt, self.now, self.clock = attempt, now, clock
        self.events = store.events(task.run_key)
        self.done = {e.step: e.body for e in self.events if e.state == "done"}
        self.begun = {e.step for e in self.events if e.state == "begun"}
        self.steps: list[RunStep] = []
        self.answer: Json | None = None

    def go(self) -> Outcome:
        reached: Step = STEPS[0]
        try:
            for reached in STEPS:
                self._step(reached)
            return self._end()
        except _Refused as refusal:
            if self.answer is not None:
                self.steps.pop()  # Delivery was prepared, but authorization changed before it committed.
                self.answer = None
            self.steps.append(self._made(reached, "refused", refusal.evidence, refused=refusal.reasons))
        return self._end()

    # Steps

    def _step(self, name: Step) -> None:
        if name in ("identity", "rights", "selection"):
            self._look(name)
            return
        if name == "delivery":
            self._deliver()
            return
        body = self.done.get(name) or (self._call(name) if name in CALLS else self._judge())
        if body.get("refused"):
            raise _Refused(body["refused"], body["evidence"])
        self.steps.append(self._made(name, "open" if body["open"] else "held", body["evidence"], open_=body["open"]))

    def _look(self, name: Step) -> None:
        """Free to ask, so it is asked at every start. What it rests on must still be the same."""
        started = self.clock()
        self._still()
        found = self._ask(name)
        body: Json = {"evidence": dict(found.evidence), "open": list(found.unavailable)}
        if name in self.done:
            if self.done[name] | {"ms": 0} != body | {"ms": 0}:
                raise _Refused([f"evidence_changed:{name}"], found.evidence)
        else:
            self._keep(name, body, started)
        self.steps.append(self._made(name, "open" if body["open"] else "held", body["evidence"], open_=body["open"]))

    def _ask(self, name: str) -> Found:
        """A part that refuses, fails or is away ends the run."""
        try:
            found: Found = getattr(self.parts, name)(self.task, self.now())
        except GefiModelError as error:
            raise _Refused([error.code]) from None
        except OSError:
            raise _Refused(["component_unavailable"]) from None
        if found.refused or found.unavailable:
            raise _Refused([*found.refused, *found.unavailable], found.evidence)
        return found

    def _still(self) -> None:
        try:
            self.store.still(self.task, self.attempt, self.grant, self.now())
        except Interrupted:
            raise
        except GefiModelError as error:
            raise _Refused([error.code]) from None

    def _again(self) -> None:
        """Right before a call and right before the handover: everything that can have ended meanwhile."""
        for name in ("identity", "rights", "selection"):
            found = self._ask(name)
            if dict(found.evidence) != self.done[name]["evidence"]:
                raise _Refused([f"evidence_changed:{name}"], found.evidence)
        if self._spent() >= self.task.budget.wall_ms:
            raise _Refused(["budget_exceeded:wall_ms"])
        self._still()

    def _spent(self) -> int:
        return sum(int(body.get("ms", 0)) for body in self.done.values())

    def _call(self, name: Step) -> Json:
        if name in self.begun:
            raise _Refused([f"call_outcome_unknown:{name}"])
        self._again()
        used, budget = self._consumed(), self.task.budget
        kind = CALLS[name]
        if getattr(used, kind) + 1 > getattr(budget, kind):
            raise _Refused([f"budget_exceeded:{kind}"])
        tokens = budget.model_tokens - used.model_tokens
        if name == "inference" and tokens < 1:
            raise _Refused(["budget_exceeded:model_tokens"])
        key = digest([self.task.digest(), name])
        self.store.arm(self.task.run_key, self.attempt, name, key, self._still)
        self.begun.add(name)
        started = self.clock()
        try:
            if name == "calculation":
                found = self.parts.calculation(self.task, key)
            else:
                found = self.parts.inference(self.task, self.done["calculation"]["output"], key, tokens)
            refused = list(found.refused)
            if name == "calculation":
                refused.extend(found.unavailable)
                if not refused and found.output is None:
                    refused.append("calculation_output_missing")
                pinned = self.done["rights"]["evidence"].get("request")
                if not refused and pinned is not None and found.evidence.get("input") != pinned:
                    refused.append("calculation_request_changed")
            if not 0 <= found.model_tokens <= tokens:
                refused.append("budget_exceeded:model_tokens")
            if len(canonical_bytes(found.output)) > budget.output_bytes:
                refused.append("budget_exceeded:output_bytes")
        except GefiModelError as error:
            found, refused = Found(), [error.code]
        except OSError:
            found, refused = Found(), ["component_unavailable"]
        body: Json = {
            "evidence": dict(found.evidence), "open": list(found.unavailable), "output": found.output,
            "tokens": max(0, found.model_tokens),
        }  # fmt: skip
        if refused:  # The call was made and counts, its answer does not.
            self._keep(name, {**body, "output": None, "refused": refused}, started)
            raise _Refused(refused, found.evidence)
        self._keep(name, body, started)
        return body

    def _judge(self) -> Json:
        started = self.clock()
        self._still()
        inference = self.done["inference"]
        if inference["open"] or inference["output"] is None:
            body: Json = {"evidence": {}, "open": inference["open"] or ["inference_output_missing"]}
            self._keep("explanation", body, started)
            return body
        try:
            found = self.parts.explanation(
                self.task, self.done["calculation"]["output"], self.done["inference"]["output"], self.now()
            )
            reasons = [*found.refused, *found.unavailable]
        except (GefiModelError, OSError) as error:
            # Without a check there is no explanation. The engine's answer does not depend on it.
            code = error.code if isinstance(error, GefiModelError) else "component_unavailable"
            found, reasons = Found(), [code]
        body = {"evidence": dict(found.evidence), "open": list(dict.fromkeys(reasons))}
        self._keep("explanation", body, started)
        return body

    def _deliver(self) -> None:
        self._again()
        answer: Json = {"calculation": self.done["calculation"]["output"], "explanation": None}
        if not self.done["explanation"]["open"]:
            # An accepted explanation is judged once more: what it cites can have ended since.
            try:
                found = self.parts.explanation(
                    self.task, answer["calculation"], self.done["inference"]["output"], self.now()
                )
            except (GefiModelError, OSError):
                raise _Refused(["explanation_no_longer_accepted"]) from None
            if found.refused or found.unavailable:
                raise _Refused(["explanation_no_longer_accepted"], found.evidence)
            answer["explanation"] = self.done["inference"]["output"]
        if len(canonical_bytes(answer)) > self.task.budget.output_bytes:
            raise _Refused(["budget_exceeded:output_bytes"])
        self._still()
        self.answer = answer
        self.steps.append(self._made("delivery", "held", {"answer": digest(answer)}))

    # Records

    def _keep(self, name: str, body: Json, started: float) -> None:
        body = {**body, "ms": max(0, round((self.clock() - started) * 1000))}
        self.store.add(self.task.run_key, self.attempt, name, "done", body)
        self.done[name] = body

    def _made(
        self,
        name: Step,
        state: str,
        evidence: Mapping[str, str],
        *,
        refused: Sequence[str] = (),
        open_: Sequence[str] = (),
    ) -> RunStep:
        return RunStep.model_validate(
            {
                "step": name,
                "state": state,
                "evidence": tuple(NamedDigest(name=key, digest=value) for key, value in sorted(evidence.items())),
                "refused": tuple(refused),
                "unavailable": tuple(open_),
                "integration": self.parts.integration,
            }
        )

    def _consumed(self) -> Consumed:
        unknown = [name for name in self.begun if name not in self.done]
        tokens = sum(int(body.get("tokens", 0)) for body in self.done.values())
        if "inference" in unknown:
            tokens = self.task.budget.model_tokens  # Nobody knows, so all of it is gone.
        calls = {kind: sum(CALLS[name] == kind for name in self.begun) for kind in CALLS.values()}
        return Consumed(**calls, model_tokens=min(tokens, 10_000_000), unknown_calls=len(unknown))

    def _end(self) -> Outcome:
        ended = [step.step for step in self.steps]
        steps = [*self.steps, *(RunStep(step=name, state="not_reached") for name in STEPS if name not in ended)]
        refused = any(step.state == "refused" for step in steps)
        explained = steps[STEPS.index("explanation")].state == "held"
        record = SpecialistRun(
            run_key=self.task.run_key,
            task_digest=self.task.digest(),
            scope=self.task.scope,
            product_sha=self.task.product_sha,
            steps=tuple(steps),
            consumed=self._consumed(),
            outcome="refused" if refused else "explained" if explained else "calculation_only",
            delivered=None if self.answer is None else digest(self.answer),
            integration=self.parts.integration,
        )
        self.store.end(record, self.attempt, self._still if self.answer is not None else None)
        stages: dict[str, int] = {name: int(self.done[name]["ms"]) for name in STEPS if name in self.done}
        return Outcome(record, self.attempt, repeated=False, answer=self.answer, stage_ms=stages)


# ---------------------------------------------------------------- what a person can do about it

HELP: Mapping[str, tuple[str, str]] = {
    "specialist_backend_disabled": ("No backend was chosen.", "Choose `--backend fixture` for a rehearsal."),
    "specialist_runs_disabled": ("Specialist runs are switched off.", "An operator runs `enable`."),
    "grant_unknown": ("There is no such authorization.", "An operator runs `authorize` for this task."),
    "grant_used": ("The authorization was used for an earlier start.", "Ask for a new one."),
    "grant_expired": ("The authorization has ended.", "Ask for a new one. The run goes on where it stopped."),
    "grant_revoked": ("The authorization was taken back.", "Talk to the operator."),
    "grant_of_another_task": ("The task changed after it was authorized.", "Ask for an authorization of this task."),
    "run_key_taken": ("Another task has this run key.", "Choose a new run key."),
    "run_cancelled": ("An operator cancelled the run.", "Start again under a new run key if it is still wanted."),
    "run_superseded": ("A later start took this run over.", "Look at that start."),
    "run_store_busy": ("The store could not be written in time.", "Look for another start, then authorize again."),
    "run_record_altered": ("The stored run was changed.", "Keep the file for a person. Start under a new run key."),
    "call_outcome_unknown": (
        "The run stopped during a call, and nobody knows whether it took place.",
        "The call is not repeated. Look at the backend, then use a new run key.",
    ),
    "budget_exceeded": ("A limit of the task was reached.", "Authorize a task with another budget."),
    "evidence_changed": (
        "Something the run rests on changed since it began.",
        "Read the change, then make a new task.",
    ),
    "engine_changed": (
        "The engine is not the one that was pinned.",
        "Check the new engine, then pin it in a new task.",
    ),
    "model_changed": ("The model is not the one that was pinned.", "Have it cleared, then pin it in a new task."),
    "profile_changed": ("The profile is not the one that was pinned.", "Read it, then pin it in a new task."),
    "policy_changed": ("The policy is not the one that was pinned.", "Read it, then pin it in a new task."),
    "profile_unknown": ("There is no such specialist profile.", "Compare the name with `example`."),
    "version_not_current": ("The product's register names another version.", "Use the current version."),
    "tenant_not_permitted": ("The data belongs to somebody else.", "Nothing. This is meant to be refused."),
    "evidence_withdrawn": ("Evidence was withdrawn.", "Make a task without it, or ask its owner."),
    "evidence_expired": ("The permission to use the evidence has ended.", "Ask its owner for a new one."),
    "model_not_cleared": ("The model may not see this data.", "The owner of the clearance decides."),
    "fixture_question_unsupported": (
        "The question changes or adds to the rehearsal request.",
        "Use the recorded question or prepare and authorize a scenario with explicit inputs.",
    ),
    "fixture_entity_mismatch": ("The fixture describes a different entity.", "Use a fixture for the requested entity."),
    "fixture_period_mismatch": ("The fixture covers a different period.", "Use a fixture for the requested period."),
    "fixture_currency_mismatch": ("The fixture uses another currency.", "Use a fixture for the requested currency."),
    "fixture_as_of_mismatch": (
        "The fixture uses another decision time.",
        "Check the input cutoff and authorize a new task.",
    ),
    "evidence_required": ("The task omits required evidence.", "Include its reviewed revision in a new task."),
    "evidence_not_available": (
        "The evidence was unavailable at the decision time.",
        "Use earlier evidence or authorize a later decision time.",
    ),
    "input_cash_precision_invalid": (
        "Opening cash has more precision than the input allows.",
        "Verify the reported unit and minor-unit precision.",
    ),
    "calculation_request_changed": (
        "The engine receipt binds a different calculation request.",
        "Review the request and its evidence before retrying.",
    ),
    "independent_calculation_disagrees": (
        "The two calculations disagree about a financial output.",
        "Have an independent reviewer compare the pinned input and each deterministic derivation.",
    ),
    "validator_missing": ("The independent check of explanations is not installed.", "Use the calculation alone."),
    "explanation_rejected": ("The check found something wrong in the explanation.", "Use the calculation alone."),
    "explanation_needs_a_reader": ("The explanation holds free text.", "A person reads it before anyone uses it."),
    "fixture_malformed": ("The fixture cannot be read.", "Compare it with the packaged one."),
    "package_asset_missing": ("A file of the package is missing.", "Install the wheel again."),
    "component_unavailable": ("A component did not answer.", "Look at it, then use a new run key."),
}


def explain(reasons: Sequence[str]) -> list[Json]:
    """The same codes with what they mean and what to do. An unknown code is shown as it is."""
    unknown = ("No description. The code comes from the component that refused.", "Ask the owner of the component.")
    return [
        {"code": reason, "means": means, "next": what}
        for reason in dict.fromkeys(reasons)
        for means, what in [HELP.get(reason.partition(":")[0], unknown)]
    ]

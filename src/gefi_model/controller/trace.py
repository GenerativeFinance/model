"""One question about one financial specialist, followed through every component that has a say.

Each component gets the whole scope and has to name the scope that it answered for. The trace compares that at each
step and does not carry a yes from one step to the next. The first refusal ends it, so nothing behind it is asked, no
model runs and no engine calculates. What is merely open, such as a review that nobody has done, is written down and
the trace goes on, because a reader wants to see all of it.

A trace grants nothing. It is a record that a person can read and that anyone can make again: it holds no duration, so
two runs over the same evidence have the same digest.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model, Timestamp, inconsistent
from gefi_model.errors import GefiModelError

Reason = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[a-z][a-z0-9_]*(:[\x21-\x7e]+)?$")]
STEPS = ("identity", "data_rights", "proposal", "calculation", "scientific_status", "standing")
Count = Annotated[int, Field(ge=0, le=1_000_000)]
StepName = Literal["identity", "data_rights", "proposal", "calculation", "scientific_status", "standing"]


class Scope(Model):
    """Who asks for what, and as of when. The query is an opaque name: it never holds the question."""

    query_id: Identifier
    tenant: Identifier
    principal: Identifier
    purpose: Identifier
    model_id: Identifier
    model_version: Identifier
    as_of: Timestamp


class NamedDigest(Model):
    name: Identifier
    digest: Digest


class TraceStep(Model):
    step: StepName
    state: Literal["held", "open", "refused", "not_reached"]
    evidence: Annotated[tuple[NamedDigest, ...], Field(max_length=32)] = ()
    refused: Annotated[tuple[Reason, ...], Field(max_length=64)] = ()
    unavailable: Annotated[tuple[Reason, ...], Field(max_length=64)] = ()
    integration: Integration | None = None
    model_calls: Count = 0
    engine_calls: Count = 0

    @model_validator(mode="after")
    def _says_why(self) -> Self:
        if (self.state == "refused") != bool(self.refused):
            raise inconsistent("a refusal has a reason, and only a refusal")
        if self.state == "open" and not self.unavailable:
            raise inconsistent("an open step names what is open")
        if self.state == "held" and self.unavailable:
            raise inconsistent("a step with something open is not held")
        if self.state == "not_reached" and (self.evidence or self.unavailable or self.model_calls or self.engine_calls):
            raise inconsistent("a step that was not reached did nothing")
        return self


class SpecialistTrace(Contract):
    """The record of one question. `outcome` has no value for a real specialist, because a trace qualifies nothing."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-trace.v1"
    contract: Literal["gefi.model.specialist-trace.v1"] = "gefi.model.specialist-trace.v1"

    scope: Scope
    source_sha: GitSha = Field(description="The commit of this repository whose code asked.")
    steps: Annotated[tuple[TraceStep, ...], Field(min_length=len(STEPS), max_length=len(STEPS))]
    outcome: Literal["refused", "simulated", "awaits_people"]
    authorizes: Literal["nothing"] = "nothing"

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if tuple(step.step for step in self.steps) != STEPS:
            raise inconsistent("the steps have one order")
        states = [step.state for step in self.steps]
        end = states.index("refused") if "refused" in states else len(states)
        if any(state != "not_reached" for state in states[end + 1 :]) or "not_reached" in states[:end]:
            raise inconsistent("nothing is asked after a refusal")
        if (self.outcome == "refused") != ("refused" in states):
            raise inconsistent("the outcome does not match the steps")
        mock = any(step.integration is not Integration.INTEGRATED for step in self.steps if step.integration)
        if self.outcome == "awaits_people" and mock:
            raise inconsistent("a mock never leads to a real decision")
        return self


@dataclass(frozen=True)
class Finding:
    """What one component said, and for which scope."""

    scope: Scope
    integration: Integration
    evidence: Mapping[str, str] = field(default_factory=dict)
    refused: Sequence[str] = ()
    unavailable: Sequence[str] = ()
    model_calls: int = 0
    engine_calls: int = 0


Ask = Callable[[Scope, Mapping[str, str]], Finding]
"""Gets the scope and the evidence so far, by `<step>.<name>`."""


def trace(scope: Scope, components: Mapping[str, Ask], *, source_sha: str) -> SpecialistTrace:
    """Ask every component in order. A component that fails or answers for another scope refuses."""
    if set(components) != set(STEPS):
        raise GefiModelError("trace_component_missing", "every step needs its component")
    steps: list[TraceStep] = []
    seen: dict[str, str] = {}
    ended = False
    for name in STEPS:
        if ended:
            steps.append(TraceStep.model_validate({"step": name, "state": "not_reached"}))
            continue
        made = _step(name, components[name], scope, seen)
        steps.append(made)
        ended = made.state == "refused"
        seen |= {f"{name}.{item.name}": item.digest for item in made.evidence}
    mock = any(step.integration is not Integration.INTEGRATED for step in steps)
    outcome = "refused" if ended else "simulated" if mock else "awaits_people"
    return SpecialistTrace.model_validate(
        {"scope": scope, "source_sha": source_sha, "steps": tuple(steps), "outcome": outcome}
    )


def _step(name: str, ask: Ask, scope: Scope, seen: Mapping[str, str]) -> TraceStep:
    body: dict[str, object] = {"step": name}
    try:
        found = ask(scope, dict(seen))
    except GefiModelError as error:
        return TraceStep.model_validate({**body, "state": "refused", "refused": (error.code,)})
    except OSError:
        return TraceStep.model_validate({**body, "state": "refused", "refused": ("component_unavailable",)})
    refused = list(found.refused)
    if digest(found.scope.model_dump(mode="json")) != digest(scope.model_dump(mode="json")):
        refused.insert(0, "answered_for_another_scope")
    state = "refused" if refused else "open" if found.unavailable else "held"
    return TraceStep.model_validate(
        {
            **body,
            "state": state,
            "evidence": tuple(NamedDigest(name=key, digest=value) for key, value in sorted(found.evidence.items())),
            "refused": tuple(dict.fromkeys(refused)),
            "unavailable": tuple(dict.fromkeys(found.unavailable)),
            "integration": found.integration,
            "model_calls": found.model_calls,
            "engine_calls": found.engine_calls,
        }
    )


def differences(before: SpecialistTrace, after: SpecialistTrace) -> tuple[str, ...]:
    """What a release that rests on `before` can no longer rest on, by the later trace of the same question.

    Evidence that was replaced and evidence that is gone both count, and so does a step that now refuses. An empty
    answer means that everything was looked up again and is the same.
    """
    fixed = {"as_of", "query_id"}  # A later look has another time and may have a name of its own.
    if before.scope.model_dump(exclude=fixed) != after.scope.model_dump(exclude=fixed):
        raise GefiModelError("trace_of_another_question", "two traces are compared only for the same question")
    found: list[str] = []
    for old, new in zip(before.steps, after.steps, strict=True):
        found += [f"{new.step}:{reason}" for reason in new.refused if reason not in old.refused]
        now = {item.name: item.digest for item in new.evidence}
        for item in old.evidence:
            if item.name not in now:
                found.append(f"{old.step}.{item.name}:gone")
            elif now[item.name] != item.digest:
                found.append(f"{old.step}.{item.name}:changed")
        found += [f"{new.step}.{name}:new" for name in now if name not in {item.name for item in old.evidence}]
    return tuple(found)

"""What is missing before somebody may rehearse, measure or use a specialist.

The three are separate questions with separate lists, and a yes to one is no yes to the next. A measurement needs no
model that is qualified already, because the measurement is how one gets there. None of the answers is a permission:
the report says what is there and what is not, and who has to do something about it.

Evidence counts only when its producer's own check says so now. This module holds no such check. Whoever has one hands
it in, and without it the evidence is `not verified`, whatever the document says about itself.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts import Contract, EvidenceClass, Integration
from gefi_model.contracts.common import Code, Digest, GitSha, Identifier, Model, Timestamp, inconsistent
from gefi_model.errors import GefiModelError

Json = dict[str, Any]
Mode = Literal["rehearse", "benchmark", "use"]
MODES: tuple[Mode, ...] = ("rehearse", "benchmark", "use")
Role = Literal["operator", "model-owner", "host-owner", "rights-officer", "scientific-reviewer", "engine-owner"]


class Subject(Model):
    """The one combination that is asked about. Evidence about any other model, host, tenant or protocol is no help."""

    model: Digest = Field(description="Profile of one exact model revision with its runtime.")
    host: Digest
    tenant: Identifier
    protocol: Digest = Field(description="Frozen plan of the measurement.")
    revision: GitSha = Field(description="Commit of this repository.")


@dataclass(frozen=True)
class Requirement:
    name: str
    about: tuple[str, ...]
    """Fields of the subject that the evidence has to name. The others may be left out of it."""
    kind: Literal["decision", "measurement"]
    role: Role
    next: str


REAL = frozenset({EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED})
"""A demonstration, a benchmark on invented data and a specification are no measurement of anything real."""
_CLEARED = Requirement(
    "model_clearance", ("model", "tenant"), "decision", "model-owner",
    "Decide whether this exact model revision may see this class of data, and until when.",
)  # fmt: skip
_RIGHTS = Requirement(
    "data_rights", ("tenant",), "decision", "rights-officer",
    "Decide the rights to each source that the question needs.",
)  # fmt: skip
_HOST = Requirement(
    "host_isolation", ("host", "revision"), "measurement", "host-owner",
    "Measure this host with the isolation probe and have the observation checked.",
)  # fmt: skip
EVIDENCE: Mapping[Mode, tuple[Requirement, ...]] = {
    # Invented data and a scripted model on one computer. Nothing real is needed, so nothing real is asked for.
    "rehearse": (),
    # Not in this list on purpose: a finished measurement, a qualified model and a grant to write anything.
    "benchmark": (
        _CLEARED,
        _RIGHTS,
        _HOST,
        Requirement(
            "protocol_frozen", ("protocol", "revision"), "decision", "scientific-reviewer",
            "Freeze plan, cases and thresholds before the first run. A threshold that nobody approved is missing.",
        ),
        Requirement(
            "benchmark_approval", ("model", "host", "protocol"), "decision", "operator",
            "Approve this one measurement with its budget.",
        ),
    ),
    "use": (
        _CLEARED,
        _RIGHTS,
        _HOST,
        Requirement(
            "measurement", ("model", "host", "protocol", "revision"), "measurement", "operator",
            "Run the approved measurement on this host and keep its receipts.",
        ),
        Requirement(
            "scientific_assessment", ("model", "protocol"), "decision", "scientific-reviewer",
            "Judge engine and explanation independently of their authors.",
        ),
        Requirement(
            "product_engine", ("revision",), "measurement", "engine-owner",
            "Provide the product's engine at the pinned commit. The reference is no engine for use.",
        ),
        Requirement(
            "use_approval", ("model", "host", "tenant", "protocol"), "decision", "operator",
            "Approve the use for one tenant and purpose, after everything above.",
        ),
    ),
}  # fmt: skip


class ReadinessEvidence(Contract):
    """A pointer to a decision or measurement of another component. It repeats what that says and proves nothing."""

    CONTRACT: ClassVar[str] = "gefi.model.readiness-evidence.v1"
    contract: Literal["gefi.model.readiness-evidence.v1"] = "gefi.model.readiness-evidence.v1"

    requirement: Identifier
    producer: Identifier
    model: Digest | None
    host: Digest | None
    tenant: Identifier | None
    protocol: Digest | None
    revision: GitSha | None
    verdict: Literal["yes", "no"]
    evidence_class: EvidenceClass | None = Field(description="Null for the decision of a person.")
    integration: Integration
    receipt: Digest = Field(description="The producer's own receipt, for the check.")
    issued_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.expires_at <= self.issued_at:
            raise inconsistent("evidence ends after it begins")
        return self


class Check(Model):
    """One line of the report."""

    requirement: Identifier
    state: Literal["held", "missing", "refused", "unavailable"]
    reason: Code | None
    producer: Identifier | None = None
    receipt: Digest | None = None
    evidence_class: EvidenceClass | None = None
    expires_at: Timestamp | None = None
    role: Role
    next: Annotated[str, Field(min_length=1, max_length=300)] | None

    @model_validator(mode="after")
    def _says_why(self) -> Self:
        if (self.state == "held") != (self.reason is None) or (self.state == "held") != (self.next is None):
            raise inconsistent("what is not held has a reason and a next step")
        return self


class ReadinessReport(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.readiness-report.v1"
    contract: Literal["gefi.model.readiness-report.v1"] = "gefi.model.readiness-report.v1"

    mode: Mode
    subject: Digest | None = Field(description="Digest of the subject. A rehearsal has none.")
    as_of: Timestamp
    checks: Annotated[tuple[Check, ...], Field(min_length=1, max_length=64)]
    state: Literal["nothing_missing", "blocked"]
    permits: Literal["nothing"] = "nothing"

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if (self.state == "nothing_missing") != all(check.state == "held" for check in self.checks):
            raise inconsistent("the state does not match the checks")
        if (self.subject is None) != (self.mode == "rehearse"):
            raise inconsistent("a measurement and a use have a subject, and a rehearsal has none")
        return self


READINESS_CONTRACTS: tuple[type[Contract], ...] = (ReadinessEvidence, ReadinessReport)
Verify = Callable[[ReadinessEvidence], bool]
"""The producer's own check of the receipt behind a piece of evidence, asked now."""


@dataclass(frozen=True)
class Local:
    """Something about this installation that was looked at just now."""

    name: str
    problem: str | None
    next: str


def report(
    mode: Mode,
    now: str,
    local: Sequence[Local],
    *,
    subject: Subject | None = None,
    evidence: Iterable[ReadinessEvidence] = (),
    verify: Mapping[str, Verify] | None = None,
) -> ReadinessReport:
    if (subject is None) != (mode == "rehearse"):
        raise GefiModelError("subject_required", "a measurement and a use are about one subject, a rehearsal is not")
    if not local:
        raise GefiModelError("local_checks_missing", "nobody looked at this installation")
    held = list(evidence)
    checks = [
        Check(
            requirement=item.name,
            state="held" if item.problem is None else "missing",
            reason=item.problem,
            role="operator",
            next=None if item.problem is None else item.next,
        )
        for item in local
    ]
    if subject is not None:
        for need in EVIDENCE[mode]:
            mine = [e for e in held if e.requirement == need.name]
            checks.append(_check(need, subject, mine, now, verify or {}))
    good = all(check.state == "held" for check in checks)
    return ReadinessReport(
        mode=mode,
        subject=None if subject is None else digest(subject.to_wire()),
        as_of=now,
        checks=tuple(checks),
        state="nothing_missing" if good else "blocked",
    )


def _check(
    need: Requirement, subject: Subject, given: Sequence[ReadinessEvidence], now: str, verify: Mapping[str, Verify]
) -> Check:
    """The newest evidence that has begun decides. An older yes does not outlive a newer no."""
    about = [e for e in given if e.issued_at <= now and _other(need, subject, e) is None]
    if about:
        newest = max(e.issued_at for e in about)
        last = [e for e in about if e.issued_at == newest]
        chosen = next((e for e in last if e.verdict == "no"), last[0])
    elif given:
        chosen = max(given, key=lambda e: e.issued_at)
    else:
        return Check(requirement=need.name, state="missing", reason="evidence_missing", role=need.role, next=need.next)
    state, reason = _judge(need, subject, chosen, now, verify)
    return Check(
        requirement=need.name,
        state=state,
        reason=reason,
        producer=chosen.producer,
        receipt=chosen.receipt,
        evidence_class=chosen.evidence_class,
        expires_at=chosen.expires_at,
        role=need.role,
        next=None if state == "held" else need.next,
    )


def _other(need: Requirement, subject: Subject, given: ReadinessEvidence) -> str | None:
    """The first part of the identity that does not fit. Whatever the evidence names has to."""
    for name in ("model", "host", "tenant", "protocol", "revision"):
        said = getattr(given, name)
        if said is None and name in need.about:
            return f"evidence_without_{name}"
        if said is not None and said != getattr(subject, name):
            return f"evidence_of_another_{name}"
    return None


def _judge(
    need: Requirement, subject: Subject, given: ReadinessEvidence, now: str, verify: Mapping[str, Verify]
) -> tuple[Literal["held", "refused", "unavailable"], str | None]:
    if other := _other(need, subject, given):
        return "refused", other
    if given.issued_at > now:
        return "refused", "evidence_from_the_future"
    if given.verdict == "no":
        return "refused", "producer_says_no"
    if now >= given.expires_at:
        return "refused", "evidence_expired"
    if given.integration is not Integration.INTEGRATED:
        return "refused", "evidence_is_a_mock"
    if (given.evidence_class is None) != (need.kind == "decision"):
        return "refused", "evidence_of_another_kind"
    if given.evidence_class is not None and given.evidence_class not in REAL:
        return "refused", "evidence_class_too_low"
    check = verify.get(need.name)
    if check is None:
        return "unavailable", "evidence_not_verified"
    try:
        good = check(given)
    except (GefiModelError, OSError):
        return "unavailable", "verifier_unavailable"
    return ("held", None) if good is True else ("refused", "evidence_altered")


# ---------------------------------------------------------------- where the time went

Stage = Literal["queue", "retrieval", "model_load", "inference", "tool", "reviewer", "retry"]
STAGES: tuple[Stage, ...] = ("queue", "retrieval", "model_load", "inference", "tool", "reviewer", "retry")
Milliseconds = Annotated[int, Field(ge=0, le=2**53 - 1)]


class Sample(Model):
    """One stretch of one stage. The times are of one clock that only this run uses."""

    stage: Stage
    basis: Literal["measured", "estimated"]
    begin_ms: Milliseconds
    end_ms: Milliseconds
    peak_memory_kib: Annotated[int, Field(ge=0, le=2**53 - 1)] | None

    @model_validator(mode="after")
    def _forward(self) -> Self:
        if self.end_ms < self.begin_ms:
            raise inconsistent("a stage ends after it begins")
        return self


class RunTimings(Contract):
    """What one component measured about one run. The run is an opaque name."""

    CONTRACT: ClassVar[str] = "gefi.model.run-timings.v1"
    contract: Literal["gefi.model.run-timings.v1"] = "gefi.model.run-timings.v1"

    run_key: Identifier
    producer: Identifier
    integration: Integration
    samples: Annotated[tuple[Sample, ...], Field(max_length=1_000)]
    accepted: Annotated[int, Field(ge=0, le=1_000_000)] | None = Field(
        description="Tasks that a person or an independent check accepted. Null when nobody looked."
    )
    cost_microusd: Annotated[int, Field(ge=0, le=2**53 - 1)] | None = Field(
        description="Null when a price or the usage is unknown. Zero only when it is known to be free."
    )


def _union(spans: Iterable[tuple[int, int]]) -> int:
    total, end = 0, -1
    for begin, stop in sorted(spans):
        total += max(0, stop - max(begin, end))
        end = max(end, stop)
    return total


def timings(run_key: str, given: Iterable[RunTimings]) -> Json:
    """Join what several components measured about one run. Time that two stages shared counts once in the total."""
    records = list(given)
    if not records:
        raise GefiModelError("timings_missing", "there is no record of this run")
    if any(record.run_key != run_key for record in records):
        raise GefiModelError("timings_of_another_run", "a record belongs to another run")
    if len({record.producer for record in records}) != len(records):
        raise GefiModelError("timings_twice", "one component has two records of this run")
    samples = [sample for record in records for sample in record.samples]
    measured = [s for s in samples if s.basis == "measured"]
    stages: Json = {}
    for stage in STAGES:
        own = [s for s in samples if s.stage == stage]
        kinds = {
            basis: _union((s.begin_ms, s.end_ms) for s in own if s.basis == basis) if any(
                s.basis == basis for s in own
            ) else None
            for basis in ("measured", "estimated")
        }  # fmt: skip
        memory = [s.peak_memory_kib for s in own if s.basis == "measured"]
        stages[stage] = {
            "measured_ms": kinds["measured"],
            "estimated_ms": kinds["estimated"],
            # One sample without a figure, and nobody knows the peak.
            "peak_memory_kib": max(m for m in memory if m is not None) if memory and None not in memory else None,
        }
    busy = _union((s.begin_ms, s.end_ms) for s in measured) if measured else None
    parts = [stages[stage]["measured_ms"] for stage in STAGES if stages[stage]["measured_ms"] is not None]
    accepted = [record.accepted for record in records if record.accepted is not None]
    costs = [record.cost_microusd for record in records]
    cost = sum(c for c in costs if c is not None) if None not in costs else None
    if len(accepted) > 1:
        raise GefiModelError("acceptance_twice", "one component counts the accepted tasks")
    per_task = cost / accepted[0] if cost is not None and accepted and accepted[0] else None
    return {
        "run_key": run_key,
        "integration": "mock" if any(r.integration is not Integration.INTEGRATED for r in records) else "integrated",
        "stages": stages,
        "unknown_stages": [stage for stage in STAGES if not any(s.stage == stage for s in samples)],
        "busy_ms": busy,
        "elapsed_ms": max(s.end_ms for s in measured) - min(s.begin_ms for s in measured) if measured else None,
        "shared_ms": sum(parts) - busy if busy is not None else None,
        "accepted": accepted[0] if accepted else None,
        "cost_microusd": cost,
        "cost_per_accepted_microusd": None if per_task is None else round(per_task),
    }

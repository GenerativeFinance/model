"""What several systems recorded about one job, and the review of it."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Code, Digest, GitSha, Identifier, Model, Positive, ShortText

Whole = Annotated[int, Field(ge=0, le=2**53 - 1)]
Region = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$(?!\n)")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$(?!\n)")]


class Authority(StrEnum):
    """Who may decide a fact. Every action has exactly one."""

    DATABASE = "job_database"
    QUEUE = "queue"
    SUPERVISOR = "supervisor"
    OBJECTS = "object_store"
    PROVIDER = "provider"
    PLACEMENT = "placement_owner"
    WORKER = "worker"


class Action(StrEnum):
    # Decided in one transaction of the job database.
    APPROVE_CAP = "approve_cap"
    ADMIT = "admit"
    CLAIM = "claim"
    REDRIVE = "redrive"
    HEARTBEAT = "heartbeat"
    ADVANCE = "advance"
    MEASURE = "measure"
    CANCEL = "cancel"
    ACKNOWLEDGE_CANCEL = "acknowledge_cancel"
    RECOVER = "recover"
    PUBLISH = "publish"
    RECORD_COST = "record_cost"
    SETTLE = "settle"
    DOWNLOAD = "download"
    # Seen elsewhere. None of these changes the job.
    SENT = "message_sent"
    STOPPED = "worker_stopped"
    CREATED = "object_created"
    READ = "object_read"
    REMOVED = "object_removed"
    INVOICED = "cost_invoiced"
    PLACED = "region_approved"
    REPORTED = "result_reported"


AUTHORITY: dict[Action, Authority] = {
    **dict.fromkeys(list(Action)[: list(Action).index(Action.SENT)], Authority.DATABASE),
    Action.SENT: Authority.QUEUE,
    Action.STOPPED: Authority.SUPERVISOR,
    Action.CREATED: Authority.OBJECTS,
    Action.READ: Authority.OBJECTS,
    Action.REMOVED: Authority.OBJECTS,
    Action.INVOICED: Authority.PROVIDER,
    Action.PLACED: Authority.PLACEMENT,
    Action.REPORTED: Authority.WORKER,
}

_LEASE = ("fence", "worker")
_COST = ("attempt", "reference", "amount", "currency")
NEEDS: dict[Action, tuple[str, ...]] = {
    Action.APPROVE_CAP: ("amount", "currency", "expires_at"),
    Action.ADMIT: ("digest",),
    Action.CLAIM: ("message", "worker"),
    Action.REDRIVE: ("message",),
    Action.HEARTBEAT: _LEASE,
    Action.ADVANCE: (*_LEASE, "stage"),
    Action.MEASURE: (*_LEASE, "usage"),
    Action.CANCEL: (),
    Action.ACKNOWLEDGE_CANCEL: _LEASE,
    Action.RECOVER: (),
    Action.PUBLISH: (*_LEASE, "attempt", "receipt", "digest"),
    Action.RECORD_COST: _COST,
    Action.SETTLE: (),
    Action.DOWNLOAD: ("receipt",),
    Action.SENT: ("message",),
    Action.STOPPED: ("attempt", "fence"),
    Action.CREATED: ("attempt", "digest", "region"),
    Action.READ: ("attempt", "digest"),
    Action.REMOVED: ("attempt", "digest"),
    Action.INVOICED: _COST,
    Action.PLACED: ("region", "reference"),
    Action.REPORTED: ("attempt",),
}


class Stage(StrEnum):
    QUEUED = "queued"
    PREPARING = "preparing"
    TRAINING = "training"
    PROVING = "proving"
    VERIFYING = "verifying"
    EVALUATING = "evaluating"
    PUBLISHING = "publishing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELED = "canceled"


class Usage(Model):
    """Totals for the whole job so far. An unknown one is null, never zero."""

    cpu_millis: Whole | None = None
    memory_bytes: Whole | None = None
    artifact_bytes: Whole | None = None
    cost_micros: Whole | None = None


class Event(Model):
    event_id: Identifier
    source: Authority
    sequence: Whole = Field(description="Position in the source's own record, from 0 without a gap.")
    at: Whole = Field(description="Milliseconds by the source's clock. Clocks of two sources are not compared.")
    action: Action
    outcome: Code = Field(default="accepted", description="accepted, or the code of the recorded refusal.")
    relies_on: tuple[Identifier, ...] = Field(default=(), description="Outside facts read by this decision.")
    attempt: Identifier | None = None
    parent: Identifier | None = None
    fence: Whole | None = None
    worker: Identifier | None = None
    lease_until: Whole | None = None
    message: Digest | None = Field(default=None, description="Dispatch reference used, or issued by a requeue.")
    issued: Digest | None = Field(default=None, description="New dispatch reference, if the job is queued after this.")
    stage: Stage | None = None
    receipt: Identifier | None = None
    digest: Digest | None = None
    region: Region | None = None
    reference: Identifier | None = None
    amends: Identifier | None = None
    amount: Annotated[int, Field(ge=-(2**53 - 1), le=2**53 - 1)] | None = Field(
        default=None, description="Whole minor units."
    )
    currency: Currency | None = None
    expires_at: Whole | None = None
    usage: Usage | None = None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        missing = [name for name in NEEDS[self.action] if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{self.action} needs {', '.join(missing)}")
        if self.action is Action.CLAIM and self.outcome == "accepted" and None in (self.attempt, self.fence):
            raise ValueError("an accepted claim needs its attempt and fence")
        return self


class Job(Model):
    job_id: Identifier
    spec_digest: Digest
    max_attempts: Annotated[int, Field(ge=1, le=10)]
    wall_ms: Positive
    lease_ms: Annotated[int, Field(ge=1, le=300_000)]
    dispatch_deadline_ms: Positive
    ceilings: Usage


class JobTrace(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.job-trace.v1"
    contract: Literal["gefi.model.job-trace.v1"] = "gefi.model.job-trace.v1"

    trace_id: Identifier
    origin: Literal["captured", "synthetic"] = Field(
        description="Recorded from the real coordinator with synthetic jobs, or written by hand."
    )
    source_revisions: Annotated[tuple[GitSha, ...], Field(min_length=1)]
    job: Job
    events: Annotated[tuple[Event, ...], Field(min_length=1, max_length=2000)] = Field(
        description="In any order. The review sorts them by source and sequence."
    )

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len({event.event_id for event in self.events}) != len(self.events):
            raise ValueError("an event identifier is used twice")
        return self


class JobFinding(Model):
    code: Code
    event_id: Identifier | None = None
    rule: Code | None = Field(default=None, description="The refusal that the documented rules require.")
    detail: ShortText


class AttemptView(Model):
    attempt: Identifier
    fence: Whole
    worker: Identifier
    receipt: Identifier | None
    cost: int | None = Field(description="Whole minor units. Null if no cost is recorded, which is not zero.")


class Step(Model):
    event_id: Identifier
    authority: Authority
    kind: Literal["state_decision", "object_availability", "outside_fact", "claim"]
    action: Action
    outcome: Code
    stage_after: Stage | None


class Proposal(Model):
    """Something a person could do. Nothing here is ever carried out."""

    action: Code
    because: Code
    detail: ShortText
    executed: Literal[False] = False


class JobReview(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.job-review.v1"
    contract: Literal["gefi.model.job-review.v1"] = "gefi.model.job-review.v1"

    trace_id: Identifier
    trace_digest: Digest
    verdict: Literal["consistent", "incomplete", "contradicted"]
    stage: Stage | None
    accepted_receipt: Identifier | None
    deliveries: Annotated[int, Field(ge=0, le=1)] = Field(description="Results that a reader can get.")
    settlements: Annotated[int, Field(ge=0, le=1)]
    attempts: tuple[AttemptView, ...]
    currency: Currency | None
    cap: Whole | None
    recorded_cost: int
    adjustments: int
    timeline: tuple[Step, ...]
    findings: tuple[JobFinding, ...]
    uncertainties: tuple[JobFinding, ...]
    proposals: tuple[Proposal, ...]
    integration: Integration
    qualifies: Literal[False] = Field(default=False, description="A trace review never qualifies a platform.")

"""Replays the record of a job against the documented rules, and says what is established.

The rules are a second implementation of the product's coordinator, output store and spend cap. `cases/jobs` holds
traces recorded from the real ones, and tests check that both agree.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field
from typing import Literal

from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.errors import ContractError, ReasonCode
from gefi_model.profiles.operations.trace import (
    AUTHORITY,
    Action,
    AttemptView,
    Authority,
    Event,
    Job,
    JobFinding,
    JobReview,
    JobTrace,
    Proposal,
    Stage,
    Step,
    Usage,
)

NEXT: dict[Stage, tuple[Stage, ...]] = {
    Stage.PREPARING: (Stage.TRAINING, Stage.PROVING, Stage.EVALUATING),
    Stage.TRAINING: (Stage.PROVING, Stage.VERIFYING, Stage.EVALUATING),
    Stage.PROVING: (Stage.VERIFYING,),
    Stage.VERIFYING: (Stage.EVALUATING,),
    Stage.EVALUATING: (Stage.PUBLISHING,),
    Stage.PUBLISHING: (Stage.COMPLETED,),
}
ENDED = frozenset({Stage.COMPLETED, Stage.FAILED, Stage.CANCELED})
UNSEEN = frozenset(
    {
        "busy",
        "unavailable",
        "storage_unavailable",
        "refused",
        "job_policy_unavailable",
        "output_rights_unavailable",
        "not_found",
    }
)
"""Refusals over capacity, rights, budget or a failed service, which a trace does not hold. Refusing is always safe."""
Kind = Literal["state_decision", "object_availability", "outside_fact", "claim"]
KIND: dict[Authority, Kind] = {
    Authority.DATABASE: "state_decision",
    Authority.OBJECTS: "object_availability",
    Authority.WORKER: "claim",
}


def need[T](value: T | None) -> T:
    """The contract already requires the value for this action."""
    if value is None:
        raise ContractError(ReasonCode.MISSING_FIELD, "a record lacks a value that its action needs")
    return value


class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Cost:
    attempt: str
    reference: str
    amount: int
    currency: str
    amends: str | None


@dataclass
class State:
    job: Job
    outside: dict[str, Event]
    admitted: str | None = None
    stage: Stage | None = None
    attempts: list[Event] = field(default_factory=list)
    fence: int = 0
    worker: str | None = None
    lease_until: int | None = None
    started_at: int | None = None
    changed_at: int = 0
    pending: str | None = None
    pending_since: int = 0
    usage: Usage = field(default_factory=Usage)
    caps: list[Event] = field(default_factory=list)
    reserved: Event | None = None
    receipts: dict[str, Event] = field(default_factory=dict)
    accepted: str | None = None
    costs: list[Cost] = field(default_factory=list)
    late: list[Cost] = field(default_factory=list)
    settled: int | None = None
    gap: str | None = None
    """The refusal that applies unless an outside fact, missing from the trace, was there."""

    def copy(self) -> State:
        twin = copy(self)
        twin.gap = None
        twin.attempts, twin.caps = [*self.attempts], [*self.caps]
        twin.costs, twin.late, twin.receipts = [*self.costs], [*self.late], {**self.receipts}
        return twin

    @property
    def current(self) -> str | None:
        return self.attempts[-1].attempt if self.attempts else None

    def commit(self, event: Event, stage: Stage | None) -> None:
        if event.at < self.changed_at:
            raise Refused("time_moved_backwards")
        self.changed_at = event.at
        self.stage = stage
        if stage is Stage.QUEUED:
            self.pending, self.pending_since = event.issued, event.at

    def lease(self, event: Event) -> None:
        held = self.stage not in ENDED and self.lease_until is not None and event.at < self.lease_until
        if not held or event.worker != self.worker or event.fence != self.fence:
            raise Refused("stale_worker_lease")

    def funded(self, at: int) -> Event | None:
        """The approved cap that this job holds, or one that it may still take."""
        if self.reserved is not None:
            return None if self.settled is not None else self.reserved
        return next((cap for cap in self.caps if cap.expires_at is not None and at < cap.expires_at), None)

    def stopped(self, event: Event) -> None:
        fence = self.fence - 1 if self.stage is Stage.FAILED else self.fence
        if not any(
            fact.action is Action.STOPPED and fact.attempt == self.current and fact.fence == fence
            for fact in self.facts(event)
        ):
            self.gap = "worker_stop_unconfirmed"

    def facts(self, event: Event) -> list[Event]:
        found = [self.outside[name] for name in event.relies_on if name in self.outside]
        return [fact for fact in found if fact.source is AUTHORITY[fact.action] and fact.outcome == "accepted"]

    def exhausted(self, at: int) -> bool:
        return self.started_at is not None and at >= self.started_at + self.job.wall_ms


def _over(usage: Usage, ceilings: Usage) -> bool:
    return any(
        (getattr(usage, name) or 0) > limit
        for name in Usage.model_fields
        if (limit := getattr(ceilings, name)) is not None
    )


def _approve_cap(state: State, event: Event) -> None:
    if event.expires_at is not None and event.at >= event.expires_at:
        raise Refused("quote_expired")
    state.caps.append(event)


def _admit(state: State, event: Event) -> None:
    if state.admitted is not None:
        if event.digest != state.admitted:
            raise Refused("idempotency_conflict")
        return
    if event.digest != state.job.spec_digest or state.funded(event.at) is None:
        raise Refused("job_policy_unavailable")
    state.commit(event, Stage.QUEUED)
    state.admitted = event.digest


def _claim(state: State, event: Event) -> None:
    if state.stage is not Stage.QUEUED or event.message != state.pending:
        raise Refused("not_pending")
    if event.at >= state.pending_since + state.job.dispatch_deadline_ms:
        raise Refused("expired")
    if state.exhausted(event.at):
        state.commit(event, Stage.FAILED)
        raise Refused("not_pending")
    cap = state.funded(event.at)
    if cap is None:
        raise Refused("refused")
    used = {item.attempt for item in state.attempts}
    if event.attempt is None or event.attempt in used or event.parent != state.current:
        raise Refused("unavailable")
    state.commit(event, Stage.PREPARING)
    state.reserved = cap
    state.attempts.append(event)
    state.fence += 1
    state.worker = event.worker
    state.started_at = event.at if state.started_at is None else state.started_at
    state.lease_until = min(state.started_at + state.job.wall_ms, event.at + state.job.lease_ms)


def _redrive(state: State, event: Event) -> None:
    if state.stage is not Stage.QUEUED or event.message != state.pending:
        raise Refused("not_found")
    if event.at < state.pending_since + state.job.dispatch_deadline_ms:
        raise Refused("dispatch_not_expired")
    cap = state.funded(event.at)
    if cap is None:
        raise Refused("job_policy_unavailable")
    if len(state.attempts) >= state.job.max_attempts or state.exhausted(event.at):
        raise Refused("job_budget_exhausted")
    state.commit(event, Stage.QUEUED)
    state.reserved = cap  # At the pin the policy check itself reserves the funds, also without a slot.


def _heartbeat(state: State, event: Event) -> None:
    state.lease(event)
    if state.stage is Stage.CANCEL_REQUESTED:
        raise Refused("cancellation_requested")
    renewed = min(need(state.started_at) + state.job.wall_ms, event.at + state.job.lease_ms)
    if renewed > need(state.lease_until):
        state.commit(event, state.stage)
        state.lease_until = renewed


def _advance(state: State, event: Event) -> None:
    state.lease(event)
    stage = need(event.stage)
    if stage not in NEXT.get(need(state.stage), ()):
        raise Refused("invalid_job_transition")
    if event.stage is Stage.COMPLETED:
        receipt = state.receipts.get(event.receipt or "")
        if receipt is None or receipt.attempt != state.current:
            raise Refused("output_not_committed")
        state.stopped(event)
        state.commit(event, event.stage)
        state.accepted, state.worker, state.lease_until = receipt.receipt, None, None
        return
    state.commit(event, event.stage)


def _measure(state: State, event: Event) -> None:
    state.lease(event)
    before, seen = state.usage, need(event.usage)
    for name in Usage.model_fields:
        old, new = getattr(before, name), getattr(seen, name)
        if old is not None and new is not None and new < old:
            raise Refused("cost_cannot_decrease" if name == "cost_micros" else "measurements_cannot_decrease")
    total = Usage(
        **{n: getattr(before, n) if getattr(seen, n) is None else getattr(seen, n) for n in Usage.model_fields}
    )
    over = _over(total, state.job.ceilings)
    state.commit(event, Stage.FAILED if over else state.stage)
    state.usage = total
    state.fence += over


def _cancel(state: State, event: Event) -> None:
    if state.stage is None:
        raise Refused("not_found")
    if state.stage in ENDED or state.stage is Stage.CANCEL_REQUESTED:
        return
    state.commit(event, Stage.CANCELED if state.lease_until is None else Stage.CANCEL_REQUESTED)


def _release(state: State) -> None:
    state.worker, state.lease_until = None, None
    state.fence += 1


def _acknowledge(state: State, event: Event) -> None:
    state.lease(event)
    if state.stage is not Stage.CANCEL_REQUESTED:
        raise Refused("cancellation_not_requested")
    state.stopped(event)
    state.commit(event, Stage.CANCELED)
    _release(state)


def _recover(state: State, event: Event) -> None:
    if state.lease_until is None or event.at < state.lease_until:
        raise Refused("lease_not_expired")
    state.stopped(event)
    if state.stage is Stage.CANCEL_REQUESTED:
        after = Stage.CANCELED
    elif state.stage is Stage.FAILED or state.exhausted(event.at) or len(state.attempts) >= state.job.max_attempts:
        after = Stage.FAILED
    else:
        after = Stage.QUEUED
    state.commit(event, after)
    _release(state)


def _publish(state: State, event: Event) -> None:
    receipt = need(event.receipt)
    known = state.receipts.get(receipt)
    if known is not None and (known.attempt, known.digest) == (event.attempt, event.digest):
        return  # An exact retry after a lost answer.
    if known is not None:
        raise Refused("output_conflict")
    if event.attempt != state.current:
        raise Refused("stale_worker_lease")
    state.lease(event)
    if state.stage is Stage.CANCEL_REQUESTED:
        raise Refused("cancellation_requested")
    if any(other.attempt == event.attempt for other in state.receipts.values()):
        raise Refused("output_conflict")
    if not any(
        fact.action is Action.READ and (fact.attempt, fact.digest) == (event.attempt, event.digest)
        for fact in state.facts(event)
    ):
        state.gap = "output_unavailable"
    state.receipts[receipt] = event


def _record_cost(state: State, event: Event) -> None:
    entry = Cost(need(event.attempt), need(event.reference), need(event.amount), need(event.currency), event.amends)
    if state.reserved is None or entry.attempt not in {item.attempt for item in state.attempts}:
        raise Refused("not_found")
    known = [*state.costs, *state.late]
    same = next((other for other in known if other.reference == entry.reference), None)
    if same is not None:
        if same != entry:
            raise Refused("cost_conflict")
        return
    if entry.currency != state.reserved.currency:
        raise Refused("currency_mismatch")
    if entry.amends is None:
        if entry.amount < 0:
            raise Refused("negative_cost")
    else:
        if not any(
            (other.reference, other.amends, other.attempt) == (entry.amends, None, entry.attempt) for other in known
        ):
            raise Refused("amended_cost_unknown")
        chain = [other.amount for other in known if entry.amends in (other.reference, other.amends)]
        if sum(chain) + entry.amount < 0:
            raise Refused("negative_cost")
    (state.costs if state.settled is None else state.late).append(entry)


def _settle(state: State, _: Event) -> None:
    if state.settled is not None:
        return
    if state.reserved is None:
        raise Refused("not_found")
    if state.stage not in ENDED or state.lease_until is not None:
        raise Refused("worker_stop_unconfirmed")
    if {item.attempt for item in state.attempts} - {cost.attempt for cost in state.costs}:
        raise Refused("cost_unknown")
    state.settled = sum(cost.amount for cost in state.costs)


def _download(state: State, event: Event) -> None:
    if event.receipt not in state.receipts:
        raise Refused("not_found")
    if event.receipt != state.accepted:
        raise Refused("artifact_use_denied")


RULES: dict[Action, Callable[[State, Event], None]] = {
    Action.APPROVE_CAP: _approve_cap,
    Action.ADMIT: _admit,
    Action.CLAIM: _claim,
    Action.REDRIVE: _redrive,
    Action.HEARTBEAT: _heartbeat,
    Action.ADVANCE: _advance,
    Action.MEASURE: _measure,
    Action.CANCEL: _cancel,
    Action.ACKNOWLEDGE_CANCEL: _acknowledge,
    Action.RECOVER: _recover,
    Action.PUBLISH: _publish,
    Action.RECORD_COST: _record_cost,
    Action.SETTLE: _settle,
    Action.DOWNLOAD: _download,
}


@dataclass
class Notes:
    findings: list[JobFinding] = field(default_factory=list)
    open: list[JobFinding] = field(default_factory=list)

    def wrong(self, code: str, detail: str, event: Event | None = None, rule: str | None = None) -> None:
        name = event.event_id if event else None
        self.findings.append(JobFinding(code=code, event_id=name, rule=rule, detail=detail))

    def unknown(self, code: str, detail: str, event: Event | None = None) -> None:
        self.open.append(JobFinding(code=code, event_id=event.event_id if event else None, detail=detail))


def _records(trace: JobTrace, notes: Notes) -> dict[Authority, list[Event]]:
    """Each source's own order. Arrival order in the file means nothing."""
    found: dict[Authority, list[Event]] = {source: [] for source in Authority}
    for event in sorted(trace.events, key=lambda item: (item.sequence, item.event_id)):
        if event.source is not AUTHORITY[event.action]:
            notes.wrong("wrong_authority", f"{event.source} cannot decide {event.action}.", event)
        else:
            found[event.source].append(event)
    for source in Authority:
        numbers = sorted(event.sequence for event in trace.events if event.source is source)
        if len(set(numbers)) != len(numbers):
            notes.wrong("sequence_repeated", f"Two records of {source} have the same position.")
        elif numbers and numbers != list(range(len(numbers))):
            notes.unknown("record_gap", f"The record of {source} has a gap, so something is missing from it.")
    return found


def _differs(before: State, after: State, event: Event) -> str | None:
    """Values that an accepted record states about itself."""
    if event.action is Action.CLAIM and event.fence != after.fence:
        return "The recorded lease generation is not the next one."
    if event.action is Action.CLAIM and event.lease_until != after.lease_until:
        return "The recorded lease end is not the documented one."
    if event.action is Action.RECOVER and event.fence not in (None, before.fence + 1):
        return "The recorded lease generation is not the next one."
    if event.action is Action.SETTLE and event.amount != after.settled:
        return "The settled amount is not the sum of the recorded costs."
    if after.stage is Stage.QUEUED and after.changed_at != before.changed_at and event.issued is None:
        return "The job is queued again, but no dispatch reference is recorded."
    return None


def _decide(state: State, event: Event, notes: Notes) -> State:
    """The state after one recorded decision. An unsafe acceptance is reported and never applied."""
    after, taken = state.copy(), event.outcome == "accepted"
    try:
        RULES[event.action](after, event)
    except Refused as refusal:
        if taken:
            notes.wrong("accepted_despite_rule", "Accepted, although the rules refuse it.", event, refusal.code)
        elif event.outcome != refusal.code and event.outcome not in UNSEEN:
            notes.wrong("refusal_reason_differs", f"Recorded {event.outcome}.", event, refusal.code)
        return after  # A claim after the wall limit is refused and still ends the job.
    if not taken:
        if event.outcome not in UNSEEN | {after.gap}:
            notes.wrong("refused_without_rule", f"Recorded {event.outcome}, but the rules allow it.", event)
        return state
    if after.gap is not None:
        notes.unknown("evidence_missing", f"Accepted, but nothing here rules out {after.gap}.", event)
    if event.action is Action.REDRIVE and state.reserved is None:
        notes.unknown("funds_held_without_slot", "The redrive reserved the cap, and no worker has the job.", event)
    if (detail := _differs(state, after, event)) is not None:
        notes.wrong("state_differs", detail, event)
    return after


def _placement(records: dict[Authority, list[Event]], notes: Notes) -> None:
    approved = {event.region for event in records[Authority.PLACEMENT] if event.outcome == "accepted"}
    if not approved:
        notes.unknown("location_approval_missing", "Nobody with that authority approved a region.")
        return
    for event in records[Authority.OBJECTS]:
        if event.action is Action.CREATED and event.outcome == "accepted" and event.region not in approved:
            notes.wrong("location_not_approved", f"Stored in {event.region}, which is not approved.", event)


def _objects(state: State, records: dict[Authority, list[Event]], notes: Notes) -> bool:
    """Whether the accepted result can be read. A database row alone does not show that."""
    stored: dict[tuple[str | None, str | None], Event | None] = {}
    for event in records[Authority.OBJECTS]:
        if event.outcome == "accepted":
            stored[(event.attempt, event.digest)] = None if event.action is Action.REMOVED else event
    published = {(item.attempt, item.digest) for item in state.receipts.values()}
    for key, last in stored.items():
        if last is not None and key not in published:
            notes.unknown("object_unreferenced", "Stored, but no receipt refers to it.", last)
    if state.accepted is None:
        return False
    receipt = state.receipts[state.accepted]
    key = (receipt.attempt, receipt.digest)
    if key not in stored:
        notes.unknown("object_unobserved", "Accepted, but the object store has no record of the bytes.", receipt)
    elif stored[key] is None:
        notes.wrong("output_removed", "The accepted result was removed from the object store.", receipt)
    return stored.get(key) is not None


def _costs(state: State, records: dict[Authority, list[Event]], notes: Notes) -> None:
    known = {cost.reference: cost for cost in [*state.costs, *state.late]}
    for event in records[Authority.PROVIDER]:
        cost = known.get(event.reference or "")
        if cost is None:
            notes.unknown("cost_unrecorded", "Invoiced, but not in the job's record.", event)
        elif (cost.attempt, cost.amount, cost.currency) != (event.attempt, event.amount, event.currency):
            notes.wrong("invoice_differs", "The invoice and the job's record disagree.", event)
    for item in state.attempts:
        if item.attempt not in {cost.attempt for cost in known.values()}:
            notes.unknown("cost_unknown", f"No cost is recorded for {item.attempt}. It is not zero.", item)
    if state.reserved is None:
        return
    if state.settled is None:
        notes.unknown("settlement_pending", "The whole cap stays reserved until the job is settled.")
    if sum(cost.amount for cost in known.values()) > (state.reserved.amount or 0):
        notes.unknown("cost_over_cap", "The recorded costs are above the approved cap.")


PROPOSALS: dict[str, tuple[str, str]] = {
    "accepted_despite_rule": ("hold_and_review", "Stop using this job's result until a person has read the record."),
    "output_removed": (
        "restore_object",
        "Restore the bytes from a copy with the same digest, or withdraw the receipt.",
    ),
    "location_not_approved": ("hold_and_review", "Do not serve or move the object until its location is decided."),
    "invoice_differs": ("reconcile_cost", "Record a correction that names the entry it amends. Never edit the entry."),
    "object_unreferenced": ("remove_after_grace", "Remove it after the grace period, unless a hold covers it."),
    "cost_unrecorded": ("record_cost", "Record it against its attempt. After settlement it is an adjustment."),
    "settlement_pending": ("settle_after_stop", "Settle once the job has ended and every attempt has a cost."),
    "cost_over_cap": ("ask_budget_owner", "Ask the budget owner. The cap was approved for less."),
    "location_approval_missing": ("ask_placement_owner", "Ask for a region decision before any result is used."),
    "lease_open": ("confirm_stop_then_recover", "After expiry, confirm that the worker stopped, then recover the job."),
}


def _review(trace: JobTrace, notes: Notes) -> tuple[State, bool, tuple[Step, ...]]:
    records = _records(trace, notes)
    outside = {
        event.event_id: event
        for source, events in records.items()
        for event in events
        if source not in (Authority.DATABASE, Authority.WORKER) and event.outcome == "accepted"
    }
    state, steps = State(trace.job, outside), []
    for source, events in records.items():
        for event in events:
            stage = None
            if source is Authority.DATABASE:
                state = _decide(state, event, notes)
                stage = state.stage
                if set(event.relies_on) - set(outside):
                    notes.unknown("evidence_unknown", "It names an outside fact that the trace does not hold.", event)
            steps.append(
                Step(
                    event_id=event.event_id, authority=source, kind=KIND.get(source, "outside_fact"),
                    action=event.action, outcome=event.outcome, stage_after=stage,
                )
            )  # fmt: skip
    _placement(records, notes)
    readable = _objects(state, records, notes)
    _costs(state, records, notes)
    if state.lease_until is not None:
        notes.unknown("lease_open", "A worker may still be running. Only its supervisor can say that it stopped.")
    elif state.stage not in ENDED:
        notes.unknown("job_open", "The job has not ended.")
    published = {receipt.attempt for receipt in state.receipts.values()}
    for event in records[Authority.WORKER]:
        if event.attempt not in published:
            notes.unknown(
                "worker_claim_unconfirmed", "A worker says so, and nothing with authority confirms it.", event
            )
    return state, readable, tuple(steps)


def review(trace: JobTrace) -> JobReview:
    notes = Notes()
    state, readable, steps = _review(trace, notes)
    known = [*state.costs, *state.late]
    attempts = []
    for item in state.attempts:
        amounts = [cost.amount for cost in known if cost.attempt == item.attempt]
        receipt = next((r.receipt for r in state.receipts.values() if r.attempt == item.attempt), None)
        attempts.append(
            AttemptView(
                attempt=need(item.attempt), fence=need(item.fence), worker=need(item.worker), receipt=receipt,
                cost=sum(amounts) if amounts else None,
            )
        )  # fmt: skip
    codes = dict.fromkeys(note.code for note in [*notes.findings, *notes.open])
    proposals = [
        Proposal(action=PROPOSALS[code][0], because=code, detail=PROPOSALS[code][1])
        for code in codes
        if code in PROPOSALS
    ]
    return JobReview(
        trace_id=trace.trace_id,
        trace_digest=digest(trace.to_wire()),
        verdict="contradicted" if notes.findings else "incomplete" if notes.open else "consistent",
        stage=state.stage,
        accepted_receipt=state.accepted,
        deliveries=int(readable),
        settlements=int(state.settled is not None),
        attempts=tuple(attempts),
        currency=state.reserved.currency if state.reserved else None,
        cap=state.reserved.amount if state.reserved else None,
        recorded_cost=sum(cost.amount for cost in state.costs),
        adjustments=sum(cost.amount for cost in state.late),
        timeline=steps,
        findings=tuple(notes.findings),
        uncertainties=tuple(notes.open),
        proposals=tuple(proposals),
        integration=Integration.MOCK,  # The queue, supervisor and object store of every trace so far are stand-ins.
    )

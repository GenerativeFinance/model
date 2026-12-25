"""Contracts of the operating framework. Null always means not measured or not known, which is never zero."""

from __future__ import annotations

import re
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Contract,
    Count,
    Digest,
    GitSha,
    Identifier,
    Integration,
    Model,
    Positive,
    Timestamp,
    inconsistent,
    require_order,
    require_unique,
)

Repo = Literal["GenerativeFinance/model", "GenerativeFinance/gefi"]
"""The approved scope. Another repository needs a policy decision and a new contract version, not a setting."""

Outcome = Literal["succeeded", "failed", "cancelled", "timed_out", "refused", "lost"]


class Correlation(Model):
    """Ties an event to one try at one task. `run_id` is unique; `attempt` counts within a task and role."""

    repo: Repo
    task_id: Identifier
    run_id: Identifier
    attempt: Positive


class AttemptStarted(Model):
    kind: Literal["attempt_started"] = "attempt_started"
    role: Identifier
    model_id: Identifier | None = Field(description="Null when no model takes part.")
    build: GitSha = Field(description="Commit of the assistant's own code.")
    binding: Digest = Field(description="Digest of the exact task, base and inputs. A checkpoint counts only for it.")
    reserved_machine_ms: Count
    reserved_hosted_microusd: Count
    hosted_approval: Identifier | None
    trust_entries: Count = Field(description="Length of the trust register when the run began.")


class Checkpoint(Model):
    kind: Literal["checkpoint"] = "checkpoint"
    stage: Identifier
    state_digest: Digest


class Usage(Model):
    queue_ms: Count | None = None
    inference_ms: Count | None = None
    test_ms: Count | None = None
    machine_ms: Count | None = Field(default=None, description="Time during which the host was held.")
    energy_mj: Count | None = Field(default=None, description="Millijoules, measured. Never an estimate.")
    hosted_microusd: Count | None = Field(default=None, description="Billed hosted use. A local run states 0.")


class AttemptFinished(Model):
    kind: Literal["attempt_finished"] = "attempt_finished"
    outcome: Outcome
    usage: Usage


class Reviewed(Model):
    kind: Literal["reviewed"] = "reviewed"
    verdict: Literal["approved", "rejected", "inconclusive"]
    receipt_digest: Digest
    reviewer_ms: Count | None


class TaskClosed(Model):
    """The one final decision about a task. Only a person accepts; the digest names that decision."""

    kind: Literal["task_closed"] = "task_closed"
    decision: Literal["accepted", "rejected", "abandoned"]
    decision_digest: Digest


class Halted(Model):
    kind: Literal["halted"] = "halted"
    cause: Literal["operator", "shutdown", "stale_worker", "limit", "integrity", "restore"]
    runs_closed: Count


class RetentionApplied(Model):
    kind: Literal["retention_applied"] = "retention_applied"
    removed_through: Positive
    removed_head: Digest


class Restored(Model):
    kind: Literal["restored"] = "restored"
    manifest_digest: Digest
    withdrawals_replayed: Count


Body = Annotated[
    AttemptStarted | Checkpoint | AttemptFinished | Reviewed | TaskClosed | Halted | RetentionApplied | Restored,
    Field(discriminator="kind"),
]
_SYSTEM = ("halted", "retention_applied", "restored")


class OpsEvent(Contract):
    """One entry of the event ledger. It has no field for free text, so no prompt or output can enter it."""

    CONTRACT: ClassVar[str] = "gefi.model.ops-event.v1"
    contract: Literal["gefi.model.ops-event.v1"] = "gefi.model.ops-event.v1"

    seq: Positive
    previous: Digest | None
    at: Timestamp
    correlation: Correlation | None = Field(description="Null only for events about the whole system.")
    integration: Integration
    body: Body

    @model_validator(mode="after")
    def _scope(self) -> Self:
        if (self.correlation is None) != (self.body.kind in _SYSTEM):
            raise inconsistent("a run event needs a correlation, and a system event has none")
        return self


class OpsLimits(Contract):
    """What may run without asking again. It counts only inside an operator's signature. There are no defaults."""

    CONTRACT: ClassVar[str] = "gefi.model.ops-limits.v1"
    contract: Literal["gefi.model.ops-limits.v1"] = "gefi.model.ops-limits.v1"

    limits_id: Identifier
    max_attempts: Annotated[int, Field(ge=1, le=3)]
    machine_ms_per_day: Count
    hosted_microusd_per_day: Count
    hosted_approval: Identifier | None = Field(description="Null forbids hosted use, whatever the amount.")
    stale_after_seconds: Annotated[int, Field(ge=1, le=86_400)]
    retention_days: Annotated[int, Field(ge=1, le=3_650)]
    max_state_bytes: Positive
    issued_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        require_order(self.issued_at, self.expires_at, "approval")
        if self.hosted_approval is None and self.hosted_microusd_per_day:
            raise inconsistent("a hosted amount needs a hosted approval")
        return self


class CostRates(Contract):
    """Prices for a scorecard. A null rate leaves that cost missing. Nothing is estimated in its place."""

    CONTRACT: ClassVar[str] = "gefi.model.cost-rates.v1"
    contract: Literal["gefi.model.cost-rates.v1"] = "gefi.model.cost-rates.v1"

    currency: Literal["USD"] = "USD"
    energy_microusd_per_kwh: Count | None
    machine_microusd_per_hour: Count | None = Field(description="Purchase price spread over the planned hours of use.")
    reviewer_microusd_per_hour: Count | None
    source: Identifier = Field(description="Who set the rates and when, as a reference.")


class Total(Model):
    """A sum over what was measured, and how many values were not."""

    known: Count
    missing: Count


class Cost(Model):
    microusd: Count | None = Field(description="Rounded up to a whole millionth. Null when any part is missing.")
    missing: tuple[Literal["energy", "machine", "reviewer", "hosted"], ...]


class Score(Model):
    dimension: Literal["all", "task", "model", "role", "build"]
    key: Identifier
    tasks: Count
    accepted_tasks: Count = Field(description="Accepted tasks in which this group took part. Groups may overlap.")
    attempts: Count
    unsuccessful_attempts: Count
    open_attempts: Count
    queue_ms: Total
    inference_ms: Total
    test_ms: Total
    machine_ms: Total
    review_ms: Total
    energy_mj: Total
    hosted_microusd: Total
    cost: Cost


class Scorecard(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.ops-scorecard.v1"
    contract: Literal["gefi.model.ops-scorecard.v1"] = "gefi.model.ops-scorecard.v1"

    integration: Integration
    events: Count
    first_seq: Positive = Field(description="Above 1 when retention removed older events. Totals start here.")
    head: Digest | None
    rates_digest: Digest | None
    rows: Annotated[tuple[Score, ...], Field(min_length=1)]
    cost_per_accepted_task: Count | None = Field(description="Microusd, rounded up, with every failed try included.")
    unit_cost_unavailable: Literal["no_accepted_task", "cost_incomplete"] | None

    @model_validator(mode="after")
    def _honest(self) -> Self:
        if (self.cost_per_accepted_task is None) != (self.unit_cost_unavailable is not None):
            raise inconsistent("a missing unit cost needs its reason")
        return self


class Withdrawn(Model):
    """What may never be used again, by identity only."""

    kind: Literal["withdrawn"] = "withdrawn"
    system: Literal["authority", "backup", "research", "repository", "task_memory", "experience", "routes"] = Field(
        description="The store that holds it. A closed list: a misspelt name could never be checked or taken back."
    )
    node: Identifier = Field(description="What it is there: grant, source, claim, lesson and so on.")
    identity: Identifier

    @model_validator(mode="after")
    def _digest(self) -> Self:
        if self.system in ("authority", "backup") and not re.fullmatch(r"[0-9a-f]{64}", self.identity):
            raise inconsistent("a grant or a backup is named by its digest")
        return self


class EpochSeen(Model):
    """A policy epoch that was in use. A restore must go past it, or used approvals would work again."""

    kind: Literal["epoch_seen"] = "epoch_seen"
    epoch: Positive


class TrustEntry(Contract):
    """One entry of the trust register, which lies outside every backup and only ever grows."""

    CONTRACT: ClassVar[str] = "gefi.model.trust-entry.v1"
    contract: Literal["gefi.model.trust-entry.v1"] = "gefi.model.trust-entry.v1"

    seq: Positive
    previous: Digest | None
    at: Timestamp
    item: Annotated[Withdrawn | EpochSeen, Field(discriminator="kind")]
    actor: Identifier
    reason: Identifier


class TableState(Model):
    name: Identifier
    rows: Count


class ComponentState(Model):
    name: Identifier
    sha256: Digest
    bytes: Positive
    application_id: Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]
    user_version: Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]
    schema_sha256: Digest
    tables: Annotated[tuple[TableState, ...], Field(max_length=200)]


class BackupManifest(Contract):
    """Its digest is the identity of the generation. Note that digest outside the backup."""

    CONTRACT: ClassVar[str] = "gefi.model.backup-manifest.v1"
    contract: Literal["gefi.model.backup-manifest.v1"] = "gefi.model.backup-manifest.v1"

    created_at: Timestamp
    created_by: Identifier
    build: GitSha
    policy_epoch: Positive
    trust_entries: Count = Field(description="Length of the trust register at the time of the backup.")
    trust_head: Digest | None
    components: Annotated[tuple[ComponentState, ...], Field(min_length=1, max_length=16)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        require_unique([c.name for c in self.components], "component")
        return self


class Check(Model):
    name: Identifier
    status: Literal["ok", "failed", "unknown"]
    code: Identifier | None = None

    @model_validator(mode="after")
    def _reason(self) -> Self:
        if (self.status == "ok") != (self.code is None):
            raise inconsistent("a check that is not ok needs its code")
        return self


class HealthReport(Contract):
    """`ready` may start work. `read_only` may answer from checked state. `stopped` may do neither."""

    CONTRACT: ClassVar[str] = "gefi.model.health-report.v1"
    contract: Literal["gefi.model.health-report.v1"] = "gefi.model.health-report.v1"

    at: Timestamp
    mode: Literal["ready", "read_only", "stopped"]
    checks: Annotated[tuple[Check, ...], Field(min_length=1)]


class RestoreReceipt(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.restore-receipt.v1"
    contract: Literal["gefi.model.restore-receipt.v1"] = "gefi.model.restore-receipt.v1"

    manifest_digest: Digest
    restored_by: Identifier
    backup_created_by: Identifier
    restored_at: Timestamp
    backup_age_seconds: Count
    recovery_ms: Count = Field(description="Measured once, here. It is not a promise.")
    trust_entries_after_backup: Count
    withdrawals_replayed: Count
    minimum_epoch: Positive
    integration: Integration
    checks: Annotated[tuple[Check, ...], Field(min_length=1)]
    omitted: tuple[Identifier, ...] = Field(description="Knowledge stores that the operator left out.")

    @model_validator(mode="after")
    def _gate(self) -> Self:
        if any(check.status != "ok" for check in self.checks):
            raise inconsistent("a restore with a failed check leaves nothing, so it has no receipt")
        return self

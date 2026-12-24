"""ExecutionReceipt.v1, ReviewReceipt.v1 and QualificationReceipt.v1.

Receipts bind digests. They are tamper-evident only when compared with an independently held digest: nothing here
is a signature, and a receipt that parses is not thereby authentic.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    CodedValueError,
    Contract,
    Count,
    Digest,
    EvidenceClass,
    FailureReason,
    GitSha,
    Identifier,
    Integration,
    Model,
    ModelIdentity,
    Positive,
    Principal,
    RepoName,
    ResourceUsage,
    ShortText,
    TestOutcome,
    Timestamp,
    ToolchainEntry,
    inconsistent,
    require_order,
    require_unique,
)
from gefi_model.contracts.evidence import EvidenceReference
from gefi_model.errors import ReasonCode

_REAL = (EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED)


class CandidateBinding(Model):
    """The exact thing that was executed, reviewed or approved. Any changed byte is a different candidate."""

    task_digest: Digest
    plan_digest: Digest
    repo: RepoName
    base_sha: GitSha
    patch_digest: Digest
    test_manifest_digest: Digest


class Isolation(Model):
    """What contained the execution. `enforced` is false when containment was assumed, not verified."""

    profile: Identifier
    network: Literal["denied", "allowed", "unknown"]
    enforced: bool


class ExecutionReceipt(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.execution-receipt.v1"
    contract: Literal["gefi.model.execution-receipt.v1"] = "gefi.model.execution-receipt.v1"

    receipt_id: Identifier
    candidate: CandidateBinding
    purpose: Literal["baseline", "candidate", "replay", "control"]
    request_digest: Digest
    result_digest: Digest
    actor: Principal
    attempt: Positive
    fencing_token: Positive
    toolchain: Annotated[tuple[ToolchainEntry, ...], Field(min_length=1, max_length=64)]
    model: ModelIdentity | None = Field(default=None, description="Null when no model took part.")
    prompt_digest: Digest | None = None
    exposed_to_fix: bool = Field(default=False, description="True if the proposer could have seen the reference fix.")
    isolation: Isolation
    status: Literal["passed", "failed", "refused", "timed_out", "cancelled", "unavailable"]
    failure: FailureReason | None = None
    tests: Annotated[tuple[TestOutcome, ...], Field(max_length=10_000)] = ()
    usage: ResourceUsage
    evidence_class: EvidenceClass
    integration: Integration
    started_at: Timestamp
    finished_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.status == "passed") != (self.failure is None):
            raise inconsistent("failure is required exactly when the status is not passed")
        if self.status == "passed" and (
            not self.tests or any(t.outcome not in ("passed", "skipped") for t in self.tests)
        ):
            raise inconsistent("a passed receipt needs tests, none of them failed or not run")
        if self.status == "passed" and not any(t.outcome == "passed" for t in self.tests):
            raise inconsistent("a passed receipt needs at least one passed test")
        if self.integration is Integration.MOCK and self.evidence_class in _REAL:
            raise inconsistent("a mock execution cannot claim real evidence")
        if (self.model is None) != (self.prompt_digest is None):
            raise inconsistent("model and prompt_digest go together")
        require_unique([t.test_id for t in self.tests], "test_id")
        require_order(self.started_at, self.finished_at, "execution")
        return self


class ReviewReceipt(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.review-receipt.v1"
    contract: Literal["gefi.model.review-receipt.v1"] = "gefi.model.review-receipt.v1"

    receipt_id: Identifier
    kind: Literal["independent_replay", "specialist", "human"]
    candidate: CandidateBinding
    execution_receipt_digest: Digest = Field(description="The writer's execution under review.")
    replay_receipt_digest: Digest | None = Field(
        default=None, description="The reviewer's own execution, from clean bytes."
    )
    proposer: Principal
    reviewer: Principal
    verdict: Literal["approved", "rejected", "inconclusive"]
    reasons: Annotated[tuple[FailureReason, ...], Field(max_length=64)] = ()
    finding_digests: Annotated[tuple[Digest, ...], Field(max_length=1000)] = ()
    integration: Integration
    reviewed_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _independent(self) -> Self:
        if self.reviewer.id.casefold() == self.proposer.id.casefold():
            raise CodedValueError(ReasonCode.SELF_REVIEW, "the proposer cannot review its own candidate")
        if (self.kind == "human") != (self.reviewer.kind == "human"):
            raise inconsistent("a human review needs a human reviewer, and only that kind")
        if (self.verdict == "approved") == bool(self.reasons):
            raise inconsistent("reasons are required exactly when the verdict is not approved")
        if self.kind == "independent_replay" and self.verdict == "approved":
            if self.replay_receipt_digest is None:
                raise inconsistent("an approved replay needs the reviewer's own execution receipt")
            if self.replay_receipt_digest == self.execution_receipt_digest:
                raise inconsistent("the writer's receipt cannot stand in for the replay")
        require_order(self.reviewed_at, self.expires_at, "review")
        return self


class QualificationSubject(Model):
    kind: Literal["model", "tool", "executor", "evaluator", "specialist", "workflow"]
    id: Identifier
    digest: Digest = Field(description="Digest of the exact configuration that was qualified.")


class Metric(Model):
    """A ratio kept as integers. A zero denominator means not measured, never 100%."""

    name: Identifier
    numerator: Count
    denominator: Count

    @model_validator(mode="after")
    def _ratio(self) -> Self:
        if self.numerator > self.denominator:
            raise inconsistent("a metric numerator cannot exceed its denominator")
        return self


class QualificationReceipt(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.qualification-receipt.v1"
    contract: Literal["gefi.model.qualification-receipt.v1"] = "gefi.model.qualification-receipt.v1"

    receipt_id: Identifier
    subject: QualificationSubject
    owner: Principal
    evaluator: Principal
    suite_id: Identifier
    suite_digest: Digest
    outcome: Literal["qualified", "not_qualified", "inconclusive"]
    metrics: Annotated[tuple[Metric, ...], Field(max_length=256)] = ()
    blockers: Annotated[tuple[FailureReason, ...], Field(max_length=64)] = ()
    limits: Annotated[tuple[ShortText, ...], Field(max_length=64)] = ()
    evidence: Annotated[tuple[EvidenceReference, ...], Field(max_length=256)] = ()
    evidence_class: EvidenceClass
    integration: Integration
    valid_from: Timestamp
    valid_until: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.evaluator.id.casefold() == self.owner.id.casefold():
            raise CodedValueError(ReasonCode.SELF_REVIEW, "the owner cannot qualify its own subject")
        if self.outcome == "qualified":
            if self.integration is Integration.MOCK:
                raise inconsistent("a mock run cannot qualify anything")
            if self.blockers:
                raise inconsistent("a qualified subject has no open blockers")
            if not any(m.denominator for m in self.metrics):
                raise inconsistent("a qualified subject needs at least one measured metric")
            if self.evidence_class not in (*_REAL, EvidenceClass.SYNTHETIC_BENCHMARK):
                raise inconsistent("this evidence class cannot support qualification")
        elif not self.blockers:
            raise inconsistent("state the blockers when the subject is not qualified")
        if self.integration is Integration.MOCK and self.evidence_class in _REAL:
            raise inconsistent("a mock run cannot claim real evidence")
        require_unique([m.name for m in self.metrics], "metric")
        require_order(self.valid_from, self.valid_until, "qualification")
        return self

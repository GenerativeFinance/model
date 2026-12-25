"""Documents the controller writes. They are contracts too, so they parse and digest like the core ones."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import Field

from gefi_model.contracts import (
    CandidateBinding,
    Contract,
    ExecutionReceipt,
    FailureReason,
    Integration,
    ModelIdentity,
    Plan,
    Principal,
    ReviewReceipt,
    Task,
)
from gefi_model.contracts.common import Digest, GitSha, Identifier, Positive, RepoPath, ShortText, Timestamp
from gefi_model.ports import TestManifest


class Authorization(Contract):
    """A person's permission to work on one exact plan with one exact set of tests."""

    CONTRACT: ClassVar[str] = "gefi.model.authorization.v1"
    contract: Literal["gefi.model.authorization.v1"] = "gefi.model.authorization.v1"

    task_id: Identifier
    task_digest: Digest
    plan_digest: Digest
    test_manifest_digest: Digest
    base_sha: GitSha
    authorized_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    authorized_at: Timestamp
    expires_at: Timestamp


class Proposal(Contract):
    """A frozen candidate and how it was made."""

    CONTRACT: ClassVar[str] = "gefi.model.proposal.v1"
    contract: Literal["gefi.model.proposal.v1"] = "gefi.model.proposal.v1"

    candidate: CandidateBinding
    attempt: Positive
    fencing_token: Positive
    proposer: Principal
    changed_paths: tuple[RepoPath, ...]
    model: ModelIdentity | None
    prompt_digest: Digest | None
    exposed_to_fix: bool
    integration: Integration
    proposed_at: Timestamp


class ReviewPacket(Contract):
    """Everything a person needs to decide. It is a local file: nothing is posted anywhere."""

    CONTRACT: ClassVar[str] = "gefi.model.review-packet.v1"
    contract: Literal["gefi.model.review-packet.v1"] = "gefi.model.review-packet.v1"

    task: Task
    plan: Plan
    test_manifest: TestManifest
    authorization: Authorization
    proposal: Proposal
    execution: ExecutionReceipt
    replay: ExecutionReceipt
    review: ReviewReceipt
    failed_attempts: Annotated[tuple[FailureReason, ...], Field(max_length=100)]
    integration: Integration = Field(description="`mock` if any component that took part was a mock.")
    qualification_blockers: Annotated[tuple[FailureReason, ...], Field(max_length=100)]
    created_at: Timestamp
    expires_at: Timestamp


class Decision(Contract):
    """A person's final answer about one exact packet. Accepting permits no push, merge or deployment."""

    CONTRACT: ClassVar[str] = "gefi.model.decision.v1"
    contract: Literal["gefi.model.decision.v1"] = "gefi.model.decision.v1"

    task_id: Identifier
    packet_digest: Digest
    candidate: CandidateBinding
    decided_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    verdict: Literal["accepted", "rejected"]
    reason: ShortText
    integration: Integration
    decided_at: Timestamp


CONTROLLER_CONTRACTS: tuple[type[Contract], ...] = (Authorization, Proposal, ReviewPacket, Decision)

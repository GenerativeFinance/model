"""Documents the controller writes. They are contracts too, so they parse and digest like the core ones."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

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
from gefi_model.contracts.common import (
    Digest,
    GitSha,
    Identifier,
    Model,
    Positive,
    RepoName,
    RepoPath,
    ShortText,
    Timestamp,
    require_order,
    require_unique,
)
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


class InfrastructureTool(Model):
    """One tool of the connector, and the capability under which the controller may ask for it."""

    name: Identifier
    capability: Literal["infra_read", "infra_plan"]


class InfrastructureGrant(Contract):
    """An operator lets one agent ask one connector profile a limited number of questions, for one plan step.

    It widens nothing at the connector. The connector's own policy decides every call again, and may refuse all of them.
    """

    CONTRACT: ClassVar[str] = "gefi.model.infrastructure-grant.v1"
    contract: Literal["gefi.model.infrastructure-grant.v1"] = "gefi.model.infrastructure-grant.v1"

    task_id: Identifier
    task_digest: Digest
    plan_digest: Digest
    step_id: Identifier
    principal: Principal
    profile: Identifier = Field(description="Project profile at the connector.")
    environment: Literal["dev", "staging", "prod"]
    tools: Annotated[tuple[InfrastructureTool, ...], Field(min_length=1, max_length=32)]
    max_calls: Annotated[int, Field(ge=1, le=200)]
    fencing_token: Positive = Field(description="Higher for each newer grant of any task.")
    granted_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    granted_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        require_unique([tool.name for tool in self.tools], "tool")
        require_order(self.granted_at, self.expires_at, "grant")
        return self


class PublicationPermit(Contract):
    """An operator lets one exact packet become a draft pull request in one repository. It permits nothing after that:
    marking it ready, approving and merging are steps of a person at the forge."""

    CONTRACT: ClassVar[str] = "gefi.model.publication-permit.v1"
    contract: Literal["gefi.model.publication-permit.v1"] = "gefi.model.publication-permit.v1"

    task_id: Identifier
    packet_digest: Digest
    repo: RepoName
    base_branch: Identifier
    permitted_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    permitted_at: Timestamp
    expires_at: Timestamp


class Feedback(Contract):
    """What reviewers and checks said about one published commit. The words of others are counted, never obeyed."""

    CONTRACT: ClassVar[str] = "gefi.model.pull-feedback.v1"
    contract: Literal["gefi.model.pull-feedback.v1"] = "gefi.model.pull-feedback.v1"

    task_id: Identifier
    pull_number: Positive
    head_sha: GitSha
    outcome: Literal["waiting", "revise", "person_decides"]
    failed_checks: Annotated[tuple[FailureReason, ...], Field(max_length=100)]
    pending_checks: Annotated[tuple[ShortText, ...], Field(max_length=100)]
    changes_requested_by: Annotated[tuple[ShortText, ...], Field(max_length=100)]
    independent_approvals: Annotated[int, Field(ge=0)]
    integration: Integration
    read_at: Timestamp


CONTROLLER_CONTRACTS: tuple[type[Contract], ...] = (
    Authorization,
    Proposal,
    ReviewPacket,
    Decision,
    InfrastructureGrant,
    PublicationPermit,
    Feedback,
)

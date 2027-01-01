"""Documents the controller writes. They are contracts too, so they parse and digest like the core ones."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import (
    CandidateBinding,
    Capability,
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
    Count,
    DataClass,
    Digest,
    GitSha,
    Identifier,
    LongText,
    Model,
    Positive,
    RepoName,
    RepoPath,
    ShortText,
    Timestamp,
    inconsistent,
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
    model: ModelIdentity | None = Field(
        default=None, description="The one model whose patches are allowed. Without it, no real model may propose."
    )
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


class RequiredCheck(Model):
    """One check that has to pass, and who may report it. Without the source, any app could use the same name."""

    name: ShortText
    source: Annotated[str, Field(pattern=r"^(app|account):[1-9][0-9]{0,18}$")]
    workflow: RepoPath | None = None
    event: Annotated[str, Field(pattern=r"^[a-z_]{1,64}$")] | None = None


class CheckPolicy(Contract):
    """The checks that an owner wants to see for one branch of one repository. It is written by a person and compared
    with nothing: whether the settings at the forge say the same is not known here."""

    CONTRACT: ClassVar[str] = "gefi.model.check-policy.v1"
    contract: Literal["gefi.model.check-policy.v1"] = "gefi.model.check-policy.v1"

    repo: RepoName
    base_branch: Identifier
    revision: Positive
    required: Annotated[tuple[RequiredCheck, ...], Field(min_length=1, max_length=100)]
    set_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    set_at: Timestamp

    @model_validator(mode="after")
    def _by_a_person(self) -> Self:
        if self.set_by.kind != "human":
            raise inconsistent("a person sets the required checks")
        require_unique([f"{c.name}|{c.source}|{c.workflow}|{c.event}" for c in self.required], "required check")
        return self


class CheckResult(Model):
    """What is known about one required check. Only `passed` is a pass."""

    name: ShortText
    source: ShortText
    status: Literal["passed", "failed", "pending", "skipped", "canceled", "unavailable", "missing", "ambiguous"]
    reason: Identifier
    check_id: Count
    workflow: ShortText | None
    run_id: Count
    attempt: Count


class Feedback(Contract):
    """What reviewers and checks said about one published commit. The words of others are counted, never obeyed.

    It informs a person. No outcome approves, merges or releases anything."""

    CONTRACT: ClassVar[str] = "gefi.model.pull-feedback.v2"
    contract: Literal["gefi.model.pull-feedback.v2"] = "gefi.model.pull-feedback.v2"

    task_id: Identifier
    repo: RepoName
    base_branch: Identifier
    pull_number: Positive
    head_sha: GitSha
    outcome: Literal["waiting", "revise", "person_decides"]
    policy_digest: Digest | None
    checks: Annotated[tuple[CheckResult, ...], Field(max_length=100)]
    """One for each required check, in the order of the policy."""
    other_failures: Annotated[tuple[ShortText, ...], Field(max_length=100)]
    """Checks that failed and that nobody requires. They are shown and lead to nothing."""
    unread: Annotated[tuple[Identifier, ...], Field(max_length=10)]
    """What could not be read to its end, and why."""
    requests: Count
    failed_checks: Annotated[tuple[FailureReason, ...], Field(max_length=100)]
    changes_requested_by: Annotated[tuple[ShortText, ...], Field(max_length=100)]
    independent_approvals: Annotated[int, Field(ge=0)]
    approved_by: Annotated[tuple[ShortText, ...], Field(max_length=100)]
    integration: Integration
    read_at: Timestamp
    observation_digest: Digest | None = Field(
        default=None, description="Exact observed check and review identities for the current packet."
    )


class Knowledge(Model):
    kinds: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)]
    never: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)]
    """Kinds of source that no request may give to this specialist, whoever asks."""


class SpecialistLimits(Model):
    max_risk: Literal["low", "medium", "high"]
    max_attempts: Positive
    max_files: Positive
    max_patch_bytes: Positive


class SpecialistAgent(Contract):
    """What one specialist is for and where it stops. It grants nothing: a task, a plan and an operator still have to
    allow every step. There is no field that says a specialist is qualified, because no configuration can."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-agent.v1"
    contract: Literal["gefi.model.specialist-agent.v1"] = "gefi.model.specialist-agent.v1"

    specialist_id: Identifier
    version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    title: ShortText
    status: Literal["rehearsal", "withdrawn"]
    responsibilities: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=16)]
    roles: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=8)]
    """Controller roles whose capabilities and paths bound this specialist."""
    paths: Annotated[tuple[RepoPath, ...], Field(max_length=32)]
    """Product paths it may write. Empty for a specialist that only reads."""
    capabilities: Annotated[tuple[Capability, ...], Field(min_length=1)]
    model_area: Identifier | None
    """Area of session A's binding that serves it. None when no model takes part."""
    knowledge: Knowledge
    tools: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)]
    limits: SpecialistLimits
    evaluations: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=16)]
    """Evaluations that must exist before anybody can ask to qualify it. Naming one does not mean that it ran."""
    reviewed_by: Annotated[tuple[Identifier, ...], Field(max_length=8)]
    """Specialists that must give an opinion on each of its candidates."""
    escalate_when: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)]
    """Conditions that stop the work until an operator answers."""

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        for name in ("roles", "paths", "capabilities", "tools", "evaluations", "reviewed_by", "escalate_when"):
            require_unique([str(item) for item in getattr(self, name)], name)
        if shared := set(self.knowledge.kinds) & set(self.knowledge.never):
            raise ValueError(f"a kind of knowledge is both given and refused: {sorted(shared)}")
        return self


class SpecialistRoster(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.specialist-roster.v1"
    contract: Literal["gefi.model.specialist-roster.v1"] = "gefi.model.specialist-roster.v1"

    specialists: Annotated[tuple[SpecialistAgent, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        require_unique([s.specialist_id for s in self.specialists], "specialist")
        return self


class TeamMember(Model):
    specialist: SpecialistAgent
    principal: Principal


class TeamAssignment(Contract):
    """Who writes and who reviews one plan. An operator decides it before the work starts."""

    CONTRACT: ClassVar[str] = "gefi.model.team-assignment.v1"
    contract: Literal["gefi.model.team-assignment.v1"] = "gefi.model.team-assignment.v1"

    task_id: Identifier
    plan_digest: Digest
    writer: TeamMember
    reviewers: Annotated[tuple[TeamMember, ...], Field(min_length=1, max_length=8)]
    assigned_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    assigned_at: Timestamp

    @model_validator(mode="after")
    def _separate(self) -> Self:
        everyone = [m.principal.id.casefold() for m in (self.writer, *self.reviewers)]
        require_unique([*everyone, self.assigned_by.id.casefold()], "team member")
        require_unique([m.specialist.specialist_id for m in (self.writer, *self.reviewers)], "specialist")
        return self


class Opinion(Contract):
    """What one reviewing specialist says about one exact proposal. It approves nothing: at best it does not object."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-opinion.v1"
    contract: Literal["gefi.model.specialist-opinion.v1"] = "gefi.model.specialist-opinion.v1"

    task_id: Identifier
    proposal_digest: Digest
    specialist_id: Identifier
    given_by: Principal
    verdict: Literal["no_objection", "objection"]
    findings: Annotated[tuple[FailureReason, ...], Field(max_length=50)]
    escalations: Annotated[tuple[Identifier, ...], Field(max_length=16)]
    evidence: Annotated[tuple[Digest, ...], Field(max_length=50)]
    integration: Integration
    given_at: Timestamp

    @model_validator(mode="after")
    def _explained(self) -> Self:
        if self.verdict == "objection" and not self.findings:
            raise ValueError("an objection needs a finding")
        return self


class EscalationAnswer(Contract):
    """An operator read the named conditions for one proposal and lets the work go on to the human review, or not."""

    CONTRACT: ClassVar[str] = "gefi.model.escalation-answer.v1"
    contract: Literal["gefi.model.escalation-answer.v1"] = "gefi.model.escalation-answer.v1"

    task_id: Identifier
    proposal_digest: Digest
    conditions: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=32)]
    answer: Literal["go_on", "stop"]
    reason: ShortText
    answered_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    answered_at: Timestamp


class SpecialistRef(Model):
    specialist_id: Identifier
    version: Identifier


class ConsultationPermit(Contract):
    """An operator lets agents put a limited number of questions to named specialists, for one plan step."""

    CONTRACT: ClassVar[str] = "gefi.model.consultation-permit.v1"
    contract: Literal["gefi.model.consultation-permit.v1"] = "gefi.model.consultation-permit.v1"

    task_id: Identifier
    plan_digest: Digest
    step_id: Identifier
    specialists: Annotated[tuple[SpecialistRef, ...], Field(min_length=1, max_length=32)]
    askers: Annotated[tuple[Principal, ...], Field(min_length=1, max_length=16)]
    tools: Annotated[tuple[Identifier, ...], Field(max_length=16)]
    """Tools that a specialist may propose. Nothing here runs one."""
    max_calls: Annotated[int, Field(ge=1, le=1000)]
    permitted_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    permitted_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        require_unique([s.specialist_id for s in self.specialists], "specialist")
        require_unique([a.id.casefold() for a in self.askers], "asker")
        if self.permitted_by.id.casefold() in {a.id.casefold() for a in self.askers}:
            raise ValueError("nobody permits their own questions")
        return self


class QuestionSource(Model):
    source_id: Identifier
    kind: Identifier
    sha256: Digest
    data_class: DataClass
    as_of: Timestamp | None
    optional: bool


class SpecialistQuestion(Contract):
    """One question. It holds no time, so the same question has the same digest and is asked once."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-question.v1"
    contract: Literal["gefi.model.specialist-question.v1"] = "gefi.model.specialist-question.v1"

    task_id: Identifier
    task_digest: Digest
    permit_digest: Digest
    asked_by: Principal
    about_proposal: Digest | None
    """The proposal that stood when the question was asked. An answer says nothing about a later one."""
    text: LongText
    paths: Annotated[tuple[RepoPath, ...], Field(max_length=64)]
    sources: Annotated[tuple[QuestionSource, ...], Field(max_length=64)]
    figure: bool


class SpecialistReply(Contract):
    """What came back, bound to its question. A draft or a proposal: it approves nothing and nothing was carried out."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-reply.v1"
    contract: Literal["gefi.model.specialist-reply.v1"] = "gefi.model.specialist-reply.v1"

    question_digest: Digest
    call: Positive
    specialist: SpecialistRef
    binding_digest: Digest
    state: Literal["completed", "proposed", "calculation", "abstained", "cancelled", "failed"]
    reasons: Annotated[tuple[ShortText, ...], Field(max_length=100)]
    model: ModelIdentity | None
    model_tokens: Count
    document_digest: Digest | None
    integration: Integration
    executed: Literal[False] = False
    received_at: Timestamp

    @model_validator(mode="after")
    def _says_who_and_why(self) -> Self:
        if self.state in ("completed", "proposed") and (self.model is None or self.document_digest is None):
            raise ValueError("an answer names its model and its document")
        if self.state in ("abstained", "cancelled", "failed") and not self.reasons:
            raise ValueError("no answer needs a reason")
        return self


Stage = Literal["research", "planning", "coding", "testing", "security", "review"]


class Handoff(Contract):
    """One agent passes its part of a task to the next. It carries evidence and open points, and no permission: what the
    receiver may do follows from the task, the plan, the team and the lease, as before."""

    CONTRACT: ClassVar[str] = "gefi.model.agent-handoff.v1"
    contract: Literal["gefi.model.agent-handoff.v1"] = "gefi.model.agent-handoff.v1"

    task_id: Identifier
    task_digest: Digest
    plan_digest: Digest | None
    proposal_digest: Digest | None
    """The proposal that stood when the work was passed on. Another one makes the handoff outdated."""
    previous: Digest | None
    """The handoff with which the giver got the work. None for the first one of a task."""
    from_stage: Stage
    to_stage: Stage
    given_by: Principal
    given_to: Principal
    paths: Annotated[tuple[RepoPath, ...], Field(max_length=64)]
    evidence: Annotated[tuple[Digest, ...], Field(min_length=1, max_length=64)]
    """Documents of this task in the controller's journal."""
    open_points: Annotated[tuple[FailureReason, ...], Field(max_length=50)]
    given_at: Timestamp

    @model_validator(mode="after")
    def _between_two(self) -> Self:
        if self.given_by.id.casefold() == self.given_to.id.casefold():
            raise ValueError("nobody hands work to themselves")
        if self.from_stage == self.to_stage:
            raise ValueError("a handoff leads to another stage")
        require_unique(list(self.evidence), "evidence")
        return self


CONTROLLER_CONTRACTS: tuple[type[Contract], ...] = (
    Authorization,
    Proposal,
    ReviewPacket,
    Decision,
    InfrastructureGrant,
    PublicationPermit,
    CheckPolicy,
    Feedback,
    SpecialistAgent,
    SpecialistRoster,
    TeamAssignment,
    Opinion,
    EscalationAnswer,
    ConsultationPermit,
    SpecialistQuestion,
    SpecialistReply,
    Handoff,
)

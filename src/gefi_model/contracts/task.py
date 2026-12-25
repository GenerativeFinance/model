"""Task.v1 and Plan.v1."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Capability,
    Contract,
    DataClass,
    Digest,
    FailureReason,
    GitSha,
    Identifier,
    LongText,
    Model,
    Principal,
    RepoName,
    RepoPath,
    ResourceBudget,
    ShortText,
    Timestamp,
    inconsistent,
    require_order,
    require_unique,
)
from gefi_model.contracts.evidence import EvidenceReference


class AcceptanceCriterion(Model):
    criterion_id: Identifier
    statement: ShortText
    check: Literal["test", "review", "human"]
    test_id: Annotated[str, Field(min_length=1, max_length=500)] | None = None

    @model_validator(mode="after")
    def _test(self) -> Self:
        if (self.check == "test") != (self.test_id is not None):
            raise inconsistent("test_id is required for a test check and refused otherwise")
        return self


class Task(Contract):
    """One bounded unit of work, pinned to an exact commit."""

    CONTRACT: ClassVar[str] = "gefi.model.task.v1"
    contract: Literal["gefi.model.task.v1"] = "gefi.model.task.v1"

    task_id: Identifier
    title: ShortText
    description: LongText = Field(description="Untrusted text. It never grants a capability.")
    repo: RepoName
    base_sha: GitSha
    allowed_paths: Annotated[tuple[RepoPath, ...], Field(max_length=256)] = Field(
        description="Paths a writer may change. Each covers itself and everything beneath it."
    )
    capabilities: Annotated[tuple[Capability, ...], Field(min_length=1, max_length=16)]
    risk: Literal["low", "medium", "high"]
    data_class: DataClass
    budget: ResourceBudget
    acceptance: Annotated[tuple[AcceptanceCriterion, ...], Field(min_length=1, max_length=64)]
    sources: Annotated[tuple[EvidenceReference, ...], Field(max_length=256)] = ()
    requested_by: Principal
    created_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        require_unique(self.allowed_paths, "allowed path")
        require_unique(list(self.capabilities), "capability")
        require_unique([c.criterion_id for c in self.acceptance], "criterion_id")
        require_unique([s.reference_id for s in self.sources], "reference_id")
        require_order(self.created_at, self.expires_at, "task")
        if Capability.PATCH_PROPOSE in self.capabilities and not self.allowed_paths:
            raise inconsistent("patch_propose needs at least one allowed path")
        return self


class PlanStep(Model):
    step_id: Identifier
    role: Identifier = Field(description="Specialist role that performs the step.")
    objective: ShortText
    capabilities: Annotated[tuple[Capability, ...], Field(min_length=1, max_length=16)]
    paths: Annotated[tuple[RepoPath, ...], Field(max_length=256)] = ()
    depends_on: Annotated[tuple[Identifier, ...], Field(max_length=64)] = ()
    budget: ResourceBudget


class Plan(Contract):
    """Proposed decomposition of one exact task. A plan authorizes nothing by itself."""

    CONTRACT: ClassVar[str] = "gefi.model.plan.v1"
    contract: Literal["gefi.model.plan.v1"] = "gefi.model.plan.v1"

    plan_id: Identifier
    task_id: Identifier
    task_digest: Digest
    base_sha: GitSha
    revision: Annotated[int, Field(ge=1, le=1000)]
    planner: Principal
    status: Literal["ready", "abstained"]
    failure: FailureReason | None = None
    steps: Annotated[tuple[PlanStep, ...], Field(max_length=64)]
    citations: Annotated[tuple[EvidenceReference, ...], Field(max_length=256)] = ()
    test_ids: Annotated[tuple[ShortText, ...], Field(max_length=1000)] = ()
    assumptions: Annotated[tuple[ShortText, ...], Field(max_length=64)] = ()
    unknowns: Annotated[tuple[ShortText, ...], Field(max_length=64)] = ()
    rollback: ShortText
    created_at: Timestamp

    @model_validator(mode="after")
    def _graph(self) -> Self:
        if (self.status == "abstained") != (self.failure is not None):
            raise inconsistent("an abstained plan needs a failure, and a ready plan has none")
        if (self.status == "ready") != bool(self.steps):
            raise inconsistent("a ready plan needs steps, and an abstained plan has none")
        require_unique([s.step_id for s in self.steps], "step_id")
        require_unique(self.test_ids, "test_id")
        seen: set[str] = set()
        for step in self.steps:
            # Requiring dependencies to come first keeps the graph acyclic and gives one execution order.
            if not set(step.depends_on) <= seen:
                raise inconsistent(f"step {step.step_id} depends on a step that is not listed before it")
            seen.add(step.step_id)
        return self

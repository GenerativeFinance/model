"""Financial research authorization over exact, independently revocable dataset grants."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts import Capability, ResourceBudget
from gefi_model.contracts.common import Digest, Identifier, Model, require_unique
from gefi_model.policy.broker import Caller
from gefi_model.policy.common import Denied
from gefi_model.policy.grants import RESEARCH_SCOPE_PATH, Grant
from gefi_model.policy.ledger import AuditCheckpoint, Ledger

StudyAction = Literal["inspect", "derive", "fit", "evaluate"]
StudyUse = Literal["inspect", "derive", "fit", "evaluate", "export", "retain"]
StudyPhase = Literal["start", "publish", "reuse", "export"]
MAX_PARENTS = 100
MAX_ROWS = 100_000
MAX_INPUT_BYTES = 4 * 1024 * 1024


class DatasetGeneration(Model):
    dataset: Identifier
    generation: Digest
    content_sha256: Digest
    rows: Annotated[int, Field(ge=0, le=MAX_ROWS)]
    role: Literal["input", "target"] = "input"


class StudyScope(Model):
    """The issuer binds this commitment in the signed Grant's task_digest."""

    format: Literal["gefi.model.financial-study-scope.v1"] = "gefi.model.financial-study-scope.v1"
    tenant: Identifier
    purpose: Identifier
    parent: DatasetGeneration
    environment: Digest
    permissions: Annotated[tuple[StudyUse, ...], Field(min_length=1, max_length=6)]
    max_rows: Annotated[int, Field(ge=1, le=MAX_ROWS)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        require_unique(self.permissions, "study permission")
        return self

    def identity(self) -> str:
        return digest(self.to_wire())


class StudyParent(Model):
    grant: Digest
    scope: StudyScope


class StudyPlan(Model):
    """Trusted scheduler input. The guest cannot supply a parent, permission, purpose, or environment."""

    task: Identifier
    tenant: Identifier
    purpose: Identifier
    environment: Digest
    action: StudyAction
    parents: Annotated[tuple[StudyParent, ...], Field(min_length=1, max_length=MAX_PARENTS)]
    retain: bool = False

    @model_validator(mode="after")
    def _unique(self) -> Self:
        require_unique((parent.scope.parent.dataset.casefold() for parent in self.parents), "study dataset")
        require_unique((parent.grant for parent in self.parents), "study grant")
        inputs = {parent.scope.parent.content_sha256 for parent in self.parents if parent.scope.parent.role == "input"}
        targets = {
            parent.scope.parent.content_sha256 for parent in self.parents if parent.scope.parent.role == "target"
        }
        if inputs & targets:
            raise Denied("research_target_use_denied")
        return self

    def identity(self) -> str:
        body = self.to_wire()
        body["parents"] = sorted(body["parents"], key=lambda parent: parent["grant"])
        return digest(body)

    def grants(self) -> tuple[str, ...]:
        return tuple(sorted(parent.grant for parent in self.parents))


@dataclass(frozen=True)
class StudyLimits:
    rows: int
    input_bytes: int
    artifact_bytes: int
    budget: ResourceBudget


DatasetRights = Callable[[StudyScope], frozenset[StudyUse]]


class StudyAuthority:
    def __init__(self, ledger: Ledger, *, checkpoint: AuditCheckpoint, current_rights: DatasetRights) -> None:
        if checkpoint.head is None:
            raise Denied("ledger_integrity_failed")
        ledger.verify_audit(checkpoint.head, minimum_time=checkpoint.last_time)
        self._ledger, self._current_rights = ledger, current_rights

    @contextmanager
    def permit(self, caller: Caller, plan: StudyPlan, phase: StudyPhase) -> Iterator[StudyLimits]:
        """Resolve every scope and intersect use and limits in one broker transaction.

        Work holding this context is bounded host bookkeeping. Run the guest outside it so withdrawals can commit.
        Callers release results only after successfully leaving the context.
        """
        operation = {
            "start": "research_start",
            "publish": "research_publish",
            "reuse": "research_reuse",
            "export": "research_export",
        }[phase]
        with self._ledger.decision(operation, actor=caller.principal.id) as tx:
            grants = []
            available = set[StudyUse](("inspect", "derive", "fit", "evaluate", "export", "retain"))
            for parent in sorted(plan.parents, key=lambda member: member.grant):
                scope = parent.scope
                grant = tx.live_grant(parent.grant, record=False)
                if (caller.principal, caller.session) != (grant.principal, grant.session):
                    raise Denied("principal_mismatch")
                if (
                    grant.task_id != plan.task
                    or grant.task_digest != scope.identity()
                    or grant.read_paths != (RESEARCH_SCOPE_PATH,)
                    or grant.capabilities != (Capability.REPO_READ,)
                    or (scope.tenant, scope.purpose, scope.environment) != (plan.tenant, plan.purpose, plan.environment)
                ):
                    raise Denied("research_scope_mismatch")
                if scope.parent.role == "target" and plan.action in ("derive", "fit"):
                    raise Denied("research_target_use_denied")
                grants.append(grant)
                available.intersection_update(scope.permissions, self._current_rights(scope))
            if not _required(plan, phase) <= available:
                raise Denied("research_use_denied")
            limits = _limits(plan, grants)
            tx.binds, tx.resource = plan.identity(), plan.action
            yield limits
            if not self._parents_permit(plan, phase):
                raise Denied("research_use_denied")

    def _parents_permit(self, plan: StudyPlan, phase: StudyPhase) -> bool:
        required = _required(plan, phase)
        return all(required <= self._current_rights(parent.scope) for parent in plan.parents)

    def stop(self, plan: StudyPlan) -> str | None:
        if reason := self._ledger.still_authorized_all(plan.grants()):
            return reason
        if not self._parents_permit(plan, "start"):
            return "research_use_denied"
        return None


def _required(plan: StudyPlan, phase: StudyPhase) -> set[StudyUse]:
    required: set[StudyUse] = {"inspect", plan.action}
    if plan.retain or phase in ("reuse", "export"):
        required.add("retain")
    if phase == "export":
        required.add("export")
    return required


def _limits(plan: StudyPlan, grants: list[Grant]) -> StudyLimits:
    budget = ResourceBudget.model_validate(
        {name: min(getattr(grant.budget, name) for grant in grants) for name in ResourceBudget.model_fields}
    )
    rows = min(parent.scope.max_rows for parent in plan.parents)
    if sum(parent.scope.parent.rows for parent in plan.parents) > rows:
        raise Denied("research_input_limit")
    return StudyLimits(
        rows,
        min(grant.limits.read_bytes for grant in grants),
        min(
            min(grant.limits.artifact_bytes, grant.budget.output_bytes) if grant.limits.artifact_files else 0
            for grant in grants
        ),
        budget,
    )

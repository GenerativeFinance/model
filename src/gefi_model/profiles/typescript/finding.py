"""Finding.v1 and ReviewReport.v1: what the TypeScript specialist hands over."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract, EvidenceReference, FailureReason, Integration, ModelIdentity
from gefi_model.contracts.common import (
    Digest,
    GitSha,
    Identifier,
    Model,
    RepoName,
    RepoPath,
    ShortText,
    inconsistent,
)


class DefectClass(StrEnum):
    CROSS_TENANT_ACCESS = "cross_tenant_access"
    CLIENT_CONTROLLED_TENANT = "client_controlled_tenant"
    MISSING_SERVER_AUTHORIZATION = "missing_server_authorization"
    UI_ONLY_AUTHORIZATION = "ui_only_authorization"
    STALE_PERMISSION = "stale_permission"
    UNCHECKED_TRANSITION = "unchecked_transition"
    DUPLICATE_SETTLEMENT = "duplicate_settlement"
    UNSTABLE_IDEMPOTENCY_KEY = "unstable_idempotency_key"
    UNORDERED_EVENT = "unordered_event"
    INCOMPLETE_ENTITLEMENT_CHECK = "incomplete_entitlement_check"
    DISPLAY_STATUS_AS_SETTLEMENT = "display_status_as_settlement"
    CONTRACT_MISMATCH = "contract_mismatch"
    BINARY_FLOAT_MONEY = "binary_float_money"


class Layer(StrEnum):
    """Where the rule must hold. What a page shows and what the server permits are never the same claim."""

    UI_VISIBILITY = "ui_visibility"
    SERVER_AUTHORIZATION = "server_authorization"
    SCHEMA = "schema"
    PERSISTENCE = "persistence"
    CALCULATION = "calculation"


class RegressionPlan(Model):
    """A test that should fail now and pass once the defect is fixed."""

    test_name: ShortText
    arrange: ShortText
    act: ShortText
    expect: ShortText


class Finding(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.finding.v1"
    contract: Literal["gefi.model.finding.v1"] = "gefi.model.finding.v1"

    defect_class: DefectClass
    severity: Literal["critical", "high", "medium", "low"]
    layer: Layer
    principal: ShortText = Field(description="Who could cause the effect.")
    organization: ShortText = Field(description="Whose data or money is affected.")
    resource: ShortText
    expected_rule: ShortText
    observed_effect: ShortText
    behaviour_basis: Literal["source_only", "fixture_executed", "schema_checked", "persisted_behaviour"] = Field(
        description="What supports the effect. Reading source alone proves nothing about persisted behaviour."
    )
    citations: Annotated[tuple[EvidenceReference, ...], Field(min_length=1, max_length=20)]
    regression: RegressionPlan
    origin: Literal["rule", "model"]
    confidence: Literal["high", "medium", "low"]

    @model_validator(mode="after")
    def _cited(self) -> Self:
        for citation in self.citations:
            if citation.locator.kind != "git" or citation.locator.line_start is None:
                raise inconsistent("each citation needs a commit, path and line range")
        return self


class ReviewReport(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.typescript-review.v1"
    contract: Literal["gefi.model.typescript-review.v1"] = "gefi.model.typescript-review.v1"

    profile: Identifier
    profile_digest: Digest
    repo: RepoName
    commit_sha: GitSha
    reviewed: Annotated[tuple[RepoPath, ...], Field(min_length=1)]
    findings: tuple[Finding, ...]
    refused_model_findings: tuple[FailureReason, ...] = Field(
        default=(), description="Model claims that were dropped because their citation did not hold."
    )
    model: ModelIdentity | None = None
    integration: Integration
    not_checked: Annotated[tuple[ShortText, ...], Field(min_length=1)] = Field(
        description="An empty list of findings is not a clean bill of health; this says why."
    )

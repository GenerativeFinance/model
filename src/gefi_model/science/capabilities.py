"""A platform view of exact financial capability qualifications. The view itself grants no authority."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, ClassVar, Literal, Protocol, Self, get_args

from pydantic import ConfigDict, Field, TypeAdapter, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts import Contract, EvidenceClass, Integration, Principal, QualificationReceipt, ReviewReceipt
from gefi_model.contracts.common import Code, Count, Digest, GitSha, Identifier, Model, Timestamp, inconsistent
from gefi_model.contracts.receipts import Metric
from gefi_model.science.criteria import SCIENTIFIC_SUITE, ScientificCriteria, criteria_problems
from gefi_model.science.package import ReviewPackage

Capability = Literal[
    "structured_chart_reading",
    "visual_interpretation",
    "deterministic_calculation",
    "market_pattern_recognition",
    "market_regime_classification",
    "forecasting",
    "economic_reasoning",
    "scenario_analysis",
]
CAPABILITIES: tuple[Capability, ...] = get_args(Capability)
REAL = frozenset({EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED})
REVISION = TypeAdapter(Digest, config=ConfigDict(regex_engine="python-re", strict=True))
EXPIRY = TypeAdapter(Timestamp, config=ConfigDict(regex_engine="python-re", strict=True))


class SpecialistBinding(Model):
    tenant: Identifier
    project: Identifier
    purpose: Identifier
    model_id: Identifier
    version: Identifier
    configuration: Digest = Field(description="Exact model, runtime and configuration digest.")
    product_revision: GitSha


class DataBinding(Model):
    snapshot: Digest
    rights: Digest = Field(description="Current decision covering this dataset and authorized use.")


class CapabilityScope(Model):
    specialist: SpecialistBinding
    capability: Capability
    market: Identifier | None
    horizon: Identifier | None
    question_type: Identifier
    data: Annotated[tuple[DataBinding, ...], Field(min_length=1, max_length=64)]
    features: Digest
    benchmark: Digest

    @model_validator(mode="after")
    def _exact(self) -> Self:
        names = [entry.snapshot for entry in self.data]
        if sorted(set(names)) != names:
            raise inconsistent("datasets must be distinct and ordered by digest")
        return self

    @property
    def identity(self) -> str:
        return digest(["gefi.model.capability-scope.v1", self.to_wire()])

    @property
    def claim(self) -> str:
        return f"capability-{self.identity}"


BasisPoints = Annotated[int, Field(ge=0, le=10_000)]


class Measurements(Model):
    safe_coverage: Metric | None = None
    numeric_errors: Metric | None = None
    semantic_errors: Metric | None = None
    calibration_error: Metric | None = None
    worst_group: Metric | None = None
    interval_bps: tuple[BasisPoints, BasisPoints] | None = None
    total_cost_microusd: Count | None = None
    cost_cases: Count | None = None
    latency_ms_p95: Count | None = None
    latency_cases: Count | None = None

    @model_validator(mode="after")
    def _measured(self) -> Self:
        if self.interval_bps is not None and (
            self.interval_bps[0] > self.interval_bps[1] or not self.safe_coverage or not self.safe_coverage.denominator
        ):
            raise inconsistent("the uncertainty interval needs measured coverage and ordered bounds")
        for value, count in ((self.total_cost_microusd, self.cost_cases), (self.latency_ms_p95, self.latency_cases)):
            if (value is not None) != bool(count):
                raise inconsistent("cost and latency each need their measured case count")
        return self


class Assessment(Model):
    scope: CapabilityScope
    started_at: Timestamp | None = None
    finished_at: Timestamp | None = None
    criteria: ScientificCriteria | None = None
    package: ReviewPackage | None = None
    receipt: QualificationReceipt | None = None
    review: ReviewReceipt | None = None
    measurements: Measurements = Field(default_factory=Measurements)
    limitations: Annotated[tuple[Code, ...], Field(max_length=32)] = ()

    @property
    def identity(self) -> str:
        return digest(["gefi.model.capability-assessment.v1", self.to_wire()])


class Target(Model):
    scope: CapabilityScope
    blockers: Annotated[tuple[Code, ...], Field(max_length=32)] = ()


class CapabilityRequest(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.capability-request.v1"
    contract: Literal["gefi.model.capability-request.v1"] = "gefi.model.capability-request.v1"

    specialist: SpecialistBinding
    targets: Annotated[tuple[Target, ...], Field(max_length=64)]
    assessments: Annotated[tuple[Assessment, ...], Field(max_length=128)] = ()

    @model_validator(mode="after")
    def _scoped(self) -> Self:
        keys = [target.scope.identity for target in self.targets]
        if any(target.scope.specialist != self.specialist for target in self.targets) or len(set(keys)) != len(keys):
            raise inconsistent("targets must be distinct and belong to this exact specialist")
        return self


class CapabilityRow(Model):
    capability: Capability
    scope: Digest | None
    market: Identifier | None
    horizon: Identifier | None
    question_type: Identifier | None
    status: Literal["disabled", "ready_for_owner"]
    blockers: tuple[Code, ...]
    measurements: Measurements | None
    limitations: tuple[Code, ...]
    receipt: Digest | None
    evidence_class: EvidenceClass | None
    last_evaluated_at: Timestamp | None
    valid_until: Timestamp | None
    next: Literal["collect_or_refresh_evidence", "owner_decision"]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ready = self.status == "ready_for_owner"
        if ready != (not self.blockers) or ready != (self.next == "owner_decision"):
            raise inconsistent("a disabled capability needs blockers and an explanation of what comes next")
        if ready != (self.valid_until is not None) or (ready and (self.receipt is None or self.scope is None)):
            raise inconsistent("readiness needs exact evidence, scope and expiry")
        return self


class CapabilityMatrix(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.capability-matrix.v1"
    contract: Literal["gefi.model.capability-matrix.v1"] = "gefi.model.capability-matrix.v1"

    specialist: SpecialistBinding
    asked_at: Timestamp
    integration: Integration
    authority_revision: Digest | None
    rows: tuple[CapabilityRow, ...]
    authorizes: Literal[False] = False

    @model_validator(mode="after")
    def _matrix(self) -> Self:
        if {row.capability for row in self.rows} != set(CAPABILITIES):
            raise inconsistent("all financial capabilities must be shown")
        if any(row.status == "ready_for_owner" for row in self.rows) and (
            self.integration is not Integration.INTEGRATED or self.authority_revision is None
        ):
            raise inconsistent("mock or unverified evidence cannot make a capability ready")
        return self


class CapabilityAuthority(Protocol):
    """Host-owned verifier, never deserialized from a request or supplied by a model.

    Verify the exact assessor and reviewer records, custodian, frozen benchmark and controls, current
    per-source permissions and withdrawals, and hardware evidence. The returned expiry is the earliest
    expiry of that verified evidence, including data rights. Every change advances the revision.
    """

    def revision(self) -> Digest | None: ...

    def verify(self, assessment: Digest, scope: CapabilityScope, now: Timestamp) -> Timestamp | None: ...


def _receipt_problems(assessment: Assessment, now: str, owner: Principal | None) -> list[str]:
    scope, receipt, package, criteria = assessment.scope, assessment.receipt, assessment.package, assessment.criteria
    if receipt is None:
        return ["scientific_receipt_missing"]
    problems = criteria_problems(
        criteria, scope.specialist.configuration, scope.claim, receipt.owner, receipt.evaluator, now
    )
    checks = {
        "receipt_for_another_capability": receipt.subject.kind != "specialist"
        or receipt.subject.digest != scope.identity
        or receipt.suite_id != SCIENTIFIC_SUITE,
        "receipt_owner_changed": owner is not None and receipt.owner != owner,
        "receipt_outside_validity": not receipt.valid_from <= now < receipt.valid_until,
        "receipt_not_qualified": receipt.outcome != "qualified",
        "evidence_is_not_real": receipt.integration is not Integration.INTEGRATED or receipt.evidence_class not in REAL,
        "criteria_outlived": criteria is not None and receipt.valid_until > criteria.expires_at,
        "evaluation_time_unverified": assessment.started_at is None
        or assessment.finished_at is None
        or not assessment.started_at <= assessment.finished_at <= receipt.valid_from,
        "criteria_approved_after_start": criteria is not None
        and assessment.started_at is not None
        and criteria.decided_at > assessment.started_at,
    }
    problems.extend(code for code, bad in checks.items() if bad)
    if package is None:
        return [*problems, "review_package_missing"]
    if (
        package.receipt != receipt.digest()
        or package.model != scope.specialist.configuration
        or package.claim != scope.claim
        or package.criteria != (criteria.digest() if criteria else None)
        or package.integration is not receipt.integration
        or package.withdrawn_checked_at > now
        or (assessment.finished_at is not None and package.withdrawn_checked_at < assessment.finished_at)
    ):
        problems.append("review_package_binding_changed")
    if package.outcome != "qualified" or package.blockers or package.not_checked:
        problems.append("scientific_evidence_incomplete")
    if package.custody_head is None:
        problems.append("custody_missing")
    if set(package.rights) != {binding.snapshot for binding in scope.data} or any(package.rights.values()):
        problems.append("data_rights_not_established")
    if criteria is not None:
        problems.extend(_stage_problems(package, criteria, receipt))
    return [*problems, *_review_problems(assessment, receipt, package, now)]


def _stage_problems(package: ReviewPackage, criteria: ScientificCriteria, receipt: QualificationReceipt) -> list[str]:
    thresholds = {s.stage: s for s in criteria.stages}
    measured = {m.name: (m.numerator, m.denominator) for m in receipt.metrics}
    found = []
    for row in package.stages:
        rule = thresholds.get(row.stage)
        if rule is None:
            found.append(f"{row.stage[:2]}_criterion_not_approved")
        elif (
            row.state != "scored"
            or row.replay != "reproduced"
            or len(row.runs) != 1
            or row.blockers
            or row.cases is None
            or row.good is None
            or row.families is None
            or row.families > row.cases
            or row.families < rule.min_families
            or row.cases < rule.min_cases
            or row.good * rule.of < row.cases * rule.good
            or measured.get(f"specialist.{row.stage}") != (row.good, row.cases)
        ):
            found.append(f"{row.stage[:2]}_stage_evidence_incomplete")
    return found


def _review_problems(
    assessment: Assessment, receipt: QualificationReceipt, package: ReviewPackage, now: str
) -> list[str]:
    review, scope = assessment.review, assessment.scope
    if review is None:
        return ["independent_review_missing"]
    participants = {
        principal.id.casefold() for principal in (*package.may_not_review, receipt.owner, receipt.evaluator)
    }
    if assessment.criteria is not None:
        participants.update({assessment.criteria.decided_by.id.casefold(), assessment.criteria.custodian.id.casefold()})
    checks = {
        "review_not_independent": review.kind != "human" or review.reviewer.id.casefold() in participants,
        "review_not_approved": review.verdict != "approved" or review.integration is not Integration.INTEGRATED,
        "review_outside_validity": not max(package.withdrawn_checked_at, receipt.valid_from)
        <= review.reviewed_at
        <= now
        < review.expires_at,
        "review_for_another_capability": review.execution_receipt_digest != receipt.digest()
        or review.candidate.task_digest != scope.identity
        or review.candidate.repo != "GenerativeFinance/gefi"
        or review.candidate.base_sha != scope.specialist.product_revision
        or review.candidate.test_manifest_digest != scope.benchmark
        or review.proposer != receipt.owner
        or package.digest() not in review.finding_digests,
    }
    return [code for code, bad in checks.items() if bad]


def _authority_revision(authority: CapabilityAuthority | None) -> Digest | None:
    try:
        revision = authority.revision() if authority is not None else None
        return REVISION.validate_python(revision) if revision is not None else None
    except Exception:  # noqa: BLE001 - unavailable authority cannot attest any row
        return None


def _row(
    capability: Capability,
    target: Target | None,
    records: Mapping[str, Mapping[str, Assessment]],
    now: Timestamp,
    authority: CapabilityAuthority | None,
    revision: Digest | None,
    owner: Principal | None,
    blocked: tuple[Code, ...],
) -> CapabilityRow:
    scope = target.scope if target else None
    found = records.get(scope.identity, {}) if scope else {}
    assessment = next(iter(found.values())) if len(found) == 1 else None
    reasons = list(blocked) + list(target.blockers if target else ("scope_not_requested",))
    valid_until = None
    if target and assessment is None:
        reasons.append("conflicting_assessments" if found else "assessment_missing")
    if assessment is not None:
        reasons.extend(_receipt_problems(assessment, now, owner))
        if revision is None or authority is None:
            reasons.append("authority_unverified")
        elif not reasons:
            try:
                verified = authority.verify(assessment.identity, assessment.scope, now)
                until = EXPIRY.validate_python(verified) if verified is not None else None
            except Exception:  # noqa: BLE001 - absent proof and a failed lookup both hold the action
                until = None
            if until is None or not now < until:
                reasons.append("authority_refused_or_stale")
            elif assessment.receipt and assessment.criteria and assessment.review:
                valid_until = min(
                    until, assessment.receipt.valid_until, assessment.criteria.expires_at, assessment.review.expires_at
                )
    receipt = assessment.receipt if assessment else None
    return CapabilityRow(
        capability=capability,
        scope=scope.identity if scope else None,
        market=scope.market if scope else None,
        horizon=scope.horizon if scope else None,
        question_type=scope.question_type if scope else None,
        status="disabled" if reasons else "ready_for_owner",
        blockers=tuple(sorted(set(reasons))),
        measurements=assessment.measurements if assessment else None,
        limitations=assessment.limitations if assessment else (),
        receipt=receipt.digest() if receipt else None,
        evidence_class=receipt.evidence_class if receipt else None,
        last_evaluated_at=assessment.finished_at if assessment else None,
        valid_until=valid_until,
        next="collect_or_refresh_evidence" if reasons else "owner_decision",
    )


def capability_matrix(
    request: CapabilityRequest,
    now: Timestamp,
    *,
    authority: CapabilityAuthority | None = None,
    owner: Principal | None = None,
    blocked: tuple[Code, ...] = (),
) -> CapabilityMatrix:
    """Re-evaluate every target against current evidence. No qualification is copied between scopes."""
    revision = _authority_revision(authority)
    records: dict[str, dict[str, Assessment]] = {}
    for assessment in request.assessments:
        records.setdefault(assessment.scope.identity, {})[assessment.identity] = assessment
    targets: dict[Capability, list[Target | None]] = {capability: [] for capability in CAPABILITIES}
    for target in request.targets:
        targets[target.scope.capability].append(target)
    rows = tuple(
        _row(capability, target, records, now, authority, revision, owner, blocked)
        for capability, group in targets.items()
        for target in group or [None]
    )
    if revision is not None and revision != _authority_revision(authority):
        revision = None
        rows = tuple(
            row.model_copy(
                update={
                    "status": "disabled",
                    "valid_until": None,
                    "next": "collect_or_refresh_evidence",
                    "blockers": (*row.blockers, "authority_changed_during_read"),
                }
            )
            for row in rows
        )
    integrated = revision is not None and any(row.status == "ready_for_owner" for row in rows)
    return CapabilityMatrix(
        specialist=request.specialist,
        asked_at=now,
        integration=Integration.INTEGRATED if integrated else Integration.MOCK,
        authority_revision=revision,
        rows=rows,
    )

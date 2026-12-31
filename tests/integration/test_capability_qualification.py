"""Synthetic exercise of exact eligibility bindings and the trusted-authority boundary."""

from __future__ import annotations

import pytest

from gefi_model.canonical import digest
from gefi_model.contracts import EvidenceClass, Integration, Principal, QualificationReceipt, ReviewReceipt
from gefi_model.contracts.receipts import CandidateBinding, Metric, QualificationSubject
from gefi_model.science import STAGES, ReviewPackage, ScientificCriteria, StageCriterion, StageEvidence
from gefi_model.science.capabilities import (
    CAPABILITIES,
    Assessment,
    CapabilityRequest,
    CapabilityScope,
    DataBinding,
    Measurements,
    SpecialistBinding,
    Target,
    capability_matrix,
)
from gefi_model.science.criteria import SCIENTIFIC_SUITE

FROM, NOW, END = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2026-02-01T00:00:00Z"
OWNER = Principal(kind="human", id="owner")
EVALUATOR = Principal(kind="service", id="evaluator")
CUSTODIAN = Principal(kind="human", id="custodian")
REVIEWER = Principal(kind="human", id="reviewer")
PROFILE = SpecialistBinding(
    tenant="fixture-tenant",
    project="fixture-project",
    purpose="analysis",
    model_id="GF-M04",
    version="1.0.0",
    configuration=digest("fixture config"),
    product_revision="a" * 40,
)


def scope(capability: str = "structured_chart_reading") -> CapabilityScope:
    return CapabilityScope.model_validate(
        CapabilityScope(
            specialist=PROFILE,
            capability="structured_chart_reading",
            market="curve",
            horizon=None,
            question_type="read_maturity",
            data=(DataBinding(snapshot=digest(capability), rights=digest("fixture rights")),),
            features=digest("fixture features"),
            benchmark=digest("fixture benchmark"),
        ).model_dump()
        | {"capability": capability}
    )


def assessment(target: CapabilityScope) -> Assessment:
    # These shapes stand in for registered records. They exercise eligibility only, with no external authority.
    criteria = ScientificCriteria(
        criteria_id="fixture-criteria",
        model=PROFILE.configuration,
        claim=target.claim,
        custodian=CUSTODIAN,
        decided_by=Principal(kind="human", id="method-owner"),
        decision="fixture-method",
        decided_at=FROM,
        expires_at=END,
        stages=tuple(
            StageCriterion(
                stage=s,
                metric="representative_success",
                good=1,
                of=1,
                min_cases=1,
                min_families=1,
                case_set=digest(s),
                controls=("baseline",),
            )
            for s in STAGES
        ),
    )
    receipt = QualificationReceipt(
        receipt_id="fixture-receipt",
        subject=QualificationSubject(kind="specialist", id="specialist", digest=target.identity),
        owner=OWNER,
        evaluator=EVALUATOR,
        suite_id=SCIENTIFIC_SUITE,
        suite_digest=digest(target.benchmark),
        outcome="qualified",
        metrics=tuple(Metric(name=f"specialist.{s}", numerator=1, denominator=1) for s in STAGES),
        evidence_class=EvidenceClass.REPRODUCED,
        integration=Integration.INTEGRATED,
        valid_from=FROM,
        valid_until=END,
    )
    package = ReviewPackage(
        receipt=receipt.digest(),
        outcome=receipt.outcome,
        model=PROFILE.configuration,
        claim=target.claim,
        criteria=criteria.digest(),
        custody_head=digest("fixture custody"),
        generation=1,
        stages=tuple(
            StageEvidence(
                stage=s,
                state="scored",
                runs=(digest([target.identity, s]),),
                good=1,
                cases=1,
                families=1,
                required="1/1",
                replay="reproduced",
                blockers=(),
            )
            for s in STAGES
        ),
        blockers=(),
        rights={entry.snapshot: () for entry in target.data},
        withdrawn_checked_at=FROM,
        integration=Integration.INTEGRATED,
        may_not_review=(OWNER, EVALUATOR, CUSTODIAN),
        to_check=("Replay the benchmark independently.",),
        not_checked=(),
    )
    review = ReviewReceipt(
        receipt_id="fixture-review",
        kind="human",
        proposer=OWNER,
        reviewer=REVIEWER,
        verdict="approved",
        candidate=CandidateBinding(
            task_digest=target.identity,
            plan_digest=digest("plan"),
            repo="GenerativeFinance/gefi",
            base_sha=PROFILE.product_revision,
            patch_digest=digest("read"),
            test_manifest_digest=target.benchmark,
        ),
        execution_receipt_digest=receipt.digest(),
        replay_receipt_digest=None,
        finding_digests=(package.digest(),),
        integration=Integration.INTEGRATED,
        reviewed_at=FROM,
        expires_at=END,
    )
    return Assessment(
        scope=target,
        started_at=FROM,
        finished_at=FROM,
        criteria=criteria,
        package=package,
        receipt=receipt,
        review=review,
    )


class Registry:
    def __init__(self, *assessments: Assessment) -> None:
        self.verified = {value.identity for value in assessments}
        self.withdrawn: set[str] = set()
        self.changed_on_verify = False

    def revision(self) -> str:
        return digest(sorted(self.withdrawn))

    def verify(self, assessment: str, scope: CapabilityScope, now: str) -> str | None:
        allowed = assessment in self.verified and all(row.snapshot not in self.withdrawn for row in scope.data)
        if self.changed_on_verify:
            self.withdrawn.update(row.snapshot for row in scope.data)
        return END if allowed else None


def request(*scopes: CapabilityScope, evidence: tuple[Assessment, ...] = ()) -> CapabilityRequest:
    return CapabilityRequest(
        specialist=PROFILE, targets=tuple(Target(scope=value) for value in scopes), assessments=evidence
    )


def test_exact_scope_and_missing_rows_never_authorize_unrelated_work() -> None:
    chart, forecast = scope(), scope("forecasting")
    assessed = assessment(chart)
    matrix = capability_matrix(request(chart, forecast, evidence=(assessed,)), NOW, authority=Registry(assessed))
    assert tuple(row.capability for row in matrix.rows) == CAPABILITIES
    assert matrix.authorizes is False
    assert [row.scope for row in matrix.rows if row.status == "ready_for_owner"] == [chart.identity]
    assert next(row for row in matrix.rows if row.capability == "forecasting").blockers == ("assessment_missing",)
    changed = chart.model_copy(update={"features": digest("changed features")})
    assert capability_matrix(request(changed, evidence=(assessed,)), NOW, authority=Registry(assessed)).rows[
        0
    ].blockers == ("assessment_missing",)
    new_version = PROFILE.model_copy(update={"version": "2.0.0"})
    different = chart.model_copy(update={"specialist": new_version})
    asked = CapabilityRequest(specialist=new_version, targets=(Target(scope=different),), assessments=(assessed,))
    assert capability_matrix(asked, NOW, authority=Registry(assessed)).rows[0].blockers == ("assessment_missing",)


def test_only_the_withdrawn_dataset_loses_readiness_and_stale_authority_holds_the_entire_read() -> None:
    first, second = scope(), scope("deterministic_calculation")
    evidence = assessment(first), assessment(second)
    registry = Registry(*evidence)
    asked = request(first, second, evidence=evidence)
    assert [row.scope for row in capability_matrix(asked, NOW, authority=registry).rows if row.valid_until] == [
        first.identity,
        second.identity,
    ]
    registry.withdrawn.add(first.data[0].snapshot)
    assert [row.scope for row in capability_matrix(asked, NOW, authority=registry).rows if row.valid_until] == [
        second.identity
    ]
    registry.changed_on_verify = True
    found = capability_matrix(asked, NOW, authority=registry)
    assert found.authority_revision is None
    assert all(row.status == "disabled" and "authority_changed_during_read" in row.blockers for row in found.rows)


@pytest.mark.parametrize(
    "fault",
    ["mock", "criteria", "custodian", "review", "expired", "different_claim", "unknown_authority", "late_criteria"],
)
def test_proof_cannot_be_substituted(fault: str) -> None:
    chart = scope()
    current = assessment(chart)
    assert current.review
    assert current.package
    assert current.receipt
    changes: dict[str, dict[str, object]] = {
        "mock": {"receipt": current.receipt.model_copy(update={"integration": Integration.MOCK})},
        "criteria": {"criteria": None},
        "custodian": {"package": current.package.model_copy(update={"custody_head": None})},
        "review": {"review": current.review.model_copy(update={"reviewer": CUSTODIAN})},
        "expired": {"review": current.review.model_copy(update={"expires_at": NOW})},
        "different_claim": {"scope": scope("forecasting")},
        "late_criteria": {"started_at": "2025-12-31T23:59:59Z"},
    }
    altered = current.model_copy(update=changes.get(fault, {}))
    authority = None if fault == "unknown_authority" else Registry(altered)
    found = capability_matrix(request(altered.scope, evidence=(altered,)), NOW, authority=authority)
    assert all(row.status == "disabled" for row in found.rows)


def test_identical_replays_coalesce_but_conflicts_block_the_row() -> None:
    chart = scope()
    current = assessment(chart)
    registry = Registry(current)
    assert (
        capability_matrix(request(chart, evidence=(current, current)), NOW, authority=registry).rows[0].valid_until
        == END
    )
    changed = current.model_copy(update={"measurements": Measurements(total_cost_microusd=0, cost_cases=1)})
    assert capability_matrix(request(chart, evidence=(current, changed)), NOW, authority=registry).rows[0].blockers == (
        "conflicting_assessments",
    )

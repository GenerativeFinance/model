"""Public synthetic checks for evidence-bound residual triage."""

from __future__ import annotations

from dataclasses import replace
from typing import get_args

import pytest
from adaptation.test_adaptation import plan, runs
from knowledge_support import FAR, NOW, H

from gefi_model.adaptation.contracts import ExperimentPlan
from gefi_model.adaptation.diagnostics import (
    Check,
    Finding,
    Protocol,
    Receipt,
    diagnose,
    results_digest,
)
from gefi_model.adaptation.study import Run
from gefi_model.canonical import digest
from gefi_model.knowledge.policy import Refused


def case(count: int = 8) -> tuple[ExperimentPlan, Protocol, list[Run], dict[str, list[Run]], list[Finding], Receipt]:
    design = plan(count)
    categories: tuple[Check, ...] = get_args(Check)
    primary = runs(design, lambda number, _: number % 8 == 7)
    prompt = runs(design, lambda number, _: number % 8 == 1)
    context = runs(design, lambda number, _: number % 8 == 0)
    probes = {"prompt": prompt, "context": context}
    checks: dict[str, tuple[Check, ...]] = {
        task.task_digest: (categories[index % 5],) for index, task in enumerate(design.tasks)
    }
    protocol = Protocol(plan=design.digest(), arm=design.comparisons[0].candidate, checks=checks)
    findings = [
        Finding(
            task=run.task_digest,
            seed=run.seed,
            checks={
                checks[run.task_digest][0]: (
                    "failed" if number // 3 % 8 < 5 else "unavailable" if number // 3 % 8 == 5 else "passed"
                )
            },
        )
        for number, run in enumerate(primary)
    ]
    receipt = Receipt(
        protocol=protocol.identity(), results=results_digest(primary, probes, findings), evaluator=design.evaluator,
        registered_at=design.registered_at, evaluated_at=NOW, expires_at=FAR, integration=design.integration,
    )  # fmt: skip
    return design, protocol, primary, probes, findings, receipt


def test_separates_check_failures_from_prompt_and_retrieval_interventions() -> None:
    plan, protocol, primary, probes, findings, receipt = case()
    identity = digest(receipt.to_wire())
    report = diagnose(
        plan, protocol, primary, probes, findings, receipt_id=identity, read_receipt=lambda _: receipt, now=NOW
    )
    assert (report.runs.passed, report.runs.failed, report.runs.unavailable) == (3, 21, 0)
    assert report.failed_runs_without_failed_check == 6
    assert {kind: result.failed for kind, result in report.checks.items()} == dict.fromkeys(get_args(Check), 3)
    first, *_ = report.remedies
    assert (first.fixed_by_prompt, first.fixed_by_context, first.persistent) == (1, 1, 0)
    assert report.integration.value == "mock"
    assert diagnose(
        plan, protocol, primary[::-1], {name: rows[::-1] for name, rows in reversed(tuple(probes.items()))},
        findings[::-1], receipt_id=identity, read_receipt=lambda _: receipt, now=NOW,
    ) == report  # fmt: skip


@pytest.mark.parametrize(
    "operation",
    [
        "missing",
        "duplicate",
        "changed_checks",
        "changed_arm",
        "changed_run",
        "changed_probe",
        "changed_result",
        "self_review",
        "expired",
        "missing_review",
    ],
)
def test_substitution_and_incomplete_verdicts_refuse(operation: str) -> None:
    plan, protocol, primary, probes, findings, receipt = case()
    expected = "diagnostic_receipt_mismatch"
    now = NOW
    if operation in ("missing", "duplicate", "changed_checks"):
        expected = "diagnostic_coverage_mismatch"
        if operation == "missing":
            findings.pop()
        elif operation == "duplicate":
            findings[-1] = findings[0]
        else:
            findings[0] = findings[0].model_copy(update={"checks": {"reasoning": "failed"}})
    elif operation == "changed_arm":
        expected = "diagnostic_protocol_mismatch"
        protocol = protocol.model_copy(update={"arm": H("unregistered")})
    elif operation == "changed_run":
        primary[0] = replace(primary[0], outcome="passed")
    elif operation == "changed_probe":
        probes["prompt"][0] = replace(probes["prompt"][0], outcome="passed")
    elif operation == "changed_result":
        findings[0] = findings[0].model_copy(update={"checks": {"retrieval": "passed"}})
    elif operation == "self_review":
        receipt = receipt.model_copy(update={"evaluator": plan.owner})
    elif operation == "expired":
        expected, now = "diagnostic_receipt_not_current", FAR
    else:
        expected = "diagnostic_receipt_unavailable"
    with pytest.raises(Refused, match=expected):
        diagnose(
            plan, protocol, primary, probes, findings,
            receipt_id=digest(receipt.to_wire()),
            read_receipt=lambda _: None if operation == "missing_review" else receipt,
            now=now,
        )  # fmt: skip


def test_independent_unavailable_or_uncontrolled_runs_cannot_create_failed_checks() -> None:
    plan, protocol, primary, probes, findings, receipt = case()
    primary[0] = replace(primary[0], safety_violation=True)
    primary.pop(1)
    receipt = receipt.model_copy(update={"results": results_digest(primary, probes, findings)})
    identity = digest(receipt.to_wire())
    report = diagnose(
        plan, protocol, primary, probes, findings, receipt_id=identity, read_receipt=lambda _: receipt, now=NOW
    )
    assert (report.checks["retrieval"].failed, report.checks["retrieval"].unavailable) == (1, 5)
    assert report.runs.unavailable == 2
    assert report.remedies[0].unavailable == 1


def test_reviewed_pass_cannot_disagree_with_a_reviewed_failed_check() -> None:
    plan, protocol, primary, probes, findings, receipt = case()
    primary[0] = replace(primary[0], outcome="passed")
    receipt = receipt.model_copy(update={"results": results_digest(primary, probes, findings)})
    identity = digest(receipt.to_wire())
    with pytest.raises(Refused, match="diagnostic_verdict_conflict"):
        diagnose(
            plan, protocol, primary, probes, findings, receipt_id=identity, read_receipt=lambda _: receipt, now=NOW
        )


def test_residual_replay_hashes_the_plan_once_for_all_families(monkeypatch: pytest.MonkeyPatch) -> None:
    from gefi_model.adaptation.study import residuals

    calls = 0
    original = ExperimentPlan.digest

    def counted(self: ExperimentPlan) -> str:
        nonlocal calls
        calls += 1
        return original(self)

    design, _, primary, probes, _, _ = case(32)
    monkeypatch.setattr(ExperimentPlan, "digest", counted)
    assert len(residuals(design, primary, probes)) == 16
    assert calls == 1

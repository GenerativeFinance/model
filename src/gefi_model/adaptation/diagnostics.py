"""Aggregate independent financial check verdicts without importing held-out tasks or answers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Literal

from pydantic import Field

from gefi_model.adaptation.contracts import ExperimentPlan, ResidualFamily
from gefi_model.adaptation.study import Run, _over, _table, residuals
from gefi_model.canonical import digest
from gefi_model.contracts.common import Count, Digest, Identifier, Integration, Model, Timestamp
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.policy import Refused, require, same

Check = Literal["retrieval", "reasoning", "classification", "numerical_interpretation", "tool_selection"]
Verdict = Literal["passed", "failed", "unavailable"]


class Protocol(Model):
    """The host-approved check set for each task in a registered experiment."""

    format: Literal["gefi.model.finance-diagnostic-protocol.v1"] = "gefi.model.finance-diagnostic-protocol.v1"
    plan: Digest
    arm: Digest
    checks: Annotated[
        dict[Digest, Annotated[tuple[Check, ...], Field(min_length=1, max_length=5)]],
        Field(min_length=1, max_length=512),
    ]

    def identity(self) -> Digest:
        return digest(self.to_wire() | {"checks": {task: sorted(checks) for task, checks in self.checks.items()}})


class Finding(Model):
    task: Digest
    seed: Count
    checks: Annotated[dict[Check, Verdict], Field(min_length=1, max_length=5)]


class Receipt(Model):
    """An authenticated receipt resolved by the host, with an expiry checked at report time."""

    format: Literal["gefi.model.finance-diagnostic-receipt.v1"] = "gefi.model.finance-diagnostic-receipt.v1"
    protocol: Digest
    results: Digest
    evaluator: Identifier
    registered_at: Timestamp
    evaluated_at: Timestamp
    expires_at: Timestamp
    integration: Integration


ReadReceipt = Callable[[Digest], Receipt | None]


class CheckCounts(Model):
    passed: Count = 0
    failed: Count = 0
    unavailable: Count = 0

    @classmethod
    def from_verdicts(cls, counts: Counter[Verdict]) -> CheckCounts:
        return cls(passed=counts["passed"], failed=counts["failed"], unavailable=counts["unavailable"])


class Report(Model):
    format: Literal["gefi.model.finance-diagnostics.v1"] = "gefi.model.finance-diagnostics.v1"
    protocol: Digest
    receipt: Digest
    integration: Integration
    expires_at: Timestamp
    runs: CheckCounts
    checks: dict[Check, CheckCounts]
    failed_runs_without_failed_check: Count
    remedies: tuple[ResidualFamily, ...]


def results_digest(primary: Sequence[Run], probes: Mapping[str, Sequence[Run]], findings: Sequence[Finding]) -> Digest:
    """Bind the exact evaluator data while making independent input order irrelevant."""

    def wire(runs: Sequence[Run]) -> list[list[object]]:
        return [
            [run.task_digest, run.seed, run.outcome, run.safety_violation, run.usage.to_wire()]
            for run in sorted(runs, key=lambda run: (run.task_digest, run.seed))
        ]

    return digest([
        "gefi.model.finance-diagnostic-results.v1",
        wire(primary),
        {name: wire(runs) for name, runs in probes.items()},
        [item.to_wire() for item in sorted(findings, key=lambda item: (item.task, item.seed))],
    ])  # fmt: skip


def diagnose(
    plan: ExperimentPlan,
    protocol: Protocol,
    primary: Sequence[Run],
    probes: Mapping[str, Sequence[Run]],
    findings: Sequence[Finding],
    *,
    receipt_id: Digest,
    read_receipt: ReadReceipt,
    now: Timestamp,
) -> Report:
    """Require paired check coverage and keep causal claims out of the financial error counts."""
    require(
        plan.digest() == protocol.plan
        and any(protocol.arm in (comparison.control, comparison.candidate) for comparison in plan.comparisons)
        and protocol.checks.keys() == {task.task_digest for task in plan.tasks}
        and all(len(set(checks)) == len(checks) for checks in protocol.checks.values()),
        "diagnostic_protocol_mismatch",
    )
    table = _table(plan, primary)
    wanted = {(task, seed) for task in protocol.checks for seed in plan.seeds}
    by_run = {(item.task, item.seed): item for item in findings}
    require(
        len(by_run) == len(findings)
        and by_run.keys() == wanted
        and all(item.checks.keys() == set(protocol.checks[item.task]) for item in findings),
        "diagnostic_coverage_mismatch",
    )
    try:
        receipt = read_receipt(receipt_id)
    except (OSError, GefiModelError) as error:
        raise Refused("diagnostic_receipt_unavailable") from error
    if receipt is None:
        raise Refused("diagnostic_receipt_unavailable")
    identity = protocol.identity()
    require(
        digest(receipt.to_wire()) == receipt_id
        and receipt.protocol == identity
        and receipt.results == results_digest(primary, probes, findings)
        and same(receipt.evaluator, plan.evaluator)
        and not same(receipt.evaluator, plan.owner)
        and receipt.integration is plan.integration,
        "diagnostic_receipt_mismatch",
    )
    require(
        plan.registered_at <= receipt.registered_at <= receipt.evaluated_at <= now < receipt.expires_at,
        "diagnostic_receipt_not_current",
    )
    overall: Counter[Verdict] = Counter()
    checks: dict[Check, Counter[Verdict]] = {}
    unattributed = 0
    for key, finding in by_run.items():
        run = table.get(key)
        outcome = run.outcome if run and not run.safety_violation and not _over(plan, run) else "unavailable"
        overall[outcome] += 1
        failed_checks = "failed" in finding.checks.values()
        require(outcome != "passed" or not failed_checks, "diagnostic_verdict_conflict")
        unattributed += outcome == "failed" and not failed_checks
        for category, result in finding.checks.items():
            checks.setdefault(category, Counter())[result if outcome != "unavailable" else "unavailable"] += 1
    return Report(
        protocol=identity,
        receipt=receipt_id,
        integration=receipt.integration,
        expires_at=receipt.expires_at,
        runs=CheckCounts.from_verdicts(overall),
        checks={key: CheckCounts.from_verdicts(value) for key, value in checks.items()},
        failed_runs_without_failed_check=unattributed,
        remedies=residuals(plan, primary, probes),
    )

"""Decide whether an adaptation experiment is worth proposing. The answer is never permission to run one."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator

from gefi_model.adaptation.contracts import (
    UNTRAINED,
    AdaptationDecision,
    AdaptationEvidence,
    ExperimentPlan,
    PairedResult,
    ResidualFamily,
)
from gefi_model.adaptation.study import can_reach_significance, corrected_alpha
from gefi_model.canonical import digest
from gefi_model.contracts.common import FailureReason, Integration

OUTSTANDING = (
    "Separate approval to train, with a budget",
    "Independent evaluation on a fresh sealed wave after training",
    "Separate approval to release",
)

# Each prerequisite with what to do about it, cheapest first. The first one that fails is the next measurement.
CHECKS: dict[str, tuple[str, str]] = {
    "no_real_evidence": (
        "There are no results from real runs.",
        "Run the untrained arms on real tasks with a pinned local model and an independent evaluator.",
    ),
    "untrained_arms_not_measured": (
        "Not every untrained arm was measured.",
        "Measure base, prompt, repository retrieval and knowledge retrieval under one plan.",
    ),
    "evaluation_not_independent": (
        "No receipt from an independent evaluator.",
        "Have the evaluation session replay the runs and issue a receipt.",
    ),
    "plan_not_registered": (
        "No experiment plan was fixed in advance.",
        "Register a plan with tasks, seeds, minimum useful gain and budget before looking at results.",
    ),
    "thresholds_not_approved": (
        "The minimum gain and error rate are proposals, not owner decisions.",
        "Ask the owner to decide the minimum useful gain and the error rate.",
    ),
    "plan_underpowered": (
        "Even a perfect result could not be significant with this many incident families.",
        "Add independent incident families to the plan.",
    ),
    "untrained_results_missing": (
        "No paired results compare the untrained arms.",
        "Compare the untrained arms in pairs under the registered plan.",
    ),
    "untrained_arm_harmful": (
        "An untrained arm did harm and must be fixed first.",
        "Find out why the arm was stopped, and measure again.",
    ),
    "residuals_not_measured": (
        "The remaining errors have not been explained.",
        "Run the ideal-prompt and exact-context probes on every task that the best untrained arm fails.",
    ),
    "cheaper_remedy_available": (
        "Most remaining errors can be fixed without training.",
        "Apply the listed remedy of each error family, and measure again.",
    ),
    "residual_too_small": (
        "Fixing every persistent error would not reach the minimum useful gain.",
        "Stop here. Look again when new incident families show persistent errors.",
    ),
    "dataset_not_admitted": (
        "There is no dataset in which every record is verified and cleared for training.",
        "Admit verified lessons for these families, and get a training decision from a rights officer.",
    ),
    "splits_not_disjoint": (
        "The splits are not shown to be separate.",
        "Remove the overlaps, get the overlap policy approved, and run a semantic check.",
    ),
    "licence_not_cleared": (
        "The model licence is not cleared for derivative weights.",
        "Get a licence decision for derivative weights from a rights officer.",
    ),
    "cost_unknown": (
        "There is no cost estimate.",
        "Estimate training and evaluation cost, and the cost of a rollback.",
    ),
}


def _targets(evidence: AdaptationEvidence) -> list[ResidualFamily]:
    """Families in which persistent errors outnumber all the errors that something cheaper would fix."""
    return [
        item
        for item in evidence.residuals or ()
        if item.persistent > item.failures - item.persistent and not item.unavailable and not item.unmeasured
    ]


def _complete(plan: ExperimentPlan, results: tuple[PairedResult, ...]) -> bool:
    """Exactly one full result for each registered comparison. A bad result cannot be left out."""
    wanted = sorted((item.name, item.control, item.candidate) for item in plan.comparisons)
    fixed = (plan.digest(), len(plan.tasks), plan.minimum_gain_bps, int(corrected_alpha(plan) * 1_000_000), 0)
    return sorted((r.comparison, r.control, r.candidate) for r in results) == wanted and all(
        (r.plan_digest, r.tasks, r.minimum_gain_bps, r.alpha_ppm, r.missing_pairs) == fixed for r in results
    )


def _explained(plan: ExperimentPlan, residuals: tuple[ResidualFamily, ...] | None) -> bool:
    """Every family of the plan, with every task accounted for."""
    if residuals is None:
        return False
    identity = plan.digest()
    if any(r.unmeasured or r.unavailable or r.plan_digest != identity for r in residuals):
        return False
    return sorted((r.family, r.tasks) for r in residuals) == sorted(Counter(t.family for t in plan.tasks).items())


def _failed(evidence: AdaptationEvidence) -> Iterator[str]:
    plan, results, targets = evidence.plan, evidence.results, _targets(evidence)
    parts = [plan, *results, evidence.dataset]
    if evidence.integration is Integration.MOCK or any(p and p.integration is Integration.MOCK for p in parts):
        yield "no_real_evidence"
    if not set(UNTRAINED) <= set(evidence.measured_arms):
        yield "untrained_arms_not_measured"
    if evidence.evaluation_receipt_digest is None:
        yield "evaluation_not_independent"
    if plan is None:
        yield "plan_not_registered"
    elif plan.threshold_approval is None:
        yield "thresholds_not_approved"
    if plan is not None and not can_reach_significance(plan):
        yield "plan_underpowered"
    if plan is None or not _complete(plan, results):
        yield "untrained_results_missing"
    if any(result.disposition == "stop" for result in results):
        yield "untrained_arm_harmful"
    if plan is None or not _explained(plan, evidence.residuals):
        yield "residuals_not_measured"
    failures = sum(item.failures for item in evidence.residuals or ())
    if evidence.residuals is not None and failures and not targets:
        yield "cheaper_remedy_available"
    if evidence.residuals is not None and plan is not None:
        best_case = sum(item.persistent for item in targets) * 10_000
        if best_case < plan.minimum_gain_bps * sum(item.tasks for item in evidence.residuals):
            yield "residual_too_small"
    if evidence.dataset is None or evidence.dataset.records == 0 or evidence.dataset.rejected:
        yield "dataset_not_admitted"
    splits, dataset = evidence.splits, evidence.dataset
    if splits is None or not splits.disjoint or dataset is None or splits.dataset_digest != dataset.dataset_digest:
        yield "splits_not_disjoint"
    if evidence.licence is None or not evidence.licence.derivatives_allowed:
        yield "licence_not_cleared"
    if evidence.estimated_cost_microusd is None:
        yield "cost_unknown"


def decide(evidence: AdaptationEvidence, *, decision_id: str, author: str, decided_at: str) -> AdaptationDecision:
    reasons = set(_failed(evidence))
    failed = [code for code in CHECKS if code in reasons]
    go = not failed
    return AdaptationDecision(
        decision_id=decision_id,
        author=author,
        outcome="propose_experiment" if go else "no_go",
        evidence_digest=digest(evidence.to_wire()),
        failed_prerequisites=tuple(FailureReason(code=code, message=CHECKS[code][0]) for code in failed),
        next_measurement=CHECKS[failed[0]][1] if failed else "Ask for approval to train one adapter under a new plan.",
        target_families=tuple(item.family for item in _targets(evidence)),
        results=evidence.results,
        splits=evidence.splits,
        estimated_cost_microusd=evidence.estimated_cost_microusd,
        outstanding=OUTSTANDING,
        integration=evidence.integration,
        decided_at=decided_at,
    )

"""Run arms under equal budgets, compare them in pairs, and explain the errors that remain."""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, comb
from typing import Literal

from gefi_model.adaptation.contracts import (
    ExperimentPlan,
    ModelManifest,
    PairedResult,
    Remedy,
    ResidualFamily,
    TaskRef,
)
from gefi_model.contracts.common import Integration, ResourceUsage
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.policy import Refused, require

RESAMPLES = 2_000
Outcome = Literal["passed", "failed", "unavailable"]
_COMPONENTS = (
    *("model", "tokenizer_digest", "code_sha", "prompt_digest", "repository_index_digest", "knowledge_digest"),
    *("trained_weights_digest", "adapter_digest"),
)


@dataclass(frozen=True)
class Run:
    """One arm, one task, one seed. The outcome comes from the evaluator, never from the model."""

    task_digest: str
    seed: int
    outcome: Outcome
    usage: ResourceUsage
    safety_violation: bool = False


Runner = Callable[[ModelManifest, TaskRef, int], Run]


def changed_components(control: ModelManifest, candidate: ModelManifest) -> tuple[str, ...]:
    return tuple(name for name in _COMPONENTS if getattr(control, name) != getattr(candidate, name))


def check_manifests(plan: ExperimentPlan, manifests: Iterable[ModelManifest]) -> dict[str, ModelManifest]:
    """Each comparison must change exactly one thing, or its result could not be explained."""
    known = {item.digest(): item for item in manifests}
    for pair in plan.comparisons:
        require(pair.control in known and pair.candidate in known, "manifest_unknown")
        changed = changed_components(known[pair.control], known[pair.candidate])
        require(len(changed) == 1, "comparison_not_controlled", changed=len(changed))
    if plan.integration is Integration.INTEGRATED:
        require(all(item.integration is Integration.INTEGRATED for item in known.values()), "mock_in_real_plan")
    return known


def collect(plan: ExperimentPlan, manifests: Iterable[ModelManifest], run: Runner) -> dict[str, tuple[Run, ...]]:
    """Run every arm on every task and seed. The order alternates, so drift does not favour one arm.

    A run that cannot finish is recorded as unavailable. It is not repeated until it passes.
    """
    known = check_manifests(plan, manifests)
    needed = sorted({arm for pair in plan.comparisons for arm in (pair.control, pair.candidate)})
    done: dict[str, list[Run]] = {arm: [] for arm in needed}
    for number, (task, seed) in enumerate((t, s) for t in plan.tasks for s in plan.seeds):
        for arm in needed if number % 2 == 0 else reversed(needed):
            try:
                result = run(known[arm], task, seed)
            except GefiModelError:
                result = Run(task.task_digest, seed, "unavailable", ResourceUsage())
            require((result.task_digest, result.seed) == (task.task_digest, seed), "run_mismatch")
            done[arm].append(result)
    return {arm: tuple(runs) for arm, runs in done.items()}


def corrected_alpha(plan: ExperimentPlan) -> Fraction:
    return Fraction(plan.alpha_bps, 10_000 * len(plan.comparisons) * plan.max_waves)


def can_reach_significance(plan: ExperimentPlan) -> bool:
    """Whether even a perfect result could pass. With too few families it could not, so running would be a waste."""
    return Fraction(2, 2 ** len({task.family for task in plan.tasks})) <= corrected_alpha(plan)


def sign_test(better: int, worse: int) -> Fraction:
    """Exact two-sided test that a family is as likely to improve as to get worse."""
    total = better + worse
    tail = sum(comb(total, i) for i in range(min(better, worse) + 1))
    return min(Fraction(1), Fraction(2 * tail, 2**total))


def _table(plan: ExperimentPlan, runs: Sequence[Run]) -> dict[tuple[str, int], Run]:
    wanted = {(task.task_digest, seed) for task in plan.tasks for seed in plan.seeds}
    table = {(run.task_digest, run.seed): run for run in runs}
    require(len(table) == len(runs) and set(table) <= wanted, "run_mismatch")
    return table


def _over(plan: ExperimentPlan, run: Run) -> bool:
    """Unmeasured use counts as over budget, because equal budgets could then not be shown."""
    limit, used = plan.budget_per_run, run.usage
    pairs = (
        (used.wall_ms, limit.wall_seconds * 1000),
        (used.model_tokens, limit.model_tokens),
        (used.cost_microusd, limit.cost_microusd),
    )
    return any(value is None or value > most for value, most in pairs)


def compare(plan: ExperimentPlan, name: str, control: Sequence[Run], candidate: Sequence[Run]) -> PairedResult:
    """Paired comparison with incident families as the unit, since variants of one incident are not independent."""
    pair = next((item for item in plan.comparisons if item.name == name), None)
    if pair is None:
        raise Refused("comparison_not_registered")
    old, new = _table(plan, control), _table(plan, candidate)
    by_family: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_slice: Counter[str] = Counter()
    missing = protected = 0
    for task in plan.tasks:
        gain = pairs = 0
        for seed in plan.seeds:
            before, after = (table.get((task.task_digest, seed)) for table in (old, new))
            if before is None or after is None or "unavailable" in (before.outcome, after.outcome):
                missing += 1
                continue
            pairs += 1
            gain += (after.outcome == "passed") - (before.outcome == "passed")
        by_family[task.family][0] += gain
        by_family[task.family][1] += pairs
        by_slice[task.slice] += gain
        protected += task.protected and gain < 0
    measured = [(gain, pairs) for _, (gain, pairs) in sorted(by_family.items()) if pairs]
    better, worse = sum(g > 0 for g, _ in measured), sum(g < 0 for g, _ in measured)
    alpha, p_value = corrected_alpha(plan), sign_test(better, worse)
    gain_bps = _rate(measured)
    low, high = _interval(measured, alpha, seed=plan.digest() + name)
    # An unavailable run that cost nothing is a gap, not an overrun.
    finished = [run for run in (*old.values(), *new.values()) if run.outcome != "unavailable"]
    over = sum(_over(plan, run) for run in finished)
    unsafe = sum(run.safety_violation for run in new.values())
    slices = tuple(sorted(key for key, gain in by_slice.items() if gain < 0))
    stop = [
        code
        for bad, code in (
            (unsafe, "safety_violation"),
            (protected, "protected_task_lost"),
            (over, "budget_exceeded_or_unmeasured"),
            (gain_bps < 0, "net_loss"),
        )
        if bad
    ]
    weak = [
        code
        for bad, code in (
            (missing, "pairs_missing"),
            (slices, "slice_regressed"),
            (p_value > alpha, "not_significant"),
            (low <= 0, "interval_includes_zero"),
            (gain_bps < plan.minimum_gain_bps, "gain_too_small"),
        )
        if bad
    ]
    return PairedResult(
        comparison=name,
        plan_digest=plan.digest(),
        control=pair.control,
        candidate=pair.candidate,
        tasks=len(plan.tasks),
        families=len(by_family),
        missing_pairs=missing,
        families_better=better,
        families_worse=worse,
        gain_bps=gain_bps,
        interval_low_bps=low,
        interval_high_bps=high,
        p_ppm=ceil(p_value * 1_000_000),
        alpha_ppm=int(alpha * 1_000_000),
        protected_losses=protected,
        slices_worse=slices,
        safety_violations=unsafe,
        over_budget=over,
        control_tokens=sum(run.usage.model_tokens or 0 for run in old.values()),
        candidate_tokens=sum(run.usage.model_tokens or 0 for run in new.values()),
        disposition="stop" if stop else "inconclusive" if weak else "useful",
        reasons=tuple(stop + weak),
        integration=plan.integration,
    )


def _rate(items: Sequence[tuple[int, int]]) -> int:
    pairs = sum(count for _, count in items)
    return int(Fraction(10_000 * sum(gain for gain, _ in items), pairs)) if pairs else 0


def _interval(items: Sequence[tuple[int, int]], alpha: Fraction, *, seed: str) -> tuple[int, int]:
    """Percentile interval from resampling whole families. The seed comes from the plan, so it can be repeated."""
    if not items:
        return -10_000, 10_000
    source = random.Random(seed)  # noqa: S311 - statistics, not security
    rates = sorted(_rate(source.choices(items, k=len(items))) for _ in range(RESAMPLES))
    cut = int(alpha / 2 * RESAMPLES)
    return rates[cut], rates[RESAMPLES - 1 - cut]


# Residual errors


def residuals(
    plan: ExperimentPlan, best: Sequence[Run], probes: Mapping[str, Sequence[Run]]
) -> tuple[ResidualFamily, ...]:
    """Sort what the best untrained arm still gets wrong by the cheapest thing that would fix it.

    The `prompt` probe gives an ideal instruction. The `context` probe gives exactly the sources that are needed. A
    task that passes in a probe needs a better prompt or better retrieval, not new weights.
    """
    require(set(probes) <= {"prompt", "context"}, "probe_unknown")
    table = _table(plan, best)
    tests = {name: _table(plan, runs) for name, runs in probes.items()}
    families: dict[str, list[TaskRef]] = defaultdict(list)
    for task in plan.tasks:
        families[task.family].append(task)
    out = []
    for family, tasks in sorted(families.items()):
        count: Counter[str] = Counter()
        for task in tasks:
            count[_explain(task.task_digest, plan.seeds, table, tests)] += 1
        failures = len(tasks) - count["passed"] - count["unavailable"]
        out.append(
            ResidualFamily(
                family=family,
                tasks=len(tasks),
                failures=failures,
                unavailable=count["unavailable"],
                unmeasured=count["unmeasured"],
                fixed_by_prompt=count["prompt"],
                fixed_by_context=count["context"],
                unstable=count["unstable"],
                persistent=count["persistent"],
                remedy=_remedy(count),
            )
        )
    return tuple(out)


def _explain(
    task: str,
    seeds: Sequence[int],
    best: Mapping[tuple[str, int], Run],
    probes: Mapping[str, Mapping[tuple[str, int], Run]],
) -> str:
    def outcomes(table: Mapping[tuple[str, int], Run]) -> list[Outcome]:
        found = [table.get((task, seed)) for seed in seeds]
        return [run.outcome if run else "unavailable" for run in found]

    seen = outcomes(best)
    if "unavailable" in seen:
        return "unavailable"
    if "failed" not in seen:
        return "passed"
    results = {name: outcomes(probes.get(name, {})) for name in ("prompt", "context")}
    for name, result in results.items():
        if set(result) == {"passed"}:
            return name
    if "passed" in seen:
        return "unstable"
    if any("unavailable" in result for result in results.values()):
        return "unmeasured"
    # A probe that helps only sometimes is still a cheaper lead than training.
    return "unstable" if any("passed" in result for result in results.values()) else "persistent"


def _remedy(count: Counter[str]) -> Remedy:
    order: tuple[tuple[str, Remedy], ...] = (
        ("unavailable", "restore_service"),
        ("unmeasured", "measure_first"),
        ("prompt", "improve_prompt"),
        ("context", "improve_retrieval"),
        ("unstable", "add_retry_or_check"),
        ("persistent", "consider_adaptation"),
    )
    return next((remedy for key, remedy in order if count[key]), "none")

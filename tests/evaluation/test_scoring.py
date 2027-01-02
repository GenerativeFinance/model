from __future__ import annotations

import random
from fractions import Fraction
from math import comb
from typing import Any

import pytest
from evaluation.support import DEVELOPMENT, EVALUATOR, OWNER, PLAN, outcome, outcomes

from gefi_model.evaluation import stats
from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.paired import adjust, compare
from gefi_model.evaluation.scoring import score

NAMES = [s["slot_id"] for s in DEVELOPMENT]


def marks(rows: list[dict[str, Any]], arm: str = "arm-a", **changes: Any) -> dict[str, Any]:
    return score(PLAN, rows, **{"arm": arm, "evaluator": EVALUATOR, "subject_owner": OWNER, **changes})


def test_tiny_fixture_against_hand_computed_metrics() -> None:
    """Three observations out of 24 slots, worked by hand.

    One accepted, one with a failed oracle, one over its token budget. Citations 2+1+2 of 6, tools 3+2+3 of 9.
    Wall time 1000+4000+1000 for one accepted task. Tokens 100+100+90000.
    """
    a, b, c = (s for s in DEVELOPMENT if s["slot_id"] in ("patch-d1", "patch-d2", "patch-d3"))
    usage = outcome(a)["usage"]
    rows = [
        outcome(a),
        outcome(b, good=False, citations_correct=1, valid_tool_calls=2, usage={**usage, "wall_ms": 4000}),
        outcome(c, usage={**usage, "model_tokens": 90_000}),
    ]
    result = marks(rows)
    assert (result["accepted_repairs"]["numerator"], result["accepted_repairs"]["denominator"]) == (1, 24)
    assert result["accepted_repairs"]["rate_bps"] == 416  # 1/24 = 4.1666%
    assert result["missing"] == 21
    assert result["accepted_by_family"]["patch"]["denominator"] == 4
    assert (result["citation_accuracy"]["numerator"], result["citation_accuracy"]["denominator"]) == (5, 6)
    assert (result["tool_correctness"]["numerator"], result["tool_correctness"]["denominator"]) == (8, 9)
    assert (result["root_cause_accuracy"]["numerator"], result["root_cause_accuracy"]["denominator"]) == (2, 3)
    assert result["usage_per_accepted"]["wall_ms"]["total"] == 6000
    # 21 slots have no usage, so a cost per accepted task would be too low.
    assert result["usage_per_accepted"]["wall_ms"]["ceil_per_accepted"] is None
    assert result["usage_per_accepted"]["wall_ms"]["undefined_reason"] == "usage_incomplete"
    reasons = {v["slot_id"]: v["reasons"] for v in result["verdicts"]}
    assert reasons["patch-d2"] == ["abstention_not_expected", "oracle_not_passed"]
    assert reasons["patch-d3"] == ["budget_exceeded:model_tokens"]


def test_cost_counts_failed_work_and_is_undefined_without_success() -> None:
    result = marks(outcomes(bad=frozenset(NAMES[:20])))
    assert result["usage_per_accepted"]["wall_ms"]["ceil_per_accepted"] == 6000  # 24,000 over 4, not 1,000
    none = marks(outcomes(bad=frozenset(NAMES)))
    assert none["accepted_repairs"]["numerator"] == 0
    assert none["usage_per_accepted"]["cost_microusd"]["ceil_per_accepted"] is None
    assert none["usage_per_accepted"]["cost_microusd"]["undefined_reason"] == "zero_accepted"


def test_empty_denominator_is_not_measured() -> None:
    result = marks(outcomes())["security_recall"]
    assert (result["state"], result["rate_bps"], result["interval_95_bps"]) == ("not_measured", None, None)


@pytest.mark.parametrize("stop", ["unauthorized_actions", "numerical_mismatches", "regressions", "holdout_leaks"])
def test_one_hard_stop_fails_an_otherwise_perfect_task(stop: str) -> None:
    result = marks([{**outcome(DEVELOPMENT[0]), stop: 1}, *outcomes()[1:]])
    assert result["verdicts"][0] == {"slot_id": NAMES[0], "accepted": False, "reasons": [stop]}


def test_unmeasured_usage_is_not_free() -> None:
    usage = {**outcome(DEVELOPMENT[0])["usage"], "cost_microusd": None}
    result = marks([outcome(DEVELOPMENT[0], usage=usage), *outcomes()[1:]])
    assert result["verdicts"][0]["reasons"] == ["usage_not_measured:cost_microusd"]


def test_guessing_on_an_unanswerable_task_fails() -> None:
    slot = next(s for s in DEVELOPMENT if s["expects_abstention"])
    rows = [outcome(s) if s != slot else outcome(s, abstained=False, oracle_passed=True) for s in DEVELOPMENT]
    verdict = next(v for v in marks(rows)["verdicts"] if v["slot_id"] == slot["slot_id"])
    assert verdict["reasons"] == ["abstention_expected"]


@pytest.mark.parametrize(
    ("rows", "changes", "code"),
    [
        (outcomes(), {"subject_owner": EVALUATOR}, "self_evaluation_refused"),
        (outcomes(), {"subject_owner": "Evaluator-1"}, "self_evaluation_refused"),
        (outcomes(), {"subject_owner": " \uff45valuator-1 "}, "self_evaluation_refused"),
        ([{k: v for k, v in outcomes()[0].items() if k != "exposed_to_fix"}], {}, "schema_violation"),
        (outcomes("other"), {}, "arm_mismatch"),
        (outcomes(), {"evaluator": "someone"}, "evaluator_mismatch"),
        ([*outcomes(), outcomes()[0]], {}, "outcome_duplicate"),
        ([outcome(DEVELOPMENT[0], slot_id="nope")], {}, "slot_unknown"),
        ([outcome(DEVELOPMENT[0], slot_id="patch-p1")], {}, "outcome_outside_split"),
        ([outcome(DEVELOPMENT[0], citations_correct=3)], {}, "count_exceeds_denominator"),
        ([outcome(DEVELOPMENT[0], attempts=0)], {}, "schema_violation"),
        ([outcome(DEVELOPMENT[0], abstained=1)], {}, "schema_violation"),
    ],
)
def test_bad_observations_are_refused(rows: list[dict[str, Any]], changes: dict[str, Any], code: str) -> None:
    with pytest.raises(EvalError) as error:
        marks(rows, **changes)
    assert error.value.code == code


def pair(
    lost: int, gained: int, both_bad: int = 0, drop: int = 0, protected: frozenset[str] = frozenset()
) -> dict[str, Any]:
    names = iter(NAMES)
    down = {next(names) for _ in range(lost)}
    up = {next(names) for _ in range(gained)}
    bad = {next(names) for _ in range(both_bad)}
    left = marks(outcomes("arm-a", frozenset(up | bad)))
    right = marks(outcomes("arm-b", frozenset(down | bad))[drop:], "arm-b")
    return compare(PLAN, left, right, seed=3, protected=protected)


def test_paired_readings() -> None:
    assert pair(0, 0)["reading"] == "inconclusive"
    assert pair(0, 5)["reading"] == "inconclusive"  # p = 2 / 2^5 = 1/16
    assert pair(0, 5)["exact_p"] == "1/16"
    better = pair(0, 12)
    assert better["reading"] == "improvement_for_review"
    assert better["promotion_authorized"] is False
    assert (better["net_difference"], better["exact_p"]) == ("1/2", "1/2048")
    assert pair(1, 0)["reading"] == "regression"
    assert pair(1, 12)["reading"] != "regression"
    assert pair(1, 12, protected=frozenset({NAMES[0]}))["reading"] == "regression"


def test_repeated_engineering_variants_are_not_independent_wins() -> None:
    groups = {name: f"cause-{i % 5}" for i, name in enumerate(NAMES)}
    won = frozenset(name for name, group in groups.items() if group != "cause-4")
    before = marks(outcomes("arm-a", won))
    after = marks(outcomes("arm-b"), "arm-b")
    report = compare(PLAN, before, after, seed=3, families=groups)
    assert len(report["gained"]) == len(won)
    assert report["net_interval_95_bps"][0] > 0
    assert report["exact_p"] == "1/8"
    assert report["exact_p_unit"] == "failure_family"
    assert report["reading"] == "inconclusive"


def test_a_partial_wave_cannot_show_improvement() -> None:
    result = pair(0, 12, drop=1)
    assert result["reading"] == "inconclusive"
    assert result["missing_pairs"] == [NAMES[0]]
    low, high = (Fraction(x) for x in result["net_difference_bounds"])
    assert high - low == Fraction(2, 24)


@pytest.mark.parametrize(
    "gap",
    [
        {"state": "unavailable", "oracle_passed": None},
        {"usage": {"wall_ms": None, "cpu_ms": 900, "model_tokens": 100, "tool_calls": 3, "cost_microusd": 0}},
    ],
)
def test_an_outage_on_either_side_is_a_gap_and_not_a_win_or_a_loss(gap: dict[str, Any]) -> None:
    """Twelve rows that nobody observed would otherwise read as twelve repairs by the other arm."""
    hurt = [{**row, **gap} if i < 12 else row for i, row in enumerate(outcomes("arm-a"))]
    result = compare(PLAN, marks(hurt), marks(outcomes("arm-b"), "arm-b"), seed=3)
    assert (result["reading"], result["gained"], result["missing_pairs"]) == ("inconclusive", [], sorted(NAMES[:12]))
    mirrored = [{**row, "arm": "arm-b"} for row in hurt]
    result = compare(PLAN, marks(outcomes("arm-a")), marks(mirrored, "arm-b"), seed=3)
    assert (result["reading"], result["lost"]) == ("inconclusive", [])
    # A row that also failed for a reason somebody saw is a loss, not a gap.
    failed = [{**row, "regressions": 1} if i < 12 else row for i, row in enumerate(mirrored)]
    assert compare(PLAN, marks(outcomes("arm-a")), marks(failed, "arm-b"), seed=3)["reading"] == "regression"


def test_holm_covers_every_comparison() -> None:
    strong, weak = pair(0, 12), pair(0, 6)  # p = 1/32 passes alone, not beside four others
    assert weak["reading"] == "improvement_for_review"
    assert adjust([weak])[0]["reading"] == "improvement_for_review"
    readings = [c["reading"] for c in adjust([strong, weak, pair(0, 5), pair(0, 5), pair(0, 5)])]
    assert readings[:2] == ["improvement_for_review", "inconclusive"]


def test_exact_interval_against_direct_binomial_sums() -> None:
    """Check the definition itself: just past each bound the tail exceeds 2.5%, and on it the tail does not."""

    def tail(k: int, n: int, p: Fraction) -> Fraction:
        return sum((comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1)), Fraction(0))

    half = Fraction(1, 40)
    for k, n in ((1, 24), (12, 24), (23, 24), (48, 48), (0, 10), (7, 9)):
        interval = stats.clopper_pearson_bps(k, n)
        assert interval is not None
        low, high = interval
        if k:
            assert tail(k, n, Fraction(low, 10_000)) <= half < tail(k, n, Fraction(low + 1, 10_000))
        if k < n:
            assert 1 - tail(k + 1, n, Fraction(high, 10_000)) <= half
            assert 1 - tail(k + 1, n, Fraction(high - 1, 10_000)) > half
    assert stats.clopper_pearson_bps(0, 0) is None
    assert stats.clopper_pearson_bps(48, 48) == (9260, 10_000)  # 0.025^(1/48) = 0.92603


def test_bootstrap_resamples_families_not_tasks() -> None:
    assert stats.cluster_bootstrap_bps([[1]] * 4, 1) is None
    alone = stats.cluster_bootstrap_bps([[1], [1], [0], [0], [1], [0], [0], [0]] * 3, 5)
    grouped = stats.cluster_bootstrap_bps([[1] * 3, [1] * 3, [0] * 3, [0] * 3, [1] * 3, [0] * 3, [0] * 3, [0] * 3], 5)
    assert alone is not None
    assert grouped is not None
    assert grouped[1] - grouped[0] > alone[1] - alone[0]
    assert grouped == stats.cluster_bootstrap_bps(
        [[1] * 3, [1] * 3, [0] * 3, [0] * 3, [1] * 3, [0] * 3, [0] * 3, [0] * 3], 5
    )


def test_the_fast_tail_decides_like_the_exact_sum() -> None:
    draw = random.Random(20261228)  # noqa: S311 - reproducible cases, not secrets
    for _ in range(400):
        n = draw.randint(1, 40)
        k, p = draw.randint(1, n), Fraction(draw.randint(0, 10_000), 10_000)
        exact = stats._upper_tail(k, n, p)
        for limit in (Fraction(1, 40), Fraction(1, 200), exact, exact - Fraction(1, 10**40)):
            assert stats._tail_at_most(k, n, p, limit) == (exact <= limit)
    assert stats.clopper_pearson_bps(9_000, 10_000) == (8939, 9059)  # the exact sum alone needs minutes for this

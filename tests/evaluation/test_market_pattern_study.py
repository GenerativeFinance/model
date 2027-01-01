"""Approval boundaries and causal walk-forward comparisons on invented data."""

from __future__ import annotations

from fractions import Fraction

import pytest
from evaluation.pattern_fixtures import register, study
from pydantic import ValidationError

from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.patterns.paired import interval
from gefi_model.evaluation.patterns.study import _net, evaluate
from gefi_model.evaluation.patterns.study_spec import YEAR, Costs, Plan, Tape


def test_manifest_reproduction_complete_universe_and_sealed_partition() -> None:
    plan, tapes = study(280)
    assert all("execution" not in row for row in plan.to_wire()["universe"])
    first = evaluate(plan, tapes)
    restored = Plan.model_validate_json(plan.model_dump_json())
    assert evaluate(restored, tuple(reversed(tapes))) == first
    assert digest(first) == digest(evaluate(restored, tapes))
    assert (first["status"], first["integration"], first["qualifies"]) == ("synthetic_scored", "mock", "nothing")
    assert any(part["purged"] > 0 for part in first["folds"])
    for fold in first["folds"]:
        visible = {market["market"] for market in fold["markets"]}
        assert ("rate" in visible) is fold["sealed_time"]
        for cell in fold["markets"]:
            assert cell["scheduled"] == cell["scored"] + sum(cell["exclusions"].values())
    arms = first["results"]
    assert {arm["partition"] for arm in arms if arm["market"] == "rate"} == {"holdout"}
    assert all(arm["net_ppm"] is None for arm in arms if arm["market"] == "rate")
    assert {arm["economic_status"] for arm in arms if arm["market"] == "rate"} == {"costs_unavailable"}
    methods = [
        arm["scored"] for arm in arms if (arm["market"], arm["horizon"], arm["partition"]) == ("equity", 2, "holdout")
    ]
    assert len(set(methods)) == 1
    with pytest.raises(EvalError, match="study_universe_mismatch"):
        evaluate(plan, tapes[:-1])
    with pytest.raises(ValidationError, match="duplicate study rule set"):
        Plan.model_validate_json(
            plan.model_copy(
                update={"variants": (*plan.variants, plan.variants[0].model_copy(update={"id": "copy"}))}
            ).model_dump_json()
        )


def test_future_suffix_cannot_change_training_transform_or_issued_forecasts() -> None:
    plan, tapes = study(280, dirty=False)
    initial = evaluate(plan, tapes)
    early = initial["folds"][0]
    boundary = early["end"] + 6
    first = tapes[0]
    changed = tuple(
        bar.model_copy(update={"open": bar.open * 2, "high": bar.high * 2, "low": bar.low * 2, "close": bar.close * 2})
        if bar.slot > boundary and bar.open and bar.high and bar.low and bar.close
        else bar
        for bar in first.bars
    )
    edited = (Tape(first.market, changed), *tapes[1:])
    with pytest.raises(EvalError, match="study_tape_mismatch"):
        evaluate(plan, edited)
    later = evaluate(register(edited, 280), edited)
    assert later["folds"][0] == early
    assert any(
        a["training_sha256"] != b["training_sha256"] for a, b in zip(initial["folds"], later["folds"], strict=True)
    )


def test_a_cost_adjusted_loss_cannot_pass_as_a_gain() -> None:
    plan, tapes = study(280, dirty=False)
    result = evaluate(plan, tapes)
    arms = [
        arm
        for arm in result["results"]
        if arm["market"] == "equity"
        and arm["horizon"] == 2
        and arm["partition"] == "holdout"
        and arm["method"] == "compact"
    ]
    (candidate,) = arms
    assert Fraction(candidate["gross_ppm"]) > 0
    assert Fraction(candidate["net_ppm"]) < 0
    assert candidate["economic_status"] == "no_positive_net_observed"
    costs = Costs(fee_bps_per_side=7, slippage_bps_per_side=8, financing_bps_yearly=20, borrow_bps_yearly=30)
    assert _net(4000, -1, costs, YEAR) == -4000
    assert _net(0, 0, costs, YEAR) == 0


def test_missing_difficult_fold_cannot_be_ignored_or_turned_into_fills() -> None:
    plan, tapes = study(280, dirty=False)
    first = tapes[0]
    altered = tuple(
        bar.model_copy(update={"state": "halt"})
        if plan.first_test - 6 <= bar.slot < plan.first_test + plan.fold_bars + 8
        else bar
        for bar in first.bars
    )
    revised = (Tape(first.market, altered), *tapes[1:])
    result = evaluate(register(revised, 280), revised)
    assert result["status"] == "incomplete_folds"
    first_score = result["folds"][0]["markets"][0]
    assert first_score["scheduled"] > 0
    assert first_score["scored"] == 0
    assert "positive_fixture_interval" not in {arm["economic_status"] for arm in result["results"]}


def test_paired_blocks_never_bridge_gaps_and_track_multiplicity() -> None:
    plan, _ = study(280)
    pairs = [(slot, 500) for slot in (*range(8), *range(10, 16), 19)]
    bound = interval(pairs, plan)
    assert bound == interval(pairs, plan)
    assert bound["run_lengths"] == [8, 6, 1]
    assert (bound["represented"], bound["calendar_exclusions"], bound["eligible_blocks"]) == (14, 1, 12)
    assert bound["interval_ppm"] == ["500", "500"]
    assert interval([(i * 3, 500) for i in range(10)], plan)["interval_ppm"] is None


def test_cutoff_keeps_later_outcomes_unavailable() -> None:
    plan, tapes = study(280, dirty=False)
    cutoff = tapes[0].market.close_time(plan.stop_test - 1)
    bounded = Plan.model_validate_json(plan.model_copy(update={"outcome_cutoff": cutoff}).model_dump_json())
    original = evaluate(plan, tapes)
    clipped = evaluate(bounded, tapes)
    final = [fold for fold in clipped["folds"] if fold["sealed_time"]]
    assert any("label_after_cutoff" in row["exclusions"] for fold in final for row in fold["markets"])
    for previous, current in zip(original["folds"], clipped["folds"], strict=True):
        if current["sealed_time"]:
            assert [r["predictions_sha256"] for r in previous["markets"]] == [
                r["predictions_sha256"] for r in current["markets"]
            ]

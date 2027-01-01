"""Transfer, execution and adversarial tests for the public synthetic campaign."""

from __future__ import annotations

from copy import deepcopy
from fractions import Fraction

import pytest
from evaluation.cross_market_cases import FAMILIES, leaked_oracle, recognition_study, registered_campaign
from evaluation.pattern_fixtures import prices
from pydantic import ValidationError

from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.patterns.campaign import Campaign, evaluate_campaign, verify_campaign
from gefi_model.evaluation.patterns.paired import interval
from gefi_model.evaluation.patterns.study import Evaluator, Json, _features, evaluate
from gefi_model.evaluation.patterns.study_spec import BASELINES, Execution, Tape, tape_identity

type Scored = tuple[Campaign, tuple[Tape, ...], Json]


@pytest.fixture(scope="module")
def scored() -> Scored:
    campaign, tapes = registered_campaign(320)
    return campaign, tapes, evaluate_campaign(campaign, tapes)


def test_frozen_campaign_keeps_every_attempt_and_market_horizon(scored: Scored) -> None:
    campaign, tapes, report = scored
    restored = Campaign.model_validate_json(campaign.model_dump_json())
    verify_campaign(restored, tuple(reversed(tapes)), report)
    assert report["status"] == "synthetic_scored"
    assert report["integration"] == "mock"
    assert report["qualifies"] == "nothing"
    assert [row["family"] for row in report["families"]] == list(FAMILIES)
    assert len(report["primary_results"]) == 48
    assert report["primary_markets"] == ["futures", "fx"]
    assert report["primary_multiplicity_looks"] == 2 * len(report["primary_results"])
    assert report["primary_interval_looks"] >= report["primary_multiplicity_looks"]
    for row in report["families"]:
        study = row["study"]
        assert study["variants"] == ["compact", "wide"]
        assert {arm["method"] for arm in study["results"]} == {*BASELINES, "compact", "wide"}
        for fold in study["folds"]:
            visible_holdouts = {market["market"] for market in fold["markets"]} & campaign.sealed_markets
            assert visible_holdouts == (campaign.sealed_markets if fold["sealed_time"] else set())
            for market in fold["markets"]:
                assert market["scheduled"] == market["scored"] + sum(market["exclusions"].values())
        assert any(fold["purged"] for fold in study["folds"])
    with pytest.raises(EvalError, match="study_universe_mismatch"):
        evaluate_campaign(campaign, tapes[:3] + tapes[4:])
    with pytest.raises(ValidationError, match="duplicate campaign family"):
        Campaign(families=(campaign.plan.family, campaign.plan.family), plan=campaign.plan)


def test_selective_reporting_cannot_remove_a_market_variant_or_fold(scored: Scored) -> None:
    campaign, tapes, report = scored
    edited = deepcopy(report)
    study = edited["families"][0]["study"]
    study["results"] = [row for row in study["results"] if row["market"] != "commodity" and row["method"] != "wide"]
    study["folds"].pop()
    with pytest.raises(EvalError, match="market_pattern_campaign_report_mismatch"):
        verify_campaign(campaign, tapes, edited)


def test_marks_and_borrow_refusals_do_not_become_trades() -> None:
    campaign, tapes = registered_campaign(460)
    plan = campaign.plan
    priced = evaluate(plan, tapes)
    first = plan.universe[0]
    blocked = first.model_copy(
        update={"execution": Execution(shortable=False, unfillable_slots=tuple(range(first.last_slot + 1)))}
    )
    constrained = evaluate(plan.model_copy(update={"universe": (blocked, *plan.universe[1:])}), tapes)
    pairs = zip(priced["results"], constrained["results"], strict=True)
    refusals = 0
    for old, new in pairs:
        if new["market"] != "equity":
            continue
        assert old["accuracy"] == new["accuracy"]
        assert old["paired_brier_gain"] == new["paired_brier_gain"]
        assert old["scored"] == new["scored"]
        assert new["economic_status"] == "insufficient_executable_fills"
        assert new["costed"] == 0
        assert new["net_ppm"] is None
        assert new["turnover_sides"] is None
        refusals += old["borrow_refusals"]
    assert refusals > 0
    for fold in constrained["folds"]:
        row = next(market for market in fold["markets"] if market["market"] == "equity")
        assert row["unavailable_execution_fills"] == row["scored"]


def test_injected_future_prices_cannot_fit_or_rewrite_the_earlier_fold(scored: Scored) -> None:
    campaign, tapes, original = scored
    plan = campaign.plan
    first_fold = original["families"][0]["study"]["folds"][0]
    future = first_fold["end"] + plan.stride
    revised_tape = Tape(
        tapes[0].market,
        tuple(
            bar.model_copy(
                update={
                    "open": 8_000 + bar.open,
                    "high": 8_000 + bar.high,
                    "low": 8_000 + bar.low,
                    "close": 8_000 + bar.close,
                }
            )
            if bar.slot > future and bar.open and bar.high and bar.low and bar.close
            else bar
            for bar in tapes[0].bars
        ),
    )
    changed = (revised_tape, *tapes[1:])
    with pytest.raises(EvalError, match="study_tape_mismatch"):
        evaluate(plan, changed)
    member = plan.universe[0].model_copy(update={"tape_sha256": tape_identity(revised_tape)})
    revised_plan = plan.model_copy(update={"universe": (member, *plan.universe[1:])})
    revised = Evaluator(revised_plan, changed, sealed_markets=campaign.sealed_markets).run()
    assert revised["folds"][0] == first_fold


def test_heldout_market_never_changes_a_training_fit(scored: Scored) -> None:
    campaign, tapes, original = scored
    plan = campaign.plan
    target = tapes[-1]
    withheld = Tape(target.market, tuple(bar.model_copy(update={"state": "halt"}) for bar in target.bars))
    member = plan.universe[-1].model_copy(update={"tape_sha256": tape_identity(withheld)})
    revised_plan = plan.model_copy(update={"universe": (*plan.universe[:-1], member)})
    study = Evaluator(revised_plan, (*tapes[:-1], withheld), sealed_markets=campaign.sealed_markets).run()
    actual = original["families"][0]["study"]
    assert study["status"] == "incomplete_folds"
    assert [row["training_sha256"] for row in study["folds"]] == [row["training_sha256"] for row in actual["folds"]]
    assert not any(row["economic_status"] == "positive_fixture_interval" for row in study["results"])


def test_apparently_profitable_label_leak_is_never_an_admitted_attempt() -> None:
    campaign, tapes = registered_campaign(800)
    oracle = leaked_oracle(campaign, tapes[-1])
    assert oracle["status"] == "rejected_target_available_after_decision"
    assert oracle["availability_violations"] == oracle["scheduled_executable"] > 0
    assert Fraction(oracle["gross_ppm"]) > 0
    assert Fraction(oracle["net_ppm"]) > 0


def test_scripted_recognition_labels_are_independent_and_include_flat_controls() -> None:
    rows = recognition_study()
    assert len(rows) == 120
    for item in rows:
        score = item["score"]
        if item["scenario"] == "flat_control":
            assert score["true_positives"] == 0
            assert score["false_positives"] == 0
            assert score["recall"] is None
        else:
            assert score["true_positives"] == 1
            assert score["false_negatives"] == 0
            assert max(score["delays_bars"]) == (4 if item["family"] == "trend" and item["variant"] == "wide" else 0)


def test_volatility_event_can_condition_a_forecast_without_implying_a_direction() -> None:
    campaign, tapes = registered_campaign(320)
    target = tapes[-1].market
    plan = campaign.plan.model_copy(update={"family": "volatility_cluster"})
    quiet = tuple(prices(target, [10_000] * 16))
    volatile = tuple(prices(target, [10_000] * 12 + [10_400, 10_000, 10_400, 10_000]))
    quiet_features = _features(plan, Tape(target, quiet), {bar.slot: bar for bar in quiet})
    volatile_features = _features(plan, Tape(target, volatile), {bar.slot: bar for bar in volatile})
    assert quiet_features[14].signals == (0, 0)
    assert volatile_features[14].signals == (2, 2)


def test_joint_multiplicity_uses_outer_tail_ranks_on_the_same_pairs() -> None:
    campaign, _ = registered_campaign(320)
    sample = [(slot, slot**3) for slot in range(41)]
    unadjusted = interval(sample, campaign.plan, looks=1)
    adjusted = interval(sample, campaign.plan, looks=campaign.primary_looks)
    assert adjusted["paired_mean_ppm"] == unadjusted["paired_mean_ppm"]
    assert adjusted["represented"] == unadjusted["represented"] == len(sample)
    assert adjusted["interval_ppm"] is not None
    assert unadjusted["interval_ppm"] is not None
    low, high = map(Fraction, adjusted["interval_ppm"])
    inside_low, inside_high = map(Fraction, unadjusted["interval_ppm"])
    assert low < inside_low < inside_high < high
    with pytest.raises(EvalError, match="pattern_resampling_multiplicity"):
        interval(sample, campaign.plan, looks=campaign.primary_looks + 1)

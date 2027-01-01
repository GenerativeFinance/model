"""Synthetic training boundaries, timing, controls and disabled candidate evidence."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from inference.regime_cases import EPOCH, STEP, fixture
from pydantic import ValidationError

from gefi_model.routing.regimes.candidates import Candidate, Learner, _scores
from gefi_model.routing.regimes.experiment import dataset_identity, evaluate, history
from gefi_model.routing.regimes.features import Aux, Point, RegimeError, Trailing


def test_fast_scores_keep_order_sensitive_rounding_and_reject_mismatched_weights() -> None:
    vector = (1.0, 1e16, -1e16, 1e-16)
    weights = ((1.0, 1.0, 1.0, -0.5), (-1.0, 0.9, 0.9, 1.0))
    reference = tuple(sum(value * weight for value, weight in zip(vector, col, strict=True)) for col in weights)
    assert _scores(vector, weights) == reference
    with pytest.raises(ValueError, match="shorter"):
        _scores(vector, (weights[0][:-1],))


@pytest.fixture(scope="module")
def result() -> dict[str, Any]:
    plan, tapes = fixture()
    return evaluate(plan, tapes)


def test_trailing_features_mask_future_auxiliary_and_reset_on_missing_slots() -> None:
    plan, tapes = fixture()
    tape = tapes[0]
    rows = history(tape, plan.features)
    sample = tape.points[19]
    future_aux = Aux(available_at=sample.available_at + 20, spread_bps=999, short_bps=14, long_bps=3000)
    changed = replace(
        tape, points=(*tape.points[:19], sample.model_copy(update={"aux": future_aux}), *tape.points[20:])
    )
    masked = history(changed, plan.features)
    assert rows[18] == masked[18]
    assert rows[19].values[:4] == masked[19].values[:4]
    assert masked[19].values[4] is None
    assert masked[19].values[6:] == (None, None)
    gap = replace(tape, points=(*tape.points[:20], *tape.points[21:]))
    assert history(gap, plan.features)[21].core_status == "warmup"
    stream = Trailing(tape.market, plan.features)
    with pytest.raises(RegimeError, match="regime_observation_order"):
        stream.push(Point(slot=0, available_at=EPOCH + STEP - 1, close=1000))


def test_training_identity_and_historical_scores_ignore_mutated_suffix(result: dict[str, Any]) -> None:
    plan, changed = fixture(late_suffix=True)
    future = evaluate(plan, changed)
    assert future["predictions_sha256"] != result["predictions_sha256"]
    assert future["folds"][0] == result["folds"][0]
    old = next(g for g in result["groups"] if (g["group"], g["value"]) == ("fold", "development"))
    new = next(g for g in future["groups"] if (g["group"], g["value"]) == ("fold", "development"))
    assert new == old
    assert [a["parameters"] for a in future["candidates"]] == [a["parameters"] for a in result["candidates"]]


def test_cross_market_transfer_remains_disabled_and_never_uses_held_labels() -> None:
    plan, tapes = fixture()
    evaluated = evaluate(plan, tapes)
    melted = tuple(
        replace(tape, labels=tuple(row.model_copy(update={"state": "trend"}) for row in tape.labels))
        if tape.market.id == plan.held_market or tape.market.venue == plan.held_venue
        else tape
        for tape in tapes
    )
    changed = evaluate(plan.model_copy(update={"dataset_sha256": dataset_identity(melted)}), melted)
    assert evaluated["predictions_sha256"] == changed["predictions_sha256"]
    assert [f["training_sha256"] for f in evaluated["folds"]] == [f["training_sha256"] for f in changed["folds"]]
    held = next(g for g in evaluated["groups"] if (g["group"], g["value"]) == ("market", "sterling"))
    assert held["arms"]["pooled"]["eligible"] == 36
    assert held["arms"]["local"]["covered"] == 0
    assert evaluated["disposition"] == "keep_control_candidate_disabled"
    assert evaluated["portfolio"]["status"] == "unavailable"
    for raw in evaluated["candidates"]:
        artifact = Candidate.model_validate_json(json.dumps(raw))
        assert not artifact.enabled
        assert artifact.training_last_slot < (72 if artifact.partition == "development" else 108)
        with pytest.raises(ValidationError, match="Input should be False"):
            Candidate.model_validate_json(artifact.model_copy(update={"enabled": True}).model_dump_json())


def test_calibration_metrics_controls_and_out_of_distribution(result: dict[str, Any]) -> None:
    summary = next(g["arms"] for g in result["groups"] if g["group"] == "all")
    assert set(summary["pooled"]["per_class_recall_ppm"]) == {"trend", "range", "volatile"}
    assert summary["pooled"]["brier_ppm"] is not None
    assert summary["pooled"]["calibration_error_ppm"] is not None
    assert summary["pooled"]["paired_vs_threshold"]["paired"] == summary["threshold"]["eligible"]
    assert summary["pooled"]["balanced_accuracy_ppm"] > summary["constant"]["balanced_accuracy_ppm"]
    assert summary["pooled"]["balanced_accuracy_ppm"] > summary["permuted_labels"]["balanced_accuracy_ppm"]
    assert summary["filtered"]["true_transitions"] > 0
    artifact = Candidate.model_validate_json(json.dumps(result["candidates"][0]))
    plan, tapes = fixture()
    row = history(tapes[0], plan.features)[18]
    learner = Learner.from_fit(artifact.parameters, artifact.settings)
    far = row.model_copy(update={"values": (10**8, *row.values[1:])})
    assert learner.push(far).reason == "distribution_shift"


def test_rejects_replaced_data_and_keeps_missing_support_unknown() -> None:
    plan, tapes = fixture()
    with pytest.raises(RegimeError, match="regime_study_identity_mismatch"):
        evaluate(plan, tapes[:-1])
    flat = tuple(
        replace(tape, labels=tuple(row.model_copy(update={"state": "range"}) for row in tape.labels)) for tape in tapes
    )
    result = evaluate(plan.model_copy(update={"dataset_sha256": dataset_identity(flat)}), flat)
    assert result["candidates"] == []
    group = next(row["arms"] for row in result["groups"] if row["group"] == "all")
    assert group["threshold"]["balanced_accuracy_ppm"] is None
    assert result["disposition"] == "keep_control_candidate_disabled"


def test_rows_arriving_after_cutoff_are_unavailable_at_that_cutoff() -> None:
    plan, tapes = fixture()
    tape = tapes[0]
    row = tape.points[20]
    late = row.model_copy(update={"available_at": row.available_at + 1, "close": 321})
    changed = replace(tape, points=(*tape.points[:20], late, *tape.points[21:]))
    clock = history(changed, plan.features)
    absent = history(replace(tape, points=(*tape.points[:20], *tape.points[21:])), plan.features)
    assert clock[20].core_status == "missing"
    assert all(value is None for value in clock[20].values)
    assert clock[21] == absent[21]

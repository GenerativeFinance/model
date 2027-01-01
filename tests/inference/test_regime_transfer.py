"""Reproduce the v2 feature inputs, clock boundaries and per-market vetoes."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from inference.regime_cases import transfer_fixture

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.routing.regimes.candidates import Candidate, ForwardFilter, Learner, ScoredInput, fit
from gefi_model.routing.regimes.experiment import Study, Tape, dataset_identity, evaluate, history
from gefi_model.routing.regimes.features import (
    CLASSES,
    EXTENDED,
    PPM,
    Aux,
    FeaturePlan,
    Point,
    ReferenceReturn,
    RegimeError,
)

type Trial = tuple[Study, tuple[Tape, ...], dict[str, Any]]


@pytest.fixture(scope="module")
def trial() -> Trial:
    study, tapes = transfer_fixture()
    return study, tapes, evaluate(study, tapes)


def _v2_quotes(tape: Tape) -> Tape:
    market = tape.market
    prices = (1000, 1100, 1100, 990, 1089)
    inverse = (0, -100_000, 0, 100_000, -100_000)
    points = tuple(
        Point(
            slot=i,
            close=price,
            available_at=market.close_at(i),
            aux=Aux(
                available_at=market.close_at(i),
                short_bps=-40,
                long_bps=-30 + 3 * i,
                curve_id="usd_2y10y",
                reference=ReferenceReturn(
                    market="reference",
                    source_sha256=digest("reference"),
                    start_at=market.close_at(i - 1),
                    end_at=market.close_at(i),
                    return_ppm=inverse[i],
                ),
            ),
        )
        for i, price in enumerate(prices)
    )
    return replace(tape, points=points)


def test_trailing_correlation_and_term_change_have_exact_sign_and_units(trial: Trial) -> None:
    _, tapes, _ = trial
    tape = _v2_quotes(tapes[0])
    plan = FeaturePlan(window=4, extended=True)
    row = history(tape, plan)[4]
    assert row.format == EXTENDED
    assert row.values[-2:] == (-PPM, 300)
    assert row.values[5] is None
    prior = tape.points[2]
    assert prior.aux is not None
    assert prior.aux.reference is not None
    mixed = prior.aux.reference.model_copy(update={"source_sha256": digest("different source")})
    mixed_aux = prior.aux.model_copy(update={"reference": mixed})
    mixed_tape = replace(tape, points=(*tape.points[:2], prior.model_copy(update={"aux": mixed_aux}), *tape.points[3:]))
    mixed_row = history(mixed_tape, plan)[4]
    assert mixed_row.values[-2:] == (None, 300)
    assert mixed_row.input_sha256 != row.input_sha256
    mismatched_cadence = prior.aux.reference.model_copy(update={"start_at": prior.aux.reference.start_at - 60})
    mismatched_aux = prior.aux.model_copy(update={"reference": mismatched_cadence})
    mismatched = replace(
        tape, points=(*tape.points[:2], prior.model_copy(update={"aux": mismatched_aux}), *tape.points[3:])
    )
    assert history(mismatched, plan)[4].values[-2:] == (None, 300)
    current = tape.points[-1]
    assert current.aux is not None
    changed = current.model_copy(update={"aux": current.aux.model_copy(update={"curve_id": "eur_2y30y"})})
    assert history(replace(tape, points=(*tape.points[:-1], changed)), plan)[4].values[-2:] == (-PPM, None)


def test_late_auxiliary_snapshot_cannot_change_published_cross_market_features(trial: Trial) -> None:
    _, tapes, _ = trial
    tape = _v2_quotes(tapes[0])
    plan = FeaturePlan(window=4, extended=True)
    row = tape.points[3]
    assert row.aux is not None
    unavailable = row.model_copy(update={"aux": None})
    late = row.model_copy(update={"aux": row.aux.model_copy(update={"available_at": row.available_at + 1})})
    missing_rows = history(replace(tape, points=(*tape.points[:3], unavailable, tape.points[4])), plan)
    late_rows = history(replace(tape, points=(*tape.points[:3], late, tape.points[4])), plan)
    assert missing_rows == late_rows
    assert late_rows[4].values[-2:] == (None, None)


def test_replay_preserves_weak_label_exclusions_and_parameter_lineage(trial: Trial) -> None:
    study, tapes, report = trial
    restored = Study.model_validate_json(canonical_bytes(study.to_wire()))
    assert evaluate(restored, tuple(reversed(tapes))) == report
    group = next(row["arms"] for row in report["groups"] if row["group"] == "all")
    pooled = group["pooled"]
    assert pooled["weak_labels"] > 0
    assert pooled["trusted_labels"] + pooled["weak_labels"] == pooled["eligible"]
    assert pooled["paired_vs_threshold"]["paired"] == pooled["trusted_labels"]
    assert pooled["paired_vs_threshold"]["common_probability_pairs"] <= pooled["scored_probabilities"]
    for arm in ("threshold", "persistence", "filtered", "pooled", "local", "constant", "permuted_labels"):
        assert arm in group
    for artifact in report["candidates"]:
        candidate = Candidate.model_validate_json(canonical_bytes(artifact))
        assert candidate.lineage == EXTENDED
        assert not candidate.enabled
    edited = tuple(
        replace(tape, labels=tuple(label.model_copy(update={"state": "volatile"}) if label.weak else label
                                   for label in tape.labels))
        for tape in tapes
    )  # fmt: skip
    result = evaluate(study.model_copy(update={"dataset_sha256": dataset_identity(edited)}), edited)
    assert result["predictions_sha256"] == report["predictions_sha256"]
    assert result["groups"] == report["groups"]


def test_transfer_veto_keeps_a_shifted_heldout_market_visible(trial: Trial) -> None:
    study, _, report = trial
    pooled_period = next(
        row["arms"] for row in report["groups"] if (row["group"], row["value"]) == ("fold", "held_time")
    )
    assert pooled_period["pooled"]["balanced_accuracy_ppm"] > pooled_period["threshold"]["balanced_accuracy_ppm"]
    venue = next(row["arms"] for row in report["groups"] if (row["group"], row["value"]) == ("venue", study.held_venue))
    assert venue["pooled"]["abstentions"]["distribution_shift"] > 0
    for review in report["transfer_assessment"]:
        assert review["decision"] == "retain_control"
        case = next(row for row in review["holdouts"] if (row["group"], row["value"]) == ("venue", study.held_venue))
        assert case["status"] == "regression"
        assert "coverage" in case["regressions"]
    assert report["disposition"] == "keep_control_candidate_disabled"


def test_calibration_refuses_overlap_and_class_coverage_gaps(trial: Trial) -> None:
    study, tapes, _ = trial
    rows = history(tapes[0], study.features)
    learn = [ScoredInput(rows[slot], CLASSES[slot % 3]) for slot in range(10, 55)]
    overlapping = [ScoredInput(rows[slot], CLASSES[slot % 3]) for slot in range(40, 80)]
    with pytest.raises(RegimeError, match="regime_calibration_overlaps_learning"):
        fit(learn, overlapping, study.settings)
    one_class = [ScoredInput(rows[slot], "range") for slot in range(60, 110)]
    assert fit(learn, one_class, study.settings) is None
    calibration = [ScoredInput(rows[slot], CLASSES[slot % 3]) for slot in range(60, 110)]
    clean = fit(learn, calibration, study.settings)
    assert clean is not None
    shifted = rows[111].model_copy(update={"values": (10**8, *rows[111].values[1:])})
    assert fit(learn, [*calibration, ScoredInput(shifted, "trend")], study.settings) == clean


def test_forward_filter_cannot_use_later_points_or_wrong_lineage(trial: Trial) -> None:
    study, tapes, report = trial
    artifact = Candidate.model_validate_json(canonical_bytes(report["candidates"][-1]))
    learner = Learner.from_fit(artifact.parameters, artifact.settings)
    tape = tapes[0]
    boundary = 320
    altered = replace(
        tape,
        points=tuple(
            row.model_copy(update={"close": row.close // 2}) if row.slot >= boundary and row.close else row
            for row in tape.points
        ),
    )
    expected, actual = ForwardFilter(learner), ForwardFilter(learner)
    before = history(tape, study.features)
    after = history(altered, study.features)
    assert any(before[slot] != after[slot] for slot in before if slot >= boundary)
    assert [expected.push(row) for slot, row in before.items() if slot < boundary] == [
        actual.push(row) for slot, row in after.items() if slot < boundary
    ]
    with pytest.raises(RegimeError, match="regime_feature_lineage_mismatch"):
        learner.push(history(tape, FeaturePlan())[boundary])

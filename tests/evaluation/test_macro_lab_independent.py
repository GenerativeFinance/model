"""Independent synthetic controls for the registered macro laboratory."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from gefi_model.evaluation.forecast.macro_data import (
    ECONOMIES,
    EVALUATION_START,
    QUARTERS,
    TRAIN_END,
    Release,
    Tape,
    day,
    releases,
    simulate,
)
from gefi_model.evaluation.forecast.macro_lab import (
    METHODS,
    Prediction,
    _turning,
    calibration,
    evaluate,
    fit,
    issue,
    origin_for,
    revision,
    run,
)

SEED = 431


@pytest.fixture(scope="module")
def panel() -> tuple[Release, ...]:
    return tuple(row for economy in ECONOMIES for row in releases(economy, SEED, simulate(economy, SEED)))


def test_sparse_ridge_training_preserves_the_registered_baselines(panel: tuple[Release, ...]) -> None:
    training = ECONOMIES[0].name
    kept = [
        row for row in panel if not (row.economy == training and row.series == "growth" and 8 <= row.period < TRAIN_END)
    ]
    report: Any = evaluate(Tape(kept))
    assert len(report["forecast_ledger"]) == 128
    assert len(report["cells"]) == 128
    cells = {
        row["method"]: row
        for row in report["cells"]
        if (row["economy"], row["horizon"], row["cycle"], row["target"], row["vintage"])
        == (training, "late", "reference", "growth", "first_release")
    }
    assert cells["ridge_lags"]["metrics"]["unscored"] == {"insufficient_training": 8}
    assert cells["ridge_lags"]["paired_vs_last"]["baseline_only"] == 8
    assert cells["ridge_lags"]["metrics"]["registered"] == 8
    assert cells["last_available"]["metrics"]["scored"] == 8
    assert cells["bridge"]["metrics"]["scored"] == 8
    assert report["revision_example"]["growth"] == {"reason": "unavailable_revision_component"}


def test_alarm_against_known_growth_is_false_even_after_an_omitted_quarter() -> None:
    results = _turning(
        [
            (Prediction(-0.2), 0.1, None),
            (Prediction(-0.4), None, "outcome_missing"),
            (Prediction(-0.2), 0.0, None),
            (Prediction(-0.3), -0.5, None),
        ],
        previous=None,
    )
    assert results == {
        "known": 1,
        "unknown": 3,
        "timely": 1,
        "late": 0,
        "missed": 0,
        "pending_delay": 0,
        "false_alarms": 2,
    }


def test_sparse_calibration_keeps_points_without_intervals_or_probabilities(panel: tuple[Release, ...]) -> None:
    training, held_out = (economy.name for economy in ECONOMIES)
    cutoff = day(3 * EVALUATION_START, 1)
    tape = Tape(
        replace(row, received=max(row.published, cutoff + timedelta(days=1)))
        if row.economy == training and row.series == "growth" and row.vintage == 1
        and TRAIN_END + 7 <= row.period < EVALUATION_START
        else row
        for row in panel
    )  # fmt: skip
    model = fit(tape, "growth", "late", day(3 * TRAIN_END, 1))
    errors = calibration(tape, model, "growth", "late")
    assert {method: len(values) for method, values in errors.items()} == dict.fromkeys(METHODS, 7)
    forecast = issue(tape, model, errors, held_out, EVALUATION_START, "growth", "late")
    assert all(pred.point is not None for pred in forecast.values())
    assert all((pred.lower, pred.upper, pred.risk) == (None, None, None) for pred in forecast.values())


def test_benchmark_revision_of_the_final_target_changes_only_its_score_cells(panel: tuple[Release, ...]) -> None:
    held_out = ECONOMIES[1].name
    original = evaluate(Tape(panel))
    revised = evaluate(
        Tape(
            replace(row, value=float(row.value or 0) + 10)
            if (row.economy, row.series, row.period, row.vintage) == (held_out, "inflation", QUARTERS - 1, 3)
            else row
            for row in reversed(panel)
        )
    )
    before: Any = original["forecast_ledger"]
    after: Any = revised["forecast_ledger"]
    assert [(r["origin"], r["forecasts"]) for r in before] == [(r["origin"], r["forecasts"]) for r in after]
    original_cells: Any = original["cells"]
    revised_cells: Any = revised["cells"]
    changed = [
        (a["economy"], a["horizon"], a["target"], a["cycle"], a["vintage"], a["method"])
        for a, b in zip(original_cells, revised_cells, strict=True)
        if a["metrics"] != b["metrics"]
    ]
    assert set(changed) == {
        (held_out, horizon, "inflation", "shifted", "benchmark_revision", method)
        for horizon in ("early", "late")
        for method in METHODS
    }


def test_a_development_weight_revision_is_a_correction_without_refitting(panel: tuple[Release, ...]) -> None:
    q = TRAIN_END - 1
    early, late = origin_for(q, "early"), origin_for(q, "late")
    name = ECONOMIES[0].name
    earlier = tuple(row for row in panel if row.received <= early)
    seen = Tape(earlier).snapshot(name, early, q)[("activity", 3 * q)]
    updated = replace(seen, vintage=2, published=late, received=late, value=float(seen.value or 0) + 0.6,
                      basis="revised-weights")  # fmt: skip
    parts = revision(Tape((*earlier, updated)), "growth")
    assert parts["new_information"] == 0
    assert parts["refit"] == 0
    assert abs(float(parts["corrections"])) > 0.01
    assert float(parts["end"]) - float(parts["start"]) == pytest.approx(parts["corrections"])


def test_score_cells_reconcile_to_the_second_seed_ledger() -> None:
    report: Any = run(SEED)["evaluation"]
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    axes = ("economy", "horizon", "cycle", "target")
    for row in report["forecast_ledger"]:
        groups.setdefault(tuple(row[key] for key in axes), []).append(row)
    for cell in report["cells"]:
        rows = groups[tuple(cell[key] for key in axes)]
        errors, paired, widths, covered, probability_losses = [], [], [], [], []
        for row in rows:
            actual = row["outcomes"][cell["vintage"]]
            prediction = row["forecasts"][cell["method"]]
            method = prediction["point"]
            baseline = row["forecasts"]["last_available"]["point"]
            if actual is None or actual["value"] is None or method is None:
                continue
            observed = Decimal(actual["value"])
            error = Decimal(method) - observed
            errors.append(error)
            if baseline is not None:
                paired.append(abs(error) - abs(Decimal(baseline) - observed))
            if prediction["lower"] is not None and prediction["upper"] is not None:
                lower, upper = Decimal(prediction["lower"]), Decimal(prediction["upper"])
                widths.append(upper - lower)
                covered.append(int(lower <= observed <= upper))
            if prediction["risk"] is not None:
                probability_losses.append((Decimal(prediction["risk"]) - int(observed < 0)) ** 2)
        metrics = cell["metrics"]
        comparison = cell["paired_vs_last"]
        assert (metrics["registered"], metrics["scored"], comparison["both"]) == (len(rows), len(errors), len(paired))
        assert metrics["with_interval"] == len(widths)
        assert metrics["risk_scored"] == len(probability_losses)
        tolerance = Decimal("3e-8")
        for field, values in (
            ("mae", [abs(error) for error in errors]),
            ("bias", errors),
            ("interval_coverage", [Decimal(value) for value in covered]),
            ("interval_width", widths),
            ("brier", probability_losses),
        ):
            expected = pytest.approx(sum(values) / len(values), abs=tolerance) if values else None
            found = Decimal(metrics[field]) if metrics[field] is not None else None
            assert found == expected, field
        assert Decimal(comparison["paired_mae_difference"]) == pytest.approx(sum(paired) / len(paired), abs=tolerance)

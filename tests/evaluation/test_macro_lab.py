"""Public synthetic controls for timing, scenario accounting and comparison coverage."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.forecast.macro_data import (
    ECONOMIES,
    EVALUATION_START,
    QUARTERS,
    SHOCKS,
    TARGETS,
    TRAIN_END,
    Economy,
    Release,
    Tape,
    day,
    releases,
    simulate,
)
from gefi_model.evaluation.forecast.macro_lab import (
    HORIZONS,
    METHODS,
    Prediction,
    _paired,
    _scores,
    _turning,
    calibration,
    evaluate,
    fit,
    issue,
    origin_for,
    revision,
    ridge,
    run,
)

SEED = 275


@pytest.fixture(scope="module")
def panel() -> tuple[Release, ...]:
    return tuple(row for economy in ECONOMIES for row in releases(economy, SEED, simulate(economy, SEED)))


@pytest.mark.parametrize("economy", ECONOMIES)
def test_shocks_preserve_history_and_reconcile_cash(economy: Economy) -> None:
    base = simulate(economy, SEED)
    ends = {}
    for shock in SHOCKS:
        path = simulate(economy, SEED, shock=shock)
        assert base[:108] == path[:108]
        assert len({path[119].activity, base[119].activity}) == 2
        ends[shock] = path[108]
        for prior, current in itertools.pairwise(path):
            assert current.opening_cash == prior.closing_cash
            assert current.opening_cash + current.receipts - current.payroll - current.energy_bill - (
                current.imported_inputs + current.debt_service
            ) == pytest.approx(current.closing_cash)
    assert ends["rate"].debt_service > base[108].debt_service
    assert ends["fiscal"].growth > base[108].growth
    assert ends["energy"].energy_bill > base[108].energy_bill
    assert ends["exchange"].imported_inputs > base[108].imported_inputs
    assert ends["demand"].exports < base[108].exports
    assert simulate(economy, SEED, quarters=40) == base[:120]


def test_fictional_economies_expose_different_interest_rate_sensitivity() -> None:
    first, second = ECONOMIES

    def debt_step(economy: Economy) -> float:
        return simulate(economy, SEED, shock="rate")[108].debt_service - simulate(economy, SEED)[108].debt_service

    assert debt_step(first) > debt_step(second) > 0


def test_receipt_date_controls_visibility_and_out_of_order_delivery() -> None:
    name = ECONOMIES[0].name
    first = Release(name, "orders", 0, 1, day(1, 3), day(2, 20), 8)
    revised = replace(first, vintage=2, published=day(1, 5), received=day(1, 6), value=6)
    tape = Tape((revised, first))
    assert tape.snapshot(name, day(1, 5), 0) == {}
    assert tape.snapshot(name, day(1, 6), 0) == {first.key: revised}
    assert tape.snapshot(name, day(2, 20), 0) == {first.key: revised}
    with pytest.raises(EvalError, match="macro vintages unordered"):
        Tape((revised, revised))
    with pytest.raises(EvalError, match="macro_release_invalid"):
        Tape((replace(first, received=day(1, 2)),))


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("horizon", tuple(HORIZONS))
def test_future_mutations_leave_every_issued_forecast_unchanged(
    panel: tuple[Release, ...], target: str, horizon: str
) -> None:
    base = Tape(panel)
    fit_at = day(3 * TRAIN_END, 1)
    model = fit(base, target, horizon, fit_at)
    errors = calibration(base, model, target, horizon)
    for q in range(EVALUATION_START, QUARTERS):
        at = origin_for(q, horizon)
        changed = Tape(replace(row, value=-999.0) if row.received > at else row for row in panel)
        assert fit(changed, target, horizon, fit_at) == model
        assert calibration(changed, model, target, horizon) == errors
        for economy in ECONOMIES:
            assert issue(changed, model, errors, economy.name, q, target, horizon) == issue(
                base, model, errors, economy.name, q, target, horizon
            )


def test_known_heldout_data_cannot_influence_fits_or_calibration(panel: tuple[Release, ...]) -> None:
    base = Tape(panel)
    heldout = ECONOMIES[1].name
    fit_at = day(3 * TRAIN_END, 1)
    changed = Tape(
        replace(row, value=2000.0)
        if row.economy == heldout
        or (row.period >= (EVALUATION_START if row.series in TARGETS else 3 * EVALUATION_START))
        else row
        for row in panel
    )
    model = fit(base, "growth", "late", fit_at)
    assert fit(changed, "growth", "late", fit_at) == model
    assert calibration(changed, model, "growth", "late") == calibration(base, model, "growth", "late")


def test_ragged_edge_changes_with_news_and_keeps_each_basis_visible(panel: tuple[Release, ...]) -> None:
    tape = Tape(panel)
    name = ECONOMIES[0].name
    q = 35
    early, late = (tape.snapshot(name, origin_for(q, horizon), q) for horizon in HORIZONS)
    assert len(early) < len(late)
    assert any(series == "energy_survey" for series, _ in late)
    assert not any(series == "energy_survey" for series, _ in tape.snapshot(name, day(3 * 10, 1), 10))
    assert {"seasonal-adjustment", "revised-weights", "rebased-rate"} <= {r.basis for r in late.values()}
    for target in TARGETS:
        parts = revision(tape, target)
        assert float(parts["end"]) - float(parts["start"]) == pytest.approx(
            sum(float(parts[field]) for field in ("new_information", "corrections", "refit"))
        )


@pytest.mark.parametrize("change", ["absent", "null", "public_before_origin"])
def test_missing_or_public_quarters_stay_in_the_registered_denominator(panel: tuple[Release, ...], change: str) -> None:
    name = ECONOMIES[0].name
    q = EVALUATION_START
    matching = [row for row in panel if (row.economy, row.series, row.period, row.vintage) == (name, "growth", q, 1)]
    (first,) = matching
    amended = [row for row in panel if row != first]
    if change == "null":
        amended.append(replace(first, value=None))
    elif change == "public_before_origin":
        published = day(3 * q + 3, 5)
        amended.append(replace(first, published=published, received=published + timedelta(days=14)))
    cells: Any = evaluate(Tape(amended))["cells"]
    (result,) = [
        row
        for row in cells
        if (row["vintage"], row["horizon"], row["cycle"], row["target"], row["economy"], row["method"])
        == ("first_release", "late", "reference", "growth", name, "ridge_lags")
    ]
    assert result["metrics"]["registered"] == 8
    assert result["metrics"]["scored"] == 7
    assert result["metrics"]["unscored"] == {
        "target_already_public" if change == "public_before_origin" else "outcome_missing": 1
    }
    assert not result["paired_vs_last"]["complete_comparison"]


def test_turning_point_delay_can_cross_cycle_boundary_and_missing_labels_are_unknown() -> None:
    assert _turning([(Prediction(0.5), -1.0, None)], 0.1, (Prediction(-0.2), -0.5, None))["late"] == 1
    assert _turning([(Prediction(0.5), -1.0, None)], 0.1)["pending_delay"] == 1
    assert _turning([(Prediction(0.5), None, "outcome_missing")], 0.1)["unknown"] == 1
    assert _paired([(Prediction(None, "empty"), 1.0, None)], [(Prediction(1.0), 1.0, None)])["baseline_only"] == 1


def test_point_interval_and_probability_scores_match_hand_values() -> None:
    found = _scores(
        [
            (Prediction(1.0, lower=0.5, upper=1.5, risk=0.25), 1.25, None),
            (Prediction(-0.5, lower=-1.5, upper=0.2, risk=0.75), 0.5, None),
            (Prediction(None, "no_current_indicators"), 0.1, None),
            (Prediction(1.0), None, "outcome_missing"),
        ]
    )
    assert (found["registered"], found["scored"], found["risk_scored"]) == (4, 2, 2)
    assert (found["mae"], found["bias"], found["brier"]) == (0.625, -0.625, 0.3125)
    assert (found["interval_width"], found["interval_coverage"]) == (1.35, 0.5)
    assert found["unscored"] == {"no_current_indicators": 1, "outcome_missing": 1}


def test_ridge_penalty_and_mean_imputation_match_hand_values() -> None:
    xs = [float(x) for x in range(-4, 5)]
    model = ridge([(value,) for value in xs], [3 + 2 * value for value in xs])
    assert model.predict((None,)) == 3
    assert model.predict((2.0,)) == pytest.approx(3 + 4 * 9 / 13)


def test_report_is_reproducible_and_keeps_every_comparison_separate(panel: tuple[Release, ...]) -> None:
    report = run(SEED)
    assert report["integration"] == "mock"
    assert report["qualification"] == "unavailable"
    assert digest(report) == digest(run(SEED))
    assert evaluate(Tape(panel)) == evaluate(Tape(reversed(panel)))
    result: Any = report["evaluation"]
    assert len(result["cells"]) == 2 * len(HORIZONS) * 2 * len(TARGETS) * 2 * len(METHODS)
    assert all(row["metrics"]["registered"] == 8 for row in result["cells"])
    assert all(row["metrics"]["with_interval"] > 0 for row in result["cells"])
    assert all(row["metrics"]["risk_scored"] > 0 for row in result["cells"] if row["target"] == "growth")

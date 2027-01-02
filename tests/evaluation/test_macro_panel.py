"""Public controls for the expanded macro targets, availability and paired scoring."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from statistics import mean
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.forecast.macro_data import (
    PANEL_ECONOMIES,
    PANEL_TARGETS,
    SHOCKS,
    TRAIN_END,
    ObservationClock,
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
    _panel_scores,
    calibration,
    fit,
    issue,
    origin_for,
    run,
)

SEED = 275
RECEIPT = "1" * 64


@pytest.fixture(scope="module")
def panel_report() -> dict[str, Any]:
    return run(SEED, panel=True)


def test_source_clocks_prevent_intraday_and_entitlement_lookahead() -> None:
    name = PANEL_ECONOMIES[0].name
    first = ObservationClock("2040-02-05T00:00:00Z", "2040-02-05T10:00:00Z", "2040-02-07T08:00:00Z", RECEIPT)
    second = replace(first, published_at="2040-02-05T10:00:00Z", usable_from="2040-02-08T00:00:00Z")
    original = Release.observed(name, "jobs", 0, 1, first, 9.0, basis="original")
    revised = Release.observed(name, "jobs", 0, 2, second, 2.0, basis="revision")
    tape = Tape((revised, original))
    assert tape.snapshot(name, day(1, 7), 0) == {}
    assert tape.snapshot(name, day(1, 8), 0) == {original.key: revised}
    altered_future = Tape((replace(revised, value=100.0), original))
    assert altered_future.snapshot(name, day(1, 7), 0) == tape.snapshot(name, day(1, 7), 0)
    assert Tape((original,)).snapshot(name, day(1, 8), 0) == {original.key: original}
    assert revised.observation == second
    with pytest.raises(EvalError, match="macro_observation_clock_mismatch"):
        Tape((replace(original, received=day(1, 10)),))


def test_date_only_public_boundary_can_follow_intraday_receipt() -> None:
    name = PANEL_ECONOMIES[0].name
    clock = ObservationClock("2040-02-06T05:00:00Z", "2040-02-05T17:00:00Z", "2040-02-06T05:00:00Z", RECEIPT)
    row = Release.observed(name, "jobs", 0, 1, clock, 0.1, basis="date-only")
    tape = Tape((row,))
    assert tape.snapshot(name, day(1, 6), 0) == {}
    assert tape.snapshot(name, day(1, 7), 0) == {row.key: row}


@pytest.mark.parametrize(
    "change",
    [
        {"usable_from": "2040-02-04T00:00:00Z"},
        {"published_at": "2040-2-5T00:00:00Z"},
        {"received_at": "2040-02-05T12:00:00+05:00"},
        {"receipt_sha256": "f" * 63},
    ],
)
def test_clock_rejects_bad_order_spelling_timezone_and_receipt(change: dict[str, str]) -> None:
    clock = ObservationClock("2040-02-05T00:00:00Z", "2040-02-06T00:00:00Z", "2040-02-07T00:00:00Z", RECEIPT)
    with pytest.raises(EvalError, match="macro_observation_clock_invalid"):
        replace(clock, **change).days()


def test_public_target_stays_ineligible_even_if_receipt_is_later() -> None:
    name = PANEL_ECONOMIES[0].name
    clock = ObservationClock("2048-04-15T12:01:00Z", "2048-04-17T00:00:00Z", "2048-04-19T00:00:00Z", RECEIPT)
    row = Release.observed(name, "policy_rate", 32, 1, clock, 2.0, basis="original")
    tape = Tape((row,))
    at = origin_for(32, "late")
    assert tape.outcome(name, "policy_rate", 32, 1, at) is None
    assert tape.outcome(name, "policy_rate", 32, 1, day(99, 19)) == row
    model = fit(tape, "policy_rate", "late", day(3 * TRAIN_END, 1), panel=True)
    assert issue(tape, model, {}, name, 32, "policy_rate", "late") == dict.fromkeys(
        METHODS, Prediction(None, "target_already_public")
    )


def test_registered_score_retains_abstentions_and_unknown_outcomes() -> None:
    result = _panel_scores(
        [
            (Prediction(0.5, lower=0, upper=1), 0.0, None),
            (Prediction(-1.0, lower=-2, upper=0), 2.0, None),
            (Prediction(None, "no_current_indicators"), -2.0, None),
            (Prediction(None, "target_already_public"), 2.0, None),
            (Prediction(1.0), None, "outcome_missing"),
        ],
        [-1.0, 0.0, -1.0, 0.0, None],
    )
    assert result["rmse"] == pytest.approx((9.25 / 2) ** 0.5)
    assert result["coverage_adjusted_loss"] == 0.75
    assert result["penalty_denominator"] == 3
    assert result["forecast_coverage"] == 0.6
    assert result["target_already_public"] == 1
    assert result["directional_accuracy"] == 0.5
    assert result["directional_success_per_eligible"] == pytest.approx(1 / 3)
    assert result["interval_score"] == 11.5
    assert result["interval_support_per_eligible"] == pytest.approx(2 / 3)


@pytest.mark.parametrize("target", ["employment_growth", "policy_rate"])
@pytest.mark.parametrize("horizon", tuple(HORIZONS))
def test_held_out_targets_and_later_vintages_do_not_change_parameter_fit(target: str, horizon: str) -> None:
    rows = tuple(
        row for economy in PANEL_ECONOMIES for row in releases(economy, SEED, simulate(economy, SEED), panel=True)
    )
    name = PANEL_ECONOMIES[0].name
    q = 35
    fit_at = day(3 * TRAIN_END, 1)
    origin = origin_for(q, horizon)
    original = Tape(rows)
    changed = Tape(replace(row, value=-500.0) if row.economy != name or row.received > origin else row for row in rows)
    model = fit(original, target, horizon, fit_at, panel=True)
    errors = calibration(original, model, target, horizon)
    assert fit(changed, target, horizon, fit_at, panel=True) == model
    assert calibration(changed, model, target, horizon) == errors
    assert issue(changed, model, errors, name, q, target, horizon) == issue(
        original, model, errors, name, q, target, horizon
    )


def test_benchmark_targets_use_quarter_average_without_annualizing_jobs() -> None:
    economy = PANEL_ECONOMIES[2]
    path = simulate(economy, SEED)
    current = sum(Decimal(str(month.employment)) for month in path[6:9])
    prior = sum(Decimal(str(month.employment)) for month in path[3:6])
    nominal_rate = sum(Decimal(str(month.rate)) for month in path[6:9]) / Decimal(3)
    rows = {
        row.series: row.value
        for row in releases(economy, SEED, path, panel=True)
        if row.vintage == 3 and row.period == 2
    }
    assert rows["employment_growth"] == round(float(100 * (current / prior - 1)), 8)
    assert rows["policy_rate"] == round(float(nominal_rate), 8)


def test_matched_panel_and_delay_stress_preserve_periods_labels_and_fits(panel_report: dict[str, Any]) -> None:
    base = panel_report
    delayed = run(SEED, panel=True, jobs_receipt_delay_days=21)
    assert base["release_digest"] != delayed["release_digest"]
    assert base["scenarios"] == delayed["scenarios"]
    assert base["held_out_economies"] == ["ridgetown", "port_amber"]
    before: Any = base["evaluation"]
    after: Any = delayed["evaluation"]
    assert before["fit_and_calibration"] == after["fit_and_calibration"]
    assert len(before["forecast_ledger"]) == 3 * 4 * 2 * 16
    assert len(before["cells"]) == 3 * 4 * 2 * 2 * 2 * 4
    supported_change = []
    for left, right in zip(before["forecast_ledger"], after["forecast_ledger"], strict=True):
        assert {k: v for k, v in left.items() if k != "forecasts"} == {
            k: v for k, v in right.items() if k != "forecasts"
        }
        if left["forecasts"] != right["forecasts"]:
            assert left["economy"] != PANEL_ECONOMIES[0].name
            supported_change.append(left["target"])
    assert "employment_growth" in supported_change
    stability = before["horizon_stability"]
    assert {row["target"] for row in stability} == set(PANEL_TARGETS)
    assert all(
        row["registered"] == row["both"] + row["early_only"] + row["late_only"] + row["neither"] for row in stability
    )
    assert any(row["target"] == "policy_rate" and row["metrics"]["target_already_public"] for row in before["cells"])


def test_report_scores_recompute_from_paired_ledger_with_decimal_arithmetic(panel_report: dict[str, Any]) -> None:
    data = panel_report["evaluation"]
    keys = ("economy", "cycle", "target", "horizon")
    for cell in data["cells"]:
        ledger = [row for row in data["forecast_ledger"] if all(row[k] == cell[k] for k in keys)]
        error, losses, interval_scores = [], [], []
        for row in ledger:
            forecast = row["forecasts"][cell["method"]]
            outcome = row["outcomes"][cell["vintage"]]
            if outcome is None or outcome["value"] is None or forecast["reason"] == "target_already_public":
                continue
            actual = Decimal(outcome["value"])
            if forecast["point"] is None:
                losses.append(Decimal(1))
                continue
            error.append(abs(Decimal(forecast["point"]) - actual))
            losses.append(min(error[-1] / 2, Decimal(1)))
            if forecast["lower"] is not None:
                lo, hi = Decimal(forecast["lower"]), Decimal(forecast["upper"])
                interval_scores.append(hi - lo + 10 * max(Decimal(0), lo - actual, actual - hi))
        metrics = cell["metrics"]
        assert metrics["registered"] == len(ledger) == 8
        assert metrics["penalty_denominator"] == len(losses)
        assert metrics["scored"] == len(error)
        for field, expected in {
            "mae": mean(error) if error else None,
            "rmse": mean(value**2 for value in error).sqrt() if error else None,
            "interval_score": mean(interval_scores) if interval_scores else None,
            "coverage_adjusted_loss": mean(losses) if losses else None,
        }.items():
            if expected is None:
                assert metrics[field] is None
            else:
                # The public ledger rounds each input and score to eight decimals.
                assert Decimal(metrics[field]) == pytest.approx(expected, abs=Decimal("0.00000010"))


def test_conditional_scenarios_share_history_and_scale_the_initial_shocks() -> None:
    economy = PANEL_ECONOMIES[2]
    base = simulate(economy, SEED)
    affected = dict(zip(SHOCKS, ("rate", "fiscal", "energy", "exchange", "demand"), strict=True))
    for shock, variable in affected.items():
        half = simulate(economy, SEED, shock=shock, strength=0.5)
        full = simulate(economy, SEED, shock=shock)
        assert base[:108] == half[:108] == full[:108]
        assert simulate(economy, SEED, shock=shock, strength=0) == base
        unchanged, small, large = (getattr(path[108], variable) for path in (base, half, full))
        assert large != unchanged
        assert small - unchanged == pytest.approx((large - unchanged) / 2)
    with pytest.raises(EvalError, match="macro_shock_strength_invalid"):
        simulate(economy, SEED, shock="rate", strength=float("nan"))
    with pytest.raises(EvalError, match="macro_jobs_receipt_delay"):
        run(SEED, jobs_receipt_delay_days=1)

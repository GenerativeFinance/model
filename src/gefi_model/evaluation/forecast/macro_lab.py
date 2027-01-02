"""A locked synthetic macro forecast study built on the existing naive and bridge methods."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from statistics import mean, pstdev
from typing import Final

from ..canonical import EvalError, digest
from .data import INDICATOR, TARGET, quarter, stamp
from .macro_data import (
    BRIDGE_SERIES,
    ECONOMIES,
    EVALUATION_START,
    INDICATORS,
    PANEL_ECONOMIES,
    PANEL_INDICATORS,
    PANEL_TARGETS,
    QUARTERS,
    SHIFT,
    SHOCKS,
    TARGETS,
    TRAIN_END,
    Month,
    Release,
    Snapshot,
    Tape,
    day,
    releases,
    simulate,
)
from .methods import Request, bridge, last_value, same_quarter_last_year

METHODS: Final = ("last_available", "seasonal_naive", "bridge", "ridge_lags")
HORIZONS: Final = {"early": (1, 21), "late": (3, 16)}
TRAIN: Final = ECONOMIES[0].name
ALPHA: Final = 4.0
LEVEL: Final = 0.8
MIN_RIDGE_TRAINING: Final = 8
MIN_CALIBRATION: Final = 8
PANEL_LOSS_CAP: Final = 2.0
TARGET_DESCRIPTIONS: Final = {
    "growth": "real-output quarterly average change from prior quarter average in percent",
    "inflation": "CPI change from the same quarter end of the prior year in percent",
    "employment_growth": "employment quarterly average change from prior quarter average in percent",
    "policy_rate": "quarterly average nominal annual policy rate in percent",
    "contraction": "negative quarterly growth in the target quarter",
}
Vector = tuple[float | None, ...]


def origin_for(q: int, horizon: str) -> date:
    month, number = HORIZONS[horizon]
    return day(3 * q + month, number)


def _value(snapshot: Snapshot, series: str, period: int) -> float | None:
    row = snapshot.get((series, period))
    return None if row is None else row.value


def features(snapshot: Snapshot, q: int, target: str, indicators: tuple[str, ...] = INDICATORS) -> Vector:
    """Quarter means and counts at the given origin, one-quarter lags, and the previous target release."""
    defined: list[float | None] = []
    for period in (q, q - 1):
        for series in indicators:
            present = [v for i in range(3) if (v := _value(snapshot, series, 3 * period + i)) is not None]
            defined.extend((mean(present) if present else None, len(present) / 3))
    defined.append(_value(snapshot, target, q - 1))
    return tuple(defined)


@dataclass(frozen=True)
class Ridge:
    means: tuple[float, ...]
    scales: tuple[float, ...]
    coefficients: tuple[float, ...]
    intercept: float

    def predict(self, values: Vector) -> float:
        return self.intercept + math.fsum(
            w * (0 if v is None else (v - mu) / scale)
            for w, v, mu, scale in zip(self.coefficients, values, self.means, self.scales, strict=True)
        )


def ridge(rows: list[Vector], labels: list[float]) -> Ridge:
    if len(rows) < MIN_RIDGE_TRAINING or len(rows) != len(labels):
        raise EvalError("macro_insufficient_training")
    columns = [[v for v in column if v is not None] for column in zip(*rows, strict=True)]
    means = tuple(mean(col) if col else 0.0 for col in columns)
    scales = tuple((pstdev(col, mu) or 1.0) if col else 1.0 for col, mu in zip(columns, means, strict=True))
    center = mean(labels)
    design = [
        [0.0 if v is None else (v - mu) / scale for v, mu, scale in zip(row, means, scales, strict=True)]
        for row in rows
    ]
    # Mean imputation leaves each design column centered. Positive ridge penalty makes the normal matrix definite.
    return Ridge(means, scales, _ridge_coefficients(design, [y - center for y in labels]), center)


def _ridge_coefficients(design: list[list[float]], labels: list[float]) -> tuple[float, ...]:
    columns = list(zip(*design, strict=True))
    matrix = [
        [
            math.fsum(x * y for x, y in zip(left, right, strict=True)) + (ALPHA if i == j else 0)
            for j, right in enumerate(columns)
        ]
        + [math.fsum(x * y for x, y in zip(left, labels, strict=True))]
        for i, left in enumerate(columns)
    ]
    for i, row in enumerate(matrix):
        pivot = row[i]
        for j in range(i, len(row)):
            row[j] /= pivot
        for lower in matrix[i + 1 :]:
            weight = lower[i]
            for j in range(i, len(row)):
                lower[j] -= weight * row[j]
    solution = [0.0] * len(matrix)
    for i in range(len(matrix) - 1, -1, -1):
        solution[i] = matrix[i][-1] - math.fsum(matrix[i][j] * solution[j] for j in range(i + 1, len(matrix)))
    return tuple(solution)


@dataclass(frozen=True)
class Fit:
    as_at: date
    training: tuple[int, ...]
    bridge_rows: tuple[Release, ...]
    weights: Ridge | None
    indicators: tuple[str, ...] = INDICATORS


def fit(tape: Tape, target: str, horizon: str, as_at: date, *, panel: bool = False) -> Fit:
    """Only the registered training economy and window can change this fit."""
    rows, labels, periods = [], [], []
    indicators = PANEL_INDICATORS if panel else INDICATORS
    frozen = tape.snapshot(TRAIN, as_at, TRAIN_END - 1)
    for q in range(TRAIN_END):
        if (value := _value(frozen, target, q)) is not None:
            available = tape.snapshot(TRAIN, min(as_at, origin_for(q, horizon)), q)
            rows.append(features(available, q, target, indicators))
            labels.append(value)
            periods.append(q)
    indicator = BRIDGE_SERIES[target]
    bridge_inputs = tuple(frozen[key] for key in sorted(frozen) if key[0] in (target, indicator))
    weights = ridge(rows, labels) if len(rows) >= MIN_RIDGE_TRAINING else None
    return Fit(as_at, tuple(periods), bridge_inputs, weights, indicators)


def _wire(rows: tuple[Release, ...], target: str) -> list[dict[str, object]]:
    return [
        {
            "series": TARGET if row.series == target else INDICATOR,
            "period": quarter(row.period) if row.series == target else stamp(row.period, 1)[:7],
            "vintage": row.vintage,
            "published_at": (
                row.received.isoformat() + "T00:00:00Z" if row.observation is None else row.observation.usable_from
            ),
            "value": None if row.value is None else format(row.value, ".8f"),
        }
        for row in rows
    ]


def _points(model: Fit, snapshot: Snapshot, q: int, target: str, origin: date) -> dict[str, float | str]:
    """Reuse the original methods with the authorized release/receipt cut already applied."""
    if origin < model.as_at:
        raise EvalError("macro_fit_after_origin")
    simple = tuple(row for row in snapshot.values() if row.series == target and row.period < q)
    indicator = BRIDGE_SERIES[target]
    current = tuple(row for row in snapshot.values() if row.series == indicator and row.period // 3 == q)
    request: Request = {
        "rows": _wire(simple, target),
        "origin": origin.isoformat() + "T00:00:00Z",
        "target_period": quarter(q),
        "training": [quarter(period) for period in model.training if period < q],
        "level": "0.8",
    }
    history = tuple(row for row in model.bridge_rows if row.period < (q if row.series == target else 3 * q))
    bridge_request = request | {"rows": _wire(history + current, target)}
    answers = (last_value([request])[0], same_quarter_last_year([request])[0], bridge([bridge_request])[0])
    result = {
        name: float(answer["estimate"]) if "estimate" in answer else str(answer["unavailable"])
        for name, answer in zip(METHODS[:3], answers, strict=True)
    }
    # The ridge can impute missing series; a fold with no current indicator support stays unresolved.
    available = any(
        _value(snapshot, series, m) is not None for series in model.indicators for m in range(3 * q, 3 * q + 3)
    )
    if model.weights is None:
        result["ridge_lags"] = "insufficient_training"
    else:
        result["ridge_lags"] = (
            model.weights.predict(features(snapshot, q, target, model.indicators))
            if available
            else "no_current_indicators"
        )
    return result


@dataclass(frozen=True)
class Prediction:
    point: float | None
    reason: str | None = None
    lower: float | None = None
    upper: float | None = None
    risk: float | None = None


def interval(estimate: float | str, errors: tuple[float, ...], *, growth: bool) -> Prediction:
    if isinstance(estimate, str):
        return Prediction(None, estimate)
    if len(errors) < MIN_CALIBRATION:
        return Prediction(estimate)
    rank = math.ceil((len(errors) + 1) * LEVEL)
    if rank > len(errors):
        return Prediction(estimate)
    radius = sorted(abs(error) for error in errors)[rank - 1]
    risk = sum(estimate + error < 0 for error in errors) / len(errors) if growth else None
    return Prediction(estimate, lower=estimate - radius, upper=estimate + radius, risk=risk)


def calibration(tape: Tape, model: Fit, target: str, horizon: str) -> dict[str, tuple[float, ...]]:
    errors: dict[str, list[float]] = {method: [] for method in METHODS}
    for q in range(TRAIN_END, EVALUATION_START):
        at = origin_for(q, horizon)
        outcome = tape.outcome(TRAIN, target, q, 1, day(3 * EVALUATION_START, 1))
        if outcome is None or outcome.value is None or tape.published(TRAIN, target, q, at):
            continue
        estimates = _points(model, tape.snapshot(TRAIN, at, q), q, target, at)
        for method, estimate in estimates.items():
            if isinstance(estimate, float):
                errors[method].append(outcome.value - estimate)
    return {method: tuple(values) for method, values in errors.items()}


def issue(
    tape: Tape, model: Fit, errors: dict[str, tuple[float, ...]], economy: str, q: int, target: str, horizon: str
) -> dict[str, Prediction]:
    at = origin_for(q, horizon)
    if tape.published(economy, target, q, at):
        return {method: Prediction(None, "target_already_public") for method in METHODS}
    estimates = _points(model, tape.snapshot(economy, at, q), q, target, at)
    return {method: interval(value, errors[method], growth=target == "growth") for method, value in estimates.items()}


def revision(tape: Tape, target: str, *, panel: bool = False) -> dict[str, float | str]:
    """A development-fold replay. Change the data first while the fit stays fixed, then refit."""
    q = TRAIN_END - 1
    early, late = (origin_for(q, horizon) for horizon in HORIZONS)
    first, last = (tape.snapshot(TRAIN, moment, q) for moment in (early, late))
    news = first | {key: row for key, row in last.items() if key not in first}
    # Keep feature definitions fixed so the decomposition cannot silently change the horizon specification.
    old, new = (fit(tape, target, "late", moment, panel=panel) for moment in (early, late))
    views = ((old, first, early), (old, news, late), (old, last, late), (new, last, late))
    values = [_points(held, snapshot, q, target, at)["ridge_lags"] for held, snapshot, at in views]
    if not all(isinstance(value, float) for value in values):
        return {"reason": "unavailable_revision_component"}
    a, b, c, d = map(float, values)
    return {"start": a, "new_information": b - a, "corrections": c - b, "refit": d - c, "end": d}


Cell = tuple[Prediction, float | None, str | None]


def _mean(values: list[float]) -> float | None:
    return round(mean(values), 8) if values else None


def _scores(cells: list[Cell]) -> dict[str, object]:
    errors, widths, covered, brier = [], [], [], []
    bins: list[list[tuple[float, float]]] = [[], [], [], []]
    for pred, actual, _ in cells:
        if actual is None or pred.point is None:
            continue
        errors.append(pred.point - actual)
        if pred.lower is not None and pred.upper is not None:
            widths.append(pred.upper - pred.lower)
            covered.append(float(pred.lower <= actual <= pred.upper))
        if pred.risk is not None:
            event = float(actual < 0)
            brier.append((pred.risk - event) ** 2)
            bins[min(3, int(4 * pred.risk))].append((pred.risk, event))
    return {
        "registered": len(cells),
        "scored": len(errors),
        "mae": _mean([abs(error) for error in errors]),
        "bias": _mean(errors),
        "with_interval": len(widths),
        "interval_coverage": _mean(covered),
        "interval_width": _mean(widths),
        "unscored": dict(
            sorted(
                Counter(
                    pred.reason or missing for pred, actual, missing in cells if pred.point is None or actual is None
                ).items()
            )
        ),
        "risk_scored": len(brier),
        "brier": _mean(brier),
        "risk_bins": [
            {
                "count": len(group),
                "predicted_rate": _mean([x for x, _ in group]),
                "observed_rate": _mean([y for _, y in group]),
            }
            for group in bins
        ],
    }


def _panel_scores(cells: list[Cell], references: list[float | None]) -> dict[str, object]:
    """Score realized errors and a bounded loss that never rewards withholding a difficult forecast."""
    squared, bounded, intervals = [], [], []
    available = eligible_direction = scored_direction = correct_direction = 0
    prepublished = 0
    for (prediction, actual, _), reference in zip(cells, references, strict=True):
        if prediction.reason == "target_already_public":
            prepublished += 1
            continue
        if prediction.point is not None:
            available += 1
        if actual is None:
            continue
        if reference is not None:
            eligible_direction += 1
        if prediction.point is None:
            bounded.append(1.0)
            continue
        error = prediction.point - actual
        squared.append(error**2)
        bounded.append(min(abs(error) / PANEL_LOSS_CAP, 1.0))
        if reference is not None:
            scored_direction += 1
            observed = (actual > reference) - (actual < reference)
            expected = (prediction.point > reference) - (prediction.point < reference)
            correct_direction += int(observed == expected)
        if prediction.lower is not None and prediction.upper is not None:
            miss = max(prediction.lower - actual, actual - prediction.upper, 0)
            intervals.append(prediction.upper - prediction.lower + 2 * miss / (1 - LEVEL))
    return {
        "rmse": round(math.sqrt(mean(squared)), 8) if squared else None,
        "forecast_issued": available,
        "forecast_coverage": available / len(cells),
        "target_already_public": prepublished,
        "penalty_denominator": len(bounded),
        "coverage_adjusted_loss": _mean(bounded),
        "direction_eligible": eligible_direction,
        "direction_scored": scored_direction,
        "direction_correct": correct_direction,
        "directional_accuracy": correct_direction / scored_direction if scored_direction else None,
        "directional_success_per_eligible": correct_direction / eligible_direction if eligible_direction else None,
        "interval_score": _mean(intervals),
        "interval_support_per_eligible": len(intervals) / len(bounded) if bounded else None,
    }


def _paired(candidate: list[Cell], baseline: list[Cell]) -> dict[str, object]:
    counts: Counter[str] = Counter()
    deltas = []
    for (model, actual, _), (naive, _, _) in zip(candidate, baseline, strict=True):
        if actual is None:
            counts["target_unknown"] += 1
        elif model.point is None:
            counts["neither" if naive.point is None else "baseline_only"] += 1
        elif naive.point is None:
            counts["method_only"] += 1
        else:
            counts["both"] += 1
            deltas.append(abs(model.point - actual) - abs(naive.point - actual))
    return {
        "both": counts["both"],
        "baseline_only": counts["baseline_only"],
        "method_only": counts["method_only"],
        "neither": counts["neither"],
        "target_unknown": counts["target_unknown"],
        "paired_coverage": round(counts["both"] / len(candidate), 8),
        "paired_mae_difference": _mean(deltas),
        "complete_comparison": counts["both"] == len(candidate),
    }


def _turning(cells: list[Cell], previous: float | None, next_cell: Cell | None = None) -> dict[str, int]:
    """Count sign transitions. A delayed alarm is a predicted contraction in the following quarter."""
    result = dict.fromkeys(("known", "unknown", "timely", "late", "missed", "pending_delay", "false_alarms"), 0)
    for i, (pred, actual, _) in enumerate(cells):
        alarm = pred.point is not None and pred.point < 0
        if alarm and actual is not None and actual >= 0:
            result["false_alarms"] += 1
        if previous is None or actual is None:
            result["unknown"] += 1
        else:
            result["known"] += 1
            if previous >= 0 > actual:
                following = cells[i + 1] if i + 1 < len(cells) else next_cell
                if alarm:
                    result["timely"] += 1
                elif following is None or following[1] is None:
                    result["pending_delay"] += 1
                elif following[1] < 0 and (following[0].point is not None and following[0].point < 0):
                    result["late"] += 1
                else:
                    result["missed"] += 1
        previous = actual
    return result


def _cells(
    tape: Tape, predictions: list[Prediction], name: str, target: str, rounds: range, vintage: int
) -> list[Cell]:
    cutoff = day(3 * QUARTERS + 20, 1)
    result: list[Cell] = []
    for q, pred in zip(rounds, predictions, strict=True):
        row = tape.outcome(name, target, q, vintage, cutoff)
        if row is None or row.value is None:
            result.append((pred, None, "outcome_missing"))
        else:
            result.append((pred, row.value, None))
    return result


def _stability(early: list[Prediction], late: list[Prediction]) -> dict[str, object]:
    counts: Counter[str] = Counter()
    revisions = []
    for before, after in zip(early, late, strict=True):
        if before.point is not None and after.point is not None:
            revisions.append(after.point - before.point)
        else:
            counts[
                "early_only" if before.point is not None else "late_only" if after.point is not None else "neither"
            ] += 1
    return {
        "registered": len(early),
        "both": len(revisions),
        "early_only": counts["early_only"],
        "late_only": counts["late_only"],
        "neither": counts["neither"],
        "mean_revision": _mean(revisions),
        "mean_absolute_revision": _mean([abs(value) for value in revisions]),
    }


def evaluate(tape: Tape, *, panel: bool = False) -> dict[str, object]:
    scored, forecasts = [], []
    targets = PANEL_TARGETS if panel else TARGETS
    economies = PANEL_ECONOMIES if panel else ECONOMIES
    early: dict[tuple[str, str, int, str], Prediction] = {}
    revisions = []
    training = []
    for target in targets:
        for horizon in HORIZONS:
            model = fit(tape, target, horizon, day(3 * TRAIN_END, 1), panel=panel)
            errors = calibration(tape, model, target, horizon)
            if panel:
                training.append(
                    {
                        "economy": TRAIN,
                        "target": target,
                        "horizon": horizon,
                        "fit_cutoff": model.as_at.isoformat(),
                        "fit_periods": [quarter(period) for period in model.training],
                        "calibration_cutoff": day(3 * EVALUATION_START, 1).isoformat(),
                        "calibration_counts": {method: len(values) for method, values in errors.items()},
                    }
                )
            for economy in economies:
                predictions = {
                    q: issue(tape, model, errors, economy.name, q, target, horizon)
                    for q in range(EVALUATION_START, QUARTERS)
                }
                for cycle, rounds in (
                    ("reference", range(EVALUATION_START, SHIFT)),
                    ("shifted", range(SHIFT, QUARTERS)),
                ):
                    predicted = [predictions[q] for q in rounds]
                    if panel and horizon == "late":
                        for method in METHODS:
                            revisions.append(
                                {
                                    "economy": economy.name,
                                    "target": target,
                                    "cycle": cycle,
                                    "method": method,
                                    **_stability(
                                        [early[economy.name, target, q, method] for q in rounds],
                                        [predictions[q][method] for q in rounds],
                                    ),
                                }
                            )
                    references = (
                        [
                            _value(tape.snapshot(economy.name, origin_for(q, horizon), q - 1), target, q - 1)
                            for q in rounds
                        ]
                        if panel
                        else []
                    )
                    for q, estimates in zip(rounds, predicted, strict=True):
                        if panel and horizon == "early":
                            for method, prediction in estimates.items():
                                early[economy.name, target, q, method] = prediction
                        outcomes = {}
                        for label, vintage in (("first_release", 1), ("benchmark_revision", 3)):
                            row = tape.outcome(economy.name, target, q, vintage, day(3 * QUARTERS + 20, 1))
                            outcomes[label] = (
                                None
                                if row is None
                                else {
                                    "value": row.value,
                                    "published": row.published.isoformat(),
                                    "received": row.received.isoformat(),
                                    **({"observation_clock": asdict(row.observation)} if row.observation else {}),
                                }
                            )
                        forecasts.append(
                            {
                                "economy": economy.name,
                                "horizon": horizon,
                                "cycle": cycle,
                                "target": target,
                                "period": quarter(q),
                                "origin": origin_for(q, horizon).isoformat(),
                                **({"direction_reference": references[q - rounds.start]} if panel else {}),
                                "outcomes": outcomes,
                                "forecasts": {name: asdict(value) for name, value in estimates.items()},
                            }
                        )
                    for label, vintage in (("first_release", 1), ("benchmark_revision", 3)):
                        reference = _cells(
                            tape, [row[METHODS[0]] for row in predicted], economy.name, target, rounds, vintage
                        )
                        bridge_control = (
                            _cells(tape, [row["bridge"] for row in predicted], economy.name, target, rounds, vintage)
                            if panel
                            else []
                        )
                        for method in METHODS:
                            current = _cells(
                                tape, [row[method] for row in predicted], economy.name, target, rounds, vintage
                            )
                            prior = tape.outcome(
                                economy.name, target, rounds.start - 1, vintage, day(3 * QUARTERS + 20, 1)
                            )
                            after = predictions.get(rounds.stop)
                            next_cell = (
                                None
                                if after is None
                                else _cells(
                                    tape,
                                    [after[method]],
                                    economy.name,
                                    target,
                                    range(rounds.stop, rounds.stop + 1),
                                    vintage,
                                )[0]
                            )
                            scores = _scores(current)
                            if panel:
                                scores.update(_panel_scores(current, references))
                            scored.append(
                                {
                                    "economy": economy.name,
                                    "horizon": horizon,
                                    "cycle": cycle,
                                    "target": target,
                                    "vintage": label,
                                    "method": method,
                                    "calibration_count": len(errors[method]),
                                    "metrics": scores,
                                    "paired_vs_last": _paired(current, reference),
                                    **({"paired_vs_bridge": _paired(current, bridge_control)} if panel else {}),
                                    "turning_points": (
                                        _turning(current, None if prior is None else prior.value, next_cell)
                                        if target == "growth"
                                        else None
                                    ),
                                }
                            )
    return {
        "cells": scored,
        "forecast_ledger": forecasts,
        "revision_example": {target: revision(tape, target, panel=panel) for target in targets},
        **({"horizon_stability": revisions, "fit_and_calibration": training} if panel else {}),
    }


def _wire_month(month: Month) -> dict[str, str]:
    return {k: format(v, ".8f") for k, v in asdict(month).items()}


def _report_values(value: object) -> object:
    if isinstance(value, float):
        return format(value, ".8f")
    if isinstance(value, dict):
        return {key: _report_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_report_values(item) for item in value]
    return value


def run(seed: int, *, panel: bool = False, jobs_receipt_delay_days: int = 0) -> dict[str, object]:
    if type(jobs_receipt_delay_days) is not int or not 0 <= jobs_receipt_delay_days <= 30:
        raise EvalError("macro_jobs_receipt_delay_invalid")
    if jobs_receipt_delay_days and not panel:
        raise EvalError("macro_jobs_receipt_delay_requires_panel")
    scenarios = {}
    all_rows: list[Release] = []
    economies = PANEL_ECONOMIES if panel else ECONOMIES
    for economy in economies:
        baseline = simulate(economy, seed)
        rows = releases(economy, seed, baseline, panel=panel)
        if jobs_receipt_delay_days and economy.name != TRAIN:
            delay = timedelta(days=jobs_receipt_delay_days)
            rows = tuple(replace(row, received=row.received + delay) if row.series == "jobs" else row for row in rows)
        all_rows.extend(rows)
        paths = {
            "base": [_wire_month(month) for month in baseline[107:120]],
            **{name: [_wire_month(month) for month in simulate(economy, seed, shock=name)[107:120]] for name in SHOCKS},
        }
        if panel:
            paths |= {
                f"{shock}_half_strength": [
                    _wire_month(month) for month in simulate(economy, seed, shock=shock, strength=0.5)[107:120]
                ]
                for shock in SHOCKS
            }
        scenarios[economy.name] = {
            "parameters": _report_values(asdict(economy)),
            "months": [stamp(m, 1)[:7] for m in range(107, 120)],
            "paths": paths,
        }
    results = evaluate(Tape(all_rows), panel=panel)
    return {
        "format": "gefi.model.synthetic-macro-lab.v2" if panel else "gefi.model.synthetic-macro-lab.v1",
        "integration": "mock",
        "qualification": "unavailable",
        "seed": seed,
        "first_reference_quarter": quarter(0),
        "train_end_exclusive": quarter(TRAIN_END),
        "calibration_end_exclusive": quarter(EVALUATION_START),
        "shifted_cycle_start": quarter(SHIFT),
        **(
            {
                "held_out_economies": [item.name for item in economies[1:]],
                "targets": dict(TARGET_DESCRIPTIONS),
                "capped_error_pp": str(PANEL_LOSS_CAP),
                "held_out_jobs_receipt_delay_days": jobs_receipt_delay_days,
                "scenario_evidence": "conditional_synthetic",
                "scenario_strengths": ["1.0", "0.5"],
            }
            if panel
            else {
                "held_out_economy": ECONOMIES[1].name,
                "targets": {key: TARGET_DESCRIPTIONS[key] for key in (*TARGETS, "contraction")},
            }
        ),
        "calendar": {name: {"month_offset": month, "day": number} for name, (month, number) in HORIZONS.items()},
        "nominal_coverage": "0.80",
        "ridge_penalty": str(ALPHA),
        "release_digest": digest(
            [
                [
                    r.economy,
                    r.series,
                    r.period,
                    r.vintage,
                    r.published.isoformat(),
                    r.received.isoformat(),
                    None if r.value is None else format(r.value, ".8f"),
                    r.basis,
                    *([asdict(r.observation)] if r.observation is not None else []),
                ]
                for r in all_rows
            ]
        ),
        "scenarios": scenarios,
        "evaluation": _report_values(results),
    }

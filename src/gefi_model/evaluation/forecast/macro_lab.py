"""A locked synthetic macro forecast study built on the existing naive and bridge methods."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from statistics import mean, pstdev
from typing import Final

from ..canonical import EvalError, digest
from .data import INDICATOR, TARGET, quarter, stamp
from .macro_data import (
    ECONOMIES,
    EVALUATION_START,
    INDICATORS,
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
Vector = tuple[float | None, ...]


def origin_for(q: int, horizon: str) -> date:
    month, number = HORIZONS[horizon]
    return day(3 * q + month, number)


def _value(snapshot: Snapshot, series: str, period: int) -> float | None:
    row = snapshot.get((series, period))
    return None if row is None else row.value


def features(snapshot: Snapshot, q: int, target: str) -> Vector:
    """Quarter means and counts at the given origin, one-quarter lags, and the previous target release."""
    defined: list[float | None] = []
    for period in (q, q - 1):
        for series in INDICATORS:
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


def fit(tape: Tape, target: str, horizon: str, as_at: date) -> Fit:
    """Only the registered training economy and window can change this fit."""
    rows, labels, periods = [], [], []
    frozen = tape.snapshot(TRAIN, as_at, TRAIN_END - 1)
    for q in range(TRAIN_END):
        if (value := _value(frozen, target, q)) is not None:
            available = tape.snapshot(TRAIN, min(as_at, origin_for(q, horizon)), q)
            rows.append(features(available, q, target))
            labels.append(value)
            periods.append(q)
    indicator = "activity" if target == "growth" else "prices"
    bridge_inputs = tuple(frozen[key] for key in sorted(frozen) if key[0] in (target, indicator))
    weights = ridge(rows, labels) if len(rows) >= MIN_RIDGE_TRAINING else None
    return Fit(as_at, tuple(periods), bridge_inputs, weights)


def _wire(rows: tuple[Release, ...], target: str) -> list[dict[str, object]]:
    return [
        {
            "series": TARGET if row.series == target else INDICATOR,
            "period": quarter(row.period) if row.series == target else stamp(row.period, 1)[:7],
            "vintage": row.vintage,
            "published_at": row.received.isoformat() + "T00:00:00Z",
            "value": None if row.value is None else format(row.value, ".8f"),
        }
        for row in rows
    ]


def _points(model: Fit, snapshot: Snapshot, q: int, target: str, origin: date) -> dict[str, float | str]:
    """Reuse the original methods with the authorized release/receipt cut already applied."""
    if origin < model.as_at:
        raise EvalError("macro_fit_after_origin")
    simple = tuple(row for row in snapshot.values() if row.series == target and row.period < q)
    indicator = "activity" if target == "growth" else "prices"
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
    available = any(_value(snapshot, series, m) is not None for series in INDICATORS for m in range(3 * q, 3 * q + 3))
    if model.weights is None:
        result["ridge_lags"] = "insufficient_training"
    else:
        result["ridge_lags"] = (
            model.weights.predict(features(snapshot, q, target)) if available else "no_current_indicators"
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


def revision(tape: Tape, target: str) -> dict[str, float | str]:
    """A development-fold replay. Change the data first while the fit stays fixed, then refit."""
    q = TRAIN_END - 1
    early, late = (origin_for(q, horizon) for horizon in HORIZONS)
    first, last = (tape.snapshot(TRAIN, moment, q) for moment in (early, late))
    news = first | {key: row for key, row in last.items() if key not in first}
    # Keep feature definitions fixed so the decomposition cannot silently change the horizon specification.
    old, new = (fit(tape, target, "late", moment) for moment in (early, late))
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


def evaluate(tape: Tape) -> dict[str, object]:
    scored, forecasts = [], []
    for target in TARGETS:
        for horizon in HORIZONS:
            model = fit(tape, target, horizon, day(3 * TRAIN_END, 1))
            errors = calibration(tape, model, target, horizon)
            for economy in ECONOMIES:
                predictions = {
                    q: issue(tape, model, errors, economy.name, q, target, horizon)
                    for q in range(EVALUATION_START, QUARTERS)
                }
                for cycle, rounds in (
                    ("reference", range(EVALUATION_START, SHIFT)),
                    ("shifted", range(SHIFT, QUARTERS)),
                ):
                    predicted = [predictions[q] for q in rounds]
                    for q, estimates in zip(rounds, predicted, strict=True):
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
                                "outcomes": outcomes,
                                "forecasts": {name: asdict(value) for name, value in estimates.items()},
                            }
                        )
                    for label, vintage in (("first_release", 1), ("benchmark_revision", 3)):
                        reference = _cells(
                            tape, [row[METHODS[0]] for row in predicted], economy.name, target, rounds, vintage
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
        "revision_example": {target: revision(tape, target) for target in TARGETS},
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


def run(seed: int) -> dict[str, object]:
    scenarios = {}
    all_rows: list[Release] = []
    for economy in ECONOMIES:
        baseline = simulate(economy, seed)
        all_rows.extend(releases(economy, seed, baseline))
        paths = {
            "base": [_wire_month(month) for month in baseline[107:120]],
            **{name: [_wire_month(month) for month in simulate(economy, seed, shock=name)[107:120]] for name in SHOCKS},
        }
        scenarios[economy.name] = {
            "parameters": _report_values(asdict(economy)),
            "months": [stamp(m, 1)[:7] for m in range(107, 120)],
            "paths": paths,
        }
    results = evaluate(Tape(all_rows))
    return {
        "format": "gefi.model.synthetic-macro-lab.v1",
        "integration": "mock",
        "qualification": "unavailable",
        "seed": seed,
        "first_reference_quarter": quarter(0),
        "train_end_exclusive": quarter(TRAIN_END),
        "calibration_end_exclusive": quarter(EVALUATION_START),
        "shifted_cycle_start": quarter(SHIFT),
        "held_out_economy": ECONOMIES[1].name,
        "targets": {
            "growth": "real-output quarterly average change from prior quarter average in percent",
            "inflation": "CPI change from the same quarter end of the prior year in percent",
            "contraction": "negative quarterly growth in the target quarter",
        },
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
                ]
                for r in all_rows
            ]
        ),
        "scenarios": scenarios,
        "evaluation": _report_values(results),
    }

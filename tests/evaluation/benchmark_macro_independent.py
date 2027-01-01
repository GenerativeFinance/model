"""Reproduce the independent comparison with public synthetic economies and publication stresses."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path
from statistics import mean, median
from time import perf_counter, process_time
from typing import Any, cast

from gefi_model.evaluation.canonical import digest
from gefi_model.evaluation.forecast.data import quarter
from gefi_model.evaluation.forecast.macro_data import ECONOMIES, SHIFT, Economy, Release, Tape, releases, simulate
from gefi_model.evaluation.forecast.macro_lab import METHODS, _report_values, evaluate

TRAIN, HELD_OUT = ECONOMIES
STRUCTURES = {
    "original": HELD_OUT,
    "leveraged_importer": replace(
        HELD_OUT, trade=0.51, energy_imports=0.94, variable_debt=0.92, policy_response=0.72, fiscal_space=0.25
    ),
    "fixed_rate_exporter": replace(
        HELD_OUT, trade=0.90, energy_imports=0.05, variable_debt=0.07, policy_response=0.15, fiscal_space=0.90
    ),
}


def published(economy: Economy, seed: int) -> tuple[Release, ...]:
    return releases(economy, seed, simulate(economy, seed))


def paired_bridge(ledger: list[dict[str, Any]]) -> list[dict[str, object]]:
    grouped: dict[tuple[str, str, str, str], list[float | None]] = {}
    for row in ledger:
        ridge, bridge = (row["forecasts"][method]["point"] for method in ("ridge_lags", "bridge"))
        for vintage, outcome in row["outcomes"].items():
            items = grouped.setdefault((row["target"], row["horizon"], row["cycle"], vintage), [])
            actual = None if outcome is None else outcome["value"]
            both = actual is not None and ridge is not None and bridge is not None
            items.append(abs(ridge - actual) - abs(bridge - actual) if both else None)
    comparisons: list[dict[str, object]] = []
    for (target, horizon, cycle, vintage), items in sorted(grouped.items()):
        differences = [item for item in items if item is not None]
        comparisons.append(
            {
                "target": target,
                "horizon": horizon,
                "cycle": cycle,
                "vintage": vintage,
                "registered": len(items),
                "paired": len(differences),
                "ridge_minus_bridge_mae": mean(differences) if differences else None,
            }
        )
    return comparisons


def credit_sensitivity(original: list[dict[str, Any]], changed: list[dict[str, Any]]) -> dict[str, float]:
    changes: dict[str, list[float]] = {}
    for before, after in zip(original, changed, strict=True):
        if before["outcomes"] != after["outcomes"]:
            raise RuntimeError("an indicator treatment changed the target")
        for method in METHODS[:3]:
            if before["forecasts"][method] != after["forecasts"][method]:
                raise RuntimeError("an indicator outside this baseline changed its forecast")
        lead = before["forecasts"]["ridge_lags"]
        other = after["forecasts"]["ridge_lags"]
        if before["period"] < quarter(SHIFT):
            if lead != other:
                raise RuntimeError("a later indicator treatment changed an earlier forecast")
        elif lead["point"] is not None and other["point"] is not None:
            axis = f"{before['target']}/{before['horizon']}"
            changes.setdefault(axis, []).append(abs(lead["point"] - other["point"]))
    return {axis: mean(values) for axis, values in sorted(changes.items())}


def review(seed: int) -> dict[str, object]:
    training = published(TRAIN, seed)
    baseline = published(HELD_OUT, seed)
    panels = {
        label: baseline if label == "original" else published(economy, seed) for label, economy in STRUCTURES.items()
    }
    # These three controls each change a single part of the holdout tape.
    panels["credit_reweighted"] = tuple(
        replace(row, value=2.5 * row.value - 0.30, basis="review-credit-weight")
        if row.series == "credit" and row.period >= 3 * SHIFT and row.value is not None
        else row
        for row in baseline
    )
    panels["credit_receipts_delayed"] = tuple(
        replace(row, received=row.received + timedelta(days=28))
        if row.series == "credit" and row.period >= 3 * SHIFT
        else row
        for row in baseline
    )
    panels["one_missing_first_release"] = tuple(
        row for row in baseline if (row.series, row.period, row.vintage) != ("growth", SHIFT + 2, 1)
    )
    reports: dict[str, object] = {}
    reference: Any = evaluate(Tape((*training, *baseline)))
    training_ledger = [row for row in reference["forecast_ledger"] if row["economy"] == TRAIN.name]
    holdout_ledger = [row for row in reference["forecast_ledger"] if row["economy"] == HELD_OUT.name]
    forecasts = 0
    for label, held in panels.items():
        result: Any = reference if label == "original" else evaluate(Tape((*training, *held)))
        forecasts += len(result["forecast_ledger"]) * len(METHODS)
        ledger = [row for row in result["forecast_ledger"] if row["economy"] == HELD_OUT.name]
        control = [row for row in result["forecast_ledger"] if row["economy"] == TRAIN.name]
        if control != training_ledger or result["revision_example"] != reference["revision_example"]:
            raise RuntimeError("held-out publications changed the development evidence")
        sensitivity = (
            credit_sensitivity(holdout_ledger, ledger)
            if label in ("credit_reweighted", "credit_receipts_delayed")
            else None
        )
        reports[label] = {
            "parameters": asdict(STRUCTURES.get(label, HELD_OUT)),
            "cells": [row for row in result["cells"] if row["economy"] == HELD_OUT.name],
            "paired_ridge_vs_bridge": paired_bridge(ledger),
            "ridge_mean_absolute_point_change": sensitivity,
        }
    return {
        "format": "gefi.model.synthetic-macro-independent-review.v1",
        "integration": "mock",
        "qualification": "unavailable",
        "seed": seed,
        "method_forecast_slots_per_run": forecasts,
        "scenarios": reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, nargs="+", default=(275, 431))
    parser.add_argument("--runs", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--output", type=Path, help="write the complete comparison cells here")
    args = parser.parse_args()
    cpu, wall, identities = [], [], set()
    for _ in range(args.runs):
        pc, wc = process_time(), perf_counter()
        reports = [review(seed) for seed in args.seed]
        stable = _report_values(reports)
        cpu.append(process_time() - pc)
        wall.append(perf_counter() - wc)
        identities.add(digest(stable))
    if len(identities) != 1:
        raise SystemExit("repeated reports differ")
    if args.output is not None:
        args.output.write_text(json.dumps(stable, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    n = sum(cast(int, report["method_forecast_slots_per_run"]) for report in reports)
    print(json.dumps({
        "integration": "mock", "report_digest": identities.pop(), "runs": args.runs,
        "method_forecast_slots_per_run": n, "median_cpu_s": round(median(cpu), 6),
        "median_wall_s": round(median(wall), 6), "cpu_ms_per_slot": round(median(cpu) * 1000 / n, 6),
    }, sort_keys=True))  # fmt: skip


if __name__ == "__main__":
    main()

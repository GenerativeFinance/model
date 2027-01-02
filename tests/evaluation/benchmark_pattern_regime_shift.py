"""Freeze and score synthetic market and time holdouts across a predeclared structural shift."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from fractions import Fraction
from pathlib import Path
from time import perf_counter
from typing import Any

from evaluation.cross_market_cases import registered_campaign

from gefi_model.evaluation.canonical import digest
from gefi_model.evaluation.patterns.campaign import Campaign, evaluate_campaign
from gefi_model.evaluation.patterns.records import Bar, VolumeShift
from gefi_model.evaluation.patterns.study_spec import Plan, Tape, tape_identity


def _shift_bar(bar: Bar, pivot: int, step: int) -> Bar:
    if None in (bar.open, bar.high, bar.low, bar.close):
        return bar
    assert bar.open is not None
    assert bar.high is not None
    assert bar.low is not None
    assert bar.close is not None
    # Reverse and amplify price moves about the pre-shift close. A new periodic liquidity
    # drought with occasional missing fills is imposed only after the registered boundary.
    adjusted = [max(pivot // 10, 4 * pivot - 3 * price) for price in (bar.open, bar.high, bar.low, bar.close)]
    volume = bar.volume
    if volume is not None:
        volume = volume * 3 if step % 96 < 24 else volume // 3
    state = "illiquid" if step % 41 == 25 and bar.state == "priced" else bar.state
    return bar.model_copy(update={
        "open": adjusted[0], "high": max(adjusted), "low": min(adjusted), "close": adjusted[3],
        "volume": volume, "state": state,
    })  # fmt: skip


def _shift(tape: Tape, slot: int) -> Tape:
    prior = next(row.close for row in reversed(tape.bars) if row.slot < slot and row.close is not None)
    assert prior is not None
    return Tape(
        tape.market, tuple(_shift_bar(row, prior, row.slot - slot) if row.slot >= slot else row for row in tape.bars)
    )


def paired_campaigns(length: int) -> tuple[Campaign, tuple[Tape, ...], Campaign, tuple[Tape, ...], int]:
    baseline, tapes = registered_campaign(length)
    rules = (VolumeShift(reference_bars=8), VolumeShift(reference_bars=16, change_percent=150))
    variants = [
        variant.model_copy(update={"rules": variant.rules.model_copy(update={"volume_shift": rule})}).to_wire()
        for variant, rule in zip(baseline.plan.variants, rules, strict=True)
    ]
    plan = Plan.model_validate_json(json.dumps({**baseline.plan.to_wire(), "variants": variants}))
    stable = Campaign(plan=plan, families=("breakout", "volume_regime_shift"),
                      additional_sealed_markets=baseline.additional_sealed_markets)  # fmt: skip
    boundary = plan.stop_test - plan.fold_bars
    changed = tuple(_shift(tape, boundary) if tape.market.id in stable.sealed_markets else tape for tape in tapes)
    new_members = tuple(
        item.model_copy(update={"tape_sha256": tape_identity(tape)})
        for item, tape in zip(plan.universe, changed, strict=True)
    )
    stressed = stable.model_copy(update={"plan": plan.model_copy(update={"universe": new_members})})
    return stable, tapes, stressed, changed, boundary


def compare_worlds(stable: dict[str, Any], stressed: dict[str, Any]) -> dict[str, Any]:
    if stable["primary_markets"] != stressed["primary_markets"]:
        raise ValueError("different registered holdouts")
    scope = set(stable["primary_markets"])
    training_checks = 0
    for a, b in zip(stable["families"], stressed["families"], strict=True):
        if a["family"] != b["family"]:
            raise ValueError("different registered families")
        for left, right in zip(a["study"]["folds"], b["study"]["folds"], strict=True):
            same = ("start", "end", "horizon", "sealed_time", "transform", "training_sha256", "trained", "purged")
            if any(left[key] != right[key] for key in same) or (not left["sealed_time"] and left != right):
                raise ValueError("the structural change contaminated pre-shift evaluation or training")
            training_checks += 1
    fingerprints = (
        (family["family"], arm["market"], arm["method"], arm["horizon"], arm)
        for family in stable["families"] for arm in family["study"]["results"]
        if arm["partition"] == "holdout" and arm["market"] in scope
    )  # fmt: skip
    intended = {(name, market, method, horizon): arm for name, market, method, horizon, arm in fingerprints}
    shifts = []
    for family in stressed["families"]:
        for arm in family["study"]["results"]:
            if arm["partition"] != "holdout" or arm["market"] not in scope:
                continue
            key = family["family"], arm["market"], arm["method"], arm["horizon"]
            control = intended.pop(key)
            fields = ("scored", "costed", "accuracy", "brier_ppm", "paired_brier_gain", "gross_ppm", "net_ppm",
                      "paired_net", "economic_status", "borrow_refusals", "turnover_sides")  # fmt: skip
            shifts.append(
                {
                    "family": key[0],
                    "market": key[1],
                    "method": key[2],
                    "horizon": key[3],
                    "control": {f: control[f] for f in fields},
                    "shifted": {f: arm[f] for f in fields},
                }
            )
    if intended:
        raise ValueError("a registered held-out result is missing")
    return {"identical_training_folds": training_checks, "transfer_results": shifts}


def summary(result: dict[str, Any]) -> dict[str, Any]:
    primary = result["primary_results"]
    lookup = {
        (row["family"], item["market"], item["method"], item["horizon"]): item
        for row in result["families"]
        for item in row["study"]["results"]
        if item["partition"] == "holdout"
    }
    eligible = [lookup[row["family"], row["market"], row["method"], row["horizon"]] for row in primary]
    return {
        "candidate_comparisons": len(primary),
        "forecast_status": dict(Counter(row["forecast_status"] for row in primary)),
        "economic_status": dict(Counter(row["economic_status"] for row in primary)),
        "positive_net_rows": sum(row["net_ppm"] is not None and Fraction(row["net_ppm"]) > 0 for row in eligible),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", type=int, choices=(10_000, 100_000), default=10_000)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--register-only", action="store_true")
    mode.add_argument("--registered", type=Path)
    options = parser.parse_args()
    stable, data, shifted, shocked, boundary = paired_campaigns(options.observations // 5)
    registered = {"shift_at": boundary, "control": stable.to_wire(), "shifted": shifted.to_wire()}
    if options.register_only:
        print(json.dumps(registered, indent=2))
        return
    if json.loads(options.registered.read_text()) != registered:
        parser.error("the input differs from early registration")
    start = perf_counter()
    a, b = evaluate_campaign(stable, data), evaluate_campaign(shifted, shocked)
    comparison = compare_worlds(a, b)
    print(
        json.dumps(
            {
                "integration": "mock",
                "qualifies": "nothing",
                "manifest_sha256": digest(registered),
                "supplied_observations_per_world": sum(len(tape.bars) for tape in data),
                "shift_at": boundary,
                "evaluation_seconds": round(perf_counter() - start, 3),
                "summary": {"control": summary(a), "shifted": summary(b)},
                "comparison": comparison,
                "worlds": {"control": a, "shifted": b},
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

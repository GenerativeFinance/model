"""How often the comparison finds a winner where there is none, and one table of every baseline against every other.

The rule of a study promises a wrong win in at most 1 of 40 comparisons. A promise about a rule can be checked, because
here the truth is known: both methods are equally good by construction, and any win is a wrong one. Nothing is judged.
The report shows where the promise is broken, and how much of a real difference the rule still sees.
"""

from __future__ import annotations

import random
from collections import Counter
from fractions import Fraction
from typing import Any

from ..canonical import EvalError, digest
from ..stats import clopper_pearson_bps
from . import resampling
from .data import KINDS, generate
from .harness import run as study_run
from .methods import BASELINES

Json = dict[str, Any]
NOMINAL_BPS = 250
# Quarters, dependence in tenths, quarters in a block, advantage in tenths of the standard deviation of one shock.
CELLS = tuple(
    dict(zip(("quarters", "dependence_tenths", "block_quarters", "advantage_tenths"), cell, strict=True))
    for cell in (
        *((n, rho, 4, 0) for n in (16, 24, 40) for rho in (0, 3, 6)),
        (8, 0, 2, 0),
        (24, 6, 2, 0),
        (24, 3, 4, 10),
    )
)
# Variance of one draw from -10 to 10 is 440 / 12, and twelve of them are added up. The numbers are in thousandths, so
# that rounding stays far below one shock.
_SCALE = 1000
_UNIT = Fraction(21 * _SCALE)


def losses(cell: Json, rng: random.Random) -> list[resampling.Pair]:
    """Differences of two absolute errors: an autoregressive series in whole numbers, around the stated advantage.

    `advantage_tenths` counts tenths of the standard deviation of one shock, which is close to 21. What is carried over
    is rounded toward zero. Rounding down would give both methods another mean, and they would not be equally good.
    """
    rho, value, out = cell["dependence_tenths"], 0, []
    for quarter in range(-30, cell["quarters"]):
        carried = abs(value) * rho // 10
        value = (carried if value > 0 else -carried) + _SCALE * sum(rng.randint(-10, 10) for _ in range(12))
        if quarter >= 0:
            out.append((quarter, value - cell["advantage_tenths"] * _UNIT / 10))
    return out


def measure(cell: Json, *, repeats: int, seed: int) -> Json:
    rng = random.Random(f"calibration:{seed}:{digest(cell)}")  # noqa: S311 - reproducible synthetic data
    wins: Counter[str] = Counter()
    for turn in range(repeats):
        pairs = losses(cell, rng)
        spec = {
            "unit": "target_period",
            "policy": resampling.CALENDAR,
            "block_quarters": cell["block_quarters"],
            "seed": turn,
            "resamples": 200,
        }
        resampling.check(spec, horizons=1, periods=cell["quarters"])
        found, _ = resampling.interval(pairs, spec, looks=1)
        apart = resampling.separate(pairs, spec, looks=1)["interval"]
        first = found is not None and found[1] < 0
        second = apart is not None and Fraction(apart[1]) < 0
        wins.update({"blocks_alone": first, "groups_alone": second, "both_as_used": first and second})
    out: Json = {**cell, "repeats": repeats}
    for rule in ("blocks_alone", "groups_alone", "both_as_used"):
        bounds = clopper_pearson_bps(wins[rule], repeats) or (0, 10_000)
        out[rule] = {"wins": wins[rule], "exact_95_bps": list(bounds)}
        if not cell["advantage_tenths"]:
            out[rule]["more_than_promised"] = bounds[0] > NOMINAL_BPS
    return out


def report(*, repeats: int = 1000, seed: int = 20261227) -> Json:
    if not 100 <= repeats <= 10_000:
        raise EvalError("calibration_repeats", "100 to 10000")
    rows = [measure(cell, repeats=repeats, seed=seed) for cell in CELLS]
    broken = [
        {k: r[k] for k in ("quarters", "dependence_tenths", "block_quarters")}
        for r in rows
        if r["both_as_used"].get("more_than_promised")
    ]
    body = {
        "schema": "gefi.model.forecast-calibration.v2",
        "promised_wrong_wins_bps": NOMINAL_BPS,
        "seed": seed,
        "cells": rows,
        "promise_broken_in": broken,
        "evidence_class": "synthetic_benchmark",
        "real_market_accuracy": "not_measured",
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


def panel(study: Json, *, seeds: tuple[int, ...] = (7, 8, 9)) -> Json:
    """Every baseline as the candidate against the primary one, on every kind of data. Only seeds and rules decide."""
    rows = []
    for kind in KINDS:
        for name in sorted(set(BASELINES) - {study["primary_baseline"]}):
            found: dict[str, Counter[str]] = {h: Counter() for h in study["horizons"]}
            digests = []
            for seed in seeds:
                data = generate(kind, seed, study["data"]["quarters"])
                result = study_run(study, data, BASELINES[name], method_digest=digest(["baseline", name]))
                digests.append(result["result_digest"])
                for horizon, part in result["horizons"].items():
                    found[horizon][part["against_baseline"]["conclusion"]] += 1
            conclusions = {h: dict(sorted(c.items())) for h, c in found.items()}
            rows.append({"kind": kind, "method": name, "conclusions": conclusions, "results_digest": digest(digests)})
    body = {
        "schema": "gefi.model.baseline-panel.v1",
        "against": study["primary_baseline"],
        "seeds": list(seeds),
        "study_digest": digest(study),
        "rows": rows,
        "evidence_class": "synthetic_benchmark",
        "real_market_accuracy": "not_measured",
        "qualified": False,
    }
    return {**body, "digest": digest(body)}

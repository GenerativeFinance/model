"""What stands behind a forecast study: dependence, horizons, coverage, regimes, gaps and revisions.

`harness.run` gives a conclusion. This module can only weaken it. A gain that disappears when neighbouring quarters are
not taken for independent, that holds in one regime alone, or whose intervals are too narrow, is not a finding.
Everything here is about synthetic data. It says nothing about a real market.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from fractions import Fraction
from statistics import NormalDist

from ..canonical import EvalError, digest, frac
from ..stats import clopper_pearson_bps, mcnemar_exact
from .data import INDICATOR, TARGET, Row, quarter_index
from .harness import Json, measure, spread, trace
from .methods import Forecaster, text
from .resampling import root

Series = list[tuple[int, Fraction]]
"""Quarter and value. A quarter without a value is simply not there, and is never moved up."""


# ---------------------------------------------------------------- serial dependence


def autocovariance(series: Series, lag: int) -> Fraction | None:
    """Over quarters that really are `lag` apart, divided by the whole count, as the Bartlett estimate needs it."""
    if not series:
        return None
    held = dict(series)
    mean = sum(held.values(), Fraction(0)) / len(held)
    pairs = [(v - mean) * (held[t - lag] - mean) for t, v in held.items() if t - lag in held]
    return sum(pairs, Fraction(0)) / len(held)


def dependence(series: Series, *, block: int, looks: int = 1) -> Json:
    """Mean with a long-run variance (Newey-West, Bartlett weights) instead of one for independent values.

    The interval rests on a normal approximation, which is optimistic for a short series. So it is only ever used as a
    second hurdle next to the block bootstrap, and never as the reason for a claim.
    """
    count = len(series)
    if count < 8:
        return {"state": "unavailable", "why": "fewer_than_eight_values", "n": count}
    variance = autocovariance(series, 0)
    if not variance:
        return {"state": "unavailable", "why": "no_variation", "n": count}
    lags = max(block - 1, int(4 * (count / 100) ** (2 / 9)))
    shares = {k: (autocovariance(series, k) or Fraction(0)) / variance for k in range(1, lags + block + 1)}
    factor = 1 + 2 * sum((Fraction(lags + 1 - k, lags + 1) * shares[k] for k in range(1, lags + 1)), Fraction(0))
    # Alternating errors would make the mean look more certain than independent ones do. That gain is not taken.
    factor = max(Fraction(1), factor)
    mean = sum((v for _, v in series), Fraction(0)) / count
    critical = Fraction(str(round(NormalDist().inv_cdf(1 - 0.025 / looks), 6)))
    margin = critical * root(variance * factor / (count - 1))
    # Beyond the block, a correlation that is outside the band of an independent series was not resampled.
    band = Fraction(2) * root(Fraction(1, count))
    longer = [k for k in range(block, lags + block + 1) if abs(shares[k]) > band]
    return {
        "state": "computed",
        "n": count,
        "lags": lags,
        "autocorrelation": {str(k): text(v, 6) for k, v in shares.items()},
        "variance_factor": text(factor, 6),
        "effective_n": text(count / factor, 2),
        "mean": frac(mean),
        "interval": [text(mean - margin, 9), text(mean + margin, 9)],
        "longer_than_the_block": longer,
    }


# ---------------------------------------------------------------- distributions and coverage


def distance(left: Sequence[Fraction], right: Sequence[Fraction]) -> Json | None:
    """Two error distributions. `largest_gap` is the largest difference between their cumulative shares, exact."""
    a, b = spread(left), spread(right)
    if a is None or b is None:
        return None

    def share(values: Sequence[Fraction], at: Fraction) -> Fraction:
        return Fraction(sum(v <= at for v in values), len(values))

    points = sorted({*left, *right})
    gaps = [share(left, x) - share(right, x) for x in points]
    names = ("q10", "q25", "median", "q75", "q90")
    return {
        "largest_gap": frac(max(map(abs, gaps))),
        "quantile_differences": {q: frac(Fraction(a[q]) - Fraction(b[q])) for q in names},
        # Smaller at every point: whatever loss a user has, as long as larger errors are worse.
        "left_is_smaller_everywhere": min(gaps) >= 0 and max(gaps) > 0,
    }


def coverage(cells: Sequence[Json], level: Fraction) -> Json:
    """Whether the intervals hold what they promise. Too few cases give no answer instead of a good one."""
    held = [c for c in cells if c["covered"] is not None]
    without = sum(c["error"] is not None for c in cells) - len(held)
    below = sum(c["actual"] < c["lower"] for c in held)
    above = sum(c["actual"] > c["upper"] for c in held)
    inside = sum(c["covered"] for c in held)
    bounds = clopper_pearson_bps(inside, len(held))
    scores = [
        (c["upper"] - c["lower"])
        + (2 / (1 - level)) * max(c["lower"] - c["actual"], c["actual"] - c["upper"], Fraction(0))
        for c in held
    ]
    if bounds is None or len(held) < 8:
        state = "unavailable"
    elif bounds[1] < level * 10_000:
        state = "too_narrow"
    elif bounds[0] > level * 10_000:
        state = "too_wide"
    else:
        state = "not_rejected"
    return {
        "nominal": frac(level),
        "covered": inside,
        "with_interval": len(held),
        # An interval for the easy cases only looks good. The other cases are counted here.
        "without_interval": without,
        "missed": {"below": below, "above": above},
        # Exact sign test: a right share of misses may still hide that they all lie on one side.
        "one_sided": mcnemar_exact(below, above) < Fraction(1, 20),
        "exact_95_bps": list(bounds) if bounds else None,
        # Width plus a fine for each miss: a very wide interval cannot win by always being right.
        "mean_interval_score": frac(sum(scores, Fraction(0)) / len(scores)) if scores else None,
        "state": state,
    }


# ---------------------------------------------------------------- the report


def _losses(model: Sequence[Json], naive: Sequence[Json]) -> Series:
    return [
        (quarter_index(m["period"]), abs(m["error"]) - abs(n["error"]))
        for m, n in zip(model, naive, strict=True)
        if m["error"] is not None and n["error"] is not None
    ]


def _mean(values: Sequence[Fraction]) -> str | None:
    return frac(sum(values, Fraction(0)) / len(values)) if values else None


def _tracking(study: Json, cells: list[Json]) -> Json:
    """The error on the way to the outcome, on the targets that every horizon answered."""
    order = sorted(study["horizons"], key=lambda h: study["horizons"][h])
    by = {h: {c["period"]: c["error"] for c in cells if c["horizon"] == h and c["error"] is not None} for h in order}
    answered = [h for h in order if by[h]]
    common = set.intersection(*(set(by[h]) for h in answered)) if answered else set()
    means = [sum((abs(by[h][p]) for p in common), Fraction(0)) / len(common) for h in answered] if common else []
    return {
        "earliest_first": answered,
        "without_any_forecast": [h for h in order if not by[h]],
        "common_targets": len(common),
        "mean_absolute_error": [frac(m) for m in means],
        "later_is_never_worse": all(b <= a for a, b in itertools.pairwise(means)) if len(means) > 1 else None,
    }


def _regimes(marks: Sequence[Json], cells: dict[str, list[Json]], primary: str, level: Fraction) -> list[Json]:
    out = []
    for i, mark in enumerate(marks):
        first = quarter_index(mark["from"])
        last = quarter_index(marks[i + 1]["from"]) if i + 1 < len(marks) else None

        def inside(cell: Json, first: int = first, last: int | None = last) -> bool:
            at = quarter_index(cell["period"])
            return at >= first and (last is None or at < last)

        model, naive = ([c for c in cells[arm] if inside(c)] for arm in ("model", primary))
        losses = [v for _, v in _losses(model, naive)]
        out.append(
            {
                "name": mark["name"],
                "from": mark["from"],
                "pairs": len(losses),
                "mean_loss_difference": _mean(losses),
                "coverage": coverage(model, level),
            }
        )
    return out


def check_marks(study: Json, marks: Sequence[Json]) -> None:
    """Regimes are declared before the run. One that was chosen after the errors were seen proves nothing."""
    if any(set(m) != {"name", "from"} for m in marks) or len({m["name"] for m in marks}) != len(marks):
        raise EvalError("regime_fields")
    starts = [quarter_index(m["from"]) for m in marks]
    if starts != sorted(set(starts)) or (starts and starts[0] > min(map(quarter_index, study["target_periods"]))):
        raise EvalError("regime_order", "in time order, and the first covers the first target")


def diagnose(
    study: Json, rows: list[Row], method: Forecaster, *, method_digest: str, regimes: Sequence[Json] = ()
) -> Json:
    check_marks(study, regimes)
    # The answers of the study itself. Asking again after the search for leaks would ask a method that saw the future.
    first, cells = measure(study, rows, method, method_digest=method_digest)
    level, primary = Fraction(study["interval_level"]), study["primary_baseline"]
    block, looks = study["resampling"]["block_quarters"], len(study["horizons"])
    horizons = {}
    for horizon in study["horizons"]:
        part = {arm: [c for c in found if c["horizon"] == horizon] for arm, found in cells.items()}
        losses = _losses(part["model"], part[primary])
        serial = dependence(losses, block=block, looks=looks)
        covered = coverage(part["model"], level)
        parts = _regimes(regimes, part, primary, level)
        errors = {arm: [abs(c["error"]) for c in found if c["error"] is not None] for arm, found in part.items()}
        verdict = first["horizons"][horizon]["against_baseline"]["conclusion"]
        doubts = _doubts(verdict, serial, covered, parts, losses, Fraction(study["smallest_useful_gain"]))
        horizons[horizon] = {
            "first_conclusion": verdict,
            "serial_dependence": serial,
            "coverage": covered,
            "regimes": parts,
            "against_each_baseline": {
                name: {
                    "mean_loss_difference": _mean([v for _, v in _losses(part["model"], part[name])]),
                    "distribution": distance(errors["model"], errors[name]),
                }
                for name in study["baselines"]
            },
            "doubts": doubts,
            # A doubt takes a gain away. The absence of doubts gives none.
            "conclusion": "inconclusive" if doubts and verdict.startswith("better") else verdict,
        }
    body = {
        "schema": "gefi.model.forecast-diagnosis.v2",
        "study_digest": digest(study),
        "regimes_digest": digest(list(regimes)),
        "result_digest": first["result_digest"],
        "future": first["future"]["state"],
        "tracking": _tracking(study, cells["model"]),
        "horizons": horizons,
        "evidence_class": "synthetic_benchmark",
        "real_market_accuracy": "not_measured",
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


def _doubts(
    verdict: str, serial: Json, covered: Json, parts: Sequence[Json], losses: Series, gain: Fraction
) -> list[str]:
    out = []
    if serial["state"] != "computed":
        out.append(f"dependence_{serial['why']}")
    else:
        if serial["longer_than_the_block"]:
            out.append("dependence_longer_than_the_block")
        if verdict.startswith("better") and Fraction(serial["interval"][1]) >= -gain:
            out.append("gain_not_shown_with_dependence")
    if covered["state"] == "too_narrow":
        out.append("intervals_too_narrow")
    if covered["with_interval"] and covered["without_interval"]:
        out.append("intervals_for_some_forecasts_only")
    if covered["one_sided"]:
        out.append("intervals_missed_on_one_side")
    for part in parts:
        if part["mean_loss_difference"] is None:
            out.append(f"regime_without_forecasts:{part['name']}")
        elif Fraction(part["mean_loss_difference"]) >= 0:
            out.append(f"no_gain_in_regime:{part['name']}")
        if part["coverage"]["state"] == "too_narrow":
            out.append(f"intervals_too_narrow_in_regime:{part['name']}")
    return out


# ---------------------------------------------------------------- data that is worse than it looks


def with_gaps(rows: list[Row], periods: Sequence[str], series: str = INDICATOR) -> list[Row]:
    """The releases of these periods never came. They are removed and not set to zero."""
    known = {r["period"] for r in rows if r["series"] == series}
    if set(periods) - known:
        raise EvalError("gap_unknown", ",".join(sorted(set(periods) - known)))
    return [r for r in rows if not (r["series"] == series and r["period"] in periods)]


def final_data(rows: list[Row]) -> list[Row]:
    """Each period with its last value, at the day of its first release: the file that most people test on.

    Nobody had it at the time, so a study on it shows what revisions are worth, and never what a forecast is worth.
    """
    newest: dict[tuple[str, str], Row] = {}
    first: dict[tuple[str, str], str] = {}
    for r in sorted(rows, key=lambda r: (r["published_at"], r["vintage"])):
        key = (r["series"], r["period"])
        first.setdefault(key, r["published_at"])
        newest[key] = r
    return [{**r, "published_at": first[key], "vintage": 1} for key, r in newest.items()]


def revisions(study: Json, rows: list[Row], method: Forecaster) -> Json:
    """The same study in real time and on final data. Both the training and the outcome are revised, so the difference
    may go either way. Only the real-time error describes what somebody could have forecast."""
    live, late = trace(study, rows, method)["model"], trace(study, final_data(rows), method)["model"]
    moved = _losses(live, late)
    size = [
        abs(Fraction(b["value"]) - Fraction(a["value"]))
        for a in rows
        for b in rows
        if a["series"] == b["series"] == TARGET
        and a["period"] == b["period"]
        and (a["vintage"], b["vintage"]) == (1, 2)
        and None not in (a["value"], b["value"])
    ]
    return {
        "pairs": len(moved),
        "mean_revision": _mean(size),
        "mean_error_in_real_time": _mean([abs(c["error"]) for c in live if c["error"] is not None]),
        "mean_error_on_final_data": _mean([abs(c["error"]) for c in late if c["error"] is not None]),
        "real_time_less_final": _mean([v for _, v in moved]),
        "usable_as_evidence": "real_time_only",
    }

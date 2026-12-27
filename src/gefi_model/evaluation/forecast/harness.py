"""Walk forward through a registered study, compare with naive forecasts, and look for knowledge of the future.

Every fold is scored on the rows that were public at its origin. The same fold is then asked again with the future
handed over, changed or removed: an answer that moves has used it, and the study is invalid whatever its errors are.
A fold without a forecast or an outcome is counted by its reason and never left out in silence.
"""

from __future__ import annotations

import random
import time
import tracemalloc
from collections import Counter
from collections.abc import Sequence
from fractions import Fraction
from math import ceil
from typing import Any

from ..canonical import EvalError, digest, frac
from ..stats import clopper_pearson_bps
from .data import INDICATOR, TARGET, Row, as_of, quarter, quarter_index, stamp, visible
from .methods import BASELINES, Answer, Forecaster, Request, text

Json = dict[str, Any]
SCHEMA = "gefi.model.forecast-study.v1"
_FIELDS = {
    "schema",
    "study_id",
    "model_id",
    "data",
    "horizons",
    "target_periods",
    "training_quarters",
    "target_vintage",
    "interval_level",
    "baselines",
    "primary_baseline",
    "smallest_useful_gain",
    "resampling",
    "exclusions",
}


WINDOWS = ("rolling", "expanding")


def check_study(study: Json) -> None:
    # A study without a window is a rolling one, as every study was before windows had a name.
    if set(study) - {"window"} != _FIELDS or study["schema"] != SCHEMA:
        raise EvalError("study_fields")
    if study.get("window", "rolling") not in WINDOWS:
        raise EvalError("window_unknown", str(study["window"]))
    if study["data"].get("origin") != "synthetic":
        raise EvalError("data_use_not_permitted", "only synthetic data is approved for this harness")
    if study["target_vintage"] not in ("first", "second"):
        raise EvalError("target_vintage_undeclared")
    if study["primary_baseline"] not in study["baselines"] or set(study["baselines"]) - set(BASELINES):
        raise EvalError("baseline_unknown")
    if study["resampling"]["unit"] != "target_period":
        raise EvalError("resampling_unit_unsupported", "horizons of one target share its outcome")
    if type(study["resampling"].get("block_quarters")) is not int or study["resampling"]["block_quarters"] < 2:
        raise EvalError("resampling_block_undeclared", "neighbouring quarters are not independent")
    if len(set(study["target_periods"])) != len(study["target_periods"]):
        raise EvalError("target_period_duplicate")
    if set(study["exclusions"]) - set(study["target_periods"]):
        raise EvalError("exclusion_unknown")


def _origin(period: str, offset: int) -> str:
    """The 15th of a month, counted from the first month of the target quarter."""
    return stamp(quarter_index(period) * 3 + offset, 15)


def _outcome(rows: list[Row], period: str, vintage: str) -> Row | None:
    wanted = {"first": 1, "second": 2}[vintage]
    return next((r for r in rows if (r["series"], r["period"], r["vintage"]) == (TARGET, period, wanted)), None)


def _requests(study: Json, rows: list[Row]) -> list[tuple[str, str, Request]]:
    out = []
    for period in study["target_periods"]:
        if period in study["exclusions"]:
            continue
        at = quarter_index(period)
        # `training_quarters` is the length of a rolling window, and the shortest history of an expanding one.
        length = study["training_quarters"]
        first = max(0, at - length)
        if study.get("window") == "expanding":
            if at < length:
                raise EvalError("window_too_short", period)
            first = 0
        training = [quarter(i) for i in range(first, at)]
        for name, offset in study["horizons"].items():
            origin = _origin(period, offset)
            request = {
                "rows": visible(rows, origin),
                "origin": origin,
                "target_period": period,
                "training": training,
                "level": study["interval_level"],
            }
            out.append((period, name, request))
    return out


# ---------------------------------------------------------------- the future


def futures(rows: list[Row], origin: str) -> list[tuple[str, list[Row]]]:
    """Well-formed datasets that differ only in what became public after `origin`."""
    later = [i for i, r in enumerate(rows) if r["published_at"] > origin]
    if not later:
        return []
    fixed = set(later)

    def changed(value: str) -> list[Row]:
        return [{**r, "value": value} if i in fixed else r for i, r in enumerate(rows)]

    # Swapping keeps the numbers plausible, so a method that only drops wild values is still caught.
    values = [rows[i]["value"] for i in later]
    swapped = [dict(r) for r in rows]
    for i, value in zip(later, values[1:] + values[:1], strict=True):
        swapped[i]["value"] = value
    correction: dict[str, tuple[str, int]] = {}
    for r in rows:
        if r["published_at"] <= origin and (r["period"], r["vintage"]) >= correction.get(r["series"], ("", 0)):
            correction[r["series"]] = (r["period"], r["vintage"])
    late = [
        {"series": s, "period": p, "value": "999", "published_at": "2099-01-01T00:00:00Z", "vintage": 99}
        for s, (p, _) in correction.items()
    ]
    return [("handed_over", rows), ("high", changed("999")), ("low", changed("-999")), ("swapped", swapped)] + (
        [("late_correction", rows + late)] if late else []
    )


def audit(folds: list[tuple[str, str, Request]], rows: list[Row], method: Forecaster, honest: list[Answer]) -> Json:
    names, asked = [], []
    for (period, horizon, request), first in zip(folds, honest, strict=True):
        for name, other in futures(rows, request["origin"]):
            names.append((f"{period}:{horizon}:{name}", first))
            asked.append({**request, "rows": other})
    leaks = [name for (name, first), again in zip(names, method(asked) if asked else [], strict=True) if again != first]
    # A method that ignores its data cannot leak. Changing what it may see has to move it somewhere.
    touched = [{**r, "rows": [_nudge(row) for row in r["rows"]]} for _, _, r in folds]
    moved = sum(a != b for a, b in zip(method(touched), honest, strict=True))
    state = "leak" if leaks else ("invariant" if moved else "not_exercised")
    return {"state": state, "variants": len(asked), "leaks": leaks[:20], "leak_count": len(leaks), "reacts": moved}


def _nudge(row: Row) -> Row:
    if row["value"] is None:
        return row
    shift = 1 + int(row["period"][-1]) if row["series"] == INDICATOR else 1
    return {**row, "value": text(Fraction(row["value"]) + shift)}


# ---------------------------------------------------------------- scoring


def spread(values: Sequence[Fraction]) -> Json | None:
    """A distribution in exact numbers. Quantiles are order statistics, so each is a value that occurred."""
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)

    def q(p: Fraction) -> str:
        return frac(ordered[max(0, ceil(p * n) - 1)])

    return {
        "n": n,
        "mean": frac(sum(ordered, Fraction(0)) / n),
        "min": frac(ordered[0]),
        "q10": q(Fraction(1, 10)),
        "q25": q(Fraction(1, 4)),
        "median": q(Fraction(1, 2)),
        "q75": q(Fraction(3, 4)),
        "q90": q(Fraction(9, 10)),
        "max": frac(ordered[-1]),
    }


def _arm(cells: list[Json]) -> Json:
    """One arm at one horizon. `cells` has every planned fold."""
    scored = [c for c in cells if c["error"] is not None]
    ranged = [c for c in scored if c["covered"] is not None]
    inside = sum(c["covered"] for c in ranged)
    return {
        "planned": len(cells),
        "scored": len(scored),
        "missing": dict(sorted(Counter(c["missing"] for c in cells if c["missing"]).items())),
        "signed_error": spread([c["error"] for c in scored]),
        "absolute_error": spread([abs(c["error"]) for c in scored]),
        "interval": {
            "with_interval": len(ranged),
            "covered": inside,
            "exact_95_bps": list(clopper_pearson_bps(inside, len(ranged)) or ()) or None,
        },
    }


def _paired(study: Json, model: list[Json], naive: list[Json]) -> Json:
    """Difference of absolute errors, model minus baseline, on folds that both answered. Negative is better."""
    pairs = [
        (m["period"], abs(m["error"]) - abs(n["error"]))
        for m, n in zip(model, naive, strict=True)
        if m["error"] is not None and n["error"] is not None
    ]
    only_naive = sum(m["error"] is None and n["error"] is not None for m, n in zip(model, naive, strict=True))
    out: Json = {"pairs": len(pairs), "model_missing": only_naive, "mean_difference": None, "interval": None}
    if not pairs:
        return {**out, "conclusion": "inconclusive", "why": "no_pairs"}
    mean = sum((d for _, d in pairs), Fraction(0)) / len(pairs)
    out["mean_difference"] = frac(mean)
    if len(pairs) < 8:
        return {**out, "conclusion": "inconclusive", "why": "fewer_than_eight_targets"}
    rng = random.Random(study["resampling"]["seed"])  # noqa: S311 - reproducible resampling
    values, count = [d for _, d in sorted(pairs)], study["resampling"]["resamples"]
    # Errors of neighbouring quarters move together, so whole runs of quarters are drawn. The series closes in a circle.
    length = study["resampling"]["block_quarters"]

    def drawn() -> list[Fraction]:
        starts = [rng.randrange(len(values)) for _ in range(ceil(len(values) / length))]
        return [values[(start + k) % len(values)] for start in starts for k in range(length)][: len(values)]

    means = sorted(sum(drawn(), Fraction(0)) / len(values) for _ in range(count))
    # Several horizons are several chances, so each interval is wider: Bonferroni.
    tail = Fraction(1, 40) / len(study["horizons"])
    cut = int(tail * count)
    low, high = means[cut], means[count - 1 - cut]
    out["interval"] = [frac(low), frac(high)]
    if only_naive:
        return {**out, "conclusion": "inconclusive", "why": "the_model_is_silent_where_the_baseline_answers"}
    if high < -Fraction(study["smallest_useful_gain"]):
        return {**out, "conclusion": "better_on_this_synthetic_sample", "why": None}
    if low > 0:
        return {**out, "conclusion": "worse", "why": None}
    return {**out, "conclusion": "inconclusive", "why": "no_useful_difference_shown"}


def _cells(folds: list[tuple[str, str, Request]], rows: list[Row], study: Json, answers: list[Answer]) -> list[Json]:
    out = []
    for (period, horizon, request), answer in zip(folds, answers, strict=True):
        cell: Json = {"period": period, "horizon": horizon, "error": None, "covered": None, "missing": None}
        cell |= {"actual": None, "lower": None, "upper": None}
        out.append(cell)
        outcome = _outcome(rows, period, study["target_vintage"])
        try:
            known = as_of(request["rows"], request["origin"])
        except EvalError as error:
            cell["missing"] = error.code
            continue
        if (TARGET, period) in known:
            cell["missing"] = "target_already_public"
        elif "unavailable" in answer:
            cell["missing"] = answer["unavailable"]
        elif outcome is None or outcome["value"] is None:
            cell["missing"] = "outcome_missing"
        else:
            actual = Fraction(outcome["value"])
            cell["error"], cell["actual"] = Fraction(answer["estimate"]) - actual, actual
            if answer["lower"] is not None:
                low, high = Fraction(answer["lower"]), Fraction(answer["upper"])
                if low > high:
                    raise EvalError("interval_reversed", f"{period}:{horizon}")
                cell["covered"], cell["lower"], cell["upper"] = low <= actual <= high, low, high
    return out


def trace(study: Json, rows: list[Row], method: Forecaster) -> dict[str, list[Json]]:
    """Every planned fold of every arm, for diagnostics. A leak is looked for in `run`, not here."""
    check_study(study)
    folds = _requests(study, rows)
    arms = {"model": method, **{name: BASELINES[name] for name in study["baselines"]}}
    return {name: _cells(folds, rows, study, arm([r for _, _, r in folds])) for name, arm in arms.items()}


def _timed(method: Forecaster, folds: list[tuple[str, str, Request]]) -> tuple[list[Answer], Json]:
    """Memory is that of this process. A forecaster in a process of its own uses more than is seen here."""
    answers, times, peaks = [], [], []
    for _, _, request in folds:
        began = time.perf_counter()
        answers += method([request])
        times.append(round((time.perf_counter() - began) * 1_000_000))
    for _, _, request in folds[-3:]:  # tracing slows the code down, so it never runs together with the clock
        tracemalloc.start()
        method([request])
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    return answers, {"folds": len(times), "microseconds": times, "peak_bytes_in_process": max(peaks, default=0)}


def run(
    study: Json,
    rows: list[Row],
    method: Forecaster,
    *,
    method_digest: str,
    edits: Sequence[Json] = (),
    reverse: bool = False,
) -> Json:
    check_study(study)
    folds = _requests(study, rows)
    asked = folds[::-1] if reverse else folds
    answers, clock = _timed(method, asked)
    honest = answers[::-1] if reverse else answers
    cells = {"model": _cells(folds, rows, study, honest)}
    clocks = {"model": clock}
    given = {}
    for name in study["baselines"]:
        given[name], clocks[name] = _timed(BASELINES[name], folds)
        cells[name] = _cells(folds, rows, study, given[name])
    checked = audit(folds, rows, method, honest)
    edited = _edits(edits, folds, honest, rows, study)
    if edits:
        cells["edited"] = _cells(folds, rows, study, edited)
    primary = study["primary_baseline"]
    by_horizon = {}
    for horizon in study["horizons"]:
        part = {arm: [c for c in found if c["horizon"] == horizon] for arm, found in cells.items()}
        verdict = _paired(study, part["model"], part[primary])
        if checked["state"] != "invariant":
            verdict = {**verdict, "conclusion": "invalid", "why": f"future_{checked['state']}"}
        by_horizon[horizon] = {
            "arms": {arm: _arm(found) for arm, found in part.items()},
            "against_baseline": verdict,
        }
    result = {
        "schema": "gefi.model.forecast-result.v1",
        "study_digest": digest(study),
        "data_digest": digest(rows),
        "method_digest": method_digest,
        "forecasts_digest": digest(honest),
        "future": checked,
        "horizons": by_horizon,
        "edits": len(edits),
        "excluded_periods": study["exclusions"],
        "evidence_class": "synthetic_benchmark",
        "real_market_accuracy": "not_measured",
        "deployment": "denied",
        "qualified": False,
    }
    # Times and memory differ from run to run and stay outside the digest.
    ratio = _median(clock["microseconds"]) / max(1, _median(clocks[primary]["microseconds"]))
    return {
        **result,
        "result_digest": digest(result),
        "measured": {"arms": clocks, "model_time_over_baseline": f"{ratio:.1f}"},
    }


def _median(values: list[int]) -> int:
    return sorted(values)[len(values) // 2] if values else 0


def _edits(
    edits: Sequence[Json], folds: list[tuple[str, str, Request]], honest: list[Answer], rows: list[Row], study: Json
) -> list[Answer]:
    """What a person changed by hand, as an arm of its own. The model's own forecast stays as it was."""
    out = [dict(a) for a in honest]
    places = {(period, horizon): i for i, (period, horizon, _) in enumerate(folds)}
    done = set()
    for edit in edits:
        if set(edit) != {"period", "horizon", "value", "by", "reason", "recorded_at"} or not edit["reason"].strip():
            raise EvalError("edit_fields")
        key = (edit["period"], edit["horizon"])
        if key not in places or key in done:
            raise EvalError("edit_unknown_or_repeated", ":".join(key))
        done.add(key)
        outcome = _outcome(rows, edit["period"], study["target_vintage"])
        origin = folds[places[key]][2]["origin"]
        if edit["recorded_at"] < origin or (outcome and edit["recorded_at"] >= outcome["published_at"]):
            raise EvalError("edit_time", "an edit belongs between the origin and the publication of the outcome")
        out[places[key]] = {"estimate": edit["value"], "lower": None, "upper": None}
    return out

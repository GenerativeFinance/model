"""Walk forward through a registered study, compare with naive forecasts, and look for knowledge of the future.

Every fold is scored on the rows that were public at its origin. The same fold is then asked again with the future
handed over, changed or removed: an answer that moves has used it, and the study is invalid whatever its errors are.
A fold without a forecast or an outcome is counted by its reason and never left out in silence.
"""

from __future__ import annotations

import re
import time
import tracemalloc
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from fractions import Fraction
from math import ceil
from typing import Any

from ..canonical import EvalError, digest, frac
from ..stats import clopper_pearson_bps
from . import resampling
from .data import INDICATOR, TARGET, Row, as_of, check_rows, quarter, quarter_index, stamp, visible
from .methods import BASELINES, Answer, Forecaster, Request, text

Json = dict[str, Any]
SCHEMA = "gefi.model.forecast-study.v2"
"""Version 1 named no sampling policy. Its results drew blocks across gaps, so none of them counts as a receipt now."""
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
    periods, offsets = study["target_periods"], list(study["horizons"].values())
    if not periods or not all(isinstance(p, str) and re.fullmatch(r"20[4-9][0-9]Q[1-4]", p) for p in periods):
        raise EvalError("target_period_unreadable")
    if len(set(periods)) != len(periods):
        raise EvalError("target_period_duplicate")
    if periods != sorted(periods):
        raise EvalError("target_periods_unsorted")
    if not offsets or any(type(o) is not int for o in offsets) or len(set(offsets)) != len(offsets):
        raise EvalError("horizon_duplicate", "every horizon has a whole month of its own")
    if len(set(study["exclusions"])) != len(study["exclusions"]):
        raise EvalError("exclusion_unknown", "named twice")
    if type(study["training_quarters"]) is not int or study["training_quarters"] < 1:
        raise EvalError("training_quarters", "expected a positive integer")
    if not 0 < _number(study["interval_level"]) < 1:
        raise EvalError("interval_level")
    _number(study["smallest_useful_gain"])
    resampling.check(study["resampling"], horizons=len(offsets), periods=len(periods))
    if set(study["exclusions"]) - set(study["target_periods"]):
        raise EvalError("exclusion_unknown")


def _number(value: Any) -> Fraction:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,9})?", value):
        raise EvalError("study_number", "decimal text")
    return Fraction(value)


def _origin(period: str, offset: int) -> str:
    """The 15th of a month, counted from the first month of the target quarter."""
    return stamp(quarter_index(period) * 3 + offset, 15)


def _outcomes(rows: list[Row], vintage: str) -> dict[str, Row]:
    wanted = {"first": 1, "second": 2}[vintage]
    return {r["period"]: r for r in rows if r["series"] == TARGET and r["vintage"] == wanted}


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


_ESTIMATE = re.compile(r"-?[0-9]{1,30}(\.[0-9]{1,30})?")


def check_answers(answers: list[Answer], asked: int) -> list[Answer]:
    """One answer for each request: a number as decimal text with both ends of an interval or none, or a reason."""
    if not isinstance(answers, list):
        raise EvalError("answer_malformed", "expected a list of answers")
    if len(answers) != asked:
        raise EvalError("answers_missing_or_surplus", f"{len(answers)} for {asked}")
    for answer in answers:
        if isinstance(answer, dict) and set(answer) == {"unavailable"} and isinstance(answer["unavailable"], str):
            continue
        if not isinstance(answer, dict) or set(answer) != {"estimate", "lower", "upper"}:
            raise EvalError("answer_malformed", "fields")
        ends = [answer["lower"], answer["upper"]]
        numbers = [answer["estimate"], *(ends if ends != [None, None] else [])]
        if not all(isinstance(n, str) and _ESTIMATE.fullmatch(n) for n in numbers):
            raise EvalError("answer_malformed", "decimal text, and both ends of an interval or none")
        if ends != [None, None] and Fraction(ends[0]) > Fraction(ends[1]):
            raise EvalError("interval_reversed")
    return answers


def _ask(method: Forecaster, requests: Sequence[Request]) -> list[Answer]:
    # Rows and training periods have scalar fields. Give each request its own containers.
    inputs = [{**r, "rows": [dict(row) for row in r["rows"]], "training": list(r["training"])} for r in requests]
    return [dict(a) for a in check_answers(method(inputs), len(requests))]


def _range(study: Json) -> list[str]:
    first, last = (quarter_index(study["target_periods"][i]) for i in (0, -1))
    return [quarter(i) for i in range(first, last + 1)]


def left_out(study: Json) -> list[str]:
    """Quarters between the first and the last registered one that are not scored, with or without being named."""
    scored = set(study["target_periods"]) - set(study["exclusions"])
    return [q for q in _range(study) if q not in scored]


# ---------------------------------------------------------------- the future


def _increments(rows: list[Row]) -> dict[str, str]:
    values = {row["value"] for row in rows if row["value"] is not None}
    return {value: text(Fraction(value) + 1) for value in values}


def futures(rows: list[Row], origin: str, *, increased: dict[str, str] | None = None) -> list[tuple[str, list[Row]]]:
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
    challenges = [("handed_over", rows), ("high", changed("999")), ("low", changed("-999")), ("swapped", swapped)]
    # One series at a time, so that a use of one cannot be covered by the other. The step is too small to look odd.
    if increased is None:
        increased = _increments(rows)
    for series in (TARGET, INDICATOR):
        own = {i for i in later if rows[i]["series"] == series and rows[i]["value"] is not None}
        if own:
            challenges.append(
                (
                    f"{series}_one_more",
                    [{**r, "value": increased[r["value"]]} if i in own else r for i, r in enumerate(rows)],
                )
            )
    correction: dict[str, tuple[str, int]] = {}
    for r in rows:
        if r["published_at"] <= origin and (r["period"], r["vintage"]) >= correction.get(r["series"], ("", 0)):
            correction[r["series"]] = (r["period"], r["vintage"])
    last_publication = max(r["published_at"] for r in rows)
    if correction and last_publication != "9999-12-31T23:59:59Z":
        after = datetime.fromisoformat(last_publication) + timedelta(seconds=1)
        published = after.strftime("%Y-%m-%dT%H:%M:%SZ")
        late = [
            {
                "series": s,
                "period": p,
                "value": "999",
                "published_at": published,
                "vintage": 1 + max(r["vintage"] for r in rows if (r["series"], r["period"]) == (s, p)),
            }
            for s, (p, _) in correction.items()
        ]
        challenges.append(("late_correction", rows + late))
    return challenges


def audit(folds: list[tuple[str, str, Request]], rows: list[Row], method: Forecaster, honest: list[Answer]) -> Json:
    leaks: list[str] = []
    variants = leak_count = moved = 0
    increased = _increments(rows)
    nudged = {_row_key(row): _nudge(row) for row in rows}
    for (period, horizon, request), first in zip(folds, honest, strict=True):
        # A challenge batch contains one origin only. Bound its size independently of the number of folds.
        challenges = futures(rows, request["origin"], increased=increased)
        variants += len(challenges)
        # A method that ignores its data cannot leak. Changing what it may see has to move it somewhere.
        touched = {**request, "rows": [nudged[_row_key(row)] for row in request["rows"]]}
        *answers, changed = _ask(method, [*({**request, "rows": other} for _, other in challenges), touched])
        for (name, _), answer in zip(challenges, answers, strict=True):
            if answer != first:
                leak_count += 1
                if len(leaks) < 20:
                    leaks.append(f"{period}:{horizon}:{name}")
        moved += changed != first
    state = "leak" if leaks else ("invariant" if moved else "not_exercised")
    return {"state": state, "variants": variants, "leaks": leaks, "leak_count": leak_count, "reacts": moved}


def _row_key(row: Row) -> tuple[str, str, int]:
    return row["series"], row["period"], row["vintage"]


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


def _unscored(model: list[Json], naive: list[Json]) -> Json:
    """Why a registered quarter counts on neither side. The data can cause it, so nobody has to say a word about it."""
    known = ("target_already_public", "outcome_missing")
    found = [
        next((k for k in known if k in (m["missing"], n["missing"])), "unanswered")
        for m, n in zip(model, naive, strict=True)
        if m["error"] is None and n["error"] is None
    ]
    return dict(sorted(Counter(found).items()))


def _paired(study: Json, model: list[Json], naive: list[Json]) -> Json:
    """Difference of absolute errors, model minus baseline, on folds that both answered. Negative is better."""
    sides = Counter((m["error"] is not None, n["error"] is not None) for m, n in zip(model, naive, strict=True))
    excluded = len(study["exclusions"])
    folds = {
        "registered": len(model) + excluded,
        "excluded": excluded,
        "eligible": len(model),
        "both": sides[True, True],
        "model_only": sides[True, False],
        "baseline_only": sides[False, True],
        "neither": sides[False, False],
        "neither_because": _unscored(model, naive),
    }
    pairs = [
        (quarter_index(m["period"]), abs(m["error"]) - abs(n["error"]))
        for m, n in zip(model, naive, strict=True)
        if m["error"] is not None and n["error"] is not None
    ]
    mean = sum((d for _, d in pairs), Fraction(0)) / len(pairs) if pairs else None
    found, sampling = resampling.interval(pairs, study["resampling"], looks=len(study["horizons"]))
    out: Json = {
        "folds": folds,
        "mean_difference": None if mean is None else frac(mean),
        "interval": [frac(x) for x in found] if found else None,
        "sampling": sampling,
        "separate_groups": resampling.separate(pairs, study["resampling"], looks=len(study["horizons"])),
    }
    if found is None:
        return {**out, "conclusion": "inconclusive", "why": sampling["why"]}
    low, high = (Fraction(x) for x in out["separate_groups"]["interval"])
    if found[0] > 0 and low > 0:  # Silence on some folds does not lift this one.
        return {**out, "conclusion": "worse", "why": None}
    if folds["baseline_only"]:
        return {**out, "conclusion": "inconclusive", "why": "the_model_is_silent_where_the_baseline_answers"}
    if folds["model_only"]:
        return {**out, "conclusion": "inconclusive", "why": "the_baseline_is_silent_where_the_model_answers"}
    if folds["neither"]:
        return {**out, "conclusion": "inconclusive", "why": "registered_quarters_are_scored_on_neither_side"}
    if found[1] < -Fraction(study["smallest_useful_gain"]):
        if high >= -Fraction(study["smallest_useful_gain"]):
            return {**out, "conclusion": "inconclusive", "why": "the_gain_is_not_shown_by_separate_groups"}
        return {**out, "conclusion": "better_on_this_synthetic_sample", "why": None}
    return {**out, "conclusion": "inconclusive", "why": "no_useful_difference_shown"}


def _with_left_out(verdict: Json, whole: Json, cells: dict[str, list[Json]]) -> Json:
    """The same comparison on every quarter of the range. It can take a gain away and never give one."""
    full = _paired(whole, cells["model"], cells[whole["primary_baseline"]])
    out = {**verdict, "with_what_was_left_out": {k: full[k] for k in ("folds", "mean_difference", "conclusion", "why")}}
    if verdict["conclusion"].startswith("better") and not full["conclusion"].startswith("better"):
        return {**out, "conclusion": "inconclusive", "why": "the_gain_depends_on_what_was_left_out"}
    return out


def _cells(folds: list[tuple[str, str, Request]], outcomes: dict[str, Row], answers: list[Answer]) -> list[Json]:
    out = []
    for (period, horizon, request), answer in zip(folds, answers, strict=True):
        cell: Json = {"period": period, "horizon": horizon, "error": None, "covered": None, "missing": None}
        cell |= {"actual": None, "lower": None, "upper": None}
        out.append(cell)
        outcome = outcomes.get(period)
        try:
            known = as_of(request["rows"], request["origin"])
        except EvalError as error:
            cell["missing"] = error.code
            continue
        if (TARGET, period) in known:
            cell["missing"] = "target_already_public"
        elif outcome is None or outcome["value"] is None:
            cell["missing"] = "outcome_missing"
        elif "unavailable" in answer:
            cell["missing"] = answer["unavailable"]
        else:
            actual = Fraction(outcome["value"])
            cell["error"], cell["actual"] = Fraction(answer["estimate"]) - actual, actual
            if answer["lower"] is not None:
                low, high = Fraction(answer["lower"]), Fraction(answer["upper"])
                cell["covered"], cell["lower"], cell["upper"] = low <= actual <= high, low, high
    return out


def trace(study: Json, rows: list[Row], method: Forecaster) -> dict[str, list[Json]]:
    """Every planned fold of every arm, for diagnostics. A leak is looked for in `run`, not here."""
    check_study(study)
    check_rows(rows)
    folds = _requests(study, rows)
    outcomes = _outcomes(rows, study["target_vintage"])
    arms = {"model": method, **{name: BASELINES[name] for name in study["baselines"]}}
    return {name: _cells(folds, outcomes, _in_order(arm, folds)) for name, arm in arms.items()}


def _by_time(folds: list[tuple[str, str, Request]]) -> list[int]:
    """The oldest origin first. A method that remembers what it was shown then only ever remembers the past."""
    return sorted(range(len(folds)), key=lambda i: (folds[i][2]["origin"], i))


def _in_order(method: Forecaster, folds: list[tuple[str, str, Request]]) -> list[Answer]:
    order = _by_time(folds)
    out = dict(zip(order, _ask(method, [folds[i][2] for i in order]), strict=True))
    return [out[i] for i in range(len(folds))]


def _timed(method: Forecaster, folds: list[tuple[str, str, Request]]) -> tuple[list[Answer], Json]:
    """Memory is that of this process. A forecaster in a process of its own uses more than is seen here."""
    answers, times, peaks = [], [], []
    for _, _, request in folds:
        began = time.perf_counter()
        answers += _ask(method, [request])
        times.append(round((time.perf_counter() - began) * 1_000_000))
    for _, _, request in folds[-3:]:  # tracing slows the code down, so it never runs together with the clock
        tracemalloc.start()
        try:
            _ask(method, [request])
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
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
    return measure(study, rows, method, method_digest=method_digest, edits=edits, reverse=reverse)[0]


def measure(
    study: Json,
    rows: list[Row],
    method: Forecaster,
    *,
    method_digest: str,
    edits: Sequence[Json] = (),
    reverse: bool = False,
) -> tuple[Json, dict[str, list[Json]]]:
    """The result, and every planned fold of every arm behind it."""
    check_study(study)
    check_rows(rows)
    outcomes = _outcomes(rows, study["target_vintage"])
    whole = {**study, "target_periods": _range(study), "exclusions": []}
    every = _requests(whole, rows)
    order = _by_time(every)[:: -1 if reverse else 1]
    answers, clock = _timed(method, [every[i] for i in order])
    placed = dict(zip(order, answers, strict=True))
    unscored = set(left_out(study))
    kept = [i for i, (period, _, _) in enumerate(every) if period not in unscored]
    folds, honest = [every[i] for i in kept], [placed[i] for i in kept]
    cells = {"model": _cells(folds, outcomes, honest)}
    primary = study["primary_baseline"]
    # Quarters that were left out are scored as well. They count for nothing, except against a gain that needs them out.
    aside = {}
    if unscored:
        aside["model"] = _cells(every, outcomes, [placed[i] for i in range(len(every))])
        aside[primary] = _cells(every, outcomes, _in_order(BASELINES[primary], every))
    clocks = {"model": clock}
    given = {}
    for name in study["baselines"]:
        order = _by_time(folds)
        found, clocks[name] = _timed(BASELINES[name], [folds[i] for i in order])
        again = dict(zip(order, found, strict=True))
        given[name] = [again[i] for i in range(len(folds))]
        cells[name] = _cells(folds, outcomes, given[name])
    checked = audit(every, rows, method, [placed[i] for i in range(len(every))])
    edited = _edits(edits, folds, honest, outcomes)
    if edits:
        cells["edited"] = _cells(folds, outcomes, edited)
    by_horizon = {}
    for horizon in study["horizons"]:
        part = {arm: [c for c in found if c["horizon"] == horizon] for arm, found in cells.items()}
        verdict = _paired(study, part["model"], part[primary])
        if aside:
            verdict = _with_left_out(
                verdict, whole, {a: [c for c in f if c["horizon"] == horizon] for a, f in aside.items()}
            )
        if checked["state"] != "invariant":
            verdict = {**verdict, "conclusion": "invalid", "why": f"future_{checked['state']}"}
        by_horizon[horizon] = {
            "arms": {arm: _arm(found) for arm, found in part.items()},
            "against_baseline": verdict,
        }
    result = {
        "schema": "gefi.model.forecast-result.v4",
        "study_digest": digest(study),
        "data_digest": digest(rows),
        "method_digest": method_digest,
        "forecasts_digest": digest(honest),
        "future": checked,
        "horizons": by_horizon,
        "edits": len(edits),
        "excluded_periods": study["exclusions"],
        "left_out_without_a_word": sorted(unscored - set(study["exclusions"])),
        # Nothing here shows when the study was written down. A digest that was published before the run would.
        "registered_before_the_run": "not_shown",
        "evidence_class": "synthetic_benchmark",
        "real_market_accuracy": "not_measured",
        "deployment": "denied",
        "qualified": False,
    }
    # Times and memory differ from run to run and stay outside the digest.
    ratio = _median(clock["microseconds"]) / max(1, _median(clocks[primary]["microseconds"]))
    measured = {"arms": clocks, "model_time_over_baseline": f"{ratio:.1f}"}
    return {**result, "result_digest": digest(result), "measured": measured}, cells


def _median(values: list[int]) -> int:
    return sorted(values)[len(values) // 2] if values else 0


def _edits(
    edits: Sequence[Json], folds: list[tuple[str, str, Request]], honest: list[Answer], outcomes: dict[str, Row]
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
        outcome = outcomes.get(edit["period"])
        origin = folds[places[key]][2]["origin"]
        if edit["recorded_at"] < origin or (outcome and edit["recorded_at"] >= outcome["published_at"]):
            raise EvalError("edit_time", "an edit belongs between the origin and the publication of the outcome")
        out[places[key]] = {"estimate": edit["value"], "lower": None, "upper": None}
    return out

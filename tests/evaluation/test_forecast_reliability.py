"""What may not turn into a gain: left-out quarters, late data that sorts early, silent intervals, small samples."""

from __future__ import annotations

import random
from fractions import Fraction
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.forecast import (
    calibration,
    data,
    diagnostics,
    harness,
    methods,
    resampling,
    scenarios,
    stress,
)

STUDY = scenarios.book()["studies"][0]
ROWS = data.generate("linked", 7, 40)
WIN, NONE = "better_on_this_synthetic_sample", "inconclusive"
Json = dict[str, Any]


def outcome(study: Json = STUDY, rows: list[Json] = ROWS, method: methods.Forecaster = methods.bridge) -> Json:
    found: Json = harness.run(study, rows, method, method_digest="0" * 64)["horizons"]["nowcast-m3"]["against_baseline"]
    return found


def wrong_in(periods: set[str]) -> methods.Forecaster:
    def method(requests: list[Json]) -> list[Json]:
        out = []
        for request, answer in zip(requests, methods.bridge(requests), strict=True):
            if request["target_period"] in periods and "estimate" in answer:
                far = methods.text(Fraction(answer["estimate"]) + 60)
                answer = {"estimate": far, "lower": None, "upper": None}
            out.append(answer)
        return out

    return method


def refused(code: str, **given: Any) -> None:
    with pytest.raises(EvalError) as error:
        outcome(**given)
    assert error.value.code == code


# ---------------------------------------------------------------- what was left out


def test_a_gain_that_needs_quarters_left_out_is_none() -> None:
    hard = {"2045Q1", "2045Q2"}
    method = wrong_in(hard)
    assert outcome(method=method)["conclusion"] == NONE
    named = {**STUDY, "exclusions": sorted(hard)}
    silent = {**STUDY, "target_periods": [p for p in STUDY["target_periods"] if p not in hard]}
    for study in (named, silent):
        found = outcome(study, method=method)
        assert (found["conclusion"], found["why"]) == (NONE, "the_gain_depends_on_what_was_left_out")
        # Without the two quarters the gain is there, and an honest method keeps it.
        assert outcome(study)["conclusion"] == WIN
        assert outcome(study)["with_what_was_left_out"]["conclusion"] == WIN
    result = harness.run(silent, ROWS, method, method_digest="0" * 64)
    assert result["left_out_without_a_word"] == sorted(hard)
    assert harness.run(named, ROWS, method, method_digest="0" * 64)["left_out_without_a_word"] == []
    assert result["registered_before_the_run"] == "not_shown"


HARD = {"2045Q1", "2045Q2"}


def first_outcome(row: Json) -> bool:
    return row["series"] == data.TARGET and row["period"] in HARD and row["vintage"] == 1


def without(how: str) -> list[Json]:
    """The outcomes of the two hard quarters disappear from the data. The study says nothing about it."""
    if how == "absent":
        return [r for r in ROWS if not first_outcome(r)]
    change = {"value": None} if how == "null" else {"published_at": "2045-01-01T00:00:00Z"}
    return [{**r, **change} if first_outcome(r) else r for r in ROWS]


@pytest.mark.parametrize(
    ("how", "because"),
    [("null", "outcome_missing"), ("absent", "outcome_missing"), ("early", "target_already_public")],
)
@pytest.mark.parametrize("named", [False, True])
def test_quarters_cannot_be_dropped_through_the_data(how: str, because: str, named: bool) -> None:
    study = {**STUDY, "exclusions": sorted(HARD)} if named else STUDY
    found = outcome(study, without(how), wrong_in(HARD))
    folds = found["with_what_was_left_out"]["folds"] if named else found["folds"]
    assert (folds["neither"], folds["neither_because"]) == (2, {because: 2})
    why = "the_gain_depends_on_what_was_left_out" if named else "registered_quarters_are_scored_on_neither_side"
    assert (found["conclusion"], found["why"]) == (NONE, why)
    # Nobody can see what the missing outcomes would have shown, so an honest method gets no gain either.
    assert outcome(study, without(how))["conclusion"] == NONE


def test_a_worse_method_stays_worse_when_outcomes_are_missing() -> None:
    every = wrong_in(set(STUDY["target_periods"]))
    assert outcome(rows=without("null"), method=every)["conclusion"] == "worse"


def test_nothing_left_out_adds_nothing() -> None:
    assert harness.left_out(STUDY) == []
    assert "with_what_was_left_out" not in outcome()


# ---------------------------------------------------------------- data


def test_a_time_in_another_spelling_is_refused() -> None:
    for spelling in (
        "20450420",
        "2045-04-20",
        "2045-04-20T00:00:00+14:00",
        "2045-04-20 00:00:00Z",
        "2045-02-30T00:00:00Z",
    ):
        refused("row_time_unreadable", rows=[{**ROWS[0], "published_at": spelling}, *ROWS[1:]])


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"value": "NaN"}, "row_value_unreadable"),
        ({"value": "1e400"}, "row_value_unreadable"),
        ({"value": "1/3"}, "row_value_unreadable"),
        ({"value": 5}, "row_value_unreadable"),
        ({"vintage": 0}, "row_vintage"),
        ({"vintage": True}, "row_vintage"),
        ({"period": "2040-13"}, "row_period_unreadable"),
        ({"series": "other"}, "row_fields"),
        ({"note": "x"}, "row_fields"),
    ],
)
def test_a_row_that_cannot_be_read_is_refused(change: Json, code: str) -> None:
    refused(code, rows=[{**ROWS[0], **change}, *ROWS[1:]])


def test_two_targets_of_one_vintage_are_refused() -> None:
    """The first of them used to be the outcome, so the order of a file decided a score."""
    first = next(r for r in ROWS if r["series"] == data.TARGET and r["period"] == "2045Q1")
    refused("row_duplicate", rows=[*ROWS, {**first, "value": "0"}])
    late = [{**r, "published_at": "2039-01-01T00:00:00Z"} if r is first or r["vintage"] == 2 else r for r in ROWS]
    refused("row_vintage_order", rows=late)


# ---------------------------------------------------------------- answers


@pytest.mark.parametrize(
    "answer",
    [
        {"estimate": "nan", "lower": None, "upper": None},
        {"estimate": "1", "lower": "0", "upper": None},
        {"estimate": "1", "lower": None, "upper": "2"},
        {"estimate": None, "lower": None, "upper": None},
        {"estimate": 1.0, "lower": None, "upper": None},
        {"estimate": "1"},
        {"unavailable": None},
        {},
        "1",
    ],
)
def test_an_answer_without_a_number_or_a_reason_is_refused(answer: Any) -> None:
    refused("answer_malformed", method=lambda requests: [answer] * len(requests))


def test_too_few_answers_are_refused() -> None:
    refused("answers_missing_or_surplus", method=lambda requests: [])


def test_a_method_that_remembers_only_ever_remembers_the_past() -> None:
    seen: list[str] = []

    def method(requests: list[Json]) -> list[Json]:
        seen.extend(r["origin"] for r in requests)
        return methods.bridge(requests)

    harness.trace(STUDY, ROWS, method)
    assert seen == sorted(seen)
    assert len(seen) == len(STUDY["target_periods"]) * len(STUDY["horizons"])
    seen.clear()
    harness.run(STUDY, ROWS, method, method_digest="0" * 64)
    honest = len(STUDY["target_periods"]) * len(STUDY["horizons"])
    assert seen[:honest] == sorted(seen[:honest])


def test_a_diagnosis_does_not_ask_again_after_the_future_was_shown() -> None:
    """This method is honest until it has seen the end of the sample, which only the search for leaks shows."""
    last = max(r["published_at"] for r in ROWS)
    outcomes = {r["period"]: r["value"] for r in ROWS if r["series"] == data.TARGET and r["vintage"] == 1}
    knows: list[bool] = []

    def method(requests: list[Json]) -> list[Json]:
        if knows:
            return [{"estimate": outcomes[r["target_period"]], "lower": None, "upper": None} for r in requests]
        answers = methods.bridge(requests)
        if any(row["published_at"] >= last for r in requests for row in r["rows"]):
            knows.append(True)
        return answers

    found = diagnostics.diagnose(STUDY, ROWS, method, method_digest="0" * 64)
    assert knows
    honest = diagnostics.diagnose(STUDY, ROWS, methods.bridge, method_digest="0" * 64)
    assert found["tracking"] == honest["tracking"]


def test_a_use_of_one_series_alone_is_a_leak() -> None:
    def names(rows: list[Json], origin: str) -> set[str]:
        return {name for name, _ in harness.futures(rows, origin)}

    assert {"target_one_more", "indicator_one_more"} <= names(ROWS, "2045-05-15T00:00:00Z")
    only = [r for r in ROWS if r["series"] == data.TARGET]
    assert "indicator_one_more" not in names(only, "2045-05-15T00:00:00Z")
    # Every changed row differs by one, and nothing that was public has moved.
    changed = dict(harness.futures(ROWS, "2045-05-15T00:00:00Z"))["target_one_more"]
    moved = [(a, b) for a, b in zip(ROWS, changed, strict=True) if a != b]
    assert moved
    assert all(a["published_at"] > "2045-05-15" and Fraction(b["value"]) - Fraction(a["value"]) == 1 for a, b in moved)


# ---------------------------------------------------------------- intervals


def cell(low: int | None, actual: int) -> Json:
    if low is None:
        return {"lower": None, "upper": None, "actual": Fraction(actual), "covered": None, "error": Fraction(0)}
    ends = {"lower": Fraction(low), "upper": Fraction(low + 10)}
    return {**ends, "actual": Fraction(actual), "covered": low <= actual <= low + 10, "error": Fraction(0)}


def test_intervals_for_the_easy_cases_only_are_counted_and_cost_the_gain() -> None:
    part = diagnostics.coverage([cell(0, 5)] * 9 + [cell(None, 50)] * 3, Fraction("0.8"))
    assert (part["covered"], part["with_interval"], part["without_interval"]) == (9, 9, 3)
    whole = diagnostics.coverage([cell(0, 5)] * 9, Fraction("0.8"))
    assert whole["without_interval"] == 0

    def picky(requests: list[Json]) -> list[Json]:
        out = methods.bridge(requests)
        return [
            {**a, "lower": None, "upper": None} if r["target_period"] == "2047Q1" and "estimate" in a else a
            for r, a in zip(requests, out, strict=True)
        ]

    found = diagnostics.diagnose(STUDY, ROWS, picky, method_digest="0" * 64)["horizons"]["nowcast-m3"]
    assert "intervals_for_some_forecasts_only" in found["doubts"]
    assert found["conclusion"] == NONE


def test_misses_on_one_side_by_hand() -> None:
    """Six misses on one side and none on the other: 2 / 2^6 = 1/32 < 1/20. Five: 2 / 2^5 = 1/16 is not enough."""
    inside = [cell(0, 5)] * 24
    assert diagnostics.coverage(inside + [cell(0, 11)] * 6, Fraction("0.8"))["one_sided"] is True
    assert diagnostics.coverage(inside + [cell(0, -1)] * 6, Fraction("0.8"))["missed"] == {"below": 6, "above": 0}
    assert diagnostics.coverage(inside + [cell(0, 11)] * 5, Fraction("0.8"))["one_sided"] is False
    study = {"state": "computed", "longer_than_the_block": [], "interval": ["-9", "-9"]}
    many = diagnostics.coverage(inside + [cell(0, 11)] * 6, Fraction("0.8"))
    assert diagnostics._doubts(WIN, study, many, [], [], Fraction(0)) == ["intervals_missed_on_one_side"]
    both = inside + [cell(0, 11)] * 3 + [cell(0, -1)] * 3
    assert diagnostics.coverage(both, Fraction("0.8"))["one_sided"] is False


# ---------------------------------------------------------------- small samples


def test_the_t_quantiles_of_the_printed_tables() -> None:
    """Two-sided 5% from any statistics table, and 0.5% for three horizons with 5 degrees: 1/40/3 is 0.8333%."""
    table = {1: "12.706", 2: "4.303", 3: "3.182", 4: "2.776", 5: "2.571", 9: "2.262", 10: "2.228", 30: "2.042"}
    for freedom, value in table.items():
        assert round(resampling.student_t(Fraction(1, 40), freedom), 3) == Fraction(value)
    assert round(resampling.student_t(Fraction(1, 200), 5), 3) == Fraction("4.032")
    for tail, freedom in ((Fraction(0), 3), (Fraction(1, 2), 3), (Fraction(1, 40), 0)):
        with pytest.raises(ValueError, match="tail or freedom"):
            resampling.student_t(tail, freedom)


def test_separate_groups_by_hand() -> None:
    """Runs of 5 and 4 with blocks of 2: groups 1-2, 3-5 and 1-2, 3-4. Means 1, 3, 5, 7: centre 4, variance 20/3.

    The margin is t(3) times the root of 20/12, which is 3.182447 * 1.290994448736 = 4.108521.
    """
    values = [1, 1, 3, 3, 3, 5, 5, 7, 7]
    pairs = [(q, Fraction(v)) for q, v in zip([0, 1, 2, 3, 4, 6, 7, 8, 9], values, strict=True)]
    rule = {"block_quarters": 2}
    found = resampling.separate(pairs, rule, looks=1)
    assert found["groups"] == 4
    low, high = (Fraction(x) for x in found["interval"])
    assert (low + high) / 2 == 4
    assert abs((high - low) / 2 - Fraction("4.108521")) < Fraction(1, 10**5)
    assert resampling.separate(pairs[:5], rule, looks=1)["interval"] is None


def test_equal_methods_win_less_often_than_before() -> None:
    """Eight quarters, independent errors, equal methods. The blocks alone find a winner about four times too often."""
    quiet = {"quarters": 8, "dependence_tenths": 0, "block_quarters": 2, "advantage_tenths": 0}
    # Equally good means the same mean. The mirror image of every draw is as likely as the draw, so it is zero.
    rng = random.Random(1)  # noqa: S311 - reproducible cases
    dependent = {**quiet, "dependence_tenths": 6}
    draws = [Fraction(d) for _ in range(2000) for _, d in calibration.losses(dependent, rng)]
    assert abs(sum(draws, Fraction(0)) / len(draws)) < 700  # thousandths; rounding down gave -980
    found = calibration.measure(quiet, repeats=400, seed=1)
    assert found["blocks_alone"]["more_than_promised"] is True
    assert found["both_as_used"]["more_than_promised"] is False
    assert found == calibration.measure(quiet, repeats=400, seed=1)
    # A real advantage of one standard deviation is still seen most of the time.
    real = {"quarters": 24, "dependence_tenths": 0, "block_quarters": 4, "advantage_tenths": 10}
    assert calibration.measure(real, repeats=100, seed=1)["both_as_used"]["wins"] > 80


def paired(model: list[int], horizons: int = 1) -> Json:
    names = [data.quarter(q) for q in range(16, 24)]
    rule = {"unit": "target_period", "policy": resampling.CALENDAR, "seed": 3, "resamples": 200, "block_quarters": 2}
    study = {
        "resampling": rule,
        "horizons": {str(i): i for i in range(horizons)},
        "exclusions": [],
        "smallest_useful_gain": "0.02",
    }
    own = [{"period": p, "error": Fraction(e)} for p, e in zip(names, model, strict=True)]
    found: Json = harness._paired(study, own, [{"period": p, "error": Fraction(3)} for p in names])
    return found


def test_a_claim_needs_the_separate_groups_as_well() -> None:
    """One odd stretch at the end: drawn blocks see a difference, and four separate groups do not agree on one."""
    found = paired([2, 3, 2, 3, 2, 3, 0, 0])
    assert Fraction(found["interval"][1]) < 0
    assert (found["conclusion"], found["why"]) == (NONE, "the_gain_is_not_shown_by_separate_groups")
    found = paired([4, 3, 4, 3, 4, 3, 6, 6])
    assert Fraction(found["interval"][0]) > 0
    assert found["conclusion"] == NONE
    assert paired([4, 5, 4, 5, 4, 5, 4, 5])["conclusion"] == "worse"


def test_several_horizons_widen_the_groups_as_well() -> None:
    """Three degrees of freedom: 1/40 gives 3.182 and 1/120 gives 4.857, as in the tables for Bonferroni t."""
    one, three = (Fraction(paired([1, 2, 1, 2, 1, 2, 1, 2], n)["separate_groups"]["critical"]) for n in (1, 3))
    assert (round(one, 3), round(three, 3)) == (Fraction("3.182"), Fraction("4.857"))


def test_too_few_repeats_say_nothing() -> None:
    with pytest.raises(EvalError, match="calibration_repeats"):
        calibration.report(repeats=99)


def test_a_panel_repeats_and_finds_nothing_where_there_is_nothing() -> None:
    found = calibration.panel(STUDY, seeds=(7,))
    assert found["against"] == "last_value"
    assert {r["method"] for r in found["rows"]} == {"drift", "same_quarter_last_year", "training_mean"}
    flat = [r["conclusions"] for r in found["rows"] if r["kind"] == "zero"]
    assert all(c == {NONE: 1} for r in flat for c in r.values())
    assert found["qualified"] is False


# ---------------------------------------------------------------- stress


def test_break_even_by_hand() -> None:
    """Cash 1000, receipts 500 a month, obligations 600, 400, 700, reserve 200. The closings are 900, 1000 and 800.

    Only the last month can fall below 200: three equal bills must lose more than 600, so each falls to 299 or less.
    A bill of 299.5 rounds to the even 300, so the cut is the first one past 200.5 of 500: 401001 millionths.
    """
    spec = scenarios.book()["scenario_spec"]
    assert stress.break_even(spec, late=0, delay=1) == {"late": 0, "delay": 1, "status": "found", "cutPpm": 401_001}
    poor = {**spec, "openingCashMinor": "0"}
    assert stress.break_even(poor, late=0, delay=1)["status"] == "lost_without_a_cut"
    rich = {**spec, "openingCashMinor": "100000"}
    assert stress.break_even(rich, late=0, delay=1)["status"] == "never_lost"


def test_every_shock_is_reconciled_and_repeats() -> None:
    found = stress.run()
    assert (found["state"], found["problems"]) == ("passed", [])
    assert found == stress.run()
    assert len(found["rows"]) == 40
    base = found["rows"][0]
    assert (base["closing"], base["changeAtEndMinor"]) == (["900", "1000", "800"], "0")


def test_a_shock_that_helps_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    real = scenarios.reference

    def odd(spec: Json) -> Json:
        out = real(spec)
        shock = spec["scenarios"][0]["values"]
        if shock["revenue_change"][0] == -500_000 and shock["late_share"][0] == 0:
            path = out["paths"]["shock"]
            path["closing"] = [str(int(x) + 1000) for x in path["closing"]]
        return out

    monkeypatch.setattr(stress, "reference", odd)
    found = stress.run()
    assert found["state"] == "failed"
    assert any(p.startswith("a_harder_shock_helps") for p in found["problems"])

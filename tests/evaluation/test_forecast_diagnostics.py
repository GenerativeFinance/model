"""Diagnostics can take a gain away and never give one. All data is synthetic."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.forecast import data, harness, methods, scenarios
from gefi_model.evaluation.forecast import diagnostics as d

STUDY = {**scenarios.book()["studies"][0], "baselines": sorted(methods.BASELINES)}
MARKS = [{"name": "before", "from": "2044Q1"}, {"name": "after", "from": "2047Q3"}]


def rows(kind: str = "linked", seed: int = 7) -> list[data.Row]:
    return data.generate(kind, seed, 40)


def diagnosed(kind: str = "linked", *, regimes: Any = (), seed: int = 7, **changes: Any) -> dict[str, Any]:
    study = {**STUDY, **changes}
    return d.diagnose(study, rows(kind, seed), methods.bridge, method_digest="0" * 64, regimes=regimes)


# ---------------------------------------------------------------- windows and baselines


def asked(window: str | None, **changes: Any) -> dict[str, list[str]]:
    study = {**STUDY, **({"window": window} if window else {}), **changes}
    return {period: request["training"] for period, _, request in harness._requests(study, rows())}


def test_a_rolling_window_moves_and_an_expanding_one_grows() -> None:
    rolling, growing = asked("rolling"), asked("expanding")
    assert rolling == asked(None)
    assert (rolling["2044Q1"][0], rolling["2049Q4"][0]) == ("2041Q1", "2046Q4")
    assert {len(v) for v in rolling.values()} == {12}
    assert {v[0] for v in growing.values()} == {"2040Q1"}
    assert (len(growing["2044Q1"]), len(growing["2049Q4"])) == (16, 39)
    for found in (rolling, growing):
        assert all(max(training) < period for period, training in found.items())


@pytest.mark.parametrize(
    ("change", "code"),
    [({"window": "whole_sample"}, "window_unknown"), ({"training_quarters": 17}, "window_too_short")],
)
def test_a_window_that_cannot_be_filled_is_refused(change: dict[str, Any], code: str) -> None:
    study = {**STUDY, "window": "expanding", **change}
    with pytest.raises(EvalError, match=code):
        harness.run(study, rows(), methods.bridge, method_digest="0" * 64)


def test_baselines_by_hand() -> None:
    sample = [
        data._row(data.TARGET, data.quarter(q), str(v), data.stamp(q * 3 + 3, 20), 1) for q, v in enumerate((1, 3, 8))
    ]
    training = ["2040Q1", "2040Q2", "2040Q3"]
    request = {"rows": sample, "origin": data.stamp(12, 15), "target_period": "2041Q1", "training": training}
    # Two quarters from 1 to 8 are 3.5 a quarter, and the target is two quarters ahead. The mean of 1, 3 and 8 is 4.
    assert methods.drift([request]) == [{"estimate": "15", "lower": None, "upper": None}]
    assert methods.training_mean([request]) == [{"estimate": "4", "lower": None, "upper": None}]
    early = {**request, "origin": data.stamp(3, 25), "target_period": "2040Q2"}
    assert methods.drift([early]) == [{"unavailable": "no_earlier_target"}]
    assert methods.training_mean([early])[0]["estimate"] == "1"


# ---------------------------------------------------------------- the statistics by hand


def test_dependence_by_hand() -> None:
    """1 to 8 around 4.5: the squares add up to 42, and neighbours to 26.25. So lag 1 has 26.25 / 42 = 0.625."""
    line = [(t, Fraction(t)) for t in range(1, 9)]
    assert d.autocovariance(line, 0) == Fraction(42, 8)
    assert d.autocovariance(line, 1) == Fraction("26.25") / 8
    found = d.dependence(line, block=2)
    assert (found["autocorrelation"]["1"], found["mean"]) == ("0.625", "9/2")
    # A straight line is dependent, so its interval is wider than the one for independent values.
    assert Fraction(found["variance_factor"]) > 1
    assert Fraction(found["effective_n"]) < 8


def test_a_missing_quarter_does_not_make_neighbours_of_others() -> None:
    gap = [(0, Fraction(1)), (2, Fraction(-1)), (4, Fraction(1)), (6, Fraction(-1))]
    assert d.autocovariance(gap, 1) == 0
    assert d.autocovariance(gap, 2) == Fraction(-3, 4)


def test_alternating_errors_earn_no_extra_certainty() -> None:
    swing = [(t, Fraction((-1) ** t)) for t in range(12)]
    assert d.dependence(swing, block=4)["variance_factor"] == "1"


def test_too_little_or_flat_data_gives_no_interval() -> None:
    assert d.dependence([(t, Fraction(t)) for t in range(7)], block=2)["why"] == "fewer_than_eight_values"
    assert d.dependence([(t, Fraction(3)) for t in range(9)], block=2)["why"] == "no_variation"


def test_distance_by_hand() -> None:
    """At 2 the left side has all of its values and the right side one of three."""
    found = d.distance([Fraction(1), Fraction(2)], [Fraction(2), Fraction(5), Fraction(9)])
    assert found is not None
    assert (found["largest_gap"], found["left_is_smaller_everywhere"]) == ("2/3", True)
    same = d.distance([Fraction(1)], [Fraction(1)])
    assert same is not None
    assert (same["largest_gap"], same["left_is_smaller_everywhere"]) == ("0", False)
    assert d.distance([], [Fraction(1)]) is None


def cell(low: int, high: int, actual: int) -> dict[str, Any]:
    values = {"lower": Fraction(low), "upper": Fraction(high), "actual": Fraction(actual)}
    return {**values, "covered": low <= actual <= high, "error": Fraction(0)}


def test_coverage_by_hand() -> None:
    """At 80% a miss by one costs 2 / 0.2 = 10. Widths 2 and 2, one miss by one: (2 + 12) / 2 = 7."""
    few = d.coverage([cell(0, 2, 1), cell(0, 2, 3)], Fraction("0.8"))
    assert (few["mean_interval_score"], few["state"]) == ("7", "unavailable")
    level = Fraction("0.8")
    assert d.coverage([cell(0, 2, 1)] * 4 + [cell(0, 2, 3)] * 6, level)["state"] == "too_narrow"
    assert d.coverage([cell(0, 2, 1)] * 8 + [cell(0, 2, 3)] * 2, level)["state"] == "not_rejected"
    assert d.coverage([cell(0, 2, 1)] * 40, level)["state"] == "too_wide"


# ---------------------------------------------------------------- whole studies


def test_a_real_link_survives_and_a_diagnosis_repeats() -> None:
    found = diagnosed(regimes=MARKS)
    assert found["horizons"]["nowcast-m3"]["conclusion"] == "better_on_this_synthetic_sample"
    assert found["horizons"]["nowcast-m3"]["doubts"] == []
    assert found["digest"] == diagnosed(regimes=MARKS)["digest"]
    assert (found["qualified"], found["real_market_accuracy"]) == (False, "not_measured")
    assert found["tracking"]["earliest_first"] == ["nowcast-m2", "nowcast-m3"]
    assert found["tracking"]["without_any_forecast"] == ["ahead-m1"]
    assert found["tracking"]["later_is_never_worse"] is True


def test_a_gain_that_ends_with_the_regime_is_named() -> None:
    found = diagnosed("break", regimes=MARKS)["horizons"]["nowcast-m3"]
    assert "no_gain_in_regime:after" in found["doubts"]
    before, after = found["regimes"]
    assert Fraction(before["mean_loss_difference"]) < 0 < Fraction(after["mean_loss_difference"])


def test_intervals_from_a_calm_time_are_too_narrow_later() -> None:
    found = diagnosed("noisier", regimes=MARKS)["horizons"]["nowcast-m2"]
    assert "intervals_too_narrow_in_regime:after" in found["doubts"]


@methods.each
def overconfident(request: methods.Request) -> methods.Answer:
    """The same estimates as the bridge, with intervals that hold almost nothing."""
    found = methods.bridge([request])[0]
    if "unavailable" in found:
        return found
    return {**found, "lower": found["estimate"], "upper": found["estimate"]}


def test_a_doubt_takes_the_gain_away() -> None:
    result = d.diagnose(STUDY, rows(), overconfident, method_digest="0" * 64)
    found = result["horizons"]["nowcast-m3"]
    assert found["first_conclusion"] == "better_on_this_synthetic_sample"
    assert (found["conclusion"], found["doubts"]) == ("inconclusive", ["intervals_too_narrow"])


@pytest.mark.parametrize(
    ("marks", "code"),
    [
        ([{"name": "late", "from": "2045Q1"}], "regime_order"),
        (MARKS[::-1], "regime_order"),
        ([*MARKS, {"name": "after", "from": "2048Q1"}], "regime_fields"),
        ([{"name": "a"}], "regime_fields"),
    ],
)
def test_regimes_are_declared_properly(marks: Any, code: str) -> None:
    with pytest.raises(EvalError, match=code):
        diagnosed(regimes=marks)


def _wins(seed: int) -> tuple[int, int]:
    found = diagnosed("unrelated", seed=seed, primary_baseline="training_mean")["horizons"].values()
    first, last = (sum(h[k].startswith("better") for h in found) for k in ("first_conclusion", "conclusion"))
    return first, last


def test_noise_does_not_win_against_the_mean() -> None:
    """Forty samples in which nothing can be forecast. A useful tool finds almost no gain in them."""
    with ProcessPoolExecutor(4) as pool:
        first, last = (sum(x) for x in zip(*pool.map(_wins, range(40)), strict=True))
    assert last <= first <= 2


# ---------------------------------------------------------------- gaps and revisions


def test_a_gap_is_removed_and_counted() -> None:
    periods = ["2049-10", "2049-11", "2049-12"]
    holes = d.with_gaps(rows(), periods)
    assert len(rows()) - len(holes) == 3
    cells = harness.trace(STUDY, holes, methods.bridge)["model"]
    missing = [c["missing"] for c in cells if c["period"] == "2049Q4" and c["horizon"] == "nowcast-m3"]
    assert missing == ["no_indicator_for_the_period"]
    with pytest.raises(EvalError, match="gap_unknown"):
        d.with_gaps(rows(), ["1999-01"])


def test_final_data_is_another_file_and_no_evidence() -> None:
    late = d.final_data(rows())
    assert len({(r["series"], r["period"]) for r in late}) == len(late)
    first = {r["period"]: r for r in rows() if r["series"] == data.TARGET and r["vintage"] == 1}
    last = {r["period"]: r for r in rows() if r["series"] == data.TARGET and r["vintage"] == 2}
    for r in (r for r in late if r["series"] == data.TARGET):
        assert (r["value"], r["published_at"]) == (last[r["period"]]["value"], first[r["period"]]["published_at"])
    found = d.revisions(STUDY, rows(), methods.bridge)
    assert found["mean_error_in_real_time"] != found["mean_error_on_final_data"]
    assert found["usable_as_evidence"] == "real_time_only"


def test_a_trace_agrees_with_the_study() -> None:
    result = harness.run(STUDY, rows(), methods.bridge, method_digest="0" * 64)
    cells = harness.trace(STUDY, rows(), methods.bridge)
    for horizon in STUDY["horizons"]:
        for arm, found in cells.items():
            part = harness._arm([c for c in found if c["horizon"] == horizon])
            assert part == result["horizons"][horizon]["arms"][arm]


def test_the_older_samples_are_unchanged() -> None:
    """New kinds of data must not move the samples that earlier results name by digest."""
    assert digest(rows())[:12] == "5236a905bbf1"

"""The forecast harness on synthetic releases. Forecasters that cheat are written here on purpose."""

from __future__ import annotations

import json
from copy import deepcopy
from fractions import Fraction
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.forecast import data, harness, methods, scenarios

STUDY = scenarios.book()["studies"][0]
DIGEST = "0" * 64


def rows(kind: str = "linked", seed: int = 7) -> list[data.Row]:
    return data.generate(kind, seed, 40)


def run(method: Any = methods.bridge, sample: list[data.Row] | None = None, **changes: Any) -> dict[str, Any]:
    more = {k: changes.pop(k) for k in ("edits", "reverse") if k in changes}
    return harness.run({**STUDY, **changes}, sample or rows(), method, method_digest=DIGEST, **more)


def verdicts(result: dict[str, Any]) -> dict[str, str]:
    return {name: h["against_baseline"]["conclusion"] for name, h in result["horizons"].items()}


def test_same_seed_and_any_order_give_the_same_result() -> None:
    assert rows() == rows()
    assert rows() != rows(seed=8)
    first = run()
    assert first["result_digest"] == run()["result_digest"] == run(reverse=True)["result_digest"]


def test_a_real_link_is_found_and_luck_is_not() -> None:
    linked = run()
    assert linked["future"]["state"] == "invariant"
    assert verdicts(linked) == {
        "nowcast-m3": "better_on_this_synthetic_sample",
        "nowcast-m2": "better_on_this_synthetic_sample",
        "ahead-m1": "inconclusive",
    }
    for kind in ("unrelated", "zero", "break"):
        assert set(verdicts(run(sample=rows(kind)))) == set(STUDY["horizons"])
        assert "better_on_this_synthetic_sample" not in verdicts(run(sample=rows(kind))).values()


def test_nothing_is_released_or_called_accurate() -> None:
    result = run()
    assert (result["deployment"], result["qualified"], result["real_market_accuracy"]) == (
        "denied",
        False,
        "not_measured",
    )


@methods.each
def sees_all_revisions(request: methods.Request) -> methods.Answer:
    """Uses the newest value in the file instead of the newest one that was public."""
    return methods.bridge([{**request, "origin": "2098-01-01T00:00:00Z"}])[0]


@methods.each
def reads_the_answer(request: methods.Request) -> methods.Answer:
    found = [r for r in request["rows"] if (r["series"], r["period"]) == (data.TARGET, request["target_period"])]
    return {"estimate": found[0]["value"], "lower": None, "upper": None} if found else methods.bridge([request])[0]


@methods.each
def scales_by_the_whole_sample(request: methods.Request) -> methods.Answer:
    """A leak that looks harmless: the mean of a series, over all rows handed in."""
    values = [Fraction(r["value"]) for r in request["rows"] if r["series"] == data.TARGET and r["value"] is not None]
    return {"estimate": methods.text(sum(values, Fraction(0)) / len(values)), "lower": None, "upper": None}


@pytest.mark.parametrize("method", [sees_all_revisions, reads_the_answer, scales_by_the_whole_sample])
def test_every_use_of_the_future_makes_the_study_invalid(method: Any) -> None:
    result = run(method)
    assert result["future"]["state"] == "leak"
    assert result["future"]["leak_count"] > 0
    assert set(verdicts(result).values()) == {"invalid"}


def test_a_method_that_ignores_its_data_proves_nothing() -> None:
    constant = methods.each(lambda request: {"estimate": "3", "lower": None, "upper": None})
    result = run(constant)
    assert result["future"]["state"] == "not_exercised"
    assert set(verdicts(result).values()) == {"invalid"}


def test_later_revisions_change_the_score_only_when_they_are_the_declared_target() -> None:
    last = STUDY["target_periods"][-1]
    sample = rows()
    revised = [
        {**r, "value": "99"} if (r["series"], r["period"], r["vintage"]) == (data.TARGET, last, 2) else r
        for r in sample
    ]
    assert revised != sample
    first = [run(sample=s) for s in (sample, revised)]
    second = [run(sample=s, target_vintage="second") for s in (sample, revised)]
    assert first[0]["horizons"] == first[1]["horizons"]
    assert second[0]["horizons"] != second[1]["horizons"]
    # The choice of target never reaches the forecaster.
    assert len({r["forecasts_digest"] for r in first + second}) == 1
    assert first[0]["horizons"] != second[0]["horizons"]


def test_missing_forecasts_are_counted_and_prevent_a_win() -> None:
    gap = [r for r in rows() if (r["series"], r["period"]) != (data.INDICATOR, "2049-10")]
    gap = [r for r in gap if (r["series"], r["period"]) != (data.INDICATOR, "2049-11")]
    found = run(sample=gap)["horizons"]["nowcast-m2"]
    assert found["arms"]["model"]["missing"] == {"no_indicator_for_the_period": 1}
    assert (found["arms"]["model"]["planned"], found["arms"]["model"]["scored"]) == (24, 23)
    assert found["against_baseline"]["conclusion"] == "inconclusive"
    assert found["against_baseline"]["why"] == "the_model_is_silent_where_the_baseline_answers"


def test_empty_outcome_early_publication_and_ties_are_named() -> None:
    period = STUDY["target_periods"][-1]
    marks = (data.TARGET, period, 1)

    def altered(**change: Any) -> dict[str, Any]:
        sample = [{**r, **change} if (r["series"], r["period"], r["vintage"]) == marks else r for r in rows()]
        found: dict[str, Any] = run(sample=sample)["horizons"]["nowcast-m3"]["arms"]["model"]["missing"]
        return found

    assert altered(value=None) == {"outcome_missing": 1}
    early = data.stamp(data.quarter_index(period) * 3 + 1, 1)
    assert altered(published_at=early) == {"target_already_public": 1}
    before = data.quarter(data.quarter_index(period) - 1)
    first = next(r for r in rows() if (r["series"], r["period"], r["vintage"]) == (data.TARGET, before, 1))
    tie = {**first, "vintage": 2, "value": "1"}
    others = [r for r in rows() if (r["series"], r["period"], r["vintage"]) != (data.TARGET, before, 2)]
    assert run(sample=[*others, tie])["horizons"]["nowcast-m3"]["arms"]["model"]["missing"] == {"ambiguous_vintage": 1}


def test_a_late_correction_is_used_only_after_its_publication() -> None:
    base = data.stamp(60, 15)
    late = {
        "series": data.TARGET,
        "period": "2043Q1",
        "value": "50",
        "published_at": data.stamp(60, 16),
        "vintage": 7,
    }
    assert data.as_of([*rows(), late], base) == data.as_of(rows(), base)
    assert data.as_of([*rows(), late], data.stamp(60, 16))[(data.TARGET, "2043Q1")] == "50"


def test_distribution_and_coverage_by_hand() -> None:
    found = harness.spread([Fraction(x) for x in (-4, -1, 0, 1, 9)])
    assert found == {
        "n": 5,
        "mean": "1",
        "min": "-4",
        "q10": "-4",
        "q25": "-1",
        "median": "0",
        "q75": "1",
        "q90": "9",
        "max": "9",
    }
    assert harness.spread([]) is None
    cells: list[dict[str, Any]] = [
        {"error": Fraction(1), "covered": True, "missing": None},
        {"error": Fraction(-3), "covered": False, "missing": None},
        {"error": None, "covered": None, "missing": "outcome_missing"},
    ]
    arm = harness._arm(cells)
    assert (arm["planned"], arm["scored"], arm["missing"]) == (3, 2, {"outcome_missing": 1})
    assert (arm["signed_error"]["mean"], arm["absolute_error"]["mean"]) == ("-1", "2")
    assert (arm["interval"]["covered"], arm["interval"]["with_interval"]) == (1, 2)


def test_zero_demand_has_zero_error_and_no_percentage() -> None:
    result = run(sample=rows("zero"))
    arm = result["horizons"]["nowcast-m3"]["arms"]["model"]
    assert arm["absolute_error"]["max"] == "0"
    assert "percent" not in json.dumps(result)


def test_an_edit_is_an_arm_of_its_own_and_has_a_time() -> None:
    edit = {
        "period": "2049Q4",
        "horizon": "nowcast-m3",
        "value": "3",
        "by": "synthetic-analyst",
        "reason": "Invented reason.",
        "recorded_at": "2049-12-20T00:00:00Z",
    }
    plain, edited = run(), run(edits=[edit])
    assert edited["forecasts_digest"] == plain["forecasts_digest"]
    arms = edited["horizons"]["nowcast-m3"]["arms"]
    assert arms["model"] == plain["horizons"]["nowcast-m3"]["arms"]["model"]
    assert arms["edited"]["absolute_error"] != arms["model"]["absolute_error"]
    for change, code in (
        ({"recorded_at": "2050-01-20T00:00:00Z"}, "edit_time"),
        ({"recorded_at": "2049-12-14T00:00:00Z"}, "edit_time"),
        ({"reason": " "}, "edit_fields"),
        ({"horizon": "next-year"}, "edit_unknown_or_repeated"),
    ):
        with pytest.raises(EvalError) as error:
            run(edits=[{**edit, **change}])
        assert error.value.code == code


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"data": {**STUDY["data"], "origin": "source_snapshot"}}, "data_use_not_permitted"),
        ({"target_vintage": "latest"}, "target_vintage_undeclared"),
        ({"primary_baseline": "none"}, "baseline_unknown"),
        ({"resampling": {**STUDY["resampling"], "unit": "fold"}}, "resampling_unit_unsupported"),
        ({"resampling": {**STUDY["resampling"], "block_quarters": 1}}, "resampling_block_undeclared"),
        (
            {"resampling": {k: v for k, v in STUDY["resampling"].items() if k != "block_quarters"}},
            "resampling_block_undeclared",
        ),
        ({"exclusions": ["2030Q1"]}, "exclusion_unknown"),
        ({"note": "x"}, "study_fields"),
    ],
)
def test_a_study_must_say_what_it_does(change: dict[str, Any], code: str) -> None:
    with pytest.raises(EvalError) as error:
        run(**change)
    assert error.value.code == code


def test_cost_is_measured_and_stays_out_of_the_identity() -> None:
    result = run()
    clock = result["measured"]["arms"]
    assert set(clock) == {"model", *STUDY["baselines"]}
    assert len(clock["model"]["microseconds"]) == 72
    assert clock["model"]["peak_bytes_in_process"] > 0
    without = {k: v for k, v in result.items() if k not in ("measured", "result_digest")}
    assert result["result_digest"] == digest(without)


def test_scenarios_meet_hand_values_and_keep_obligations() -> None:
    result = scenarios.run()
    assert [r for r in result["rows"] if r["problems"]] == []
    spec = scenarios.book()["scenario_spec"]
    worse = deepcopy(spec)
    worse["scenarios"][0]["values"]["revenue_change"] = [-900000] * 3
    a, b = scenarios.reference(spec), scenarios.reference(worse)
    assert a["obligations"] == b["obligations"]
    assert int(b["paths"]["base"]["closing"][-1]) < int(a["paths"]["base"]["closing"][-1])


def test_a_forecaster_cannot_mutate_releases_used_for_scoring() -> None:
    sample = rows()
    expected = run(sample=deepcopy(sample))

    def overwrites_requests(requests: list[methods.Request]) -> list[methods.Answer]:
        answers = methods.bridge(requests)
        for request in requests:
            for row in request["rows"]:
                row["value"] = "0"
            request["training"].clear()
            request["origin"] = "2099-01-01T00:00:00Z"
        return answers

    found = run(overwrites_requests, sample)
    assert found["result_digest"] == expected["result_digest"]
    assert sample == rows()


def test_audit_checks_answers_even_for_unscored_requests() -> None:
    def invalid_challenge(requests: list[methods.Request]) -> list[methods.Answer]:
        if any(r["published_at"] > q["origin"] for q in requests for r in q["rows"]):
            return [{"estimate": "0", "lower": "1.01", "upper": "1.00"} for _ in requests]
        return methods.bridge(requests)

    with pytest.raises(EvalError, match="interval_reversed"):
        run(invalid_challenge)


@pytest.mark.parametrize("length", [0, -1, True, "4"])
def test_a_study_needs_a_positive_integer_training_window(length: Any) -> None:
    with pytest.raises(EvalError, match="training_quarters"):
        run(training_quarters=length)


def test_synthetic_correction_is_after_origin_and_all_existing_vintages() -> None:
    origin = "2099-11-15T00:00:00Z"
    sample = [
        {"series": data.TARGET, "period": "2099Q3", "value": "1", "published_at": origin, "vintage": 1},
        {
            "series": data.TARGET,
            "period": "2099Q3",
            "value": "2",
            "published_at": "2100-01-01T00:00:00Z",
            "vintage": 99,
        },
    ]
    corrected = dict(harness.futures(sample, origin))["late_correction"]
    data.check_rows(corrected)
    assert corrected[-1]["vintage"] == 100
    assert corrected[-1]["published_at"] == "2100-01-01T00:00:01Z"
    assert data.as_of(corrected, origin) == data.as_of(sample, origin)


def test_future_audit_batches_only_one_origin() -> None:
    checked = []

    def tracks_batches(requests: list[methods.Request]) -> list[methods.Answer]:
        if any(r["published_at"] > q["origin"] for q in requests for r in q["rows"]):
            checked.append(len(requests))
            assert len({q["origin"] for q in requests}) == 1
        return methods.bridge(requests)

    assert run(tracks_batches)["future"]["state"] == "invariant"
    assert max(checked, default=0) == 8


def test_a_missing_outcome_has_the_same_reason_for_an_abstaining_forecaster() -> None:
    period = STUDY["target_periods"][-1]
    sample = [r for r in rows() if (r["series"], r["period"], r["vintage"]) != (data.TARGET, period, 1)]
    abstain = methods.each(lambda _: {"unavailable": "no_training_data"})
    for cells in harness.trace(STUDY, sample, abstain).values():
        assert {c["missing"] for c in cells if c["period"] == period} == {"outcome_missing"}

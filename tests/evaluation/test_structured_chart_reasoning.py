"""Exact chart points, conditional sensitivities and limits on what a selected view can establish."""

from __future__ import annotations

from typing import Any

import pytest
from evaluation.chart_cases import (
    BASE_NOTES,
    BPS,
    NOW,
    PCT,
    answer,
    authority,
    cell,
    make_reference,
    quantity,
    response,
    series,
)

from gefi_model.contracts.chart import ChartCell, ChartUnit
from gefi_model.evaluation import chart, chart_reasoning
from gefi_model.evaluation.chart_types import (
    Abstention,
    Note,
    Pair,
    Reference,
    Result,
    StructuredWindow,
    Turn,
    TurningPoints,
)


def unit(code: str) -> ChartUnit:
    return ChartUnit(code=code, currency=None, minor_digits=None)


def dates(*values: str) -> tuple[tuple[str, tuple[str]], ...]:
    return tuple((f"2026-01-{i:02d}", (value,)) for i, value in enumerate(values, 1))


def test_a_rate_moving_from_two_to_three_percent_changes_one_percentage_point() -> None:
    absolute = Pair(id="points", operation="rate_change_pp", first=cell(0), second=cell(1))
    relative = Pair(id="relative", operation="percent_change", first=cell(0), second=cell(1))
    ref = make_reference((absolute, relative), dates("2", "3"), columns=(series(unit=PCT),), meanings=("rate",))
    cells = (cell(0), cell(1))
    points = answer(ref, absolute, Result(quantity=quantity("1", unit("percentage_points"))), cells, kinds=("rate",))
    change = answer(ref, relative, Result(quantity=quantity("50", PCT)), cells, kinds=("rate",))
    accepted = chart.score(ref, authority(ref), response(ref, points, change), now=NOW)
    assert (accepted["rule"], accepted["accepted"]) == (chart.STRUCTURED_RULE, 2)
    wrong_unit = points.model_copy(update={"result": Result(quantity=quantity("1", PCT))})
    rejected = chart.score(ref, authority(ref), response(ref, wrong_unit, change), now=NOW)
    assert (rejected["scores"][0]["numeric"], rejected["scores"][0]["semantic"]) == ("failed", "passed")


def structured(
    task: StructuredWindow, values: tuple[tuple[str | None, str | None], ...], *, mass: bool = False
) -> Reference:
    rows = tuple((f"point-{index}", pair) for index, pair in enumerate(values))
    return make_reference(
        (task,), rows, axis={"kind": "ordinal", "labels": tuple(row[0] for row in rows)},
        kind="distribution" if mass else "sensitivity",
        columns=(series("price", role="actual" if mass else "scenario", scenario=None if mass else "rate-shocks"),
                 series("driver", PCT if mass else BPS, role="input")),
        meanings=("price", "probability" if mass else "rate"),
    )  # fmt: skip


def support(ref: Reference) -> tuple[ChartCell, ...]:
    return tuple(cell(row, key) for key in ref.question.series for row in range(ref.question.rows.stop))


def test_discrete_expected_value_checks_exact_probability_mass_and_complete_citations() -> None:
    task = StructuredWindow(id="weighted", operation="expected_value", outcome="price", coordinate="driver")
    ref = structured(task, (("80", "25"), ("100", "50"), ("140", "25")), mass=True)
    claim = answer(ref, task, Result(quantity=quantity("105")), support(ref), roles=("actual", "input"),
                   kinds=("price", "probability"), use="distribution",
                   notes=("selected_window", "discrete_probability_mass"))  # fmt: skip
    wrapper = chart_reasoning.ReasoningResponse(chart=response(ref, claim), conclusions=(
        chart_reasoning.Conclusion(task=task.id, kind="distribution_summary", confidence="asserted"),
    ))  # fmt: skip
    good = chart_reasoning.score(ref, authority(ref), wrapper, now=NOW)
    assert good["accepted_answers"] == 1
    bad_conclusion = wrapper.model_copy(update={"conclusions": (
        chart_reasoning.Conclusion(task=task.id, kind="directional_prediction", confidence="asserted"),
    )})  # fmt: skip
    score = chart_reasoning.score(ref, authority(ref), bad_conclusion, now=NOW)
    assert score["chart"]["accepted"] == 1
    assert (score["accepted_answers"], score["false_confidence"]) == (0, 1)
    incomplete = claim.model_copy(update={"evidence": claim.evidence[:-1]})
    assert chart.score(ref, authority(ref), response(ref, incomplete), now=NOW)["scores"][0]["evidence"] == "failed"


@pytest.mark.parametrize(("values", "reason"), [
    ((("100", "20"), ("110", "70")), "invalid_probability_mass"),
    ((("100", "-10"), ("110", "110")), "invalid_probability_mass"),
    ((("100", "20"), (None, "80")), "missing_observation"),
])  # fmt: skip
def test_probability_mass_is_never_renormalized_or_imputed(values: Any, reason: str) -> None:
    task = StructuredWindow(id="weighted", operation="expected_value", outcome="price", coordinate="driver")
    ref = structured(task, values, mass=True)
    refusal = Abstention.model_validate({"status": "abstained", "id": task.id, "reason": reason})
    assert chart.score(ref, authority(ref), response(ref, refusal), now=NOW)["state"] == "abstained"


@pytest.mark.parametrize(("operation", "values", "why", "result"), [
    ("rate_sensitivity", (("10150", "-25"), ("9850", "25")), "sampled_rate_sensitivity",
     Result(quantity=quantity("-600"), per="percentage_points")),
    ("effective_duration", (("10525", "-50"), ("10000", "0"), ("9575", "50")), "symmetric_repricing_duration",
     Result(quantity=quantity("19/2", unit("years")))),
])  # fmt: skip
def test_conditional_repricing_preserves_rate_scale_and_scope(
    operation: str, values: Any, why: Note, result: Result
) -> None:
    task = StructuredWindow.model_validate({"id": "repricing", "operation": operation,
                                           "outcome": "price", "coordinate": "driver"})  # fmt: skip
    ref = structured(task, values)
    given = answer(ref, task, result, support(ref), roles=("scenario", "input"), kinds=("price", "rate"),
                   use="scenario", notes=("selected_window", "conditional_scenario", why))  # fmt: skip
    assert chart.score(ref, authority(ref), response(ref, given), now=NOW)["accepted"] == 1
    stale = authority(ref).model_copy(update={"sources": ()})
    assert chart.score(ref, stale, response(ref, given), now=NOW)["scores"][0]["reason"] == "missing_evidence"


@pytest.mark.parametrize(("values", "reason"), [
    ((("10525", "-50"), ("10000", "0"), ("9575", "100")), "invalid_rate_shock"),
    ((("10525", "-50"), ("10000", "10"), ("9575", "50")), "invalid_rate_shock"),
    ((("10525", "-50"), ("0", "0"), ("9575", "50")), "nonpositive_denominator"),
    ((("10525", "-50"), ("10000", "0")), "unsupported_selection"),
])  # fmt: skip
def test_duration_requires_three_symmetric_and_positive_repricings(values: Any, reason: str) -> None:
    task = StructuredWindow(id="duration", operation="effective_duration", outcome="price", coordinate="driver")
    ref = structured(task, values)
    refusal = Abstention.model_validate({"status": "abstained", "id": task.id, "reason": reason})
    assert chart.score(ref, authority(ref), response(ref, refusal), now=NOW)["state"] == "abstained"


def test_sampled_inflection_does_not_confuse_a_monotone_curve_with_an_extremum() -> None:
    task = TurningPoints(id="curvature", operation="sampled_inflections", series="value")
    ref = make_reference((task,), (("2026-01-01", ("0",)), ("2026-01-02", ("1",)),
                                   ("2026-01-04", ("7",)), ("2026-01-05", ("9",))))  # fmt: skip
    turn = Turn(kind="toward_concave", first=cell(1), last=cell(2))
    given = answer(ref, task, Result(turns=(turn,)), support(ref), notes=(*BASE_NOTES, "sampled_curvature_change"))
    assert chart.score(ref, authority(ref), response(ref, given), now=NOW)["accepted"] == 1
    wrong = given.model_copy(update={"result": Result(turns=(turn.model_copy(update={"kind": "peak"}),))})
    assert chart.score(ref, authority(ref), response(ref, wrong), now=NOW)["scores"][0]["numeric"] == "failed"


def test_an_observed_cash_slope_cannot_answer_a_forecast_request() -> None:
    task = Pair(id="slope", operation="slope", first=cell(0), second=cell(1))
    ref = make_reference((task,), dates("500", "400"), intent="forecast")
    plausible = answer(ref, task, Result(quantity=quantity("-100"), per="days"), support(ref),
                       notes=(*BASE_NOTES, "endpoint_slope"))  # fmt: skip
    wrong = chart.score(ref, authority(ref), response(ref, plausible), now=NOW)
    assert (wrong["accepted"], wrong["scores"][0]["reason"]) == (0, "forecast_evidence_missing")
    refused = Abstention(status="abstained", id=task.id, reason="forecast_evidence_missing")
    assert chart.score(ref, authority(ref), response(ref, refused), now=NOW)["state"] == "abstained"

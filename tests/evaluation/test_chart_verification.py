"""Financial chart claims are checked against exact, selected source observations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from evaluation.chart_cases import (
    BASE_NOTES,
    BPS,
    EUR,
    NOW,
    PCT,
    RATIO,
    USD,
    answer,
    authority,
    cell,
    make_reference,
    quantity,
    response,
    reuse_contract_fixture,
    series,
)

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.cli import main
from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.chart import score
from gefi_model.evaluation.chart_types import (
    Abstention,
    Crossing,
    Extremum,
    Observation,
    Pair,
    Result,
    Surface,
    SurfaceCoordinate,
    Turn,
    TurningPoints,
)


def test_same_downward_shape_means_cash_decline_and_curve_inversion() -> None:
    cash = Pair(id="change", operation="cash_trend", first=cell(0, "cash"), second=cell(1, "cash"))
    dates = reuse_contract_fixture("gf-m38", "time_series", ("cash", "cash"), (cash,))
    reported = answer(
        dates, cash, Result(relation="falling"), (cash.first, cash.second), notes=(*BASE_NOTES, "endpoint_comparison")
    )
    result = score(dates, authority(dates), response(dates, reported), now=NOW)
    assert result["state"] == "passed"

    inversion = Pair(id="change", operation="curve_inversion", first=cell(7, "curve"), second=cell(9, "curve"))
    curve = make_reference(
        (inversion,),
        (("6", ("410.00",)), ("18", ("1590/4",)), ("30", ("395.000",))),
        kind="maturity_curve",
        axis={"kind": "maturity", "unit": "months"},
        columns=(series("curve", BPS),),
        meanings=("yield",),
        identity="GF-M04",
        start=7,
    )
    accepted = answer(
        curve,
        inversion,
        Result(relation="inverted"),
        (inversion.first, inversion.second),
        kinds=("yield",),
        notes=(*BASE_NOTES, "endpoint_comparison"),
    )
    assert score(curve, authority(curve), response(curve, accepted), now=NOW)["state"] == "passed"

    mixed = reported.model_copy(update={"meaning": accepted.meaning})
    wrong = score(dates, authority(dates), response(dates, mixed), now=NOW)
    assert wrong["state"] == "failed"
    assert wrong["scores"][0]["numeric"] == "passed"
    assert wrong["scores"][0]["semantic"] == "failed"

    maturity_as_time = inversion.model_copy(update={"operation": "cash_trend"})
    wrong_plan = curve.plan.model_copy(update={"tasks": (maturity_as_time,)})
    wrong_scope = curve.model_copy(update={"plan": wrong_plan})
    withheld = Abstention(id="change", status="abstained", reason="unsupported_semantics")
    assert score(wrong_scope, authority(wrong_scope), response(wrong_scope, withheld), now=NOW)["state"] == "abstained"


def test_reuses_gf_m04_exact_tenors_and_fractional_yields() -> None:
    slope = Pair(id="slope", operation="slope", first=cell(7, "curve"), second=cell(8, "curve"))
    ref = reuse_contract_fixture("gf-m04", "maturity_curve", ("yield",), (slope,))
    result = Result(quantity=quantity("43/48", BPS), per="months")
    statement = answer(
        ref, slope, result, (slope.first, slope.second), kinds=("yield",), notes=(*BASE_NOTES, "endpoint_slope")
    )
    scored = score(ref, authority(ref), response(ref, statement), now=NOW)
    assert scored["state"] == "passed"
    cases = (
        (result.model_copy(update={"per": "days"}), "wrong axis unit"),
        (result.model_copy(update={"quantity": quantity("0.8958", BPS)}), "approximated fraction"),
        (result.model_copy(update={"quantity": quantity("-43/48", BPS)}), "wrong sign"),
    )
    for replacement, symptom in cases:
        wrong = statement.model_copy(update={"result": replacement})
        actual = score(ref, authority(ref), response(ref, wrong), now=NOW)
        assert actual["scores"][0]["numeric"] == "failed", symptom


@pytest.mark.parametrize(
    ("op", "value", "unit", "per", "places", "extra_notes"),
    [
        ("difference", "-25", USD, None, None, ()),
        ("growth", "1/4", RATIO, None, None, ()),
        ("percent_change", "25", PCT, None, None, ()),
        ("slope", "25/3", USD, "days", None, ("endpoint_slope",)),
        ("slope", "8.33", USD, "days", 2, ("endpoint_slope", "rounded_half_even")),
    ],
)
def test_exact_financial_arithmetic(
    op: str, value: str, unit: Any, per: str | None, places: int | None, extra_notes: tuple[Any, ...]
) -> None:
    task = Pair.model_validate(
        {"id": "calc", "operation": op, "first": cell(0), "second": cell(1), "decimal_places": places}
    )
    ref = make_reference((task,), (("2026-01-01", ("100",)), ("2026-01-04", ("125",))))
    result = Result.model_validate({"quantity": quantity(value, unit), "per": per})
    claim = answer(ref, task, result, (task.first, task.second), notes=(*BASE_NOTES, *extra_notes))
    found = score(ref, authority(ref), response(ref, claim), now=NOW)
    assert found["state"] == "passed"


@pytest.mark.parametrize(("end", "shown"), [("1125", "12"), ("875", "-12"), ("1135", "14")])
def test_rounding_is_half_even_and_rejects_invented_precision(end: str, shown: str) -> None:
    task = Pair(id="calc", operation="percent_change", first=cell(0), second=cell(1), decimal_places=0)
    ref = make_reference((task,), (("2026-01-01", ("1000",)), ("2026-02-01", (end,))))
    correct = answer(
        ref,
        task,
        Result(quantity=quantity(shown, PCT)),
        (task.first, task.second),
        notes=(*BASE_NOTES, "rounded_half_even"),
    )
    assert score(ref, authority(ref), response(ref, correct), now=NOW)["state"] == "passed"
    false_precision = correct.model_copy(update={"result": Result(quantity=quantity(shown + ".000", PCT))})
    assert score(ref, authority(ref), response(ref, false_precision), now=NOW)["scores"][0]["numeric"] == "failed"


def test_basis_point_spread_checks_unit_and_fraction() -> None:
    spread = Pair(id="spread", operation="spread_bp", first=cell(0, "first"), second=cell(0, "second"))
    ref = make_reference(
        (spread,),
        (("12", ("0.0425", "4.125")),),
        kind="maturity_curve",
        axis={"kind": "maturity", "unit": "months"},
        columns=(series("first", RATIO), series("second", PCT)),
        meanings=("yield", "yield"),
        identity="GF-M04",
    )
    statement = answer(
        ref, spread, Result(quantity=quantity("25/2", BPS)), (spread.first, spread.second), kinds=("yield",)
    )
    assert score(ref, authority(ref), response(ref, statement), now=NOW)["state"] == "passed"
    for unit, value in ((BPS, "13.5"), (PCT, "12.5"), (BPS, "-12.5")):
        wrong = statement.model_copy(update={"result": Result(quantity=quantity(value, unit))})
        assert score(ref, authority(ref), response(ref, wrong), now=NOW)["scores"][0]["numeric"] == "failed"


def test_category_ties_and_method_comparisons_do_not_imply_order_in_time() -> None:
    maximum = Extremum(id="max", operation="maximum", series="value")
    minimum = Extremum(id="min", operation="minimum", series="value")
    compare = Pair(id="compare", operation="compare", first=cell(1), second=cell(2))
    slope = Pair(id="slope", operation="slope", first=cell(0), second=cell(1))
    scope = make_reference(
        (minimum, maximum, compare, slope),
        (("Method C", ("12.02",)), ("Method A", ("14",)), ("Method B", ("14.00",))),
        kind="categories",
        axis={"kind": "category", "labels": ("Method C", "Method A", "Method B")},
        identity="GF-M55",
        meanings=("other",),
    )
    all_rows = (cell(0), cell(1), cell(2))
    top = answer(
        scope, maximum, Result(quantity=quantity("14"), locations=(cell(1), cell(2))), all_rows, kinds=("other",)
    )
    low = answer(scope, minimum, Result(quantity=quantity("12.02"), locations=(cell(0),)), all_rows, kinds=("other",))
    tie = answer(scope, compare, Result(relation="equal"), (cell(1), cell(2)), kinds=("other",))
    refused = Abstention(id="slope", status="abstained", reason="unsupported_semantics")
    scored = score(scope, authority(scope), response(scope, low, top, tie, refused), now=NOW)
    assert scored["state"] == "passed"
    assert scored["correct_abstentions"] == 1
    half_tie = top.model_copy(update={"result": Result(quantity=quantity("14"), locations=(cell(1),))})
    assert score(scope, authority(scope), response(scope, low, half_tie, tie, refused), now=NOW)["false_claims"] == 1


def test_crossing_is_a_sampled_bracket_and_gaps_are_inconclusive() -> None:
    task = Crossing(
        id="cross", operation="threshold_crossing", series="value", threshold=quantity("10"), direction="up"
    )
    ref = make_reference((task,), (("2026-01-01", ("9",)), ("2026-01-03", ("11",))))
    points = (cell(0), cell(1))
    bracket = answer(ref, task, Result(locations=points), points, notes=(*BASE_NOTES, "sampled_crossing"))
    assert score(ref, authority(ref), response(ref, bracket), now=NOW)["state"] == "passed"
    exact_date = bracket.model_copy(update={"result": Result(locations=(cell(1),))})
    assert score(ref, authority(ref), response(ref, exact_date), now=NOW)["scores"][0]["numeric"] == "failed"

    gap = make_reference((task,), (("2026-01-01", ("9",)), ("2026-01-02", (None,)), ("2026-01-03", ("11",))))
    refusal = Abstention(id="cross", status="abstained", reason="missing_observation")
    result = score(gap, authority(gap), response(gap, refusal), now=NOW)
    assert result["state"] == "abstained"
    assert result["correct_abstentions"] == 1


def test_downward_cross_and_plateau_turns() -> None:
    crossing = Crossing(
        id="down", operation="threshold_crossing", series="value", threshold=quantity("2"), direction="down"
    )
    turns = TurningPoints(id="turns", operation="turning_points", series="value")
    points = ("1", "3", "3", "2", "2", "4")
    ref = make_reference((crossing, turns), tuple((f"2026-01-0{i + 1}", (x,)) for i, x in enumerate(points)))
    support = tuple(cell(i) for i in range(len(points)))
    down = answer(ref, crossing, Result(locations=(cell(2), cell(3))), support, notes=(*BASE_NOTES, "sampled_crossing"))
    shaped = answer(
        ref,
        turns,
        Result(
            turns=(Turn(kind="peak", first=cell(1), last=cell(2)), Turn(kind="trough", first=cell(3), last=cell(4)))
        ),
        support,
        notes=(*BASE_NOTES, "sampled_turning_points"),
    )
    assert score(ref, authority(ref), response(ref, down, shaped), now=NOW)["state"] == "passed"


def test_volatility_surface_coordinates_do_not_predict_price_direction() -> None:
    task = Extremum(id="vol", operation="maximum", series="iv")
    direction = Pair(id="direction", operation="price_trend", first=cell(0, "iv"), second=cell(1, "iv"))
    surface = Surface(
        maturity_unit="months",
        coordinates=(
            SurfaceCoordinate(row=0, strike=quantity("10000"), maturity=1),
            SurfaceCoordinate(row=1, strike=quantity("10500"), maturity=3),
        ),
    )
    ref = make_reference(
        (task, direction),
        (("Near", ("0.25",)), ("Far", ("0.31",))),
        kind="implied_volatility_surface",
        axis={"kind": "category", "labels": ("Near", "Far")},
        columns=(series("iv", RATIO),),
        meanings=("implied_volatility",),
        identity="GF-M89",
        surface=surface,
    )
    claim = answer(
        ref,
        task,
        Result(quantity=quantity("31/100", RATIO), locations=(cell(1, "iv"),)),
        (cell(0, "iv"), cell(1, "iv")),
        kinds=("implied_volatility",),
        use="implied_volatility",
        notes=("selected_window", "implied_volatility_is_not_price_direction"),
    )
    refusal = Abstention(id=direction.id, status="abstained", reason="unsupported_semantics")
    assert score(ref, authority(ref), response(ref, claim, refusal), now=NOW)["state"] == "passed"
    duplicate = surface.model_copy(
        update={"coordinates": (surface.coordinates[0], surface.coordinates[0].model_copy(update={"row": 1}))}
    )
    wrong = ref.model_copy(update={"plan": ref.plan.model_copy(update={"surface": duplicate})})
    with pytest.raises(EvalError, match="chart_surface_invalid"):
        score(wrong, authority(wrong), response(wrong), now=NOW)


def test_macro_forecasts_actuals_and_hypothetical_cash_stay_separate() -> None:
    compare = Pair(id="realized", operation="difference", first=cell(0, "actual"), second=cell(0, "estimate"))
    point = Observation(id="ahead", operation="observation", cell=cell(1, "estimate"))
    actual_future = Observation(id="premature", operation="observation", cell=cell(1, "actual"))
    ref = make_reference(
        (compare, point, actual_future),
        (("2026-01-31", ("2.0", "2.3")), ("2026-04-30", ("2.4", "2.7"))),
        columns=(series("actual", PCT), series("estimate", PCT, "forecast")),
        meanings=("other", "other"),
        identity="GF-M01",
    )
    error = answer(
        ref,
        compare,
        Result(quantity=quantity("-3/10", PCT)),
        (compare.first, compare.second),
        roles=("actual", "forecast"),
        kinds=("other",),
        use="forecast_comparison",
        notes=("selected_window", "forecast_compared_with_actual"),
    )
    expected = answer(
        ref,
        point,
        Result(quantity=quantity("2.7", PCT)),
        (point.cell,),
        roles=("forecast",),
        kinds=("other",),
        use="forecast",
        notes=("selected_window", "recorded_forecast"),
    )
    refusal = Abstention(id="premature", status="abstained", reason="future_observation")
    assert score(ref, authority(ref), response(ref, error, expected, refusal), now=NOW)["state"] == "passed"
    disguised = expected.model_copy(
        update={"meaning": expected.meaning.model_copy(update={"use": "recorded", "roles": ("actual",)})}
    )
    wrong = score(ref, authority(ref), response(ref, error, disguised, refusal), now=NOW)
    assert wrong["scores"][1]["numeric"] == "passed"
    assert wrong["scores"][1]["semantic"] == "failed"

    scenario = Observation(id="cash", operation="observation", cell=cell(1, "late"))
    dated = reuse_contract_fixture("gf-m38", "scenarios", ("cash", "cash"), (scenario,))
    claimed = answer(
        dated,
        scenario,
        Result(quantity=quantity("42500")),
        (scenario.cell,),
        roles=("scenario",),
        use="scenario",
        notes=("selected_window", "conditional_scenario"),
    )
    assert score(dated, authority(dated), response(dated, claimed), now=NOW)["state"] == "passed"
    imagined = claimed.model_copy(update={"meaning": claimed.meaning.model_copy(update={"use": "forecast"})})
    assert score(dated, authority(dated), response(dated, imagined), now=NOW)["scores"][0]["semantic"] == "failed"


@pytest.mark.parametrize(("value", "verdict"), [("0", "nonpositive_denominator"), ("-1", "nonpositive_denominator")])
def test_percent_changes_refuse_ambiguous_growth_base(value: str, verdict: str) -> None:
    task = Pair(id="growth", operation="growth", first=cell(0), second=cell(1))
    ref = make_reference((task,), (("2026-01-01", (value,)), ("2026-01-03", ("100",))))
    reason = Abstention.model_validate({"id": "growth", "status": "abstained", "reason": verdict})
    assert score(ref, authority(ref), response(ref, reason), now=NOW)["correct_abstentions"] == 1


def test_amount_labels_sources_uncertainty_and_skipped_work_are_separate() -> None:
    task = Observation(id="cash", operation="observation", cell=cell(0))
    ref = make_reference((task,), (("2026-01-01", ("1120.00",)),))
    claim = answer(ref, task, Result(quantity=quantity("1120.00")), (task.cell,))
    pinned = authority(ref)
    assert score(ref, pinned, response(ref, claim), now=NOW)["state"] == "passed"

    for changed, field in (
        (claim.model_copy(update={"result": Result(quantity=quantity("1121.00"))}), "numeric"),
        (claim.model_copy(update={"result": Result(quantity=quantity("1120.00", EUR))}), "numeric"),
        (claim.model_copy(update={"result": Result(quantity=quantity("1120.000"))}), "numeric"),
        (
            claim.model_copy(update={"evidence": (claim.evidence[0].model_copy(update={"evidence_id": "different"}),)}),
            "evidence",
        ),
        (claim.model_copy(update={"evidence": (claim.evidence[0].model_copy(update={"cell": cell(1)}),)}), "evidence"),
        (claim.model_copy(update={"uncertainty": ("recorded_forecast",)}), "uncertainty"),
    ):
        result = score(ref, pinned, response(ref, changed), now=NOW)
        assert result["scores"][0][field] == "failed"
        assert result["false_claims"] == 1
    no_attempt = score(ref, pinned, response(ref), now=NOW)
    assert no_attempt["scores"][0]["coverage"] == "failed"
    silent = Abstention(id=task.id, status="abstained", reason="missing_evidence")
    assert score(ref, pinned, response(ref, silent), now=NOW)["scores"][0]["abstention"] == "failed"
    extra = claim.model_copy(update={"id": "unasked"})
    assert score(ref, pinned, response(ref, claim, extra), now=NOW)["false_claims"] == 1


def test_scopes_and_evidence_cannot_be_substituted_or_resealed() -> None:
    task = Observation(id="cash", operation="observation", cell=cell(0))
    ref = make_reference((task,), (("2026-01-01", ("15.00",)),))
    given = response(ref, answer(ref, task, Result(quantity=quantity("15.00")), (task.cell,)))
    pinned = authority(ref)
    changed = ref.plan.model_copy(update={"tasks": (task.model_copy(update={"cell": cell(1)}),)})
    resealed = ref.model_copy(update={"plan": changed})
    with pytest.raises(EvalError, match="chart_reference_changed"):
        score(resealed, pinned, given.model_copy(update={"plan_digest": digest(changed.to_wire())}), now=NOW)
    foreign = pinned.model_copy(update={"scope": pinned.scope.model_copy(update={"tenant": "foreign"})})
    with pytest.raises(EvalError, match="chart_scope_mismatch"):
        score(ref, foreign, given, now=NOW)

    no_rights = pinned.model_copy(update={"sources": ()})
    expired = authority(ref, expires_at=NOW)
    future_records = tuple(record.model_copy(update={"known_at": NOW}) for record in ref.evidence.records)
    late_ref = ref.model_copy(update={"evidence": ref.evidence.model_copy(update={"records": future_records})})
    for source_ref, gate in ((ref, no_rights), (ref, expired), (late_ref, authority(late_ref))):
        refusal = Abstention(id="cash", status="abstained", reason="missing_evidence")
        report = score(source_ref, gate, response(source_ref, refusal), now=NOW)
        assert report["state"] == "abstained"
        assert report["correct_abstentions"] == 1
    with pytest.raises(EvalError, match="chart_time_invalid"):
        score(ref, pinned, given, now="2026-03-02T00:00:00+00:00")


def test_offline_cli_replays_three_separate_records(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    task = Observation(id="cash", operation="observation", cell=cell(0))
    ref = make_reference((task,), (("2026-01-01", ("15.00",)),))
    expected = answer(ref, task, Result(quantity=quantity("15.00")), (task.cell,))
    names = (tmp_path / "reference.json", tmp_path / "authority.json", tmp_path / "candidate.json")
    for path, model in zip(names, (ref, authority(ref), response(ref, expected)), strict=True):
        path.write_bytes(canonical_bytes(model.to_wire()))
    assert main(["eval", "chart", *map(str, names), "--at", NOW]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["integration"] == "mock"
    assert report["qualifies"] == "nothing"
    assert report["accepted"] == 1


def test_a_first_observation_at_the_limit_does_not_prove_a_previous_crossing() -> None:
    task = Crossing(
        id="threshold", operation="threshold_crossing", series="value", threshold=quantity("10"), direction="up"
    )
    ref = make_reference((task,), (("2026-01-01", ("10",)), ("2026-01-02", ("11",)), ("2026-01-03", ("12",))))
    statement = answer(
        ref, task, Result(relation="no_crossing"), (cell(0), cell(1), cell(2)), notes=(*BASE_NOTES, "sampled_crossing")
    )
    assert score(ref, authority(ref), response(ref, statement), now=NOW)["state"] == "passed"


def test_an_explicit_currency_conversion_is_needed_to_compare_cash_series() -> None:
    pair = Pair(id="forex", operation="compare", first=cell(0, "usd"), second=cell(0, "eur"))
    ref = make_reference(
        (pair,),
        (("2026-01-01", ("101", "100")),),
        columns=(series("usd", USD), series("eur", EUR)),
        meanings=("cash", "cash"),
    )
    refusal = Abstention(id="forex", status="abstained", reason="incompatible_units")
    assert score(ref, authority(ref), response(ref, refusal), now=NOW)["correct_abstentions"] == 1


def test_report_binds_the_exact_response_authority_and_verification_time() -> None:
    task = Observation(id="cash", operation="observation", cell=cell(0))
    ref = make_reference((task,), (("2026-01-01", ("15.00",)),))
    pinned = authority(ref)
    claimed = answer(ref, task, Result(quantity=quantity("15.00")), (task.cell,))
    original = response(ref, claimed)
    checked = score(ref, pinned, original, now=NOW)
    assert checked == score(ref, pinned, original, now=NOW)
    assert checked["response_digest"] == digest(original.to_wire())
    assert checked["authority_digest"] == digest(pinned.to_wire())
    assert checked["checked_at"] == NOW
    changed = response(ref, claimed.model_copy(update={"result": Result(quantity=quantity("16.00"))}))
    assert score(ref, pinned, changed, now=NOW)["response_digest"] != checked["response_digest"]

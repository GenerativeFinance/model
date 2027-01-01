"""Development checks for cross-portfolio calculations, claims and custody boundaries."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from gefi_model.evaluation import GEFI_PIN, portfolio
from gefi_model.evaluation.canonical import digest
from gefi_model.evaluation.portfolio_cases import cases, market, runway, valuation
from gefi_model.evaluation.portfolio_cases import portfolio as portfolio_case
from gefi_model.evaluation.venture import engines

SYNTHETIC_SOURCE = digest("fixture development engine")


def test_all_eight_slices_exercise_both_evaluation_axes() -> None:
    report = portfolio.run()
    assert report == portfolio.run()
    assert report["integration"] == "mock"
    assert report["qualified"] is False
    assert report["exposed_to_fix"] is True
    assert report["portfolio"] is None
    assert report["residuals"] == []
    slices = report["slices"]
    assert len(slices) == 8
    assert {row["passed"] for row in slices.values()} == {8}
    assert slices["GF-M02"]["controlled_refusals"] == 2
    assert slices["GF-M32"]["undefined_results"] == 2
    controls = report["interpretation_controls"]
    assert controls["reference"] == {"accepted": 60, "abstained_rightly": 4}
    assert controls["wrong_receipt"] == {"wrong_receipt": 60}
    assert controls["forced_answer"] == {"unsupported_answer": 4}
    assert all("accepted" not in outcomes for key, outcomes in controls.items() if key != "reference")


def test_158_and_held_back_results_are_visible_but_unscored() -> None:
    report = portfolio.run(4)
    assert "periods.*.bookingsMinor" in report["silent_by_operation"]["GF-M31/plan"]
    assert "GF-M19" in report["other_unresolved_semantics"]
    assert "GF-M81/expected-loss@ecl-1.0.0" in report["held_back"]
    for case in cases(4):
        assert all("bookingsMinor" not in field and "constraintReport" not in field for field in case.expected)


def test_receipt_must_be_for_this_input_and_calculation_must_pass() -> None:
    case = runway(0, 1)
    other = runway(1, 1)
    actual, other_actual = portfolio._observe((case, other))
    receipt, failures = portfolio.calculation(case, actual, source=SYNTHETIC_SOURCE, engine="fixture")
    swapped, _ = portfolio.calculation(other, other_actual, source=SYNTHETIC_SOURCE, engine="fixture")
    good = portfolio.scripted(case, receipt)["reference"]
    assert not failures
    assert portfolio.interpretation(case, receipt, good)["state"] == "accepted"
    _, partial_error = portfolio.calculation(
        case, actual | {"error": "MODEL_UNAVAILABLE"}, source=SYNTHETIC_SOURCE, engine="fixture"
    )
    assert partial_error == ("expected_calculation_result",)
    assert portfolio.interpretation(case, swapped, good | {"receipt": swapped["digest"]})["state"] == "wrong_receipt"
    altered = receipt | {"state": "failed"}
    assert portfolio.interpretation(case, altered, good)["state"] == "wrong_receipt"
    actual["value"]["projection"]["periods"][0]["closingMinor"] = "0"
    failed, failures = portfolio.calculation(case, actual, source=SYNTHETIC_SOURCE, engine="fixture")
    assert failures == ("projection.periods.0.closingMinor",)
    assert portfolio.interpretation(case, failed, good | {"receipt": failed["digest"]})["state"] == "unsupported_answer"


@pytest.mark.parametrize(
    ("control", "axis", "expected"),
    [
        ("wrong_unit", "unit", "wrong_unit"),
        ("one_minor_unit", "value", "wrong_value"),
        ("wrong_currency", "value", "wrong_currency"),
        ("wrong_period", "value", "wrong_period"),
        ("unsupported_story", "conclusion", "unsupported_conclusion"),
    ],
)
def test_correct_math_does_not_validate_a_wrong_analytical_claim(control: str, axis: str, expected: str) -> None:
    case = runway(0, 1)
    actual = portfolio._observe((case,))[0]
    receipt, failures = portfolio.calculation(case, actual, source=SYNTHETIC_SOURCE, engine="fixture")
    assert not failures
    verdict = portfolio.interpretation(case, receipt, portfolio.scripted(case, receipt)[control])
    assert verdict["state"] == "wrong"
    assert verdict[axis] == expected


def test_undefined_money_requires_explicit_null_and_rounding_is_half_even() -> None:
    cases_ = (valuation(0, 1), valuation(1, 1), valuation(2, 1))
    assert [row.expected["impliedPostMoneyMinor"] for row in cases_] == ["70", "72", None]
    actual = deepcopy(portfolio._observe(cases_)[2])
    actual["value"].pop("impliedPostMoneyMinor")
    _, failures = portfolio.calculation(cases_[2], actual, source=SYNTHETIC_SOURCE, engine="fixture")
    assert failures == ("impliedPostMoneyMinor",)


def test_numeric_receipt_preserves_boolean_and_json_integer_distinctions() -> None:
    cash, curve = runway(0, 1), market(0, 1)
    cash_result, curve_result = portfolio._observe((cash, curve))
    cash_result["value"]["projection"]["periods"][0]["closingMinor"] = -1
    curve_result["value"]["forwardImplied"]["horizonMonths"] = False
    _, cash_failures = portfolio.calculation(cash, cash_result, source=SYNTHETIC_SOURCE, engine="fixture")
    _, curve_failures = portfolio.calculation(curve, curve_result, source=SYNTHETIC_SOURCE, engine="fixture")
    assert cash_failures == ("projection.periods.0.closingMinor",)
    assert curve_failures == ("forwardImplied.horizonMonths",)


def test_changed_declaration_never_inherits_a_passing_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(_repo: Path, commit: str, _path: str) -> bytes:
        return b"pinned declaration" if commit == GEFI_PIN else b"new declaration"

    monkeypatch.setattr(engines, "blob", read)
    scope = {"declaration": "working-capital-accounting-1.0.0.json", "version": "working-capital-1.0.0"}
    rows = [{"file": scope["declaration"], "version": scope["version"]}]
    assert portfolio._declaration_binding(Path(), GEFI_PIN, scope, rows)[0] == "matches_pin"
    assert portfolio._declaration_binding(Path(), "a" * 40, scope, rows)[0] == "declaration_changed"
    assert portfolio._declaration_binding(Path(), GEFI_PIN, scope, [{**rows[0], "file": "other.json"}])[0] == (
        "version_or_file_not_in_catalogue"
    )


@pytest.mark.parametrize("observed", [{"error": "MODEL_UNAVAILABLE"}, {"error": "CURRENCY_MISMATCH", "value": {}}])
def test_mixed_currency_needs_the_expected_refusal(observed: dict[str, Any]) -> None:
    _, failures = portfolio.calculation(portfolio_case(3, 1), observed, source=SYNTHETIC_SOURCE, engine="fixture")
    assert failures == ("expected_controlled_refusal",)


@pytest.mark.requires_gefi
def test_pinned_product_portfolio_is_reproducible() -> None:
    product = os.environ.get("GEFI_PORTFOLIO_PRODUCT")
    if not product:
        pytest.skip("GEFI_PORTFOLIO_PRODUCT is not set")
    result: dict[str, Any] = portfolio.run(product=Path(product))
    assert result["product_pin"] == GEFI_PIN
    assert result["residuals"] == []
    matrix = result["portfolio"]
    assert len(matrix["models"]) == 92
    by_id = {row["model"]: row for row in matrix["models"]}
    assert by_id["GF-M01"]["declaration_binding"] == "no_pinned_declaration"
    assert len(by_id["GF-M49"]["catalogue_versions"]) == 2
    assert by_id["GF-M49"]["declaration_binding"] == "matches_pin"

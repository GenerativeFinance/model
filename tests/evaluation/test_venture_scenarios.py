"""Scenarios of one synthetic company, the source of each amount, and when the money came."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.venture import runner, scenarios

Json = dict[str, Any]
BOOK = scenarios.book()
MANIFEST = runner.load_cases()["manifest"]
SPACE = MANIFEST["workspace"]
ENGINE = runner.reference_engine()


def ran(*items: Json, manifest: Json = MANIFEST) -> Json:
    return scenarios.run(manifest, items or BOOK["scenarios"], ENGINE, workspace=SPACE)


def again(report: Json) -> list[str]:
    return scenarios.verify(report, MANIFEST, BOOK["scenarios"], ENGINE, workspace=SPACE)


def scenario(**changes: Any) -> Json:
    return {**deepcopy(BOOK["scenarios"][0]), "id": "case", **changes}


def test_three_futures_meet_the_hand_values() -> None:
    report = ran()
    assert scenarios.judge(report, BOOK["expected"]) == []
    assert (report["state"], report["qualified"]) == ("reconciled", False)
    assert report["expected_value"] == "withheld:no_probabilities"
    assert report["changes"]["downside"]["figures"]["closing_cash"] == "-50000"
    assert report["digest"] == ran()["digest"]


def test_each_amount_is_found_again_in_the_engine() -> None:
    report = ran()
    assert again(report) == []

    def altered(name: str, **change: Any) -> list[str]:
        out = deepcopy(report)
        out["scenarios"]["base"]["figures"][name].update(change)
        body = {k: v for k, v in out.items() if k != "digest"}
        return again({**body, "digest": digest(body)})

    assert altered("closing_cash", value="488001") == ["not_what_the_engine_says:base.closing_cash"]
    assert altered("closing_cash", path="startup.periods.1.closingCashMinor") == [
        "not_what_the_engine_says:base.closing_cash"
    ]
    assert altered("closing_cash", receipt="0" * 64) == ["other_receipt:base.closing_cash"]
    assert altered("closing_cash", state="unavailable") == ["no_source:base.closing_cash"]
    edited = deepcopy(report)
    edited["scenarios"]["base"]["figures"]["closing_cash"]["value"] = "1"
    assert "report_altered" in again(edited)
    fewer = scenarios.verify(report, MANIFEST, BOOK["scenarios"][:2], ENGINE, workspace=SPACE)
    assert fewer == ["other_scenarios"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"startup": {"openingCashMinor": "1"}}, "scenario_changes_a_fact"),
        ({"startup": {"openingInvoices": []}}, "scenario_changes_a_fact"),
        ({"startup": {"startDate": "2026-02-01"}}, "scenario_changes_a_fact"),
        ({"valuation": {"currency": "EUR"}}, "scenario_changes_a_fact"),
        ({"valuation": {"valuationDate": "2026-02-01"}}, "scenario_changes_a_fact"),
        ({"startup": {"periods.7.leads": 1}}, "scenario_path_unknown"),
        ({"rationale": " "}, "scenario_fields"),
        ({"probability": "0.5"}, "scenario_fields"),
    ],
)
def test_a_scenario_cannot_change_the_company(change: Json, code: str) -> None:
    with pytest.raises(EvalError) as error:
        ran(scenario(**change))
    assert error.value.code == code


def test_two_scenarios_of_one_name_are_refused() -> None:
    with pytest.raises(EvalError, match="scenario_duplicate"):
        ran(scenario(), scenario())


def test_money_without_an_owner_stops_the_comparison_between_scenarios() -> None:
    """A second tranche that nobody declared would be counted by whoever finds it first."""
    second = [*MANIFEST["nodes"][0]["input"]["funding"], {"id": "loan", "date": "2026-03-01", "amountMinor": "1000"}]
    report = ran(BOOK["scenarios"][0], scenario(funding=second))
    assert {f["code"] for f in report["scenarios"]["case"]["findings"]} == {"flow_without_owner"}
    assert report["changes"]["case"] == {"state": "stopped", "figures": {}}
    assert report["state"] == "not_reconciled"


def test_a_refusing_engine_gives_no_figure() -> None:
    report = ran(scenario(startup={"churnPpm": 1_000_001}))
    found = report["scenarios"]["case"]["figures"]
    assert {k for k, v in found.items() if v["state"] == "unavailable"} == {
        "closing_cash",
        "lowest_funding_need",
        "zero_cash_date",
        "runway_closing_cash",
    }
    assert found["closing_cash"]["value"] is None
    assert found["post_money"]["value"] == "4000000"


@pytest.mark.parametrize(
    ("day", "amount", "state"),
    [
        # January ends at 220000, and the money is not needed before 28 February, when 264000 go out.
        ("2026-02-27", "500000", "in_time"),
        # 220000 - 264000 = -44000 without the round, on the very same day.
        ("2026-02-28", "500000", "just_in_time"),
        ("2026-03-01", "500000", "after_cash_ran_out"),
    ],
)
def test_funding_is_judged_by_its_day(day: str, amount: str, state: str) -> None:
    funding = [{"id": "seed", "date": day, "amountMinor": amount}]
    report = ran(scenario(funding=funding))
    assert [f["state"] for f in report["scenarios"]["case"]["funding"]] == [state]


def test_a_broken_limit_is_not_an_empty_account() -> None:
    """100000 less expense in February leaves 220000 - 36000 - 100000 - 28000 = 56000: below 100000 and above zero."""
    funding = [{"id": "seed", "date": "2026-03-01", "amountMinor": "500000"}]
    change = {"periods.1.operatingExpenseMinor": "100000"}
    report = ran(scenario(funding=funding, startup=change))
    row = report["scenarios"]["case"]["funding"][0]
    assert (row["state"], row["lowest_before"]) == ("after_the_limit_was_broken", "56000")

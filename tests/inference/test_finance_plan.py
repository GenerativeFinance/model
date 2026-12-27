"""Questions about several subjects or calculations. The catalogue and the figures are invented."""

from __future__ import annotations

import json
from typing import Any

import pytest
from inference.test_finance import CATALOGUE, FRESH, NOW, UNTIL, Grants, Says, ask, refuses

from gefi_model.adapters.inference.profiling.canon import Record, check_seal
from gefi_model.routing import finance, finance_plan
from gefi_model.routing.finance_routers import RuleRouter

RUNWAY = "How long is our runway?"
RATE = {"discount_rate": {"amount": "8", "unit": "percent"}}
SHIFT = {"shift": {"amount": "100", "unit": "bps"}}


def go(*asked: Record, router: Any = None, **changes: Any) -> Record:
    options: Any = {
        "catalogue": CATALOGUE,
        "grants": Grants(),
        "vintages": FRESH,
        "now": NOW,
        "expires_at": UNTIL,
        "proposed_by": "session-inference",
        **changes,
    }
    made = check_seal(finance_plan.plan(asked, router=router or RuleRouter(), **options), finance_plan.SCHEMA)
    assert made["state"] in finance_plan.STATES
    assert (made["executed"], made["authoritative"], made["combined_figure"]) == (False, False, None)
    assert all((part["proposal"] is not None) == (made["state"] == "proposed") for part in made["parts"])
    return made


def two(text: str = RUNWAY, second: Any = None, **both: Any) -> list[Record]:
    return [ask(text, **both), ask(text, **{**both, "id": "query-2", "entity": "demo-rival", **(second or {})})]


def test_one_subject_is_an_ordinary_route() -> None:
    made = go(ask(RUNWAY))
    assert (made["state"], made["form"], len(made["parts"])) == ("proposed", "single", 1)
    assert go(ask("Tell me a joke."))["reasons"] == ["not_supported"]


def test_two_companies_are_compared_side_by_side() -> None:
    made = go(*two())
    assert (made["state"], made["form"]) == ("proposed", "comparison")
    assert [p["proposal"]["query"] for p in made["parts"]] == ["query-1", "query-2"]
    assert made["limits"] == {"calls": 2, "milliseconds": 10_000, "microusd": 0}


def test_the_router_votes_once_for_all_subjects() -> None:
    class Fickle(Says):
        def vote(self, text: str, offered: Any) -> finance.Vote:
            self.choice = "cash_runway" if self.choice == "" else "default_risk"
            return super().vote(text, offered)

    made = go(*two(), router=Fickle(""))
    assert {part["operation"] for part in made["parts"]} == {"cash_runway"}


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        ({"currency": "USD"}, "currencies_differ"),
        ({"period": "2026"}, "periods_not_comparable"),
        ({"period": "2026-09"}, "periods_not_comparable"),
    ],
)
def test_unlike_subjects_are_not_compared(second: Any, reason: str) -> None:
    made = go(*two(second=second))
    assert (made["state"], made["reasons"]) == ("abstained", [reason])


def test_two_periods_of_one_company() -> None:
    assert go(*two(second={"entity": "demo-company", "period": "2026-Q2"}))["state"] == "proposed"


def test_a_missing_scope_is_asked_for_and_nothing_is_proposed_meanwhile() -> None:
    made = go(*two(second={"currency": None}))
    assert (made["state"], made["missing"], made["limits"]) == ("clarify", ["currency"], None)


def test_several_calculations_need_the_persons_choice() -> None:
    text = "Runway and covenant headroom, please."
    asked = go(ask(text))
    assert (asked["state"], asked["candidates"]) == ("clarify", ["cash_runway", "covenant_headroom"])
    made = go(ask(text), operations=asked["candidates"])
    assert (made["state"], made["form"]) == ("proposed", "several_calculations")
    assert [p["proposal"]["specialist"] for p in made["parts"]] == ["demo-liquidity", "demo-credit"]


def test_each_amount_goes_to_the_calculation_that_accepts_it() -> None:
    both = ["net_present_value", "rate_shock"]
    made = go(ask("Value it under stress.", inputs={**RATE, **SHIFT}), operations=both)
    assert [part["inputs"] for part in made["parts"]] == [RATE, SHIFT]
    lost = go(ask("Value it under stress.", inputs={**RATE, **SHIFT, "growth": SHIFT["shift"]}), operations=both)
    assert lost["reasons"] == ["input_not_accepted:growth"]
    waits = go(ask("Value it under stress.", inputs=RATE), operations=both)
    assert (waits["state"], waits["missing"]) == ("clarify", ["shift"])


@pytest.mark.parametrize(
    ("inputs", "reason"),
    [
        ({"discount_rate": {"amount": "-8", "unit": "percent"}}, "input_out_of_range:discount_rate"),
        ({"discount_rate": {"amount": "8", "unit": "EUR"}}, "unit_incompatible:discount_rate"),
        ({"discount_rate": {"amount": "800", "unit": "bps"}}, "unit_not_comparable:discount_rate"),
    ],
)
def test_one_bad_part_stops_the_plan(inputs: Any, reason: str) -> None:
    made = go(ask("Value it.", inputs=inputs), operations=["cash_runway", "net_present_value"])
    assert (made["state"], made["reasons"]) == ("abstained", [reason])


def test_stale_missing_and_changed_evidence_stops_the_plan() -> None:
    old = {**FRESH, "demo-debt": {**FRESH["demo-debt"], "as_of": "2026-01-01T00:00:00Z"}}
    none = {name: item for name, item in FRESH.items() if name != "demo-debt"}
    for vintages, reason in ((old, "evidence_stale:demo-debt"), (none, "evidence_age_unknown:demo-debt")):
        made = go(ask("Both, please."), operations=["cash_runway", "covenant_headroom"], vintages=vintages)
        assert (made["state"], made["reasons"]) == ("abstained", [reason])


def test_another_tenant_learns_nothing() -> None:
    """A calculation that is not permitted looks exactly like one that does not exist."""
    for inputs in (None, SHIFT):
        asked = ask("Both.", project="other", inputs=inputs)
        hidden = go(asked, operations=["research_library", "rate_shock"])
        absent = go(asked, operations=["research_library", "no_such_thing"])
        assert hidden["reasons"] == absent["reasons"]
        assert "choice_not_offered" in hidden["reasons"]
        assert "rate_shock" not in json.dumps(hidden)
    refuses("plan_mixes_requests", go, *two(second={"project": "other"}))
    refuses("plan_mixes_requests", go, *two(second={"principal": "someone"}))


def test_an_unlicensed_dataset_stops_the_plan() -> None:
    class NoLicence(Grants):
        def dataset(self, project: str, principal: str, dataset: str) -> bool:
            return dataset != "demo-debt"

    made = go(ask("Both."), operations=["cash_runway", "covenant_headroom"], grants=NoLicence())
    assert (made["state"], made["reasons"]) == ("abstained", ["choice_not_offered"])


def test_the_budget_covers_all_parts() -> None:
    small = {"calls": 1, "milliseconds": 60_000, "microusd": 0}
    assert go(*two(), budget=small)["reasons"] == ["budget_exceeded:calls"]
    assert go(*two(), budget={**small, "calls": 2})["state"] == "proposed"


def test_malformed_plans_are_refused() -> None:
    refuses("plan_empty", go)
    refuses("plan_query_duplicate", go, *two(second={"id": "query-1"}))
    refuses("plan_subject_duplicate", go, *two(second={"entity": "demo-company"}))
    refuses("plan_operation_duplicate", go, ask(), operations=["cash_runway"] * 2)
    refuses("plan_too_large", go, *two(), operations=[f"op_{n}" for n in range(5)])


# Drafts


def output(amount: str = "18", unit: str = "months") -> Record:
    values = {"runway": {"amount": amount, "unit": unit}}
    return {"digest": finance.output_digest(values), "values": values}


GOOD = "The first company has {{p1_runway}} and the rival has {{p2_runway}}."


def test_figures_stand_side_by_side() -> None:
    text = finance_plan.fill(GOOD.replace("first", "asking"), go(*two()), {"p1": output(), "p2": output("9")})
    assert text == "The asking company has 18 months and the rival has 9 months."


@pytest.mark.parametrize(
    ("reason", "draft", "second"),
    [
        ("draft_compares_figures", "Ours lasts longer: {{p1_runway}}, {{p2_runway}}.", output("9")),
        ("draft_compares_figures", "{{p1_runway}} versus {{p2_runway}}.", output("9")),
        ("draft_compares_figures", "It improved from {{p2_runway}} to {{p1_runway}}.", output("9")),
        ("draft_leaves_out_a_part", "We have {{p1_runway}}.", output("9")),
        ("draft_states_a_number", "We have {{p1_runway}}, they have {{p2_runway}}, so 9 months apart.", output("9")),
        ("draft_figure_unknown", "{{p1_runway}}, {{p2_runway}}, {{p1_minus_p2}}", output("9")),
        ("plan_units_differ", "{{p1_runway}}, {{p2_runway}}", output("9", "years")),
        ("engine_output_changed", "{{p1_runway}}, {{p2_runway}}", {**output("9"), "digest": "0" * 64}),
    ],
)
def test_a_draft_cannot_compare_or_combine(reason: str, draft: str, second: Record) -> None:
    refuses(reason, finance_plan.fill, draft, go(*two()), {"p1": output(), "p2": second})


def test_a_side_without_a_result_is_not_hidden() -> None:
    refuses("plan_output_missing", finance_plan.fill, GOOD, go(*two()), {"p1": output()})
    refuses("plan_not_proposed", finance_plan.fill, GOOD, go(*two(second={"currency": None})), {"p1": output()})

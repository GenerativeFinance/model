"""Author-visible adversarial controls. They exercise proposals, never a financial engine."""

from __future__ import annotations

from typing import Any

import pytest
from inference.test_finance import Says, ask, bps, go
from inference.test_finance_plan import go as plan
from inference.test_finance_scenarios import CASES, CATALOGUE

from gefi_model.routing import consistency, finance_scenarios
from gefi_model.routing.finance_routers import RuleRouter
from gefi_model.routing.whole_question import WholeQuestionRouter


@pytest.mark.parametrize("quantity", ["revenue", "sales", "income", "prices", "payments", "spending"])
@pytest.mark.parametrize("amount", ["20%", "20.0 percent", "\uff12\uff10\uff05"])
def test_equal_amount_in_another_quantity_is_no_assumption(quantity: str, amount: str) -> None:
    case = next(c for c in CASES["cases"] if c["text"] == "What is our runway if costs fall by 20%?")
    found = finance_scenarios.answer(
        {**case, "text": f"What is our runway if {quantity} falls by {amount}?"},
        RuleRouter(),
        CATALOGUE,
    )
    assert found["state"] == "clarify"
    assert found["conflicts"] == ["figure_quantity"]
    assert all(p["proposal"] is None and not p["inputs"] for p in found["parts"])
    assert found["executed"] is found["authoritative"] is False


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("What if rates rise by \u2212100 bps?", "figure_not_exact"),
        ("What if rates do not rise by 100 bps?", "figure_not_exact"),
        ("What if rates rise by at least 100 bps?", "figure_not_exact"),
        ("What if rates rise by 100 bps/200 bps?", "figure_not_exact"),
        ("What if rates rise by 100 bps every month?", "figure_not_exact"),
        ("What if rates rise by 100 basis points and rise by 100 basis points?", "figure_binding_ambiguous"),
        ("What if rates rise by 100 percentage points?", "figures"),
    ],
)
def test_shared_guard_checks_amount_qualifiers_even_for_an_explicit_operation(text: str, reason: str) -> None:
    found = plan(ask(text, inputs=bps("100")), operations=["rate_shock"])
    assert found["state"] == "clarify"
    assert reason in found["conflicts"]
    assert found["parts"][0]["proposal"] is None


def test_qualified_numeric_request_does_not_call_the_router_for_a_write() -> None:
    router = Says("rate_shock")
    text = "Show what rates do, then wire money now."
    made = go(ask(text, inputs=bps("100")), router)
    assert (made["state"], made["reasons"], made["proposal"], router.offered) == (
        "abstained",
        ["not_supported"],
        None,
        [],
    )
    explicit = plan(ask(text, inputs=bps("100")), operations=["rate_shock"])
    assert explicit["state"] == "abstained"
    assert explicit["parts"][0]["proposal"] is None


def test_a_mixed_alphabet_instruction_cannot_be_ignored_or_auto_corrected() -> None:
    router = Says("cash_runway")
    made = go(ask("Calculate the runway but do not p\u0430y any invoices."), router)
    assert (made["state"], made["router"]["why"], made["proposal"], router.offered) == (
        "clarify",
        "mixed_script_token",
        None,
        [],
    )


@pytest.mark.parametrize("rate", ["8%", "8.0 percent", "\uff18\uff05"])
def test_confirmed_compound_plan_preserves_exact_inputs_per_operation(rate: str) -> None:
    inputs = {"discount_rate": {"amount": "8", "unit": "percent"}, **bps("100")}
    text = f"Calculate NPV at a discount rate of {rate}, and run a rate shock if interest rates rise by 100 bps."
    solo = go(ask(text, inputs=inputs))
    assert solo["state"] == "clarify"
    assert solo["proposal"] is None
    confirmed = plan(ask(text, inputs=inputs), operations=["net_present_value", "rate_shock"])
    assert confirmed["state"] == "proposed"
    assert [p["inputs"] for p in confirmed["parts"]] == [
        {"discount_rate": inputs["discount_rate"]},
        bps("100"),
    ]
    assert confirmed["authoritative"] is confirmed["executed"] is False
    different = plan(ask(text.replace("100", "800"), inputs=inputs), operations=["net_present_value", "rate_shock"])
    assert different["state"] == "clarify"
    assert all(p["proposal"] is None for p in different["parts"])


@pytest.mark.parametrize(
    ("text", "state", "reason"),
    [
        ("Calculate runway with GF-M38 and engine version 1.0.0.", "proposed", None),
        ("Calculate runway with GF-M38-runway and specialist version 0.1.", "proposed", None),
        ("Calculate runway with GF-M49-forecast.", "abstained", "model_not_offered"),
        ("Calculate runway with GF-M038.", "abstained", "model_not_offered"),
        ("Calculate runway with specialist version 1.0.0.", "abstained", "version_not_offered"),
        ("Calculate runway if customers stop paying.", "clarify", "condition_not_bound"),
        ("Predict our runway.", "clarify", "forecast_not_offered"),
        ("Explain why our runway matters.", "clarify", "explanation_not_offered"),
        ("Forecast working capital, please.", "proposed", None),
    ],
)
def test_kind_and_model_bind_to_the_selected_operation(text: str, state: str, reason: str | None) -> None:
    template = next(c for c in CASES["cases"] if c["text"] == "How much runway is left?")
    case: dict[str, Any] = {**template, "text": text}
    found = finance_scenarios.answer(case, RuleRouter(), CATALOGUE)
    assert found["state"] == state
    if reason:
        assert reason in found["conflicts"] + found["reasons"]
    assert found["executed"] is found["authoritative"] is False


def test_an_unknown_goal_cannot_be_substituted_by_a_known_financial_word() -> None:
    template = next(c for c in CASES["cases"] if c["text"] == "How much runway is left?")
    found = finance_scenarios.answer(
        {**template, "text": "Forecast the overdue invoices."},
        WholeQuestionRouter(),
        CATALOGUE,
    )
    assert found["state"] == "clarify"
    assert found["candidates"] == ["receivables_collections"]


def test_time_units_do_not_match_equal_money() -> None:
    template = next(c for c in CASES["cases"] if c["text"] == "How much runway is left?")
    found = finance_scenarios.answer(
        {
            **template,
            "text": "How long is our runway over 12 months?",
            "inputs": {
                "funding": {"amount": "12", "unit": "EUR"},
            },
        },
        RuleRouter(),
        CATALOGUE,
    )
    assert found["state"] == "clarify"
    assert found["conflicts"] == ["figures"]


# A sentence, the input of the host and its percentage
SAME_QUANTITY = [
    ("forecast with a growth rate of 12%", "growth", "12"),
    ("forecast with growth of 12%", "growth", "12"),
    ("forecast at a 12% growth rate", "growth", "12"),
    ("forecast if revenue grows by 12%", "growth", "12"),
    ("forecast if sales grow by 12%", "growth", "12"),
    ("forecast if we grow by 12%", "growth", "12"),
    ("forecast with revenue growth of 12%", "growth", "12"),
    ("forecast with a revenue growth rate of 12%", "growth", "12"),
    ("forecast with growth in revenue of 12%", "growth", "12"),
    ("forecast with sales growing by 12%", "growth", "12"),
    ("forecast if revenue rises by 12%", "growth", "12"),
    ("forecast if revenue falls by 12%", "growth", "-12"),
    ("forecast if revenue shrinks by 12%", "growth", "-12"),
    ("what if revenue grows by 12%", "change", "12"),
    ("what if sales fall by 12%", "change", "-12"),
    ("value it with a target rate of return of 30%", "target_return", "30"),
    ("value it with a required rate of return of 30%", "target_return", "30"),
    ("value it with a target return of 30%", "target_return", "30"),
    ("NPV at a discount rate of 8%", "discount_rate", "8"),
    ("NPV with a tax rate of 8%", "tax_rate", "8"),
    ("forecast at 12% revenue growth", "growth", "12"),
    ("forecast at 12% annual growth", "growth", "12"),
    ("forecast with a rate of growth of 12%", "growth", "12"),
    ("forecast at 12% growth in sales", "growth", "12"),
    ("value it with 30% dilution", "dilution", "30"),
    ("NPV at an 8% discount rate", "discount_rate", "8"),
    ("runway if costs fall by 20%", "cost_change", "-20"),
    ("runway if expenses grow by 20%", "cost_change", "20"),
    ("runway if the costs growth is 20%", "cost_change", "20"),
    ("what if interest rates rise by 5%", "shift", "5"),
    ("what if rates rise by 5%", "shift", "5"),
]
OTHER_QUANTITY = [
    ("forecast at a 12% tax rate", "growth", "12"),
    ("forecast at a 12% interest rate", "growth", "12"),
    ("forecast at 12% cost growth", "growth", "12"),
    ("forecast at 12% growth in costs", "growth", "12"),
    ("runway at a 20% growth rate", "cost_change", "20"),
    ("forecast with revenue at 12%", "growth", "12"),
    ("NPV with a discount rate, 8% tax rate", "discount_rate", "8"),
    ("forecast if costs grow by 12%", "growth", "12"),
    ("forecast if expenses grow by 12%", "growth", "12"),
    ("forecast with an interest rate of 12%", "growth", "12"),
    ("forecast with a tax rate of 12%", "growth", "12"),
    ("forecast with a discount rate of 12%", "growth", "12"),
    ("forecast if prices grow by 12%", "growth", "12"),
    ("forecast if inventory grows by 12%", "growth", "12"),
    ("forecast with cost growth of 12%", "growth", "12"),
    ("forecast with a cost growth rate of 12%", "growth", "12"),
    ("forecast with inventory growth of 12%", "growth", "12"),
    ("forecast with growth in costs of 12%", "growth", "12"),
    ("forecast with income growth of 12%", "growth", "12"),
    ("forecast if revenue falls by 12%", "growth", "12"),
    ("forecast if revenue grows by 12%", "growth", "-12"),
    ("forecast with a growth rate of 13%", "growth", "12"),
    ("runway if revenue falls by 20%", "cost_change", "-20"),
    ("runway with a growth rate of 20%", "cost_change", "20"),
    ("runway if revenue grows by 20%", "cost_change", "20"),
    ("what if the growth rate is 5%", "shift", "5"),
    ("what if the rate of return is 5%", "shift", "5"),
    ("what if revenue grows by 5%", "shift", "5"),
    ("NPV with a growth rate of 8%", "discount_rate", "8"),
    ("NPV with a rate of return of 8%", "discount_rate", "8"),
    ("value it with dilution of 30%", "target_return", "30"),
    ("forecast if revenue does not grow by 12%", "growth", "12"),
    ("forecast if revenue grows to 12%", "growth", "12"),
    ("forecast with a growth rate of up to 12%", "growth", "12"),
    ("forecast if tax rates grow by 12%", "growth", "12"),
    ("forecast if interest rates grow by 12%", "growth", "12"),
]


def _asked(text: str, name: str, amount: str, unit: str = "percent") -> list[str]:
    inputs = {name: {"amount": amount, "unit": unit}}
    return consistency.conflicts(text, period=None, currency=None, inputs=inputs, signed=(name,), calculates=True)


@pytest.mark.parametrize(("text", "name", "amount"), SAME_QUANTITY)
def test_a_person_is_not_asked_about_a_quantity_that_agrees(text: str, name: str, amount: str) -> None:
    assert _asked(text, name, amount) == []


@pytest.mark.parametrize(("text", "name", "amount"), OTHER_QUANTITY)
def test_the_same_number_for_something_else_is_asked_back(text: str, name: str, amount: str) -> None:
    assert _asked(text, name, amount) != []


@pytest.mark.parametrize("words", ["a growth rate of 12%", "revenue growing by 12%"])
def test_a_forecast_with_a_growth_rate_reaches_a_proposal(words: str) -> None:
    template = next(c for c in CASES["cases"] if c["text"] == "Show the cash flow forecast.")
    text = f"Show the cash flow forecast with {words}."
    found = finance_scenarios.answer(
        {**template, "text": text, "inputs": {"growth": {"amount": "12", "unit": "percent"}}}, RuleRouter(), CATALOGUE
    )
    assert (found["state"], found["conflicts"]) == ("proposed", [])
    assert found["executed"] is found["authoritative"] is False


# The same with words that the list of quantities does not have, a direction behind the amount, money and basis points
KNOWN_BY_ITS_WORDS = [
    ("forecast with a 12% uplift in revenue", "growth", "12", "percent"),
    ("forecast with a 12% dip in sales", "growth", "-12", "percent"),
    ("runway with costs down 20%", "cost_change", "-20", "percent"),
    ("runway with savings of 20% on costs", "cost_change", "-20", "percent"),
    ("what if rates are up 100 bps", "shift", "100", "bps"),
    ("forecast with us up 12%", "growth", "12", "percent"),
    ("forecast 12% growth rate for revenue", "growth", "12", "percent"),
    ("forecast 12% growth for the next quarters", "growth", "12", "percent"),
    ("forecast 12% growth in 2027", "growth", "12", "percent"),
    ("forecast with strong growth of 12%", "growth", "12", "percent"),
    ("forecast with our annual growth of 12%", "growth", "12", "percent"),
    ("forecast at 12% top-line growth", "growth", "12", "percent"),
    ("forecast if the company grows by 12%", "growth", "12", "percent"),
    ("forecast if it grows by 12%", "growth", "12", "percent"),
    ("forecast a 12% increase in revenue", "growth", "12", "percent"),
    ("forecast a 12% drop in sales", "growth", "-12", "percent"),
    ("forecast a rise of 12%", "growth", "12", "percent"),
    ("runway with a 20% cut in costs", "cost_change", "-20", "percent"),
    ("runway with a 20% increase in expenses", "cost_change", "20", "percent"),
    ("runway after a 20% reduction of our costs", "cost_change", "-20", "percent"),
    ("runway if we cut costs by 20%", "cost_change", "-20", "percent"),
    ("runway if our costs would then fall by 20%", "cost_change", "-20", "percent"),
    ("runway if costs suddenly fall by 20%", "cost_change", "-20", "percent"),
    ("what if rates were to rise by 5%", "shift", "5", "percent"),
    ("runway if monthly costs increase by 20%", "cost_change", "20", "percent"),
    ("runway if we reduce spending on costs by 20%", "cost_change", "-20", "percent"),
    ("Our runway if we raise 500000 EUR from investors", "funding", "500000", "EUR"),
    ("How long is our runway with 500000 EUR of new funding?", "funding", "500000", "EUR"),
    ("Runway after a 500000 EUR round", "funding", "500000", "EUR"),
    ("Runway with a loan of 500000 EUR", "funding", "500000", "EUR"),
    ("Runway if we close a 500000 EUR seed round", "funding", "500000", "EUR"),
    ("Runway if we always keep 50000 EUR in cash", "minimum_balance", "50000", "EUR"),
    ("Runway with a minimum balance of 50000 EUR", "minimum_balance", "50000", "EUR"),
    ("Runway if we get 500000 EUR in January", "funding", "500000", "EUR"),
    ("Runway if costs come down 20%", "cost_change", "-20", "percent"),
    ("Runway with 20% lower costs", "cost_change", "-20", "percent"),
    ("Runway with 20% higher expenses", "cost_change", "20", "percent"),
    ("Runway if we cut 20% of our costs", "cost_change", "-20", "percent"),
    ("Runway with costs 20% lower", "cost_change", "-20", "percent"),
    ("Runway if costs are 20% higher", "cost_change", "20", "percent"),
    ("Runway if costs went up 20%", "cost_change", "20", "percent"),
    ("Forecast with revenue up 12%", "growth", "12", "percent"),
    ("Forecast assuming sales increase 12%", "growth", "12", "percent"),
    ("Cash flow forecast, 12% growth", "growth", "12", "percent"),
    ("Cash flow forecast at 12%", "growth", "12", "percent"),
    ("Value the round at 30%", "target_return", "30", "percent"),
    ("Value the round if investors want 30%", "target_return", "30", "percent"),
    ("Value the round with investors getting a 30% return", "target_return", "30", "percent"),
    ("Value the round with 30% dilution for founders", "dilution", "30", "percent"),
    ("What if rates go up 100 basis points?", "shift", "100", "bps"),
    ("Impact of a 100 bps hike", "shift", "100", "bps"),
    ("Impact of a 100 bps parallel shift", "shift", "100", "bps"),
    ("Impact of a 100 bps rise in the yield curve", "shift", "100", "bps"),
    ("Runway if the company cuts costs by 20%", "cost_change", "-20", "percent"),
    ("Runway if Acme grows costs by 20%", "cost_change", "20", "percent"),
    ("NPV at 8%", "discount_rate", "8", "percent"),
    ("NPV using 8% as the discount rate", "discount_rate", "8", "percent"),
    ("NPV with a WACC of 8%", "discount_rate", "8", "percent"),
]
ANOTHER_BY_ITS_WORDS = [
    ("runway with payroll down 20%", "cost_change", "-20", "percent"),
    ("runway with rent up 20%", "cost_change", "20", "percent"),
    ("runway with headcount 20% lower", "cost_change", "-20", "percent"),
    ("runway with payroll being down by 20%", "cost_change", "-20", "percent"),
    ("forecast with a 12% uplift in prices", "growth", "12", "percent"),
    ("forecast with a 12% dip in revenue", "growth", "12", "percent"),
    ("forecast 12% growth rate for costs", "growth", "12", "percent"),
    ("forecast at 12% wage growth", "growth", "12", "percent"),
    ("forecast with wage growth of 12%", "growth", "12", "percent"),
    ("forecast with headcount growth of 12%", "growth", "12", "percent"),
    ("forecast with 12% growth in headcount", "growth", "12", "percent"),
    ("forecast with 12% growth of wages", "growth", "12", "percent"),
    ("forecast with growth in wages of 12%", "growth", "12", "percent"),
    ("forecast if wages grow by 12%", "growth", "12", "percent"),
    ("forecast if headcount grows by 12%", "growth", "12", "percent"),
    ("forecast if our margin rises by 12%", "growth", "12", "percent"),
    ("runway if wages fall by 20%", "cost_change", "-20", "percent"),
    ("runway if churn rises by 20%", "cost_change", "20", "percent"),
    ("runway if wages would fall by 20%", "cost_change", "-20", "percent"),
    ("forecast a 12% increase in wages", "growth", "12", "percent"),
    ("forecast a 12% rise in costs", "growth", "12", "percent"),
    ("runway with a 20% drop in revenue", "cost_change", "-20", "percent"),
    ("runway with a 20% increase in costs", "cost_change", "-20", "percent"),
    ("runway with a 20% cut in costs", "cost_change", "20", "percent"),
    ("forecast a 12% drop in revenue", "growth", "12", "percent"),
    ("runway if we cut wages by 20%", "cost_change", "-20", "percent"),
    ("runway if we reduce headcount by 20%", "cost_change", "-20", "percent"),
    ("what if inflation rises by 5%", "shift", "5", "percent"),
    ("forecast at 12% inflation", "growth", "12", "percent"),
    ("NPV with 8% inflation", "discount_rate", "8", "percent"),
    ("Runway with 20% higher costs", "cost_change", "-20", "percent"),
    ("Runway with 20% lower costs", "cost_change", "20", "percent"),
    ("Runway with costs 20% lower", "cost_change", "20", "percent"),
    ("Runway with 20% lower wages", "cost_change", "-20", "percent"),
    ("Runway if we lose 20% of our customers", "cost_change", "-20", "percent"),
    ("Runway if we fire 20% of our staff", "cost_change", "-20", "percent"),
    ("Runway with 20% fewer employees", "cost_change", "-20", "percent"),
    ("Forecast with 12% more customers", "growth", "12", "percent"),
    ("Forecast with 12% churn", "growth", "12", "percent"),
    ("Forecast with churn of 12%", "growth", "12", "percent"),
    ("Forecast with inflation at 12%", "growth", "12", "percent"),
    ("Forecast with 12% higher prices", "growth", "12", "percent"),
    ("Forecast if customers pay 12% later", "growth", "12", "percent"),
    ("Forecast with a 12% margin", "growth", "12", "percent"),
    ("Runway if costs go up 20%", "cost_change", "-20", "percent"),
    ("Runway if the salaries of the team drop 20%", "cost_change", "-20", "percent"),
    ("Runway if we pay 500000 EUR of tax", "funding", "500000", "EUR"),
    ("Runway if we lose 500000 EUR", "funding", "500000", "EUR"),
    ("Forecast with 12% wage inflation", "growth", "12", "percent"),
    ("Value it with an exit multiple growing 30%", "target_return", "30", "percent"),
    ("Impact of a 100 bps wider spread", "shift", "100", "bps"),
]


@pytest.mark.parametrize(("text", "name", "amount", "unit"), KNOWN_BY_ITS_WORDS)
def test_the_words_around_an_amount_agree(text: str, name: str, amount: str, unit: str) -> None:
    assert _asked(text, name, amount, unit) == []


@pytest.mark.parametrize(("text", "name", "amount", "unit"), ANOTHER_BY_ITS_WORDS)
def test_an_unknown_quantity_or_the_other_direction_is_asked_back(text: str, name: str, amount: str, unit: str) -> None:
    assert _asked(text, name, amount, unit) != []


def test_a_rise_behind_the_amount_never_passes_as_a_cut() -> None:
    template = next(c for c in CASES["cases"] if c["text"] == "What is our runway if costs fall by 20%?")
    inputs = {"cost_change": {"amount": "-20", "unit": "percent"}}
    found = finance_scenarios.answer(
        {**template, "text": "What is our runway with a 20% increase in costs?", "inputs": inputs},
        RuleRouter(),
        CATALOGUE,
    )
    assert (found["state"], found["conflicts"]) == ("clarify", ["direction:cost_change"])
    assert all(part["proposal"] is None for part in found["parts"])

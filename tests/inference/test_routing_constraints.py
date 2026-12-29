"""Author-visible adversarial controls. They exercise proposals, never a financial engine."""

from __future__ import annotations

from typing import Any

import pytest
from inference.test_finance import Says, ask, bps, go
from inference.test_finance_plan import go as plan
from inference.test_finance_scenarios import CASES, CATALOGUE

from gefi_model.routing import finance_scenarios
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

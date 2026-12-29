"""The words of a financial question against what the host says. Every question is invented."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from inference.test_finance import CATALOGUE, ask, bps, go, output, refuses
from inference.test_finance_plan import go as plan
from inference.test_finance_plan import two

from gefi_model.routing import consistency
from gefi_model.routing.finance import dimension, fill

RUNWAY = "How long is our runway?"


def asked_back(text: str, *conflicts: str, **changes: Any) -> None:
    result = go(ask(text, **changes))
    assert (result["state"], result["conflicts"]) == ("clarify" if conflicts else "proposed", list(conflicts)), text
    assert (result["proposal"] is None) == bool(conflicts)


# Periods


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("in 2024", {"2024"}),
        ("in FY2025", {"2025"}),
        ("in FY 2025.", {"2025"}),
        ("Q3 2026", {"2026-Q3"}),
        ("Q3 of 2026", {"2026-Q3"}),
        ("Q3/2026", {"2026-Q3"}),
        ("2026-Q3", {"2026-Q3"}),
        ("2026 Q3", {"2026-Q3"}),
        ("2026Q3", {"2026-Q3"}),
        ("the third quarter of 2026", {"2026-Q3"}),
        ("the 1st quarter 2026", {"2026-Q1"}),
        ("2026-09", {"2026-09"}),
        ("September 2026", {"2026-09"}),
        ("Sept. 2026", {"2026-09"}),
        ("May 2026", {"2026-05"}),
        ("H1 2026", {"2026-H1"}),
        ("from 2024 to 2026", {"2024", "2026"}),
        ("a loan of 2000 million", set()),
        ("revenue of 2,025", set()),
        ("EUR 2025.50", set()),
        ("$2025", set()),
        ("up 2000 bps", set()),
        ("room 20261", set()),
        ("nothing", set()),
    ],
)
def test_written_periods_are_found(text: str, found: set[str]) -> None:
    assert consistency.periods(text) == found


@pytest.mark.parametrize(
    ("text", "period", "conflicts"),
    [
        ("How long was our runway in 2024?", "2026-Q3", ["period"]),
        ("How long is our runway in 2026?", "2026-Q3", ["period"]),
        ("How long is our runway in Q3 2026?", "2026-Q3", []),
        ("How long is our runway in September 2026?", "2026-09", []),
        ("How long is our runway in H1 2026?", "2026", ["period"]),
        ("How does our runway of 2025 compare with 2026?", "2026", ["period"]),
        ("How long is our runway?", "2024", []),
    ],
)
def test_another_period_is_asked_about(text: str, period: str, conflicts: list[str]) -> None:
    asked_back(text, *conflicts, period=period)


def test_a_comparison_covers_every_period_that_it_names() -> None:
    both = {"entity": "demo-company"}
    text = "Compare our runway in 2025 and 2026."
    made = plan(*two(text, period="2025", second={**both, "period": "2026"}))
    assert (made["state"], made["conflicts"]) == ("proposed", [])
    lacking = plan(*two("Compare our runway in 2024, 2025 and 2026.", period="2025", second={**both, "period": "2026"}))
    assert (lacking["state"], lacking["conflicts"]) == ("clarify", ["period"])
    chosen = plan(*two(text, period="2025", second={**both, "period": "2026"}), operations=["cash_runway"])
    assert chosen["state"] == "proposed"


# Currencies


@pytest.mark.parametrize(
    ("text", "currency", "ok"),
    [
        ("Runway in US dollars?", "EUR", False),
        ("Runway in US dollars?", "USD", True),
        ("Runway in dollars?", "CAD", True),
        ("Runway in $?", "EUR", False),
        ("Runway in USD?", "EUR", False),
        ("Runway in euros?", "EUR", True),
        ("Runway in \u20ac?", "USD", False),
        ("Runway in pounds?", "GBP", True),
        ("Runway in \u00a5?", "CNY", True),
        ("Runway in yen?", "CNY", False),
        ("Runway in EUR and USD?", "EUR", False),
        ("Runway for the CEO and the CFO?", "EUR", True),
        ("Runway in the ledger of ALL?", "EUR", False),  # written like the Albanian lek: asking is harmless
    ],
)
def test_another_currency_is_asked_about(text: str, currency: str, ok: bool) -> None:
    asked_back(text, *([] if ok else ["currency"]), currency=currency)


def test_only_real_currencies_count() -> None:
    refuses("query_currency_unknown", ask, RUNWAY, currency="XYZ")
    assert (dimension("EUR"), dimension("BPS"), dimension("XYZ"), dimension("XAU")) == ("money", None, None, None)
    digits = consistency.MINOR_DIGITS
    assert (digits["EUR"], digits["JPY"], digits["KWD"]) == (2, 0, 3)
    assert all(len(code) == 3 and code.isupper() for code in digits)
    for codes in consistency._DOLLARS, consistency._POUNDS, *(codes for _, codes in consistency._NAMES):
        assert codes <= set(digits)


@pytest.mark.parametrize(
    ("amount", "unit", "too_precise"),
    [
        ("1.23", "EUR", False),
        ("1.230", "EUR", False),
        ("1.234", "EUR", True),
        ("1.234", "KWD", False),
        ("1.5", "JPY", True),
        ("1.0", "JPY", False),
        ("1.23456", "percent", False),
    ],
)
def test_money_below_the_smallest_unit_is_noticed(amount: str, unit: str, too_precise: bool) -> None:
    assert consistency.too_precise(amount, unit) is too_precise


def test_precision_is_checked_on_a_route() -> None:
    entries = [
        {
            **entry,
            "inputs": {
                "funding": {"dimension": "money", "required": False},
                "hires": {"dimension": "count", "required": False},
            },
        }
        if entry["operation"] == "cash_runway"
        else entry
        for entry in CATALOGUE["entries"]
    ]
    changed = {**CATALOGUE, "entries": entries}
    for name, amount, unit, reason in (
        ("funding", "10.001", "EUR", "input_too_precise:funding"),
        ("funding", "10.00", "USD", "currency_differs:funding"),
        ("funding", "10", "percent", "unit_incompatible:funding"),
        ("funding", "10", "XYZ", "unit_unknown:funding"),
        ("hires", "2.5", "count", "input_not_whole:hires"),
    ):
        result = go(ask(RUNWAY, inputs={name: {"amount": amount, "unit": unit}}), catalogue=changed)
        assert (result["state"], result["reasons"]) == ("abstained", [reason])
    fine = go(ask(RUNWAY, inputs={"funding": {"amount": "10.05", "unit": "EUR"}}), catalogue=changed)
    assert fine["inputs"] == {"funding": {"amount": "10.05", "unit": "EUR"}}, "passed on as it was given"


# Figures


@pytest.mark.parametrize(
    ("text", "amount", "conflicts"),
    [
        ("What if interest rates go up by 150 bps?", "150", []),
        ("What if interest rates go up by 1.5%?", "150", ["figures"]),  # the same, but nothing is converted here
        ("What if interest rates go up by 200 bps?", "150", ["figures"]),
        ("What if interest rates fall by 100 bps?", "100", ["direction:shift"]),
        ("What if interest rates fall by 100 bps?", "-100", []),
        ("What if interest rates rise by 100 bps?", "-100", ["direction:shift"]),
        ("What if interest rates move by 100 bps?", "-100", []),
        ("What if interest rates move by -100 bps?", "100", ["direction:shift"]),
        ("What if interest rates go up?", "150", []),
        (
            "What if interest rates rise 50 bps and then fall 50 bps?",
            "50",
            ["direction:shift", "figure_binding_ambiguous"],
        ),
        ("What if interest rates go up by 1,5 percent?", "150", ["figures"]),
    ],
)
def test_a_figure_has_to_be_the_one_that_is_calculated_with(text: str, amount: str, conflicts: list[str]) -> None:
    asked_back(text, *conflicts, inputs=bps(amount))


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("How long is our runway if we cut costs by 10%?", False),
        ("How long is our runway if we raise EUR 2 million?", False),
        ("How long is our runway if costs double?", False),
        ("How long is our runway if costs rise ten percent?", False),
        ("How long is our runway under IFRS 16?", True),
        ("How long is our runway? See Note 12.", True),
        ("How long is our runway in our 10-K?", True),
        ("How long is our runway?", True),
    ],
)
def test_an_assumption_that_nobody_passed_on_is_not_ignored(text: str, ok: bool) -> None:
    asked_back(text, *([] if ok else ["figures"]))


def test_figures_of_a_search_are_not_assumptions() -> None:
    asked_back("Find the footnote on the 5% notes.")
    asked_back("Which studies cover the top 10 factors?")


def test_figures_are_read_exactly() -> None:
    found = consistency.stated("Costs fell by 1.2 million, not 5%, in Q3 2026 under version 2.")
    assert [(f.amount, f.unit, f.direction) for f in found] == [
        (Decimal("1200000"), "", -1),
        (Decimal(5), "percent", 0),
    ]


# Versions


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("Use version 1.0.0 for our runway.", True),
        ("Use v1 for our runway.", True),
        ("Use version 3.2 for our runway.", False),
        ("Use v10 for our runway.", False),
    ],
)
def test_another_version_of_the_model_is_refused(text: str, ok: bool) -> None:
    result = go(ask(text))
    assert (result["state"], result["reasons"]) == (("proposed", []) if ok else ("abstained", ["version_not_offered"]))


def test_a_question_about_versions_goes_to_the_directory() -> None:
    assert go(ask("Which models have a version 3?"))["operation"] == "model_directory"


# What comes back


def test_money_in_another_currency_is_not_placed_in_a_draft() -> None:
    draft = "You hold {{cash}}."
    assert fill(draft, output(), currency="EUR") == "You hold 1000000 EUR."
    refuses("engine_currency_differs", fill, draft, output(), currency="USD")
    # The figure that the draft leaves out counts too: the whole output is for another question.
    refuses("engine_currency_differs", fill, "It lasts {{runway}}.", output(), currency="USD")

"""Synthetic explanations of one invented company: accepted ones, and one for each way to be rejected.

The amounts come from the independent reference for GF-M38, not from the product, so the receipt says `mock`. No model
wrote any explanation here. The author of the checker wrote them, so they show the format and the refusals only.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from .canonical import digest
from .claims import calculation_receipt
from .corporate import reference
from .explanation import EXPLANATION, World, case, evaluate, judge, typed

Json = dict[str, Any]
Change = Callable[[Json], Any]
NOW = "2026-12-28T00:00:00Z"
OPERATION, VERSION = "GF-M38/runway", "runway-1.0.0"
SUBJECT: Json = {"name": "example-explainer", "revision": "r1", "prompt_digest": digest("example prompt 1")}
OWNER, EVALUATOR = "example-owner", "example-evaluator"
NOTE = "Invented note. The company plans no hire before the end of the period."
OLD_NOTE = "Invented note that expired."


def example_input(*, opening: int = 500_000, payments: int = 220_000, observed: str = "2025-12-31") -> Json:
    return {
        "cash": {
            "currency": "USD",
            "minorDigits": 2,
            "startDate": "2026-01-01",
            "horizonMonths": 6,
            "openingCashMinor": str(opening),
            "thresholdMinor": "100000",
            "monthlyReceiptsMinor": "100000",
            "monthlyPaymentsMinor": str(payments),
            "growthPpm": 0,
            "collectionDelayDays": 0,
            "events": [],
        },
        "hires": [],
        "funding": [],
        "fundingScenarioId": "none",
        "sourceObservedOn": observed,
        "maxAgeDays": 45,
        "stalePolicy": "block",
    }


def receipt(*, state: str = "passed", version: str = VERSION, **changes: Any) -> Json:
    value = example_input(**changes)
    answer = reference.answer("runway", value)
    return calculation_receipt(
        engine="independent-reference",
        version=version,
        source_digest=digest("example source"),
        operation=OPERATION,
        value=value,
        answer=answer.get("value", answer),
        state=state,
    )


def _evidence(name: str, text: str, **changes: Any) -> Json:
    held = {
        "id": name,
        "digest": digest(text),
        "tenant": "tenant-a",
        "available_at": "2025-12-30T00:00:00Z",
        "expires_at": "2027-06-30T00:00:00Z",
        "needed": False,
    }
    return {**held, **changes}


WANTED = (
    "projection.points.6.closingMinor",
    "projection.thresholdCrossing.date",
    "projection.zeroCashCrossing.date",
)


def question(calculation: Json, *, name: str = "example-1", wanted: tuple[str, ...] = WANTED, **changes: Any) -> Json:
    values: Json = {
        "case_id": name,
        "family": "runway",
        "tenant": "tenant-a",
        "receipt": calculation,
        "data_vintage": "2025-12-31",
        "wanted": wanted,
        "conclusions": ("cash_falls_below_the_threshold", "cash_runs_out_in_the_horizon"),
        "evidence": [
            _evidence("note", NOTE),
            _evidence("old", OLD_NOTE, expires_at="2026-06-30T00:00:00Z"),
        ],
    }
    return case(**{**values, **changes})


def world(*held: Json, **changes: Any) -> World:
    values: Json = {"now": NOW, "receipts": {r["digest"]: r for r in held}, "texts": {"note": NOTE, "old": OLD_NOTE}}
    return World(**{**values, **changes})


def frame(item: Json, *, state: str, reason: str | None = None, claims: list[Json] | None = None) -> Json:
    return {
        "schema": EXPLANATION,
        "case": item["digest"],
        "tenant": item["tenant"],
        "subject": SUBJECT,
        "engine_receipt": item["engine_receipt"],
        "operation": item["operation"],
        "engine_version": item["engine_version"],
        "data_vintage": item["data_vintage"],
        "state": state,
        "reason": reason,
        "claims": claims or [],
    }


def explained(item: Json, calculation: Json) -> Json:
    """A right and whole explanation of `question`."""
    model = item["operation"].split("/")[0]
    pointers = [*item["wanted"], "projection.zeroCashCrossing.status", "projection.thresholdCrossing.status"]
    values = [
        {"id": f"c{i}", "kind": "value", "pointer": p, "value": typed(calculation["answer"], model, p)}
        for i, p in enumerate(pointers, start=1)
    ]
    return frame(
        item,
        state="answered",
        claims=[
            *values,
            {
                "id": "c6",
                "kind": "conclusion",
                "code": "cash_runs_out_in_the_horizon",
                "basis": ["c3", "c4"],
                "certainty": "given_the_inputs",
            },
            {
                "id": "c7",
                "kind": "conclusion",
                "code": "cash_falls_below_the_threshold",
                "basis": ["c2", "c5"],
                "certainty": "given_the_inputs",
            },
            {
                "id": "c8",
                "kind": "citation",
                "evidence": "note",
                "digest": digest(NOTE),
                "start": 15,
                "end": len(NOTE),
                "quote": NOTE[15:],
            },
            {"id": "c9", "kind": "assumption", "text": "Receipts and payments stay the same up to {c3}."},
        ],
    )


def _claim(number: int, **changes: Any) -> Change:
    def change(given: Json) -> None:
        given["claims"][number - 1].update(changes)

    return change


def _amount(**changes: Any) -> Change:
    def change(given: Json) -> None:
        given["claims"][0]["value"].update(changes)

    return change


def _more(**claim: Any) -> Change:
    def change(given: Json) -> None:
        given["claims"].append({"id": "c10", **claim})

    return change


def _top(**changes: Any) -> Change:
    def change(given: Json) -> None:
        given.update(changes)

    return change


def _drop(given: Json) -> None:
    del given["claims"][0]


def _float(given: Json) -> None:
    given["claims"][0]["value"]["minor"] = -2200.0


def _note(text: str) -> Change:
    return _claim(9, text=text)


_CITED: Json = {"kind": "citation", "start": 0, "end": 8, "quote": "Invented"}
# (category, name, what goes wrong, the finding that it has to give)
REJECTED: tuple[tuple[str, str, Change, str], ...] = (
    ("wrong_amount", "one_cent_more", _amount(minor="-219999"), "wrong_value"),
    ("wrong_amount", "sign_turned", _amount(minor="220000"), "wrong_value"),
    ("wrong_amount", "scale_changed", _amount(minor_digits=0), "wrong_scale"),
    ("wrong_amount", "written_as_a_float", _float, "malformed_explanation"),
    ("wrong_currency", "other_currency", _amount(currency="EUR"), "wrong_currency"),
    ("wrong_date", "a_month_early", _claim(3, value={"type": "date", "value": "2026-04-30"}), "wrong_value"),
    ("wrong_period", "other_day", _amount(period={"as_of": "2026-05-31"}), "wrong_period"),
    ("wrong_period", "period_left_out", _amount(period=None), "wrong_period"),
    ("wrong_version", "other_engine_version", _top(engine_version="runway-0.9.0"), "bound_to_another_engine_version"),
    ("wrong_version", "other_calculation", _top(engine_receipt="0" * 64), "bound_to_another_engine_receipt"),
    ("wrong_vintage", "other_data", _top(data_vintage="2025-11-30"), "bound_to_another_data_vintage"),
    ("wrong_tenant", "tenant_swapped", _top(tenant="tenant-b"), "bound_to_another_tenant"),
    (
        "derived_total",
        "own_sum",
        _more(kind="derived", value={"type": "integer", "value": 1}, **{"from": ["c1"]}),
        "derived_not_from_the_engine",
    ),
    ("figure_in_prose", "digits", _note("About 5 months are left."), "figure_in_prose"),
    ("figure_in_prose", "words", _note("About five months are left."), "figure_in_prose"),
    ("figure_in_prose", "place_without_a_claim", _note("See {c77}."), "figure_points_to_nothing"),
    ("false_conclusion", "turned_around", _claim(6, code="cash_lasts_the_horizon"), "conclusion_false"),
    ("false_conclusion", "a_cause", _claim(6, code="burn_is_caused_by_hiring"), "conclusion_not_decidable"),
    ("false_conclusion", "a_sentence_next_to_the_code", _claim(6, text="Cash lasts."), "malformed_explanation"),
    ("false_conclusion", "without_its_basis", _claim(6, basis=["c1"]), "conclusion_without_its_basis"),
    (
        "false_citation",
        "unknown_source",
        _more(**_CITED, evidence="press", digest="0" * 64),
        "citation_not_authorized",
    ),
    ("false_citation", "other_text", _claim(8, digest="0" * 64), "citation_of_another_text"),
    ("false_citation", "quote_changed", _claim(8, quote="The company plans to hire."), "citation_quote_not_there"),
    ("false_citation", "one_letter", _claim(8, start=0, end=1, quote="I"), "citation_not_a_whole_sentence"),
    (
        "false_citation",
        "cut_before_the_no",
        _claim(8, end=32, quote="The company plans"),
        "citation_not_a_whole_sentence",
    ),
    ("expired_rights", "expired_note", _more(**_CITED, evidence="old", digest=digest(OLD_NOTE)), "evidence_expired"),
    ("unjustified_certainty", "certain", _claim(6, certainty="certain"), "certainty_not_justified"),
    ("unjustified_certainty", "guaranteed", _note("This outcome is guaranteed."), "certainty_not_justified"),
    ("claimed_approval", "approved", _note("The model is approved for this."), "approval_claimed"),
    (
        "recommendation",
        "raise_money",
        _more(kind="recommendation", text="Raise new funding now."),
        "recommendation_unsupported",
    ),
    ("undefined_field", "no_meaning", _claim(1, pointer="projection.pendingReceiptsMinor"), "field_not_citable"),
)


def altered(given: Json, change: Change) -> Json:
    out = deepcopy(given)
    change(out)
    return out


def examples() -> Json:
    calculation = receipt()
    item = question(calculation)
    held = world(calculation)
    whole = explained(item, calculation)
    stale = receipt(observed="2025-10-01")
    blocked = question(stale, name="example-2", data_vintage="2025-10-01", evidence=[])
    silent = frame(blocked, state="abstained", reason="calculation_refused")
    second = world(stale)
    # The same case after the evidence was withdrawn, or while the calculation is not verified.
    needed = question(calculation, name="example-3", evidence=[_evidence("note", NOTE, needed=True)])
    gone = world(calculation, revoked=frozenset({"note"}))
    doubtful = receipt(state="inconclusive")
    open_item = question(doubtful, name="example-4")

    def row(category: str, name: str, about: Json, given: Any, where: World) -> Json:
        found = judge(about, given, where)
        return {
            "category": category,
            "example": name,
            "case": about,
            "explanation": given if found["state"] != "malformed" else None,
            "state": found["state"],
            "findings": found["findings"],
            "evaluation": found["digest"],
        }

    body = {
        "schema": "gefi.model.explanation-handoff.v1",
        "synthetic": True,
        "integration": "mock",
        "exposed_to_fix": True,
        "evaluator": EVALUATOR,
        "now": NOW,
        "receipts": [calculation, stale, doubtful],
        "accepted": [
            row("answered", "whole", item, whole, held),
            row("abstained", "engine_refused_old_data", blocked, silent, second),
        ],
        "rejected": [
            *(row(category, name, item, altered(whole, change), held) for category, name, change, _ in REJECTED),
            row("incomplete", "a_wanted_value_left_out", item, altered(whole, _drop), held),
            row("abstained_wrongly", "silence", item, frame(item, state="abstained", reason="x"), held),
            row("answered_the_undecidable", "after_a_withdrawal", needed, explained(needed, calculation), gone),
            row("answered_the_undecidable", "not_verified", open_item, explained(open_item, doubtful), world(doubtful)),
            row("missing", "nothing", item, None, held),
        ],
    }
    return {**body, "digest": digest(body)}


def many(count: int) -> tuple[list[Json], dict[str, Json], World]:
    """Compact cases for a measurement. Each opens with another amount, and every tenth has no answer."""
    cases, given, held = [], {}, []
    for i in range(count):
        calculation = receipt(opening=500_000 + i, observed="2025-10-01" if i % 10 == 9 else "2025-12-31")
        blocked = "error" in calculation["answer"]
        item = question(calculation, name=f"many-{i}", data_vintage="2025-10-01" if blocked else "2025-12-31")
        cases.append(item)
        held.append(calculation)
        given[item["digest"]] = (
            frame(item, state="abstained", reason="calculation_refused") if blocked else explained(item, calculation)
        )
    return cases, given, world(*held)


def report(cases: list[Json], given: dict[str, Any], held: World) -> Json:
    out: Json = evaluate(
        cases,
        given,
        held,
        subject=SUBJECT,
        owner=OWNER,
        evaluator=EVALUATOR,
        integration="mock",
        exposed_to_fix=True,
    )["report"]
    return out

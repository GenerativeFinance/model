"""The shared evaluation of financial models. A wrong answer has to be found, and named for what it is."""

from __future__ import annotations

import random
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest

from gefi_model.evaluation import capability, catalogue
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.capability import FAILURES, Dataset, Registry, evaluate, replay
from gefi_model.evaluation.corporate import liquidity, runner

Json = dict[str, Any]
KNOWN = catalogue.registry()
RUNWAY = KNOWN.select("GF-M38", "runway", "runway-1.0.0")
CASES = {c["case_id"]: c for c in runner.load_cases()}
HONEST = catalogue.ReferenceEngine()


def one(name: str) -> Dataset:
    held = catalogue.dataset(RUNWAY)
    return replace(held, cases=tuple(c for c in held.cases if c["case_id"].startswith(name)))


def faulty(change: Callable[[Json], Any]) -> catalogue.ReferenceEngine:
    def edit(_: str, __: Json, answer: Json) -> Json:
        out = deepcopy(answer)
        given = change(out)
        return given if isinstance(given, dict) else out

    return catalogue.ReferenceEngine(edit, "faulty")


def test_every_registered_model_meets_its_cases() -> None:
    out = catalogue.run(HONEST, sweep=25)
    assert (out["state"], out["qualified"], len(out["reports"])) == ("passed", False, len(catalogue.ACCEPTED))
    for report in out["reports"]:
        assert report["dataset"]["independent_review"] == "absent"
        assert all(s["applied"] for s in report["stress"]), report["capability"]
    for key in catalogue.HELD_BACK:  # The oracle and the harness are sound. It is the kernel that fails.
        assert catalogue.run(HONEST, key, sweep=25)["state"] == "passed"


def test_a_report_can_be_repeated_and_not_be_edited() -> None:
    data = catalogue.dataset(RUNWAY)
    report = evaluate(RUNWAY, HONEST, data)
    assert replay(report, RUNWAY, HONEST, data) == []
    assert replay({**report, "state": "qualified"}, RUNWAY, HONEST, data) == ["report_altered"]
    other = {k: v for k, v in report.items() if k != "digest"} | {"qualified": True}
    assert replay({**other, "digest": digest(other)}, RUNWAY, HONEST, data) == ["qualified"]
    assert "cases" in replay(report, RUNWAY, faulty(lambda a: {"error": "NO"}), data)
    fewer = replace(data, cases=data.cases[1:])
    assert {"cases", "dataset"} <= set(replay(report, RUNWAY, HONEST, fewer))


def _last(answer: Json) -> Json:
    row: Json = answer["value"]["projection"]["periods"][-1]
    return row


# R28 is the ordinary case of the committed set, and R15 is one that has to be refused.
FAULTS: list[tuple[str, str, Callable[[Json], Any]]] = [
    ("engine_unavailable", "R28", lambda a: {"error": "CRASH:ZeroDivisionError"}),
    ("engine_unavailable", "R28", lambda a: {"value": float("nan")}),
    ("engine_unavailable", "R28", lambda a: {**a, "note": "trust me"}),
    ("refused", "R28", lambda a: {"error": "INVALID_DATE"}),
    ("accepted", "R15", lambda a: {"value": {}}),
    ("wrong_refusal", "R15", lambda a: {"error": "INVALID_DATE"}),
    ("output_contract", "R28", lambda a: _last(a).pop("closingMinor") and None),
    ("output_contract", "R28", lambda a: _last(a).update(closingMinor=349500)),
    ("output_contract", "R28", lambda a: _last(a).update(closingMinor="349500.00")),
    ("currency_or_scale", "R28", lambda a: a["value"]["projection"].update(currency="EUR")),
    ("currency_or_scale", "R28", lambda a: a["value"]["projection"].update(minorDigits=0)),
    ("sign", "R28", lambda a: _last(a).update(closingMinor="-" + _last(a)["closingMinor"])),
    ("power_of_ten", "R28", lambda a: _last(a).update(closingMinor=_last(a)["closingMinor"] + "00")),
    ("one_unit", "R28", lambda a: _last(a).update(closingMinor=str(int(_last(a)["closingMinor"]) - 1))),
    ("wrong_date", "R27", lambda a: a["value"]["projection"]["zeroCashCrossing"].update(date="2099-01-01")),
    ("wrong_value", "R28", lambda a: _last(a).update(closingMinor="12345")),
    ("invariant", "R28", lambda a: _last(a).update(closingMinor="12345")),
]


@pytest.mark.parametrize(("kind", "case", "change"), FAULTS)
def test_each_fault_is_named(kind: str, case: str, change: Callable[[Json], Any]) -> None:
    report = evaluate(RUNWAY, faulty(change), one(case))
    assert report["state"] == "failed"
    assert kind in report["cases"][0]["failures"]


def test_an_answer_that_changes_is_not_repeatable() -> None:
    calls = iter(range(10_000))
    drifting = faulty(lambda a: a["value"].update(note=str(next(calls))))
    report = evaluate(RUNWAY, drifting, one("R28"))
    assert "not_repeatable" in report["cases"][0]["failures"]
    used = {kind for kind, _, _ in FAULTS} | {"not_repeatable", "relation"}
    assert used == set(FAILURES)


def test_an_error_that_the_oracle_shares_is_found_by_the_relation() -> None:
    """Funding that arrives and is forgotten. Oracle and engine agree, so only the known effect of a change shows it."""

    def forget(value: Json) -> Json:
        return catalogue.reference_answer("GF-M38/runway", {**value, "funding": []})

    class Shared:
        authority, digest = "shared_fault", "f" * 64

        def batch(self, requests: list[tuple[str, Json]]) -> list[Json]:
            return [forget(value) for _, value in requests]

    blind = replace(RUNWAY, oracles=(capability.Oracle("shared", "e" * 64, forget),))
    data = replace(one("R28"), cases=({"case_id": "x", "input": CASES["L05-exact-funding-need"]["input"]},))
    report = evaluate(blind, Shared(), data)
    assert report["cases"][0]["state"] == "passed"
    assert (report["state"], report["failures"]) == ("failed", {"relation": 1})


def test_where_oracle_and_hand_differ_nothing_is_verified() -> None:
    data = one("R28")
    wrong = replace(data, cases=({**data.cases[0], "expected": {"projection.periods.0.closingMinor": "1"}},))
    report = evaluate(RUNWAY, HONEST, wrong)
    assert (report["state"], report["cases"][0]["oracle_disputed"]) == ("inconclusive", True)


def test_nothing_is_its_own_oracle() -> None:
    held = RUNWAY.oracles[0]

    class Same(catalogue.ReferenceEngine):
        def __init__(self) -> None:
            super().__init__()
            self.digest = held.digest

    with pytest.raises(EvalError, match="oracle_is_the_subject"):
        evaluate(replace(RUNWAY, oracles=(held,)), Same(), one("R28"))
    second = replace(RUNWAY, oracles=(held, replace(held, id="second", digest="1" * 64)))
    assert [o["id"] for o in evaluate(second, Same(), one("R28"))["oracles"]] == ["second"]
    assert [o["id"] for o in evaluate(second, HONEST, one("R28"))["oracles"]] == [held.id, "second"]


def test_declared_precision_is_used_and_is_part_of_the_identity() -> None:
    off = faulty(lambda a: _last(a).update(closingMinor=str(int(_last(a)["closingMinor"]) - 1)))
    from fractions import Fraction

    loose = replace(RUNWAY.oracles[0], precision={"projection.periods.*.closingMinor": Fraction(1)})
    item = replace(RUNWAY, oracles=(loose,), invariants={"balances_chain": RUNWAY.invariants["balances_chain"]})
    data = replace(one("R28"), cases=({**one("R28").cases[0], "expected": {}},))
    assert evaluate(item, off, data)["cases"][0]["state"] == "passed"
    assert digest(item.identity()) != digest(RUNWAY.identity())


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({}, "capability_duplicate"),
        ({"oracles": (), "version": "2"}, "oracle_missing"),
        ({"outputs": (), "version": "2"}, "output_contract_missing"),
        ({"outputs": (capability.Field("a", "float"),), "version": "2"}, "output_contract_missing"),
        ({"invariants": {}, "version": "2"}, "invariants_missing"),
        ({"oracles": RUNWAY.oracles * 2, "version": "2"}, "oracle_duplicate"),
    ],
)
def test_an_incomplete_specialist_cannot_register(change: Json, code: str) -> None:
    with pytest.raises(EvalError, match=code):
        Registry([RUNWAY]).register(replace(RUNWAY, **change))


def test_only_the_exact_version_is_selected() -> None:
    with pytest.raises(EvalError, match="capability_unknown"):
        KNOWN.select("GF-M38", "runway", "runway-1.0.1")


def test_real_or_repeated_records_are_refused() -> None:
    held = one("R28")
    with pytest.raises(EvalError, match="data_use_not_permitted"):
        replace(held, origin="customer")
    with pytest.raises(EvalError, match="dataset_cases"):
        replace(held, cases=held.cases * 2)


def _review(value: str, receipt: str, text: str) -> Json:
    return {
        "schema": "gefi.model.engineering-review.v1",
        "subject": "runway",
        "assumptions": [{"text": "Payments are made on the last day.", "basis": "documented"}],
        "values": [
            {
                "label": "end",
                "value": value,
                "unit": "USD-cents",
                "receipt_digest": receipt,
                "path": "projection/periods/0/closingMinor",
            }
        ],
        "conclusions": [{"text": text, "scope": "case", "status": "supported", "values": ["end"]}],
        "proposed_tests": [],
    }


def test_an_explanation_never_becomes_a_calculation() -> None:
    data = one("R28")
    held = capability.receipts(evaluate(RUNWAY, HONEST, data), RUNWAY, HONEST, data)
    good = capability.statements(_review("430000", held[0]["digest"], "January ends with 430000."), held)
    assert (good["state"], [v["kind"] for v in good["verified"]]) == ("passed", ["verified_calculation"])
    assert all(e["verified"] is False for e in good["explanations"])
    invented = capability.statements(_review("430000", held[0]["digest"], "January ends with 431000."), held)
    assert invented["state"] == "failed"
    wrong = capability.statements(_review("431000", held[0]["digest"], "January ends well."), held)
    assert (wrong["state"], wrong["verified"]) == ("failed", [])


def test_a_failed_calculation_verifies_nothing() -> None:
    data = one("R28")
    bad = faulty(lambda a: a["value"]["projection"]["periods"][0].update(closingMinor="1"))
    held = capability.receipts(evaluate(RUNWAY, bad, data), RUNWAY, bad, data)
    out = capability.statements(_review("1", held[0]["digest"], "January is almost empty."), held)
    assert (out["state"], out["verified"]) == ("failed", [])


# ---------------------------------------------------------------- liquidity


def calculate(name: str, value: Json) -> Json:
    return HONEST.batch([(name, value)])[0]


def _joined(**cash: Any) -> tuple[Json, Json]:
    """Two months. The derivation is next to the values in the test."""
    zero = {k: "0" for k in CASES["L15-nothing-happened"]["input"] if k.endswith("Minor")}
    months = [("2026-01-01", "2026-02-01", "3000", "9000"), ("2026-02-01", "2026-03-01", "8000", "2000")]
    working: Json = {
        "currency": "USD",
        "minorDigits": 2,
        "opening": {"receivablesMinor": "5000", "inventoryMinor": "0", "payablesMinor": "12000"},
        "periods": [
            {**zero, "startDate": a, "endExclusive": b, "collectionsMinor": got, "supplierPaymentsMinor": paid}
            for a, b, got, paid in months
        ],
    }
    working["periods"][1]["creditSalesMinor"] = "6000"
    value = deepcopy(CASES["L05-exact-funding-need"]["input"])
    value["cash"].update(
        {"openingCashMinor": "4000", "thresholdMinor": "1000", "monthlyPaymentsMinor": "0", "horizonMonths": 2}
    )
    value["funding"] = []
    value["cash"].update(cash)
    return working, value


def test_the_funding_need_is_derived_and_proved() -> None:
    """January: 3000 - 9000 = -6000, so 4000 falls to -2000. February: 8000 - 2000 = 6000, so 4000 again.
    The limit is 1000, so 3000 is missing, and it is missing on 31 January although February ends well."""
    out = liquidity.plan(*_joined(), calculate)
    assert out["closingMinor"] == ["-2000", "4000"]
    assert (out["fundingNeedMinor"], out["neededBy"], out["zeroCashDate"]) == ("3000", "2026-01-31", "2026-01-31")
    assert out["proof"] == {"kept_with_need": True, "broken_with_one_less": True}
    enough = liquidity.plan(*_joined(openingCashMinor="7000"), calculate)
    assert (enough["fundingNeedMinor"], enough["neededBy"]) == ("0", None)
    assert enough["proof"] == {"kept_with_need": True, "broken_with_one_less": None}


@pytest.mark.parametrize(
    ("side", "change", "code"),
    [
        (0, lambda w: w.update(currency="EUR"), "currency_mismatch"),
        (0, lambda w: w.update(minorDigits=0), "scale_mismatch"),
        (0, lambda w: w.update(periods=[]), "records_missing"),
        (0, lambda w: w["periods"].pop(0), "periods_incompatible"),
        (0, lambda w: w["periods"].pop(1), "periods_incompatible"),
        (0, lambda w: w["periods"][1].update(startDate="2026-02-02"), "periods_incompatible"),
        (0, lambda w: w["periods"][1].update(endExclusive="2026-03-02"), "periods_incompatible"),
        (0, lambda w: w["periods"][0].update(collectionsMinor=None), "engine_refused"),
        (1, lambda c: c["cash"].update(monthlyPaymentsMinor="1"), "cash_counted_twice"),
    ],
)
def test_incompatible_inputs_are_refused(side: int, change: Callable[[Json], Any], code: str) -> None:
    both = _joined()
    change(both[side])
    with pytest.raises(EvalError, match=code):
        liquidity.plan(*both, calculate)


def test_the_need_is_exact_for_many_companies() -> None:
    rng = random.Random(5)  # noqa: S311 - reproducible inputs
    needed = 0
    for _ in range(60):
        events = [
            {"id": f"e{i}", "date": f"2026-0{rng.randint(1, 2)}-{rng.randint(1, 28):02d}", "currency": "USD"}
            | {"amountMinor": str(rng.randint(-9000, 9000))}
            for i in range(rng.randint(0, 4))
        ]
        opening, limit = str(rng.randint(0, 9000)), str(rng.randint(0, 5000))
        out = liquidity.plan(*_joined(openingCashMinor=opening, thresholdMinor=limit, events=events), calculate)
        needed += out["fundingNeedMinor"] != "0"
        assert out["proof"]["kept_with_need"] is True
        assert out["proof"]["broken_with_one_less"] in (True, None)
    assert needed > 20

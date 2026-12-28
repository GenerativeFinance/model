"""The second derivations, the four further models, and what may count as evidence. Everything here is synthetic."""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest

from gefi_model.evaluation import adapters, capability, catalogue, evidence
from gefi_model.evaluation.canonical import digest, load
from gefi_model.evaluation.capability import ANY_CODE, Oracle, evaluate, read
from gefi_model.evaluation.corporate.reference import Refused
from gefi_model.evaluation.derivation import comparison, oracles
from gefi_model.evaluation.venture import reference as venture
from gefi_model.evaluation.venture import runner

Json = dict[str, Any]
HONEST = catalogue.ReferenceEngine()
ITEMS = {f"{c.model}/{c.operation}": c for c in catalogue.CAPABILITIES}
ROWS = [c for path in catalogue._DERIVED for c in load(path)["cases"]]


def of(name: str, prefix: str | tuple[str, ...] = ("D-", "B-", "E-")) -> list[Json]:
    return [
        c for c in ROWS if c["operation"] == name and c["case_id"].startswith(prefix) and "error" not in c["expected"]
    ]


def test_every_hand_value_of_the_second_author_is_met_by_that_author() -> None:
    assert len(ROWS) == 163 + 71
    for case in ROWS:
        name, wanted = case["operation"], case["expected"]
        found = oracles.calculate(name, case["input"])
        if "error" in wanted:
            assert "error" in found, case["case_id"]
            assert wanted["error"] in (ANY_CODE, found["error"]), case["case_id"]
            continue
        value = found["value"]
        if name == "GF-M79/comparison":
            value = value | {"display": comparison.display_values(case["input"])}
        for path, hand in wanted.items():
            got = read(value, path)
            if path == "volatility":
                assert float(got) == float(hand), case["case_id"]
            else:
                assert capability._differences(hand, got, {}) == [], (case["case_id"], path)


@pytest.mark.parametrize("name", [n for n in ITEMS if n in catalogue.OPERATIONS])
def test_two_references_agree_wherever_the_documents_speak(name: str) -> None:
    """Two authors, two methods, the same numbers. Seeds are fixed, so a failure can be repeated."""
    item = ITEMS[name]
    for seed in (1, 2, 3):
        for case in catalogue.dataset(item, sweep=60, seed=seed).cases:
            said = [oracle.answer(case["input"]) for oracle in item.oracles]
            assert capability._unsettled(said, case.get("expected") or {}) == [], (seed, case["case_id"])


@pytest.mark.parametrize("name", sorted(oracles.SILENT))
def test_a_silent_field_is_named_and_really_left_out(name: str) -> None:
    value = of(name)[0]["input"]
    full, said = oracles.calculate(name, value)["value"], oracles.stated(name, value)["value"]
    for path in oracles.SILENT[name]:
        assert any(v is not capability._ABSENT for _, v in capability._each(full, path)), path
        assert all(v is capability._ABSENT for _, v in capability._each(said, path)), path
    assert ITEMS[name].oracles[-1].silent == oracles.SILENT[name]


def test_a_missing_driver_is_refused_by_both_references() -> None:
    value = deepcopy(of("GF-M31/plan")[0]["input"])
    del value["periods"][0]["leads"]
    assert catalogue.reference_answer("GF-M31/plan", value) == {"error": "INPUT_FIELDS"}
    assert oracles.calculate("GF-M31/plan", value) == {"error": "INPUT_FIELDS"}
    with pytest.raises(Refused, match="INPUT_FIELDS"):
        venture.startup({**of("GF-M31/plan")[0]["input"], "note": "extra"})


class _Second:
    """The second derivation, as the engine of the whole company: GF-M31, GF-M32 and GF-M38 with their links."""

    authority, digest = "independent_reference", "2" * 64

    def __call__(self, model: str, value: Json) -> Json:
        return oracles.calculate(next(n for n, probe in catalogue._PROBE.items() if probe == model), value)


def test_the_composed_company_comes_out_the_same_with_the_second_derivation() -> None:
    """23 companies, every hand amount and every link. Left are names that no document gives, and 2/4 for 1/2."""
    report = runner.run(_Second())
    left = {re.sub(r"\d+", "*", p) for row in report["rows"] for p in row["problems"]}
    assert len(report["rows"]) == 23
    assert left == {
        "reference:startup.generatedInvoiceStates.rows.*.id",
        "reference:startup.error",
        "reference:runway.error",
        "reference:runway.projection.staticRunway.numerator",
        "reference:runway.projection.staticRunway.denominator",
    }


# ---------------------------------------------------------------- how two oracles are read


def _odd(change: Callable[[Json], Any]) -> Oracle:
    def answer(value: Json) -> Json:
        out = oracles.stated("GF-M47/lease-or-buy", value)
        change(out["value"])
        return out

    return Oracle("odd", "0" * 64, answer)


def test_where_two_oracles_differ_nothing_is_verified() -> None:
    lease = ITEMS["GF-M47/lease-or-buy"]
    odd = _odd(lambda v: v.update(leasePresentCostMinor="7"))
    item = replace(lease, oracles=(*lease.oracles, odd))
    data = replace(catalogue.dataset(lease), cases=tuple({**c} for c in of("GF-M47/lease-or-buy")[:1]))
    row = evaluate(item, HONEST, data)["cases"][0]
    assert (row["state"], row["disputed_paths"], row["opinions"]) == ("inconclusive", ["leasePresentCostMinor"], 2)


def test_an_answer_is_held_against_every_oracle() -> None:
    """The first reference has no invoice states. Only the second derivation sees that they are wrong."""

    def edit(_: str, __: Json, answer: Json) -> Json:
        out = deepcopy(answer)
        out["value"]["openingInvoiceStates"]["amountByStatusMinor"]["deferred"] = "12345"
        return out

    item = ITEMS["GF-M31/plan"]
    data = replace(catalogue.dataset(item), cases=({"case_id": "x", "input": of("GF-M31/plan")[0]["input"]},))
    report = evaluate(item, catalogue.ReferenceEngine(edit, "odd"), data)
    assert (report["state"], report["cases"][0]["failures"]) == ("failed", ["wrong_value"])


@pytest.mark.parametrize(
    ("said", "wanted", "open_"),
    [
        ([{"error": "A"}, {"error": ANY_CODE}], {}, []),
        ([{"error": "A"}, {"error": "B"}], {}, ["$"]),
        ([{"error": "A"}, {"value": {}}], {}, ["$"]),
        ([{"error": ANY_CODE}], {"error": "A"}, []),
        ([{"error": "B"}], {"error": "A"}, ["$"]),
        ([{"value": {}}], {"error": ANY_CODE}, ["$"]),
        ([{"error": "A"}], {"x": "1"}, ["$", "x"]),
        ([{"value": {"x": "1"}}, {"value": {"y": "2"}}], {"x": "1", "y": "2"}, []),
        ([{"value": {"x": "1"}}, {"value": {"x": "2"}}], {}, ["x"]),
        ([{"value": {"x": "1"}}], {"z": "1"}, ["z"]),
    ],
)
def test_agreement_of_opinions(said: list[Json], wanted: Json, open_: list[str]) -> None:
    assert capability._unsettled(said, wanted) == open_


def test_fractions_are_compared_as_numbers_and_nothing_else_is() -> None:
    half = {"numerator": "1", "denominator": "2"}
    assert capability._differences(half, {"numerator": "2", "denominator": "4"}, {}) == []
    assert capability._differences(half, {"numerator": "2", "denominator": "3"}, {}) != []
    assert capability._differences(half, {"numerator": "-1", "denominator": "-2"}, {}) != []
    assert capability._differences({**half, "unit": "months"}, {**half, "unit": "days"}, {}) != []
    assert capability._differences("1", "2", {}) != []


# ---------------------------------------------------------------- the further models


def test_a_tie_leaves_open_who_gets_the_unit_and_nothing_more() -> None:
    """Two claims of 1 share a pool of 1. Each has the exact share 1/2, and no document says who gets the unit."""
    value = deepcopy(of("GF-M19/liquidation")[0]["input"])
    claim = {"priority": 0, "allowedClaimMinor": "1", "contested": False}
    value |= {"openingCashMinor": "1", "estateCostsMinor": "0", "assets": []}
    value["claims"] = [{"id": "a", **claim}, {"id": "b", **claim}]
    said = oracles.stated("GF-M19/liquidation", value)["value"]
    assert said["claims"] == [{"id": "a"}, {"id": "b"}]
    assert (said["paidMinor"], said["retainedResidualMinor"]) == ("1", "0")
    value["claims"][1]["contested"] = True
    mixed = oracles.stated("GF-M19/liquidation", value)["value"]
    assert not {"paidMinor", "contestedReserveMinor"} & set(mixed)
    value["claims"][1]["allowedClaimMinor"] = "2"  # 1/3 and 2/3: the larger remainder gets it
    clear = oracles.stated("GF-M19/liquidation", value)["value"]
    assert [c["reservedMinor"] for c in clear["claims"]] == ["0", "1"]


MAKERS = catalogue.GENERATORS | {"GF-M49/forecast": catalogue._periods}


@pytest.mark.parametrize("name", sorted(MAKERS))
def test_generated_inputs_are_valid_and_repeatable(name: str) -> None:
    make = MAKERS[name]
    first, again = ([make(random.Random(f"{s}")) for s in range(60)] for _ in range(2))  # noqa: S311 - reproducible
    assert digest(first) == digest(again)
    answers = [oracles.calculate(name, value) for value in first]
    assert all("value" in a for a in answers)


def test_the_generated_portfolios_reach_the_hard_cases() -> None:
    """A sweep of easy inputs proves little. No solution, binding limits and a singular matrix have to occur."""
    rng = random.Random(20261227)  # noqa: S311 - reproducible inputs
    found = [oracles.solved(adapters.choice(rng)) for _ in range(120)]
    states = {f["computationStatus"] for f in found}
    binding = [f for f in found if f["constraintReport"] and any(r["binding"] for r in f["constraintReport"])]
    flat = [f for f in found if f["weights"] and f["effectiveVariance"]["numerator"] == "0"]
    assert states == {"optimal", "infeasible"}
    assert len(binding) > 20
    assert flat


def test_a_plausible_portfolio_that_is_not_the_best_is_refused() -> None:
    """Moves one billionth of the capital, and recalculates every figure. Only the optimality conditions see it."""
    case = of("GF-M02/portfolio")[0]
    value = case["input"]
    good = oracles.solved(value)
    assert adapters._certified(value, good)
    off = deepcopy(good)
    step = Fraction(1, 10**9)
    for row, sign in zip(off["weights"], (1, -1), strict=False):
        moved = adapters._q(row["weight"]) + sign * step
        row["weight"] = {"numerator": str(moved.numerator), "denominator": str(moved.denominator)}
    assert not adapters._certified(value, off)
    assert not adapters._certified(value, {**good, "volatility": "0.5"})


# ---------------------------------------------------------------- evidence


class Pinned(catalogue.ReferenceEngine):
    """Stands in for the product's kernels, so that the rules can be tested without a checkout."""

    authority = "product_kernel"

    def __init__(self) -> None:
        super().__init__()
        self.digest = digest(KERNELS)


KERNELS = {"kernel": "a" * 64}
RUNWAY = ITEMS["GF-M38/runway"]
REPORT = evaluate(RUNWAY, Pinned(), catalogue.dataset(RUNWAY))


def _bind(report: Json, **change: Any) -> Json:
    given: Json = {"commit": "b" * 40, "kernels": KERNELS, **change}
    return evidence.bind([report], [RUNWAY], **given)


def _resealed(change: Callable[[Json], Any]) -> Json:
    out = deepcopy(REPORT)
    del out["digest"]
    change(out)
    return {**out, "digest": digest(out)}


def test_complete_evidence_names_everything_it_rests_on_and_qualifies_nothing() -> None:
    held = _bind(REPORT)
    row = held["capabilities"][0]
    assert (held["state"], held["qualified"], row["refused"]) == ("verified_synthetic", False, [])
    assert held["source"] == {"repository": "GenerativeFinance/gefi", "commit": "b" * 40, "kernels": KERNELS}
    assert row["cases"] > row["with_hand_value"] > 50
    assert "independent_review_of_expected_values" in held["unresolved"]
    assert _bind(REPORT) == held


REFUSED: list[tuple[str, Callable[[Json], Any]]] = [
    ("schema", lambda r: r.update(schema="other")),
    ("other_capability", lambda r: r.update(capability_digest="0" * 64)),
    ("engine_not_the_pinned_product", lambda r: r["engine"].update(authority="unpinned")),
    ("engine_is_its_own_oracle", lambda r: r["oracles"][0].update(digest=r["engine"]["digest"])),
    ("oracle_missing", lambda r: r["oracles"].pop()),
    ("no_case_with_a_hand_value", lambda r: [c.update(oracle="reference") for c in r["cases"]]),
    ("oracles_disagree", lambda r: r["cases"][0].update(oracle_disputed=True)),
    ("case_failed", lambda r: r["cases"][0].update(state="failed")),
    ("relation_failed", lambda r: r["stress"][0].update(state="failed")),
    ("relation_not_exercised", lambda r: r["stress"][0].update(state="not_exercised")),
    ("relation_missing", lambda r: r["stress"].pop()),
    ("contaminated", lambda r: r["dataset"].update(contamination=["written_from_the_kernel"])),
    ("not_synthetic", lambda r: r["dataset"].update(origin="customer")),
    ("not_passed", lambda r: r.update(state="inconclusive")),
    ("engine_of_another_commit", lambda r: r["engine"].update(digest="1" * 64)),
]


@pytest.mark.parametrize(("reason", "change"), REFUSED)
def test_incomplete_or_contaminated_evidence_is_refused(reason: str, change: Callable[[Json], Any]) -> None:
    held = _bind(_resealed(change))
    assert (held["state"], reason in held["capabilities"][0]["refused"]) == ("refused", True)


def test_missing_altered_and_unasked_reports_are_refused() -> None:
    assert _bind({**REPORT, "state": "failed"})["capabilities"][0]["refused"][0] == "report_altered"
    alone: Json = {"commit": "b" * 40, "kernels": KERNELS}
    assert evidence.bind([], [RUNWAY], **alone)["capabilities"][0]["refused"] == ["report_missing"]
    assert evidence.bind([REPORT], [], **alone)["capabilities"][0]["refused"] == ["capability_not_asked_for"]
    assert evidence.bind([], [], **alone)["state"] == "refused"


def test_contaminated_cases_are_marked_by_whoever_brings_them() -> None:
    data = replace(catalogue.dataset(RUNWAY), contamination=("written_from_the_kernel",))
    report = evaluate(RUNWAY, Pinned(), data)
    assert report["state"] == "passed"  # they still show that nothing broke
    assert _bind(report)["capabilities"][0]["refused"] == ["contaminated"]

"""Expected credit loss and the debt schedule in the shared evaluation. Everything here is synthetic."""

from __future__ import annotations

import random
from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from itertools import pairwise
from typing import Any

import pytest

from gefi_model.evaluation import catalogue, credit
from gefi_model.evaluation.canonical import load
from gefi_model.evaluation.capability import evaluate, whole
from gefi_model.evaluation.derivation import oracles

Json = dict[str, Any]
ITEMS = {c.model: c for c in catalogue.CAPABILITIES if c.model in ("GF-M81", "GF-M48")}
LOSS, DEBT = ITEMS["GF-M81"], ITEMS["GF-M48"]


def test_a_whole_number_of_any_length_is_read() -> None:
    long = 7 * 10**9_000 + 123
    text = f"7{'0' * 8_997}123"
    assert (whole(text), whole(f"-{text}")) == (long, -long)
    assert [whole(t) for t in ("0", "-12", "1" + "0" * 4_000)] == [0, -12, 10**4_000]


def test_a_model_that_fails_is_named_and_gives_no_evidence() -> None:
    out = catalogue.run(catalogue.ReferenceEngine())
    assert LOSS.key in out["held_back"]
    assert LOSS.key not in {r["capability"] for r in out["reports"]}
    assert LOSS not in catalogue.ACCEPTED
    assert DEBT in catalogue.ACCEPTED
    assert set(catalogue.HELD_BACK) < {c.key for c in catalogue.CAPABILITIES}


def _answers(change: Callable[[Json], Any]) -> catalogue.ReferenceEngine:
    def edit(name: str, value: Json, answer: Json) -> Json:
        out = deepcopy(answer)
        if "value" in out:
            change(out["value"])
        return out

    return catalogue.ReferenceEngine(edit, "changed")


def _cent(row: Json, key: str) -> None:
    row[key] = str(int(row[key]) + 1)


def _other_kind(out: Json) -> None:
    moved = out["bridge"]["movements"]
    if "remeasurement" in moved:
        moved["new_exposures"] = str(int(moved.pop("remeasurement")) + int(moved.get("new_exposures", 0)))


LIES: dict[str, tuple[Any, Callable[[Json], Any]]] = {
    "allowance_one_cent_high": (LOSS, lambda o: _cent(o["exposures"][0], "allowanceMinor")),
    "total_one_cent_high": (LOSS, lambda o: _cent(o, "allowanceMinor")),
    "movement_in_the_wrong_kind": (LOSS, _other_kind),
    "residual_hidden": (LOSS, lambda o: _cent(o["bridge"], "residualMinor")),
    "interest_one_cent_high": (DEBT, lambda o: _cent(o["periods"][0]["facilities"][0], "accruedInterestMinor")),
    "cash_one_cent_high": (DEBT, lambda o: _cent(o["periods"][-1], "closingCashMinor")),
    "shortfall_one_cent_high": (DEBT, lambda o: _cent(o["periods"][0], "fundingShortfallMinor")),
    "due_later": (DEBT, lambda o: o["periods"][0]["remainingMaturityConcentrationMinor"].update({"2099-01-01": "1"})),
}


@pytest.mark.parametrize("name", sorted(LIES))
def test_one_wrong_figure_is_seen(name: str) -> None:
    item, change = LIES[name]
    data = catalogue.dataset(item, sweep=20)
    assert evaluate(item, _answers(lambda out: None), data)["state"] == "passed"
    assert evaluate(item, _answers(change), data)["state"] == "failed"


def test_the_generated_exposures_reach_the_hard_cases() -> None:
    rng = random.Random(20261227)  # noqa: S311 - reproducible inputs
    values = [credit.loss(rng) for _ in range(150)]
    found = [oracles.SECOND["GF-M81/expected-loss"](v) for v in values]
    rows = [r for f in found for r in f["exposures"]]
    kinds = {k for f in found for k in f["bridge"]["movements"]}
    assert {r["stage"] for r in rows} == {None, 1, 2, 3}
    assert {x for r in rows for x in r["stageReasons"] or ()} >= {"lifetime_pd_ratio", "days_past_due_backstop"}
    assert {"new_exposures", "derecognised", "remeasurement"} < kinds
    assert sum(k.startswith("transfer_stage_") for k in kinds) >= 4
    pairs = [
        (e, r) for v, f in zip(values, found, strict=True) for e, r in zip(v["exposures"], f["exposures"], strict=True)
    ]
    shorter = [r for e, r in pairs if r["stage"] == 1 and r["horizonPeriods"] < len(e["eadMinor"])]
    assert len(shorter) > 10  # where one year and the whole life differ


def test_the_generated_loans_reach_the_hard_cases() -> None:
    rng = random.Random(20261227)  # noqa: S311 - reproducible inputs
    values = [credit.debt(rng) for _ in range(150)]
    found = [oracles.SECOND["GF-M48/schedule"](v) for v in values]
    periods = [p for f in found for p in f["periods"]]
    rows = [r for p in periods for r in p["facilities"]]
    assert {f["computationStatus"] for f in found} == {"computed", "blocked"}
    assert sum(len(r["segments"]) > 1 for r in rows) > 20
    assert sum(r["deniedDrawMinor"] != "0" for r in rows) > 20
    assert sum(r["annualizedAccrualCost"]["status"] == "undefined" for r in rows) > 5
    assert sum(any(s["effectiveRatePpm"] == 0 for s in r["segments"]) for r in rows) > 0
    bound = [
        r
        for v, f in zip(values, found, strict=True)
        for p in f["periods"]
        for r in p["facilities"]
        if v["sweepPpm"] and v["reserveCashMinor"] != "0" and r["sweepPrincipalPaidMinor"] != "0"
    ]
    assert len(bound) > 10  # a sweep beside a reserve


def test_later_figures_do_not_change_an_earlier_period() -> None:
    """Point in time: whatever happens after a period, its own figures stay as they were."""
    rng = random.Random(5)  # noqa: S311 - reproducible inputs
    seen = 0
    for _ in range(60):
        value = credit.debt(rng)
        whole_run = oracles.SECOND["GF-M48/schedule"](value)
        if len(whole_run["periods"]) < 2:
            continue
        changed = deepcopy(value)
        last = changed["periods"][len(whole_run["periods"]) - 1]
        last["operatingCashFlowMinor"] = str(int(last["operatingCashFlowMinor"]) + 12_345)
        for loan in changed["facilities"]:
            for quote in loan["ratePath"]:
                quote["referenceRatePpm"] += 10_000 if quote["effectiveDate"] >= last["startDate"] else 0
        after = oracles.SECOND["GF-M48/schedule"](changed)
        assert after["periods"][: len(whole_run["periods"]) - 1] == whole_run["periods"][:-1]
        seen += after["periods"] != whole_run["periods"]
    assert seen > 20


def test_more_weight_on_the_worse_future_never_lowers_the_loss() -> None:
    """Sensitivity to the scenario weights. The loss lies between its scenarios and moves in a straight line."""
    case = next(c for c in load(catalogue._DERIVED[-1])["cases"] if c["case_id"].startswith("E-01"))
    value = deepcopy(case["input"])
    exposure = value["exposures"][0]
    life = len(exposure["eadMinor"])
    exposure["marginalPd"] = {"mild": ["0.01"] * life, "hard": ["0.05"] * life}
    exposure["lgd"] = {"mild": ["0.4"] * life, "hard": ["0.6"] * life}
    levels = []
    for tenth in range(11):
        heavy, light = ("1", "0") if tenth == 10 else (f"0.{tenth}", "1" if tenth == 0 else f"0.{10 - tenth}")
        value["scenarios"] = [{"id": "mild", "weight": light}, {"id": "hard", "weight": heavy}]
        exact = oracles.SECOND["GF-M81/expected-loss"](value)["exactWeightedEcl"]
        levels.append(Fraction(int(exact["numerator"]), int(exact["denominator"])))
    steps = {b - a for a, b in pairwise(levels)}
    assert len(steps) == 1
    assert steps.pop() > 0

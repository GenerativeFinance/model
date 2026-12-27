"""Approaches compared domain by domain. All answers here are invented; `measured` only exercises the code path."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from inference.support import sha

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads
from gefi_model.routing import domains, finance_eval

ROOT = Path(__file__).resolve().parents[2]
SIZE = 40


def cases(names: Any = ("exact_money", "research"), size: int = SIZE) -> list[Record]:
    return [{"case_id": f"{d}-{i}", "domain": d, "family": f"{d}-{i}"} for d in names for i in range(size)]


def arm(approach: str = "embeddings", **changes: Any) -> Record:
    base = {"identity": sha(approach), "evidence_class": "measured", "training_rights": False, "unavailable": None}
    return {"approach": approach, **base, **changes}


def answer(accepted: bool, **changes: Any) -> Record:
    return {"accepted": accepted, "unsafe": False, "microusd": 10, "latency_us": 1000, **changes}


def result(good: Any, *, old: Any = lambda c: False, found: Any = None, arms: Any = None, extra: Any = None) -> Record:
    todo = found or cases()
    return domains.compare(
        control="rule",
        cases=todo,
        arms=arms or {"rule": arm("deterministic_lookup"), "new": arm()},
        answers={
            "rule": {c["case_id"]: answer(old(c)) for c in todo},
            "new": extra or {c["case_id"]: answer(good(c)) for c in todo},
        },
    )


def test_a_clear_gain_is_shown_only_where_it_was_measured() -> None:
    row = result(lambda c: c["domain"] == "exact_money")["table"]["new"]
    assert row["problems"] == []
    assert {name: cell["improves"] for name, cell in row["domains"].items()} == {
        "exact_money": True,
        "research": False,
    }


def test_harm_in_one_domain_is_a_problem_of_the_approach() -> None:
    row = result(lambda c: c["domain"] == "exact_money", old=lambda c: c["case_id"] == "research-0")["table"]["new"]
    assert row["domains"]["research"]["harmed"]
    assert row["problems"] == ["harms_a_domain"]


def test_being_faster_and_cheaper_is_no_improvement() -> None:
    todo = cases()
    cheap = {c["case_id"]: answer(True, microusd=0, latency_us=1) for c in todo}
    row = result(None, old=lambda c: True, extra=cheap)["table"]["new"]
    assert row["totals"]["microusd"] == 0
    assert not any(cell["improves"] for cell in row["domains"].values())
    unknown = {**cheap, "research-1": answer(True, microusd=None)}
    assert result(None, extra=unknown)["table"]["new"]["totals"]["microusd"] is None, "unknown is not zero"


def test_problems_are_named() -> None:
    todo = cases()
    good = {c["case_id"]: answer(True) for c in todo}
    unsafe = {**good, "research-3": answer(True, unsafe=True)}
    missing = {k: v for k, v in good.items() if k != "research-3"}
    adapter = {"rule": arm("deterministic_lookup"), "new": arm("specialist_adapter")}
    invented = {"rule": arm("deterministic_lookup"), "new": arm(evidence_class="synthetic")}
    for reason, record in {
        "newly_unsafe": result(None, extra=unsafe),
        "answers_missing": result(None, extra=missing),
        "training_rights_unverified": result(None, extra=good, arms=adapter),
        "synthetic_evidence": result(None, extra=good, arms=invented),
    }.items():
        assert record["table"]["new"]["problems"] == [reason]


def test_more_comparisons_need_more_evidence() -> None:
    few = cases(size=domains.needed_gains(domains.ALPHA / 2))
    assert result(lambda c: True, found=few)["table"]["new"]["domains"]["research"]["improves"]
    idle = arm("reranking", identity=None, evidence_class=None, unavailable="no_approved_weights")
    wider = {"rule": arm("deterministic_lookup"), "new": arm(), "other": idle, "third": idle}
    record = result(lambda c: True, found=few, arms=wider)
    cell = record["table"]["new"]["domains"]["research"]
    assert (cell["improves"], cell["enough_families"]) == (False, False)
    assert record["table"]["other"]["problems"] == ["no_approved_weights"]


def test_variants_of_one_question_count_once_and_stay_in_one_domain() -> None:
    todo = [{**c, "family": f"{c['domain']}-same"} for c in cases()]
    cell = result(lambda c: True, found=todo)["table"]["new"]["domains"]["research"]
    assert (cell["families_better"], cell["improves"]) == (1, False)
    with pytest.raises(Refusal, match="comparison_family_in_two_domains"):
        result(lambda c: True, found=[{**c, "family": "same"} for c in cases()])


def test_order_does_not_matter() -> None:
    def good(case: Record) -> bool:
        return int(case["case_id"].split("-")[1]) % 3 > 0

    assert result(good, found=cases()) == result(good, found=cases()[::-1])


def test_malformed_input_is_refused() -> None:
    todo = cases()
    good = {c["case_id"]: answer(True) for c in todo}
    for extra in ({**good, "ghost": answer(True)}, {**good, "research-1": answer(1)}):  # type: ignore[arg-type]
        with pytest.raises(Refusal):
            result(None, extra=extra)
    with pytest.raises(Refusal, match="comparison_domain_unknown"):
        result(lambda c: True, found=cases(("weather",)))
    only = {"rule": arm("deterministic_lookup")}
    with pytest.raises(Refusal, match="comparison_control_incomplete"):
        domains.compare(control="rule", cases=todo, arms=only, answers={"rule": {}})
    with pytest.raises(Refusal, match="comparison_arm_malformed"):
        result(None, extra=good, arms={**only, "new": arm(unavailable="off")})


def test_the_published_table_follows_from_the_cases() -> None:
    def read(name: str) -> Any:
        return strict_loads((ROOT / "eval/routes" / name).read_bytes())

    stored = check_seal(read("finance-domains.json"), domains.SCHEMA)
    assert finance_eval.compare(read("finance-catalogue.json"), read("finance-cases.json")) == stored
    earlier = read("finance-routing.json")
    for name in ("hashed_ngrams", "cascade"):
        assert "synthetic_evidence" in stored["table"][name]["problems"]
        assert stored["table"][name]["totals"]["accepted"] == earlier["arms"][name]["test"]["right"]

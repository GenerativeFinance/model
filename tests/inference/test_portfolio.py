"""Go or no-go per approach and domain. All answers here are invented; `measured` only exercises the code path."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from inference.support import sha

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads
from gefi_model.routing import finance_eval, portfolio

ROOT = Path(__file__).resolve().parents[2]
AT, LATER = "2026-12-26T00:00:00Z", "2027-01-26T00:00:00Z"
SIZE = 40


def cases(domains: Any = ("money", "research"), size: int = SIZE) -> list[Record]:
    return [{"case_id": f"{d}-{i}", "domain": d, "family": f"{d}-{i}"} for d in domains for i in range(size)]


def arm(approach: str = "embeddings", **changes: Any) -> Record:
    base = {"identity": sha(approach), "evidence_class": "measured", "training_rights": False, "unavailable": None}
    return {"approach": approach, **base, **changes}


def answer(accepted: bool, **changes: Any) -> Record:
    return {"accepted": accepted, "unsafe": False, "microusd": 10, "latency_us": 1000, **changes}


def decide(good: Any, *, old: Any = lambda c: False, found: Any = None, arms: Any = None, extra: Any = None) -> Record:
    todo = found or cases()
    return portfolio.decide(
        control="rule",
        cases=todo,
        arms=arms or {"rule": arm("deterministic_lookup"), "new": arm()},
        answers={
            "rule": {c["case_id"]: answer(old(c)) for c in todo},
            "new": extra or {c["case_id"]: answer(good(c)) for c in todo},
        },
        decided_at=AT,
    )


IDS = {"new": sha("embeddings")}


def test_a_clear_measured_gain_is_a_go_only_where_it_was_shown() -> None:
    record = decide(lambda c: c["domain"] == "money")
    assert record["table"]["new"]["domains"]["money"]["decision"] == "go"
    assert record["table"]["new"]["domains"]["research"]["reasons"] == ["no_proven_improvement"]
    assert portfolio.serving(record, "money", identities=IDS, now=LATER) == ("new", "go")
    assert portfolio.serving(record, "research", identities=IDS, now=LATER) == ("rule", "no_go")
    assert portfolio.serving(record, "unheard-of", identities=IDS, now=LATER) == ("rule", "no_go")


def test_harm_in_one_domain_blocks_the_other() -> None:
    record = decide(lambda c: c["domain"] == "money", old=lambda c: c["case_id"] == "research-0")
    row = record["table"]["new"]
    assert row["harmed_domains"] == ["research"]
    assert row["domains"]["money"]["improves"] is True
    assert row["domains"]["money"]["reasons"] == ["negative_transfer"]


def test_being_faster_and_cheaper_is_not_a_reason() -> None:
    todo = cases()
    record = decide(
        None, old=lambda c: True, extra={c["case_id"]: answer(True, microusd=0, latency_us=1) for c in todo}
    )
    assert record["table"]["new"]["totals"]["microusd"] == 0
    assert record["table"]["new"]["decision"] == "no_go"


def test_blocking_reasons() -> None:
    todo = cases()
    good = {c["case_id"]: answer(True) for c in todo}
    unsafe = {**good, "money-3": answer(True, unsafe=True)}
    missing = {k: v for k, v in good.items() if k != "money-3"}
    adapter = {"rule": arm("deterministic_lookup"), "new": arm("specialist_adapter")}
    invented = {"rule": arm("deterministic_lookup"), "new": arm(evidence_class="synthetic")}
    for reason, record in {
        "newly_unsafe": decide(None, extra=unsafe),
        "answers_missing": decide(None, extra=missing),
        "training_rights_unverified": decide(None, extra=good, arms=adapter),
        "synthetic_evidence": decide(None, extra=good, arms=invented),
    }.items():
        assert record["table"]["new"]["reasons"] == [reason]
        assert record["table"]["new"]["decision"] == "no_go"
    adapter["new"]["training_rights"] = True
    assert decide(None, extra=good, arms=adapter)["table"]["new"]["decision"] == "go"


def test_more_comparisons_need_more_evidence() -> None:
    few = cases(size=portfolio.needed_gains(portfolio.ALPHA / 2))
    assert decide(lambda c: True, found=few)["table"]["new"]["decision"] == "go"
    idle = arm("reranking", identity=None, evidence_class=None, unavailable="no_approved_weights")
    wider = {"rule": arm("deterministic_lookup"), "new": arm(), "other": idle, "third": idle}
    record = decide(lambda c: True, found=few, arms=wider)
    assert record["table"]["new"]["domains"]["money"]["reasons"] == ["too_few_cases"]
    assert record["table"]["other"]["reasons"] == ["no_approved_weights"]


def test_variants_of_one_question_count_once_and_stay_in_one_domain() -> None:
    todo = [{**c, "family": f"{c['domain']}-same"} for c in cases()]
    record = decide(lambda c: True, found=todo)
    assert record["table"]["new"]["domains"]["money"]["gained"] == 1
    assert record["table"]["new"]["decision"] == "no_go"
    with pytest.raises(Refusal, match="portfolio_family_in_two_domains"):
        decide(lambda c: True, found=[{**c, "family": "same"} for c in cases()])


def test_an_old_decision_or_another_model_falls_back() -> None:
    record = decide(lambda c: True)
    other = {"new": sha("retrained")}
    assert portfolio.serving(record, "money", identities=other, now=LATER) == ("rule", "model_changed")
    late = portfolio.serving(record, "money", identities=IDS, now="2027-04-01T00:00:00Z")
    assert late == ("rule", "decision_expired")
    assert portfolio.serving(record, "money", identities={}, now=LATER) == ("rule", "model_changed")
    assert portfolio.serving(record, "money", identities=IDS, now="2026-12-25T00:00:00Z")[1] == "decision_expired"
    with pytest.raises(Refusal):
        portfolio.serving({**record, "valid_until": "2099-01-01T00:00:00Z"}, "money", identities=IDS, now=LATER)


def test_order_does_not_matter() -> None:
    def good(case: Record) -> bool:
        return int(case["case_id"].split("-")[1]) % 3 > 0

    assert decide(good, found=cases()) == decide(good, found=cases()[::-1])


def test_malformed_input_is_refused() -> None:
    todo = cases()
    good = {c["case_id"]: answer(True) for c in todo}
    for extra in ({**good, "ghost": answer(True)}, {**good, "money-1": answer(1)}):  # type: ignore[arg-type]
        with pytest.raises(Refusal):
            decide(None, extra=extra)
    with pytest.raises(Refusal, match="portfolio_control_incomplete"):
        portfolio.decide(
            control="rule",
            cases=todo,
            arms={"rule": arm("deterministic_lookup")},
            answers={"rule": {}},
            decided_at=AT,
        )
    with pytest.raises(Refusal, match="portfolio_arm_malformed"):
        decide(None, extra=good, arms={"rule": arm("deterministic_lookup"), "new": arm(unavailable="off")})


def test_the_published_table_follows_from_the_cases_and_changes_nothing() -> None:
    def read(name: str) -> Any:
        return strict_loads((ROOT / "eval/routes" / name).read_bytes())

    stored = check_seal(read("portfolio.json"), portfolio.SCHEMA)
    rebuilt = finance_eval.compare(
        read("finance-catalogue.json"), read("finance-cases.json"), decided_at=stored["decided_at"]
    )
    assert rebuilt == stored
    assert {row["decision"] for row in stored["table"].values()} == {"no_go"}
    earlier = read("finance-routing.json")
    for name in ("hashed_ngrams", "cascade"):
        assert stored["table"][name]["totals"]["accepted"] == earlier["arms"][name]["test"]["right"]

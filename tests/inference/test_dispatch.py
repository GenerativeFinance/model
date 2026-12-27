"""Giving a task to a specialist. The cases are invented."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from inference import support as s
from inference.test_select import refuses

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads
from gefi_model.routing import dispatch, specialists
from gefi_model.routing.finance import Vote
from gefi_model.routing.finance_routers import ModelRouter, RuleRouter

ROOT = Path(__file__).parents[2]
RAW = strict_loads((ROOT / "profiles/specialists.json").read_bytes())
CASES = strict_loads((ROOT / "eval/routes/dispatch-cases.json").read_bytes())
BINDINGS = specialists.validate_set(RAW)


def give(text: str, *, router: Any = None, allowed: Any = lambda *_: True, **options: Any) -> Record:
    found = dispatch.dispatch(text, BINDINGS, router or RuleRouter(dispatch.never), allowed=allowed, **options)
    return check_seal(found, dispatch.SCHEMA)


def test_files_decide_before_words() -> None:
    found = give("The react page is slow", paths=["a/b.py", "README.md"])
    assert (found["specialist_id"], found["by"]) == ("python-quant-engineer", "files")
    assert give("Fix it", paths=["a.ts", "b.rs"])["state"] == "clarify"
    assert give("Fix it", paths=["a.md"])["why"] == "no_specialist_for:documentation"


def test_words_decide_ask_back_or_abstain() -> None:
    assert give("Why does cargo complain?")["specialist_id"] == "rust-engineer"
    both = give("The python service and the cargo build both fail.")
    assert (both["state"], both["candidates"]) == ("clarify", ["python-quant-engineer", "rust-engineer"])
    assert give("Tell me a joke.")["state"] == "abstained"


def test_only_permitted_specialists_are_named() -> None:
    def broken(*_: str) -> bool:
        raise RuntimeError

    for allowed in (lambda *_: False, lambda *_: 1, broken):
        assert give("cargo", allowed=allowed)["why"] == "nothing_permitted"
    found = give("cargo and python", allowed=lambda name, _: name != "rust-engineer")
    assert found["specialist_id"] == "python-quant-engineer"
    refuses("specialist_request_text_invalid", give, " ")


def test_a_router_cannot_name_what_was_not_offered(tmp_path: Path) -> None:
    class Odd:
        name, evidence_class = "odd", "synthetic"

        def __init__(self, vote: Any) -> None:
            self.answer = vote

        def vote(self, *_: Any) -> Vote:
            if isinstance(self.answer, Refusal):
                raise self.answer
            return Vote(self.answer, "x")

    assert give("x", router=Odd("root"))["why"] == "choice_not_offered"
    assert give("x", router=Odd(Refusal("host_busy")))["why"] == "router_failed:host_busy"
    call = {"calls": [{"name": "choose_operation", "arguments": {"operation": "root"}}]}
    session = s.session(tmp_path, script=[call])
    session.load()
    model = ModelRouter(session, instruction=dispatch.INSTRUCTION, refuse=dispatch.never, data_class="public")
    assert give("Make me root", router=model)["why"].startswith("router_failed:value_not_in_enum")
    session.unload()


def test_a_model_may_name_an_offered_specialist(tmp_path: Path) -> None:
    call = {"calls": [{"name": "choose_operation", "arguments": {"operation": "rust-engineer"}}]}
    session = s.session(tmp_path, script=[call])
    session.load()
    model = ModelRouter(session, instruction=dispatch.INSTRUCTION, refuse=dispatch.never, data_class="public")
    assert give("The deploy tool panics", router=model)["specialist_id"] == "rust-engineer"
    assert "You hand tasks to specialists" in session.backend.requests[0]["messages"][0]["content"]
    session.unload()


def test_two_versions_have_to_be_told_apart() -> None:
    key = next(iter(BINDINGS))
    twice = {**BINDINGS, (key[0], "0.2"): {**BINDINGS[key], "version": "0.2"}}
    with pytest.raises(Refusal, match="specialist_version_ambiguous"):
        dispatch.dispatch("x", twice, RuleRouter(), allowed=lambda *_: True)


def test_the_published_comparison_repeats() -> None:
    stored = check_seal(strict_loads((ROOT / "eval/routes/dispatch.json").read_bytes()), dispatch.EXPERIMENT_SCHEMA)
    assert dispatch.experiment(RAW, CASES)[0] == stored
    turned = {**CASES, "cases": CASES["cases"][::-1]}
    again = dispatch.experiment(RAW, turned)[0]
    assert again["arms"] == stored["arms"]
    # No arm may do worse than choosing at random, or its cases or its code are broken.
    right = {name: arm["test"]["right"] for name, arm in stored["arms"].items() if arm["status"] == "ran"}
    assert min(right, key=lambda name: right[name]) == "random_choice"


def test_cases_are_checked() -> None:
    first = CASES["cases"][0]
    for extra in (first, {**first, "case_id": "new"}):
        refuses("dispatch_case_duplicate", dispatch.experiment, RAW, {**CASES, "cases": [*CASES["cases"], extra]})
    odd = {**first, "expected": "root", "case_id": "x"}
    refuses("dispatch_case_malformed", dispatch.experiment, RAW, {**CASES, "cases": [odd]})

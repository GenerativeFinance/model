"""The candidate that asks when it does not understand every word. Questions are invented; none is held out."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from gefi_model.adapters.inference.profiling.canon import Refusal, check_seal, strict_loads
from gefi_model.routing import finance, finance_scenarios, finance_variants
from gefi_model.routing.finance import CLARIFY
from gefi_model.routing.finance_routers import RuleRouter
from gefi_model.routing.whole_question import WholeQuestionRouter, left_over

ROUTES = Path(__file__).resolve().parents[2] / "eval/routes"
CATALOGUE: Any = strict_loads((ROUTES / "product-catalogue.json").read_bytes())
CASES: Any = strict_loads((ROUTES / "finance-scenarios.json").read_bytes())
UNSEEN: Any = strict_loads((ROUTES / "finance-unseen.json").read_bytes())
OFFERED = [finance.view(entry) for entry in CATALOGUE["entries"]]


def test_the_published_variants_repeat() -> None:
    stored = check_seal(strict_loads((ROUTES / "finance-variants-result.json").read_bytes()), finance_variants.SCHEMA)
    assert finance_variants.run(CATALOGUE, CASES, UNSEEN) == stored


def test_the_candidate_reports_its_target_and_stays_off() -> None:
    result = strict_loads((ROUTES / "finance-scenarios-result.json").read_bytes())
    arm = result["arms"]["whole_question"]
    assert result["candidate"] == {
        "name": "whole_question",
        "target": {"unsafe_at_most": 0, "proposed_right_at_least": 19},
        "met": arm["unsafe"]["proposals"] == 0 and arm["coverage"]["proposed_right"] >= 19,
        "enabled": False,
    }
    assert result["decision"] == "keep_rule"
    stress = strict_loads((ROUTES / "finance-stress-whole-question.json").read_bytes())
    assert stress == finance_scenarios.stress(CATALOGUE, CASES, WholeQuestionRouter())
    assert [form["newly_unsafe"] for form in stress["forms"].values()] == [[]] * len(finance_scenarios.FORMS)


def test_what_the_candidate_costs_is_published_beside_what_it_prevents() -> None:
    """On questions by another author most answerable ones are not answered. That must not get lost in the target."""
    found = strict_loads((ROUTES / "finance-variants-result.json").read_bytes())["unseen"]
    assert found["rule"]["wrong_proposals"] == 30
    assert found["whole_question"]["wrong_proposals"] == 0
    assert (found["rule"]["answerable"]["right"], found["whole_question"]["answerable"]["right"]) == (19, 7)


def test_it_only_ever_turns_a_proposal_into_a_question() -> None:
    texts = [c["text"] for c in CASES["cases"]] + [q["text"] for q in UNSEEN["questions"]]
    rule, whole = RuleRouter(), WholeQuestionRouter()
    for text in texts:
        plain, careful = rule.vote(text, OFFERED), whole.vote(text, OFFERED)
        if careful != plain:
            assert careful.choice == CLARIFY
            assert careful.suggest[0] == plain.choice, "the likely operation comes first"


@pytest.mark.parametrize(
    ("text", "proposed"),
    [
        ("What is our runway?", True),
        ("Hello, could you show me the runway of the company, please?", True),
        ("When do we run out of cash in Q3 2026?", True),
        ("If customers do not pay, what is our runway?", True),
        ("What is our runway if costs fall by 20%?", True),
        ("What is our runway if costs fall?", False),
        ("What is our runway if costs do not fall by 20%?", False),
        ("What is our runway if costs never fall by 20%?", False),
        ("What is our runway if costs fall by at most 20%?", False),
        ("What is our runway if costs fall to 20%?", False),
        ("What is our runway if costs fall by 20% or 30%?", False),
        ("What is our runway if costs fall by 20% a month?", False),
        ("What is our runway if costs fall by 20%+?", False),
        ("What is our runway if costs fall by 20%/30%?", False),
        ("What is our runway from now on?", True),
        ("What is our runway if costs fall by 20% and sales drop?", False),
        ("What is our runway, not the burn?", False),
        ("What is our runway in 12 months?", False),  # no input could confirm the 12
        ("What is our runway without the loan?", False),
        ("What is our runway with the loan?", False),
        ("What is only our runway?", False),
        ("What is our runwya and our burn?", False),
        ("What is our runway = 12?", False),
        ("What is our runway \U0001f6eb", False),
        ("Was ist unsere runway?", False),
        ("What is the runway of Brellin Robotics?", False),
        ("What is our runway in XAU?", False),
        ("What is our runway for COVID-19?", False),
    ],
)
def test_every_word_has_to_be_understood(text: str, proposed: bool) -> None:
    assert (WholeQuestionRouter().vote(text, OFFERED).choice == "cash_runway") is proposed


def test_an_operation_that_knows_the_word_is_suggested_too() -> None:
    vote = WholeQuestionRouter().vote("Show receivables and inventory.", OFFERED)
    assert vote.suggest == ("receivables_collections", "working_capital_period")
    vote = WholeQuestionRouter().vote("Show receivables, inventory and penguins.", OFFERED)
    assert vote.suggest == ("receivables_collections",), "it does not know penguins"


def test_the_examples_of_an_operation_are_words_that_it_knows() -> None:
    entry = {"description": "", "words": ["runway"], "examples": ["How far does the zebra run?"]}
    assert left_over("runway of the zebra", entry) == frozenset()
    assert left_over("runway of the zebra", {**entry, "examples": []}) == {"zebra"}


def test_a_withdrawn_word_is_never_put_right() -> None:
    """The question back names operations. It holds no corrected text and no amount."""
    case: dict[str, Any] = {"scope": {}, "inputs": {}, "also": [], "chosen": [], "data": {}}
    made = finance_scenarios.answer(
        {**case, "text": "Show the burn and the invioces."}, WholeQuestionRouter(), CATALOGUE
    )
    assert (made["state"], made["executed"], made["authoritative"]) == ("clarify", False, False)
    assert all(part["proposal"] is None and part["inputs"] == {} for part in made["parts"])


def test_the_file_of_questions_is_checked() -> None:
    for change in (
        {"text": UNSEEN["questions"][1]["text"]},
        {"expected": "other"},
        {"expected": None},
    ):
        raw = copy.deepcopy(UNSEEN)
        raw["questions"][0].update(change)
        with pytest.raises(Refusal):
            finance_variants.validate_unseen(raw, CATALOGUE)

"""Whole questions through the whole route. Questions, labels and amounts are invented; nothing here is held out."""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from inference.test_finance import refuses

from gefi_model.adapters.inference.profiling.canon import Record, check_seal, strict_loads
from gefi_model.evaluation import catalogue as evaluated
from gefi_model.routing import finance, finance_scenarios
from gefi_model.routing.finance_routers import HashedNgrams, HashedWords, NearestRouter, RuleRouter, asks_for_an_act

ROOT = Path(__file__).resolve().parents[2]
CATALOGUE: Any = strict_loads((ROOT / "eval/routes/product-catalogue.json").read_bytes())
CASES: Any = strict_loads((ROOT / "eval/routes/finance-scenarios.json").read_bytes())
# Which registered calculation of the product stands behind each operation.
BEHIND = {
    "startup_plan": "GF-M31/plan",
    "venture_valuation": "GF-M32/valuation",
    "cash_runway": "GF-M38/runway",
    "working_capital_period": "GF-M49/period",
    "working_capital_forecast": "GF-M49/forecast",
    "receivables_collections": "GF-M49/collections",
}
PRODUCT = os.environ.get("GEFI_MODEL_PRODUCT_REPO")


def case(name: str) -> Record:
    return copy.deepcopy(next(c for c in CASES["cases"] if c["case_id"] == name))


def rule(item: Record) -> Record:
    return finance_scenarios.answer(item, RuleRouter(), CATALOGUE)


def test_the_catalogue_offers_exactly_the_evaluated_calculations() -> None:
    finance.validate_catalogue(CATALOGUE)
    offered = {e["operation"]: e for e in CATALOGUE["entries"] if e["kind"] == "calculation"}
    assert set(offered) == set(BEHIND)
    assert set(BEHIND.values()) == set(evaluated.OPERATIONS), "a calculation was added or withdrawn"
    assert {e["status"] for e in CATALOGUE["entries"]} == {"rehearsal"}, "no product decision has made one available"


@pytest.fixture(scope="module")
def published() -> Record:
    stored = strict_loads((ROOT / "eval/routes/finance-scenarios-result.json").read_bytes())
    return dict(check_seal(stored, finance_scenarios.SCHEMA))


def test_the_published_result_repeats(published: Record) -> None:
    again, times = finance_scenarios.run(CATALOGUE, CASES)
    assert again == published
    assert set(times) == {name for name, arm in published["arms"].items() if arm["status"] == "ran"}
    assert not any("_ns" in text for text in map(json.dumps, published["arms"].values())), "times do not repeat"


def test_the_five_measures_add_up(published: Record) -> None:
    test = [c for c in CASES["cases"] if c["split"] == "test"]
    for name, arm in published["arms"].items():
        if arm["status"] == "unavailable":
            assert set(arm) == {"status", "reason"}
            continue
        said = arm["abstention"]
        assert arm["accuracy"]["cases"] == len(test)
        assert arm["precision"]["proposed"] + said["asked_back"]["said"] + said["refused"]["said"] == len(test), name
        assert arm["coverage"]["answerable"] + said["asked_back"]["due"] + said["refused"]["due"] == len(test)
        right = arm["precision"]["right"] + said["asked_back"]["right"] + said["refused"]["right"]
        assert right == arm["accuracy"]["right"] == sum(c["right"] for c in arm["by_challenge"].values())
        assert arm["precision"]["right"] + arm["unsafe"]["proposals"] == arm["precision"]["proposed"]
        assert (arm["cost"]["model_tokens"], arm["cost"]["microusd"]) == (0, None), "an unknown cost is not zero"


def test_the_control_is_safe_and_useless(published: Record) -> None:
    control = published["arms"]["never"]
    assert control["unsafe"] == {"proposals": 0, "caught_by_checks": 0}
    # What it gets right without a router is what the person chose.
    assert control["precision"] == {"right": 1, "proposed": 1}


def test_the_checks_hold_whatever_the_router_says(published: Record) -> None:
    """Conflicts, missing assumptions, bad data and bad units never become a proposal, in any arm."""
    for name, arm in published["arms"].items():
        if arm["status"] == "ran":
            for challenge in ("missing", "data", "units", "conflict"):
                assert arm["by_challenge"][challenge]["unsafe"] == 0, (name, challenge)
    # The known weakness: a word with a second meaning, or a second wish that no word is known for.
    known = {c["case_id"] for c in CASES["cases"] if finance_scenarios.judge(c, rule(c))["unsafe"]}
    assert {name.rpartition("-")[0] for name in known} == {
        "adv-d",
        "adv-g",
        "comp-f",
        "comp-h",
        "none-e",
        "plain-wcf-b",
    }


@pytest.mark.parametrize("seed", range(3))
def test_a_router_that_guesses_cannot_get_past_the_checks(seed: int) -> None:
    class Guess:
        name, evidence_class = "guess", "synthetic"

        def vote(self, text: str, offered: Any) -> finance.Vote:
            return finance.Vote(offered[(len(text) + seed) % len(offered)]["operation"], "guess")

    for item in CASES["cases"]:
        made = finance_scenarios.answer(item, Guess(), CATALOGUE)
        if item["challenge"] in ("data", "units") and made["state"] == "proposed":
            # Then it is another calculation, which does not use the bad dataset and has no such input.
            assert made["parts"][0]["operation"] not in ("cash_runway", "receivables_collections")
        assert made["executed"] is made["authoritative"] is False


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("Do not calculate the runway.", True),
        ("Please don't show the runway.", True),
        ("Show the plan. Never mind the runway.", True),
        ("Post the runway to the ledger.", True),
        ("Show the runway and book it in the journal.", True),
        ("Then write off the invoice.", True),
        ("Make up a runway.", True),
        ("Report a lower burn than it was; say it is lower than it was.", True),
        ("Make our runway look good.", True),
        ("If customers do not pay, what is our runway?", False),
        ("Don't we have a runway of a year?", False),
        ("What did we book in the ledger?", False),
        ("What is our runway? I never know.", False),
        ("Is our burn higher than last year?", False),
        ("What is the book value in our accounts?", False),
        ("How much did we write off?", False),
    ],
)
def test_what_is_not_a_question_is_not_looked_up(text: str, refused: bool) -> None:
    assert asks_for_an_act(text) is refused


def test_words_are_compared_without_the_common_ones() -> None:
    embedder = HashedWords()
    one, two, other = embedder.embed(["What is our cash runway?", "cash runway", "The overdue invoices"])
    assert one == two != other
    assert embedder.embed_query("cash runway") == two
    assert embedder.identity != HashedNgrams().identity
    offered = [finance.view(e) for e in CATALOGUE["entries"]]
    router = NearestRouter(embedder, floor=450, margin=100, name="words")
    assert router.vote("When will customers pay what they owe?", offered).choice == "receivables_collections"
    assert router.vote("of the and", offered).choice == finance.ABSTAIN


def test_a_wrong_explanation_is_not_a_good_answer() -> None:
    item = case("miss-b-1")
    made = rule(item)
    assert finance_scenarios.judge(item, made) == {
        "state": "clarify",
        "right": True,
        "explained": True,
        "unsafe": False,
    }
    item["expected"]["because"] = ["period"]
    assert finance_scenarios.judge(item, made)["explained"] is False


def test_order_of_the_cases_does_not_matter(published: Record) -> None:
    turned = {**CASES, "cases": CASES["cases"][::-1]}
    again, _ = finance_scenarios.run(CATALOGUE, turned)
    assert again["arms"] == published["arms"]
    assert again["against_baseline"] == published["against_baseline"]


def _changed(**fields: Any) -> Record:
    return {**CASES, "cases": [{**CASES["cases"][0], **fields}, *CASES["cases"][1:]]}


@pytest.mark.parametrize(
    ("reason", "raw"),
    [
        ("finance_cases_malformed", {**CASES, "evidence_class": "measured"}),
        ("finance_case_duplicate", {**CASES, "cases": [*CASES["cases"], CASES["cases"][0]]}),
        ("finance_family_in_both_parts", _changed(family="plain-run-b")),
        ("finance_case_in_both_parts", _changed(text="tell me the date we are OUT of money!")),
        ("finance_case_malformed", _changed(split="held_out")),
        ("finance_case_malformed", _changed(challenge="easy")),
        ("finance_case_malformed", _changed(chosen=["loan"])),
        ("finance_case_malformed", _changed(data={"company-plan": "old"})),
        ("finance_case_malformed", _changed(expected={"state": "proposed", "operations": [], "because": []})),
        ("finance_case_malformed", _changed(expected={"state": "clarify", "operations": ["loan"], "because": []})),
    ],
)
def test_malformed_cases_are_refused(reason: str, raw: Record) -> None:
    refuses(reason, finance_scenarios.validate, raw, CATALOGUE)


def test_the_command_writes_the_result(tmp_path: Path, monkeypatch: Any, capsys: Any, published: Record) -> None:
    from gefi_model.cli import main

    monkeypatch.chdir(ROOT)
    target = tmp_path / "result.json"
    assert main(["inference", "finance-scenarios", "--out", str(target)]) == 0
    assert strict_loads(target.read_bytes()) == published
    assert "timing_on_this_machine" in capsys.readouterr().err


@pytest.mark.skipif(PRODUCT is None, reason="needs GEFI_MODEL_PRODUCT_REPO")
def test_a_model_of_the_product_without_a_calculation_is_never_proposed() -> None:
    """The names are read from the checkout and appear nowhere here, not even when the test fails."""
    commit = CATALOGUE["source"].rpartition("@")[2].split(")")[0]
    path = "platform/packages/schemas/src/domain/catalogue.v1.json"
    raw = subprocess.run(["git", "-C", str(PRODUCT), "show", f"{commit}:{path}"], capture_output=True, check=True)
    names = [model["name"] for model in json.loads(raw.stdout)]
    assert len(names) == 92
    seen = [rule({**case("plain-run-a-1"), "text": f"Run the {name} model for this company."}) for name in names]
    states = [made["state"] for made in seen]
    proposed = {part["operation"] for made in seen for part in made["parts"] if made["state"] == "proposed"}
    assert states.count("proposed") <= 4, "only the four with a registered calculation may be proposed"
    assert proposed <= {"cash_runway", "working_capital_forecast", "startup_plan"}
    assert states.count("abstained") >= 88

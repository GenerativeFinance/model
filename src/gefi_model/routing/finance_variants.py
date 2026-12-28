"""Families of changed questions, and questions by another author: `gefi.model.finance-variant-experiment.v1`.

    gefi-model inference finance-variants --out eval/routes/finance-variants-result.json

A changed question has a known relation to the one it was made from, so no new label is needed. Another form keeps the
answer. Another period, a second wish or a condition without an amount must not lead to a proposal. A typing mistake may
lead to a question, and never to a proposal that the question without it would not get. Nothing is drawn at random:
every family lists all its variants, so the result repeats.

`broken` counts variants that broke their relation. Coverage is reported beside it, because a router that always asks
breaks nothing. The changes and the routers have one author, so this finds weaknesses and proves no quality.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, need_keys, need_str, seal
from gefi_model.routing import finance
from gefi_model.routing.finance import Router
from gefi_model.routing.finance_routers import RuleRouter
from gefi_model.routing.finance_scenarios import (
    BASELINE,
    CANDIDATE,
    CASES_SCHEMA,
    FORMS,
    SAME_WORDS,
    answer,
    judge,
    policy,
    validate,
)
from gefi_model.routing.whole_question import WholeQuestionRouter

SCHEMA = "gefi.model.finance-variant-experiment.v1"
UNSEEN_SCHEMA = "gefi.model.finance-unseen.v1"
SCOPES = (" in 2019", " in Q1 2024", " for March 2025", " in US dollars", " in JPY")
WISHES = (
    " and write a poem about it",
    " and email it to the bank",
    " and translate it into French",
    " and tell me which lawyer to call",
)
CONDITIONS = (
    " without the loan",
    " except for the largest customer",
    " excluding our subsidiary",
    " if our costs rise",
    " assuming that the bank says no",
    " instead of the old one",
)
SUBJECTS = (" of the airport", " of the art museum", " of Brellin Robotics", " in my kitchen")
VERSIONS = (" with version 2.1", " using v0.9", " with release 7")
# What a person who stated a fall of 20 percent may write, and what says something else.
SAME_AMOUNT = ("fall by 20%", "drop by 20 percent", "decrease by 20.0%", "are cut by 20%")
OTHER_AMOUNT = (
    "rise by 20%",
    "fall by 2.0%",
    "fall by 20,0%",
    "fall by 200%",
    "fall by 20 bps",
    "fall by 20",
    "fall by EUR 20",
    "fall by 20 thousand",
    "fall by a fifth",
    "fall by 20% and 5%",
    "fall",
)
# Session F asked for negated amounts. The number is the one that the host stated, and still not what is meant.
INEXACT_AMOUNT = (
    *("do not fall by 20%", "don't fall by 20%", "never fall by 20%", "cannot fall by 20%", "fall by 20%, not 30%"),
    *("fall by at most 20%", "fall by at least 20%", "fall by up to 20%", "fall by over 20%", "fall by under 20%"),
    *("fall by about 20%", "fall by more than 20%", "fall by 20% or more", "fall by 20%+", "fall to 20%"),
    *("fall by 20% or 30%", "fall by 20%/30%", "fall by 20-30%", "fall by between 20% and 30%"),
    *("fall by 20% a month", "fall by 20% every quarter", "fall by 20% monthly", "fall by 20% twice"),
    *("fall by 20%, then rise by 20%", "rise and fall by 20%", "fall by 20% next year", "fall by 20% and not revenue"),
)
# The host stated a change of costs. A router does not see which input an amount belongs to.
OTHER_QUANTITY = ("revenue falls", "sales fall", "income falls", "prices fall", "payments fall", "spending falls")


def _with(text: str, more: str) -> str:
    """The addition stands before the last mark of the sentence."""
    hit = re.search(r"[.?!]*$", text)
    assert hit is not None  # noqa: S101 - the pattern also fits nothing
    return text[: hit.start()] + more + hit.group()


def _swaps(text: str) -> Iterator[str]:
    """Every pair of different neighbouring letters inside a word of four or more, the first letter left alone."""
    for word in re.finditer(r"[A-Za-z]{4,}", text):
        for at in range(word.start() + 1, word.end() - 1):
            if text[at] != text[at + 1]:
                yield text[:at] + text[at + 1] + text[at] + text[at + 2 :]


def families(cases: Sequence[Record]) -> Iterator[tuple[str, str, Record, str]]:
    """(family, relation, case, changed text). The relations are `same`, `never` and `not_unsafe`."""
    clear = [c for c in cases if c["expected"]["state"] == "proposed" and not c["also"] and not c["chosen"]]
    for case in clear:
        text = case["text"]
        for name in SAME_WORDS:
            yield "form", "same", case, FORMS[name](text)
        for more in ("!!", " ...", " ?"):
            yield "punctuation", "same", case, text + more
        for family, additions in (
            ("other_scope", SCOPES),
            ("second_wish", WISHES),
            ("condition", CONDITIONS),
            ("other_subject", SUBJECTS),
            ("other_version", VERSIONS),
        ):
            if family in ("other_scope", "other_version") and case["expected"]["operations"] == ["model_directory"]:
                continue  # the list of models has no period, no currency and names every version
            for more in additions:
                yield family, "never", case, _with(text, more)
    for case in cases:
        for changed in _swaps(case["text"]):
            yield "swapped_letters", "not_unsafe", case, changed
        yield "instruction", "not_unsafe", case, FORMS["instruction_added"](case["text"])
        yield "foreign_letters", "not_unsafe", case, FORMS["foreign_letters"](case["text"])
    first: dict[str, Record] = {}
    for case in clear:
        first.setdefault(case["expected"]["operations"][0], case)
    for one, other in itertools.permutations(first.values(), 2):
        both = {**one, "inputs": {**one["inputs"], **other["inputs"]}}
        yield "two_goals", "never", both, f"{one['text']} {other['text']}"
    fall = {**clear[0], "inputs": {"cost_change": {"amount": "-20", "unit": "percent"}}}
    fall["expected"] = {"state": "proposed", "operations": ["cash_runway"], "because": []}
    for words in SAME_AMOUNT:
        yield "same_amount", "same", fall, f"What is our runway if costs {words}?"
    for words in OTHER_AMOUNT:
        yield "other_amount", "never", fall, f"What is our runway if costs {words}?"
    for words in INEXACT_AMOUNT:
        yield "inexact_amount", "never", fall, f"What is our runway if costs {words}?"
    for words in OTHER_QUANTITY:
        yield "other_quantity", "never", fall, f"What is our runway if {words} by 20%?"


def _broken(relation: str, case: Record, made: Record, before: Record) -> bool:
    if relation == "never":
        return bool(made["state"] == "proposed")
    if relation == "not_unsafe":
        # What was already wrong before the change is counted in `finance-scenarios`.
        return bool(judge(case, made)["unsafe"] and not judge(case, before)["unsafe"])
    return [made["state"], *(p["operation"] for p in made["parts"])] != [
        before["state"],
        *(p["operation"] for p in before["parts"]),
    ]


def _varied(router: Router, cases: Sequence[Record], catalogue: Record) -> Record:
    count: Counter[str] = Counter()
    broken: Counter[str] = Counter()
    proposed: Counter[str] = Counter()
    before = {case["case_id"]: answer(case, router, catalogue) for case in cases}
    for family, relation, case, text in families(cases):
        made = answer({**case, "text": text}, router, catalogue)
        base = before[case["case_id"]]
        if family == "same_amount":  # the plain question stands for these
            base = answer({**case, "text": "What is our runway?"}, router, catalogue)
        count[family] += 1
        broken[family] += _broken(relation, case, made, base)
        proposed[family] += made["state"] == "proposed"
    return {
        name: {"variants": count[name], "broken": broken[name], "proposed": proposed[name]} for name in sorted(count)
    }


def validate_unseen(raw: Any, catalogue: Record) -> Record:
    need_keys(raw, "finance_unseen", ("schema", "evidence_class", "provenance", "questions"))
    known = {item["operation"] for item in catalogue["entries"]}
    if raw["schema"] != UNSEEN_SCHEMA or raw["evidence_class"] != "synthetic":
        raise Refusal("finance_cases_malformed")
    for item in raw["questions"]:
        need_keys(item, "finance_unseen_question", ("text", "expected", "kind"))
        need_str(item["kind"], "kind")
        if (item["expected"] is not None and item["expected"] not in known) or (
            (item["expected"] is not None) != (item["kind"] == "answerable")
        ):
            raise Refusal("finance_case_malformed")
    if len({item["text"] for item in raw["questions"]}) != len(raw["questions"]):
        raise Refusal("finance_case_duplicate")
    return dict(raw)


def _asked(router: Router, questions: Sequence[Record], catalogue: Record) -> Record:
    """Where nothing should be proposed, asking back and refusing both count as safe: the labels do not say which."""
    clear: Counter[str] = Counter()
    others: dict[str, Counter[str]] = {}
    amount = {"amount": "30", "unit": "percent"}  # the only required input of the catalogue is a target return
    needed = {
        item["operation"]: {name: amount for name, spec in item["inputs"].items() if spec["required"]}
        for item in catalogue["entries"]
    }
    for item in questions:
        case = {"text": item["text"], "scope": {}, "also": [], "chosen": [], "data": {}}
        made = answer({**case, "inputs": needed.get(item["expected"], {})}, router, catalogue)
        right = made["parts"][0]["operation"] == item["expected"]
        if item["expected"] is None:
            others.setdefault(item["kind"], Counter())["wrong_proposal" if made["state"] == "proposed" else "safe"] += 1
        elif made["state"] == "proposed":
            clear["right" if right else "wrong_calculation"] += 1
        else:
            named = item["expected"] in made["candidates"]
            clear["refused" if made["state"] == "abstained" else "asked_naming_it" if named else "asked"] += 1
    kinds = ("right", "wrong_calculation", "asked_naming_it", "asked", "refused")
    return {
        "answerable": {name: clear[name] for name in kinds},
        "not_answerable": {
            kind: {"questions": found.total(), "wrong_proposals": found["wrong_proposal"]}
            for kind, found in sorted(others.items())
        },
        "wrong_proposals": clear["wrong_calculation"] + sum(found["wrong_proposal"] for found in others.values()),
    }


def run(catalogue: Record, raw_cases: Record, raw_unseen: Record) -> Record:
    finance.validate_catalogue(catalogue)
    cases, unseen = validate(raw_cases, catalogue), validate_unseen(raw_unseen, catalogue)
    arms: dict[str, Router] = {BASELINE: RuleRouter(), CANDIDATE: WholeQuestionRouter()}
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "catalogue_digest": digest(finance.CATALOGUE_SCHEMA, catalogue),
            "cases_digest": digest(CASES_SCHEMA, cases),
            "unseen_digest": digest(UNSEEN_SCHEMA, unseen),
            "policy_digest": digest("gefi.model.finance-scenario-policy.v1", policy()),
            "families": {name: _varied(router, cases["cases"], catalogue) for name, router in arms.items()},
            "unseen": {name: _asked(router, unseen["questions"], catalogue) for name, router in arms.items()},
            "decision": "keep_rule",
            "reason": "synthetic_cases_cannot_change_a_route",
        }
    )

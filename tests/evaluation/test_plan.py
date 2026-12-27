from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import jsonschema
import pytest
from evaluation.support import DEVELOPMENT, PLAN, edited, outcome

from gefi_model.evaluation import contamination, plan, schema
from gefi_model.evaluation.canonical import EvalError, digest


def test_committed_plan_has_every_required_part() -> None:
    cover = plan.coverage(PLAN)
    assert (cover["slots"], cover["development"], cover["protected"]) == (48, 24, 24)
    assert set(cover["development_languages"]) == {"infrastructure", "multi_file", "python", "rust", "typescript"}
    assert cover["development_abstentions"] == 4
    assert cover["blocked"] == {"protected_tasks_not_written": 24}
    for slot in PLAN["slots"]:
        assert slot["outcome_definition"]
        assert slot["budget"] in PLAN["budgets"]
        assert slot["blocker"] or slot["oracle"]["locator"]


def test_protected_slots_disclose_nothing() -> None:
    for slot in PLAN["slots"]:
        if slot["split"] == "protected":
            known = {
                "slot_id",
                "family",
                "split",
                "source",
                "status",
                "blocker",
                "oracle",
                "budget",
                "outcome_definition",
            }
            assert all(value is None for key, value in slot.items() if key not in known)


@pytest.mark.parametrize(
    ("slot_id", "change", "code"),
    [
        ("patch-d1", {"slot_id": "patch-d2"}, "slot_duplicate"),
        ("patch-d1", {"family": "navigation"}, "stratum_incomplete"),
        ("patch-d1", {"status": "blocked"}, "blocker_mismatch"),
        ("patch-d1", {"fix_sha": None}, "historical_pin_required"),
        ("patch-d1", {"fail_to_pass": []}, "historical_replay_required"),
        ("patch-d1", {"title": None}, "slot_incomplete"),
        ("patch-d1", {"budget": "unlimited"}, "budget_unknown"),
        ("patch-d1", {"cutoff": "2026-02-30T00:00:00Z"}, "timestamp_invalid"),
        ("patch-d1", {"custody_commitment": "0" * 64}, "development_slot_in_custody"),
        ("patch-d1", {"reference": DEVELOPMENT[0]["reference"]}, "source_duplicate"),
        ("patch-p1", {"title": "A hint"}, "protected_slot_disclosed"),
        ("patch-p1", {"language": "rust"}, "protected_slot_disclosed"),
        ("patch-p1", {"status": "ready", "blocker": None}, "custody_commitment_required"),
        ("patch-p1", {"answer": "42"}, "schema_violation"),
    ],
)
def test_bad_plans_are_refused(slot_id: str, change: dict[str, Any], code: str) -> None:
    with pytest.raises(EvalError) as error:
        plan.check_plan(edited(slot_id, **change))
    assert error.value.code == code


def test_every_schema_verdict_agrees_with_jsonschema() -> None:
    """The small validator must not be more lenient than a complete one."""
    rules = {name: plan.schema(name) for name in ("plan", "outcome", "subject")}
    for rule in rules.values():
        jsonschema.Draft202012Validator.check_schema(rule)
    base = outcome(DEVELOPMENT[0])
    samples: list[Any] = [base, {}, [], None, 7]
    odd: tuple[Any, ...] = (None, True, 0, -1, 1.5, "x", "x\n", [], {}, "0" * 64, "0" * 64 + "\n", 2**63)
    samples += [{**base, key: value} for key in base for value in odd]
    samples += [{k: v for k, v in base.items() if k != key} for key in base]
    checker = jsonschema.Draft202012Validator(rules["outcome"])
    differing = []
    for sample in samples:
        ours = not schema.errors(sample, rules["outcome"])
        if ours and not checker.is_valid(sample):
            differing.append(sample)
        # Python's "$" lets jsonschema accept a trailing newline. Ours refuses it.
        if not ours and checker.is_valid(sample):
            assert "\\n" in json.dumps(sample)
    assert differing == []


def test_unknown_schema_keyword_is_refused() -> None:
    with pytest.raises(EvalError, match="schema_keyword_unsupported"):
        schema.errors(1, {"type": "integer", "multipleOf": 2})


ANSWER = "the scanner treats a closing tag as the start of a regular expression and swallows the rest of the file"


def scan(prompt: str = "find the bug", text: str = "unrelated", when: str | None = "2026-01-01T00:00:00Z") -> list[str]:
    slot = next(s for s in DEVELOPMENT if s["slot_id"] == "reproduction-d1")
    documents = [{"id": "doc", "text": text, "available_at": when, "lineage": None}]
    report = contamination.scan(slot, prompt, ANSWER, documents, ("CANARY-7f",), subject_digest="0" * 64)
    assert ANSWER not in json.dumps(report)
    return [item["code"] for item in report["findings"]]


def test_contamination_routes() -> None:
    fix = next(s for s in DEVELOPMENT if s["slot_id"] == "reproduction-d1")["fix_sha"]
    assert scan() == []
    assert scan(prompt=f"context: {ANSWER}") == ["answer_in_prompt"]
    assert scan(text=f"see {fix[:9]}") == ["fix_identity_in_corpus"]
    assert scan(text=ANSWER.upper().replace(" ", "\n")) == ["answer_in_corpus"]
    assert scan(when="2026-12-23T00:00:00Z") == ["document_after_cutoff"]
    assert scan(when=None) == ["availability_unknown"]
    assert scan(text="CANARY-7f") == ["canary_in_corpus"]


def test_paraphrase_is_a_known_blind_spot() -> None:
    """Word overlap cannot see a rewording. This records the limit so nobody reads a clean scan as proof."""
    assert scan(text="closing tags get misread as regex literals, so everything after them disappears") == []


def test_commitment_needs_the_key() -> None:
    key = b"k" * 32
    sealed = contamination.commit(key, "patch-p1", b"1250")
    assert contamination.verify_commitment(key, "patch-p1", b"1250", sealed)
    assert not contamination.verify_commitment(key, "patch-p2", b"1250", sealed)
    assert sealed != digest("1250")
    with pytest.raises(EvalError, match="custody_key_too_short"):
        contamination.commit(b"short", "patch-p1", b"1250")


def test_plan_digest_moves_with_any_change() -> None:
    changed = deepcopy(PLAN)
    changed["budgets"]["navigation-v1"]["max_attempts"] = 2
    assert plan.plan_digest(changed) != plan.plan_digest(PLAN)

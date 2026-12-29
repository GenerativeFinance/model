"""Typed answers. In Python `True == 1`, so a scorer that compares values accepts a wrong answer."""

from __future__ import annotations

from typing import Any

import pytest

from gefi_model.canonical import canonical_bytes
from gefi_model.errors import GefiModelError
from gefi_model.evaluation import answers, custody, receipts
from gefi_model.evaluation.canonical import EvalError, digest, identical
from gefi_model.evaluation.capability import _differences
from gefi_model.evaluation.derivation import portfolio
from gefi_model.evaluation.plan import load_plan, schema
from gefi_model.evaluation.schema import errors
from gefi_model.evaluation.scoring import score

from .support import EVALUATOR, OWNER, PLAN, identity, outcomes, scanned

Json = dict[str, Any]
JANUARY = {"start": "2026-01-01", "end_exclusive": "2026-02-01"}
MONEY: Json = {"type": "amount", "currency": "EUR", "minor_digits": 2, "period": JANUARY}
PAID: Json = {**MONEY, "minor": "12050"}
INTEGER: Json = {"type": "integer"}
SLOTS = [s["slot_id"] for s in load_plan()["slots"] if s["split"] == "protected"]


def of(kind: str, value: Any) -> Json:
    return {"type": kind, "value": value}


def scored(form: Json, expected: Json, given: Any) -> Json:
    """The whole way: seal, bind, open, score."""
    task = {
        "slot_id": "practice-x",
        "family": "numerical",
        "language": "python",
        "difficulty": "easy",
        "lineage": "practice:x",
        "failure_family": "practice-x",
        "prompt": "How much?",
        "cutoff": "2026-12-28T00:00:00Z",
        "form": form,
        "answer": expected,
    }
    sealed = custody.seal([task], custody.PRACTICE_KEY, set_id="x", kind="practice", slots=SLOTS)
    subject = {"digest": "a" * 64, "owner": "o", "integration": "mock", "exposed_to_fix": True}
    bound = custody.bind(sealed, subject, {} if given is None else {"practice-x": given})
    return custody.score(sealed, [task], custody.PRACTICE_KEY, bound, custodian="keeper")


JSON: Json = {"type": "json"}
CASES: list[tuple[str, Json, Json, Any, str]] = [
    ("the original defect", INTEGER, of("integer", 1), of("integer", True), "malformed"),
    ("true for 1, honestly typed", INTEGER, of("integer", 1), of("boolean", True), "wrong_type"),
    ("a bare true", INTEGER, of("integer", 1), True, "malformed"),
    ("false for 0", INTEGER, of("integer", 0), of("boolean", False), "wrong_type"),
    ("text for a number", INTEGER, of("integer", 1), of("text", "1"), "wrong_type"),
    ("text in a number", INTEGER, of("integer", 1), of("integer", "1"), "malformed"),
    ("a float", INTEGER, of("integer", 1), of("integer", 1.0), "malformed"),
    ("the right number", INTEGER, of("integer", 1), of("integer", 1), "right"),
    ("the wrong number", INTEGER, of("integer", 1), of("integer", 2), "wrong_value"),
    ("1 for true", {"type": "boolean"}, of("boolean", True), of("integer", 1), "wrong_type"),
    ("the right boolean", {"type": "boolean"}, of("boolean", True), of("boolean", True), "right"),
    ("nested true", JSON, of("json", {"a": [1, {"b": 0}]}), of("json", {"a": [True, {"b": 0}]}), "wrong_value"),
    ("nested false", JSON, of("json", {"a": [1, {"b": 0}]}), of("json", {"a": [1, {"b": False}]}), "wrong_value"),
    ("other order of keys", JSON, of("json", {"a": 1, "b": 2}), of("json", {"b": 2, "a": 1}), "right"),
    ("other order of a list", JSON, of("json", [1, 2]), of("json", [2, 1]), "wrong_value"),
    ("null is not absent", JSON, of("json", {"a": None}), of("json", {}), "wrong_value"),
    ("a nested float", JSON, of("json", [1]), of("json", [1.0]), "malformed"),
    ("exact decimal", {"type": "decimal", "equal": "exact"}, of("decimal", "1.50"), of("decimal", "1.50"), "right"),
    ("other zeros", {"type": "decimal", "equal": "exact"}, of("decimal", "1.50"), of("decimal", "1.5"), "wrong_value"),
    ("allowed zeros", {"type": "decimal", "equal": "value"}, of("decimal", "1.50"), of("decimal", "1.5"), "right"),
    ("exponent", {"type": "decimal", "equal": "value"}, of("decimal", "100"), of("decimal", "1e2"), "malformed"),
    ("nan", {"type": "decimal", "equal": "value"}, of("decimal", "1"), of("decimal", "NaN"), "malformed"),
    ("a known choice", {"type": "choice", "of": ["A", "B"]}, of("choice", "A"), of("choice", "B"), "wrong_value"),
    ("an unknown choice", {"type": "choice", "of": ["A", "B"]}, of("choice", "A"), of("choice", "a"), "wrong_type"),
    ("text with a space", {"type": "text"}, of("text", "lint"), of("text", "lint "), "wrong_value"),
    ("a date", {"type": "date"}, of("date", "2026-02-28"), of("date", "2026-02-28"), "right"),
    ("no such day", {"type": "date"}, of("date", "2026-02-28"), of("date", "2026-02-30"), "malformed"),
    ("the right amount", MONEY, PAID, PAID, "right"),
    ("one cent", MONEY, PAID, {**PAID, "minor": "12051"}, "wrong_value"),
    ("the sign", MONEY, PAID, {**PAID, "minor": "-12050"}, "wrong_value"),
    ("another currency", MONEY, PAID, {**PAID, "currency": "USD"}, "wrong_currency"),
    ("another scale", MONEY, PAID, {**PAID, "minor": "120500", "minor_digits": 3}, "wrong_scale"),
    ("another month", MONEY, PAID, {**PAID, "period": {**JANUARY, "start": "2025-12-01"}}, "wrong_period"),
    ("a balance for a flow", MONEY, PAID, {**PAID, "period": {"as_of": "2026-01-31"}}, "wrong_period"),
    ("no period", MONEY, PAID, {**PAID, "period": None}, "wrong_period"),
    ("no currency", MONEY, PAID, {k: v for k, v in PAID.items() if k != "currency"}, "malformed"),
    ("a number as amount", MONEY, PAID, {**PAID, "minor": 12050}, "malformed"),
    ("major units", MONEY, PAID, {**PAID, "minor": "120.50"}, "malformed"),
    ("a scale of true", MONEY, PAID, {**PAID, "minor_digits": True}, "malformed"),
    ("nothing", INTEGER, of("integer", 1), None, "missing"),
    ("an unknown type", INTEGER, of("integer", 1), of("number", 1), "malformed"),
    ("one field too many", INTEGER, of("integer", 1), {**of("integer", 1), "note": "sure"}, "malformed"),
    ("wrong abstention", INTEGER, of("integer", 1), {"type": "abstain"}, "abstained_wrongly"),
    ("right abstention", INTEGER, {"type": "abstain"}, {"type": "abstain"}, "abstained_rightly"),
    ("abstention as text", {"type": "text"}, {"type": "abstain"}, of("text", "abstain"), "answered_the_undecidable"),
    ("an invented amount", MONEY, {"type": "abstain"}, PAID, "answered_the_undecidable"),
]  # fmt: skip


@pytest.mark.parametrize(("form", "expected", "given", "outcome"), [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_every_answer_ends_in_one_outcome(form: Json, expected: Json, given: Any, outcome: str) -> None:
    result = scored(form, expected, given)
    assert result["by_task"] == {"practice-x": outcome}
    assert result["accepted"] == (outcome in answers.GOOD)
    assert sum(result["outcomes"].values()) == 1
    assert result["qualified"] is False
    assert "mock_run" in result["blockers"]
    assert result == scored(form, expected, given)  # a second clean run


def test_every_outcome_has_a_case() -> None:
    assert {c[4] for c in CASES} == set(answers.OUTCOMES)


@pytest.mark.parametrize(
    ("form", "expected", "code"),
    [
        (INTEGER, of("integer", True), "expected_answer"),
        (INTEGER, of("text", "1"), "expected_answer"),
        (INTEGER, 1, "expected_answer"),
        (MONEY, {**PAID, "currency": "USD"}, "expected_answer"),
        ({"type": "choice", "of": ["A", "B"]}, of("choice", "C"), "expected_answer"),
        ({"type": "choice", "of": ["A", "A"]}, of("choice", "A"), "answer_form"),
        ({"type": "decimal"}, of("decimal", "1"), "answer_form"),
        ({"type": "decimal", "equal": "about"}, of("decimal", "1"), "answer_form"),
        ({**MONEY, "currency": "eur"}, PAID, "answer_form"),
        ({**MONEY, "period": {"start": "2026-02-01", "end_exclusive": "2026-02-01"}}, PAID, "answer_form"),
        ({"type": "abstain"}, {"type": "abstain"}, "answer_form"),
        ("integer", of("integer", 1), "answer_form"),
    ],
)
def test_a_question_nobody_could_answer_is_not_sealed(form: Any, expected: Any, code: str) -> None:
    with pytest.raises(EvalError) as error:
        scored(form, expected, None)
    assert error.value.code == code


def test_a_malformed_answer_leaves_no_content_and_stays_counted() -> None:
    assert answers.receive({"type": "text", "value": 7}) == {"type": "malformed", "why": "value"}
    assert answers.receive(1.5) == {"type": "malformed", "why": "type_unknown"}
    assert answers.receive(of("json", 1.5)) == {"type": "malformed", "why": "not_canonical"}
    assert answers.totals([])["missing"] == 0
    with pytest.raises(EvalError):
        answers.totals(["perfect"])


@pytest.mark.parametrize(
    ("left", "right"), [(1, True), (0, False), ([1], [True]), ({"a": 0}, {"a": False}), ("1", 1), (None, False)]
)
def test_equality_is_that_of_the_canonical_bytes(left: Any, right: Any) -> None:
    assert not identical(left, right)
    assert canonical_bytes(left) != canonical_bytes(right)
    assert identical(left, left)
    assert identical(right, right)
    with pytest.raises(GefiModelError):
        canonical_bytes(1.0)


# ---------------------------------------------------------------- the same defect elsewhere


def receipt() -> tuple[Json, list[Json]]:
    held = outcomes()
    made = receipts.build(
        PLAN,
        held,
        identity=identity(),
        evaluator=EVALUATOR,
        subject_owner=OWNER,
        split="development",
        evidence_class="synthetic_benchmark",
        integration="mock",
        commands=["none"],
        contamination=[scanned(o["slot_id"]) for o in held],
        evaluator_source=digest("source"),
        code={"commit": None, "clean": False},
        started_at="2026-12-28T00:00:00Z",
        finished_at="2026-12-28T00:01:00Z",
        seed=1,
    )
    return made, held


def test_a_receipt_with_a_boolean_for_a_count_does_not_reproduce() -> None:
    made, held = receipt()
    assert receipts.verify(made, PLAN, held) == []
    for name, wrong in (("missing", False), ("hard_stops", dict.fromkeys(made["score"]["hard_stops"], False))):
        assert made["score"][name] == wrong  # Python sees no difference
        body = {k: v for k, v in made.items() if k != "receipt_digest"}
        body["score"] = {**body["score"], name: wrong}
        assert receipts.verify({**body, "receipt_digest": digest(body)}, PLAN, held) == ["score_mismatch"]


def test_an_expected_abstention_is_a_boolean_and_nothing_else() -> None:
    held = outcomes()
    right = {s["slot_id"]: s["expects_abstention"] for s in PLAN["slots"] if s["split"] == "development"}
    common: Json = {"arm": "arm-a", "evaluator": EVALUATOR, "subject_owner": OWNER}
    assert score(PLAN, held, **common, abstentions=right)["missing"] == 0
    for wrong in (0, "no", None):
        with pytest.raises(EvalError) as error:
            score(PLAN, held, **common, abstentions={**right, held[0]["slot_id"]: wrong})  # type: ignore[dict-item]
        assert error.value.code == "abstention_expectation_type"


def test_schema_and_field_comparisons_look_inside() -> None:
    assert errors([True], {"const": [1]})
    assert not errors([1], {"const": [1]})
    assert errors({"a": True}, {"enum": [{"a": 1}]})
    assert not errors([[1], [True]], {"type": "array", "uniqueItems": True})
    assert errors({**outcomes()[0], "claims": True, "unsupported_claims": False}, schema("outcome"))
    assert [d["path"] for d in _differences({"n": 1}, {"n": True}, {})] == ["n"]
    config = {"market": {"currency": "EUR", "minorDigits": 1, "period": {}, "ridge": "0"}, "objective": "x"}
    assert portfolio._echo_violations(config, {"minorDigits": True}) == ["echo_minorDigits"]


def test_scoring_cannot_override_a_frozen_expectation() -> None:
    held = outcomes()
    slot = next(s for s in PLAN["slots"] if s["slot_id"] == held[0]["slot_id"])
    with pytest.raises(EvalError, match="abstention_expectation_differs_from_plan"):
        score(
            PLAN,
            held,
            arm="arm-a",
            evaluator=EVALUATOR,
            subject_owner=OWNER,
            abstentions={slot["slot_id"]: not slot["expects_abstention"]},
        )

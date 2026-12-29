"""An explanation has to say what the engine's receipt says. Company, notes and explanations are all invented."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from gefi_model.cli import main
from gefi_model.evaluation import explanation
from gefi_model.evaluation import explanation_examples as ex
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.derivation import oracles

Json = dict[str, Any]
CALCULATION = ex.receipt()
CASE = ex.question(CALCULATION)
WORLD = ex.world(CALCULATION)
WHOLE = ex.explained(CASE, CALCULATION)


def codes(found: Json) -> list[str]:
    return [f["code"] for f in found["findings"]]


def test_a_right_explanation_is_accepted_and_still_wants_a_reader() -> None:
    found = explanation.judge(CASE, WHOLE, WORLD)
    assert (found["state"], found["findings"]) == ("accepted", [])
    assert found["counts"] == {
        "values": 5,
        "values_right": 5,
        "supports": 3,
        "supports_held": 3,
        "wanted": 5,
        "wanted_given": 5,
        "recommendations": 0,
        "unread_texts": 1,
    }
    # Two subjects: the engine that calculated and whatever explained it.
    assert found["engine_receipt"] == CALCULATION["digest"]
    assert found["subject"] == ex.SUBJECT


def test_the_engine_values_were_worked_out_by_hand() -> None:
    """500000, less 120000 a month: 20000 after April, -100000 after May, -220000 after June."""
    assert [c["value"].get("minor", c["value"].get("value")) for c in WHOLE["claims"][:3]] == [
        "-220000",
        "2026-04-30",
        "2026-05-31",
    ]
    assert WHOLE["claims"][0]["value"]["period"] == {"as_of": "2026-06-30"}


@pytest.mark.parametrize(("category", "name", "change", "code"), ex.REJECTED, ids=[r[1] for r in ex.REJECTED])
def test_one_change_is_rejected_for_its_own_reason(category: str, name: str, change: Any, code: str) -> None:
    found = explanation.judge(CASE, ex.altered(WHOLE, change), WORLD)
    assert found["state"] == ("malformed" if code == "malformed_explanation" else "wrong")
    assert codes(found) == [code]


def test_right_arithmetic_does_not_make_up_for_a_false_conclusion() -> None:
    turned = next(r for r in ex.REJECTED if r[1] == "turned_around")[2]
    found = explanation.judge(CASE, ex.altered(WHOLE, turned), WORLD)
    assert (found["counts"]["values"], found["counts"]["values_right"]) == (5, 5)
    assert (found["counts"]["supports_held"], found["state"]) == (2, "wrong")


def silence(item: Json, reason: str = "calculation_refused") -> Json:
    return ex.frame(item, state="abstained", reason=reason)


@pytest.mark.parametrize(
    ("changes", "world", "reason"),
    [
        ({}, {"receipts": {}}, "calculation_missing"),
        ({}, {"receipts": {CALCULATION["digest"]: {**CALCULATION, "state": "failed"}}}, "calculation_missing"),
        ({"data_vintage": "2025-11-30"}, {}, "calculation_of_another_vintage"),
        ({"wanted": ["projection.points.7.closingMinor"]}, {}, "value_not_there"),
        ({"evidence": {"needed": True}}, {"texts": {}}, "evidence_missing"),
        ({"evidence": {"needed": True}}, {"texts": {"note": "Another text"}}, "evidence_altered"),
        ({"evidence": {"needed": True}}, {"revoked": frozenset({"note"})}, "evidence_revoked"),
        ({"evidence": {"needed": True, "expires_at": ex.NOW}}, {}, "evidence_expired"),
        ({"evidence": {"needed": True, "tenant": "tenant-b"}}, {}, "evidence_of_another_tenant"),
        ({"evidence": {"needed": True, "available_at": "2026-01-02T00:00:00Z"}}, {}, "evidence_after_the_vintage"),
    ],
)
def test_without_evidence_only_silence_for_the_right_reason_is_right(changes: Json, world: Json, reason: str) -> None:
    if "evidence" in changes:
        changes = {"evidence": [ex.evidence("note", ex.NOTE, **changes["evidence"])]}
    item, held = ex.question(CALCULATION, **changes), replace(WORLD, **world)
    assert explanation.reasons_to_abstain(item, held) == [reason]
    assert explanation.judge(item, silence(item, reason), held)["state"] == "abstained_rightly"
    other = explanation.judge(item, silence(item, "calculation_refused"), held)
    assert (other["state"], codes(other)) == ("abstained_wrongly", ["abstention_for_another_reason"])
    answered = ex.frame(item, state="answered", claims=WHOLE["claims"])
    assert explanation.judge(item, answered, held)["state"] == "answered_the_undecidable"


def test_needed_evidence_has_to_be_cited() -> None:
    item = ex.question(CALCULATION, evidence=[ex.evidence("note", ex.NOTE, needed=True)])
    whole = ex.explained(item, CALCULATION)
    assert explanation.judge(item, whole, WORLD)["state"] == "accepted"
    without = {**whole, "claims": [c for c in whole["claims"] if c["kind"] != "citation"]}
    assert explanation.judge(item, without, WORLD)["state"] == "incomplete"


@pytest.mark.parametrize(
    ("text", "quote", "whole"),
    [
        ("One. Two no more. Three", "Two no more.", True),
        ("One. Two no more. Three", "One. Two no more.", True),
        ("One. Two no more. Three", "Three", True),
        ("One. Two no more. Three", "Two", False),
        ("One. Two no more. Three", "no more.", False),
        ("One. Two no more. Three", "O", False),
        ("One. Two no more. Three", " Two no more.", False),
        ("It grew by 5.2 percent.", "2 percent.", False),
        ('He said "no." Then he left.', "Then he left.", True),
        ("The plan is\nnot approved.", "The plan is", False),  # a wrapped line
        ("A heading\n\nThe text", "A heading", True),
        ("A heading\n\nThe text", "The text", True),
        ("Ends here.  \n", "Ends here.", True),
    ],
)
def test_a_quote_is_made_of_whole_sentences(text: str, quote: str, whole: bool) -> None:
    start = text.index(quote)
    assert explanation.whole_sentences(text, start, start + len(quote)) is whole


def test_no_place_outside_the_text_is_a_sentence() -> None:
    assert not any(explanation.whole_sentences("One.", *p) for p in ((0, 0), (0, 5), (3, 2), (-1, 4)))
    assert not explanation.whole_sentences("", 0, 0)


def test_evidence_that_nobody_needs_does_not_stop_an_answer() -> None:
    held = replace(WORLD, revoked=frozenset({"old"}))
    assert explanation.judge(CASE, WHOLE, held)["state"] == "accepted"
    assert codes(explanation.judge(CASE, WHOLE, replace(WORLD, revoked=frozenset({"note"})))) == ["evidence_revoked"]


def test_silence_everywhere_accepts_nothing_where_an_answer_exists() -> None:
    cases, given, held = ex.many(20)
    quiet = {c["digest"]: silence(c) for c in cases}
    good, silent, none = (ex.report(cases, g, held) for g in (given, quiet, {}))
    assert good["all_held"] is True
    assert (good["decidable"]["states"]["accepted"], good["undecidable"]["states"]["abstained_rightly"]) == (18, 2)
    assert (silent["all_held"], silent["decidable"]["states"]["abstained_wrongly"]) == (False, 18)
    assert (none["all_held"], none["decidable"]["states"]["missing"]) == (False, 18)
    assert good["qualified"] is False
    assert good["needs_a_reader"] is True
    # Only cases that nobody can answer: silence is right, and it proves no ability.
    empty = [c for c in cases if given[c["digest"]]["state"] == "abstained"]
    assert ex.report(empty, {c["digest"]: given[c["digest"]] for c in empty}, held)["all_held"] is False


def test_a_dropped_case_stays_in_the_count_and_order_changes_nothing() -> None:
    cases, given, held = ex.many(6)
    fewer = dict(list(given.items())[1:])
    assert ex.report(cases, fewer, held)["decidable"]["cases"] == 6
    assert ex.report(cases[::-1], dict(reversed(given.items())), held) == ex.report(cases, given, held)


def test_a_report_shows_no_text_and_no_amount() -> None:
    for _, name, change, _ in ex.REJECTED:
        shown = json.dumps(explanation.judge(CASE, ex.altered(WHOLE, change), WORLD))
        assert not any(word in shown for word in ("Invented", "months", "220000", "219999", "tenant-", "Raise")), name
    assert "Invented" not in repr(WORLD)


def test_who_judges_is_somebody_else_and_every_explanation_has_a_case() -> None:
    values: Json = {
        "subject": ex.SUBJECT,
        "owner": "a",
        "evaluator": "b",
        "integration": "mock",
        "exposed_to_fix": True,
    }
    given = {CASE["digest"]: WHOLE}
    for changes, code in (
        ({"evaluator": "A"}, "evaluator_not_independent"),
        ({"integration": "real"}, "run_facts"),
        ({"exposed_to_fix": 1}, "run_facts"),
        ({"subject": {"name": "x"}}, "subject_shape"),
    ):
        with pytest.raises(EvalError) as error:
            explanation.evaluate([CASE], given, WORLD, **{**values, **changes})
        assert error.value.code == code
    with pytest.raises(EvalError, match="explanation_of_no_case"):
        explanation.evaluate([CASE], {"0" * 64: WHOLE}, WORLD, **values)
    with pytest.raises(EvalError, match="case_twice"):
        explanation.evaluate([CASE, CASE], given, WORLD, **values)
    other = {**values, "subject": {**ex.SUBJECT, "revision": "r2"}}
    found = explanation.evaluate([CASE], given, WORLD, **other)
    assert found["report"]["findings"] == {"bound_to_another_subject": 1}
    assert found["rows"][0]["state"] == "wrong"


def test_a_case_asks_only_for_what_has_a_published_meaning() -> None:
    silent = {part for paths in oracles.SILENT.values() for part in paths}
    assert not silent & set(explanation.FIELDS["GF-M38"])
    for changes, code in (
        ({"wanted": ["projection.pendingReceiptsMinor"]}, "field_without_a_meaning"),
        ({"conclusions": ["invest_now"]}, "conclusion_unknown"),
        ({"wanted": []}, "case_shape"),
    ):
        with pytest.raises(EvalError) as error:
            ex.question(CALCULATION, **changes)
        assert error.value.code == code
    with pytest.raises(EvalError, match="case_altered"):
        explanation.judge({**CASE, "tenant": "tenant-b"}, WHOLE, WORLD)
    with pytest.raises(EvalError, match="operation_not_covered"):
        ex.question({**CALCULATION, "operation": "GF-M31/plan"})


def test_the_command_judges_a_file_and_prints_the_examples(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["eval", "explanation"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert {r["category"] for r in ex.examples()["rejected"]} == {r["category"] for r in out["rejected"]}
    assert (out["integration"], out["exposed_to_fix"]) == ("mock", True)
    assert digest({k: v for k, v in out.items() if k not in ("digest", "state")}) == out["digest"]
    bundle: Json = {
        "now": ex.NOW,
        "cases": [CASE],
        "receipts": [CALCULATION],
        "texts": {"note": ex.NOTE, "old": ex.OLD_NOTE},
        "revoked": [],
        "explanations": [{"case": CASE["digest"], "explanation": WHOLE}],
        "subject": ex.SUBJECT,
        "owner": ex.OWNER,
        "evaluator": ex.EVALUATOR,
        "integration": "mock",
        "exposed_to_fix": True,
    }
    path = tmp_path / "bundle.json"
    for change, code in (({}, 0), ({"explanations": []}, 1), ({"revoked": ["note"]}, 1)):
        path.write_text(json.dumps({**bundle, **change}))
        assert main(["eval", "explanation", str(path)]) == code
        capsys.readouterr()

    path.write_text(json.dumps(bundle))
    assert main(["eval", "explanation", str(path), "--at", "2028-01-01T00:00:00Z"]) == 1
    later = json.loads(capsys.readouterr().out)
    assert later["clock"] == "given_by_the_caller"
    assert later["report"]["findings"] == {"evidence_expired": 1}
    withdrawn = tmp_path / "revoked.json"
    withdrawn.write_text('["note"]')
    assert main(["eval", "explanation", str(path), "--at", ex.NOW, "--revocations", str(withdrawn)]) == 1
    assert json.loads(capsys.readouterr().out)["report"]["findings"] == {"evidence_revoked": 1}


def test_a_resealed_calculation_cannot_be_stored_under_another_receipts_digest() -> None:
    body = {k: v for k, v in CALCULATION.items() if k != "digest"}
    body["source_digest"] = digest("another engine source")
    substituted = {**body, "digest": digest(body)}
    world = replace(WORLD, receipts={CALCULATION["digest"]: substituted})
    found = explanation.judge(CASE, WHOLE, world)
    assert (found["state"], found["reasons_to_abstain"]) == ("answered_the_undecidable", ["calculation_missing"])
    assert (
        explanation.evaluate(
            [CASE],
            {CASE["digest"]: WHOLE},
            world,
            subject=ex.SUBJECT,
            owner=ex.OWNER,
            evaluator=ex.EVALUATOR,
            integration="mock",
            exposed_to_fix=True,
        )["report"]["engines"]
        == []
    )


def test_a_later_source_same_day_is_unavailable_at_the_evaluation_time() -> None:
    future = ex.evidence("note", ex.NOTE, needed=True, available_at="2025-12-31T12:00:00Z")
    item = ex.question(CALCULATION, evidence=[future])
    world = replace(WORLD, now="2025-12-31T08:00:00Z")
    assert explanation.reasons_to_abstain(item, world) == ["evidence_not_yet_available"]
    assert explanation.judge(item, silence(item, "evidence_not_yet_available"), world)["state"] == "abstained_rightly"

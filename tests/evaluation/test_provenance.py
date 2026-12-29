"""What has to hold before a receipt can be assessed. Every task, answer and person here is invented."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from evaluation.support import (
    BEFORE,
    CORPUS,
    EVALUATOR,
    KEY,
    LATER,
    NOW,
    OWNER,
    PLAN,
    READY,
    START,
    evidence,
    identity,
    outcome,
    resealed,
)

from gefi_model.cli import main
from gefi_model.evaluation import handoff, provenance, qualification, receipts
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.contamination import Corpus, scan
from gefi_model.evaluation.qualification import assessment, reassess, status

Json = dict[str, Any]
Context = provenance.Context
RECEIPT, CONTEXT = evidence()
ACCEPTED: Json = {
    "type": "criteria_accepted",
    "criteria_digest": digest(qualification.policy()),
    "by": "owner-of-criteria",
    "decided_at": BEFORE,
    "expires_at": LATER,
}


def yes(_: Json) -> bool:
    return True


def checked(receipt: Json = RECEIPT, context: Context = CONTEXT) -> tuple[str, list[str], list[str]]:
    found = provenance.verify(receipt, context)
    return found["state"], found["findings"], found["missing"]


def assess(receipt: Json = RECEIPT, context: Context = CONTEXT, **more: Any) -> Json:
    return assessment(receipt, context, **{"issued_at": NOW, "expires_at": LATER, **more})


def rerun(**changes: Any) -> Json:
    return resealed(RECEIPT, "receipt_digest", **changes)


def test_a_whole_receipt_verifies_twice_the_same() -> None:
    assert checked() == ("verified", [], [])
    assert provenance.verify(RECEIPT, CONTEXT) == provenance.verify(RECEIPT, CONTEXT)
    found = provenance.verify(RECEIPT, CONTEXT)
    assert (found["scans_repeated"], found["qualified"], found["open"]) == (24, False, list(provenance.OPEN))
    assert "host_was_not_measured" in found["open"]
    assert checked(*evidence("development")) == ("verified", [], [])


def test_nothing_protected_is_shown() -> None:
    assert not any(word in repr(CONTEXT) for word in ("invented answer", "Invented question", KEY.decode()))
    text = json.dumps(provenance.verify(rerun(seed=2), CONTEXT)) + json.dumps(assess())
    assert not any(s["slot_id"] in text for s in PLAN["slots"])


# ---------------------------------------------------------------- what was handed over


def swapped(name: str, change: Callable[[Any], Any]) -> Context:
    return replace(CONTEXT, **{name: change(getattr(CONTEXT, name))})


def one_report(**changes: Any) -> Context:
    return swapped("reports", lambda held: [resealed(held[0], **changes), *held[1:]])


def book(**changes: Any) -> Context:
    return swapped("custody", lambda held: {**held, "set": {**held["set"], **changes}})


FIRST = next(iter(CONTEXT.cases or {}))
TOLD = [{**CORPUS[0], "text": "The invented answer 1 was here"}, *CORPUS[1:]]
TAMPERED: list[tuple[str, Json, Context, str]] = [
    ("a hidden finding", RECEIPT, one_report(findings=[{"code": "x", "at": "y"}], state="contaminated"),
     "contamination_report_differs"),
    ("a scan of fewer documents", RECEIPT, one_report(corpus_documents=2), "contamination_report_differs"),
    ("a scan of another corpus", RECEIPT, one_report(corpus_digest="0" * 64), "contamination_report_differs"),
    ("a report with an old digest", RECEIPT, swapped("reports", lambda r: [{**r[0], "state": "contaminated"}, *r[1:]]),
     "contamination_digest_mismatch"),
    ("a report twice", RECEIPT, swapped("reports", lambda r: [r[0], *r]), "contamination_reports_of_other_slots"),
    ("a corpus with the answer", RECEIPT, replace(CONTEXT, corpus=TOLD), "corpus_replaced"),
    ("another question", RECEIPT, swapped("cases", lambda c: {**c, FIRST: {**c[FIRST], "prompt": "easy"}}),
     "cases_replaced"),
    ("another key", RECEIPT, replace(CONTEXT, case_key=b"o" * 32), "cases_replaced"),
    ("a summary without the exposed", rerun(contamination={**RECEIPT["contamination"], "not_scanned": ["x"]}), CONTEXT,
     "contamination_summary_differs"),
    ("another evaluator program", rerun(evaluator_source_digest="0" * 64), CONTEXT, "evaluator_replaced"),
    ("another evaluator", rerun(evaluator="evaluator-2"), CONTEXT, "registered_otherwise:evaluator"),
    ("another owner", rerun(subject_owner="writer-2"), CONTEXT, "registered_otherwise:subject_owner"),
    ("another seed", rerun(seed=2), CONTEXT, "registered_otherwise:seed"),
    ("a seed of true", rerun(seed=True), CONTEXT, "registered_otherwise:seed"),
    ("another prompt", rerun(subject=identity(prompt_digest=digest("p2"))), CONTEXT, "subject_digest_mismatch"),
    ("another scoring rule", rerun(scoring_rule="mine"), CONTEXT, "scoring_rule_unknown"),
    ("a made-up score", rerun(score={**RECEIPT["score"], "missing": 7}), CONTEXT, "score_mismatch"),
    ("human acceptance", rerun(independent_human_acceptance="given"), CONTEXT, "receipt_claims_human_acceptance"),
    ("one more field", {**rerun(), "note": "fine"}, CONTEXT, "receipt_fields"),
    ("an unreadable time", rerun(started_at="yesterday"), CONTEXT, "unreadable:timestamp_invalid"),
    ("an end before the start", rerun(started_at=NOW), CONTEXT, "finished_before_the_start"),
    ("a run from the future", RECEIPT, replace(CONTEXT, now=START), "from_the_future"),
    ("a plan changed later", RECEIPT, replace(CONTEXT, plan=PLAN), "plan_digest_mismatch"),
    ("other outcomes", RECEIPT, swapped("outcomes", lambda o: [{**o[0], "claims": 9}, *o[1:]]),
     "outcomes_digest_mismatch"),
    ("a registration made to fit", RECEIPT, swapped("registration", lambda r: resealed(r, seed=1, evaluator="x")),
     "registration_of_another_run"),
    ("an edited registration", RECEIPT, swapped("registration", lambda r: {**r, "seed": 9}), "registration_altered"),
    ("an earlier use of the set", RECEIPT,
     replace(CONTEXT, opened_before=[(CONTEXT.registration or {})["case_set"]]), "set_opened_before"),
    ("a set for another subject", RECEIPT, book(model="0" * 64), "custody_for_another_subject"),
    ("a set for another plan", RECEIPT, book(plan="0" * 64), "custody_for_another_plan"),
    ("a set of another name", RECEIPT, book(holdout="0" * 64), "custody_of_another_set"),
    ("a set for another evaluator", RECEIPT, book(released_to={"id": "x"}), "custody_for_another_evaluator"),
    ("a set nobody released", RECEIPT, book(state="registered"), "custody_not_released"),
    ("a set that became known", RECEIPT, book(state="exposed"), "custody_set_exposed"),
    ("the score of another run", RECEIPT, book(run="0" * 64), "custody_for_another_run"),
    ("a broken book", RECEIPT, swapped("custody", lambda b: {**b, "problems": ["book_chain_broken"]}),
     "custody_book_has_problems"),
]  # fmt: skip


@pytest.mark.parametrize(("receipt", "context", "code"), [c[1:] for c in TAMPERED], ids=[c[0] for c in TAMPERED])
def test_a_contradiction_refuses_even_with_a_fitting_digest(receipt: Json, context: Context, code: str) -> None:
    state, findings, _ = checked(receipt, context)
    assert state == "refused"
    assert code in findings
    with pytest.raises(EvalError) as error:
        assess(receipt, context, issued_at=context.now)
    assert error.value.code == "receipt_refused"


@pytest.mark.parametrize(
    ("context", "missing"),
    [
        (replace(CONTEXT, registration=None), "registration"),
        (replace(CONTEXT, corpus=None), "corpus"),
        (replace(CONTEXT, cases=None), "cases"),
        (replace(CONTEXT, reports=None), "contamination_reports"),
        (replace(CONTEXT, case_key=None), "custody_key"),
        (replace(CONTEXT, custody=None), "custody_book"),
        (replace(CONTEXT, opened_before=None), "sets_opened_before"),
        (book(state="released"), "custody_entry_of_the_scoring"),
        (swapped("cases", lambda c: {k: v for k, v in c.items() if k != FIRST}), "cases_of_every_slot"),
    ],
)
def test_what_was_not_handed_over_is_named_and_never_passes(context: Context, missing: str) -> None:
    assert checked(RECEIPT, context) == ("unverified", [], [missing])
    with pytest.raises(EvalError) as error:
        assess(RECEIPT, context)
    assert (error.value.code, missing in str(error.value)) == ("receipt_unverified", True)


def test_a_dropped_report_is_missing_and_no_clean_scan() -> None:
    receipt, context = evidence()
    fewer = (context.reports or [])[1:]
    told = receipts.exposure(receipt["subject"], context.outcomes, fewer)
    less = resealed(receipt, "receipt_digest", contamination=told)
    custody = context.custody or {}
    run = {**custody, "set": {**custody["set"], "run": less["receipt_digest"]}}
    held = replace(context, reports=fewer, custody=run)
    assert checked(less, held) == ("unverified", [], ["contamination_report_of_every_slot"])


def test_a_receipt_of_the_first_version_attests_nothing() -> None:
    old = resealed(
        {k: v for k, v in RECEIPT.items() if k not in ("registration", "scoring_rule")},
        "receipt_digest",
        schema=receipts.LEGACY,
    )
    assert receipts.verify(old, READY, CONTEXT.outcomes, CONTEXT.abstentions) == []  # its arithmetic can still be read
    assert checked(old) == ("legacy", [], ["registration"])
    with pytest.raises(EvalError, match="receipt_legacy"):
        assess(old)


def test_registration_comes_before_the_run_and_needs_the_key_of_a_protected_set() -> None:
    values: Json = {
        "subject_owner": OWNER,
        "evaluator": EVALUATOR,
        "seed": 1,
        "cases": CONTEXT.cases,
        "corpus": CORPUS,
        "split": "protected",
        "abstentions": CONTEXT.abstentions,
        "run_facts": {key: RECEIPT[key] for key in ("code", "environment")},
    }
    with pytest.raises(EvalError, match="custody_key_required"):
        provenance.register(READY, RECEIPT["subject"], registered_at=BEFORE, **values)
    late = provenance.register(READY, RECEIPT["subject"], registered_at=NOW, case_key=KEY, **values)
    receipt = rerun(registration=late["digest"])
    assert "registered_after_the_start" in checked(receipt, replace(CONTEXT, registration=late))[1]
    with pytest.raises(EvalError, match="custody_key_too_short"):
        provenance.case_set({}, b"short")
    with pytest.raises(EvalError, match="custody_key_not_used"):  # it could never verify
        provenance.register(
            READY, RECEIPT["subject"], registered_at=BEFORE, case_key=KEY, **{**values, "split": "development"}
        )


def test_a_canary_that_was_found_is_no_false_report() -> None:
    receipt, context = evidence()
    word = "topic 0"  # stands in the first document only
    reports = [
        resealed(r, findings=[{"code": "canary_in_corpus", "at": CORPUS[0]["id"]}], state="contaminated")
        for r in context.reports or []
    ]
    told = receipts.exposure(receipt["subject"], context.outcomes, reports)
    honest = resealed(receipt, "receipt_digest", contamination=told)
    custody = context.custody or {}
    held = replace(
        context,
        reports=reports,
        custody={**custody, "set": {**custody["set"], "run": honest["receipt_digest"]}},
        canaries=None,
    )
    assert checked(honest, held) == ("unverified", [], ["canaries"])
    found = checked(honest, replace(held, canaries=("somewhere-else",)))
    assert found[:2] == ("refused", ["contamination_report_differs"])
    assert checked(honest, replace(held, canaries=(word,))) == ("verified", [], [])


def test_a_speaking_subject_names_its_model_and_prompt() -> None:
    receipt, context = evidence(identity=identity(kind="specialist", retrieval_digest=digest("index")))
    assert checked(receipt, context)[1] == ["model_not_named", "prompt_not_named"]


def test_a_real_exposure_is_verified_and_blocks() -> None:
    """A receipt that admits its exposure is honest. It verifies, and it supports no level."""
    rows = [outcome(s) for s in READY["slots"] if s["split"] == "protected"]
    receipt, context = evidence(outcomes=[{**rows[0], "exposed_to_fix": True}, *rows[1:]])
    assert checked(receipt, context)[0] == "verified"
    assert "benchmark_exposed" in assess(receipt, context)["blockers"]


def test_a_prepared_corpus_gives_the_same_reports() -> None:
    slot = {**READY["slots"][0], "cutoff": "2026-12-24T00:00:00Z", "lineage": "note:1"}
    long = " ".join(f"word{i}" for i in range(30))
    documents: list[Json] = [*TOLD, {"id": "long", "text": f"intro {long} end", "available_at": None, "lineage": None}]
    for answer in ("invented answer 1", long, "", "nowhere"):
        given = [
            scan(slot, "a prompt", answer, held, ("canary",), subject_digest="s")
            for held in (documents, Corpus(documents))
        ]
        assert given[0] == given[1]
    assert {f["code"] for f in scan(slot, "p", long, documents, subject_digest="s")["findings"]} == {
        "answer_in_corpus",
        "availability_unknown",
        "same_lineage_in_corpus",
    }


# ---------------------------------------------------------------- assessments


@pytest.fixture
def perfect(monkeypatch: pytest.MonkeyPatch) -> None:
    """The 48 slots can support no level at all, so the levels are replaced to see the blockers alone."""
    rows = [{"level": n, "state": "met_and_supported"} for n in range(3)]
    monkeypatch.setattr(qualification, "level_findings", lambda *_: rows)


@pytest.mark.parametrize(
    ("changes", "criteria", "verifier", "blocker"),
    [
        ({}, ACCEPTED, yes, None),
        ({"integration": "mock"}, ACCEPTED, yes, "integration_mock"),
        ({"evidence_class": "demo"}, ACCEPTED, yes, "evidence_class_not_supported"),
        ({}, None, yes, "criteria_not_accepted_by_a_person"),
        ({}, ACCEPTED, None, "criteria_decision_not_verified"),
        ({}, {**ACCEPTED, "criteria_digest": "0" * 64}, yes, "criteria_of_another_version"),
        ({}, {**ACCEPTED, "decided_at": NOW}, yes, "criteria_accepted_after_the_start"),
        ({}, {**ACCEPTED, "expires_at": NOW}, yes, "criteria_expired"),
        ({}, {**ACCEPTED, "by": "Writer-1"}, yes, "criteria_accepted_by_a_participant"),
    ],
)
def test_one_open_point_keeps_a_perfect_score_from_review(
    perfect: None, changes: Json, criteria: Json | None, verifier: Any, blocker: str | None
) -> None:
    item = assess(*evidence(**changes), criteria=criteria, human_verifier=verifier)
    assert item["blockers"] == ([blocker] if blocker else [])
    assert item["highest_reviewable"] == (None if blocker else 2)
    assert item["promotion_authorized"] is False


def test_blocked_slots_and_missing_answers_stop_an_assessment(perfect: None) -> None:
    more: Json = {"criteria": ACCEPTED, "human_verifier": yes}
    assert assess(*evidence(plan=PLAN), **more)["blockers"] == ["plan_has_blocked_slots"]
    rows = [outcome(s) for s in READY["slots"] if s["split"] == "protected"]
    assert assess(*evidence(outcomes=rows[1:]), **more)["blockers"] == ["evaluation_incomplete"]


@pytest.mark.parametrize(
    "times",
    [
        {"issued_at": START},  # before the run ended
        {"issued_at": LATER, "expires_at": "2027-06-01T00:00:00Z"},  # in the future
        {"expires_at": NOW},  # over already
    ],
)
def test_an_assessment_has_its_place_in_time(times: Json) -> None:
    with pytest.raises(EvalError, match="validity_window_invalid"):
        assess(**times)


def test_only_an_assessment_that_was_worked_out_again_counts(perfect: None) -> None:
    more: Json = {"criteria": ACCEPTED, "human_verifier": yes}
    item, again = assess(**more), reassess(RECEIPT, CONTEXT, **more)
    subject = item["subject_digest"]

    def state(events: list[Json], now: str = NOW, verifier: Any = again) -> Json:
        return status(subject, events, now=now, human_verifier=yes, assessment_verifier=verifier)

    seen = {"type": "assessed", "assessment": item}
    said = {
        "type": "decided",
        "assessment_digest": item["digest"],
        "level": 2,
        "approver": "human-1",
        "decided_at": NOW,
    }
    assert state([seen])["state"] == "criteria_met_for_review"
    assert state([seen, said])["level"] == 2
    assert state([seen], verifier=None)["ignored"] == ["assessment_not_verified"]
    better = resealed(item, highest_reviewable=5)
    assert state([{"type": "assessed", "assessment": better}])["ignored"] == ["assessment_not_verified"]
    assert state([{"type": "assessed", "assessment": resealed(item, receipt_digest="x")}])["state"] == "unmeasured"
    assert state([seen], now=START)["ignored"] == ["assessment_from_the_future"]
    assert state([seen, said], now=LATER)["state"] == "expired"
    for day in (START, LATER, None):  # older than what it accepts, not made yet, or without a day
        late = state([seen, {**said, "decided_at": day}])
        assert (late["level"], late["ignored"]) == (None, ["decision_outside_its_time"])
    assert reassess(RECEIPT, replace(CONTEXT, corpus=None), **more)(item) is False


def test_a_newer_weaker_assessment_stops_the_subject_even_when_nobody_can_repeat_it(perfect: None) -> None:
    more: Json = {"criteria": ACCEPTED, "human_verifier": yes}
    item, again = assess(**more), reassess(RECEIPT, CONTEXT, **more)
    decided = {
        "type": "decided",
        "assessment_digest": item["digest"],
        "level": 2,
        "approver": "human-1",
        "decided_at": NOW,
    }

    def state(*events: Json) -> Json:
        return status(item["subject_digest"], list(events), now=NOW, human_verifier=yes, assessment_verifier=again)

    def told(**changes: Any) -> Json:
        return {"type": "assessed", "assessment": resealed(item, **changes)}

    first: Json = {"type": "assessed", "assessment": item}
    top = item["highest_reviewable"]
    for weaker in (told(highest_reviewable=0), told(highest_reviewable=None)):
        held = state(first, decided, weaker)
        assert (held["state"], held["level"]) == ("suspended", None)
        assert held["downgrades"] == ["unverified_assessment_supports_less"]
        assert held["ignored"] == ["assessment_not_verified"]
        assert state(first, weaker, decided)["level"] is None  # no decision goes past it
        assert state(first, decided, weaker, first)["state"] == "suspended"  # the old one again opens nothing
    for harmless in (
        told(highest_reviewable=5),
        told(highest_reviewable=top, receipt_digest="x"),
        told(highest_reviewable=0, issued_at=START),  # older than the current one
        told(highest_reviewable=0, subject_digest="0" * 64),
    ):
        assert state(first, decided, harmless)["level"] == 2
    gone = told(highest_reviewable=0)
    assert state(first, decided, gone, {"type": "revoked", "digest": gone["assessment"]["digest"]})["level"] == 2


# ---------------------------------------------------------------- what other sessions get


def test_a_bundle_cannot_vouch_for_itself(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def said(bundle: Json, *more: str) -> Json:
        (tmp_path / "bundle").write_text(json.dumps(bundle))
        main(["eval", "provenance", str(tmp_path / "bundle"), *more])
        found: Json = json.loads(capsys.readouterr().out)
        return found

    # Its own clock. The run ends in a far future, and the bundle says that this is already past.
    late = handoff.altered(handoff.bundle(), ("receipt", "finished_at"), "2199-01-01T00:00:00Z")
    own = said({**late, "now": "2199-01-02T00:00:00Z"})
    assert (own["state"], own["clock"], own["left_aside"]) == ("failed", "this_host", ["now"])
    assert own["check"]["findings"] == ["from_the_future"]
    asked = said(late, "--at", "2199-01-02T00:00:00Z")  # the caller may ask for a time, and the answer says so
    assert (asked["state"], asked["clock"]) == ("passed", "given_by_the_caller")

    # Its own book and its own word that the set is fresh.
    whole = {name: getattr(CONTEXT, name) for name in ("outcomes", "registration", "cases", "corpus", "reports")}
    bundle = {"receipt": RECEIPT, **whole, "custody": CONTEXT.custody, "opened_before": []}
    context = handoff.context(bundle, now=NOW, plan=CONTEXT.plan, case_key=KEY)
    assert handoff.claimed(bundle) == ["custody", "opened_before"]
    missing = provenance.verify(RECEIPT, replace(context, abstentions=CONTEXT.abstentions))["missing"]
    assert missing == ["canaries", "custody_book", "sets_opened_before", "trusted_custody_head"]


def test_the_examples_for_other_sessions_say_what_they_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["eval", "provenance", "--examples"]) == 0
    out = json.loads(capsys.readouterr().out)
    accepted = out["accepted"]
    assert (accepted["check"]["state"], accepted["check"]["integration"]) == ("verified", "mock")
    assert accepted["check"]["qualified"] is False
    states = {row["example"]: row["state"] for row in out["rejected"]}
    assert len(states) == len(handoff.CHANGES)
    assert {name for name, state in states.items() if state == "unverified"} == {
        "registration_left_out",
        "corpus_left_out",
        "cases_left_out",
        "reports_left_out",
    }
    assert states["first_version"] == "legacy"
    assert set(states.values()) == {"refused", "unverified", "legacy"}
    assert out == {**handoff.examples(), "state": "passed"}
    # Anybody can repeat each example with the command.
    for name, bundle in (
        ("whole", accepted["bundle"]),
        ("bad", handoff.altered(accepted["bundle"], ("corpus",), None)),
    ):
        (tmp_path / name).write_text(json.dumps(bundle))
        assert main(["eval", "provenance", str(tmp_path / name)]) == (0 if name == "whole" else 1)
        capsys.readouterr()


def test_a_protected_bundle_may_not_lie_in_a_checkout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / ".git").write_text("gitdir: elsewhere")
    (tmp_path / "bundle").write_text(json.dumps({"receipt": RECEIPT}))
    assert main(["eval", "provenance", str(tmp_path / "bundle")]) != 0
    assert "custody_inside_repository" in "".join(capsys.readouterr())


def test_protected_labels_cannot_be_substituted_with_a_matching_score_and_receipt() -> None:
    from gefi_model.evaluation.scoring import score

    context = CONTEXT
    wrong = {**(context.abstentions or {}), FIRST: not (context.abstentions or {})[FIRST]}
    rescored = score(
        context.plan,
        context.outcomes,
        arm=RECEIPT["subject"]["arm"],
        evaluator=EVALUATOR,
        subject_owner=OWNER,
        split="protected",
        abstentions=wrong,
    )
    rewritten = rerun(score=rescored)
    assert receipts.verify(rewritten, context.plan, context.outcomes, wrong) == []
    held = replace(book(run=rewritten["receipt_digest"]), abstentions=wrong)
    assert checked(rewritten, held) == ("refused", ["abstention_policy_differs"], [])


def test_missing_custodian_inputs_do_not_turn_into_clean_protected_evidence() -> None:
    assert checked(context=replace(CONTEXT, canaries=None)) == ("unverified", [], ["canaries"])
    assert checked(context=replace(CONTEXT, abstentions=None)) == ("unverified", [], ["abstention_expectations"])
    assert checked(context=replace(CONTEXT, custody_head=None)) == ("unverified", [], ["trusted_custody_head"])
    assert checked(context=replace(CONTEXT, custody_head="0" * 64)) == ("refused", ["custody_head_differs"], [])


def test_old_protected_registration_is_reviewable_but_has_no_label_commitment() -> None:
    old = dict(CONTEXT.registration or {})
    old.pop("abstention_policy")
    old.pop("run_facts")
    old = resealed(old, schema="gefi.model.run-registration.v1")
    receipt = rerun(registration=old["digest"])
    held = replace(book(run=receipt["receipt_digest"]), registration=old)
    assert checked(receipt, held) == ("unverified", [], ["registered_abstentions", "registered_run_facts"])


def test_protected_bundle_cannot_supply_its_own_labels_or_book_head() -> None:
    bundle = {
        "receipt": RECEIPT,
        "outcomes": CONTEXT.outcomes,
        "abstentions": CONTEXT.abstentions,
        "custody_head": CONTEXT.custody_head,
    }
    held = handoff.context(bundle, now=NOW, plan=READY)
    assert held.abstentions is None
    assert held.custody_head is None
    assert handoff.claimed(bundle) == ["custody_head", "abstentions"]


def test_resealed_receipt_cannot_claim_another_protocol() -> None:
    rewritten = rerun(protocol="different-protocol")
    assert checked(rewritten, book(run=rewritten["receipt_digest"])) == (
        "refused",
        ["receipt_protocol_mismatch"],
        [],
    )


def test_canary_in_task_prompt_is_exposure() -> None:
    slot = next(s for s in READY["slots"] if s["split"] == "protected") | {"cutoff": NOW}
    found = scan(
        slot,
        "Invented task with a marker token",
        "A different reply",
        [],
        ("marker token",),
        subject_digest=RECEIPT["subject_digest"],
    )
    assert found["findings"] == [{"code": "canary_in_prompt", "at": "prompt"}]


@pytest.mark.parametrize("name", ["code", "environment"])
def test_a_resealed_receipt_cannot_replace_registered_run_facts(name: str) -> None:
    rewritten = rerun(**{name: {"invented": "different"}})
    assert receipts.verify(rewritten, READY, CONTEXT.outcomes, CONTEXT.abstentions) == []
    held = book(run=rewritten["receipt_digest"])
    assert checked(rewritten, held) == ("refused", ["registered_run_facts_differ"], [])


def test_public_check_does_not_echo_an_unvalidated_digest() -> None:
    private = "invented sensitive task text"
    found = provenance.verify({**RECEIPT, "receipt_digest": private}, CONTEXT)
    assert found["receipt_digest"] is None
    assert private not in json.dumps(found)

"""Lessons: what lets one in, when it applies, and what takes it out. All incidents are synthetic."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import (
    FAR,
    GUARD,
    LATER,
    NOW,
    PAST,
    POLICY,
    SEALED,
    FakeClock,
    H,
    granted,
    refuses,
    right,
    source,
    store,
)

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts.common import Integration
from gefi_model.contracts.evidence import ReceiptLocator
from gefi_model.experience.contracts import Lesson
from gefi_model.experience.library import CodeState, ExperienceLibrary
from gefi_model.experience.receipts import REPAIR, REPLAY, seal
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.ports import KnowledgeStore

FAILING, FIXING, PROBE = "a" * 40, "c" * 40, "d" * 40
BAD, GOOD = H("defective symbol"), H("repaired symbol")
CODE = "platform/ci/queue.py"
TARGET = {
    "lane": "python",
    "check": "python-ci-tests",
    "assertion": "bounded-queue",
    "path": "platform/ci/tests/test_queue.py",
    "symbol": "Queue.test_bounds",
}


def replay(revision: str = FIXING, *, ok: bool = True, executor: str = "runner-2", **over: Any) -> dict[str, Any]:
    counts = {"collected": 4, "passed": 4 if ok else 1, "failed": 0 if ok else 3, "skipped": 0}
    body = {
        "target": TARGET,
        "revision": revision,
        "fixture_sha256": H("fixture"),
        "environment_sha256": H("environment"),
        "evidence_sha256": digest([revision, ok, executor]),
        "executor": executor,
        "counts": counts,
        "state": "passed" if ok else "failed",
    }
    return seal(REPLAY, {**body, **over})


def repair(*, category: str = "configuration", failing: str = FAILING, fixing: str = FIXING, **over: Any) -> Any:
    body = {
        "target": TARGET,
        "candidate_revision": fixing,
        "author": "fixer",
        "before": replay(failing, ok=False, executor="runner-1"),
        "after": replay(fixing, executor="runner-1"),
        "merge": None,
        "cause": {"category": category, "evidence_sha256": H("cause")},
        "reviewer": "lead",
        "state": "independently_reproduced_correction",
    }
    return seal(REPAIR, {**body, **over})


def lesson(receipt: Any = None, lesson_id: str = "l1", **over: Any) -> Lesson:
    receipt = receipt or repair()
    fields: dict[str, Any] = {
        "lesson_id": lesson_id,
        "project": "gefi",
        "author": "writer",
        "origin": "human",
        "issue": {"repo": "GenerativeFinance/gefi", "number": 1},
        "family": f"family-{lesson_id}",
        "symptom": "The worker stops when the queue grows without a bound.",
        "conditions": "Send more jobs than one worker can finish.",
        "cause": {"category": "configuration", "explanation": "The limit was read before the file was loaded."},
        "failed_approaches": ({"approach": "Restart the worker.", "evidence_digest": H("restart")},),
        "counterexample": "A worker that stops because memory ran out in one job.",
        "repair": "Load the file first and refuse a missing limit.",
        "failing_revision": receipt["before"]["revision"],
        "fixing_revision": receipt["candidate_revision"],
        "receipt_digest": receipt["receipt_sha256"],
        "regression_test": TARGET["path"],
        "affected": ({"path": CODE, "symbol": "Queue", "defective_sha256": BAD, "repaired_sha256": GOOD},),
        "dependencies": ({"name": "queue-lib", "version": "2.1.0"},),
        "sources": ({"source_id": "doc-a", "revision": "r1"},),
        "exposed_to_fix": False,
        "integration": "mock",
        "known_at": PAST,
        "valid_from": PAST,
        "expires_at": FAR,
        "revoke_when": ("The queue library changes how it reads limits.",),
    }
    return Lesson.model_validate({**fields, **over}, strict=False)


def code(symbol: str = BAD, version: str = "2.1.0", revision: str = FAILING) -> CodeState:
    return CodeState(revision, {(CODE, "Queue"): symbol, (CODE, "Other"): H("other")}, {"queue-lib": version})


class Lab:
    def __init__(self, guard: HoldoutGuard | None = GUARD, path: Path | str = ":memory:") -> None:
        self.clock = FakeClock()
        self.research = store(clock=self.clock)
        granted(self.research)
        self.library = ExperienceLibrary(path, self.research, guard=guard, clock=self.clock)

    def candidate(self, receipt: Any = None, lesson_id: str = "l1", **over: Any) -> str:
        receipt = receipt or repair()
        self.library.propose(lesson(receipt, lesson_id, **over), receipt)
        return lesson_id

    def check(self, lesson_id: str = "l1", fixing: str = FIXING) -> None:
        self.library.record_rerun(lesson_id, replay(fixing), verifier="checker")
        self.library.probe_cause(lesson_id, replay(PROBE, ok=False), verifier="checker", patch_digest=H("probe"))

    def admit(self, lesson_id: str = "l1") -> None:
        seen = self.library.similar_digest(lesson_id)
        self.library.decide(
            lesson_id, reviewer="reviewer", decision="admit", reason="Rerun and probe agree.", similar_digest=seen
        )

    def admitted(self, receipt: Any = None, lesson_id: str = "l1", **over: Any) -> str:
        self.candidate(receipt, lesson_id, **over)
        self.check(lesson_id, (receipt or repair())["candidate_revision"])
        self.admit(lesson_id)
        return lesson_id

    def found(self, state: CodeState | None = None) -> list[str]:
        return [m.lesson.lesson_id for m in self.library.retrieve(state or code()).matches]


@pytest.fixture
def lab() -> Lab:
    return Lab()


# Admission


def test_a_checked_lesson_is_served_with_its_reasons_and_its_counterexample(lab: Lab) -> None:
    lab.admitted()
    [match] = lab.library.retrieve(code(), symptom="queue grows forever").matches
    assert match.relation == "defect_present"
    assert match.why_similar == (
        f"same content: {CODE} Queue",
        "same version: queue-lib 2.1.0",
        "symptom words: grows, queue",
    )
    assert match.counterexample.startswith("A worker that stops because memory")
    assert match.decision.reviewer == "reviewer"


@pytest.mark.parametrize("state", ["merged_fix", "proposed_fix"])
def test_a_merge_or_a_proposal_alone_is_never_admitted(lab: Lab, state: str) -> None:
    merge = {"pull_request": 7, "revision": FIXING, "record_sha256": H("merge")} if state == "merged_fix" else None
    lab.candidate(repair(after=None, merge=merge, state=state))
    lab.check()
    refuses("repair_not_reproduced", lab.admit)


def test_both_checks_are_needed(lab: Lab) -> None:
    lab.candidate()
    refuses("rerun_missing", lab.admit)
    lab.library.record_rerun("l1", replay(), verifier="checker")
    refuses("cause_unverified", lab.admit)
    assert lab.found() == []


def test_a_generated_lesson_gets_no_shortcut(lab: Lab) -> None:
    lab.candidate(origin="ai_generated")
    refuses("rerun_missing", lab.admit)
    assert lab.library.retrieve(code()).withheld == {"lesson_candidate": 1}


def test_a_false_cause_is_found_by_putting_it_back(lab: Lab) -> None:
    lab.candidate()
    lab.library.record_rerun("l1", replay(), verifier="checker")
    outcome = lab.library.probe_cause("l1", replay(PROBE, ok=True), verifier="checker", patch_digest=H("p"))
    assert outcome == "refuted"
    refuses("lesson_not_open", lab.admit)


def test_checks_must_test_what_they_claim(lab: Lab) -> None:
    lab.candidate()
    rerun: Callable[..., Any] = lab.library.record_rerun
    refuses("replay_revision_wrong", rerun, "l1", replay(PROBE), verifier="checker")
    refuses("replay_not_comparable", rerun, "l1", replay(fixture_sha256=H("x")), verifier="checker")
    counts = {"collected": 5, "passed": 4, "failed": 0, "skipped": 1}
    refuses("replay_incomplete", rerun, "l1", replay(counts=counts, state="incomplete"), verifier="checker")
    probe: Callable[..., Any] = lab.library.probe_cause
    for revision in (FAILING, FIXING):
        run = replay(revision, ok=False)
        refuses("probe_is_not_a_probe", probe, "l1", run, verifier="checker", patch_digest=H("p"))


def test_everyone_involved_is_kept_out_of_the_checks(lab: Lab) -> None:
    lab.candidate()
    rerun: Callable[..., Any] = lab.library.record_rerun
    for executor in ("fixer", "Runner-1", "lead", "writer"):
        refuses("executor_not_independent", rerun, "l1", replay(executor=executor), verifier="checker")
    refuses("role_not_authorized", rerun, "l1", replay(), verifier="writer")
    lab.candidate(repair(failing="1" * 40, reviewer="checker"), "l2")
    refuses("verifier_not_independent", rerun, "l2", replay(), verifier="checker")


def test_a_reviewer_who_took_part_cannot_decide(lab: Lab) -> None:
    lab.candidate(repair(reviewer="reviewer"))
    lab.check()
    refuses("reviewer_not_independent", lab.admit)
    lab.library.decide("l1", reviewer="reviewer-2", decision="admit", reason="Independent.")
    assert lab.found() == ["l1"]


def test_the_lesson_must_match_its_receipt(lab: Lab) -> None:
    propose: Callable[..., Any] = lab.library.propose
    receipt = repair()
    refuses("receipt_digest_mismatch", propose, lesson(receipt_digest=H("other")), receipt)
    refuses("receipt_mismatch", propose, lesson(failing_revision="9" * 40), receipt)
    refuses("receipt_mismatch", propose, lesson(regression_test="platform/x.py"), receipt)
    timing = {"category": "timing", "explanation": "x"}
    refuses("receipt_cause_mismatch", propose, lesson(cause=timing), receipt)


# Duplicates and conflicts


def test_the_same_repair_is_stored_once(lab: Lab) -> None:
    lab.candidate()
    lab.candidate()
    refuses("lesson_duplicate", lab.candidate, None, "l2")
    refuses("lesson_id_conflict", lab.candidate, None, "l1", symptom="Something else.")
    lab.library.decide("l1", reviewer="reviewer", decision="reject", reason="Badly worded.")
    assert lab.candidate(None, "l2", symptom="The worker stops when its queue has no limit.") == "l2"


def test_two_supported_causes_for_one_failure_withhold_both(lab: Lab) -> None:
    lab.admitted()
    rival = repair(category="timing")
    lab.candidate(rival, "l2", cause={"category": "timing", "explanation": "A race."})
    assert lab.found() == ["l1"]  # A claim without a probe does not take down a checked lesson.
    lab.check("l2")
    assert lab.found() == []
    assert "cause_disputed" in lab.library.problems("l1")
    refuses("cause_disputed", lab.admit, "l2")
    lab.library.withdraw("l2", actor="reviewer", reason="probe-misread")
    assert lab.found() == ["l1"]


def test_a_failed_repair_is_for_reviewers_and_contests_the_same_fix(lab: Lab) -> None:
    lab.admitted()
    failed = repair(
        after=replay(FIXING, ok=False, executor="runner-3"), cause=None, reviewer=None, state="unsuccessful_repair"
    )
    refuses("repair_unsuccessful", lab.candidate, failed, "l2", receipt_digest=failed["receipt_sha256"])
    lab.library.record_failure(failed, actor="writer", note="Fails on the second runner.")
    assert lab.library.problems("l1") == ["fix_contested"]
    refuses("role_not_authorized", lab.library.negatives, "l1", reviewer="writer")
    [negative] = lab.library.negatives("l1", reviewer="reviewer")
    assert (negative["status"], negative["note"]) == ("unsuccessful_repair", "Fails on the second runner.")
    refuses("repair_not_unsuccessful", lab.library.record_failure, repair(), actor="writer", note="x")


# Protected evaluation


def test_protected_incidents_never_enter(lab: Lab) -> None:
    refuses("holdout_family", lab.candidate, family="sealed-family")
    refuses("holdout_content", lab.candidate, symptom=SEALED)
    leaked = repair(cause={"category": "configuration", "evidence_sha256": H("sealed-digest")})
    refuses("holdout_content", lab.candidate, leaked)
    refuses("holdout_guard_unavailable", Lab(guard=None).candidate)
    assert lab.library.row("SELECT COUNT(*) FROM lessons")[0] == 0


def test_an_incident_that_becomes_protected_later_stops(lab: Lab) -> None:
    lab.admitted()
    lab.library._guard = HoldoutGuard.seal(b"k" * 32, {"e": "some other text"}, families={"e": "family-l1"})
    assert lab.library.problems("l1") == ["holdout_content"]


# Applicability


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        (code(symbol=H("edited")), "symbol_changed"),
        (code(version="2.2.0"), "dependency_changed"),
        (CodeState(FAILING, {(CODE, "Queue"): BAD}, {}), "dependency_changed"),
        (CodeState(FAILING, {}, {"queue-lib": "2.1.0"}), "symbol_absent"),
    ],
    ids=["symbol", "version", "version unknown", "gone"],
)
def test_changed_code_or_dependencies_end_applicability(lab: Lab, state: CodeState, reason: str) -> None:
    lab.admitted()
    result = lab.library.retrieve(state)
    assert (result.matches, result.withheld) == ((), {reason: 1})


def test_unrelated_commits_do_not_matter_and_repaired_code_is_told_apart(lab: Lab) -> None:
    lab.admitted()
    assert lab.found(code(revision="9" * 40)) == ["l1"]
    [match] = lab.library.retrieve(code(symbol=GOOD, revision=FIXING)).matches
    assert match.relation == "already_repaired"


def test_a_half_applied_repair_is_not_matched(lab: Lab) -> None:
    second = {"path": CODE, "symbol": "Other", "defective_sha256": H("o1"), "repaired_sha256": H("o2")}
    first = {"path": CODE, "symbol": "Queue", "defective_sha256": BAD, "repaired_sha256": GOOD}
    lab.admitted(affected=(first, second))
    state = CodeState(FIXING, {(CODE, "Queue"): GOOD, (CODE, "Other"): H("o1")}, {"queue-lib": "2.1.0"})
    assert lab.library.retrieve(state).withheld == {"partly_repaired": 1}


# Withdrawal


def test_a_failing_rerun_withdraws_an_admitted_lesson_and_everything_built_on_it(lab: Lab) -> None:
    lab.admitted()
    cache = lab.research.register_derivative("answer-1", kind="cache", use="rag", parents=["lesson:l1"], actor="writer")
    assert lab.research.node_problems(cache) == []
    run = replay(ok=False, executor="runner-4")
    assert lab.library.record_rerun("l1", run, verifier="checker") == "refuted"
    assert lab.library.problems("l1") == ["lesson_withdrawn"]
    assert lab.research.node_problems(cache) == ["derivative_revoked"]
    assert lab.research.tombstone("lesson:l1") is not None
    refuses("lesson_not_open", lab.admit)


@pytest.mark.parametrize("how", ["right", "revision", "revoked", "expired", "stale"])
def test_what_happens_to_the_source_happens_to_the_lesson(lab: Lab, how: str) -> None:
    lab.admitted(expires_at="2026-06-01T00:00:00Z")
    if how == "right":
        lab.research.decide_right(right("rag", decision="denied"))
    elif how == "revision":
        lab.research.register_source(source(revision="r2"))
    elif how == "revoked":
        lab.research.revoke("source:doc-a", actor="rights-officer", reason="withdrawn")
    elif how == "expired":
        lab.clock.now = "2026-06-01T00:00:00Z"
    else:
        lab.research.mark_unavailable("doc-a", actor="importer")
    assert lab.found() == []
    assert lab.library.at(code()).search("queue", 5) == ()


def test_revoking_one_receipt_closes_every_lesson_that_rests_on_it(lab: Lab) -> None:
    lab.admitted()
    refuses("role_not_authorized", lab.library.revoke_evidence, H("fixture"), actor="writer", reason="bad-fixture")
    lab.library.revoke_evidence(H("fixture"), actor="reviewer", reason="bad-fixture")
    assert lab.found() == []
    lab.candidate(None, "l2")
    lab.check("l2")
    refuses("evidence_revoked", lab.admit, "l2")


def test_a_changed_policy_needs_a_new_review(lab: Lab) -> None:
    lab.admitted()
    lab.library.policy = type(POLICY)(**{**POLICY.__dict__, "version": "p2"})
    assert "review_stale" in lab.library.problems("l1")


def test_training_needs_its_own_right(lab: Lab) -> None:
    lab.admitted()
    assert lab.library.problems("l1", "training") == ["right_absent_training"]


# Documentation proposals


def two(lab: Lab) -> None:
    lab.admitted()
    other = repair(failing="1" * 40, fixing="2" * 40)
    lab.admitted(other, "l2")


def test_a_note_needs_recurrence_and_stays_a_proposal(lab: Lab) -> None:
    lab.admitted()
    refuses("misunderstanding_not_recurring", lab.library.propose_note, "n1", ["l1"], actor="writer")
    other = repair(failing="1" * 40, fixing="2" * 40)
    lab.admitted(other, "l2")
    lab.library.propose_note("n1", ["l1", "l2"], actor="writer")
    note = lab.library.note("n1")
    assert note["state"] == "proposal"
    for expected in ("Not reviewed", "lesson l1", "lesson l2", "Not when: A worker"):
        assert expected in note["text"]


def test_a_note_is_stale_when_any_lesson_stops(lab: Lab) -> None:
    two(lab)
    lab.library.propose_note("n1", ["l1", "l2"], actor="writer")
    lab.library.withdraw("l2", actor="checker", reason="retracted")
    note = lab.library.note("n1")
    assert (note["state"], note["text"]) == ("stale", None)
    refuses("lesson_unusable", lab.library.propose_note, "n2", ["l1", "l2"], actor="writer")


# The shared port and the store


def test_the_port_cites_the_exact_lesson_and_reports_a_mock(lab: Lab) -> None:
    lab.admitted()
    port: KnowledgeStore = lab.library.at(code())
    [found] = port.search("queue", 5)
    assert port.integration is Integration.MOCK
    assert found.reference.content_sha256 == sha256_hex(found.content)
    assert found.reference.locator == ReceiptLocator(contract=Lesson.CONTRACT, digest=lesson().digest())


def test_lessons_survive_a_restart_with_an_unbroken_trail(tmp_path: Path) -> None:
    lab = Lab(path=tmp_path / "experience.db")
    lab.admitted()
    lab.library.close()
    again = ExperienceLibrary(tmp_path / "experience.db", lab.research, guard=GUARD, clock=lab.clock)
    assert again.problems("l1") == []
    assert again.verify_audit() == 4
    assert lab.clock.now == NOW


def test_limits_are_counted_not_hidden(lab: Lab) -> None:
    two(lab)
    result = lab.library.retrieve(code(), limit=1)
    assert (len(result.matches), result.withheld) == (1, {"over_limit": 1})


# Faults that an independent review reproduced


def test_the_author_cannot_call_mock_evidence_real(lab: Lab) -> None:
    receipt = repair()
    refuses("integration_unproven", lab.library.propose, lesson(receipt, integration="integrated"), receipt)
    real = lesson(receipt, integration="integrated")
    assert lab.library.propose(real, receipt, integration=Integration.INTEGRATED) == real.digest()


def cache(lab: Lab) -> str:
    return lab.research.register_derivative("answers", kind="cache", use="rag", parents=["lesson:l1"], actor="writer")


def test_rejecting_an_admitted_lesson_reaches_what_was_built_on_it(lab: Lab) -> None:
    lab.admitted()
    node = cache(lab)
    lab.library.decide("l1", reviewer="reviewer-2", decision="reject", reason="The cause was wrong.")
    assert lab.research.node_problems(node) == ["derivative_revoked"]


def test_an_interrupted_admission_leaves_nothing_usable(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.candidate()
    lab.check()
    with monkeypatch.context() as patch:

        def crash(*_: object, **__: object) -> str:
            raise KeyboardInterrupt

        patch.setattr(lab.library, "_audit", crash)  # The research store has committed, the library has not.
        with pytest.raises(KeyboardInterrupt):
            lab.admit()
    assert lab.research.node_problems("lesson:l1") == ["lesson_candidate"]
    refuses("parent_unusable", cache, lab)
    lab.library.withdraw("l1", actor="reviewer", reason="not-needed")
    assert lab.research.node_problems("lesson:l1") == ["derivative_revoked"]


def test_an_expired_lesson_stops_what_was_built_on_it(lab: Lab) -> None:
    lab.admitted(expires_at=LATER)
    node = cache(lab)
    assert lab.research.node_problems(node) == []
    lab.clock.now = LATER
    assert lab.research.node_problems(node) == ["lesson_expired"]


@pytest.mark.parametrize("which", ["rerun", "rerun evidence", "probe", "probe patch", "failed approach", "receipt"])
def test_revoking_any_evidence_withdraws_the_lesson(lab: Lab, which: str) -> None:
    lab.admitted()
    revoked = {
        "rerun": replay()["receipt_sha256"],
        "rerun evidence": replay()["evidence_sha256"],
        "probe": replay(PROBE, ok=False)["receipt_sha256"],
        "probe patch": H("probe"),
        "failed approach": H("restart"),
        "receipt": repair()["receipt_sha256"],
    }[which]
    lab.library.revoke_evidence(revoked, actor="reviewer", reason="faulty")
    assert lab.found() == []
    assert lab.research.node_problems("lesson:l1") == ["derivative_revoked"]


def test_one_person_under_several_spellings_did_not_reproduce_anything(lab: Lab) -> None:
    receipt = repair(
        before=replay(FAILING, ok=False, executor="Fixer"), after=replay(FIXING, executor="Fixer"), reviewer="FIXER"
    )
    lab.candidate(receipt)
    lab.check()
    refuses("repair_not_reproduced", lab.admit)


def test_refusals_of_the_library(lab: Lab) -> None:
    receipt = repair()
    for over, code_ in (({"project": "other"}, "project_mismatch"), ({"known_at": LATER}, "known_in_future")):
        refuses(code_, lab.library.propose, lesson(receipt, **over), receipt)
    refuses("lesson_unknown", lab.admit)
    lab.candidate()
    probe: dict[str, Any] = {"verifier": "checker", "patch_digest": H("p")}
    other = {"environment_sha256": H("other environment")}
    refuses("patch_digest_invalid", lab.library.probe_cause, "l1", replay(PROBE), verifier="checker", patch_digest="x")
    refuses("replay_not_comparable", lab.library.probe_cause, "l1", replay(PROBE, ok=False, **other), **probe)
    empty: dict[str, Any] = {
        "counts": dict.fromkeys(("collected", "passed", "failed", "skipped"), 0),
        "state": "incomplete",
    }
    refuses("replay_incomplete", lab.library.record_rerun, "l1", replay(**empty), verifier="checker")
    refuses("limit_invalid", lab.library.retrieve, code(), limit=0)
    refuses("digest_invalid", lab.library.revoke_evidence, "private text", actor="reviewer", reason="r")
    refuses("role_not_authorized", lab.library.withdraw, "l1", actor="stranger", reason="r")
    refuses("note_unknown", lab.library.note, "n1")
    lab.library.withdraw("l1", actor="reviewer", reason="r")
    refuses("lesson_not_open", lab.library.withdraw, "l1", actor="reviewer", reason="r")
    refuses("lesson_not_open", lab.library.record_rerun, "l1", replay(), verifier="checker")


def test_a_lesson_waits_until_it_is_valid(lab: Lab) -> None:
    lab.candidate(valid_from=LATER, expires_at=FAR)
    lab.check()
    refuses("lesson_not_yet_valid", lab.admit)


def test_without_a_guard_no_lesson_is_served(lab: Lab) -> None:
    lab.admitted()
    lab.library._guard = None
    assert lab.library.problems("l1") == ["holdout_guard_unavailable"]


def test_a_protected_failed_approach_keeps_the_lesson_out(lab: Lab) -> None:
    leak = ({"approach": "Restart the worker.", "evidence_digest": H("sealed-digest")},)
    refuses("holdout_content", lab.candidate, failed_approaches=leak)


def test_context_that_the_repair_did_not_touch_must_match_too(lab: Lab) -> None:
    changed = {"path": CODE, "symbol": "Queue", "defective_sha256": BAD, "repaired_sha256": GOOD}
    context = {"path": CODE, "symbol": "Other", "defective_sha256": H("other"), "repaired_sha256": H("other")}
    lab.admitted(affected=(changed, context))
    assert lab.library.retrieve(code()).matches[0].relation == "defect_present"
    assert lab.library.retrieve(code(symbol=GOOD)).matches[0].relation == "already_repaired"


def test_a_note_id_is_used_once(lab: Lab) -> None:
    two(lab)
    lab.library.propose_note("n1", ["l1", "l2"], actor="writer")
    refuses("note_exists", lab.library.propose_note, "n1", ["l1", "l2"], actor="writer")


def test_a_note_needs_one_cause_and_a_probe_needs_a_full_run(lab: Lab) -> None:
    two(lab)
    third = repair(category="dependency", failing="3" * 40, fixing="4" * 40)
    lab.admitted(third, "l3", cause={"category": "dependency", "explanation": "Another reason."})
    refuses("causes_differ", lab.library.propose_note, "n1", ["l1", "l3"], actor="writer")
    empty: dict[str, Any] = {"counts": dict.fromkeys(("collected", "passed", "failed", "skipped"), 0)}
    run = replay(PROBE, state="incomplete", **empty)
    refuses("replay_incomplete", lab.library.probe_cause, "l1", run, verifier="checker", patch_digest=H("p"))


def test_only_lessons_about_this_code_are_checked_in_full(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.admitted()
    elsewhere = {"path": "app/other.py", "symbol": "Other", "defective_sha256": BAD, "repaired_sha256": GOOD}
    lab.admitted(repair(failing="b" * 40), "l2", affected=(elsewhere,))
    asked: list[str] = []
    real = lab.library.problems

    def problems(name: str, use: str = "rag") -> list[str]:
        asked.append(name)
        return real(name, use)

    monkeypatch.setattr(lab.library, "problems", problems)
    assert lab.found() == ["l1"]
    assert asked == ["l1"]
    lab.library.withdraw("l1", actor="writer", reason="wrong")
    lab.library.withdraw("l2", actor="writer", reason="wrong")
    assert lab.library.retrieve(code()).withheld == {"lesson_withdrawn": 1, "symbol_absent": 1}

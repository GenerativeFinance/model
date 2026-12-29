"""What may be learned from lessons, and what never may (issue #26). All incidents are synthetic."""

from __future__ import annotations

from typing import Any

import pytest
from adaptation.test_portfolio import experiment
from experience.test_library import BAD, CODE, FIXING, GOOD, PROBE, Lab, code, lesson, repair, replay
from knowledge_support import GUARD, NOW, PAST, H, granted, refuses, right

from gefi_model.adaptation.contracts import ResidualFamily
from gefi_model.adaptation.data import Record, admit
from gefi_model.adaptation.improvement import ImprovementOutcome
from gefi_model.adaptation.proposals import ImprovementProposal, problems, propose
from gefi_model.contracts.common import Integration

OTHER = "platform/ci/cache.py"
LATER_REVISION = "e" * 40
SECOND: dict[str, Any] = {
    "lesson_id": "l2",
    "affected": ({"path": OTHER, "symbol": "Cache", "defective_sha256": BAD, "repaired_sha256": GOOD},),
    "cause": {"category": "configuration", "explanation": "Its size came from a default that nobody had set."},
    "repair": "Read the size from the deployment and stop when it is absent.",
}


@pytest.fixture
def lab() -> Lab:
    return Lab()


def second(lab: Lab, **over: Any) -> str:
    receipt = repair(failing="1" * 40, fixing="2" * 40)
    return lab.admitted(receipt, **{**SECOND, **over})


# Duplicates


def test_a_reviewer_names_the_lessons_that_look_the_same(lab: Lab) -> None:
    lab.admitted()
    receipt = repair(failing="1" * 40, fixing="2" * 40)
    lab.candidate(receipt, "copy")
    lab.check("copy", "2" * 40)
    assert lab.library.similar("copy") == {"l1": ("admitted", "same_change", "same_reasoning")}
    decide: Any = lab.library.decide
    refuses("similar_lessons_not_acknowledged", decide, "copy", reviewer="reviewer", decision="admit", reason="New.")
    lab.admit("copy")
    assert set(lab.found()) == {"copy", "l1"}


def test_another_change_with_other_words_is_not_similar(lab: Lab) -> None:
    lab.admitted()
    second(lab)
    assert lab.library.similar("l1") == {}


def test_a_rejected_lesson_does_not_come_back_under_another_name(lab: Lab) -> None:
    lab.candidate()
    lab.library.decide("l1", reviewer="reviewer", decision="reject", reason="The cause was wrong.")
    refuses("lesson_rejected_before", lab.candidate, None, "l9", author="writer")
    changed = {"category": "configuration", "explanation": "The limit was read before the file was loaded again."}
    lab.candidate(None, "l3", cause=changed)
    assert lab.library.similar("l3")["l1"][0] == "rejected"


# Training data


def example(text: str, node: str = "lesson:l1", name: str = "r1") -> Record:
    return Record(name, text, node, f"fam-{name}", frozenset({name}), PAST)


def admitted_texts(lab: Lab, *records: Record) -> tuple[list[str], dict[str, int]]:
    check, library = lab.library.problems, lab.library
    kept, report = admit(
        records,
        check=lambda node, use: check(node.removeprefix("lesson:"), use),
        guard=GUARD,
        stated_by=library.statements,
        refused_texts=library.refused_texts(),
    )
    return [r.record_id for r in kept], dict(report.rejected)


def test_only_the_words_of_a_usable_lesson_can_be_learned(lab: Lab) -> None:
    granted(lab.research, kinds=("training",))
    lab.admitted()
    good = lesson().repair
    free = "The model thinks that the queue was too short and that more workers would help here."
    assert admitted_texts(lab, example(good)) == (["r1"], {})
    assert admitted_texts(lab, example(free)) == ([], {"text_not_from_its_source": 1})
    # An approach that failed is in the lesson as a warning. It is not something to repeat.
    assert admitted_texts(lab, example("Restart the worker.")) == ([], {"rejected_lesson": 1})
    lab.research.decide_right(right("training", decision="denied"))
    assert lab.library.statements("lesson:l1") == ()
    assert admitted_texts(lab, example(good))[1] == {"right_denied_training": 1}


def test_unverified_and_refused_reasoning_is_never_learned(lab: Lab) -> None:
    """The same words, offered under a lesson that is admitted."""
    granted(lab.research, kinds=("training",))
    second(lab)
    lab.candidate()
    waiting = lesson().cause.explanation
    assert waiting in lab.library.refused_texts()
    assert admitted_texts(lab, example(waiting, "lesson:l2")) == ([], {"rejected_lesson": 1})
    lab.library.decide("l1", reviewer="reviewer", decision="reject", reason="The cause was wrong.")
    assert admitted_texts(lab, example(waiting, "lesson:l2")) == ([], {"rejected_lesson": 1})
    failed = repair(failing="3" * 40, fixing="4" * 40, state="unsuccessful_repair",
                    after=replay("4" * 40, ok=False, executor="runner-1"), reviewer=None, cause=None)  # fmt: skip
    lab.library.record_failure(failed, actor="writer", note="Doubling the number of workers did not help at all.")
    assert "Doubling the number of workers did not help at all." in lab.library.refused_texts()
    assert lab.library.statements("claim:c1") == lab.library.statements("lesson:none") == ()


# Regression links


def test_a_regression_is_linked_and_does_not_refute_the_lesson(lab: Lab) -> None:
    lab.admitted()
    assert lab.library.regressions()["l1"]["state"] == "not_run"
    assert lab.library.record_regression("l1", replay(PROBE), verifier="checker") == "passed"
    lab.clock.now = "2026-02-01T00:00:00Z"
    again = replay(LATER_REVISION, ok=False)
    assert lab.library.record_regression("l1", again, verifier="checker") == "failed"
    lab.library.record_regression("l1", again, verifier="checker")
    link = lab.library.regressions()["l1"]
    assert (link["state"], link["revisions"], link["failed_revisions"]) == ("failed", 2, 1)
    assert lab.found() == ["l1"]
    lab.library.record_regression("l1", replay(LATER_REVISION), verifier="checker")
    assert lab.library.regressions()["l1"]["state"] == "unstable"
    lab.library.verify_audit()


def test_only_a_later_comparable_run_counts(lab: Lab) -> None:
    record: Any = lab.library.record_regression
    lab.candidate()
    refuses("lesson_not_admitted", record, "l1", replay(PROBE), verifier="checker")
    lab.check()
    lab.admit()
    refuses("regression_not_later", record, "l1", replay(FIXING), verifier="checker")
    refuses("replay_not_comparable", record, "l1", replay(PROBE, fixture_sha256=H("x")), verifier="checker")
    refuses("role_not_authorized", record, "l1", replay(PROBE), verifier="writer")
    refuses("executor_not_independent", record, "l1", replay(PROBE, executor="runner-1"), verifier="checker")
    assert lab.library.regressions()["l1"]["state"] == "not_run"


# Proposals


def residual(**over: Any) -> ResidualFamily:
    fields: dict[str, Any] = {
        "plan_digest": H("plan"), "family": "f1", "tasks": 9, "failures": 4, "unavailable": 0, "unmeasured": 0,
        "fixed_by_prompt": 4, "fixed_by_context": 0, "unstable": 0, "persistent": 0, "remedy": "improve_prompt",
        **over,
    }  # fmt: skip
    return ResidualFamily(**fields)


def undone() -> ImprovementOutcome:
    return ImprovementOutcome(
        experiment_digest=experiment().digest(), decision="roll_back", reasons=("not_measured",), result_digest=None,
        rollback_digest=H("back"), integration=Integration.MOCK, decided_at=NOW,
    )  # fmt: skip


def ask(lab: Lab, given: ResidualFamily | None = None, names: tuple[str, ...] = ("l1", "l2")) -> ImprovementProposal:
    past = [(experiment(), undone())]
    return propose(lab.library, given or residual(), names, past, proposal_id="p1", author="writer")


def test_a_proposal_names_its_evidence_and_what_was_undone_before(lab: Lab) -> None:
    lab.admitted()
    second(lab)
    made = ask(lab)
    assert [s.lesson_id for s in made.support] == ["l1", "l2"]
    assert made.rejected_before == ("e1",)
    assert {s.regression_state for s in made.support} == {"not_run"}
    assert (made.execution_authorized, made.training_use) == (False, False)
    assert problems(made, lab.library) == []
    with pytest.raises(ValueError, match="training_use"):
        ImprovementProposal.model_validate({**made.model_dump(), "training_use": True})


def test_a_proposal_needs_a_measured_remedy_and_separate_incidents(lab: Lab) -> None:
    lab.admitted()
    second(lab)
    refuses("training_disabled", ask, lab, residual(remedy="consider_adaptation"))
    for remedy in ("measure_first", "restore_service", "none"):
        refuses("remedy_not_measured", ask, lab, residual(remedy=remedy))
    refuses("remedy_not_measured", ask, lab, residual(remedy="improve_retrieval"))
    refuses("incident_not_recurring", ask, lab, None, ("l1",))
    receipt = repair(failing="5" * 40, fixing="6" * 40)
    lab.admitted(receipt, "copy", family="other")
    refuses("support_counted_twice", ask, lab, None, ("l1", "copy"))


def test_a_proposal_falls_with_a_lesson_or_a_regression(lab: Lab) -> None:
    lab.admitted()
    second(lab)
    made = ask(lab)
    lab.library.record_regression("l1", replay(PROBE, ok=False), verifier="checker")
    assert problems(made, lab.library) == ["regression_failed"]
    refuses("regression_failed", ask, lab)
    lab.library.withdraw("l2", actor="writer", reason="cause_doubtful")
    assert "derivative_revoked" in problems(made, lab.library)
    refuses("lesson_unusable", ask, lab)
    assert (CODE, "Queue") in code().symbols

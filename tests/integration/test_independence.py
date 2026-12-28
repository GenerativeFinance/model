"""Whether a candidate could steer its own tests is said by the runner, and only a clear answer counts (issue 162)."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import factories
import pytest
from factories import HUMAN, SCOPE, T0, WRITER
from harness import FIXTURE_AUTHOR, Crash, Harness, diff
from pydantic import ValidationError

from gefi_model.adapters.mocks import ScriptedExecutor
from gefi_model.contracts import (
    CandidateBinding,
    Capability,
    ExecutionReceipt,
    Integration,
    Principal,
    ToolRequest,
    ToolResult,
    format_timestamp,
    parse_timestamp,
)
from gefi_model.controller import Proposal, State
from gefi_model.controller.independence import IndependenceAnswer, Witness, ask, objection, objections
from gefi_model.errors import GefiModelError

RUNNER = Principal(kind="service", id="runner-1")


def at(seconds: int) -> str:
    return format_timestamp(parse_timestamp(T0) + timedelta(seconds=seconds))


def statement(request: str, result: str, candidate: Any, **changes: Any) -> IndependenceAnswer:
    known: dict[str, Any] = {
        "request_digest": request, "result_digest": result, "candidate": candidate, "verdict": "independent",
        "harness": "python-pytest", "inputs_digest": "e" * 64, "issued_by": RUNNER,
        "integration": Integration.INTEGRATED, "issued_at": T0, "expires_at": at(7200),
    }  # fmt: skip
    return IndependenceAnswer(**(known | changes))


class Runner:
    """Answers for every run it is asked about, unless a test changes the answer."""

    def __init__(self, harness: Harness, **changes: Any) -> None:
        self.harness, self.changes, self.asked = harness, changes, 0
        self.then: Callable[[], object] = lambda: None

    def about(self, request_digest: str, result_digest: str) -> IndependenceAnswer | None:
        self.asked += 1
        self.then()
        with self.harness.journal.transaction() as tx:
            proposal = tx.sql.execute("SELECT proposal_digest FROM tasks").fetchone()[0]
            candidate = self.harness.controller._load(tx, Proposal, proposal).candidate
        return statement(request_digest, result_digest, candidate, **self.changes)


def with_runner(harness: Harness, runner: Any) -> Any:
    harness.journal.close()
    harness.independence = runner
    harness.open()
    return runner


def reasons(harness: Harness) -> set[str]:
    packet, _ = harness.controller.packet("task-1")
    return {b.code for b in packet.qualification_blockers} - {
        "identity_not_authenticated", "mock_component", "no_model", "isolation_not_enforced",
    }  # fmt: skip


def test_a_clear_answer_about_both_runs_takes_one_reason_away_and_approves_nothing(harness: Harness) -> None:
    runner = with_runner(harness, Runner(harness))
    view = harness.to_awaiting()
    assert (view.state, runner.asked, reasons(harness)) == (State.AWAITING_HUMAN, 2, set())
    noted = [event for event in harness.journal.events("task-1") if event["event"] == "independence"]
    assert [len(event["refs"]) for event in noted] == [2]
    assert harness.controller.hand_off("task-1") == view
    assert len([e for e in harness.journal.events("task-1") if e["event"] == "independence"]) == 1
    harness.restart()
    harness.journal.require_sound()


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"verdict": "not_independent", "reasons": ("setup_import_changed",)}, "tests_not_independent"),
        ({"verdict": "unsupported", "reasons": ("vitest_not_pinned",)}, "independence_unsupported"),
        ({"verdict": "undetermined", "reasons": ("import_not_resolved",)}, "independence_undetermined"),
        ({"request_digest": "0" * 64}, "independence_of_another_run"),
        ({"result_digest": "0" * 64}, "independence_of_another_run"),
        ({"expires_at": at(1)}, "independence_stale"),
        ({"issued_at": at(3600)}, "independence_stale"),
        ({"integration": Integration.MOCK}, "independence_is_mock"),
        ({"issued_by": WRITER}, "independence_claimed_by_author"),
    ],
)
def test_any_other_answer_is_left_to_a_person(harness: Harness, changes: dict[str, Any], code: str) -> None:
    with_runner(harness, Runner(harness, **changes))
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    harness.controller.review("task-1", harness.evaluator)
    harness.clock.advance(10)
    harness.controller.hand_off("task-1")
    assert reasons(harness) == {code}


@pytest.mark.parametrize("answer", ["none", "fault", "not a statement"])
def test_no_answer_is_an_unknown_and_never_stops_the_handoff(harness: Harness, answer: str) -> None:
    class Bad:
        def about(self, request_digest: str, result_digest: str) -> Any:
            if answer == "fault":
                raise RuntimeError("runner gone")
            return None if answer == "none" else {"verdict": "independent"}

    with_runner(harness, Bad())
    harness.to_awaiting()
    assert reasons(harness) == {"independence_unknown"}
    assert "independence" not in {event["event"] for event in harness.journal.events("task-1")}


def test_one_good_run_does_not_vouch_for_the_other(harness: Harness) -> None:
    runner = Runner(harness)

    class Half:
        def about(self, request_digest: str, result_digest: str) -> IndependenceAnswer | None:
            return runner.about(request_digest, result_digest) if runner.asked == 0 else None

    with_runner(harness, Half())
    harness.to_awaiting()
    assert reasons(harness) == {"independence_unknown"}


def test_a_file_that_steers_tests_stays_a_reason_when_the_plan_names_it(harness: Harness) -> None:
    named = f"{SCOPE}/vitest.config.ts"
    task = factories.task(
        allowed_paths=(named,), sources=(), budget=factories.budget(max_attempts=2),
        capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
    )  # fmt: skip
    with_runner(harness, Runner(harness))
    lease = harness.to_authorized(task)
    harness.controller.propose(lease, diff(named), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    harness.controller.review("task-1", harness.evaluator)
    harness.controller.hand_off("task-1")
    assert reasons(harness) == {"harness_changed_by_plan"}


@pytest.mark.parametrize(
    ("path", "among"),
    [
        ("tests/knowledge_support.py", True), ("src/calc.test.ts", True), ("pkg/test_calc.py", True),
        ("pkg/calc_test.go", True), ("a/__snapshots__/x.snap", True), ("a/Fixtures/gold.sqlite", True),
        ("a/b.spec.tsx", True), ("src/calc.ts", False), ("src/latest/contest.py", False), ("src/attestation.py", False),
    ],
)  # fmt: skip
def test_a_change_among_the_tests_stays_a_reason(path: str, among: bool) -> None:
    receipt: ExecutionReceipt = factories.execution()
    good = statement(receipt.request_digest, receipt.result_digest, receipt.candidate)
    found = objections([(good, receipt)], [path], parse_timestamp(at(60)))
    assert [reason.code for reason in found] == (["tests_changed_by_candidate"] if among else [])


def test_a_task_that_moves_on_during_the_question_is_not_handed_over(harness: Harness) -> None:
    runner = Runner(harness)
    runner.then = lambda: harness.controller.cancel("task-1", HUMAN, "changed my mind")
    with_runner(harness, runner)
    with pytest.raises(GefiModelError):
        harness.to_awaiting()
    assert harness.controller.view("task-1").packet_digest is None


def test_a_new_candidate_during_the_question_does_not_get_the_old_ones_answer(harness: Harness) -> None:
    runner = with_runner(harness, Runner(harness))
    lease = harness.to_authorized()

    def reviewed(patch: bytes) -> None:
        harness.controller.propose(lease, patch, FIXTURE_AUTHOR)
        harness.controller.run_tests(lease, harness.executor)
        harness.controller.review("task-1", harness.evaluator)

    def another() -> None:
        runner.then = lambda: None
        harness.controller.revise(lease, "Found a simpler patch")
        reviewed(diff(new="bankers(x)"))

    reviewed(diff())
    runner.then = another
    with pytest.raises(GefiModelError, match="changed in the meantime"):
        harness.controller.hand_off("task-1")
    assert harness.controller.view("task-1").packet_digest is None
    assert harness.controller.hand_off("task-1").state is State.AWAITING_HUMAN


def test_a_crash_right_before_the_handoff_leaves_no_half_note(harness: Harness) -> None:
    with_runner(harness, Runner(harness))
    harness.crash_at = "before-commit:hand_off"
    with pytest.raises(Crash):
        harness.to_awaiting()
    harness.restart()
    assert "independence" not in {event["event"] for event in harness.journal.events("task-1")}
    assert harness.controller.hand_off("task-1").state is State.AWAITING_HUMAN
    assert reasons(harness) == set()


@pytest.mark.parametrize(
    "changes",
    [
        {"verdict": "undetermined"},
        {"reasons": ("something",)},
        {"inputs_digest": None},
        {"expires_at": T0},
        {"issued_at": at(9000)},
        {"verdict": "undetermined", "reasons": ("a", "a")},
    ],
)
def test_a_statement_that_contradicts_itself_is_no_statement(changes: dict[str, Any]) -> None:
    receipt = factories.execution()
    with pytest.raises((GefiModelError, ValidationError)):
        statement(receipt.request_digest, receipt.result_digest, receipt.candidate, **changes)


def test_another_patch_is_another_run() -> None:
    receipt: ExecutionReceipt = factories.execution()
    other = receipt.candidate.model_copy(update={"patch_digest": "0" * 64})
    found = statement(receipt.request_digest, receipt.result_digest, other)
    now = parse_timestamp(at(60))
    said = objection(found, receipt, now)
    assert said is not None
    assert said[0] == "independence_of_another_run"
    assert objection(statement(receipt.request_digest, receipt.result_digest, receipt.candidate), receipt, now) is None
    assert objections([], ["a/round.ts"], now) == ()


# A runner that is joined through a witness


class Telling(ScriptedExecutor):
    """A scripted runner that makes the statement in wire form, as session B's runner does."""

    def __init__(self, harness: Harness, **changes: Any) -> None:
        super().__init__(clock=harness.clock)
        self.changes = changes
        self.silent = False

    def statement(self, request: ToolRequest, result: ToolResult, issued_by: Principal) -> dict[str, Any] | None:
        candidate = CandidateBinding(
            task_digest=request.task_digest, plan_digest=request.plan_digest, repo=factories.candidate().repo,
            base_sha=request.base_sha, patch_digest=str(request.arguments["patch_digest"]),
            test_manifest_digest=str(request.arguments["test_manifest_digest"]),
        )  # fmt: skip
        found = statement(request.digest(), result.digest(), candidate, issued_by=issued_by).to_wire()
        return None if self.silent else found | self.changes


def witnessed(harness: Harness, runner: Telling) -> tuple[Witness, ExecutionReceipt]:
    witness = Witness(runner, RUNNER)
    with_runner(harness, witness)
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, witness)
    with harness.journal.transaction() as tx:
        digest = tx.sql.execute("SELECT execution_digest FROM tasks").fetchone()[0]
        return witness, harness.controller._load(tx, ExecutionReceipt, digest)


def test_a_witness_answers_for_the_run_it_made_and_for_no_other(harness: Harness) -> None:
    witness, run = witnessed(harness, Telling(harness))
    found = witness.about(run.request_digest, run.result_digest)
    assert (found is not None, objection(found, run, parse_timestamp(at(60)))) == (True, None)
    assert witness.integration is Integration.MOCK
    assert witness.about(run.request_digest, "0" * 64) is None
    assert witness.about("0" * 64, run.result_digest) is None
    assert Witness(Telling(harness), RUNNER).about(run.request_digest, run.result_digest) is None, "a new process"


def test_a_runner_that_says_nothing_or_nonsense_leaves_a_reason(harness: Harness) -> None:
    runner = Telling(harness)
    witness, run = witnessed(harness, runner)
    for changes in ({"verdict": "fine"}, {"extra": 1}, {"contract": "gefi.model.run-independence.v1"}):
        runner.changes = changes
        assert ask(witness, run) is None
    runner.changes, runner.silent = {}, True
    assert ask(witness, run) is None
    harness.controller.review("task-1", harness.evaluator)
    harness.controller.hand_off("task-1")
    assert reasons(harness) == {"independence_unknown"}

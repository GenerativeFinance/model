import json
from pathlib import Path
from typing import Any

import factories
import pytest
from factories import HUMAN, REVIEWER, SCOPE, WRITER
from harness import FIXTURE_AUTHOR, MANIFEST, PROTECTED, Harness, diff, make_task

from gefi_model.adapters.mocks import ScriptedEvaluator, TemplatePlanner
from gefi_model.cli import main
from gefi_model.contracts import FailureReason, Integration, ModelIdentity, Plan, Principal, Task
from gefi_model.controller import Provenance, State
from gefi_model.controller.export import export_packet
from gefi_model.errors import GefiModelError
from gefi_model.ports import RetrievedSource


def refused(call: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(GefiModelError) as error:
        call(*args, **kwargs)
    return error.value.code


def test_full_run_with_mocks_is_accepted_but_labelled_mock(harness: Harness, tmp_path: Path) -> None:
    view = harness.to_awaiting()
    packet, patch = harness.controller.packet("task-1")
    assert patch == diff()
    assert packet.integration is Integration.MOCK
    assert {b.code for b in packet.qualification_blockers} == {
        "identity_not_authenticated", "mock_component", "no_model", "isolation_not_enforced",
        "independence_unknown",
    }  # fmt: skip
    export_packet(packet, patch, tmp_path / "out")
    text = (tmp_path / "out" / "summary.md").read_text()
    assert "MOCK RUN" in text
    assert view.packet_digest is not None
    assert view.packet_digest in text
    assert refused(export_packet, packet, patch, tmp_path / "out") == "conflict"

    final = harness.decide(view)
    assert (final.state, final.integration) == (State.ACCEPTED, Integration.MOCK)
    events = harness.journal.events("task-1")
    assert [e["to"] for e in events if e["from"] != e["to"]] == [
        "received", "scoped", "planned", "authorized", "proposed", "tested", "reviewed", "awaiting_human", "accepted",
    ]  # fmt: skip
    attempts = [e["attempt"] for e in events]
    assert attempts == sorted(attempts)


def test_duplicate_calls_change_nothing(harness: Harness) -> None:
    task = make_task()
    harness.controller.submit(task)
    harness.controller.submit(task)
    harness.controller.scope("task-1")
    harness.controller.scope("task-1")
    lease = harness.to_authorized()
    for _ in range(2):
        harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    for _ in range(2):
        harness.controller.run_tests(lease, harness.executor)
    for _ in range(2):
        harness.controller.review("task-1", harness.evaluator)
    for _ in range(2):
        view = harness.controller.hand_off("task-1")
    for _ in range(2):
        harness.decide(view)
    assert list(harness.executor.runs.values()) == [1]
    assert harness.evaluator.runs == 1
    changes = [e for e in harness.journal.events() if e["from"] != e["to"]]
    assert len(changes) == 9
    assert refused(harness.controller.submit, make_task(attempts=1)) == "conflict"


def test_overlapping_tasks_cannot_both_write_but_disjoint_ones_can(harness: Harness) -> None:
    held = harness.to_authorized()
    for name, scope, code in [
        ("inside", f"{SCOPE}/deep", "lease_conflict"),
        ("around", "platform/packages/calc", "lease_conflict"),
        ("case", SCOPE.upper().replace("PLATFORM/PACKAGES", "platform/packages"), "lease_conflict"),
    ]:
        harness.to_planned(make_task(name, scope))
        harness.authorize(name)
        assert refused(harness.controller.acquire, name, REVIEWER) == code
    other = harness.to_authorized(make_task("disjoint", "platform/packages/db"))
    assert other.token > held.token
    harness.controller.release(held)
    assert harness.controller.acquire("inside", REVIEWER).token > other.token


def test_stale_writer_cannot_do_anything(harness: Harness) -> None:
    old = harness.to_authorized()
    harness.clock.advance(901)
    new = harness.controller.acquire("task-1", REVIEWER)
    c = harness.controller
    assert refused(c.propose, old, diff(), FIXTURE_AUTHOR) == "stale_lease"
    assert refused(c.renew, old) == "stale_lease"
    assert refused(c.release, old) == "stale_lease"
    assert refused(c.revise, old, "x") == "stale_lease"
    assert refused(c.run_tests, old, harness.executor) == "stale_lease"
    forged = type(new)(new.task_id, WRITER, new.token, new.expires_at)
    assert refused(c.propose, forged, diff(), FIXTURE_AUTHOR) == "stale_lease"
    assert c.view("task-1").attempt == 0


def test_result_that_returns_after_the_lease_lapsed_is_discarded(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)

    def slow(request: Any, blobs: Any) -> Any:
        harness.clock.advance(901)
        return type(harness.executor).execute(harness.executor, request, blobs)

    harness.executor.execute = slow  # type: ignore[method-assign]
    assert refused(harness.controller.run_tests, lease, harness.executor) == "late_result"
    view = harness.controller.recover()[0]
    assert (view.state, view.attempt) == (State.AUTHORIZED, 1)


def test_a_clock_that_steps_back_revives_nothing(harness: Harness) -> None:
    old = harness.to_authorized()
    harness.clock.advance(901)
    harness.controller.recover()
    harness.clock.advance(-901)
    assert refused(harness.controller.propose, old, diff(), FIXTURE_AUTHOR) == "stale_lease"


def test_cancel_during_tests_discards_the_result(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    original = harness.executor.execute

    def cancelled_midway(request: Any, blobs: Any) -> Any:
        harness.controller.cancel("task-1", HUMAN, "Not needed", harness.executor)
        return original(request, blobs)

    harness.executor.execute = cancelled_midway  # type: ignore[method-assign]
    assert refused(harness.controller.run_tests, lease, harness.executor) == "late_result"
    assert harness.controller.view("task-1").state is State.CANCELLED
    assert len(harness.executor.cancelled) == 1
    assert refused(harness.controller.acquire, "task-1", WRITER) == "conflict"


def test_failed_tests_use_up_attempts_and_then_fail_the_task(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.executor.outcome = "failed"
    for expected in (State.AUTHORIZED, State.FAILED):
        harness.controller.propose(lease, diff(new=f"attempt{expected}"), FIXTURE_AUTHOR)
        view = harness.controller.run_tests(lease, harness.executor)
        assert view.state is expected
    assert view.failure_code == "tests_failed"
    assert refused(harness.controller.propose, lease, diff(), FIXTURE_AUTHOR) == "stale_lease"


@pytest.mark.parametrize("outcome", ["skipped", "not_run"])
def test_a_required_test_without_a_result_is_not_a_pass(harness: Harness, outcome: str) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    original = harness.executor.execute

    def optimistic(request: Any, blobs: Any) -> Any:
        harness.executor.outcome = outcome
        result = original(request, blobs)
        return factories.rebuild(result, status="succeeded", failure=None)

    harness.executor.execute = optimistic  # type: ignore[method-assign]
    assert harness.controller.run_tests(lease, harness.executor).state is State.AUTHORIZED
    last = harness.journal.events("task-1")[-1]
    assert last["failure"]["code"] == "tests_not_run"


@pytest.mark.parametrize("fault", ["raise", "wrong-request", "claims-integrated", "no-report"])
def test_a_misbehaving_executor_never_advances_the_task(harness: Harness, fault: str) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    original = harness.executor.execute

    def bad(request: Any, blobs: Any) -> Any:
        result = original(request, blobs)
        if fault == "raise":
            raise RuntimeError("boom")
        if fault == "wrong-request":
            return factories.rebuild(result, request_digest="0" * 64)
        if fault == "claims-integrated":
            return factories.rebuild(result, integration=Integration.INTEGRATED)
        return factories.rebuild(result, output={})

    harness.executor.execute = bad  # type: ignore[method-assign]
    assert harness.controller.run_tests(lease, harness.executor).state is State.AUTHORIZED


def test_reviewer_rejection_sends_the_task_back(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    harness.evaluator.approve = False
    view = harness.controller.review("task-1", harness.evaluator)
    assert view.state is State.AUTHORIZED
    harness.evaluator.approve = True
    harness.controller.propose(lease, diff(new="better(x)"), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    harness.controller.review("task-1", harness.evaluator)
    harness.controller.hand_off("task-1")
    packet, _ = harness.controller.packet("task-1")
    assert [f.code for f in packet.failed_attempts] == ["review_rejected"]


def test_writer_cannot_review_or_decide(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    same = ScriptedEvaluator(WRITER.id.upper(), clock=harness.clock)
    assert refused(harness.controller.review, "task-1", same) == "self_review"
    assert same.runs == 0
    harness.controller.review("task-1", harness.evaluator)
    view = harness.controller.hand_off("task-1")
    for impostor in (WRITER, Principal(kind="human", id="stranger"), Principal(kind="service", id=HUMAN.id)):
        code = refused(
            harness.controller.decide, "task-1", impostor, packet_digest=view.packet_digest,
            base_sha=factories.BASE_SHA, accept=True, reason="x",
        )  # fmt: skip
        assert code == "unauthorized_transition"


def test_a_forged_review_does_not_count(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    original = harness.evaluator.replay

    def forged(candidate: Any, blobs: Any, execution: Any) -> Any:
        replay, review = original(candidate, blobs, execution)
        assert replay is not None
        # The replay ran on another patch, but the review claims it covers this one.
        other = factories.rebuild(replay, candidate=factories.candidate(patch_digest="0" * 64))
        return other, factories.rebuild(review, replay_receipt_digest=other.digest())

    harness.evaluator.replay = forged  # type: ignore[method-assign]
    assert harness.controller.review("task-1", harness.evaluator).state is State.AUTHORIZED


def test_decision_binds_packet_base_and_time(harness: Harness) -> None:
    view = harness.to_awaiting()

    def decide(**changes: Any) -> str:
        values = {"packet_digest": view.packet_digest, "base_sha": factories.BASE_SHA, "accept": True, "reason": "x"}
        return refused(harness.controller.decide, "task-1", HUMAN, **(values | changes))

    assert decide(packet_digest="0" * 64) == "identity_mismatch"
    assert decide(base_sha="b" * 40) == "identity_mismatch"
    harness.clock.advance(12 * 3600 + 1)
    assert decide() == "expired"
    assert harness.decide(view, accept=False).state is State.REJECTED


def test_revising_after_review_voids_tests_review_and_packet(harness: Harness) -> None:
    view = harness.to_awaiting()
    lease = harness.controller.acquire("task-1", WRITER)
    revised = harness.controller.revise(lease, "Found a simpler patch")
    assert (revised.state, revised.packet_digest) == (State.AUTHORIZED, None)
    with pytest.raises(GefiModelError):
        harness.decide(view)


def test_moved_base_or_changed_issue_supersedes_the_task(harness: Harness) -> None:
    harness.to_awaiting()
    assert harness.controller.observe("task-1", base_sha=factories.BASE_SHA).state is State.AWAITING_HUMAN
    view = harness.controller.observe("task-1", base_sha="b" * 40)
    assert (view.state, view.failure_code) == (State.SUPERSEDED, "base_changed")
    first, second = factories.evidence(), factories.evidence(title="Edited issue")
    harness.controller.submit(make_task("other"), first)
    assert harness.controller.observe("other", base_sha=factories.BASE_SHA, snapshot=first).state is State.RECEIVED
    view = harness.controller.observe("other", base_sha=factories.BASE_SHA, snapshot=second)
    assert view.failure_code == "source_changed"


def test_replanning_voids_the_authorization_and_the_lease(harness: Harness) -> None:
    lease = harness.to_authorized()
    planner = TemplatePlanner(MANIFEST.test_ids, harness.clock)
    assert harness.controller.plan("task-1", planner, MANIFEST).state is State.PLANNED
    assert refused(harness.controller.propose, lease, diff(), FIXTURE_AUTHOR) == "stale_lease"
    assert refused(harness.controller.acquire, "task-1", WRITER) == "conflict"


def test_expired_authorization_stops_writing_until_renewed(harness: Harness) -> None:
    harness.to_planned()
    harness.authorize(seconds=60)
    lease = harness.controller.acquire("task-1", WRITER)
    harness.clock.advance(61)
    assert refused(harness.controller.propose, lease, diff(), FIXTURE_AUTHOR) == "expired"
    harness.authorize()
    assert harness.controller.propose(lease, diff(), FIXTURE_AUTHOR).state is State.PROPOSED


def test_authorization_needs_an_operator_and_the_exact_plan(harness: Harness) -> None:
    view = harness.to_planned()
    c = harness.controller
    good = (view.plan_digest, view.manifest_digest)
    assert refused(c.authorize, "task-1", WRITER, *good) == "unauthorized_transition"
    assert refused(c.authorize, "task-1", Principal(kind="human", id="stranger"), *good) == "unauthorized_transition"
    assert refused(c.authorize, "task-1", HUMAN, "0" * 64, view.manifest_digest) == "identity_mismatch"
    assert refused(c.authorize, "task-1", HUMAN, view.plan_digest, "0" * 64) == "identity_mismatch"
    assert refused(c.acquire, "task-1", WRITER) == "conflict"


def test_only_the_model_that_the_operator_named_may_propose(harness: Harness) -> None:
    named = ModelIdentity(model_id="invented/coder", revision="r1", weights_digest=None, runtime="scripted")
    other = named.model_copy(update={"revision": "r2"})
    real = Provenance(integration=Integration.INTEGRATED, model=named, prompt_digest="d" * 64)
    lease = harness.to_authorized()
    assert refused(harness.controller.propose, lease, diff(), real) == "model_not_authorized"

    harness.to_planned(make_task("task-2", scope="platform/packages/money"))
    harness.authorize("task-2", model=named)
    lease = harness.controller.acquire("task-2", WRITER)
    patch = diff("platform/packages/money/round.ts")
    for integration in Integration.INTEGRATED, Integration.MOCK:
        wrong = Provenance(integration=integration, model=other, prompt_digest="d" * 64)
        assert refused(harness.controller.propose, lease, patch, wrong) == "model_not_authorized"
    assert harness.controller.propose(lease, patch, real).state is State.PROPOSED


def test_proposal_is_checked_before_it_is_stored(harness: Harness) -> None:
    lease = harness.to_authorized()
    c = harness.controller
    assert refused(c.propose, lease, diff("platform/apps/api/src/index.ts"), FIXTURE_AUTHOR) == "path_out_of_scope"
    assert refused(c.propose, lease, diff(PROTECTED), FIXTURE_AUTHOR) == "protected_test_modified"
    assert refused(c.propose, lease, b"", FIXTURE_AUTHOR) == "invalid_patch"
    assert c.view("task-1").attempt == 0


def test_an_abstaining_planner_leaves_the_task_scoped(harness: Harness) -> None:
    class Abstains(TemplatePlanner):
        def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan:
            plan = super().plan(task, sources, revision)
            failure = FailureReason(code="insufficient_evidence", message="No source found")
            return factories.rebuild(plan, status="abstained", failure=failure, steps=())

    harness.controller.submit(make_task())
    harness.controller.scope("task-1")
    planner = Abstains(MANIFEST.test_ids, harness.clock)
    assert harness.controller.plan("task-1", planner, MANIFEST).state is State.SCOPED
    assert harness.journal.events("task-1")[-1]["failure"]["code"] == "insufficient_evidence"


def test_command_line_reaches_an_authorized_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gefi-model.toml").write_text('operators = ["human-1"]\n')
    task = factories.rebuild(make_task(), created_at="2026-01-01T00:00:00Z", expires_at="2999-01-01T00:00:00Z")
    (tmp_path / "task.json").write_bytes(task.canonical())
    (tmp_path / "manifest.json").write_text(json.dumps(MANIFEST.to_wire()))

    def run(*argv: str) -> Any:
        code = main(["task", *argv])
        out, err = capsys.readouterr()
        return json.loads(out) if code == 0 else json.loads(err)["error"]["code"]

    assert run("submit", "task.json")["state"] == "received"
    assert run("scope", "task-1")["state"] == "scoped"
    plan = run("plan", "task-1", "--manifest", "manifest.json")
    digests = ("--plan-digest", plan["plan_digest"], "--manifest-digest", plan["manifest_digest"])
    assert run("authorize", "task-1", "--operator", "someone", *digests) == "unauthorized_transition"
    assert run("authorize", "task-1", "--operator", "human-1", *digests)["state"] == "authorized"
    assert run("export", "task-1", "--out", "packet") == "not_found"
    assert run("verify")["ok"] is True
    assert run("cancel", "task-1", "--operator", "human-1", "--reason", "done")["state"] == "cancelled"
    assert run("status")[0]["integration"] == "mock"

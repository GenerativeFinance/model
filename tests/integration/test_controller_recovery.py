"""Kill the controller at every boundary, restart it, and finish the task."""

import multiprocessing
from pathlib import Path

import pytest
from harness import FIXTURE_AUTHOR, Crash, Harness, compete_for_lease, diff, make_task

from gefi_model.controller.states import Event, State
from gefi_model.errors import PolicyError

HAPPY = [
    Event.SCOPE, Event.PLAN, Event.AUTHORIZE, Event.PROPOSE, Event.TESTS_PASSED, Event.REVIEW_APPROVED,
    Event.HAND_OFF, Event.ACCEPT,
]  # fmt: skip
POINTS = [f"before-commit:{event}" for event in HAPPY] + [
    f"{operation}:{moment}" for operation in ("tests", "review") for moment in ("started", "executed", "committed")
]


def test_interrupted_submit_leaves_no_task_or_partial_event(harness: Harness) -> None:
    task = make_task()
    harness.crash_at = "before-commit:submit"
    with pytest.raises(Crash):
        harness.controller.submit(task)
    harness.restart()
    assert not harness.controller.tasks()
    assert not harness.journal.events()
    assert harness.controller.submit(task).state is State.RECEIVED
    assert harness.controller.submit(task).state is State.RECEIVED
    assert len(harness.journal.events()) == 1


@pytest.mark.parametrize("point", POINTS)
def test_crash_at_any_point_never_repeats_a_command_and_can_finish(harness: Harness, point: str) -> None:
    harness.controller.submit(make_task())
    harness.crash_at = point
    with pytest.raises(Crash):
        harness.resume()
    harness.restart()
    harness.journal.verify()
    # Leases and running operations of the dead process lapse. Nothing may assume it is dead before that.
    harness.clock.advance(1000)
    harness.controller.recover()

    final = harness.resume()

    assert final.state is State.ACCEPTED
    assert set(harness.executor.runs.values()) == {1}, "a command ran twice under one key"
    assert harness.evaluator.runs <= final.attempt
    assert harness.journal.verify()["tasks"] == 1


def test_running_operation_is_not_retried_before_its_lease_lapses(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.crash_at = "tests:executed"
    with pytest.raises(Crash):
        harness.controller.run_tests(lease, harness.executor)
    harness.restart()
    with pytest.raises(PolicyError) as refused:
        harness.controller.run_tests(lease, harness.executor)
    assert refused.value.code == "operation_in_doubt"
    assert list(harness.executor.runs.values()) == [1]


def test_every_open_applies_expiry(harness: Harness) -> None:
    harness.to_authorized()
    harness.clock.advance(86_400)
    harness.restart()
    assert [v.state for v in harness.controller.recover()] == [State.TIMED_OUT]
    assert harness.controller.view("task-1").failure_code == "timed_out"
    assert harness.controller.recover() == ()


def test_only_one_of_many_processes_gets_the_lease(tmp_path: Path) -> None:
    path = tmp_path / "controller.sqlite3"
    owner = Harness(path)
    owner.to_planned()
    owner.authorize()
    owner.journal.close()
    context = multiprocessing.get_context("spawn")
    start, results = context.Event(), context.Queue()
    processes = [context.Process(target=compete_for_lease, args=(str(path), start, results)) for _ in range(6)]
    for process in processes:
        process.start()
    start.set()
    outcomes = sorted(results.get(timeout=20) for _ in processes)
    for process in processes:
        process.join(timeout=20)
    assert outcomes == ["lease_conflict"] * 5 + ["won"]

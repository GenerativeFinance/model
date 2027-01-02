"""Verify durable, supervised engineering dependencies in the real SQLite controller."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import factories
import pytest
from harness import MANIFEST, Crash, Harness, make_task

from gefi_model.adapters.github.intake import IntakeSnapshot, PullSnapshot, task_from_snapshot
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.canonical import sha256_hex
from gefi_model.contracts import Capability, Integration, Principal
from gefi_model.controller.states import State
from gefi_model.controller.workflow import WorkflowBudget, WorkItem
from gefi_model.errors import PolicyError

QUANT = "platform/services/quant-engine"


def ceiling(*items: WorkItem) -> WorkflowBudget:
    return WorkflowBudget(**{
        field: sum(getattr(item.task.budget, field) for item in items)
        for field in items[0].task.budget.to_wire()
    })  # fmt: skip


def test_dependency_waits_for_exact_operator_acceptance_across_restart(tmp_path: Path) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    first = WorkItem(make_task("first"))
    second = WorkItem(make_task("second", QUANT), after=("first",))
    budget = ceiling(first, second)
    graph = h.controller.submit_workflow((second, first), budget, factories.HUMAN)
    reordered = h.controller.submit_workflow((first, second), budget, factories.HUMAN)
    assert reordered == graph
    assert [member.specialist for member in graph.work] == ["typescript", "python-quant"]
    assert graph.work[1].waiting_on == ("first",)
    prior = h.journal.head()
    h.restart()
    assert h.journal.verify(prior)["tasks"] == 2
    with pytest.raises(PolicyError, match="no accepted packet"):
        h.controller.scope("second")
    h.controller.submit(second.task)
    with pytest.raises(PolicyError, match="no accepted packet"):
        h.controller.scope("second")

    h.controller.scope("first")
    h.controller.plan("first", TemplatePlanner(MANIFEST.test_ids, h.clock), MANIFEST)
    h.authorize("first")
    lease = h.controller.acquire("first", factories.WRITER)
    pending = h.to_awaiting(lease)
    assert h.controller.workflow(graph.digest).work[1].waiting_on == ("first",)
    with pytest.raises(PolicyError, match="no accepted packet"):
        h.controller.scope("second")
    assert h.decide(pending).state is State.ACCEPTED

    h.restart()
    offered = h.controller.workflow(graph.digest)
    assert offered.work[1].waiting_on == ()
    seen = h.controller.scope("second")
    assert seen.state is State.SCOPED
    assert seen.integration is Integration.MOCK
    assert h.controller.scope("second") == seen
    with h.journal.transaction() as tx:
        decision = tx.sql.execute("SELECT decision_digest FROM tasks WHERE task_id='first'").fetchone()[0]
    assert h.journal.events("second")[-1]["refs"] == [second.task.digest(), decision]
    assert h.journal.verify()["tasks"] == 2


def test_failed_prerequisites_propagate_without_spending_dependent_attempts(tmp_path: Path) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    tasks = (
        WorkItem(make_task("root")),
        WorkItem(make_task("middle", QUANT), after=("root",)),
        WorkItem(make_task("leaf", "platform/docs"), after=("middle",)),
    )
    graph = h.controller.submit_workflow(tasks, ceiling(*tasks), factories.HUMAN)
    h.controller.cancel("root", factories.HUMAN, "reproduction was withdrawn")
    h.restart()
    found = {member.task_id: member for member in h.controller.workflow(graph.digest).work}
    for member in (found["leaf"], found["middle"]):
        assert member.blocked is True
        assert member.state is State.RECEIVED
        assert member.attempt == 0
        with pytest.raises(PolicyError, match="no accepted packet"):
            h.controller.scope(member.task_id)


def test_atomic_registration_and_simultaneous_duplicate_submission(tmp_path: Path) -> None:
    file = tmp_path / "journal.sqlite3"
    h = Harness(file)
    tasks = (WorkItem(make_task("first")), WorkItem(make_task("second", QUANT), after=("first",)))
    budget = ceiling(*tasks)
    clean = h.journal.head()
    h.crash_at = "before-commit:workflow"
    with pytest.raises(Crash):
        h.controller.submit_workflow(tasks, budget, factories.HUMAN)
    h.restart()
    assert h.journal.head() == clean
    assert h.controller.tasks() == ()

    def submit(_: int) -> str:
        another = Harness(file)
        try:
            return another.controller.submit_workflow(tasks, budget, factories.HUMAN).digest
        finally:
            another.journal.close()

    with ThreadPoolExecutor(max_workers=2) as threads:
        first, second = threads.map(submit, (1, 2))
    assert first == second
    assert h.journal.verify(clean)["events"] == 2
    assert len(h.controller.workflow(first).work) == 2


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("self", "workflow_dependency_cycle"),
        ("cycle", "workflow_dependency_cycle"),
        ("missing", "workflow_dependencies"),
        ("duplicate", "conflict"),
        ("overlap", "workflow_path_overlap"),
        ("base", "identity_mismatch"),
        ("operator", "identity_mismatch"),
        ("budget", "budget_exceeded"),
        ("live-path", "workflow_active_work"),
        ("prior-intake", "conflict"),
    ],
)
def test_invalid_workflows_leave_no_partial_tasks(tmp_path: Path, case: str, code: str) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    a = make_task("a")
    b = make_task("b", QUANT)
    before_a: tuple[str, ...] = ()
    before_b = ("a",)
    if case == "self":
        before_a = ("a",)
    elif case == "cycle":
        before_a = ("b",)
    elif case == "missing":
        before_b = ("missing",)
    elif case == "duplicate":
        b = b.model_copy(update={"task_id": a.task_id})
    elif case == "overlap":
        b = b.model_copy(update={"allowed_paths": (a.allowed_paths[0].rsplit("/", 1)[0],)})
    elif case == "base":
        b = b.model_copy(update={"base_sha": "d" * 40})
    elif case == "operator":
        b = b.model_copy(update={"requested_by": Principal(kind="human", id="someone-else")})
    elif case == "live-path":
        h.controller.submit(make_task("competing"))
    elif case == "prior-intake":
        h.controller.submit(b)
    items = (WorkItem(a, before_a), WorkItem(b, before_b))
    budget = ceiling(*items)
    if case == "budget":
        budget = budget.model_copy(update={"max_attempts": budget.max_attempts - 1})
    saved = h.journal.head()
    with pytest.raises(PolicyError) as denied:
        h.controller.submit_workflow(items, budget, factories.HUMAN)
    assert denied.value.code == code
    assert h.journal.head() == saved


def test_active_issue_conflict_and_open_pull_hold_before_planning(tmp_path: Path) -> None:
    h = Harness(tmp_path / "journal.sqlite3")
    body = "Untrusted issue note. Read only the reviewed paths."
    snapshot = IntakeSnapshot(
        repo="GenerativeFinance/gefi", issue=12, state="open", title="Review a bug", body=body,
        body_digest=sha256_hex(body.encode()), comments_digest="e" * 64, comment_count=0, updated_at=factories.T0,
        base_branch="main", base_sha=factories.BASE_SHA,
    )  # fmt: skip
    first = task_from_snapshot(
        snapshot, operator=factories.HUMAN, paths=make_task().allowed_paths,
        capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
        budget=make_task().budget, acceptance=make_task().acceptance, risk="low", now=h.clock(),
    )  # fmt: skip
    h.controller.submit(first, snapshot)
    proposed = first.model_copy(update={"task_id": "unrelated-id", "allowed_paths": (QUANT,)})
    second = WorkItem(proposed, snapshot=snapshot)
    with pytest.raises(PolicyError, match="already covers this issue"):
        h.controller.submit_workflow((second,), ceiling(second), factories.HUMAN)
    linked = PullSnapshot(
        number=1, state="open", draft=True, merged=False, head_sha="d" * 40,
        base_ref="main", base_sha=factories.BASE_SHA, updated_at=factories.T0,
    )  # fmt: skip
    with pytest.raises(PolicyError, match="already has an open linked"):
        h.controller.submit_workflow(
            (WorkItem(proposed, snapshot=snapshot.model_copy(update={"pulls": (linked,)})),),
            ceiling(second),
            factories.HUMAN,
        )


def test_version_three_history_survives_upgrade_and_old_event_writes_fail(tmp_path: Path) -> None:
    path = tmp_path / "journal.sqlite3"
    h = Harness(path)
    h.controller.submit(make_task("old"))
    previous = h.journal.verify()
    h.journal.close()
    with closing(sqlite3.connect(path)) as old:
        old.execute("ALTER TABLE events DROP COLUMN workflow_digest")
        old.execute("PRAGMA user_version = 3")
        old.commit()
        h.open()
        assert h.journal.verify(previous["head"]) == previous
        with pytest.raises(sqlite3.OperationalError, match="5 columns"):
            old.execute("INSERT INTO events VALUES (NULL, 'old', '{}', 'synthetic')")
    h.controller.scope("old")
    assert h.journal.verify(previous["head"])["history"] == "complete"

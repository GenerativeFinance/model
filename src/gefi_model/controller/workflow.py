"""A bounded order for existing controller tasks on one exact repository revision."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, ValidationError

from gefi_model.adapters.github.intake import IntakeSnapshot
from gefi_model.contracts import Capability, GitHubLocator, Principal, ResourceBudget, Task
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model, RepoName
from gefi_model.controller.roles import select_writer
from gefi_model.controller.states import TERMINAL, State
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.paths import any_overlap

if TYPE_CHECKING:
    from gefi_model.controller.journal import Transaction

MAX_TASKS = 16


class WorkflowBudget(ResourceBudget):
    """Total reservations across the submitted tasks, including their retry caps."""

    max_attempts: Annotated[int, Field(ge=1, le=3 * MAX_TASKS)]


@dataclass(frozen=True)
class WorkItem:
    task: Task
    after: tuple[str, ...] = ()
    snapshot: IntakeSnapshot | None = None


class Member(Model):
    task_id: Identifier
    task_digest: Digest
    snapshot_digest: Digest | None
    after: Annotated[tuple[Identifier, ...], Field(max_length=MAX_TASKS - 1)]
    specialist: Identifier
    risk: Literal["low", "medium", "high"]
    path_scopes: Annotated[int, Field(ge=1, le=256)]
    acceptance_checks: Annotated[int, Field(ge=1, le=64)]


class Schedule(Model):
    """Local journal document. Each task's first event binds its exact digest."""

    format: Literal["gefi.model.engineering-schedule.v1"] = "gefi.model.engineering-schedule.v1"
    repo: RepoName
    base_sha: GitSha
    operator: Principal
    limit: WorkflowBudget
    reserved: WorkflowBudget
    members: Annotated[tuple[Member, ...], Field(min_length=1, max_length=MAX_TASKS)]


@dataclass(frozen=True)
class WorkStatus:
    task_id: str
    state: State
    attempt: int
    specialist: str
    risk: str
    path_scopes: int
    acceptance_checks: int
    waiting_on: tuple[str, ...]
    blocked: bool


@dataclass(frozen=True)
class WorkflowView:
    digest: str
    repo: str
    base_sha: str
    reserved: WorkflowBudget
    work: tuple[WorkStatus, ...]


def build(items: tuple[WorkItem, ...], budget: WorkflowBudget, operator: Principal) -> Schedule:
    if not 1 <= len(items) <= MAX_TASKS:
        raise PolicyError("workflow_size", "a workflow needs one to sixteen tasks")
    by_id = {item.task.task_id: item for item in items}
    if len(by_id) != len(items):
        raise PolicyError(ReasonCode.CONFLICT, "the workflow repeats a task")
    repo, base = items[0].task.repo.casefold(), items[0].task.base_sha
    total = dict.fromkeys(budget.to_wire(), 0)
    paths: list[str] = []
    members: dict[str, Member] = {}
    for key, item in sorted(by_id.items()):
        task, snapshot = item.task, item.snapshot
        if (task.repo.casefold(), task.base_sha, task.requested_by) != (repo, base, operator):
            raise PolicyError(
                ReasonCode.IDENTITY_MISMATCH, "workflow tasks must share their repository, pin and operator"
            )
        if len(set(item.after)) != len(item.after) or not set(item.after) <= by_id.keys():
            raise PolicyError("workflow_dependencies", "a prerequisite repeats or is outside the workflow")
        for field in total:
            total[field] += getattr(task.budget, field)
        if not {Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE} <= set(task.capabilities):
            raise PolicyError(
                "workflow_repair_required", "a workflow member must support the supervised repair lifecycle"
            )
        role = select_writer(task).name
        if any_overlap(task.allowed_paths, paths):
            raise PolicyError(
                "workflow_path_overlap", "working trees on the same base cannot reserve overlapping paths"
            )
        paths.extend(task.allowed_paths)
        if snapshot is not None:
            _check_snapshot(task, snapshot)
        members[key] = Member(
            task_id=key, task_digest=task.digest(), snapshot_digest=snapshot.digest() if snapshot else None,
            after=tuple(sorted(item.after)), specialist=role, risk=task.risk,
            path_scopes=len(task.allowed_paths), acceptance_checks=len(task.acceptance),
        )  # fmt: skip
    if over := sorted(field for field, cap in budget.to_wire().items() if total[field] > cap):
        raise PolicyError(
            ReasonCode.BUDGET_EXCEEDED, "workflow reservations exceed their limits", detail={"fields": over}
        )
    try:
        order = tuple(TopologicalSorter({key: member.after for key, member in members.items()}).static_order())
    except CycleError:
        raise PolicyError("workflow_dependency_cycle", "workflow prerequisites must be acyclic") from None
    return Schedule(
        repo=repo, base_sha=base, operator=operator, limit=budget, reserved=WorkflowBudget(**total),
        members=tuple(members[key] for key in order),
    )  # fmt: skip


def _check_snapshot(task: Task, snapshot: IntakeSnapshot) -> None:
    if (task.repo.casefold(), task.base_sha) != (snapshot.repo.casefold(), snapshot.base_sha) or not any(
        isinstance(source.locator, GitHubLocator)
        and source.locator.item == "issue"
        and (source.locator.repo.casefold(), source.locator.number, source.locator.updated_at)
        == (snapshot.repo.casefold(), snapshot.issue, snapshot.updated_at)
        and source.content_sha256 == snapshot.body_digest
        for source in task.sources
    ):
        raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the GitHub snapshot does not match the task source")
    if snapshot.state != "open" or any(pull.state == "open" for pull in snapshot.pulls):
        raise PolicyError(
            "workflow_issue_unavailable", "the issue is closed or already has an open linked pull request"
        )


def binding(tx: Transaction, task_id: str) -> str | None:
    first = tx.sql.execute(
        "SELECT workflow_digest FROM events WHERE task_id = ? ORDER BY sequence LIMIT 1", (task_id,)
    ).fetchone()
    if first is None:
        raise GefiModelError("journal_corrupt", "a task has no submission event")
    value: str | None = first[0]
    return value


def load(tx: Transaction, identity: str) -> Schedule:
    try:
        return Schedule.model_validate_json(tx.get(identity))
    except ValidationError:
        raise GefiModelError("journal_corrupt", "a workflow schedule is malformed") from None


def rows(tx: Transaction, identity: str, schedule: Schedule) -> dict[str, sqlite3.Row]:
    result: dict[str, sqlite3.Row] = {}
    for item in schedule.members:
        row = tx.sql.execute("SELECT * FROM tasks WHERE task_id = ?", (item.task_id,)).fetchone()
        if (
            row is None or row["task_digest"] != item.task_digest or row["snapshot_digest"] != item.snapshot_digest
            or binding(tx, item.task_id) != identity
            or item.task_id in result or not set(item.after) <= result.keys()
        ):  # fmt: skip
            raise GefiModelError("journal_corrupt", "the workflow contains a mismatched task or dependency")
        result[item.task_id] = row
    return result


def read(tx: Transaction, identity: str, schedule: Schedule) -> WorkflowView:
    current = rows(tx, identity, schedule)
    statuses: dict[str, WorkStatus] = {}
    for item in schedule.members:
        row = current[item.task_id]
        waiting = tuple(key for key in item.after if statuses[key].state is not State.ACCEPTED)
        blocked = any(statuses[key].blocked or statuses[key].state in TERMINAL for key in waiting)
        statuses[item.task_id] = WorkStatus(
            item.task_id, State(row["state"]), row["attempt"], item.specialist, item.risk,
            item.path_scopes, item.acceptance_checks, waiting, blocked,
        )  # fmt: skip
    return WorkflowView(identity, schedule.repo, schedule.base_sha, schedule.reserved, tuple(statuses.values()))

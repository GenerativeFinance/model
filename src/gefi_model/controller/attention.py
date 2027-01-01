"""What a person should look at: work that stopped, collides or waits. It reads only and changes nothing."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from gefi_model.contracts import Plan, Task
from gefi_model.controller.engine import Controller
from gefi_model.controller.publication import branch_of
from gefi_model.controller.states import ACTIVE, State
from gefi_model.controller.team import assigned, standing
from gefi_model.paths import any_overlap
from gefi_model.ports import Pull

Kind = Literal[
    "abandoned",  # An active task that nobody holds and nobody touched for a while.
    "lease_lost",  # The last thing that happened is that a lease ran out.
    "effect_in_doubt",  # Something was sent to the forge and its result is unknown.
    "overlapping_tasks",
    "overlapping_pull",
    "orphaned_branch",  # A branch of this workflow that belongs to no known task, or whose task ended without a draft.
    "orphaned_pull",  # Our pull request belongs to a task that has ended without acceptance.
    "attempts_used_up",
    "waits_for_person",
    "question_open",  # A question to a specialist needs an operator: nobody could answer it, or its answer is disputed.
    "escalated",  # A specialist raised a condition that only an operator can answer.
]
# States in which the next step belongs to a person, so waiting is not abandonment.
_PERSON = frozenset({State.PLANNED, State.AWAITING_HUMAN})


@dataclass(frozen=True)
class Attention:
    kind: Kind
    task_id: str
    detail: str


def attention(
    controller: Controller,
    pulls: Sequence[Pull] = (),
    idle_seconds: int = 3600,
    branches: Sequence[tuple[str, str]] = (),
) -> tuple[Attention, ...]:
    """`pulls` and `branches` are what the tasks' forge shows now, if it was asked."""
    c = controller
    found: list[Attention] = []
    with c._journal.transaction() as tx:
        c._sweep(tx)
        rows = tx.sql.execute(
            "SELECT t.*,"
            " (SELECT body FROM events e WHERE e.task_id = t.task_id ORDER BY sequence DESC LIMIT 1) AS last,"
            " EXISTS (SELECT 1 FROM leases l WHERE l.task_id = t.task_id) AS held FROM tasks t ORDER BY task_id"
        ).fetchall()
        # A task may end between the branch and the draft, and another journal may have made the branch.
        known = {branch_of(row["task_digest"]): row for row in rows}
        shown = {pull.branch for pull in pulls}
        for branch_name, _ in branches:
            owner = known.get(branch_name)
            if owner is None or (State(owner["state"]) not in ACTIVE and branch_name not in shown):
                found.append(Attention("orphaned_branch", owner["task_id"] if owner else "unknown", branch_name))
        active: list[tuple[str, str, tuple[str, ...]]] = []
        for row in rows:
            name, state = row["task_id"], State(row["state"])
            last = tx.sql.execute("SELECT json_extract(?, '$.event'), json_extract(?, '$.at')", (row["last"],) * 2)
            event, at = last.fetchone()
            if state is State.FAILED:
                found.append(Attention("attempts_used_up", name, str(row["failure_code"])))
            branch = branch_of(row["task_digest"])
            if state not in ACTIVE:
                if state is not State.ACCEPTED:
                    found += [Attention("orphaned_pull", name, str(p.number)) for p in pulls if p.branch == branch]
                continue
            if state in (State.TESTED, State.REVIEWED) and (team := assigned(tx, name)):
                asked = standing(tx, row, team).open_conditions
                found += [Attention("escalated", name, ", ".join(asked))] if asked else []
            if state in _PERSON:
                found.append(Attention("waits_for_person", name, str(state)))
            elif event == "lease_expired":
                found.append(Attention("lease_lost", name, str(state)))
            elif not row["held"] and tx.now - at >= idle_seconds:
                found.append(Attention("abandoned", name, f"{tx.now - at} seconds without an event"))
            for effect in tx.sql.execute(
                "SELECT kind FROM effects WHERE task_id = ? AND"
                " (status = 'in_doubt' OR (status IN ('started', 'dispatching') AND deadline <= ?)) ORDER BY kind",
                (name, tx.now),
            ):
                found.append(Attention("effect_in_doubt", name, effect["kind"]))
            for question in tx.sql.execute(
                "SELECT key FROM effects WHERE task_id = ? AND status IN ('needs_person', 'escalated') ORDER BY key",
                (name,),
            ):
                found.append(Attention("question_open", name, question["key"]))
            task = c._load(tx, Task, row["task_digest"])
            paths = task.allowed_paths
            if row["plan_digest"]:
                steps = c._load(tx, Plan, row["plan_digest"]).steps
                paths = next((s.paths for s in steps if "patch_propose" in s.capabilities), paths)
            for other, repo, taken in active:
                if repo == row["repo"] and any_overlap(paths, list(taken)):
                    found.append(Attention("overlapping_tasks", name, other))
            active.append((name, row["repo"], paths))
            found += [
                Attention("overlapping_pull", name, str(pull.number))
                for pull in pulls
                if pull.branch != branch and any_overlap(paths, list(pull.paths))
            ]
    return tuple(found)

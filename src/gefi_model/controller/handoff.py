"""How agents pass work to each other inside one task: research, planning, coding, testing, security and review.

A handoff names the exact task, plan and proposal, the giver and the receiver, and evidence from the journal of this
task. The receiver takes it once, and only what somebody took can be passed on. So the chain shows who had the work.

Two rules hold over the whole chain. Who coded never tests or reviews the same task, under any spelling of the name, and
the other way round. And a handoff permits nothing: a writer still needs the lease, and an opinion still needs a place
in the team.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from pydantic import ValidationError

from gefi_model.contracts import FailureReason, Principal, Task
from gefi_model.controller.documents import Handoff, Proposal, Stage
from gefi_model.controller.engine import Controller
from gefi_model.controller.journal import Transaction
from gefi_model.controller.states import ACTIVE, State
from gefi_model.controller.team import serving
from gefi_model.errors import PolicyError, ReasonCode
from gefi_model.paths import outside_scope

KIND = "handoff"
NEXT: dict[Stage, frozenset[Stage]] = {
    "research": frozenset({"planning"}),
    "planning": frozenset({"research", "coding"}),
    "coding": frozenset({"planning", "testing", "security", "review"}),
    "testing": frozenset({"coding", "security", "review"}),
    "security": frozenset({"coding", "testing", "review"}),
    "review": frozenset({"coding", "testing", "security"}),
}
"""Forward, or back to whoever has to change something."""
JUDGES = frozenset[Stage]({"testing", "security", "review"})


class HandoffDesk:
    def __init__(self, controller: Controller) -> None:
        self._c = controller

    def give(
        self,
        task_id: str,
        giver: Principal,
        receiver: Principal,
        *,
        stages: tuple[Stage, Stage],
        evidence: tuple[str, ...],
        previous: str | None = None,
        proposal_digest: str | None = None,
        paths: tuple[str, ...] = (),
        open_points: tuple[FailureReason, ...] = (),
    ) -> str:
        """Pass work on and return the digest of the handoff. Repeating it returns the first one."""
        c = self._c
        if stages[1] not in NEXT[stages[0]]:
            raise PolicyError(ReasonCode.CONFLICT, f"{stages[0]} does not lead to {stages[1]}")
        with c._journal.transaction() as tx:
            row = self._active(tx, task_id)
            if proposal_digest != row["proposal_digest"]:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the proposal changed since it was read")
            if stages[1] in JUDGES and proposal_digest is None:
                raise PolicyError(ReasonCode.CONFLICT, "there is no proposal to judge yet")
            chain = self._chain(tx, task_id)
            self._apart(chain, receiver, stages[1])
            self._apart(chain, giver, stages[0])
            self._fits(tx, row, receiver, stages[1])
            task = c._load(tx, Task, row["task_digest"])
            if bad := outside_scope(paths, task.allowed_paths):
                raise PolicyError(ReasonCode.PATH_OUT_OF_SCOPE, "a path is outside the task", detail={"paths": bad})
            if strangers := [item for item in evidence if not self._belongs(tx, row, item)]:
                raise PolicyError("evidence_unknown", "this is no document of the task", detail={"digests": strangers})
            try:
                document = Handoff(
                    task_id=task_id,
                    task_digest=row["task_digest"],
                    plan_digest=row["plan_digest"],
                    proposal_digest=proposal_digest,
                    previous=previous,
                    from_stage=stages[0],
                    to_stage=stages[1],
                    given_by=giver,
                    given_to=receiver,
                    paths=paths,
                    evidence=evidence,
                    open_points=open_points,
                    given_at=c._stamp(tx.now),
                )
            except ValidationError as error:
                raise PolicyError(ReasonCode.INVALID_FIELD, error.errors(include_input=False)[0]["msg"]) from None
            for digest, old, _ in chain:
                if old.model_copy(update={"given_at": document.given_at}) == document:
                    return digest
            self._holds(chain, giver, stages[0], previous)
            identity = tx.put(document.canonical())
            tx.sql.execute(
                "INSERT OR IGNORE INTO permits (digest, task_id, kind) VALUES (?, ?, ?)", (identity, task_id, KIND)
            )
            c._note(tx, row, "work_handed_over", giver, [identity])
            return identity

    def take(self, handoff_digest: str, receiver: Principal) -> Handoff:
        """The receiver takes the work, as long as it is still about the current plan and proposal."""
        c = self._c
        with c._journal.transaction() as tx:
            held = tx.sql.execute(
                "SELECT task_id, calls, withdrawn FROM permits WHERE digest = ? AND kind = ?", (handoff_digest, KIND)
            ).fetchone()
            if held is None:
                raise PolicyError(ReasonCode.NOT_FOUND, "no such handoff")
            document = c._load(tx, Handoff, handoff_digest)
            row = self._active(tx, held["task_id"])
            if receiver != document.given_to:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the work was handed to somebody else")
            if held["withdrawn"]:
                raise PolicyError("handoff_withdrawn", "the work was not passed on after all")
            if (document.plan_digest, document.proposal_digest) != (row["plan_digest"], row["proposal_digest"]):
                raise PolicyError("handoff_outdated", "the plan or the proposal changed since the work was passed on")
            if not held["calls"]:
                tx.sql.execute("UPDATE permits SET calls = 1 WHERE digest = ?", (handoff_digest,))
                c._note(tx, row, "work_taken", receiver, [handoff_digest])
            return document

    def withdraw(self, handoff_digest: str, operator: Principal) -> None:
        """An operator ends a handoff that nobody takes, for example because the receiver is gone."""
        c = self._c
        c._require_operator(operator)
        with c._journal.transaction() as tx:
            done = tx.sql.execute(
                "UPDATE permits SET withdrawn = 1 WHERE digest = ? AND kind = ? AND calls = 0 AND withdrawn = 0",
                (handoff_digest, KIND),
            )
            if done.rowcount != 1:
                raise PolicyError(ReasonCode.CONFLICT, "no such handoff waits for somebody")
            task_id = c._load(tx, Handoff, handoff_digest).task_id
            c._note(tx, c._row(tx, task_id), "handoff_withdrawn", operator, [handoff_digest])

    def chain(self, task_id: str) -> tuple[tuple[str, Handoff, bool], ...]:
        """Every handoff that stands, in order: its digest, the document and whether it was taken."""
        with self._c._journal.transaction() as tx:
            self._c._row(tx, task_id)
            return tuple(self._chain(tx, task_id))

    # Internals ---------------------------------------------------------------------------------------------------

    def _active(self, tx: Transaction, task_id: str) -> sqlite3.Row:
        row = self._c._begin(tx, task_id)
        if State(row["state"]) not in ACTIVE:
            raise PolicyError(ReasonCode.CONFLICT, f"a task that is {row['state']} has no work to pass on")
        return row

    def _chain(self, tx: Transaction, task_id: str) -> list[tuple[str, Handoff, bool]]:
        rows = tx.sql.execute(
            "SELECT digest, calls FROM permits WHERE task_id = ? AND kind = ? AND withdrawn = 0 ORDER BY rowid",
            (task_id, KIND),
        )
        return [(r["digest"], self._c._load(tx, Handoff, r["digest"]), bool(r["calls"])) for r in rows.fetchall()]

    @staticmethod
    def _holds(chain: list[tuple[str, Handoff, bool]], giver: Principal, stage: Stage, previous: str | None) -> None:
        if previous is None:
            if chain:
                raise PolicyError(ReasonCode.CONFLICT, "only the first handoff of a task has none before it")
            return
        got = next((document for digest, document, taken in chain if digest == previous and taken), None)
        if got is None or (got.given_to, got.to_stage) != (giver, stage):
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the giver did not take over this work")

    @staticmethod
    def _apart(chain: list[tuple[str, Handoff, bool]], who: Principal, stage: Stage) -> None:
        """Nobody codes and judges in one task, whichever came first."""

        def names(stages: Iterable[Stage]) -> set[str]:
            wanted = frozenset(stages)
            out = {d.given_by.id.casefold() for _, d, _ in chain if d.from_stage in wanted}
            return out | {d.given_to.id.casefold() for _, d, _ in chain if d.to_stage in wanted}

        other: Iterable[Stage] = JUDGES if stage == "coding" else ("coding",) if stage in JUDGES else ()
        if who.id.casefold() in names(other):
            raise PolicyError(ReasonCode.SELF_REVIEW, "one agent does not code and judge in the same task")

    def _fits(self, tx: Transaction, row: sqlite3.Row, who: Principal, stage: Stage) -> None:
        """The author of the proposal judges nothing, and a team that an operator assigned keeps its parts."""
        if stage in JUDGES and row["proposal_digest"]:
            self._c._require_independent(who, self._c._load(tx, Proposal, row["proposal_digest"]).proposer)
        team = serving(tx, row, self._c._specialists)
        if team is None or stage not in JUDGES | {"coding"}:
            return
        members = [m.principal for m in ((team.writer,) if stage == "coding" else team.reviewers)]
        if who not in members:
            raise PolicyError("not_in_the_team", f"the team has somebody else for {stage}")

    @staticmethod
    def _belongs(tx: Transaction, row: sqlite3.Row, identity: str) -> bool:
        """Whether the journal has this document and some event of this very task named it."""
        if tx.sql.execute("SELECT 1 FROM documents WHERE digest = ?", (identity,)).fetchone() is None:
            return False
        if identity in (row["task_digest"], row["plan_digest"], row["proposal_digest"], row["snapshot_digest"]):
            return True
        return (
            tx.sql.execute(
                "SELECT 1 FROM events, json_each(events.body, '$.refs') AS ref WHERE task_id = ? AND ref.value = ?",
                (row["task_id"], identity),
            ).fetchone()
            is not None
        )

"""The local event ledger: one hash-chained line per fact, and the open runs it implies.

A run is started, may leave checkpoints, and ends once. Caps are checked in the transaction that starts the run, so two
starters cannot both take the last of a budget. A closed run accepts nothing more, which fences off a worker that was
declared lost and then comes back.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from gefi_model.contracts.common import Integration, parse_timestamp
from gefi_model.ops.common import CHAIN, ChainStore, Refused, stamp
from gefi_model.ops.contracts import (
    AttemptFinished,
    AttemptStarted,
    Body,
    Checkpoint,
    Correlation,
    Halted,
    OpsEvent,
    OpsLimits,
    Outcome,
    Restored,
    RetentionApplied,
    Reviewed,
    TaskClosed,
    Usage,
)
from gefi_model.policy.common import MODEL_REPO, PRODUCT_REPO, has_secret

SCOPE = (MODEL_REPO, PRODUCT_REPO)
DAY = 86_400
_TABLES = """
CREATE TABLE runs (run_id TEXT PRIMARY KEY, repo TEXT NOT NULL, task_id TEXT NOT NULL, role TEXT NOT NULL,
  attempt INTEGER NOT NULL, mock INTEGER NOT NULL, heartbeat INTEGER NOT NULL, ended INTEGER, outcome TEXT,
  machine_ms INTEGER NOT NULL, hosted_microusd INTEGER, UNIQUE (task_id, role, attempt));
CREATE UNIQUE INDEX one_open_run ON runs (task_id, role) WHERE ended IS NULL;
CREATE TABLE tasks (task_id TEXT PRIMARY KEY, repo TEXT NOT NULL, decision TEXT);
"""


@dataclass
class Run:
    """What the events say about one run."""

    correlation: Correlation
    started: AttemptStarted
    mock: bool
    finished: AttemptFinished | None = None
    ended: int | None = None
    checkpoint: Checkpoint | None = None
    reviews: list[Reviewed] = field(default_factory=list)


# The caps and the number of attempts are read from these columns, so all of them have to follow from the events.
_VERIFIED = "run_id, repo, task_id, role, attempt, mock, outcome, machine_ms, hosted_microusd, ended"


def _row(run: Run) -> tuple[Any, ...]:
    """What `start` and `_finish` wrote about this run."""
    machine, hosted = run.started.reserved_machine_ms, run.started.reserved_hosted_microusd
    outcome = None
    if run.finished is not None:
        used, outcome = run.finished.usage, run.finished.outcome
        machine = machine if used.machine_ms is None else used.machine_ms
        hosted = _hosted(hosted, used.hosted_microusd, outcome)  # type: ignore[assignment]
    about = run.correlation
    return about.repo, about.task_id, run.started.role, about.attempt, run.mock, outcome, machine, hosted, run.ended


def _hosted(reserved: int, used: int | None, outcome: Outcome) -> int | None:
    """A run that never reported counts with all that it reserved. If a reported run reserved some and names no cost,
    the cost is unknown, and that stops further hosted runs."""
    if used is not None:
        return used
    return reserved if reserved == 0 or outcome in ("lost", "cancelled") else None


def _seconds(at: str) -> int:
    return int(parse_timestamp(at).timestamp())


class EventLedger(ChainStore):
    schema = CHAIN + _TABLES

    # Writing

    def _append(
        self, conn: sqlite3.Connection, now: int, body: Body, correlation: Correlation | None, integration: Integration
    ) -> None:
        seq, previous = self.last(conn)
        try:
            event = OpsEvent(
                seq=seq + 1,
                previous=previous,
                at=stamp(now),
                correlation=correlation,
                integration=integration,
                body=body,
            )
        except ValidationError:
            raise Refused("event_invalid") from None
        if has_secret(event.canonical()):
            raise Refused("secret_in_record")
        self.add(conn, event.to_wire())

    def _now(self, conn: sqlite3.Connection) -> int:
        """Never earlier than the newest event: a clock that steps back must not revive a limit or a worker."""
        row = conn.execute("SELECT json_extract(body, '$.at') FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
        return max(int(self.clock()), _seconds(row[0]) if row else 0)

    def _of(self, conn: sqlite3.Connection, run_id: str, *, still_open: bool) -> tuple[Correlation, Integration]:
        row = conn.execute(
            "SELECT repo, task_id, attempt, mock, ended FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise Refused("attempt_unknown")
        if still_open and row[4] is not None:
            raise Refused("attempt_closed")
        correlation = Correlation(repo=row[0], task_id=row[1], run_id=run_id, attempt=row[2])
        return correlation, Integration.MOCK if row[3] else Integration.INTEGRATED

    def start(
        self,
        *,
        repo: str,
        task_id: str,
        run_id: str,
        started: AttemptStarted,
        limits: OpsLimits,
        integration: Integration = Integration.MOCK,
        not_before: int = 0,
        timeout: float = 10,
    ) -> int:
        """Open a run inside the limits and return its attempt number.

        A refusal leaves no event, so this file alone forgets how late it was. Pass `Ledger.observe()` as `not_before`.
        """
        if repo not in SCOPE:
            raise Refused("repository_denied")
        with self._write(timeout=timeout) as conn:
            now = max(self._now(conn), not_before)
            if stamp(now) >= limits.expires_at or stamp(now) < limits.issued_at:
                raise Refused("limits_expired")
            task = conn.execute("SELECT repo, decision FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if task and task[0] != repo:
                raise Refused("event_invalid")
            if task and task[1]:
                raise Refused("task_closed")
            conn.execute("INSERT OR IGNORE INTO tasks VALUES (?, ?, NULL)", (task_id, repo))
            attempt, open_now = conn.execute(
                "SELECT count(*) + 1, count(*) - count(ended) FROM runs WHERE task_id = ? AND role = ?",
                (task_id, started.role),
            ).fetchone()
            if open_now:
                raise Refused("task_not_ready")
            if attempt > limits.max_attempts:
                raise Refused("attempt_limit_reached")
            self._within_caps(conn, now, started, limits)
            if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone():
                raise Refused("event_invalid")
            conn.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
                (
                    run_id,
                    repo,
                    task_id,
                    started.role,
                    attempt,
                    integration is Integration.MOCK,
                    now,
                    started.reserved_machine_ms,
                    started.reserved_hosted_microusd,
                ),
            )
            try:
                correlation = Correlation.model_validate(
                    {"repo": repo, "task_id": task_id, "run_id": run_id, "attempt": attempt}
                )
            except ValidationError:
                raise Refused("event_invalid") from None
            self._append(conn, now, started, correlation, integration)
        return int(attempt)

    @staticmethod
    def _within_caps(conn: sqlite3.Connection, now: int, started: AttemptStarted, limits: OpsLimits) -> None:
        """Open runs count with what they reserved, ended ones with what they used."""
        machine, hosted, unknown = conn.execute(
            "SELECT coalesce(sum(machine_ms), 0), coalesce(sum(hosted_microusd), 0),"
            " count(*) - count(hosted_microusd) FROM runs WHERE ended IS NULL OR ended > ?",
            (now - DAY,),
        ).fetchone()
        if started.reserved_hosted_microusd or started.hosted_approval is not None:
            if started.hosted_approval is None or started.hosted_approval != limits.hosted_approval:
                raise Refused("hosted_use_not_approved")
            if unknown:
                raise Refused("cost_unknown")
            if hosted + started.reserved_hosted_microusd > limits.hosted_microusd_per_day:
                raise Refused("cost_cap_reached")
        if machine + started.reserved_machine_ms > limits.machine_ms_per_day:
            raise Refused("machine_cap_reached")

    def heartbeat(self, run_id: str) -> None:
        """A worker that gets `attempt_closed` here must stop."""
        with self.write() as conn:
            self._of(conn, run_id, still_open=True)
            conn.execute("UPDATE runs SET heartbeat = ? WHERE run_id = ?", (self._now(conn), run_id))

    def checkpoint(self, run_id: str, stage: str, state_digest: str) -> None:
        try:
            body = Checkpoint(stage=stage, state_digest=state_digest)
        except ValidationError:
            raise Refused("event_invalid") from None
        with self.write() as conn:
            now = self._now(conn)
            self._append(conn, now, body, *self._of(conn, run_id, still_open=True))
            conn.execute("UPDATE runs SET heartbeat = ? WHERE run_id = ?", (now, run_id))

    def finish(self, run_id: str, outcome: Outcome, usage: Usage) -> None:
        with self.write() as conn:
            self._finish(conn, self._now(conn), run_id, outcome, usage)

    def _finish(self, conn: sqlite3.Connection, now: int, run_id: str, outcome: Outcome, usage: Usage) -> None:
        try:
            body = AttemptFinished(outcome=outcome, usage=usage)
        except ValidationError:
            raise Refused("event_invalid") from None
        self._append(conn, now, body, *self._of(conn, run_id, still_open=True))
        reserved = conn.execute("SELECT hosted_microusd FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
        hosted = _hosted(reserved, usage.hosted_microusd, outcome)
        conn.execute(
            "UPDATE runs SET ended = ?, outcome = ?, machine_ms = coalesce(?, machine_ms), hosted_microusd = ?"
            " WHERE run_id = ?",
            (now, outcome, usage.machine_ms, hosted, run_id),
        )

    def review(self, run_id: str, body: Reviewed) -> None:
        with self.write() as conn:
            correlation, integration = self._of(conn, run_id, still_open=False)
            if self._decision(conn, correlation.task_id):
                raise Refused("task_closed")
            self._append(conn, self._now(conn), body, correlation, integration)

    @staticmethod
    def _decision(conn: sqlite3.Connection, task_id: str) -> str | None:
        row = conn.execute("SELECT decision FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise Refused("attempt_unknown")
        return None if row[0] is None else str(row[0])

    def close_task(self, task_id: str, body: TaskClosed) -> None:
        """Once per task, so an accepted task counts once however many tries it took."""
        with self.write() as conn:
            if self._decision(conn, task_id):
                raise Refused("task_closed")
            runs = conn.execute(
                "SELECT run_id, outcome FROM runs WHERE task_id = ? ORDER BY rowid", (task_id,)
            ).fetchall()
            good = [run_id for run_id, outcome in runs if outcome == "succeeded"]
            if any(outcome is None for _, outcome in runs) or (body.decision == "accepted" and not good):
                raise Refused("task_not_ready")
            correlation, integration = self._of(conn, (good or [run_id for run_id, _ in runs])[-1], still_open=False)
            self._append(conn, self._now(conn), body, correlation, integration)
            conn.execute("UPDATE tasks SET decision = ? WHERE task_id = ?", (body.decision, task_id))

    def close_stale(self, limits: OpsLimits) -> list[str]:
        """End every run whose worker has been silent too long. The caller then stops those workers."""
        with self.write() as conn:
            now = self._now(conn)
            rows = conn.execute(
                "SELECT run_id FROM runs WHERE ended IS NULL AND heartbeat <= ? ORDER BY rowid",
                (now - limits.stale_after_seconds,),
            ).fetchall()
            for (run_id,) in rows:
                self._finish(conn, now, run_id, "lost", Usage())
        return [run_id for (run_id,) in rows]

    def halt(self, cause: Any, outcome: Outcome = "cancelled") -> list[str]:
        """End every open run and record why. New runs are stopped by the authority ledger, not here."""
        with self.write() as conn:
            now = self._now(conn)
            rows = conn.execute("SELECT run_id FROM runs WHERE ended IS NULL ORDER BY rowid").fetchall()
            for (run_id,) in rows:
                self._finish(conn, now, run_id, outcome, Usage())
            self._append(conn, now, Halted(cause=cause, runs_closed=len(rows)), None, Integration.INTEGRATED)
        return [run_id for (run_id,) in rows]

    def note_restore(self, body: Restored) -> None:
        with self.write() as conn:
            self._append(conn, self._now(conn), body, None, Integration.INTEGRATED)

    def apply_retention(self, limits: OpsLimits) -> int:
        """Remove the oldest events, up to the first that is recent or belongs to a task that is still open.

        The chain stays checkable: the last removed digest becomes its anchor, and an event records the removal.
        """
        with self.write() as conn:
            now = self._now(conn)
            row = conn.execute(
                "SELECT seq FROM chain LEFT JOIN tasks ON task_id = json_extract(body, '$.correlation.task_id')"
                " WHERE json_extract(body, '$.at') > ? OR (task_id IS NOT NULL AND decision IS NULL)"
                " ORDER BY seq LIMIT 1",
                (stamp(now - limits.retention_days * DAY),),
            ).fetchone()
            keep_from = row[0] if row else self.last(conn)[0] + 1
            cut = conn.execute("SELECT seq, digest FROM chain WHERE seq = ?", (keep_from - 1,)).fetchone()
            if cut is None:
                return 0
            self._append(
                conn, now, RetentionApplied(removed_through=cut[0], removed_head=cut[1]), None, Integration.INTEGRATED
            )
            conn.execute("UPDATE anchor SET seq = ?, digest = ?", cut)
            removed = conn.execute("DELETE FROM chain WHERE seq <= ?", (cut[0],)).rowcount
        return int(removed)

    # Reading

    def events(self, expected_head: str | None = None) -> list[OpsEvent]:
        with self.connect() as conn:
            conn.execute("BEGIN")
            return [self._event(raw) for raw, _ in self.walk(conn, expected_head)]

    def _event(self, raw: bytes) -> OpsEvent:
        try:
            return OpsEvent.model_validate_json(raw)
        except ValueError:  # Somebody wrote an entry, with the right digests, that this code never writes.
            raise Refused("chain_broken", file=self.path.name) from None

    def open_runs(self) -> list[str]:
        with self.connect() as conn:
            return [row[0] for row in conn.execute("SELECT run_id FROM runs WHERE ended IS NULL ORDER BY rowid")]

    def stale_runs(self, limits: OpsLimits) -> list[str]:
        with self.connect() as conn:
            silent = self._now(conn) - limits.stale_after_seconds
            rows = conn.execute("SELECT run_id FROM runs WHERE ended IS NULL AND heartbeat <= ?", (silent,))
            return [row[0] for row in rows]

    def resume_point(self, task_id: str, role: str, binding: str, trust_entries: int) -> Checkpoint | None:
        """The last checkpoint of the latest run, if work may continue from it.

        It counts only for the same inputs, after an interruption, and while nothing was withdrawn since. Otherwise a
        checkpoint could carry withdrawn knowledge past its withdrawal.
        """
        runs = [
            run
            for run in history(self.events()).values()
            if run.correlation.task_id == task_id and run.started.role == role
        ]
        if not runs:
            return None
        last = runs[-1]
        usable = (
            last.finished is not None
            and last.finished.outcome in ("lost", "cancelled", "timed_out")
            and last.started.binding == binding
            and last.started.trust_entries == trust_entries
        )
        return last.checkpoint if usable else None

    def verify(self, expected_head: str | None = None) -> None:
        """Check the chain, and that the tables say what the events say.

        It reads everything at one moment and keeps no event. A run is compared when it ends, and only its id stays.
        """
        with self.connect() as conn:
            conn.execute("BEGIN")
            if not self._agrees(conn, expected_head):
                raise Refused("chain_broken", file=self.path.name)

    def _agrees(self, conn: sqlite3.Connection, expected_head: str | None) -> bool:
        going: dict[str, Run] = {}
        ended: set[str] = set()
        closed: dict[str, str] = {}
        cuts: set[tuple[int, str]] = set()
        sound = True

        def compare(run_id: str, run: Run) -> bool:
            stored = conn.execute(f"SELECT {_VERIFIED} FROM runs WHERE run_id = ?", (run_id,)).fetchone()  # noqa: S608
            return stored is not None and tuple(stored[1:]) == _row(run)

        for raw, _ in self.walk(conn, expected_head):
            event = self._event(raw)
            body = event.body
            if isinstance(body, RetentionApplied):
                cuts.add((body.removed_through, body.removed_head))
            if event.correlation is None:
                continue
            run_id = event.correlation.run_id
            if isinstance(body, TaskClosed):
                closed[event.correlation.task_id] = body.decision
            elif isinstance(body, (AttemptStarted, AttemptFinished)) and run_id in ended:
                sound = False  # Nothing begins or ends twice.
            elif isinstance(body, AttemptStarted):
                sound &= run_id not in going
                going[run_id] = Run(event.correlation, body, event.integration is Integration.MOCK)
            elif isinstance(body, AttemptFinished) and run_id in going:
                run = going.pop(run_id)
                run.finished, run.ended = body, _seconds(event.at)
                sound &= compare(run_id, run)
                ended.add(run_id)
        sound &= all(compare(run_id, run) for run_id, run in going.items())
        anchor = tuple(conn.execute("SELECT seq, digest FROM anchor").fetchone())
        # Retention notes what it removed, in an event that stays. A beginning that is missing without one was cut off.
        cut = anchor[0] > 0
        sound &= not cut or anchor in cuts
        rows = conn.execute(
            "SELECT run_id, runs.repo = tasks.repo, ended IS NOT NULL AND decision IS NOT NULL"
            " FROM runs LEFT JOIN tasks USING (task_id)"
        )
        for run_id, same_repo, over in rows:
            # Only events of a closed task are ever removed, so only its runs may have none.
            sound &= same_repo == 1 and (run_id in ended or run_id in going or (cut and over == 1))
        for task_id, decision in conn.execute("SELECT task_id, decision FROM tasks"):
            known = closed.pop(task_id, None)
            sound &= decision == known if known is not None else decision is None or cut
        return bool(sound) and not closed


def history(events: list[OpsEvent]) -> dict[str, Run]:
    runs: dict[str, Run] = {}
    for event in events:
        if event.correlation is None:
            continue
        body, run_id = event.body, event.correlation.run_id
        if isinstance(body, AttemptStarted):
            runs[run_id] = Run(event.correlation, body, event.integration is Integration.MOCK)
        elif (run := runs.get(run_id)) is None:
            continue  # Its beginning was removed by retention.
        elif isinstance(body, AttemptFinished):
            run.finished, run.ended = body, _seconds(event.at)
        elif isinstance(body, Checkpoint):
            run.checkpoint = body
        elif isinstance(body, Reviewed):
            run.reviews.append(body)
    return runs

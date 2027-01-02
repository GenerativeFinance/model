"""Durable record of runs, kept outside every guest. A run that has no receipt after a restart is an orphan.

Each opened and closed run adds a link to a hash chain, and every receipt is compared with its link when it is read. An
edited or removed run is therefore noticed. The chain cannot show that its newest links were cut off, or that somebody
wrote all of it anew: for that, note `head()` in another place and pass it to `verify`.
"""

from __future__ import annotations

import fcntl
import os
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.errors import ContractError
from gefi_model.policy import private
from gefi_model.policy.common import Denied
from gefi_model.runner.owner import Owner, State

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, request_digest TEXT NOT NULL UNIQUE,
  task_id TEXT NOT NULL, fencing_token INTEGER NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0,
  receipt_digest TEXT, receipt BLOB)
"""
_EARLY = "CREATE TABLE IF NOT EXISTS cancelled_early (request_id TEXT PRIMARY KEY)"
_FENCES = "CREATE INDEX IF NOT EXISTS runs_task_fence ON runs (task_id, fencing_token)"
_CHAIN = (
    "CREATE TABLE chain (seq INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, run_id TEXT NOT NULL,"
    " body BLOB NOT NULL)",
    "CREATE INDEX chain_run ON chain (run_id)",
)
LINK = "gefi.model.run-journal-link.v1"


@dataclass(frozen=True)
class RunKey:
    """What the caller asked for. `request_digest` identifies one attempt; asking again returns its first receipt."""

    request_id: str
    request_digest: str
    task_id: str
    fencing_token: int


class Journal:
    def __init__(self, folder: Path, *, adopt: bool = False) -> None:
        """`adopt` takes over runs that no chain names, and open runs whose owner nobody can tell.

        That is an operator's decision about a journal of an earlier version. Otherwise such runs are refused, because
        a journal whose chain was removed looks the same, and because somebody may still be running them.
        """
        self._adopt = adopt
        private.folder(folder)
        self._path = folder / "runs.sqlite3"
        # Held until close. Two supervisors would treat each other's live runs as orphans.
        self._lock = os.open(folder / "runs.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self._lock)
            raise Denied("supervisor_busy") from None
        try:
            self._open()
        except BaseException:
            self.close()  # Otherwise the next attempt in this process would find its own lock.
            raise

    def close(self) -> None:
        if self._lock >= 0:
            os.close(self._lock)
            self._lock = -1

    def _open(self) -> None:
        private.database(self._path)
        with self._transaction() as conn:
            conn.execute(_SCHEMA)
            conn.execute(_EARLY)
            conn.execute(_FENCES)
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'chain'").fetchone() is None:
                for statement in _CHAIN:
                    conn.execute(statement)
                # A journal from before the chain. Its receipts are taken over as they are now: "adopted" says that
                # nothing vouches for the time before this moment, except the digest beside each receipt.
                held = conn.execute("SELECT run_id, receipt_digest, receipt FROM runs").fetchall()
                if held and not self._adopt:
                    raise Denied("ledger_integrity_failed")
                for run_id, stored, raw in held:
                    if raw is not None and _digest_of(raw) != stored:
                        raise Denied("ledger_integrity_failed")
                    _link(conn, "adopted", run_id)
        self.verify()
        if self._adopt:
            for run_id, _ in self.orphans():
                if self.owner_state(run_id) == "unknown":
                    with self._transaction() as conn:
                        _link(conn, "adopted", run_id)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = private.connect(self._path)
        try:
            conn.execute("PRAGMA synchronous=FULL")
            yield conn
        except sqlite3.DatabaseError as error:
            if isinstance(error, sqlite3.OperationalError):  # busy, full or unreadable: says nothing about the content
                raise
            raise Denied("ledger_integrity_failed") from None
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def head(self) -> str | None:
        """The newest link. Note it outside this machine: only a noted head shows that nothing was cut off."""
        with self._connect() as conn:
            return _last(conn)[1]

    def verify(self, expected_head: str | None = None) -> str | None:
        """Recompute the chain, compare every run with it, and return the head."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            previous: str | None = None
            found, named = expected_head is None, set[str]()
            # One link at a time. The query gets no name, because a refusal would keep it, and with it the lock.
            read = "SELECT seq, digest, run_id, body FROM chain ORDER BY seq"
            for number, (seq, identity, run_id, raw) in enumerate(conn.execute(read), 1):
                try:
                    body = strict_loads(raw)
                    sound = seq == number == body["seq"] and body["previous"] == previous and body["run_id"] == run_id
                    sound = sound and raw == canonical_bytes(body) and sha256_hex(raw) == identity
                except (ContractError, KeyError, TypeError):
                    sound = False
                if not sound:
                    raise Denied("ledger_integrity_failed")
                previous = str(identity)
                found = found or previous == expected_head
                named.add(run_id)
            runs = {run_id for (run_id,) in conn.execute("SELECT run_id FROM runs")}
            if named != runs or not found:
                raise Denied("ledger_integrity_failed")
            for run_id in runs:
                _checked(conn, run_id)
        return previous

    def begin(self, key: RunKey) -> tuple[str, dict[str, Any] | None]:
        """Open a run and return its id, or return the receipt of the same request if it already ended."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT run_id, task_id, fencing_token FROM runs WHERE request_digest = ?", (key.request_digest,)
            ).fetchone()
            if row is not None:
                _require_current(conn, row[1], row[2])
                earlier = _checked(conn, row[0])
                if earlier is None:
                    raise Denied("supervisor_busy")
                return row[0], earlier
            _require_current(conn, key.task_id, key.fencing_token)
            run_id = secrets.token_hex(12)
            early = conn.execute("DELETE FROM cancelled_early WHERE request_id = ?", (key.request_id,)).rowcount
            conn.execute(
                "INSERT INTO runs (run_id, request_id, request_digest, task_id, fencing_token, cancelled)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, key.request_id, key.request_digest, key.task_id, key.fencing_token, early),
            )
            owner = Owner.here()
            _link(conn, "opened", run_id, owner=None if owner is None else str(owner))
        return run_id, None

    def receipt_of(self, request_digest: str, *, require_current: bool = False) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.execute("BEGIN")  # One moment for all reads, or a run that ends in between would look like an edit.
            row = conn.execute(
                "SELECT run_id, task_id, fencing_token FROM runs WHERE request_digest = ?", (request_digest,)
            ).fetchone()
            if row is None:
                return None
            if require_current:
                _require_current(conn, row[1], row[2])
            return _checked(conn, row[0])

    def finish(
        self,
        run_id: str,
        receipt: dict[str, Any],
        *,
        unless_cancelled: bool = False,
        recheck: Callable[[], None] | None = None,
    ) -> bool:
        """Record one terminal receipt. A caller sealing a result can require current authority and lease."""
        with self._transaction() as conn:
            if recheck is not None:
                task, token = conn.execute(
                    "SELECT task_id, fencing_token FROM runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                _require_current(conn, task, token)
            closed = conn.execute(
                "UPDATE runs SET receipt = ?, receipt_digest = ? WHERE run_id = ? AND receipt IS NULL"
                " AND (NOT ? OR cancelled = 0)",
                (canonical_bytes(receipt), digest(receipt), run_id, unless_cancelled),
            )
            if closed.rowcount == 1:
                _link(conn, "closed", run_id)
                if recheck is not None:
                    recheck()
            return closed.rowcount == 1

    def cancel(self, request_id: str) -> None:
        """Ends the open run of this request. If the request never had a run, its first one will not start."""
        with self._transaction() as conn:
            conn.execute("UPDATE runs SET cancelled = 1 WHERE request_id = ? AND receipt IS NULL", (request_id,))
            conn.execute(
                "INSERT OR IGNORE INTO cancelled_early SELECT ? WHERE NOT EXISTS"
                " (SELECT 1 FROM runs WHERE request_id = ?)",
                (request_id, request_id),
            )

    def cancelled(self, run_id: str) -> bool:
        with self._connect() as conn:
            return bool(conn.execute("SELECT cancelled FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0])

    def orphans(self) -> list[tuple[str, str]]:
        with self._connect() as conn:
            return conn.execute("SELECT run_id, request_digest FROM runs WHERE receipt IS NULL").fetchall()

    def owner_state(self, run_id: str) -> State:
        """Whether the process that opened this run still lives. `unknown` also if nobody noted it."""
        with self._connect() as conn:
            raw = conn.execute("SELECT body FROM chain WHERE run_id = ? ORDER BY seq DESC", (run_id,)).fetchone()[0]
        body = strict_loads(raw)
        if body["event"] == "adopted":
            return "gone"  # An operator took the run over, and so vouches for that.
        owner = Owner.parse(body.get("owner"))
        return "unknown" if owner is None else owner.state()

    def receipts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            rows = conn.execute("SELECT run_id FROM runs WHERE receipt IS NOT NULL ORDER BY rowid").fetchall()
            return [receipt for (run_id,) in rows if (receipt := _checked(conn, run_id)) is not None]


def _require_current(conn: sqlite3.Connection, task_id: str, fencing_token: int) -> None:
    newest = conn.execute("SELECT max(fencing_token) FROM runs WHERE task_id = ?", (task_id,)).fetchone()[0]
    if newest is not None and fencing_token < newest:
        raise Denied("fencing_token_stale")


def _last(conn: sqlite3.Connection) -> tuple[int, str | None]:
    row = conn.execute("SELECT seq, digest FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
    return (0, None) if row is None else (row[0], row[1])


def _facts(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    names = ("request_id", "request_digest", "task_id", "fencing_token", "receipt_digest")
    row = conn.execute(f"SELECT {', '.join(names)} FROM runs WHERE run_id = ?", (run_id,)).fetchone()  # noqa: S608
    return dict(zip(names, row, strict=True))


def _link(conn: sqlite3.Connection, event: str, run_id: str, **more: str | None) -> None:
    seq, previous = _last(conn)
    body = {"contract": LINK, "seq": seq + 1, "previous": previous, "event": event, "run_id": run_id, **more}
    body |= _facts(conn, run_id)
    conn.execute("INSERT INTO chain VALUES (?, ?, ?, ?)", (seq + 1, digest(body), run_id, canonical_bytes(body)))


def _digest_of(raw: bytes) -> str | None:
    try:
        return digest(strict_loads(raw))
    except ContractError:
        return None


def _checked(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """The receipt of a run, or None while it is open. Refuses if the row is not what its newest link says."""
    link = conn.execute("SELECT digest, body FROM chain WHERE run_id = ? ORDER BY seq DESC", (run_id,)).fetchone()
    if link is None or _digest_of(link[1]) != link[0]:
        raise Denied("ledger_integrity_failed")
    newest, facts = strict_loads(link[1]), _facts(conn, run_id)
    raw = conn.execute("SELECT receipt FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
    held = None if raw is None else _digest_of(raw)
    if held != facts["receipt_digest"] or any(newest[name] != facts[name] for name in facts):
        raise Denied("ledger_integrity_failed")
    if (raw is None) != (newest["event"] == "opened" or (newest["event"] == "adopted" and held is None)):
        raise Denied("ledger_integrity_failed")
    return None if raw is None else strict_loads(raw)

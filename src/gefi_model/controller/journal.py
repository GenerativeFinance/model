"""Transactional local store: tasks, leases, operations, documents and a hash-chained event log.

SQLite gives atomic commits and one writer at a time across processes. Every state change and its event commit
together, so a crash leaves either both or neither.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.errors import GefiModelError, ReasonCode

SCHEMA_VERSION = 2
GENESIS = "0" * 64
_DDL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL) STRICT;
CREATE TABLE documents (digest TEXT PRIMARY KEY, body BLOB NOT NULL) STRICT;
CREATE TABLE tasks (
  task_id TEXT PRIMARY KEY, repo TEXT NOT NULL, task_digest TEXT NOT NULL, state TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0, mock INTEGER NOT NULL DEFAULT 0, expires_at INTEGER NOT NULL,
  snapshot_digest TEXT, plan_digest TEXT, manifest_digest TEXT, authorization_digest TEXT,
  proposal_digest TEXT, execution_digest TEXT, review_digest TEXT, packet_digest TEXT, decision_digest TEXT,
  failure_code TEXT
) STRICT;
CREATE TABLE leases (
  task_id TEXT PRIMARY KEY REFERENCES tasks, repo TEXT NOT NULL, holder TEXT NOT NULL, token INTEGER NOT NULL UNIQUE,
  paths TEXT NOT NULL, expires_at INTEGER NOT NULL
) STRICT;
CREATE TABLE operations (
  key TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks, kind TEXT NOT NULL, attempt INTEGER NOT NULL,
  token INTEGER, request_id TEXT NOT NULL, status TEXT NOT NULL, deadline INTEGER NOT NULL, result_digest TEXT
) STRICT;
CREATE TABLE events (
  sequence INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks, body TEXT NOT NULL, hash TEXT NOT NULL UNIQUE
) STRICT;
CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER events_append_only_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER documents_append_only_update BEFORE UPDATE ON documents BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER documents_append_only_delete BEFORE DELETE ON documents BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""

# Added in version 2. A version 1 journal gets these tables when it is opened; nothing in it changes.
_DDL_2 = """
CREATE TABLE permits (
  digest TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks, kind TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
  withdrawn INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE TABLE effects (
  key TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks, kind TEXT NOT NULL, attempt INTEGER NOT NULL,
  token INTEGER NOT NULL, status TEXT NOT NULL, deadline INTEGER NOT NULL, tries INTEGER NOT NULL, result TEXT
) STRICT;
"""

Clock = Callable[[], datetime]


def _corrupt(message: str, **detail: Any) -> GefiModelError:
    return GefiModelError("journal_corrupt", message, detail=detail)


class Transaction:
    """One atomic unit. `now` is fixed for its whole length."""

    def __init__(self, connection: sqlite3.Connection, now: int) -> None:
        self.sql = connection
        self.now = now

    @property
    def moment(self) -> datetime:
        return datetime.fromtimestamp(self.now, UTC)

    def put(self, body: bytes) -> str:
        """Store bytes under their digest. Storing the same bytes again changes nothing."""
        identity = sha256_hex(body)
        self.sql.execute("INSERT OR IGNORE INTO documents VALUES (?, ?)", (identity, body))
        return identity

    def get(self, identity: str) -> bytes:
        row = self.sql.execute("SELECT body FROM documents WHERE digest = ?", (identity,)).fetchone()
        if row is None:
            raise _corrupt("a referenced document is missing", digest=identity)
        body = bytes(row["body"])
        if sha256_hex(body) != identity:
            raise _corrupt("a stored document no longer matches its digest", digest=identity)
        return body

    def next_token(self) -> int:
        """Fencing tokens only ever grow, across all tasks and restarts."""
        self.sql.execute("UPDATE meta SET value = value + 1 WHERE key = 'token'")
        return int(self.sql.execute("SELECT value FROM meta WHERE key = 'token'").fetchone()[0])

    def append(self, task_id: str, body: dict[str, Any]) -> str:
        last = self.sql.execute("SELECT sequence, hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
        sequence, previous = (last["sequence"] + 1, last["hash"]) if last else (1, GENESIS)
        full = {**body, "sequence": sequence, "task_id": task_id, "previous": previous, "at": self.now}
        identity = digest(full)
        self.sql.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?)", (sequence, task_id, canonical_bytes(full).decode(), identity)
        )
        return identity


class Journal:
    def __init__(self, path: Path, clock: Clock = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        # The journal can hold unpublished patches, so only the current user may read it.
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        try:
            self._connection = sqlite3.connect(path, isolation_level=None, timeout=10)
            self._connection.row_factory = sqlite3.Row
            for pragma in ("foreign_keys = ON", "synchronous = FULL", "trusted_schema = OFF"):
                self._connection.execute(f"PRAGMA {pragma}")
            self._prepare()
        except sqlite3.DatabaseError as error:
            raise _corrupt(f"cannot open the journal: {error}") from None

    def _prepare(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            version = self._connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _statements(_DDL):
                    self._connection.execute(statement)
                self._connection.execute("INSERT INTO meta VALUES ('token', 0), ('time', 0)")
            elif version not in range(1, SCHEMA_VERSION + 1):
                raise GefiModelError(ReasonCode.CONFLICT, f"journal version {version} is not supported")
            if version < 2:
                for statement in _statements(_DDL_2):
                    self._connection.execute(statement)
                self._connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._connection.execute("COMMIT")
        except BaseException:
            self._connection.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._connection.close()

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        """Take the write lock, run the block, and commit or roll back as a whole."""
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            wall = int(self._clock().timestamp())
            seen = int(self._connection.execute("SELECT value FROM meta WHERE key = 'time'").fetchone()[0])
            # A clock that steps back must not revive an expired lease or approval.
            now = max(wall, seen)
            self._connection.execute("UPDATE meta SET value = ? WHERE key = 'time'", (now,))
            yield Transaction(self._connection, now)
            self._connection.execute("COMMIT")
        except BaseException:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise

    def events(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """Verify the whole chain, then return the events of one task or of all."""
        with self.transaction() as tx:
            rows = tx.sql.execute("SELECT * FROM events ORDER BY sequence").fetchall()
        previous, found = GENESIS, []
        for expected, row in enumerate(rows, start=1):
            body = strict_loads(row["body"])
            if (
                body["sequence"] != expected
                or row["sequence"] != expected
                or body["task_id"] != row["task_id"]
                or body["previous"] != previous
                or digest(body) != row["hash"]
            ):
                raise _corrupt("the event chain is broken", sequence=expected)
            previous = row["hash"]
            if task_id in (None, body["task_id"]):
                found.append(body)
        return found

    def verify(self) -> dict[str, int]:
        """Check the event chain, every stored document, and that each task agrees with its last event."""
        events = self.events()
        last = {event["task_id"]: event["to"] for event in events}
        with self.transaction() as tx:
            identities = [row[0] for row in tx.sql.execute("SELECT digest FROM documents")]
            for identity in identities:
                tx.get(identity)
            states = {row["task_id"]: row["state"] for row in tx.sql.execute("SELECT task_id, state FROM tasks")}
        if states != last:
            raise _corrupt("a task state disagrees with its last event")
        return {"events": len(events), "documents": len(identities), "tasks": len(states)}


def _statements(script: str) -> Iterator[str]:
    pending = ""
    for line in script.splitlines():
        pending += line + "\n"
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""

"""Durable record of runs, kept outside every guest. A run that has no receipt after a restart is an orphan."""

from __future__ import annotations

import fcntl
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.policy.common import Denied

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, request_digest TEXT NOT NULL UNIQUE,
  task_id TEXT NOT NULL, fencing_token INTEGER NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0,
  receipt_digest TEXT, receipt BLOB)
"""


@dataclass(frozen=True)
class RunKey:
    """What the caller asked for. `request_digest` identifies one attempt; asking again returns its first receipt."""

    request_id: str
    request_digest: str
    task_id: str
    fencing_token: int


class Journal:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._path = folder / "runs.sqlite3"
        # Held until close. Two supervisors would treat each other's live runs as orphans.
        self._lock = os.open(folder / "runs.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self._lock)
            raise Denied("supervisor_busy") from None
        with self._connect() as conn:
            conn.execute(_SCHEMA)

    def close(self) -> None:
        if self._lock >= 0:
            os.close(self._lock)
            self._lock = -1

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, isolation_level=None, timeout=10)
        try:
            conn.execute("PRAGMA synchronous=FULL")
            yield conn
        finally:
            conn.close()

    def begin(self, key: RunKey) -> tuple[str, dict[str, Any] | None]:
        """Open a run and return its id, or return the receipt of the same request if it already ended."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT run_id, receipt FROM runs WHERE request_digest = ?", (key.request_digest,)
            ).fetchone()
            if row is not None:
                conn.execute("COMMIT")
                if row[1] is None:
                    raise Denied("supervisor_busy")
                return row[0], strict_loads(row[1])
            newest = conn.execute("SELECT max(fencing_token) FROM runs WHERE task_id = ?", (key.task_id,)).fetchone()[0]
            if newest is not None and key.fencing_token < newest:
                conn.execute("COMMIT")
                raise Denied("fencing_token_stale")
            run_id = secrets.token_hex(12)
            conn.execute(
                "INSERT INTO runs (run_id, request_id, request_digest, task_id, fencing_token) VALUES (?, ?, ?, ?, ?)",
                (run_id, key.request_id, key.request_digest, key.task_id, key.fencing_token),
            )
            conn.execute("COMMIT")
        return run_id, None

    def receipt_of(self, request_digest: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT receipt FROM runs WHERE request_digest = ?", (request_digest,)).fetchone()
        return None if row is None or row[0] is None else strict_loads(row[0])

    def finish(self, run_id: str, receipt: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET receipt = ?, receipt_digest = ? WHERE run_id = ? AND receipt IS NULL",
                (canonical_bytes(receipt), digest(receipt), run_id),
            )

    def cancel(self, request_id: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE runs SET cancelled = 1 WHERE request_id = ? AND receipt IS NULL", (request_id,))

    def cancelled(self, run_id: str) -> bool:
        with self._connect() as conn:
            return bool(conn.execute("SELECT cancelled FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0])

    def orphans(self) -> list[tuple[str, str]]:
        with self._connect() as conn:
            return conn.execute("SELECT run_id, request_digest FROM runs WHERE receipt IS NULL").fetchall()

    def receipts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT receipt FROM runs WHERE receipt IS NOT NULL ORDER BY rowid").fetchall()
        return [strict_loads(row[0]) for row in rows]

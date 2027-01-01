"""Refusals, durable files and the append-only hash chain that the event ledger and the revocation register share."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.contracts.common import format_timestamp
from gefi_model.errors import ContractError, PolicyError
from gefi_model.policy import private

_encode = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode
Clock = Callable[[], int]
"""Unix seconds."""

REASONS = {
    "attempt_closed": "The run already ended. A late result from a cancelled or lost worker is not accepted.",
    "attempt_limit_reached": "The task used every attempt that the limits allow.",
    "attempt_unknown": "No run with this id was started.",
    "backup_corrupt": "The backup does not match its manifest, or a restored file fails its own checks.",
    "backup_identity_mismatch": "The manifest is not the one whose digest was recorded outside the backup.",
    "backup_withdrawn": "This backup generation was itself withdrawn.",
    "chain_broken": "An append-only record was changed, reordered or cut, or it has a gap.",
    "component_not_permitted": "Only listed local state may be backed up. Held-out evaluation data never is.",
    "cost_cap_reached": "The approved spending limit of the last 24 hours would be passed.",
    "cost_unknown": "A run of the last 24 hours has no known hosted cost, so the limit cannot be checked.",
    "event_invalid": "The event does not fit its contract or its run.",
    "halted": "The emergency halt is engaged.",
    "head_missing": "The record does not contain the head that was noted elsewhere. Newer entries were lost.",
    "hosted_use_not_approved": "Hosted inference costs money and has no approval in force.",
    "limits_expired": "The approval of the operating limits has run out.",
    "limits_missing": "No operating limits with a verified operator signature are loaded.",
    "machine_cap_reached": "The approved machine time of the last 24 hours would be passed.",
    "not_ready": "A health check is not ok, so no run may start.",
    "publication_uncertain": "The folder is in place, but it may not outlive a power cut. Inspect it first.",
    "publication_unsupported": "This file system cannot rename without replacing, so nothing was put in place.",
    "repository_denied": "The repository is outside the approved scope.",
    "restore_blocked": "The restored copy failed a check, so nothing was put in place.",
    "resume_blocked": "A check other than the halt is not ok, so work may not resume.",
    "secret_in_record": "The record contains something shaped like a credential.",
    "state_in_git_worktree": "Local state and backups may not lie inside a Git worktree.",
    "state_locked": "Another program holds the state files.",
    "state_missing": "There is no state here. Create it with `ops init`, or restore a backup.",
    "state_schema_changed": "The stored schema is not the one this code writes, for example after a broken migration.",
    "target_busy": "Another run is writing the same target.",
    "target_denied": "The system does not let this run write there: missing rights, a full disk or a read-only one.",
    "target_not_empty": "Restore writes only to a place that does not exist yet.",
    "task_closed": "The task already has its final decision.",
    "task_not_ready": "The task has an open run, or no successful run to accept.",
    "trust_inside_state": "The trust register may not lie in the state folder. Losing one would then lose both.",
    "worker_not_stopped": "A worker could not be stopped. Its results are refused, but it may still be running.",
}


class Refused(PolicyError):
    """A refusal with a registered reason. It never carries state content."""

    def __init__(self, code: str, **detail: Any) -> None:
        super().__init__(code, REASONS[code], detail=detail)


def stamp(moment: int) -> str:
    return format_timestamp(datetime.fromtimestamp(moment, UTC))


def outside_git(path: Path) -> Path:
    path = path.resolve()
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise Refused("state_in_git_worktree")
    return path


def private_file(path: Path) -> None:
    private.database(path)


def sync(path: Path) -> None:
    """Make a file or a folder entry durable."""
    handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


CHAIN = """
CREATE TABLE anchor (one INTEGER PRIMARY KEY CHECK (one = 1), seq INTEGER NOT NULL, digest TEXT);
INSERT INTO anchor VALUES (1, 0, NULL);
CREATE TABLE chain (seq INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, body BLOB NOT NULL);
CREATE TRIGGER chain_no_update BEFORE UPDATE ON chain BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER chain_no_delete BEFORE DELETE ON chain WHEN OLD.seq > (SELECT seq FROM anchor)
  BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER anchor_forward BEFORE UPDATE ON anchor WHEN NEW.seq <= OLD.seq
  BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""


class ChainStore:
    """One SQLite file with a hash-chained log. Subclasses add tables and say what an entry is."""

    schema = CHAIN

    def __init__(self, path: Path, *, clock: Clock) -> None:
        self.path, self.clock = path, clock
        private_file(path)
        with self.write() as conn:
            if not conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                for statement in statements(self.schema):
                    conn.execute(statement)
            if objects(conn) != expected_objects(self.schema):
                raise Refused("state_schema_changed", file=path.name)

    @contextmanager
    def connect(self, *, timeout: float = 10) -> Iterator[sqlite3.Connection]:
        conn = private.connect(self.path, timeout=timeout)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            yield conn
        except sqlite3.DatabaseError as error:
            code = "state_locked" if isinstance(error, sqlite3.OperationalError) else "chain_broken"
            raise Refused(code, file=self.path.name) from None
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One transaction: all of it, or nothing."""
        with self._write(timeout=10) as conn:
            yield conn

    @contextmanager
    def _write(self, *, timeout: float) -> Iterator[sqlite3.Connection]:
        with self.connect(timeout=timeout) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    @staticmethod
    def last(conn: sqlite3.Connection) -> tuple[int, str | None]:
        row = conn.execute("SELECT seq, digest FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
        row = row or conn.execute("SELECT seq, digest FROM anchor").fetchone()
        return int(row[0]), row[1]

    def add(self, conn: sqlite3.Connection, body: dict[str, Any]) -> str:
        """`body` already carries `seq` and `previous`, taken from `last` in the same transaction."""
        identity = digest(body)
        conn.execute("INSERT INTO chain VALUES (?, ?, ?)", (body["seq"], identity, canonical_bytes(body)))
        return identity

    def head(self) -> tuple[int, str | None]:
        with self.connect() as conn:
            return self.last(conn)

    def entries(self, expected_head: str | None = None) -> list[dict[str, Any]]:
        """Recompute the chain, then return it.

        A chain alone cannot show that its newest entries were cut off. Pass a head that was noted elsewhere.
        """
        with self.connect() as conn:
            conn.execute("BEGIN")
            return [body for _, body in self.walk(conn, expected_head)]

    def walk(self, conn: sqlite3.Connection, expected_head: str | None = None) -> Iterator[tuple[bytes, Any]]:
        """Each entry as stored and as read, one after the other. Only a walk that came to its end proves the chain.

        Call it inside one transaction, or a writer in between would look like an edit.
        """
        seq, previous = conn.execute("SELECT seq, digest FROM anchor").fetchone()
        found = expected_head is None or expected_head == previous
        for number, identity, raw in conn.execute("SELECT seq, digest, body FROM chain ORDER BY seq"):
            seq += 1
            try:
                body = strict_loads(raw)
                sound = number == seq == body["seq"] and body["previous"] == previous
                sound = sound and sha256_hex(raw) == identity and _encode(body).encode() == raw
            except (ContractError, KeyError, TypeError):
                sound = False
            if not sound:
                raise Refused("chain_broken", file=self.path.name, seq=seq)
            previous = identity
            found = found or identity == expected_head
            yield raw, body
        if not found:
            raise Refused("head_missing", file=self.path.name)


def statements(script: str) -> Iterator[str]:
    pending = ""
    for line in script.splitlines():
        pending += line + "\n"
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""


def objects(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return conn.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name").fetchall()


def expected_objects(script: str) -> list[tuple[str, str]]:
    conn = sqlite3.connect(":memory:")
    try:
        for statement in statements(script):
            conn.execute(statement)
        return objects(conn)
    finally:
        conn.close()

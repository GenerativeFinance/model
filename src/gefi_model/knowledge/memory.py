"""Repository facts pinned to Git objects, and short-lived memory for one task."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from gefi_model.canonical import sha256_hex
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.contracts.evidence import GitLocator
from gefi_model.knowledge.contracts import Claim
from gefi_model.knowledge.holdout import HoldoutGuard, check
from gefi_model.knowledge.policy import identifier, require
from gefi_model.knowledge.storage import Clock, Store, utc_now

MAX_TTL_SECONDS = 7 * 24 * 3600
MAX_NOTE = 16_384


class RepositoryStore(Store):
    """Facts read from one commit. They are looked up at an exact commit and never carried to another one.

    Session 02 owns the index. This contract lets it hand over facts without mixing them with research.
    """

    system = "repository"
    migrations = (
        "CREATE TABLE facts (repo TEXT NOT NULL, commit_sha TEXT NOT NULL, path TEXT NOT NULL,"
        " blob_sha TEXT NOT NULL, symbol TEXT NOT NULL, line_start INTEGER NOT NULL, line_end INTEGER NOT NULL,"
        " PRIMARY KEY (repo, commit_sha, path, symbol)) STRICT;\n",
    )

    def record(self, locator: GitLocator, *, symbol: str, indexer: str) -> None:
        start, end = locator.line_start or 1, locator.line_end or 1
        key = (locator.repo, locator.commit_sha, locator.path, identifier(symbol))
        row = (*key[:3], locator.blob_sha, symbol, start, end)
        with self.transaction():
            old = self.row("SELECT * FROM facts WHERE repo = ? AND commit_sha = ? AND path = ? AND symbol = ?", *key)
            require(old is None or tuple(old) == row, "repository_fact_conflict")
            if old is None:
                self.db.execute("INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?, ?)", row)
                self._audit(identifier(indexer), "fact_recorded", f"{key[1]}:{key[2]}", {"symbol": symbol})

    def lookup(self, *, repo: str, commit_sha: str, symbol: str) -> list[GitLocator]:
        rows = self.db.execute(
            "SELECT repo, commit_sha, path, blob_sha, line_start, line_end FROM facts"
            " WHERE repo = ? AND commit_sha = ? AND symbol = ? ORDER BY path",
            (repo, commit_sha, symbol),
        )
        return [GitLocator(**dict(row)) for row in rows]


class TaskMemory(Store):
    """Scratch notes for one task. They expire, stay with their task, and can only leave as an unverified proposal."""

    system = "task_memory"
    migrations = (
        "CREATE TABLE notes (task_id TEXT NOT NULL, key TEXT NOT NULL, body TEXT NOT NULL, author TEXT NOT NULL,"
        " expires_at TEXT NOT NULL, PRIMARY KEY (task_id, key)) STRICT;\n",
    )

    def __init__(self, path: Path | str, *, guard: HoldoutGuard | None, clock: Clock = utc_now) -> None:
        self._guard = guard
        super().__init__(path, clock=clock)

    def put(self, task_id: str, key: str, body: str, *, author: str, ttl_seconds: int) -> None:
        require(type(ttl_seconds) is int and 0 < ttl_seconds <= MAX_TTL_SECONDS, "ttl_invalid")
        require(isinstance(body, str) and 0 < len(body) <= MAX_NOTE, "note_invalid")
        check(self._guard, body)
        until = format_timestamp(parse_timestamp(self.now) + timedelta(seconds=ttl_seconds))
        with self.transaction():
            self.db.execute("DELETE FROM notes WHERE expires_at <= ?", (self.now,))
            self.db.execute(
                "INSERT OR REPLACE INTO notes VALUES (?, ?, ?, ?, ?)",
                (identifier(task_id), identifier(key), body, identifier(author), until),
            )
            self._audit(author, "note_stored", f"{task_id}/{key}", {"sha256": sha256_hex(body.encode())})

    def get(self, task_id: str, key: str) -> str | None:
        row = self.row(
            "SELECT body FROM notes WHERE task_id = ? AND key = ? AND expires_at > ?", task_id, key, self.now
        )
        return row["body"] if row else None

    def end_task(self, task_id: str) -> int:
        """Erase a finished task's notes, and every expired note."""
        with self.transaction():
            count = self.db.execute(
                "DELETE FROM notes WHERE task_id = ? OR expires_at <= ?", (task_id, self.now)
            ).rowcount
            self._audit("system", "notes_erased", identifier(task_id), {"count": count})
        return count

    def propose(self, task_id: str, key: str, **fields: Any) -> Claim:
        """Turn a note into a claim for `ResearchStore.submit`. The origin is always `ai_generated`."""
        body = self.get(task_id, key)
        require(body is not None, "note_unavailable")
        return Claim(**{**fields, "statement": body, "origin": "ai_generated"})

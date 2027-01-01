"""One SQLite file per knowledge system, with checked migrations and a hash-chained audit trail.

A file is stamped with the system it belongs to, so research can never be opened as experience, and only the
custodian's own code can open evaluation data. Every change is one transaction.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Self

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.contracts.common import format_timestamp
from gefi_model.knowledge.policy import Refused, require
from gefi_model.knowledge.private import open_database

Clock = Callable[[], str]
GENESIS = "0" * 64

# SQLite application_id per system. The values are arbitrary but permanent.
SYSTEMS = {
    "research": 0x47460001,
    "repository": 0x47460002,
    "task_memory": 0x47460003,
    "experience": 0x47460004,
    "evaluation_refs": 0x47460005,
    "drive_index": 0x47460006,
    "routes": 0x47460007,
    "datasets": 0x47460008,
    "portfolio": 0x47460009,
    "trials": 0x4746000A,
    "finance-trials": 0x4746000B,
}


def utc_now() -> str:
    return format_timestamp(datetime.now(UTC))


def private_location(path: Path | str) -> Path:
    """State holds research text. Refuse any location inside a Git worktree, where it could be committed."""
    path = Path(path).resolve()
    require(not any((parent / ".git").exists() for parent in path.parents), "state_inside_git_worktree")
    return path


AUDIT = """
CREATE TABLE audit (
  seq INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  subject TEXT NOT NULL, detail TEXT NOT NULL, previous TEXT NOT NULL, digest TEXT NOT NULL UNIQUE
) STRICT;
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'audit_immutable'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'audit_immutable'); END;
CREATE TRIGGER audit_no_replace BEFORE INSERT ON audit WHEN EXISTS (SELECT 1 FROM audit WHERE seq = NEW.seq)
  BEGIN SELECT RAISE(ABORT, 'audit_immutable'); END;
"""


def immutable(table: str, code: str, *unique: str) -> str:
    """Triggers for a table that only grows. REPLACE deletes without firing a delete trigger, so it has its own.

    `unique` names every column in which two rows may not agree.
    """
    stop = f"BEGIN SELECT RAISE(ABORT, '{code}'); END;"
    same_key = " OR ".join(f"{key} = NEW.{key}" for key in unique)
    exists = f"EXISTS (SELECT 1 FROM {table} WHERE {same_key})"  # noqa: S608 - fixed names
    return f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table} {stop}
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} {stop}
CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} WHEN {exists} {stop}
"""


class Store:
    """Base for one system. Subclasses set `system` and `migrations`."""

    system: ClassVar[str]
    migrations: ClassVar[tuple[str, ...]]
    recorded: ClassVar[tuple[str, ...]] = ()
    """Tables that are filled by `_append` alone, so that `verify_audit` can compare every row with its event."""

    def __init__(self, path: Path | str, *, clock: Clock = utc_now, read_only: bool = False) -> None:
        self.clock = clock
        self.path: Path | None = None
        if str(path) == ":memory:":
            self.db = sqlite3.connect(":memory:", isolation_level=None)
        else:
            self.path, self.db = open_database(path, read_only=True) if read_only else open_database(path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            if read_only and self.path is not None:
                self.db.execute("PRAGMA query_only = ON")
                self.db.execute("BEGIN")
                try:
                    self._check_read_only()
                finally:
                    self.db.execute("ROLLBACK")
            else:
                self.db.execute("PRAGMA secure_delete = ON")
                self._migrate()
        except BaseException as error:
            self.db.close()
            code = getattr(error, "sqlite_errorcode", sqlite3.SQLITE_ERROR) & 0xFF
            if isinstance(error, sqlite3.DatabaseError) and code != sqlite3.SQLITE_ERROR:
                raise Refused("store_busy" if code == sqlite3.SQLITE_BUSY else "store_unreadable") from None
            raise

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def now(self) -> str:
        return self.clock()

    def _pragma(self, name: str) -> Any:
        return self.db.execute(f"PRAGMA {name}").fetchone()[0]

    def _applied(self, scripts: tuple[str, ...]) -> int:
        applied = list(self.db.execute("SELECT version, sha256 FROM schema_migrations ORDER BY version"))
        require(len(applied) <= len(scripts), "store_schema_newer_than_code")
        for version, row in enumerate(applied, 1):
            require(tuple(row) == (version, sha256_hex(scripts[version - 1].encode())), "store_migration_changed")
        return len(applied)

    def _check_read_only(self) -> None:
        scripts = (AUDIT, *self.migrations)
        require(not self._fresh(SYSTEMS[self.system]), "store_migration_required")
        require(self._applied(scripts) == len(scripts), "store_migration_required")

    def _migrate(self) -> None:
        """Apply missing migrations in one transaction. A changed or unknown migration stops the open."""
        expected = SYSTEMS[self.system]
        self.db.execute("BEGIN")  # Two questions about one moment, and nothing is written to a file of another system.
        try:
            self._fresh(expected)
        finally:
            self.db.execute("ROLLBACK")
        scripts = (AUDIT, *self.migrations)
        with self.transaction():
            if self._fresh(expected):  # Asked again under the lock: another process may have made the store meanwhile.
                self.db.execute(f"PRAGMA application_id = {expected}")
                self.db.execute(
                    "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL) STRICT"
                )
            applied = self._applied(scripts)
            for version, script in enumerate(scripts[applied:], applied + 1):
                for statement in _statements(script):
                    self.db.execute(statement)
                self.db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (version, sha256_hex(script.encode())))

    def _fresh(self, expected: int) -> bool:
        found = self._pragma("application_id")
        fresh = found == 0 and self.row("SELECT 1 FROM sqlite_master LIMIT 1") is None
        require(fresh or found == expected, "store_belongs_to_other_system")
        return bool(fresh)

    def row(self, sql: str, *args: object) -> Any:
        """The first row, or None."""
        return self.db.execute(sql, args).fetchone()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All or nothing. Nested use joins the open transaction."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            # SQLite may have rolled the transaction back itself on I/O errors or disk exhaustion.
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _audit(self, actor: str, action: str, subject: str, detail: dict[str, Any] | None = None) -> str:
        """Append one event. Details carry codes and digests, never research text."""
        require(self.db.in_transaction, "audit_outside_transaction")
        last = self.db.execute("SELECT seq, digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        seq, previous = (last["seq"] + 1, last["digest"]) if last else (1, GENESIS)
        row = {
            "seq": seq,
            "at": self.now,
            "actor": actor,
            "action": action,
            "subject": subject,
            "detail": detail or {},
            "previous": previous,
        }
        identity = digest(row)
        self.db.execute(
            "INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (seq, row["at"], actor, action, subject, canonical_bytes(row["detail"]).decode(), previous, identity),
        )
        return identity

    def audit_head(self) -> str:
        """Record this outside the store. Without it, removal of the newest events cannot be detected."""
        row = self.db.execute("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        return str(row[0]) if row else GENESIS

    def has_event(self, head: str) -> bool:
        """Whether an earlier `audit_head` is part of this trail. It does not check the trail itself."""
        return head == GENESIS or self.row("SELECT 1 FROM audit WHERE digest = ?", head) is not None

    def verify_audit(self, *, includes: str | None = None) -> int:
        """Recompute the chain. `includes` is an earlier `audit_head`, which must still be part of it."""
        previous, seen, count = GENESIS, {GENESIS}, 0
        for row in self.db.execute("SELECT * FROM audit ORDER BY seq"):
            count += 1
            require(
                self._valid_audit_row(row, count, previous),
                "audit_chain_broken",
            )
            previous = row["digest"]
            seen.add(previous)
        require(includes is None or includes in seen, "audit_history_missing")
        self._verify_rows()
        return count

    @staticmethod
    def _valid_audit_row(row: sqlite3.Row, seq: int, previous: str) -> bool:
        body = {key: row[key] for key in ("seq", "at", "actor", "action", "subject", "previous")}
        body["detail"] = strict_loads(row["detail"])
        return bool(row["seq"] == seq and row["previous"] == previous and digest(body) == row["digest"])

    def _append(
        self, table: str, row: tuple[object, ...], *, actor: str, action: str, subject: str, detail: dict[str, Any]
    ) -> None:
        """Add one row for good, together with the event that holds its digest."""
        require(table in self.recorded, "table_not_recorded")
        self.db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)  # noqa: S608 - fixed names
        self._audit(actor, action, subject, {**detail, "table": table, "row": digest(list(row))})

    def _verify_rows(self) -> None:
        """A row that was changed, removed or added behind the audit trail is noticed, also without the triggers."""
        if not self.recorded:
            return
        told: dict[str, Counter[str]] = {table: Counter() for table in self.recorded}
        for event in self.db.execute("SELECT detail FROM audit ORDER BY seq"):
            detail = strict_loads(event["detail"])
            if detail.get("table") in told:
                told[detail["table"]][detail["row"]] += 1
        for table, events in told.items():
            rows = self.db.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608 - fixed names
            require(Counter(digest(list(row)) for row in rows) == events, "rows_differ_from_audit")


def _statements(script: str) -> Iterator[str]:
    """Split a script without `executescript`, which would commit the surrounding transaction."""
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    require(not pending.strip(), "migration_incomplete")

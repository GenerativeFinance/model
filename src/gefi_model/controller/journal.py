"""Transactional local store: tasks, leases, operations, documents and a hash-chained event log.

SQLite gives atomic commits and one writer at a time across processes. Every state change and its event commit
together, so a crash leaves either both or neither. The same commit records which rows changed, see
`history.py`: `verify` builds all rows again from these records and compares them with the tables.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gefi_model import private
from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.controller import workflow
from gefi_model.controller.history import BASELINE, CHANGE, TRACKED, VOIDED, Replay, TaskHistory
from gefi_model.controller.history import corrupt as _corrupt
from gefi_model.controller.states import TERMINAL
from gefi_model.errors import GefiModelError, ReasonCode

SCHEMA_VERSION = 4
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

# Added in version 3. An older journal has no record of how its rows came about. They are taken over as a baseline that
# says so, and every permission in it ends, see `_void`.
_DDL_3 = """
CREATE TABLE changes (sequence INTEGER PRIMARY KEY, body TEXT NOT NULL, hash TEXT NOT NULL UNIQUE) STRICT;
CREATE TRIGGER changes_append_only_update BEFORE UPDATE ON changes BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER changes_append_only_delete BEFORE DELETE ON changes BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE INDEX events_of_task ON events (task_id, sequence);
INSERT INTO meta VALUES ('epoch', 0);
"""

# An old process cannot write a four-column event after the workflow gate is introduced.
_DDL_4 = "ALTER TABLE events ADD COLUMN workflow_digest TEXT REFERENCES documents(digest);"

_FINAL = frozenset(str(state) for state in TERMINAL)
# These kinds in `permits` record who works and what was said. Without them a task would have fewer limits, so they stay
# when permissions end. Every other kind lets somebody act.
_RECORDS = ("escalation", "handoff", "opinion", "team")

Clock = Callable[[], datetime]


def _head(sql: sqlite3.Connection, table: str) -> tuple[int, str]:
    last = sql.execute(f"SELECT sequence, hash FROM {table} ORDER BY sequence DESC LIMIT 1").fetchone()  # noqa: S608
    return (last["sequence"], last["hash"]) if last else (0, GENESIS)


def _columns(sql: sqlite3.Connection, table: str) -> tuple[str, ...]:
    return tuple(row["name"] for row in sql.execute(f"PRAGMA table_info({table})"))


def _workflow_digest(body: dict[str, Any]) -> str | None:
    if body["event"] != "submit":
        return None
    refs = body.get("refs", [])
    if not isinstance(refs, list) or len(refs) > 2:
        raise _corrupt("a submission has invalid document references")
    if len(refs) == 2:
        if not isinstance(refs[1], str):
            raise _corrupt("a submission has an invalid workflow reference")
        return refs[1]
    return None


class Transaction:
    """One atomic unit. `now` is fixed for its whole length."""

    def __init__(self, connection: sqlite3.Connection, now: int) -> None:
        self.sql = connection
        self.now = now

    @property
    def moment(self) -> datetime:
        return datetime.fromtimestamp(self.now, UTC)

    @property
    def epoch(self) -> int:
        """Authority from this time or before does not count."""
        return int(self.sql.execute("SELECT value FROM meta WHERE key = 'epoch'").fetchone()[0])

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
        last, previous = _head(self.sql, "events")
        sequence = last + 1
        full = {**body, "sequence": sequence, "task_id": task_id, "previous": previous, "at": self.now}
        identity = digest(full)
        self.sql.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
            (sequence, task_id, canonical_bytes(full).decode(), identity, _workflow_digest(full)),
        )
        return identity


class Journal:
    def __init__(self, path: Path, clock: Clock = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._sound = False
        # The journal can hold unpublished patches, so only the current user may read it.
        identity = private.prepare(path)
        try:
            self._connection = sqlite3.connect(path, isolation_level=None, timeout=10)
            self._connection.row_factory = sqlite3.Row
            for pragma in ("foreign_keys = ON", "synchronous = FULL", "trusted_schema = OFF", "temp_store = MEMORY"):
                self._connection.execute(f"PRAGMA {pragma}")
            private.same(path, identity)
            self._prepare()
        except sqlite3.DatabaseError as error:
            raise _corrupt(f"cannot open the journal: {error}") from None

    def _prepare(self) -> None:
        sql = self._connection
        sql.execute("BEGIN IMMEDIATE")
        try:
            version = sql.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _statements(_DDL):
                    sql.execute(statement)
                sql.execute("INSERT INTO meta VALUES ('token', 0), ('time', 0)")
            elif version not in range(1, SCHEMA_VERSION + 1):
                raise GefiModelError(ReasonCode.CONFLICT, f"journal version {version} is not supported")
            for number, script in ((2, _DDL_2), (3, _DDL_3), (4, _DDL_4)):
                if version < number:
                    for statement in _statements(script):
                        sql.execute(statement)
            self._watch()
            if 0 < version < 3:
                self._baseline()
            if version < SCHEMA_VERSION:
                sql.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            sql.execute("COMMIT")
        except BaseException:
            sql.execute("ROLLBACK")
            raise

    def _watch(self) -> None:
        """Note each row that a commit touches, with its first value. This lives in memory, and only here."""
        sql = self._connection
        sql.execute("CREATE TEMP TABLE touched (tab TEXT, id TEXT, old TEXT, PRIMARY KEY (tab, id))")
        # Not `INSERT OR IGNORE`: SQLite replaces that by the conflict rule of the statement that fires the trigger.
        note = (
            "INSERT INTO touched SELECT '{0}', {1}, {2}"
            " WHERE NOT EXISTS (SELECT 1 FROM touched WHERE tab = '{0}' AND id = {1})"
        )
        for table, key in TRACKED.items():
            old = "json_object(" + ", ".join(f"'{name}', OLD.{name}" for name in _columns(sql, table)) + ")"
            for event, side, value in (("INSERT", "NEW", "NULL"), ("UPDATE", "OLD", old), ("DELETE", "OLD", old)):
                body = note.format(table, f"{side}.{key}", value)
                sql.execute(f"CREATE TEMP TRIGGER {table}_{event} AFTER {event} ON main.{table} BEGIN {body}; END")
        body = note.format("meta", "OLD.key", "CAST(OLD.value AS TEXT)")
        sql.execute(
            f"CREATE TEMP TRIGGER meta_change AFTER UPDATE ON main.meta WHEN OLD.key != 'time' BEGIN {body}; END"
        )
        body = note.format("documents", "NEW.digest", "NULL")
        sql.execute(f"CREATE TEMP TRIGGER document_new AFTER INSERT ON main.documents BEGIN {body}; END")
        body = note.format("events", "NEW.sequence", "NULL")
        sql.execute(f"CREATE TEMP TRIGGER event_new AFTER INSERT ON main.events BEGIN {body}; END")

    def close(self) -> None:
        self._connection.close()

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        """Take the write lock, run the block, and commit or roll back as a whole.

        The time is kept in either case. Otherwise a clock that steps back after a refusal could revive what expired.
        """
        sql = self._connection
        sql.execute("BEGIN IMMEDIATE")
        try:
            wall = int(self._clock().timestamp())
            seen = int(sql.execute("SELECT value FROM meta WHERE key = 'time'").fetchone()[0])
            # A clock that steps back must not revive an expired lease or approval.
            now = max(wall, seen)
            if now > seen:
                sql.execute("UPDATE meta SET value = ? WHERE key = 'time'", (now,))
            sql.execute("SAVEPOINT work")
            try:
                yield Transaction(sql, now)
                self._record(now, CHANGE)
            except Exception:
                if sql.in_transaction:
                    sql.execute("ROLLBACK TO work")
                    sql.execute("COMMIT")
                raise
            sql.execute("COMMIT")
        except BaseException:
            if sql.in_transaction:
                sql.execute("ROLLBACK")
            raise

    @contextmanager
    def _snapshot(self) -> Iterator[sqlite3.Connection]:
        """Read one state of the journal, whatever other processes commit meanwhile."""
        sql = self._connection
        sql.execute("BEGIN")
        try:
            yield sql
        finally:
            sql.execute("ROLLBACK")

    # What changed ------------------------------------------------------------------------------------------------

    def _record(self, now: int, kind: str) -> None:
        """Append what this commit changed. A commit that only looked leaves no record."""
        sql = self._connection
        touched = sql.execute("SELECT * FROM touched ORDER BY tab, id").fetchall()
        rows: dict[str, dict[str, Any]] = {}
        documents = [note["id"] for note in touched if note["tab"] == "documents"]
        for note in touched:
            table, key = note["tab"], note["id"]
            if table == "meta":
                rows.setdefault(table, {})[key] = sql.execute(
                    "SELECT value FROM meta WHERE key = ?", (key,)
                ).fetchone()[0]
            elif table in TRACKED:
                new = sql.execute(f"SELECT * FROM {table} WHERE {TRACKED[table]} = ?", (key,)).fetchone()  # noqa: S608
                old = json.loads(note["old"]) if note["old"] else None
                if (delta := _delta(old, None if new is None else dict(new))) != {}:
                    rows.setdefault(table, {})[key] = delta
        if touched:
            sql.execute("DELETE FROM touched")
        if rows or documents or any(note["tab"] == "events" for note in touched):
            self._append(now, kind, rows, documents)

    def _append(self, now: int, kind: str, rows: dict[str, dict[str, Any]], documents: list[str]) -> None:
        sql = self._connection
        sequence, previous = _head(sql, "changes")
        event = list(_head(sql, "events"))
        body = {
            "sequence": sequence + 1, "previous": previous, "at": now, "kind": kind, "event": event, "rows": rows,
            "documents": documents,
        }  # fmt: skip
        raw = canonical_bytes(body)
        sql.execute("INSERT INTO changes VALUES (?, ?, ?)", (sequence + 1, raw.decode(), sha256_hex(raw)))

    def _baseline(self) -> None:
        """Take over the rows of an older journal. Its events are checked first, and then nothing in it permits."""
        sql = self._connection
        states = self._check_events(sql)[0]
        if states != {row["task_id"]: row["state"] for row in sql.execute("SELECT task_id, state FROM tasks")}:
            raise _corrupt("a task state disagrees with its last event")
        documents = self._check_documents(sql)
        rows: dict[str, dict[str, Any]] = {
            table: {row[key]: _delta(None, dict(row)) for row in sql.execute(f"SELECT * FROM {table}")}  # noqa: S608
            for table, key in TRACKED.items()
        }
        token, seen = (
            sql.execute("SELECT value FROM meta WHERE key = ?", (k,)).fetchone()[0] for k in ("token", "time")
        )
        if token:
            rows["meta"] = {"token": token}
        self._append(seen, BASELINE, {k: v for k, v in rows.items() if v}, sorted(documents))
        self._void(
            max(seen, int(self._clock().timestamp())), "older_journal", {"kind": "service", "id": "gefi-controller"}
        )

    def void(self, actor: dict[str, Any], reason: str) -> None:
        """End every permission that was given until now, for example after a backup was restored.

        A backup is a complete journal of an earlier time: a withdrawn permit is valid in it again, and the counter may
        give out tokens that somebody holds. Nothing in the file shows that, so a person has to say it.
        """
        with self.transaction() as tx:
            self._void(tx.now, reason, actor)

    def _void(self, now: int, reason: str, actor: dict[str, Any]) -> None:
        sql = self._connection
        marks = ", ".join("?" * len(_RECORDS))
        leases = {row["task_id"]: row["token"] for row in sql.execute("SELECT task_id, token FROM leases")}
        ended = sql.execute(
            f"SELECT digest, task_id FROM permits WHERE withdrawn = 0 AND kind NOT IN ({marks}) ORDER BY digest",  # noqa: S608
            _RECORDS,
        ).fetchall()
        sql.execute("DELETE FROM leases")
        sql.executemany("UPDATE permits SET withdrawn = 1 WHERE digest = ?", [(row["digest"],) for row in ended])
        # An authorization that is not younger than the epoch does not count. The time moves on, so that a new one is.
        sql.execute("UPDATE meta SET value = ? WHERE key = 'epoch'", (now,))
        sql.execute("UPDATE meta SET value = ? WHERE key = 'time'", (now + 1,))
        # A worker may hold a token from after the backup. No journal gave out a thousand of them in each second.
        sql.execute("UPDATE meta SET value = max(value + 1, ?) WHERE key = 'token'", (now * 1000,))
        tx = Transaction(sql, now + 1)
        for row in sql.execute("SELECT * FROM tasks ORDER BY task_id").fetchall():
            if row["state"] in _FINAL:
                continue
            refs = [reason, leases.get(row["task_id"]), [p["digest"] for p in ended if p["task_id"] == row["task_id"]]]
            tx.append(row["task_id"], {
                "event": "authority_voided", "from": row["state"], "to": row["state"], "attempt": row["attempt"],
                "actor": actor, "refs": refs, "failure": None,
                "idempotency_key": digest([row["task_id"], "authority_voided", actor, now]),
            })  # fmt: skip
        self._record(now + 1, VOIDED)

    # Checking ----------------------------------------------------------------------------------------------------

    def events(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """Verify the whole chain, then return the events of one task or of all."""
        with self._snapshot() as sql:
            return [strict_loads(raw) for raw, body in _chain(sql, "events") if task_id in (None, body["task_id"])]

    def head(self) -> str:
        """The newest record. Note it in another place: only that shows later that nothing was cut off or replaced."""
        with self._snapshot() as sql:
            return _head(sql, "changes")[1]

    def verify(self, expected_head: str | None = None) -> dict[str, Any]:
        """Build every row again from the history and compare. `expected_head` is one that somebody noted earlier.

        `history` says since when the rows are explained: `complete`, or `since_baseline` for a journal that was older.
        """
        with self._snapshot() as sql:
            _same_schema(sql)
            states, events, schedules = self._check_events(sql)
            replay = Replay({table: _columns(sql, table) for table in TRACKED})
            count, head, known, seen = 0, GENESIS, expected_head in (None, GENESIS), 0
            baseline = False
            for raw, body in _chain(sql, "changes"):
                count += 1
                if body["kind"] == BASELINE and count != 1:
                    raise _corrupt("a baseline is not the first record", sequence=count)
                baseline = baseline or body["kind"] == BASELINE
                number, identity = body["event"]
                if number < seen or number > len(events) or (events[number - 1] if number else GENESIS) != identity:
                    raise _corrupt("a record names an event that is not there", sequence=count)
                replay.apply(body)
                seen, head = number, sha256_hex(raw.encode())
                known = known or head == expected_head
            if seen != len(events):
                raise _corrupt("the newest events have no record")
            self._compare(sql, replay)
            if replay.documents != self._check_documents(sql):
                raise _corrupt("a stored document is missing or was added outside the controller")
            if states != {key: row["state"] for key, row in replay.rows["tasks"].items()}:
                raise _corrupt("a task state disagrees with its last event")
            _check_references(replay)
            tx = Transaction(sql, replay.at)
            for identity, named in schedules.items():
                linked = workflow.rows(tx, identity, workflow.load(tx, identity))
                if linked.keys() != named:
                    raise _corrupt("workflow submissions and schedule members disagree")
        if not known:
            raise GefiModelError(
                "journal_behind", "the journal does not contain the noted head: it is another or older one"
            )
        self._sound = True
        return {
            "events": len(events), "documents": len(replay.documents), "tasks": len(states), "changes": count,
            "head": head, "history": "since_baseline" if baseline else "complete",
        }  # fmt: skip

    def require_sound(self) -> None:
        """Before the first effect of this process that leaves it: refuse to act on state that nothing explains."""
        if not self._sound:
            self.verify()

    @staticmethod
    def _check_events(sql: sqlite3.Connection) -> tuple[dict[str, str], list[str], dict[str, set[str]]]:
        history, hashes = TaskHistory(), []
        schedules: dict[str, set[str]] = {}
        for raw, body in _chain(sql, "events"):
            history.apply(body)
            hashes.append(sha256_hex(raw.encode()))
            if (identity := _workflow_digest(body)) is not None:
                schedules.setdefault(identity, set()).add(body["task_id"])
        return history.states, hashes, schedules

    @staticmethod
    def _check_documents(sql: sqlite3.Connection) -> set[str]:
        found = set()
        for row in sql.execute("SELECT digest, body FROM documents"):
            if sha256_hex(bytes(row["body"])) != row["digest"]:
                raise _corrupt("a stored document no longer matches its digest", digest=row["digest"])
            found.add(row["digest"])
        return found

    @staticmethod
    def _compare(sql: sqlite3.Connection, replay: Replay) -> None:
        for table, key in TRACKED.items():
            held = replay.rows[table]
            count = 0
            for row in sql.execute(f"SELECT * FROM {table}"):  # noqa: S608 - names from this package
                count += 1
                if held.get(row[key]) != dict(row):
                    raise _corrupt("a row disagrees with its history", table=table, key=row[key])
            if count != len(held):
                raise _corrupt("a row is missing", table=table)
        meta = {row["key"]: row["value"] for row in sql.execute("SELECT * FROM meta")}
        if {k: v for k, v in meta.items() if k != "time"} != replay.counters or meta.get("time", -1) < replay.at:
            raise _corrupt("a counter disagrees with its history")


def _delta(old: dict[str, Any] | None, new: dict[str, Any] | None) -> dict[str, Any] | None:
    """None for a removed row, and nothing if the commit left the row as it was."""
    if new is None:
        return {} if old is None else None
    if old is None:
        return {name: value for name, value in new.items() if value is not None}
    return {name: value for name, value in new.items() if value != old[name]}


def _chain(sql: sqlite3.Connection, table: str) -> Iterator[tuple[str, dict[str, Any]]]:
    previous = GENESIS
    named = ", task_id, workflow_digest" if table == "events" else ""
    rows = sql.execute(f"SELECT sequence, body, hash{named} FROM {table} ORDER BY sequence")  # noqa: S608
    for expected, row in enumerate(rows, start=1):
        raw = row["body"]
        sound = row["sequence"] == expected and sha256_hex(raw.encode()) == row["hash"]
        body = json.loads(raw) if sound else {}
        if (
            not sound
            or body["sequence"] != expected
            or body["previous"] != previous
            or (named and (body["task_id"] != row["task_id"] or _workflow_digest(body) != row["workflow_digest"]))
        ):
            raise _corrupt("the event chain is broken" if named else "the history is broken", sequence=expected)
        previous = row["hash"]
        yield raw, body


def _check_references(replay: Replay) -> None:
    """Every document that a row names is there."""
    named = {
        value
        for row in replay.rows["tasks"].values()
        for name, value in row.items()
        if name.endswith("_digest") and value is not None
    }
    named |= {row["result_digest"] for row in replay.rows["operations"].values() if row["result_digest"]}
    named |= set(replay.rows["permits"])
    questions = {key: row for key, row in replay.rows["effects"].items() if row["kind"] == "consultation"}
    named |= questions.keys() | {row["result"] for row in questions.values() if row["result"]}
    if missing := sorted(named - replay.documents):
        raise _corrupt("a referenced document is missing", digest=missing[0])


def _same_schema(sql: sqlite3.Connection) -> None:
    """A dropped append-only trigger or an added one would be a way to change the past quietly."""
    query = "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    fresh = sqlite3.connect(":memory:")
    try:
        for script in (_DDL, _DDL_2, _DDL_3, _DDL_4):
            for statement in _statements(script):
                fresh.execute(statement)
        if {tuple(row) for row in sql.execute(query)} != set(fresh.execute(query)):
            raise _corrupt("the tables or triggers of the journal were changed")
    finally:
        fresh.close()


def _statements(script: str) -> Iterator[str]:
    pending = ""
    for line in script.splitlines():
        pending += line + "\n"
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""

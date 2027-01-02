"""Authority-owned SQLite state: grants, budgets, approvals, tickets, halt, epoch and the audit chain.

Budgets and single-use records live here rather than in memory, so neither a restart nor a second process resets them.
Every decision and its audit row commit in one transaction: if the audit row cannot be written, nothing is allowed.

Authority time never goes back. `control.last_time` is the latest time that anybody asked at, also when the answer was
no. Otherwise a grant that was refused as expired would work again after the clock is set back.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.policy import private
from gefi_model.policy.common import SHA256, Denied, exact_keys, matching
from gefi_model.policy.common import seconds as seconds
from gefi_model.policy.grants import Approval, Grant, parse_as, parse_grant
from gefi_model.policy.replay import approved, passing, verify
from gefi_model.policy.signing import Keyring

AUDIT = "gefi.model.audit-event.v1"
HALT_RELEASE = "gefi.model.halt-release.v1"
GRANT_REVOCATION = "gefi.model.grant-revocation.v1"
MAX_UNBUDGETED_ROWS = 1024
MAX_TICKET_SECONDS = 600
ADOPT_TIME = "adopt_time_floor"
UNTIMED = "refusals_without_time"  # the resource of an adoption that found refusals whose time nobody wrote down
CommandDigest = Callable[[str], str | None]
_SCHEMA = """
CREATE TABLE control (one INTEGER PRIMARY KEY CHECK (one = 1), epoch INTEGER NOT NULL, halted INTEGER NOT NULL,
  halt_seq INTEGER NOT NULL, last_time INTEGER NOT NULL, unbudgeted INTEGER NOT NULL);
INSERT INTO control VALUES (1, 1, 1, 1, 0, 0);
CREATE TABLE grants (digest TEXT PRIMARY KEY, grant_id TEXT NOT NULL UNIQUE, issuer TEXT NOT NULL, body BLOB NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0, read_bytes INTEGER NOT NULL DEFAULT 0,
  proposal_bytes INTEGER NOT NULL DEFAULT 0);
CREATE TABLE proposals (grant_digest TEXT NOT NULL REFERENCES grants(digest), path TEXT NOT NULL,
  content BLOB NOT NULL, before_sha256 TEXT, PRIMARY KEY (grant_digest, path));
CREATE TABLE approvals (approval_id TEXT PRIMARY KEY, grant_digest TEXT NOT NULL REFERENCES grants(digest),
  subject_digest TEXT NOT NULL, reviewer TEXT NOT NULL, body BLOB NOT NULL, expires_at INTEGER NOT NULL,
  consumed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE tickets (ticket_id TEXT PRIMARY KEY, grant_digest TEXT NOT NULL REFERENCES grants(digest),
  body BLOB NOT NULL, expires_at INTEGER NOT NULL, redeemed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE audit (seq INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, body BLOB NOT NULL);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER approvals_single_use BEFORE UPDATE ON approvals WHEN OLD.consumed = 1
  BEGIN SELECT RAISE(ABORT, 'single use'); END;
CREATE TRIGGER tickets_single_use BEFORE UPDATE ON tickets WHEN OLD.redeemed = 1
  BEGIN SELECT RAISE(ABORT, 'single use'); END;
"""


@dataclass(frozen=True)
class AuditCheckpoint:
    """An audit head and floor from one verified snapshot, for recording outside the ledger."""

    head: str | None
    last_time: int


@dataclass(frozen=True)
class RedeemedRun:
    """Everything a supervisor needs for one run. `files` are the exact approved bytes."""

    ticket: dict[str, Any]
    grant: Grant
    grant_digest: str
    manifest: dict[str, Any]
    files: dict[str, bytes]


class Ledger:
    def __init__(self, path: Path, keyring: Keyring, *, clock: Callable[[], int]) -> None:
        """`clock` returns Unix seconds."""
        self.path, self._keyring, self._clock = path, keyring, clock
        self._seen = 0  # the latest time of this object, for when the file could not take it
        self._reading = threading.Lock()
        private.database(path)
        with _naming_damage(), self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                for statement in _statements(_SCHEMA):
                    conn.execute(statement)
            conn.execute("COMMIT")
            if _objects(conn) != _expected_objects():  # A missing trigger or a half-made migration.
                raise Denied("ledger_integrity_failed")
        self.verify_audit()
        self._adopt_time()

    def _adopt_time(self) -> None:
        """Bring over a ledger of a version that forgot the time of a refusal. Its rows still show most of them.

        Refusals above the cap left no row, so nobody can say how late it was. Then the ledger halts, unless it is
        halted already. The release moves the epoch, and no older grant, approval or ticket works again.
        """
        with self.connect() as conn:
            if _names_floor(conn):
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                if not _names_floor(conn):  # Another process may have done it in between.
                    rows = conn.execute("SELECT body FROM audit")
                    latest = max(json.loads(raw)["at"] for (raw,) in rows)
                    tx = Transaction(conn, ADOPT_TIME, None)
                    tx.now = _raise_floor(conn, latest)
                    halted, unbudgeted = conn.execute("SELECT halted, unbudgeted FROM control").fetchone()
                    untimed = unbudgeted > MAX_UNBUDGETED_ROWS
                    tx.resource = UNTIMED if untimed else None
                    tx.append("allowed", None)
                    if untimed and not halted:
                        conn.execute("UPDATE control SET halt_seq = halt_seq + 1, halted = 1")
                        stop = Transaction(conn, "engage_halt", None)
                        stop.now, stop.amount = tx.now, 1
                        stop.append("allowed", None)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = private.connect(self.path)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def decision(
        self, operation: str, *, actor: str | None = None, require_running: bool = True, stops: bool = False
    ) -> Iterator[Transaction]:
        """One audited decision. On Denied, state changes roll back. The denial row, its charge and the time remain.

        `stops` is for decisions that only take permission away. They also work while the clock is behind.
        """
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tx = Transaction(conn, operation, actor)
            try:
                behind = self._tick(conn, tx, stops)
                conn.execute("SAVEPOINT work")
                try:
                    if behind:
                        raise Denied("clock_moved_backwards")
                    if require_running and conn.execute("SELECT halted FROM control").fetchone()[0]:
                        raise Denied("emergency_halt")
                    yield tx
                    if not stops:
                        self._finish_decision(tx)
                except Denied as error:
                    observed_floor = conn.execute("SELECT last_time FROM control").fetchone()[0]
                    conn.execute("ROLLBACK TO work")
                    _raise_floor(conn, observed_floor)
                    tx.record_denial(error.code)
                    conn.execute("COMMIT")
                    raise
                tx.append("allowed", None)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                with suppress(sqlite3.Error):  # The decision is undone. That it was this late stays true.
                    _raise_floor(conn, self._seen)
                raise

    def _look(self) -> tuple[int, int]:
        """What the clock says and the latest time so far. One thread at a time, or a slower one looks late."""
        with self._reading:
            now = int(self._clock())
            self._seen = max(self._seen, now)
            return now, self._seen

    def _tick(self, conn: sqlite3.Connection, tx: Transaction, stops: bool) -> bool:
        """Set the time of a decision, before anything that a refusal undoes. True: the clock is behind, so refuse."""
        now, seen = self._look()
        floor = _raise_floor(conn, seen)
        behind = now < floor
        tx.now = floor if stops else now  # A refusal shows what the clock said. The row names the floor beside it.
        return behind and not stops

    def _finish_decision(self, tx: Transaction) -> None:
        """A source read or signature check can run across a deadline while the writer lock is held."""
        now, seen = self._look()
        if seen > tx.now:
            _raise_floor(tx.conn, seen)
        tx.now = now
        if now < seen:
            raise Denied("clock_moved_backwards")
        if tx.valid_until is not None and now >= tx.valid_until:
            raise Denied("authority_expired_during_decision")

    # Authority operations. Each takes a signed document.

    def register_grant(self, envelope: object) -> str:
        with self.decision("register_grant") as tx:
            issuer, body = self._keyring.verify(envelope, "issuer")
            tx.actor = issuer
            grant = parse_grant(body, issuer)
            identity = grant.digest()
            tx.grant_digest, tx.task = identity, grant.task_id
            if grant.policy_epoch != tx.epoch():
                raise Denied("grant_stale_epoch")
            tx.limit_until(seconds(grant.expires_at), "grant_expired")
            known = tx.conn.execute("SELECT digest FROM grants WHERE grant_id = ?", (grant.grant_id,)).fetchone()
            if known and known[0] != identity:
                raise Denied("grant_identity_conflict")
            if not known:  # A repeated registration changes nothing: budgets and revocation are kept.
                tx.conn.execute(
                    "INSERT INTO grants (digest, grant_id, issuer, body) VALUES (?, ?, ?, ?)",
                    (identity, grant.grant_id, issuer, grant.canonical()),
                )
        return identity

    def record_approval(self, envelope: object) -> str:
        with self.decision("record_approval") as tx:
            reviewer, body = self._keyring.verify(envelope, "reviewer")
            tx.actor = reviewer
            approval = parse_as(Approval, body, "approval_malformed")
            grant = tx.live_grant(approval.grant_digest)
            if reviewer not in grant.reviewers:
                raise Denied("reviewer_not_authorized")
            if approval.policy_epoch != tx.epoch():
                raise Denied("grant_stale_epoch")
            if tx.now < seconds(approval.issued_at):
                raise Denied("approval_expired")
            tx.limit_until(seconds(approval.expires_at), "approval_expired")
            if tx.conn.execute("SELECT 1 FROM approvals WHERE approval_id = ?", (approval.approval_id,)).fetchone():
                raise Denied("approval_identity_conflict")
            tx.conn.execute(
                "INSERT INTO approvals (approval_id, grant_digest, subject_digest, reviewer, body, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    approval.approval_id,
                    approval.grant_digest,
                    approval.subject_digest,
                    reviewer,
                    approval.canonical(),
                    min(seconds(approval.expires_at), seconds(grant.expires_at)),
                ),
            )
            tx.binds = approved(reviewer, approval.to_wire())
        return approval.approval_id

    def revoke_grant(self, envelope: object) -> None:
        """Works during a halt. Revocation is never undone; a new grant is needed."""
        with self.decision("revoke_grant", require_running=False, stops=True) as tx:
            tx.actor, body = self._keyring.verify(envelope, "operator")
            exact_keys(body, ("contract", "grant_digest"), "request_malformed")
            if body["contract"] != GRANT_REVOCATION:
                raise Denied("request_malformed")
            tx.grant_digest = matching(body["grant_digest"], SHA256)
            if tx.conn.execute("UPDATE grants SET revoked = 1 WHERE digest = ?", (tx.grant_digest,)).rowcount != 1:
                raise Denied("grant_unknown")

    def block_grants(self, identities: Iterable[str]) -> int:
        """Revoke known grants again after a restore. Unsigned, like the halt: it can only take permission away."""
        with self.decision("block_grants", require_running=False, stops=True) as tx:
            known = [(matching(identity, SHA256),) for identity in identities]
            return tx.conn.executemany("UPDATE grants SET revoked = 1 WHERE digest = ? AND revoked = 0", known).rowcount

    def engage_halt(self, *, minimum_epoch: int = 1) -> int:
        """Stop every new decision. It needs no signature: stopping must work when keys are unavailable.

        A restore passes `minimum_epoch` from outside the backup. The next release then moves past every epoch that
        was ever in use, so grants revoked after the backup was taken cannot be registered again.
        """
        with self.decision("engage_halt", require_running=False, stops=True) as tx:
            tx.amount = minimum_epoch
            tx.conn.execute(
                "UPDATE control SET halt_seq = halt_seq + (halted = 0), halted = 1, epoch = max(epoch, ?)",
                (minimum_epoch,),
            )
            return int(tx.conn.execute("SELECT halt_seq FROM control").fetchone()[0])

    def release_halt(self, envelope: object) -> int:
        """Release one named halt. The epoch moves on, so no grant, approval or ticket from before it resumes."""
        with self.decision("release_halt", require_running=False) as tx:
            tx.actor, body = self._keyring.verify(envelope, "operator")
            exact_keys(body, ("contract", "halt_seq"), "halt_release_invalid")
            halted, sequence = tx.conn.execute("SELECT halted, halt_seq FROM control").fetchone()
            named = body["halt_seq"]
            if body["contract"] != HALT_RELEASE or not halted or type(named) is not int or named != sequence:
                raise Denied("halt_release_invalid")
            tx.conn.execute("UPDATE control SET halted = 0, epoch = epoch + 1")
            return tx.epoch()

    def redeem_ticket(self, ticket_id: str, *, command_digest: CommandDigest) -> RedeemedRun:
        """Consume a ticket once and return it with its exact candidate bytes. Everything is checked again here."""
        with self.decision("redeem_ticket", actor="supervisor") as tx:
            matching(ticket_id, SHA256)
            row = tx.conn.execute(
                "SELECT grant_digest, body, expires_at, redeemed FROM tickets WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
            if row is None:
                raise Denied("ticket_unknown")
            if row[3]:
                raise Denied("ticket_consumed")
            grant = tx.live_grant(row[0])
            tx.limit_until(row[2], "ticket_expired")
            ticket = json.loads(row[1])
            if command_digest(ticket["command"]) != ticket["command_digest"]:
                raise Denied("command_policy_changed")
            manifest = tx.candidate(row[0], grant)
            if digest(manifest) != ticket["candidate_digest"]:
                raise Denied("candidate_changed")
            tx.conn.execute("UPDATE tickets SET redeemed = 1 WHERE ticket_id = ?", (ticket_id,))
            tx.resource, tx.binds = ticket["command"], digest(ticket)
            proposed = tx.conn.execute("SELECT path, content FROM proposals WHERE grant_digest = ?", (row[0],))
            return RedeemedRun(ticket, grant, row[0], manifest, {path: bytes(content) for path, content in proposed})

    def still_authorized(self, grant_digest: str) -> str | None:
        """For a supervisor polling during a run. Returns None, or the reason the run must stop.

        The time that it saw is kept too, or the grant that just ended a run would work again after a restart. It leaves
        no row. When the file is busy, a poll that lets the run go on does not wait, and the next one stores the time.
        """
        return self.still_authorized_all((grant_digest,))

    def still_authorized_all(self, grant_digests: tuple[str, ...]) -> str | None:
        """Check all parents in one authority snapshot and keep time using the same poll path as a single grant."""
        reason, late = self._poll(grant_digests)
        if late:
            with suppress(sqlite3.Error), self.connect() as conn:
                conn.execute(f"PRAGMA busy_timeout = {10_000 if reason else 50}")
                _raise_floor(conn, self._seen)
        return reason

    def observe(self) -> int:
        """Authority time: what the clock says, and never earlier than anybody ever saw it here.

        Ask this, and not the clock, whether something has ended that no other method of this ledger checks. The time is
        kept like that of a poll. If the file cannot take it, it holds for this object.
        """
        _, seen = self._look()
        with self.connect() as conn:
            floor = int(conn.execute("SELECT last_time FROM control").fetchone()[0])
            if floor < seen:
                with suppress(sqlite3.Error):
                    conn.execute("PRAGMA busy_timeout = 1000")
                    _raise_floor(conn, seen)
        return max(floor, seen)

    @contextmanager
    def admitting_run(self, epoch: int) -> Iterator[int]:
        """Keep a local run reservation in the checked epoch until its event transaction ends.

        The caller takes the event-ledger lock second, like backup. Only the time floor changes here. This guard
        does not grant capabilities or replace the broker's ticket and independent approval checks.
        """
        with _naming_damage(), self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _, seen = self._look()
                floor = _raise_floor(conn, seen)
                current, halted = conn.execute("SELECT epoch, halted FROM control").fetchone()
                if halted:
                    raise Denied("emergency_halt")
                if current != epoch:
                    raise Denied("grant_stale_epoch")
                yield floor
            finally:
                conn.execute("COMMIT")

    @contextmanager
    def finalizing_run(self, grant_digest: str, not_after: int | None) -> Iterator[Callable[[], None]]:
        """Hold authority stable while the run journal seals a result, and check time before it commits."""
        with _naming_damage(), self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tx = Transaction(conn, "finish_run", None)
            try:
                if self._tick(conn, tx, False):
                    raise Denied("clock_moved_backwards")
                if conn.execute("SELECT halted FROM control").fetchone()[0]:
                    raise Denied("emergency_halt")
                tx.live_grant(grant_digest, record=False)
                if not_after is not None:
                    tx.limit_until(not_after, "grant_expired")
                yield lambda: self._finish_decision(tx)
            finally:
                conn.execute("COMMIT")

    def _poll(self, grant_digests: tuple[str, ...]) -> tuple[str | None, bool]:
        """The reason to stop, and whether the file does not know yet how late it is."""
        with self.connect() as conn:
            conn.execute("BEGIN")
            tx = Transaction(conn, "poll", None)
            halted, last = conn.execute("SELECT halted, last_time FROM control").fetchone()
            tx.now, seen = self._look()  # After the read, or a decision in between would look like a clock gone back.
            late = seen > last
            try:
                if halted:
                    raise Denied("emergency_halt")
                if tx.now < max(last, seen):
                    raise Denied("clock_moved_backwards")
                for identity in grant_digests:
                    tx.live_grant(identity, record=False)
            except Denied as error:
                return error.code, late
        return None, late

    # Read-only views for operators.

    def status(self) -> dict[str, Any]:
        with self.connect() as conn:
            epoch, halted, sequence, last, unbudgeted = conn.execute(
                "SELECT epoch, halted, halt_seq, last_time, unbudgeted FROM control"
            ).fetchone()
        return {
            "epoch": epoch,
            "halted": bool(halted),
            "halt_seq": sequence,
            "last_time": last,
            "unbudgeted_denials": unbudgeted,
        }

    def grant_states(self) -> dict[str, bool]:
        """Every registered grant, and whether it is revoked."""
        with self.connect() as conn:
            return {row[0]: bool(row[1]) for row in conn.execute("SELECT digest, revoked FROM grants")}

    def audit_records(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT digest, body FROM audit ORDER BY seq").fetchall()
        return [{**json.loads(body), "digest": identity} for identity, body in rows]

    def verify_audit(self, expected_head: str | None = None, *, minimum_time: int | None = None) -> str | None:
        """Check the chain and projections, including any independently retained head and authority time."""
        with _naming_damage(), self.connect() as conn:
            conn.execute("BEGIN")
            return verify(conn, expected_head, minimum_time=minimum_time)

    def audit_checkpoint(self, expected_head: str | None = None, *, minimum_time: int | None = None) -> AuditCheckpoint:
        """Verify and read both values from the same SQLite snapshot."""
        with _naming_damage(), self.connect() as conn:
            conn.execute("BEGIN")
            head = verify(conn, expected_head, minimum_time=minimum_time)
            last_time = conn.execute("SELECT last_time FROM control").fetchone()[0]
            return AuditCheckpoint(head, last_time)


@contextmanager
def _naming_damage() -> Iterator[None]:
    """A file that SQLite cannot read as a database is a damaged ledger. One that is only busy is not."""
    try:
        yield
    except sqlite3.DatabaseError as error:
        if passing(error):
            raise
        raise Denied("ledger_integrity_failed") from None


def _raise_floor(conn: sqlite3.Connection, seen: int) -> int:
    """Authority time, after somebody saw this time. One statement, so two processes cannot lower it."""
    conn.execute("UPDATE control SET last_time = ? WHERE last_time < ?", (seen, seen))
    return int(conn.execute("SELECT last_time FROM control").fetchone()[0])


def _names_floor(conn: sqlite3.Connection) -> bool:
    """Whether the newest row was written by a version that keeps the time of refusals. An empty chain has lost none."""
    row = conn.execute("SELECT body FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    return row is None or json.loads(row[0]).get("floor") is not None


class Transaction:
    def __init__(self, conn: sqlite3.Connection, operation: str, actor: str | None) -> None:
        self.conn, self.operation, self.actor = conn, operation, actor
        self.now = 0
        self.valid_until: int | None = None
        self.resource: str | None = None
        self.task: str | None = None
        self.grant_digest: str | None = None
        self.charge: str | None = None  # grant whose call budget a denial also spends
        self.binds: str | None = None  # digest of the approval or ticket that this decision made or used
        self.amount: int | None = None  # bytes read or proposed, or the least epoch that a halt asked for

    def epoch(self) -> int:
        return int(self.conn.execute("SELECT epoch FROM control").fetchone()[0])

    def live_grant(self, identity: str, *, record: bool = True) -> Grant:
        row = self.conn.execute("SELECT body, revoked FROM grants WHERE digest = ?", (identity,)).fetchone()
        if row is None:
            raise Denied("grant_unknown")
        if hashlib.sha256(row[0]).hexdigest() != identity:
            raise Denied("ledger_integrity_failed")
        grant = Grant.model_validate_json(row[0])
        if record:
            self.grant_digest, self.task = identity, grant.task_id
        if row[1]:
            raise Denied("grant_revoked")
        if grant.policy_epoch != self.epoch():
            raise Denied("grant_stale_epoch")
        if self.now < seconds(grant.not_before):
            raise Denied("grant_not_yet_valid")
        self.limit_until(seconds(grant.expires_at), "grant_expired")
        return grant

    def limit_until(self, deadline: int, reason: str) -> None:
        if self.now >= deadline:
            raise Denied(reason)
        self.valid_until = deadline if self.valid_until is None else min(self.valid_until, deadline)

    def candidate(self, identity: str, grant: Grant) -> dict[str, Any]:
        """The exact proposed change: base, paths, and before and after digests."""
        rows = self.conn.execute(
            "SELECT path, content, before_sha256 FROM proposals WHERE grant_digest = ? ORDER BY path", (identity,)
        )
        files = [
            {
                "path": path,
                "before_sha256": before,
                "after_sha256": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
            }
            for path, content, before in rows
        ]
        return {
            "contract": "gefi.model.candidate.v1",
            "task_digest": grant.task_digest,
            "repo": grant.repo,
            "base_sha": grant.base_sha,
            "files": files,
        }

    def new_ticket(self, body: dict[str, Any], expires_at: int) -> str:
        ticket_id = secrets.token_hex(32)
        body = {**body, "ticket_id": ticket_id}
        self.binds = digest(body)
        self.conn.execute(
            "INSERT INTO tickets (ticket_id, grant_digest, body, expires_at) VALUES (?, ?, ?, ?)",
            (ticket_id, body["grant_digest"], canonical_bytes(body), expires_at),
        )
        return ticket_id

    def record_denial(self, code: str) -> None:
        if self.charge is not None:
            self.conn.execute("UPDATE grants SET calls = calls + 1 WHERE digest = ?", (self.charge,))
        else:  # Refusals nobody pays for could fill the disk, so rows stop at a cap while the count goes on.
            self.conn.execute("UPDATE control SET unbudgeted = unbudgeted + 1")
            if self.conn.execute("SELECT unbudgeted FROM control").fetchone()[0] > MAX_UNBUDGETED_ROWS:
                return
        self.append("denied", code)

    def append(self, outcome: str, reason: str | None) -> None:
        last = self.conn.execute("SELECT seq, digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone() or (0, None)
        allowed = outcome == "allowed"
        body = {
            "contract": AUDIT,
            "seq": last[0] + 1,
            "previous": last[1],
            "at": self.now,
            "operation": self.operation,
            "actor": self.actor,
            "task_id": self.task,
            "grant_digest": self.grant_digest,
            "resource": self.resource,
            "outcome": outcome,
            "reason": reason,
            "binds": self.binds if allowed else None,
            "amount": self.amount if allowed else None,
            "floor": int(self.conn.execute("SELECT last_time FROM control").fetchone()[0]),
        }
        self.conn.execute("INSERT INTO audit VALUES (?, ?, ?)", (body["seq"], digest(body), canonical_bytes(body)))


def _objects(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return conn.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name").fetchall()


def _expected_objects() -> list[tuple[str, str]]:
    with closing(sqlite3.connect(":memory:")) as conn:
        for statement in _statements(_SCHEMA):
            conn.execute(statement)
        return _objects(conn)


def _statements(script: str) -> Iterator[str]:
    """Split the fixed schema into statements, keeping trigger bodies whole."""
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""

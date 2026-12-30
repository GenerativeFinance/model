"""Replays the audit chain of the authority ledger and compares the other tables with it.

It reads every row each time, one after the other, and keeps no row. Memory grows with the number of grants, approvals
and tickets, and not with refusals or reads. Nothing is taken from an earlier run: a cache beside the ledger could be
edited together with it.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from typing import Any

from gefi_model.canonical import digest
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied, seconds

CHARGED = {"invoke", "repo_read", "patch_propose", "test_execute", "candidate", "replace_candidate"}
_BEFORE_THE_CHARGE = {
    "grant_revoked", "grant_stale_epoch", "grant_not_yet_valid", "grant_expired", "principal_mismatch",
    "call_budget_exhausted",
}  # fmt: skip
_OUT_OF_REACH = {
    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_NOMEM, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_FULL, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_AUTH, sqlite3.SQLITE_INTERRUPT,
}  # fmt: skip
_NAMED = {"record_approval": 0, "test_execute": 1, "redeem_ticket": 2}
_MAX_ROW_BYTES = 256 * 1024  # Grants can contain two lists of up to 128 bounded paths. Proposals are not read here.
_encode = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode


def verify(conn: sqlite3.Connection, expected_head: str | None, *, minimum_time: int | None = None) -> str | None:
    """The head of the chain, or a refusal. Call it inside one transaction, so that no writer comes in between."""
    if minimum_time is not None and (type(minimum_time) is not int or minimum_time < 0):
        raise Denied("ledger_integrity_failed")
    chain = _Chain(expected_head)
    limit = sqlite3.SQLITE_LIMIT_LENGTH
    previous = conn.setlimit(limit, min(conn.getlimit(limit), _MAX_ROW_BYTES))
    try:
        for row in conn.execute("SELECT seq, digest, body FROM audit ORDER BY seq"):
            chain.add(*row)
        if not chain.agrees(conn, minimum_time):
            raise Denied("ledger_integrity_failed")
    except sqlite3.DatabaseError as error:
        if passing(error):
            raise
        raise Denied("ledger_integrity_failed") from None
    except (ContractError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Denied("ledger_integrity_failed") from None
    finally:
        conn.setlimit(limit, previous)
    if not chain.seen:
        raise Denied("ledger_integrity_failed")
    return chain.head


def passing(error: sqlite3.DatabaseError) -> bool:
    """Whether the file was busy or out of reach. That says nothing about its content, and may be over soon."""
    return error.sqlite_errorcode & 0xFF in _OUT_OF_REACH if hasattr(error, "sqlite_errorcode") else False


def _no_float(text: str) -> Any:
    raise ValueError(text)


_decode = json.JSONDecoder(parse_float=_no_float, parse_constant=_no_float).decode


class _Spent:
    """What the chain says about one grant."""

    __slots__ = ("calls", "counts", "names", "proposal", "read", "registered", "revoked")

    def __init__(self) -> None:
        self.registered = self.revoked = False
        self.calls = self.read = self.proposal = 0
        self.counts = [0, 0, 0]  # approvals, tickets, redeemed tickets
        self.names: list[set[bytes] | None] = [None, None, None]


class _Chain:
    def __init__(self, expected_head: str | None) -> None:
        self.head: str | None = None
        self.seen, self._expected, self._rows = expected_head is None, expected_head, 0
        self._stopped, self._stops, self._epoch, self._last = True, 1, 1, 0  # A new ledger begins halted.
        self._grants: dict[str, _Spent] = {}
        self._unbudgeted = 0

    def add(self, number: int, identity: str, raw: bytes) -> None:
        """One row. Its digest must be the digest of its bytes, and they the only ones that its content can have."""
        self._rows += 1
        event = _decode(raw.decode())
        if (
            not number == event["seq"] == self._rows
            or event["previous"] != self.head
            or hashlib.sha256(raw).hexdigest() != identity
            or _encode(event).encode() != raw
        ):
            raise Denied("ledger_integrity_failed")
        self.head = identity
        self.seen = self.seen or identity == self._expected
        self._count(event)

    def _count(self, event: dict[str, Any]) -> None:
        """Events from before `floor`, `binds` and `amount` name none. The rows they made are counted all the same.

        Every row names the time floor after its decision. Floors never go down. Rows from before that say so only when
        they allowed something, because a refusal lost its time then.
        """
        operation, grant, at = event["operation"], event["grant_digest"], event["at"]
        if (floor := event.get("floor")) is not None:
            wrong_clock = event["reason"] == "clock_moved_backwards"
            if floor < self._last or at > floor or (at < floor and not wrong_clock):
                raise Denied("ledger_integrity_failed")
            self._last = floor
        if event["outcome"] != "allowed":
            if grant is not None and operation in CHARGED and event["reason"] not in _BEFORE_THE_CHARGE:
                self._spent(grant).calls += 1
            else:
                self._unbudgeted += 1
            return
        self._last = max(self._last, at)
        amount = event.get("amount") or 0
        if operation == "engage_halt":
            self._stops += not self._stopped
            self._stopped, self._epoch = True, max(self._epoch, amount)
        elif operation == "release_halt":
            self._stopped, self._epoch = False, self._epoch + 1
        elif grant is not None:
            spent = self._spent(grant)
            spent.calls += operation in CHARGED
            if operation == "repo_read":
                spent.read += amount
            else:
                spent.proposal += amount
            spent.registered |= operation == "register_grant"
            spent.revoked |= operation == "revoke_grant"
            if (kind := _NAMED.get(operation)) is not None:
                spent.counts[kind] += 1
                if event.get("binds"):
                    name, names = _packed(event["binds"]), spent.names[kind]
                    if names is None:
                        names = spent.names[kind] = set()
                    if name in names:  # Two events made or used the same one.
                        raise Denied("ledger_integrity_failed")
                    names.add(name)

    def _spent(self, grant: str) -> _Spent:
        if (found := self._grants.get(grant)) is None:
            found = self._grants[grant] = _Spent()
        return found

    def agrees(self, conn: sqlite3.Connection, minimum_time: int | None) -> bool:
        """Whether the tables say what the chain says. The chain is whole also after somebody set an approval to unused.

        What a grant has spent may be more than its events show, never less. Grants that `block_grants` revoked are in
        the trust register. The control row is not below the last floor.
        """
        halted, sequence, epoch, time, unbudgeted = conn.execute(
            "SELECT halted, halt_seq, epoch, last_time, unbudgeted FROM control"
        ).fetchone()
        if (
            halted not in (0, 1)
            or (bool(halted), sequence) != (self._stopped, self._stops)
            or epoch < self._epoch
            or type(time) is not int
            or time < max(self._last, minimum_time or 0)
            or unbudgeted < self._unbudgeted
        ):
            return False
        ends: dict[str, int] = {}
        for grant, grant_id, raw, revoked, *columns in conn.execute(
            "SELECT digest, grant_id, body, revoked, calls, read_bytes, proposal_bytes FROM grants"
        ):
            spent = self._grants.get(grant)
            if spent is None or not spent.registered or (spent.revoked and not revoked) or revoked not in (0, 1):
                return False
            if hashlib.sha256(raw).hexdigest() != grant:
                return False
            body = json.loads(raw)
            if body["grant_id"] != grant_id or any(
                column < least for column, least in zip(columns, _least(spent), strict=True)
            ):
                return False
            ends[grant] = seconds(body["expires_at"])
        if sum(spent.registered for spent in self._grants.values()) != len(ends):
            return False
        used: set[tuple[str, str]] = set()
        for grant, kind, name, spends in _made(conn, ends, used):
            spent = self._grants[grant]
            spent.counts[kind] -= 1
            if (names := spent.names[kind]) is not None:
                names.discard(bytes.fromhex(name))
            if spends is not None:  # Each ticket spent one approval, and nothing else spends one.
                used.remove((grant, spends))  # It raises when that approval is not spent, or was spent by another one.
        return not used and not any(any(spent.counts) or any(spent.names) for spent in self._grants.values())


def _least(spent: _Spent) -> tuple[int, int, int]:
    return spent.calls, spent.read, spent.proposal


def _made(
    conn: sqlite3.Connection, ends: dict[str, int], used: set[tuple[str, str]]
) -> Iterator[tuple[str, int, str, str | None]]:
    """Each approval, each ticket and each redeemed ticket: its grant, its kind, its digest and the approval it spent.

    One pass over each table. A row that does not fit its own body raises.
    """
    for name, grant, subject, reviewer, raw, expires, consumed in conn.execute(
        "SELECT approval_id, grant_digest, subject_digest, reviewer, body, expires_at, consumed FROM approvals"
    ):
        body = json.loads(raw)
        until = min(seconds(body["expires_at"]), ends[grant])
        if (name, grant, subject, expires) != (
            body["approval_id"], body["grant_digest"], body["subject_digest"], until,
        ):  # fmt: skip
            raise Denied("ledger_integrity_failed")
        if consumed:
            used.add((grant, name))
        yield grant, 0, approved(reviewer, body), None
    for name, grant, raw, expires, taken in conn.execute(
        "SELECT ticket_id, grant_digest, body, expires_at, redeemed FROM tickets"
    ):
        body = json.loads(raw)
        if (name, grant, expires) != (body["ticket_id"], body["grant_digest"], body["expires_at"]):
            raise Denied("ledger_integrity_failed")
        identity = digest(body)
        yield grant, 1, identity, body["approval_id"]
        if taken:
            yield grant, 2, identity, None


def _packed(name: str) -> bytes:
    """A digest in half the memory. It has one spelling, although `fromhex` reads capitals and spaces as well."""
    packed = bytes.fromhex(name)
    if packed.hex() != name:
        raise ValueError(name)
    return packed


def approved(reviewer: str, approval: dict[str, Any]) -> str:
    """What an event names when it records an approval."""
    return digest({"reviewer": reviewer, "approval": approval})

"""The verifier of the authority ledger from before #183, unchanged. The present one is compared with it.

It holds the whole chain in memory and reads two tables again for each grant, so it is slow and easy to follow.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from gefi_model.canonical import digest
from gefi_model.policy.common import Denied, seconds


def verify(path: Path, expected_head: str | None = None) -> str | None:
    previous: str | None = None
    heads: set[str] = set()
    try:
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("BEGIN")
            bodies = []
            for number, (identity, raw) in enumerate(
                conn.execute("SELECT digest, body FROM audit ORDER BY seq").fetchall(), 1
            ):
                body = json.loads(raw)
                if body["seq"] != number or body["previous"] != previous or digest(body) != identity:
                    raise Denied("ledger_integrity_failed")
                previous = str(identity)
                heads.add(previous)
                bodies.append(body)
            if not _agrees(conn, bodies):
                raise Denied("ledger_integrity_failed")
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError):
        raise Denied("ledger_integrity_failed") from None
    if expected_head is not None and expected_head not in heads:
        raise Denied("ledger_integrity_failed")
    return previous


def _agrees(conn: sqlite3.Connection, events: list[dict[str, Any]]) -> bool:
    """Whether the tables say what the chain says. Every chain is whole after somebody set an approval back to unused.

    What a grant has spent may be more than its events show, never less. Events from before `binds` and `amount` name no
    approval, ticket or number of bytes. For those the rows are counted. Grants that `block_grants` revoked are in the
    trust register.

    Every row names the time floor after its decision. Floors never go down, and the control row is not below the last
    one. Rows from before that say so only when they allowed something, because a refusal lost its time then.
    """
    stopped, stops, epoch, last = True, 1, 1, 0  # A new ledger begins halted.
    counts: Counter[tuple[str, str]] = Counter()
    named: dict[tuple[str, str], list[str]] = {}
    spent: Counter[tuple[str, str]] = Counter()
    for event in events:
        operation, grant = event["operation"], event["grant_digest"]
        if (floor := event.get("floor")) is not None:
            wrong_clock = event["reason"] == "clock_moved_backwards"
            if floor < last or (event["at"] > floor or (event["at"] < floor and not wrong_clock)):
                return False
            last = floor
        if event["outcome"] != "allowed":
            if grant is not None and operation in _CHARGED and event["reason"] not in _BEFORE_THE_CHARGE:
                spent["calls", grant] += 1
            continue
        last = max(last, event["at"])
        amount = event.get("amount") or 0
        if operation == "engage_halt":
            stopped, stops, epoch = True, stops + (not stopped), max(epoch, amount)
        elif operation == "release_halt":
            stopped, epoch = False, epoch + 1
        elif grant is not None:
            counts[operation, grant] += 1
            spent["calls", grant] += operation in _CHARGED
            spent["read" if operation == "repo_read" else "proposal", grant] += amount
            if event.get("binds"):
                named.setdefault((operation, grant), []).append(event["binds"])
    halted, sequence, now_epoch, time = conn.execute(
        "SELECT halted, halt_seq, epoch, last_time FROM control"
    ).fetchone()
    if (bool(halted), sequence) != (stopped, stops) or now_epoch < epoch or time < last:
        return False
    known = {
        row[0]: row[1:] for row in conn.execute("SELECT digest, revoked, calls, read_bytes, proposal_bytes FROM grants")
    }
    if known.keys() != {grant for operation, grant in counts if operation == "register_grant"}:
        return False
    for grant, (revoked, *columns) in known.items():
        least = [spent[kind, grant] for kind in ("calls", "read", "proposal")]
        if (counts["revoke_grant", grant] and not revoked) or any(
            column < number for column, number in zip(columns, least, strict=True)
        ):
            return False
        approvals, used = _approvals(conn, grant)
        tickets, redeemed, released = _tickets(conn, grant)
        if used != released:  # Each ticket spent one approval, and nothing else spends one.
            return False
        for operation, rows in (
            ("record_approval", approvals),
            ("test_execute", tickets),
            ("redeem_ticket", redeemed),
        ):
            names = named.get((operation, grant), [])
            if len(rows) != counts[operation, grant] or Counter(names) - Counter(rows):
                return False
    return True


def _approved(reviewer: str, approval: dict[str, Any]) -> str:
    return digest({"reviewer": reviewer, "approval": approval})


def _approvals(conn: sqlite3.Connection, grant: str) -> tuple[list[str], list[str]]:
    """The digest of every approval of a grant, and the names of those that are spent."""
    found: list[str] = []
    used: list[str] = []
    rows = conn.execute(
        "SELECT a.approval_id, a.subject_digest, a.reviewer, a.body, a.expires_at, a.consumed, g.body FROM approvals a"
        " JOIN grants g ON g.digest = a.grant_digest WHERE a.grant_digest = ?",
        (grant,),
    )
    for name, subject, reviewer, raw, expires, consumed, about in rows:
        body, limits = json.loads(raw), json.loads(about)
        until = min(seconds(body["expires_at"]), seconds(limits["expires_at"]))
        if (name, grant, subject, expires) != (
            body["approval_id"], body["grant_digest"], body["subject_digest"], until,
        ):  # fmt: skip
            return ["not whole"], used
        found.append(_approved(reviewer, body))
        if consumed:
            used.append(name)
    return found, sorted(used)


def _tickets(conn: sqlite3.Connection, grant: str) -> tuple[list[str], list[str], list[str]]:
    """The digest of every ticket of a grant, of those that were redeemed, and the approvals that they spent."""
    found: list[str] = []
    redeemed: list[str] = []
    released: list[str] = []
    rows = conn.execute("SELECT ticket_id, body, expires_at, redeemed FROM tickets WHERE grant_digest = ?", (grant,))
    for name, raw, expires, taken in rows:
        body = json.loads(raw)
        if (name, grant, expires) != (body["ticket_id"], body["grant_digest"], body["expires_at"]):
            return ["not whole"], redeemed, released
        found.append(digest(body))
        released.append(body["approval_id"])
        if taken:
            redeemed.append(found[-1])
    return found, redeemed, sorted(released)


_CHARGED = {"invoke", "repo_read", "patch_propose", "test_execute", "candidate", "replace_candidate"}
_BEFORE_THE_CHARGE = {
    "grant_revoked", "grant_stale_epoch", "grant_not_yet_valid", "grant_expired", "principal_mismatch",
    "call_budget_exhausted",
}  # fmt: skip

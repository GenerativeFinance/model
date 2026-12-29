"""The replay of the authority ledger keeps no row, and refuses whatever the one before it refused (#183)."""

from __future__ import annotations

import json
import multiprocessing
import os
import random
import re
import signal
import sqlite3
import threading
import time
import tracemalloc
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from isolation import reference_replay
from isolation.audit_load import make
from isolation.world import COMMANDS, KEYS, NOW, World

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.errors import GefiModelError
from gefi_model.ops.backup import attempt
from gefi_model.policy.common import Denied
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.replay import verify
from gefi_model.policy.signing import Keyring

Rows = list[dict[str, Any]]


@pytest.fixture(scope="module")
def whole(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return make(tmp_path_factory.mktemp("whole") / "ledger", 400).read_bytes()


@pytest.fixture
def path(tmp_path: Path, whole: bytes) -> Path:
    (tmp_path / "ledger.sqlite3").touch(0o600)
    (tmp_path / "ledger.sqlite3").write_bytes(whole)
    return tmp_path / "ledger.sqlite3"


def answers(path: Path, head: str | None = None) -> tuple[str | None, str | None]:
    """What the old and the present replay say: a head, or that they refuse."""

    def ask(call: Callable[[], str | None]) -> str | None:
        try:
            return call()
        except (GefiModelError, sqlite3.DatabaseError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return "refused"

    def present() -> str | None:
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("BEGIN")
            try:
                return verify(conn, head)
            except Denied as error:  # Nothing else ever leaves it.
                return "refused" if error.code == "ledger_integrity_failed" else error.code

    return ask(lambda: reference_replay.verify(path, head)), present()


def edit(path: Path, *statements: str, values: tuple[object, ...] = ()) -> None:
    """Edits the file as somebody with access to it could: without triggers and without foreign keys."""
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
            conn.execute(f"DROP TRIGGER {name}")
        for statement in statements:
            assert conn.execute(statement, values).rowcount > 0, statement


def rechain(path: Path, change: Callable[[Rows], Rows | None]) -> None:
    """Changes events and then makes the chain whole again."""
    with closing(sqlite3.connect(path)) as conn:
        rows = [json.loads(raw) for (raw,) in conn.execute("SELECT body FROM audit ORDER BY seq")]
    rows = change(rows) or rows
    edit(path, "DELETE FROM audit")
    previous = None
    with closing(sqlite3.connect(path)) as conn:
        for number, row in enumerate(rows, 1):
            row |= {"seq": number, "previous": previous}
            previous = digest(row)
            conn.execute("INSERT INTO audit VALUES (?, ?, ?)", (number, previous, canonical_bytes(row)))
        conn.commit()


def of(rows: Rows, operation: str, outcome: str = "allowed") -> dict[str, Any]:
    return next(row for row in rows if (row["operation"], row["outcome"]) == (operation, outcome))


def without(operation: str, outcome: str = "allowed") -> Callable[[Rows], Rows]:
    return lambda rows: [row for row in rows if row is not of(rows, operation, outcome)]


def twice(operation: str) -> Callable[[Rows], None]:
    return lambda rows: rows.append(_at_end(rows, of(rows, operation)))


def test_a_whole_ledger_gives_the_same_head_and_every_earlier_head_is_known(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        heads = [row[0] for row in conn.execute("SELECT digest FROM audit ORDER BY seq")]
    assert answers(path) == (heads[-1], heads[-1])
    for head in (heads[0], heads[len(heads) // 2], heads[-1]):
        assert answers(path, head) == (heads[-1], heads[-1])
    assert answers(path, "0" * 64) == ("refused", "refused")
    assert answers(path, "") == ("refused", "refused")


def test_an_empty_ledger_has_no_head(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "new.sqlite3", Keyring(KEYS), clock=lambda: NOW)
    assert answers(ledger.path) == (None, None)
    assert answers(ledger.path, "0" * 64) == ("refused", "refused")


def test_a_cut_tail_needs_the_head_from_outside(path: Path) -> None:
    """Without that head, nothing shows that a whole earlier state was put back."""
    with closing(sqlite3.connect(path)) as conn:
        head = conn.execute("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone()[0]
        reads = conn.execute("SELECT seq, body FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert json.loads(reads[1])["operation"] in ("repo_read", "revoke_grant")
    edit(path, "DELETE FROM audit WHERE seq = (SELECT max(seq) FROM audit WHERE seq > 1)")
    old, new = answers(path)
    assert old == new
    assert answers(path, head) == ("refused", "refused")


EDITS: dict[str, tuple[str, ...]] = {
    "edited row": ("UPDATE audit SET body = replace(body, 'agent-1', 'agent-2') WHERE seq = 9",),
    "row in the middle gone": ("DELETE FROM audit WHERE seq = 40",),
    "first row gone": ("DELETE FROM audit WHERE seq = 1",),
    "damaged digest": ("UPDATE audit SET digest = '0' || substr(digest, 2) || 'x' WHERE seq = 9",),
    "body that is no JSON": ("UPDATE audit SET body = x'7b' WHERE seq = 9",),
    "body that is no UTF-8": ("UPDATE audit SET body = x'ff' WHERE seq = 9",),
    "body that is nothing": ("UPDATE audit SET body = x'6e756c6c' WHERE seq = 9",),
    "approval whose end is no time": (
        """UPDATE approvals SET body = replace(body, '"expires_at":"2', '"expires_at":"x')""",
    ),
    "approval that is no object": ("UPDATE approvals SET body = x'5b5d'",),
    "approval nested too deep": ("UPDATE approvals SET body = CAST(replace(hex(zeroblob(40000)), '0', '[') AS BLOB)",),
    "halt ended": ("UPDATE control SET halted = 1",),
    "halt number": ("UPDATE control SET halt_seq = halt_seq - 1",),
    "lower epoch": ("UPDATE control SET epoch = epoch - 1",),
    "lower time": ("UPDATE control SET last_time = last_time - 1",),
    "revocation taken back": ("UPDATE grants SET revoked = 0 WHERE revoked = 1",),
    "calls given back": ("UPDATE grants SET calls = calls - 1",),
    "bytes given back": ("UPDATE grants SET read_bytes = read_bytes - 1",),
    "proposal bytes given back": ("UPDATE grants SET proposal_bytes = proposal_bytes - 1",),
    "grant gone": ("DELETE FROM grants WHERE digest = (SELECT min(digest) FROM grants)",),
    "grant exchanged": (
        "UPDATE grants SET digest = 'f' || substr(digest, 2) WHERE digest = (SELECT min(digest) FROM grants)",
    ),
    "approval usable again": ("UPDATE approvals SET consumed = 0 WHERE approval_id = 'approval-3'",),
    "approval gone": ("DELETE FROM approvals WHERE approval_id = 'approval-3'",),
    "approval of another reviewer": ("UPDATE approvals SET reviewer = 'reviewer-2' WHERE approval_id = 'approval-3'",),
    "approval that ends later": ("UPDATE approvals SET expires_at = expires_at + 1 WHERE approval_id = 'approval-3'",),
    "approval of another subject": ("UPDATE approvals SET subject_digest = 'x' WHERE approval_id = 'approval-3'",),
    "approvals exchanged": (
        "UPDATE approvals SET grant_digest = (SELECT max(digest) FROM grants) WHERE approval_id = 'approval-3'",
    ),
    "ticket usable again": ("UPDATE tickets SET redeemed = 0 WHERE ticket_id = (SELECT min(ticket_id) FROM tickets)",),
    "ticket gone": ("DELETE FROM tickets WHERE ticket_id = (SELECT min(ticket_id) FROM tickets)",),
    "ticket that ends later": ("UPDATE tickets SET expires_at = expires_at + 1",),
    "ticket with another body": ("UPDATE tickets SET body = replace(body, 'unit-tests', 'lint')",),
    "ticket twice": (
        "INSERT INTO tickets SELECT 'f' || substr(ticket_id, 2), grant_digest, replace(body, ticket_id, 'f' ||"
        " substr(ticket_id, 2)), expires_at, 0 FROM tickets WHERE ticket_id < 'f' LIMIT 1",
    ),
    "table gone": ("ALTER TABLE tickets RENAME TO other",),
}  # fmt: skip


@pytest.mark.parametrize("name", EDITS)
def test_an_edit_to_the_file_is_refused_as_before(path: Path, name: str) -> None:
    if name == "table gone":
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(EDITS[name][0])
    else:
        edit(path, *EDITS[name])
    assert answers(path) == ("refused", "refused")


def _at_end(rows: Rows, row: dict[str, Any]) -> dict[str, Any]:
    return row | {"at": rows[-1]["floor"], "floor": rows[-1]["floor"]}


def _big(rows: Rows) -> str:
    return str(of(rows, "test_execute")["binds"]).upper()


CHAINS: dict[str, Callable[[Rows], Rows | None]] = {
    "no registration": without("register_grant"),
    "no approval": without("record_approval"),
    "no ticket": without("test_execute"),
    "no redemption": without("redeem_ticket"),
    "ticket redeemed twice": twice("redeem_ticket"),
    "approval recorded twice": twice("record_approval"),
    "ticket made twice": twice("test_execute"),
    "more reads than calls": lambda rows: [*rows, *([_at_end(rows, of(rows, "repo_read"))] * 30)],
    "another ticket named": lambda rows: of(rows, "redeem_ticket").update(binds="0" * 64),
    "name that is no digest": lambda rows: of(rows, "redeem_ticket").update(binds="reviewer"),
    "name in other letters": lambda rows: of(rows, "test_execute").update(binds=_big(rows)),
    "more bytes": lambda rows: of(rows, "repo_read").update(amount=100_000),
    "a halt more": lambda rows: rows[-1].update(operation="engage_halt", outcome="allowed", reason=None),
    "a grant that nobody knows": lambda rows: of(rows, "register_grant").update(grant_digest="0" * 64),
    "no operation": lambda rows: rows[5].update(operation=None),
}  # fmt: skip


@pytest.mark.parametrize("name", CHAINS)
def test_a_chain_that_was_made_whole_again_is_refused_as_before(path: Path, name: str) -> None:
    rechain(path, lambda _: None)
    old, new = answers(path)
    assert old == new != "refused"
    rechain(path, CHAINS[name])
    assert answers(path) == ("refused", "refused")


def _last(path: Path, change: Callable[[bytes], bytes]) -> None:
    """Changes the bytes of the newest row and gives it the digest of its new bytes. No later row contradicts that."""
    with closing(sqlite3.connect(path)) as conn:
        seq, raw = conn.execute("SELECT seq, body FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    raw = change(raw)
    edit(path, f"UPDATE audit SET body = ?, digest = ? WHERE seq = {seq}", values=(raw, sha256_hex(raw)))  # noqa: S608


@pytest.mark.parametrize(
    "change",
    [
        lambda raw: raw + b" ",
        lambda raw: raw.replace(b'"amount":', b'"amount":0,"amount":', 1),
        lambda raw: re.sub(rb'"amount":[^,]*', b'"amount":1.5', raw),
        lambda raw: re.sub(rb'"amount":[^,]*', b'"amount":NaN', raw),
        lambda raw: re.sub(rb'"seq":\d+', b'"seq":7', raw),
        lambda raw: re.sub(rb'"previous":"[^"]*"', b'"previous":null', raw),
    ],
    ids=["space", "a name twice", "fraction", "no number", "another number", "no predecessor"],
)
def test_a_row_that_fits_its_digest_must_still_have_the_one_form_and_place(
    path: Path, change: Callable[[bytes], bytes]
) -> None:
    _last(path, lambda raw: raw)
    old, new = answers(path)
    assert old == new != "refused"
    _last(path, change)
    assert answers(path) == ("refused", "refused")


def test_the_number_of_a_row_is_also_the_number_beside_it(path: Path) -> None:
    """The old replay read the number in the row only."""
    edit(path, "UPDATE audit SET seq = -seq", "UPDATE audit SET seq = 1 - seq")
    old, new = answers(path)
    assert (old == "refused", new) == (False, "refused")


@pytest.fixture
def two(tmp_path: Path) -> World:
    """A grant with two approvals and two tickets, one whose approval is not used, and one that is new."""
    world = World(tmp_path)
    world.start()
    bodies = [world.grant_body() | {"grant_id": f"grant-{n}"} for n in range(3)]
    for body in bodies:
        body["limits"] = body["limits"] | {"proposal_files": 3}
    first, second, _ = (world.register(body) for body in bodies)
    for number, content in enumerate(("print(2)\n", "print(3)\n")):
        world.invoke(first, "patch_propose", path="app/main.py", content=content)
        candidate = world.candidate(first)
        world.approve(world.approval_body(first, candidate) | {"approval_id": f"approval-{number}"})
        world.invoke(first, "test_execute", command="unit-tests", candidate_digest=candidate)
    world.invoke(second, "patch_propose", path="app/main.py", content="print(4)\n")
    world.approve(world.approval_body(second, world.candidate(second)) | {"approval_id": "approval-9"})
    world.ledger.verify_audit()
    return world


def same_name(operation: str) -> Callable[[Rows], None]:
    def change(rows: Rows) -> None:
        one, other = [row for row in rows if (row["operation"], row["outcome"]) == (operation, "allowed")][:2]
        other["binds"] = one["binds"]

    return change


@pytest.mark.parametrize("operation", ["record_approval", "test_execute"])
def test_two_events_cannot_name_the_same_approval_or_ticket(two: World, operation: str) -> None:
    rechain(two.path, same_name(operation))
    assert answers(two.path) == ("refused", "refused")


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM grants WHERE grant_id = 'grant-2'",
        "UPDATE approvals SET consumed = 1 WHERE approval_id = 'approval-9'",
        "UPDATE tickets SET body = CAST(replace(body, 'approval-0', 'approval-9') AS BLOB)",
    ],
    ids=["new grant gone", "spent without a ticket", "ticket of another approval"],
)
@pytest.mark.parametrize("named", [True, False], ids=["", "events of before names"])
def test_what_no_event_shows_is_refused_as_before(two: World, statement: str, named: bool) -> None:
    if not named:
        rechain(two.path, lambda rows: [row | {"binds": None} for row in rows])
    old, new = answers(two.path)
    assert old == new != "refused"
    edit(two.path, statement)
    assert answers(two.path) == ("refused", "refused")


def test_a_grant_body_must_still_match_its_stored_identity(path: Path) -> None:
    edit(path, "UPDATE grants SET body = CAST(replace(body, 'agent-1', 'agent-2') AS BLOB)")
    old, new = answers(path)
    assert old != "refused"
    assert new == "refused"


def test_an_unbudgeted_denial_count_cannot_drop_below_audited_refusals(tmp_path: Path) -> None:
    world = World(tmp_path)
    with pytest.raises(Denied, match="halt"):
        world.register()
    edit(world.path, "UPDATE control SET unbudgeted = 0")
    assert answers(world.path)[1] == "refused"


def test_a_large_corrupt_row_never_enters_python(path: Path) -> None:
    edit(path, "UPDATE audit SET body = zeroblob(4000000) WHERE seq = 2")
    with closing(sqlite3.connect(path)) as conn:
        original = conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
        conn.execute("BEGIN")
        tracemalloc.start()
        try:
            with pytest.raises(Denied, match="ledger_integrity_failed"):
                verify(conn, None)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == original
    assert peak < 512 * 1024


def test_one_content_has_one_form(path: Path) -> None:
    """The old replay looked at the content of a row only, and did not see that its bytes were others."""
    edit(path, "UPDATE audit SET body = CAST(body || ' ' AS BLOB) WHERE seq = 9")
    old, new = answers(path)
    assert (old == "refused", new) == (False, "refused")


@pytest.mark.parametrize("start", range(4))
def test_random_edits_are_never_judged_more_mildly(path: Path, whole: bytes, start: int) -> None:
    chance = random.Random(start)  # noqa: S311 (a fixed series)
    with closing(sqlite3.connect(path)) as conn:
        fields = [
            (table, column[1])
            for table in ("control", "grants", "approvals", "tickets", "audit")
            for column in conn.execute(f"PRAGMA table_info({table})")
        ]
    refused = 0
    for _ in range(60):
        path.write_bytes(whole)
        table, column = chance.choice(fields)
        with closing(sqlite3.connect(path, isolation_level=None)) as conn:
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
                conn.execute(f"DROP TRIGGER {name}")
            rows = [row[0] for row in conn.execute(f"SELECT rowid FROM {table}")]  # noqa: S608
            row = chance.choice(rows)
            value = conn.execute(f"SELECT {column} FROM {table} WHERE rowid = ?", (row,)).fetchone()[0]  # noqa: S608
            changed: object
            if isinstance(value, int):
                changed = value + chance.choice([-1, 1, 1000])
            elif isinstance(value, bytes):
                at = chance.randrange(len(value))
                changed = value[:at] + bytes([value[at] ^ (1 << chance.randrange(8))]) + value[at + 1 :]
            else:
                at = chance.randrange(len(value))
                changed = value[:at] + chance.choice("0aZ") + value[at + 1 :]
            try:
                conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (changed, row))  # noqa: S608
            except sqlite3.IntegrityError:
                continue
        old, new = answers(path)
        assert new == "refused" if old == "refused" else new in (old, "refused"), (table, column, value, changed)
        refused += new == "refused"
    assert refused > 20


def test_the_number_of_queries_does_not_grow(tmp_path: Path) -> None:
    """The old one asked for the approvals and tickets of each grant, and read both tables from the start each time."""
    counted = []
    for size in (50, 600):
        said: list[str] = []
        with closing(sqlite3.connect(make(tmp_path / str(size), size))) as conn:
            conn.set_trace_callback(said.append)
            conn.execute("BEGIN")
            verify(conn, None)
        counted.append(len(said))
    assert counted[0] == counted[1] <= 6


def test_refusals_and_reads_take_no_memory(path: Path) -> None:
    def add(rows: Rows) -> Rows:
        last = rows[-1]["floor"]
        body = of(rows, "repo_read", "denied") | {"at": last, "floor": last, "grant_digest": None}
        return [*rows, *(dict(body) for _ in range(20_000))]

    rechain(path, add)
    edit(path, "UPDATE control SET unbudgeted = unbudgeted + 20000")
    tracemalloc.start()
    try:
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("BEGIN")
            assert verify(conn, None)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000  # The rows alone have more than eight million bytes.


def _verify_for_ever(path: str) -> None:
    ledger = Ledger(Path(path), Keyring(KEYS), clock=lambda: NOW)
    while True:
        ledger.verify_audit()


def test_a_replay_that_is_killed_changes_nothing(path: Path) -> None:
    before = path.read_bytes()
    for _ in range(3):
        process = multiprocessing.get_context("spawn").Process(target=_verify_for_ever, args=(str(path),))
        process.start()
        time.sleep(0.6)
        assert process.pid is not None
        os.kill(process.pid, signal.SIGKILL)
        process.join()
    assert path.read_bytes() == before
    old, new = answers(path)
    assert old == new != "refused"


def test_writers_beside_a_replay_never_look_like_an_edit(path: Path) -> None:
    ledger = Ledger(path, Keyring(KEYS), clock=lambda: NOW + 10_000)
    done, wrong = threading.Event(), []

    def write() -> None:
        own = Ledger(path, Keyring(KEYS), clock=lambda: NOW + 10_000)
        while not done.is_set():
            own.engage_halt()
            try:
                own.redeem_ticket("0" * 64, command_digest=COMMANDS.get)
            except Denied as error:
                if error.code != "emergency_halt":
                    wrong.append(error.code)

    writers = [threading.Thread(target=write) for _ in range(2)]
    for writer in writers:
        writer.start()
    heads: list[str | None] = []
    try:
        for _ in range(40):
            heads.append(ledger.verify_audit(heads[-1] if heads else None))
    finally:
        done.set()
        for writer in writers:
            writer.join()
    assert wrong == []
    assert len(set(heads)) > 3
    old, new = answers(path, heads[0])
    assert old == new != "refused"


def test_a_file_that_no_longer_opens_is_a_refusal_like_any_other(tmp_path: Path) -> None:
    """The health check knows only refusals. A raw error of SQLite would end it."""
    world = World(tmp_path)
    world.start()
    raw = bytearray(world.ledger.path.read_bytes())
    raw[:32] = b"\0" * 32
    world.ledger.path.write_bytes(raw)
    with pytest.raises(Denied) as caught:
        world.ledger.verify_audit()
    assert caught.value.code == "ledger_integrity_failed"
    with pytest.raises(Denied) as caught:  # The next start says the same.
        world.open()
    assert caught.value.code == "ledger_integrity_failed"


def test_a_busy_file_is_not_called_damaged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Damage makes a person restore a backup. Another program that holds the file for long is no reason for that."""
    world = World(tmp_path)
    world.start()
    connect = sqlite3.connect
    monkeypatch.setattr(
        "gefi_model.policy.ledger.sqlite3.connect", lambda path, **how: connect(path, **(how | {"timeout": 0}))
    )
    with closing(connect(world.ledger.path)) as other:
        other.execute("BEGIN EXCLUSIVE")
        for look in (world.ledger.verify_audit, world.open):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                look()
        assert attempt("authority_audit", world.ledger.verify_audit).to_wire() == {
            "name": "authority_audit",
            "status": "unknown",
            "code": "check_failed_to_run",
        }
    assert attempt("authority_audit", world.ledger.verify_audit).status == "ok"

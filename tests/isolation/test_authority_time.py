"""Authority time never goes back (#182). A refusal undoes its work, and not the fact that it was this late."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from isolation.world import COMMANDS, KEYS, NOW, World, stamp

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.policy import ledger as module
from gefi_model.policy.common import Denied
from gefi_model.policy.ledger import ADOPT_TIME, MAX_UNBUDGETED_ROWS, UNTIMED, Ledger, Transaction
from gefi_model.policy.signing import Keyring

END = NOW + 3600  # the expiry of the grant


@pytest.fixture
def world(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.start()
    return world


def answer(call: Callable[[], object]) -> str:
    try:
        call()
    except Denied as error:
        return error.code
    return "allowed"


def read(world: World, grant: str) -> str:
    return answer(lambda: world.invoke(grant, "repo_read", path="docs/readme.md"))


def floor(world: World) -> int:
    return int(world.ledger.status()["last_time"]) - NOW


def calls(world: World, grant: str) -> int:
    with world.ledger.connect() as conn:
        return int(conn.execute("SELECT calls FROM grants WHERE digest = ?", (grant,)).fetchone()[0])


def unknown_ticket(world: World) -> str:
    return answer(lambda: world.ledger.redeem_ticket("0" * 64, command_digest=COMMANDS.get))


def crash(world: World) -> str:
    """A fault in the middle of a decision that would otherwise be allowed."""
    try:
        with world.ledger.decision("repo_read") as tx:
            tx.conn.execute("UPDATE grants SET read_bytes = 7")
            raise ZeroDivisionError
    except ZeroDivisionError:
        return "crash"


@pytest.mark.parametrize(
    ("look", "seen"),
    [
        (read, "grant_expired"),
        (lambda world, _: unknown_ticket(world), "ticket_unknown"),
        (lambda world, _: [unknown_ticket(world) for _ in range(MAX_UNBUDGETED_ROWS + 1)][-1], "ticket_unknown"),
        (lambda world, grant: world.ledger.still_authorized(grant), "grant_expired"),
        (lambda world, _: crash(world), "crash"),
        (lambda world, _: answer(lambda: world.halt_release(99)), "halt_release_invalid"),
    ],
    ids=["refused call", "refusal that nobody pays", "above the cap", "poll", "crash", "refused operator"],
)
def test_an_expired_grant_never_works_again(world: World, look: Callable[[World, str], str], seen: str) -> None:
    grant = world.register()
    assert read(world, grant) == "allowed"
    world.now = END
    assert look(world, grant) == seen
    assert floor(world) == 3600
    world.now = END - 1  # within the time of the grant, if one believes the clock
    assert read(world, grant) == "clock_moved_backwards"
    world.open()  # a restart
    assert read(world, grant) == "clock_moved_backwards"
    assert world.ledger.still_authorized(grant) == "clock_moved_backwards"
    world.now = END
    assert read(world, grant) == "grant_expired"
    world.ledger.verify_audit()


def test_a_valid_grant_works_up_to_its_last_second(world: World) -> None:
    grant = world.register()
    for world.now in (NOW, NOW + 1, NOW + 1, END - 1):
        assert read(world, grant) == "allowed"
        assert world.ledger.still_authorized(grant) is None
    world.open()
    assert read(world, grant) == "allowed"
    assert floor(world) == 3599
    world.now = END
    assert world.ledger.still_authorized(grant) == "grant_expired"


def test_a_ticket_does_not_outlive_a_poll_that_let_the_run_go_on(world: World) -> None:
    grant, candidate = world.ready_to_run()
    ticket = world.invoke(grant, "test_execute", command="unit-tests", candidate_digest=candidate)["ticket_id"]
    world.now += 900  # The ticket has ended and the grant has not.
    assert world.ledger.still_authorized(grant) is None
    world.now -= 890
    world.open()
    assert answer(lambda: world.ledger.redeem_ticket(ticket, command_digest=COMMANDS.get)) == "clock_moved_backwards"


@pytest.mark.parametrize("call", ["poll", "decision"])
def test_a_later_observation_only_blocks_work_that_has_not_finished(
    world: World, call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poll answers at its snapshot. A decision confirms the time again before it commits."""
    grant = world.register()
    first, second = threading.Event(), threading.Event()

    def clock() -> int:
        if threading.current_thread() is not slow:
            return NOW + 1
        first.set()
        second.wait(0.5)  # The other thread gets its turn here, if nothing keeps it out.
        return NOW

    if call == "decision":
        read_source = world.source.read

        def wait_for_poll(path: str, limit: int | None) -> bytes | None:
            assert second.wait(10)
            return read_source(path, limit)

        monkeypatch.setattr(world.source, "read", wait_for_poll)

    found: list[str | None] = []

    def work() -> None:
        found.append(world.ledger.still_authorized(grant) if call == "poll" else read(world, grant))

    def look() -> None:
        world.ledger.still_authorized(grant)
        second.set()

    slow = threading.Thread(target=work)
    world.ledger._clock = clock
    slow.start()
    first.wait(10)
    fast = threading.Thread(target=look)
    fast.start()
    slow.join()
    fast.join()
    assert found == [{"poll": None, "decision": "clock_moved_backwards"}[call]]
    # On a slow machine the file was busy for the fast thread, and then the next poll stores its time.
    assert world.ledger.still_authorized(grant) is None
    assert floor(world) == 1


@pytest.mark.parametrize("operation", ["repo_read", "patch_propose"])
def test_a_decision_that_crosses_expiry_commits_only_the_denial(
    world: World, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    grant = world.register()
    before = world.state()
    original = world.source.read

    def slow(path: str, limit: int | None) -> bytes | None:
        data = original(path, limit)
        world.now = END
        return data

    monkeypatch.setattr(world.source, "read", slow)
    args = {"path": "docs/readme.md"} if operation == "repo_read" else {"path": "app/main.py", "content": "x = 1"}
    assert answer(lambda: world.invoke(grant, operation, **args)) == "authority_expired_during_decision"
    assert world.state() == before
    assert calls(world, grant) == 1
    assert floor(world) == 3600
    world.now = END - 1
    world.open()
    assert read(world, grant) == "clock_moved_backwards"
    assert world.ledger.audit_records()[-2]["reason"] == "authority_expired_during_decision"


def test_a_checkpoint_also_protects_the_time_of_an_unlogged_observation(world: World) -> None:
    grant = world.register()
    initial = world.ledger.audit_checkpoint()
    world.now = END
    assert world.ledger.still_authorized(grant) == "grant_expired"
    noted = world.ledger.audit_checkpoint()
    assert noted.head == initial.head
    assert noted.last_time == END
    assert world.ledger.verify_audit(noted.head, minimum_time=noted.last_time) == noted.head

    with closing(sqlite3.connect(world.path)) as conn, conn:
        conn.execute("UPDATE control SET last_time = ?", (initial.last_time,))
    assert world.ledger.verify_audit(noted.head) == noted.head
    checked = answer(lambda: world.ledger.verify_audit(noted.head, minimum_time=noted.last_time))
    assert checked == "ledger_integrity_failed"


def test_a_refusal_undoes_its_work_and_is_paid_once(world: World) -> None:
    grant = world.register()
    before, paid = world.state(), calls(world, grant)
    world.now += 10
    refused = answer(lambda: world.invoke(grant, "repo_read", path="secrets/key.txt"))
    assert refused != "allowed"
    assert (world.state(), calls(world, grant), floor(world)) == (before, paid + 1, 10)
    world.now -= 5
    assert read(world, grant) == "clock_moved_backwards"
    assert (world.state(), calls(world, grant), floor(world)) == (before, paid + 1, 10)
    row = world.ledger.audit_records()[-1]
    # What the clock said stays visible beside the time that counts.
    assert (row["reason"], row["at"], row["floor"]) == ("clock_moved_backwards", NOW + 5, NOW + 10)
    world.now += 5
    crash(world)
    assert world.state() == before


def test_stopping_works_behind_the_floor_that_a_refusal_set(world: World) -> None:
    grant, other = world.register(), world.register(world.grant_body() | {"grant_id": "grant-2"})
    world.now = END
    assert read(world, grant) == "grant_expired"
    world.now = NOW
    world.revoke(grant)
    assert world.ledger.block_grants([other]) == 1
    sequence = world.ledger.engage_halt()
    assert floor(world) == 3600
    assert {row["at"] for row in world.ledger.audit_records()[-3:]} == {END}
    assert answer(lambda: world.halt_release(sequence)) == "clock_moved_backwards"
    world.now = END
    assert read(world, grant) == "emergency_halt"
    assert world.halt_release(sequence) == 3
    assert read(world, grant) == "grant_revoked"
    world.open()


def test_a_refusal_during_a_halt_is_an_observation_too(world: World) -> None:
    grant = world.register()
    sequence = world.ledger.engage_halt()
    world.now = END
    assert read(world, grant) == "emergency_halt"
    world.now = NOW + 1
    assert answer(lambda: world.halt_release(sequence)) == "clock_moved_backwards"


@pytest.mark.parametrize("where", ["row", "commit"])
def test_a_storage_fault_allows_nothing_and_keeps_the_time(
    world: World, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    grant = world.register()
    before, rows, paid = world.state(), len(world.ledger.audit_records()), calls(world, grant)
    world.now = END
    with monkeypatch.context() as patch:
        if where == "row":

            def full(*_: object) -> None:
                raise sqlite3.OperationalError("database or disk is full")

            patch.setattr(Transaction, "append", full)
        else:
            real = world.ledger.connect

            class Failing:
                def __init__(self, conn: sqlite3.Connection) -> None:
                    self.conn = conn

                def __getattr__(self, name: str) -> Any:
                    return getattr(self.conn, name)

                def execute(self, sql: str, *values: Any) -> Any:
                    if sql == "COMMIT":
                        raise sqlite3.OperationalError("disk I/O error")
                    return self.conn.execute(sql, *values)

            class Around:
                def __enter__(self) -> Failing:
                    self.inner = real()
                    return Failing(self.inner.__enter__())

                def __exit__(self, *error: Any) -> None:
                    self.inner.__exit__(*error)

            patch.setattr(world.ledger, "connect", Around)
        with pytest.raises(sqlite3.OperationalError):
            world.invoke(grant, "repo_read", path="docs/readme.md")
    assert (world.state(), len(world.ledger.audit_records()), calls(world, grant)) == (before, rows, paid)
    assert floor(world) == 3600
    world.now = NOW + 1
    world.open()
    assert read(world, grant) == "clock_moved_backwards"


def test_a_process_remembers_what_the_file_could_not_take(world: World) -> None:
    """Another writer holds the file. After a restart this one observation is lost, so the poll does not hide it."""
    grant = world.register()
    with closing(sqlite3.connect(world.path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        world.now += 100
        assert world.ledger.still_authorized(grant) is None  # does not wait for the other writer
        assert floor(world) == 0
        world.now -= 50
        assert world.ledger.still_authorized(grant) == "clock_moved_backwards"
        other.execute("ROLLBACK")
    assert read(world, grant) == "clock_moved_backwards"
    assert floor(world) == 100


def test_processes_with_different_clocks_never_lower_the_floor(world: World) -> None:
    grant = world.register()
    seen: list[int] = []
    wrong: list[str] = []
    done = threading.Event()

    def work(shift: int) -> None:
        ticks = iter(range(10_000))
        own = Ledger(world.path, Keyring(KEYS), clock=lambda: NOW + shift + next(ticks))
        for turn in range(25):
            if turn % 3 == 0:
                own.still_authorized(grant)
            elif (code := answer(lambda: own.redeem_ticket("0" * 64, command_digest=COMMANDS.get))) not in (
                "ticket_unknown",
                "clock_moved_backwards",
            ):
                wrong.append(code)

    def watch() -> None:
        while not done.is_set():
            seen.append(world.ledger.status()["last_time"])

    watcher = threading.Thread(target=watch)
    workers = [threading.Thread(target=work, args=(shift,)) for shift in (0, 7, 500)]
    for thread in (watcher, *workers):
        thread.start()
    for thread in workers:
        thread.join()
    done.set()
    watcher.join()
    assert wrong == []
    assert seen == sorted(seen)
    assert floor(world) >= 500
    world.ledger.verify_audit()
    floors = [row["floor"] for row in world.ledger.audit_records()]
    assert floors == sorted(floors)


# What the chain shows


def rewrite(
    world: World, change: Callable[[list[dict[str, Any]]], None], control: tuple[int, int] | None = None
) -> None:
    """Change rows and make the chain whole again, as whoever holds the file could."""
    with closing(sqlite3.connect(world.path, isolation_level=None)) as conn:
        triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE name LIKE 'audit_no_%'").fetchall()
        for name, _ in triggers:
            conn.execute(f"DROP TRIGGER {name}")
        rows = [json.loads(raw) for (raw,) in conn.execute("SELECT body FROM audit ORDER BY seq").fetchall()]
        change(rows)
        conn.execute("DELETE FROM audit")
        previous = None
        for number, row in enumerate(rows, 1):
            row |= {"seq": number, "previous": previous}
            previous = digest(row)
            conn.execute("INSERT INTO audit VALUES (?, ?, ?)", (number, previous, canonical_bytes(row)))
        for _, sql in triggers:
            conn.execute(sql)
        if control:
            conn.execute("UPDATE control SET last_time = ?, unbudgeted = ?", control)


def lowered(rows: list[dict[str, Any]]) -> None:
    rows[-1]["floor"] = rows[-1]["at"] = rows[-2]["floor"] - 1


def early(rows: list[dict[str, Any]]) -> None:
    rows[-1]["at"] -= 1


def late(rows: list[dict[str, Any]]) -> None:
    rows[-1]["at"] += 1


@pytest.mark.parametrize("change", [lowered, early, late])
def test_a_floor_that_does_not_fit_is_found(world: World, change: Callable[[list[dict[str, Any]]], None]) -> None:
    grant = world.register()
    world.now = END
    assert read(world, grant) == "grant_expired"
    rewrite(world, lambda _: None)
    world.ledger.verify_audit()  # the same rows again are fine
    rewrite(world, change)
    assert answer(world.ledger.verify_audit) == "ledger_integrity_failed"
    assert answer(world.open) == "ledger_integrity_failed"


def test_a_control_row_below_a_refusal_is_found(world: World) -> None:
    grant = world.register()
    world.now = END
    assert read(world, grant) == "grant_expired"
    with closing(sqlite3.connect(world.path)) as conn:
        conn.execute("UPDATE control SET last_time = last_time - 1")
        conn.commit()
    assert answer(world.ledger.verify_audit) == "ledger_integrity_failed"
    assert answer(world.open) == "ledger_integrity_failed"


# A ledger of an earlier version


def old(world: World, last: int, unbudgeted: int | None = None) -> None:
    """What a version from before the floor leaves behind: no floors, and a control row that forgot refusals."""

    def forget(rows: list[dict[str, Any]]) -> None:
        for row in rows:
            del row["floor"]

    count = world.ledger.status()["unbudgeted_denials"] if unbudgeted is None else unbudgeted
    rewrite(world, forget, (last, count))


def test_an_older_ledger_takes_the_time_of_its_refusals(world: World) -> None:
    grant = world.register()
    world.now = END
    assert read(world, grant) == "grant_expired"
    old(world, NOW)
    head = world.ledger.verify_audit()  # An older ledger is no damaged one.
    world.now = NOW + 1
    world.open()
    assert floor(world) == 3600
    assert read(world, grant) == "clock_moved_backwards"
    rows = [row for row in world.ledger.audit_records() if row["operation"] == ADOPT_TIME]
    assert [(row["at"], row["floor"], row["resource"], row["previous"]) for row in rows] == [(END, END, None, head)]
    count = len(world.ledger.audit_records())
    world.open()
    assert len(world.ledger.audit_records()) == count  # once
    world.ledger.verify_audit(head)  # The head from before is still in the chain.
    assert not world.ledger.status()["halted"]


@pytest.mark.parametrize("halted", [False, True])
def test_an_older_ledger_that_lost_the_time_of_refusals_needs_an_operator(world: World, halted: bool) -> None:
    grant = world.register()
    if halted:
        world.ledger.engage_halt()
    old(world, NOW, MAX_UNBUDGETED_ROWS + 1)
    world.open()
    status = world.ledger.status()
    assert (status["halted"], status["halt_seq"]) == (True, 2)
    assert read(world, grant) == "emergency_halt"
    assert [row["resource"] for row in world.ledger.audit_records() if row["operation"] == ADOPT_TIME] == [UNTIMED]
    world.open()
    assert [world.ledger.status()[key] for key in ("halted", "halt_seq", "epoch")] == [True, 2, 2]
    world.halt_release(status["halt_seq"])
    assert read(world, grant) == "grant_stale_epoch"
    world.open()
    assert not world.ledger.status()["halted"]
    world.register(world.grant_body() | {"grant_id": "grant-2"})


def test_an_adoption_that_fails_changes_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.register()
    old(world, NOW, MAX_UNBUDGETED_ROWS + 1)
    before = world.path.read_bytes()
    real = Transaction.append

    def second_fails(self: Transaction, outcome: str, reason: str | None) -> None:
        if self.operation == "engage_halt":
            raise sqlite3.OperationalError("disk is full")
        real(self, outcome, reason)

    monkeypatch.setattr(module.Transaction, "append", second_fails)
    with pytest.raises(sqlite3.OperationalError):
        world.open()
    monkeypatch.undo()
    assert world.path.read_bytes() == before
    world.open()
    assert world.ledger.status()["halted"]


def test_two_processes_adopt_once(world: World) -> None:
    world.register()
    old(world, NOW)
    threads = [threading.Thread(target=World.open, args=(_copy(world),)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    world.ledger.verify_audit()
    assert sum(row["operation"] == ADOPT_TIME for row in world.ledger.audit_records()) == 1


def _copy(world: World) -> World:
    twin = World.__new__(World)
    twin.__dict__.update(world.__dict__)
    return twin


def test_a_new_ledger_has_nothing_to_adopt(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.open()
    assert world.ledger.audit_records() == []


def test_no_request_can_name_the_time(world: World) -> None:
    grant = world.register()
    world.now = END
    for claim in ("now", "at", "floor", "last_time"):
        for value in (NOW, stamp(NOW)):
            fields = {"path": "docs/readme.md", claim: value}
            assert answer(lambda f=fields: world.invoke(grant, "repo_read", **f)) != "allowed"  # type: ignore[misc]
    assert floor(world) == 3600

import os
import shutil
import sqlite3
import stat
import threading
from collections.abc import Callable
from pathlib import Path

import factories
import pytest
from harness import FIXTURE_AUTHOR, Clock, Harness, diff, make_task

from gefi_model.contracts import Principal
from gefi_model.controller import Journal
from gefi_model.controller import journal as journal_module
from gefi_model.errors import GefiModelError


def edit(path: Path, *statements: str) -> None:
    """Change the file behind the controller's back, and leave no trace in its triggers."""
    connection = sqlite3.connect(path)
    triggers = connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
    for name, _ in triggers:
        connection.execute(f"DROP TRIGGER {name}")
    for statement in statements:
        connection.execute(statement)
    for _, sql in triggers:
        connection.execute(sql)
    connection.commit()
    connection.close()


def refused(code: str, call: Callable[..., object], *arguments: object) -> GefiModelError:
    with pytest.raises(GefiModelError) as caught:
        call(*arguments)
    assert caught.value.code == code, caught.value
    return caught.value


@pytest.mark.parametrize(
    "statement",
    [
        'UPDATE events SET body = replace(body, \'"kind":"human"\', \'"kind":"agent"\') WHERE sequence = 4',
        "DELETE FROM events WHERE sequence = 2",
        "DELETE FROM events WHERE sequence = (SELECT max(sequence) FROM events WHERE task_id = 'task-1')",
        "UPDATE tasks SET state = 'accepted'",
        "UPDATE documents SET body = CAST('{}' AS BLOB)",
    ],
)
def test_tampering_is_detected(harness: Harness, statement: str) -> None:
    harness.to_awaiting()
    harness.journal.verify()
    harness.journal.close()
    edit(harness.path, statement)
    harness.open()
    with pytest.raises(GefiModelError) as refused:
        harness.journal.verify()
    assert refused.value.code == "journal_corrupt"


def test_changed_patch_bytes_cannot_be_accepted(harness: Harness) -> None:
    view = harness.to_awaiting()
    packet, _ = harness.controller.packet("task-1")
    harness.journal.close()
    target = packet.proposal.candidate.patch_digest
    change = f"UPDATE documents SET body = CAST('evil' AS BLOB) WHERE digest = '{target}'"  # noqa: S608
    edit(harness.path, change)
    harness.open()
    with pytest.raises(GefiModelError) as refused:
        harness.decide(view)
    assert refused.value.code == "journal_corrupt"


def test_history_is_append_only_through_sql(harness: Harness) -> None:
    harness.controller.submit(make_task())
    for statement in ("DELETE FROM events", "UPDATE documents SET body = CAST('' AS BLOB)"):
        with (
            pytest.raises(sqlite3.IntegrityError, match="append only"),
            harness.journal.transaction() as tx,
        ):
            tx.sql.execute(statement)


def test_journal_is_private_and_foreign_files_are_refused(harness: Harness, tmp_path: Path) -> None:
    assert stat.S_IMODE(harness.path.stat().st_mode) == 0o600
    (tmp_path / "text").write_text("not a database, but long enough to be read as one" * 100)
    (tmp_path / "text").chmod(0o600)
    with pytest.raises(GefiModelError) as refused:
        Journal(tmp_path / "text")
    assert refused.value.code == "journal_corrupt"


# Rows that change, and their history ---------------------------------------------------------------------------------


def with_permit(h: Harness) -> str:
    """A permit that was used twice and then withdrawn, an effect that is done, and a lease."""
    h.to_authorized()
    with h.journal.transaction() as tx:
        permit, key = tx.put(b"a permit"), "k" * 64
        tx.sql.execute("INSERT INTO permits (digest, task_id, kind) VALUES (?, 'task-1', 'publication')", (permit,))
        tx.sql.execute(
            "INSERT INTO effects VALUES (?, 'task-1', 'pull', 0, ?, 'started', 9, 1, NULL)", (key, tx.next_token())
        )
    with h.journal.transaction() as tx:
        tx.sql.execute("UPDATE permits SET calls = 2")
        tx.sql.execute("UPDATE effects SET status = 'done', result = '7'")
    with h.journal.transaction() as tx:
        tx.sql.execute("UPDATE permits SET withdrawn = 1")
    return permit


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE permits SET calls = 0, withdrawn = 0",  # The case of issue 190.
        "UPDATE permits SET calls = 1",
        "UPDATE permits SET task_id = task_id, kind = 'consultation'",
        "DELETE FROM permits",
        "UPDATE effects SET result = '8'",
        "UPDATE effects SET token = token + 1",
        "UPDATE effects SET status = 'started', result = NULL",
        "DELETE FROM effects",
        "UPDATE leases SET expires_at = expires_at + 1000",
        "UPDATE leases SET holder = 'agent|somebody'",
        "DELETE FROM leases",
        "INSERT INTO operations VALUES ('x', 'task-1', 'tests', 0, NULL, 'r', 'finished', 1, NULL)",
        "UPDATE tasks SET mock = 0",
        "UPDATE tasks SET expires_at = expires_at + 1000",
        "UPDATE meta SET value = 0 WHERE key = 'token'",
        "UPDATE meta SET value = value + 1 WHERE key = 'epoch'",
        "UPDATE meta SET value = 1 WHERE key = 'time'",
        "DELETE FROM documents WHERE body = CAST('a permit' AS BLOB)",
        "INSERT INTO documents VALUES ('" + "0" * 64 + "', CAST('x' AS BLOB))",
        "DELETE FROM changes WHERE sequence = (SELECT max(sequence) FROM changes)",
        "DELETE FROM changes WHERE sequence = 2",
        "UPDATE changes SET body = replace(body, '\"calls\":2', '\"calls\":0')",
    ],
)
def test_no_row_changes_without_its_history(harness: Harness, statement: str) -> None:
    with_permit(harness)
    assert harness.journal.verify()["history"] == "complete"
    harness.journal.close()
    edit(harness.path, statement)
    harness.open()
    refused("journal_corrupt", harness.journal.verify)


@pytest.mark.parametrize(
    ("statement", "why"),
    [
        ("UPDATE permits SET withdrawn = 0", "the withdrawn of a row went back"),
        ("UPDATE permits SET calls = 1", "the calls of a row went back"),
        ("UPDATE permits SET calls = 3", "a withdrawn permit was used"),
        ("UPDATE effects SET status = 'started'", "a finished effect changed"),
        ("UPDATE effects SET token = 1", "a fencing token was used again"),
        ("UPDATE leases SET token = 99", "a fencing token was used again"),
        ("UPDATE leases SET expires_at = 1", "the expires_at of a row went back"),
        ("UPDATE meta SET value = 1 WHERE key = 'token'", "a counter went back"),
        ("DELETE FROM permits", "a row was removed"),
        ("UPDATE tasks SET repo = 'another'", "the repo of a row changed"),
    ],
)
def test_a_recorded_change_that_is_impossible_is_refused_too(harness: Harness, statement: str, why: str) -> None:
    """A chain that fits says only what was written. Here somebody writes through the journal itself."""
    with_permit(harness)
    with harness.journal.transaction() as tx:
        tx.sql.execute(statement)
    assert refused("journal_corrupt", harness.journal.verify).message == why


def test_an_event_that_the_task_cannot_take_is_refused(harness: Harness) -> None:
    harness.to_awaiting()
    with harness.journal.transaction() as tx:
        tx.sql.execute("UPDATE tasks SET state = 'accepted'")
        body = {"event": "accept", "from": "awaiting_human", "to": "accepted", "attempt": 1}
        tx.append("task-1", {**body, "actor": factories.WRITER.to_wire()})  # Only a person accepts.
    refused("journal_corrupt", harness.journal.verify)


@pytest.mark.parametrize(
    "statement",
    [
        "DROP TRIGGER events_append_only_delete",
        "CREATE TRIGGER quiet AFTER INSERT ON permits BEGIN UPDATE permits SET calls = 0; END",
    ],
)
def test_changed_triggers_are_noticed(harness: Harness, statement: str) -> None:
    harness.controller.submit(make_task())
    with sqlite3.connect(harness.path) as other:
        other.execute(statement)
    refused("journal_corrupt", harness.journal.verify)


def test_a_commit_between_the_reads_is_not_corruption(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other case of issue 190. The journal answers for one moment, and the new task is in the next answer."""
    harness.controller.submit(make_task())
    other = Harness(harness.path, harness.clock)
    real, late = Journal._check_events, threading.Event()

    def writer() -> None:
        mine = Harness(harness.path, harness.clock)  # A connection belongs to the thread that made it.
        mine.controller.submit(make_task("task-2"))
        mine.journal.close()
        late.set()

    thread = threading.Thread(target=writer)

    def slowly(sql: sqlite3.Connection) -> tuple[dict[str, str], list[str], dict[str, set[str]]]:
        found = real(sql)
        if not thread.ident:
            thread.start()
            late.wait(0.3)
        return found

    monkeypatch.setattr(Journal, "_check_events", staticmethod(slowly))
    assert harness.journal.verify()["tasks"] == 1
    thread.join()
    assert other.journal.verify()["tasks"] == 2


def test_nothing_leaves_before_the_journal_is_explained(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.controller.propose(lease, diff(), FIXTURE_AUTHOR)
    harness.journal.close()
    edit(harness.path, "UPDATE tasks SET mock = 0")
    harness.open()
    refused("journal_corrupt", harness.controller.run_tests, lease, harness.executor)
    assert harness.executor.runs == {}


# Time, backups and older journals ------------------------------------------------------------------------------------


def test_a_refusal_does_not_turn_the_time_back(harness: Harness) -> None:
    lease = harness.to_authorized()
    harness.clock.advance(5000)
    refused("stale_lease", harness.controller.propose, lease, diff(), FIXTURE_AUTHOR)
    harness.clock.advance(-5000)
    harness.restart()
    refused("stale_lease", harness.controller.propose, lease, diff(), FIXTURE_AUTHOR)


def test_an_old_backup_shows_only_against_a_noted_head_and_gives_nothing_back(harness: Harness, tmp_path: Path) -> None:
    lease = harness.to_authorized()
    harness.journal.close()
    backup = tmp_path / "backup.sqlite3"
    shutil.copy2(harness.path, backup)
    harness.open()
    assert harness.journal.verify()["head"] == harness.journal.head()
    harness.controller.release(lease)
    newer = harness.controller.acquire("task-1", factories.WRITER)
    head = harness.journal.head()
    assert harness.journal.verify(head)["head"] == head
    harness.journal.close()
    shutil.copy2(backup, harness.path)
    harness.open()

    assert harness.journal.verify()["history"] == "complete", "the file alone cannot show that it is old"
    refused("journal_behind", harness.journal.verify, head)
    refused("unauthorized_transition", harness.controller.void, Principal(kind="human", id="stranger"), "x")
    harness.controller.void(factories.HUMAN, "restored a backup")

    for old in (lease, newer):
        refused("stale_lease", harness.controller.propose, old, diff(), FIXTURE_AUTHOR)
    again = harness.controller.acquire("task-1", factories.WRITER)
    assert again.token > newer.token
    refused("authority_voided", harness.controller.propose, again, diff(), FIXTURE_AUTHOR)
    harness.authorize()
    harness.controller.propose(again, diff(), FIXTURE_AUTHOR)
    harness.journal.verify()


def older(path: Path, version: int) -> None:
    """Make the file what an earlier version of the journal would have left."""
    gone = ["changes"] if version == 2 else ["changes", "permits", "effects"]
    with sqlite3.connect(path) as connection:
        connection.executescript("".join(f"DROP TABLE {name};" for name in gone))
        connection.executescript("DROP INDEX events_of_task; DELETE FROM meta WHERE key = 'epoch';")
        connection.execute("ALTER TABLE events DROP COLUMN workflow_digest")
        connection.execute(f"PRAGMA user_version = {version}")
    connection.close()


def test_an_older_journal_is_taken_over_without_its_permissions(harness: Harness) -> None:
    permit = with_permit(harness)
    with harness.journal.transaction() as tx:
        live = tx.put(b"another permit")
        tx.sql.execute("INSERT INTO permits (digest, task_id, kind) VALUES (?, 'task-1', 'publication')", (live,))
        opinion = tx.put(b"an opinion")
        tx.sql.execute("INSERT INTO permits (digest, task_id, kind) VALUES (?, 'task-1', 'opinion')", (opinion,))
    harness.journal.close()
    older(harness.path, 2)
    harness.open()

    found = harness.journal.verify()
    assert found["history"] == "since_baseline"
    with harness.journal.transaction() as tx:
        rows = {row["digest"]: row["withdrawn"] for row in tx.sql.execute("SELECT * FROM permits")}
        assert tx.sql.execute("SELECT count(*) FROM leases").fetchone()[0] == 0
    assert rows == {permit: 1, live: 1, opinion: 0}, "what was said stays"
    assert harness.journal.events("task-1")[-1]["event"] == "authority_voided"
    harness.restart()
    assert harness.journal.verify() == found, "it is taken over once"
    lease = harness.controller.acquire("task-1", factories.WRITER)
    refused("authority_voided", harness.controller.propose, lease, diff(), FIXTURE_AUTHOR)


def test_an_older_journal_that_is_damaged_is_not_taken_over(harness: Harness) -> None:
    harness.to_authorized()
    harness.journal.close()
    edit(harness.path, "UPDATE tasks SET state = 'accepted'")
    older(harness.path, 2)
    refused("journal_corrupt", harness.open)
    with sqlite3.connect(harness.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)
    connection.close()


def test_an_interrupted_takeover_changes_nothing(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.to_authorized()
    harness.journal.close()
    older(harness.path, 2)
    before = harness.path.read_bytes()
    with monkeypatch.context() as patched:
        patched.setattr(journal_module.Journal, "_void", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            harness.open()
    assert harness.path.read_bytes() == before
    harness.open()
    assert harness.journal.verify()["tasks"] == 1


def test_a_removed_history_does_not_make_a_journal_complete(harness: Harness) -> None:
    """Someone resets a permit and passes the file off as an older one. Then no permission in it is left."""
    with_permit(harness)
    harness.journal.close()
    older(harness.path, 2)
    edit(harness.path, "UPDATE permits SET calls = 0, withdrawn = 0")
    harness.open()
    assert harness.journal.verify()["history"] == "since_baseline"
    with harness.journal.transaction() as tx:
        assert tx.sql.execute("SELECT withdrawn FROM permits").fetchone()[0] == 1


# Files that somebody else can reach ----------------------------------------------------------------------------------


def test_the_journal_is_private_from_its_first_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    modes = []
    real = sqlite3.connect
    path = tmp_path / "new" / "journal.sqlite3"

    def connect(name: object, **options: object) -> sqlite3.Connection:
        modes.append(stat.S_IMODE(path.stat().st_mode))
        return real(name, **options)  # type: ignore[call-overload, no-any-return]

    monkeypatch.setattr(sqlite3, "connect", connect)
    before = os.umask(0)
    try:
        Journal(path, Clock()).close()
    finally:
        os.umask(before)
    assert modes == [0o600]
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "case", ["readable", "link", "second name", "folder", "side file", "left over", "open folder", "open parent"]
)
def test_an_unsafe_place_is_refused_and_left_alone(harness: Harness, tmp_path: Path, case: str) -> None:
    harness.controller.submit(make_task())
    harness.journal.close()
    path, place = harness.path, tmp_path / "place"
    place.mkdir(mode=0o700)
    target = place / "journal.sqlite3"
    if case == "link":
        target.symlink_to(path)
    elif case == "second name":
        os.link(path, target)
    elif case == "folder":
        target.mkdir()
    else:
        shutil.copy2(path, target)
    if case == "readable":
        target.chmod(0o640)
    if case == "side file":
        (place / "journal.sqlite3-journal").symlink_to(path)
    if case == "left over":
        target.rename(place / "journal.sqlite3-journal")
    if case == "open folder":
        place.chmod(0o755)
    if case == "open parent":
        place.rename(tmp_path / "inner")
        place.mkdir()
        (tmp_path / "inner").rename(place / "inner")
        place.chmod(0o777)
        target = place / "inner" / "journal.sqlite3"
    before = path.read_bytes()
    refused("private_state_unsafe", Journal, target)
    assert path.read_bytes() == before
    if case == "readable":
        assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_a_file_that_is_swapped_while_it_opens_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, other = tmp_path / "journal.sqlite3", tmp_path / "other.sqlite3"
    for name in (path, other):
        Journal(name, Clock()).close()
    real = sqlite3.connect

    def connect(name: object, **options: object) -> sqlite3.Connection:
        other.replace(path)
        return real(name, **options)  # type: ignore[call-overload, no-any-return]

    monkeypatch.setattr(sqlite3, "connect", connect)
    refused("private_state_unsafe", Journal, path)

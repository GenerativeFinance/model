import sqlite3
import stat
from pathlib import Path

import pytest
from harness import Harness, make_task

from gefi_model.controller import Journal
from gefi_model.errors import GefiModelError


def edit(path: Path, *statements: str) -> None:
    """Change the file behind the controller's back, triggers removed."""
    connection = sqlite3.connect(path)
    for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
        connection.execute(f"DROP TRIGGER {name}")
    for statement in statements:
        connection.execute(statement)
    connection.commit()
    connection.close()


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
    with pytest.raises(GefiModelError) as refused:
        Journal(tmp_path / "text")
    assert refused.value.code == "journal_corrupt"

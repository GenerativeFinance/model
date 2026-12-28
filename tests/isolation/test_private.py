"""Local state that others can read or replace is refused, and opening it never drops a lock (#182, #188, #24)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from isolation.world import KEYS, NOW

from gefi_model.ops.common import ChainStore
from gefi_model.ops.events import EventLedger
from gefi_model.policy import private
from gefi_model.policy.common import Denied
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.signing import Keyring
from gefi_model.runner.journal import Journal


def journal(path: Path) -> Any:
    held = Journal(path.parent)
    held.close()
    return held


STORES: dict[str, tuple[str, Callable[[Path], Any]]] = {
    "authority": ("ledger.sqlite3", lambda path: Ledger(path, Keyring(KEYS), clock=lambda: NOW)),
    "events": ("events.sqlite3", lambda path: EventLedger(path, clock=lambda: NOW)),
    "runs": ("runs.sqlite3", journal),
}
OTHER = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=0.2)
try:
    db.execute("BEGIN IMMEDIATE")
    print("came in")
except sqlite3.OperationalError:
    print("kept out")
"""


@pytest.fixture(params=STORES)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[Path, Callable[[Path], Any]]:
    name, opened = STORES[request.param]
    return tmp_path / "state" / name, opened


def why(call: Callable[[], object]) -> str:
    with pytest.raises(Denied) as caught:
        call()
    assert caught.value.code == "private_state_unsafe"
    return str((caught.value.detail or {})["why"])


def others(path: Path) -> str:
    done = subprocess.run([sys.executable, "-c", OTHER, str(path)], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def test_opening_a_store_again_does_not_let_another_program_into_a_transaction(
    store: tuple[Path, Callable[[Path], Any]],
) -> None:
    path, opened = store
    opened(path)
    with sqlite3.connect(path, isolation_level=None) as mine:
        mine.execute("BEGIN IMMEDIATE")
        assert others(path) == "kept out"
        second = threading.Thread(target=private.database, args=(path,))
        second.start()
        second.join()
        assert others(path) == "kept out"
        mine.execute("COMMIT")
    mine.close()


@pytest.mark.parametrize("mask", [0, 0o022, 0o077])
def test_new_state_is_private_whatever_the_umask_is(store: tuple[Path, Callable[[Path], Any]], mask: int) -> None:
    path, opened = store
    before = os.umask(mask)
    try:
        opened(path)
    finally:
        os.umask(before)
    assert (path.parent.stat().st_mode & 0o777, path.stat().st_mode & 0o777) == (0o700, 0o600)
    opened(path)  # and it opens again


def linked_folder(path: Path) -> None:
    path.parent.rename(path.parent.with_name("elsewhere"))
    path.parent.symlink_to(path.parent.with_name("elsewhere"))


def linked_file(path: Path) -> None:
    path.rename(path.with_name("elsewhere"))
    path.symlink_to(path.with_name("elsewhere"))


def orphan(path: Path) -> None:
    path.unlink()
    path.with_name(path.name + "-wal").touch(0o600)


def pipe(path: Path) -> None:
    path.unlink()
    os.mkfifo(path, 0o600)


UNSAFE: dict[str, tuple[Callable[[Path], Any], str]] = {
    "file for all": (lambda path: path.chmod(0o604), "others have rights to it"),
    "file for a group": (lambda path: path.chmod(0o640), "others have rights to it"),
    "folder for all": (lambda path: path.parent.chmod(0o711), "others can enter the folder"),
    "parent for all": (lambda path: path.parent.parent.chmod(0o777), "others can replace a folder on the way"),
    "second name": (lambda path: os.link(path, path.with_name("copy")), "it has a second name"),
    "linked file": (linked_file, "it is a link or no file"),
    "linked folder": (linked_folder, "a folder on the way is a link or no folder"),
    "pipe": (pipe, "it is a link or no file"),
    "journal for all": (lambda path: path.with_name(path.name + "-journal").touch(0o644), "others have rights to it"),
    "journal alone": (orphan, "a journal is there without its database"),
}


@pytest.mark.parametrize("name", UNSAFE)
def test_unsafe_state_is_refused_and_left_as_it_is(store: tuple[Path, Callable[[Path], Any]], name: str) -> None:
    path, opened = store
    opened(path)
    change, reason = UNSAFE[name]
    change(path)

    def seen() -> list[tuple[str, int, int]]:
        found = [path.parent.parent, *sorted(path.parent.parent.rglob("*"))]
        return [(str(item), item.lstat().st_mode, item.lstat().st_ino) for item in found]

    before = seen()
    assert why(lambda: opened(path)) == reason
    assert [item for item in seen() if not item[0].endswith("runs.lock")] == [
        item for item in before if not item[0].endswith("runs.lock")
    ]


@pytest.mark.parametrize(("part", "reason"), [
    ("file", "it belongs to another user"), ("folder", "a folder belongs to another user"),
])  # fmt: skip
def test_state_of_another_user_is_refused(
    store: tuple[Path, Callable[[Path], Any]], part: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only root can give a file away. So the system first reports another owner, and root does it for real as well."""
    path, opened = store
    opened(path)
    given = path if part == "file" else path.parent
    real = Path.lstat

    def lstat(asked: Path) -> os.stat_result:
        found = real(asked)
        return os.stat_result([*found[:4], os.geteuid() + 1, *found[5:10]]) if asked == given else found

    with monkeypatch.context() as changed:
        changed.setattr(Path, "lstat", lstat)
        assert why(lambda: opened(path)) == reason
    opened(path)
    if os.geteuid() == 0:
        os.chown(given, 12345, 12345)
        assert why(lambda: opened(path)) == reason


def test_a_lost_or_replaced_database_is_not_an_empty_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "state" / "events.sqlite3"
    held = EventLedger(path, clock=lambda: NOW)
    path.rename(path.with_name("moved"))
    assert why(held.head) == "the database is gone"
    assert not path.exists()
    path.with_name("moved").rename(path)
    real = sqlite3.connect

    def swapped(*given: Any, **named: Any) -> sqlite3.Connection:
        path.with_name("new").touch(0o600)
        path.with_name("new").replace(path)
        conn: sqlite3.Connection = real(*given, **named)
        return conn

    monkeypatch.setattr(sqlite3, "connect", swapped)
    assert why(held.head) == "the database was replaced while it was opened"


def test_programs_that_start_together_make_one_store(tmp_path: Path) -> None:
    path = tmp_path / "state" / "events.sqlite3"
    code = "import sys; from pathlib import Path; from gefi_model.ops.common import ChainStore; sys.stdin.read()\n"
    code += "print(ChainStore(Path(sys.argv[1]), clock=lambda: 0).head())"
    started = [
        subprocess.Popen([sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        for _ in range(6)
    ]
    for each in started:
        assert each.stdin is not None
        each.stdin.close()
    for each in started:
        assert each.stdout is not None
        assert each.stdout.read() == b"(0, None)\n"
        assert each.wait(30) == 0
    assert ChainStore(path, clock=lambda: NOW).entries() == []

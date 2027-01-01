"""Private state: who may read it, who could replace it, and what is refused without being touched."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from knowledge_support import refuses

from gefi_model.knowledge import private
from gefi_model.knowledge.memory import RepositoryStore
from gefi_model.knowledge.policy import Refused
from gefi_model.knowledge.private import open_database, private_directory, write_private
from gefi_model.knowledge.storage import Store


@pytest.fixture(autouse=True)
def permissive() -> Iterator[None]:
    """Every test runs with the umask that hides nothing."""
    old = os.umask(0)
    yield
    os.umask(old)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "state"
    folder.mkdir(mode=0o700)
    return folder


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def picture(folder: Path) -> list[tuple[str, int, int, bytes]]:
    """Everything that a refusal must leave as it was."""
    return [
        (str(p.relative_to(folder)), p.lstat().st_mode, p.lstat().st_ino, b"" if not p.is_file() else p.read_bytes())
        for p in sorted(folder.rglob("*"))
    ]


class Watched(Store):
    """Reports every statement of the migration, so that the files can be looked at in between."""

    system: ClassVar[str] = "repository"
    migrations: ClassVar[tuple[str, ...]] = (
        "CREATE TABLE a (x TEXT) STRICT;\nINSERT INTO a VALUES (hex(randomblob(900000)));\n",
    )
    look: ClassVar[Callable[[], None]]

    def _migrate(self) -> None:
        self.db.execute("PRAGMA cache_size = 1")  # Pages spill into the file and its journal before the commit.
        self.db.set_trace_callback(lambda _: type(self).look())
        super()._migrate()
        self.db.set_trace_callback(None)


def test_the_database_and_its_journal_are_private_at_every_step(home: Path) -> None:
    seen: dict[str, set[int]] = {}

    def look() -> None:
        for item in home.iterdir():
            seen.setdefault(item.name, set()).add(mode(item))

    Watched.look = look
    Watched(home / "s.db").close()
    look()
    assert seen == {"s.db": {0o600}, "s.db-journal": {0o600}}


def test_wal_files_are_private_too(home: Path) -> None:
    file, db = open_database(home / "w.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("CREATE TABLE a (x)")
    assert {item.name: mode(item) for item in home.iterdir()} == dict.fromkeys(("w.db", "w.db-shm", "w.db-wal"), 0o600)
    # Another connection accepts them, and refuses them as soon as others could read them.
    open_database(file)[1].close()
    (home / "w.db-wal").chmod(0o644)
    refuses("state_file_not_private", open_database, file)
    db.close()


def test_read_only_probe_does_not_create_wal_sidecars(home: Path) -> None:
    file, db = open_database(home / "wal.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("CREATE TABLE a (x)")
    refuses("state_sidecar_present", open_database, file, read_only=True)
    db.close()
    before = picture(home)
    with pytest.raises(Refused):
        open_database(file, read_only=True)
    assert picture(home) == before


def test_disk_full_preserves_the_original_error_and_rolls_back(home: Path) -> None:
    db = RepositoryStore(home / "limited.db")
    db.db.execute("CREATE TABLE payload (body BLOB)")
    pages = db.db.execute("PRAGMA page_count").fetchone()[0]
    db.db.execute(f"PRAGMA max_page_count = {pages}")

    def write() -> None:
        with db.transaction():
            db.db.execute("INSERT INTO payload VALUES (zeroblob(16))")
            db.db.execute("INSERT INTO payload VALUES (zeroblob(100000))")

    with pytest.raises(sqlite3.OperationalError) as caught:
        write()
    assert caught.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    assert db.db.execute("SELECT COUNT(*) FROM payload").fetchone()[0] == 0
    with db.transaction():
        db.db.execute("INSERT INTO payload VALUES (zeroblob(16))")
    db.close()


def test_missing_directories_are_made_private(home: Path) -> None:
    RepositoryStore(home / "a" / "b" / "s.db").close()
    assert (mode(home / "a"), mode(home / "a" / "b"), mode(home / "a" / "b" / "s.db")) == (0o700, 0o700, 0o600)
    refuses("state_directory_missing", private_directory, home / "c", create=False)
    assert not (home / "c").exists()


def wide(path: Path) -> None:
    path.chmod(0o644)


def second_name(path: Path) -> None:
    os.link(path, path.with_name("other"))


def linked(path: Path) -> None:
    path.rename(path.with_name("real.db"))
    path.symlink_to("real.db")


def dangling(path: Path) -> None:
    path.unlink()
    path.symlink_to("elsewhere.db")


def pipe(path: Path) -> None:
    path.unlink()
    os.mkfifo(path, 0o600)


def folder(path: Path) -> None:
    path.unlink()
    path.mkdir(mode=0o700)


def planted_journal(path: Path) -> None:
    path.with_name(path.name + "-journal").touch(mode=0o666)


def linked_wal(path: Path) -> None:
    path.with_name(path.name + "-wal").symlink_to("other")


def journal_alone(path: Path) -> None:
    path.rename(path.with_name(path.name + "-wal"))


def not_a_database(path: Path) -> None:
    path.write_bytes(b"synthetic text, no database " * 40)


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        (wide, "state_file_not_private"),
        (second_name, "state_file_unexpected"),
        (linked, "state_file_is_link"),
        (dangling, "state_file_is_link"),
        (pipe, "state_file_unexpected"),
        (folder, "state_file_unexpected"),
        (planted_journal, "state_file_not_private"),
        (linked_wal, "state_file_is_link"),
        (journal_alone, "state_sidecar_without_database"),
        (not_a_database, "store_unreadable"),
    ],
)
def test_an_unsafe_file_is_refused_and_left_alone(home: Path, damage: Callable[[Path], None], code: str) -> None:
    file = home / "s.db"
    RepositoryStore(file).close()
    damage(file)
    before = picture(home)
    refuses(code, RepositoryStore, file)
    assert picture(home) == before


@pytest.mark.parametrize("bits", [0o755, 0o750, 0o701, 0o770, 0o1777])
def test_a_directory_that_others_may_enter_is_refused_and_not_repaired(home: Path, bits: int) -> None:
    home.chmod(bits)
    refuses("state_directory_not_private", RepositoryStore, home / "s.db")
    assert (mode(home), list(home.iterdir())) == (bits, [])


def test_a_parent_in_which_others_may_rename_is_refused(home: Path) -> None:
    (home / "inner").mkdir(mode=0o700)
    home.chmod(0o777)
    refuses("state_parent_writable_by_others", RepositoryStore, home / "inner" / "s.db")
    refuses("state_parent_writable_by_others", RepositoryStore, home / "new" / "s.db")
    assert [p.name for p in home.iterdir()] == ["inner"]
    # As in /tmp: with the sticky bit nobody else can rename what this user made.
    home.chmod(0o1777)
    RepositoryStore(home / "inner" / "s.db").close()


def test_links_on_the_way(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private_directory(home / "real" / "deep")
    (home / "way").symlink_to("real")
    refuses("state_path_is_link", private_directory, home / "real" / ".." / "way")
    uid = os.getuid()
    if uid == 0:
        # A link that root made is part of the system, such as /tmp on macOS.
        assert private_directory(home / "way" / "deep") == (home / "real" / "deep").resolve()
        os.lchown(home / "way", 12345, -1)
    refuses("state_path_is_link", private_directory, home / "way" / "deep")
    if uid == 0:
        (home / "loop").symlink_to("loop")
        refuses("state_path_is_link", private_directory, home / "loop" / "deep")


def test_what_belongs_to_someone_else_is_refused(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file, theirs, look = home / "s.db", set[Path](), private._look
    RepositoryStore(file).close()

    def told(path: Path) -> os.stat_result | None:
        found = look(path)
        return os.stat_result((*found[:4], 12345, *found[5:])) if found and path in theirs else found

    def give(path: Path, uid: int) -> None:
        """Only root can give files away. For anybody else the owner that the system names is replaced."""
        if os.getuid() == 0:
            os.chown(path, uid, -1)
        elif uid == os.getuid():
            theirs.discard(path)
        else:
            theirs.add(path)

    monkeypatch.setattr(private, "_look", told)
    give(file, 12345)
    refuses("state_file_foreign", RepositoryStore, file)
    give(file, os.getuid())
    RepositoryStore(file).close()
    give(home, 12345)
    refuses("state_directory_foreign", RepositoryStore, file)
    refuses("state_directory_foreign", RepositoryStore, home / "inner" / "s.db")


def test_a_file_that_is_swapped_while_opening_is_noticed(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = home / "s.db"
    RepositoryStore(file).close()
    real: Callable[..., sqlite3.Connection] = sqlite3.connect

    def swap(*args: Any, **more: Any) -> sqlite3.Connection:
        file.rename(home / "kept.db")
        file.touch(mode=0o600)
        return real(*args, **more)

    monkeypatch.setattr(sqlite3, "connect", swap)
    refuses("state_path_changed", open_database, file)
    assert file.read_bytes() == b"", "nothing was written into the other file"

    def remove(*args: Any, **more: Any) -> sqlite3.Connection:
        file.unlink()
        return real(*args, **more)

    monkeypatch.setattr(sqlite3, "connect", remove)
    refuses("state_path_unreadable", open_database, file)
    assert not file.exists(), "a database that vanished is not made again"


def test_git_worktrees_are_refused_before_anything_is_made(home: Path) -> None:
    (home / "repo" / ".git").mkdir(parents=True, mode=0o700)
    (home / "repo").chmod(0o700)
    refuses("state_inside_git_worktree", RepositoryStore, home / "repo" / "a" / "s.db")
    (home / "tree").mkdir(mode=0o700)
    (home / "tree" / ".git").write_text("gitdir: elsewhere")
    refuses("state_inside_git_worktree", RepositoryStore, home / "tree" / "s.db")
    assert [p.name for p in (home / "repo").iterdir()] == [".git"]


def test_a_worktree_at_the_root_of_the_disk_is_noticed(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = private._look
    monkeypatch.setattr(private, "_look", lambda path: real(home if path == Path("/.git") else path))
    refuses("state_inside_git_worktree", private_directory, home / "made")
    assert not (home / "made").exists()


def test_many_openers_at_once_make_one_store(home: Path) -> None:
    file, errors = home / "new" / "s.db", []
    start = threading.Barrier(8)

    def make() -> None:
        start.wait()
        try:
            RepositoryStore(file).close()
        except (Refused, sqlite3.Error) as error:
            errors.append(repr(error))

    threads = [threading.Thread(target=make) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    script = "import sys; from gefi_model.knowledge.memory import RepositoryStore as S; S(sys.argv[1]).close()"
    other = home / "other" / "s.db"
    running = [subprocess.Popen([sys.executable, "-c", script, str(other)]) for _ in range(4)]
    assert [process.wait(60) for process in running] == [0] * 4
    for path in (file, other):
        with RepositoryStore(path) as db:
            assert (mode(path), db._pragma("integrity_check")) == (0o600, "ok")


def test_opening_again_keeps_the_locks_of_this_process(home: Path) -> None:
    """Closing any handle on the file would drop them, and another process could write in between."""
    file = home / "s.db"
    with RepositoryStore(file) as db, db.transaction():
        db.db.execute("CREATE TABLE held (x)")
        open_database(file)[1].close()
        script = "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=0).execute('BEGIN IMMEDIATE')"
        other = subprocess.run([sys.executable, "-c", script, str(file)], capture_output=True, text=True, check=False)
        assert "database is locked" in other.stderr


def test_a_busy_store_is_reported_as_busy(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = home / "s.db"
    with RepositoryStore(file) as db, db.transaction():
        db.db.execute("CREATE TABLE held (x)")
        real: Callable[..., sqlite3.Connection] = sqlite3.connect
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **k, timeout=0))
        refuses("store_busy", RepositoryStore, file)


KILLED = """
import os, sys
from gefi_model.knowledge import storage
from gefi_model.knowledge.memory import RepositoryStore
real, count = storage._statements, 0
def statements(script):
    global count
    for statement in real(script):
        count += 1
        if count > int(sys.argv[2]):
            os._exit(9)
        yield statement
storage._statements = statements
RepositoryStore(sys.argv[1])
"""


@pytest.mark.parametrize("after", [0, 2, 4])
def test_a_migration_that_is_killed_leaves_private_files_and_can_be_repeated(home: Path, after: int) -> None:
    file = home / "s.db"
    done = subprocess.run([sys.executable, "-c", KILLED, str(file), str(after)], check=False)
    assert done.returncode == 9
    assert {mode(item) for item in home.iterdir()} == {0o600}
    with RepositoryStore(file) as db:
        assert db.verify_audit() == 0


def test_a_restored_copy_has_to_be_private(home: Path, tmp_path: Path) -> None:
    file, copy = home / "s.db", tmp_path / "copy.db"
    with RepositoryStore(file) as db, db.transaction():
        db._audit("importer", "synthetic", "event")
    with RepositoryStore(file) as db, sqlite3.connect(copy) as target:
        head = db.audit_head()
        db.db.backup(target)
    target.close()
    restored = private_directory(home / "restored") / "s.db"
    shutil.copy(copy, restored)  # Takes over the mode of the copy, which plain SQLite made readable for all.
    refuses("state_file_not_private", RepositoryStore, restored)
    restored.chmod(0o600)
    with RepositoryStore(restored) as db:
        assert db.verify_audit(includes=head) == 1


def test_private_files_are_replaced_whole(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = home / "report.json"
    write_private(file, b"one")
    write_private(file, b"two")
    assert (mode(file), file.read_bytes(), len(list(home.iterdir()))) == (0o600, b"two", 1)

    def fails(*_: object) -> None:
        raise OSError("synthetic")

    monkeypatch.setattr(os, "replace", fails)
    with pytest.raises(OSError, match="synthetic"):
        write_private(file, b"three")
    monkeypatch.undo()
    assert (file.read_bytes(), len(list(home.iterdir()))) == (b"two", 1)
    file.unlink()
    file.symlink_to(home / "target")
    refuses("state_file_is_link", write_private, file, b"four")
    assert not (home / "target").exists()


def test_temporary_files_of_sqlite_stay_in_memory(home: Path) -> None:
    with RepositoryStore(home / "s.db") as db:
        assert db._pragma("temp_store") == 2

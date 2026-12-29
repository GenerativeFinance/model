"""Create and open private state so that no other account can read it or put another file in its place.

One rule carries the rest: every directory on the way belongs to this user or to root, and nobody else may rename
entries in it. Once that holds for a directory, no other account can change what lies below it, so looking first and
opening afterwards is not a race with them. Programs of the same user, and root, are outside this protection.

Nothing that already exists is repaired. Unsafe state is refused as it is, and a person decides what happens to it.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import threading
from pathlib import Path

from gefi_model.knowledge.policy import Refused, require

SIDECARS = ("-journal", "-wal", "-shm")
MAX_LINKS = 40
# Closing any handle on a database drops every SQLite lock that this process holds on it (POSIX `fcntl`). The lock makes
# sure that the handle of a newly made file is closed before another thread can use that file.
_making = threading.Lock()


def _look(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise Refused("state_path_unreadable") from None


def _user() -> int:
    if not hasattr(os, "getuid"):
        raise Refused("state_platform_unsupported")  # Without owners and modes there is nothing to check.
    return os.getuid()


def private_directory(path: Path | str, *, create: bool = True) -> Path:
    """The real path of a directory that only this user can enter. Missing ones are made with mode 0700."""
    me, links = _user(), 0
    waiting, here = list(Path(os.path.abspath(path)).parts[1:]), Path("/")
    while True:
        # State holds research text, which must not end up in a commit. Asked before anything is made below.
        require(_look(here / ".git") is None, "state_inside_git_worktree")
        if not waiting:
            break
        name = waiting.pop(0)
        step = here / name
        found = _look(step)
        if found is None:
            require(create, "state_directory_missing")
            try:
                step.mkdir(mode=0o700)
            except FileExistsError:
                pass  # Someone was faster. It is judged below like any other.
            except OSError:
                raise Refused("state_path_unreadable") from None
            found = _look(step)
            if found is None:
                raise Refused("state_path_changed")
        if stat.S_ISLNK(found.st_mode):
            # The system itself links, such as /tmp on macOS. Any other link could lead somewhere unexpected.
            require(found.st_uid == 0 and waiting, "state_path_is_link")
            links += 1
            require(links <= MAX_LINKS, "state_path_is_link")
            target = Path(os.path.normpath(here / os.readlink(step)))
            waiting, here = [*target.parts[1:], *waiting], Path("/")
            continue
        require(stat.S_ISDIR(found.st_mode), "state_path_not_directory")
        require(found.st_uid in (0, me), "state_directory_foreign")
        if waiting:
            # With the sticky bit, others may add entries but cannot rename or remove those of this user.
            shared = found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX
            require(not shared, "state_parent_writable_by_others")
        else:
            require(found.st_uid == me, "state_directory_foreign")
            require(not found.st_mode & 0o077, "state_directory_not_private")
        here = step
    require(here != Path("/"), "state_directory_not_private")
    return here


def _check_file(path: Path) -> os.stat_result | None:
    """What lies at `path`, or None. The file is never opened here: closing it would drop SQLite's locks."""
    found = _look(path)
    if found is not None:
        require(not stat.S_ISLNK(found.st_mode), "state_file_is_link")
        # Two names for one file: the other name may lie where others can read it.
        require(stat.S_ISREG(found.st_mode) and found.st_nlink == 1, "state_file_unexpected")
        require(found.st_uid == _user(), "state_file_foreign")
        require(not found.st_mode & 0o077, "state_file_not_private")
    return found


def open_database(path: Path | str, *, read_only: bool = False) -> tuple[Path, sqlite3.Connection]:
    """Connect to a private database, which is made with mode 0600 before SQLite sees it.

    SQLite gives its journal, WAL and shared-memory files the mode of the database. Its temporary files stay in memory,
    because their usual directory may lie on a disk that is not encrypted.
    """
    given = Path(os.path.abspath(path))
    require(given.name, "state_file_unexpected")
    file = private_directory(given.parent, create=not read_only) / given.name
    with _making:
        # Files beside the database are looked at first: SQLite makes them after the database, never before it.
        beside = [_check_file(file.with_name(file.name + ending)) for ending in SIDECARS]
        before = _check_file(file)
        if read_only:
            require(before is not None, "state_file_missing")
            # A WAL reader can create or change shared-memory files even with mode=ro.
            require(not any(beside), "state_sidecar_present")
        if before is None:
            # A journal without its database would be played into the new one.
            require(not any(beside), "state_sidecar_without_database")
            try:
                os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
            except FileExistsError:
                pass  # Another process was faster.
            except OSError:
                raise Refused("state_path_unreadable") from None
            before = _check_file(file)
    if before is None:
        raise Refused("state_path_changed")
    try:
        # `rw` opens what is there and never makes a file.
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(f"{file.as_uri()}?mode={mode}", uri=True, isolation_level=None)
    except sqlite3.Error:
        raise Refused("state_path_unreadable") from None
    try:
        after = _check_file(file)
        require(after is not None and os.path.samestat(before, after), "state_path_changed")
        db.execute("PRAGMA temp_store = MEMORY")
        if read_only:
            # Probe before any shared-memory access. Exclusive WAL mode uses no shared-memory file, and a
            # read-only handle cannot create its WAL. Normal rollback-journal readers continue using shared locks.
            db.execute("PRAGMA locking_mode = EXCLUSIVE")
            try:
                journal = db.execute("PRAGMA journal_mode").fetchone()[0]
            except sqlite3.Error as error:
                code = getattr(error, "sqlite_errorcode", sqlite3.SQLITE_ERROR) & 0xFF
                raise Refused("store_busy" if code == sqlite3.SQLITE_BUSY else "store_unreadable") from None
            require(journal != "wal", "state_sidecar_present")
            db.execute("PRAGMA locking_mode = NORMAL")
    except BaseException:
        db.close()
        raise
    return file, db


def write_private(path: Path, data: bytes) -> None:
    """Replace one file in a private directory. A reader sees the old or the new content, and nobody else sees any."""
    folder = private_directory(path.parent)
    target = folder / path.name
    _check_file(target)
    handle, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=folder)  # Exclusive, and mode 0600 from the start.
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise

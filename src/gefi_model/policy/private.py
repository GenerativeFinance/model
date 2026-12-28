"""Opens a database of local state that only its owner can read or replace.

The rules are the ones that sessions E and F use for their stores (#188). A refusal changes nothing: a person decides
what happens to a file that others could read until now. This is no encryption, and no protection from root or from
other programs of the same user.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
from contextlib import suppress
from pathlib import Path

from gefi_model.policy.common import Denied

_BESIDE = ("-journal", "-wal", "-shm")
_making = threading.Lock()


class Unsafe(Denied):
    def __init__(self, why: str) -> None:
        super().__init__("private_state_unsafe")
        self.detail = {"why": why}


def folder(path: Path) -> None:
    """Make what is missing with mode 0700. Then nobody else may enter `path`, or replace a folder on the way to it."""
    me = os.geteuid()
    path = Path(os.path.abspath(path))
    for place in (*reversed(path.parents), path):
        with suppress(FileExistsError):
            if not os.path.lexists(place):
                place.mkdir(mode=0o700)
        found = place.lstat()
        if stat.S_ISLNK(found.st_mode) and found.st_uid == 0 and place != path:
            found = place.stat()  # The system links some of its own folders, such as /tmp on macOS.
        if not stat.S_ISDIR(found.st_mode):
            raise Unsafe("a folder on the way is a link or no folder")
        if found.st_uid not in ((me,) if place == path else (0, me)):
            raise Unsafe("a folder belongs to another user")
        if place == path and found.st_mode & 0o077:
            raise Unsafe("others can enter the folder")
        # With the sticky bit, others may add entries and cannot rename or remove those of this user.
        if place != path and found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX:
            raise Unsafe("others can replace a folder on the way")


def database(path: Path) -> None:
    """Make an empty database with mode 0600, whatever the umask is, or check the one that is there."""
    path = Path(os.path.abspath(path))
    folder(path.parent)
    with _making:
        beside = [_file(path.with_name(path.name + ending)) for ending in _BESIDE]
        if _file(path) is None:
            if any(beside):  # SQLite would play it into the new file.
                raise Unsafe("a journal is there without its database")
            # Only for a file that is missing. Closing a file drops every lock that SQLite holds on it in this process,
            # and then another program can write in the middle of a transaction.
            with suppress(FileExistsError):
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))


def connect(path: Path, *, timeout: float = 10) -> sqlite3.Connection:
    """Open a database that `database` made or checked. It never makes one: a lost ledger is not an empty ledger."""
    path = Path(os.path.abspath(path))
    before = _file(path)
    if before is None:
        raise Unsafe("the database is gone")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None, timeout=timeout)
    try:
        after = _file(path)
        if after is None or not os.path.samestat(before, after):
            raise Unsafe("the database was replaced while it was opened")
        conn.execute("PRAGMA temp_store=MEMORY")  # The usual place for temporary files may be readable by others.
    except BaseException:
        conn.close()
        raise
    return conn


def _file(path: Path) -> os.stat_result | None:
    """What lies there, or None. Looks at it without opening it."""
    try:
        found = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(found.st_mode):
        raise Unsafe("it is a link or no file")
    if found.st_uid != os.geteuid():
        raise Unsafe("it belongs to another user")
    if found.st_nlink != 1:
        raise Unsafe("it has a second name")
    if found.st_mode & 0o077:
        raise Unsafe("others have rights to it")
    return found

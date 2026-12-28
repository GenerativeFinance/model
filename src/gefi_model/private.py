"""Open local state that only its owner may read.

The rules are those of Session E's stores (issue #188), so that one state folder suits both:

* The folder belongs to this user, nobody else may enter it, and nobody else can rename anything on the way to it.
  Otherwise somebody could swap the file.
* The file is made with mode 0600 before anything writes to it, whatever the umask is. SQLite gives its side files the
  mode of the database.
* A file that is there already, and each side file, is a plain file of this user with one name and no rights for others.
  Anything else is refused and left as it is: a program cannot know who read it meanwhile.

This is not encryption. Other programs of the same user, and root, can still read and change everything.
"""

from __future__ import annotations

import contextlib
import os
import stat
import threading
from pathlib import Path

from gefi_model.errors import GefiModelError

SIDE_FILES = ("-journal", "-wal", "-shm")
# Closing any handle of a file drops every lock that this process holds on it. So no other thread may open a file with
# SQLite before the handle that made it is closed.
_making = threading.Lock()


def _unsafe(why: str) -> GefiModelError:
    # The name of the file may itself be private, so the message leaves it out.
    return GefiModelError("private_state_unsafe", why, detail={"why": why})


def _check(path: Path) -> tuple[int, int] | None:
    try:
        found = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(found.st_mode):
        raise _unsafe("the state is not a plain file")
    if found.st_uid != os.geteuid():
        raise _unsafe("the state belongs to another user")
    if found.st_nlink != 1:
        raise _unsafe("the state has a second name")
    if stat.S_IMODE(found.st_mode) & 0o077:
        raise _unsafe("other users have rights to the state")
    return found.st_dev, found.st_ino


def _folder(folder: Path) -> None:
    """Make the missing folders with mode 0700, then look at every one from the root down."""
    me = os.geteuid()
    for place in (*reversed(folder.parents), folder):
        with contextlib.suppress(FileExistsError):
            if not os.path.lexists(place):
                place.mkdir(mode=0o700)
        found = place.lstat()
        if stat.S_ISLNK(found.st_mode) and found.st_uid == 0 and place != folder:
            found = place.stat()  # The system links some of its own folders, such as /tmp on macOS.
        if not stat.S_ISDIR(found.st_mode):
            raise _unsafe("a folder of the state is a link or no folder")
        if found.st_uid not in ((me,) if place == folder else (0, me)):
            raise _unsafe("a folder of the state belongs to another user")
        # With the sticky bit, others may add entries but cannot rename or remove those of this user.
        if place != folder and found.st_mode & 0o022 and not found.st_mode & stat.S_ISVTX:
            raise _unsafe("other users can replace a folder of the state")
        if place == folder and stat.S_IMODE(found.st_mode) & 0o077:
            raise _unsafe("other users can enter the folder of the state")


def prepare(path: Path) -> tuple[int, int]:
    """Make or check the file. The result identifies it: pass it to `same` once the file is open."""
    path = Path(os.path.abspath(path))
    _folder(path.parent)
    with _making:
        return _file(path)


def _file(path: Path) -> tuple[int, int]:
    beside = [_check(path.with_name(path.name + suffix)) for suffix in SIDE_FILES]
    if any(beside) and _check(path) is None:
        raise _unsafe("a side file is left over, and SQLite would play it into the new file")
    # Never open a file that exists: closing it again would drop the locks that SQLite holds in this process.
    with contextlib.suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
    identity = _check(path)
    if identity is None:
        raise _unsafe("the state was removed while it was opened")
    return identity


def same(path: Path, identity: tuple[int, int]) -> None:
    """Refuse if somebody put another file in this place between the check and the opening."""
    if _check(path) != identity:
        raise _unsafe("the state was replaced while it was opened")

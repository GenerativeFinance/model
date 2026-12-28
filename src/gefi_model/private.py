"""Open local state that only its owner may read.

The rules, for every store that keeps private state in a file:

* The folder belongs to this user, is no link, and nobody else can write to it. Otherwise somebody could swap the file.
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
from pathlib import Path

from gefi_model.errors import GefiModelError

SIDE_FILES = ("-journal", "-wal", "-shm")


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


def prepare(path: Path) -> tuple[int, int]:
    """Make or check the file. The result identifies it: pass it to `same` once the file is open."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder = path.parent.lstat()
    if not stat.S_ISDIR(folder.st_mode):
        raise _unsafe("the folder of the state is a link or no folder")
    if folder.st_uid != os.geteuid():
        raise _unsafe("the folder of the state belongs to another user")
    if stat.S_IMODE(folder.st_mode) & 0o022:
        raise _unsafe("other users can write to the folder of the state")
    # Never open a file that exists: closing it again would drop the locks that SQLite holds in this process.
    with contextlib.suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
    for suffix in SIDE_FILES:
        _check(path.with_name(path.name + suffix))
    identity = _check(path)
    if identity is None:
        raise _unsafe("the state was removed while it was opened")
    return identity


def same(path: Path, identity: tuple[int, int]) -> None:
    """Refuse if somebody put another file in this place between the check and the opening."""
    if _check(path) != identity:
        raise _unsafe("the state was replaced while it was opened")

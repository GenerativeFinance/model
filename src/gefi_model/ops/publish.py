"""Put a finished folder in its place, once, without replacing or deleting anything that somebody else made.

Work happens in a private folder beside the target, under a new name each time. Only that folder is ever deleted. A
folder that a killed run left behind stays where it is, because nobody can tell from its name whose evidence it holds.

Two runs for one target exclude each other with a lock that the system releases when a process ends. Other targets have
other locks. The rename itself refuses an existing target, so a program that knows nothing of the lock loses nothing.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from gefi_model.ops.common import Refused, sync

_HERE = -100  # AT_FDCWD on Linux
_NO_REPLACE = 1
_EXCLUSIVE = 4  # RENAME_EXCL on macOS
_DENIED = (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC, errno.EDQUOT)
_UNSUPPORTED = (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP)


@dataclass
class Staging:
    folder: Path
    target: Path
    _descriptor: int
    _published: bool = False

    def publish(self, **noted: str) -> None:
        """Rename the folder to its target. `noted` is what the operator has to know when only the last sync failed."""
        if self._published or not _is(self.folder, self._descriptor):
            raise Refused("target_busy")
        rename_new(self.folder, self.target)
        self._published = True
        try:
            sync(self.target.parent)
        except OSError:
            # The target is there and complete. Whether it outlives a power cut is not known, and it is not taken back.
            raise Refused("publication_uncertain", target=self.target.name, **noted) from None


@contextmanager
def staged(target: Path, purpose: str) -> Iterator[Staging]:
    """A new private folder beside the target, while this process alone may write that target."""
    with _named_refusals(), _alone(target):
        must_be_absent(target)
        folder = Path(tempfile.mkdtemp(prefix=f".{target.name}.{purpose}-", dir=target.parent))
        handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stage = Staging(folder, target, handle)
        try:
            yield stage
        finally:
            try:
                if not stage._published and _is(folder, handle):
                    shutil.rmtree(folder, ignore_errors=True)
            finally:
                os.close(handle)


def must_be_absent(target: Path) -> None:
    """Ask this before the path is resolved. A link that leads nowhere would otherwise choose the real target."""
    if os.path.lexists(target):
        raise Refused("target_not_empty")


@contextmanager
def _named_refusals() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        if error.errno not in _DENIED:
            raise
        raise Refused("target_denied", system=errno.errorcode[error.errno]) from None


@contextmanager
def _alone(target: Path) -> Iterator[None]:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = target.with_name(f".{target.name}.lock")
    for _ in range(100):  # More than one turn is rare. An end is needed when somebody keeps changing the file.
        opened = _found(path)
        made = opened is None
        handle = _made(path) if opened is None else opened
        if handle is None:
            continue  # Somebody else made one just now.
        try:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refused("target_busy") from None
            if not _is(path, handle):
                continue  # Its owner finished and removed it in between, so this lock protects nothing.
            try:
                yield
            finally:
                if made and _is(path, handle):
                    path.unlink()
            return
        finally:
            os.close(handle)
    raise Refused("target_busy")


def _found(path: Path) -> int | None:
    """A lock file that is there already. Whoever only finds one never removes it."""
    try:
        return os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:  # A link or a folder has this name.
        raise Refused("target_busy") from None


def _made(path: Path) -> int | None:
    """A new lock file, or None when one is there by now.

    It gets its name only after it was locked. Otherwise another process could lock it first, and then neither of them
    would remove it: one because it did not get the lock, the other because it did not make the file.
    """
    handle, name = tempfile.mkstemp(prefix=f"{path.name}-", dir=path.parent)  # Private, and closed on exec.
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _rename(Path(name), path)
        return handle
    except BaseException as error:
        os.close(handle)
        Path(name).unlink(missing_ok=True)
        if isinstance(error, Refused) and error.code == "target_not_empty":
            return None
        raise


def _is(path: Path, handle: int) -> bool:
    try:
        found, mine = os.lstat(path), os.fstat(handle)
    except FileNotFoundError:
        return False
    return (found.st_dev, found.st_ino) == (mine.st_dev, mine.st_ino)


def rename_new(source: Path, target: Path) -> None:
    """The one step that makes a finished folder visible to others."""
    _rename(source, target)


def _rename(source: Path, target: Path) -> None:
    """Rename, and refuse when the target exists in any form. `Path.rename` would replace an empty folder."""
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(target)
    if sys.platform == "linux" and hasattr(libc, "renameat2"):
        failed = libc.renameat2(_HERE, old, _HERE, new, ctypes.c_uint(_NO_REPLACE))
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        failed = libc.renamex_np(old, new, ctypes.c_uint(_EXCLUSIVE))
    else:
        raise Refused("publication_unsupported")
    if not failed:
        return
    code = ctypes.get_errno()
    if code in (errno.EEXIST, errno.ENOTEMPTY):
        raise Refused("target_not_empty")
    if code in _UNSUPPORTED:
        raise Refused("publication_unsupported")
    raise OSError(code, os.strerror(code), str(target))

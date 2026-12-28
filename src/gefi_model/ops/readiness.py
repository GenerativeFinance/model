"""Try in one folder what a backup or a restore needs there, before anybody depends on it.

Every primitive is really used, on throwaway items in a private folder that is deleted afterwards. The answer holds for
this folder, this file system and this moment. `unavailable` means that it could not be tried or does not exist here.
It is never counted as passed, and nothing is said about a platform on which this did not run.
"""

from __future__ import annotations

import errno
import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from gefi_model.ops.common import Refused, sync
from gefi_model.ops.publish import rename_new

PLATFORMS = ("linux", "darwin")
_LOCKS = """
import fcntl, sys
try:
    fcntl.flock(open(sys.argv[1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(3)
"""


@dataclass(frozen=True)
class Primitive:
    name: str
    state: Literal["available", "unavailable", "failed"]
    code: str | None = None


def probe(folder: Path) -> tuple[Primitive, ...]:
    """What `folder` can promise. It must exist: making it would already be a change."""
    try:
        place = Path(tempfile.mkdtemp(prefix=".gefi-probe-", dir=folder))
    except OSError as error:
        code = errno.errorcode.get(error.errno or 0, "unknown")
        return (Primitive("create", "unavailable", code), *(Primitive(n, "unavailable", "not_tried") for n in _TRIES))
    try:
        return (Primitive("create", "available"), *(_try(name, call, place / name) for name, call in _TRIES.items()))
    finally:
        shutil.rmtree(place, ignore_errors=True)


def _try(name: str, call: Callable[[Path], str | None], place: Path) -> Primitive:
    try:
        place.mkdir()
        problem = call(place)
    except Refused as error:
        return Primitive(name, "unavailable", error.code)
    except OSError as error:
        return Primitive(name, "unavailable", errno.errorcode.get(error.errno or 0, "unknown"))
    return Primitive(name, "failed" if problem else "available", problem)


def _new_name(place: Path) -> str | None:
    source, target = place / "source", place / "target"
    source.mkdir()
    (source / "content").write_text("ours")
    rename_new(source, target)
    return None if (target / "content").is_file() and not source.exists() else "result_missing"


def _keeps(make: Callable[[Path], None]) -> Callable[[Path], str | None]:
    def call(place: Path) -> str | None:
        source, target = place / "source", place / "target"
        source.mkdir()
        make(target)
        before = os.lstat(target)
        try:
            rename_new(source, target)
        except Refused as error:
            if error.code != "target_not_empty":
                raise
        same = os.path.lexists(target) and os.path.samestat(before, os.lstat(target))
        return None if same and source.is_dir() else "target_replaced"

    return call


def _lock(place: Path) -> str | None:
    """`flock` has to hold against another process, and to end with its owner."""
    path = place / "lock"
    path.touch()
    command = [sys.executable, "-I", "-c", _LOCKS, str(path)]

    def other() -> int:
        return subprocess.run(command, capture_output=True, timeout=30, check=False).returncode  # noqa: S603

    with path.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if other() != 3:
            return "lock_not_exclusive"
    return None if other() == 0 else "lock_not_released"


def _confirm(place: Path) -> str | None:
    (place / "content").write_text("ours")
    sync(place / "content")
    sync(place)
    return None


_TRIES: dict[str, Callable[[Path], str | None]] = {
    "rename_to_a_new_name": _new_name,
    "keep_an_existing_file": _keeps(Path.touch),
    "keep_an_existing_folder": _keeps(Path.mkdir),
    "keep_a_link": _keeps(lambda target: target.symlink_to("nowhere")),
    "lock_between_processes": _lock,
    "confirm_on_disk": _confirm,
}

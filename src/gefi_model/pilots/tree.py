"""Copy chosen files of a commit into a new directory. The clone is only read."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from gefi_model.canonical import sha256_hex
from gefi_model.controller.patch import make_patch
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.ports import TestManifest

__all__ = ["apply_patch", "check_protected", "git", "make_patch", "materialise", "read_file"]
_ENVIRONMENT = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}


def git(directory: Path, *arguments: str, stdin: bytes = b"", outside: bool = False) -> bytes:
    """`outside`: the directory is no clone, and a repository around it must not be found."""
    environment = _ENVIRONMENT | {"PATH": os.environ.get("PATH", os.defpath), "HOME": os.environ.get("HOME", "/")}
    if outside:
        environment["GIT_CEILING_DIRECTORIES"] = str(directory.resolve().parent)
    done = subprocess.run(  # noqa: S603
        ["git", "--no-optional-locks", "-C", str(directory), *arguments],  # noqa: S607
        input=stdin,
        env=environment,
        capture_output=True,
        check=False,
        timeout=120,
    )
    if done.returncode:
        raise GefiModelError(ReasonCode.NOT_FOUND, f"git {arguments[0]} failed", detail={"exit_code": done.returncode})
    return done.stdout


def read_file(clone: Path, commit: str, path: str) -> bytes:
    return git(clone, "cat-file", "blob", f"{commit}:{path}")


def materialise(clone: Path, commit: str, load: tuple[str, ...], target: Path) -> int:
    """Write regular files only. Git's object names tie the bytes to the commit."""
    listed = git(clone, "ls-tree", "-r", "-z", commit, "--", *load).split(b"\0")
    entries = []
    for line in filter(None, listed):
        meta, _, name = line.partition(b"\t")
        mode, kind, blob = meta.split()
        if kind == b"blob" and mode in (b"100644", b"100755"):
            entries.append((blob, name.decode()))
    if not entries:
        raise GefiModelError(ReasonCode.NOT_FOUND, "the commit has none of the requested files")
    stream = git(clone, "cat-file", "--batch", stdin=b"".join(blob + b"\n" for blob, _ in entries))
    position = 0
    for blob, path in entries:
        end = stream.index(b"\n", position)
        identity, kind, size = stream[position:end].split()
        if identity != blob or kind != b"blob":
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "git returned another object")
        start = end + 1
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(stream[start : start + int(size)])
        position = start + int(size) + 1
    return len(entries)


def apply_patch(tree: Path, patch: bytes) -> None:
    """Inside a repository Git would skip every file that it does not find there, and report success."""
    try:
        git(tree, "apply", "--whitespace=nowarn", "-", stdin=patch, outside=True)
    except GefiModelError:
        raise PolicyError("patch_does_not_apply", "the patch does not apply to the base") from None


def check_protected(tree: Path, manifest: TestManifest) -> None:
    """The last check before tests run, on the bytes that will run."""
    for item in manifest.protected:
        file = tree / item.path
        if file.is_symlink() or not file.is_file() or sha256_hex(file.read_bytes()) != item.sha256:
            raise PolicyError(
                "protected_test_changed", "a protected test is not the frozen one", detail={"path": item.path}
            )

"""Bytes at one immutable commit. Never the working tree."""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from gefi_model.policy.common import GIT_SHA, Denied, in_scope, matching, path_key

MAX_FILE = 4 * 1024 * 1024
# No system or user configuration, prompts, replacement objects, lazy fetches or transports.
GIT_ENV = {
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    "HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_ALLOW_PROTOCOL": "",
    "LC_ALL": "C",
}
GIT_SAFE = tuple(
    part
    for setting in (
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "core.symlinks=false",
        "core.autocrlf=false",
        "safe.directory=*",
        "protocol.allow=never",
    )
    for part in ("-c", setting)
)


@dataclass(frozen=True)
class TreeFile:
    path: str
    data: bytes
    executable: bool = False


class Source(Protocol):
    @property
    def repo(self) -> str: ...

    @property
    def base_sha(self) -> str: ...

    def read(self, path: str, limit: int | None) -> bytes | None:
        """The bytes of a regular file, or None when the path does not exist. Links and submodules are refused."""
        ...

    def is_folder(self, path: str) -> bool:
        """False when the path does not exist. Refuses a file, link or submodule: nothing can lie beneath one."""
        ...

    def tree(self, scopes: tuple[str, ...], limit: int) -> list[TreeFile]:
        """Every file in the scopes, `limit` bytes at most in total. One link or submodule refuses the whole tree."""
        ...


def git(
    repository: Path,
    *arguments: str,
    stdin: bytes | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 60,
    refusal: str = "source_integrity_failed",
) -> bytes:
    """Run one fixed Git plumbing command with repository-supplied behaviour switched off."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed program, no shell, arguments from this package only
            ["git", *GIT_SAFE, "-C", str(repository), *arguments],  # noqa: S607 - PATH is fixed in GIT_ENV
            input=stdin or b"",
            capture_output=True,
            timeout=timeout,
            env={**GIT_ENV, **(env or {})},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Denied(refusal) from None
    if done.returncode:
        raise Denied(refusal)
    return done.stdout


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


class MemorySource:
    """Synthetic snapshot for tests. A value of None stands for a link or submodule. Folders follow from the paths."""

    def __init__(self, repo: str, base_sha: str, files: Mapping[str, bytes | None]) -> None:
        self.repo, self.base_sha = repo, matching(base_sha, GIT_SHA)
        self._files = dict(files)

    def read(self, path: str, limit: int | None) -> bytes | None:
        if path not in self._files and not self._has_children(path):
            return None
        data = self._files.get(path)
        if data is None:
            raise Denied("resource_type_forbidden")
        return data

    def _has_children(self, path: str) -> bool:
        return any(name.startswith(path + "/") for name in self._files)

    def is_folder(self, path: str) -> bool:
        if path in self._files:
            raise Denied("resource_type_forbidden")
        return self._has_children(path)

    def tree(self, scopes: tuple[str, ...], limit: int) -> list[TreeFile]:
        found = [TreeFile(path, self.read(path, None) or b"") for path in sorted(self._files) if in_scope(path, scopes)]
        if sum(len(item.data) for item in found) > limit:
            raise Denied("read_budget_exhausted")
        return found


class GitSource:
    """Reads blobs by tree entry, so checkout filters, links and later edits to the checkout have no effect."""

    def __init__(self, repo: str, path: Path, base_sha: str) -> None:
        self.repo, self.base_sha, self._path = repo, matching(base_sha, GIT_SHA), path
        if git(path, "rev-parse", "--verify", f"{base_sha}^{{commit}}").decode().strip() != base_sha:
            raise Denied("revision_mismatch")

    def _entry(self, path: str) -> list[bytes] | None:
        """Mode, kind, id and size of one tree entry."""
        literal = f":(literal){path_key(path)}"
        found = git(self._path, "ls-tree", "-z", "-l", "--full-tree", self.base_sha, "--", literal)
        return found.partition(b"\t")[0].split() if found else None

    def is_folder(self, path: str) -> bool:
        entry = self._entry(path)
        if entry is not None and entry[1] != b"tree":
            raise Denied("resource_type_forbidden")
        return entry is not None

    def read(self, path: str, limit: int | None) -> bytes | None:
        entry = self._entry(path)
        if entry is None:
            return None
        mode, _, identity, size = entry
        if mode not in (b"100644", b"100755"):
            raise Denied("resource_type_forbidden")
        if int(size) > MAX_FILE or (limit is not None and int(size) > limit):
            raise Denied("read_budget_exhausted")
        data = git(self._path, "cat-file", "blob", identity.decode())
        if blob_id(data) != identity.decode():
            raise Denied("source_integrity_failed")
        return data

    def tree(self, scopes: tuple[str, ...], limit: int) -> list[TreeFile]:
        if not scopes:
            return []
        literals = [f":(literal){path_key(scope)}" for scope in scopes]
        listed = git(self._path, "ls-tree", "-r", "-z", "-l", "--full-tree", self.base_sha, "--", *literals)
        entries: dict[str, tuple[str, str]] = {}
        for entry in filter(None, listed.split(b"\0")):
            meta, _, name = entry.partition(b"\t")
            mode, _, identity, size = meta.decode().split()
            if mode not in ("100644", "100755"):
                raise Denied("resource_type_forbidden")
            try:
                path = path_key(name.decode())
            except UnicodeDecodeError:
                raise Denied("path_malformed") from None
            entries[path] = (mode, identity)
            limit -= int(size)
        if limit < 0:
            raise Denied("read_budget_exhausted")
        asked = "".join(f"{identity}\n" for _, identity in entries.values()).encode()
        stream = memoryview(git(self._path, "cat-file", "--batch", stdin=asked))
        found = []
        for path, (mode, identity) in entries.items():
            header, _, _ = bytes(stream[:200]).partition(b"\n")
            start = len(header) + 1
            end = start + int(header.split()[2])
            data = bytes(stream[start:end])
            stream = stream[end + 1 :]
            if blob_id(data) != identity:
                raise Denied("source_integrity_failed")
            found.append(TreeFile(path, data, mode == "100755"))
        return found

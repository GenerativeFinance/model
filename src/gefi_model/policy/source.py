"""Bytes at one immutable commit. Never the working tree."""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from gefi_model.policy.common import GIT_SHA, Denied, matching, path_key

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


class Source(Protocol):
    @property
    def repo(self) -> str: ...

    @property
    def base_sha(self) -> str: ...

    def read(self, path: str, limit: int | None) -> bytes | None:
        """The bytes of a regular file, or None when the path does not exist. Links and submodules are refused."""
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
    """Synthetic snapshot for tests. A value of None stands for a link or submodule."""

    def __init__(self, repo: str, base_sha: str, files: Mapping[str, bytes | None]) -> None:
        self.repo, self.base_sha = repo, matching(base_sha, GIT_SHA)
        self._files = dict(files)

    def read(self, path: str, limit: int | None) -> bytes | None:
        if path not in self._files:
            return None
        data = self._files[path]
        if data is None:
            raise Denied("resource_type_forbidden")
        return data


class GitSource:
    """Reads blobs by tree entry, so checkout filters, links and later edits to the checkout have no effect."""

    def __init__(self, repo: str, path: Path, base_sha: str) -> None:
        self.repo, self.base_sha, self._path = repo, matching(base_sha, GIT_SHA), path
        if git(path, "rev-parse", "--verify", f"{base_sha}^{{commit}}").decode().strip() != base_sha:
            raise Denied("revision_mismatch")

    def read(self, path: str, limit: int | None) -> bytes | None:
        literal = f":(literal){path_key(path)}"
        found = git(self._path, "ls-tree", "-z", "-l", "--full-tree", self.base_sha, "--", literal)
        entries = [entry for entry in found.split(b"\0") if entry]
        if not entries:
            return None
        meta, _, name = entries[0].partition(b"\t")
        mode, kind, identity, size = meta.split()
        if len(entries) != 1 or name.decode() != path or kind != b"blob" or mode not in (b"100644", b"100755"):
            raise Denied("resource_type_forbidden")
        if int(size) > MAX_FILE or (limit is not None and int(size) > limit):
            raise Denied("read_budget_exhausted")
        data = git(self._path, "cat-file", "blob", identity.decode())
        if blob_id(data) != identity.decode():
            raise Denied("source_integrity_failed")
        return data

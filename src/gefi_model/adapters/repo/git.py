"""Read-only git access by full commit id. Nothing here reads a working tree or writes to a repository."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

from gefi_model.errors import GefiModelError

SHA = re.compile(r"[0-9a-f]{40}")
Entry = tuple[str, str]
Change = tuple[str, str | None, str | None]


class GitError(GefiModelError):
    """A Git object that is absent, ambiguous or does not match its id."""


def blob_id(data: bytes) -> str:
    return hashlib.sha1(  # noqa: S324 - Git object id, not a security digest
        b"blob %d\x00" % len(data) + data
    ).hexdigest()


class Git:
    """A repository addressed by objects. Replacement refs, hooks, pagers and lazy fetches are switched off."""

    def __init__(self, repo: str | Path) -> None:
        self.repo = str(repo)
        self._commits: set[str] = set()
        self._reachable: dict[str, frozenset[str]] = {}
        self._trees: dict[str, dict[str, Entry]] = {}
        self.read_blobs, self.read_bytes = 0, 0
        self._env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": "*",
        }

    def run(self, *args: str, data: bytes | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
        try:
            done = subprocess.run(  # noqa: S603 - fixed program, arguments never reach a shell
                ["git", "--no-replace-objects", "-C", self.repo, *args],  # noqa: S607 - PATH is the caller's
                input=data,
                capture_output=True,
                env=self._env,
                check=False,
            )
        except OSError as error:
            raise GitError("git_unavailable", type(error).__name__) from error
        if done.returncode not in ok:
            raise GitError("git_failed", f"{args[0]}: {done.stderr.decode(errors='replace').strip()[:300]}")
        return done.stdout

    def commit(self, sha: object) -> str:
        """`sha` itself, if it is a full id of a commit that is present. Branch names and prefixes are refused."""
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise GitError("commit_not_full_sha", repr(sha)[:80])
        if sha in self._commits:
            return sha
        try:
            found = self.run("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}").decode().strip()
        except GitError as error:
            raise GitError("commit_unknown", sha) from error
        if found != sha:
            raise GitError("commit_unknown", sha)
        self._commits.add(sha)
        return sha

    def tree_id(self, sha: str) -> str:
        return self.run("rev-parse", f"{self.commit(sha)}^{{tree}}").decode().strip()

    def ls_tree(self, sha: str, *paths: str) -> dict[str, Entry]:
        """{path: (mode, object id)} of every entry; submodules keep mode 160000 and symlinks 120000."""
        if not paths and sha in self._trees:  # a commit's tree never changes
            return dict(self._trees[sha])
        args = ["ls-tree", "-r", "-z", "--full-tree", self.commit(sha)]
        if paths:
            args += ["--", *paths]
        out = {}
        for record in self.run(*args).split(b"\x00"):
            if record:
                meta, path = record.split(b"\t", 1)
                mode, _, oid = meta.decode().split(" ")
                out[path.decode("utf-8", "surrogateescape")] = (mode, oid)
        if not paths:
            self._trees[sha] = dict(out)
        return out

    def blobs(self, oids: Iterable[str]) -> dict[str, bytes]:
        """Blob contents, each re-hashed: bytes that do not match their id are refused."""
        wanted = sorted(set(oids))
        if not wanted:
            return {}
        raw, out, at = self.run("cat-file", "--batch", data="".join(o + "\n" for o in wanted).encode()), {}, 0
        for oid in wanted:
            end = raw.index(b"\n", at)
            header = raw[at:end].decode().split(" ")
            if len(header) != 3 or header[1] != "blob":
                raise GitError("blob_unavailable", oid)
            size = int(header[2])
            data = raw[end + 1 : end + 1 + size]
            if blob_id(data) != oid:
                raise GitError("blob_digest_mismatch", oid)
            out[oid], at = data, end + size + 2
        self.read_blobs += len(out)
        self.read_bytes += sum(map(len, out.values()))
        return out

    def sizes(self, oids: Iterable[str]) -> dict[str, int]:
        """{object id: bytes}, without the contents. `ls-tree -l` would open every object of the commit for this."""
        wanted = sorted(set(oids))
        if not wanted:
            return {}
        out = {}
        for line in self.run("cat-file", "--batch-check", data="".join(o + "\n" for o in wanted).encode()).splitlines():
            parts = line.decode().split(" ")
            if len(parts) != 3 or parts[1] != "blob":
                raise GitError("blob_unavailable", parts[0])
            out[parts[0]] = int(parts[2])
        return out

    def show(self, sha: str, path: str) -> bytes:
        entry = self.ls_tree(sha, path).get(path)
        if entry is None:
            raise GitError("path_not_in_tree", path)
        return self.blobs([entry[1]])[entry[1]]

    def history(self, sha: str) -> frozenset[str]:
        """Every commit reachable from `sha`, itself included."""
        if sha not in self._reachable:
            self._reachable[sha] = frozenset(self.run("rev-list", self.commit(sha)).decode().split())
        return self._reachable[sha]

    def is_ancestor(self, old: str, new: str) -> bool:
        return self.commit(old) in self.history(new)

    def merge_base(self, a: str, b: str) -> str | None:
        return self.run("merge-base", self.commit(a), self.commit(b), ok=(0, 1)).decode().strip() or None

    def changes(self, old: str, new: str) -> dict[str, Change]:
        """{path: (status, old blob, new blob)}. A rename is a delete and an add: rename detection is a heuristic."""
        parts = self.run(
            "diff-tree", "-r", "-z", "--no-renames", "--no-commit-id", self.commit(old), self.commit(new)
        ).split(b"\x00")
        out = {}
        for meta, path in zip(parts[0::2], parts[1::2], strict=False):
            _, _, before, after, status = meta.decode().lstrip(":").split(" ")
            out[path.decode("utf-8", "surrogateescape")] = (
                status[0],
                None if set(before) == {"0"} else before,
                None if set(after) == {"0"} else after,
            )
        return out

    def is_shallow(self) -> bool:
        return self.run("rev-parse", "--is-shallow-repository").decode().strip() == "true"

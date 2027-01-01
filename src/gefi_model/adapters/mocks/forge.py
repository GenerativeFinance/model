"""A code host made of one local bare Git repository. Commits and branches are real; the rest is kept in memory.

It opens no connection and refuses a repository that has a remote. A `fault` hook lets a test lose an answer before or
after the effect took place, which is what a real network does.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from gefi_model.contracts import Integration
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.ports import CheckRun, CommitInfo, Pull, PullReview, PullState, Seen

_FIXED_TIME = "2026-01-01T00:00:00Z"
_ZERO = "0" * 40


def _git(repository: Path, *arguments: str, stdin: bytes = b"", index: Path | None = None) -> str:
    environment = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(repository),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "file",
        **{f"GIT_{who}_DATE": _FIXED_TIME for who in ("AUTHOR", "COMMITTER")},
        **({"GIT_INDEX_FILE": str(index)} if index else {}),
    }
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(repository), *arguments],  # noqa: S607
        input=stdin,
        env=environment,
        capture_output=True,
        check=False,
        timeout=120,
    )
    if done.returncode:
        raise GefiModelError("forge_error", f"git {arguments[0]} failed")
    return done.stdout.decode("utf-8", "replace")


@dataclass
class LocalForge:
    repo: str
    repository: Path
    identity: str = "gefi-workflow"
    fault: Callable[[str], None] = lambda point: None
    base_branch: str = "main"
    calls: list[str] = field(default_factory=list)
    integration = Integration.MOCK

    def __post_init__(self) -> None:
        if not self.repository.is_dir() or _git(self.repository, "rev-parse", "--is-bare-repository").strip() != "true":
            raise PolicyError("forge_not_local", "the local forge needs a bare repository on this disk")
        if _git(self.repository, "remote").strip():
            raise PolicyError("forge_not_local", "the local forge refuses a repository with a remote")
        self._pulls: dict[int, Pull] = {}
        self._comments: dict[int, list[tuple[str, str]]] = {}
        self._reviews: dict[int, list[PullReview]] = {}
        self._checks: dict[str, tuple[CheckRun, ...]] = {}

    @classmethod
    def from_commit(cls, repo: str, clone: Path, commit: str, target: Path, branch: str = "main") -> LocalForge:
        """A new repository whose only branch is `commit`. Objects are read from the clone, which is never written."""
        target.mkdir(parents=True)
        _git(target, "init", "--quiet", "--bare", "--template=")
        objects = _git(clone, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
        (target / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (target / "objects" / "info" / "alternates").write_text(objects + "\n")
        _git(target, "update-ref", f"refs/heads/{branch}", commit)
        return cls(repo, target)

    # The port ----------------------------------------------------------------------------------------------------

    def head(self, repo: str, branch: str) -> str | None:
        self._mine(repo)
        text = _git(self.repository, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}").strip()
        return text or None

    def branches(self, repo: str) -> tuple[tuple[str, str], ...]:
        self._mine(repo)
        listed = _git(self.repository, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/gefi/")
        return tuple((name, sha) for name, _, sha in (line.partition(" ") for line in listed.splitlines()))

    def commit_info(self, repo: str, commit_sha: str) -> CommitInfo:
        self._mine(repo)
        author, parents, message = _git(
            self.repository, "log", "-1", "--format=%an%x00%P%x00%B", commit_sha
        ).split("\0", 2)  # fmt: skip
        return CommitInfo(author, parents, message)

    def contains(self, repo: str, commit_sha: str, base_sha: str, patch: bytes) -> bool:
        self._mine(repo)
        with tempfile.TemporaryDirectory(prefix="gefi-forge-") as folder:
            wanted = self._tree(Path(folder) / "index", base_sha, patch)
        return _git(self.repository, "rev-parse", f"{commit_sha}^{{tree}}").strip() == wanted

    def pulls(self, repo: str) -> tuple[Pull, ...]:
        self._mine(repo)
        return tuple(self._as_now(pull) for pull in self._pulls.values())

    def comments(self, repo: str, number: int) -> tuple[str, ...]:
        self._mine(repo)
        return tuple(body for author, body in self._comments.get(number, []) if author == self.identity)

    def pull_state(self, repo: str, number: int) -> PullState:
        self._mine(repo)
        found = self._pulls.get(number)
        if found is None:
            return PullState(False, "", "", "")
        now = self._as_now(found)
        return PullState(True, now.branch, now.base, now.head_sha)

    def checks(self, repo: str, commit_sha: str) -> Seen[CheckRun]:
        self._mine(repo)
        found = self._checks.get(commit_sha, ())
        return Seen(tuple(replace(run, commit_sha=run.commit_sha or commit_sha) for run in found))

    def reviews(self, repo: str, number: int) -> Seen[PullReview]:
        self._mine(repo)
        return Seen(tuple(self._reviews.get(number, ())))

    def create_branch(
        self, repo: str, branch: str, commit_sha: str, still_allowed: Callable[[], object] = lambda: None
    ) -> None:
        with self._write(repo, "create_branch"):
            if self.head(repo, branch) is not None:
                raise PolicyError(ReasonCode.CONFLICT, "the branch exists")
            still_allowed()
            _git(self.repository, "update-ref", f"refs/heads/{branch}", commit_sha, _ZERO)

    def commit(
        self,
        repo: str,
        branch: str,
        parent: str,
        base_sha: str,
        patch: bytes,
        message: str,
        still_allowed: Callable[[], object] = lambda: None,
    ) -> str:
        with self._write(repo, "commit"), tempfile.TemporaryDirectory(prefix="gefi-forge-") as folder:
            if self.head(repo, branch) != parent:
                raise PolicyError(ReasonCode.CONFLICT, "the branch has moved")
            new = self._build(Path(folder) / "index", parent, base_sha, patch, message, self.identity)
            self.fault("commit:built")
            still_allowed()
            _git(self.repository, "update-ref", f"refs/heads/{branch}", new, parent)
            return new

    def open_draft(
        self,
        repo: str,
        branch: str,
        base: str,
        title: str,
        body: str,
        still_allowed: Callable[[], object] = lambda: None,
    ) -> int:
        with self._write(repo, "open_draft"):
            if any(pull.branch == branch for pull in self._pulls.values()):
                raise PolicyError(ReasonCode.CONFLICT, "the branch already has an open pull request")
            still_allowed()
            return self._open(branch, base, self.identity, body, draft=True)

    def comment(self, repo: str, number: int, body: str, still_allowed: Callable[[], object] = lambda: None) -> None:
        with self._write(repo, "comment"):
            still_allowed()
            self._comments[number].append((self.identity, body))

    # What other people and services do ---------------------------------------------------------------------------

    def simulate_pull(self, branch: str, patch: bytes, author: str, base: str = "main", body: str = "") -> int:
        """Somebody else's work, made without this workflow."""
        start = self.head(self.repo, base)
        assert start is not None  # noqa: S101
        with tempfile.TemporaryDirectory(prefix="gefi-forge-") as folder:
            new = self._build(Path(folder) / "index", start, start, patch, "Other work", author)
        _git(self.repository, "update-ref", f"refs/heads/{branch}", new, _ZERO)
        return self._open(branch, base, author, body, draft=False)

    def simulate_push(self, branch: str, patch: bytes, author: str, message: str = "Pushed by hand") -> str:
        parent = self.head(self.repo, branch)
        assert parent is not None  # noqa: S101
        with tempfile.TemporaryDirectory(prefix="gefi-forge-") as folder:
            new = self._build(Path(folder) / "index", parent, parent, patch, message, author)
        _git(self.repository, "update-ref", f"refs/heads/{branch}", new, parent)
        return new

    def simulate_checks(self, commit_sha: str, *checks: CheckRun) -> None:
        self._checks[commit_sha] = checks

    def simulate_review(self, number: int, review: PullReview) -> None:
        self._reviews[number].append(review)

    def simulate_ready(self, number: int) -> None:
        """A person marks the draft ready. The workflow cannot."""
        self._pulls[number] = replace(self._pulls[number], draft=False)

    def simulate_retarget(self, number: int, base: str) -> None:
        """A person points the pull request at another branch."""
        self._pulls[number] = replace(self._pulls[number], base=base)

    def simulate_close(self, number: int) -> None:
        del self._pulls[number]

    # Internals ---------------------------------------------------------------------------------------------------

    def _mine(self, repo: str) -> None:
        if repo.casefold() != self.repo.casefold():
            raise PolicyError(ReasonCode.REPOSITORY_DENIED, "this forge serves another repository")

    def _write(self, repo: str, name: str) -> _Write:
        self._mine(repo)
        return _Write(self, name)

    def _open(self, branch: str, base: str, author: str, body: str, *, draft: bool) -> int:
        number = len(self._comments) + 1
        self._pulls[number] = Pull(number, branch, base, "", author, body, draft, ())
        self._comments[number], self._reviews[number] = [], []
        return number

    def _as_now(self, pull: Pull) -> Pull:
        head = self.head(self.repo, pull.branch) or ""
        listed = _git(self.repository, "diff", "--name-only", "-z", f"{pull.base}...{head}").split("\0")
        return replace(pull, head_sha=head, paths=tuple(filter(None, listed)))

    def _build(self, index: Path, parent: str, base: str, patch: bytes, message: str, author: str) -> str:
        tree = self._tree(index, base, patch)
        identity = ("-c", f"user.name={author}", "-c", f"user.email={author}@example.invalid")
        return _git(self.repository, *identity, "commit-tree", tree, "-p", parent, "-m", message).strip()

    def _tree(self, index: Path, base: str, patch: bytes) -> str:
        _git(self.repository, "read-tree", base, index=index)
        try:
            _git(self.repository, "apply", "--cached", "--whitespace=nowarn", "-", stdin=patch, index=index)
        except GefiModelError:
            raise PolicyError("patch_does_not_apply", "the patch does not apply to the base") from None
        return _git(self.repository, "write-tree", index=index).strip()


class _Write:
    """Calls the fault hook before and after an effect, and counts the effects that took place."""

    def __init__(self, forge: LocalForge, name: str) -> None:
        self._forge, self._name = forge, name

    def __enter__(self) -> None:
        self._forge.fault(f"{self._name}:before")

    def __exit__(self, kind: object, error: object, trace: object) -> None:
        if kind is None:
            self._forge.calls.append(self._name)
            self._forge.fault(f"{self._name}:after")

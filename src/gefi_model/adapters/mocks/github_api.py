"""GitHub's REST answers for `adapters/github/forge.py`, over a local bare repository. It opens no connection.

It answers only the requests that the forge makes, in the shapes of GitHub's documentation. No test here shows that the
real service answers the same way.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from gefi_model.adapters.github.client import Response
from gefi_model.adapters.mocks.forge import _ZERO, LocalForge, _git
from gefi_model.contracts import Integration
from gefi_model.errors import GefiModelError
from gefi_model.ports import CheckRun

REPOSITORY_ID = 4242
_CONCLUSION = {"passed": "success", "failed": "failure", "skipped": "skipped", "canceled": "cancelled"}
ACTIONS = 15368


@dataclass
class FakeGitHub:
    """`fail` may answer in place of the service, or raise before it. `LocalForge.fault` still breaks single effects."""

    local: LocalForge
    page: int = 100
    login: str = ""
    """The account of the token, if it is not the workflow's."""
    fail: Callable[[str, str], Response | None] = lambda method, path: None
    requests: list[tuple[str, str]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    accounts: dict[str, int] = field(default_factory=lambda: {"reader": 41, "Reader": 41, "Reader[bot]": 41})
    """Overrides of the repository's own description."""
    statuses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    integration = Integration.MOCK

    def send(self, method: str, path: str, query: Mapping[str, str], body: Mapping[str, Any] | None) -> Response:
        self.requests.append((method, path))
        if (answer := self.fail(method, path)) is not None:
            return answer
        if (method, path) == ("GET", "/user"):
            return _json(200, {"login": self.login or self.local.identity})
        prefix = f"/repos/{self.local.repo}"
        if path != prefix and not path.startswith(f"{prefix}/"):
            return _json(404, {"message": "Not Found"})
        rest = path.removeprefix(prefix).removeprefix("/")
        for verb, pattern, action in _ACTIONS:
            if verb == method and (match := re.fullmatch(pattern, rest)):
                status, value = action(self, *match.groups(), **({"body": body} if body is not None else {}))
                return self._paged(status, value, query)
        return _json(404, {"message": "Not Found"})

    def _paged(self, status: int, value: Any, query: Mapping[str, str]) -> Response:
        size, number = min(int(query.get("per_page", self.page)), self.page), int(query.get("page", 1))
        if isinstance(value, dict) and "total_count" in value:
            return _json(
                status,
                {k: v[size * (number - 1) : size * number] if isinstance(v, list) else v for k, v in value.items()},
            )
        if not isinstance(value, list):
            return _json(status, value)
        items = value
        more = len(items) > size * number
        return _json(status, items[size * (number - 1) : size * number], {"link": '<x>; rel="next"'} if more else {})

    def _repository(self) -> tuple[int, Any]:
        return 200, {"id": REPOSITORY_ID, "full_name": self.local.repo, "archived": False} | self.facts

    def _ref(self, branch: str) -> tuple[int, Any]:
        head = self.local.head(self.local.repo, branch)
        return (200, _reference(branch, head)) if head else (404, {"message": "Not Found"})

    def _refs(self, prefix: str) -> tuple[int, Any]:
        listed = _git(self.local.repository, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/")
        rows = [line.split() for line in listed.splitlines()]
        return 200, [_reference(name, sha) for name, sha in rows if name.startswith(prefix)]

    def _commit(self, sha: str) -> tuple[int, Any]:
        author, committer, tree, parents, message = _git(
            self.local.repository, "log", "-1", "--format=%an%x00%cn%x00%T%x00%P%x00%B", sha
        ).split("\0", 4)
        return 200, {
            "sha": sha,
            "author": {"login": author},
            "committer": {"login": committer},
            "parents": [{"sha": parent} for parent in parents.split()],
            "commit": {"message": message.rstrip("\n"), "tree": {"sha": tree}},
        }

    def _tree(self, sha: str) -> tuple[int, Any]:
        rows = _git(self.local.repository, "ls-tree", "-z", sha).split("\0")
        entries = []
        for row in filter(None, rows):
            meta, name = row.split("\t", 1)
            mode, kind, entry = meta.split()
            entries.append({"path": name, "mode": mode, "type": kind, "sha": entry})
        return 200, {"sha": sha, "tree": entries, "truncated": False}

    def _blob(self, sha: str) -> tuple[int, Any]:
        content = _git(self.local.repository, "cat-file", "blob", sha).encode()
        encoded = base64.encodebytes(content).decode()
        return 200, {"sha": sha, "content": encoded, "encoding": "base64", "size": len(content)}

    def _pulls(self) -> tuple[int, Any]:
        return 200, [
            {
                "number": pull.number,
                "head": {"ref": pull.branch, "sha": pull.head_sha, "repo": {"id": REPOSITORY_ID}},
                "base": {"ref": pull.base, "repo": {"id": REPOSITORY_ID}},
                "user": {"login": pull.author},
                "body": pull.body,
                "draft": pull.draft,
            }
            for pull in self.local.pulls(self.local.repo)
        ]

    def _pull(self, number: str) -> tuple[int, Any]:
        found = next((pull for pull in self._pulls()[1] if pull["number"] == int(number)), None)
        if found is None and int(number) in self.local._comments:
            gone = {"ref": "gone", "sha": _ZERO, "repo": {"id": REPOSITORY_ID}}
            return 200, {"number": int(number), "state": "closed", "head": gone, "base": gone}
        return (200, {**found, "state": "open"}) if found else (404, {"message": "Not Found"})

    def _files(self, number: str) -> tuple[int, Any]:
        found = next((p for p in self.local.pulls(self.local.repo) if p.number == int(number)), None)
        return (200, [{"filename": path} for path in found.paths]) if found else (404, {})

    def _reviews(self, number: str) -> tuple[int, Any]:
        return 200, [
            {
                "user": {
                    "login": review.author,
                    "id": self.accounts.get(review.author, 999),
                    "type": "Bot" if review.author.endswith("[bot]") else "User",
                },
                "id": review.review_id or place,
                "submitted_at": review.at or f"2026-01-01T00:00:{place:02}Z",
                "state": review.verdict.upper(),
                "commit_id": review.commit_sha,
                "body": review.text,
            }
            for place, review in enumerate(self.local.reviews(self.local.repo, int(number)).items, start=1)
        ]

    def _comments(self, number: str) -> tuple[int, Any]:
        return 200, [{"user": {"login": who}, "body": text} for who, text in self.local._comments.get(int(number), [])]

    def _checked(self, sha: str) -> list[tuple[int, CheckRun]]:
        """A check without a source is one of Actions, in a workflow of its own."""
        return [
            (  # GitHub's numbers are its own for each commit.
                check.check_id or place,
                replace(
                    check,
                    source=check.source or f"app:{ACTIONS}",
                    run_id=check.run_id or int(sha[:8], 16),
                ),
            )
            for place, check in enumerate(self.local.checks(self.local.repo, sha).items, start=int(sha[:8], 16))
        ]

    def _check_runs(self, sha: str) -> tuple[int, Any]:
        runs = [
            {
                "id": number,
                "name": check.name,
                "head_sha": check.commit_sha,
                "app": {"id": int(check.source.removeprefix("app:"))},
                "check_suite": {"id": 1000 + check.run_id},
                "started_at": check.at or "2026-01-01T00:00:00Z",
                "status": "in_progress" if check.status == "pending" else "completed",
                "conclusion": _CONCLUSION.get(check.status),
                "output": {"title": None, "summary": "", "text": check.log.decode("utf-8", "replace")},
            }
            for number, check in self._checked(sha)
            if check.source.startswith("app:")
        ]
        return 200, {"total_count": len(runs), "check_runs": runs}

    def _runs(self) -> tuple[int, Any]:
        """Of every commit. The forge asks for one, and the answer names it through the suite."""
        found = {(sha, check.run_id): check for sha in self.local._checks for _, check in self._checked(sha)}
        runs = [
            {
                "id": number, "head_sha": sha, "check_suite_id": 1000 + number,
                "path": check.workflow or ".github/workflows/ci.yml", "event": check.event or "pull_request",
                "status": "completed" if check.settled else "in_progress",
            }
            for (sha, number), check in found.items()
        ]  # fmt: skip
        return 200, {"total_count": len(runs), "workflow_runs": runs}

    def _jobs(self, run: str) -> tuple[int, Any]:
        jobs = [
            {"id": number, "run_id": check.run_id, "name": check.name, "run_attempt": check.attempt or 1}
            for sha in self.local._checks
            for number, check in self._checked(sha)
            if check.run_id == int(run) and check.current and check.source == f"app:{ACTIONS}"
        ]
        return 200, {"total_count": len(jobs), "jobs": jobs}

    def _statuses(self, sha: str) -> tuple[int, Any]:
        return 200, self.statuses.get(sha, [])

    def _new_ref(self, body: Mapping[str, Any]) -> tuple[int, Any]:
        branch = body["ref"].removeprefix("refs/heads/")
        if self.local.head(self.local.repo, branch) is not None:
            return 422, {"message": "Reference already exists"}
        with self.local._write(self.local.repo, "create_branch"):
            _git(self.local.repository, "update-ref", body["ref"], body["sha"], _ZERO)
        return 201, _reference(branch, body["sha"])

    def _new_blob(self, body: Mapping[str, Any]) -> tuple[int, Any]:
        text = base64.b64decode(body["content"])
        return 201, {"sha": _git(self.local.repository, "hash-object", "-w", "--stdin", stdin=text).strip()}

    def _new_tree(self, body: Mapping[str, Any]) -> tuple[int, Any]:
        index = self.local.repository / "github-index"
        index.unlink(missing_ok=True)
        _git(self.local.repository, "read-tree", body["base_tree"], index=index)
        # A mode of zero removes the path.
        rows = [
            f"{entry['mode']} {entry['sha']}\t{entry['path']}\n" if entry["sha"] else f"0 {_ZERO}\t{entry['path']}\n"
            for entry in body["tree"]
        ]
        _git(self.local.repository, "update-index", "--index-info", stdin="".join(rows).encode(), index=index)
        return 201, {"sha": _git(self.local.repository, "write-tree", index=index).strip()}

    def _new_commit(self, body: Mapping[str, Any]) -> tuple[int, Any]:
        who = self.local.identity
        identity = ("-c", f"user.name={who}", "-c", f"user.email={who}@example.invalid")
        parents = [part for parent in body["parents"] for part in ("-p", parent)]
        made = _git(self.local.repository, *identity, "commit-tree", body["tree"], *parents, "-m", body["message"])
        return 201, {"sha": made.strip()}

    def _move(self, branch: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        with self.local._write(self.local.repo, "commit"):
            head = self.local.head(self.local.repo, branch)
            try:
                _git(self.local.repository, "merge-base", "--is-ancestor", str(head), body["sha"])
            except GefiModelError:
                return 422, {"message": "Update is not a fast forward"}
            _git(self.local.repository, "update-ref", f"refs/heads/{branch}", body["sha"], str(head))
        return 200, _reference(branch, body["sha"])

    def _new_pull(self, body: Mapping[str, Any]) -> tuple[int, Any]:
        if any(pull.branch == body["head"] for pull in self.local._pulls.values()):
            return 422, {"message": "A pull request already exists"}
        with self.local._write(self.local.repo, "open_draft"):
            number = self.local._open(
                body["head"], body["base"], self.local.identity, body["body"], draft=body["draft"]
            )
        return 201, {"number": number, "draft": body["draft"], "base": {"repo": {"id": REPOSITORY_ID}}}

    def _new_comment(self, number: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        self.local.comment(self.local.repo, int(number), body["body"])
        return 201, {"id": 1}


def _reference(branch: str, sha: str) -> dict[str, Any]:
    return {"ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": sha}}


def _json(status: int, value: Any, headers: dict[str, str] | None = None) -> Response:
    return Response(status, headers or {}, json.dumps(value).encode())


_ACTIONS: tuple[tuple[str, str, Callable[..., tuple[int, Any]]], ...] = (
    ("GET", "", FakeGitHub._repository),
    ("GET", "git/ref/heads/(.+)", FakeGitHub._ref),
    ("GET", "git/matching-refs/heads/(.+)", FakeGitHub._refs),
    ("GET", "commits/([0-9a-f]{40})", FakeGitHub._commit),
    ("GET", "commits/([0-9a-f]{40})/check-runs", FakeGitHub._check_runs),
    ("GET", "commits/([0-9a-f]{40})/statuses", FakeGitHub._statuses),
    ("GET", "actions/runs", FakeGitHub._runs),
    ("GET", r"actions/runs/(\d+)/jobs", FakeGitHub._jobs),
    ("GET", "git/trees/([0-9a-f]{40})", FakeGitHub._tree),
    ("GET", "git/blobs/([0-9a-f]{40})", FakeGitHub._blob),
    ("GET", "pulls", FakeGitHub._pulls),
    ("GET", r"pulls/(\d+)", FakeGitHub._pull),
    ("GET", r"pulls/(\d+)/files", FakeGitHub._files),
    ("GET", r"pulls/(\d+)/reviews", FakeGitHub._reviews),
    ("GET", r"issues/(\d+)/comments", FakeGitHub._comments),
    ("POST", "git/refs", FakeGitHub._new_ref),
    ("POST", "git/blobs", FakeGitHub._new_blob),
    ("POST", "git/trees", FakeGitHub._new_tree),
    ("POST", "git/commits", FakeGitHub._new_commit),
    ("PATCH", "git/refs/heads/(.+)", FakeGitHub._move),
    ("POST", "pulls", FakeGitHub._new_pull),
    ("POST", r"issues/(\d+)/comments", FakeGitHub._new_comment),
)

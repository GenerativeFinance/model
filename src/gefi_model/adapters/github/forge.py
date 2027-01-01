"""Drafts on GitHub, in one test repository that a person named. Off by default: nothing in this package builds one.

`GitHubForge` implements `ports.Forge`. It needs a `ForgeGrant`, which names one repository, one account, one base
branch and an end, and a `Sender` that the caller made with a token. No setting and no command creates either of them.

Every request passes `ROUTES`, a closed list of a method and a path. No route can merge, approve, mark ready, delete,
force or write to a branch outside `gefi/`. The product, this repository and any repository other than the granted one
are refused before anything is sent.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import json
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Protocol, Self

from pydantic import Field, model_validator

from gefi_model.adapters.github.client import HOST, MAX_PAGES, GitHubReader, HttpsTransport, Response, _NoRedirect
from gefi_model.contracts import Contract, Integration, Principal, parse_timestamp
from gefi_model.contracts.common import (
    Model,
    Positive,
    RepoName,
    ShortText,
    Timestamp,
    inconsistent,
    require_order,
    require_unique,
)
from gefi_model.controller.patch import changed_paths
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.paths import normalize_path
from gefi_model.pilots.tree import apply_patch
from gefi_model.ports import CheckRun, CommitInfo, Pull, PullReview, PullState, Seen

PREFIX = "gefi/"
NEVER = frozenset({"generativefinance/gefi", "generativefinance/model"})
"""The product and this repository. No grant can open them."""
MAX_GRANT = timedelta(days=7)
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_LOG_BYTES = 64 * 1024

GUARDED = (".github", ".gitmodules", ".gitattributes")
"""A workflow file on a branch already runs with the repository's rights. No draft of this workflow brings one."""

Status = Literal["pending", "passed", "failed", "skipped", "canceled", "unavailable"]
_STATES: dict[str, Status] = {
    "success": "passed", "pending": "pending", "skipped": "skipped", "neutral": "skipped", "cancelled": "canceled",
    "failure": "failed", "error": "failed", "timed_out": "failed", "startup_failure": "failed",
    "action_required": "pending", "stale": "unavailable",
}  # fmt: skip
"""Of check runs and commit statuses. A word that is not here is `unavailable`, never a pass or a failure."""

ACTIONS = 15368
"""GitHub Actions. Its checks count only if the workflow's own list of jobs names them: a workflow may also write a
check with any name through the API."""
_UNREAD = frozenset(
    {
        "throttled",
        "too_many_pages",
        "unexpected_response",
        "changed_while_reading",
        ReasonCode.UNAVAILABLE,
        ReasonCode.NOT_FOUND,
    }
)

_SHA = r"[0-9a-f]{40}"
_OURS = r"gefi/[A-Za-z0-9][A-Za-z0-9._-]{0,100}"
_ANY_BRANCH = r"(?!.*(?:\.\.|//|@\{))[A-Za-z0-9][A-Za-z0-9._/-]{0,200}"
WHO = "(token)"
"""Asks who the token belongs to: the one question outside the repository. No branch or path has this name."""

ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (method, re.compile(path))
    for method, path in (
        ("GET", ""),
        ("GET", rf"git/ref/heads/{_ANY_BRANCH}"),
        ("GET", rf"git/matching-refs/heads/{PREFIX}"),
        ("GET", rf"git/(?:trees|blobs)/{_SHA}"),
        ("GET", rf"commits/{_SHA}(?:/check-runs|/statuses)?"),
        ("GET", r"actions/runs(?:/\d{1,19}/jobs)?"),
        ("GET", r"pulls(?:/\d{1,9}(?:/(?:files|reviews))?)?"),
        ("GET", r"issues/\d{1,9}/comments"),
        ("POST", r"git/(?:refs|blobs|trees|commits)"),
        ("POST", r"pulls"),
        ("POST", r"issues/\d{1,9}/comments"),
        ("PATCH", rf"git/refs/heads/{_OURS}"),
    )
)


class NamedReviewer(Model):
    """A login can change hands. The number of the account cannot, so both must fit."""

    login: ShortText
    account_id: Positive


class ForgeGrant(Contract):
    """An owner's permission to try the workflow on one test repository. It permits drafts and nothing after them."""

    CONTRACT: ClassVar[str] = "gefi.model.forge-grant.v1"
    contract: Literal["gefi.model.forge-grant.v1"] = "gefi.model.forge-grant.v1"

    purpose: Literal["test_repository"]
    repo: RepoName
    repository_id: Positive = Field(
        description="GitHub's own number. A renamed or replaced repository has another one."
    )
    account: ShortText = Field(description="The login that writes. The token must belong to it.")
    base_branch: ShortText
    max_writes: Annotated[int, Field(ge=1, le=500)] = Field(
        description="Write requests that one forge object may send. A restart counts anew."
    )
    reviewers: Annotated[tuple[NamedReviewer, ...], Field(max_length=20)] = Field(
        default=(),
        description="The people whose reviews count. Nobody else can ask for a revision or approve.",
    )
    granted_by: Principal
    identity_assurance: Literal["claimed"] = "claimed"
    granted_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _narrow(self) -> Self:
        require_order(self.granted_at, self.expires_at, "the grant")
        if parse_timestamp(self.expires_at) - parse_timestamp(self.granted_at) > MAX_GRANT:
            raise inconsistent("a grant lasts at most seven days")
        if self.granted_by.kind != "human" or self.granted_by.id.casefold() == self.account.casefold():
            raise inconsistent("a person other than the writing account grants it")
        if self.account.casefold() in {who.login.casefold() for who in self.reviewers}:
            raise inconsistent("the writing account does not review")
        require_unique([str(who.account_id) for who in self.reviewers], "reviewer")
        if self.repo.casefold() in NEVER:
            raise inconsistent("this repository can never be a test repository")
        if self.base_branch.startswith(PREFIX) or not re.fullmatch(_ANY_BRANCH, self.base_branch):
            raise inconsistent("the base is an ordinary branch")
        return self


class Sender(Protocol):
    """One request to GitHub's API. `integration` says whether GitHub is real."""

    @property
    def integration(self) -> Integration: ...

    def send(self, method: str, path: str, query: Mapping[str, str], body: Mapping[str, Any] | None) -> Response: ...


class HttpsSender:
    """HTTPS to api.github.com with a token. Only a person's own program makes one, and no test sends with it."""

    integration = Integration.INTEGRATED

    def __init__(self, token: Callable[[], str], timeout: float = 30) -> None:
        self._token, self._timeout = token, timeout
        self._opener = urllib.request.build_opener(_NoRedirect)

    def send(self, method: str, path: str, query: Mapping[str, str], body: Mapping[str, Any] | None) -> Response:
        url = urllib.parse.urlunsplit(("https", HOST, urllib.parse.quote(path), urllib.parse.urlencode(query), ""))
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "gefi-model",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {self._token()}",
        }
        data = None if body is None else json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310 - fixed scheme
        try:
            with self._opener.open(request, timeout=self._timeout) as reply:
                return HttpsTransport._read(reply.status, reply.headers, reply)
        except urllib.error.HTTPError as reply:
            with reply:
                return HttpsTransport._read(reply.code, reply.headers, reply)
        except (OSError, http.client.HTTPException) as error:
            # The request may have arrived. The caller asks the forge before it sends anything again.
            raise GefiModelError(ReasonCode.UNAVAILABLE, f"no answer from GitHub: {type(error).__name__}") from None


@dataclass(frozen=True)
class _Guard:
    """The only way to the sender: a request without a route is refused here, whoever asks."""

    sender: Sender
    repo: str
    sent: list[str] = field(default_factory=list)
    """The method of every request, to count them."""

    def send(
        self, method: str, path: str, query: Mapping[str, str] | None = None, body: Mapping[str, Any] | None = None
    ) -> Response:
        if not any(method == verb and route.fullmatch(path) for verb, route in ROUTES):
            raise PolicyError("route_denied", "no such request is allowed", detail={"method": method})
        # A path of the closed list still carries a body, and two bodies could do more than the path says.
        if method == "PATCH" and (body is None or set(body) != {"sha", "force"} or body["force"] is not False):
            raise PolicyError("route_denied", "a branch only moves forward")
        if path == "git/refs" and not re.fullmatch(rf"refs/heads/{_OURS}", str((body or {}).get("ref"))):
            raise PolicyError("route_denied", "only branches of this workflow are made")
        if (method, path) == ("POST", "pulls"):
            if (body or {}).get("draft") is not True:
                raise PolicyError("route_denied", "only drafts are opened")
            if not re.fullmatch(_OURS, str((body or {}).get("head"))):
                raise PolicyError("route_denied", "a draft comes from a branch of this workflow")
        self.sent.append(method)
        return self.sender.send(method, f"/repos/{self.repo}/{path}".rstrip("/"), query or {}, body)

    def get(self, path: str, query: Mapping[str, str]) -> Response:
        """`client.Transport`, so that reads share the reader's paging, limits and retries."""
        if path == f"/repos/{self.repo}/{WHO}":
            self.sent.append("GET")
            return self.sender.send("GET", "/user", {}, None)
        return self.send("GET", path.removeprefix(f"/repos/{self.repo}/").removeprefix(f"/repos/{self.repo}"), query)


@dataclass(frozen=True)
class _Entry:
    mode: str
    sha: str


class GitHubForge:
    def __init__(
        self,
        grant: ForgeGrant,
        sender: Sender,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        **reader: Any,
    ) -> None:
        self._grant, self._now = grant, now
        self._guard = _Guard(sender, grant.repo)
        self._reader = GitHubReader(self._guard, (grant.repo,), **reader)
        self._left = grant.max_writes
        self._checked = False

    @property
    def identity(self) -> str:
        return self._grant.account

    @property
    def integration(self) -> Integration:
        return self._guard.sender.integration

    @property
    def base_branch(self) -> str:
        return self._grant.base_branch

    # Reading -----------------------------------------------------------------------------------------------------

    def head(self, repo: str, branch: str) -> str | None:
        self._open(repo)
        try:
            found = self._get(f"git/ref/heads/{branch}")
        except GefiModelError as error:
            if error.code == ReasonCode.NOT_FOUND:
                return None
            raise
        return _text(found, "object", "sha")

    def branches(self, repo: str) -> tuple[tuple[str, str], ...]:
        self._open(repo)
        refs = self._list(f"git/matching-refs/heads/{PREFIX}")
        return tuple((_text(ref, "ref").removeprefix("refs/heads/"), _text(ref, "object", "sha")) for ref in refs)

    def commit_info(self, repo: str, commit_sha: str) -> CommitInfo:
        self._open(repo)
        found = self._commit_at(commit_sha)
        parents = [_text(parent, "sha") for parent in _of(found, list, "parents")]
        # The name in a commit is free text. Only the account that GitHub links to it counts.
        author = _login(found, "author")
        return CommitInfo(
            author if author == _login(found, "committer") else "", " ".join(parents), _text(found, "commit", "message")
        )

    def contains(self, repo: str, commit_sha: str, base_sha: str, patch: bytes) -> bool:
        self._open(repo)
        root, tree = (_text(self._commit_at(sha), "commit", "tree", "sha") for sha in (base_sha, commit_sha))
        wanted = {
            path: None if content is None else _Entry(mode, _blob_name(content))
            for path, (mode, content) in self._patched(root, patch).items()
        }
        found: dict[str, _Entry | None] = {}
        self._differences(root, tree, "", found, len(wanted))
        return found == wanted

    def pulls(self, repo: str) -> tuple[Pull, ...]:
        self._open(repo)
        out = []
        for item in self._list("pulls"):
            number = _of(item, int, "number")
            origin = (item.get("head") or {}).get("repo") or {}
            branch = _text(item, "head", "ref")
            if origin.get("id") != self._grant.repository_id:
                branch = f"{(origin.get('owner') or {}).get('login', 'unknown')}:{branch}"  # A fork's own branch
            files = self._list(f"pulls/{number}/files")
            paths = [_text(f, "filename") for f in files]
            paths += [f["previous_filename"] for f in files if isinstance(f.get("previous_filename"), str)]
            out.append(
                Pull(
                    number, branch, _text(item, "base", "ref"), _text(item, "head", "sha"), _login(item, "user"),
                    item.get("body") or "", item.get("draft") is True, tuple(dict.fromkeys(paths)),
                )
            )  # fmt: skip
        return tuple(out)

    def comments(self, repo: str, number: int) -> tuple[str, ...]:
        self._open(repo)
        found = self._list(f"issues/{number}/comments")
        return tuple(item.get("body") or "" for item in found if _login(item, "user") == self.identity)

    def pull_state(self, repo: str, number: int) -> PullState:
        self._open(repo, again=True)
        found = self._get(f"pulls/{number}")
        if _of(found, int, "number") != number:
            raise _unexpected("the pull request response names another number")
        ours = _of(found, int, "base", "repo", "id") == self._grant.repository_id
        same = ((found.get("head") or {}).get("repo") or {}).get("id") == self._grant.repository_id
        return PullState(
            found.get("state") == "open" and ours and same,
            _text(found, "head", "ref"),
            _text(found, "base", "ref"),
            _text(found, "head", "sha"),
        )

    def checks(self, repo: str, commit_sha: str) -> Seen[CheckRun]:
        """Check runs, with the workflow and attempt behind each, and commit statuses."""
        return self._seen(repo, lambda: [*self._check_runs(commit_sha), *self._statuses(commit_sha)])

    def reviews(self, repo: str, number: int) -> Seen[PullReview]:
        return self._seen(repo, lambda: self._reviews(number))

    def _seen[T](self, repo: str, read: Callable[[], list[T]]) -> Seen[T]:
        """Everything or nothing. A grant or a repository that does not fit is still an error."""
        before = len(self._guard.sent)
        self._open(repo, again=True)
        problem, found = "", list[T]()
        try:
            found = read()
        except PolicyError:
            raise
        except GefiModelError as error:
            if error.code not in _UNREAD:
                raise
            problem = str(error.code)
        return Seen(tuple(found), problem, len(self._guard.sent) - before)

    def _check_runs(self, commit_sha: str) -> list[CheckRun]:
        # Without `all`, GitHub leaves out earlier ones by a rule of its own.
        found = self._list(f"commits/{commit_sha}/check-runs", "check_runs", filter="all")
        flows: dict[int, dict[str, Any]] = {}
        jobs: dict[int, dict[str, Any]] = {}
        if any(_of(run, int, "app", "id") == ACTIONS for run in found):
            for flow in self._list("actions/runs", "workflow_runs", head_sha=commit_sha):
                if _text(flow, "head_sha") != commit_sha:
                    continue
                number = _of(flow, int, "id")
                flows[_of(flow, int, "check_suite_id")] = flow
                jobs |= {
                    _of(job, int, "id"): job
                    for job in self._list(f"actions/runs/{number}/jobs", "jobs", filter="latest")
                }
        return [self._check_run(run, flows, jobs) for run in found]

    @staticmethod
    def _check_run(run: dict[str, Any], flows: dict[int, dict[str, Any]], jobs: dict[int, dict[str, Any]]) -> CheckRun:
        number, app = _of(run, int, "id"), _of(run, int, "app", "id")
        words = run.get("output") or {}
        log = "\n".join(str(words.get(key) or "") for key in ("title", "summary", "text")).encode("utf-8", "replace")
        word = run.get("conclusion") if run.get("status") == "completed" else "pending"
        facts: dict[str, Any] = {}
        if app == ACTIONS:
            flow, job = flows.get(_of(run, int, "check_suite", "id")), jobs.get(number)
            facts = {"current": False}
            if flow is not None:
                facts |= {
                    "workflow": _text(flow, "path"), "event": _text(flow, "event"), "run_id": _of(flow, int, "id"),
                    "settled": flow.get("status") == "completed",
                }  # fmt: skip
                if job is not None and job.get("name") == run.get("name") and job.get("run_id") == flow["id"]:
                    facts |= {"current": True, "attempt": _of(job, int, "run_attempt")}
        return CheckRun(
            _text(run, "name"), _STATES.get(str(word), "unavailable"), log[:MAX_LOG_BYTES], number, f"app:{app}",
            _text(run, "head_sha"), at=run.get("started_at") or "", **facts,
        )  # fmt: skip

    def _statuses(self, commit_sha: str) -> list[CheckRun]:
        """The list with every status, because the short one does not say who sent it. The newest of each counts."""
        newest: dict[tuple[str, int], CheckRun] = {}
        for item in self._list(f"commits/{commit_sha}/statuses"):
            who = _of(item, int, "creator", "id")
            made = CheckRun(
                _text(item, "context"), _STATES.get(_text(item, "state"), "unavailable"), check_id=_of(item, int, "id"),
                source=f"account:{who}", commit_sha=commit_sha, at=_text(item, "created_at"),
            )  # fmt: skip
            old = newest.get((made.name, who))
            if old is None or (old.at, old.check_id) < (made.at, made.check_id):
                newest[made.name, who] = made
        return list(newest.values())

    def _reviews(self, number: int) -> list[PullReview]:
        verdicts: dict[str, Literal["approved", "changes_requested", "dismissed"]] = {
            "APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested", "DISMISSED": "dismissed",
        }  # fmt: skip
        return [
            PullReview(
                _login(item, "user"), verdicts.get(_text(item, "state"), "commented"), item.get("commit_id") or "",
                item.get("body") or "", self._named(item.get("user")), (item.get("user") or {}).get("id") or 0,
                _of(item, int, "id"), item.get("submitted_at") or "",
            )
            for item in self._list(f"pulls/{number}/reviews")
        ]  # fmt: skip

    # Writing -----------------------------------------------------------------------------------------------------

    def create_branch(
        self, repo: str, branch: str, commit_sha: str, still_allowed: Callable[[], object] = lambda: None
    ) -> None:
        self._open(repo, again=True)
        made = self._write(
            "POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": commit_sha}, "the branch exists",
            still_allowed=still_allowed,
        )  # fmt: skip
        if _text(made, "object", "sha") != commit_sha:
            raise _unexpected("the new branch points elsewhere")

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
        """Blobs, a tree and a commit change nothing that anybody sees. Only the last request moves the branch."""
        self._open(repo, again=True)
        if self.head(repo, branch) != parent:
            raise PolicyError(ReasonCode.CONFLICT, "the branch has moved")
        if any(part in GUARDED for path in changed_paths(patch) for part in path.casefold().split("/")):
            raise PolicyError("path_denied", "the patch changes how the repository runs or reads its files")
        root = _text(self._commit_at(base_sha), "commit", "tree", "sha")
        entries = []
        for path, (mode, content) in self._patched(root, patch).items():
            sha = None
            if content is not None:
                body = {"content": base64.b64encode(content).decode(), "encoding": "base64"}
                sha = _text(self._write("POST", "git/blobs", body, still_allowed=still_allowed), "sha")
            entries.append({"path": path, "mode": mode, "type": "blob", "sha": sha})
        tree = _text(
            self._write("POST", "git/trees", {"base_tree": root, "tree": entries}, still_allowed=still_allowed), "sha"
        )
        described = {"message": message, "tree": tree, "parents": [parent]}
        new = _text(self._write("POST", "git/commits", described, still_allowed=still_allowed), "sha")
        self._open(repo, again=True)
        # GitHub refuses a move that is not forward. The commit's only parent is `parent`, so nobody's work is lost.
        moved = self._write(
            "PATCH", f"git/refs/heads/{branch}", {"sha": new, "force": False}, "the branch has moved",
            still_allowed=still_allowed,
        )  # fmt: skip
        if _text(moved, "object", "sha") != new:
            raise _unexpected("the branch points elsewhere")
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
        self._open(repo, again=True)
        if base != self._grant.base_branch:
            raise PolicyError("base_denied", "the grant names another base branch")
        made = self._write(
            "POST",
            "pulls",
            {"title": title, "head": branch, "base": base, "body": body, "draft": True, "maintainer_can_modify": False},
            "the branch already has an open pull request",
            still_allowed=still_allowed,
        )
        if _of(made, int, "base", "repo", "id") != self._grant.repository_id:
            raise _unexpected("the draft is in another repository; a person has to look")
        if made.get("draft") is not True:
            raise _unexpected("the pull request is not a draft; a person has to look")
        return _of(made, int, "number")

    def comment(self, repo: str, number: int, body: str, still_allowed: Callable[[], object] = lambda: None) -> None:
        self._open(repo, again=True)
        if not any(self._made(item) and item.get("number") == number for item in self._list("pulls")):
            raise PolicyError("comment_denied", "this is no open draft of this workflow")
        self._write("POST", f"issues/{number}/comments", {"body": body}, still_allowed=still_allowed)

    # Internals ---------------------------------------------------------------------------------------------------

    def _commit_at(self, sha: str) -> dict[str, Any]:
        found = self._get(f"commits/{sha}")
        if _text(found, "sha") != sha:
            raise _unexpected("the commit response names another commit")
        return found

    def _open(self, repo: str, *, again: bool = False) -> None:
        """The grant is checked on every call. The repository behind the name is checked once, and `again` before a
        write: somebody can rename it and put another one in its place while a task runs."""
        if repo.casefold() != self._grant.repo.casefold():
            raise PolicyError(ReasonCode.REPOSITORY_DENIED, "the grant names another repository")
        self._in_time()
        if self._checked and not again:
            return
        found = self._get("")
        same = str(found.get("full_name")).casefold() == self._grant.repo.casefold()
        if found.get("id") != self._grant.repository_id or not same:
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "this is not the repository that was granted")
        if found.get("archived") is not False:
            raise PolicyError(ReasonCode.REPOSITORY_DENIED, "the repository is archived")
        self._token_is_ours()
        self._checked = True

    def _token_is_ours(self) -> None:
        """GitHub writes under the token's account, whatever the grant says."""
        if _text(self._get(WHO), "login").casefold() != self._grant.account.casefold():
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the token does not belong to the granted account")

    def _in_time(self) -> None:
        if not parse_timestamp(self._grant.granted_at) <= self._now() < parse_timestamp(self._grant.expires_at):
            raise PolicyError(ReasonCode.EXPIRED, "the grant is not valid now")

    def _named(self, user: Any) -> bool:
        who = user if isinstance(user, dict) else {}
        return who.get("type") == "User" and (who.get("id"), str(who.get("login")).casefold()) in {
            (person.account_id, person.login.casefold()) for person in self._grant.reviewers
        }

    def _made(self, item: dict[str, Any]) -> bool:
        """Whether this open pull request comes from the workflow's account and from a branch of its own here."""
        head = item.get("head") or {}
        here = (head.get("repo") or {}).get("id") == self._grant.repository_id
        return here and str(head.get("ref")).startswith(PREFIX) and _login(item, "user") == self.identity

    def _get(self, path: str) -> dict[str, Any]:
        value = self._reader.get(self._grant.repo, path)
        if not isinstance(value, dict):
            raise _unexpected("GitHub did not return an object")
        return value

    def _list(self, path: str, key: str | None = None, **query: str) -> list[dict[str, Any]]:
        """All of it, or an error. A list that changed between two pages can lack an item or have one twice."""
        if key is None:
            items = self._reader.pages(self._grant.repo, path)
        else:
            items, total = [], None
            for page in range(1, MAX_PAGES + 1):
                asked = {"per_page": "100", "page": str(page), **query}
                found = self._reader.get(self._grant.repo, path, asked)
                part, count = _of(found, list, key), _of(found, int, "total_count")
                items += part
                if total not in (None, count):
                    raise GefiModelError("changed_while_reading", "the list changed between two pages")
                total = count
                if not part or len(items) >= count:
                    break
            else:
                raise GefiModelError("too_many_pages", f"more than {MAX_PAGES} pages", detail={"path": path})
            if len(items) != total:
                raise GefiModelError("changed_while_reading", "the list is not as long as GitHub said")
        if not all(isinstance(item, dict) for item in items):
            raise _unexpected("GitHub sent a list of something else")
        numbers = [item["id"] for item in items if "id" in item]
        if len(set(map(str, numbers))) != len(numbers):
            raise GefiModelError("changed_while_reading", "the list has an item twice")
        return items

    def _write(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any],
        conflict: str = "",
        *,
        still_allowed: Callable[[], object] = lambda: None,
    ) -> dict[str, Any]:
        """Check the current permit at the mutation boundary."""
        still_allowed()
        self._in_time()  # A commit takes several requests, and the grant may end between two of them.
        if self._left <= 0:
            raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "the grant allows no more writes")
        self._left -= 1
        response = self._guard.send(method, path, None, body)
        if response.status in (409, 422) and conflict:
            raise PolicyError(ReasonCode.CONFLICT, conflict)
        if response.status not in (200, 201):
            raise GefiModelError("forge_error", f"GitHub answered {response.status}")
        try:
            value = json.loads(response.body)
        except (ValueError, RecursionError):
            value = None
        if not isinstance(value, dict):
            raise _unexpected("GitHub sent malformed JSON")
        return value

    def _patched(self, root: str, patch: bytes) -> dict[str, tuple[str, bytes | None]]:
        """Apply the patch to the base's own files in an empty folder. Returns mode and content; None is a deletion."""
        paths = changed_paths(patch)
        out: dict[str, tuple[str, bytes | None]] = {}
        before: dict[str, bytes] = {}
        with tempfile.TemporaryDirectory(prefix="gefi-forge-") as name:
            folder = Path(name)
            for path in paths:
                entry = self._entry(root, path)
                if entry is None:
                    continue
                if entry.mode != "100644":
                    raise PolicyError("patch_does_not_apply", "the base holds something other than a plain file")
                (folder / path).parent.mkdir(parents=True, exist_ok=True)
                before[path] = self._blob(entry.sha)
                (folder / path).write_bytes(before[path])
            apply_patch(folder, patch)
            for path in paths:
                file = folder / path
                out[path] = ("100644", file.read_bytes() if file.is_file() else None)
                if out[path][1] == before.get(path):
                    raise PolicyError("patch_does_not_apply", "the patch left a file as it was", detail={"path": path})
        return out

    def _differences(
        self, old: str | None, new: str | None, prefix: str, found: dict[str, _Entry | None], most: int
    ) -> None:
        """What differs between two folders, by path. It stops after `most`, because more is an answer already."""
        before, after = (self._folder(sha) if sha else {} for sha in (old, new))
        for name in sorted(before.keys() | after.keys()):
            was, now = before.get(name), after.get(name)
            if was == now or len(found) > most:
                continue
            old_folder, new_folder = (e.sha if e and e.mode == "040000" else None for e in (was, now))
            if old_folder or new_folder:
                self._differences(old_folder, new_folder, f"{prefix}{name}/", found, most)
            if (was and not old_folder) or (now and not new_folder):
                found[prefix + name] = None if new_folder else now

    def _folder(self, sha: str) -> dict[str, _Entry]:
        tree = self._get(f"git/trees/{sha}")
        if tree.get("truncated") is not False:
            raise _unexpected("GitHub sent a shortened folder")
        return {_text(i, "path"): _Entry(_text(i, "mode"), _text(i, "sha")) for i in _of(tree, list, "tree")}

    def _entry(self, root: str, path: str) -> _Entry | None:
        entry = _Entry("040000", root)
        for part in normalize_path(path).split("/"):
            if entry.mode != "040000":
                return None
            found = self._folder(entry.sha).get(part)
            if found is None:
                return None
            entry = found
        return entry

    def _blob(self, sha: str) -> bytes:
        found = self._get(f"git/blobs/{sha}")
        try:
            content = base64.b64decode(_text(found, "content"))
        except binascii.Error:
            raise _unexpected("GitHub sent a malformed file") from None
        if found.get("encoding") != "base64" or len(content) != found.get("size") or len(content) > MAX_FILE_BYTES:
            raise _unexpected("GitHub sent an incomplete file")
        return content


def _blob_name(content: bytes) -> str:
    """The name that Git gives to a file with this content."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def _unexpected(message: str) -> GefiModelError:
    return GefiModelError("unexpected_response", message)


def _of[T](value: Any, kind: type[T], *keys: str) -> T:
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    if not isinstance(value, kind) or isinstance(value, bool):
        raise _unexpected(f"GitHub's answer lacks {'.'.join(keys)}")
    return value


def _text(value: Any, *keys: str) -> str:
    return _of(value, str, *keys)


def _login(item: dict[str, Any], key: str) -> str:
    """The account, or nothing for a deleted one. Nothing equals nobody."""
    found = (item.get(key) or {}).get("login")
    return found if isinstance(found, str) else ""

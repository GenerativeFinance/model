"""Freeze an issue, its linked pull requests and the base commit into one snapshot.

Everything a GitHub user can write is untrusted. It is kept as text or as a digest. Paths, capabilities, budget and
acceptance criteria come only from the operator.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, ClassVar, Literal

from pydantic import Field

from gefi_model.adapters.github.client import GitHubReader
from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts import (
    AcceptanceCriterion,
    Capability,
    Contract,
    DataClass,
    EvidenceClass,
    EvidenceReference,
    GitHubLocator,
    Principal,
    ResourceBudget,
    Task,
    format_timestamp,
)
from gefi_model.contracts.common import Digest, GitSha, Model, Positive, RepoName, ShortText, Timestamp
from gefi_model.errors import GefiModelError

MAX_TEXT = 19_000
_BRANCH = re.compile(r"(?!.*(?:\.\.|//|@\{))[A-Za-z0-9][A-Za-z0-9._/-]{0,200}")


class PullSnapshot(Model):
    number: Positive
    state: Literal["open", "closed"]
    draft: bool
    merged: bool
    head_sha: GitSha
    base_ref: ShortText
    base_sha: GitSha
    updated_at: Timestamp


class IntakeSnapshot(Contract):
    """What GitHub said at one moment. Its digest changes if the issue, a comment, a linked PR or the base changes."""

    CONTRACT: ClassVar[str] = "gefi.model.intake-snapshot.v1"
    contract: Literal["gefi.model.intake-snapshot.v1"] = "gefi.model.intake-snapshot.v1"

    repo: RepoName
    issue: Positive
    state: Literal["open", "closed"]
    title: ShortText
    body: Annotated[str, Field(max_length=MAX_TEXT)] = Field(description="Untrusted text, possibly shortened.")
    body_digest: Digest = Field(description="Digest of the complete body.")
    comments_digest: Digest
    comment_count: Annotated[int, Field(ge=0)]
    updated_at: Timestamp
    base_branch: ShortText
    base_sha: GitSha
    pulls: tuple[PullSnapshot, ...] = ()


def _clean(text: str) -> str:
    """Drop lone surrogates, which JSON allows but UTF-8 cannot carry."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _pull(raw: dict[str, Any]) -> PullSnapshot:
    return PullSnapshot(
        number=raw["number"],
        state=raw["state"],
        draft=bool(raw.get("draft")),
        merged=bool(raw.get("merged_at")),
        head_sha=raw["head"]["sha"],
        base_ref=raw["base"]["ref"],
        base_sha=raw["base"]["sha"],
        updated_at=raw["updated_at"],
    )


def snapshot_issue(reader: GitHubReader, repo: str, number: int, branch: str = "main") -> IntakeSnapshot:
    """Read one issue. The base commit is read first and last, so a moving branch is noticed."""
    if not _BRANCH.fullmatch(branch):
        raise GefiModelError("invalid_field", "unsafe branch name")
    try:
        base = reader.get(repo, f"git/ref/heads/{branch}")["object"]["sha"]
        issue = reader.get(repo, f"issues/{number}")
        if "pull_request" in issue:
            raise GefiModelError("not_an_issue", "that number is a pull request")
        if issue["number"] != number:
            raise GefiModelError("identity_mismatch", "GitHub returned another issue")
        comments = reader.pages(repo, f"issues/{number}/comments")
        linked = set()
        for event in reader.pages(repo, f"issues/{number}/timeline"):
            source = (event.get("source") or {}).get("issue") or {}
            same_repo = ((source.get("repository") or {}).get("full_name") or "").casefold() == repo.casefold()
            if event.get("event") == "cross-referenced" and "pull_request" in source and same_repo:
                linked.add(int(source["number"]))
        pulls = tuple(_pull(reader.get(repo, f"pulls/{n}")) for n in sorted(linked))
        current = reader.get(repo, f"issues/{number}")
        source_fields = ("number", "state", "title", "body", "updated_at", "comments")
        if any(issue.get(key) != current.get(key) for key in source_fields):
            raise GefiModelError("source_changed", "the issue changed while its context was read")
        if reader.get(repo, f"git/ref/heads/{branch}")["object"]["sha"] != base:
            raise GefiModelError("base_changed", "the base branch moved while the issue was read")
        body = _clean(issue.get("body") or "")
        return IntakeSnapshot(
            repo=repo,
            issue=issue["number"],
            state=issue["state"],
            title=_clean(issue["title"])[:500],
            body=body[:MAX_TEXT],
            body_digest=sha256_hex(body.encode()),
            comments_digest=digest(
                [[c["id"], c["updated_at"], sha256_hex(_clean(c["body"]).encode())] for c in comments]
            ),
            comment_count=len(comments),
            updated_at=issue["updated_at"],
            base_branch=branch,
            base_sha=base,
            pulls=pulls,
        )
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise GefiModelError(
            "unexpected_response", f"GitHub data has an unexpected shape: {type(error).__name__}"
        ) from None


def task_from_snapshot(
    snapshot: IntakeSnapshot,
    *,
    operator: Principal,
    paths: tuple[str, ...],
    capabilities: tuple[Capability, ...],
    budget: ResourceBudget,
    acceptance: tuple[AcceptanceCriterion, ...],
    risk: Literal["low", "medium", "high"],
    now: datetime,
    lifetime: timedelta = timedelta(days=1),
    allow_linked_pull: bool = False,
) -> Task:
    """Turn a snapshot into a task. Nothing in the issue text can add a path or a capability."""
    if snapshot.state != "open":
        raise GefiModelError("issue_closed", "the issue is closed")
    active = [p.number for p in snapshot.pulls if p.state == "open"]
    if active and not allow_linked_pull:
        raise GefiModelError("linked_pull_open", "someone may already be working on this", detail={"pulls": active})
    stamp = format_timestamp(now.astimezone(UTC))
    return Task(
        task_id=f"{snapshot.repo}#{snapshot.issue}@{snapshot.digest()[:12]}",
        title=snapshot.title,
        description=snapshot.body or "(The issue has no description.)",
        repo=snapshot.repo,
        base_sha=snapshot.base_sha,
        allowed_paths=paths,
        capabilities=capabilities,
        risk=risk,
        data_class=DataClass.PUBLIC,
        budget=budget,
        acceptance=acceptance,
        sources=(
            EvidenceReference(
                reference_id=f"issue-{snapshot.issue}",
                title=snapshot.title,
                locator=GitHubLocator(
                    repo=snapshot.repo, item="issue", number=snapshot.issue, updated_at=snapshot.updated_at
                ),
                content_sha256=snapshot.body_digest,
                data_class=DataClass.PUBLIC,
                evidence_class=EvidenceClass.SPECIFICATION_ONLY,
                retrieved_at=stamp,
            ),
        ),
        requested_by=operator,
        created_at=stamp,
        expires_at=format_timestamp(now + lifetime),
    )

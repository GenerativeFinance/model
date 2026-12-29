"""Last known good and first failing commit, from verified CI records only."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from gefi_model.adapters.repo.git import Git, GitError


@dataclass(frozen=True)
class Pins:
    good: str | None
    first_bad: str
    ignored: tuple[str, ...] = ()


def _status(record: dict[str, Any], check: str) -> str | None:
    if record["evidence"]["state"] != "verified":
        return None
    statuses = {c["status"] for c in record["evidence"]["checks"] if c["name"] == check}
    if statuses == {"passed"}:
        return "passed"
    if statuses == {"failed"}:
        return "failed"
    return None


def find(git: Git, records: Sequence[dict[str, Any]], lane: str, check: str, bad: str) -> Pins:
    """The nearest ancestor that verifiably passed, and the oldest failure after it.

    A commit that both passed and failed is neither: its test is not deterministic. Commits missing from the local
    clone are listed, because a nearer good commit may be among them.
    """
    passed: set[str] = set()
    failed: set[str] = set()
    ignored: set[str] = set()
    for record in records:
        if record["receipt"]["lane"] != lane or (status := _status(record, check)) is None:
            continue
        sha = record["receipt"]["tested_sha"]
        try:
            git.commit(sha)
        except GitError:
            ignored.add(sha)
            continue
        if sha == bad or git.is_ancestor(sha, bad):
            (passed if status == "passed" else failed).add(sha)
    unstable = passed & failed
    order = {sha: n for n, sha in enumerate(git.run("rev-list", "--topo-order", bad).decode().split())}
    good = min(passed - unstable - {bad}, key=order.__getitem__, default=None)
    since = [s for s in failed - unstable if good is None or git.is_ancestor(good, s)]
    return Pins(good, max(since, key=order.__getitem__, default=bad), tuple(sorted(ignored)))

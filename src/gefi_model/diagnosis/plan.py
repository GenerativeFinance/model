"""What would have to be replayed to test the hypotheses, and what may be known at the time of a failure.

A plan runs nothing. It names, for each step, what to put back, what is expected if the hypothesis holds, and what the
other outcome would mean. Changes that only fall in the same period are listed apart: a date is no evidence.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.diagnosis.contracts import Investigation
from gefi_model.errors import GefiModelError


class CutoffError(GefiModelError):
    """Something was used that nobody could know when the failure was seen."""


def commit_time(git: Git, commit: str) -> str:
    seconds = int(git.run("show", "-s", "--format=%ct", git.commit(commit)).split()[0])
    return format_timestamp(datetime.fromtimestamp(seconds, UTC))


def check_cutoff(git: Git, seen_at: str, commits: Iterable[str], fix: str | None = None) -> None:
    """Refuse a commit made after the failure was seen, and one that already holds the known repair.

    A commit date is what its author's machine said. The check on the repair uses the graph and not a date.
    """
    limit = parse_timestamp(seen_at)
    for commit in commits:
        if parse_timestamp(commit_time(git, commit)) > limit:
            raise CutoffError("after_cutoff", f"{commit} is younger than the failure seen at {seen_at}")
        if fix is not None and git.is_ancestor(git.commit(fix), git.commit(commit)):
            raise CutoffError("contains_the_fix", f"{commit} already holds {fix}")


def known_causes(records: Iterable[Mapping[str, Any]], fingerprint: str, seen_at: str) -> dict[str, int]:
    """`past` for an investigation: causes confirmed before the failure was seen. An undated record does not count."""
    out: dict[str, int] = {}
    limit = parse_timestamp(seen_at)
    for r in records:
        if r["fingerprint"] == fingerprint and r.get("confirmed_at") and parse_timestamp(r["confirmed_at"]) < limit:
            for path in r["cause"]:
                out[path] = out.get(path, 0) + 1
    return out


def replay_plan(found: Investigation, budget: int = 12) -> dict[str, Any]:
    """The same order that `investigate` follows, so that a person or another session can run it."""
    if not 4 < budget <= 64:
        raise GefiModelError("budget_invalid", str(budget))
    causal = [h for h in found.hypotheses if h.score > 0 and h.result == "untested"]
    timed = [h for h in found.hypotheses if h.score <= 0 and h.result == "untested"]
    steps: list[dict[str, Any]] = []

    def add(purpose: str, revert: Iterable[str] | str, expected: str, otherwise: str, **more: Any) -> None:
        steps.append(
            {"step": len(steps) + 1, "purpose": purpose, "revert": revert if isinstance(revert, str) else list(revert),
             "expected": expected, "otherwise": otherwise, **more}
        )  # fmt: skip

    ready = found.status == "hypotheses" and found.good_sha is not None and bool(causal)
    if ready:
        add("control_failing", [], "failed", "The failure does not repeat here. Stop: suspect the environment.")
        add(
            "control_good",
            "everything",
            "passed",
            "The failure is older than the good commit. Stop: find an older one.",
        )
        for h in causal[: budget - 4]:
            rebuild = h.kind in ("dependency", "configuration")
            add(
                "counterfactual", h.paths, "passed", "Refuted as the only cause. It may still be one of several.",
                hypothesis=h.rank, environment="rebuild_from_the_reverted_files" if rebuild else "same_image",
            )  # fmt: skip
        add("repeat_failing", [], "failed", "Nondeterministic. No replay of this test is evidence.")
        add("repeat_counterfactual", "the_set_that_passed", "passed", "Nondeterministic. The cause is not confirmed.")
    return {
        "contract": "gefi.model.replay-plan.draft",
        "status": "planned" if ready else "nothing_to_replay",
        "good_sha": found.good_sha,
        "bad_sha": found.bad_sha,
        "test_id": found.symptom.test_id,
        "steps": steps,
        "left_out": [list(h.paths) for h in causal[budget - 4 :]] if ready else [],
        "same_period_only": [
            {"paths": list(h.paths), "reason": "No path from the failing test to it is known."} for h in timed
        ],
        "omitted_hypotheses": found.omitted_hypotheses,
        "executed": False,
        "integration": found.integration.value,
    }

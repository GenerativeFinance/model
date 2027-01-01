"""What checks and reviews say about one commit, compared with what an owner requires.

Everything that is not known for certain stays open: a check that is missing, skipped, repeated under the same name, or
reported by somebody else is no pass. It is no failure either, because a failure uses up an attempt of the task.
"""

from __future__ import annotations

from collections.abc import Collection

from gefi_model.controller.documents import CheckPolicy, CheckResult, RequiredCheck
from gefi_model.ports import CheckRun, PullReview, Seen


def classify(policy: CheckPolicy, seen: Seen[CheckRun], commit_sha: str) -> list[tuple[CheckResult, CheckRun | None]]:
    return [_one(rule, seen, commit_sha) for rule in policy.required]


def _one(rule: RequiredCheck, seen: Seen[CheckRun], commit_sha: str) -> tuple[CheckResult, CheckRun | None]:
    def result(status: str, reason: str, run: CheckRun | None = None) -> tuple[CheckResult, CheckRun | None]:
        return CheckResult.model_validate(
            {
                "name": rule.name, "source": rule.source, "status": status, "reason": reason,
                "check_id": run.check_id if run else 0, "workflow": (run.workflow or None) if run else None,
                "run_id": run.run_id if run else 0, "attempt": run.attempt if run else 0,
            }
        ), run  # fmt: skip

    if seen.problem:
        return result("unavailable", seen.problem)
    named = [run for run in seen.items if run.name == rule.name]
    if not named:
        return result("missing", "not_reported")
    if not (named := [run for run in named if run.commit_sha == commit_sha]):
        return result("missing", "other_commit")
    if not (named := [run for run in named if run.source == rule.source]):
        return result("missing", "other_source")
    if rule.workflow and not (named := [run for run in named if run.workflow == rule.workflow]):
        return result("missing", "other_workflow")
    if rule.event and not (named := [run for run in named if run.event == rule.event]):
        return result("missing", "other_event")
    if len({(run.workflow, run.event) for run in named}) > 1:
        return result("ambiguous", "several_workflows")
    # The newest run counts, even if the check is not in it yet or was not repeated in its last attempt.
    newest = max(run.run_id for run in named)
    last = [run for run in named if run.run_id == newest]
    if not (current := [run for run in last if run.current]):
        return result("missing", "not_in_last_attempt")
    if newest and len(current) > 1:
        return result("ambiguous", "same_name_twice")
    run = max(current, key=lambda item: (item.at, item.check_id))
    if not run.settled:
        return result("pending", "workflow_runs", run)
    return result(run.status, "reported", run)


def other_failures(policy: CheckPolicy | None, seen: Seen[CheckRun]) -> list[str]:
    required = {(rule.name, rule.source) for rule in policy.required} if policy else set()
    failed = [run for run in seen.items if run.status == "failed" and run.current]
    return list(dict.fromkeys(run.name for run in failed if (run.name, run.source) not in required))


def latest_reviews(seen: Seen[PullReview], commit_sha: str, own: Collection[str]) -> tuple[PullReview, ...]:
    """The latest opinion of each named person, if it applies to this commit.

    A comment changes no opinion. A dismissal or a later verdict on another commit supersedes an earlier opinion.
    """
    if seen.problem:
        return ()
    last: dict[int | str, PullReview] = {}
    for review in sorted(seen.items, key=lambda item: (item.at, item.review_id)):
        who = review.reviewer_id or review.author.casefold()
        if review.verdict != "commented":
            last[who] = review
    return tuple(
        review
        for review in last.values()
        if review.named and review.author.casefold() not in own and review.commit_sha == commit_sha
    )


def verdicts(seen: Seen[PullReview], commit_sha: str, own: Collection[str]) -> dict[str, str]:
    return {review.author: review.verdict for review in latest_reviews(seen, commit_sha, own)}

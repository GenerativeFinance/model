"""Checks and reviews as evidence: what an unrelated, repeated, foreign or half-read one may not do. All mock."""

from __future__ import annotations

import json
from typing import Any

import factories
import pytest
from harness import diff
from publication_support import ACTIONS, SANDBOX, SECOND, Workflow, check_policy, refused, unit
from pydantic import ValidationError

from gefi_model.adapters.github.client import Response
from gefi_model.contracts import Principal
from gefi_model.controller.documents import Feedback, RequiredCheck
from gefi_model.controller.feedback import verdicts
from gefi_model.controller.publication import Published
from gefi_model.controller.states import State
from gefi_model.ports import CheckRun, PullReview, Seen

CI = ".github/workflows/ci.yml"
OTHER = "0" * 40


@pytest.fixture
def flow(tmp_path: Any) -> Workflow:
    return Workflow(tmp_path, "github")


@pytest.fixture
def done(flow: Workflow) -> Published:
    return flow.publish(flow.ready())


def read(flow: Workflow) -> Feedback:
    return flow.desk.intake("task-1")[1]


def one(feedback: Feedback) -> tuple[str, str, str]:
    (check,) = feedback.checks
    return feedback.outcome, check.status, check.reason


def first(status: Any = "passed", **facts: Any) -> CheckRun:
    given: dict[str, Any] = {"check_id": 1, "workflow": CI, "run_id": 1, "at": "2026-01-01T00:00:00Z"}
    return unit(status, **given | facts)


def second(status: Any = "passed", **facts: Any) -> CheckRun:
    return first(status, **{"check_id": 2, "at": "2026-01-01T00:01:00Z"} | facts)


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ([first()], ("person_decides", "passed", "reported")),
        ([first("failed")], ("revise", "failed", "reported")),
        ([first("pending")], ("waiting", "pending", "reported")),
        ([first("skipped")], ("waiting", "skipped", "reported")),
        ([first("canceled")], ("waiting", "canceled", "reported")),
        # The case of issue 191: something is green, and it is not what was asked for.
        ([CheckRun("lint", "passed", source=ACTIONS)], ("waiting", "missing", "not_reported")),
        ([first(source="app:99")], ("waiting", "missing", "other_source")),
        ([first("failed", source="app:99")], ("waiting", "missing", "other_source")),
        ([first(workflow=".github/workflows/x.yml")], ("waiting", "missing", "other_workflow")),
        ([first(commit_sha=OTHER)], ("waiting", "missing", "other_commit")),
        ([first(event="push")], ("waiting", "missing", "other_event")),
        # Repeated.
        ([first("failed", current=False), second(attempt=2)], ("person_decides", "passed", "reported")),
        ([first(current=False), second("failed", attempt=2)], ("revise", "failed", "reported")),
        ([first(current=False)], ("waiting", "missing", "not_in_last_attempt")),
        ([first(settled=False)], ("waiting", "pending", "workflow_runs")),
        ([first(), second()], ("waiting", "ambiguous", "same_name_twice")),
        ([first("failed"), second("failed", run_id=2)], ("revise", "failed", "reported")),
        ([first(), second("pending", run_id=2)], ("waiting", "pending", "reported")),
        ([first(), second(run_id=2, current=False)], ("waiting", "missing", "not_in_last_attempt")),
    ],
)
def test_only_the_required_check_itself_clears_or_fails(
    flow: Workflow, done: Published, checks: list[CheckRun], expected: tuple[str, str, str]
) -> None:
    rule = RequiredCheck(name="unit", source=ACTIONS, workflow=CI, event="pull_request")
    flow.policy = check_policy(SANDBOX, rule)
    flow.forge.simulate_checks(done.head_sha, *checks)
    assert one(read(flow)) == expected


def test_two_workflows_with_one_name_are_told_apart_or_not_used(flow: Workflow, done: Published) -> None:
    flow.forge.simulate_checks(done.head_sha, first(), second("failed", run_id=2, event="push"))
    assert one(read(flow)) == ("waiting", "ambiguous", "several_workflows")
    flow.policy = check_policy(SANDBOX, RequiredCheck(name="unit", source=ACTIONS, event="pull_request"))
    assert one(read(flow)) == ("person_decides", "passed", "reported")


def test_a_status_and_a_check_with_one_name_are_two_things(flow: Workflow, done: Published) -> None:
    status = {"id": 9, "context": "unit", "creator": {"id": 41}, "created_at": "2026-01-01T00:00:00Z"}
    flow.github.statuses[done.head_sha] = [{**status, "state": "success"}]
    assert one(read(flow)) == ("waiting", "missing", "other_source")
    flow.forge.simulate_checks(done.head_sha, first("failed"))
    flow.policy = check_policy(SANDBOX, RequiredCheck(name="unit", source="account:41"))
    feedback = read(flow)
    assert (one(feedback), feedback.other_failures) == (("person_decides", "passed", "reported"), ("unit",))


def test_a_check_that_a_workflow_wrote_through_the_api_is_no_job(flow: Workflow, done: Published) -> None:
    """GitHub shows such a check under the same app, and in the suite of the workflow that wrote it."""
    flow.forge.simulate_checks(done.head_sha, first(current=False))
    assert one(read(flow)) == ("waiting", "missing", "not_in_last_attempt")


def test_without_a_policy_no_check_clears_and_none_costs_an_attempt(flow: Workflow, done: Published) -> None:
    flow.policy = None
    flow.forge.simulate_checks(done.head_sha, first("failed"), CheckRun("lint", "passed", check_id=5))
    digest, feedback = flow.desk.intake("task-1")
    assert (feedback.outcome, feedback.policy_digest, feedback.other_failures) == ("waiting", None, ("unit",))
    before = flow.h.controller.view("task-1").attempt
    lease = flow.h.controller.acquire("task-1", factories.WRITER)
    refused("conflict", flow.desk.revise, digest, lease)
    assert flow.h.controller.view("task-1").attempt == before


@pytest.mark.parametrize("changes", [{"repo": "example-owner/another"}, {"base_branch": "release"}])
def test_a_policy_for_another_place_is_refused(flow: Workflow, done: Published, changes: dict[str, str]) -> None:
    flow.policy = check_policy(**{"repo": SANDBOX} | changes)
    refused("identity_mismatch", flow.desk.intake, "task-1")


def test_a_policy_names_a_person_and_each_check_once() -> None:
    rule = RequiredCheck(name="unit", source=ACTIONS)
    with pytest.raises(ValidationError):
        check_policy(SANDBOX, rule, rule)
    with pytest.raises(ValidationError):
        check_policy(SANDBOX, set_by=Principal(kind="agent", id="writer"))
    with pytest.raises(ValidationError):
        RequiredCheck(name="unit", source="ci")


# Half a list -------------------------------------------------------------------------------------------------------


def answers(flow: Workflow, end: str, *given: tuple[int, dict[str, str], Any]) -> None:
    """Answer the requests whose path ends like this one after the other, and repeat the last."""
    left = list(given)

    def fail(method: str, path: str) -> Response | None:
        if not path.endswith(end):
            return None
        status, headers, value = left.pop(0) if len(left) > 1 else left[0]
        return Response(status, headers, json.dumps(value).encode())

    flow.github.fail = fail


@pytest.mark.parametrize("end", ["/check-runs", "/actions/runs", "/jobs", "/statuses"])
@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ((429, {"retry-after": "3600"}, {}), "throttled"),
        ((403, {}, {}), "unexpected_response"),
        ((404, {}, {}), "not_found"),
        ((200, {}, "nonsense"), "unexpected_response"),
    ],
)
def test_a_list_that_cannot_be_read_leaves_every_check_open(
    flow: Workflow, done: Published, end: str, answer: tuple[int, dict[str, str], Any], problem: str
) -> None:
    flow.forge.simulate_checks(done.head_sha, first("failed"))
    answers(flow, end, answer)
    feedback = read(flow)
    assert one(feedback) == ("waiting", "unavailable", problem)
    assert feedback.unread == (f"checks/{problem}",)
    assert feedback.other_failures == ()


def test_a_list_that_changes_between_two_pages_is_not_used(flow: Workflow, done: Published) -> None:
    run = {
        "name": "unit",
        "head_sha": done.head_sha,
        "status": "completed",
        "conclusion": "success",
        "app": {"id": 15368},
    }
    pages = [
        {"total_count": 3, "check_runs": [{**run, "id": 1}, {**run, "id": 2}]},
        {"total_count": 3, "check_runs": [{**run, "id": 2}]},
    ]
    answers(flow, "/check-runs", *((200, {}, page) for page in pages))
    assert one(read(flow)) == ("waiting", "unavailable", "changed_while_reading")
    another = {"total_count": 4, "check_runs": [{**run, "id": 3}, {**run, "id": 4}]}
    for last in (another, {"total_count": 3, "check_runs": []}):  # One more came, and one is gone.
        answers(flow, "/check-runs", (200, {}, pages[0]), (200, {}, last))
        assert one(read(flow)) == ("waiting", "unavailable", "changed_while_reading")


def test_reviews_that_cannot_be_read_clear_nothing(flow: Workflow, done: Published) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    answers(flow, "/reviews", (429, {"retry-after": "3600"}, {}))
    feedback = read(flow)
    assert (feedback.outcome, feedback.unread, feedback.checks[0].status) == (
        "waiting",
        ("reviews/throttled",),
        "passed",
    )


def test_many_pages_are_read_to_the_end(flow: Workflow, done: Published) -> None:
    flow.github.page = 2
    others = [CheckRun(f"job {n}", "passed", check_id=n) for n in range(10, 17)]
    flow.forge.simulate_checks(done.head_sha, *others, first("failed", check_id=99))
    assert one(read(flow)) == ("revise", "failed", "reported")


@pytest.mark.parametrize(
    ("change", "code"),
    [("head", "foreign_commit"), ("closed", "pull_closed"), ("base", "pull_closed"), ("repo", "identity_mismatch")],
)
def test_nothing_is_kept_if_the_pull_request_changes_meanwhile(
    flow: Workflow, done: Published, change: str, code: str
) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    before = len(flow.h.journal.events("task-1"))

    def fail(method: str, path: str) -> None:
        if not path.endswith("/reviews"):
            return
        if change == "head":
            flow.forge.simulate_push(done.branch, diff(old="halfEven(x)", new=SECOND), "somebody")
        elif change == "closed":
            flow.forge.simulate_close(done.number)
        elif change == "base":
            flow.forge.create_branch(SANDBOX, "release", flow.base)
            flow.forge.simulate_retarget(done.number, "release")
        else:
            flow.github.facts["id"] = 1

    flow.github.fail = fail
    refused(code, flow.desk.intake, "task-1")
    assert len(flow.h.journal.events("task-1")) == before


# Opinions ------------------------------------------------------------------------------------------------------------


def said(verdict: Any, commit: str, at: int, who: str = "reader") -> PullReview:
    return PullReview(who, verdict, commit, review_id=at, at=f"2026-01-01T00:00:{at:02}Z")


@pytest.mark.parametrize(
    ("words", "outcome", "approvals"),
    [
        (["approved", "approved"], "person_decides", 1),  # One person, twice.
        (["approved", "commented"], "person_decides", 1),
        (["changes_requested", "approved"], "person_decides", 1),
        (["approved", "changes_requested"], "revise", 0),
        (["dismissed"], "person_decides", 0),
        (["approved", "dismissed"], "person_decides", 0),  # The earlier opinion does not return.
        (["changes_requested", "dismissed"], "person_decides", 0),
    ],
)
def test_the_last_opinion_of_a_person_counts_once(
    flow: Workflow, done: Published, words: list[str], outcome: str, approvals: int
) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    for at, word in enumerate(words, start=1):
        flow.forge.simulate_review(done.number, said(word, done.head_sha, at))
    feedback = read(flow)
    assert (feedback.outcome, feedback.independent_approvals) == (outcome, approvals)
    assert flow.h.controller.view("task-1").state is State.AWAITING_HUMAN


def test_order_follows_the_time_and_not_the_list(flow: Workflow, done: Published) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    for review in (said("approved", done.head_sha, 5), said("changes_requested", done.head_sha, 2)):
        flow.forge.simulate_review(done.number, review)
    assert read(flow).approved_by == ("reader",)


def test_an_opinion_belongs_to_the_account_and_not_to_the_login() -> None:
    def by(who: str, number: int, verdict: Any, at: int, *, named: bool = True) -> PullReview:
        return PullReview(who, verdict, OTHER, named=named, reviewer_id=number, review_id=at)

    seen = Seen(
        (by("old", 1, "approved", 1), by("new", 1, "changes_requested", 2), by("x", 2, "approved", 3, named=False))
    )
    assert verdicts(seen, OTHER, set()) == {"new": "changes_requested"}


def test_two_spellings_of_one_login_are_one_person(flow: Workflow, done: Published) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    for at, who in enumerate(("reader", "Reader"), start=1):
        flow.forge.simulate_review(done.number, said("approved", done.head_sha, at, who))
    assert read(flow).independent_approvals == 1


def test_an_opinion_about_an_earlier_commit_does_not_carry_over(flow: Workflow, done: Published) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    flow.forge.simulate_review(done.number, said("approved", OTHER, 1))
    flow.forge.simulate_review(done.number, said("changes_requested", OTHER, 2))
    feedback = read(flow)
    assert (feedback.outcome, feedback.independent_approvals, feedback.changes_requested_by) == (
        "person_decides",
        0,
        (),
    )


@pytest.mark.parametrize("first_verdict", ["approved", "changes_requested"])
def test_a_later_verdict_on_another_commit_supersedes_the_earlier_one(
    flow: Workflow, done: Published, first_verdict: str
) -> None:
    flow.forge.simulate_checks(done.head_sha, first())
    flow.forge.simulate_review(done.number, said(first_verdict, done.head_sha, 1))
    flow.forge.simulate_review(done.number, said("approved", OTHER, 2))
    feedback = read(flow)
    assert (feedback.outcome, feedback.approved_by, feedback.changes_requested_by) == ("person_decides", (), ())


def test_a_response_for_another_pull_does_not_create_feedback(flow: Workflow, done: Published) -> None:
    status, pull = flow.github._pull(str(done.number))
    before = len(flow.h.journal.events("task-1"))
    answers(flow, f"/pulls/{done.number}", (status, {}, {**pull, "number": done.number + 1}))
    refused("unexpected_response", flow.desk.intake, "task-1")
    assert len(flow.h.journal.events("task-1")) == before


def test_the_receipt_binds_what_was_read(flow: Workflow, done: Published) -> None:
    flow.forge.simulate_checks(done.head_sha, first(run_id=7, attempt=3))
    flow.github.requests.clear()
    feedback = read(flow)
    (check,) = feedback.checks
    assert (feedback.repo, feedback.base_branch, feedback.head_sha) == (SANDBOX, "main", done.head_sha)
    assert flow.policy is not None
    assert feedback.policy_digest == flow.policy.digest()
    assert (check.check_id, check.workflow, check.run_id, check.attempt) == (1, CI, 7, 3)
    assert feedback.integration == "mock"
    # One page each of checks, runs, jobs, statuses and reviews, and twice the identity of repository and account.
    assert feedback.requests == 9
    assert {method for method, _ in flow.github.requests} == {"GET"}
    flow.h.journal.verify()

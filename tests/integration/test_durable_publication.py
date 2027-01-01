"""Published acceptance and irreversible dispatch across controller restarts."""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict

import factories
import pytest
from controller_rehearsal import rehearse
from harness import MANIFEST, Crash
from publication_support import Workflow, refused, unit

from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.controller.publication import Published, branch_of
from gefi_model.controller.states import State
from gefi_model.ports import PullReview


@pytest.fixture(params=["local", "github"])
def flow(tmp_path: Path, request: pytest.FixtureRequest) -> Workflow:
    return Workflow(tmp_path, request.param)


def test_supervised_repair_reopens_each_stage(tmp_path: Path) -> None:
    report = rehearse(tmp_path)
    assert report["stages"] == [
        "received",
        "scoped",
        "planned",
        "authorized",
        "proposed",
        "tested",
        "reviewed",
        "awaiting_human",
        "accepted",
    ]
    assert report["integration"] == "mock"
    assert report["qualifies"] == "nothing"
    assert report["forge_writes"] == 6


def _approved(flow: Workflow, published: Published, review_id: int = 20) -> None:
    flow.forge.simulate_review(
        published.number,
        PullReview(
            "reader",
            "approved",
            published.head_sha,
            named=True,
            reviewer_id=41,
            review_id=review_id,
            at=f"2026-01-01T00:00:{review_id:02}Z",
        ),
    )


class ApprovalArguments(TypedDict):
    packet_digest: str
    head_sha: str
    reason: str


@pytest.mark.parametrize("kind", ["branch", "commit", "pull"])
def test_restart_does_not_dispatch_an_unconfirmed_write(flow: Workflow, kind: str) -> None:
    permit = flow.permit(flow.ready())
    flow.h.crash_at = f"{kind}:dispatching"
    with pytest.raises(Crash):
        flow.desk.publish(permit)
    flow.h.restart()
    before = tuple(flow.forge.calls)
    refused("effect_in_progress", flow.desk.publish, permit)
    flow.h.clock.advance(121)
    refused("effect_in_doubt", flow.desk.publish, permit)
    assert tuple(flow.forge.calls) == before
    assert flow.forge.pulls(flow.task.repo) == ()
    flow.h.journal.verify()


def test_revoked_after_reservation_cannot_create_a_ref(flow: Workflow, monkeypatch: pytest.MonkeyPatch) -> None:
    permit = flow.permit(flow.ready())

    def withdraw(point: str) -> None:
        if point == "branch:dispatching":
            flow.desk.withdraw(permit, factories.HUMAN)

    monkeypatch.setattr(flow.h.controller, "_fault", withdraw)
    refused("permit_withdrawn", flow.desk.publish, permit)
    assert flow.forge.head(flow.task.repo, branch_of(flow.task.digest())) is None
    assert all(method == "GET" for method, _ in flow.github.requests)


def test_unverified_fresh_commit_never_opens_a_draft(flow: Workflow, monkeypatch: pytest.MonkeyPatch) -> None:
    permit = flow.permit(flow.ready())
    monkeypatch.setattr(flow.port, "contains", lambda *args: False)
    refused("source_application_unverified", flow.desk.publish, permit)
    assert flow.forge.pulls(flow.task.repo) == ()
    flow.h.restart()
    refused("foreign_commit", flow.desk.publish, permit)
    assert flow.forge.calls == ["create_branch", "commit"]


def test_acceptance_rechecks_checks_reviews_source_and_exact_packet(flow: Workflow) -> None:
    source = factories.evidence()
    task = flow.task
    c = flow.h.controller
    c.submit(task, source)
    assert c.submit(task, source).state is State.RECEIVED
    changed = factories.evidence(title="Edited synthetic issue")
    refused("conflict", c.submit, task, changed)
    c.scope(task.task_id)
    c.plan(task.task_id, TemplatePlanner(MANIFEST.test_ids, flow.h.clock), MANIFEST)
    flow.h.authorize(task.task_id)
    packet = flow.write(c.acquire(task.task_id, factories.WRITER), "halfEven(x)")
    permission = flow.permit(packet)
    refused("source_recheck_required", flow.desk.publish, permission)
    refused("source_changed", flow.desk.publish, permission, read_source=lambda: changed)
    assert flow.forge.calls == []
    published = flow.desk.publish(permission, read_source=lambda: source)
    before = tuple(flow.forge.calls)
    args: ApprovalArguments = {
        "packet_digest": packet,
        "head_sha": published.head_sha,
        "reason": "exact synthetic repair",
    }
    refused(
        "publication_feedback_required",
        c.decide,
        task.task_id,
        factories.HUMAN,
        packet_digest=packet,
        base_sha=flow.base,
        accept=True,
        reason="standalone packet",
    )

    flow.forge.simulate_checks(published.head_sha, unit("passed", check_id=10))
    digest, _ = flow.desk.intake(task.task_id)
    refused("source_recheck_required", flow.desk.accept, task.task_id, factories.HUMAN, feedback_digest=digest, **args)
    refused(
        "source_changed",
        flow.desk.accept,
        task.task_id,
        factories.HUMAN,
        feedback_digest=digest,
        read_source=lambda: changed,
        **args,
    )
    refused(
        "publication_review_incomplete",
        flow.desk.accept,
        task.task_id,
        factories.HUMAN,
        feedback_digest=digest,
        read_source=lambda: source,
        **args,
    )

    _approved(flow, published)
    reviewed, feedback = flow.desk.intake(task.task_id)
    assert feedback.independent_approvals == 1
    _approved(flow, published, review_id=21)
    flow.h.restart()
    refused(
        "feedback_changed",
        flow.desk.accept,
        task.task_id,
        factories.HUMAN,
        feedback_digest=reviewed,
        read_source=lambda: source,
        **args,
    )
    reviewed, _ = flow.desk.intake(task.task_id)
    flow.forge.simulate_checks(published.head_sha, unit("passed", check_id=11))
    refused(
        "feedback_changed",
        flow.desk.accept,
        task.task_id,
        factories.HUMAN,
        feedback_digest=reviewed,
        read_source=lambda: source,
        **args,
    )
    reviewed, _ = flow.desk.intake(task.task_id)
    snapshots = iter((source, changed))
    refused(
        "source_changed",
        flow.desk.accept,
        task.task_id,
        factories.HUMAN,
        feedback_digest=reviewed,
        read_source=lambda: next(snapshots),
        **args,
    )
    final = flow.desk.accept(
        task.task_id, factories.HUMAN, feedback_digest=reviewed, read_source=lambda: source, **args
    )
    assert final.state is State.ACCEPTED
    head = flow.h.journal.head()
    flow.h.restart()
    assert flow.desk.accept(task.task_id, factories.HUMAN, feedback_digest=reviewed, **args) == final
    assert flow.h.journal.head() == head
    assert tuple(flow.forge.calls) == before
    flow.h.journal.verify(head)


def test_review_dismissal_after_restart_cannot_accept(flow: Workflow) -> None:
    packet = flow.ready()
    published = flow.publish(packet)
    flow.forge.simulate_checks(published.head_sha, unit("passed"))
    _approved(flow, published)
    reviewed, _ = flow.desk.intake(flow.task.task_id)
    flow.forge.simulate_review(
        published.number,
        PullReview(
            "reader",
            "dismissed",
            published.head_sha,
            named=True,
            reviewer_id=41,
            review_id=21,
            at="2026-01-01T00:00:21Z",
        ),
    )
    flow.h.restart()
    refused(
        "feedback_changed",
        flow.desk.accept,
        flow.task.task_id,
        factories.HUMAN,
        packet_digest=packet,
        head_sha=published.head_sha,
        feedback_digest=reviewed,
        reason="stale",
    )
    assert flow.h.controller.view(flow.task.task_id).state is State.AWAITING_HUMAN

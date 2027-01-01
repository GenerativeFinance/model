"""Rehearse durable repair on a local Git repository and GitHub API double."""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any
from unittest.mock import patch

import factories
from harness import FIXTURE_AUTHOR, MANIFEST, Crash, diff
from publication_support import Workflow, unit

from gefi_model.adapters.github import GitHubReader, IntakeSnapshot, Response, snapshot_issue
from gefi_model.adapters.github.intake import task_from_snapshot
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.contracts import Integration
from gefi_model.controller.states import State
from gefi_model.ports import PullReview, RetrievedSource


def rehearse(directory: Path) -> dict[str, Any]:
    with patch.dict(os.environ, {"GIT_AUTHOR_DATE": factories.T0, "GIT_COMMITTER_DATE": factories.T0}):
        return _rehearse(directory)


def _rehearse(directory: Path) -> dict[str, Any]:
    flow = Workflow(directory, "github")
    issue = {
        "number": 7,
        "title": "Synthetic tie-rounding repair",
        "body": "Use the documented tie-rounding rule. Report the independently replayed result.",
        "state": "open",
        "comments": 0,
        "updated_at": factories.T0,
    }

    def fixture(method: str, url: str) -> Response | None:
        if method != "GET":
            return None
        if url.endswith("/issues/7"):
            return Response(200, body=json.dumps(issue).encode())
        if url.endswith(("/issues/7/comments", "/issues/7/timeline")):
            return Response(200, body=b"[]")
        return None

    flow.github.fail = fixture

    class Intake:
        def get(self, path: str, query: Mapping[str, str]) -> Response:
            return flow.github.send("GET", path, query, None)

    reader = GitHubReader(Intake(), (flow.task.repo,), sleep=lambda _: None)

    def snapshot() -> IntakeSnapshot:
        return snapshot_issue(reader, flow.task.repo, 7)

    observed = snapshot()
    task = task_from_snapshot(
        observed,
        operator=factories.HUMAN,
        paths=flow.task.allowed_paths,
        capabilities=flow.task.capabilities,
        budget=flow.task.budget,
        acceptance=flow.task.acceptance,
        risk=flow.task.risk,
        now=flow.h.clock(),
    )
    phases = []

    def checkpoint(stage: State) -> None:
        phases.append(str(stage))
        head = flow.h.journal.head()
        flow.h.restart()
        assert flow.h.journal.verify(head)["tasks"] == 1
        assert flow.h.controller.view(task.task_id).state is stage

    assert flow.h.controller.submit(task, observed).state is State.RECEIVED
    checkpoint(State.RECEIVED)
    assert flow.h.controller.scope(task.task_id).state is State.SCOPED
    checkpoint(State.SCOPED)
    before = flow.file(flow.base)
    context = RetrievedSource(task.sources[0], observed.body.encode())
    planner = TemplatePlanner(MANIFEST.test_ids, flow.h.clock)
    assert flow.h.controller.plan(task.task_id, planner, MANIFEST, (context,)).state is State.PLANNED
    checkpoint(State.PLANNED)
    assert flow.h.authorize(task.task_id).state is State.AUTHORIZED
    checkpoint(State.AUTHORIZED)
    lease = flow.h.controller.acquire(task.task_id, factories.WRITER)
    assert flow.h.controller.propose(lease, diff(), FIXTURE_AUTHOR).state is State.PROPOSED
    checkpoint(State.PROPOSED)
    assert flow.h.controller.run_tests(lease, flow.h.executor).state is State.TESTED
    checkpoint(State.TESTED)
    assert flow.h.controller.review(task.task_id, flow.h.evaluator).state is State.REVIEWED
    checkpoint(State.REVIEWED)
    assert flow.h.controller.hand_off(task.task_id).state is State.AWAITING_HUMAN
    checkpoint(State.AWAITING_HUMAN)
    packet, candidate = flow.h.controller.packet(task.task_id)
    permit = flow.permit(packet.digest(), task.task_id)
    flow.h.crash_at = "pull:sent"
    try:
        flow.desk.publish(permit, read_source=snapshot)
    except Crash:
        flow.h.restart()
        flow.h.clock.advance(121)
    else:
        raise AssertionError("the lost draft acknowledgement did not interrupt publication")
    published = flow.desk.publish(permit, read_source=snapshot)
    assert flow.desk.publish(permit, read_source=snapshot) == published
    assert before == "export const r = Math.round(x);\n"
    assert flow.file(published.head_sha) == "export const r = halfEven(x);\n"
    assert flow.forge.contains(task.repo, published.head_sha, flow.base, candidate)
    assert flow.forge.head(task.repo, "main") == flow.base
    flow.forge.simulate_checks(published.head_sha, unit("passed", check_id=10))
    flow.forge.simulate_review(
        published.number,
        PullReview(
            "reader",
            "approved",
            published.head_sha,
            named=True,
            reviewer_id=41,
            review_id=20,
            at=factories.T0,
        ),
    )
    feedback, result = flow.desk.intake(task.task_id)
    assert result.outcome == "person_decides"
    assert flow.h.controller.view(task.task_id).state is State.AWAITING_HUMAN
    final = flow.desk.accept(
        task.task_id,
        factories.HUMAN,
        packet_digest=packet.digest(),
        head_sha=published.head_sha,
        feedback_digest=feedback,
        reason="accept the exact synthetic repair",
        read_source=snapshot,
    )
    assert final.state is State.ACCEPTED
    assert final.integration is Integration.MOCK
    checkpoint(State.ACCEPTED)
    assert flow.forge.calls == ["create_branch", "commit", "open_draft"]
    assert flow.h.executor.runs
    assert set(flow.h.executor.runs.values()) == {1}
    assert flow.h.evaluator.runs == 1
    answer = {
        "integration": "mock",
        "qualifies": "nothing",
        "stages": phases,
        "base_sha": flow.base,
        "published_head": published.head_sha,
        "intake_digest": observed.digest(),
        "plan_digest": packet.plan.digest(),
        "packet_digest": packet.digest(),
        "execution_digest": packet.execution.digest(),
        "independent_replay_digest": packet.replay.digest(),
        "feedback_digest": feedback,
        "journal_head": flow.h.journal.head(),
        "journal_events": len(flow.h.journal.events(task.task_id)),
        "forge_reads": sum(method == "GET" for method, _ in flow.github.requests),
        "forge_writes": sum(method != "GET" for method, _ in flow.github.requests),
        "effects": flow.forge.calls,
        "pilot_blockers": [item.code for item in packet.qualification_blockers],
    }
    flow.h.journal.close()
    return answer


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--replays", type=int, choices=range(1, 21), default=3)
    args = cli.parse_args()
    elapsed = []
    with tempfile.TemporaryDirectory(prefix="controller-rehearsal-") as folder:
        outcome = None
        for n in range(args.replays):
            root = Path(folder) / str(n)
            root.mkdir(mode=0o700)
            started = perf_counter()
            run = rehearse(root)
            elapsed.append(round((perf_counter() - started) * 1000, 3))
            if outcome is not None and run != outcome:
                raise AssertionError("the synthetic handoff did not reproduce")
            outcome = run
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    print(json.dumps({"evidence": outcome, "elapsed_ms": elapsed, "median_ms": median(elapsed), "peak_rss_mib": rss}))


if __name__ == "__main__":
    main()

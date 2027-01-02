"""Reproduce the two-task engineering workflow with local Git and GET-only synthetic intake."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections.abc import Mapping
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from harness import Clock

from gefi_model.adapters.github import GitHubReader, Response, snapshot_issue
from gefi_model.adapters.github.intake import task_from_snapshot
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.canonical import digest
from gefi_model.config import Settings
from gefi_model.contracts import AcceptanceCriterion, Capability, Integration, ResourceBudget
from gefi_model.controller import Controller, Journal, Provenance
from gefi_model.controller.export import export_packet
from gefi_model.controller.states import State
from gefi_model.controller.workflow import WorkflowBudget, WorkItem
from gefi_model.errors import PolicyError
from gefi_model.pilots.components import PilotExecutor, PilotReplay, expected_failures, failing
from gefi_model.pilots.rehearsal import OPERATOR, WRITER, Case, RehearsalBench, load, make_product
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.tree import git, make_patch, read_file
from gefi_model.ports import ProtectedFile, RetrievedSource, TestManifest


class FixtureIntake:
    def __init__(self, repo: str, cases: tuple[Case, ...], base: str) -> None:
        self.gets = 0
        prefix = f"/repos/{repo}/"
        self.responses: dict[str, Any] = {f"{prefix}git/ref/heads/main": {"object": {"sha": base}}}
        for issue, case in enumerate(cases, 1):
            route = f"{prefix}issues/{issue}"
            self.responses[route] = {
                "number": issue, "title": case.title, "body": case.description,
                "state": "open", "updated_at": "2026-01-01T00:00:00Z", "comments": 0,
            }  # fmt: skip
            self.responses[f"{route}/comments"] = self.responses[f"{route}/timeline"] = []

    def get(self, path: str, query: Mapping[str, str]) -> Response:
        self.gets += 1
        return Response(200, body=json.dumps(self.responses[path]).encode())


def rehearse(fixtures: Path, folder: Path) -> dict[str, Any]:
    known = load(fixtures)
    cases = tuple(case for case in known.cases if case.case_id in {"bug-repair", "documentation"})
    assert tuple(case.case_id for case in cases) == ("bug-repair", "documentation")
    root = folder / "fixture-repo"
    base = make_product(fixtures, root)
    transport = FixtureIntake(known.repo, cases, base)
    gh = GitHubReader(transport, (known.repo,))
    clock = Clock()
    helpers = []
    items: list[WorkItem] = []
    sandbox = Sandbox(require_isolation=False)  # Only the trusted, invented repository is executed here.
    for number, case in enumerate(cases, 1):
        source = snapshot_issue(gh, known.repo, number)
        suites = (*case.checks, *case.ci_only)
        bench = RehearsalBench(root, base, suites, sandbox)
        before, asserted, _ = bench.trial()
        assert asserted
        assert failing(before) == expected_failures(*suites)
        manifest = TestManifest(
            test_ids=tuple(test for suite in suites for test in suite.test_ids),
            protected=tuple(ProtectedFile(path=suite.path, sha256=suite.sha256) for suite in suites),
        )
        criteria = tuple(
            AcceptanceCriterion(
                criterion_id=f"check-{index}", statement="The frozen check passes", check="test", test_id=test
            )
            for index, test in enumerate(manifest.test_ids, 1)
        )
        human = AcceptanceCriterion(criterion_id="human", statement="Review the exact packet", check="human")
        task = task_from_snapshot(
            source, operator=OPERATOR, paths=case.allowed_paths,
            capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
            budget=ResourceBudget(
                wall_seconds=600, cpu_seconds=600, memory_mb=1024, disk_mb=512, max_processes=32,
                output_bytes=1_000_000, tool_calls=15, model_tokens=0, max_attempts=len(case.candidates),
            ),
            acceptance=(*criteria, human),
            risk="low", now=clock(),
        )  # fmt: skip
        helpers.append((case, source, bench, manifest, tuple(sorted(failing(before)))))
        items.append(WorkItem(task, (items[0].task.task_id,) if items else (), source))
    budget = WorkflowBudget(**{
        field: sum(getattr(item.task.budget, field) for item in items) for field in items[0].task.budget.to_wire()
    })  # fmt: skip
    settings = Settings(allowed_repos=(known.repo,))
    path = folder / "controller.sqlite3"
    journal = Journal(path, clock)
    desk = Controller(journal, settings, operators=frozenset({OPERATOR.id}))
    try:
        schedule = desk.submit_workflow(tuple(items), budget, OPERATOR)
        try:
            desk.scope(items[1].task.task_id)
        except PolicyError as refused:
            if refused.code != "workflow_dependency_pending":
                raise
        else:
            raise AssertionError("a dependent task became eligible before its prerequisite")
        reports: list[dict[str, Any]] = []
        for index, (member, helper) in enumerate(zip(items, helpers, strict=True), 1):
            case, source, bench, manifest, baseline = helper
            checkpoint = journal.head()
            journal.close()
            journal = Journal(path, clock)
            desk = Controller(journal, settings, operators=frozenset({OPERATOR.id}))
            journal.verify(checkpoint)
            task = member.task
            fresh = snapshot_issue(gh, known.repo, index)
            assert desk.observe(task.task_id, base_sha=fresh.base_sha, snapshot=fresh).state is State.RECEIVED
            desk.scope(task.task_id)
            context = RetrievedSource(task.sources[0], source.body.encode())
            view = desk.plan(task.task_id, TemplatePlanner(manifest.test_ids, clock), manifest, (context,))
            assert view.plan_digest is not None
            assert view.manifest_digest is not None
            desk.authorize(task.task_id, OPERATOR, view.plan_digest, view.manifest_digest)
            lease = desk.acquire(task.task_id, WRITER)
            attempts = []
            started = perf_counter()
            for candidate in case.candidates:
                delta = b"".join(
                    make_patch(file, read_file(root, base, file), replacement.encode())
                    for file, replacement in sorted(candidate.items())
                )
                desk.propose(lease, delta, Provenance(Integration.MOCK, exposed_to_fix=True))
                tested = desk.run_tests(lease, PilotExecutor(bench, clock))
                attempts.append(str(tested.state))
                if tested.state is State.TESTED:
                    break
            assert tested.state is State.TESTED
            reviewed = desk.review(task.task_id, PilotReplay(bench, clock, reviewer="separate-fixture-replay"))
            assert reviewed.state is State.REVIEWED
            desk.hand_off(task.task_id)
            packet, patch = desk.packet(task.task_id)
            export_packet(packet, patch, folder / f"handoff-{index}")
            decided = desk.decide(
                task.task_id, OPERATOR, packet_digest=packet.digest(), base_sha=base,
                accept=True, reason="Simulate an operator accepting the exact local packet",
            )  # fmt: skip
            assert decided.state is State.ACCEPTED
            assert decided.integration is Integration.MOCK
            assert git(root, "rev-parse", "HEAD").decode().strip() == base
            with journal.transaction() as tx:
                decision_digest = tx.sql.execute(
                    "SELECT decision_digest FROM tasks WHERE task_id = ?", (task.task_id,)
                ).fetchone()[0]
            reports.append({
                "task_id": task.task_id, "scope": task.allowed_paths, "snapshot": source.digest(),
                "baseline_failed": list(baseline), "attempt_outcomes": attempts,
                "plan": packet.plan.digest(), "patch": packet.proposal.candidate.patch_digest,
                "packet": packet.digest(), "writer_receipt": packet.execution.digest(),
                "replay_receipt": packet.replay.digest(), "test_manifest": view.manifest_digest,
                "decision": decision_digest, "final": decided.state.value,
                "operator_actions": 2, "model_tokens": 0,
                "cost_microusd": packet.execution.usage.cost_microusd,
                "execution_and_review_ms": round((perf_counter() - started) * 1000, 3),
            })  # fmt: skip
        stable_fields = ("task_id", "snapshot", "baseline_failed", "attempt_outcomes", "plan", "patch", "final")
        return {
            "integration": "mock", "qualifies": "nothing", "base_sha": base, "schedule": schedule.digest,
            "rehearsal_digest": digest([{key: row[key] for key in stable_fields} for row in reports]),
            "journal_head": journal.verify()["head"], "tasks": reports, "fixture_gets": transport.gets,
            "forge_writes": 0, "operator_actions": 1 + sum(row["operator_actions"] for row in reports),
            "accepted": len(reports), "submitted": len(items), "tasks_with_operator_intervention": len(reports),
        }  # fmt: skip
    finally:
        journal.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("pilots/rehearsal"))
    parser.add_argument("--replays", type=int, choices=range(1, 21), default=3)
    args = parser.parse_args()
    runs = []
    durations = []
    with tempfile.TemporaryDirectory(prefix="gefi-engineering-workflow-") as directory:
        for revision in range(args.replays):
            folder = Path(directory) / str(revision)
            folder.mkdir(mode=0o700)
            started = perf_counter()
            runs.append(rehearse(args.cases, folder))
            durations.append(round((perf_counter() - started) * 1000, 3))
    assert len({run["rehearsal_digest"] for run in runs}) == 1
    print(json.dumps({"elapsed_ms": durations, "median_ms": median(durations), "replays": runs}, indent=2))


if __name__ == "__main__":
    main()

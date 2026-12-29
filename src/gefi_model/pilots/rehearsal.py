"""Three supervised tasks from start to the last human decision, on an invented product and a local forge.

A `simulated-operator` stands in for the person who authorizes the plan and permits the draft, because otherwise there
would be nothing to rehearse. Nobody stands in for the reviewer or for the decision, so that is where every run stops.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.adapters.mocks.forge import LocalForge
from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.config import Settings
from gefi_model.contracts import (
    AcceptanceCriterion,
    Capability,
    DataClass,
    Integration,
    Principal,
    ResourceBudget,
    Task,
    TestOutcome,
    format_timestamp,
)
from gefi_model.contracts.common import Identifier, LongText, Model, RepoName, RepoPath, ShortText
from gefi_model.controller import Controller, Journal, Provenance
from gefi_model.controller.attention import attention
from gefi_model.controller.documents import CheckPolicy, RequiredCheck
from gefi_model.controller.publication import PublicationDesk, Published
from gefi_model.controller.states import State
from gefi_model.errors import ContractError, GefiModelError, ReasonCode
from gefi_model.pilots.components import PilotExecutor, PilotReplay, expected_failures, failing
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.spec import SuiteFile
from gefi_model.pilots.tree import apply_patch, check_protected, git, make_patch, materialise, read_file
from gefi_model.ports import CheckRun, ProtectedFile, RunGate, TestManifest

WRITER = Principal(kind="agent", id="rehearsal-writer")
OPERATOR = Principal(kind="human", id="simulated-operator")
CI = "app:1"
"""The invented program that reports the checks."""
WORKDIR, SECONDS = "platform", 60


class Case(Model):
    case_id: Identifier
    title: ShortText
    description: LongText
    allowed_paths: Annotated[tuple[RepoPath, ...], Field(min_length=1)]
    checks: Annotated[tuple[SuiteFile, ...], Field(min_length=1)]
    """Frozen with the task. The writer's run and the replay use them."""
    ci_only: tuple[SuiteFile, ...]
    """Seen first when the published commit is checked."""
    candidates: Annotated[tuple[dict[RepoPath, str], ...], Field(min_length=1)]
    """Whole new files, one set per attempt."""


class Cases(Model):
    version: Literal[1]
    repo: RepoName
    cases: Annotated[tuple[Case, ...], Field(min_length=1)]


def load(directory: Path) -> Cases:
    try:
        raw = (directory / "cases.json").read_bytes()
    except OSError as error:
        raise ContractError(
            ReasonCode.NOT_FOUND, f"no rehearsal cases in {directory}: {type(error).__name__}. Use --dir"
        ) from None
    return Cases.model_validate_json(canonical_bytes(strict_loads(raw)))


def make_product(directory: Path, target: Path) -> str:
    """Turn `base/` into a repository with one commit, always the same one. Returns the commit."""
    shutil.copytree(directory / "base", target)
    when = {f"GIT_{who}_DATE": "2026-01-01T00:00:00Z" for who in ("AUTHOR", "COMMITTER")}
    environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(target), "GIT_CONFIG_NOSYSTEM": "1", **when}
    identity = ("-c", "user.name=rehearsal", "-c", "user.email=rehearsal@example.invalid", "-c", "commit.gpgsign=false")
    for command in (("init", "--quiet", "--template="), ("add", "-A"), ("commit", "--quiet", "-m", "Invented product")):
        subprocess.run(["git", *identity, *command], cwd=target, env=environment, check=True, capture_output=True)  # noqa: S603, S607
    return git(target, "rev-parse", "HEAD").decode().strip()


@dataclass(frozen=True)
class RehearsalBench:
    """Runs a case's suites on one commit, in a new tree each time."""

    clone: Path
    base_sha: str
    suites: tuple[SuiteFile, ...]
    sandbox: Sandbox

    def trial(
        self, patch: bytes = b"", manifest: TestManifest | None = None
    ) -> tuple[tuple[TestOutcome, ...], bool, int]:
        outcomes: list[TestOutcome] = []
        asserted, elapsed = True, 0
        with tempfile.TemporaryDirectory(prefix="gefi-rehearsal-") as name:
            tree = Path(name)
            materialise(self.clone, self.base_sha, (WORKDIR,), tree)
            if patch:
                apply_patch(tree, patch)
            if manifest is not None:
                check_protected(tree, manifest)
            for suite in self.suites:
                done = self.sandbox.run(tree, WORKDIR, (), suite, SECONDS)
                outcomes += done.outcomes
                asserted &= done.assertion_failures
                elapsed += done.wall_ms
        return tuple(outcomes), asserted, elapsed


def rehearse(
    case: Case,
    repo: str,
    product: Path,
    base_sha: str,
    folder: Path,
    sandbox: Sandbox,
    gate: RunGate | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Run one case. The report says what happened and what is left for a person."""
    samples: dict[str, int] = {}

    @contextmanager
    def measured(stage: str) -> Iterator[None]:
        start = time.monotonic_ns()
        try:
            yield
        finally:
            samples[stage] = samples.get(stage, 0) + time.monotonic_ns() - start

    bench = RehearsalBench(product, base_sha, case.checks, sandbox)
    with measured("baseline_tests"):
        before, asserted, _ = bench.trial()
    if failing(before) != expected_failures(*case.checks) or not asserted:
        raise GefiModelError("defect_not_reproduced", "the invented product does not fail as recorded")
    manifest = TestManifest(
        test_ids=tuple(test for suite in case.checks for test in suite.test_ids),
        protected=tuple(ProtectedFile(path=s.path, sha256=s.sha256) for s in case.checks),
    )
    task = _task(case, repo, base_sha, manifest, clock())
    journal = Journal(folder / "journal.sqlite3", clock)
    try:
        controller = Controller(journal, Settings(allowed_repos=(repo,)), operators=frozenset({OPERATOR.id}), gate=gate)
        forge = LocalForge.from_commit(repo, product, base_sha, folder / "forge.git")
        ours = [RequiredCheck(name=suite.name, source=CI) for suite in (*case.checks, *case.ci_only)]
        required = CheckPolicy(
            repo=repo, base_branch="main", revision=1, required=tuple(ours), set_by=OPERATOR,
            set_at=format_timestamp(clock()),
        )  # fmt: skip
        desk = PublicationDesk(controller, forge, policy=required)
        log: list[str] = []
        controller.submit(task)
        controller.scope(task.task_id)
        view = controller.plan(task.task_id, TemplatePlanner(manifest.test_ids, clock), manifest)
        if view.plan_digest is None or view.manifest_digest is None:
            raise GefiModelError(ReasonCode.INTERNAL, "the plan was not recorded")
        controller.authorize(task.task_id, OPERATOR, view.plan_digest, view.manifest_digest)
        log.append("plan authorized by the simulated operator")
        published: Published | None = None
        feedback = None
        lease = controller.acquire(task.task_id, WRITER)
        for candidate in case.candidates:
            with measured("source_reads_and_patch"):
                patch = b"".join(
                    make_patch(path, read_file(product, base_sha, path), text.encode())
                    for path, text in sorted(candidate.items())
                )
            controller.propose(lease, patch, Provenance(Integration.MOCK, exposed_to_fix=True))
            with measured("candidate_tests"):
                controller.run_tests(lease, PilotExecutor(bench, clock))
            with measured("review_replay"):
                review = controller.review(task.task_id, PilotReplay(bench, clock))
            if review.state is not State.REVIEWED:
                break
            packet = controller.hand_off(task.task_id).packet_digest
            log.append("draft permitted by the simulated operator")
            with measured("draft_publication"):
                published = desk.publish(desk.permit(task.task_id, OPERATOR, packet_digest=str(packet)))
            with measured("exact_commit_ci"):
                _run_ci(forge, repo, published.head_sha, case, sandbox)
            with measured("feedback_intake"):
                identity, feedback = desk.intake(task.task_id)
            log.append(f"feedback: {feedback.outcome}")
            if feedback.outcome != "revise":
                break
            lease = controller.acquire(task.task_id, WRITER)
            desk.revise(identity, lease)
        view = controller.view(task.task_id)
        pulls = forge.pulls(repo)
        events = [event["event"] for event in journal.events(task.task_id)]
        with measured("journal_verification"):
            verified = journal.verify()
        return {
            "case": case.case_id,
            "state": str(view.state),
            "integration": str(view.integration),
            "attempts": view.attempt,
            "log": log,
            "pull_requests": [{"number": p.number, "draft": p.draft, "files": list(p.paths)} for p in pulls],
            "forge_effects": {name: forge.calls.count(name) for name in dict.fromkeys(forge.calls)},
            "failed_checks_seen": events.count("revise"),
            "independent_approvals": feedback.independent_approvals if feedback else 0,
            "base_sha": base_sha,
            "feedback_head_sha": feedback.head_sha if feedback else None,
            "journal_events": verified["events"],
            "stage_ms": {stage: round(ns / 1_000_000) for stage, ns in samples.items()},
            "human_review_ms": None,
            "main_unchanged": forge.head(repo, "main") == base_sha,
            "attention": [item.kind for item in attention(controller, pulls)],
            "left_for_a_person": ["read the draft", "approve it", "accept or reject the packet", "merge"],
            "stopped_at_the_human_decision": view.state is State.AWAITING_HUMAN
            and published is not None
            and feedback is not None
            and feedback.outcome == "person_decides",
        }
    finally:
        journal.close()


def _run_ci(forge: LocalForge, repo: str, commit: str, case: Case, sandbox: Sandbox) -> None:
    """Check the published commit itself, not the patch it came from."""
    checks = []
    for suite in (*case.checks, *case.ci_only):
        outcomes, _, _ = RehearsalBench(forge.repository, commit, (suite,), sandbox).trial()
        lines = [f"{'ok' if o.outcome == 'passed' else 'not ok'} {n}" for n, o in enumerate(outcomes, start=1)]
        checks.append(
            CheckRun(suite.name, "failed" if failing(outcomes) else "passed", "\n".join(lines).encode(), source=CI)
        )
    forge.simulate_checks(commit, *checks)


def _task(case: Case, repo: str, base_sha: str, manifest: TestManifest, now: datetime) -> Task:
    acceptance = [
        AcceptanceCriterion(criterion_id=f"test-{n}", statement="The named test passes", check="test", test_id=test)
        for n, test in enumerate(manifest.test_ids, start=1)
    ]
    human = AcceptanceCriterion(criterion_id="human", statement="A person reads the draft and merges it", check="human")
    return Task(
        task_id=f"rehearsal/{case.case_id}",
        title=case.title,
        description=case.description,
        repo=repo,
        base_sha=base_sha,
        allowed_paths=case.allowed_paths,
        capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
        risk="low",
        data_class=DataClass.PUBLIC,
        budget=ResourceBudget(
            wall_seconds=900,
            cpu_seconds=900,
            memory_mb=2_048,
            disk_mb=512,
            max_processes=64,
            output_bytes=8 * 1024 * 1024,
            tool_calls=30,
            model_tokens=0,
            max_attempts=2,
        ),
        acceptance=(*acceptance, human),
        sources=(),
        requested_by=OPERATOR,
        created_at=format_timestamp(now),
        expires_at=format_timestamp(now + timedelta(days=1)),
    )

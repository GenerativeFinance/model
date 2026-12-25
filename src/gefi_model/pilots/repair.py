"""The supervised repair: check the pair, prepare a task, then run a candidate as far as a person's decision."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.canonical import sha256_hex
from gefi_model.contracts import (
    AcceptanceCriterion,
    Capability,
    DataClass,
    EvidenceClass,
    EvidenceReference,
    GitLocator,
    Integration,
    Principal,
    ResourceBudget,
    Task,
    TestOutcome,
    format_timestamp,
)
from gefi_model.controller import Controller, Provenance, TaskView
from gefi_model.controller.states import State
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.pilots.components import PilotExecutor, PilotReplay, Workbench, expected_failures, failing
from gefi_model.pilots.spec import Pilot
from gefi_model.pilots.tree import git, make_patch, read_file
from gefi_model.ports import ProtectedFile, RetrievedSource, TestManifest

WRITER = Principal(kind="agent", id="pilot-writer")
_BUDGET = ResourceBudget(
    wall_seconds=1_800,
    cpu_seconds=1_800,
    memory_mb=2_048,
    disk_mb=512,
    max_processes=64,
    output_bytes=8 * 1024 * 1024,
    tool_calls=30,
    model_tokens=0,
    max_attempts=2,
)


def manifest_of(pilot: Pilot) -> TestManifest:
    suites = (pilot.spec.existing, pilot.spec.regression)
    return TestManifest(
        test_ids=tuple(test for suite in suites for test in suite.test_ids),
        protected=tuple(ProtectedFile(path=s.path, sha256=s.sha256) for s in suites),
    )


def _table(outcomes: tuple[TestOutcome, ...]) -> dict[str, str]:
    return {o.test_id: o.outcome for o in outcomes}


def verify_pair(bench: Workbench) -> dict[str, Any]:
    """Show that the defect exists before the product's fix and not after it, and that nothing else moved."""
    spec = bench.pilot.spec
    suites = (spec.existing, spec.regression, spec.upstream)
    parents = git(bench.clone, "rev-list", "--parents", "-n", "1", spec.fixing_sha).decode().split()[1:]
    before, asserted, _ = bench.run(spec.failing_sha, suites)
    after, _, _ = bench.run(spec.fixing_sha, (spec.regression, spec.upstream))
    checks = {
        "failing_commit_is_the_parent": parents == [spec.failing_sha],
        "defect_reproduced": failing(before) == expected_failures(*suites),
        "failures_are_assertions": asserted,
        "known_good_control_passes": not failing(after),
    }
    return {"ok": all(checks.values()), "checks": checks, "before": _table(before), "after": _table(after)}


def _source(pilot: Pilot, clone: Any, now: datetime) -> RetrievedSource:
    spec = pilot.spec
    content = read_file(clone, spec.failing_sha, spec.writable)
    blob = git(clone, "rev-parse", f"{spec.failing_sha}:{spec.writable}").decode().strip()
    reference = EvidenceReference(
        reference_id="writable-file",
        title="The file that may change, before the fix",
        locator=GitLocator(repo=spec.repo, commit_sha=spec.failing_sha, path=spec.writable, blob_sha=blob),
        content_sha256=sha256_hex(content),
        data_class=DataClass.INTERNAL,
        evidence_class=EvidenceClass.REPRODUCED,
        retrieved_at=format_timestamp(now),
    )
    return RetrievedSource(reference, content)


def prepare(
    controller: Controller, bench: Workbench, operator: Principal, clock: Callable[[], datetime] | None = None
) -> TaskView:
    """Verify the pair, then submit, scope and plan. The next step is a person's authorization."""
    if not verify_pair(bench)["ok"]:
        raise PolicyError("pair_not_verified", "the commits do not show the defect and its fix")
    spec = bench.pilot.spec
    clock = clock or (lambda: datetime.now(UTC))
    now = clock()
    manifest, source = manifest_of(bench.pilot), _source(bench.pilot, bench.clone, now)
    acceptance = [
        AcceptanceCriterion(criterion_id=f"test-{n}", statement="The named test passes", check="test", test_id=test)
        for n, test in enumerate(manifest.test_ids, start=1)
    ]
    acceptance.append(
        AcceptanceCriterion(criterion_id="human", statement="A person reads the patch and accepts it", check="human")
    )
    task = Task(
        task_id=spec.pilot_id,
        title=spec.title,
        description=bench.pilot.issue,
        repo=spec.repo,
        base_sha=spec.failing_sha,
        allowed_paths=(spec.writable,),
        capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
        risk="low",
        data_class=DataClass.INTERNAL,
        budget=_BUDGET,
        acceptance=tuple(acceptance),
        sources=(source.reference,),
        requested_by=operator,
        created_at=format_timestamp(now),
        expires_at=format_timestamp(now + timedelta(days=1)),
    )
    controller.submit(task)
    controller.scope(task.task_id)
    return controller.plan(task.task_id, TemplatePlanner(manifest.test_ids, clock), manifest, (source,))


def candidate_patch(bench: Workbench, replacement: bytes | None = None) -> bytes:
    """The diff from the broken file to the pilot's candidate, or to other text given by a test."""
    spec = bench.pilot.spec
    before = read_file(bench.clone, spec.failing_sha, spec.writable)
    return make_patch(spec.writable, before, bench.pilot.candidate if replacement is None else replacement)


def execute(
    controller: Controller, executor: PilotExecutor, replay: PilotReplay, patch: bytes, task_id: str
) -> TaskView:
    """Propose, test, replay and hand off. It stops at the first failure and never decides."""
    if controller.view(task_id).state is not State.AUTHORIZED:
        raise GefiModelError(ReasonCode.CONFLICT, "a person must authorize the plan first")
    lease = controller.acquire(task_id, WRITER)
    try:
        # The reference fix was visible while this pilot was built, so no result here is a blind one.
        controller.propose(lease, patch, Provenance(integration=Integration.INTEGRATED, exposed_to_fix=True))
        if controller.run_tests(lease, executor).state is not State.TESTED:
            return controller.view(task_id)
    finally:
        if controller.view(task_id).state in (State.AUTHORIZED, State.PROPOSED, State.TESTED):
            controller.release(lease)
    if controller.review(task_id, replay).state is not State.REVIEWED:
        return controller.view(task_id)
    return controller.hand_off(task_id)


def compare_upstream(bench: Workbench, patch: bytes) -> dict[str, str]:
    """How the candidate does on the product's own test. For the reader only: it was not part of the task."""
    outcomes, _, _ = bench.run(bench.pilot.spec.failing_sha, (bench.pilot.spec.upstream,), patch)
    return _table(outcomes)

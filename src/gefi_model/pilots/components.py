"""The pilot's test runner and replay. Both really run the tests; neither is a qualified component."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts import (
    CandidateBinding,
    EvidenceClass,
    ExecutionReceipt,
    FailureReason,
    Integration,
    Principal,
    ResourceUsage,
    ReviewReceipt,
    TestOutcome,
    ToolRequest,
    ToolResult,
    format_timestamp,
)
from gefi_model.errors import PolicyError, ReasonCode
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.spec import Pilot, SuiteFile
from gefi_model.pilots.tree import apply_patch, check_protected, materialise, read_file
from gefi_model.ports import Blobs, TestManifest, TestReport

Clock = Callable[[], datetime]
SECONDS = 60


def _now() -> datetime:
    return datetime.now(UTC)


def _blob(blobs: Blobs, identity: str) -> bytes:
    content = blobs.get(identity)
    if content is None or sha256_hex(content) != identity:
        raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "an input is missing or is not the bytes it is named after")
    return content


class Bench(Protocol):
    """Runs the frozen suites on one base commit, each time in a new tree."""

    @property
    def base_sha(self) -> str: ...

    @property
    def suites(self) -> tuple[SuiteFile, ...]: ...

    @property
    def sandbox(self) -> Sandbox: ...

    def trial(
        self, patch: bytes = b"", manifest: TestManifest | None = None
    ) -> tuple[tuple[TestOutcome, ...], bool, int]:
        """Outcomes, whether every failure was an assertion, and milliseconds."""
        ...


class Workbench:
    """Builds a new tree for every run, so nothing carries over from one run to the next."""

    def __init__(self, pilot: Pilot, clone: Path, sandbox: Sandbox) -> None:
        self.pilot, self.clone, self.sandbox = pilot, clone, sandbox

    @property
    def base_sha(self) -> str:
        return self.pilot.spec.failing_sha

    @property
    def suites(self) -> tuple[SuiteFile, ...]:
        return self.pilot.spec.existing, self.pilot.spec.regression

    def trial(
        self, patch: bytes = b"", manifest: TestManifest | None = None
    ) -> tuple[tuple[TestOutcome, ...], bool, int]:
        return self.run(self.base_sha, self.suites, patch, manifest)

    def run(
        self, commit: str, suites: tuple[SuiteFile, ...], patch: bytes = b"", manifest: TestManifest | None = None
    ) -> tuple[tuple[TestOutcome, ...], bool, int]:
        spec = self.pilot.spec
        outcomes: list[TestOutcome] = []
        asserted, elapsed = True, 0
        with tempfile.TemporaryDirectory(prefix="gefi-pilot-") as name:
            tree = Path(name)
            materialise(self.clone, commit, spec.load, tree)
            if patch:
                apply_patch(tree, patch)
            (tree / spec.regression.path).write_bytes(self.pilot.regression)
            if spec.upstream in suites:
                # Under its own name, so that it never replaces the frozen test it grew from.
                (tree / spec.upstream.path).write_bytes(self.upstream())
            if manifest is not None:
                check_protected(tree, manifest)
            for suite in suites:
                done = self.sandbox.run(tree, spec.workdir, spec.node_arguments, suite, SECONDS)
                outcomes += done.outcomes
                asserted &= done.assertion_failures
                elapsed += done.wall_ms
        return tuple(outcomes), asserted, elapsed

    def upstream(self) -> bytes:
        spec = self.pilot.spec
        content = read_file(self.clone, spec.fixing_sha, spec.existing.path)
        if sha256_hex(content) != spec.upstream.sha256:
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the upstream test is not the frozen one")
        return content


class PilotExecutor:
    integration = Integration.INTEGRATED

    def __init__(self, bench: Bench, clock: Clock = _now) -> None:
        self._bench, self._clock = bench, clock

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult:
        started = self._clock()
        if request.tool != "run-tests" or request.base_sha != self._bench.base_sha:
            raise PolicyError(ReasonCode.CAPABILITY_DENIED, "this runner tests one pilot at its frozen base")
        manifest = TestManifest.model_validate_json(_blob(blobs, request.arguments["test_manifest_digest"]))
        patch = _blob(blobs, request.arguments["patch_digest"])
        tests, _, elapsed = self._bench.trial(patch, manifest)
        passed = all(t.outcome == "passed" for t in tests)
        sandbox = self._bench.sandbox
        return ToolResult(
            request_id=request.request_id,
            request_digest=request.digest(),
            status="succeeded" if passed else "failed",
            failure=None if passed else FailureReason(code="tests_failed", message="At least one test did not pass"),
            output=TestReport(tests=tests, toolchain=sandbox.toolchain, isolation=sandbox.isolation).to_wire(),
            usage=ResourceUsage(wall_ms=elapsed, cost_microusd=0),
            integration=self.integration,
            started_at=format_timestamp(started),
            finished_at=format_timestamp(self._clock()),
        )

    def cancel(self, request_id: str) -> None:
        """Runs are synchronous and end with their namespace, so there is nothing left to stop."""


class PilotReplay:
    """Repeats everything from clean bytes under another name.

    It has the same author and operator as the rest of the pilot, so it is not independent. It says `mock` for that
    reason, and the whole task stays a mock until session 5's evaluator takes its place.
    """

    integration = Integration.MOCK

    def __init__(self, bench: Bench, clock: Clock = _now, reviewer: str = "pilot-replay") -> None:
        self._bench, self._clock = bench, clock
        self._principal = Principal(kind="service", id=reviewer)

    @property
    def principal(self) -> Principal:
        return self._principal

    def replay(
        self, candidate: CandidateBinding, blobs: Blobs, execution: ExecutionReceipt
    ) -> tuple[ExecutionReceipt | None, ReviewReceipt]:
        started = self._clock()
        sandbox = self._bench.sandbox
        if candidate.base_sha != self._bench.base_sha:
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the candidate has another base")
        manifest = TestManifest.model_validate_json(_blob(blobs, candidate.test_manifest_digest))
        before, asserted, first = self._bench.trial()
        why = None
        if failing(before) != expected_failures(*self._bench.suites) or not asserted:
            why = FailureReason(code="defect_not_reproduced", message="The base does not fail as recorded")
        tests, _, second = self._bench.trial(_blob(blobs, candidate.patch_digest), manifest)
        if why is None and any(t.outcome != "passed" for t in tests):
            why = FailureReason(code="tests_failed", message="At least one test did not pass in the replay")
        finished = self._clock()
        receipt = ExecutionReceipt(
            receipt_id=f"replay-{execution.digest()[:32]}",
            candidate=candidate,
            purpose="replay",
            request_digest=digest(["pilot-replay", candidate.to_wire()]),
            result_digest=digest([t.to_wire() for t in (*before, *tests)]),
            actor=self._principal,
            attempt=execution.attempt,
            fencing_token=execution.fencing_token,
            toolchain=sandbox.toolchain,
            exposed_to_fix=execution.exposed_to_fix,
            isolation=sandbox.isolation,
            status="passed" if why is None else "failed",
            failure=why,
            tests=tests,
            usage=ResourceUsage(wall_ms=first + second, cost_microusd=0),
            evidence_class=EvidenceClass.INCONCLUSIVE if why is None else EvidenceClass.FAILED,
            integration=self.integration,
            started_at=format_timestamp(started),
            finished_at=format_timestamp(finished),
        )
        review = ReviewReceipt(
            receipt_id=f"review-{execution.digest()[:32]}",
            kind="independent_replay",
            candidate=candidate,
            execution_receipt_digest=execution.digest(),
            replay_receipt_digest=receipt.digest(),
            proposer=execution.actor,
            reviewer=self._principal,
            verdict="approved" if why is None else "rejected",
            reasons=() if why is None else (why,),
            integration=self.integration,
            reviewed_at=format_timestamp(finished),
            expires_at=format_timestamp(finished + timedelta(hours=24)),
        )
        return receipt, review


def failing(outcomes: tuple[TestOutcome, ...]) -> set[str]:
    """Everything that did not pass, including tests that did not run."""
    return {o.test_id for o in outcomes if o.outcome != "passed"}


def expected_failures(*suites: SuiteFile) -> set[str]:
    return {suite.test_id(n) for suite in suites for n in suite.fails_before}

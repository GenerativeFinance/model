"""Deterministic stand-ins for other sessions' components.

Each one reports `integration: mock`. The controller then marks the whole task as a mock, for good.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from gefi_model.canonical import digest
from gefi_model.contracts import (
    CandidateBinding,
    Capability,
    EvidenceClass,
    ExecutionReceipt,
    FailureReason,
    Integration,
    Isolation,
    Plan,
    PlanStep,
    Principal,
    ResourceBudget,
    ResourceUsage,
    ReviewReceipt,
    Task,
    TestOutcome,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
    format_timestamp,
)
from gefi_model.controller.roles import select_writer
from gefi_model.ports import Blobs, RetrievedSource, TestManifest, TestReport

Clock = Callable[[], datetime]
_ISOLATION = Isolation(profile="mock", network="unknown", enforced=False)
_TOOLCHAIN = (ToolchainEntry(name="mock", version="1"),)


def _now() -> datetime:
    return datetime.now(UTC)


def manifest_from(blobs: Blobs, identity: str) -> TestManifest:
    return TestManifest.model_validate_json(blobs[identity])


class TemplatePlanner:
    """Fills in one fixed plan: propose, test, review. It reads nothing, so it states what it does not know."""

    integration = Integration.MOCK

    def __init__(self, test_ids: tuple[str, ...], clock: Clock = _now) -> None:
        self._test_ids = test_ids
        self._clock = clock

    def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan:
        limits = task.budget.to_wire()
        for name in ("wall_seconds", "cpu_seconds", "output_bytes", "tool_calls", "model_tokens", "cost_microusd"):
            limits[name] //= 3
        share = ResourceBudget(**limits)
        return Plan(
            plan_id=f"{task.task_id}/plan-{revision}",
            task_id=task.task_id,
            task_digest=task.digest(),
            base_sha=task.base_sha,
            revision=revision,
            planner=Principal(kind="service", id="template-planner"),
            status="ready",
            steps=(
                PlanStep(
                    step_id="propose",
                    role=select_writer(task).name,
                    objective="Propose the smallest patch that meets the acceptance criteria",
                    capabilities=tuple(
                        c for c in (Capability.PATCH_PROPOSE, Capability.MODEL_INFER) if c in task.capabilities
                    ),
                    paths=task.allowed_paths,
                    budget=share,
                ),
                PlanStep(
                    step_id="test",
                    role="test-runner",
                    objective="Run the named tests on the frozen patch",
                    capabilities=(Capability.TEST_EXECUTE,),
                    depends_on=("propose",),
                    budget=share,
                ),
                PlanStep(
                    step_id="review",
                    role="reviewer",
                    objective="Replay the frozen patch from clean bytes",
                    capabilities=(Capability.TEST_EXECUTE,),
                    depends_on=("test",),
                    budget=share,
                ),
            ),
            citations=tuple(source.reference for source in sources),
            test_ids=self._test_ids,
            unknowns=("Written from a template: impact and callers were not analysed",),
            rollback="Discard the local patch",
            created_at=format_timestamp(self._clock()),
        )


class ScriptedExecutor:
    """Returns prepared outcomes and counts how often each operation ran."""

    integration = Integration.MOCK

    def __init__(self, outcome: str = "passed", clock: Clock = _now) -> None:
        self.outcome = outcome
        self.runs: dict[str, int] = {}
        self.cancelled: list[str] = []
        self._clock = clock

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult:
        self.runs[request.idempotency_key] = self.runs.get(request.idempotency_key, 0) + 1
        manifest = manifest_from(blobs, request.arguments["test_manifest_digest"])
        report = TestReport(
            tests=tuple(
                TestOutcome.model_validate({"test_id": test_id, "outcome": self.outcome})
                for test_id in manifest.test_ids
            ),
            toolchain=_TOOLCHAIN,
            isolation=_ISOLATION,
        )
        passed = self.outcome == "passed"
        now = format_timestamp(self._clock())
        return ToolResult(
            request_id=request.request_id,
            request_digest=request.digest(),
            status="succeeded" if passed else "failed",
            failure=None if passed else FailureReason(code="tests_failed", message="Scripted failure"),
            output=report.to_wire(),
            usage=ResourceUsage(),
            integration=self.integration,
            started_at=now,
            finished_at=now,
        )

    def cancel(self, request_id: str) -> None:
        self.cancelled.append(request_id)


class ScriptedEvaluator:
    """Approves or rejects as told. It replays nothing, so its receipts are mocks."""

    integration = Integration.MOCK

    def __init__(
        self, reviewer: str = "mock-evaluator", approve: bool = True, clock: Clock = _now, hours: int = 12
    ) -> None:
        self._principal = Principal(kind="service", id=reviewer)
        self.approve = approve
        self.runs = 0
        self._clock = clock
        self._hours = hours

    @property
    def principal(self) -> Principal:
        return self._principal

    def replay(
        self, candidate: CandidateBinding, blobs: Blobs, execution: ExecutionReceipt
    ) -> tuple[ExecutionReceipt | None, ReviewReceipt]:
        self.runs += 1
        now = self._clock()
        stamp = format_timestamp(now)
        manifest = manifest_from(blobs, candidate.test_manifest_digest)
        why = None if self.approve else FailureReason(code="review_rejected", message="Scripted rejection")
        replay = ExecutionReceipt(
            receipt_id=f"replay-{execution.digest()[:32]}",
            candidate=candidate,
            purpose="replay",
            request_digest=digest(["mock-replay", execution.digest()]),
            result_digest=digest(["mock-replay-result", self.approve]),
            actor=self._principal,
            attempt=execution.attempt,
            fencing_token=execution.fencing_token,
            toolchain=_TOOLCHAIN,
            isolation=_ISOLATION,
            status="passed" if self.approve else "failed",
            failure=why,
            tests=tuple(
                TestOutcome(test_id=t, outcome="passed" if self.approve else "failed") for t in manifest.test_ids
            ),
            usage=ResourceUsage(),
            evidence_class=EvidenceClass.SYNTHETIC_BENCHMARK if self.approve else EvidenceClass.FAILED,
            integration=self.integration,
            started_at=stamp,
            finished_at=stamp,
        )
        review = ReviewReceipt(
            receipt_id=f"review-{execution.digest()[:32]}",
            kind="independent_replay",
            candidate=candidate,
            execution_receipt_digest=execution.digest(),
            replay_receipt_digest=replay.digest(),
            proposer=execution.actor,
            reviewer=self._principal,
            verdict="approved" if self.approve else "rejected",
            reasons=() if why is None else (why,),
            integration=self.integration,
            reviewed_at=stamp,
            expires_at=format_timestamp(now + timedelta(hours=self._hours)),
        )
        return replay, review

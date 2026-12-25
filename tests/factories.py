"""Synthetic contract documents. Every value is invented; none describes a real task or result."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts import (
    AcceptanceCriterion,
    CandidateBinding,
    Capability,
    Contract,
    DataClass,
    EvidenceClass,
    EvidenceReference,
    ExecutionReceipt,
    FailureReason,
    GitLocator,
    Integration,
    Isolation,
    Metric,
    Plan,
    PlanStep,
    Principal,
    QualificationReceipt,
    QualificationSubject,
    ResourceBudget,
    ResourceUsage,
    ReviewReceipt,
    Task,
    TestOutcome,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
)

T0 = "2026-12-24T12:00:00Z"
T1 = "2026-12-24T12:05:00Z"
LATER = "2026-12-25T12:00:00Z"
BASE_SHA = "a" * 40
WRITER = Principal(kind="agent", id="writer-1")
REVIEWER = Principal(kind="agent", id="reviewer-1")
HUMAN = Principal(kind="human", id="human-1")
SCOPE = "platform/packages/calc/src/synthetic"
TEST_ID = "synthetic::rounds_half_even"


def rebuild[C: Contract](document: C, **changes: Any) -> C:
    """Copy with changes, running every validator again (model_copy would skip them)."""
    return type(document)(**{**{name: getattr(document, name) for name in type(document).model_fields}, **changes})


def budget(**changes: int) -> ResourceBudget:
    values = {
        "wall_seconds": 600,
        "cpu_seconds": 600,
        "memory_mb": 1024,
        "disk_mb": 512,
        "max_processes": 32,
        "output_bytes": 1_000_000,
        "tool_calls": 20,
        "model_tokens": 10_000,
        "max_attempts": 2,
    }
    return ResourceBudget(**(values | changes))


def evidence(**changes: Any) -> EvidenceReference:
    values: dict[str, Any] = {
        "reference_id": "src-1",
        "title": "Synthetic source file",
        "locator": GitLocator(
            repo="GenerativeFinance/gefi",
            commit_sha=BASE_SHA,
            path=f"{SCOPE}/round.ts",
            blob_sha="b" * 40,
            line_start=3,
            line_end=9,
        ),
        "content_sha256": digest("synthetic source"),
        "data_class": DataClass.SYNTHETIC,
        "evidence_class": EvidenceClass.SYNTHETIC_BENCHMARK,
        "retrieved_at": T0,
    }
    return EvidenceReference(**(values | changes))


def task(**changes: Any) -> Task:
    values: dict[str, Any] = {
        "task_id": "task-1",
        "title": "Correct synthetic rounding",
        "description": "A synthetic function rounds half up. It should round half to even.",
        "repo": "GenerativeFinance/gefi",
        "base_sha": BASE_SHA,
        "allowed_paths": (SCOPE,),
        "capabilities": (Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
        "risk": "low",
        "data_class": DataClass.SYNTHETIC,
        "budget": budget(),
        "acceptance": (
            AcceptanceCriterion(
                criterion_id="ac-1", statement="2.5 rounds to 2 and 3.5 rounds to 4", check="test", test_id=TEST_ID
            ),
            AcceptanceCriterion(criterion_id="ac-2", statement="A person accepts the patch", check="human"),
        ),
        "sources": (evidence(),),
        "requested_by": HUMAN,
        "created_at": T0,
        "expires_at": LATER,
    }
    return Task(**(values | changes))


def plan(for_task: Task | None = None, **changes: Any) -> Plan:
    subject = for_task or task()
    half = budget(
        wall_seconds=300, cpu_seconds=300, output_bytes=500_000, tool_calls=10, model_tokens=5_000, max_attempts=2
    )
    values: dict[str, Any] = {
        "plan_id": "plan-1",
        "task_id": subject.task_id,
        "task_digest": subject.digest(),
        "base_sha": subject.base_sha,
        "revision": 1,
        "planner": Principal(kind="service", id="planner-1"),
        "status": "ready",
        "steps": (
            PlanStep(
                step_id="propose",
                role="typescript",
                objective="Propose the smallest correction",
                capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE),
                paths=subject.allowed_paths,
                budget=half,
            ),
            PlanStep(
                step_id="test",
                role="test-runner",
                objective="Run the acceptance test",
                capabilities=(Capability.TEST_EXECUTE,),
                depends_on=("propose",),
                budget=half,
            ),
        ),
        "citations": (evidence(),),
        "test_ids": (TEST_ID,),
        "unknowns": ("Callers outside the synthetic package were not searched",),
        "rollback": "Discard the local patch",
        "created_at": T0,
    }
    return Plan(**(values | changes))


def request(**changes: Any) -> ToolRequest:
    subject = task()
    planned = plan(subject)
    values: dict[str, Any] = {
        "request_id": "req-1",
        "idempotency_key": digest("task-1/test/1"),
        "task_id": subject.task_id,
        "task_digest": subject.digest(),
        "plan_digest": planned.digest(),
        "step_id": "test",
        "base_sha": subject.base_sha,
        "attempt": 1,
        "fencing_token": 1,
        "principal": WRITER,
        "tool": "node-test",
        "tool_version": "1",
        "capability": Capability.TEST_EXECUTE,
        "arguments": {"test_ids": [TEST_ID]},
        "read_paths": (SCOPE,),
        "budget": planned.steps[1].budget,
        "issued_at": T0,
        "expires_at": T1,
    }
    return ToolRequest(**(values | changes))


def result(for_request: ToolRequest | None = None, **changes: Any) -> ToolResult:
    asked = for_request or request()
    values: dict[str, Any] = {
        "request_id": asked.request_id,
        "request_digest": asked.digest(),
        "status": "succeeded",
        "exit_code": 0,
        "output": {"passed": 1},
        "usage": ResourceUsage(wall_ms=120),
        "integration": Integration.MOCK,
        "started_at": T0,
        "finished_at": T1,
    }
    return ToolResult(**(values | changes))


def candidate(**changes: Any) -> CandidateBinding:
    subject = task()
    values: dict[str, Any] = {
        "task_digest": subject.digest(),
        "plan_digest": plan(subject).digest(),
        "repo": subject.repo,
        "base_sha": subject.base_sha,
        "patch_digest": digest("synthetic patch"),
        "test_manifest_digest": digest([TEST_ID]),
    }
    return CandidateBinding(**(values | changes))


def execution(**changes: Any) -> ExecutionReceipt:
    asked = request()
    values: dict[str, Any] = {
        "receipt_id": "exec-1",
        "candidate": candidate(),
        "purpose": "candidate",
        "request_digest": asked.digest(),
        "result_digest": result(asked).digest(),
        "actor": WRITER,
        "attempt": 1,
        "fencing_token": 1,
        "toolchain": (ToolchainEntry(name="node", version="22.0.0"),),
        "isolation": Isolation(profile="mock", network="unknown", enforced=False),
        "status": "passed",
        "tests": (TestOutcome(test_id=TEST_ID, outcome="passed"),),
        "usage": ResourceUsage(wall_ms=120),
        "evidence_class": EvidenceClass.SYNTHETIC_BENCHMARK,
        "integration": Integration.MOCK,
        "started_at": T0,
        "finished_at": T1,
    }
    return ExecutionReceipt(**(values | changes))


def review(for_execution: ExecutionReceipt | None = None, **changes: Any) -> ReviewReceipt:
    done = for_execution or execution()
    values: dict[str, Any] = {
        "receipt_id": "review-1",
        "kind": "independent_replay",
        "candidate": done.candidate,
        "execution_receipt_digest": done.digest(),
        "replay_receipt_digest": rebuild(done, receipt_id="exec-2", purpose="replay", actor=REVIEWER).digest(),
        "proposer": done.actor,
        "reviewer": REVIEWER,
        "verdict": "approved",
        "integration": Integration.MOCK,
        "reviewed_at": T1,
        "expires_at": LATER,
    }
    return ReviewReceipt(**(values | changes))


def qualification(**changes: Any) -> QualificationReceipt:
    values: dict[str, Any] = {
        "receipt_id": "qual-1",
        "subject": QualificationSubject(kind="specialist", id="typescript", digest=digest("synthetic profile")),
        "owner": Principal(kind="service", id="session-1"),
        "evaluator": Principal(kind="service", id="session-5"),
        "suite_id": "synthetic-suite",
        "suite_digest": digest("synthetic suite"),
        "outcome": "inconclusive",
        "metrics": (Metric(name="recall", numerator=3, denominator=4),),
        "blockers": (FailureReason(code="mock_only", message="Only mock components took part"),),
        "evidence_class": EvidenceClass.INCONCLUSIVE,
        "integration": Integration.MOCK,
        "valid_from": T0,
        "valid_until": LATER,
    }
    return QualificationReceipt(**(values | changes))


ALL: dict[str, Callable[..., Contract]] = {
    "task": task,
    "plan": plan,
    "tool-request": request,
    "tool-result": result,
    "execution-receipt": execution,
    "review-receipt": review,
    "evidence-reference": evidence,
    "qualification-receipt": qualification,
}

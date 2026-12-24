"""Rules that need more than one document. Each raises PolicyError with a stable code, before any side effect."""

from __future__ import annotations

from datetime import datetime

from gefi_model.config import Settings
from gefi_model.contracts import (
    CandidateBinding,
    ExecutionReceipt,
    Plan,
    ResourceBudget,
    ReviewReceipt,
    Task,
    ToolRequest,
    ToolResult,
    parse_timestamp,
)
from gefi_model.errors import PolicyError, ReasonCode
from gefi_model.paths import outside_scope

# Counted across a plan. The others bound each step on its own.
_CUMULATIVE = ("wall_seconds", "cpu_seconds", "output_bytes", "tool_calls", "model_tokens", "cost_microusd")


def _budget(limit: ResourceBudget, asked: ResourceBudget, what: str) -> None:
    if fields := limit.exceeded_by(asked):
        raise PolicyError(ReasonCode.BUDGET_EXCEEDED, f"{what} exceeds its budget", detail={"fields": fields})


def _match(what: str, expected: object, actual: object) -> None:
    if expected != actual:
        raise PolicyError(
            ReasonCode.IDENTITY_MISMATCH,
            f"{what} does not match",
            detail={"field": what, "expected": str(expected), "actual": str(actual)},
        )


def _live(expires_at: str, now: datetime, what: str) -> None:
    if now >= parse_timestamp(expires_at):
        raise PolicyError(ReasonCode.EXPIRED, f"{what} has expired", detail={"expires_at": expires_at})


def check_task(task: Task, settings: Settings, now: datetime) -> None:
    if task.repo.casefold() not in {name.casefold() for name in settings.allowed_repos}:
        raise PolicyError(ReasonCode.REPOSITORY_DENIED, "repository is not allowed", detail={"repo": task.repo})
    _budget(settings.budget_ceiling, task.budget, "task")
    _live(task.expires_at, now, "task")


def check_plan(plan: Plan, task: Task) -> None:
    """A plan may narrow its task, never widen it."""
    _match("task_id", task.task_id, plan.task_id)
    _match("task_digest", task.digest(), plan.task_digest)
    _match("base_sha", task.base_sha, plan.base_sha)
    for step in plan.steps:
        if extra := sorted(set(step.capabilities) - set(task.capabilities)):
            raise PolicyError(
                ReasonCode.CAPABILITY_DENIED,
                f"step {step.step_id} asks for a capability the task lacks",
                detail={"step_id": step.step_id, "capabilities": [str(c) for c in extra]},
            )
        if "patch_propose" in step.capabilities and (bad := outside_scope(step.paths, task.allowed_paths)):
            raise PolicyError(
                ReasonCode.PATH_OUT_OF_SCOPE,
                f"step {step.step_id} would write outside the task",
                detail={"step_id": step.step_id, "paths": bad},
            )
        _budget(task.budget, step.budget, f"step {step.step_id}")
    limits = task.budget.to_wire()
    over = [name for name in _CUMULATIVE if sum(getattr(s.budget, name) for s in plan.steps) > limits[name]]
    if over:
        raise PolicyError(
            ReasonCode.BUDGET_EXCEEDED, "the steps together exceed the task budget", detail={"fields": over}
        )


def check_request(request: ToolRequest, task: Task, plan: Plan, now: datetime) -> None:
    check_plan(plan, task)
    _match("task_id", task.task_id, request.task_id)
    _match("task_digest", task.digest(), request.task_digest)
    _match("plan_digest", plan.digest(), request.plan_digest)
    _match("base_sha", task.base_sha, request.base_sha)
    step = next((s for s in plan.steps if s.step_id == request.step_id), None)
    if step is None:
        raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the plan has no such step")
    if request.capability not in step.capabilities:
        raise PolicyError(
            ReasonCode.CAPABILITY_DENIED,
            "the step does not grant this capability",
            detail={"capability": str(request.capability)},
        )
    if bad := outside_scope(request.write_paths, step.paths):
        raise PolicyError(ReasonCode.PATH_OUT_OF_SCOPE, "write outside the step", detail={"paths": bad})
    _budget(step.budget, request.budget, "request")
    if request.attempt > step.budget.max_attempts:
        raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "no attempts left", detail={"fields": ["max_attempts"]})
    _live(request.expires_at, now, "request")
    _live(task.expires_at, now, "task")


def check_result(result: ToolResult, request: ToolRequest) -> None:
    _match("request_id", request.request_id, result.request_id)
    _match("request_digest", request.digest(), result.request_digest)


def check_review(
    review: ReviewReceipt, execution: ExecutionReceipt, candidate: CandidateBinding, now: datetime
) -> None:
    """The review must cover these exact bytes, still be live, and come from someone else."""
    _match("candidate", candidate.to_wire(), execution.candidate.to_wire())
    _match("candidate", candidate.to_wire(), review.candidate.to_wire())
    _match("execution_receipt_digest", execution.digest(), review.execution_receipt_digest)
    _match("proposer", execution.actor.id, review.proposer.id)
    if review.reviewer.id.casefold() == execution.actor.id.casefold():
        raise PolicyError(ReasonCode.SELF_REVIEW, "the writer cannot review its own candidate")
    _live(review.expires_at, now, "review")

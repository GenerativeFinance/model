"""Deterministic specialist selection and decomposition. No model takes part."""

from __future__ import annotations

from dataclasses import dataclass

from gefi_model.contracts import AcceptanceCriterion, Capability, Plan, ResourceBudget, Task
from gefi_model.errors import PolicyError, ReasonCode
from gefi_model.paths import covers

_READ = frozenset({Capability.REPO_READ, Capability.ISSUE_READ, Capability.KNOWLEDGE_READ})
_INFRA = frozenset({Capability.INFRA_READ, Capability.INFRA_PLAN})
_WRITER = _READ | {Capability.MODEL_INFER, Capability.PATCH_PROPOSE}


@dataclass(frozen=True)
class Role:
    name: str
    capabilities: frozenset[Capability]
    max_attempts: int
    paths: tuple[str, ...] = ()
    """Product paths this role may write. Paths come from the product's ADR-0001 ownership."""


ROLES: dict[str, Role] = {
    role.name: role
    for role in (
        Role("typescript", _WRITER, 3, ("platform/apps", "platform/packages")),
        Role("python-quant", _WRITER, 3, ("platform/services/quant-engine", "platform/evaluation")),
        Role(
            "protocols",
            _READ,
            1,
            (
                "platform/services/fl-client",
                "platform/services/fl-coordinator",
                "platform/services/secure-aggregation",
                "platform/services/zk-prover",
                "platform/services/zk-verifier",
                "platform/circuits",
                "platform/contracts",
            ),
        ),
        Role("documentation", _WRITER, 3, ("docs", "platform/docs", "README.md", "platform/README.md")),
        # The workspace manifest and its lock file change together, so one role holds both.
        Role("dependencies", _WRITER, 2, ("platform/package.json", "platform/pnpm-lock.yaml")),
        Role("operations", _READ | _INFRA, 1, ("platform/infra", "platform/ci", ".github")),
        Role("test-runner", _READ | {Capability.TEST_EXECUTE}, 3),
        Role("reviewer", _READ | {Capability.TEST_EXECUTE, Capability.REVIEW_WRITE}, 3),
    )
}


def role_for_path(path: str) -> Role:
    for role in ROLES.values():
        if any(covers(scope, path) for scope in role.paths):
            return role
    raise PolicyError(ReasonCode.PATH_OUT_OF_SCOPE, "no specialist owns this path", detail={"path": path})


def select_writer(task: Task) -> Role:
    """The one role that may write every allowed path. Mixed tasks must be decomposed first."""
    roles = {role.name: role for role in map(role_for_path, task.allowed_paths)}
    if len(roles) != 1:
        raise PolicyError(
            "needs_decomposition" if roles else ReasonCode.PATH_OUT_OF_SCOPE,
            "the task must belong to exactly one specialist",
            detail={"roles": sorted(roles)},
        )
    role = next(iter(roles.values()))
    if Capability.PATCH_PROPOSE in task.capabilities and Capability.PATCH_PROPOSE not in role.capabilities:
        raise PolicyError(ReasonCode.CAPABILITY_DENIED, "this specialist only reviews", detail={"role": role.name})
    return role


def decompose(task: Task, tests_by_role: dict[str, tuple[AcceptanceCriterion, ...]]) -> tuple[Task, ...]:
    """Split a task into one child per specialist, with disjoint paths and a shared total budget.

    The caller must say which acceptance criteria prove each part: a child without its own check is refused.
    """
    groups: dict[str, list[str]] = {}
    for path in task.allowed_paths:
        groups.setdefault(role_for_path(path).name, []).append(path)
    if len(groups) <= 1:
        return (task,)
    if missing := sorted(set(groups) - {name for name, tests in tests_by_role.items() if tests}):
        raise PolicyError(
            "acceptance_missing", "each part needs its own acceptance criteria", detail={"roles": missing}
        )
    share = len(groups)
    limits = task.budget.to_wire()
    for name in (
        "wall_seconds",
        "cpu_seconds",
        "output_bytes",
        "tool_calls",
        "model_tokens",
        "cost_microusd",
        "max_attempts",
    ):
        limits[name] //= share
        if limits[name] == 0 and getattr(task.budget, name):
            raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "budget is too small to split", detail={"fields": [name]})
    fields = {name: getattr(task, name) for name in type(task).model_fields}
    return tuple(
        Task(
            **{
                **fields,
                "task_id": f"{task.task_id}/{name}",
                "allowed_paths": tuple(paths),
                "acceptance": tests_by_role[name],
                "budget": ResourceBudget(**limits),
            }
        )
        for name, paths in groups.items()
    )


def check_roles(plan: Plan, task: Task) -> None:
    """Every step uses a known role within that role's limits, and exactly one step may write."""
    writer = select_writer(task) if Capability.PATCH_PROPOSE in task.capabilities else None
    writing = [step for step in plan.steps if Capability.PATCH_PROPOSE in step.capabilities]
    if len(writing) > 1:
        raise PolicyError(ReasonCode.CONFLICT, "a plan has at most one writing step")
    for step in plan.steps:
        role = ROLES.get(step.role)
        if role is None:
            raise PolicyError(ReasonCode.NOT_FOUND, "unknown specialist role", detail={"role": step.role})
        if extra := sorted(set(step.capabilities) - role.capabilities):
            raise PolicyError(
                ReasonCode.CAPABILITY_DENIED,
                f"role {role.name} lacks a capability its step asks for",
                detail={"role": role.name, "capabilities": [str(c) for c in extra]},
            )
        if step.budget.max_attempts > role.max_attempts:
            raise PolicyError(
                ReasonCode.BUDGET_EXCEEDED, "the role allows fewer attempts", detail={"fields": ["max_attempts"]}
            )
    if writing and (writer is None or writing[0].role != writer.name):
        raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the writing step belongs to another specialist", detail={})

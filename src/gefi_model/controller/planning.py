"""Fits a planner that knows only the repository to this controller's roles and frozen tests."""

from __future__ import annotations

from gefi_model.contracts import Capability, Integration, Plan, PlanStep, ResourceBudget, Task
from gefi_model.controller.roles import ROLES, select_writer
from gefi_model.ports import Planner, RetrievedSource, TestManifest

_ROLES = {"repository-analyst": "reviewer", "test-runner": "test-runner", "independent-reviewer": "reviewer"}


class SpecialistPlanner:
    """Assigns each step to a specialist. It may lower a step's limits, and it never adds a step.

    A task may let a model take part, while a repository planner knows nothing of models. The writing step then gets
    that capability of the task. The operator authorizes the finished plan, with this in it.

    The tests that count are those a person froze. Other tests the planner found are kept as open points, not dropped.
    """

    def __init__(self, inner: Planner, manifest: TestManifest) -> None:
        self._inner, self._manifest = inner, manifest

    @property
    def integration(self) -> Integration:
        return self._inner.integration

    def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan:
        plan = self._inner.plan(task, sources, revision)
        if plan.status != "ready":
            return plan
        others = [test for test in plan.test_ids if test not in self._manifest.test_ids]
        notes = [f"Also linked to this change, but not among the frozen tests: {', '.join(others)}"[:500]]
        return plan.model_copy(
            update={
                "steps": tuple(_assign(step, task) for step in plan.steps),
                "test_ids": self._manifest.test_ids,
                "unknowns": (*plan.unknowns, *(notes if others else ()))[-64:],
            }
        )


def _assign(step: PlanStep, task: Task) -> PlanStep:
    if Capability.PATCH_PROPOSE in step.capabilities:
        name = select_writer(task).name
    else:
        name = _ROLES.get(step.role, step.role)  # An unknown role stays as it is, and the controller refuses it.
    role = ROLES.get(name)
    if role is None:
        return step
    needs = step.capabilities
    if Capability.PATCH_PROPOSE in needs and Capability.MODEL_INFER in task.capabilities:
        needs = tuple(dict.fromkeys((*needs, Capability.MODEL_INFER)))
    limits = step.budget.to_wire() | {"max_attempts": min(step.budget.max_attempts, role.max_attempts)}
    return step.model_copy(update={"role": name, "capabilities": needs, "budget": ResourceBudget(**limits)})

"""An operator's grant for infrastructure questions, against a scripted connector. integration: mock"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import factories
import pytest
from harness import MANIFEST, Harness, make_task

from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.contracts import (
    Capability,
    Integration,
    Plan,
    PlanStep,
    Principal,
    ResourceBudget,
    ResourceUsage,
    Task,
    ToolRequest,
    ToolResult,
)
from gefi_model.controller.documents import InfrastructureTool
from gefi_model.controller.infrastructure import InfrastructureDesk
from gefi_model.controller.states import State
from gefi_model.controller.team import TeamDesk
from gefi_model.errors import GefiModelError, PolicyError
from gefi_model.ports import RetrievedSource

OPERATOR = factories.HUMAN
LIST = InfrastructureTool(name="cf_list", capability="infra_read")


def halved(budget: ResourceBudget) -> ResourceBudget:
    whole = {"memory_mb", "disk_mb", "max_processes", "max_attempts"}
    return ResourceBudget(**{k: v if k in whole else v // 2 for k, v in budget.to_wire().items()})


class CloudPlanner(TemplatePlanner):
    """The template's plan with one more step that asks a connector."""

    def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan:
        plan = super().plan(task, sources, revision)
        steps = tuple(step.model_copy(update={"budget": halved(step.budget)}) for step in plan.steps)
        cloud = PlanStep(
            step_id="look",
            role="operations",
            objective="Read the state of the Workers",
            capabilities=tuple(c for c in (Capability.INFRA_READ, Capability.INFRA_PLAN) if c in task.capabilities),
            budget=ResourceBudget(**steps[0].budget.to_wire() | {"max_attempts": 1, "tool_calls": 8}),
        )
        return plan.model_copy(update={"steps": (*steps, cloud)})


class Connector:
    """Counts what reached it."""

    integration = Integration.MOCK
    profile = ("demo", "dev")

    def __init__(self, harness: Harness, act: Callable[[], None] = lambda: None) -> None:
        self.h, self.act, self.asked = harness, act, []  # type: ignore[var-annotated]

    def call(self, request: ToolRequest) -> ToolResult:
        self.asked.append(request)
        self.act()
        return ToolResult(
            request_id=request.request_id,
            request_digest=request.digest(),
            status="succeeded",
            output={"tool": request.tool},
            usage=ResourceUsage(),
            integration=self.integration,
            started_at=request.issued_at,
            finished_at=request.issued_at,
        )


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    harness = Harness(tmp_path / "journal.sqlite3")
    task = make_task()
    task = task.model_copy(update={"capabilities": (*task.capabilities, Capability.INFRA_READ)})
    harness.controller.submit(task)
    harness.controller.scope(task.task_id)
    harness.controller.plan(task.task_id, CloudPlanner(MANIFEST.test_ids, harness.clock), MANIFEST)
    harness.authorize()
    return harness


def grant(h: Harness, **changes: Any) -> str:
    plan = h.controller.view("task-1").plan_digest
    values: dict[str, Any] = {
        "plan_digest": plan,
        "step_id": "look",
        "principal": factories.WRITER,
        "profile": "demo",
        "environment": "dev",
        "tools": (LIST,),
        "max_calls": 2,
    }
    return InfrastructureDesk(h.controller).grant("task-1", changes.pop("operator", OPERATOR), **values | changes)


def refused(code: str, action: Callable[[], object]) -> None:
    with pytest.raises(GefiModelError) as error:
        action()
    assert error.value.code == code


def test_a_granted_question_is_asked_once_and_counted(h: Harness) -> None:
    connector, desk, identity = Connector(h), InfrastructureDesk(h.controller), grant(h)
    first = desk.call(identity, factories.WRITER, "cf_list", {"kind": "worker"}, connector)
    desk.call(identity, factories.WRITER, "cf_list", {"kind": "worker"}, connector)
    assert (first.status, len({r.request_id for r in connector.asked})) == ("succeeded", 2)
    assert connector.asked[0].capability is Capability.INFRA_READ
    refused("budget_exceeded", lambda: desk.call(identity, factories.WRITER, "cf_list", {}, connector))
    assert len(connector.asked) == 2
    assert h.controller.view("task-1").state is State.AUTHORIZED
    h.journal.verify()


def test_only_an_operator_grants_and_only_what_the_step_asks_for(h: Harness) -> None:
    plan_tool = InfrastructureTool(name="cf_plan", capability="infra_plan")
    for code, changes in (
        ("unauthorized_transition", {"operator": factories.WRITER}),
        ("unauthorized_transition", {"principal": OPERATOR}),
        ("capability_denied", {"tools": (plan_tool,)}),
        ("capability_denied", {"step_id": "test"}),
        ("identity_mismatch", {"step_id": "other"}),
        ("identity_mismatch", {"plan_digest": "0" * 64}),
        ("budget_exceeded", {"max_calls": 100}),
        ("invalid_field", {"seconds": 100_000}),
    ):
        refused(code, lambda changes=changes: grant(h, **changes))  # type: ignore[misc]


def test_a_call_outside_the_grant_never_leaves(h: Harness) -> None:
    connector, desk, identity = Connector(h), InfrastructureDesk(h.controller), grant(h)
    refused("grant_unknown", lambda: desk.call("0" * 64, factories.WRITER, "cf_list", {}, connector))
    refused("capability_denied", lambda: desk.call(identity, factories.REVIEWER, "cf_list", {}, connector))
    refused("capability_denied", lambda: desk.call(identity, factories.WRITER, "cf_events", {}, connector))
    connector.profile = ("demo", "prod")
    refused("identity_mismatch", lambda: desk.call(identity, factories.WRITER, "cf_list", {}, connector))
    connector.profile = ("demo", "dev")
    desk.withdraw(identity, OPERATOR)
    refused("grant_withdrawn", lambda: desk.call(identity, factories.WRITER, "cf_list", {}, connector))
    late = grant(h, seconds=60)
    h.clock.advance(60)
    refused("expired", lambda: desk.call(late, factories.WRITER, "cf_list", {}, connector))
    other = grant(h)
    h.controller.cancel("task-1", OPERATOR, "enough")
    refused("conflict", lambda: desk.call(other, factories.WRITER, "cf_list", {}, connector))
    assert connector.asked == []


def test_a_second_grant_adds_no_budget_to_the_step(h: Harness) -> None:
    connector, desk = Connector(h), InfrastructureDesk(h.controller)
    first, second = grant(h, max_calls=6), grant(h, max_calls=6)
    for identity in [first] * 6 + [second] * 2:
        desk.call(identity, factories.WRITER, "cf_list", {}, connector)
    refused("budget_exceeded", lambda: desk.call(second, factories.WRITER, "cf_list", {}, connector))
    assert len(connector.asked) == 8


def test_a_crash_can_lose_a_call_but_never_add_one(h: Harness) -> None:
    def crash() -> None:
        raise KeyboardInterrupt

    identity = grant(h, max_calls=1)
    connector = Connector(h, crash)
    with pytest.raises(KeyboardInterrupt):
        InfrastructureDesk(h.controller).call(identity, factories.WRITER, "cf_list", {}, connector)
    h.restart()
    desk = InfrastructureDesk(h.controller)
    refused("budget_exceeded", lambda: desk.call(identity, factories.WRITER, "cf_list", {}, connector))


def test_a_connector_fault_is_a_recorded_failure(h: Harness) -> None:
    def fault() -> None:
        raise PolicyError("server_closed", "gone")

    result = InfrastructureDesk(h.controller).call(grant(h), factories.WRITER, "cf_list", {}, Connector(h, fault))
    assert (result.status, result.failure and result.failure.code) == ("failed", "server_closed")
    assert h.journal.events("task-1")[-1]["event"] == "infrastructure_answered"


def test_no_capability_can_change_infrastructure() -> None:
    assert {c for c in Capability if c.startswith("infra")} == {Capability.INFRA_READ, Capability.INFRA_PLAN}


def test_with_a_team_only_a_specialist_gets_its_own_tools(tmp_path: Path) -> None:
    harness = Harness(tmp_path / "journal.sqlite3")
    task = make_task().model_copy(update={"capabilities": (*make_task().capabilities, Capability.INFRA_READ)})
    harness.controller.submit(task)
    harness.controller.scope(task.task_id)
    view = harness.controller.plan(task.task_id, CloudPlanner(MANIFEST.test_ids, harness.clock), MANIFEST)
    agents = {
        name: Principal(kind="agent", id=name)
        for name in ("typescript", "qa-testing", "security-review", "infrastructure")
    }
    TeamDesk(harness.controller).assign(task.task_id, OPERATOR, agents)
    harness.authorize()

    def ask(principal: Principal, tool: str) -> str:
        wanted = InfrastructureTool(name=tool, capability="infra_read")
        return InfrastructureDesk(harness.controller).grant(
            task.task_id, OPERATOR, plan_digest=str(view.plan_digest), step_id="look", principal=principal,
            profile="demo", environment="dev", tools=(wanted,), max_calls=2,
        )  # fmt: skip

    assert ask(agents["infrastructure"], "cf_list")
    for who, tool in (
        (agents["typescript"], "cf_list"),
        (factories.WRITER, "cf_list"),
        (agents["infrastructure"], "cf_x"),
    ):
        with pytest.raises(PolicyError) as refused:
            ask(who, tool)
        assert refused.value.code == "capability_denied"

"""Questions to an infrastructure connector, under a grant that an operator gave for one plan step.

Three parties have to agree before a call leaves: the task and plan (they ask for the capability), the operator's grant
(it names the agent, the tools, the profile and a number of calls), and the connector's own policy, which decides again
and knows nothing of this grant. No grant can name a tool that changes something: there is no capability for it.
"""

from __future__ import annotations

from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts import (
    Capability,
    FailureReason,
    Plan,
    PlanStep,
    Principal,
    ResourceUsage,
    Task,
    ToolRequest,
    ToolResult,
    parse_timestamp,
)
from gefi_model.controller.documents import InfrastructureGrant, InfrastructureTool
from gefi_model.controller.engine import MAX_APPROVAL_SECONDS, Controller
from gefi_model.controller.journal import Transaction
from gefi_model.controller.states import State
from gefi_model.controller.team import require_tools
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.policy.checks import check_request, check_result
from gefi_model.ports import Infrastructure

KIND = "infrastructure"
TOOL_VERSION = "cloudflare.v1"
CALL_SECONDS = 60
_STATES = frozenset({State.AUTHORIZED, State.PROPOSED, State.TESTED, State.REVIEWED, State.AWAITING_HUMAN})


class InfrastructureDesk:
    def __init__(self, controller: Controller) -> None:
        self._c = controller

    def grant(
        self,
        task_id: str,
        operator: Principal,
        *,
        plan_digest: str,
        step_id: str,
        principal: Principal,
        profile: str,
        environment: Any,
        tools: tuple[InfrastructureTool, ...],
        max_calls: int,
        seconds: int = 3600,
    ) -> str:
        """Record what an operator permits and return its digest."""
        c = self._c
        c._require_operator(operator)
        if principal.kind == "human":
            raise PolicyError("unauthorized_transition", "a grant is for an agent or a service")
        if not 0 < seconds <= MAX_APPROVAL_SECONDS:
            raise PolicyError(ReasonCode.INVALID_FIELD, "a grant lasts at most one day")
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            self._live(tx, row)
            if plan_digest != row["plan_digest"]:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the plan changed since it was shown")
            require_tools(tx, row, principal, [tool.name for tool in tools], c._specialists)
            step = _step(c._load(tx, Plan, plan_digest), step_id)
            for tool in tools:
                if Capability(tool.capability) not in step.capabilities:
                    raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the step does not ask for this capability")
            if max_calls > step.budget.tool_calls:
                raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "the step has fewer calls", detail={"field": "max_calls"})
            document = InfrastructureGrant(
                task_id=task_id,
                task_digest=row["task_digest"],
                plan_digest=plan_digest,
                step_id=step_id,
                principal=principal,
                profile=profile,
                environment=environment,
                tools=tools,
                max_calls=max_calls,
                fencing_token=tx.next_token(),
                granted_by=operator,
                granted_at=c._stamp(tx.now),
                expires_at=c._stamp(min(tx.now + seconds, row["expires_at"])),
            )
            identity = tx.put(document.canonical())
            tx.sql.execute("INSERT INTO permits (digest, task_id, kind) VALUES (?, ?, ?)", (identity, task_id, KIND))
            c._note(tx, row, "infrastructure_granted", operator, [identity])
            return identity

    def withdraw(self, grant_digest: str, operator: Principal) -> None:
        self._c._require_operator(operator)
        with self._c._journal.transaction() as tx:
            row = tx.sql.execute("SELECT task_id FROM permits WHERE digest = ?", (grant_digest,)).fetchone()
            if row is None:
                raise PolicyError("grant_unknown", "no such grant")
            tx.sql.execute("UPDATE permits SET withdrawn = 1 WHERE digest = ?", (grant_digest,))
            self._c._note(tx, self._c._row(tx, row["task_id"]), "permit_withdrawn", operator, [grant_digest])

    def call(
        self,
        grant_digest: str,
        caller: Principal,
        tool: str,
        arguments: dict[str, Any],
        infrastructure: Infrastructure,
    ) -> ToolResult:
        """Ask once. The call is counted before it leaves, so a crash can only lose a call, never add one."""
        c = self._c
        c._journal.require_sound()
        with c._journal.transaction() as tx:
            permit = tx.sql.execute(
                "SELECT * FROM permits WHERE digest = ? AND kind = ?", (grant_digest, KIND)
            ).fetchone()
            if permit is None:
                raise PolicyError("grant_unknown", "no such grant")
            grant = c._load(tx, InfrastructureGrant, grant_digest)
            row = c._begin(tx, grant.task_id)
            self._live(tx, row)
            if permit["withdrawn"] or grant.plan_digest != row["plan_digest"]:
                raise PolicyError("grant_withdrawn", "the grant was withdrawn or covers an earlier plan")
            if tx.moment >= parse_timestamp(grant.expires_at):
                raise PolicyError(ReasonCode.EXPIRED, "the grant has expired")
            if caller != grant.principal:
                raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the grant is for another principal")
            if infrastructure.profile != (grant.profile, grant.environment):
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the connector serves another profile")
            named = next((item for item in grant.tools if item.name == tool), None)
            if named is None:
                raise PolicyError(ReasonCode.CAPABILITY_DENIED, "the grant does not name this tool")
            if permit["calls"] >= grant.max_calls:
                raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "every call of the grant is used")
            task, plan = c._load(tx, Task, row["task_digest"]), c._load(tx, Plan, row["plan_digest"])
            step = _step(plan, grant.step_id)
            if self._used(tx, grant) >= step.budget.tool_calls:
                raise PolicyError(ReasonCode.BUDGET_EXCEEDED, "every call of the step is used")
            key = digest([KIND, grant_digest, permit["calls"] + 1])
            request = ToolRequest(
                request_id=f"infra-{key[:32]}",
                idempotency_key=key,
                task_id=task.task_id,
                task_digest=row["task_digest"],
                plan_digest=row["plan_digest"],
                step_id=step.step_id,
                base_sha=task.base_sha,
                attempt=1,
                fencing_token=grant.fencing_token,
                principal=caller,
                tool=tool,
                tool_version=TOOL_VERSION,
                capability=Capability(named.capability),
                arguments=arguments,
                budget=step.budget,
                issued_at=c._stamp(tx.now),
                expires_at=min(grant.expires_at, c._stamp(tx.now + CALL_SECONDS)),
            )
            check_request(request, task, plan, tx.moment)
            tx.sql.execute("UPDATE permits SET calls = calls + 1 WHERE digest = ?", (grant_digest,))
            c._note(tx, row, "infrastructure_asked", caller, [grant_digest, tx.put(request.canonical())])
            started = tx.now
        try:
            result = infrastructure.call(request)
            check_result(result, request)
            if result.integration is not infrastructure.integration:
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "connector and result disagree about being a mock")
        except Exception as error:  # noqa: BLE001 - a connector fault must become a recorded failure
            code = error.code if isinstance(error, GefiModelError) else "connector_error"
            result = ToolResult(
                request_id=request.request_id,
                request_digest=request.digest(),
                status="failed",
                failure=FailureReason(code=code, message=type(error).__name__),
                usage=ResourceUsage(),
                integration=infrastructure.integration,
                started_at=c._stamp(started),
                finished_at=c._stamp(started),
            )
        with c._journal.transaction() as tx:
            row = c._begin(tx, grant.task_id)
            tx.sql.execute(
                "UPDATE tasks SET mock = ? WHERE task_id = ?", (c._mock(row, result.integration), grant.task_id)
            )
            c._note(
                tx, row, "infrastructure_answered", caller,
                [request.request_id, result.status, tx.put(result.canonical())],
            )  # fmt: skip
        return result

    def _used(self, tx: Transaction, grant: InfrastructureGrant) -> int:
        """Calls of this step under all of its grants, so that a second grant adds no budget."""
        total = 0
        rows = tx.sql.execute("SELECT digest, calls FROM permits WHERE task_id = ? AND kind = ?", (grant.task_id, KIND))
        for row in rows.fetchall():
            other = self._c._load(tx, InfrastructureGrant, row["digest"])
            if (other.plan_digest, other.step_id) == (grant.plan_digest, grant.step_id):
                total += row["calls"]
        return total

    def _live(self, tx: Transaction, row: Any) -> None:
        if State(row["state"]) not in _STATES:
            raise PolicyError(ReasonCode.CONFLICT, f"a task that is {row['state']} has no authorized plan")
        self._c._live_authorization(tx, row)


def _step(plan: Plan, step_id: str) -> PlanStep:
    step = next((item for item in plan.steps if item.step_id == step_id), None)
    if step is None:
        raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the plan has no such step")
    return step

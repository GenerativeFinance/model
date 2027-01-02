"""Plan linked financial specialist work and reconcile externally supervised results.

The host owns the authenticated actor, frozen request and expected plan digest. Adapters only read current rights,
capabilities and independently verified receipts. Nothing here invokes an engine or approves an operation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter

from pydantic import ValidationError

from gefi_model.adapters.inference.profiling.canon import HEX64, Record, Refusal, digest, need_str, when
from gefi_model.contracts.common import Digest, Model, Timestamp, format_timestamp
from gefi_model.errors import GefiModelError
from gefi_model.routing import consistency, finance, institutional_language
from gefi_model.routing.finance_plan import _Chosen
from gefi_model.routing.finance_workflow_types import (
    Accepted,
    Actor,
    Amount,
    Capability,
    Check,
    Clock,
    Delivery,
    Limits,
    Node,
    Plan,
    Preparation,
    Progress,
    ReadDelivery,
    ReadSnapshot,
    Request,
    Snapshot,
    Step,
    Subject,
    Task,
)


class _IntentRouter:
    name = "finance_workflow"
    evidence_class = "deterministic"

    def vote(self, text: str, offered: Sequence[Record]) -> finance.Vote:
        if institutional_language.INSTRUCTIONS.search(text):
            return finance.Vote(finance.ABSTAIN, "unsupported_request")
        if institutional_language.forecasting(text):
            return finance.Vote(finance.ABSTAIN, "forecast_unqualified")
        if institutional_language.RELATIVE_PERIOD.search(text):
            return finance.Vote(finance.CLARIFY, "relative_period")
        if len(institutional_language.CLAUSES.split(text)) != 1 or institutional_language.DEPENDENT.search(text):
            return finance.Vote(finance.CLARIFY, "unresolved_clause")
        return institutional_language.choose(text, offered)


def identity(model: Model) -> Digest:
    wire = model.to_wire()
    return digest(wire["format"], wire)


def scope(actor: Actor, asked: Record) -> Digest:
    return digest(
        "gefi.model.finance-workflow-scope.v1", [actor.to_wire(), [asked["query"][key] for key in finance.SCOPE]]
    )


def entry_identity(entry: Record) -> Digest:
    return digest("gefi.model.finance-workflow-entry.v1", entry)


def _require(condition: object, reason: str) -> None:
    if not condition:
        raise Refusal(reason)


def _sum(items: Sequence[Limits]) -> Limits:
    return Limits(
        calls=sum(item.calls for item in items),
        milliseconds=sum(item.milliseconds for item in items),
        microusd=sum(item.microusd for item in items),
    )


def _within(used: Limits, allowed: Limits) -> bool:
    return (
        used.calls <= allowed.calls and used.milliseconds <= allowed.milliseconds and used.microusd <= allowed.microusd
    )


def _steps(actor: Actor, request: Request) -> tuple[Step, ...]:
    tasks = {item.id: item for item in request.steps}
    _require(len(tasks) == len(request.steps), "workflow_step_duplicate")
    for item in tasks.values():
        query = finance.validate_question(item.question)["query"]
        _require((query["project"], query["principal"]) == (actor.project, actor.principal), "workflow_scope_denied")
        _require(not (item.links.keys() & item.question["inputs"].keys()), "workflow_input_already_bound")
        _require(all(link.step in tasks for link in item.links.values()), "workflow_dependency_unknown")
    _require(len({item.question["query"]["id"] for item in tasks.values()}) == len(tasks), "workflow_query_duplicate")
    _require(len({item.question["query"]["askedAt"] for item in tasks.values()}) == 1, "workflow_request_mixed")
    graph = TopologicalSorter(
        {name: sorted({link.step for link in item.links.values()}) for name, item in sorted(tasks.items())}
    )
    try:
        return tuple(tasks[name] for name in graph.static_order())
    except CycleError as error:
        raise Refusal("workflow_dependency_cycle") from error


def _snapshot(actor: Actor, read: ReadSnapshot) -> Snapshot:
    snapshot = read(actor)
    if snapshot is None:
        raise Refusal("workflow_authority_unavailable")
    try:
        catalogue = finance.validate_catalogue(deepcopy(snapshot.catalogue))
    except (KeyError, TypeError) as error:
        raise Refusal("workflow_catalogue_invalid") from error
    return Snapshot(catalogue, snapshot.grants, deepcopy(dict(snapshot.vintages)), snapshot.read_capability)


def _capability(s: Snapshot, entry: Record, actor: Actor, item: Step, integration: str, now: Timestamp) -> Capability:
    _require(finance.permitted(entry, item.question, s.grants), "workflow_operation_unavailable")
    scoped, entry_digest = scope(actor, item.question), entry_identity(entry)
    available = s.read_capability(scoped, entry_digest)
    if available is None:
        raise Refusal("workflow_capability_unavailable")
    _require(
        available.scope == scoped
        and available.entry == entry_digest
        and available.verdict == "passed"
        and available.effect == "read_only"
        and available.owner.casefold() != available.reviewer.casefold()
        and available.integration == integration
        and available.evaluated_at <= now < available.expires_at,
        "workflow_capability_unavailable",
    )
    currency = item.question["query"]["currency"]
    _require(
        all(
            (dimension := finance.dimension(unit)) is not None and (dimension != "money" or currency == unit)
            for unit in available.outputs.values()
        )
        and (bool(available.outputs) or entry["kind"] in ("evidence", "model_discovery", "research")),
        "workflow_output_contract_invalid",
    )
    return available


def _question(item: Step, deadline: str, s: Snapshot, now: Timestamp, **extra: Record) -> Record:
    return finance.route(
        {**item.question, **extra},
        router=_IntentRouter(),
        catalogue=s.catalogue,
        grants=s.grants,
        vintages=s.vintages,
        now=now,
        expires_at=deadline,
        proposed_by="finance-workflow",
    )


def _link_types(item: Step, entry: Record, node: Node, prior: Mapping[str, Node]) -> None:
    for dest, link in item.links.items():
        source = prior[link.step]
        spec = entry["inputs"].get(dest)
        unit = source.outputs.get(link.field)
        if spec is None or unit is None:
            raise Refusal("workflow_dependency_field_unknown")
        _require(
            node.scope == source.scope and node.product_revision == source.product_revision,
            "workflow_dependency_scope_mismatch",
        )
        _require(
            spec["dimension"] == finance.dimension(unit)
            and all(spec.get(bound, {"unit": unit})["unit"] == unit for bound in ("minimum", "maximum")),
            "workflow_dependency_unit_mismatch",
        )


def prepare(actor: Actor, request: Request, read: ReadSnapshot, *, now: Timestamp) -> Preparation:
    """Preflight every node before exposing a plan. The host chooses each dependency explicitly."""
    selected = None
    try:
        request = Request.model_validate_json(request.model_dump_json())
        _require(when(now) < when(request.expires_at), "workflow_expired")
        expires_at = when(request.expires_at)
        ordered = _steps(actor, request)
        current = _snapshot(actor, read)
        entries = {item["operation"]: item for item in current.catalogue["entries"]}
        prior: dict[str, Node] = {}
        for step in ordered:
            selected = step.id
            assessment = _question(step, request.expires_at, current, now)
            if assessment["state"] == "abstained":
                raise Refusal("workflow_operation_unavailable")
            if assessment["state"] == "clarify" and (
                assessment["operation"] is None
                or assessment["conflicts"]
                or any(step.question["query"][key] is None for key in set(finance.SCOPE) & set(assessment["missing"]))
                or set(assessment["missing"]) - step.links.keys()
            ):
                return Preparation(plan=None, status=Progress(
                    state="clarify", step=selected, plan=None, integration=request.integration,
                    reason="workflow_assumption_unresolved",
                    missing=tuple(assessment["missing"]),
                    clarification="Confirm the operation, scope and exact assumptions for this step.",
                ))  # fmt: skip
            entry = entries[assessment["operation"]]
            proof = _capability(current, entry, actor, step, request.integration, now)
            expires_at = min(
                expires_at,
                when(proof.expires_at),
                *(
                    when(current.vintages[name]["as_of"]) + timedelta(days=age)
                    for name, age in entry["datasets"].items()
                ),
            )
            node = Node(
                id=step.id, operation=entry["operation"], scope=proof.scope, domain=proof.domain,
                entry=proof.entry, capability=identity(proof), evaluation=proof.evaluation,
                verification_methods=proof.verification_methods, product_revision=proof.product_revision,
                outputs=proof.outputs, links=step.links,
                vintages={name: current.vintages[name]["digest"] for name in entry["datasets"]},
                limits=Limits.model_validate(entry["limits"]),
            )  # fmt: skip
            _link_types(step, entry, node, prior)
            prior[node.id] = node
        nodes = tuple(prior.values())
        reserved = _sum([node.limits for node in nodes])
        _require(_within(reserved, request.budget), "workflow_budget_exceeded")
        _require(when(now) < expires_at, "workflow_expired")
        return Preparation(plan=Plan(
            request=identity(request), actor=actor, catalogue=digest(finance.CATALOGUE_SCHEMA, current.catalogue),
            built_at=now, expires_at=format_timestamp(expires_at), integration=request.integration,
            nodes=nodes, reserved=reserved,
        ), status=None)  # fmt: skip
    except (ValidationError, OSError, GefiModelError) as error:
        return Preparation(plan=None, status=_stopped(request, None, selected, error))


def _stopped(request: Request, plan: Digest | None, step: str | None, error: Exception) -> Progress:
    reason = error.code if isinstance(error, Refusal) and error.code.startswith("workflow_") else "workflow_unavailable"
    return Progress(state="abstained", step=step, plan=plan, reason=reason, integration=request.integration)


def _current(plan: Plan, items: Mapping[str, Step], s: Snapshot, now: Timestamp) -> None:
    _require(when(plan.built_at) <= when(now) < when(plan.expires_at), "workflow_expired")
    if plan.catalogue != digest(finance.CATALOGUE_SCHEMA, s.catalogue):
        raise Refusal("workflow_catalogue_changed")
    entries = {entry["operation"]: entry for entry in s.catalogue["entries"]}
    for node in plan.nodes:
        item, entry = items[node.id], entries[node.operation]
        proof = _capability(s, entry, plan.actor, item, plan.integration, now)
        _require(identity(proof) == node.capability, "workflow_capability_changed")
        _require(
            not finance._data_problems(entry, item.question, s.vintages, now)
            and all(s.vintages[name]["digest"] == value for name, value in node.vintages.items()),
            "workflow_evidence_changed",
        )


def _task(
    plan: Plan,
    plan_id: Digest,
    item: Step,
    node: Node,
    s: Snapshot,
    now: Timestamp,
    done: Mapping[str, Accepted],
) -> Task:
    inputs = item.question["inputs"] | {
        dest: done[link.step].values[link.field].to_wire() for dest, link in node.links.items()
    }
    question = {**item.question, "inputs": inputs}
    checked = finance.route(
        question, router=_Chosen("finance_workflow", node.operation), catalogue=s.catalogue, grants=s.grants,
        vintages=s.vintages, now=now, expires_at=plan.expires_at, proposed_by="finance-workflow",
    )  # fmt: skip
    _require(
        not {"nothing_permitted", "choice_not_offered"}.intersection(checked["reasons"]),
        "workflow_operation_unavailable",
    )
    _require(
        checked["state"] == "proposed"
        and checked["vintages"] == node.vintages
        and checked["operation"] == node.operation,
        "workflow_resolved_input_refused",
    )
    _require(checked["catalogue_digest"] == plan.catalogue, "workflow_catalogue_changed")
    return Task(
        plan=plan_id, step=node.id, scope=node.scope, capability=node.capability,
        subject=Subject.model_validate({name: question["query"][name] for name in finance.SCOPE}),
        proposal=checked["proposal"], inputs={key: Amount.model_validate(value) for key, value in inputs.items()},
        upstream={dest: done[link.step].checks for dest, link in node.links.items()}, vintages=node.vintages,
    )  # fmt: skip


def _same_values(left: Mapping[str, Amount], right: Mapping[str, Amount]) -> bool:
    return left.keys() == right.keys() and all(
        value.unit == right[field].unit and Decimal(value.amount) == Decimal(right[field].amount)
        for field, value in left.items()
    )


def _delivery(
    delivered: Delivery,
    receipt_id: Digest,
    task_id: Digest,
    plan: Plan,
    node: Node,
    now: Timestamp,
) -> Check:
    result, check = delivered.result, delivered.check
    _require(
        identity(result) == receipt_id and result.task == task_id and result.integration == plan.integration
        and plan.built_at <= result.completed_at <= now and result.usage.calls > 0
        and len(result.evidence) == len(set(result.evidence)) and set(result.evidence) == set(node.vintages.values())
        and {field: value.unit for field, value in result.values.items()} == node.outputs,
        "workflow_receipt_mismatch",
    )  # fmt: skip
    _require(
        all(
            not consistency.too_precise(value.amount, value.unit)
            and (finance.dimension(value.unit) != "count" or Decimal(value.amount) % 1 == 0)
            for value in result.values.values()
        ),
        "workflow_receipt_value_invalid",
    )
    if check is None or check.verdict == "unavailable":
        raise Refusal("workflow_verification_unavailable")
    _require(
        check.result == receipt_id and check.integration == plan.integration
        and check.method in node.verification_methods
        and result.issuer.casefold() != check.verifier.casefold() and result.completed_at <= check.checked_at <= now,
        "workflow_verification_mismatch",
    )  # fmt: skip
    _require(check.verdict == "passed" and _same_values(result.values, check.values), "workflow_verification_disagreed")
    return check


def _accept(
    actor: Actor,
    plan: Plan,
    node: Node,
    task: Task,
    refs: Sequence[Digest],
    reader: ReadDelivery,
    clock: Clock,
    tool_reads: set[Digest],
) -> tuple[Accepted, Limits]:
    task_id = identity(task)
    deliveries = []
    checks = []
    for ref in sorted(refs):
        delivered = reader(actor, ref)
        if delivered is None:
            raise Refusal("workflow_receipt_unavailable")
        check = _delivery(delivered, ref, task_id, plan, node, clock())
        _require(delivered.result.tool_receipt not in tool_reads, "workflow_tool_receipt_reused")
        tool_reads.add(delivered.result.tool_receipt)
        deliveries.append(delivered.result)
        checks.append(identity(check))
    first = deliveries[0]
    _require(all(_same_values(first.values, other.values) for other in deliveries), "workflow_results_conflict")
    spent = _sum([result.usage for result in deliveries])
    _require(_within(spent, node.limits), "workflow_budget_exceeded")
    return Accepted(
        step=node.id, task=task_id, operation=node.operation, scope=node.scope, evaluation=node.evaluation,
        subject=task.subject, product_revision=node.product_revision,
        specialist=task.proposal["specialist"], specialist_version=task.proposal["specialistVersion"],
        engine=task.proposal["engine"], engine_version=task.proposal["engineVersion"],
        assumptions=task.inputs, receipts=tuple(sorted(refs)), checks=tuple(checks),
        tool_receipts=tuple(result.tool_receipt for result in deliveries), evidence=tuple(sorted(first.evidence)),
        values=first.values,
    ), spent  # fmt: skip


def advance(
    actor: Actor,
    request: Request,
    plan: Plan,
    expected_plan: Digest,
    receipts: Mapping[str, Sequence[Digest]],
    *,
    read: ReadSnapshot,
    deliveries: ReadDelivery,
    clock: Clock,
) -> Progress:
    """Replay verified receipts in dependency order. A ticket or pending state is never an execution command."""
    selected = None
    latest = plan.built_at

    def observe() -> Timestamp:
        nonlocal latest
        now = clock()
        _require(when(latest) <= when(now), "workflow_clock_reversed")
        _require(when(now) < when(plan.expires_at), "workflow_expired")
        latest = now
        return now

    try:
        request = Request.model_validate_json(request.model_dump_json())
        plan = Plan.model_validate_json(plan.model_dump_json())
        plan_id = identity(plan)
        _require(plan_id == expected_plan and plan.actor == actor, "workflow_plan_mismatch")
        _require(identity(request) == plan.request, "workflow_request_changed")
        items = {item.id: item for item in _steps(actor, request)}
        _require(receipts.keys() <= items.keys(), "workflow_receipt_step_unknown")
        _require(all(1 <= len(group) <= 2 for group in receipts.values()), "workflow_receipt_count_invalid")
        refs = [need_str(ref, "workflow_receipt", HEX64) for group in receipts.values() for ref in group]
        _require(len(refs) == len(set(refs)), "workflow_receipt_reused")
        started = observe()
        current = _snapshot(actor, read)
        _current(plan, items, current, started)
        done: dict[str, Accepted] = {}
        ready = []
        used = []
        tool_reads: set[Digest] = set()
        for node in plan.nodes:
            selected = node.id
            supplied = receipts.get(node.id)
            if any(link.step not in done for link in node.links.values()):
                _require(supplied is None, "workflow_dependency_unverified")
                continue
            task = _task(plan, plan_id, items[node.id], node, current, started, done)
            if supplied is None:
                ready.append(task)
                continue
            accepted, cost = _accept(actor, plan, node, task, supplied, deliveries, observe, tool_reads)
            done[node.id] = accepted
            used.append(cost)
        spent = _sum(used)
        _require(_within(spent, plan.reserved), "workflow_budget_exceeded")
        after = _snapshot(actor, read)
        _current(plan, items, after, observe())
        if ready:
            return Progress(state="ready", plan=plan_id, integration=plan.integration, ready=tuple(ready), spent=spent)
        return Progress(
            state="complete", plan=plan_id, integration=plan.integration, accepted=tuple(done.values()), spent=spent
        )
    except (ValidationError, OSError, GefiModelError) as error:
        return _stopped(request, expected_plan, selected, error)

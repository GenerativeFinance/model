"""Internal, closed types for a read-only financial orchestration handoff."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field

from gefi_model.adapters.inference.profiling.canon import Record
from gefi_model.contracts.common import Count, Digest, GitSha, Integration, Model, Timestamp
from gefi_model.routing import finance

Name = Annotated[str, Field(pattern=rf"^{finance.NAME.pattern}$(?!\n)")]
Label = Annotated[str, Field(pattern=rf"^{finance.LABEL.pattern}$(?!\n)")]
Unit = Annotated[str, Field(min_length=1, max_length=12)]
Domain = Literal["corporate_finance", "valuation", "portfolio", "quantitative_risk", "economics", "markets", "modeling"]
PartState = Literal["proposed", "clarify", "abstained"]


class Actor(Model):
    project: Label
    principal: Label


class Subject(Model):
    entity: Label | None
    period: Annotated[str, Field(pattern=r"^[0-9]{4}(?:-(?:Q[1-4]|0[1-9]|1[0-2]))?$(?!\n)")] | None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$(?!\n)")] | None


class Limits(Model):
    calls: Count
    milliseconds: Count
    microusd: Count


class Amount(Model):
    amount: Annotated[str, Field(pattern=rf"^{finance.AMOUNT.pattern}$(?!\n)")]
    unit: Unit


class Link(Model):
    step: Name
    field: Name


class Step(Model):
    id: Name
    question: Record
    links: Annotated[dict[Name, Link], Field(max_length=8)] = Field(default_factory=dict)


class Request(Model):
    """The host binds the parent request and each independently scoped question."""

    format: Literal["gefi.model.finance-workflow-request.v1"] = "gefi.model.finance-workflow-request.v1"
    request: Digest
    steps: Annotated[tuple[Step, ...], Field(min_length=1, max_length=8)]
    budget: Limits
    expires_at: Timestamp
    integration: Integration


class Capability(Model):
    """An authenticated host projection of a current per-operation qualification decision."""

    format: Literal["gefi.model.finance-workflow-capability.v1"] = "gefi.model.finance-workflow-capability.v1"
    scope: Digest
    entry: Digest
    product_revision: GitSha
    domain: Domain
    outputs: Annotated[dict[Name, Unit], Field(max_length=16)]
    evaluation: Digest
    verification_methods: Annotated[tuple[Digest, ...], Field(min_length=1, max_length=4)]
    evaluated_at: Timestamp
    expires_at: Timestamp
    owner: Label
    reviewer: Label
    integration: Integration
    verdict: Literal["passed", "withheld"]
    effect: Literal["read_only", "mutating"]


@dataclass(frozen=True)
class Snapshot:
    """Scoped, trusted catalogue, data and capability reads. The host resolves current rights on each read."""

    catalogue: Record
    grants: finance.Grants
    vintages: Mapping[str, Record]
    read_capability: Callable[[Digest, Digest], Capability | None]


class Node(Model):
    id: Name
    operation: Name
    scope: Digest
    domain: Domain
    entry: Digest
    capability: Digest
    evaluation: Digest
    verification_methods: tuple[Digest, ...]
    product_revision: GitSha
    outputs: dict[Name, Unit]
    links: dict[Name, Link]
    vintages: dict[Label, Digest]
    limits: Limits


class Plan(Model):
    format: Literal["gefi.model.finance-workflow-plan.v1"] = "gefi.model.finance-workflow-plan.v1"
    request: Digest
    actor: Actor
    catalogue: Digest
    built_at: Timestamp
    expires_at: Timestamp
    integration: Integration
    nodes: tuple[Node, ...]
    reserved: Limits


class Task(Model):
    """One existing GF-M76 proposal and its exact invocation data. It grants no execution authority."""

    format: Literal["gefi.model.finance-workflow-task.v1"] = "gefi.model.finance-workflow-task.v1"
    plan: Digest
    step: Name
    scope: Digest
    subject: Subject
    capability: Digest
    proposal: Record
    inputs: dict[Name, Amount]
    upstream: dict[Name, tuple[Digest, ...]]
    vintages: dict[Label, Digest]


class ToolRead(Model):
    """Structured output recovered by the supervisor from its own receipt store."""

    format: Literal["gefi.model.finance-workflow-result.v1"] = "gefi.model.finance-workflow-result.v1"
    task: Digest
    issuer: Label
    completed_at: Timestamp
    integration: Integration
    tool_receipt: Digest
    usage: Limits
    values: Annotated[dict[Name, Amount], Field(max_length=16)]
    evidence: Annotated[tuple[Digest, ...], Field(max_length=32)]


class Check(Model):
    """Host-authenticated independent verification of the full result, with exact values when applicable."""

    format: Literal["gefi.model.finance-workflow-check.v1"] = "gefi.model.finance-workflow-check.v1"
    result: Digest
    verifier: Label
    checked_at: Timestamp
    integration: Integration
    method: Digest
    verdict: Literal["passed", "disagreed", "unavailable"]
    values: Annotated[dict[Name, Amount], Field(max_length=16)]


class Delivery(Model):
    result: ToolRead
    check: Check | None


class Accepted(Model):
    step: Name
    task: Digest
    operation: Name
    scope: Digest
    subject: Subject
    product_revision: GitSha
    specialist: Label
    specialist_version: str
    engine: Label
    engine_version: str
    evaluation: Digest
    assumptions: dict[Name, Amount]
    receipts: tuple[Digest, ...]
    tool_receipts: tuple[Digest, ...]
    checks: tuple[Digest, ...]
    evidence: tuple[Digest, ...]
    values: dict[Name, Amount]


class Progress(Model):
    format: Literal["gefi.model.finance-workflow-progress.v1"] = "gefi.model.finance-workflow-progress.v1"
    state: Literal["ready", "complete", "clarify", "abstained"]
    plan: Digest | None
    integration: Integration
    step: Name | None = None
    reason: str | None = None
    missing: tuple[str, ...] = ()
    clarification: str | None = None
    ready: tuple[Task, ...] = ()
    accepted: tuple[Accepted, ...] = ()
    spent: Limits | None = None
    executed: Literal[False] = False
    authoritative: Literal[False] = False
    limitations: tuple[str, ...] = (
        "Proposals require separate supervision.",
        "The summary covers only scoped, independently checked receipts.",
    )


class Preparation(Model):
    plan: Plan | None
    status: Progress | None


ReadSnapshot = Callable[[Actor], Snapshot | None]
ReadDelivery = Callable[[Actor, Digest], Delivery | None]
Clock = Callable[[], Timestamp]

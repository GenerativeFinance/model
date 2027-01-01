"""Authenticated, read-only presentation of existing model workflows."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, ValidationError, model_validator

from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    EvidenceClass,
    GitSha,
    Identifier,
    Integration,
    Model,
    Positive,
    ShortText,
    Timestamp,
    format_timestamp,
    inconsistent,
)
from gefi_model.controller.chart_workflow import ChartRequest, PlatformChartReply
from gefi_model.errors import GefiModelError
from gefi_model.ports import PlatformReadPorts
from gefi_model.science.capabilities import (
    CAPABILITIES,
    Capability,
    CapabilityMatrix,
    CapabilityRow,
    Measurements,
    SpecialistBinding,
)

Operation = Literal["chart", "research", "availability", "evaluation"]
ErrorCode = Literal[
    "scope_denied",
    "unsupported_request",
    "no_chart",
    "insufficient_evidence",
    "source_mismatch",
    "deadline_exceeded",
    "source_unavailable",
]
UNAVAILABLE = frozenset({"source_mismatch", "deadline_exceeded", "source_unavailable"})


class PlatformSubject(Model):
    model_id: Identifier
    model_version: Identifier
    product_revision: GitSha
    configuration: Digest

    @model_validator(mode="after")
    def _pinned(self) -> Self:
        if self.model_version.casefold() in {"main", "master", "head", "latest"}:
            raise inconsistent("model version must be pinned")
        return self


class ChartRead(Model):
    kind: Literal["chart"] = "chart"
    request: ChartRequest


class ResearchRead(Model):
    kind: Literal["research"] = "research"
    intent: Literal["explain", "forecast", "recommend", "trade"] = "explain"
    question: ShortText
    as_of: Timestamp


class AvailabilityRead(Model):
    kind: Literal["availability"] = "availability"


class EvaluationRead(Model):
    kind: Literal["evaluation"] = "evaluation"
    capability: Capability
    scope: Digest


class PlatformReadRequest(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.platform-read-request.v1"
    contract: Literal["gefi.model.platform-read-request.v1"] = "gefi.model.platform-read-request.v1"
    request_id: Identifier
    subject: PlatformSubject
    operation: Annotated[ChartRead | ResearchRead | AvailabilityRead | EvaluationRead, Field(discriminator="kind")]
    budget_ms: Annotated[int, Field(ge=1, le=10_000)] = 2_000

    @model_validator(mode="after")
    def _consistent_chart(self) -> Self:
        if isinstance(self.operation, ChartRead):
            chart = self.operation.request
            if (chart.request_id, chart.model_id, chart.model_version) != (
                self.request_id,
                self.subject.model_id,
                self.subject.model_version,
            ):
                raise inconsistent("chart and platform request identity must match")
        return self


class PlatformActor(Model):
    """The host derives this scope from the authenticated session and current project grants."""

    tenant: Identifier
    principal: Identifier
    project: Identifier
    purpose: Identifier


class PlatformGrant(Model):
    actor: PlatformActor
    request_digest: Digest
    revision: Digest
    expires_at: Timestamp
    integration: Integration


class ChartDisplay(Model):
    kind: Literal["chart"] = "chart"
    answer: PlatformChartReply


class ResearchCitation(Model):
    source: Identifier
    revision: Identifier
    content_digest: Digest
    line: Positive
    known_at: Timestamp
    summary: ShortText
    role: Literal["support", "counterevidence", "alternative", "background"]


class ResearchFinding(Model):
    statement: ShortText
    level: Literal["description", "association", "interpretation"]
    citations: Annotated[tuple[ResearchCitation, ...], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def _grounded(self) -> Self:
        if not any(item.role == "support" for item in self.citations):
            raise inconsistent("a research finding needs supporting evidence")
        return self


class ResearchDisplay(Model):
    kind: Literal["research"] = "research"
    as_of: Timestamp
    status: Literal["supported", "disputed", "abstained"]
    findings: Annotated[tuple[ResearchFinding, ...], Field(max_length=8)] = ()
    limitations: Annotated[tuple[Code, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        citations = tuple(citation for finding in self.findings for citation in finding.citations)
        if self.status == "abstained":
            if self.findings or not self.limitations:
                raise inconsistent("an abstention needs a limitation and withholds findings")
        elif not self.findings:
            raise inconsistent("a research explanation needs cited findings")
        if any(citation.known_at > self.as_of for citation in citations):
            raise inconsistent("research evidence is newer than the requested cutoff")
        if (self.status == "disputed") != any(citation.role == "counterevidence" for citation in citations):
            raise inconsistent("counterevidence must be shown as disputed")
        return self


class AvailabilityRow(Model):
    capability: Capability
    scope: Digest | None
    status: Literal["disabled", "owner_review_required"]
    blockers: tuple[Code, ...]
    valid_until: Timestamp | None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.status == "disabled":
            if not self.blockers or self.valid_until is not None:
                raise inconsistent("disabled capabilities need blockers and no expiry")
        elif self.blockers or self.valid_until is None or self.scope is None:
            raise inconsistent("owner review needs an exact scope and a current expiry")
        return self


class AvailabilityDisplay(Model):
    kind: Literal["availability"] = "availability"
    rows: Annotated[tuple[AvailabilityRow, ...], Field(min_length=1, max_length=72)]

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        keys = {(row.capability, row.scope) for row in self.rows}
        if len(keys) != len(self.rows) or {row.capability for row in self.rows} != set(CAPABILITIES):
            raise inconsistent("availability must represent all capabilities and use distinct scopes")
        return self


class EvaluationDisplay(Model):
    kind: Literal["evaluation"] = "evaluation"
    capability: Capability
    scope: Digest
    state: Literal["incomplete", "synthetic", "reviewed"]
    blockers: tuple[Code, ...]
    evidence_class: EvidenceClass | None = None
    measurements: Measurements | None = None
    receipt: Digest | None = None
    valid_until: Timestamp | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.state == "reviewed":
            if (
                self.blockers
                or self.receipt is None
                or self.valid_until is None
                or self.evidence_class
                not in (
                    EvidenceClass.REPRODUCED,
                    EvidenceClass.PRODUCTION_MEASURED,
                )
            ):
                raise inconsistent("reviewed evidence needs a current receipt")
        elif self.receipt is not None or self.valid_until is not None or not self.blockers:
            raise inconsistent("unreviewed evidence needs blockers and cannot expose a receipt or expiry")
        if self.state == "incomplete" and (self.evidence_class is not None or self.measurements is not None):
            raise inconsistent("incomplete evidence carries no measurements")
        if self.state == "synthetic" and (
            self.evidence_class not in (EvidenceClass.DEMO, EvidenceClass.SYNTHETIC_BENCHMARK)
            or self.measurements is None
        ):
            raise inconsistent("synthetic evidence must label its measurements")
        return self


class PlatformReadReply(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.platform-read-reply.v1"
    contract: Literal["gefi.model.platform-read-reply.v1"] = "gefi.model.platform-read-reply.v1"
    request_id: Identifier
    operation: Operation
    status: Literal["ok", "refused", "unavailable"]
    error: ErrorCode | None = None
    subject: PlatformSubject | None = None
    integration: Integration | None = None
    result: Annotated[
        ChartDisplay | ResearchDisplay | AvailabilityDisplay | EvaluationDisplay | None, Field(discriminator="kind")
    ] = None
    cache_control: Literal["private, no-store"] = "private, no-store"
    authorizes: Literal[False] = False

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.status == "ok":
            if self.error is not None or self.subject is None or self.integration is None or self.result is None:
                raise inconsistent("a successful read needs a scoped result")
            if self.result.kind != self.operation:
                raise inconsistent("reply operation must match its result")
            if isinstance(self.result, ChartDisplay):
                chart = self.result.answer.reply
                if (
                    chart.request_id != self.request_id
                    or chart.status == "refused"
                    or (
                        chart.status == "answered"
                        and (chart.model_id, chart.model_version, chart.product_sha, chart.integration)
                        != (
                            self.subject.model_id,
                            self.subject.model_version,
                            self.subject.product_revision,
                            self.integration,
                        )
                    )
                ):
                    raise inconsistent("chart payload must match the reply identity")
            if isinstance(self.result, EvaluationDisplay) and (
                (self.result.state == "synthetic" and self.integration is not Integration.MOCK)
                or (self.result.state == "reviewed" and self.integration is not Integration.INTEGRATED)
            ):
                raise inconsistent("evaluation status must match the integration")
            if (
                isinstance(self.result, AvailabilityDisplay)
                and self.integration is not Integration.INTEGRATED
                and any(row.status == "owner_review_required" for row in self.result.rows)
            ):
                raise inconsistent("mock availability cannot advance to owner review")
        elif self.error is None or any(item is not None for item in (self.subject, self.integration, self.result)):
            raise inconsistent("a failed read withholds the subject and payload")
        elif (self.status == "unavailable") != (self.error in UNAVAILABLE):
            raise inconsistent("error class must match reply status")
        return self


PlatformSource = PlatformChartReply | ResearchDisplay | CapabilityMatrix


class PlatformSourceRead(Model):
    """Trusted adapter result. The binding is checked before any field is displayed."""

    grant: PlatformGrant
    payload: PlatformSource


def _error(request: PlatformReadRequest, code: ErrorCode) -> PlatformReadReply:
    return PlatformReadReply(
        request_id=request.request_id,
        operation=request.operation.kind,
        status="unavailable" if code in UNAVAILABLE else "refused",
        error=code,
    )


def _matrix_scope(actor: PlatformActor, subject: PlatformSubject) -> SpecialistBinding:
    return SpecialistBinding(
        tenant=actor.tenant,
        project=actor.project,
        purpose=actor.purpose,
        model_id=subject.model_id,
        version=subject.model_version,
        configuration=subject.configuration,
        product_revision=subject.product_revision,
    )


def _availability(row: CapabilityRow, now: Timestamp, live: bool) -> AvailabilityRow:
    if live and row.status == "ready_for_owner" and row.valid_until is not None and now < row.valid_until:
        return AvailabilityRow(
            capability=row.capability,
            scope=row.scope,
            status="owner_review_required",
            blockers=(),
            valid_until=row.valid_until,
        )
    return AvailabilityRow(
        capability=row.capability,
        scope=row.scope,
        status="disabled",
        blockers=row.blockers or ("evidence_out_of_date",),
        valid_until=None,
    )


def _evaluation(
    operation: EvaluationRead, matrix: CapabilityMatrix, now: Timestamp, mode: Integration
) -> EvaluationDisplay:
    picked = [row for row in matrix.rows if (row.capability, row.scope) == (operation.capability, operation.scope)]
    if len(picked) != 1:
        return EvaluationDisplay(
            capability=operation.capability,
            scope=operation.scope,
            state="incomplete",
            blockers=("assessment_missing_or_ambiguous",),
        )
    row = picked[0]
    status = _availability(row, now, mode is Integration.INTEGRATED)
    if status.status == "owner_review_required" and row.evidence_class in {
        EvidenceClass.PRODUCTION_MEASURED,
        EvidenceClass.REPRODUCED,
    }:
        return EvaluationDisplay(
            capability=operation.capability,
            scope=operation.scope,
            state="reviewed",
            blockers=(),
            evidence_class=row.evidence_class,
            measurements=row.measurements,
            receipt=row.receipt,
            valid_until=row.valid_until,
        )
    if (
        mode is Integration.MOCK
        and row.measurements is not None
        and any(row.measurements.to_wire().values())
        and row.evidence_class
        in (
            None,
            EvidenceClass.DEMO,
            EvidenceClass.SYNTHETIC_BENCHMARK,
        )
    ):
        return EvaluationDisplay(
            capability=operation.capability,
            scope=operation.scope,
            state="synthetic",
            blockers=("synthetic_only",),
            evidence_class=row.evidence_class or EvidenceClass.DEMO,
            measurements=row.measurements,
        )
    return EvaluationDisplay(
        capability=operation.capability,
        scope=operation.scope,
        state="incomplete",
        blockers=status.blockers or ("evidence_not_reviewed",),
    )


def _display(
    request: PlatformReadRequest, grant: PlatformGrant, raw: PlatformSource, now: Timestamp
) -> ChartDisplay | ResearchDisplay | AvailabilityDisplay | EvaluationDisplay | ErrorCode:
    operation = request.operation
    if isinstance(operation, ChartRead) and isinstance(raw, PlatformChartReply):
        reply, expected = raw.reply, operation.request
        if reply.request_id != request.request_id:
            return "source_mismatch"
        if reply.status == "refused":
            match reply.reason:
                case "scope_denied" | "no_chart" | "deadline_exceeded":
                    return reply.reason
                case "unsupported_task" | "unreviewed_forecast":
                    return "unsupported_request"
                case "not_enough_evidence":
                    return "insufficient_evidence"
                case "unverified_data":
                    return "source_mismatch"
                case _:
                    return "source_unavailable"
        if reply.status == "answered" and (
            reply.model_id,
            reply.model_version,
            reply.product_sha,
            reply.integration,
            reply.source,
            reply.view,
        ) != (
            request.subject.model_id,
            request.subject.model_version,
            request.subject.product_revision,
            grant.integration,
            expected.origin,
            expected.view,
        ):
            return "source_mismatch"
        return ChartDisplay(answer=raw)
    if isinstance(operation, ResearchRead) and isinstance(raw, ResearchDisplay):
        return raw if raw.as_of == operation.as_of else "source_mismatch"
    if isinstance(operation, AvailabilityRead | EvaluationRead) and isinstance(raw, CapabilityMatrix):
        if (
            raw.specialist != _matrix_scope(grant.actor, request.subject)
            or raw.asked_at > now
            or len(raw.rows) > 72
            or (grant.integration is Integration.INTEGRATED and raw.authority_revision != grant.revision)
            or (grant.integration is Integration.MOCK and raw.integration is not Integration.MOCK)
        ):
            return "source_mismatch"
        if isinstance(operation, AvailabilityRead):
            return AvailabilityDisplay(
                rows=tuple(_availability(row, now, grant.integration is Integration.INTEGRATED) for row in raw.rows)
            )
        return _evaluation(operation, raw, now, grant.integration)
    return "source_mismatch"


def platform_read(
    request: PlatformReadRequest,
    actor: PlatformActor | None,
    ports: PlatformReadPorts | None = None,
    *,
    now: Callable[[], Timestamp] = lambda: format_timestamp(datetime.now(UTC)),
    timer: Callable[[], float] = time.monotonic,
) -> PlatformReadReply:
    """The host supplies identity and the authority adapter. This function has no cache or network client."""
    if actor is None or ports is None:
        return _error(request, "scope_denied")
    deadline = timer() + request.budget_ms / 1_000

    def current_grant() -> PlatformGrant | None:
        grant = ports.authorize(actor, request, deadline=deadline)
        if timer() >= deadline:
            raise TimeoutError
        if (
            grant is None
            or grant.actor != actor
            or grant.request_digest != request.digest()
            or now() >= grant.expires_at
        ):
            return None
        return grant

    try:
        grant = current_grant()
        if grant is None:
            return _error(request, "scope_denied")
        operation = request.operation
        if isinstance(operation, ResearchRead) and (operation.intent != "explain" or operation.as_of > now()):
            return _error(request, "unsupported_request")
        source = ports.read(grant, request, deadline=deadline)
        if timer() >= deadline:
            return _error(request, "deadline_exceeded")
        if source is None:
            return _error(request, "source_unavailable")
        if source.grant != grant:
            return _error(request, "source_mismatch")
        # A refreshed grant must bind the same provenance and current consent immediately before release.
        if current_grant() != grant:
            return _error(request, "scope_denied")
        result = _display(request, grant, source.payload, now())
        if timer() >= deadline:
            return _error(request, "deadline_exceeded")
        if isinstance(result, str):
            return _error(request, result)
        return PlatformReadReply(
            request_id=request.request_id,
            operation=operation.kind,
            status="ok",
            subject=request.subject,
            integration=grant.integration,
            result=result,
        )
    except TimeoutError:
        return _error(request, "deadline_exceeded")
    except ValidationError:
        return _error(request, "source_mismatch")
    except (GefiModelError, OSError):
        return _error(request, "source_unavailable")

"""Read-only orchestration for a pinned, independently verified chart selection."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts.chart import (
    CellLocator,
    ChartAxis,
    ChartCell,
    ChartOrigin,
    ChartQuantity,
    ChartQuestion,
    MaturityAxis,
    PinnedRecord,
    RowRange,
    SelectedSeries,
)
from gefi_model.contracts.chart_explanation import (
    AlternativeInterpretation,
    Answered,
    ChartExplanation,
    Claim,
    Clarification,
    DeterministicCalculation,
    ObservedFact,
    ProbabilisticEstimate,
    Refusal,
    ScenarioOutcome,
)
from gefi_model.contracts.common import (
    Contract,
    Digest,
    GitSha,
    Identifier,
    Integration,
    Model,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.controller.chart import VerifiedChart, verify_chart, verify_specialist_origin
from gefi_model.errors import ContractError
from gefi_model.ports import ChartActor, ChartGrant, ChartInput, ChartPorts, NoChart


class ChartRequest(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.chart-explain-request.v1"
    contract: Literal["gefi.model.chart-explain-request.v1"] = "gefi.model.chart-explain-request.v1"
    request_id: Identifier
    model_id: Identifier
    model_version: Identifier
    origin: ChartOrigin
    view: PinnedRecord
    series: SelectedSeries
    rows: RowRange
    question: Annotated[str, Field(min_length=1, max_length=2_000)]
    budget_ms: Annotated[int, Field(ge=1, le=10_000)] = 2_000

    @model_validator(mode="after")
    def _series_unique(self) -> Self:
        require_unique(self.series, "selected series")
        return self


class Highlight(Model):
    ref: Digest
    cell: ChartCell
    axis_label: str


class ChartCitation(Highlight):
    evidence_id: Identifier
    source: PinnedRecord
    known_at: Timestamp
    quantity: ChartQuantity


class ChartReply(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.chart-explain-reply.v1"
    contract: Literal["gefi.model.chart-explain-reply.v1"] = "gefi.model.chart-explain-reply.v1"
    request_id: Identifier
    status: Literal["answered", "refused", "clarify"]
    reason: Identifier | None = None
    integration: Integration | None = None
    model_id: Identifier | None = None
    model_version: Identifier | None = None
    product_sha: GitSha | None = None
    question_digest: Digest | None = None
    evidence_digest: Digest | None = None
    proposal_digest: Digest | None = None
    source: ChartOrigin | None = None
    view: PinnedRecord | None = None
    axis: ChartAxis | None = None
    summary: str
    claims: tuple[Claim, ...] = ()
    alternatives: tuple[AlternativeInterpretation, ...] = ()
    evidence: tuple[ChartCitation, ...] = ()
    missing: tuple[Highlight, ...] = ()
    limitations: tuple[str, ...] = ()
    follow_ups: tuple[str, ...] = ()
    qualifies: Literal["nothing"] = "nothing"

    @model_validator(mode="after")
    def _consistent_reply(self) -> Self:
        subject = (
            self.source,
            self.view,
            self.axis,
            self.product_sha,
            self.question_digest,
            self.evidence_digest,
            self.proposal_digest,
        )
        if self.status == "answered":
            if (
                self.reason is not None
                or not self.claims
                or not self.evidence
                or any(item is None for item in (*subject, self.integration, self.model_id, self.model_version))
            ):
                raise inconsistent("answered replies must carry claims, evidence and pinned identities")
        elif (
            self.reason is None
            or self.claims
            or self.alternatives
            or self.evidence
            or self.missing
            or self.limitations
            or any(item is not None for item in subject)
        ):
            raise inconsistent("a refusal or clarification may not disclose chart data")
        return self


class ChartLocation(Model):
    ref: Digest
    evidence_id: Identifier
    locator: CellLocator


class PlatformChartReply(Contract):
    """A chart reply with exact locations for an authenticated platform consumer."""

    CONTRACT: ClassVar[str] = "gefi.model.chart-platform-reply.v1"
    contract: Literal["gefi.model.chart-platform-reply.v1"] = "gefi.model.chart-platform-reply.v1"
    reply: ChartReply
    locations: tuple[ChartLocation, ...] = ()

    @model_validator(mode="after")
    def _locations_bound(self) -> Self:
        keys = tuple((item.ref, item.evidence_id) for item in self.locations)
        if keys != tuple((item.ref, item.evidence_id) for item in self.reply.evidence) or len(keys) != len(set(keys)):
            raise inconsistent("platform locations must match each authorized citation in order")
        return self


_MESSAGES = {
    "scope_denied": "Chart access could not be verified.",
    "no_chart": "This model has no chart for this reference.",
    "unverified_data": "The chart, source or verified result did not match the requested revisions.",
    "unsupported_task": "This chart workflow cannot answer that question.",
    "not_enough_evidence": "The selected chart has insufficient verified evidence.",
    "unreviewed_forecast": "Predictive chart answers are unavailable.",
    "ambiguous_series": "Which visible series should the explanation use?",
    "ambiguous_range": "Which rows should the explanation use?",
    "ambiguous_question": "Which recorded quantity or comparison should the explanation explain?",
    "missing_units": "Confirm the units of the selected series.",
    "request_conflict": "This request ID is already bound to different inputs.",
    "busy": "The chart workflow is at capacity. Retry the same request.",
    "in_progress": "This request is already in progress. Retry with the same request ID.",
    "deadline_exceeded": "The chart request exceeded its deadline. Retry the same request.",
}


def refusal(request: ChartRequest, reason: str) -> ChartReply:
    return ChartReply(request_id=request.request_id, status="refused", reason=reason, summary=_MESSAGES[reason])


@dataclass(frozen=True)
class _Cached:
    signature: str
    grant: ChartGrant
    reply: PlatformChartReply


class ChartWorkflow:
    """Bounded process-local replay and atomic publication of completed, reauthorized replies."""

    def __init__(self, ports: ChartPorts, *, now: Callable[[], str], timer: Callable[[], float] = monotonic) -> None:
        self._ports = ports
        self._now = now
        self._timer = timer
        self._lock = Lock()
        self._active: dict[tuple[ChartActor, str], str] = {}
        self._recent: OrderedDict[tuple[ChartActor, str], _Cached] = OrderedDict()

    def run(self, actor: ChartActor, request: ChartRequest) -> ChartReply:
        return self.run_platform(actor, request).reply

    def run_platform(self, actor: ChartActor, request: ChartRequest) -> PlatformChartReply:
        key = (actor, request.request_id)
        signature = request.digest()
        deadline = self._timer() + request.budget_ms / 1_000
        with self._lock:
            active = self._active.get(key)
            cached = self._recent.get(key)
            if active is not None:
                return PlatformChartReply(
                    reply=refusal(request, "in_progress" if active == signature else "request_conflict")
                )
            if cached is not None and cached.signature != signature:
                return PlatformChartReply(reply=refusal(request, "request_conflict"))
            if len(self._active) >= 64:
                return PlatformChartReply(reply=refusal(request, "busy"))
            self._active[key] = signature
        try:
            self._check_budget(deadline)
            grant = self._authorize(actor, request, deadline)
            if not isinstance(grant, ChartGrant):
                with self._lock:
                    self._recent.pop(key, None)
                if isinstance(grant, NoChart):
                    empty_reply = refusal(request, "no_chart").model_copy(
                        update={
                            "model_id": grant.scope.model.id,
                            "model_version": grant.scope.model.version,
                            "integration": grant.scope.integration,
                        }
                    )
                    return PlatformChartReply(reply=empty_reply)
                return PlatformChartReply(reply=refusal(request, "scope_denied"))
            if cached is not None and cached.grant == grant:
                return cached.reply

            reply = self._explain(actor, request, grant, deadline)
            current = self._authorize(actor, request, deadline)
            if not isinstance(current, ChartGrant) or current != grant:
                with self._lock:
                    self._recent.pop(key, None)
                return PlatformChartReply(reply=refusal(request, "scope_denied"))
            with self._lock:
                self._recent[key] = _Cached(signature, grant, reply)
                self._recent.move_to_end(key)
                if len(self._recent) > 64:
                    self._recent.popitem(last=False)
            return reply
        except TimeoutError:
            return PlatformChartReply(reply=refusal(request, "deadline_exceeded"))
        except ContractError:
            return PlatformChartReply(reply=refusal(request, "unverified_data"))
        finally:
            with self._lock:
                del self._active[key]

    def _authorize(self, actor: ChartActor, request: ChartRequest, deadline: float) -> ChartGrant | NoChart | None:
        self._check_budget(deadline)
        grant = self._ports.authorize(actor, request, deadline=deadline)
        self._check_budget(deadline)
        if grant is not None:
            scope = grant.scope
            if (scope.tenant, scope.principal, scope.purpose) != (actor.tenant, actor.principal, actor.purpose):
                return None
            if not scope.as_of <= self._now() < grant.expires_at:
                return None
            if (
                (scope.model.id, scope.model.version) != (request.model_id, request.model_version)
                or grant.view != request.view
                or grant.origin != request.origin
            ):
                raise ContractError("chart_identity_mismatch", "authority resolved a different chart or run")
        return grant

    def _check_budget(self, deadline: float) -> None:
        if self._timer() >= deadline:
            raise TimeoutError

    def _explain(
        self, actor: ChartActor, request: ChartRequest, grant: ChartGrant, deadline: float
    ) -> PlatformChartReply:
        source = self._ports.read(grant, deadline=deadline)
        self._check_budget(deadline)
        view, evidence = source.view, source.evidence
        if view.origin != grant.origin:
            raise ContractError("chart_identity_mismatch", "view resolved a different chart origin")
        if grant.origin.kind == "specialist_run":
            if source.saved_run is None:
                raise ContractError("chart_run_mismatch", "saved run proof is missing")
            verify_specialist_origin(view, *source.saved_run)

        question = ChartQuestion(
            scope=grant.scope,
            view=request.view,
            rows=request.rows,
            series=request.series,
            intent="other",
            question=request.question,
        )
        verified = VerifiedChart(grant.scope, grant.view.digest, grant.evidence_digest)
        baseline = ChartExplanation(
            question_digest=question.digest(),
            scope=grant.scope,
            outcome=Refusal(status="refused", reason="unsupported_task"),
        )
        verify_chart(question, view, evidence, baseline, verified=verified, now=self._now())
        series = {s.id: s for s in view.series if s.visible}
        if not request.series or any(key not in series for key in request.series):
            return PlatformChartReply(reply=_clarify(request, "ambiguous_series"))
        if not view.row_range.start <= request.rows.start < request.rows.stop <= view.row_range.stop:
            return PlatformChartReply(reply=_clarify(request, "ambiguous_range"))
        if any(series[key].unit is None for key in request.series):
            return PlatformChartReply(reply=_clarify(request, "missing_units"))
        route = self._ports.route(question, source, deadline=deadline)
        self._check_budget(deadline)
        if isinstance(route, Refusal):
            return PlatformChartReply(reply=refusal(request, route.reason))
        if isinstance(route, Clarification):
            return PlatformChartReply(reply=_clarify(request, route.reason))
        if route.question_digest != question.digest() or not 1 <= len(route.proposal) <= 65_536:
            raise ContractError("chart_route_mismatch", "route does not bind this question or exceeds its bound")
        if route.intent == "forecast":
            return PlatformChartReply(reply=refusal(request, "unreviewed_forecast"))
        if route.intent == "other":
            return PlatformChartReply(reply=refusal(request, "unsupported_task"))
        question = question.model_copy(update={"intent": route.intent})

        if self._authorize(actor, request, deadline) != grant:
            return PlatformChartReply(reply=refusal(request, "scope_denied"))
        self._check_budget(deadline)
        proof = self._ports.verify(question, source, route, deadline=deadline)
        self._check_budget(deadline)
        verified = VerifiedChart(grant.scope, grant.view.digest, grant.evidence_digest, proof.calculations)
        verify_chart(question, view, evidence, proof.explanation, verified=verified, now=self._now())
        outcome = proof.explanation.outcome
        if isinstance(outcome, Refusal):
            return PlatformChartReply(reply=refusal(request, outcome.reason))
        if isinstance(outcome, Clarification):
            return PlatformChartReply(reply=_clarify(request, outcome.reason))
        reply = _reply(request, question, source, outcome, sha256_hex(route.proposal))
        locators = {(record.id, cell.key()): cell.locator for record in evidence.records for cell in record.cells}
        return PlatformChartReply(
            reply=reply,
            locations=tuple(
                ChartLocation(
                    ref=citation.ref,
                    evidence_id=citation.evidence_id,
                    locator=locators[(citation.evidence_id, citation.cell.key())],
                )
                for citation in reply.evidence
            ),
        )


def _clarify(request: ChartRequest, reason: str) -> ChartReply:
    prompt = _MESSAGES[reason]
    return ChartReply(
        request_id=request.request_id, status="clarify", reason=reason, summary=prompt, follow_ups=(prompt,)
    )


def _reply(
    request: ChartRequest, question: ChartQuestion, source: ChartInput, outcome: Answered, proposal_digest: str
) -> ChartReply:
    view, evidence = source.view, source.evidence
    positions = {item.id: i for i, item in enumerate(view.series)}
    records = {record.id: record for record in evidence.records}
    cells: dict[tuple[str, tuple[int, str]], ChartCitation] = {}

    def highlight(cell: ChartCell) -> Highlight:
        row = view.rows[cell.row - view.row_range.start]
        return Highlight(
            ref=digest({"view": request.view.digest, "cell": cell.to_wire()}), cell=cell, axis_label=row.axis
        )

    for claim in outcome.claims:
        for cited in claim.support:
            record = records[cited.evidence_id]
            cell = cited.cell
            point = highlight(cell)
            value = view.rows[cell.row - view.row_range.start].values[positions[cell.series]]
            unit = view.series[positions[cell.series]].unit
            if value is None or unit is None:
                raise ContractError("chart_missing_observation", "citation has no verified quantity")
            cells[(record.id, cell.key())] = ChartCitation(
                ref=point.ref,
                cell=cell,
                axis_label=point.axis_label,
                evidence_id=record.id,
                source=record.source,
                known_at=record.known_at,
                quantity=ChartQuantity(value=value, unit=unit),
            )

    missing = tuple(
        highlight(ChartCell(row=index, series=key))
        for index in range(request.rows.start, request.rows.stop)
        for key in request.series
        if view.rows[index - view.row_range.start].values[positions[key]] is None
    )
    limits = list(dict.fromkeys(limit for claim in outcome.claims for limit in claim.limitations))
    if missing:
        limits.append("The selection contains missing chart values.")
    if view.scope.integration is Integration.MOCK:
        limits.append("This rehearsal uses synthetic data.")
    summaries = tuple(
        _summary(claim, cells, view.axis)
        for claim in outcome.claims
        if not isinstance(claim, AlternativeInterpretation)
    )
    return ChartReply(
        request_id=request.request_id,
        status="answered",
        summary=" ".join(summaries),
        integration=view.scope.integration,
        model_id=view.scope.model.id,
        model_version=view.scope.model.version,
        product_sha=view.scope.product_sha,
        question_digest=question.digest(),
        evidence_digest=evidence.digest(),
        proposal_digest=proposal_digest,
        source=view.origin,
        view=request.view,
        axis=view.axis,
        claims=tuple(claim for claim in outcome.claims if not isinstance(claim, AlternativeInterpretation)),
        alternatives=tuple(claim for claim in outcome.claims if isinstance(claim, AlternativeInterpretation)),
        evidence=tuple(cells.values()),
        missing=missing,
        limitations=tuple(limits),
        follow_ups=("Which recorded series or rows would you like to compare next?",),
    )


def _summary(claim: Claim, citations: dict[tuple[str, tuple[int, str]], ChartCitation], axis: ChartAxis) -> str:
    if isinstance(claim, (ObservedFact, DeterministicCalculation, ScenarioOutcome)):
        quantity = claim.quantity
        unit = (
            f"{quantity.unit.currency} minor units" if quantity.unit.currency else quantity.unit.code.replace("_", " ")
        )
        if isinstance(claim, DeterministicCalculation):
            return f"The verified {claim.operation} is {quantity.value} {unit}."
        ref = claim.support[0]
        axis_label = citations[(ref.evidence_id, ref.cell.key())].axis_label
        if isinstance(axis, MaturityAxis):
            axis_label = f"{axis_label} {axis.unit}"
        if isinstance(claim, ScenarioOutcome):
            return f"Under scenario {claim.scenario}, {ref.cell.series} is {quantity.value} {unit} at {axis_label}."
        return f"The chart records {ref.cell.series} at {axis_label} as {quantity.value} {unit}."
    if isinstance(claim, ProbabilisticEstimate):
        raise ContractError("chart_forecast_unreviewed", "predictive chart answers are unavailable")
    return claim.statement

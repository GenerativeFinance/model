"""Packaged synthetic adapters for the platform read command."""

from __future__ import annotations

from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.contracts.receipts import Metric
from gefi_model.controller.chart_rehearsal import ACTOR as CHART_ACTOR
from gefi_model.controller.chart_rehearsal import NOW, SAVED, FixturePorts
from gefi_model.controller.chart_workflow import ChartWorkflow
from gefi_model.controller.platform_read import (
    AvailabilityRead,
    ChartRead,
    EvaluationRead,
    PlatformActor,
    PlatformGrant,
    PlatformReadRequest,
    PlatformSourceRead,
    PlatformSubject,
    ResearchCitation,
    ResearchDisplay,
    ResearchFinding,
    ResearchRead,
    _matrix_scope,
)
from gefi_model.errors import ContractError
from gefi_model.science.capabilities import (
    Assessment,
    CapabilityRequest,
    CapabilityScope,
    DataBinding,
    Measurements,
    Target,
    capability_matrix,
)

ACTOR = PlatformActor(
    tenant=CHART_ACTOR.tenant, principal=CHART_ACTOR.principal, project="fixture-project", purpose=CHART_ACTOR.purpose
)
REVISION = digest("platform-fixture-revision")
QUESTION = "What does this recorded cash scenario say about future cash?"
STATEMENT = "The synthetic scenario applies fixed assumptions about future receipts and payments."
COUNTERPOINT = "An independent cash forecast would require a calibrated estimate of uncertain future receipts."


class PlatformFixture:
    def __init__(self, *, saved: bool = False) -> None:
        self.chart = FixturePorts(SAVED if saved else "GF-M38")
        if self.chart.source is None:
            raise ContractError("fixture_missing", "the synthetic chart has no source")
        self.subject = PlatformSubject(
            model_id=self.chart.example.model_id,
            model_version=self.chart.example.model_version,
            product_revision=self.chart.source.view.scope.product_sha,
            configuration=digest("platform-fixture-configuration"),
        )
        self.scope = CapabilityScope(
            specialist=_matrix_scope(ACTOR, self.subject),
            capability="structured_chart_reading",
            market=None,
            horizon=None,
            question_type="recorded_comparison",
            data=(DataBinding(snapshot=self.chart.example.view.digest, rights=REVISION),),
            features=digest("platform-fixture-features"),
            benchmark=digest("platform-fixture-control"),
        )

    def example(self, kind: str) -> PlatformReadRequest:
        operations: dict[str, ChartRead | ResearchRead | AvailabilityRead | EvaluationRead] = {
            "chart": ChartRead(request=self.chart.example),
            "research": ResearchRead(question=QUESTION, as_of=NOW),
            "availability": AvailabilityRead(),
            "evaluation": EvaluationRead(capability=self.scope.capability, scope=self.scope.identity),
        }
        operation = operations[kind]
        request_id = self.chart.example.request_id if kind == "chart" else f"fixture-{kind}"
        return PlatformReadRequest(request_id=request_id, subject=self.subject, operation=operation)

    def authorize(self, actor: PlatformActor, request: PlatformReadRequest, *, deadline: float) -> PlatformGrant | None:
        if actor != ACTOR or request.subject != self.subject:
            return None
        return PlatformGrant(
            actor=actor,
            request_digest=request.digest(),
            revision=REVISION,
            expires_at="2026-03-03T00:00:00Z",
            integration=Integration.MOCK,
        )

    def read(self, grant: PlatformGrant, request: PlatformReadRequest, *, deadline: float) -> PlatformSourceRead | None:
        operation = request.operation
        if isinstance(operation, ChartRead):
            payload = ChartWorkflow(self.chart, now=lambda: NOW).run_platform(CHART_ACTOR, operation.request)
            return PlatformSourceRead(grant=grant, payload=payload)
        if isinstance(operation, ResearchRead):
            return PlatformSourceRead(grant=grant, payload=self._research(operation))
        if isinstance(operation, AvailabilityRead):
            matrix = capability_matrix(CapabilityRequest(specialist=self.scope.specialist, targets=()), NOW)
            return PlatformSourceRead(grant=grant, payload=matrix)
        # One measured synthetic case: the bundled chart proof must survive the existing verifier.
        sample = ChartWorkflow(self.chart, now=lambda: NOW).run_platform(CHART_ACTOR, self.chart.example)
        matrix = capability_matrix(
            CapabilityRequest(
                specialist=self.scope.specialist,
                targets=(Target(scope=self.scope),),
                assessments=(
                    Assessment(
                        scope=self.scope,
                        finished_at=NOW,
                        measurements=Measurements(
                            safe_coverage=Metric(
                                name="fixture-case", numerator=int(sample.reply.status == "answered"), denominator=1
                            )
                        ),
                    ),
                ),
            ),
            NOW,
        )
        return PlatformSourceRead(grant=grant, payload=matrix)

    def _research(self, operation: ResearchRead) -> ResearchDisplay:
        if (operation.question, operation.as_of) != (QUESTION, NOW):
            return ResearchDisplay(as_of=operation.as_of, status="abstained", limitations=("no_fixture_evidence",))
        source = digest([STATEMENT, COUNTERPOINT])
        return ResearchDisplay(
            as_of=NOW,
            status="disputed",
            limitations=("scenario_cannot_establish_forecast",),
            findings=(
                ResearchFinding(
                    statement=STATEMENT,
                    level="interpretation",
                    citations=(
                        ResearchCitation(
                            source="fixture-cash-method",
                            revision="fixture-1",
                            content_digest=source,
                            line=1,
                            known_at=NOW,
                            summary=STATEMENT,
                            role="support",
                        ),
                        ResearchCitation(
                            source="fixture-cash-method",
                            revision="fixture-1",
                            content_digest=source,
                            line=2,
                            known_at=NOW,
                            summary=COUNTERPOINT,
                            role="counterevidence",
                        ),
                    ),
                ),
            ),
        )

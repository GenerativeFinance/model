"""Packaged synthetic exercises for the installed read-only chart workflow."""

from __future__ import annotations

import argparse
from importlib import resources
from typing import Any, cast

from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry, DataClass, Integration
from gefi_model.contracts.chart import (
    ChartEvidence,
    ChartModel,
    ChartOrigin,
    ChartQuestion,
    ChartScope,
    ChartView,
    PinnedRecord,
    RowRange,
)
from gefi_model.contracts.chart_explanation import ChartExplanation, Refusal
from gefi_model.controller.chart_workflow import (
    ChartReply,
    ChartRequest,
    ChartWorkflow,
    PlatformChartReply,
    refusal,
)
from gefi_model.controller.specialist_run import SpecialistRun, SpecialistTask
from gefi_model.errors import ContractError
from gefi_model.ports import ChartActor, ChartGrant, ChartInput, ChartPlan, ChartProof, NoChart

MODELS = ("GF-M01", "GF-M04", "GF-M38", "GF-M55", "GF-M76")
ACTOR = ChartActor("fixture-tenant", "fixture-reader", "chart_rehearsal")
NOW = "2026-03-02T00:00:00Z"
SAVED = "GF-M38-saved"


class FixturePorts:
    """Replay only the exact bundled subjects. These pins never attest a real run or chart."""

    def __init__(self, model: str) -> None:
        self.source: ChartInput | None = None
        self.question: ChartQuestion | None = None
        self.proof: ChartProof | None = None
        self.reads = 0
        self.routes = 0
        self.verifications = 0
        self.authorizations = 0
        if model == "GF-M76":
            identifier = "gf-m76-no-chart"
            missing = digest({"synthetic": identifier})
            self.example = ChartRequest(
                request_id="fixture-gf-m76",
                model_id=model,
                model_version="fixture-1",
                origin=ChartOrigin(kind="recorded_view", id=identifier, digest=missing),
                view=PinnedRecord(id=identifier, digest=missing),
                series=(),
                rows=RowRange(start=0, stop=1),
                question="What chart is available for this model?",
            )
            return
        if model not in (*MODELS, SAVED):
            raise ContractError("chart_fixture_unknown", "this model has no packaged fixture")
        held = _asset("GF-M38" if model == SAVED else model)
        view = ChartView.model_validate(held["view"], strict=False)
        evidence = ChartEvidence.model_validate(held["evidence"], strict=False)
        question = ChartQuestion.model_validate(held["question"], strict=False)
        explanation = ChartExplanation.model_validate(held["explanation"], strict=False)
        saved_run = None
        if model == SAVED:
            saved = _asset(SAVED)
            task = SpecialistTask.model_validate(saved["task"], strict=False)
            run = SpecialistRun.model_validate(saved["run"], strict=False)
            saved_run = (task, run)
            origin = ChartOrigin(kind="specialist_run", id=run.run_key, digest=run.digest())
            view = view.model_copy(update={"origin": origin})
            evidence = evidence.model_copy(update={"view_digest": view.digest()})
            question = question.model_copy(update={"view": PinnedRecord(id=view.view_id, digest=view.digest())})
            explanation = explanation.model_copy(update={"question_digest": question.digest()})
        self.question = question
        self.source = ChartInput(view, evidence, saved_run)
        self.proof = ChartProof(explanation, frozenset(held["calculation_subjects"]))
        self.example = ChartRequest(
            request_id=f"fixture-{model.lower()}",
            model_id=view.scope.model.id,
            model_version=question.scope.model.version,
            origin=view.origin,
            view=question.view,
            series=question.series,
            rows=question.rows,
            question=question.question,
        )

    def authorize(self, actor: ChartActor, request: ChartRequest, *, deadline: float) -> ChartGrant | NoChart | None:
        self.authorizations += 1
        if actor != ACTOR or (request.model_id, request.model_version, request.origin, request.view) != (
            self.example.model_id,
            self.example.model_version,
            self.example.origin,
            self.example.view,
        ):
            return None
        if self.source is None:
            scope = ChartScope(
                tenant=actor.tenant,
                principal=actor.principal,
                purpose=actor.purpose,
                model=ChartModel(
                    id=request.model_id, version=request.model_version, register_digest=request.view.digest
                ),
                product_sha="cc38353703a7134e98afc50ff41cb3a9e31203db",
                dataset=request.view,
                authority_revision=request.view.digest,
                as_of=NOW,
                data_class=DataClass.SYNTHETIC,
                integration=Integration.MOCK,
            )
            return NoChart(scope, request.origin, request.view, "2026-03-03T00:00:00Z")
        return ChartGrant(
            self.source.view.scope,
            self.example.origin,
            self.example.view,
            "2026-03-03T00:00:00Z",
            self.source.evidence.digest(),
        )

    def read(self, grant: ChartGrant, *, deadline: float) -> ChartInput:
        self.reads += 1
        if self.source is None:
            raise ContractError("chart_fixture_unknown", "there is no chart in this fixture")
        return self.source

    def route(self, question: ChartQuestion, source: ChartInput, *, deadline: float) -> ChartPlan | Refusal:
        self.routes += 1
        if self.question is not None and question == self.question.model_copy(update={"intent": "other"}):
            return ChartPlan(
                question.digest(), self.question.intent, canonical_bytes({"fixture": self.question.digest()})
            )
        return Refusal(status="refused", reason="unsupported_task")

    def verify(self, question: ChartQuestion, source: ChartInput, plan: ChartPlan, *, deadline: float) -> ChartProof:
        self.verifications += 1
        if self.proof is None or question != self.question:
            raise ContractError("chart_fixture_mismatch", "the fixture has no proof for this question")
        return self.proof


def _asset(name: str) -> dict[str, Any]:
    path = resources.files("gefi_model.controller").joinpath("fixtures", f"chart-{name.lower()}.json")
    try:
        held = strict_loads(path.read_bytes())
    except OSError:
        raise ContractError("package_asset_missing", "the chart fixture could not be opened") from None
    if not isinstance(held, dict):
        raise ContractError("chart_fixture_mismatch", "the chart fixture must be an object")
    return held


def arguments(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--example", choices=(*MODELS, SAVED), help="print a packaged synthetic request")
    mode.add_argument("--request", help="read a chart request from a JSON file or stdin (-)")
    parser.add_argument("--mock", action="store_true", help="rehearse a packaged synthetic request")
    parser.add_argument(
        "--platform", action="store_true", help="include authorized source locations in the v1 platform envelope"
    )


def run(args: argparse.Namespace, settings: Settings) -> int:
    if args.example:
        emit(FixturePorts(args.example).example.to_wire())
        return 0
    request = cast(ChartRequest, ContractRegistry((ChartRequest,)).parse(read_document(args.request)))
    envelope: PlatformChartReply
    if args.mock and request.model_id in MODELS:
        model = SAVED if request.model_id == "GF-M38" and request.origin.kind == "specialist_run" else request.model_id
        envelope = ChartWorkflow(FixturePorts(model), now=lambda: NOW).run_platform(ACTOR, request)
    else:
        envelope = PlatformChartReply(reply=refusal(request, "scope_denied"))
    reply: ChartReply = envelope.reply
    emit(envelope.to_wire() if args.platform else reply.to_wire())
    return 0 if reply.status in {"answered", "clarify"} or reply.reason == "no_chart" else 2

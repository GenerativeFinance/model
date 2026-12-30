"""Inference-owned chart routing records over the shared chart question and evidence contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.chart import (
    ChartCell,
    ChartEvidence,
    ChartQuestion,
    ChartRole,
    ChartScope,
    ChartUnit,
    ChartView,
    RowRange,
)
from gefi_model.contracts.common import Digest, Identifier, Integration, Model, ShortText, Timestamp, inconsistent

ChartIntent = Literal[
    "select",
    "description",
    "calculation",
    "comparison",
    "pattern",
    "economic_explanation",
    "scenario",
    "forecast",
]
Operation = Literal[
    "select_view",
    "describe",
    "observation",
    "minimum",
    "maximum",
    "difference",
    "percent_change",
    "spread_bp",
    "compare",
    "slope",
    "curve_inversion",
    "turning_points",
    "economic_context",
    "scenario_observation",
]
Port = Literal["recorded_chart", "deterministic_chart", "admitted_economic_context"]
Limitation = Literal["selected_view_only", "endpoint_comparison", "hypothetical_only", "context_is_not_causation"]
Axis = Literal["date", "maturity", "category", "ordinal"]

# More parts can be defined in the general financial plan. Chart plans have a smaller bound.
MAX_STEPS = 4
MAX_CELLS = 400


class RouteReference(Model):
    question: ChartQuestion
    view: ChartView
    evidence: ChartEvidence


class ChartRouteBudget(Model):
    calls: Annotated[int, Field(ge=0, le=MAX_STEPS)]
    cells: Annotated[int, Field(ge=0, le=MAX_CELLS)]


class ChartRouteAuthority(Model):
    """Pinned by the authenticated host from current chart and evidence rights."""

    scope: ChartScope
    question_digest: Digest
    view_digest: Digest
    evidence_digest: Digest
    expires_at: Timestamp
    permitted: Annotated[tuple[Operation, ...], Field(max_length=16)]
    budget: ChartRouteBudget


class PlannedSeries(Model):
    series: Identifier
    unit: ChartUnit
    role: ChartRole
    scenario: Identifier | None


class ChartStep(Model):
    intent: ChartIntent
    operation: Operation
    port: Port
    rows: RowRange
    series: Annotated[tuple[PlannedSeries, ...], Field(min_length=1, max_length=12)]
    axis: Axis
    axis_unit: Literal["days", "months"] | None
    operands: Annotated[tuple[ChartCell, ...], Field(max_length=2)] = ()
    evidence_ids: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=64)]
    limitations: Annotated[
        tuple[
            Literal["selected_view_only", "endpoint_comparison", "hypothetical_only", "context_is_not_causation"], ...
        ],
        Field(min_length=1, max_length=4),
    ]


class ChartRoute(Model):
    format: Literal["gefi.model.chart-route.v1"] = "gefi.model.chart-route.v1"
    question_digest: Digest
    scope: ChartScope
    view_id: Identifier
    view_digest: Digest
    evidence_digest: Digest | None
    authority_digest: Digest | None
    integration: Integration
    state: Literal["proposed", "clarify", "abstained"]
    intents: Annotated[tuple[ChartIntent, ...], Field(max_length=MAX_STEPS)] = ()
    reason: Identifier | None = None
    clarification: ShortText | None = None
    steps: Annotated[tuple[ChartStep, ...], Field(max_length=MAX_STEPS)] = ()
    checked_at: Timestamp
    expires_at: Timestamp
    calls: Annotated[int, Field(ge=0, le=MAX_STEPS)] = 0
    cells: Annotated[int, Field(ge=0, le=MAX_CELLS)] = 0
    model_tokens: Literal[0] = 0
    executed: Literal[False] = False
    authoritative: Literal[False] = False

    @model_validator(mode="after")
    def _checked_shape(self) -> Self:
        if self.state == "proposed":
            if not (
                self.evidence_digest
                and self.authority_digest
                and self.steps
                and self.calls == len(self.steps) <= self.cells
                and len(self.intents) == self.calls
                and self.reason is None
                and self.clarification is None
            ):
                raise inconsistent("chart proposal is missing its bindings or budget")
        elif (
            self.steps
            or self.calls
            or self.cells
            or self.evidence_digest
            or self.authority_digest
            or self.reason is None
            or ((self.state == "clarify") != (self.clarification is not None))
        ):
            raise inconsistent("chart decision must carry a reason and no tool steps")
        return self

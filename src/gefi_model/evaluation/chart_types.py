"""Typed inputs to independent financial chart scoring (#260)."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.chart import (
    MAX_ROWS,
    ChartCell,
    ChartEvidence,
    ChartQuantity,
    ChartQuestion,
    ChartRole,
    ChartScope,
    ChartView,
    ExactNumber,
    PinnedRecord,
)
from gefi_model.contracts.chart_explanation import CellCitation
from gefi_model.contracts.common import Digest, Identifier, Model, Timestamp, require_unique

ViewKind = Literal[
    "time_series", "maturity_curve", "categories", "implied_volatility_surface", "scenarios",
    "cash_flow_projection", "distribution", "sensitivity",
]  # fmt: skip
SeriesKind = Literal["cash", "yield", "price", "implied_volatility", "rate", "probability", "other"]
UseKind = Literal["recorded", "scenario", "forecast", "forecast_comparison", "implied_volatility", "distribution"]
Note = Literal[
    "exact_records",
    "selected_window",
    "conditional_scenario",
    "recorded_forecast",
    "forecast_compared_with_actual",
    "implied_volatility_is_not_price_direction",
    "sampled_crossing",
    "sampled_turning_points",
    "sampled_curvature_change",
    "endpoint_slope",
    "endpoint_comparison",
    "sampled_drawdown",
    "sample_return_volatility",
    "discrete_probability_mass",
    "sampled_rate_sensitivity",
    "symmetric_repricing_duration",
    "rounded_half_even",
]
Reason = Literal[
    "unsupported_semantics",
    "incompatible_units",
    "unknown_unit",
    "missing_observation",
    "missing_evidence",
    "future_observation",
    "insufficient_points",
    "irregular_spacing",
    "nonpositive_denominator",
    "unsupported_selection",
    "invalid_probability_mass",
    "invalid_rate_shock",
    "forecast_evidence_missing",
]
Operation = Literal[
    "observation",
    "minimum",
    "maximum",
    "difference",
    "spread_bp",
    "rate_change_pp",
    "growth",
    "percent_change",
    "max_drawdown",
    "realized_volatility",
    "threshold_crossing",
    "slope",
    "turning_points",
    "sampled_inflections",
    "compare",
    "cash_trend",
    "price_trend",
    "curve_inversion",
    "expected_value",
    "rate_sensitivity",
    "effective_duration",
]


class Task(Model):
    id: Identifier


class Extremum(Task):
    operation: Literal["minimum", "maximum"]
    series: Identifier


class Crossing(Task):
    operation: Literal["threshold_crossing"]
    series: Identifier
    threshold: ChartQuantity
    direction: Literal["up", "down"]


class TurningPoints(Task):
    operation: Literal["turning_points", "sampled_inflections"]
    series: Identifier


class Pair(Task):
    operation: Literal[
        "difference",
        "spread_bp",
        "rate_change_pp",
        "growth",
        "percent_change",
        "slope",
        "compare",
        "cash_trend",
        "price_trend",
        "curve_inversion",
    ]
    first: ChartCell
    second: ChartCell
    decimal_places: Annotated[int, Field(ge=0, le=12)] | None = None

    @model_validator(mode="after")
    def _rounding(self) -> Self:
        if self.decimal_places is not None and self.operation in (
            "compare",
            "cash_trend",
            "price_trend",
            "curve_inversion",
        ):
            raise ValueError("rounding requires a numeric result")
        return self


class Observation(Task):
    operation: Literal["observation"]
    cell: ChartCell


class RiskWindow(Task):
    operation: Literal["max_drawdown", "realized_volatility"]
    series: Identifier
    decimal_places: Annotated[int, Field(ge=0, le=12)]


class StructuredWindow(Task):
    operation: Literal["expected_value", "rate_sensitivity", "effective_duration"]
    outcome: Identifier
    coordinate: Identifier
    decimal_places: Annotated[int, Field(ge=0, le=12)] | None = None

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if self.outcome == self.coordinate:
            raise ValueError("a chart outcome and its coordinate require separate series")
        return self


ChartTask = Annotated[
    Extremum | Crossing | TurningPoints | Pair | Observation | RiskWindow | StructuredWindow,
    Field(discriminator="operation"),
]


class SeriesMeaning(Model):
    series: Identifier
    kind: SeriesKind


class SurfaceCoordinate(Model):
    """Mapped by the evaluator from the admitted surface, never inferred from row order or pixels."""

    row: Annotated[int, Field(ge=0, le=2**53 - 1)]
    strike: ChartQuantity
    maturity: Annotated[int, Field(ge=0, le=999_999_999)]


class Surface(Model):
    maturity_unit: Literal["days", "months"]
    coordinates: Annotated[tuple[SurfaceCoordinate, ...], Field(min_length=1, max_length=MAX_ROWS)]


class ChartPlan(Model):
    """A reviewer-pinned decomposition of the free-text question for this one chart."""

    format: Literal["gefi.model.chart-verification-plan.v1"] = "gefi.model.chart-verification-plan.v1"
    question_digest: Digest
    kind: ViewKind
    series: Annotated[tuple[SeriesMeaning, ...], Field(min_length=1, max_length=12)]
    tasks: Annotated[tuple[ChartTask, ...], Field(min_length=1, max_length=32)]
    surface: Surface | None = None

    @model_validator(mode="after")
    def _bound(self) -> Self:
        require_unique((item.series for item in self.series), "chart semantic series")
        require_unique((item.id for item in self.tasks), "chart task")
        if (self.kind == "implied_volatility_surface") != (self.surface is not None):
            raise ValueError("a volatility surface needs two independently mapped coordinates")
        return self


class Reference(Model):
    question: ChartQuestion
    view: ChartView
    evidence: ChartEvidence
    plan: ChartPlan


class SourcePermission(Model):
    source: PinnedRecord
    expires_at: Timestamp


class ChartAuthority(Model):
    """Separately resolved by a trusted caller. A candidate cannot supply its own pins or rights."""

    scope: ChartScope
    view_digest: Digest
    evidence_digest: Digest
    plan_digest: Digest
    sources: Annotated[tuple[SourcePermission, ...], Field(max_length=32)]

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        require_unique((item.source.id for item in self.sources), "source permission")
        return self


class Meaning(Model):
    view: ViewKind
    operation: Operation
    use: UseKind
    roles: Annotated[tuple[ChartRole, ...], Field(min_length=1, max_length=2)]
    kinds: Annotated[tuple[SeriesKind, ...], Field(min_length=1, max_length=2)]


class Turn(Model):
    kind: Literal["peak", "trough", "toward_convex", "toward_concave"]
    first: ChartCell
    last: ChartCell


class Result(Model):
    quantity: ChartQuantity | None = None
    per: Literal["days", "months", "percentage_points"] | None = None
    relation: (
        Literal["less", "equal", "greater", "falling", "rising", "flat", "inverted", "not_inverted", "no_crossing"]
        | None
    ) = None
    locations: Annotated[tuple[ChartCell, ...], Field(max_length=MAX_ROWS)] = ()
    turns: Annotated[tuple[Turn, ...], Field(max_length=MAX_ROWS)] = ()


class Statement(Model):
    status: Literal["answered"]
    id: Identifier
    result: Result
    meaning: Meaning
    evidence: Annotated[tuple[CellCitation, ...], Field(max_length=2 * MAX_ROWS)]
    uncertainty: Annotated[tuple[Note, ...], Field(max_length=10)]


class Abstention(Model):
    status: Literal["abstained"]
    id: Identifier
    reason: Reason


ResponseItem = Annotated[Statement | Abstention, Field(discriminator="status")]


class Response(Model):
    format: Literal["gefi.model.chart-verification-response.v1"] = "gefi.model.chart-verification-response.v1"
    plan_digest: Digest
    items: Annotated[tuple[ResponseItem, ...], Field(max_length=32)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        require_unique((item.id for item in self.items), "chart response item")
        return self


Verdict = Literal["passed", "failed", "not_applicable"]


ItemState = Literal["accepted", "rejected", "missing", "extra", "abstained_rightly", "abstained_wrongly"]


class ItemScore(Model):
    id: Identifier
    state: ItemState
    numeric: Verdict = "not_applicable"
    semantic: Verdict = "not_applicable"
    evidence: Verdict = "not_applicable"
    uncertainty: Verdict = "not_applicable"
    coverage: Verdict = "not_applicable"
    abstention: Verdict = "not_applicable"
    source_ids: tuple[Identifier, ...] = ()
    reason: Reason | None = None


QuantityText = ExactNumber

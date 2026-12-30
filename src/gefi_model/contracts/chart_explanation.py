"""Version 1 of a read-only chart answer. Claim kinds distinguish what the evidence can support."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.chart import CalendarDay, ChartCell, ChartQuantity, ChartScope, ChartUnit, ExactNumber
from gefi_model.contracts.common import Contract, Digest, Identifier, Model, ShortText, Timestamp, inconsistent


class CellCitation(Model):
    evidence_id: Identifier
    cell: ChartCell


class ChartClaim(Model):
    id: Identifier
    support: Annotated[tuple[CellCitation, ...], Field(min_length=1, max_length=32)]
    limitations: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=8)]


class ObservedFact(ChartClaim):
    kind: Literal["observed"]
    quantity: ChartQuantity


class DeterministicCalculation(ChartClaim):
    kind: Literal["calculated"]
    operation: Literal["difference", "sum", "ratio"]
    quantity: ChartQuantity
    engine_digest: Digest
    receipt_digest: Digest

    @model_validator(mode="after")
    def _arity(self) -> Self:
        if self.operation != "sum" and len(self.support) != 2:
            raise inconsistent("difference and ratio each need two ordered operands")
        return self


class FinancialInterpretation(ChartClaim):
    kind: Literal["interpretation"]
    unit: ChartUnit
    statement: ShortText


class AlternativeInterpretation(ChartClaim):
    kind: Literal["alternative"]
    alternative_to: Identifier
    unit: ChartUnit
    statement: ShortText


class ScenarioOutcome(ChartClaim):
    kind: Literal["hypothetical"]
    scenario: Identifier
    assumptions: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=8)]
    quantity: ChartQuantity


class ForecastReview(Model):
    """Reference to an independently verified evaluation record for this exact estimate."""

    evaluation_digest: Digest
    subject_digest: Digest
    reviewed_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _window(self) -> Self:
        if self.expires_at <= self.reviewed_at:
            raise inconsistent("forecast review must expire after review")
        return self


class ProbabilisticEstimate(ChartClaim):
    kind: Literal["probabilistic"]
    target_date: CalendarDay
    quantity: ChartQuantity
    lower: ExactNumber
    upper: ExactNumber
    coverage: ExactNumber
    review: ForecastReview


Claim = Annotated[
    ObservedFact
    | DeterministicCalculation
    | FinancialInterpretation
    | AlternativeInterpretation
    | ScenarioOutcome
    | ProbabilisticEstimate,
    Field(discriminator="kind"),
]

RefusalCode = Literal[
    "scope_denied", "unverified_data", "unsupported_task", "not_enough_evidence", "unreviewed_forecast"
]
ClarificationCode = Literal["missing_units", "ambiguous_series", "ambiguous_range", "ambiguous_question"]


class Refusal(Model):
    status: Literal["refused"]
    reason: RefusalCode


class Clarification(Model):
    status: Literal["clarify"]
    reason: ClarificationCode


class Answered(Model):
    status: Literal["answered"]
    claims: Annotated[tuple[Claim, ...], Field(min_length=1, max_length=32)]


ChartOutcome = Annotated[Answered | Refusal | Clarification, Field(discriminator="status")]


class ChartExplanation(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.chart-explanation.v1"
    contract: Literal["gefi.model.chart-explanation.v1"] = "gefi.model.chart-explanation.v1"
    question_digest: Digest
    scope: ChartScope
    outcome: ChartOutcome
    qualifies: Literal["nothing"] = "nothing"

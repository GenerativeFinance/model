"""Version 1 of the selected financial chart and its source-address contract."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Annotated, ClassVar, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from gefi_model.contracts.common import (
    Contract,
    DataClass,
    Digest,
    GitSha,
    Identifier,
    Integration,
    Model,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)

MAX_ROWS = 400
MAX_SERIES = 12
MAX_CELLS = MAX_ROWS * MAX_SERIES
# Match the recorded representation. Preserve its spelling, even when two spellings are numerically equal.
ExactNumber = Annotated[
    str,
    Field(
        max_length=96,
        pattern=r"^-?(?:0|[1-9][0-9]*)(?:(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,2})?|/[1-9][0-9]*)$(?!\n)",
    ),
]
Ordinal = Annotated[int, Field(ge=0, le=2**53 - 1)]
ChartRole = Literal["input", "actual", "result", "comparison", "limit", "scenario", "forecast"]


def number(value: ExactNumber) -> Fraction:
    """Compare or calculate on validated text without a binary float or Decimal rounding."""
    return Fraction(value) if "/" in value else Fraction(Decimal(value))


def _calendar_day(value: str) -> str:
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError:
        raise inconsistent("chart date must be a calendar day") from None
    return value


CalendarDay = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$(?!\n)"), AfterValidator(_calendar_day)]


class PinnedRecord(Model):
    id: Identifier
    digest: Digest


class ChartModel(Model):
    id: Identifier
    version: Identifier
    register_digest: Digest

    @model_validator(mode="after")
    def _pinned(self) -> Self:
        if self.version.casefold() in {"main", "master", "head", "latest"}:
            raise inconsistent("chart model version must be pinned")
        return self


class ChartScope(Model):
    tenant: Identifier
    principal: Identifier
    purpose: Identifier
    model: ChartModel
    product_sha: GitSha
    dataset: PinnedRecord
    authority_revision: Digest
    as_of: Timestamp
    data_class: DataClass
    integration: Integration

    @model_validator(mode="after")
    def _synthetic(self) -> Self:
        if self.data_class is DataClass.SYNTHETIC and self.integration is not Integration.MOCK:
            raise inconsistent("synthetic chart data must be marked mock")
        return self


class RowRange(Model):
    """Absolute row ordinals in the recorded view, zero-based and half-open."""

    start: Ordinal
    stop: Ordinal

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        if not 1 <= self.stop - self.start <= MAX_ROWS:
            raise inconsistent("chart row range must contain between 1 and 400 rows")
        return self


SelectedSeries = Annotated[tuple[Identifier, ...], Field(max_length=MAX_SERIES)]


class ChartQuestion(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.chart-question.v1"
    contract: Literal["gefi.model.chart-question.v1"] = "gefi.model.chart-question.v1"
    scope: ChartScope
    view: PinnedRecord
    rows: RowRange
    series: SelectedSeries
    intent: Literal["describe", "compare", "interpret", "scenario", "forecast", "other"]
    question: Annotated[str, Field(min_length=1, max_length=2_000)]

    @model_validator(mode="after")
    def _one_selection(self) -> Self:
        require_unique(self.series, "selected series")
        return self


class ChartUnit(Model):
    """A stable unit code. Currency values explicitly carry their currency and base-ten scale."""

    code: Identifier
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$(?!\n)")] | None
    minor_digits: Annotated[int, Field(ge=0, le=9)] | None

    @model_validator(mode="after")
    def _currency(self) -> Self:
        if self.code == "currency":
            if self.currency is None or self.minor_digits is None:
                raise inconsistent("currency needs its code and scale")
        elif self.currency is not None or self.minor_digits is not None:
            raise inconsistent("currency and scale apply only to a currency unit")
        return self


class ChartQuantity(Model):
    value: ExactNumber
    unit: ChartUnit


class ChartOrigin(PinnedRecord):
    kind: Literal["recorded_view", "specialist_run"]


class ChartTransformation(Model):
    """An ordered trace of an already-applied change. No tool request or executable arguments."""

    kind: Literal["subset", "order", "align", "rescale", "derive"]
    receipt_digest: Digest


class DateAxis(Model):
    kind: Literal["date"]


class MaturityAxis(Model):
    kind: Literal["maturity"]
    unit: Literal["months", "days"]


class CategoryAxis(Model):
    kind: Literal["category", "ordinal"]
    labels: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=MAX_ROWS)]

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        require_unique(self.labels, "axis label")
        return self


ChartAxis = Annotated[DateAxis | MaturityAxis | CategoryAxis, Field(discriminator="kind")]


class ChartSeries(Model):
    id: Identifier
    label: ShortText
    role: ChartRole
    unit: ChartUnit | None
    visible: bool
    scenario: Identifier | None

    @model_validator(mode="after")
    def _scenario(self) -> Self:
        if (self.role == "scenario") != (self.scenario is not None):
            raise inconsistent("only a scenario series names a scenario")
        return self


class ChartRow(Model):
    axis: ShortText
    values: Annotated[tuple[ExactNumber | None, ...], Field(min_length=1, max_length=MAX_SERIES)]


class ChartView(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.chart-view.v1"
    contract: Literal["gefi.model.chart-view.v1"] = "gefi.model.chart-view.v1"
    view_id: Identifier
    scope: ChartScope
    origin: ChartOrigin
    axis: ChartAxis
    series: Annotated[tuple[ChartSeries, ...], Field(min_length=1, max_length=MAX_SERIES)]
    row_range: RowRange
    rows: Annotated[tuple[ChartRow, ...], Field(min_length=1, max_length=MAX_ROWS)]
    sources: Annotated[tuple[PinnedRecord, ...], Field(min_length=1, max_length=32)]
    transformations: Annotated[tuple[ChartTransformation, ...], Field(max_length=16)]

    @model_validator(mode="after")
    def _shape(self) -> Self:
        require_unique((item.id for item in self.series), "series")
        require_unique((item.id for item in self.sources), "chart source")
        if len(self.rows) != self.row_range.stop - self.row_range.start:
            raise inconsistent("rows must cover exactly the declared range")
        if any(len(row.values) != len(self.series) for row in self.rows):
            raise inconsistent("each row needs one value or null for each series")
        self._check_axis()
        return self

    def _check_axis(self) -> None:
        labels = [row.axis for row in self.rows]
        if isinstance(self.axis, CategoryAxis):
            positions = {label: n for n, label in enumerate(self.axis.labels)}
            if any(label not in positions for label in labels):
                raise inconsistent("row category is not declared on this axis")
            if self.axis.kind == "ordinal":
                keys = [positions[label] for label in labels]
            else:
                require_unique(labels, "category row")
                return
        elif isinstance(self.axis, DateAxis):
            keys = [int(_calendar_day(label).replace("-", "")) for label in labels]
        else:
            if any(
                not label.isascii() or not label.isdecimal() or len(label) > 9 or (len(label) > 1 and label[0] == "0")
                for label in labels
            ):
                raise inconsistent("maturity needs a nonnegative whole count in the axis unit")
            keys = [int(label) for label in labels]
        if any(a >= b for a, b in pairwise(keys)):
            raise inconsistent("ordered chart rows must increase")


class ChartCell(Model):
    row: Ordinal
    series: Identifier

    def key(self) -> tuple[int, str]:
        return self.row, self.series


CellLocator = Annotated[str, Field(min_length=1, max_length=192, pattern=r"^[\x20-\x7e]+$(?!\n)")]


class LocatedCell(ChartCell):
    locator: CellLocator


class SourceCells(Model):
    id: Identifier
    source: PinnedRecord
    known_at: Timestamp
    cells: Annotated[tuple[LocatedCell, ...], Field(min_length=1, max_length=MAX_CELLS)]


class ChartEvidence(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.chart-evidence.v1"
    contract: Literal["gefi.model.chart-evidence.v1"] = "gefi.model.chart-evidence.v1"
    scope: ChartScope
    view_digest: Digest
    records: Annotated[tuple[SourceCells, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        require_unique((record.id for record in self.records), "chart evidence ID")
        if sum(len(record.cells) for record in self.records) > MAX_CELLS * 2:
            raise inconsistent("too many chart evidence locations")
        return self

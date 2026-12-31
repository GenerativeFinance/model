"""Closed records for a local OCR and layout port, with no executable fields."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, GitSha, Identifier, Integration, Model, inconsistent, require_unique

Text = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$(?!\n)")]
Number = Annotated[
    str, Field(pattern=r"^-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,14}|/[1-9][0-9]{0,17})?(?:[eE][+-]?[0-9]{1,2})?$(?!\n)")
]
Pixel = Annotated[int, Field(ge=0, le=4096)]
FieldName = Literal["value", "open", "high", "low", "close"]
Scale = Literal["linear", "log", "category", "unknown"]
Form = Literal["line", "bar", "candlestick", "unsupported"]


@dataclass(frozen=True)
class LocalImage:
    png: bytes
    width: int
    height: int
    sha256: str


class OCR(Protocol):
    def read(self, image: LocalImage) -> bytes:
        """Return bounded layout JSON, with OCR text and geometry treated as data."""
        ...


class Box(Model):
    left: Pixel
    top: Pixel
    right: Pixel
    bottom: Pixel

    @model_validator(mode="after")
    def _area(self) -> Self:
        if self.left >= self.right or self.top >= self.bottom:
            raise inconsistent("plot or legend box must have positive area")
        return self


class Tick(Model):
    at: Pixel
    text: Text


class Axis(Model):
    id: Identifier
    title: Text | None
    unit: Text | None
    scale: Scale
    ticks: Annotated[tuple[Tick, ...], Field(max_length=32)]


class Legend(Model):
    series: Identifier
    label: Text
    axis: Identifier
    swatch: Identifier
    box: Box


class Mark(Model):
    series: Identifier
    x: Pixel
    y: Pixel
    error_pixels: Annotated[int, Field(ge=1, le=16)]


class Candle(Model):
    series: Identifier
    x: Pixel
    wick_top: Pixel
    body_top: Pixel
    body_bottom: Pixel
    wick_bottom: Pixel
    close_at: Literal["screen_top", "screen_bottom"] | None = None
    error_pixels: Annotated[int, Field(ge=1, le=16)]

    @model_validator(mode="after")
    def _geometry(self) -> Self:
        if not (self.wick_top <= self.body_top <= self.body_bottom <= self.wick_bottom):
            raise inconsistent("candle body must be inside its wick")
        return self


class Panel(Model):
    id: Identifier
    form: Form
    plot: Box | None
    x_axis: Axis | None
    y_axes: Annotated[tuple[Axis, ...], Field(max_length=2)]
    legends: Annotated[tuple[Legend, ...], Field(max_length=12)]
    marks: Annotated[tuple[Mark, ...], Field(max_length=128)] = ()
    candles: Annotated[tuple[Candle, ...], Field(max_length=64)] = ()
    cropped: bool = False


class Layout(Model):
    format: Literal["gefi.model.local-chart-layout.v1"] = "gefi.model.local-chart-layout.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    image_sha256: Digest
    panels: Annotated[tuple[Panel, ...], Field(min_length=1, max_length=4)]
    unattributed_text: Annotated[int, Field(ge=0, le=512)] = 0


class Scope(Model):
    tenant: Identifier
    chart: Identifier
    product_revision: GitSha
    authority_revision: Digest


class Question(Model):
    panel: Identifier
    series: Identifier
    row: Text
    field: FieldName = "value"


class TableCell(Model):
    panel: Identifier
    series: Identifier
    row: Text
    field: FieldName
    label: Text
    unit: Text
    axis: Identifier
    axis_title: Text
    x_title: Text
    scale: Literal["linear", "log"] = "linear"
    value: Number | None
    source_sha256: Digest
    source_row: Identifier


class Table(Model):
    format: Literal["gefi.model.chart-source-table.v1"] = "gefi.model.chart-source-table.v1"
    scope: Scope
    cells: Annotated[tuple[TableCell, ...], Field(min_length=1, max_length=1600)]

    @model_validator(mode="after")
    def _identities(self) -> Self:
        require_unique(
            (digest([row.panel, row.series, row.row, row.field]) for row in self.cells),
            "source chart cell",
        )
        return self

    def identity(self) -> str:
        return digest(self.to_wire())


class TableRef(Model):
    scope: Scope
    table_sha256: Digest


class Tables(Protocol):
    def open(self, reference: TableRef) -> Table | None:
        """Return this exact table only while its scope and source permissions hold."""
        ...


class Estimate(Model):
    unit: Text
    low: Number
    high: Number


class Finding(Model):
    format: Literal["gefi.model.chart-image-finding.v1"] = "gefi.model.chart-image-finding.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    path: Literal["image_only", "table_only", "combined"]
    status: Literal["estimate", "table_cell", "abstain"]
    reason: Identifier | None = None
    estimate: Estimate | None = None
    table_cell: TableCell | None = None
    image_sha256: Digest | None = None
    table_sha256: Digest | None = None
    qualifies: Literal["nothing"] = "nothing"

    @model_validator(mode="after")
    def _boundary(self) -> Self:
        if (self.path == "table_only") != (self.image_sha256 is None):
            raise inconsistent("image paths require their image identity")
        if self.status == "abstain":
            if self.reason is None or any(
                row is not None for row in (self.estimate, self.table_cell, self.table_sha256)
            ):
                raise inconsistent("an abstention carries a reason without a number")
        elif self.status == "estimate":
            if (
                self.path != "image_only"
                or self.estimate is None
                or self.reason is not None
                or self.table_cell is not None
                or self.table_sha256 is not None
            ):
                raise inconsistent("pixel estimates cannot carry an exact cell")
        elif (
            self.path == "image_only"
            or self.reason is not None
            or self.table_sha256 is None
            or self.table_cell is None
            or self.table_cell.value is None
            or ((self.path == "combined") != (self.estimate is not None))
        ):
            raise inconsistent("exact claim requires an identified source table")
        return self

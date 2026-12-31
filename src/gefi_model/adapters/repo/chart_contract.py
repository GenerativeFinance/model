"""Read the recorded GeFi chart format at the repository boundary."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from gefi_model.contracts.common import Model

Text = Annotated[str, Field(min_length=1)]
Count = Annotated[int, Field(ge=0)]
Role = Literal["input", "actual", "result", "comparison", "limit"]
Number = Literal["decimal", "fraction"]


class Statement(Model):
    text: Text
    source: Text
    place: str


class Unit(Model):
    label: Text
    stated: list[Statement]


class Order(Model):
    label: Text
    kind: Literal["date", "month", "quarter", "step", "size", "probability", "name"]
    unit: Text | None
    origin: Literal["field", "key", "position"] = Field(alias="from")
    field: str | None
    first: int | None
    repeats: Text | None


class Source(Model):
    id: Text
    path: Text
    sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)]


class Rows(Model):
    source: Text
    place: str
    recorded: Count
    kept: Count
    subset: Text | None


class Series(Model):
    id: Text
    label: Text
    role: Role
    unit: Text
    list: Count
    field: str
    number: Number
    opening: bool


class Column(Model):
    id: Text
    label: Text
    role: Role | Literal["note"]
    unit: Text | None
    list: Count
    field: str
    value: Number | Literal["text"]


class Level(Model):
    id: Text
    label: Text
    unit: Text
    value: Text
    source: Text
    place: str


class PeriodCalendar(Model):
    by: Literal["year", "month"]


class PeriodRows(Model):
    by: Literal["rows"]
    rows: Annotated[int, Field(gt=0)]


class PeriodColumn(Model):
    by: Literal["column"]
    column: Text


class Trial(Model):
    name: Text
    recorded: Text | None
    outcome: Literal["not_run", "blocked", "failed", "passed", "inconclusive"] | None
    source: Text | None
    place: str | None
    note: Text | None
    because: list[Statement]


class Data(Model):
    label: Text
    stated: Statement | None


class Row(Model):
    order: Text
    name: Text | None = None
    at: list[Count | str | None]
    values: list[Text | None]
    cells: list[Text | None]


class View(Model):
    id: Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$(?!\n)")]
    title: Text
    shows: Text
    doesNotShow: Text
    form: Literal["line", "bars", "table"]
    unit: Text | None
    units: list[Unit]
    order: Order
    sources: Annotated[list[Source], Field(min_length=1)]
    lists: Annotated[list[Rows], Field(min_length=1)]
    series: list[Series]
    columns: list[Column]
    levels: list[Level]
    periods: Annotated[PeriodCalendar | PeriodRows | PeriodColumn, Field(discriminator="by")] | None
    missing: Text | None
    test: Trial
    data: Data
    rows: Annotated[list[Row], Field(min_length=1, max_length=400)]


class ChartDocument(Model):
    schema_: Literal["gefi.web.model-charts.v1"] = Field(alias="schema")
    model: Annotated[str, Field(pattern=r"^GF-M[0-9]{2}$(?!\n)")]
    slug: Text
    views: Annotated[list[dict[str, object]], Field(min_length=1)]

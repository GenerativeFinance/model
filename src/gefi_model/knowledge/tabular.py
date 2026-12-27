"""Financial rows as checked, inert values, and views of what was known at one moment (issues #36 and #37).

Nothing here does I/O. A bad row is set aside with a reason and never repaired, because a silently repaired or dropped
amount changes a result. Amounts are decimal text: floats are refused.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal, localcontext
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Contract,
    Count,
    Digest,
    Identifier,
    Integration,
    Model,
    Timestamp,
    inconsistent,
    parse_timestamp,
    require_unique,
)
from gefi_model.errors import ContractError
from gefi_model.knowledge.cells import formula_risk
from gefi_model.knowledge.policy import require

MAX_ROWS = 200_000
MAX_CELL = 256
MAX_BYTES = 64 * 1024 * 1024
COLUMNS = ("record_id", "entity", "field", "period", "value", "unit", "known_at", "status")
_AMOUNT = re.compile(r"-?(0|[1-9]\d{0,20})(\.\d{1,12})?")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}")


class FieldRule(Model):
    name: Identifier
    unit: Identifier = Field(description="The only accepted unit, for example EUR or ratio.")
    minimum: str | None = Field(default=None, pattern=r"^-?\d{1,21}(\.\d{1,12})?$")
    maximum: str | None = Field(default=None, pattern=r"^-?\d{1,21}(\.\d{1,12})?$")


class TotalRule(Model):
    """`total` must equal the sum of `parts` for the same entity, period and time of knowledge."""

    total: Identifier
    parts: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=64)]


class OrderRule(Model):
    """Values that never fall in this order for one entity, period and time of knowledge, such as low, close, high."""

    ascending: Annotated[tuple[Identifier, ...], Field(min_length=2, max_length=16)]


class TableRule(Model):
    contract: Identifier
    fields: Annotated[tuple[FieldRule, ...], Field(min_length=1, max_length=256)]
    totals: Annotated[tuple[TotalRule, ...], Field(max_length=32)] = ()
    orders: Annotated[tuple[OrderRule, ...], Field(max_length=32)] = ()
    measured: bool = Field(default=False, description="A measured value cannot be known before its period.")

    @model_validator(mode="after")
    def _known(self) -> Self:
        names = [f.name for f in self.fields]
        require_unique(names, "field")
        units = {f.name: f.unit for f in self.fields}
        for rule in self.totals:
            if not {rule.total, *rule.parts} <= set(names) or rule.total in rule.parts:
                raise inconsistent("a total and its parts are different fields of the table")
            if len({units[name] for name in (rule.total, *rule.parts)}) != 1:
                raise inconsistent("a total has the unit of its parts")
        for order in self.orders:
            require_unique(order.ascending, "ordered field")
            if len({units.get(name) for name in order.ascending} | {None}) != 2 or not set(order.ascending) <= set(
                names
            ):
                raise inconsistent("ordered values are fields of the table with one unit")
        return self


class Observation(Model):
    """One value for one entity, field and period, as it was known from `known_at` on. Null after a retraction."""

    record_id: Identifier
    entity: Identifier
    field: Identifier
    period: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    value: str | None
    unit: Identifier
    known_at: Timestamp

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.entity, self.field, self.period)


class Checked(Model):
    rows: tuple[Observation, ...]
    quarantined: tuple[tuple[int, str], ...] = Field(description="Row number and reason. The content is not repeated.")

    @property
    def quarantine_digest(self) -> str | None:
        return digest([list(item) for item in self.quarantined]) if self.quarantined else None

    def reasons(self) -> dict[str, int]:
        return dict(sorted(Counter(reason for _, reason in self.quarantined).items()))


def _day(text: str) -> bool:
    try:
        return date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def _moment(text: str) -> bool:
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text)) and bool(parse_timestamp(text))
    except ValueError:
        return False


def _problem(cells: Sequence[object], rules: Mapping[str, FieldRule], received_at: str) -> str | None:
    if not isinstance(cells, list | tuple) or len(cells) != len(COLUMNS):
        return "width_mismatch"
    if not all(isinstance(cell, str) for cell in cells):
        return "cell_not_text"  # A number here already went through a float or a locale.
    texts = [str(cell) for cell in cells]
    if any(len(text) > MAX_CELL for text in texts):
        return "cell_too_long"
    if any(not text.isprintable() for text in texts):
        return "control_character"
    record, entity, name, period, value, unit, known_at, status = texts
    if any(formula_risk(text) for text in texts):
        return "formula_cell"
    if not all(_NAME.fullmatch(text) for text in (record, entity, name)):
        return "identity_invalid"
    rule = rules.get(name)
    if rule is None:
        return "field_unknown"
    if not period or not known_at:
        return "date_missing"
    if not _day(period) or not _moment(known_at):
        return "date_invalid"
    if known_at > received_at:
        return "known_after_receipt"
    if not unit:
        return "unit_missing"
    if unit != rule.unit:
        return "unit_unexpected"
    if status not in ("reported", "retracted"):
        return "status_unknown"
    if status == "retracted":
        return "retraction_with_value" if value else None
    if not value:
        return "value_missing"
    if not _AMOUNT.fullmatch(value) or re.fullmatch(r"-0(\.0+)?", value):
        return "amount_invalid"
    amount = Decimal(value)
    if (rule.minimum is not None and amount < Decimal(rule.minimum)) or (
        rule.maximum is not None and amount > Decimal(rule.maximum)
    ):
        return "amount_out_of_range"
    return None


def check_rows(table: object, rule: TableRule, *, received_at: str) -> Checked:
    """Check every row on its own, then against the others. Each input row is accepted or quarantined exactly once.

    A collection that is not a list of rows is refused as a whole. An empty object is not an empty table.
    """
    if not isinstance(table, list | tuple):
        raise ContractError("rows_not_a_list", "rows must be a list")
    require(len(table) > 0 and list(table[0]) == list(COLUMNS), "columns_unexpected")
    require(len(table) - 1 <= MAX_ROWS, "table_too_large")
    rules = {f.name: f for f in rule.fields}
    bad: dict[int, str] = {}
    good: dict[int, Observation] = {}
    for number, cells in enumerate(table[1:], 2):
        reason = _problem(cells, rules, received_at)
        if reason:
            bad[number] = reason
            continue
        record, entity, name, period, value, unit, known_at, _ = cells
        if rule.measured and known_at[:10] < period:
            bad[number] = "known_before_period"
            continue
        good[number] = Observation(
            record_id=record,
            entity=entity,
            field=name,
            period=period,
            value=value or None,
            unit=unit,
            known_at=known_at,
        )
    _compare(good, bad)
    _orders(good, bad, rule)
    _totals(good, bad, rule)
    return Checked(rows=tuple(good[n] for n in sorted(good)), quarantined=tuple(sorted(bad.items())))


def _drop(good: dict[int, Observation], bad: dict[int, str], numbers: Iterable[int], reason: str) -> None:
    for number in numbers:
        good.pop(number)
        bad[number] = reason


def _compare(good: dict[int, Observation], bad: dict[int, str]) -> None:
    by_record: dict[str, list[int]] = defaultdict(list)
    for number, row in good.items():
        by_record[row.record_id].append(number)
    for numbers in by_record.values():
        if len(numbers) == 1:
            continue
        if len({good[n] for n in numbers}) == 1:
            _drop(good, bad, numbers[1:], "duplicate_record")
        else:
            _drop(good, bad, numbers, "record_id_conflict")
    by_key: dict[tuple[object, ...], list[int]] = defaultdict(list)
    for number, row in good.items():
        by_key[(*row.key, row.known_at)].append(number)
    for numbers in by_key.values():
        # Two values for the same moment. Choosing one would be a guess, also when they are equal: it may be paid twice.
        if len(numbers) > 1:
            same = len({good[n].value for n in numbers}) == 1
            _drop(good, bad, numbers, "possible_double_entry" if same else "conflicting_values")


def _orders(good: dict[int, Observation], bad: dict[int, str], rule: TableRule) -> None:
    """Which value of a pair is wrong cannot be known, so every value of the broken order is set aside."""
    index = {(r.entity, r.period, r.known_at, r.field): n for n, r in good.items() if r.value is not None}
    wrong = set()
    for order in rule.orders:
        for group in {key[:3] for key in index}:
            numbers = [n for name in order.ascending if (n := index.get((*group, name))) is not None]
            values = [Decimal(good[n].value or 0) for n in numbers]
            if values != sorted(values):
                wrong.update(numbers)
    _drop(good, bad, sorted(wrong), "order_inconsistent")


def _totals(good: dict[int, Observation], bad: dict[int, str], rule: TableRule) -> None:
    index = {(r.entity, r.field, r.period, r.known_at): n for n, r in good.items()}
    for total in rule.totals:
        for (entity, name, period, known_at), number in list(index.items()):
            if name != total.total or good[number].value is None:
                continue
            parts = [index.get((entity, part, period, known_at)) for part in total.parts]
            rows = [good[n] for n in parts if n is not None]
            if len(rows) < len(parts) or any(r.value is None for r in rows):
                _mark(bad, number, "total_not_checkable")
            elif _total(rows) != Decimal(good[number].value or 0):
                for n in (number, *(p for p in parts if p is not None)):
                    _mark(bad, n, "total_inconsistent")
    for number in [n for n in good if n in bad]:
        good.pop(number)


def _total(rows: Iterable[Observation]) -> Decimal:
    """The exact sum. An amount has up to 33 digits, and the default of 28 would round it."""
    with localcontext(prec=50):
        return sum((Decimal(r.value or 0) for r in rows), Decimal(0))


def _mark(bad: dict[int, str], number: int, reason: str) -> None:
    bad.setdefault(number, reason)


# Dated views

Basis = Literal["received", "published"]
Role = Literal["input", "target"]


class Delivery(Model):
    """One immutable batch of checked rows."""

    delivery_id: Identifier
    available_from: Timestamp = Field(description="When it was admitted, because nobody could use it before.")
    content_sha256: Digest
    rows: tuple[Observation, ...]


class ViewRequest(Model):
    role: Role
    purpose: Identifier
    cutoff: Timestamp = Field(description="Nothing that became known after this moment may be used.")
    basis: Basis = Field(
        description="`received` uses what had been admitted. `published` trusts the date a source gives, and is a "
        "reconstruction."
    )
    entities: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=20_000)]
    fields: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=256)]
    periods: Annotated[tuple[str, ...], Field(min_length=1, max_length=5_000)]
    closed: tuple[str, ...] = Field(default=(), description="Days without an expected value, for example holidays.")
    max_age_days: Annotated[int, Field(ge=1, le=36_500)]
    transformation: Identifier = "none"

    @model_validator(mode="after")
    def _shape(self) -> Self:
        for name in ("entities", "fields", "periods", "closed"):
            require_unique(getattr(self, name), name)
        if not all(_day(p) for p in (*self.periods, *self.closed)):
            raise inconsistent("periods and closed days are dates")
        if not set(self.closed) <= set(self.periods):
            raise inconsistent("a closed day is one of the periods")
        return self


class DatedView(Contract):
    """What was selected, what was left out and why. It holds digests and counts, and no value."""

    CONTRACT: ClassVar[str] = "gefi.model.dated-view.v1"
    contract: Literal["gefi.model.dated-view.v1"] = "gefi.model.dated-view.v1"

    dataset_id: Identifier
    tenant: Identifier
    request: ViewRequest
    view_sha256: Digest = Field(description="Digest of the selected rows only.")
    deliveries: tuple[Identifier, ...] = Field(description="Every delivery that was looked at, not only those chosen.")
    selected: Count
    superseded: Count
    excluded: dict[str, Count] = Field(description="Reasons, for example `after_cutoff`.")
    missing: Count = Field(description="Expected values that nobody has reported.")
    retracted: Count
    stale: tuple[str, ...] = Field(description="Entity and field whose newest value is too old at the cutoff.")
    permission_digest: Digest
    integration: Integration

    @property
    def complete(self) -> bool:
        blocked = {"conflicting_deliveries", "delivery_not_permitted"} & set(self.excluded)
        return not (self.missing or self.retracted or self.stale or blocked)


def available_at(row: Observation, available_from: str, basis: Basis) -> str:
    return max(row.known_at, available_from) if basis == "received" else row.known_at


def select(
    deliveries: Iterable[Delivery], request: ViewRequest
) -> tuple[tuple[Observation, ...], dict[str, Any], tuple[str, ...]]:
    """The newest value of each key that was available at the cutoff, whatever order the deliveries came in.

    A row that became available later changes neither the rows nor their digest. It only shows in the counts.
    """
    entities, fields = set(request.entities), set(request.fields)
    periods = set(request.periods) - set(request.closed)
    found: dict[tuple[str, str, str], list[tuple[str, str, str, Observation]]] = defaultdict(list)
    excluded: Counter[str] = Counter()
    used: set[str] = set()
    for delivery in deliveries:
        if request.basis == "received" and delivery.available_from > request.cutoff:
            excluded["after_cutoff"] += len(delivery.rows)
            continue
        used.add(delivery.delivery_id)
        for row in delivery.rows:
            if row.entity not in entities or row.field not in fields or row.period not in periods:
                excluded["outside_request"] += 1
            elif available_at(row, delivery.available_from, request.basis) > request.cutoff:
                excluded["after_cutoff"] += 1
            else:
                found[row.key].append((row.known_at, delivery.available_from, delivery.delivery_id, row))
    chosen: dict[tuple[str, str, str], Observation] = {}
    superseded = disputed = 0
    retracted = set()
    for key, versions in found.items():
        versions.sort(key=lambda item: item[:3])
        newest = [v for v in versions if v[0] == versions[-1][0]]
        superseded += len(versions) - len(newest)
        if len({v[3].value for v in newest}) > 1:
            disputed += 1  # Two deliveries claim different values for the same moment. Nobody may pick one.
            continue
        if newest[-1][3].value is None:
            retracted.add(key)
            continue
        superseded += len(newest) - 1
        chosen[key] = newest[0][3]
    if disputed:
        excluded["conflicting_deliveries"] = disputed
    wanted = {(e, f, p) for e in entities for f in fields for p in periods}
    due = {key for key in wanted if key[2] <= request.cutoff[:10]}
    oldest = date.fromisoformat(request.cutoff[:10]).toordinal() - request.max_age_days
    last: dict[tuple[str, str], str] = {}
    for e, f, p in chosen:
        last[e, f] = max(last.get((e, f), ""), p)
    stale = []
    for entity in sorted(entities):
        for name in sorted(fields):
            day = last.get((entity, name))
            if day is None or date.fromisoformat(day).toordinal() < oldest:
                stale.append(f"{entity}:{name}")
    rows = tuple(chosen[key] for key in sorted(chosen))
    counts = {
        "selected": len(rows),
        "superseded": superseded,
        "excluded": dict(sorted(excluded.items())),
        "missing": len(due - set(chosen) - retracted),
        "retracted": len(retracted),
        "stale": tuple(stale),
    }
    return rows, counts, tuple(sorted(used))


def read_csv(raw: bytes) -> list[list[str]]:
    """Strict UTF-8 and strict quoting. A spreadsheet goes through the Drive parsers first."""
    require(len(raw) <= MAX_BYTES, "table_too_large")
    try:
        return list(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        raise ContractError("table_unreadable", "the table is not strict UTF-8 CSV") from None


def rows_digest(rows: Iterable[Observation]) -> str:
    return digest([[r.entity, r.field, r.period, r.value, r.unit, r.known_at] for r in rows])

"""What looks wrong in a delivery once it stands beside the history of its dataset (issues #36 and #37).

`tabular` sets a row aside when the row or its own file proves it wrong. The checks here only suspect: a jump by a
thousand can be a wrong unit or a merger. So no row is changed or removed. The delivery waits until a reviewer names
exactly the findings it is admitted with.
"""

from __future__ import annotations

import itertools
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from math import log10
from statistics import median
from typing import Final

from gefi_model.canonical import digest
from gefi_model.knowledge.tabular import Observation, TableRule

HOLDS: Final = (
    "scale_suspected",
    "corporate_action_suspected",
    "correction_breaks_order",
    "correction_breaks_total",
    "currency_not_in_origin",
    "period_irregular",
    "period_gap",
    "entity_missing",
    "field_missing",
    "delivery_stale",
)
"""Findings that a reviewer has to acknowledge."""

NOTES: Final = ("restated", "backfilled")
"""Ordinary events that later readers need to know. `backfilled` rows claim to be older than what was here first."""

JUMP = 1.5  # Powers of ten. Between the 32-fold jump here and the usual thousand there is room for uneven values.
NEAREST = 8
SPLITS = range(2, 21)
CADENCES = {"monthly": (28, 31), "quarterly": (89, 92), "yearly": (365, 366)}
Group = tuple[str, str]  # Entity and period.


@dataclass(frozen=True)
class Finding:
    code: str
    records: tuple[str, ...]
    """Records of the delivery, or the entity and field that are absent. For the owner of the data only."""


@dataclass(frozen=True)
class Inspection:
    findings: tuple[Finding, ...]
    compared_with: int
    """Values in the history. With 0, a delivery that is wrong as a whole looks right."""

    @property
    def holds(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.code in HOLDS)

    @property
    def digest(self) -> str | None:
        """What a reviewer names to admit the delivery. Null when nothing has to be acknowledged."""
        return digest([[f.code, list(f.records)] for f in self.holds]) if self.holds else None

    def counts(self) -> dict[str, int]:
        return {f.code: len(f.records) for f in self.findings}


def inspect(
    rows: Sequence[Observation],
    history: Iterable[Observation],
    rule: TableRule,
    *,
    received_at: str,
    max_age_days: int | None = None,
    origin_units: frozenset[str] | None = None,
) -> Inspection:
    """Compare checked rows with everything that is already admitted. The order of the rows does not matter."""
    past = list(history)
    found: dict[str, set[str]] = defaultdict(set)
    newest = _newest(past)
    latest = max((r.known_at for r in newest.values()), default="")
    for row in rows:
        before = newest.get(row.key)
        if before and row.known_at > before.known_at and row.value != before.value:
            found["restated"].add(row.record_id)
        if before is None and row.known_at < latest:
            found["backfilled"].add(row.record_id)
    _scale(rows, past, found)
    _splits(rows, past, rule, found)
    _corrections(rows, past, rule, found)
    _periods(rows, newest, found)
    _complete(rows, newest, found)
    periods = [r.period for r in rows]
    if max_age_days is not None and periods and _day(received_at[:10]) - _day(max(periods)) > max_age_days:
        found["delivery_stale"].add(max(periods))
    if origin_units is not None:
        found["currency_not_in_origin"].update(
            r.record_id for r in rows if re.fullmatch(r"[A-Z]{3}", r.unit) and r.unit not in origin_units
        )
    listed = tuple(Finding(code, tuple(sorted(found[code]))) for code in (*HOLDS, *NOTES) if found.get(code))
    return Inspection(listed, len(newest))


def _day(text: str) -> int:
    return date.fromisoformat(text).toordinal()


def _newest(rows: Iterable[Observation]) -> dict[tuple[str, str, str], Observation]:
    found: dict[tuple[str, str, str], Observation] = {}
    for row in rows:
        if row.key not in found or row.known_at > found[row.key].known_at:
            found[row.key] = row
    return found


def _size(row: Observation) -> float | None:
    amount = abs(Decimal(row.value or 0))
    return log10(amount) if amount else None


def _scale(rows: Sequence[Observation], past: list[Observation], found: dict[str, set[str]]) -> None:
    """All values of one unit, entity, period and moment jump the same way against the periods around them.

    History is the measure if there is any. Without it, the other periods of the same file are, from three on.
    """
    known: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    for source, least in ((past, 1), (rows, 3)):
        sizes: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
        for row in _newest(source).values():
            if (size := _size(row)) is not None:
                sizes[row.entity, row.field][row.period] = size
        for key, values in sizes.items():
            if key not in known and len(values) >= least:
                known[key] = values
    groups: dict[tuple[str, ...], list[tuple[str, float]]] = defaultdict(list)
    for row in rows:
        size, around = _size(row), known.get((row.entity, row.field))
        if size is None or not around:
            continue
        day = _day(row.period)
        near = sorted(around, key=lambda p: (abs(_day(p) - day), p))[:NEAREST]
        jump = size - median(around[p] for p in near)
        groups[row.entity, row.period, row.known_at, row.unit].append((row.record_id, jump))
    for members in groups.values():
        jumps = [jump for _, jump in members]
        if min(jumps) >= JUMP or max(jumps) <= -JUMP:
            found["scale_suspected"].update(record for record, _ in members)


def _splits(rows: Sequence[Observation], past: list[Observation], rule: TableRule, found: dict[str, set[str]]) -> None:
    """All prices of a day change by the same whole factor against the day before, as after a share split."""
    prices = {name for order in rule.orders for name in order.ascending}
    if not prices:
        return
    every = _newest([*past, *rows])
    days: dict[tuple[str, str], list[str]] = defaultdict(list)
    for entity, name, period in sorted(every):
        days[entity, name].append(period)
    before = {(e, n, b): a for (e, n), listed in days.items() for a, b in itertools.pairwise(listed)}
    groups: dict[tuple[str, str, str], list[tuple[str, Decimal]]] = defaultdict(list)
    for row in rows:
        last = before.get(row.key) if row.field in prices else None
        if last is None or _day(row.period) - _day(last) > 7:
            continue
        old, new = Decimal(every[row.entity, row.field, last].value or 0), Decimal(row.value or 0)
        if old > 0 and new > 0:
            groups[row.entity, row.period, row.known_at].append((row.record_id, max(old, new) / min(old, new)))
    for members in groups.values():
        for factor in SPLITS:
            if all(abs(ratio / factor - 1) <= Decimal("0.05") for _, ratio in members):
                found["corporate_action_suspected"].update(record for record, _ in members)


def _corrections(
    rows: Sequence[Observation], past: list[Observation], rule: TableRule, found: dict[str, set[str]]
) -> None:
    """Rules that hold in each file must also hold after a correction that repeats only some of the values.

    A row that comes late, but is dated before the newest one, stays in force for whatever was not reported since. So
    every later moment is checked as well. The new rows are not blamed for what was wrong without them.
    """
    if not rule.orders and not rule.totals:
        return
    groups: dict[Group, list[tuple[Observation, bool]]] = defaultdict(list)
    touched = {(r.entity, r.period) for r in rows}
    for source, is_new in ((past, False), (rows, True)):
        for row in source:
            if (row.entity, row.period) in touched:
                groups[row.entity, row.period].append((row, is_new))
    for members in groups.values():
        moments = sorted({r.known_at for r, _ in members})
        state: dict[str, str | None] = {}
        without: dict[str, str | None] = {}
        records: set[str] = set()
        for moment in moments:
            now = [(r, is_new) for r, is_new in members if r.known_at == moment]
            fresh = {r.record_id for r, is_new in now if is_new}
            state.update((r.field, r.value) for r, _ in now)
            without.update((r.field, r.value) for r, is_new in now if not is_new)
            records |= fresh
            if not records or moment == moments[0]:
                continue
            for code, hold in (("correction_breaks_order", _orders_hold), ("correction_breaks_total", _totals_hold)):
                if not hold(state, rule) and (fresh or hold(without, rule)):
                    found[code].update(fresh or records)


def _orders_hold(state: dict[str, str | None], rule: TableRule) -> bool:
    for order in rule.orders:
        values = [Decimal(v) for name in order.ascending if (v := state.get(name)) is not None]
        if values != sorted(values):
            return False
    return True


def _totals_hold(state: dict[str, str | None], rule: TableRule) -> bool:
    for total in rule.totals:
        whole, parts = state.get(total.total), [state.get(name) for name in total.parts]
        if whole is None or any(p is None for p in parts):
            continue
        with localcontext(prec=50):
            if sum((Decimal(p or 0) for p in parts), Decimal(0)) != Decimal(whole):
                return False
    return True


def _periods(
    rows: Sequence[Observation], newest: dict[tuple[str, str, str], Observation], found: dict[str, set[str]]
) -> None:
    """New periods follow the rhythm of the history: monthly, quarterly or yearly. Daily data has holidays, so it is
    left to the calendar of a view."""
    listed: dict[tuple[str, str], set[str]] = defaultdict(set)
    for entity, name, period in newest:
        listed[entity, name].add(period)
    records: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for row in rows:
        records[row.entity, row.field][row.period].add(row.record_id)
    for key, periods in records.items():
        old = sorted(_day(p) for p in listed.get(key, ()))
        steps = [b - a for a, b in itertools.pairwise(old)]
        cadence = next((c for c in CADENCES.values() if len(steps) >= 3 and c[0] <= median(steps) <= c[1]), None)
        if cadence is None:
            continue
        last = old[-1]
        for period in sorted(p for p in periods if _day(p) > last):
            day = _day(period)
            whole = max(1, round((day - last) / (sum(cadence) / 2)))
            if not cadence[0] * whole - 2 <= day - last <= cadence[1] * whole + 2:
                found["period_irregular"].update(periods[period])
            elif whole > 1:
                found["period_gap"].update(periods[period])
            last = day


def _complete(
    rows: Sequence[Observation], newest: dict[tuple[str, str, str], Observation], found: dict[str, set[str]]
) -> None:
    """Whoever reported the last period of the history is expected in the next one, with the same fields."""
    if not newest or not rows:
        return
    last, latest = max(p for _, _, p in newest), max(r.period for r in rows)
    if latest <= last:
        return  # A correction or a late row. It need not be whole.
    before = {(e, f) for e, f, p in newest if p == last and newest[e, f, p].value is not None}
    now = {(r.entity, r.field) for r in rows if r.period > last}
    entities = {e for e, _ in now}
    found["entity_missing"].update(e for e, _ in before if e not in entities)
    found["field_missing"].update(f"{e}:{f}" for e, f in before - now if e in entities)

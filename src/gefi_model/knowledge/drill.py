"""A drill for the checks of financial data (issue #36): invented tables, known defects, and what the checks find.

It also plants defects that no rule here can see, because a report without misses would hide the limits. The author of
the checks wrote the defects, so the result describes the code and qualifies no real data.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from hashlib import sha256
from typing import Any, get_args

from gefi_model.canonical import digest
from gefi_model.knowledge.policy import require
from gefi_model.knowledge.products import MEASURED, ProductKind, standard_table
from gefi_model.knowledge.quality import inspect
from gefi_model.knowledge.tabular import COLUMNS, Observation, TableRule, check_rows

Row = list[str]
Plant = Callable[[list[Row]], tuple[list[Row], set[int]]]
"""Takes the rows of one entity and period. Gives them back with the defect, and which of them are wrong."""

KINDS: tuple[ProductKind, ...] = get_args(ProductKind)
RECEIVED = "2026-06-01T00:00:00Z"
KNOWN, LATER = "2026-04-15T00:00:00Z", "2026-05-15T00:00:00Z"
RECORD, FIELD, PERIOD, VALUE, UNIT, KNOWN_AT = 0, 2, 3, 4, 5, 6


def _number(seed: int, *of: object) -> int:
    return int.from_bytes(sha256(repr((seed, of)).encode()).digest()[:4], "big")


def _values(kind: ProductKind, seed: int, group: int) -> dict[str, str]:
    def draw(name: str, low: int, high: int) -> int:
        return low + _number(seed, kind, group, name) % (high - low)

    if kind == "financial_statements":
        debts, equity = draw("debts", 100, 9_000), draw("equity", 100, 9_000)
        return {"assets": str(debts + equity), "liabilities": str(debts), "equity": str(equity),
                "net_income": str(draw("income", 1, 900))}  # fmt: skip
    if kind == "corporate_finance":
        parts = {f"{n}_cash_flow": draw(n, 1, 900) for n in ("operating", "investing", "financing")}
        return {"net_cash_flow": str(sum(parts.values())), **{n: str(v) for n, v in parts.items()}}
    if kind == "market_observations":
        low = draw("low", 10, 500)
        first, last = (low + draw(n, 1, 40) for n in ("open", "close"))
        return {"low": str(low), "open": str(first), "close": str(last), "high": str(max(first, last) + 5),
                "volume": str(draw("volume", 1, 9_000))}  # fmt: skip
    names = [f.name for f in standard_table(kind, currency="EUR").fields]
    return {n: str(Decimal(draw(n, 1, 900)) / 1_000) for n in names}


def _set(row: int, cell: int, value: str) -> Plant:
    def plant(rows: list[Row]) -> tuple[list[Row], set[int]]:
        rows[row][cell] = value
        return rows, {row}

    return plant


def _by_name(name: str, value: Callable[[str], str], later: bool = False) -> Plant:
    """Change one field, in place or as a correction that becomes known later."""

    def plant(rows: list[Row]) -> tuple[list[Row], set[int]]:
        at = next(i for i, r in enumerate(rows) if r[FIELD] == name)
        changed = [*rows[at]]
        changed[VALUE] = value(changed[VALUE])
        if not later:
            rows[at] = changed
            return rows, {at}
        changed[RECORD], changed[KNOWN_AT] = f"{changed[RECORD]}-late", LATER
        return [*rows, changed], {len(rows)}

    return plant


def _repeat(rows: list[Row]) -> tuple[list[Row], set[int]]:
    return [*rows, [*rows[0]]], {len(rows)}


def _contradict(rows: list[Row]) -> tuple[list[Row], set[int]]:
    other = [*rows[0]]
    other[RECORD], other[VALUE] = f"{other[RECORD]}-b", _plus(other[VALUE])
    return [*rows, other], {len(rows)}


def _thousands(rows: list[Row]) -> tuple[list[Row], set[int]]:
    for row in rows:
        row[VALUE] = str(Decimal(row[VALUE]) * 1_000)
    return rows, set(range(len(rows)))


def _correct(rows: list[Row]) -> tuple[list[Row], set[int]]:
    """A correction as it should be: everything again, with the time at which it became known. Nothing is wrong."""
    late = [[f"{r[RECORD]}-late", *r[1:KNOWN_AT], LATER, *r[KNOWN_AT + 1 :]] for r in rows]
    return [*rows, *late], set()


def _plus(value: str) -> str:
    return str(Decimal(value) + 100)


def plants(kind: ProductKind, rule: TableRule) -> dict[str, Plant]:
    """The defects that make sense for one kind of table."""
    found: dict[str, Plant] = {
        "other_unit": _set(0, UNIT, "USD"),
        "thousands_separator": _set(0, VALUE, "1,000"),
        "value_absent": _set(0, VALUE, ""),
        "impossible_date": _set(0, PERIOD, "2026-02-30"),
        "known_in_the_future": _set(0, KNOWN_AT, "2026-07-01T00:00:00Z"),
        "formula": _set(0, VALUE, "=1+1"),
        "row_repeated": _repeat,
        "two_values_at_once": _contradict,
        "all_values_in_thousands": _thousands,
        "whole_correction": _correct,
    }
    if kind in MEASURED:
        found["known_before_period"] = _set(0, KNOWN_AT, "2000-01-01T00:00:00Z")
    if rule.totals:
        found["part_does_not_add_up"] = _by_name(rule.totals[0].parts[0], _plus)
        found["only_the_total_corrected"] = _by_name(rule.totals[0].total, _plus, later=True)
    if rule.orders:
        found["close_above_high"] = _by_name("close", _plus)
        found["only_the_close_corrected"] = _by_name("close", _plus, later=True)
    return found


def drill(seed: int = 1, *, each: int = 5, clean: int = 40) -> dict[str, Any]:
    """Plant every defect `each` times in every kind of table, beside groups without one."""
    require(1 <= each <= 100 and 1 <= clean <= 1_000, "drill_size_invalid")
    tally: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"groups": 0, "wrong_rows": 0, "found": 0, "missed": 0, "good_rows_set_aside": 0, "reasons": set()}
    )
    tables = {}
    for kind in KINDS:
        rule, table = standard_table(kind, currency="EUR"), [list(COLUMNS)]
        planned: list[tuple[str, Plant | None]] = [("no_defect", None)] * clean
        planned += [(name, plant) for name, plant in plants(kind, rule).items() for _ in range(each)]
        units = {f.name: f.unit for f in rule.fields}
        placed: list[tuple[str, range, set[int]]] = []
        for group, (name, plant) in enumerate(planned):
            entity = f"entity-{group % 7}"
            period = f"{2025 - group // 28:04d}-{3 * (group // 7 % 4) + 3:02d}-28"
            known = KNOWN if kind in MEASURED or group % 2 else "2020-01-01T00:00:00Z"
            values = _values(kind, seed, group)
            rows = [[f"{group}-{f}", entity, f, period, v, units[f], known, "reported"] for f, v in values.items()]
            rows, wrong = plant(rows) if plant else (rows, set())
            start = len(table) + 1  # The checks count from the header, which is row 1.
            placed.append((name, range(start, start + len(rows)), {start + i for i in wrong}))
            table += rows
        aside = dict(check_rows(table, rule, received_at=RECEIVED).quarantined)
        for name, numbers, wrong in placed:
            entry, hit = tally[name], {n for n in numbers if n in aside}
            entry["groups"] += 1
            entry["wrong_rows"] += len(wrong)
            entry["found"] += len(wrong & hit)
            entry["missed"] += len(wrong - hit)
            entry["good_rows_set_aside"] += len(hit - wrong)
            entry["reasons"] |= {aside[n] for n in hit}
        tables[kind] = {"rows": len(table) - 1, "sha256": digest(table)}
    defects = {name: {**entry, "reasons": sorted(entry["reasons"])} for name, entry in sorted(tally.items())}
    return {
        "status": "simulated",
        "independent": False,
        "qualifies": False,
        "seed": seed,
        "tables": tables,
        "defects": defects,
        "not_seen_by_any_rule": [n for n, e in defects.items() if e["missed"]],
        "beside_history": beside_history(seed, each=each),
    }


# Deliveries beside a history. The table checks accept every one of them.

QUARTERS = tuple(f"{year}-{month}" for year in (2023, 2024, 2025) for month in ("03-31", "06-30", "09-30", "12-31"))
DAYS = tuple(f"2026-03-{day:02d}" for day in (2, 3, 4, 5, 6, 9, 10, 11, 12, 13))
Values = dict[str, Decimal]
Change = Callable[[Values], Values]


def _known(period: str, later: bool = False) -> str:
    return f"{period}T{'23' if later else '20'}:00:00Z"


def _observe(entity: str, period: str, values: Values, units: dict[str, str], later: bool = False) -> list[Observation]:
    return [
        Observation(
            record_id=f"{entity}-{period}-{name}{'-late' if later else ''}",
            entity=entity,
            field=name,
            period=period,
            value=format(value.normalize(), "f"),
            unit=units[name],
            known_at=_known(period, later),
        )
        for name, value in values.items()
    ]


def _series(kind: ProductKind, seed: int, entity: str, periods: tuple[str, ...]) -> dict[str, Values]:
    """Values that wander by at most 12 percent for statements and 2 percent for prices from one period to the next."""
    found, wide = {}, 12 if kind == "financial_statements" else 2
    levels = {n: 2_000 + _number(seed, entity, n) % 7_000 for n in ("debts", "equity", "income", "price", "volume")}
    for period in periods:
        for name in levels:
            levels[name] += levels[name] * (_number(seed, entity, name, period) % (2 * wide + 1) - wide) // 100
        if kind == "financial_statements":
            debts, equity = Decimal(levels["debts"]), Decimal(levels["equity"])
            found[period] = {"assets": debts + equity, "liabilities": debts, "equity": equity,
                             "net_income": Decimal(levels["income"])}  # fmt: skip
        else:
            price = Decimal(levels["price"])
            found[period] = {"low": price - 9, "open": price - 4, "close": price + 3, "high": price + 8,
                             "volume": Decimal(levels["volume"])}  # fmt: skip
    return found


def _times(factor: str, *names: str) -> Change:
    return lambda values: {n: v * Decimal(factor) if not names or n in names else v for n, v in values.items()}


def _only(name: str, change: Decimal) -> Change:
    return lambda values: {name: values[name] + change}


def beside_history(seed: int = 1, *, each: int = 5) -> dict[str, Any]:
    """The last period of a series arrives after the others, once correct and once with each defect."""
    split = {"low", "open", "close", "high"}
    statements: dict[str, tuple[Change, str | None]] = {
        "no_defect": (_times("1"), None),
        "all_in_thousands": (_times("0.001"), "scale_suspected"),
        "all_a_million_too_large": (_times("1000000"), "scale_suspected"),
        "growth_by_two_fifths": (_times("1.4"), None),
        "merger_forty_times_the_size": (_times("40"), None),
        "one_field_left_out": (lambda v: {n: x for n, x in v.items() if n != "net_income"}, "field_missing"),
        "other_currency_under_the_same_unit": (_times("1.1"), "currency"),
        "only_the_total_corrected": (_only("assets", Decimal(50)), "correction_breaks_total"),
    }
    prices: dict[str, tuple[Change, str | None]] = {
        "no_defect": (_times("1"), None),
        "split_one_to_four": (_times("0.25", *split), "corporate_action_suspected"),
        "prices_in_cents": (_times("100", *split), "scale_suspected"),
        "only_the_close_corrected": (_only("close", Decimal(500)), "correction_breaks_order"),
        "close_corrected_within_its_bounds": (_only("close", Decimal(-1)), None),
    }
    found: dict[str, Any] = {}
    plans: tuple[tuple[ProductKind, tuple[str, ...], dict[str, tuple[Change, str | None]]], ...] = (
        ("financial_statements", QUARTERS, statements),
        ("market_observations", DAYS, prices),
    )
    for kind, periods, planned in plans:
        rule = standard_table(kind, currency="EUR")
        units = {f.name: f.unit for f in rule.fields}
        for name, (change, expected) in planned.items():
            hits = alarms = 0
            for number in range(each):
                series, last = _series(kind, seed, f"entity-{number}", periods), periods[-1]
                correction = "corrected" in name
                past = periods if correction else periods[:-1]
                history = [r for p in past for r in _observe(f"entity-{number}", p, series[p], units)]
                rows = _observe(f"entity-{number}", last, change(series[last]), units, later=correction)
                holds = {f.code for f in inspect(rows, history, rule, received_at=RECEIVED).holds}
                hits += expected in holds
                alarms += bool(holds - {expected})
            found[f"{kind}:{name}"] = {
                "deliveries": each,
                "defect": expected is not None,
                "found": hits,
                "other_alarms": alarms,
            }
        whole = [
            r
            for p in periods
            for r in _observe("entity-0", p, _times("0.001")(_series(kind, seed, "entity-0", periods)[p]), units)
        ]
        first = inspect(whole, (), rule, received_at=RECEIVED)
        found[f"{kind}:first_delivery_all_in_thousands"] = {
            "deliveries": 1,
            "defect": True,
            "found": int(bool(first.holds)),
            "other_alarms": 0,
        }
    return {
        "deliveries": found,
        "not_seen": sorted(n for n, e in found.items() if e["defect"] and e["found"] < e["deliveries"]),
        "alarm_without_defect": sorted(n for n, e in found.items() if not e["defect"] and e["other_alarms"]),
    }

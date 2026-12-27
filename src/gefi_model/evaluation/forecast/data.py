"""Synthetic releases with publication times and revisions, and the one rule for what was known at a moment.

A row is `{series, period, value, published_at, vintage}`. The target is quarterly and its indicator is monthly.
Values are decimal text, or null for a release that said nothing.
"""

from __future__ import annotations

import random
import re
from datetime import datetime
from typing import Any

from ..canonical import EvalError

TARGET, INDICATOR = "target", "indicator"
Row = dict[str, Any]


def stamp(month_index: int, day: int, first_year: int = 2040) -> str:
    return f"{first_year + month_index // 12}-{month_index % 12 + 1:02d}-{day:02d}T00:00:00Z"


def quarter(index: int, first_year: int = 2040) -> str:
    return f"{first_year + index // 4}Q{index % 4 + 1}"


def quarter_index(period: str, first_year: int = 2040) -> int:
    return (int(period[:4]) - first_year) * 4 + int(period[5]) - 1


def months(period: str) -> list[str]:
    first = quarter_index(period) * 3
    return [stamp(first + i, 1)[:7] for i in range(3)]


def _text(hundredths: int) -> str:
    return f"{'-' if hundredths < 0 else ''}{abs(hundredths) // 100}.{abs(hundredths) % 100:02d}"


KINDS = ("linked", "unrelated", "zero", "break", "noisier", "persistent")


def generate(kind: str, seed: int, quarters: int) -> list[Row]:
    """`linked`: the indicator carries the target. `unrelated`: it does not, so a good result would be luck.
    `zero`: nothing is ever demanded. `break`: the relation turns around in the last quarter of the sample.
    `noisier`: the relation holds and its noise is eight times as large in the last quarter of the sample.
    `persistent`: the indicator carries the target, and what it misses goes on for quarters."""
    if kind not in KINDS:
        raise EvalError("dataset_kind_unknown", kind)
    rng = random.Random(f"{kind}:{seed}")  # noqa: S311 - reproducible synthetic data
    # The newer kinds draw from their own source, so that every older sample stays exactly as it was.
    extra = random.Random(f"{kind}:{seed}:extra")  # noqa: S311 - reproducible synthetic data
    rows: list[Row] = []
    level, held = 50, 0
    for q in range(quarters):
        level += rng.randint(-6, 6)
        seen = [level + rng.randint(-3, 3) for _ in range(3)]
        for m, value in enumerate(seen, q * 3):
            rows.append(_row(INDICATOR, stamp(m, 1)[:7], str(value), stamp(m + 1, 10), 1))
        slope = -7 if kind == "break" and q >= quarters - max(4, quarters // 4) else 7
        late = q >= quarters - max(4, quarters // 4)
        if kind == "persistent":
            held = 9 * held // 10 + extra.randint(-40, 40)
        elif kind == "noisier":
            held = extra.randint(-64, 64) if late else extra.randint(-8, 8)
        actual = {
            "noisier": 120 + 7 * sum(seen) // 3 + held,
            "persistent": 120 + 7 * sum(seen) // 3 + held,
            "linked": 120 + 7 * sum(seen) // 3 + rng.randint(-8, 8),
            "break": 120 + slope * sum(seen) // 3 + rng.randint(-8, 8),
            "unrelated": 300 + rng.randint(-90, 90),
            "zero": 0,
        }[kind]
        rows.append(_row(TARGET, quarter(q), _text(actual), stamp(q * 3 + 3, 20), 1))
        revised = 0 if kind == "zero" else actual + rng.randint(-15, 15)
        rows.append(_row(TARGET, quarter(q), _text(revised), stamp(q * 3 + 6, 20), 2))
    return rows


def _row(series: str, period: str, value: str | None, published: str, vintage: int) -> Row:
    return {"series": series, "period": period, "value": value, "published_at": published, "vintage": vintage}


_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_NUMBER = re.compile(r"-?[0-9]{1,18}(\.[0-9]{1,18})?")
_PERIOD = {TARGET: re.compile(r"[0-9]{4}Q[1-4]"), INDICATOR: re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")}


def _moment(value: object) -> bool:
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def check_rows(rows: list[Row]) -> None:
    """Before anything is compared. Publication times are ordered as text, which is right for one spelling only: a time
    in another zone or without a day would sort into the past and hand the future to a method."""
    held: dict[tuple[str, str], dict[int, str]] = {}
    for row in rows:
        if set(row) != {"series", "period", "value", "published_at", "vintage"} or row["series"] not in _PERIOD:
            raise EvalError("row_fields")
        name = f"{row['series']} {row['period']}"
        if not isinstance(row["period"], str) or not _PERIOD[row["series"]].fullmatch(row["period"]):
            raise EvalError("row_period_unreadable", name)
        if row["value"] is not None and not (isinstance(row["value"], str) and _NUMBER.fullmatch(row["value"])):
            raise EvalError("row_value_unreadable", name)
        if not _moment(row["published_at"]):
            raise EvalError("row_time_unreadable", f"{name}: UTC to the second")
        if type(row["vintage"]) is not int or row["vintage"] < 1:
            raise EvalError("row_vintage", name)
        vintages = held.setdefault((row["series"], row["period"]), {})
        if row["vintage"] in vintages:
            raise EvalError("row_duplicate", f"{name} vintage {row['vintage']}")
        vintages[row["vintage"]] = row["published_at"]
    for (series, period), vintages in held.items():
        times = [vintages[v] for v in sorted(vintages)]
        if times != sorted(times):
            raise EvalError("row_vintage_order", f"{series} {period}: a later vintage was published earlier")


def visible(rows: list[Row], origin: str) -> list[Row]:
    return [r for r in rows if r["published_at"] <= origin]


def as_of(rows: list[Row], origin: str) -> dict[tuple[str, str], str | None]:
    """The newest value of each period that was public at `origin`. Two values of one instant are refused."""
    newest: dict[tuple[str, str], Row] = {}
    for row in sorted(visible(rows, origin), key=lambda r: (r["published_at"], r["vintage"])):
        key = (row["series"], row["period"])
        held = newest.get(key)
        if held and held["published_at"] == row["published_at"] and held["value"] != row["value"]:
            raise EvalError("ambiguous_vintage", f"{key[0]} {key[1]}")
        newest[key] = row
    return {key: row["value"] for key, row in newest.items()}

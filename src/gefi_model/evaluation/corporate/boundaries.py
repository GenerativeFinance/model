"""Cases at and just past each published limit.

They are built in code because most need long lists. Expected values are written here by hand from the published
limits, never read from a kernel. The unselected mutation sweep showed that the first case set missed them.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

MAX = 2**63 - 1


def boundary_cases(base: list[dict[str, Any]]) -> list[dict[str, Any]]:
    named = {case["case_id"]: case for case in base}
    out: list[dict[str, Any]] = []

    def add(name: str, operation: str, value: Any, expected: Any, why: str) -> None:
        refused = isinstance(expected, str) and re.fullmatch(r"[A-Z_]+", expected) is not None
        wanted = expected if isinstance(expected, dict) else {"error" if refused else "$": expected}
        out.append(
            {
                "case_id": f"B{len(out) + 1:02d}-{name}",
                "topic": "boundary",
                "operation": operation,
                "convention": "aligned",
                "input": value,
                "expected": wanted,
                "derivation": why,
            }
        )

    def runway(**changes: Any) -> dict[str, Any]:
        value: dict[str, Any] = deepcopy(named["R01-exact-zero"]["input"])
        for key, item in changes.items():
            (value if key in value else value["cash"])[key] = item
        return value

    def hire(first: str, last: str | None, cost: str = "100", name: str = "h") -> dict[str, Any]:
        return {"id": name, "startDate": first, "endExclusive": last, "monthlyCostMinor": cost}

    accept = None
    # Horizon is January to March 2026; opening cash 30000 and payments 10000 a month.
    add("horizon-120", "runway", runway(horizonMonths=120, monthlyPaymentsMinor="0"), accept, "120 months is allowed.")
    add(
        "horizon-121", "runway", runway(horizonMonths=121, monthlyPaymentsMinor="0"), "INVALID_INTEGER", "One too many."
    )
    add("growth-limit", "runway", runway(growthPpm=1_000_000), accept, "+100% a month is the limit.")
    add("growth-over", "runway", runway(growthPpm=1_000_001), "INVALID_INTEGER", "One ppm over the limit.")
    add("shrink-over", "runway", runway(growthPpm=-1_000_001), "INVALID_INTEGER", "Receipts cannot fall by over 100%.")
    add("delay-limit", "runway", runway(collectionDelayDays=3660), accept, "3660 days is allowed.")
    add("delay-over", "runway", runway(collectionDelayDays=3661), "INVALID_INTEGER", "One day over.")
    add("max-age-limit", "runway", runway(maxAgeDays=3660), accept, "3660 days is allowed.")
    add("max-age-over", "runway", runway(maxAgeDays=3661), "INVALID_INTEGER", "One day over.")
    add(
        "observed-today",
        "runway",
        runway(sourceObservedOn="2026-01-01", maxAgeDays=0),
        {"dataFreshness.ageDays": 0, "dataFreshness.status": "fresh"},
        "Age 0 is not in the future, and 0 is a valid limit.",
    )
    add(
        "collection-on-horizon-end",
        "runway",
        runway(monthlyReceiptsMinor="7", collectionDelayDays=1),
        {"projection.pendingReceiptsMinor": "7", "projection.periods.2.inflowsMinor": "7"},
        "March receipts fall on 1 April, the exclusive end, so 7 stays pending.",
    )
    add(
        "no-growth-after-last-month",
        "runway",
        runway(horizonMonths=1, monthlyReceiptsMinor=str(MAX - 30_000), monthlyPaymentsMinor="0", growthPpm=1_000_000),
        {"projection.points.1.closingMinor": str(MAX)},
        "A one-month horizon never applies growth, so the largest amount is reached without overflow.",
    )
    last_year = {"startDate": "9999-12-01", "horizonMonths": 1, "sourceObservedOn": "9999-12-01"}
    add("year-10000", "runway", runway(**last_year), "DATE_RANGE", "The horizon would end in the year 10000.")
    first_year = {"startDate": "0001-01-01", "sourceObservedOn": "0001-01-01"}
    add("year-1", "runway", runway(**first_year), {"projection.endExclusive": "0001-04-01"}, "The first calendar year.")
    month_end = {"projection.zeroCashCrossing.status": "not_reached"}
    many = [hire("2026-01-01", None, "0", f"h{i}") for i in range(51)]
    add("hires-50", "runway", runway(hires=many[:50]), accept, "50 hires at zero cost are allowed.")
    add("hires-51", "runway", runway(hires=many), "HIRING_LIMIT", "One too many.")
    rounds = [{"id": f"f{i}", "date": "2026-01-01", "amountMinor": "1"} for i in range(101)]
    add(
        "funding-100",
        "runway",
        runway(funding=rounds[:100]),
        {"projection.points.1.closingMinor": "30100", **month_end},
        "100 rounds of 1 minor unit add exactly 100.",
    )
    add("funding-101", "runway", runway(funding=rounds), "FUNDING_LIMIT", "One too many.")
    add("hire-empty-range", "runway", runway(hires=[hire("2026-02-01", "2026-02-01")]), "HIRING_DATES", "Zero days.")
    add("hire-at-end", "runway", runway(hires=[hire("2026-04-01", "2026-05-01")]), "HIRING_DATES", "Starts at the end.")
    add("hire-before", "runway", runway(hires=[hire("2025-12-01", "2026-01-01")]), "HIRING_DATES", "Ends at the start.")
    add(
        "hire-one-day",
        "runway",
        runway(hires=[hire("2026-03-31", None, "3100")]),
        {"hiringCostByPeriodMinor": ["0", "0", "100"]},
        "One day of a 31-day month costs 3100/31 = 100.",
    )
    add(
        "hire-negative",
        "runway",
        runway(hires=[hire("2026-01-01", None, "-1")]),
        "NEGATIVE_DOMAIN",
        "Costs are not < 0.",
    )
    event = {"date": "2026-01-01", "amountMinor": "0", "currency": "USD"}
    events = [{"id": f"e{i}", **event} for i in range(10_001)]
    add("events-10000", "runway", runway(events=events[:10_000]), accept, "10,000 events are allowed.")
    add("events-10001", "runway", runway(events=events), "EVENT_LIMIT", "One too many.")
    add(
        "amount-largest",
        "runway",
        runway(openingCashMinor=str(MAX)),
        {"projection.points.3.closingMinor": str(MAX - 30_000)},
        "The largest signed 64-bit amount, less three payments of 10000.",
    )
    add("amount-too-large", "runway", runway(openingCashMinor=str(MAX + 1)), "AMOUNT_RANGE", "One over the range.")

    def working(first: str, last: str) -> dict[str, Any]:
        value: dict[str, Any] = deepcopy(named["W01-control-31-days"]["input"])
        return {**value, "startDate": first, "endExclusive": last}

    add("period-1-day", "working_capital", working("2026-01-01", "2026-01-02"), {"periodDays": 1}, "Shortest period.")
    add("period-366", "working_capital", working("2028-01-01", "2029-01-01"), {"periodDays": 366}, "A leap year.")
    add("period-367", "working_capital", working("2028-01-01", "2029-01-02"), "INVALID_INTEGER", "One day over.")

    def days(length: int) -> dict[str, Any]:
        return {"opening": "1", "closing": "1", "flow": "1", "days": length}

    finite = {"status": "finite", "denominator": "1"}
    add("ratio-1-day", "ratio", days(1), {**finite, "numerator": "1"}, "1 / (1 / 1) = 1 day.")
    add("ratio-366", "ratio", days(366), {**finite, "numerator": "366"}, "1 / (1 / 366) = 366 days.")
    add("ratio-0-days", "ratio", days(0), "INVALID_INTEGER", "No period.")
    add("ratio-367", "ratio", days(367), "INVALID_INTEGER", "One day over.")

    def collect(count: int, delay: int = 0, end: str = "2026-02-01") -> dict[str, Any]:
        return {
            "currency": "USD",
            "minorDigits": 2,
            "asOfDate": "2026-01-01",
            "endExclusive": end,
            "delayDays": delay,
            "invoices": [
                {"id": f"i{i}", "dueDate": "2026-01-01", "unpaidMinor": "1", "currency": "USD"} for i in range(count)
            ],
        }

    full = {"amountByStatusMinor.scheduled": "10000", "openingReceivablesMinor": "10000"}
    add("invoices-10000", "collections", collect(10_000), full, "10,000 invoices of 1 minor unit.")
    add("invoices-10001", "collections", collect(10_001), "INVOICE_LIMIT", "One too many.")
    add("collection-delay-limit", "collections", collect(1, 3660), {"amountByStatusMinor.deferred": "1"}, "Allowed.")
    add("collection-delay-over", "collections", collect(1, 3661), "INVALID_INTEGER", "One day over.")
    add("collection-empty", "collections", collect(1, 0, "2026-01-01"), "INVALID_HORIZON", "The window has no days.")
    late = collect(1)
    late["asOfDate"] = "2026-01-02"
    add(
        "due-yesterday",
        "collections",
        late,
        {"rows.0.ageDaysPastDue": 1, "rows.0.status": "overdue_unresolved"},
        "Due one day before the as-of date.",
    )

    flows = {k: "0" for k in named["W01-control-31-days"]["input"] if k.endswith("Minor")}
    rolling = []
    for i in range(121):
        year, month = 2026 + i // 12, i % 12 + 1
        after = f"{year + month // 12}-{month % 12 + 1:02d}-01"
        rolling.append({"startDate": f"{year}-{month:02d}-01", "endExclusive": after, **flows})
    zero = {"receivablesMinor": "5", "inventoryMinor": "0", "payablesMinor": "0"}
    head = {"currency": "USD", "minorDigits": 2, "opening": zero}
    add("periods-120", "forecast", {**head, "periods": rolling[:120]}, {"closing": zero}, "Balances carry unchanged.")
    add("periods-121", "forecast", {**head, "periods": rolling}, "PERIOD_LIMIT", "One too many.")
    add("periods-1", "forecast", {**head, "periods": rolling[:1]}, {"closing": zero}, "One period is allowed.")
    add("periods-0", "forecast", {**head, "periods": []}, "PERIOD_LIMIT", "A forecast needs a period.")

    def show(amount: str, digits: int, target: str | None = None) -> dict[str, Any]:
        value: dict[str, Any] = {"amountMinor": amount, "currency": "USD", "minorDigits": digits}
        return value if target is None else {**value, "displayCurrency": target}

    for name, amount, digits, text in (
        ("cents", "-5", 2, "USD -0.05"),
        ("one", "1", 2, "USD 0.01"),
        ("zero", "0", 2, "USD 0.00"),
        ("hundred", "100", 2, "USD 1.00"),
        ("whole-units", "1234", 0, "USD 1234"),
        ("six-digits", "1", 6, "USD 0.000001"),
    ):
        add(f"show-{name}", "format", show(amount, digits), text, "Shift the decimal point by the minor digits.")
    add("show-smallest", "format", show(str(-MAX - 1), 0), f"USD {-MAX - 1}", "The smallest signed 64-bit amount.")
    add("show-too-small", "format", show(str(-MAX - 2), 0), "AMOUNT_RANGE", "One below the range.")
    add("show-same", "format", show("100", 2, "USD"), "USD 1.00", "The same currency needs no conversion.")
    add("show-other", "format", show("100", 2, "EUR"), "FX_REQUIRED", "Another label is not a conversion.")
    add("show-seven", "format", show("1", 7), "INVALID_INTEGER", "Six minor digits at most.")
    return out

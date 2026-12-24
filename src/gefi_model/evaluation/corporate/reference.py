"""Independent reference for GF-M38 and GF-M49.

Written from the product's published conventions (platform/packages/calc/NUMERICAL-CONVENTIONS.md), not from either
kernel. It uses different methods on purpose: runway walks every calendar day, and working capital posts a double-entry
journal and reads balances from it. It imports no product code. If a product result differs, investigate: never edit
this file or a hand case to make a patch pass.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from typing import Any

VERSION = "gefi.model.corporate-reference.v1"
INT64 = 2**63
_AMOUNT = re.compile(r"0|-?[1-9][0-9]{0,18}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_EXACT = Context(prec=80, rounding=ROUND_HALF_EVEN)


class Refused(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def money(value: object) -> int:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        raise Refused("INVALID_AMOUNT")
    return bounded(int(value))


def bounded(value: int) -> int:
    if not -INT64 <= value < INT64:
        raise Refused("AMOUNT_RANGE")
    return value


def nonnegative(value: object) -> int:
    amount = money(value)
    if amount < 0:
        raise Refused("NEGATIVE_DOMAIN")
    return amount


def whole(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise Refused("INVALID_INTEGER")
    return value


def calendar(value: object) -> date:
    if not isinstance(value, str) or not _DAY.fullmatch(value):
        raise Refused("INVALID_DATE")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Refused("INVALID_DATE") from None


def nearest_even(numerator: int, denominator: int) -> int:
    """Round to a whole minor unit, ties to even. Decimal decides; the exact remainder proves the tie."""
    exact = Fraction(numerator, denominator)
    floor = exact.numerator // exact.denominator
    if exact - floor == Fraction(1, 2):
        return floor + floor % 2
    return int(_EXACT.divide(Decimal(numerator), Decimal(denominator)).quantize(Decimal(1), context=_EXACT))


def interpret_decimal(text: str, *, minor_digits: int, decimal_mark: str | None) -> dict[str, Any]:
    """Interpret typed money as minor units, or refuse. Never guesses, rounds or drops a digit.

    `decimal_mark` is "." or "," when the person's format is known, or None. Without it, text that is well formed in
    both formats with different meanings, such as "1,234", is ambiguous.
    """
    if decimal_mark not in (".", ",", None):
        raise ValueError("decimal_mark must be '.', ',' or None")
    readings: dict[str, Fraction] = {}
    for mark, group in ((".", ","), (",", ".")):
        shape = rf"(-?)([0-9]{{1,3}}(?:\{group}[0-9]{{3}})+|[0-9]+)(?:\{mark}([0-9]+))?"
        found = re.fullmatch(shape, text)
        if found and decimal_mark in (mark, None):
            sign, integral, part = found.groups()
            digits = integral.replace(group, "") + (part or "")
            readings[mark] = Fraction(int(sign + digits), 10 ** len(part or ""))
    values = set(readings.values())
    if not values:
        return {"status": "refused", "reason": "not_a_supported_amount", "minor": None}
    if len(values) > 1:
        return {"status": "ambiguous", "reason": "decimal_mark_required", "minor": None}
    units = values.pop() * 10**minor_digits
    if units.denominator != 1:
        return {"status": "refused", "reason": "more_precise_than_minor_unit", "minor": None}
    return {"status": "interpreted", "reason": None, "minor": str(bounded(int(units)))}


def _first_of_month(start: date, offset: int) -> date:
    total = start.year * 12 + start.month - 1 + offset
    if not 1 <= total // 12 <= 9999:
        raise Refused("DATE_RANGE")
    return date(total // 12, total % 12 + 1, 1)


def _closed(value: object, names: set[str], code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != names:
        raise Refused(code)
    return value


_CASH = {
    "currency",
    "minorDigits",
    "startDate",
    "horizonMonths",
    "openingCashMinor",
    "thresholdMinor",
    "monthlyReceiptsMinor",
    "monthlyPaymentsMinor",
    "growthPpm",
    "collectionDelayDays",
    "events",
}


def cash_path(config: dict[str, Any], extra: list[tuple[date, int]] | None = None) -> dict[str, Any]:
    """Walk each day of the horizon and record every day with a posting."""
    _closed(config, _CASH, "INPUT_FIELDS")
    currency = config["currency"]
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise Refused("INVALID_CURRENCY")
    whole(config["minorDigits"], 0, 6)
    start = calendar(config["startDate"])
    if start.day != 1:
        raise Refused("PERIOD_START_REQUIRED")
    months = whole(config["horizonMonths"], 1, 600)
    growth = whole(config["growthPpm"], -1_000_000, 1_000_000)
    delay = whole(config["collectionDelayDays"], 0, 3660)
    opening, threshold, receipts, payments = (
        nonnegative(config[k])
        for k in ("openingCashMinor", "thresholdMinor", "monthlyReceiptsMinor", "monthlyPaymentsMinor")
    )
    edges = [_first_of_month(start, i) for i in range(months + 1)]
    flows: dict[date, list[int]] = defaultdict(list)
    names: set[str] = set()
    if not isinstance(config["events"], list) or len(config["events"]) > 10_000:
        raise Refused("EVENT_LIMIT")
    for event in config["events"]:
        _closed(event, {"id", "date", "amountMinor", "currency"}, "EVENT_FIELDS")
        if (
            not isinstance(event["id"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", event["id"])
            or event["id"] in names
        ):
            raise Refused("EVENT_ID")
        names.add(event["id"])
        if event["currency"] != currency:
            raise Refused("CURRENCY_MISMATCH")
        when = calendar(event["date"])
        if not start <= when < edges[-1]:
            raise Refused("EVENT_OUTSIDE_HORIZON")
        flows[when].append(money(event["amountMinor"]))
    for when, value in extra or []:
        if not start <= when < edges[-1]:
            raise Refused("EVENT_OUTSIDE_HORIZON")
        flows[when].append(value)
    pending = 0
    for i in range(months):
        last = edges[i + 1] - timedelta(days=1)
        flows[last].append(-payments)
        collected = last + timedelta(days=delay)
        if collected < edges[-1]:
            flows[collected].append(receipts)
        else:
            pending = bounded(pending + receipts)
        if i + 1 < months:
            receipts = bounded(nearest_even(receipts * (1_000_000 + growth), 1_000_000))

    balance, today = opening, start
    points = [
        {
            "date": start.isoformat(),
            "kind": "opening",
            "openingMinor": str(opening),
            "inflowsMinor": "0",
            "outflowsMinor": "0",
            "closingMinor": str(opening),
        }
    ]
    month_rows, month_open, month_in, month_out = [], opening, 0, 0
    while today < edges[-1]:
        posted = flows.get(today)
        if posted is not None:
            inflow = bounded(sum(v for v in posted if v > 0))
            outflow = bounded(-sum(v for v in posted if v < 0))
            after = bounded(balance + inflow - outflow)
            points.append(
                {
                    "date": today.isoformat(),
                    "kind": "posting",
                    "openingMinor": str(balance),
                    "inflowsMinor": str(inflow),
                    "outflowsMinor": str(outflow),
                    "closingMinor": str(after),
                }
            )
            balance, month_in, month_out = after, month_in + inflow, month_out + outflow
        tomorrow = today + timedelta(days=1)
        if tomorrow.day == 1:
            month_rows.append(
                {
                    "startDate": today.replace(day=1).isoformat(),
                    "endExclusive": tomorrow.isoformat(),
                    "openingMinor": str(month_open),
                    "inflowsMinor": str(bounded(month_in)),
                    "outflowsMinor": str(bounded(month_out)),
                    "closingMinor": str(balance),
                }
            )
            month_open, month_in, month_out = balance, 0, 0
        today = tomorrow

    def first(limit: int, equal_counts: bool) -> dict[str, Any]:
        for i, point in enumerate(points):
            gap = int(point["closingMinor"]) - limit
            if gap < 0 or (equal_counts and gap == 0):
                return {"status": "observed", "date": point["date"], "pointIndex": i}
        return {"status": "not_reached", "date": None, "pointIndex": None}

    burn = bounded(payments - money(config["monthlyReceiptsMinor"]))
    static = (
        {"status": "finite", "numerator": str(opening), "denominator": str(burn), "unit": "months"}
        if burn > 0
        else {"status": "unbounded", "numerator": None, "denominator": None, "unit": "months"}
    )
    return {
        "currency": currency,
        "minorDigits": config["minorDigits"],
        "startDate": start.isoformat(),
        "endExclusive": edges[-1].isoformat(),
        "currentNetBurnMinor": str(burn),
        "staticRunway": static,
        "thresholdCrossing": first(threshold, False),
        "zeroCashCrossing": first(0, True),
        "points": points,
        "periods": month_rows,
        "pendingReceiptsMinor": str(pending),
        "reconciliationResidualMinor": "0",
    }


def runway(config: dict[str, Any]) -> dict[str, Any]:
    _closed(
        config,
        {"cash", "hires", "funding", "fundingScenarioId", "sourceObservedOn", "maxAgeDays", "stalePolicy"},
        "INPUT_FIELDS",
    )
    base = cash_path(config["cash"])
    start, end = calendar(base["startDate"]), calendar(base["endExclusive"])
    whole(config["cash"]["horizonMonths"], 1, 120)
    age = (start - calendar(config["sourceObservedOn"])).days
    if age < 0:
        raise Refused("FUTURE_OBSERVATION")
    limit = whole(config["maxAgeDays"], 0, 3660)
    if config["stalePolicy"] not in ("block", "allow_with_warning"):
        raise Refused("STALE_POLICY")
    stale = age > limit
    if stale and config["stalePolicy"] == "block":
        raise Refused("STALE_INPUT")
    for name, most, code in (("hires", 50, "HIRING_LIMIT"), ("funding", 100, "FUNDING_LIMIT")):
        if not isinstance(config[name], list) or len(config[name]) > most:
            raise Refused(code)
    extra: list[tuple[date, int]] = []
    charged = []
    names: set[str] = set()
    staff = []
    for hire in config["hires"]:
        _closed(hire, {"id", "startDate", "endExclusive", "monthlyCostMinor"}, "HIRING_FIELDS")
        if hire["id"] in names:
            raise Refused("HIRING_ID")
        names.add(hire["id"])
        first = calendar(hire["startDate"])
        last = end if hire["endExclusive"] is None else calendar(hire["endExclusive"])
        if first >= last or first >= end or last <= start:
            raise Refused("HIRING_DATES")
        staff.append((first, last, nonnegative(hire["monthlyCostMinor"])))
    for period in base["periods"]:
        a, b = calendar(period["startDate"]), calendar(period["endExclusive"])
        days = [a + timedelta(days=i) for i in range((b - a).days)]
        total = 0
        for first, last, cost in staff:
            employed = sum(first <= day < last for day in days)
            charge = nearest_even(cost * employed, len(days))
            total = bounded(total + charge)
            extra.append((days[-1], -charge))
        charged.append(str(total))
    names = set()
    for item in config["funding"]:
        _closed(item, {"id", "date", "amountMinor"}, "FUNDING_FIELDS")
        if item["id"] in names:
            raise Refused("FUNDING_ID")
        names.add(item["id"])
        value = money(item["amountMinor"])
        if value <= 0:
            raise Refused("FUNDING_AMOUNT")
        extra.append((calendar(item["date"]), value))
    return {
        "model": "GF-M38",
        "modelVersion": "runway-1.0.0",
        "experimentStatus": "not_run",
        "fundingScenarioId": config["fundingScenarioId"],
        "dataFreshness": {
            "ageDays": age,
            "maxAgeDays": limit,
            "sourceObservedOn": config["sourceObservedOn"],
            "status": "stale" if stale else "fresh",
        },
        "hiringCostByPeriodMinor": charged,
        "warnings": ["stale_source_observation"] if stale else [],
        "projection": cash_path(config["cash"], extra),
    }


def _days_ratio(value: Fraction) -> dict[str, Any]:
    return {
        "status": "finite",
        "numerator": str(value.numerator),
        "denominator": str(value.denominator),
        "unit": "days",
    }


def _no_ratio(status: str, reason: str) -> dict[str, Any]:
    return {"status": status, "reason": reason, "numerator": None, "denominator": None, "unit": "days"}


def ratio(opening: object, closing: object, flow: object, days: object) -> dict[str, Any]:
    """Average balance divided by average daily flow, in days."""
    length = whole(days, 1, 366)
    seen = [None if v is None else nonnegative(v) for v in (opening, closing, flow)]
    if None in seen:
        return _no_ratio("unavailable", "missing_observation")
    a, b, f = [v for v in seen if v is not None]
    if f == 0:
        return _no_ratio("undefined", "zero_denominator")
    return _days_ratio(Fraction(a + b, 2) / Fraction(f, length))


FLOWS = (
    "creditSalesMinor",
    "collectionsMinor",
    "receivableWriteoffsMinor",
    "inventoryPurchasesMinor",
    "costOfSalesMinor",
    "inventoryWritedownsMinor",
    "creditPurchasesMinor",
    "supplierPaymentsMinor",
)
BALANCES = ("receivablesMinor", "inventoryMinor", "payablesMinor")


def working_capital(config: dict[str, Any]) -> dict[str, Any]:
    """Post each flow as a balanced journal entry, then read every figure from the ledger accounts."""
    _closed(config, {"currency", "minorDigits", "startDate", "endExclusive", "opening", *FLOWS}, "INPUT_FIELDS")
    if not isinstance(config["currency"], str) or not re.fullmatch(r"[A-Z]{3}", config["currency"]):
        raise Refused("INVALID_CURRENCY")
    whole(config["minorDigits"], 0, 6)
    start, end = calendar(config["startDate"]), calendar(config["endExclusive"])
    days = whole((end - start).days, 1, 366)
    _closed(config["opening"], set(BALANCES), "INPUT_FIELDS")
    for source, names in ((config, FLOWS), (config["opening"], BALANCES)):
        if any(source[name] is None for name in names):
            raise Refused("MISSING_OBSERVATION")
    flow = {name: nonnegative(config[name]) for name in FLOWS}
    first = {name: nonnegative(config["opening"][name]) for name in BALANCES}
    if flow["creditPurchasesMinor"] > flow["inventoryPurchasesMinor"]:
        raise Refused("CREDIT_PURCHASES_EXCEED_TOTAL")
    # Debit-positive ledger: receivables, inventory, payables, cash and earnings.
    ledger = {
        "ar": first["receivablesMinor"],
        "inv": first["inventoryMinor"],
        "ap": -first["payablesMinor"],
        "cash": 0,
        "pnl": 0,
    }

    def post(debit: str, credit: str, amount: int) -> None:
        ledger[debit] += amount
        ledger[credit] -= amount

    post("ar", "pnl", flow["creditSalesMinor"])
    post("cash", "ar", flow["collectionsMinor"])
    post("pnl", "ar", flow["receivableWriteoffsMinor"])
    post("inv", "ap", flow["creditPurchasesMinor"])
    post("inv", "cash", flow["inventoryPurchasesMinor"] - flow["creditPurchasesMinor"])
    post("pnl", "inv", flow["costOfSalesMinor"])
    post("pnl", "inv", flow["inventoryWritedownsMinor"])
    post("ap", "cash", flow["supplierPaymentsMinor"])
    ar, inv, ap = bounded(ledger["ar"]), bounded(ledger["inv"]), bounded(-ledger["ap"])
    if ar < 0 or inv < 0 or ap < 0:
        raise Refused("NEGATIVE_CLOSING_BALANCE")
    parts = {
        "dso": ratio(str(first["receivablesMinor"]), str(ar), str(flow["creditSalesMinor"]), days),
        "dio": ratio(str(first["inventoryMinor"]), str(inv), str(flow["costOfSalesMinor"]), days),
        "dpo": ratio(str(first["payablesMinor"]), str(ap), str(flow["creditPurchasesMinor"]), days),
    }
    if all(r["status"] == "finite" for r in parts.values()):
        value = {k: Fraction(int(r["numerator"]), int(r["denominator"])) for k, r in parts.items()}
        cycle = _days_ratio(value["dso"] + value["dio"] - value["dpo"])
    else:
        cycle = _no_ratio("undefined", "component_undefined")
    before = bounded(first["receivablesMinor"] + first["inventoryMinor"] - first["payablesMinor"])
    after = bounded(ar + inv - ap)
    change, cash, income = bounded(after - before), bounded(ledger["cash"]), bounded(-ledger["pnl"])
    return {
        "model": "GF-M49",
        "modelVersion": "working-capital-1.0.0",
        "experimentStatus": "not_run",
        "currency": config["currency"],
        "minorDigits": config["minorDigits"],
        "startDate": start.isoformat(),
        "endExclusive": end.isoformat(),
        "periodDays": days,
        "closing": {"receivablesMinor": str(ar), "inventoryMinor": str(inv), "payablesMinor": str(ap)},
        "ratios": {**parts, "cashConversionCycle": cycle},
        "openingWorkingCapitalMinor": str(before),
        "closingWorkingCapitalMinor": str(after),
        "changeWorkingCapitalMinor": str(change),
        "workingCapitalCashEffectMinor": str(-change),
        "cashGeneratedMinor": str(cash),
        "operatingIncomeBeforeOtherExpensesMinor": str(income),
        "fundingGapLevelMinor": str(max(after, 0)),
        "incrementalFundingNeedMinor": str(max(change, 0)),
        "reconciliationResidualMinor": str(cash - income + change),
        "cashEvent": {
            "date": (end - timedelta(days=1)).isoformat(),
            "amountMinor": str(cash),
            "currency": config["currency"],
        },
    }


def collections(config: dict[str, Any]) -> dict[str, Any]:
    _closed(config, {"currency", "minorDigits", "asOfDate", "endExclusive", "delayDays", "invoices"}, "INPUT_FIELDS")
    start, end = calendar(config["asOfDate"]), calendar(config["endExclusive"])
    if end <= start:
        raise Refused("INVALID_HORIZON")
    delay = whole(config["delayDays"], 0, 3660)
    if not isinstance(config["invoices"], list) or len(config["invoices"]) > 10_000:
        raise Refused("INVOICE_LIMIT")
    buckets = dict.fromkeys(("scheduled", "deferred", "overdue_unresolved", "missing_due_date", "settled"), 0)
    rows, names, total = [], set(), 0
    for item in config["invoices"]:
        _closed(item, {"id", "dueDate", "unpaidMinor", "currency"}, "INVOICE_FIELDS")
        if item["id"] in names:
            raise Refused("INVOICE_ID")
        names.add(item["id"])
        if item["currency"] != config["currency"]:
            raise Refused("CURRENCY_MISMATCH")
        unpaid = nonnegative(item["unpaidMinor"])
        total = bounded(total + unpaid)
        due = None if item["dueDate"] is None else calendar(item["dueDate"])
        expected = None if due is None else date.fromordinal(due.toordinal() + delay)
        if unpaid == 0:
            bucket = "settled"
        elif expected is None:
            bucket = "missing_due_date"
        elif expected < start:
            bucket = "overdue_unresolved"
        elif expected < end:
            bucket = "scheduled"
        else:
            bucket = "deferred"
        buckets[bucket] = bounded(buckets[bucket] + unpaid)
        rows.append(
            {
                "id": item["id"],
                "status": bucket,
                "unpaidMinor": str(unpaid),
                "collectionDate": expected.isoformat() if expected and bucket == "scheduled" else None,
                "assumedCollectionDate": expected.isoformat() if expected else None,
                "ageDaysPastDue": None if due is None else max(start.toordinal() - due.toordinal(), 0),
            }
        )
    return {
        "experimentStatus": "not_run",
        "rows": rows,
        "amountByStatusMinor": {k: str(v) for k, v in buckets.items()},
        "openingReceivablesMinor": str(total),
        "ageingReconciliationResidualMinor": str(total - sum(buckets.values())),
    }


def forecast(config: dict[str, Any]) -> dict[str, Any]:
    _closed(config, {"currency", "minorDigits", "opening", "periods"}, "INPUT_FIELDS")
    opening, rows, expected_start = config["opening"], [], None
    if not isinstance(config["periods"], list) or not 1 <= len(config["periods"]) <= 120:
        raise Refused("PERIOD_LIMIT")
    for period in config["periods"]:
        _closed(period, {"startDate", "endExclusive", *FLOWS}, "INPUT_FIELDS")
        if expected_start not in (None, period["startDate"]):
            raise Refused("NONCONTIGUOUS_PERIODS")
        row = working_capital(
            {**period, "currency": config["currency"], "minorDigits": config["minorDigits"], "opening": opening}
        )
        rows.append(row)
        opening, expected_start = row["closing"], period["endExclusive"]
    return {
        "model": "GF-M49",
        "modelVersion": "working-capital-1.0.0",
        "experimentStatus": "not_run",
        "periods": rows,
        "closing": opening,
    }


def display(value: dict[str, Any]) -> str:
    """Format minor units exactly, through Decimal scaling instead of string slicing. No currency conversion."""
    amount, digits = money(value["amountMinor"]), whole(value["minorDigits"], 0, 6)
    if not isinstance(value["currency"], str) or not re.fullmatch(r"[A-Z]{3}", value["currency"]):
        raise Refused("INVALID_CURRENCY")
    if value.get("displayCurrency") not in (None, value["currency"]):
        raise Refused("FX_REQUIRED")
    return f"{value['currency']} {Decimal(amount).scaleb(-digits, context=_EXACT):.{digits}f}"


OPERATIONS: dict[str, Callable[[Any], Any]] = {
    "format": display,
    "runway": runway,
    "working_capital": working_capital,
    "collections": collections,
    "forecast": forecast,
    "ratio": lambda a: ratio(a["opening"], a["closing"], a["flow"], a["days"]),
}


def answer(operation: str, value: Any) -> dict[str, Any]:
    try:
        return {"value": OPERATIONS[operation](value)}
    except Refused as error:
        return {"error": error.code}

"""Second, independent derivation of GF-M31, GF-M32, GF-M38 and GF-M49 from the published documents only.

Method: account-level closed forms. A balance at day t is the opening balance plus the sum of all dated flows up to t.
Integers and exact fractions only. Document names used below:
CONV = NUMERICAL-CONVENTIONS.md, RUN = runway-1.0.0.json, STA = startup-1.0.0.json, VAL = vc-valuation-1.0.0.json,
ACC = working-capital-accounting-1.0.0.json, SCH = working-capital-schedule-1.0.0.json,
WCR = working-capital-forecast-research.md.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from fractions import Fraction
from itertools import accumulate, pairwise
from typing import Any

Json = dict[str, Any]
Flow = tuple[date, int]

LOW, HIGH = -(2**63), 2**63 - 1
MILLION = 1_000_000
EVENT_LIMIT = 10_000
NO_CROSSING: Json = {"status": "not_reached", "date": None, "pointIndex": None}
STATUSES = ("scheduled", "deferred", "overdue_unresolved", "missing_due_date", "settled")
FLOW_FIELDS = (
    "creditSalesMinor",
    "collectionsMinor",
    "receivableWriteoffsMinor",
    "inventoryPurchasesMinor",
    "costOfSalesMinor",
    "inventoryWritedownsMinor",
    "creditPurchasesMinor",
    "supplierPaymentsMinor",
)
BALANCE_FIELDS = ("receivablesMinor", "inventoryMinor", "payablesMinor")


class Refused(ValueError):
    """The input is refused. `code` is the stable reason."""

    def __init__(self, code: str, field: str = "input") -> None:
        super().__init__(f"{code}: {field}")
        self.code = code
        self.field = field


# --- Reading the input ------------------------------------------------------------------------------------------


def _record(value: object, fields: Iterable[str], where: str) -> Json:
    """CONV "Failures": missing and unknown fields fail."""
    if not isinstance(value, dict) or set(value) != set(fields):
        raise Refused("INPUT_FIELDS", where)
    return value


def _items(value: object, most: int, where: str) -> list[Any]:
    """Input schemas: a list with a maximum length."""
    if not isinstance(value, list):
        raise Refused("INPUT_FIELDS", where)
    if len(value) > most:
        raise Refused("EVENT_LIMIT", where)
    return value


def _money(value: object, where: str, *, signed: bool = False) -> int:
    """CONV "Money": canonical integer string, signed 64 bits, and nonnegative unless a signed amount is allowed."""
    if not isinstance(value, str) or not re.fullmatch(r"0|-?[1-9][0-9]*", value):
        raise Refused("INVALID_AMOUNT", where)
    if len(value) > 20 or not LOW <= int(value) <= HIGH:
        raise Refused("AMOUNT_RANGE", where)
    if not signed and value.startswith("-"):
        raise Refused("NEGATIVE_DOMAIN", where)
    return int(value)


def _positive_money(value: object, where: str) -> int:
    """RUN, STA and VAL patterns: funding and investment amounts start with 1-9."""
    amount = _money(value, where)
    if amount == 0:
        raise Refused("INVALID_AMOUNT", where)
    return amount


def _observed(value: object, where: str) -> int:
    """ACC "missingValues": a null flow or balance is a missing observation."""
    if value is None:
        raise Refused("MISSING_OBSERVATION", where)
    return _money(value, where)


def _whole(value: object, low: int, high: int, where: str) -> int:
    """Input schemas: a bounded integer. A boolean is not an integer."""
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused("INVALID_INTEGER", where)
    return value


def _day(value: object, where: str) -> date:
    """CONV "Time": strict real Gregorian YYYY-MM-DD."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise Refused("INVALID_DATE", where)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Refused("INVALID_DATE", where) from None


def _currency(value: object, where: str) -> str:
    """CONV "Currency": three uppercase letters."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise Refused("INVALID_CURRENCY", where)
    return value


def _same_currency(value: object, expected: str, where: str) -> None:
    """CONV "Currency": event currencies must match, no FX."""
    if _currency(value, where) != expected:
        raise Refused("FX_REQUIRED", where)


def _name(value: object, length: int, where: str) -> str:
    """Input schemas: identifier pattern."""
    if not isinstance(value, str) or not re.fullmatch(rf"[A-Za-z0-9_-]{{1,{length}}}", value):
        raise Refused("INVALID_ID", where)
    return value


def _unique(names: Sequence[str], where: str) -> None:
    """CONV "Other dated flows": unique IDs."""
    if len(set(names)) != len(names):
        raise Refused("DUPLICATE_ID", where)


def _choice(value: object, allowed: Sequence[str], where: str) -> str:
    """Input schemas: enum and const fields."""
    if not isinstance(value, str) or value not in allowed:
        raise Refused("UNSUPPORTED_POLICY", where)
    return value


# --- Arithmetic -------------------------------------------------------------------------------------------------


def _even(value: Fraction) -> int:
    """CONV "Precision": nearest integer, a tie goes to the even neighbour."""
    whole, rest = divmod(value.numerator, value.denominator)
    twice = 2 * rest
    return whole + int(twice > value.denominator or (twice == value.denominator and whole % 2 == 1))


def _text(amount: int, where: str = "result") -> str:
    """CONV "Arithmetic": every reported amount must fit signed 64 bits."""
    if not LOW <= amount <= HIGH:
        raise Refused("AMOUNT_RANGE", where)
    return str(amount)


def _ratio(value: Fraction) -> Json:
    """Exact rational in lowest terms with a positive denominator."""
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


def _shift(day: date, days: int) -> date:
    """CONV "Time": calendar days without business-day adjustment; a year above 9999 is refused."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        raise Refused("INVALID_DATE", "year") from None


def _month_starts(start: date, months: int) -> list[date]:
    """CONV "Time": the first days of `months` whole months, then the exclusive end."""
    if start.day != 1:
        raise Refused("INVALID_DATE", "startDate")
    first = start.year * 12 + start.month - 1
    if (first + months) // 12 > 9999:
        raise Refused("INVALID_DATE", "horizon")
    return [date(k // 12, k % 12 + 1, 1) for k in range(first, first + months + 1)]


# --- The cash account -------------------------------------------------------------------------------------------


class _Account:
    """Cash account. Balance through day t = opening + sum of flows dated up to and including t."""

    def __init__(self, opening: int, flows: Iterable[Flow]) -> None:
        self.opening = opening
        self.flows = sorted(flows)
        self.days = [day.toordinal() for day, _ in self.flows]
        self.net = [0, *accumulate(amount for _, amount in self.flows)]
        self.received = [0, *accumulate(max(amount, 0) for _, amount in self.flows)]

    def through(self, day: date) -> int:
        """Balance after all flows of `day`."""
        return self.opening + self.net[bisect_right(self.days, day.toordinal())]

    def span(self, after: int, last: int) -> Json:
        """Opening, gross inflows, gross outflows and closing over the days (after, last], given as day numbers."""
        low, high = bisect_right(self.days, after), bisect_right(self.days, last)
        inflow = self.received[high] - self.received[low]
        opening, closing = self.opening + self.net[low], self.opening + self.net[high]
        return {
            "openingMinor": _text(opening),
            "inflowsMinor": _text(inflow),
            "outflowsMinor": _text(opening + inflow - closing),
            "closingMinor": _text(closing),
        }


def _crossing(balances: list[tuple[date, int]], limit: int) -> Json:
    """CONV "Projected threshold": the first point with cash below `limit`."""
    for index, (day, balance) in enumerate(balances):
        if balance < limit:
            return {"status": "observed", "date": day.isoformat(), "pointIndex": index}
    return dict(NO_CROSSING)


def _projection(
    head: Json, starts: list[date], opening: int, threshold: int, burn: int, flows: list[Flow], pending: int
) -> tuple[Json, _Account, int]:
    """CONV "Series", "Static runway" and "Projected threshold". Also returns the account and its lowest point."""
    account = _Account(opening, flows)
    month_ends = [_shift(following, -1) for following in starts[1:]]
    day_before = starts[0].toordinal() - 1
    dates = sorted({day for day, _ in flows} | set(month_ends))
    balances = [(starts[0], opening)] + [(day, account.through(day)) for day in dates]
    points: list[Json] = [
        {
            "date": starts[0].isoformat(),
            "kind": "opening",
            "openingMinor": _text(opening),
            "inflowsMinor": "0",
            "outflowsMinor": "0",
            "closingMinor": _text(opening),
        }
    ]
    edges = [day_before, *(day.toordinal() for day in dates)]
    for day, after in zip(dates, edges, strict=False):
        points.append({"date": day.isoformat(), "kind": "posting", **account.span(after, day.toordinal())})
    periods = [
        {
            "startDate": start.isoformat(),
            "endExclusive": following.isoformat(),
            **account.span(start.toordinal() - 1, following.toordinal() - 1),
        }
        for start, following in pairwise(starts)
    ]
    static: Json = {"status": "unbounded", "numerator": None, "denominator": None, "unit": "months"}
    if burn > 0:
        static = {"status": "finite", **_ratio(Fraction(opening, burn)), "unit": "months"}
    projection = {
        "numericsVersion": "cashflow-1.0.0",
        "method": "deterministic_calendar_cash",
        **head,
        "startDate": starts[0].isoformat(),
        "endExclusive": starts[-1].isoformat(),
        "currentNetBurnMinor": _text(burn),
        "staticRunway": static,
        "thresholdCrossing": _crossing(balances, threshold),
        "zeroCashCrossing": _crossing(balances, 1),  # whole minor units: at most zero is the same as below one
        "points": points,
        "periods": periods,
        "pendingReceiptsMinor": _text(pending),
        "reconciliationResidualMinor": str(account.through(dates[-1]) - opening - sum(a for _, a in flows)),
    }
    return projection, account, min(balance for _, balance in balances)


# --- Rules shared by GF-M38 and GF-M31 --------------------------------------------------------------------------


def _freshness(config: Json, start: date) -> tuple[Json, list[str]]:
    """RUN "policy": stale means ageDays > maxAgeDays. Block refuses, allow_with_warning keeps a warning."""
    observed = _day(config["sourceObservedOn"], "sourceObservedOn")
    most = _whole(config["maxAgeDays"], 0, 3660, "maxAgeDays")
    policy = _choice(config["stalePolicy"], ("block", "allow_with_warning"), "stalePolicy")
    age = (start - observed).days
    if age < 0:
        raise Refused("INVALID_DATE", "sourceObservedOn")
    stale = age > most
    if stale and policy == "block":
        raise Refused("STALE_SOURCE", "sourceObservedOn")
    status = "stale" if stale else "fresh"
    report = {"ageDays": age, "maxAgeDays": most, "sourceObservedOn": observed.isoformat(), "status": status}
    return report, ["stale_source_observation"] if stale else []


def _hiring(value: object, starts: list[date]) -> tuple[list[int], int]:
    """RUN "rounding": per hire and month, half-even of cost * days employed / days in month.

    Returns the cost per month and the number of hire-month entries. A null end is the horizon end.
    """
    months = list(pairwise(starts))
    totals = [0] * len(months)
    names, entries = [], 0
    for item in _items(value, 50, "hires"):
        hire = _record(item, ("id", "startDate", "endExclusive", "monthlyCostMinor"), "hires")
        names.append(_name(hire["id"], 64, "hires.id"))
        begin = _day(hire["startDate"], "hires.startDate")
        end = starts[-1] if hire["endExclusive"] is None else _day(hire["endExclusive"], "hires.endExclusive")
        cost = _money(hire["monthlyCostMinor"], "hires.monthlyCostMinor")
        if end <= begin:
            raise Refused("INVALID_DATE", "hires.endExclusive")
        if begin >= starts[-1] or end <= starts[0]:
            raise Refused("EVENT_OUTSIDE_HORIZON", "hires")
        for index, (first, following) in enumerate(months):
            days = (min(end, following) - max(begin, first)).days
            if days > 0:
                totals[index] += _even(Fraction(cost * days, (following - first).days))
                entries += 1
    _unique(names, "hires.id")
    return totals, entries


def _inside(day: date, starts: list[date], where: str) -> date:
    """CONV "Other dated flows": a date outside [start, endExclusive) is rejected."""
    if not starts[0] <= day < starts[-1]:
        raise Refused("EVENT_OUTSIDE_HORIZON", where)
    return day


def _funding(value: object, starts: list[date]) -> list[Flow]:
    """RUN input schema: dated positive funding in the declared currency."""
    names, flows = [], []
    for item in _items(value, 100, "funding"):
        entry = _record(item, ("id", "date", "amountMinor"), "funding")
        names.append(_name(entry["id"], 64, "funding.id"))
        day = _inside(_day(entry["date"], "funding.date"), starts, "funding.date")
        flows.append((day, _positive_money(entry["amountMinor"], "funding.amountMinor")))
    _unique(names, "funding.id")
    return flows


def _head(config: Json) -> Json:
    """CONV "Currency": the declared currency and exponent."""
    return {
        "currency": _currency(config["currency"], "currency"),
        "minorDigits": _whole(config["minorDigits"], 0, 6, "minorDigits"),
    }


# --- GF-M38 -----------------------------------------------------------------------------------------------------


def runway(config: Json) -> Json:
    """RUN and CONV: recurring cash, dated events, hires and funding on one cash account."""
    config = _record(
        config,
        ("cash", "hires", "funding", "fundingScenarioId", "sourceObservedOn", "maxAgeDays", "stalePolicy"),
        "input",
    )
    cash = _record(
        config["cash"],
        (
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
        ),
        "cash",
    )
    head = _head(cash)
    starts = _month_starts(_day(cash["startDate"], "startDate"), _whole(cash["horizonMonths"], 1, 120, "horizonMonths"))
    opening = _money(cash["openingCashMinor"], "openingCashMinor")
    threshold = _money(cash["thresholdMinor"], "thresholdMinor")
    receipts = _money(cash["monthlyReceiptsMinor"], "monthlyReceiptsMinor")
    payments = _money(cash["monthlyPaymentsMinor"], "monthlyPaymentsMinor")
    factor = Fraction(MILLION + _whole(cash["growthPpm"], -MILLION, MILLION, "growthPpm"), MILLION)
    delay = _whole(cash["collectionDelayDays"], 0, 3660, "collectionDelayDays")
    names, flows = [], []
    for item in _items(cash["events"], EVENT_LIMIT, "events"):
        event = _record(item, ("id", "currency", "date", "amountMinor"), "events")
        names.append(_name(event["id"], 128, "events.id"))
        _same_currency(event["currency"], head["currency"], "events.currency")
        day = _inside(_day(event["date"], "events.date"), starts, "events.date")
        flows.append((day, _money(event["amountMinor"], "events.amountMinor", signed=True)))
    _unique(names, "events.id")
    flows += _funding(config["funding"], starts)
    scenario = _name(config["fundingScenarioId"], 64, "fundingScenarioId")
    freshness, warnings = _freshness(config, starts[0])
    hiring, entries = _hiring(config["hires"], starts)
    if len(flows) + entries > EVENT_LIMIT:
        raise Refused("EVENT_LIMIT", "events")
    pending, accrued = 0, receipts
    for index, following in enumerate(starts[1:]):
        last = _shift(following, -1)
        # CONV "Precision": each month grows from the rounded month before it; month one is the base.
        accrued = receipts if index == 0 else _even(accrued * factor)
        _text(accrued, "monthlyReceiptsMinor")
        collected = _shift(last, delay)
        if collected < starts[-1]:
            flows.append((collected, accrued))
        else:
            pending += accrued
        flows += [(last, -payments), (last, -hiring[index])]
    projection, _, _ = _projection(head, starts, opening, threshold, payments - receipts, flows, pending)
    return {
        "model": "GF-M38",
        "modelVersion": "runway-1.0.0",
        "experimentStatus": "not_run",
        "assurance": "unsupported_complete_workload",
        "fundingScenarioId": scenario,
        "staticRunwayBasis": "base_recurring_inputs_excludes_hiring_and_funding",
        "dataFreshness": freshness,
        "hiringCostByPeriodMinor": [_text(cost) for cost in hiring],
        "projection": projection,
        "warnings": warnings,
        "alertDeliveryStatus": "not_measured",
    }


# --- GF-M49 invoice schedule ------------------------------------------------------------------------------------


def _schedule(invoices: list[tuple[str, date | None, int]], begin: date, end: date, delay: int) -> Json:
    """SCH and WCR: due date plus delay, placed against [begin, end)."""
    rows: list[Json] = []
    totals = dict.fromkeys(STATUSES, 0)
    for name, due, unpaid in invoices:
        assumed: date | None = None
        age: int | None = None
        if unpaid == 0:
            status = "settled"
        elif due is None:
            status = "missing_due_date"
        else:
            assumed = _shift(due, delay)
            age = max(0, (begin - due).days)
            status = "overdue_unresolved" if assumed < begin else "scheduled" if assumed < end else "deferred"
        totals[status] += unpaid
        shown = None if assumed is None else assumed.isoformat()
        rows.append(
            {
                "id": name,
                "status": status,
                "collectionDate": shown if status == "scheduled" else None,
                "unpaidMinor": _text(unpaid),
                "assumedCollectionDate": shown,
                "ageDaysPastDue": age,
            }
        )
    opening = sum(unpaid for _, _, unpaid in invoices)
    return {
        "method": "explicit_delay_scenario",
        "experimentStatus": "not_run",
        "rows": rows,
        "amountByStatusMinor": {status: _text(total) for status, total in totals.items()},
        "openingReceivablesMinor": _text(opening),
        "ageingReconciliationResidualMinor": str(opening - sum(totals.values())),
    }


def _invoices(value: object, currency: str) -> list[tuple[str, date | None, int]]:
    """SCH input schema: open invoices, a null due date is explicit."""
    result = []
    for item in _items(value, EVENT_LIMIT, "invoices"):
        row = _record(item, ("id", "dueDate", "unpaidMinor", "currency"), "invoices")
        name = _name(row["id"], 128, "invoices.id")
        due = None if row["dueDate"] is None else _day(row["dueDate"], "invoices.dueDate")
        unpaid = _money(row["unpaidMinor"], "invoices.unpaidMinor")
        _same_currency(row["currency"], currency, "invoices.currency")
        result.append((name, due, unpaid))
    _unique([name for name, _, _ in result], "invoices.id")
    return result


def collections(config: Json) -> Json:
    """SCH: status and collection date of each open invoice."""
    config = _record(config, ("currency", "minorDigits", "asOfDate", "endExclusive", "delayDays", "invoices"), "input")
    head = _head(config)
    begin, end = _day(config["asOfDate"], "asOfDate"), _day(config["endExclusive"], "endExclusive")
    if end <= begin:
        raise Refused("INVALID_DATE", "endExclusive")
    delay = _whole(config["delayDays"], 0, 3660, "delayDays")
    return _schedule(_invoices(config["invoices"], head["currency"]), begin, end, delay)


# --- GF-M31 -----------------------------------------------------------------------------------------------------


def startup(config: Json) -> Json:
    """STA: customers, postpaid revenue, dated receipts, costs, hires and equity in three linked accounts."""
    config = _record(
        config,
        (
            "currency",
            "minorDigits",
            "startDate",
            "openingCashMinor",
            "thresholdMinor",
            "openingInvoices",
            "openingCustomers",
            "monthlyPriceMinor",
            "churnPpm",
            "grossMarginPpm",
            "collectionDelayDays",
            "periods",
            "hires",
            "funding",
            "scenarioId",
            "sourceObservedOn",
            "maxAgeDays",
            "stalePolicy",
            "contractPolicy",
            "financingPolicy",
        ),
        "input",
    )
    _choice(config["contractPolicy"], ("monthly_postpaid_no_deferred_revenue",), "contractPolicy")
    _choice(config["financingPolicy"], ("equity_only_no_debt",), "financingPolicy")
    head = _head(config)
    scenario = _name(config["scenarioId"], 64, "scenarioId")
    drivers = config["periods"]
    if not isinstance(drivers, list):
        raise Refused("INPUT_FIELDS", "periods")
    if not 1 <= len(drivers) <= 120:
        raise Refused("PERIOD_LIMIT", "periods")
    starts = _month_starts(_day(config["startDate"], "startDate"), len(drivers))
    cash = _money(config["openingCashMinor"], "openingCashMinor")
    threshold = _money(config["thresholdMinor"], "thresholdMinor")
    price = _money(config["monthlyPriceMinor"], "monthlyPriceMinor")
    kept = Fraction(MILLION - _whole(config["churnPpm"], 0, MILLION, "churnPpm"), MILLION)
    cost_share = Fraction(MILLION - _whole(config["grossMarginPpm"], 0, MILLION, "grossMarginPpm"), MILLION)
    delay = _whole(config["collectionDelayDays"], 0, 3660, "collectionDelayDays")
    customers = _whole(config["openingCustomers"], 0, 1_000_000_000, "openingCustomers")
    invoices = _invoices(config["openingInvoices"], head["currency"])
    funding = _funding(config["funding"], starts)
    freshness, warnings = _freshness(config, starts[0])
    hiring, entries = _hiring(config["hires"], starts)

    # Customers. Only this step is a recurrence, because each month's survivors are whole customers.
    cohorts: list[tuple[str, int]] = [("opening", customers)]
    history: list[list[tuple[str, int]]] = []
    spend: list[int] = []
    for index, item in enumerate(drivers):
        driver = _record(item, ("leads", "conversionPpm", "operatingExpenseMinor"), "periods")
        leads = _whole(driver["leads"], 0, 1_000_000_000, "periods.leads")
        conversion = _whole(driver["conversionPpm"], 0, MILLION, "periods.conversionPpm")
        spend.append(_money(driver["operatingExpenseMinor"], "periods.operatingExpenseMinor"))
        if index > 0:
            cohorts = [(name, _even(count * kept)) for name, count in cohorts]
        cohorts = [*cohorts, (str(index), _even(Fraction(leads * conversion, MILLION)))]
        history.append(cohorts)
    active = [sum(count for _, count in month) for month in history]
    revenue = [count * price for count in active]
    direct = [_even(amount * cost_share) for amount in revenue]

    # Receivables. Every month's revenue is one invoice, due on the last day of that month.
    month_ends = [_shift(following, -1) for following in starts[1:]]
    billed: list[tuple[str, date | None, int]] = [
        (f"period-{index}", last, amount) for index, (last, amount) in enumerate(zip(month_ends, revenue, strict=True))
    ]
    old_states = _schedule(invoices, starts[0], starts[-1], delay)
    new_states = _schedule(billed, starts[0], starts[-1], delay)
    receipts: list[Flow] = [
        (date.fromisoformat(row["collectionDate"]), int(row["unpaidMinor"]))
        for row in [*old_states["rows"], *new_states["rows"]]
        if row["status"] == "scheduled"
    ]
    if len(receipts) + len(funding) + entries + 2 * len(drivers) > EVENT_LIMIT:
        raise Refused("EVENT_LIMIT", "periods")
    outflow = [a + b + c for a, b, c in zip(direct, spend, hiring, strict=True)]
    flows = [*receipts, *funding]
    for last, a, b, c in zip(month_ends, direct, spend, hiring, strict=True):
        flows += [(last, -a), (last, -b), (last, -c)]
    owed = sum(unpaid for _, _, unpaid in invoices)
    collected = _Account(0, receipts)
    raised = _Account(0, funding)

    first_burn = outflow[0] - collected.through(month_ends[0])
    pending = int(old_states["amountByStatusMinor"]["deferred"]) + int(new_states["amountByStatusMinor"]["deferred"])
    projection, account, lowest = _projection(head, starts, cash, threshold, first_burn, flows, pending)

    # Statements. Each closing balance is stated directly from the opening day.
    invoiced = [0, *accumulate(revenue)]
    earned = [0, *accumulate(r - o for r, o in zip(revenue, outflow, strict=True))]
    received = [0, *(collected.through(last) for last in month_ends)]
    equity = [0, *(raised.through(last) for last in month_ends)]
    asset = [owed + billed_so_far - paid for billed_so_far, paid in zip(invoiced, received, strict=True)]
    periods = []
    for index, last in enumerate(month_ends):
        closing_cash = account.through(last)
        closing_equity = cash + owed + earned[index + 1] + equity[index + 1]
        took = received[index + 1] - received[index]
        cash_before = cash if index == 0 else account.through(month_ends[index - 1])
        raised_now = equity[index + 1] - equity[index]
        periods.append(
            {
                "startDate": starts[index].isoformat(),
                "endExclusive": starts[index + 1].isoformat(),
                "newCustomers": history[index][-1][1],
                "activeCustomers": active[index],
                "cohorts": [{"cohort": name, "customers": count} for name, count in history[index]],
                "bookingsMinor": _text(revenue[index]),
                "recognizedRevenueMinor": _text(revenue[index]),
                "costOfRevenueMinor": _text(direct[index]),
                "operatingExpenseMinor": _text(spend[index]),
                "receiptsMinor": _text(took),
                "hiringCostMinor": _text(hiring[index]),
                "equityFundingMinor": _text(raised_now),
                "openingReceivablesMinor": _text(asset[index]),
                "closingReceivablesMinor": _text(asset[index + 1]),
                "netIncomeMinor": _text(earned[index + 1] - earned[index]),
                "closingCashMinor": _text(closing_cash),
                "closingEquityMinor": _text(closing_equity),
                "operatingNetBurnMinor": _text(outflow[index] - took),
                "receivableResidualMinor": str(asset[index] + revenue[index] - took - asset[index + 1]),
                "balanceSheetResidualMinor": str(closing_cash + asset[index + 1] - closing_equity),
                "cashResidualMinor": str(cash_before + took + raised_now - outflow[index] - closing_cash),
            }
        )
    return {
        "model": "GF-M31",
        "modelVersion": "startup-1.0.0",
        "experimentStatus": "not_run",
        "assurance": "unsupported_complete_workload",
        **head,
        "scenarioId": scenario,
        "periods": periods,
        "projection": projection,
        "staticRunwayBasis": "first_projected_month_operating_cash_excludes_equity",
        "additionalFundingToThresholdMinor": _text(max(0, threshold - lowest)),
        "openingInvoiceStates": old_states,
        "generatedInvoiceStates": new_states,
        "dataFreshness": freshness,
        "warnings": warnings,
        "forecastError": {"status": "unavailable", "reason": "no_actual_observations"},
    }


# --- GF-M32 -----------------------------------------------------------------------------------------------------


def valuation(config: Json) -> Json:
    """VAL: post-money = exit equity * retention / target multiple; pre-money = post-money - investment."""
    config = _record(
        config,
        (
            "currency",
            "minorDigits",
            "valuationDate",
            "exitDate",
            "investmentMinor",
            "exitMetricMinor",
            "metricBasis",
            "exitMultiplePpm",
            "exitNetDebtMinor",
            "equityPolicy",
            "target",
            "dilutionRounds",
        ),
        "input",
    )
    head = _head(config)
    today, leaving = _day(config["valuationDate"], "valuationDate"), _day(config["exitDate"], "exitDate")
    if leaving <= today:
        raise Refused("INVALID_DATE", "exitDate")
    investment = _positive_money(config["investmentMinor"], "investmentMinor")
    metric = _money(config["exitMetricMinor"], "exitMetricMinor")
    _choice(config["metricBasis"], ("revenue", "ebitda"), "metricBasis")
    multiple = Fraction(_whole(config["exitMultiplePpm"], 1, 1_000_000_000, "exitMultiplePpm"), MILLION)
    debt = _money(config["exitNetDebtMinor"], "exitNetDebtMinor", signed=True)
    _choice(config["equityPolicy"], ("enterprise_less_net_debt_floor_zero",), "equityPolicy")
    moic = _target(config["target"], (leaving - today).days)
    retention, path = Fraction(1), []
    previous = today
    for item in _items(config["dilutionRounds"], 50, "dilutionRounds"):
        entry = _record(item, ("date", "dilutionPpm"), "dilutionRounds")
        day = _day(entry["date"], "dilutionRounds.date")
        if not previous < day < leaving:
            raise Refused("INVALID_DATE", "dilutionRounds.date")
        previous = day
        retention *= 1 - Fraction(_whole(entry["dilutionPpm"], 0, MILLION, "dilutionRounds.dilutionPpm"), MILLION)
        path.append({"date": day.isoformat(), "retention": _ratio(retention)})
    enterprise = metric * multiple
    equity = max(Fraction(0), enterprise - debt)
    result: Json = {
        "model": "GF-M32",
        "modelVersion": "vc-valuation-1.0.0",
        "experimentStatus": "not_run",
        "assurance": "unsupported_complete_workload",
        **head,
        "exitEnterpriseValueExactMinor": _ratio(enterprise),
        "exitEquityValueExactMinor": _ratio(equity),
        "targetMoic": _ratio(moic),
        "retention": _ratio(retention),
        "dilutionPath": path,
    }
    if equity == 0 or retention == 0:
        # VAL "missingValues": zero exit equity or full future dilution is undefined, not zero.
        return {
            **result,
            "computationStatus": "undefined",
            "reason": "no_exit_equity" if equity == 0 else "full_future_dilution",
            "impliedPostMoneyMinor": None,
            "impliedPreMoneyMinor": None,
            "requiredCurrentOwnership": None,
        }
    # Start from what the investor needs at exit, then undo the dilution.
    proceeds = investment * moic
    exit_share = proceeds / equity
    share = exit_share / retention
    post = investment / share
    shown = _even(post)
    return {
        **result,
        "computationStatus": "computed",
        "feasibility": "feasible" if share <= 1 else "infeasible_ownership_above_one",
        "impliedPostMoneyExactMinor": _ratio(post),
        "impliedPreMoneyExactMinor": _ratio(post - investment),
        "impliedPostMoneyMinor": _text(shown),
        "impliedPreMoneyMinor": _text(shown - investment),
        "requiredCurrentOwnership": _ratio(share),
        "requiredExitOwnership": _ratio(exit_share),
        "prePlusInvestmentResidualMinor": str((shown - investment) + investment - shown),
        "targetProceedsResidualExactMinor": _ratio(share * retention * equity - proceeds),
    }


def _target(value: object, days: int) -> Fraction:
    """VAL "horizon" and target schema: a multiple, or (1 + rate) to the whole number of 365-day years up to 50."""
    target = _record(value, ("kind", "valuePpm", "dayCount"), "target")
    kind = _choice(target["kind"], ("moic", "annual_rate"), "target.kind")
    if kind == "moic":
        _choice(target["dayCount"], ("not_applicable",), "target.dayCount")
        return Fraction(_whole(target["valuePpm"], 1, 1_000_000_000, "target.valuePpm"), MILLION)
    _choice(target["dayCount"], ("ACT/365F_whole_years",), "target.dayCount")
    rate = Fraction(_whole(target["valuePpm"], -999_999, 10_000_000, "target.valuePpm"), MILLION)
    years, rest = divmod(days, 365)
    if rest:
        raise Refused("FRACTIONAL_YEARS", "exitDate")
    if years > 50:
        raise Refused("PERIOD_LIMIT", "exitDate")
    return (1 + rate) ** years


# --- GF-M49 accounting ------------------------------------------------------------------------------------------


def _balances(value: object, where: str) -> tuple[int, int, int]:
    """ACC balances: receivables, inventory, payables."""
    row = _record(value, BALANCE_FIELDS, where)
    receivables, inventory, payables = (_observed(row[field], f"{where}.{field}") for field in BALANCE_FIELDS)
    return receivables, inventory, payables


def _period_input(row: Json) -> tuple[date, date, list[int]]:
    """ACC periodInput: dates, a length of 1 to 366 days, and eight flows."""
    start, end = _day(row["startDate"], "startDate"), _day(row["endExclusive"], "endExclusive")
    if not 1 <= (end - start).days <= 366:
        raise Refused("PERIOD_LIMIT", "endExclusive")
    flows = [_observed(row[field], field) for field in FLOW_FIELDS]
    if flows[6] > flows[3]:
        raise Refused("CREDIT_PURCHASES_EXCEED_TOTAL", "creditPurchasesMinor")
    return start, end, flows


def _movements(flows: list[int]) -> tuple[int, int, int]:
    """WCR roll-forwards: net movement of receivables, inventory and payables in one period."""
    sales, collected, written_off, bought, sold, written_down, on_credit, paid = flows
    return sales - collected - written_off, bought - sold - written_down, on_credit - paid


def _days(total: int, days: int, flow: int) -> Fraction | None:
    """ACC "ratios": average of opening and closing x days / flow; None for a zero denominator."""
    return None if flow == 0 else Fraction(total * days, 2 * flow)


def _day_count(value: Fraction | None, reason: str) -> Json:
    """ACC "missingValues": an undefined ratio has a reason and null components."""
    if value is None:
        return {"status": "undefined", "reason": reason, "numerator": None, "denominator": None, "unit": "days"}
    return {"status": "finite", **_ratio(value), "unit": "days"}


def _closing(balances: tuple[int, int, int]) -> Json:
    """ACC "limitations": a negative closing balance is refused, not clipped."""
    if min(balances) < 0:
        raise Refused("NEGATIVE_CLOSING_BALANCE", "closing")
    return {field: _text(amount, field) for field, amount in zip(BALANCE_FIELDS, balances, strict=True)}


def _period_output(
    head: Json, start: date, end: date, flows: list[int], before: tuple[int, int, int], after: tuple[int, int, int]
) -> Json:
    """ACC periodOutput from the opening and closing balances and the period's flows."""
    sales, collected, written_off, bought, sold, written_down, on_credit, paid = flows
    length = (end - start).days
    dso = _days(before[0] + after[0], length, sales)
    dio = _days(before[1] + after[1], length, sold)
    dpo = _days(before[2] + after[2], length, on_credit)
    cycle = None if dso is None or dio is None or dpo is None else dso + dio - dpo
    opening_capital = before[0] + before[1] - before[2]
    closing_capital = after[0] + after[1] - after[2]
    change = closing_capital - opening_capital
    generated = collected - paid - (bought - on_credit)
    income = sales - written_off - sold - written_down
    return {
        "model": "GF-M49",
        "modelVersion": "working-capital-1.0.0",
        "method": "deterministic_operating_cycle_baseline",
        "experimentStatus": "not_run",
        **head,
        "startDate": start.isoformat(),
        "endExclusive": end.isoformat(),
        "periodDays": length,
        "closing": _closing(after),
        "ratios": {
            "dso": _day_count(dso, "zero_denominator"),
            "dio": _day_count(dio, "zero_denominator"),
            "dpo": _day_count(dpo, "zero_denominator"),
            "cashConversionCycle": _day_count(cycle, "component_undefined"),
        },
        "denominators": {"dso": "creditSalesMinor", "dio": "costOfSalesMinor", "dpo": "creditPurchasesMinor"},
        "openingWorkingCapitalMinor": _text(opening_capital),
        "closingWorkingCapitalMinor": _text(closing_capital),
        "changeWorkingCapitalMinor": _text(change),
        "workingCapitalCashEffectMinor": _text(-change),
        "cashGeneratedMinor": _text(generated),
        "operatingIncomeBeforeOtherExpensesMinor": _text(income),
        "fundingGapLevelMinor": _text(max(0, closing_capital)),
        "incrementalFundingNeedMinor": _text(max(0, change)),
        "reconciliationResidualMinor": str(income - change - generated),
        "cashEvent": {
            "date": _shift(end, -1).isoformat(),
            "amountMinor": _text(generated),
            "currency": head["currency"],
        },
    }


def _after(opening: tuple[int, int, int], flows: Iterable[list[int]]) -> tuple[int, int, int]:
    """Closing balance = chain opening + sum of all movements so far."""
    moves = [_movements(row) for row in flows]
    return (
        opening[0] + sum(move[0] for move in moves),
        opening[1] + sum(move[1] for move in moves),
        opening[2] + sum(move[2] for move in moves),
    )


def working_capital(config: Json) -> Json:
    """ACC period kernel: one period."""
    period_fields = ("startDate", "endExclusive", *FLOW_FIELDS)
    config = _record(config, ("currency", "minorDigits", "opening", *period_fields), "input")
    head = _head(config)
    start, end, flows = _period_input(config)
    opening = _balances(config["opening"], "opening")
    return _period_output(head, start, end, flows, opening, _after(opening, [flows]))


def forecast(config: Json) -> Json:
    """ACC: contiguous periods; every balance is the chain opening plus all movements up to that period."""
    config = _record(config, ("currency", "minorDigits", "opening", "periods"), "input")
    head = _head(config)
    opening = _balances(config["opening"], "opening")
    rows = config["periods"]
    if not isinstance(rows, list):
        raise Refused("INPUT_FIELDS", "periods")
    if not 1 <= len(rows) <= 120:
        raise Refused("PERIOD_LIMIT", "periods")
    parsed = [_period_input(_record(row, ("startDate", "endExclusive", *FLOW_FIELDS), "periods")) for row in rows]
    for (_, end, _), (start, _, _) in pairwise(parsed):
        if start != end:
            raise Refused("NONCONTIGUOUS_PERIODS", "startDate")
    flows = [row for _, _, row in parsed]
    levels = [_after(opening, flows[:count]) for count in range(len(flows) + 1)]
    periods = [
        _period_output(head, start, end, row, levels[index], levels[index + 1])
        for index, (start, end, row) in enumerate(parsed)
    ]
    return {
        "model": "GF-M49",
        "modelVersion": "working-capital-1.0.0",
        "experimentStatus": "not_run",
        "method": "explicit_driver_accounting_baseline",
        "periods": periods,
        "closing": _closing(levels[-1]),
    }

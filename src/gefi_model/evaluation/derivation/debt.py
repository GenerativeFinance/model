"""GF-M48 debt schedule, a second derivation for debt-1.0.0 written without sight of the producer.

Derived only from debt-1.0.0.json ("declaration"), GF-M48.json ("protocol"), DEBT-HANDOFF.md ("handoff"),
debt-maturity-view.md ("view"), debt-schedule-engine.md and NUMERICAL-CONVENTIONS.md ("conventions").

Method: interest is counted day by day, each day taking the quote in force on it. Payments come from one
cumulative line of claims cut at the available cash. Balances are opening amounts plus running totals.
Readings that the documents leave open are listed in `eval/ADAPTERS.md`.
"""

from __future__ import annotations

import datetime as dt
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import accumulate, pairwise
from typing import Any

INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)
MILLION = 1_000_000
WATERFALL = "facility_priority_fees_interest_principal_then_sweep"
DAY_COUNTS = ("ACT/365F", "ACT/360", "ACT/ACT_ISDA")
INPUT_KEYS = frozenset(
    [
        "currency",
        "minorDigits",
        "openingCashMinor",
        "reserveCashMinor",
        "sweepPpm",
        "facilities",
        "periods",
        "waterfall",
    ]
)
FACILITY_KEYS = frozenset(
    [
        "id",
        "kind",
        "priority",
        "commitmentMinor",
        "openingPrincipalMinor",
        "openingUnpaidInterestMinor",
        "openingUnpaidFeesMinor",
        "drawPolicy",
        "prepayAllowed",
        "maturityDate",
        "referenceFloorPpm",
        "spreadPpm",
        "undrawnFeePpm",
        "dayCount",
        "ratePath",
        "prepaymentFeePolicy",
        "interestCapitalization",
        "arrearsPolicy",
    ]
)
PERIOD_KEYS = frozenset(["startDate", "endExclusive", "operatingCashFlowMinor", "actions"])
ACTION_KEYS = frozenset(["facilityId", "drawMinor", "scheduledPrincipalMinor", "fixedFeeMinor"])
QUOTE_KEYS = frozenset(["effectiveDate", "referenceRatePpm"])


class Refused(ValueError):
    """An input the documents do not allow. `code` is a code the declaration lists."""

    def __init__(self, code: str, where: str = "") -> None:
        super().__init__(f"{code}: {where}" if where else code)
        self.code = code
        self.where = where


@dataclass(frozen=True)
class Action:
    """What the input asks of one facility in one period."""

    draw: int
    scheduled: int
    fixed_fee: int


@dataclass(frozen=True)
class Period:
    """One accrual period: the start is included and the end is not (handoff)."""

    start: dt.date
    end: dt.date
    operating: int
    actions: Mapping[str, Action]


@dataclass
class Facility:
    """Terms of one facility and its running totals since the first period."""

    id: str
    kind: str
    priority: int
    commitment: int
    principal0: int
    unpaid_interest0: int
    unpaid_fees0: int
    may_draw: bool
    prepay: bool
    maturity: dt.date
    floor: int
    spread: int
    undrawn_fee: int
    day_count: str
    quote_days: list[int]
    quote_rates: list[int]
    totals: Counter[str] = field(default_factory=Counter)

    def principal(self) -> int:
        """Opening principal plus all draws less all repayments."""
        return self.principal0 + self.totals["draw"] - self.totals["principal"] - self.totals["sweep"]

    def unpaid_interest(self) -> int:
        """Opening arrears plus all interest accrued less all interest paid."""
        return self.unpaid_interest0 + self.totals["interest_accrued"] - self.totals["interest"]

    def unpaid_fees(self) -> int:
        """Opening arrears plus all fees accrued less all fees paid."""
        return self.unpaid_fees0 + self.totals["fees_accrued"] - self.totals["fees"]

    def rate(self, quote: int) -> int:
        """Handoff: the floor applies to the reference rate, before the spread is added."""
        effective = max(self.quote_rates[quote], self.floor) + self.spread
        if effective < 0:
            raise Refused("NEGATIVE_COUPON_TERMS_REQUIRED", self.id)
        return effective


@dataclass(frozen=True)
class Segment:
    """A run of days on one quote."""

    start: dt.date
    end: dt.date
    reference: int
    effective: int
    years: Fraction


@dataclass(frozen=True)
class Charge:
    """What one facility owes for one period, before any payment."""

    opening: int
    draw: int
    denied: int
    basis: int
    segments: list[Segment]
    interest: int
    fees: int
    interest_due: int
    fees_due: int
    principal_due: int


def need_keys(value: Any, names: frozenset[str], where: str) -> Mapping[str, Any]:
    """Handoff: every key is required and unknown keys fail."""
    if not isinstance(value, Mapping) or set(value) != names:
        raise Refused("INPUT_FIELDS", where)
    return value


def need_list(value: Any, low: int, high: int, code: str, where: str) -> Sequence[Any]:
    """Declaration, inputSchema: an array with a bounded number of items."""
    if not isinstance(value, list | tuple):
        raise Refused("INPUT_FIELDS", where)
    if not low <= len(value) <= high:
        raise Refused(code, where)
    return value


def in_range(amount: int, where: str) -> int:
    """Conventions, "Money" and "Arithmetic": signed 64 bits, refused rather than wrapped."""
    if not INT64_MIN <= amount <= INT64_MAX:
        raise Refused("AMOUNT_RANGE", where)
    return amount


def need_amount(value: Any, where: str, signed: bool = False) -> int:
    """Conventions, "Money": a canonical integer string. Declaration: only cash amounts may be negative."""
    if not isinstance(value, str) or re.fullmatch(r"0|-?[1-9][0-9]*", value) is None:
        raise Refused("INVALID_AMOUNT", where)
    if len(value) > 20:
        raise Refused("AMOUNT_RANGE", where)
    amount = in_range(int(value), where)
    if amount < 0 and not signed:
        raise Refused("NEGATIVE_DOMAIN", where)
    return amount


def need_integer(value: Any, low: int, high: int, where: str) -> int:
    """Declaration, inputSchema: a JSON integer between two bounds. A boolean is not an integer."""
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused("INVALID_INTEGER", where)
    return value


def need_date(value: Any, where: str) -> dt.date:
    """Conventions, "Time": a strict real Gregorian YYYY-MM-DD date."""
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise Refused("INVALID_DATE", where)
    try:
        return dt.date(int(value[:4]), int(value[5:7]), int(value[8:]))
    except ValueError as error:
        raise Refused("INVALID_DATE", where) from error


def need_id(value: Any, code: str) -> str:
    """Declaration, inputSchema: 1 to 64 letters, digits, underscores or hyphens."""
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is None:
        raise Refused(code, "id")
    return value


def half_even(value: Fraction) -> int:
    """Declaration, `rounding`: nearest whole unit, a half goes to the even neighbour."""
    whole, rest = divmod(value.numerator, value.denominator)
    twice = 2 * rest
    if twice > value.denominator or (twice == value.denominator and whole % 2 == 1):
        whole += 1
    return whole


def read_facility(value: Any) -> Facility:
    """Declaration, inputSchema and limitations: terms of one facility; unsupported clauses are refused."""
    raw = need_keys(value, FACILITY_KEYS, "facilities")
    name = need_id(raw["id"], "FACILITY_ID")
    if raw["dayCount"] not in DAY_COUNTS:
        raise Refused("UNSUPPORTED_DAY_COUNT", name)
    if (
        raw["prepaymentFeePolicy"] != "none"
        or raw["interestCapitalization"] != "none"
        or raw["arrearsPolicy"] != "stop_on_missed_mandatory"
    ):
        raise Refused("UNSUPPORTED_FACILITY_CLAUSE", name)
    if (
        raw["kind"] not in ("term", "revolver", "note")
        or raw["drawPolicy"] not in ("none", "up_to_commitment")
        or not isinstance(raw["prepayAllowed"], bool)
    ):
        raise Refused("FACILITY_TERMS", name)
    days: list[int] = []
    rates: list[int] = []
    for item in need_list(raw["ratePath"], 1, 1200, "RATE_PATH_LIMIT", "ratePath"):
        quote = need_keys(item, QUOTE_KEYS, "ratePath")
        days.append(need_date(quote["effectiveDate"], "effectiveDate").toordinal())
        rates.append(need_integer(quote["referenceRatePpm"], -MILLION, MILLION, "referenceRatePpm"))
    if any(later <= earlier for earlier, later in pairwise(days)):
        raise Refused("RATE_PATH_ORDER", name)
    facility = Facility(
        id=name,
        kind=raw["kind"],
        priority=need_integer(raw["priority"], 0, 19, "priority"),
        commitment=need_amount(raw["commitmentMinor"], "commitmentMinor"),
        principal0=need_amount(raw["openingPrincipalMinor"], "openingPrincipalMinor"),
        unpaid_interest0=need_amount(raw["openingUnpaidInterestMinor"], "openingUnpaidInterestMinor"),
        unpaid_fees0=need_amount(raw["openingUnpaidFeesMinor"], "openingUnpaidFeesMinor"),
        may_draw=raw["drawPolicy"] == "up_to_commitment",
        prepay=raw["prepayAllowed"],
        maturity=need_date(raw["maturityDate"], "maturityDate"),
        floor=need_integer(raw["referenceFloorPpm"], -MILLION, MILLION, "referenceFloorPpm"),
        spread=need_integer(raw["spreadPpm"], 0, MILLION, "spreadPpm"),
        undrawn_fee=need_integer(raw["undrawnFeePpm"], 0, MILLION, "undrawnFeePpm"),
        day_count=raw["dayCount"],
        quote_days=days,
        quote_rates=rates,
    )
    if facility.principal0 > facility.commitment:
        raise Refused("COMMITMENT_EXCEEDED", name)
    return facility


def read_period(value: Any, facilities: Mapping[str, Facility]) -> Period:
    """Declaration, `horizon` and `missingValues`: 1 to 366 days and exactly one action per facility."""
    raw = need_keys(value, PERIOD_KEYS, "periods")
    start = need_date(raw["startDate"], "startDate")
    end = need_date(raw["endExclusive"], "endExclusive")
    if end <= start:
        raise Refused("DATE_ORDER", "endExclusive")
    if (end - start).days > 366:
        raise Refused("PERIOD_LIMIT", "endExclusive")
    actions: dict[str, Action] = {}
    count = len(facilities)
    for item in need_list(raw["actions"], count, count, "FACILITY_ACTIONS_REQUIRED", "actions"):
        entry = need_keys(item, ACTION_KEYS, "actions")
        name = need_id(entry["facilityId"], "FACILITY_ACTION_ID")
        if name not in facilities or name in actions:
            raise Refused("FACILITY_ACTION_ID", name)
        action = Action(
            draw=need_amount(entry["drawMinor"], "drawMinor"),
            scheduled=need_amount(entry["scheduledPrincipalMinor"], "scheduledPrincipalMinor"),
            fixed_fee=need_amount(entry["fixedFeeMinor"], "fixedFeeMinor"),
        )
        if action.draw > 0 and not facilities[name].may_draw:
            raise Refused("DRAW_NOT_PERMITTED", name)
        actions[name] = action
    return Period(start, end, need_amount(raw["operatingCashFlowMinor"], "operatingCashFlowMinor", True), actions)


def check_dates(facilities: Sequence[Facility], periods: Sequence[Period]) -> None:
    """Declaration, `horizon` and `missingValues`: joined periods, maturity on a boundary, an opening quote."""
    if any(a.end != b.start for a, b in pairwise(periods)):
        raise Refused("NONCONTIGUOUS_PERIODS", "periods")
    first, last = periods[0].start, periods[-1].end
    boundaries = {first} | {period.end for period in periods}
    for facility in facilities:
        # The view shows maturities years after the last period, so only dates up to the horizon are checked.
        if facility.maturity <= last and facility.maturity not in boundaries:
            raise Refused("MATURITY_PERIOD_BOUNDARY_REQUIRED", facility.id)
        if facility.maturity == first and facility.principal0 > 0:
            raise Refused("DEFAULT_TERMS_REQUIRED", facility.id)
        if facility.quote_days[0] > first.toordinal():
            raise Refused("MISSING_OPENING_RATE", facility.id)


def day_segments(facility: Facility, period: Period) -> list[Segment]:
    """Walk the days of a period, give each the last quote effective on or before it, and join equal quotes.

    Handoff, "Supported contract": ACT/ACT_ISDA weighs a day by the length of the calendar year it is in.
    """
    days_by_quote: dict[int, Counter[int]] = {}
    for day in range(period.start.toordinal(), period.end.toordinal()):
        quote = bisect_right(facility.quote_days, day) - 1
        if facility.day_count == "ACT/ACT_ISDA":
            year = dt.date.fromordinal(day).year
            leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
            length = 366 if leap else 365
        else:
            length = 360 if facility.day_count == "ACT/360" else 365
        days_by_quote.setdefault(quote, Counter())[length] += 1
    segments: list[Segment] = []
    start = period.start
    for quote, tally in days_by_quote.items():
        end = start + dt.timedelta(days=tally.total())
        years = sum((Fraction(days, length) for length, days in tally.items()), Fraction(0))
        segments.append(Segment(start, end, facility.quote_rates[quote], facility.rate(quote), years))
        start = end
    return segments


def charge(facility: Facility, period: Period) -> Charge:
    """Protocol, `accrual-residual-max` and `commitment-limit-violation-count`: draw, interest, fees and dues."""
    action = period.actions[facility.id]
    opening = facility.principal()
    limit = 0 if facility.maturity <= period.start else facility.commitment
    draw = min(action.draw, max(0, limit - opening))
    basis = opening + draw
    segments = day_segments(facility, period)
    interest = half_even(sum((basis * part.effective * part.years for part in segments), Fraction(0)) / MILLION)
    years = sum((part.years for part in segments), Fraction(0))
    undrawn = max(0, limit - basis)
    fees = half_even(undrawn * facility.undrawn_fee * years / MILLION) + action.fixed_fee
    facility.totals.update(draw=draw, interest_accrued=interest, fees_accrued=fees)
    return Charge(
        opening=opening,
        draw=draw,
        denied=action.draw - draw,
        basis=basis,
        segments=segments,
        interest=interest,
        fees=fees,
        interest_due=in_range(facility.unpaid_interest(), "interestDueMinor"),
        fees_due=in_range(facility.unpaid_fees(), "feesDueMinor"),
        principal_due=basis if facility.maturity == period.end else min(action.scheduled, basis),
    )


def cut(claims: Sequence[int], cash: int) -> list[int]:
    """Lay the claims end to end and pay the stretch that the cash covers."""
    ends = [min(total, max(0, cash)) for total in accumulate(claims, initial=0)]
    return [end - start for start, end in pairwise(ends)]


def annual_cost(bill: Charge) -> dict[str, Any]:
    """Declaration, `units`: (interest + fees) / (principal before payment x period year fraction)."""
    if bill.basis == 0:
        return {
            "status": "undefined",
            "reason": "no_borrowed_principal",
            "numerator": None,
            "denominator": None,
            "unit": "annual_ratio",
        }
    years = sum((part.years for part in bill.segments), Fraction(0))
    cost = Fraction(bill.interest + bill.fees) / (bill.basis * years)
    return {
        "status": "finite",
        "numerator": str(cost.numerator),
        "denominator": str(cost.denominator),
        "unit": "annual_ratio",
    }


def money(amount: int, where: str) -> str:
    """Declaration, `units`: a canonical integer string within 64 bits."""
    return str(in_range(amount, where))


def money_fields(amounts: Mapping[str, int]) -> dict[str, Any]:
    """Range-check and print several amounts."""
    return {name: money(amount, name) for name, amount in amounts.items()}


def segment_row(part: Segment) -> dict[str, Any]:
    """Declaration, outputSchema: one rate segment."""
    return {
        "startDate": part.start.isoformat(),
        "endExclusive": part.end.isoformat(),
        "referenceRatePpm": part.reference,
        "effectiveRatePpm": part.effective,
        "yearFractionNumerator": str(part.years.numerator),
        "yearFractionDenominator": str(part.years.denominator),
    }


def debt_schedule(value: dict[str, Any]) -> dict[str, Any]:
    """Roll cash and every facility forward under the fixed priority waterfall."""
    data = need_keys(value, INPUT_KEYS, "input")
    currency = data["currency"]
    if not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None:
        raise Refused("INVALID_CURRENCY", "currency")
    digits = need_integer(data["minorDigits"], 0, 6, "minorDigits")
    opening_cash = need_amount(data["openingCashMinor"], "openingCashMinor", True)
    reserve = need_amount(data["reserveCashMinor"], "reserveCashMinor")
    sweep_ppm = need_integer(data["sweepPpm"], 0, MILLION, "sweepPpm")
    if data["waterfall"] != WATERFALL:
        raise Refused("UNSUPPORTED_WATERFALL", "waterfall")
    raw_facilities = need_list(data["facilities"], 1, 20, "FACILITY_LIMIT", "facilities")
    facilities = sorted((read_facility(item) for item in raw_facilities), key=lambda item: item.priority)
    by_id = {facility.id: facility for facility in facilities}
    if len(by_id) != len(facilities):
        raise Refused("FACILITY_ID", "facilities")
    if len({facility.priority for facility in facilities}) != len(facilities):
        raise Refused("AMBIGUOUS_PRIORITY", "facilities")
    raw_periods = need_list(data["periods"], 1, 120, "PERIOD_LIMIT", "periods")
    periods = [read_period(item, by_id) for item in raw_periods]
    check_dates(facilities, periods)

    rows: list[dict[str, Any]] = []
    flow = 0
    short = False
    blocked: int | None = None
    for index, period in enumerate(periods):
        cash_before = opening_cash + flow
        bills = [charge(facility, period) for facility in facilities]
        draws = in_range(sum(bill.draw for bill in bills), "drawsMinor")
        available = in_range(cash_before + period.operating + draws, "availableCash")
        claims = [due for bill in bills for due in (bill.fees_due, bill.interest_due, bill.principal_due)]
        paid = cut(claims, available)
        left = available - sum(paid)
        # Protocol, `repayment-order-violation-count`: the sweep budget is rounded once, then handed out in order.
        budget = half_even(Fraction(max(0, left - reserve) * sweep_ppm, MILLION))
        room = [
            bill.basis - principal if facility.prepay else 0
            for facility, bill, principal in zip(facilities, bills, paid[2::3], strict=True)
        ]
        sweeps = cut(room, budget)
        cash_paid = sum(paid) + sum(sweeps)
        flow += period.operating + draws - cash_paid
        closing_cash = opening_cash + flow
        unpaid = sum(claims) - sum(paid)
        shortfall = unpaid + max(0, reserve - closing_cash)
        short = short or shortfall > 0

        facility_rows: list[dict[str, Any]] = []
        buckets: Counter[str] = Counter()
        draw_events: list[dict[str, Any]] = []
        service_events: list[dict[str, Any]] = []
        for place, (facility, bill) in enumerate(zip(facilities, bills, strict=True)):
            fees_paid, interest_paid, principal_paid = paid[3 * place : 3 * place + 3]
            swept = sweeps[place]
            facility.totals.update(fees=fees_paid, interest=interest_paid, principal=principal_paid, sweep=swept)
            closing = facility.principal()
            buckets[facility.maturity.isoformat()] += closing
            service = fees_paid + interest_paid + principal_paid + swept
            for kind, date, amount, events in (
                ("draw", period.start, bill.draw, draw_events),
                ("service", period.end, -service, service_events),
            ):
                if amount != 0:
                    events.append(
                        {
                            "id": f"{kind}_{facility.id}_{index}",
                            "date": date.isoformat(),
                            "amountMinor": money(amount, "amountMinor"),
                            "currency": currency,
                        }
                    )
            facility_rows.append(
                {
                    "facilityId": facility.id,
                    "kind": facility.kind,
                    "priority": facility.priority,
                    "maturityDate": facility.maturity.isoformat(),
                    "segments": [segment_row(part) for part in bill.segments],
                    "annualizedAccrualCost": annual_cost(bill),
                    **money_fields(
                        {
                            "openingPrincipalMinor": bill.opening,
                            "drawMinor": bill.draw,
                            "deniedDrawMinor": bill.denied,
                            "principalBeforePaymentMinor": bill.basis,
                            "accruedInterestMinor": bill.interest,
                            "accruedFeesMinor": bill.fees,
                            "interestDueMinor": bill.interest_due,
                            "feesDueMinor": bill.fees_due,
                            "mandatoryPrincipalDueMinor": bill.principal_due,
                            "feesPaidMinor": fees_paid,
                            "interestPaidMinor": interest_paid,
                            "mandatoryPrincipalPaidMinor": principal_paid,
                            "sweepPrincipalPaidMinor": swept,
                            "closingPrincipalMinor": closing,
                            "unpaidInterestMinor": facility.unpaid_interest(),
                            "unpaidFeesMinor": facility.unpaid_fees(),
                            "undrawnCapacityMinor": (
                                facility.commitment - closing if facility.maturity > period.end else 0
                            ),
                            "principalResidualMinor": (bill.opening + bill.draw - principal_paid - swept - closing),
                        }
                    ),
                }
            )
        rows.append(
            {
                "startDate": period.start.isoformat(),
                "endExclusive": period.end.isoformat(),
                "facilities": facility_rows,
                "remainingMaturityConcentrationMinor": money_fields(buckets),
                "cashEvents": draw_events + service_events,
                **money_fields(
                    {
                        "openingCashMinor": cash_before,
                        "operatingCashFlowMinor": period.operating,
                        "drawsMinor": draws,
                        "cashPaidMinor": cash_paid,
                        "closingCashMinor": closing_cash,
                        "fundingShortfallMinor": shortfall,
                        "unpaidMandatoryMinor": unpaid,
                        "cashResidualMinor": cash_before + period.operating + draws - cash_paid - closing_cash,
                    }
                ),
            }
        )
        # Declaration, `missingValues`: a missed mandatory amount stops every later period.
        if unpaid > 0 and index + 1 < len(periods):
            blocked = index + 1
            break

    result: dict[str, Any] = {
        "currency": currency,
        "minorDigits": digits,
        "fundingStatus": "shortfall" if short else "covered",
        "periods": rows,
        "computationStatus": "computed" if blocked is None else "blocked",
    }
    if blocked is not None:
        result["reason"] = "DEFAULT_OR_ARREARS_TERMS_REQUIRED"
        result["blockedPeriodIndex"] = blocked
    return result

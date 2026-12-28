"""GF-M47 lease against buy, derived only from lease-buy-1.0.0.json, lease-buy-model.md and the conventions.

Method: bring every cost forward to the last date with Horner's rule, then divide once by the horizon factor.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)
ECONOMIC_POLICY = "unlevered_pre_tax_no_accounting_policy"
SERVICE_POLICY = "equivalent_service_horizon_explicit_replacements"
FIELDS = frozenset(
    [
        "currency",
        "minorDigits",
        "valuationDate",
        "periodDays",
        "discountRatePpmPerPeriod",
        "economicPolicy",
        "servicePolicy",
        "purchaseCostMinor",
        "purchaseResidualMinor",
        "leaseUpfrontMinor",
        "leaseDepositMinor",
        "leaseDepositRefundMinor",
        "terminationPeriodIndex",
        "terminationFeeMinor",
        "periods",
        "residualScenariosMinor",
    ]
)
PERIOD_FIELDS = frozenset(
    ["date", "leasePaymentMinor", "leaseMaintenanceMinor", "replacementServiceMinor", "buyMaintenanceMinor"]
)


class Refused(ValueError):
    """An input the documents do not allow. `code` is the declared error code."""

    def __init__(self, code: str, field: str = "") -> None:
        super().__init__(f"{code}: {field}" if field else code)
        self.code = code
        self.field = field


def need_fields(value: Any, names: frozenset[str], field: str) -> Mapping[str, Any]:
    """Conventions, "Failures": missing and unknown inputs fail."""
    if not isinstance(value, Mapping) or set(value) != names:
        raise Refused("INPUT_FIELDS", field)
    return value


def need_list(value: Any, field: str) -> Sequence[Any]:
    """inputSchema: the field is an array."""
    if not isinstance(value, list | tuple):
        raise Refused("INPUT_FIELDS", field)
    return value


def in_range(amount: int, field: str) -> int:
    """Conventions, "Money" and "Arithmetic": signed 64 bits, refuse instead of wrapping."""
    if not INT64_MIN <= amount <= INT64_MAX:
        raise Refused("AMOUNT_RANGE", field)
    return amount


def need_amount(value: Any, field: str) -> int:
    """inputSchema `nonnegative`: a canonical integer string that is not negative."""
    if not isinstance(value, str) or re.fullmatch(r"0|-?[1-9][0-9]*", value) is None:
        raise Refused("INVALID_AMOUNT", field)
    if len(value) > 20:
        raise Refused("AMOUNT_RANGE", field)
    amount = in_range(int(value), field)
    if amount < 0:
        raise Refused("NEGATIVE_DOMAIN", field)
    return amount


def need_integer(value: Any, low: int, high: int, field: str) -> int:
    """inputSchema: a JSON integer between two bounds. A boolean is not an integer."""
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused("INVALID_INTEGER", field)
    return value


def need_date(value: Any, field: str) -> dt.date:
    """Conventions, "Time": a strict real Gregorian YYYY-MM-DD date."""
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise Refused("INVALID_DATE", field)
    try:
        return dt.date(int(value[:4]), int(value[5:7]), int(value[8:]))
    except ValueError as error:
        raise Refused("INVALID_DATE", field) from error


def need_currency(value: Any) -> str:
    """Conventions, "Currency": three uppercase letters, syntax only."""
    if not isinstance(value, str) or re.fullmatch(r"[A-Z]{3}", value) is None:
        raise Refused("INVALID_CURRENCY", "currency")
    return value


def half_even(value: Fraction) -> int:
    """Declaration, `rounding`: nearest whole unit, a half goes to the even neighbour."""
    whole, rest = divmod(value.numerator, value.denominator)
    twice = 2 * rest
    if twice > value.denominator or (twice == value.denominator and whole % 2 == 1):
        whole += 1
    return whole


def ratio(value: Fraction) -> dict[str, str]:
    """outputSchema `ratio`: strings, positive denominator, lowest terms."""
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


def value_at_horizon(costs: Sequence[int], factor: Fraction) -> Fraction:
    """Carry the balance one period forward and add the next cost, up to the last date."""
    balance = Fraction(0)
    for cost in costs:
        balance = balance * factor + cost
    return balance


def lease_vs_buy(config: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the present cost of a lease and a purchase over one service horizon."""
    data = need_fields(config, FIELDS, "config")
    currency = need_currency(data["currency"])
    digits = need_integer(data["minorDigits"], 0, 6, "minorDigits")
    start = need_date(data["valuationDate"], "valuationDate")
    days = need_integer(data["periodDays"], 1, 366, "periodDays")
    rate = need_integer(data["discountRatePpmPerPeriod"], -999_999, 10_000_000, "discountRatePpmPerPeriod")
    if data["economicPolicy"] != ECONOMIC_POLICY or data["servicePolicy"] != SERVICE_POLICY:
        raise Refused("UNSUPPORTED_LEASE_TAX_FINANCING_POLICY", "economicPolicy/servicePolicy")
    purchase = need_amount(data["purchaseCostMinor"], "purchaseCostMinor")
    residual = need_amount(data["purchaseResidualMinor"], "purchaseResidualMinor")
    upfront = need_amount(data["leaseUpfrontMinor"], "leaseUpfrontMinor")
    deposit = need_amount(data["leaseDepositMinor"], "leaseDepositMinor")
    refund = need_amount(data["leaseDepositRefundMinor"], "leaseDepositRefundMinor")
    fee = need_amount(data["terminationFeeMinor"], "terminationFeeMinor")

    rows = need_list(data["periods"], "periods")
    last = len(rows)
    if not 1 <= last <= 120:
        raise Refused("PERIOD_LIMIT", "periods")
    raw_scenarios = need_list(data["residualScenariosMinor"], "residualScenariosMinor")
    if len(raw_scenarios) > 30:
        raise Refused("SENSITIVITY_LIMIT", "residualScenariosMinor")
    scenarios = [need_amount(item, "residualScenariosMinor") for item in raw_scenarios]

    stop: int | None = None
    if data["terminationPeriodIndex"] is not None:
        stop = need_integer(data["terminationPeriodIndex"], 1, 120, "terminationPeriodIndex")
    if refund > deposit or (stop is None and fee > 0) or (stop is not None and stop > last):
        raise Refused("LEASE_DEPOSIT_OR_TERMINATION_TERMS", "leaseDepositRefundMinor/terminationPeriodIndex")

    # Without a termination the deposit comes back at the end of the lease, the last period.
    refund_period = last if stop is None else stop
    dates = [start]
    lease = [in_range(upfront + deposit, "leaseCostMinor")]
    buy = [purchase]
    for index, row in enumerate(rows, start=1):
        period = need_fields(row, PERIOD_FIELDS, "periods")
        date = need_date(period["date"], "periods.date")
        try:
            due = start + dt.timedelta(days=days * index)
        except OverflowError as error:
            raise Refused("DATE_RANGE", "periods.date") from error
        if date != due:
            raise Refused("REGULAR_DATE_GRID_REQUIRED", "periods.date")
        payment = need_amount(period["leasePaymentMinor"], "leasePaymentMinor")
        lease_upkeep = need_amount(period["leaseMaintenanceMinor"], "leaseMaintenanceMinor")
        replacement = need_amount(period["replacementServiceMinor"], "replacementServiceMinor")
        buy_upkeep = need_amount(period["buyMaintenanceMinor"], "buyMaintenanceMinor")
        if stop is None and replacement > 0:
            raise Refused("REPLACEMENT_REQUIRES_TERMINATION", "replacementServiceMinor")
        if stop is not None and index > stop and payment > 0:
            raise Refused("LEASE_PAYMENTS_AFTER_TERMINATION", "leasePaymentMinor")
        lease_cost = payment + lease_upkeep + replacement
        if index == stop:
            lease_cost += fee
        if index == refund_period:
            lease_cost -= refund
        dates.append(date)
        lease.append(in_range(lease_cost, "leaseCostMinor"))
        buy.append(in_range(buy_upkeep - (residual if index == last else 0), "buyCostMinor"))

    factor = Fraction(1_000_000 + rate, 1_000_000)
    horizon = factor**last
    lease_end = value_at_horizon(lease, factor)
    buy_end = value_at_horizon(buy, factor)
    # At the horizon a residual counts one for one, so the break-even is a plain difference there.
    buy_end_without_residual = buy_end + residual
    lease_now = lease_end / horizon
    buy_now = buy_end / horizon
    gap = lease_now - buy_now

    sensitivities: list[dict[str, Any]] = []
    for item in scenarios:
        scenario_end = buy_end_without_residual - item
        sensitivities.append(
            {
                "residualMinor": str(item),
                "buyPresentCostExactMinor": ratio(scenario_end / horizon),
                "leaseMinusBuyExactMinor": ratio((lease_end - scenario_end) / horizon),
            }
        )
    return {
        "model": "GF-M47",
        "modelVersion": "lease-buy-1.0.0",
        "experimentStatus": "not_run",
        "assurance": "unsupported_complete_workload",
        "currency": currency,
        "minorDigits": digits,
        "rateUnit": "ratio_per_explicit_period",
        "cashFlows": [
            {"date": day.isoformat(), "leaseCostMinor": str(lease_cost), "buyCostMinor": str(buy_cost)}
            for day, lease_cost, buy_cost in zip(dates, lease, buy, strict=True)
        ],
        "leasePresentCostExactMinor": ratio(lease_now),
        "buyPresentCostExactMinor": ratio(buy_now),
        "leasePresentCostMinor": str(in_range(half_even(lease_now), "leasePresentCostMinor")),
        "buyPresentCostMinor": str(in_range(half_even(buy_now), "buyPresentCostMinor")),
        "leaseMinusBuyExactMinor": ratio(gap),
        "lowerPresentCost": "equal" if gap == 0 else "buy" if gap > 0 else "lease",
        "breakEvenTerminalResidualExactMinor": ratio(buy_end_without_residual - lease_end),
        "residualSensitivities": sensitivities,
        "accounting": {"status": "unavailable", "reason": "no_reviewed_dated_accounting_policy_pack"},
        "tax": {"status": "excluded_by_explicit_pre_tax_policy"},
        "flexibilityValue": {"status": "unpriced", "reason": "no_option_value_model"},
    }

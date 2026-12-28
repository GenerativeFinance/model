"""Independent reference for GF-M31 and GF-M32. It imports no product code and no expected value.

GF-M31 posts every fact into one dated double-entry journal and reads all figures from it. GF-M32 starts at the
investor's proceeds and works back to a price, where the product starts at the exit value and works forward. A
difference from the product is a finding. Never edit this file or a hand case to make a product change pass.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from ..corporate import reference as cash
from ..corporate.reference import Refused, bounded, calendar, money, nearest_even, nonnegative, whole

PPM = 1_000_000


def _fraction(value: Fraction) -> dict[str, str]:
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


_STARTUP = {
    *("currency", "minorDigits", "startDate", "openingCashMinor", "thresholdMinor", "openingInvoices"),
    *("openingCustomers", "monthlyPriceMinor", "churnPpm", "grossMarginPpm", "collectionDelayDays", "periods"),
    *("hires", "funding", "scenarioId", "sourceObservedOn", "maxAgeDays", "stalePolicy", "contractPolicy"),
    "financingPolicy",
}


def startup(config: dict[str, Any]) -> dict[str, Any]:
    cash._closed(config, _STARTUP, "INPUT_FIELDS")
    for period in config["periods"]:
        cash._closed(period, {"leads", "conversionPpm", "operatingExpenseMinor"}, "INPUT_FIELDS")
    if (config["contractPolicy"], config["financingPolicy"]) != (
        "monthly_postpaid_no_deferred_revenue",
        "equity_only_no_debt",
    ):
        raise Refused("UNSUPPORTED_STARTUP_POLICY")
    start = calendar(config["startDate"])
    if start.day != 1:
        raise Refused("PERIOD_START_REQUIRED")
    months = len(config["periods"])
    if not 1 <= months <= 120:
        raise Refused("PERIOD_LIMIT")
    edges = [cash._first_of_month(start, i) for i in range(months + 1)]
    price, delay = nonnegative(config["monthlyPriceMinor"]), whole(config["collectionDelayDays"], 0, 3660)
    keep, cost_share = PPM - whole(config["churnPpm"], 0, PPM), PPM - whole(config["grossMarginPpm"], 0, PPM)
    journal: dict[date, list[tuple[str, str, int]]] = defaultdict(list)  # day -> (debit, credit, amount)
    opening_ar = 0
    for item in config["openingInvoices"]:
        if item["currency"] != config["currency"]:
            raise Refused("CURRENCY_MISMATCH")
        unpaid = nonnegative(item["unpaidMinor"])
        opening_ar += unpaid
        paid = None if item["dueDate"] is None else calendar(item["dueDate"]) + timedelta(days=delay)
        if paid is not None and start <= paid < edges[-1]:
            journal[paid].append(("cash", "receivable", unpaid))
    customers = [whole(config["openingCustomers"], 0, 1_000_000_000)]
    drivers = []
    for i, period in enumerate(config["periods"]):
        if i:
            customers = [nearest_even(n * keep, PPM) for n in customers]
        new = nearest_even(whole(period["leads"], 0, 1_000_000_000) * whole(period["conversionPpm"], 0, PPM), PPM)
        customers.append(new)
        last = edges[i + 1] - timedelta(days=1)
        revenue = bounded(sum(customers) * price)
        goods = nearest_even(revenue * cost_share, PPM)
        journal[last].append(("receivable", "revenue", revenue))
        journal[last].append(("goods", "cash", goods))
        journal[last].append(("operating", "cash", nonnegative(period["operatingExpenseMinor"])))
        if last + timedelta(days=delay) < edges[-1]:
            journal[last + timedelta(days=delay)].append(("cash", "receivable", revenue))
        drivers.append({"newCustomers": new, "activeCustomers": sum(customers)})
    # Only hiring comes from the GF-M38 reference, which charges by calendar day.
    plan = cash.runway(
        {
            "cash": {
                "currency": config["currency"],
                "minorDigits": config["minorDigits"],
                "startDate": config["startDate"],
                "horizonMonths": months,
                "openingCashMinor": config["openingCashMinor"],
                "thresholdMinor": config["thresholdMinor"],
                "monthlyReceiptsMinor": "0",
                "monthlyPaymentsMinor": "0",
                "growthPpm": 0,
                "collectionDelayDays": 0,
                "events": [],
            },
            "hires": config["hires"],
            "funding": config["funding"],
            "fundingScenarioId": config["scenarioId"],
            "sourceObservedOn": config["sourceObservedOn"],
            "maxAgeDays": config["maxAgeDays"],
            "stalePolicy": config["stalePolicy"],
        }
    )
    for i, charge in enumerate(plan["hiringCostByPeriodMinor"]):
        journal[edges[i + 1] - timedelta(days=1)].append(("hiring", "cash", int(charge)))
    for item in config["funding"]:
        journal[calendar(item["date"])].append(("cash", "capital", money(item["amountMinor"])))

    ledger: dict[str, int] = defaultdict(int)
    ledger["cash"], ledger["receivable"] = nonnegative(config["openingCashMinor"]), opening_ar
    rows, lowest = [], ledger["cash"]
    crossed: dict[str, str | None] = {"threshold": None, "zero": None}
    threshold = nonnegative(config["thresholdMinor"])

    def note(when: date) -> None:
        if ledger["cash"] < threshold and crossed["threshold"] is None:
            crossed["threshold"] = when.isoformat()
        if ledger["cash"] <= 0 and crossed["zero"] is None:
            crossed["zero"] = when.isoformat()

    note(start)
    today = start
    for i, facts in enumerate(drivers):
        before = dict(ledger)
        while today < edges[i + 1]:
            for debit, credit, value in journal.get(today, ()):
                ledger[debit] += value
                ledger[credit] -= value
            lowest = min(lowest, bounded(ledger["cash"]))
            if today in journal:
                note(today)
            today += timedelta(days=1)
        moved = {name: ledger[name] - before.get(name, 0) for name in ledger}
        spent = {name: moved.get(name, 0) for name in ("goods", "operating", "hiring")}
        received = moved.get("cash", 0) + sum(spent.values()) + moved.get("capital", 0)
        rows.append(
            {
                **facts,
                "startDate": edges[i].isoformat(),
                "endExclusive": edges[i + 1].isoformat(),
                "recognizedRevenueMinor": str(-moved.get("revenue", 0)),
                "costOfRevenueMinor": str(spent["goods"]),
                "operatingExpenseMinor": str(spent["operating"]),
                "hiringCostMinor": str(spent["hiring"]),
                "receiptsMinor": str(received),
                "equityFundingMinor": str(-moved.get("capital", 0)),
                "netIncomeMinor": str(-moved.get("revenue", 0) - sum(spent.values())),
                "closingReceivablesMinor": str(ledger["receivable"]),
                "closingCashMinor": str(ledger["cash"]),
                "closingEquityMinor": str(ledger["cash"] + ledger["receivable"]),
            }
        )
    return {
        "model": "GF-M31",
        "modelVersion": "startup-1.0.0",
        "scenarioId": config["scenarioId"],
        "currency": config["currency"],
        "minorDigits": config["minorDigits"],
        "periods": rows,
        "projection": {
            "thresholdCrossing": {"date": crossed["threshold"]},
            "zeroCashCrossing": {"date": crossed["zero"]},
        },
        "additionalFundingToThresholdMinor": str(max(0, threshold - lowest)),
    }


def valuation(config: dict[str, Any]) -> dict[str, Any]:
    first, last = calendar(config["valuationDate"]), calendar(config["exitDate"])
    if last <= first:
        raise Refused("EXIT_DATE_ORDER")
    invested = nonnegative(config["investmentMinor"])
    if invested == 0:
        raise Refused("POSITIVE_INVESTMENT_REQUIRED")
    target = config["target"]
    if (target["kind"], target["dayCount"]) == ("moic", "not_applicable"):
        proceeds = Fraction(invested * whole(target["valuePpm"], 1, 1_000_000_000), PPM)
    elif (target["kind"], target["dayCount"]) == ("annual_rate", "ACT/365F_whole_years"):
        years, rest = divmod((last - first).days, 365)
        if rest or years > 50:
            raise Refused("WHOLE_365_DAY_YEARS_REQUIRED")
        proceeds = Fraction(invested)
        for _ in range(years):  # compound one year at a time instead of raising to a power
            proceeds += proceeds * whole(target["valuePpm"], -999_999, 10_000_000) / PPM
    else:
        raise Refused("TARGET_TERMS_REQUIRED")
    enterprise = Fraction(nonnegative(config["exitMetricMinor"])) * whole(config["exitMultiplePpm"], 1, 10**9) / PPM
    equity = max(enterprise - money(config["exitNetDebtMinor"]), Fraction(0))
    share, previous = Fraction(1), first
    for row in config["dilutionRounds"]:
        when = calendar(row["date"])
        if not previous < when < last:
            raise Refused("DILUTION_DATE_ORDER")
        previous = when
        share -= share * whole(row["dilutionPpm"], 0, PPM) / PPM
    base = {
        "model": "GF-M32",
        "modelVersion": "vc-valuation-1.0.0",
        "currency": config["currency"],
        "minorDigits": config["minorDigits"],
        "exitEquityValueExactMinor": _fraction(equity),
        "retention": _fraction(share),
    }
    if equity == 0 or share == 0:
        return {**base, "computationStatus": "undefined", "impliedPostMoneyMinor": None, "impliedPreMoneyMinor": None}
    at_exit = proceeds / equity  # the part of the company that must be held at the exit
    today = at_exit / share  # so this much must be bought now
    post = nearest_even((invested / today).numerator, (invested / today).denominator)
    return {
        **base,
        "computationStatus": "computed",
        "feasibility": "feasible" if today <= 1 else "infeasible_ownership_above_one",
        "impliedPostMoneyMinor": str(bounded(post)),
        "impliedPreMoneyMinor": str(bounded(post - invested)),
        "requiredCurrentOwnership": _fraction(today),
        "requiredExitOwnership": _fraction(at_exit),
    }

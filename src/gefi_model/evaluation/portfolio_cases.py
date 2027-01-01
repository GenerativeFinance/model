"""Published development cases with small, independently derived financial answers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

from . import answers
from .forecast.data import months

Json = dict[str, Any]
START, END = "2040-01-01", "2040-02-01"
PERIOD = {"start": START, "end_exclusive": END}
YEAR = {"start": START, "end": "2040-12-31"}
TAPE_ORIGIN = "2041-02-01T00:00:00Z"


@dataclass(frozen=True)
class Statement:
    value: Json
    unit: str
    conclusion: str


@dataclass(frozen=True)
class Case:
    family: str
    index: int
    model: str
    version: str
    operation: str
    inputs: Json
    expected: Json
    statement: Statement | None
    refusal: str | None = None
    decimal_fields: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return f"{self.family}-{self.index:03d}"


def _minor(amount: int, period: Json | None = PERIOD, currency: str = "USD") -> Json:
    return {"type": "amount", "minor": str(amount), "currency": currency, "minor_digits": 2, "period": period}


def _value(value: str, unit: str, conclusion: str) -> Statement:
    return Statement({"type": "decimal", "value": value}, unit, conclusion)


def corporate(index: int, scale: int) -> Case:
    delayed = index % 2
    revenue, cost, expense = 750 * scale, 150 * scale, 200 * scale
    received = 0 if delayed else revenue
    closing = 1000 * scale + received - cost - expense
    inputs = {
        "currency": "USD", "minorDigits": 2, "startDate": START, "openingCashMinor": str(1000 * scale),
        "thresholdMinor": "0", "openingInvoices": [], "openingCustomers": 2, "monthlyPriceMinor": str(250 * scale),
        "churnPpm": 0, "grossMarginPpm": 800_000, "collectionDelayDays": delayed,
        "periods": [{"leads": 1, "conversionPpm": 1_000_000, "operatingExpenseMinor": str(expense)}],
        "hires": [], "funding": [], "scenarioId": "synthetic", "sourceObservedOn": "2039-12-31",
        "maxAgeDays": 45, "stalePolicy": "block", "contractPolicy": "monthly_postpaid_no_deferred_revenue",
        "financingPolicy": "equity_only_no_debt",
    }  # fmt: skip
    values = {"recognizedRevenueMinor": revenue, "closingCashMinor": closing, "receiptsMinor": received,
              "netIncomeMinor": revenue - cost - expense, "closingReceivablesMinor": revenue - received}  # fmt: skip
    expected: Json = {f"periods.0.{name}": str(v) for name, v in values.items()}
    expected |= {"currency": "USD", "minorDigits": 2, "periods.0.startDate": START, "periods.0.endExclusive": END}
    statement = Statement(
        _minor(closing), "money_minor", "receipts_lag_revenue" if delayed else "receipts_equal_revenue"
    )
    return Case("corporate_finance", index, "GF-M31", "startup-1.0.0", "plan", inputs, expected, statement)


def working_capital(index: int, scale: int) -> Case:
    collected = (300 if index % 2 else 550) * scale
    purchase, credit, paid, sales = (value * scale for value in (400, 350, 350, 0 if index % 4 == 2 else 500))
    cash = collected - (purchase - credit) - paid
    increase = sales - collected + purchase - 250 * scale - (credit - paid)
    inputs = {
        "currency": "USD", "minorDigits": 2, "startDate": "2040-02-01", "endExclusive": "2040-03-01",
        "opening": {key: str(1000 * scale) for key in ("receivablesMinor", "inventoryMinor", "payablesMinor")},
        "creditSalesMinor": str(sales), "collectionsMinor": str(collected), "receivableWriteoffsMinor": "0",
        "inventoryPurchasesMinor": str(purchase), "costOfSalesMinor": str(250 * scale), "inventoryWritedownsMinor": "0",
        "creditPurchasesMinor": str(credit), "supplierPaymentsMinor": str(paid),
    }  # fmt: skip
    expected = {
        "cashGeneratedMinor": str(cash), "changeWorkingCapitalMinor": str(increase),
        "workingCapitalCashEffectMinor": str(-increase), "incrementalFundingNeedMinor": str(max(increase, 0)),
        "cashEvent.amountMinor": str(cash), "cashEvent.currency": "USD", "cashEvent.date": "2040-02-29",
        "reconciliationResidualMinor": "0", "currency": "USD", "minorDigits": 2, "periodDays": 29,
        "ratios.dso.status": "finite" if sales else "undefined",
    }  # fmt: skip
    period = {"start": inputs["startDate"], "end_exclusive": inputs["endExclusive"]}
    explanation = Statement(_minor(cash, period), "money_minor", "cash_absorbed" if cash < 0 else "cash_generated")
    return Case("working_capital", index, "GF-M49", "working-capital-1.0.0", "period", inputs, expected, explanation)


def runway(index: int, scale: int) -> Case:
    payment = 200 * scale
    closing = index % 3 - 1
    inputs = {
        "cash": {"currency": "USD", "minorDigits": 2, "startDate": START, "horizonMonths": 1,
                 "openingCashMinor": str(payment + closing), "thresholdMinor": "0", "monthlyReceiptsMinor": "0",
                 "monthlyPaymentsMinor": str(payment), "growthPpm": 0, "collectionDelayDays": 0, "events": []},
        "hires": [], "funding": [], "fundingScenarioId": "none", "sourceObservedOn": "2039-12-31",
        "maxAgeDays": 40, "stalePolicy": "block",
    }  # fmt: skip
    expected = {
        "projection.currency": "USD", "projection.minorDigits": 2, "projection.periods.0.closingMinor": str(closing),
        "projection.periods.0.startDate": START, "projection.periods.0.endExclusive": END,
        "projection.zeroCashCrossing.status": "observed" if closing <= 0 else "not_reached",
        "projection.zeroCashCrossing.date": "2040-01-31" if closing <= 0 else None,
        "projection.thresholdCrossing.status": "observed" if closing < 0 else "not_reached",
    }  # fmt: skip
    study = Statement(_minor(closing), "money_minor", "runs_out_by_period_end" if closing <= 0 else "cash_remains")
    return Case("cash_runway", index, "GF-M38", "runway-1.0.0", "runway", inputs, expected, study)


def portfolio(index: int, scale: int) -> Case:
    covariance = "0.01" if index % 2 else "-0.01"
    inputs = {
        "market": {"currency": "USD", "minorDigits": 2, "asOfDate": START,
                   "period": {"start": START, "endExclusive": END, "returnType": "simple"},
                   "covarianceAsOfDate": "2039-12-31",
                   "covariancePeriod": {"start": START, "endExclusive": END, "returnType": "simple"},
                   "returnUnit": "decimal_return", "covarianceUnit": "decimal_return_squared", "assetIds": ["a", "b"],
                   "assetCurrencies": ["USD", "EUR" if index % 4 == 3 else "USD"], "expectedReturns": ["0.02", "0.04"],
                   "covarianceAssetIds": ["a", "b"], "covariance": [["0.04", covariance], [covariance, "0.04"]],
                   "expectedReturnsSourceId": "synthetic-return", "covarianceSourceId": "synthetic-cov", "ridge": "0"},
        "capitalMinor": str(500 * scale), "objective": "minimum_variance", "riskAversion": "2",
        "limits": {"lower": ["0", "0"], "upper": ["1", "1"], "groups": [], "currentWeights": None, "maxTurnover": None},
        "requestedAssurance": "none",
    }  # fmt: skip
    refusal = index % 4 == 3
    # Equal diagonals and symmetric bounds give half weights. Entries are in squared decimal-return units.
    variance = "0.025" if covariance == "0.01" else "0.015"

    def ratio(value: str) -> Json:
        exact = Fraction(value)
        return {"numerator": str(exact.numerator), "denominator": str(exact.denominator)}

    expected = {"computationStatus": "optimal", "weights.0.assetId": "a", "weights.1.assetId": "b",
                "weights.0.weight": ratio("0.5"), "weights.1.weight": ratio("0.5"), "budgetResidual": ratio("0"),
                "variance": ratio(variance), "expectedReturn": ratio("0.03")}  # fmt: skip
    statement = _value(variance, "decimal_return_squared", "conditional_variance_below_single_asset")
    return Case(
        "portfolio_risk", index, "GF-M02", "portfolio-optimiser-1.0.0", "portfolio", inputs,
        {} if refusal else expected, None if refusal else statement, "CURRENCY_MISMATCH" if refusal else None,
    )  # fmt: skip


def valuation(index: int, scale: int) -> Case:
    equity = 0 if index % 4 == 2 else 140 * scale + (3 if index % 2 else 1)
    investment = 25 * scale
    post = round(Fraction(equity, 2))
    inputs = {
        "currency": "JPY", "minorDigits": 0, "valuationDate": START, "exitDate": "2042-01-01",
        "investmentMinor": str(investment), "exitMetricMinor": str(equity + 10), "exitMultiplePpm": 1_000_000,
        "metricBasis": "revenue", "equityPolicy": "enterprise_less_net_debt_floor_zero",
        "exitNetDebtMinor": "10", "target": {"kind": "moic", "valuePpm": 2_000_000, "dayCount": "not_applicable"},
        "dilutionRounds": [],
    }  # fmt: skip
    expected = {
        "currency": "JPY", "minorDigits": 0, "exitEquityValueExactMinor.numerator": str(equity),
        "exitEquityValueExactMinor.denominator": "1", "computationStatus": "computed" if equity else "undefined",
        "impliedPostMoneyMinor": str(post) if equity else None,
        "impliedPreMoneyMinor": str(post - investment) if equity else None,
    }  # fmt: skip
    quoted = {"type": "amount", "minor": str(post), "currency": "JPY", "minor_digits": 0, "period": {"as_of": START}}
    statement = Statement(quoted, "money_minor", "valuation_implied_by_exit_assumptions") if equity else None
    return Case("valuation", index, "GF-M32", "vc-valuation-1.0.0", "valuation", inputs, expected, statement)


def market(index: int, scale: int) -> Case:
    bp = [40 + scale, 20 + scale, -10 + scale, -20 + scale]
    if index % 2:
        bp.reverse()
    tenors = (12, 24, 36, 60)
    points = [{"tenorMonths": tenor, "rate": str(rate)} for tenor, rate in zip(tenors, bp, strict=True)]
    inputs = {
        "curve": {"curveId": "invented-curve", "geography": "SYN", "asOf": "2040-01-01T00:00:00Z", "period": "2040-01",
                  "constructionVersion": "invented", "compounding": "continuous", "unit": "bp", "regime": "unlabelled",
                  "points": points},
        "horizonMonths": 0, "lambdaPerMonth": "0.06", "requestedAssurance": "none",
    }  # fmt: skip
    # Forward-implied rates at a zero start equal the same-day zero rates at the knots.
    rates = [str(Decimal(b).scaleb(-2)) for b in bp]
    expected: Json = {
        "forwardImplied.label": "forward_implied_comparison_not_a_forecast",
        "forwardImplied.horizonMonths": 0,
    }
    for i, (tenor, rate) in enumerate(zip(tenors, rates, strict=True)):
        expected.update({f"points.{i}.ratePercent": rate, f"points.{i}.tenorMonths": tenor,
                         f"forwardImplied.ratesPercent.{tenor}": rate})  # fmt: skip
    statement = _value(str(bp[-1] - bp[0]), "basis_point", "long_end_above_short" if index % 2 else "inverted_curve")
    decimals = tuple(
        path for path in expected if path.endswith("ratePercent") or path.startswith("forwardImplied.ratesPercent.")
    )
    return Case("market_analysis", index, "GF-M04", "yield-curve-1.0.0", "snapshot", inputs, expected, statement,
                decimal_fields=decimals)  # fmt: skip


def forecast(index: int, scale: int) -> Case:
    training = ["2040Q1", "2040Q2", "2040Q3", "2040Q4"]
    target = "2041Q1"
    rows = []
    for quarter, x in zip([*training, target], range(1, 6), strict=True):
        if quarter == target:
            published = "2041-01-31T00:00:00Z"
        else:
            published = "2041-01-15T00:00:00Z"
            rows.append({"series": "target", "period": quarter, "value": str(2 * x + scale),
                         "published_at": published, "vintage": 1})  # fmt: skip
        for month in months(quarter)[: 1 if quarter == target else 3]:
            rows.append({"series": "indicator", "period": month, "value": str(x),
                         "published_at": published, "vintage": 1})  # fmt: skip
    if index % 2:
        rows.append({"series": "target", "period": "2040Q4", "value": "999",
                     "published_at": "2041-02-02T00:00:00Z", "vintage": 2})  # fmt: skip
    inputs = {"rows": rows, "origin": TAPE_ORIGIN, "target_period": target, "training": training, "level": "0.95"}
    # Four noiseless pairs y=2x+scale cannot support a 95% finite-sample prediction interval.
    expected = {"estimate": str(10 + scale), "lower": None, "upper": None}
    statement = _value(str(10 + scale), "percent_qoq", "conditional_nowcast_interval_unavailable")
    return Case("forecasting", index, "GF-M01", "macro-nowcast-1.0.0", "nowcast", inputs, expected, statement,
                decimal_fields=("estimate",))  # fmt: skip


def scenario(index: int, scale: int) -> Case:
    low = (20, 0, -20)[index % 3] * scale
    high = low + 5 * scale
    shared = {"status": "completed", "numericalSemanticsId": "synthetic", "period": YEAR,
              "horizonMonths": 12, "currency": "EUR", "contributors": None, "thresholds": []}  # fmt: skip
    inputs = {
        "requestedAssurance": "none", "comparisonId": "invented", "attributionMetric": None, "places": 6,
        "baseline": {**shared, "runId": "base", "scenarioManifestId": "baseline",
                     "results": [{"metric": "margin", "unit": "percent", "value": str(low)}]},
        "scenario": {**shared, "runId": "stress", "scenarioManifestId": "scenario",
                     "results": [{"metric": "margin", "unit": "percent", "value": str(high)}]},
    }  # fmt: skip
    expected = {
        "computationStatus": "computed", "deltas.0.metric": "margin", "deltas.0.kind": "delta_percentage_point",
        "deltas.0.direction": "increase", "deltas.0.delta.numerator": str(5 * scale), "deltas.0.delta.denominator": "1",
        "deltas.0.relativePercentStatus": "computed" if low > 0 else "unavailable",
        "deltas.0.relativePercentReason": ("zero_baseline" if low == 0 else "sign_change_or_negative_baseline")
        if low <= 0 else None,
    }  # fmt: skip
    conclusion = "relative_change_defined" if low > 0 else "relative_change_undefined"
    statement = _value(str(5 * scale), "percentage_point", conclusion)
    return Case("scenario", index, "GF-M79", "scenario-comparison-1.0.0", "comparison", inputs, expected, statement)


FAMILIES: tuple[Callable[[int, int], Case], ...] = (
    corporate, working_capital, runway, portfolio, valuation, market, forecast, scenario,
)  # fmt: skip


def cases(per_family: int = 8) -> tuple[Case, ...]:
    if not 4 <= per_family <= 128:
        raise ValueError("four to 128 cases per family are supported")
    result = tuple(build(i, 1 + i % 11) for build in FAMILIES for i in range(per_family))
    for item in result:
        if item.statement and answers.problem(item.statement.value):
            raise ValueError(f"invalid reference statement: {item.id}")
    return result

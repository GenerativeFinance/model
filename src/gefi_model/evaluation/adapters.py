"""Four more models for the shared evaluation: lease or buy, liquidation, portfolio choice, and two compared runs.

For these the second derivation is the only oracle. The invariants and relations below follow from arithmetic and from
the published meaning of the outputs. `eval/ADAPTERS.md` states input contract, failure cases and acceptance for each.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Callable
from copy import deepcopy
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from .capability import Capability, Field, Relation, whole
from .derivation import oracles, portfolio

Json = dict[str, Any]
Holds = Callable[[Json, Json], bool]
Made = tuple[Json, Holds] | None
_M, _F = "money", "fraction"


def _n(value: Any) -> int:
    return int(value)


def _q(value: Json) -> Fraction:
    return Fraction(whole(value["numerator"]), whole(value["denominator"]))


def _with(value: Json, change: Callable[[Json], Any]) -> Json:
    out = deepcopy(value)
    change(out)
    return out


def _small(value: Any) -> bool:
    """No amount near the limit of 64 bits, where a change is refused for that reason alone."""
    if isinstance(value, dict):
        return all(_small(v) for v in value.values())
    if isinstance(value, list):
        return len(value) < 100 and all(_small(v) for v in value)
    return not (isinstance(value, str) and value.lstrip("-").isdigit() and len(value) > 14)


# ---------------------------------------------------------------- GF-M47


def _factor(value: Json) -> Fraction:
    return Fraction(1_000_000 + value["discountRatePpmPerPeriod"], 1_000_000)


def _posted(value: Json, out: Json) -> bool:
    """The present cost is the sum of the dated costs, each discounted from its own period."""
    f = _factor(value)
    for side in ("lease", "buy"):
        total = sum((_n(r[f"{side}CostMinor"]) / f**t for t, r in enumerate(out["cashFlows"])), Fraction(0))
        if total != _q(out[f"{side}PresentCostExactMinor"]) or abs(total - _n(out[f"{side}PresentCostMinor"])) * 2 > 1:
            return False
    return True


def _cheaper(_: Json, out: Json) -> bool:
    gap = _q(out["leasePresentCostExactMinor"]) - _q(out["buyPresentCostExactMinor"])
    word = "buy" if gap > 0 else "lease" if gap < 0 else "equal"
    return gap == _q(out["leaseMinusBuyExactMinor"]) and word == out["lowerPresentCost"]


def _break_even(value: Json, out: Json) -> bool:
    """At the break-even residual both cost the same. So the gap is what the residual is above it, discounted."""
    above = _n(value["purchaseResidualMinor"]) - _q(out["breakEvenTerminalResidualExactMinor"])
    return above == _q(out["leaseMinusBuyExactMinor"]) * _factor(value) ** len(value["periods"])


def _both_dearer(value: Json) -> Made:
    """The same payment today on both sides decides nothing."""
    if not _small(value):
        return None

    def add(v: Json) -> None:
        for name in ("purchaseCostMinor", "leaseUpfrontMinor"):
            v[name] = str(_n(v[name]) + 5_000)

    same = ("leaseMinusBuyExactMinor", "breakEvenTerminalResidualExactMinor")
    return _with(value, add), lambda a, b: all(_q(a[k]) == _q(b[k]) for k in same)


def _more_residual(value: Json) -> Made:
    if not _small(value):
        return None
    less = Fraction(700) / _factor(value) ** len(value["periods"])

    def holds(a: Json, b: Json) -> bool:
        down = _q(a["buyPresentCostExactMinor"]) - _q(b["buyPresentCostExactMinor"])
        same = _q(a["leasePresentCostExactMinor"]) == _q(b["leasePresentCostExactMinor"])
        return down == less and same

    more = str(_n(value["purchaseResidualMinor"]) + 700)
    return _with(value, lambda v: v.update(purchaseResidualMinor=more)), holds


# ---------------------------------------------------------------- GF-M19


def _estate(value: Json, out: Json) -> bool:
    """Each unit of the estate is paid, kept for a contested claim, or left over. Nothing else happens to it."""
    pool = max(0, _n(out["netEstateCashMinor"]))
    rows = out["claims"]
    parts = [sum(_n(r[k]) for r in rows) for k in ("paidMinor", "reservedMinor", "unpaidUnreservedMinor")]
    totals = [_n(out["paidMinor"]), _n(out["contestedReserveMinor"])]
    allowed = sum(_n(c["allowedClaimMinor"]) for c in value["claims"])
    cash = _n(value["openingCashMinor"]) - _n(value["estateCostsMinor"])
    cash += sum(_n(a["netRecoveryMinor"]) for a in out["assets"])
    return (
        parts[:2] == totals
        and sum(totals) + _n(out["retainedResidualMinor"]) == pool
        and sum(parts) == allowed
        and cash == _n(out["netEstateCashMinor"])
        and out["conservationResidualMinor"] == "0"
    )


def _ranked(value: Json, out: Json) -> bool:
    """A rank gets the smaller of its claims and what earlier ranks left. Each claim is within one unit of its share."""
    given = [_n(r["paidMinor"]) + _n(r["reservedMinor"]) for r in out["claims"]]
    if any(c["priority"] is None for c in value["claims"]):
        return not any(given) and out["computationStatus"] == "blocked_unresolved_priorities"
    pool = max(0, _n(out["netEstateCashMinor"]))
    for rank in sorted({c["priority"] for c in value["claims"]}):
        tier = [i for i, c in enumerate(value["claims"]) if c["priority"] == rank]
        want = [_n(value["claims"][i]["allowedClaimMinor"]) for i in tier]
        has = min(pool, sum(want))
        if sum(given[i] for i in tier) != has:
            return False
        if any(abs(given[i] * sum(want) - has * w) >= sum(want) for i, w in zip(tier, want, strict=True) if sum(want)):
            return False
        pool -= has
    return True


def _contested(value: Json, out: Json) -> bool:
    kept = ("paidMinor", "reservedMinor")
    return all(r[kept[0 if c["contested"] else 1]] == "0" for c, r in zip(value["claims"], out["claims"], strict=True))


def _turned_labels(value: Json) -> Made:
    """`contested` decides where the money waits, not how much it is."""
    if not value["claims"]:
        return None

    def turn(v: Json) -> None:
        for claim in v["claims"]:
            claim["contested"] = not claim["contested"]

    def holds(a: Json, b: Json) -> bool:
        return [[r["paidMinor"], r["reservedMinor"]] for r in a["claims"]] == [
            [r["reservedMinor"], r["paidMinor"]] for r in b["claims"]
        ]

    return _with(value, turn), holds


def _last_in_line(value: Json) -> Made:
    """A new claim behind all others takes nothing from them."""
    ranks = [c["priority"] for c in value["claims"]]
    if None in ranks or max(ranks, default=0) >= 1000 or not _small(value):
        return None
    new = {"id": "relation", "priority": max(ranks, default=0) + 1, "allowedClaimMinor": "999", "contested": False}
    return _with(value, lambda v: v["claims"].append(new)), lambda a, b: bool(a["claims"] == b["claims"][:-1])


def _cash_and_cost(value: Json) -> Made:
    if not _small(value):
        return None

    def add(v: Json) -> None:
        for name in ("openingCashMinor", "estateCostsMinor"):
            v[name] = str(_n(v[name]) + 321)

    return _with(
        value, add
    ), lambda a, b: a["claims"] == b["claims"] and a["netEstateCashMinor"] == b["netEstateCashMinor"]


# ---------------------------------------------------------------- GF-M02


def _certified(value: Json, out: Json) -> bool:
    """The answer proves itself: feasible, optimal by the KKT conditions, the right one of several, figures exact."""
    shown = dict(out)
    if "volatility" in shown:
        shown["volatility"] = float(shown["volatility"])
    return portfolio.certify(value, shown) == []


def _bound(value: Json, out: Json) -> bool:
    """The product states a digest of its input. It has to be the digest of this input."""
    return bool(out["configurationSha256"] == oracles.configuration_digest(value))


def _weights(out: Json) -> list[Fraction] | None:
    return None if out["weights"] is None else [_q(w["weight"]) for w in out["weights"]]


def _optimal(value: Json) -> bool:
    return bool(value["requestedAssurance"] == "none")


def _more_capital(value: Json) -> Made:
    """Three times the capital is three times each position, at the same weights."""
    if not _optimal(value) or not _small(value["capitalMinor"]):
        return None

    def holds(a: Json, b: Json) -> bool:
        if a["weights"] is None:
            return b["weights"] is None
        sizes = [[_q(w["exposureMinor"]) for w in o["weights"]] for o in (a, b)]
        return _weights(a) == _weights(b) and [3 * x for x in sizes[0]] == sizes[1]

    return _with(value, lambda v: v.update(capitalMinor=str(3 * _n(v["capitalMinor"])))), holds


def _all_returns_up(value: Json) -> Made:
    """One return added to every asset changes no choice, because the weights add up to one."""
    if not _optimal(value):
        return None

    def add(v: Json) -> None:
        returns = v["market"]["expectedReturns"]
        v["market"]["expectedReturns"] = [_decimal(Fraction(r) + Fraction(1, 100)) for r in returns]

    def holds(a: Json, b: Json) -> bool:
        if a["weights"] is None:
            return b["weights"] is None
        up = _q(b["expectedReturn"]) - _q(a["expectedReturn"])
        return _weights(a) == _weights(b) and up == Fraction(1, 100)

    return _with(value, add), holds


def _looser(value: Json) -> Made:
    """More room never makes the best answer worse."""
    if not _optimal(value) or value["limits"]["maxTurnover"] is None:
        return None

    def holds(a: Json, b: Json) -> bool:
        return a["weights"] is None or (b["weights"] is not None and _q(b["objective"]) <= _q(a["objective"]))

    wide = _with(value, lambda v: v["limits"].update(maxTurnover="1"))
    return wide, holds


def _decimal(value: Fraction) -> str:
    """At most twelve decimal places, which is the input format."""
    whole = value * 10**12
    if whole.denominator != 1:
        raise ValueError("too many places")
    sign, digits = "-" if whole < 0 else "", str(abs(whole.numerator)).rjust(13, "0")
    return f"{sign}{digits[:-12]}.{digits[-12:]}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- GF-M79


def _computed(out: Json) -> bool:
    return bool(out["computationStatus"] == "computed")


def _exact_change(value: Json, out: Json) -> bool:
    if not _computed(out):
        return "deltas" not in out
    runs = [{r["metric"]: Fraction(r["value"]) for r in value[s]["results"]} for s in ("baseline", "scenario")]
    for d in out["deltas"]:
        before, after = runs[0][d["metric"]], runs[1][d["metric"]]
        way = "increase" if after > before else "decrease" if after < before else "unchanged"
        relative = before > 0 and after >= 0
        if (_q(d["delta"]), d["direction"]) != (after - before, way) or d["signReversal"] != (before * after < 0):
            return False
        if (d["relativePercentStatus"] == "computed") != relative:
            return False
    return len(out["deltas"]) == len(runs[0])


def _explained(value: Json, out: Json) -> bool:
    """Contributors and residual make up the change. Only a residual of exactly zero is `reconciled`."""
    terms = value["scenario"]["contributors"]
    if not _computed(out):
        return True
    if not terms or value["attributionMetric"] is None:
        return bool(out["attribution"]["status"] == "unavailable")
    change = next(_q(d["delta"]) for d in out["deltas"] if d["metric"] == value["attributionMetric"])
    residual = _q(out["attribution"]["residual"])
    status = "reconciled" if residual == 0 else "contradictory_totals"
    total = sum((Fraction(t["contribution"]) for t in terms), residual)
    return total == change and out["attribution"]["status"] == status


def _shown(value: Json, out: Json) -> bool:
    """Each displayed level, change, relative change and contribution, compared as a number under its name."""
    if not _computed(out):
        return True
    held = {f["id"]: f["value"] for f in out["scenarioPayload"]["facts"]}
    wanted = {f["id"]: f["value"] for f in oracles.facts(value)}
    return all(
        k in held and (held[k] is v is None or (None not in (held[k], v) and Fraction(held[k]) == Fraction(v)))
        for k, v in wanted.items()
    )


def _config_named(value: Json, out: Json) -> bool:
    return not _computed(out) or (_bound(value, out) and out["comparisonId"] == value["comparisonId"])


def _complete(value: Json) -> bool:
    """A request that gets figures. A blocked one has none that a change could move."""
    both = all(value[s]["status"] == "completed" for s in ("baseline", "scenario"))
    return both and _optimal(value)


def _turned_runs(value: Json) -> Made:
    """Seen from the other run, every change has the other sign."""
    if not _complete(value) or value["scenario"]["contributors"] or value["scenario"]["thresholds"]:
        return None

    def turn(v: Json) -> None:
        v["baseline"], v["scenario"] = v["scenario"], v["baseline"]

    def holds(a: Json, b: Json) -> bool:
        both = [{d["metric"]: _q(d["delta"]) for d in o["deltas"]} for o in (a, b)]
        return both[0] == {k: -v for k, v in both[1].items()}

    return _with(value, turn), holds


def _fewer_places(value: Json) -> Made:
    """Rounding is for the reader. It must not reach an exact figure or a decision."""
    if not _complete(value):
        return None
    exact = ("deltas", "thresholds", "attribution")
    other = 0 if value["places"] else 9
    return _with(value, lambda v: v.update(places=other)), lambda a, b: all(a[k] == b[k] for k in exact)


# ---------------------------------------------------------------- the register


def _made(
    model: str,
    version: str,
    operation: str,
    outputs: tuple[Field, ...],
    invariants: dict[str, Holds],
    relations: dict[str, Relation],
    units: tuple[tuple[str, str], ...],
) -> Capability:
    oracle = (oracles.second_oracle(f"{model}/{operation}"),)
    return Capability(model, version, operation, oracle, outputs, invariants, relations, units)


_MONEY_UNITS = (("currency", "currency"), ("minorDigits", "minorDigits"))
ADAPTERS = (
    _made(
        "GF-M47",
        "lease-buy-1.0.0",
        "lease-or-buy",
        (
            *(Field(f"{side}PresentCostExactMinor", _F) for side in ("lease", "buy")),
            *(Field(f"{side}PresentCostMinor", _M) for side in ("lease", "buy")),
            Field("leaseMinusBuyExactMinor", _F),
            Field("breakEvenTerminalResidualExactMinor", _F),
            Field("lowerPresentCost", "text"),
            Field("cashFlows.*.date", "date"),
            Field("cashFlows.*.leaseCostMinor", _M),
            Field("cashFlows.*.buyCostMinor", _M),
        ),
        {"present_cost_is_the_posted_cost": _posted, "gap_and_word_agree": _cheaper, "break_even": _break_even},
        {"the_same_payment_on_both_sides": _both_dearer, "residual_is_discounted_once": _more_residual},
        _MONEY_UNITS,
    ),
    _made(
        "GF-M19",
        "liquidation-1.0.0",
        "liquidation",
        (
            Field("netEstateCashMinor", _M),
            Field("paidMinor", _M),
            Field("contestedReserveMinor", _M),
            Field("retainedResidualMinor", _M),
            *(Field(f"claims.*.{k}", _M) for k in ("paidMinor", "reservedMinor", "unpaidUnreservedMinor")),
            Field("claims.*.cashRecoveryRatio", _F, nullable=True),
            Field("maximumInterimFundingGapMinor", _M),
        ),
        {"estate_is_conserved": _estate, "ranks_in_order": _ranked, "contested_is_never_paid": _contested},
        {
            "contested_moves_no_amount": _turned_labels,
            "a_claim_behind_takes_nothing": _last_in_line,
            "cash_and_cost_cancel": _cash_and_cost,
        },
        _MONEY_UNITS,
    ),
    _made(
        "GF-M02",
        "portfolio-optimiser-1.0.0",
        "portfolio",
        (Field("computationStatus", "text"), Field("configurationSha256", "text")),
        {"certificate": _certified, "answer_names_its_input": _bound},
        {
            "capital_scales_positions": _more_capital,
            "a_common_return_changes_no_weight": _all_returns_up,
            "more_turnover_is_never_worse": _looser,
        },
        (),
    ),
    _made(
        "GF-M79",
        "scenario-comparison-1.0.0",
        "comparison",
        (Field("computationStatus", "text"),),
        {
            "change_is_exact": _exact_change,
            "contributors_and_residual": _explained,
            "display_is_the_rounded_figure": _shown,
            "answer_names_its_input": _config_named,
        },
        {"the_other_way_round": _turned_runs, "rounding_decides_nothing": _fewer_places},
        (),
    ),
)


# ---------------------------------------------------------------- generated inputs


def _money(rng: random.Random) -> str:
    return str(rng.choice([0, rng.randint(1, 9), rng.randint(1, 10**4), rng.randint(1, 10**9)]))


def lease(rng: random.Random) -> Json:
    count, days = rng.randint(1, 8), rng.choice([1, 30, 91, 365])
    stop = rng.choice([None, rng.randint(1, count)])
    start, deposit = date(2026, 1, 1), rng.randint(0, 10**5)

    def period(i: int) -> Json:
        running = stop is None or i <= stop
        return {
            "date": (start + timedelta(days=i * days)).isoformat(),
            "leasePaymentMinor": _money(rng) if running else "0",
            "leaseMaintenanceMinor": _money(rng) if running else "0",
            "replacementServiceMinor": _money(rng) if stop is not None and i > stop else "0",
            "buyMaintenanceMinor": _money(rng),
        }

    return {
        "currency": rng.choice(["USD", "JPY"]),
        "minorDigits": rng.choice([0, 2]),
        "valuationDate": start.isoformat(),
        "periodDays": days,
        "discountRatePpmPerPeriod": rng.choice([0, 100_000, -100_000, rng.randint(-500_000, 2_000_000)]),
        "economicPolicy": "unlevered_pre_tax_no_accounting_policy",
        "servicePolicy": "equivalent_service_horizon_explicit_replacements",
        "purchaseCostMinor": _money(rng),
        "purchaseResidualMinor": _money(rng),
        "leaseUpfrontMinor": _money(rng),
        "leaseDepositMinor": str(deposit),
        "leaseDepositRefundMinor": str(rng.randint(0, deposit)),
        "terminationPeriodIndex": stop,
        "terminationFeeMinor": "0" if stop is None else _money(rng),
        "periods": [period(i) for i in range(1, count + 1)],
        "residualScenariosMinor": [_money(rng) for _ in range(rng.randint(0, 3))],
    }


def liquidation(rng: random.Random) -> Json:
    """Small claims, so that the remainders of a division and ties between them happen often."""
    top = rng.choice([9, 1_000, 10**9])
    unresolved = rng.random() < 0.1
    return {
        "currency": rng.choice(["USD", "JPY"]),
        "minorDigits": rng.choice([0, 2]),
        "valuationDate": "2026-01-01",
        "distributionDate": "2026-12-31",
        "openingCashMinor": str(rng.randint(0, top)),
        "estateCostsMinor": str(rng.randint(0, top)),
        "priorityPolicy": "supplied_rank_contested_reserved_at_rank",
        "assets": [
            {
                "id": f"asset-{i}",
                "bookMinor": str(rng.randint(0, top)),
                "recoveryPpm": rng.choice([0, 500_000, 1_000_000, rng.randint(0, 2_000_000)]),
                "saleCostsMinor": str(rng.randint(0, top // 3)),
                "realisationDate": (date(2026, 1, 1) + timedelta(days=rng.randint(0, 364))).isoformat(),
            }
            for i in range(rng.randint(0, 4))
        ],
        "claims": [
            {
                "id": f"claim-{i}",
                "priority": None if unresolved and i == 0 else rng.randint(0, 2),
                "allowedClaimMinor": str(rng.randint(0, top)),
                "contested": rng.random() < 0.3,
            }
            for i in range(rng.randint(0, 6))
        ],
    }


def choice(rng: random.Random) -> Json:
    """Two or three assets. The covariance is a product of a matrix with itself, so it is valid, and often singular."""
    count = rng.randint(2, 3)
    names = [f"asset-{i}" for i in range(count)]
    rows = [[Fraction(rng.randint(-5, 5), 10) for _ in range(rng.choice([1, count]))] for _ in names]
    width = min(len(r) for r in rows)
    covariance = [[_decimal(sum((a[k] * b[k] for k in range(width)), Fraction(0))) for b in rows] for a in rows]
    cuts = sorted(rng.randint(0, 100) for _ in range(count - 1))
    held = [Fraction(b - a, 100) for a, b in itertools.pairwise([0, *cuts, 100])]
    turning = rng.random() < 0.5
    period = {"start": "2026-01-01", "endExclusive": "2026-02-01", "returnType": "simple"}
    groups = [{"id": "group", "assetIds": names[:2], "maxWeight": _decimal(Fraction(rng.randint(2, 10), 10))}]
    return {
        "market": {
            "currency": "USD",
            "minorDigits": 2,
            "asOfDate": "2026-01-01",
            "period": period,
            "covarianceAsOfDate": "2025-12-31",
            "covariancePeriod": dict(period),
            "returnUnit": "decimal_return",
            "covarianceUnit": "decimal_return_squared",
            "assetIds": names,
            "assetCurrencies": ["USD"] * count,
            "expectedReturns": [_decimal(Fraction(rng.randint(-10, 20), 100)) for _ in names],
            "covarianceAssetIds": list(names),
            "covariance": covariance,
            "expectedReturnsSourceId": "generated-returns",
            "covarianceSourceId": "generated-covariance",
            "ridge": rng.choice(["0", "0.01"]),
        },
        "capitalMinor": str(rng.randint(0, 10**9)),
        "objective": rng.choice(["minimum_variance", "mean_variance"]),
        "riskAversion": rng.choice(["1", "2.5", "10"]),
        "limits": {
            "lower": [rng.choice(["0", "0", "0.1"]) for _ in names],
            "upper": [rng.choice(["1", "1", "0.6", "0.4"]) for _ in names],
            "groups": groups if rng.random() < 0.4 else [],
            "currentWeights": [_decimal(w) for w in held] if turning else None,
            "maxTurnover": rng.choice(["0", "0.1", "0.35"]) if turning else None,
        },
        "requestedAssurance": "none",
    }


def two_runs(rng: random.Random) -> Json:
    names = [f"metric_{i}" for i in range(rng.randint(1, 4))]
    units = [rng.choice(["currency_amount", "percent", "ratio", "count"]) for _ in names]

    def number() -> str:
        return _decimal(Fraction(rng.randint(-(10**6), 10**6), rng.choice([1, 100, 10**6])))

    def a_run(name: str) -> Json:
        return {
            "runId": f"run-{name}",
            "status": "completed",
            "numericalSemanticsId": "semantics-1",
            "scenarioManifestId": f"manifest-{name}",
            "period": {"start": "2026-01-01", "end": "2026-12-31"},
            "horizonMonths": 12,
            "currency": "EUR",
            "results": [
                {"metric": m, "unit": u, "value": rng.choice(["0", number(), number()])}
                for m, u in zip(names, units, strict=True)
            ],
            "contributors": None,
            "thresholds": [],
        }

    out: Json = {
        "requestedAssurance": "none",
        "comparisonId": "generated",
        "baseline": a_run("base"),
        "scenario": a_run("scenario"),
        "attributionMetric": None,
        "places": rng.randint(0, 8),
    }
    if rng.random() < 0.5:
        change = Fraction(out["scenario"]["results"][0]["value"]) - Fraction(out["baseline"]["results"][0]["value"])
        first = Fraction(number())
        rest = change - first + rng.choice([0, 0, 1])
        out["attributionMetric"] = names[0]
        parts = {"price": first, "volume": rest}
        out["scenario"]["contributors"] = [{"id": k, "contribution": _decimal(v)} for k, v in parts.items()]
    if rng.random() < 0.5:
        level = rng.choice([out["scenario"]["results"][0]["value"], number()])
        way = rng.choice(["max", "min"])
        out["scenario"]["thresholds"] = [{"id": "limit", "metric": names[0], "comparison": way, "limit": level}]
    return out


# One fault in one kernel each. The evaluation has to see all of them.
FAULTS: dict[str, tuple[str, str, str]] = {
    "lease-refund-forgotten": ("lease_buy", "checked(lease[refund_index] - refund)", "checked(lease[refund_index])"),
    "lease-fee-one-period-late": ("lease_buy", "penalty if i == terminate", "penalty if i == terminate + 1"),
    "lease-break-even-undiscounted": (
        "lease_buy",
        "(buy_without_residual - lease_cost) * factor**n",
        "(buy_without_residual - lease_cost)",
    ),
    "lease-word-turned": ("lease_buy", '"buy" if difference > 0', '"buy" if difference < 0'),
    "estate-costs-ignored-in-gap": ("liquidation", "daily = {start: -costs}", "daily = {start: 0}"),
    "estate-ranks-turned": (
        "liquidation",
        'for rank in sorted({c["priority"] for c in claims}):',
        'for rank in sorted({c["priority"] for c in claims}, reverse=True):',
    ),
    "estate-pays-contested": ("liquidation", 'reserves if c["contested"] else payments', "payments"),
    "estate-remainder-to-smallest": (
        "waterfall",
        "(-(values[key] - rounded[key]), key)",
        "((values[key] - rounded[key]), key)",
    ),
    "portfolio-vertex-only": ("portfolio_optimiser", "for size in range(n):", "for size in range(n - 1, n):"),
    "portfolio-risk-halved": ("portfolio_optimiser", "else risk\n", "else risk / 2\n"),
    "portfolio-last-of-equals": (
        "portfolio_optimiser",
        "candidate < best",
        "candidate[0] < best[0] or candidate[0] == best[0] and candidate[1] > best[1]",
    ),
    "portfolio-ridge-in-variance": ("portfolio_optimiser", "var = variance(w, q)", "var = variance(w, effective)"),
    "portfolio-turnover-two-way": (
        "portfolio_optimiser",
        "zip(w, current)) / 2)",
        "zip(w, current)))",
    ),
    "comparison-percent-of-scenario": ("scenario_comparison", "d / bv * 100", "d / (sv or bv) * 100"),
    "comparison-limit-is-a-breach": ("scenario_comparison", "lambda v: v <= limit", "lambda v: v < limit"),
    "comparison-negative-baseline": ("scenario_comparison", "elif reversal or bv < 0:", "elif reversal:"),
    "comparison-residual-sign": (
        "scenario_comparison",
        '(scen["results"][m]["value"] - base["results"][m]["value"]) - total',
        'total - (scen["results"][m]["value"] - base["results"][m]["value"])',
    ),
    "comparison-rounds-half-up": (
        "grounding",
        "round_even(",
        "(lambda a, b: (2 * a + b) // (2 * b))(",
    ),
}

GENERATORS: dict[str, Callable[[random.Random], Json]] = {
    "GF-M47/lease-or-buy": lease,
    "GF-M19/liquidation": liquidation,
    "GF-M02/portfolio": choice,
    "GF-M79/comparison": two_runs,
}

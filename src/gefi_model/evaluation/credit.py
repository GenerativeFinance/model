"""Two credit models for the shared evaluation: expected credit loss (GF-M81) and the debt schedule (GF-M48).

The second derivation is the only oracle, as for the models in `adapters`. The invariants and relations follow from
arithmetic and from the published meaning of the outputs. Nothing here says whether a default probability, a loss rate
or a covenant is right. Those are inputs.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from .adapters import _F, _M, _MONEY_UNITS, Holds, Made, _made, _n, _q, _small, _with
from .capability import Field, Relation

Json = dict[str, Any]


def _even(value: Fraction) -> int:
    return round(value)  # Python rounds a fraction half to even


# ---------------------------------------------------------------- GF-M81, expected credit loss


def _posted_once(value: Json, out: Json) -> bool:
    """Each allowance is its exact loss, rounded once. The total is the sum of what was posted."""
    rows = out["exposures"]
    each = all(_n(r["allowanceMinor"]) == _even(_q(r["weightedEcl"])) for r in rows)
    exact = sum((_q(r["weightedEcl"]) for r in rows), Fraction(0))
    total = sum(_n(r["allowanceMinor"]) for r in rows)
    kept = _q(out["exactWeightedEcl"]) == exact and _n(out["allowanceMinor"]) == total
    return each and kept and _q(out["postingRoundingResidual"]) == total - exact


def _weighted(value: Json, out: Json) -> bool:
    weights = {s["id"]: Fraction(s["weight"]) for s in value["scenarios"]}

    def mean(parts: Json) -> Fraction:
        return sum((w * _q(parts[k]) for k, w in weights.items()), Fraction(0))

    each = all(mean(r["scenarioEcl"]) == _q(r["weightedEcl"]) for r in out["exposures"])
    return each and mean(out["scenarioOnlyEcl"]) == _q(out["exactWeightedEcl"])


def _within_exposure(value: Json, out: Json) -> bool:
    """A loss is never negative and never above the largest amount that was owed."""
    top = {e["id"]: max(_n(x) for x in e["eadMinor"]) for e in value["exposures"]}
    if (
        value["framework"] == "cecl"
    ):  # after the forecast a loss rate applies to each period, so the sum has no such cap
        return all(_q(r["weightedEcl"]) >= 0 for r in out["exposures"])
    return all(0 <= _q(r["weightedEcl"]) <= top[r["id"]] for r in out["exposures"])


def _stages(value: Json, out: Json) -> bool:
    held = out["stageAllowancesMinor"]
    if value["framework"] == "cecl":
        return held is None and all(r["stage"] is None for r in out["exposures"])
    sums = {str(k): sum(_n(r["allowanceMinor"]) for r in out["exposures"] if r["stage"] == k) for k in (1, 2, 3)}
    return {k: _n(v) for k, v in held.items()} == sums


def _bridged(value: Json, out: Json) -> bool:
    """What was there, and every movement, give what is there now."""
    bridge = out["bridge"]
    opening = sum(_n(a["allowanceMinor"]) for a in value["priorAllowances"])
    moved = sum(_n(v) for v in bridge["movements"].values())
    ends = (_n(bridge["openingMinor"]), _n(bridge["closingMinor"])) == (opening, _n(out["allowanceMinor"]))
    return ends and opening + moved == _n(bridge["closingMinor"]) and _n(bridge["residualMinor"]) == 0


def _moved_for_a_reason(value: Json, out: Json) -> bool:
    """New, gone, another stage, or measured again: each change of an allowance is in the kind that it belongs to."""
    before = {a["id"]: (_n(a["allowanceMinor"]), a["stage"]) for a in value["priorAllowances"]}
    kinds: dict[str, int] = {}
    for r in out["exposures"]:
        now = _n(r["allowanceMinor"])
        was, stage = before.pop(r["id"], (0, "new"))
        kind = "new_exposures" if stage == "new" else f"transfer_stage_{stage}_to_{r['stage']}"
        kind = "remeasurement" if stage == r["stage"] else kind
        kinds[kind] = kinds.get(kind, 0) + now - was
    kinds["derecognised"] = -sum(amount for amount, _ in before.values())
    held = {k: _n(v) for k, v in out["bridge"]["movements"].items()}
    return all(held.get(k, 0) == kinds.get(k, 0) for k in held.keys() | kinds.keys())


def _double_exposure(value: Json) -> Made:
    if not _small(value):
        return None

    def change(v: Json) -> None:
        for e in v["exposures"]:
            e["eadMinor"] = [str(2 * _n(x)) for x in e["eadMinor"]]

    return _with(value, change), lambda a, b: 2 * _q(a["exactWeightedEcl"]) == _q(b["exactWeightedEcl"])


def _other_order(value: Json) -> Made:
    """Neither the order of the loans nor that of the scenarios is information."""

    def change(v: Json) -> None:
        v["exposures"].reverse()
        v["scenarios"].reverse()

    same = ("allowanceMinor", "exactWeightedEcl", "scenarioOnlyEcl", "stageAllowancesMinor", "bridge")
    return _with(value, change), lambda a, b: all(a[k] == b[k] for k in same)


def _life_after_a_year(value: Json) -> Made:
    """A loan that moves from stage 1 to stage 2 is measured over its life, which never lowers the loss."""
    if value["framework"] != "ifrs9" or value["policy"]["stageAssignment"] != "supplied":
        return None
    if not any(e["stage"] == 1 for e in value["exposures"]):
        return None

    def change(v: Json) -> None:
        for e in v["exposures"]:
            e["stage"] = 2 if e["stage"] == 1 else e["stage"]

    return _with(value, change), lambda a, b: _q(a["exactWeightedEcl"]) <= _q(b["exactWeightedEcl"])


def _no_discount(value: Json) -> Made:
    if value["framework"] != "cecl" or value["policy"]["discounting"] != "eir":
        return None
    changed = _with(value, lambda v: v["policy"].update(discounting="undiscounted"))
    return changed, lambda a, b: _q(a["exactWeightedEcl"]) <= _q(b["exactWeightedEcl"])


def _nothing_is_lost(value: Json) -> Made:
    """With a loss rate of zero everywhere no allowance is left. A model that adds something shows it here."""

    def change(v: Json) -> None:
        for e in v["exposures"]:
            e["lgd"] = {s: ["0"] * len(curve) for s, curve in e["lgd"].items()}
        if v["framework"] == "cecl":
            v["policy"]["historicalLossRate"] = "0"

    return _with(value, change), lambda a, b: _q(b["exactWeightedEcl"]) == 0 and _n(b["allowanceMinor"]) == 0


# ---------------------------------------------------------------- GF-M48, debt schedule


def _loans_roll(value: Json, out: Json) -> bool:
    """Nothing is lost between two periods, and each balance follows from its movements."""
    before = {f["id"]: _n(f["openingPrincipalMinor"]) for f in value["facilities"]}
    for period in out["periods"]:
        for r in period["facilities"]:
            paid = _n(r["mandatoryPrincipalPaidMinor"]) + _n(r["sweepPrincipalPaidMinor"])
            if _n(r["openingPrincipalMinor"]) != before[r["facilityId"]]:
                return False
            before[r["facilityId"]] += _n(r["drawMinor"]) - paid
            if _n(r["closingPrincipalMinor"]) != before[r["facilityId"]] or before[r["facilityId"]] < 0:
                return False
    return True


_PAID = ("feesPaidMinor", "interestPaidMinor", "mandatoryPrincipalPaidMinor", "sweepPrincipalPaidMinor")


def _cash_rolls(value: Json, out: Json) -> bool:
    cash = _n(value["openingCashMinor"])
    for given, period in zip(value["periods"], out["periods"], strict=False):  # it stops after a missed payment
        rows = period["facilities"]
        drawn, paid = sum(_n(r["drawMinor"]) for r in rows), sum(_n(r[k]) for r in rows for k in _PAID)
        if _n(period["openingCashMinor"]) != cash or _n(period["cashPaidMinor"]) != paid:
            return False
        cash += _n(given["operatingCashFlowMinor"]) + drawn - paid
        if (
            _n(period["closingCashMinor"]) != cash
            or sum(_n(e["amountMinor"]) for e in period["cashEvents"]) != drawn - paid
        ):
            return False
    return True


def _in_priority(value: Json, out: Json) -> bool:
    """Fees, interest and principal of one loan, then of the next. After the first gap nobody gets anything."""
    pairs = (
        ("feesDueMinor", "feesPaidMinor"),
        ("interestDueMinor", "interestPaidMinor"),
        ("mandatoryPrincipalDueMinor", "mandatoryPrincipalPaidMinor"),
    )
    for period in out["periods"]:
        gap = False
        for r in sorted(period["facilities"], key=lambda r: int(r["priority"])):
            for due, paid in pairs:
                if gap and _n(r[paid]):
                    return False
                gap = gap or _n(r[paid]) < _n(r[due])
        if gap and any(_n(r["sweepPrincipalPaidMinor"]) for r in period["facilities"]):
            return False
    return True


def _segments(value: Json, out: Json) -> bool:
    """The rate segments cover the period without a hole, and the yearly cost follows from them."""
    for period in out["periods"]:
        for r in period["facilities"]:
            day, share = period["startDate"], Fraction(0)
            for s in r["segments"]:
                if s["startDate"] != day:
                    return False
                day = s["endExclusive"]
                share += Fraction(int(s["yearFractionNumerator"]), int(s["yearFractionDenominator"]))
            base = _n(r["principalBeforePaymentMinor"]) * share
            cost, owed = r["annualizedAccrualCost"], _n(r["accruedInterestMinor"]) + _n(r["accruedFeesMinor"])
            told = _q(cost) if cost["status"] == "finite" else None
            if day != period["endExclusive"] or told != (owed / base if base else None):
                return False
    return True


def _due_later(value: Json, out: Json) -> bool:
    """What is still owed, by the day on which it is due."""
    for period in out["periods"]:
        owed: dict[str, int] = {}
        for r in period["facilities"]:
            owed[r["maturityDate"]] = owed.get(r["maturityDate"], 0) + _n(r["closingPrincipalMinor"])
        held = {k: _n(v) for k, v in period["remainingMaturityConcentrationMinor"].items()}
        if any(held.get(k, 0) != owed.get(k, 0) for k in held.keys() | owed.keys()):
            return False
    return True


def _said_twice(value: Json) -> Made:
    """A quote that repeats the rate in force splits a segment and moves no amount."""
    first = value["periods"][0]
    start, end = date.fromisoformat(first["startDate"]), date.fromisoformat(first["endExclusive"])
    middle = (start + timedelta(days=(end - start).days // 2)).isoformat()
    if middle <= first["startDate"]:
        return None

    def change(v: Json) -> None:
        for f in v["facilities"]:
            path = f["ratePath"]
            if all(q["effectiveDate"] != middle for q in path):
                known = [q for q in path if q["effectiveDate"] < middle]
                path.insert(len(known), {**known[-1], "effectiveDate": middle})

    def amounts(o: Json) -> list[Any]:
        return [
            [{k: v for k, v in r.items() if k != "segments"} for r in p["facilities"]] + [p["closingCashMinor"]]
            for p in o["periods"]
        ]

    return _with(value, change), lambda a, b: amounts(a) == amounts(b)


def _listed_backwards(value: Json) -> Made:
    """Who is paid first is in `priority` and not in the order of a list."""

    def change(v: Json) -> None:
        v["facilities"].reverse()
        for p in v["periods"]:
            p["actions"].reverse()

    def amounts(o: Json) -> list[Json]:
        cash = ("closingCashMinor", "cashPaidMinor", "fundingShortfallMinor")
        return [{r["facilityId"]: r for r in p["facilities"]} | {k: p[k] for k in cash} for p in o["periods"]]

    return _with(value, change), lambda a, b: amounts(a) == amounts(b)


def _more_cash(value: Json) -> Made:
    """More cash on the first day never leaves a larger gap in the first period."""
    if not _small(value):
        return None

    def gap(o: Json) -> int:
        return _n(o["periods"][0]["fundingShortfallMinor"])

    changed = _with(value, lambda v: v.update(openingCashMinor=str(_n(v["openingCashMinor"]) + 1_000)))
    return changed, lambda a, b: gap(b) <= gap(a) <= gap(b) + 2_000


def _no_sweep(value: Json) -> Made:
    if not value["sweepPpm"]:
        return None

    def swept(o: Json) -> int:
        return sum(_n(r["sweepPrincipalPaidMinor"]) for r in o["periods"][0]["facilities"])

    def holds(a: Json, b: Json) -> bool:
        kept = _n(b["periods"][0]["closingCashMinor"]) - _n(a["periods"][0]["closingCashMinor"])
        return swept(b) == 0 and kept == swept(a)

    return _with(value, lambda v: v.update(sweepPpm=0)), holds


_LOAN = (
    "openingPrincipalMinor",
    "drawMinor",
    "deniedDrawMinor",
    "accruedInterestMinor",
    "accruedFeesMinor",
    "interestDueMinor",
    "feesDueMinor",
    "mandatoryPrincipalDueMinor",
    *_PAID,
    "closingPrincipalMinor",
    "unpaidInterestMinor",
    "unpaidFeesMinor",
    "undrawnCapacityMinor",
)
_ECL_HOLDS: dict[str, Holds] = {
    "allowance_is_rounded_once": _posted_once,
    "scenarios_are_weighted": _weighted,
    "loss_within_the_exposure": _within_exposure,
    "stages_add_up": _stages,
    "bridge_reconciles": _bridged,
    "each_movement_has_its_kind": _moved_for_a_reason,
}
_ECL_MOVES: dict[str, Relation] = {
    "twice_the_exposure": _double_exposure,
    "order_is_no_information": _other_order,
    "a_life_is_not_less_than_a_year": _life_after_a_year,
    "discounting_never_adds": _no_discount,
    "nothing_lost_nothing_set_aside": _nothing_is_lost,
}
_DEBT_HOLDS: dict[str, Holds] = {
    "loans_roll_forward": _loans_roll,
    "cash_rolls_forward": _cash_rolls,
    "paid_in_priority": _in_priority,
    "segments_cover_the_period": _segments,
    "debt_by_due_date": _due_later,
}
_DEBT_MOVES: dict[str, Relation] = {
    "a_repeated_rate_moves_nothing": _said_twice,
    "order_is_no_information": _listed_backwards,
    "more_cash_no_larger_gap": _more_cash,
    "without_a_sweep_the_cash_stays": _no_sweep,
}
CREDIT = (
    _made(
        "GF-M81",
        "ecl-1.0.0",
        "expected-loss",
        (
            Field("framework", "text"),
            Field("allowanceMinor", _M),
            Field("exactWeightedEcl", _F),
            Field("postingRoundingResidual", _F),
            Field("exposures.*.allowanceMinor", _M),
            Field("exposures.*.weightedEcl", _F),
            Field("exposures.*.weightedLifetimePd", _F),
            Field("exposures.*.stage", "integer", nullable=True),
            Field("exposures.*.measurement", "text"),
            Field("exposures.*.horizonPeriods", "integer"),
            *(Field(f"bridge.{k}Minor", _M) for k in ("opening", "closing", "residual")),
        ),
        _ECL_HOLDS,
        _ECL_MOVES,
        _MONEY_UNITS,
    ),
    _made(
        "GF-M48",
        "debt-1.0.0",
        "schedule",
        (
            Field("computationStatus", "text"),
            Field("fundingStatus", "text"),
            Field("periods.*.cashEvents.*.amountMinor", _M),
            *(
                Field(f"periods.*.{k}Minor", _M)
                for k in ("openingCash", "draws", "cashPaid", "closingCash", "fundingShortfall", "unpaidMandatory")
            ),
            *(Field(f"periods.*.facilities.*.{k}", _M) for k in _LOAN),
        ),
        _DEBT_HOLDS,
        _DEBT_MOVES,
        _MONEY_UNITS,
    ),
)


# ---------------------------------------------------------------- generated inputs


def _part(rng: random.Random, most: int) -> str:
    """A share of one as decimal text with four places, at most `most` / 10000."""
    k = rng.choice([0, most, rng.randint(0, most)])
    return "1" if k == 10_000 else f"0.{k:04d}"


def _owed(rng: random.Random) -> str:
    return str(rng.choice([0, rng.randint(1, 99), rng.randint(1, 10**6), rng.randint(1, 10**11)]))


def loss(rng: random.Random) -> Json:
    framework, year = rng.choice(["ifrs9", "cecl"]), rng.choice([1, 4, 12])
    weights = rng.choice([["1"], ["0.5", "0.5"], ["0.2", "0.3", "0.5"], ["0", "1"], ["0.333", "0.667"]])
    names = [f"s{i}" for i in range(len(weights))]
    supplied = rng.random() < 0.5
    policy: Json
    if framework == "ifrs9":
        policy = {
            "stageAssignment": "supplied" if supplied else "lifetime_pd_ratio_rule",
            "sicrLifetimePdRatio": rng.choice(["2", "1.5", "3"]),
            "dpdBackstop": 30,
        }
    else:
        later = rng.choice([0, 1, 4])
        policy = {
            "forecastPeriods": rng.randint(1, 6),
            "reversionPeriods": later,
            "reversion": "straight_line" if later else "immediate",
            "historicalLossRate": _part(rng, 300),
            "discounting": rng.choice(["eir", "undiscounted"]),
        }

    def loan(i: int) -> Json:
        life = rng.randint(1, 16)
        out: Json = {
            "id": f"loan-{i}",
            "eadMinor": [_owed(rng) for _ in range(life)],
            "eirPpm": rng.choice([0, 50_000, rng.randint(0, 1_000_000)]),
            "marginalPd": {s: [_part(rng, 10_000 // life) for _ in range(life)] for s in names},
            "lgd": {s: [_part(rng, 10_000) for _ in range(life)] for s in names},
        }
        if framework == "cecl":
            return out
        impaired, risky = rng.random() < 0.2, any(Fraction(p) for curve in out["marginalPd"].values() for p in curve)
        stage = 3 if impaired else rng.choice([1, 2])
        return out | {
            "stage": stage if supplied else None,
            # Zero at the start and zero now: no document says which stage that is.
            "originationLifetimePd": None if supplied else (_part(rng, 5_000) if risky else "0.01"),
            "daysPastDue": rng.choice([0, 29, 30, 90]),
            "creditImpaired": impaired,
        }

    loans = [loan(i) for i in range(rng.randint(1, 5))]
    known = [e["id"] for e in loans if rng.random() < 0.5] + ["loan-gone"] * rng.randint(0, 1)
    return {
        "requestedAssurance": "none",
        "framework": framework,
        "currency": rng.choice(["USD", "JPY"]),
        "minorDigits": rng.choice([0, 2]),
        "reportingDate": "2026-12-31",
        "periodsPerYear": year,
        "policy": policy,
        "scenarios": [{"id": s, "weight": w} for s, w in zip(names, weights, strict=True)],
        "exposures": loans,
        "priorAllowances": [
            {"id": k, "allowanceMinor": _owed(rng), "stage": rng.randint(1, 3) if framework == "ifrs9" else None}
            for k in known
        ],
    }


def mortgages(count: int, years: int = 30) -> Json:
    """Plain monthly loans at 4%, 4.125%, 4.25% and so on, measured over their whole life."""
    life = 12 * years
    return {
        "requestedAssurance": "none",
        "framework": "cecl",
        "currency": "USD",
        "minorDigits": 2,
        "reportingDate": "2026-12-31",
        "periodsPerYear": 12,
        "policy": {
            "forecastPeriods": 12,
            "reversionPeriods": 0,
            "reversion": "immediate",
            "historicalLossRate": "0.0001",
            "discounting": "eir",
        },
        "scenarios": [{"id": "base", "weight": "1"}],
        "exposures": [
            {
                "id": f"loan-{i}",
                "eadMinor": ["10000000"] * life,
                "eirPpm": 40_000 + 1_250 * i,
                "marginalPd": {"base": ["0.0005"] * life},
                "lgd": {"base": ["0.4"] * life},
            }
            for i in range(count)
        ],
        "priorAllowances": [],
    }


def debt(rng: random.Random) -> Json:
    ends, day = [], date(rng.choice([2027, 2028]), rng.choice([1, 11]), rng.choice([1, 15]))
    start = day
    for _ in range(rng.randint(1, 5)):
        day += timedelta(days=rng.choice([1, 30, 31, 91, 365]))
        ends.append(day)
    far = day + timedelta(days=400)

    def facility(i: int, priority: int) -> Json:
        limit = rng.choice([1, rng.randint(1, 10**4), rng.randint(1, 10**9)])
        quotes = sorted({start - timedelta(days=5), *(start + timedelta(days=rng.randint(0, 300)) for _ in range(2))})
        return {
            "id": f"loan-{i}",
            "kind": rng.choice(["term", "revolver", "note"]),
            "priority": priority,
            "commitmentMinor": str(limit),
            "openingPrincipalMinor": str(rng.choice([0, limit, rng.randint(0, limit)])),
            "openingUnpaidInterestMinor": rng.choice(["0", "0", "7"]),
            "openingUnpaidFeesMinor": rng.choice(["0", "0", "3"]),
            "drawPolicy": "up_to_commitment",
            "prepayAllowed": rng.random() < 0.7,
            "maturityDate": rng.choice([*ends, far, far]).isoformat(),
            "referenceFloorPpm": rng.choice([0, 10_000]),
            "spreadPpm": rng.choice([0, 25_000, rng.randint(0, 200_000)]),
            "undrawnFeePpm": rng.choice([0, 5_000]),
            "dayCount": rng.choice(["ACT/365F", "ACT/360", "ACT/ACT_ISDA"]),
            "ratePath": [
                {"effectiveDate": q.isoformat(), "referenceRatePpm": rng.randint(-20_000, 90_000)} for q in quotes
            ],
            "prepaymentFeePolicy": "none",
            "interestCapitalization": "none",
            "arrearsPolicy": "stop_on_missed_mandatory",
        }

    count = rng.randint(1, 4)
    order = rng.sample(range(20), count)
    loans = [facility(i, p) for i, p in enumerate(order)]
    begins = [start, *ends[:-1]]

    def action(f: Json, begin: date) -> Json:
        over = f["maturityDate"] <= begin.isoformat()
        return {
            "facilityId": f["id"],
            "drawMinor": "0" if over else rng.choice(["0", "0", _owed(rng)]),
            "scheduledPrincipalMinor": rng.choice(["0", _owed(rng)]),
            "fixedFeeMinor": "0" if over else rng.choice(["0", "5"]),
        }

    rich = rng.random() < 0.7  # with little cash a payment is missed and the schedule stops
    cash = rng.randint(10**9, 10**11) if rich else rng.randint(-100, 10**5)
    tight = max(0, cash - rng.randint(0, 10**9))  # so that the reserve decides how much is swept
    return {
        "currency": rng.choice(["USD", "JPY"]),
        "minorDigits": rng.choice([0, 2]),
        "openingCashMinor": str(cash),
        "reserveCashMinor": rng.choice(["0", _owed(rng), str(tight), str(tight)]),
        "sweepPpm": rng.choice([0, 500_000, 1_000_000, 333_333]),
        "waterfall": "facility_priority_fees_interest_principal_then_sweep",
        "facilities": loans,
        "periods": [
            {
                "startDate": a.isoformat(),
                "endExclusive": b.isoformat(),
                "operatingCashFlowMinor": str(rng.randint(-(10**5), 10**6)),
                "actions": [action(f, a) for f in loans],
            }
            for a, b in zip(begins, ends, strict=True)
        ],
    }


# An exact fraction can have more digits than Python turns into text. The kernel then stops with a bare ValueError. This
# edit lifts that limit in a copy, to show that nothing else is wrong. It is not a proposal for the product.
_IMPORT = "from fractions import Fraction\n"
LONG_NUMBERS = ("ecl", _IMPORT, f"import sys\n{_IMPORT}\nsys.set_int_max_str_digits(0)\n")

# One fault in one kernel each. The evaluation has to see all of them.
CREDIT_FAULTS: dict[str, tuple[str, str, str]] = {
    "loss-a-year-is-four-periods": ("ecl", "twelve = m  #", "twelve = 4  #"),
    "loss-stage-two-measured-for-a-year": (
        "ecl",
        "if stage == 1:\n                horizon",
        "if stage < 3:\n                horizon",
    ),
    "loss-discounted-from-the-start": ("ecl", "ead[t] * discount[t + 1]", "ead[t] * discount[t]"),
    "loss-yearly-rate-every-period": ("ecl", "discount[t - 1] / (1 + eir / m)", "discount[t - 1] / (1 + eir)"),
    "loss-ratio-has-to-exceed": ("ecl", "lifetime_pd / origin >= sicr", "lifetime_pd / origin > sicr"),
    "loss-backstop-one-day-late": ("ecl", "if dpd >= backstop:", "if dpd > backstop:"),
    "loss-reverts-one-period-early": (
        "ecl",
        "Fraction(k - forecast, reversion + 1)",
        "Fraction(k - forecast, reversion)",
    ),
    "loss-impaired-uses-the-last-exposure": ("ecl", "loss = lgd[s][0] * ead[0]", "loss = lgd[s][0] * ead[-1]"),
    "loss-derecognised-forgotten": ("ecl", 'add("derecognised", -v)', 'add("derecognised", 0)'),
    "debt-floor-after-the-spread": (
        "debt",
        'max(current, facility["referenceFloorPpm"]) + facility["spreadPpm"]',
        'max(current + facility["spreadPpm"], facility["referenceFloorPpm"])',
    ),
    "debt-leap-year-ignored": ("debt", "366 if calendar.isleap(a.year) else 365", "365"),
    "debt-reserve-is-swept": ("debt", "max(0, cash - reserve) * sweep", "max(0, cash) * sweep"),
    "debt-fee-on-the-whole-commitment": (
        "debt",
        'amount(f["commitmentMinor"]) - principal if maturity > start else 0',
        'amount(f["commitmentMinor"]) if maturity > start else 0',
    ),
    "debt-priority-turned": (
        "debt",
        'facilities.sort(key=lambda f: f["priority"])',
        'facilities.sort(key=lambda f: -f["priority"])',
    ),
    "debt-sweeps-what-may-not-be-prepaid": ("debt", 'if f["prepayAllowed"] else 0', "if True else 0"),
    "debt-shortfall-without-the-reserve": ("debt", "mandatory_unpaid + max(0, reserve - cash)", "mandatory_unpaid + 0"),
}
CREDIT_GENERATORS: dict[str, Callable[[random.Random], Json]] = {
    "GF-M81/expected-loss": loss,
    "GF-M48/schedule": debt,
}

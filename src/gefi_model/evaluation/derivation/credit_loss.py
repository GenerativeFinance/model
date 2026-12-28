"""GF-M81 expected credit loss (`ecl-1.0.0`), an independent second derivation.

Derived only from these documents, without sight of any implementation or reference study:
ecl-1.0.0.json (declaration), GF-M81.json (protocol), BANKING-BOOK-HANDOFF.md (handoff),
allowance-bridge-view.md (bridge view), ECL-SCENARIO-WEIGHT-BRIDGE.md, cecl-ifrs9-ecl-engine.md (model note) and
NUMERICAL-CONVENTIONS.md (conventions).

Method: Horner's rule backwards from the last loss period, in integers over one common scale, with a single division
at the end. No discount factor is formed for a single period. A CECL reversion rate is a blend of two fixed rates.

The documents name one refusal code, `INPUT_FIELDS`, and one blocked code, `UNSUPPORTED_CAPABILITY`.
Every other code here is a label of this module. Do not compare those with the product.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

INT64_MAX = 2**63 - 1
MILLION = 1_000_000
MAX_PERIODS = 1200
MAX_ROWS = 2000
MAX_SCENARIOS = 16
TOP_FIELDS = frozenset(
    [
        "requestedAssurance",
        "currency",
        "minorDigits",
        "reportingDate",
        "periodsPerYear",
        "scenarios",
        "framework",
        "policy",
        "exposures",
        "priorAllowances",
    ]
)
IFRS9_POLICY_FIELDS = frozenset(["stageAssignment", "sicrLifetimePdRatio", "dpdBackstop"])
CECL_POLICY_FIELDS = frozenset(
    ["forecastPeriods", "reversionPeriods", "reversion", "historicalLossRate", "discounting"]
)
CECL_EXPOSURE_FIELDS = frozenset(["id", "eadMinor", "eirPpm", "marginalPd", "lgd"])
IFRS9_EXPOSURE_FIELDS = CECL_EXPOSURE_FIELDS | {"stage", "originationLifetimePd", "daysPastDue", "creditImpaired"}
MEASUREMENTS = {1: "twelve_month", 2: "lifetime", 3: "lifetime_credit_impaired"}

Curves = dict[str, list[Fraction]]


class Refused(ValueError):
    """An input the documents do not allow. Only the code `INPUT_FIELDS` comes from a document."""

    def __init__(self, code: str, field: str = "") -> None:
        super().__init__(f"{code}: {field}" if field else code)
        self.code = code
        self.field = field


@dataclass(frozen=True)
class Ifrs9Policy:
    """Declaration, `ifrs9Policy`."""

    supplied: bool
    ratio: Fraction
    backstop: int


@dataclass(frozen=True)
class CeclPolicy:
    """Declaration, `ceclPolicy`."""

    forecast: int
    reversion: int
    historical: Fraction
    discounted: bool


@dataclass(frozen=True)
class Exposure:
    """The fields both frameworks share."""

    name: str
    ead: list[int]
    eir_ppm: int
    pd: Curves
    lgd: Curves


@dataclass(frozen=True)
class Staging:
    """The fields only an IFRS 9 exposure has."""

    supplied: int | None
    origination_pd: Fraction | None
    days_past_due: int
    impaired: bool


@dataclass(frozen=True)
class Measured:
    """One exposure after measurement."""

    name: str
    stage: int | None
    reasons: list[str] | None
    horizon: int
    lifetime_pd: Fraction
    scenario_ecl: dict[str, Fraction]
    ecl: Fraction
    allowance: int


def need_fields(value: Any, names: frozenset[str], field: str) -> Mapping[str, Any]:
    """Handoff: a framework crossover fails with `INPUT_FIELDS`. Conventions: missing and unknown inputs fail."""
    if not isinstance(value, Mapping) or set(value) != names:
        raise Refused("INPUT_FIELDS", field)
    return value


def need_list(value: Any, low: int, high: int, field: str) -> Sequence[Any]:
    """Declaration, `minItems` and `maxItems`."""
    if not isinstance(value, list | tuple) or not low <= len(value) <= high:
        raise Refused("INVALID_LIST", field)
    return value


def need_text(value: Any, pattern: str, field: str) -> str:
    """Declaration, a string with a pattern."""
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise Refused("INVALID_TEXT", field)
    return value


def need_choice(value: Any, choices: tuple[str, ...], field: str) -> str:
    """Declaration, `enum` of strings."""
    if not isinstance(value, str) or value not in choices:
        raise Refused("INVALID_CHOICE", field)
    return value


def need_id(value: Any, field: str) -> str:
    """Declaration, `$defs.id`."""
    return need_text(value, r"[A-Za-z0-9_-]{1,128}", field)


def need_minor(value: Any, field: str) -> int:
    """Declaration, `$defs.minor` and `units.money`: nonnegative and within signed 64 bits."""
    amount = int(need_text(value, r"0|[1-9][0-9]{0,18}", field))
    if amount > INT64_MAX:
        raise Refused("AMOUNT_RANGE", field)
    return amount


def need_unit(value: Any, field: str) -> Fraction:
    """Declaration, `$defs.unit`: a decimal string from 0 to 1. The pattern also lets negative zero in."""
    return Fraction(need_text(value, r"0(\.[0-9]{1,12})?|1(\.0{1,12})?|-0(\.0{1,12})?", field))


def need_integer(value: Any, low: int, high: int, field: str) -> int:
    """Declaration, an integer between two bounds. A boolean is not an integer."""
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused("INVALID_INTEGER", field)
    return value


def need_date(value: Any, field: str) -> str:
    """Conventions, "Time": a strict real Gregorian YYYY-MM-DD date."""
    text = need_text(value, r"[0-9]{4}-[0-9]{2}-[0-9]{2}", field)
    try:
        dt.date(int(text[:4]), int(text[5:7]), int(text[8:]))
    except ValueError as error:
        raise Refused("INVALID_DATE", field) from error
    return text


def need_unique(names: Sequence[str], field: str) -> None:
    """Declaration, `validation`: duplicate identities are refused."""
    if len(set(names)) != len(names):
        raise Refused("DUPLICATE_ID", field)


def read_weights(value: Any) -> dict[str, Fraction]:
    """Handoff: scenario weights must sum to exactly 1. The protocol runs a weight of zero, so zero is allowed."""
    rows = [
        need_fields(row, frozenset(["id", "weight"]), "scenarios")
        for row in need_list(value, 1, MAX_SCENARIOS, "scenarios")
    ]
    names = [need_id(row["id"], "scenarios.id") for row in rows]
    need_unique(names, "scenarios.id")
    weights = {name: need_unit(row["weight"], "scenarios.weight") for name, row in zip(names, rows, strict=True)}
    if sum(weights.values()) != 1:
        raise Refused("WEIGHT_SUM", "scenarios.weight")
    return weights


def read_ifrs9_policy(value: Any) -> Ifrs9Policy:
    """Declaration, `ifrs9Policy`."""
    row = need_fields(value, IFRS9_POLICY_FIELDS, "policy")
    assignment = need_choice(row["stageAssignment"], ("supplied", "lifetime_pd_ratio_rule"), "policy.stageAssignment")
    ratio = need_text(row["sicrLifetimePdRatio"], r"[1-9][0-9]{0,6}(\.[0-9]{1,12})?", "policy.sicrLifetimePdRatio")
    backstop = need_integer(row["dpdBackstop"], 1, 365, "policy.dpdBackstop")
    return Ifrs9Policy(assignment == "supplied", Fraction(ratio), backstop)


def read_cecl_policy(value: Any) -> CeclPolicy:
    """Declaration, `ceclPolicy`: immediate reversion has 0 reversion periods, straight-line has at least 1."""
    row = need_fields(value, CECL_POLICY_FIELDS, "policy")
    forecast = need_integer(row["forecastPeriods"], 1, MAX_PERIODS, "policy.forecastPeriods")
    kind = need_choice(row["reversion"], ("immediate", "straight_line"), "policy.reversion")
    low, high = (0, 0) if kind == "immediate" else (1, MAX_PERIODS)
    reversion = need_integer(row["reversionPeriods"], low, high, "policy.reversionPeriods")
    historical = need_unit(row["historicalLossRate"], "policy.historicalLossRate")
    discounting = need_choice(row["discounting"], ("eir", "undiscounted"), "policy.discounting")
    return CeclPolicy(forecast, reversion, historical, discounting == "eir")


def read_curves(value: Any, names: frozenset[str], life: int, field: str) -> Curves:
    """Declaration, `validation`: the keys match the scenarios and each curve covers the exposure's whole life."""
    if not isinstance(value, Mapping) or set(value) != names:
        raise Refused("SCENARIO_KEYS", field)
    curves: Curves = {}
    for name, raw in value.items():
        points = need_list(raw, 1, MAX_PERIODS, field)
        if len(points) != life:
            raise Refused("CURVE_LENGTH", field)
        curves[name] = [need_unit(point, field) for point in points]
    return curves


def read_exposure(row: Mapping[str, Any], names: frozenset[str]) -> Exposure:
    """Read the shared fields. Handoff: the cumulative PD per scenario must not be above 1."""
    name = need_id(row["id"], "exposures.id")
    ead = [need_minor(item, "eadMinor") for item in need_list(row["eadMinor"], 1, MAX_PERIODS, "eadMinor")]
    eir_ppm = need_integer(row["eirPpm"], 0, MILLION, "eirPpm")
    pd = read_curves(row["marginalPd"], names, len(ead), "marginalPd")
    lgd = read_curves(row["lgd"], names, len(ead), "lgd")
    if any(sum(curve) > 1 for curve in pd.values()):
        raise Refused("CUMULATIVE_PD", "marginalPd")
    return Exposure(name, ead, eir_ppm, pd, lgd)


def read_staging(row: Mapping[str, Any], policy: Ifrs9Policy) -> Staging:
    """Declaration, `missingValues`: a supplied stage or an origination PD, never both and never neither."""
    if (row["stage"] is None) == policy.supplied or (row["originationLifetimePd"] is None) != policy.supplied:
        raise Refused("STAGE_ASSIGNMENT", "stage/originationLifetimePd")
    stage = need_integer(row["stage"], 1, 3, "stage") if policy.supplied else None
    origination = None if policy.supplied else need_unit(row["originationLifetimePd"], "originationLifetimePd")
    days = need_integer(row["daysPastDue"], 0, 36_500, "daysPastDue")
    impaired = row["creditImpaired"]
    if not isinstance(impaired, bool):
        raise Refused("INVALID_BOOLEAN", "creditImpaired")
    # Handoff: "A credit-impaired exposure must be stage 3." The reverse is not stated, so it is not enforced.
    if impaired and stage in (1, 2):
        raise Refused("CREDIT_IMPAIRED_STAGE", "stage")
    return Staging(stage, origination, days, impaired)


def assign_stage(staging: Staging, policy: Ifrs9Policy, lifetime_pd: Fraction) -> tuple[int, list[str]]:
    """Protocol, `stage-rule-violation-count`; the reasons come from the enum in the output schema."""
    if staging.supplied is not None:
        return staging.supplied, ["supplied_stage"]
    if staging.impaired:
        return 3, ["credit_impaired"]
    origination = staging.origination_pd or Fraction(0)
    # Protocol: at origination PD zero the test is "weighted PD > 0". Reaching the threshold exactly counts.
    increased = lifetime_pd >= policy.ratio * origination if origination > 0 else lifetime_pd > 0
    reasons = ["lifetime_pd_ratio"] if increased else []
    if staging.days_past_due >= policy.backstop:
        reasons.append("days_past_due_backstop")
    return (2, reasons) if reasons else (1, ["no_significant_increase"])


def present_value(losses: Sequence[Fraction], base: int, grown: int) -> Fraction:
    """Value period-end losses today with a growth of grown/base per period, by Horner's rule from the last one.

    After k steps the value is `total / grown**k` on the common scale, so nothing is reduced until the end.
    """
    scale = math.lcm(*(loss.denominator for loss in losses))
    total = 0
    power = 1
    for loss in reversed(losses):
        total = (loss.numerator * (scale // loss.denominator) * power + total) * base
        power *= grown
    return Fraction(total, scale * power)


def cecl_loss_rates(pd: Sequence[Fraction], lgd: Sequence[Fraction], policy: CeclPolicy) -> list[Fraction]:
    """Protocol, `loss-timing-residual-max`: forecast, then a straight line to the historical rate, then that rate.

    The share of the last forecast rate falls by 1 / (reversionPeriods + 1) a period and stops at zero.
    """
    last_period = min(policy.forecast, len(pd))
    last_rate = pd[last_period - 1] * lgd[last_period - 1]
    rates = [chance * severity for chance, severity in zip(pd[:last_period], lgd[:last_period], strict=True)]
    for step in range(1, len(pd) - last_period + 1):
        share = Fraction(max(policy.reversion + 1 - step, 0), policy.reversion + 1)
        rates.append(share * last_rate + (1 - share) * policy.historical)
    return rates


def half_even(value: Fraction) -> int:
    """Declaration, `rounding`: nearest minor unit, a half goes to the even neighbour."""
    whole, rest = divmod(value.numerator, value.denominator)
    twice = 2 * rest
    if twice > value.denominator or (twice == value.denominator and whole % 2 == 1):
        whole += 1
    return whole


def digits(value: int) -> str:
    """Decimal text of any integer. Python refuses `str` above 4,300 digits, which 1,200 periods can exceed."""
    if value < 0:
        return "-" + digits(-value)
    block = 10**4000
    parts: list[str] = []
    while value >= block:
        value, low = divmod(value, block)
        parts.append(str(low).zfill(4000))
    return str(value) + "".join(reversed(parts))


def ratio(value: Fraction) -> dict[str, str]:
    """Declaration, `$defs.ratio`: strings with a positive denominator, here in lowest terms."""
    return {"numerator": digits(value.numerator), "denominator": digits(value.denominator)}


def measure(
    exposure: Exposure,
    staging: Staging | None,
    policy: Ifrs9Policy | CeclPolicy,
    weights: Mapping[str, Fraction],
    periods_per_year: int,
) -> Measured:
    """Handoff: a period's loss is PD x LGD x EAD x DF, limited by stage under IFRS 9 and lifetime under CECL."""
    life = len(exposure.ead)
    lifetime_pd = sum((weight * sum(exposure.pd[name]) for name, weight in weights.items()), Fraction(0))
    stage: int | None = None
    reasons: list[str] | None = None
    horizon = life
    discounted = True
    if isinstance(policy, CeclPolicy):
        discounted = policy.discounted
    elif staging is not None:
        stage, reasons = assign_stage(staging, policy, lifetime_pd)
        horizon = {1: min(periods_per_year, life), 2: life, 3: 0}[stage]

    # Declaration, `units.risk`: the periodic growth is 1 + EIR / periodsPerYear, a nominal rate.
    base = MILLION * periods_per_year
    grown = base + (exposure.eir_ppm if discounted else 0)
    scenario_ecl: dict[str, Fraction] = {}
    for name in weights:
        pd, lgd = exposure.pd[name], exposure.lgd[name]
        if stage == 3:
            # Protocol: L_s = LGD_s,1 * EAD_1, not discounted and with no PD.
            scenario_ecl[name] = lgd[0] * exposure.ead[0]
            continue
        if isinstance(policy, CeclPolicy):
            rates = cecl_loss_rates(pd, lgd, policy)
        else:
            rates = [chance * severity for chance, severity in zip(pd, lgd, strict=True)]
        losses = [rate * amount for rate, amount in zip(rates[:horizon], exposure.ead[:horizon], strict=True)]
        scenario_ecl[name] = present_value(losses, base, grown)
    ecl = sum((weight * scenario_ecl[name] for name, weight in weights.items()), Fraction(0))
    return Measured(exposure.name, stage, reasons, horizon, lifetime_pd, scenario_ecl, ecl, half_even(ecl))


def read_priors(value: Any, is_ifrs9: bool) -> dict[str, tuple[int, int | None]]:
    """Declaration, `ifrs9Prior` and `ceclPrior`: a CECL prior entry has a null stage."""
    priors: dict[str, tuple[int, int | None]] = {}
    for raw in need_list(value, 0, MAX_ROWS, "priorAllowances"):
        row = need_fields(raw, frozenset(["id", "allowanceMinor", "stage"]), "priorAllowances")
        name = need_id(row["id"], "priorAllowances.id")
        if name in priors:
            raise Refused("DUPLICATE_ID", "priorAllowances.id")
        stage: int | None = None
        if is_ifrs9:
            stage = need_integer(row["stage"], 1, 3, "priorAllowances.stage")
        elif row["stage"] is not None:
            raise Refused("CECL_PRIOR_STAGE", "priorAllowances.stage")
        priors[name] = (need_minor(row["allowanceMinor"], "priorAllowances.allowanceMinor"), stage)
    return priors


def build_bridge(priors: Mapping[str, tuple[int, int | None]], results: Sequence[Measured]) -> dict[str, Any]:
    """Bridge view: a stage change puts the whole net change of that exposure in its transfer category.

    A category appears only when at least one exposure falls in it. The documents leave that open.
    """
    movements: dict[str, int] = {}
    current = {result.name: result for result in results}
    for name in [*current, *(name for name in priors if name not in current)]:
        if name not in priors:
            kind, change = "new_exposures", current[name].allowance
        elif name not in current:
            kind, change = "derecognised", -priors[name][0]
        else:
            before, old_stage = priors[name]
            stage = current[name].stage
            kind = "remeasurement" if stage == old_stage else f"transfer_stage_{old_stage}_to_{stage}"
            change = current[name].allowance - before
        movements[kind] = movements.get(kind, 0) + change
    opening = sum(amount for amount, _ in priors.values())
    closing = sum(result.allowance for result in results)
    return {
        "openingMinor": str(opening),
        "movements": {kind: str(change) for kind, change in movements.items()},
        "closingMinor": str(closing),
        "residualMinor": str(closing - opening - sum(movements.values())),
    }


def exposure_output(result: Measured) -> dict[str, Any]:
    """Declaration, output `ifrs9Exposure` and `ceclExposure`."""
    return {
        "id": result.name,
        "weightedLifetimePd": ratio(result.lifetime_pd),
        "scenarioEcl": {name: ratio(loss) for name, loss in result.scenario_ecl.items()},
        "weightedEcl": ratio(result.ecl),
        "allowanceMinor": str(result.allowance),
        "stage": result.stage,
        "stageReasons": result.reasons,
        "measurement": "lifetime" if result.stage is None else MEASUREMENTS[result.stage],
        "horizonPeriods": result.horizon,
    }


def expected_credit_loss(value: dict[str, Any]) -> dict[str, Any]:
    """Measure a portfolio under CECL or IFRS 9.

    A valid input that asks for a proof gets the blocked result of the output schema, not a refusal (handoff).
    """
    data = need_fields(value, TOP_FIELDS, "input")
    assurance = need_choice(data["requestedAssurance"], ("none", "proof_required"), "requestedAssurance")
    currency = need_text(data["currency"], r"[A-Z]{3}", "currency")
    minor_digits = need_integer(data["minorDigits"], 0, 6, "minorDigits")
    reporting_date = need_date(data["reportingDate"], "reportingDate")
    periods_per_year = need_integer(data["periodsPerYear"], 1, 12, "periodsPerYear")
    if periods_per_year not in (1, 4, 12):
        raise Refused("INVALID_INTEGER", "periodsPerYear")
    framework = need_choice(data["framework"], ("ifrs9", "cecl"), "framework")
    weights = read_weights(data["scenarios"])
    is_ifrs9 = framework == "ifrs9"
    policy = read_ifrs9_policy(data["policy"]) if is_ifrs9 else read_cecl_policy(data["policy"])

    book: list[tuple[Exposure, Staging | None]] = []
    for raw in need_list(data["exposures"], 1, MAX_ROWS, "exposures"):
        row = need_fields(raw, IFRS9_EXPOSURE_FIELDS if is_ifrs9 else CECL_EXPOSURE_FIELDS, "exposures")
        staging = read_staging(row, policy) if isinstance(policy, Ifrs9Policy) else None
        book.append((read_exposure(row, frozenset(weights)), staging))
    need_unique([exposure.name for exposure, _ in book], "exposures.id")
    priors = read_priors(data["priorAllowances"], is_ifrs9)
    if assurance == "proof_required":
        return {"computationStatus": "blocked", "code": "UNSUPPORTED_CAPABILITY"}

    results = [measure(exposure, staging, policy, weights, periods_per_year) for exposure, staging in book]
    allowance = sum(result.allowance for result in results)
    exact = sum((result.ecl for result in results), Fraction(0))
    by_stage = {
        str(stage): str(sum(result.allowance for result in results if result.stage == stage)) for stage in (1, 2, 3)
    }
    return {
        "framework": framework,
        "currency": currency,
        "minorDigits": minor_digits,
        "reportingDate": reporting_date,
        "exposures": [exposure_output(result) for result in results],
        "allowanceMinor": str(allowance),
        "exactWeightedEcl": ratio(exact),
        # Protocol, `scenario-weighting-residual-max`: posted minus exact, so rounding down gives a negative value.
        "postingRoundingResidual": ratio(allowance - exact),
        "stageAllowancesMinor": by_stage if is_ifrs9 else None,
        "scenarioOnlyEcl": {
            name: ratio(sum((result.scenario_ecl[name] for result in results), Fraction(0))) for name in weights
        },
        "bridge": build_bridge(priors, results),
    }

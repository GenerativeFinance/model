"""GF-M02 portfolio-optimiser-1.0.0: input rules, an exact optimality certificate and a small exact solver.

Sources: portfolio-optimiser-1.0.0.json (called "declaration") and portfolio-optimiser-research.md ("research").
Every number is an int or a Fraction. The only float is the displayed volatility.
"""

from __future__ import annotations

import datetime
import math
import re
from collections.abc import Sequence
from fractions import Fraction
from itertools import combinations, product
from typing import Any

from ..canonical import identical

Vector = tuple[Fraction, ...]
Row = tuple[Vector, Fraction]
"""One statement a.x <= b (or a.x = b, where a list of equations is meant)."""

ZERO = Fraction(0)
ONE = Fraction(1)

_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CAPITAL = re.compile(r"0|[1-9][0-9]{0,18}")
_INTEGER = re.compile(r"0|-?[1-9][0-9]*")

_MARKET_KEYS = [
    "currency",
    "minorDigits",
    "asOfDate",
    "period",
    "covarianceAsOfDate",
    "covariancePeriod",
    "returnUnit",
    "covarianceUnit",
    "assetIds",
    "assetCurrencies",
    "expectedReturns",
    "covarianceAssetIds",
    "covariance",
    "expectedReturnsSourceId",
    "covarianceSourceId",
    "ridge",
]


class Refused(ValueError):
    """An input that the documents say must be refused. `code` is stable; `field` names the place."""

    def __init__(self, code: str, field: str = "input") -> None:
        super().__init__(f"{code}: {field}")
        self.code = code
        self.field = field


# --- input rules -----------------------------------------------------------------------------------------------------


def _keys(value: Any, names: Sequence[str], field: str) -> dict[str, Any]:
    """Declaration inputSchema: all keys are required and no other key is allowed."""
    if not isinstance(value, dict) or set(value) != set(names):
        raise Refused("INVALID_INPUT", field)
    return value


def _text(value: Any, pattern: re.Pattern[str], field: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise Refused("INVALID_INPUT", field)
    return value


def _decimal(value: Any, field: str) -> Fraction:
    """Declaration units: inputs are exact decimal strings."""
    return Fraction(_text(value, _DECIMAL, field))


def _items(value: Any, low: int, high: int, field: str) -> list[Any]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise Refused("INVALID_INPUT", field)
    return value


def _date(value: Any, field: str) -> datetime.date:
    text = _text(value, _DATE, field)
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise Refused("INVALID_INPUT", field) from None


def _ids(value: Any, low: int, field: str) -> list[str]:
    found = [_text(item, _ID, field) for item in _items(value, low, 4, field)]
    if len(set(found)) != len(found):
        raise Refused("INVALID_INPUT", field)
    return found


def _period(value: Any, field: str) -> tuple[datetime.date, datetime.date]:
    """Declaration horizon: one calendar interval [start, endExclusive), so it must not be empty."""
    period = _keys(value, ("start", "endExclusive", "returnType"), field)
    start = _date(period["start"], f"{field}.start")
    end = _date(period["endExclusive"], f"{field}.endExclusive")
    if period["returnType"] != "simple" or start >= end:
        raise Refused("INVALID_INPUT", field)
    return start, end


def _length(found: Sequence[Any], count: int, field: str) -> None:
    if len(found) != count:
        raise Refused("DIMENSION_MISMATCH", field)


def _determinant(matrix: Sequence[Sequence[Fraction]]) -> Fraction:
    if not matrix:
        return ONE
    total = ZERO
    for column, head in enumerate(matrix[0]):
        if head:
            minor = [[*line[:column], *line[column + 1 :]] for line in matrix[1:]]
            total += (-1) ** column * head * _determinant(minor)
    return total


def _is_psd(matrix: Sequence[Sequence[Fraction]]) -> bool:
    """A symmetric matrix is positive semidefinite when all its principal minors are >= 0."""
    size = len(matrix)
    for count in range(1, size + 1):
        for pick in combinations(range(size), count):
            if _determinant([[matrix[i][j] for j in pick] for i in pick]) < 0:
                return False
    return True


def check_input(config: Any) -> None:
    """Raise Refused for each input that the declaration or the research note calls invalid.

    The documents give no code names for this model, so the codes are ours. `proof_required` is not invalid.
    """
    top = _keys(
        config, ("market", "capitalMinor", "objective", "riskAversion", "limits", "requestedAssurance"), "input"
    )
    market = _keys(top["market"], _MARKET_KEYS, "market")
    limits = _keys(top["limits"], ("lower", "upper", "groups", "currentWeights", "maxTurnover"), "limits")
    if top["requestedAssurance"] not in ("none", "proof_required"):
        raise Refused("INVALID_INPUT", "requestedAssurance")
    if top["objective"] not in ("minimum_variance", "mean_variance"):
        raise Refused("INVALID_INPUT", "objective")
    if int(_text(top["capitalMinor"], _CAPITAL, "capitalMinor")) >= 2**63:
        raise Refused("INVALID_INPUT", "capitalMinor")
    if _decimal(top["riskAversion"], "riskAversion") <= 0:  # research 1: "requires a positive value"
        raise Refused("RISK_AVERSION_NOT_POSITIVE", "riskAversion")
    _check_market(market)
    _check_limits(limits, list(market["assetIds"]))


def _check_market(market: dict[str, Any]) -> None:
    """Declaration validation: dimensions, currency and asset order, dates, exact symmetry, exact PSD."""
    currency = _text(market["currency"], _CURRENCY, "market.currency")
    digits = market["minorDigits"]
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 6:
        raise Refused("INVALID_INPUT", "market.minorDigits")
    if market["returnUnit"] != "decimal_return" or market["covarianceUnit"] != "decimal_return_squared":
        raise Refused("INVALID_INPUT", "market.returnUnit")
    for name in ("expectedReturnsSourceId", "covarianceSourceId"):
        _text(market[name], _ID, f"market.{name}")
    known = _date(market["asOfDate"], "market.asOfDate")
    covariance_known = _date(market["covarianceAsOfDate"], "market.covarianceAsOfDate")
    period = _period(market["period"], "market.period")
    covariance_period = _period(market["covariancePeriod"], "market.covariancePeriod")
    assets = _ids(market["assetIds"], 1, "market.assetIds")
    order = _ids(market["covarianceAssetIds"], 1, "market.covarianceAssetIds")
    currencies = [
        _text(item, _CURRENCY, "market.assetCurrencies")
        for item in _items(market["assetCurrencies"], 1, 4, "market.assetCurrencies")
    ]
    returns = [
        _decimal(item, "market.expectedReturns")
        for item in _items(market["expectedReturns"], 1, 4, "market.expectedReturns")
    ]
    matrix = [
        [_decimal(item, "market.covariance") for item in _items(line, 1, 4, "market.covariance")]
        for line in _items(market["covariance"], 1, 4, "market.covariance")
    ]
    ridge = _decimal(market["ridge"], "market.ridge")
    size = len(assets)
    _length(currencies, size, "market.assetCurrencies")
    _length(returns, size, "market.expectedReturns")
    _length(matrix, size, "market.covariance")
    for line in matrix:
        _length(line, size, "market.covariance")
    if order != assets:
        raise Refused("ASSET_ORDER_MISMATCH", "market.covarianceAssetIds")
    if any(item != currency for item in currencies):
        raise Refused("CURRENCY_MISMATCH", "market.assetCurrencies")
    if covariance_known > known:
        raise Refused("FUTURE_COVARIANCE", "market.covarianceAsOfDate")
    if covariance_period != period:
        raise Refused("PERIOD_MISMATCH", "market.covariancePeriod")
    if ridge < 0:
        raise Refused("NEGATIVE_RIDGE", "market.ridge")
    if any(matrix[i][j] != matrix[j][i] for i in range(size) for j in range(i)):
        raise Refused("COVARIANCE_NOT_SYMMETRIC", "market.covariance")
    if not _is_psd(matrix):
        raise Refused("COVARIANCE_NOT_PSD", "market.covariance")


def _check_limits(limits: dict[str, Any], assets: list[str]) -> None:
    """Research 1: long-only bounds, up to two group caps, current weights and a one-way turnover cap."""
    size = len(assets)
    for name in ("lower", "upper"):
        found = [_decimal(item, f"limits.{name}") for item in _items(limits[name], 1, 4, f"limits.{name}")]
        _length(found, size, f"limits.{name}")
        if min(found) < 0:
            raise Refused("NOT_LONG_ONLY", f"limits.{name}")
    names: set[str] = set()
    for group in _items(limits["groups"], 0, 2, "limits.groups"):
        _keys(group, ("id", "assetIds", "maxWeight"), "limits.groups")
        name = _text(group["id"], _ID, "limits.groups.id")
        members = _ids(group["assetIds"], 1, "limits.groups.assetIds")
        cap = _decimal(group["maxWeight"], "limits.groups.maxWeight")
        if name in names or not set(members) <= set(assets) or cap < 0:
            raise Refused("INVALID_GROUP", "limits.groups")
        names.add(name)
    cap_text = limits["maxTurnover"]
    if cap_text is not None and _decimal(cap_text, "limits.maxTurnover") < 0:
        raise Refused("NEGATIVE_TURNOVER_CAP", "limits.maxTurnover")
    if limits["currentWeights"] is None:
        if cap_text is not None:
            raise Refused("TURNOVER_WITHOUT_CURRENT_WEIGHTS", "limits.maxTurnover")
        return
    held = [
        _decimal(item, "limits.currentWeights")
        for item in _items(limits["currentWeights"], 1, 4, "limits.currentWeights")
    ]
    _length(held, size, "limits.currentWeights")
    if min(held) < 0 or sum(held) != 1:
        raise Refused("CURRENT_WEIGHTS_BUDGET", "limits.currentWeights")


# --- the problem as exact rows ---------------------------------------------------------------------------------------


class _Problem:
    """The convex programme of research section 1, with |w - c| written as one row per sign pattern."""

    def __init__(self, config: dict[str, Any]) -> None:
        market, limits = config["market"], config["limits"]
        self.assets: list[str] = list(market["assetIds"])
        self.size = len(self.assets)
        self.returns: Vector = tuple(Fraction(item) for item in market["expectedReturns"])
        self.covariance = [tuple(Fraction(item) for item in line) for line in market["covariance"]]
        ridge = Fraction(market["ridge"])
        self.effective = [
            tuple(item + (ridge if i == j else 0) for j, item in enumerate(line))
            for i, line in enumerate(self.covariance)
        ]
        self.capital = int(config["capitalMinor"])
        self.mean_variance = config["objective"] == "mean_variance"
        self.aversion = Fraction(config["riskAversion"])
        held = limits["currentWeights"]
        self.held: Vector | None = None if held is None else tuple(Fraction(item) for item in held)
        self.cap: Fraction | None = None if limits["maxTurnover"] is None else Fraction(limits["maxTurnover"])
        unit = [tuple(ONE if i == j else ZERO for j in range(self.size)) for i in range(self.size)]
        self.named: list[tuple[str, Row]] = []
        for asset, axis, low, high in zip(self.assets, unit, limits["lower"], limits["upper"], strict=True):
            self.named.append((f"lower:{asset}", (tuple(-item for item in axis), -Fraction(low))))
            self.named.append((f"upper:{asset}", (axis, Fraction(high))))
        for group in limits["groups"]:
            members = tuple(ONE if asset in group["assetIds"] else ZERO for asset in self.assets)
            self.named.append((f"group:{group['id']}", (members, Fraction(group["maxWeight"]))))
        self.plain = len(self.named)
        if self.held is not None and self.cap is not None:
            for signs in product((1, -1), repeat=self.size):
                normal = tuple(Fraction(sign) for sign in signs)
                label = "turnover:" + "".join("+" if sign > 0 else "-" for sign in signs)
                self.named.append((label, (normal, 2 * self.cap + _dot(normal, self.held))))
        self.rows: list[Row] = [row for _, row in self.named]
        self.budget: Row = ((ONE,) * self.size, ONE)

    def expected(self, weights: Vector) -> Fraction:
        return _dot(self.returns, weights)

    def objective(self, weights: Vector) -> Fraction:
        """Research 1: minimum variance, or riskAversion / 2 x effectiveVariance - expectedReturn."""
        spread = _quadratic(self.effective, weights)
        return self.aversion / 2 * spread - self.expected(weights) if self.mean_variance else spread

    def curvature(self) -> Fraction:
        """The gradient is curvature * effective * w, minus the returns in the mean-variance case."""
        return self.aversion if self.mean_variance else Fraction(2)

    def gradient(self, weights: Vector) -> Vector:
        steep = [self.curvature() * _dot(line, weights) for line in self.effective]
        return tuple(a - b for a, b in zip(steep, self.returns, strict=True)) if self.mean_variance else tuple(steep)

    def turnover(self, weights: Vector) -> Fraction | None:
        """Research 1: sum(abs(w - currentWeights)) / 2."""
        if self.held is None:
            return None
        return sum((abs(a - b) for a, b in zip(weights, self.held, strict=True)), ZERO) / 2


def _dot(left: Sequence[Fraction], right: Sequence[Fraction]) -> Fraction:
    return sum((a * b for a, b in zip(left, right, strict=True)), ZERO)


def _quadratic(matrix: Sequence[Vector], weights: Vector) -> Fraction:
    return _dot([_dot(line, weights) for line in matrix], weights)


def _solve_linear(matrix: Sequence[Sequence[Fraction]], right: Sequence[Fraction]) -> Vector | None:
    """The only solution of matrix.x = right, or None when there is no solution or more than one."""
    width = len(matrix[0])
    table = [[*line, value] for line, value in zip(matrix, right, strict=True)]
    for column in range(width):
        pivot = next((i for i in range(column, len(table)) if table[i][column]), None)
        if pivot is None:
            return None
        table[column], table[pivot] = table[pivot], table[column]
        head = table[column][column]
        table[column] = [item / head for item in table[column]]
        for i, line in enumerate(table):
            if i != column and line[column]:
                factor = line[column]
                table[i] = [a - factor * b for a, b in zip(line, table[column], strict=True)]
    if any(line[width] for line in table[width:]):
        return None
    return tuple(table[i][width] for i in range(width))


def _multipliers(problem: _Problem, weights: Vector) -> dict[str, Fraction] | None:
    """KKT multipliers >= 0 on binding rows with -gradient = nu * 1 + sum(m_j * row_j), or None.

    By Caratheodory, modulo the budget row at most n - 1 independent rows are needed. All are tried, so None
    proves that no multipliers exist.
    """
    target = [-item for item in problem.gradient(weights)]
    active: dict[Vector, str] = {}
    for name, (normal, limit) in problem.named:
        if _dot(normal, weights) == limit:
            active.setdefault(normal, name)
    for count in range(problem.size):
        for pick in combinations(active, count):
            columns = [problem.budget[0], *pick]
            found = _solve_linear([[column[i] for column in columns] for i in range(problem.size)], target)
            if found is not None and all(item >= 0 for item in found[1:]):
                return {"budget": found[0], **{active[a]: m for a, m in zip(pick, found[1:], strict=True)}}
    return None


# --- exact emptiness and exact lexicographic minimum by Fourier-Motzkin ----------------------------------------------


def _tidy(rows: Sequence[Row], equations: bool) -> list[Row] | None:
    """Scale each row, keep the tightest one per direction, drop 0 <= b. None means a contradiction."""
    best: dict[Vector, Fraction] = {}
    for normal, limit in rows:
        head = next((item for item in normal if item), None)
        if head is None:
            if limit < 0 or (equations and limit):
                return None
            continue
        scale = head if equations else abs(head)
        key = tuple(item / scale for item in normal)
        value = limit / scale
        if key not in best:
            best[key] = value
        elif equations and best[key] != value:
            return None
        else:
            best[key] = min(best[key], value)
    return list(best.items())


def _lexicographic_minimum(rows: Sequence[Row], equations: Sequence[Row], size: int) -> Vector | None:
    """Smallest point, first coordinate first, of a bounded polytope; None proves that it is empty."""
    systems: list[tuple[list[Row], list[Row]]] = []
    current_rows, current_equations = _tidy(rows, False), _tidy(equations, True)
    for column in range(size - 1, -1, -1):
        if current_rows is None or current_equations is None:
            return None
        systems.append((current_rows, current_equations))
        pivot = next((row for row in current_equations if row[0][column]), None)
        if pivot is not None:
            current_rows = _tidy([_clear(row, pivot, column) for row in current_rows], False)
            rest = [row for row in current_equations if row is not pivot]
            current_equations = _tidy([_clear(row, pivot, column) for row in rest], True)
            continue
        above = [row for row in current_rows if row[0][column] > 0]
        below = [row for row in current_rows if row[0][column] < 0]
        joined = [row for row in current_rows if not row[0][column]]
        joined.extend(_clear(low, high, column) for low in below for high in above)
        current_rows = _tidy(joined, False)
    if current_rows is None or current_equations is None:
        return None
    point: list[Fraction] = []
    for column, (system_rows, system_equations) in enumerate(reversed(systems)):
        exact = [row for row in system_equations if row[0][column]]
        source = exact or [row for row in system_rows if row[0][column] < 0]
        point.append(max((limit - _dot(normal[:column], point)) / normal[column] for normal, limit in source))
    return tuple(point)


def _clear(row: Row, pivot: Row, column: int) -> Row:
    """Add a multiple of `pivot` to `row` so that `column` disappears."""
    factor = row[0][column] / pivot[0][column]
    if not factor:
        return row
    return tuple(a - factor * b for a, b in zip(row[0], pivot[0], strict=True)), row[1] - factor * pivot[1]


def _preferred_optimum(problem: _Problem, optimum: Vector) -> Vector:
    """The lexicographically smallest optimum (declaration weightTiePolicy).

    For a convex quadratic objective every optimum has the same effective * w and the same return, so the optimal set
    is a polytope. Its smallest point is a vertex of it, and each such vertex is the only stationary point of its own
    face, so an enumeration of active faces does meet it. See NOTES.md.
    """
    equations = [problem.budget, *((line, _dot(line, optimum)) for line in problem.effective)]
    if problem.mean_variance:
        equations.append((problem.returns, problem.expected(optimum)))
    found = _lexicographic_minimum(problem.rows, equations, problem.size)
    if found is None:
        raise AssertionError("an optimum was given, so the optimal set is not empty")
    return found


# --- certificate -----------------------------------------------------------------------------------------------------


def _ratio(value: Any) -> Fraction | None:
    """Declaration outputSchema $defs.ratio."""
    if not isinstance(value, dict) or set(value) != {"numerator", "denominator"}:
        return None
    top, bottom = value["numerator"], value["denominator"]
    if not isinstance(top, str) or not isinstance(bottom, str):
        return None
    if _INTEGER.fullmatch(top) is None or _INTEGER.fullmatch(bottom) is None or int(bottom) <= 0:
        return None
    return Fraction(int(top), int(bottom))


def _volatility_matches(shown: Any, variance: Fraction) -> bool:
    """Declaration rounding: binary64 square root of the original variance; 2**-50 relative room."""
    if isinstance(shown, bool) or not isinstance(shown, int | float) or not math.isfinite(shown) or shown < 0:
        return False
    value, room = Fraction(shown), Fraction(1, 2**50)
    return (value * (1 - room)) ** 2 <= variance <= (value * (1 + room)) ** 2


def _report_violations(problem: _Problem, weights: Vector, report: Any) -> list[str]:
    """Recompute the slack report. Names and order of the lines are not documented, so they are not judged.

    outputSchema allows 26 lines = 2 x 4 bounds + 2 groups + 2**4 sign patterns of the turnover cap.
    """
    if not isinstance(report, list) or not all(isinstance(line, dict) for line in report):
        return ["constraint_report_malformed"]
    found: list[tuple[Fraction, Fraction]] = []
    problems: set[str] = set()
    for line in report:
        left, upper, slack = (_ratio(line.get(name)) for name in ("lhs", "upper", "slack"))
        if left is None or upper is None or slack is None:
            return ["constraint_report_malformed"]
        if slack != upper - left:
            problems.add("constraint_report_slack")
        if line.get("binding") is not (upper == left):
            problems.add("constraint_report_binding")
        if upper < left:
            problems.add("constraint_report_negative_slack")
        found.append((left, upper))
    if len({str(line.get("id")) for line in report}) != len(report):
        problems.add("constraint_report_duplicate_id")
    if len(found) != len(problem.rows):
        problems.add("constraint_report_line_count")
    for normal, limit in problem.rows[: problem.plain]:
        pair = (_dot(normal, weights), limit)
        if pair in found:
            found.remove(pair)
        else:
            problems.add("constraint_report_values")
    expected = sorted(limit - _dot(normal, weights) for normal, limit in problem.rows[problem.plain :])
    shown = sorted(upper - left for left, upper in found)
    if shown not in (expected, [item / 2 for item in expected]):
        problems.add("constraint_report_values")
    return sorted(problems)


def _echo_violations(config: dict[str, Any], output: dict[str, Any]) -> list[str]:
    """Fields that repeat the input or are constants of the declaration are checked when they are present."""
    market = config["market"]
    wanted = {
        "model": "GF-M02",
        "modelVersion": "portfolio-optimiser-1.0.0",
        "currency": market["currency"],
        "minorDigits": market["minorDigits"],
        "period": market["period"],
        "regularization": market["ridge"],
        "objectiveKind": config["objective"],
        "psdTolerance": "0",
        "symmetryTolerance": "0",
        "weightTiePolicy": "lexicographically_smallest_enumerated_optimum",
        "assurance": "unsupported_complete_workload",
    }
    return [f"echo_{name}" for name, value in wanted.items() if name in output and not identical(output[name], value)]


_FIGURES = {"expectedReturn", "variance", "effectiveVariance", "volatility", "budgetResidual", "oneWayTurnover"}
_KINDS = {"lower": "lower_bound", "upper": "upper_bound", "group": "group_cap", "turnover": "turnover"}


def _count_is_wrong(output: dict[str, Any], optimal: bool) -> bool:
    """The number of candidates is not documented. When it is shown, it is 0 exactly for an empty set."""
    if "feasibleCandidatesEvaluated" not in output:
        return False
    count = output["feasibleCandidatesEvaluated"]
    return isinstance(count, bool) or not isinstance(count, int) or (count >= 1) != optimal or count < 0


def certify(config: Any, output: Any) -> list[str]:
    """Names of all violated statements. An empty list proves the answer right (hash fields are not judged)."""
    if not isinstance(output, dict):
        return ["output_malformed"]
    refused = "errorCode" in output
    try:
        check_input(config)
    except Refused:
        blocked = isinstance(config, dict) and config.get("requestedAssurance") == "proof_required"
        if refused or (blocked and output.get("computationStatus") == "blocked"):
            return []
        return ["invalid_input_accepted"]
    if refused:
        return ["valid_input_refused"]
    status = output.get("computationStatus")
    if config["requestedAssurance"] == "proof_required":
        if status != "blocked" or output.get("code") != "UNSUPPORTED_CAPABILITY":
            return ["proof_request_not_blocked"]
        return ["blocked_output_has_result"] if "weights" in output or "objective" in output else []
    problem = _Problem(config)
    problems = _echo_violations(config, output)
    if status == "infeasible":
        if _lexicographic_minimum(problem.rows, [problem.budget], problem.size) is not None:
            problems.append("false_infeasible")
        if any(output.get(name, 0) is not None for name in ("weights", "objective", "constraintReport")):
            problems.append("infeasible_values_not_null")
        if _FIGURES & set(output):
            problems.append("infeasible_has_figures")
        if output.get("reason") != "no_feasible_vertex_or_stationary_face":
            problems.append("infeasible_reason")
        if _count_is_wrong(output, optimal=False):
            problems.append("feasible_candidate_count")
        return problems
    if status != "optimal":
        return [*problems, "status_unknown"]
    return problems + _optimal_violations(problem, output)


def _optimal_violations(problem: _Problem, output: dict[str, Any]) -> list[str]:
    lines = output.get("weights")
    if not isinstance(lines, list) or not all(isinstance(line, dict) for line in lines):
        return ["weights_malformed"]
    if not identical([line.get("assetId") for line in lines], list(problem.assets)):
        return ["weights_assets"]
    parsed = [_ratio(line.get("weight")) for line in lines]
    weights = tuple(item for item in parsed if item is not None)
    if len(weights) != problem.size:
        return ["weights_malformed"]
    problems: list[str] = []
    if sum(weights) != 1:
        problems.append("budget")
    for name, (normal, limit) in problem.named:
        kind = _KINDS[name.split(":")[0]]
        if _dot(normal, weights) > limit and kind not in problems:
            problems.append(kind)
    if not problems:
        if _multipliers(problem, weights) is None:
            problems.append("not_optimal")
        elif _preferred_optimum(problem, weights) != weights:
            problems.append("tie_rule")
    if any(_ratio(line.get("exposureMinor")) != problem.capital * w for line, w in zip(lines, weights, strict=True)):
        problems.append("exposures")
    variance = _quadratic(problem.covariance, weights)
    figures = {
        "expectedReturn": problem.expected(weights),
        "variance": variance,
        "effectiveVariance": _quadratic(problem.effective, weights),
        "objective": problem.objective(weights),
        "budgetResidual": sum(weights, ZERO) - 1,
    }
    problems.extend(f"figure_{name}" for name, value in figures.items() if _ratio(output.get(name)) != value)
    if not _volatility_matches(output.get("volatility"), variance):
        problems.append("figure_volatility")
    turnover = problem.turnover(weights)
    shown = output.get("oneWayTurnover", "absent")
    if shown is not None if turnover is None else _ratio(shown) != turnover:
        problems.append("figure_oneWayTurnover")
    if "reason" in output:
        problems.append("optimal_has_reason")
    if _count_is_wrong(output, optimal=True):
        problems.append("feasible_candidate_count")
    return problems + _report_violations(problem, weights, output.get("constraintReport"))


# --- solver ----------------------------------------------------------------------------------------------------------


def _show(value: Fraction) -> dict[str, str]:
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


def _one_optimum(problem: _Problem) -> Vector:
    """Best feasible stationary point over all faces with at most n - 1 independent binding rows."""
    size, best = problem.size, None
    normals: dict[Vector, Fraction] = {}
    for normal, limit in problem.rows:  # a one-asset group can repeat a bound: keep the tighter limit
        normals[normal] = min(limit, normals.get(normal, limit))
    curve = problem.curvature()
    for count in range(size):
        for pick in combinations(normals.items(), count):
            held = [problem.budget, *pick]
            matrix = [
                [*(curve * item for item in problem.effective[i]), *(normal[i] for normal, _ in held)]
                for i in range(size)
            ]
            matrix += [[*normal, *([ZERO] * len(held))] for normal, _ in held]
            pull = list(problem.returns) if problem.mean_variance else [ZERO] * size
            found = _solve_linear(matrix, [*pull, *(limit for _, limit in held)])
            if found is None:
                continue
            weights = found[:size]
            if any(_dot(normal, weights) > limit for normal, limit in problem.rows):
                continue
            key = (problem.objective(weights), weights)
            if best is None or key < best:
                best = key
    if best is None:
        raise AssertionError("a non-empty polytope has an optimum with a stationary face")
    return best[1]


def solve(config: Any) -> dict[str, Any]:
    """An exact answer in the names of the output schema. Hash and candidate count are left out."""
    check_input(config)
    if config["requestedAssurance"] == "proof_required":
        return {
            "model": "GF-M02",
            "modelVersion": "portfolio-optimiser-1.0.0",
            "computationStatus": "blocked",
            "code": "UNSUPPORTED_CAPABILITY",
        }
    problem = _Problem(config)
    if _lexicographic_minimum(problem.rows, [problem.budget], problem.size) is None:
        return {
            "computationStatus": "infeasible",
            "weights": None,
            "objective": None,
            "constraintReport": None,
            "reason": "no_feasible_vertex_or_stationary_face",
        }
    weights = _preferred_optimum(problem, _one_optimum(problem))
    variance = _quadratic(problem.covariance, weights)
    turnover = problem.turnover(weights)
    report = []
    for name, (normal, limit) in problem.named:
        left = _dot(normal, weights)
        report.append(
            {
                "id": name,
                "lhs": _show(left),
                "upper": _show(limit),
                "slack": _show(limit - left),
                "binding": left == limit,
            }
        )
    return {
        "computationStatus": "optimal",
        "weights": [
            {"assetId": asset, "weight": _show(weight), "exposureMinor": _show(problem.capital * weight)}
            for asset, weight in zip(problem.assets, weights, strict=True)
        ],
        "objective": _show(problem.objective(weights)),
        "expectedReturn": _show(problem.expected(weights)),
        "variance": _show(variance),
        "effectiveVariance": _show(_quadratic(problem.effective, weights)),
        "volatility": math.sqrt(variance),
        "budgetResidual": _show(sum(weights, ZERO) - 1),
        "constraintReport": report,
        "oneWayTurnover": None if turnover is None else _show(turnover),
    }

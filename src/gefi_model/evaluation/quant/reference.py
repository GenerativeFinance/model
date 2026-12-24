"""Independent reference values in exact rational or 60-digit decimal arithmetic.

Each method differs from the control on purpose. Vintages are filtered afresh at each cutoff, regression solves the
normal equations with Cramer's rule, expected shortfall minimises the Rockafellar-Uryasev function, portfolios are
found by enumerating active sets and proved with optimality conditions, and the normal distribution is a power series.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from itertools import product
from typing import Any

VERSION = "gefi.model.quant-reference.v1"
Matrix = list[list[Fraction]]


class Refused(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def visible(rows: list[dict[str, Any]], asset: str, cutoff: str) -> dict[str, dict[str, Any]]:
    """The one vintage per period that a decision at `cutoff` could have used."""
    seen = [r for r in rows if r["asset"] == asset and r["available_at"] <= cutoff]
    out = {}
    for period in {r["period_end"] for r in seen}:
        group = [r for r in seen if r["period_end"] == period]
        stamp = max((r["published_at"], r["available_at"]) for r in group)
        last = [r for r in group if (r["published_at"], r["available_at"]) == stamp]
        if len({r["value"] for r in last}) > 1:
            raise Refused("AMBIGUOUS_VINTAGE")
        out[period] = last[0]
    return out


def study(config: dict[str, Any]) -> dict[str, Any]:
    rows, cutoffs, side = config["observations"], config["cutoffs"], config["names_per_side"]
    for row in rows:
        late = row["published_at"] > row["available_at"] or row["period_end"] > row["published_at"][:10]
        if late and row["available_at"] <= cutoffs[-1]:
            raise Refused("INVALID_VINTAGE")
    decisions = []
    held: list[dict[str, Fraction]] = [{}]
    for cutoff in cutoffs:
        used, excluded, score = {}, {}, {}
        for asset in config["assets"]:
            known = visible(rows, asset, cutoff)
            if not known:
                excluded[asset] = "unavailable"
                continue
            newest = known[max(known)]
            age = date.fromisoformat(cutoff[:10]).toordinal() - date.fromisoformat(newest["period_end"]).toordinal()
            if newest["value"] is None:
                excluded[asset] = "missing_value"
            elif age > config["max_age_days"]:
                excluded[asset] = "stale"
            else:
                past = [Fraction(r["value"]) for r in known.values() if r["value"] is not None]
                score[asset] = Fraction(newest["value"]) - sum(past) / len(past)
                used[asset] = {"period_end": newest["period_end"], "revision": newest["revision"]}
        ranked = [name for _, name in sorted((-value, name) for name, value in score.items())]
        target = {}
        if len(ranked) >= 2 * side:
            target = {n: Fraction(1, side) for n in ranked[:side]} | {n: Fraction(-1, side) for n in ranked[-side:]}
        held.append(target)
        weights = {n: str(w) for n, w in sorted(target.items())}
        decisions.append({"cutoff": cutoff, "used": used, "excluded": excluded, "weights": weights})
    periods = []
    for i, start in enumerate(cutoffs):
        end = cutoffs[i + 1] if i + 1 < len(cutoffs) else config["ends_at"]
        before, after = held[i], held[i + 1]
        traded = sum(
            (abs(after.get(n, Fraction(0)) - before.get(n, Fraction(0))) for n in {*before, *after}), Fraction(0)
        )
        cost = traded * config["cost_bps"] / 10_000
        found = {r["asset"]: r["value"] for r in config["returns"] if r["start"] == start and r["end"] == end}
        missing = sorted(n for n in after if found.get(n) is None)
        gross = None if missing else sum((w * Fraction(found[n]) for n, w in after.items()), Fraction(0))
        periods.append(
            {
                "start": start,
                "end": end,
                "traded": str(traded),
                "cost": str(cost),
                "missing_outcomes": missing,
                "status": "unresolved" if gross is None else "resolved",
                "gross": None if gross is None else str(gross),
                "net": None if gross is None else str(gross - cost),
            }
        )
    nets = [p["net"] for p in periods]
    total = None if None in nets else str(sum((Fraction(str(n)) for n in nets), Fraction(0)))
    return {"decisions": decisions, "periods": periods, "total_net": total}


def regression(config: dict[str, Any]) -> dict[str, Any]:
    points = [
        (Fraction(r["x"]), Fraction(r["y"]))
        for r in config["rows"]
        if r["date"] <= config["train_ends"] and r["label_known_at"] <= config["cutoff"]
    ]
    n = len(points)
    if n < 3:
        raise Refused("TOO_FEW_ROWS")
    sx, sy = sum(x for x, _ in points), sum(y for _, y in points)
    sxx, sxy, syy = sum(x * x for x, _ in points), sum(x * y for x, y in points), sum(y * y for _, y in points)
    determinant = n * sxx - sx * sx
    if determinant == 0:
        raise Refused("SINGULAR")
    slope, intercept = Fraction(n * sxy - sx * sy) / determinant, Fraction(sxx * sy - sx * sxy) / determinant
    residual = syy - intercept * sy - slope * sxy  # from the normal equations
    total = Fraction(syy) - Fraction(sy * sy) / n
    later = {
        r["date"]: str(intercept + slope * Fraction(r["x"])) for r in config["rows"] if r["date"] > config["train_ends"]
    }
    return {
        "observations": n,
        "slope": str(slope),
        "intercept": str(intercept),
        "r_squared": str(1 - residual / total) if total else None,
        "slope_variance": str(residual / (n - 2) * n / determinant),
        "predictions": later,
    }


def tail(config: dict[str, Any]) -> dict[str, Any]:
    losses, level = [Fraction(x) for x in config["losses"]], Fraction(config["level"])
    if not losses or not 0 < level < 1:
        raise Refused("INVALID_SAMPLE")
    n = len(losses)
    at_risk = min(x for x in losses if Fraction(sum(y <= x for y in losses), n) >= level)

    def objective(z: Fraction) -> Fraction:
        return z + sum((max(x - z, Fraction(0)) for x in losses), Fraction(0)) / (n * (1 - level))

    order = -((-level.numerator * n) // level.denominator)
    # The convex objective is piecewise linear, so its minimum is at a sample point.
    return {"value_at_risk": str(at_risk), "expected_shortfall": str(min(map(objective, losses))), "order": order}


def _solve(matrix: Matrix, right: list[Fraction]) -> list[Fraction] | None:
    rows = [[*row, value] for row, value in zip(matrix, right, strict=True)]
    size = len(rows)
    for i in range(size):
        pivot = next((r for r in range(i, size) if rows[r][i] != 0), None)
        if pivot is None:
            return None
        rows[i], rows[pivot] = rows[pivot], rows[i]
        rows[i] = [x / rows[i][i] for x in rows[i]]
        for r in range(size):
            if r != i and rows[r][i] != 0:
                rows[r] = [a - rows[r][i] * b for a, b in zip(rows[r], rows[i], strict=True)]
    return [row[-1] for row in rows]


def _determinant(block: Matrix) -> Fraction:
    if len(block) == 1:
        return block[0][0]
    parts = (
        (-1) ** j * block[0][j] * _determinant([row[:j] + row[j + 1 :] for row in block[1:]]) for j in range(len(block))
    )
    return sum(parts, Fraction(0))


def _minor(matrix: Matrix, keep: tuple[int, ...]) -> Fraction:
    return _determinant([[matrix[i][j] for j in keep] for i in keep])


def portfolio(config: dict[str, Any]) -> dict[str, Any]:
    cov = [[Fraction(x) for x in row] for row in config["covariance"]]
    mu, low, high = ([Fraction(x) for x in config[k]] for k in ("expected_returns", "lower", "upper"))
    aversion, n = Fraction(config["risk_aversion"]), len(mu)
    subsets = [tuple(i for i in range(n) if mask >> i & 1) for mask in range(1, 2**n)]
    symmetric = all(cov[i][j] == cov[j][i] for i in range(n) for j in range(n))
    if not symmetric or any(_minor(cov, keep) < 0 for keep in subsets):  # every principal minor
        raise Refused("INVALID_COVARIANCE")
    if any(a > b for a, b in zip(low, high, strict=True)) or sum(low) > 1 or sum(high) < 1:
        raise Refused("INFEASIBLE")
    solutions: list[list[Fraction]] = []
    for state in product("LUF", repeat=n):
        free = [i for i in range(n) if state[i] == "F"]
        weights = [low[i] if state[i] == "L" else high[i] for i in range(n)]
        if free:
            fixed = [i for i in range(n) if state[i] != "F"]
            matrix = [[aversion * cov[i][j] for j in free] + [Fraction(1)] for i in free]
            matrix.append([Fraction(1)] * len(free) + [Fraction(0)])
            right = [mu[i] - aversion * sum((cov[i][j] * weights[j] for j in fixed), Fraction(0)) for i in free]
            found = _solve(matrix, [*right, 1 - sum((weights[j] for j in fixed), Fraction(0))])
            if found is None:
                continue
            for i, value in zip(free, found, strict=False):
                weights[i] = value
        if optimal(cov, mu, aversion, low, high, weights) and weights not in solutions:
            solutions.append(weights)
    if len(solutions) != 1:
        raise Refused("NOT_UNIQUE")
    best = solutions[0]
    variance = sum((best[i] * cov[i][j] * best[j] for i in range(n) for j in range(n)), Fraction(0))
    return {"weights": [str(w) for w in best], "variance": str(variance)}


def optimal(
    cov: Matrix,
    mu: list[Fraction],
    aversion: Fraction,
    low: list[Fraction],
    high: list[Fraction],
    weights: list[Fraction],
) -> bool:
    """Exact first-order conditions, which are sufficient because the objective is convex."""
    if sum(weights) != 1 or any(not a <= w <= b for a, w, b in zip(low, weights, high, strict=True)):
        return False
    n = len(mu)
    slope = [aversion * sum((cov[i][j] * weights[j] for j in range(n)), Fraction(0)) - mu[i] for i in range(n)]
    can_sell = [slope[i] for i in range(n) if weights[i] > low[i]]
    can_buy = [slope[i] for i in range(n) if weights[i] < high[i]]
    return not can_sell or not can_buy or max(can_sell) <= min(can_buy)


_CONTEXT = Context(prec=60)


def _normal(x: Decimal) -> Decimal:
    """0.5 + pdf(x) * (x + x^3/3 + x^5/15 + ...). Converges for every x; callers keep |x| below 12."""
    term = total = x
    k = 1
    while abs(term) > Decimal("1e-45"):
        k += 2
        term = term * x * x / k
        total += term
    pi = Decimal("3.14159265358979323846264338327950288419716939937510582097494459")
    return Decimal("0.5") + total * (-x * x / 2).exp() / (2 * pi).sqrt()


def option_price(config: dict[str, Any], volatility: Decimal) -> Decimal:
    with localcontext(_CONTEXT):
        forward, strike, discount = (Decimal(config[k]) for k in ("forward", "strike", "discount"))
        years = Decimal(config["expiry_days"]) / 365
        bad = min(forward, strike, discount) <= 0 or discount > 1 or volatility < 0 or years < 0
        if bad or config["kind"] not in ("call", "put"):
            raise Refused("INVALID_OPTION")
        spread = volatility * years.sqrt()
        if spread == 0:
            call = discount * max(forward - strike, Decimal(0))
        else:
            d1 = (forward / strike).ln() / spread + spread / 2
            call = discount * (forward * _normal(d1) - strike * _normal(d1 - spread))
        # The put comes from parity, so a wrong put formula cannot agree with a wrong call formula.
        return call if config["kind"] == "call" else call - discount * (forward - strike)


def black76(config: dict[str, Any]) -> dict[str, Any]:
    return {"price": f"{option_price(config, Decimal(config['volatility'])):.40f}"}


def implied_volatility(config: dict[str, Any]) -> dict[str, Any]:
    """Refusals only. A returned volatility is checked by repricing it, not by solving again."""
    price = Decimal(config["price"])
    floor = option_price(config, Decimal(0))
    roof = Decimal(config["discount"]) * Decimal(config["forward" if config["kind"] == "call" else "strike"])
    if not floor < price < roof:
        raise Refused("PRICE_OUTSIDE_BOUNDS")
    if option_price(config, Decimal(config["max_volatility"])) < price:
        raise Refused("ABOVE_MAX_VOLATILITY")
    return {}


OPERATIONS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "study": study,
    "regression": regression,
    "tail": tail,
    "portfolio": portfolio,
    "black76": black76,
    "implied_volatility": implied_volatility,
}


def answer(operation: str, value: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"value": OPERATIONS[operation](value)}
    except Refused as error:
        return {"error": error.code}

"""The correct control candidate: ordinary floating-point code, as a quantitative engine would write it.

It exists to prove that the checks accept correct work and reject seeded faults. It is not a GeFi product engine and
sets no expected value. Standard library only, one JSON object in, one out. Numbers leave as shortest decimal text.
"""

from __future__ import annotations

import math
from typing import Any


class Refused(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def show(value: float) -> str:
    if not math.isfinite(value):
        raise Refused("NOT_FINITE")
    return repr(value + 0.0)


def study(config: dict[str, Any]) -> dict[str, Any]:
    """Long the best and short the worst assets by signal surprise, known at each cutoff."""
    history: dict[str, dict[str, dict[str, Any]]] = {}
    pending = sorted(config["observations"], key=lambda row: row["available_at"])
    decisions, books = [], []
    position: dict[str, float] = {}
    ends = [*config["cutoffs"][1:], config["ends_at"]]
    for cutoff, end in zip(config["cutoffs"], ends, strict=True):
        while pending and pending[0]["available_at"] <= cutoff:
            row = pending.pop(0)
            if row["published_at"] > row["available_at"] or row["period_end"] > row["published_at"][:10]:
                raise Refused("INVALID_VINTAGE")
            periods = history.setdefault(row["asset"], {})
            known = periods.get(row["period_end"])
            stamp = (row["published_at"], row["available_at"])
            if known is None or stamp > (known["published_at"], known["available_at"]):
                periods[row["period_end"]] = row
            elif stamp == (known["published_at"], known["available_at"]) and row["value"] != known["value"]:
                raise Refused("AMBIGUOUS_VINTAGE")
        scores, used, excluded = {}, {}, {}
        for asset in config["assets"]:
            periods = history.get(asset, {})
            if not periods:
                excluded[asset] = "unavailable"
                continue
            newest = periods[max(periods)]
            if newest["value"] is None:
                excluded[asset] = "missing_value"
                continue
            if days_between(newest["period_end"], cutoff[:10]) > config["max_age_days"]:
                excluded[asset] = "stale"
                continue
            values = [float(row["value"]) for row in periods.values() if row["value"] is not None]
            scores[asset] = float(newest["value"]) - sum(values) / len(values)
            used[asset] = {"period_end": newest["period_end"], "revision": newest["revision"]}
        order = sorted(scores, key=lambda name: (-round(scores[name], 12), name))
        size, target = config["names_per_side"], {}
        if len(order) >= 2 * size:
            for name in order[:size]:
                target[name] = 1 / size
            for name in order[-size:]:
                target[name] = -1 / size
        traded = sum(abs(target.get(n, 0.0) - position.get(n, 0.0)) for n in {*target, *position})
        cost = traded * config["cost_bps"] / 10_000
        decisions.append(
            {
                "cutoff": cutoff,
                "used": used,
                "excluded": excluded,
                "weights": {name: show(weight) for name, weight in sorted(target.items())},
            }
        )
        books.append(settle(config, cutoff, end, target, traded, cost))
        position = target
    nets = [book["net"] for book in books]
    total = None if None in nets else show(sum(float(net) for net in nets if net is not None))
    return {"decisions": decisions, "periods": books, "total_net": total}


def settle(
    config: dict[str, Any], start: str, end: str, target: dict[str, float], traded: float, cost: float
) -> dict[str, Any]:
    outcomes = {row["asset"]: row["value"] for row in config["returns"] if (row["start"], row["end"]) == (start, end)}
    missing = sorted(name for name in target if outcomes.get(name) is None)
    base = {"start": start, "end": end, "traded": show(traded), "cost": show(cost), "missing_outcomes": missing}
    if missing:
        return {**base, "status": "unresolved", "gross": None, "net": None}
    gross = sum(weight * float(outcomes[name]) for name, weight in target.items())
    return {**base, "status": "resolved", "gross": show(gross), "net": show(gross - cost)}


def days_between(first: str, last: str) -> int:
    from datetime import date

    return (date.fromisoformat(last) - date.fromisoformat(first)).days


def regression(config: dict[str, Any]) -> dict[str, Any]:
    """Least squares on rows that were complete and known at the training end, applied to later rows."""
    train = [r for r in config["rows"] if r["date"] <= config["train_ends"] and r["label_known_at"] <= config["cutoff"]]
    if len(train) < 3:
        raise Refused("TOO_FEW_ROWS")
    xs, ys = [float(r["x"]) for r in train], [float(r["y"]) for r in train]
    n, mean_x, mean_y = len(xs), sum(xs) / len(xs), sum(ys) / len(ys)
    spread = sum((x - mean_x) ** 2 for x in xs)
    if spread == 0:
        raise Refused("SINGULAR")
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / spread
    intercept = mean_y - slope * mean_x
    residual = sum((y - intercept - slope * x) ** 2 for x, y in zip(xs, ys, strict=True))
    total = sum((y - mean_y) ** 2 for y in ys)
    return {
        "observations": n,
        "slope": show(slope),
        "intercept": show(intercept),
        "r_squared": show(1 - residual / total) if total else None,
        "slope_variance": show(residual / (n - 2) / spread),
        "predictions": {
            r["date"]: show(intercept + slope * float(r["x"]))
            for r in config["rows"]
            if r["date"] > config["train_ends"]
        },
    }


def tail(config: dict[str, Any]) -> dict[str, Any]:
    """Lower-quantile value at risk and expected shortfall. Losses are positive."""
    losses, level = sorted(float(x) for x in config["losses"]), float(config["level"])
    if not losses or not 0 < level < 1:
        raise Refused("INVALID_SAMPLE")
    n = len(losses)
    k = math.ceil(round(level * n, 9))
    shortfall = (sum(losses[k:]) + (k - level * n) * losses[k - 1]) / ((1 - level) * n)
    return {"value_at_risk": show(losses[k - 1]), "expected_shortfall": show(shortfall), "order": k}


def portfolio(config: dict[str, Any]) -> dict[str, Any]:
    """Minimise risk_aversion / 2 * w'Sw - mu'w with weights that add to 1 and stay in their bounds."""
    cov = [[float(x) for x in row] for row in config["covariance"]]
    mu, low, high = ([float(x) for x in config[name]] for name in ("expected_returns", "lower", "upper"))
    aversion, n = float(config["risk_aversion"]), len(mu)
    if any(cov[i][j] != cov[j][i] for i in range(n) for j in range(n)) or not semidefinite(cov):
        raise Refused("INVALID_COVARIANCE")
    if any(a > b for a, b in zip(low, high, strict=True)) or sum(low) > 1 + 1e-12 or sum(high) < 1 - 1e-12:
        raise Refused("INFEASIBLE")

    def project(point: list[float]) -> list[float]:
        a = min(p - h for p, h in zip(point, high, strict=True))
        b = max(p - m for p, m in zip(point, low, strict=True))
        for _ in range(100):
            shift = (a + b) / 2
            total = sum(min(max(p - shift, lo), hi) for p, lo, hi in zip(point, low, high, strict=True))
            a, b = (shift, b) if total > 1 else (a, shift)
        return [min(max(p - b, lo), hi) for p, lo, hi in zip(point, low, high, strict=True)]

    weights = project([1 / n] * n)
    step = 1 / (aversion * max(sum(abs(x) for x in row) for row in cov))
    for _ in range(config.get("max_iterations", 5000)):
        slope = [aversion * sum(cov[i][j] * weights[j] for j in range(n)) - mu[i] for i in range(n)]
        moved = project([w - step * g for w, g in zip(weights, slope, strict=True)])
        if max(abs(a - b) for a, b in zip(moved, weights, strict=True)) < 1e-15:
            break
        weights = moved
    variance = sum(weights[i] * cov[i][j] * weights[j] for i in range(n) for j in range(n))
    return {"weights": [show(w) for w in weights], "variance": show(variance)}


def semidefinite(matrix: list[list[float]]) -> bool:
    rows = [row[:] for row in matrix]
    for i in range(len(rows)):
        if rows[i][i] < -1e-12:
            return False
        if abs(rows[i][i]) <= 1e-12:
            if any(abs(x) > 1e-9 for x in rows[i][i:]):
                return False
            continue
        for j in range(i + 1, len(rows)):
            factor = rows[j][i] / rows[i][i]
            rows[j] = [a - factor * b for a, b in zip(rows[j], rows[i], strict=True)]
    return True


def black76(config: dict[str, Any]) -> dict[str, Any]:
    """European option on a forward. Volatility is annual and decimal, expiry is in days on a 365-day year."""
    forward, strike, discount, vol = (float(config[k]) for k in ("forward", "strike", "discount", "volatility"))
    years = config["expiry_days"] / 365
    if min(forward, strike, discount) <= 0 or discount > 1 or vol < 0 or years < 0 or config["kind"] not in SIGN:
        raise Refused("INVALID_OPTION")
    sign, spread = SIGN[config["kind"]], vol * math.sqrt(years)
    if spread == 0:
        return {"price": show(discount * max(sign * (forward - strike), 0.0))}
    d1 = math.log(forward / strike) / spread + spread / 2
    d2 = d1 - spread
    return {"price": show(discount * sign * (forward * normal(sign * d1) - strike * normal(sign * d2)))}


SIGN = {"call": 1, "put": -1}


def normal(x: float) -> float:
    return math.erfc(-x / math.sqrt(2)) / 2


def implied_volatility(config: dict[str, Any]) -> dict[str, Any]:
    """Volatility that reproduces a price. A price outside the no-arbitrage range has none."""
    forward, strike, discount, price = (float(config[k]) for k in ("forward", "strike", "discount", "price"))
    sign = SIGN[config["kind"]]
    floor, roof = discount * max(sign * (forward - strike), 0.0), discount * (forward if sign > 0 else strike)
    if not floor < price < roof:
        raise Refused("PRICE_OUTSIDE_BOUNDS")
    low, high = 0.0, float(config["max_volatility"])
    if float(black76({**config, "volatility": high})["price"]) < price:
        raise Refused("ABOVE_MAX_VOLATILITY")
    for _ in range(200):
        middle = (low + high) / 2
        low, high = (
            (middle, high) if float(black76({**config, "volatility": middle})["price"]) < price else (low, middle)
        )
    return {"volatility": show((low + high) / 2)}


def simulate(config: dict[str, Any]) -> dict[str, Any]:
    """Seeded terminal loss sample. The same seed must give the same bytes."""
    import random

    rng = random.Random(config["seed"])  # noqa: S311 - reproducible sample
    losses = [
        show(-float(config["drift"]) - float(config["volatility"]) * rng.gauss(0, 1)) for _ in range(config["paths"])
    ]
    return {"losses_head": losses[:5], **tail({"losses": losses, "level": config["level"]})}


OPERATIONS = {
    "study": study,
    "regression": regression,
    "tail": tail,
    "portfolio": portfolio,
    "black76": black76,
    "implied_volatility": implied_volatility,
    "simulate": simulate,
}


def answer(operation: str, value: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"value": OPERATIONS[operation](value)}
    except Refused as error:
        return {"error": error.code}

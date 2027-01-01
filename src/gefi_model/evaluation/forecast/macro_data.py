"""Synthetic scenario paths and point-in-time publications used by the macro laboratory."""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from statistics import mean
from typing import Final

from ..canonical import EvalError
from .data import stamp

TRAIN_END: Final = 20
EVALUATION_START: Final = 32
SHIFT: Final = 40
QUARTERS: Final = 48
TARGETS: Final = ("growth", "inflation")
INDICATORS: Final = ("activity", "prices", "orders", "credit", "energy_survey")
SHOCKS: Final = ("rate", "fiscal", "energy", "exchange", "demand")


@dataclass(frozen=True)
class Economy:
    name: str
    trade: float
    energy_imports: float
    variable_debt: float
    policy_response: float
    fiscal_space: float
    receipt_delay: int


ECONOMIES: Final = (
    Economy("meridian", 0.75, 0.82, 0.65, 0.52, 0.40, 4),
    Economy("ridgetown", 0.28, 0.25, 0.22, 0.18, 0.85, 10),
)


@dataclass(frozen=True)
class Month:
    activity: float
    growth: float
    prices: float
    monthly_inflation: float
    credit: float
    employment: float
    exports: float
    imports: float
    rate: float
    fiscal: float
    energy: float
    exchange: float
    demand: float
    opening_cash: float
    receipts: float
    payroll: float
    energy_bill: float
    imported_inputs: float
    debt_service: float
    closing_cash: float


def simulate(economy: Economy, seed: int, *, shock: str | None = None, quarters: int = QUARTERS) -> tuple[Month, ...]:
    """Run a monthly structural exercise with common disturbances and dimensionless balances."""
    if shock is not None and shock not in SHOCKS:
        raise EvalError("macro_shock_unknown", shock)
    rng = random.Random(f"macro-path-v1:{seed}:{economy.name}")  # noqa: S311 - public synthetic noise
    months: list[Month] = []
    activity = prices = credit = employment = 100.0
    cash, inflation, growth, fx, rate = 60.0, 0.2, 0.2, 0.0, 3.0
    for m in range(quarters * 3):
        q = m // 3
        season = math.sin(2 * math.pi * m / 12)
        # A late change in cycle phase, import costs and transmission is fixed by reference month.
        shifted = q >= SHIFT
        cycle = math.sin(2 * math.pi * m / 31 + economy.trade + (1.7 if shifted else 0))
        impulse = 0.8 ** (m - 108) if m >= 108 and shock is not None else 0.0
        demand = 0.85 * cycle + 0.08 * rng.gauss(0, 1) - (1.4 * impulse if shock == "demand" else 0)
        energy = 0.30 * season + 0.40 * cycle + 0.45 * shifted + (2.1 * impulse if shock == "energy" else 0)
        fiscal = economy.fiscal_space * (0.25 - 0.16 * cycle + (1.8 * impulse if shock == "fiscal" else 0))
        rate = 0.65 * rate + 0.35 * (3 + economy.policy_response * (inflation * 12 - 2))
        if shock == "rate":
            rate += 0.75 * impulse
        fx = 0.65 * fx + 0.22 * energy - 0.07 * (rate - 3) + (1.25 * impulse if shock == "exchange" else 0)
        exports = 12 * (1 + economy.trade * (0.055 * demand + 0.017 * fx))
        imports = 10 * (1 + economy.trade * (0.035 * growth + 0.019 * energy - 0.023 * fx))
        credit_change = 0.20 + 0.28 * growth - 0.19 * economy.variable_debt * (rate - 3) - 0.08 * shifted
        credit += credit_change
        growth = (
            0.11
            + 0.43 * growth
            + 0.34 * economy.trade * demand
            + 0.18 * fiscal
            + 0.25 * credit_change
            - 0.15 * economy.energy_imports * energy
            - 0.15 * economy.variable_debt * (rate - 3)
            + 0.08 * season
            + rng.gauss(0, 0.16)
        )
        inflation = (
            0.07
            + 0.42 * inflation
            + 0.16 * economy.energy_imports * energy
            + 0.14 * economy.trade * fx
            + 0.08 * growth
            + 0.04 * fiscal
            + rng.gauss(0, 0.055)
        )
        activity *= 1 + growth / 100
        prices *= 1 + inflation / 100
        employment *= 1 + (0.33 * growth - 0.025 * (rate - 3)) / 100
        receipts = 11 * activity * prices / 10_000 + 0.16 * (exports - imports)
        payroll = 7.3 * employment / 100 * (0.85 + 0.15 * prices / 100)
        energy_bill = 0.9 * (1 + 0.12 * economy.energy_imports * energy)
        imported_inputs = 1.9 * (1 + 0.10 * economy.trade * fx)
        debt_service = 0.5 + 110 * (economy.variable_debt * rate + (1 - economy.variable_debt) * 3) / 1200
        closing = cash + receipts - payroll - energy_bill - imported_inputs - debt_service
        months.append(
            Month(
                activity,
                growth,
                prices,
                inflation,
                credit,
                employment,
                exports,
                imports,
                rate,
                fiscal,
                energy,
                fx,
                demand,
                cash,
                receipts,
                payroll,
                energy_bill,
                imported_inputs,
                debt_service,
                closing,
            )
        )
        cash = closing
    return tuple(months)


def day(month: int, number: int) -> date:
    return date.fromisoformat(stamp(month, number)[:10])


@dataclass(frozen=True)
class Release:
    economy: str
    series: str
    period: int
    vintage: int
    published: date
    received: date
    value: float | None
    basis: str = "original"

    @property
    def key(self) -> tuple[str, int]:
        return self.series, self.period


Snapshot = dict[tuple[str, int], Release]


class Tape:
    """An offline release index. Both the official release and receipt must precede an origin."""

    def __init__(self, rows: Iterable[Release]) -> None:
        self._by_economy: dict[str, dict[tuple[str, int], list[Release]]] = {}
        for row in rows:
            step = 3 if row.series in TARGETS else 1
            if (
                row.series not in (*TARGETS, *INDICATORS)
                or row.period < 0
                or row.vintage not in (1, 2, 3)
                or row.published < day(step * (row.period + 1), 1)
                or row.received < row.published
                or (row.value is not None and not math.isfinite(row.value))
            ):
                raise EvalError("macro_release_invalid", f"{row.economy} {row.series} {row.period}")
            self._by_economy.setdefault(row.economy, {}).setdefault(row.key, []).append(row)
        for keys in self._by_economy.values():
            for versions in keys.values():
                versions.sort(key=lambda row: row.vintage)
                if any(a.vintage == b.vintage or a.published >= b.published for a, b in pairwise(versions)):
                    raise EvalError("macro_vintages_unordered")

    def snapshot(self, economy: str, origin: date, quarter: int) -> Snapshot:
        result = {}
        for key, versions in self._by_economy.get(economy, {}).items():
            limit = quarter if key[0] in TARGETS else 3 * quarter + 2
            if key[1] <= limit:
                row = next((r for r in reversed(versions) if r.received <= origin), None)
                if row is not None:
                    result[key] = row
        return result

    def published(self, economy: str, series: str, quarter: int, origin: date) -> bool:
        return any(row.published <= origin for row in self._by_economy.get(economy, {}).get((series, quarter), ()))

    def outcome(self, economy: str, series: str, quarter: int, vintage: int, cutoff: date) -> Release | None:
        return next(
            (
                row
                for row in self._by_economy.get(economy, {}).get((series, quarter), ())
                if row.vintage == vintage and row.received <= cutoff
            ),
            None,
        )


def releases(economy: Economy, seed: int, path: tuple[Month, ...]) -> tuple[Release, ...]:
    """Release synthetic changes in percentage-point units on asynchronous calendars.

    Historical rebasings change the known index levels, and the published normalized growth features stay comparable.
    Later seasonal and weighting vintages revise the monthly feature itself.
    """
    rng = random.Random(f"macro-vintage-v1:{seed}:{economy.name}")  # noqa: S311 - public synthetic noise
    rows = []
    for m, state in enumerate(path):
        previous_credit = path[m - 1].credit if m else 100.0
        truth = (state.growth, state.monthly_inflation, state.demand, state.credit - previous_credit, state.energy)
        for i, (name, value) in enumerate(zip(INDICATORS, truth, strict=True)):
            if name == "energy_survey" and m < 45:
                continue
            # Consecutive periods may be on different informational edges at the same origin.
            published = day(m + 1, (4, 9, 14, 20, 12)[i])
            received = published + timedelta(days=(economy.receipt_delay + m + i) % 8 + (15 if m % 29 == i else 0))
            known = None if (m + i * 7) % 43 == 5 else round(value + rng.gauss(0, 0.08), 8)
            rows.append(Release(economy.name, name, m, 1, published, received, known))
            if m % 7 == 0:
                revised = day(m + 3, 10)
                basis, revision = ("seasonal-adjustment", 0.025) if i % 2 else ("revised-weights", -0.035)
                rows.append(Release(economy.name, name, m, 2, revised, revised, round(value + revision, 8), basis))
            if m % 12 == 0 and name in ("activity", "prices"):
                rebased = day(m + 6, 8)
                field = "activity" if name == "activity" else "prices"
                current = getattr(state, field) * 2
                previous = (getattr(path[m - 1], field) if m else 100.0) * 2
                normalized = 100 * (current / previous - 1)
                rows.append(Release(economy.name, name, m, 3, rebased, rebased, round(normalized, 8), "rebased-rate"))
    for q in range(len(path) // 3):
        closing = path[3 * q + 2]
        present_output = mean(state.activity for state in path[3 * q : 3 * q + 3])
        prior_output = mean(state.activity for state in path[3 * q - 3 : 3 * q]) if q else None
        initial_prices = path[3 * (q - 3) - 1].prices if q >= 4 else None
        values = (
            None if prior_output is None else 100 * (present_output / prior_output - 1),
            None if initial_prices is None else 100 * (closing.prices / initial_prices - 1),
        )
        for name, target_value in zip(TARGETS, values, strict=True):
            for vintage, offset, number in ((1, 3, 24), (2, 6, 21), (3, 14, 20)):
                published = day(3 * q + offset, number)
                received = published + timedelta(days=economy.receipt_delay if q % 11 == 0 else 1)
                error = rng.gauss(0, 0.11 if vintage == 1 else 0.06) if vintage < 3 else 0
                known = None if target_value is None else round(target_value + error, 8)
                rows.append(Release(economy.name, name, q, vintage, published, received, known))
    return tuple(rows)

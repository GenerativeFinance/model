"""Exact synthetic sector accounts and conversions for the economic knowledge graph."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from fractions import Fraction
from typing import Annotated, Literal, Self, TypedDict

from pydantic import Field, model_validator

from gefi_model.contracts.common import Digest, Identifier, Integration, Model, Timestamp, inconsistent, require_unique
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.market import MarketStore
from gefi_model.knowledge.market_records import Amount, Currency, Day, MarketReceipt, MarketValue, MarketWindow
from gefi_model.knowledge.policy import Refused, require

Sector = Literal["households", "firms", "banks", "central_bank", "government", "external", "investors"]
SECTORS: tuple[Sector, ...] = ("households", "firms", "banks", "central_bank", "government", "external")
FlowKind = Literal[
    "consumption",
    "investment",
    "imports",
    "exports",
    "wages",
    "product_tax",
    "income_tax",
    "subsidy",
    "transfer",
    "interest",
]
Basis = Literal["nominal", "real", "not_applicable"]
TimeBasis = Literal["stock", "flow", "index", "level", "qoq", "yoy", "qoq_annualized"]
Exact = Annotated[str, Field(pattern=r"^-?(?:0|[1-9][0-9]{0,80})(?:\.[0-9]{1,24}|/[1-9][0-9]{0,80})?$(?!\n)")]


class Period(Model):
    start: Day
    end: Day

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.end < self.start:
            raise inconsistent("reference period ends before it starts")
        return self

    def quarter(self) -> bool:
        start, end = date.fromisoformat(self.start), date.fromisoformat(self.end)
        return (
            start.day == 1
            and start.month in (1, 4, 7, 10)
            and (end - start).days in (89, 90, 91)
            and (end.month == start.month + 2 and end.day == (31 if end.month in (3, 12) else 30))
        )


class Quantity(Model):
    value: Exact
    geography: Identifier
    unit: Identifier
    period: Period
    time_basis: TimeBasis
    basis: Basis = "not_applicable"
    aggregation: Literal["aggregate", "per_capita"] = "aggregate"
    adjustment: Literal["unadjusted", "seasonal"] = "unadjusted"
    valuation: Literal["additive", "chain_linked"] = "additive"
    base_period: Period | None = None

    @model_validator(mode="after")
    def _scale(self) -> Self:
        if (self.basis == "real") != (self.base_period is not None):
            raise inconsistent("real amounts require a price base")
        if self.valuation == "chain_linked" and self.basis != "real":
            raise inconsistent("chain-linked volumes require a real basis")
        if self.time_basis in {"qoq", "yoy", "qoq_annualized"} and (
            self.unit != "ratio" or self.basis != "not_applicable"
        ):
            raise inconsistent("growth rates require a dimensionless ratio and a specified period convention")
        if self.time_basis in {"qoq", "qoq_annualized"} and not self.period.quarter():
            raise inconsistent("quarter-on-quarter rates require a calendar quarter")
        return self


def annualize(quantity: Quantity) -> Quantity:
    """Compound a decimal quarter-on-quarter growth ratio across four quarters."""
    value = Fraction(quantity.value)
    require(quantity.time_basis == "qoq" and value >= -1, "economic_annualization_incompatible")
    return Quantity.model_validate(
        {
            **quantity.to_wire(),
            "period": quantity.period,
            "value": str((1 + value) ** 4 - 1),
            "time_basis": "qoq_annualized",
        }
    )


def real_value(nominal: Quantity, deflator: Quantity, base: Quantity) -> Quantity:
    require(
        nominal.basis == "nominal"
        and nominal.time_basis in {"stock", "flow", "level"}
        and nominal.valuation == "additive"
        and deflator.time_basis == base.time_basis == "index"
        and deflator.unit == base.unit
        and deflator.geography == base.geography == nominal.geography
        and deflator.period == nominal.period
        and deflator.adjustment == base.adjustment == nominal.adjustment
        and deflator.basis == base.basis == "not_applicable"
        and deflator.aggregation == base.aggregation == nominal.aggregation
        and deflator.valuation == base.valuation == "additive",
        "economic_deflator_incompatible",
    )
    price, base_price = Fraction(deflator.value), Fraction(base.value)
    require(price > 0 and base_price > 0, "economic_deflator_nonpositive")
    return Quantity.model_validate(
        {
            **nominal.to_wire(),
            "period": nominal.period,
            "value": str(Fraction(nominal.value) * base_price / price),
            "basis": "real",
            "base_period": base.period,
        }
    )


def additive_total(parts: tuple[Quantity, ...]) -> Quantity:
    require(bool(parts), "economic_quantity_missing")
    first = parts[0]
    dimension = first.model_dump(exclude={"value"})
    require(
        first.valuation == "additive"
        and first.aggregation == "aggregate"
        and first.time_basis in {"stock", "flow"}
        and all(part.model_dump(exclude={"value"}) == dimension for part in parts),
        "economic_nonadditive_quantities",
    )
    return Quantity.model_validate({**dimension, "value": str(sum(Fraction(part.value) for part in parts))})


class OpenValue(Model):
    """A selected market or release value together with its original receipt and source revision."""

    value: Amount
    unit: Identifier
    reference: Period
    available_at: Timestamp
    receipt: MarketReceipt
    source: Identifier
    revision: Identifier
    vintage: Identifier
    content_sha256: Digest


def _open_economic(store: MarketStore, access: Access, receipt: MarketReceipt) -> MarketWindow:
    """Reopen a point-in-time vintage through #258 so current rights govern each read."""
    require(
        receipt.request.mode == "as_received"
        and receipt.request.simulation == "observed"
        and receipt.request.role != "target",
        "economic_replay_requires_received_observation",
    )
    return store.open(access, receipt)


def _value(window: MarketWindow, end: Day) -> OpenValue:
    values = [
        item
        for item in window.records
        if item.record.effective_on == end and isinstance(item.record.payload, MarketValue)
    ]
    require(len(values) == 1, "economic_mark_missing")
    item = values[0]
    record = item.record
    mark = record.payload
    if not isinstance(mark, MarketValue) or mark.amount is None:
        raise Refused("economic_mark_missing")
    return OpenValue(
        value=mark.amount,
        unit=mark.unit,
        reference=Period(start=record.reference_start or end, end=end),
        available_at=max(record.public_from(window.series), item.received_at, item.admitted_at),
        receipt=window.receipt,
        source=item.source,
        revision=item.source_revision,
        vintage=record.vintage,
        content_sha256=item.content_sha256,
    )


def open_economic_value(store: MarketStore, access: Access, receipt: MarketReceipt, end: Day) -> OpenValue:
    return _value(_open_economic(store, access, receipt), end)


def convert_currency(
    amount: Quantity, currency: Currency, store: MarketStore, access: Access, receipt: MarketReceipt, end: Day
) -> tuple[Quantity, OpenValue]:
    """Convert a nominal stock or level at its close, retaining the conversion mark."""
    require(
        amount.basis == "nominal"
        and amount.time_basis in {"stock", "level"}
        and amount.valuation == "additive"
        and amount.period.end == end,
        "economic_fx_requires_nominal_mark",
    )
    window = _open_economic(store, access, receipt)
    quote = _value(window, end)
    require(
        quote.unit == f"{currency}/{amount.unit}" or quote.unit == f"{amount.unit}/{currency}",
        "economic_fx_pair_mismatch",
    )
    # Prove the selected value belongs to a series that actually declares this FX orientation.
    require(window.series.asset == "fx" and quote.unit == window.series.unit, "economic_fx_pair_mismatch")
    rate = Fraction(quote.value)
    require(rate > 0, "economic_fx_nonpositive")
    if window.series.quote_currency != currency:
        rate = 1 / rate
    converted = Quantity.model_validate(
        {**amount.to_wire(), "period": amount.period, "value": str(Fraction(amount.value) * rate), "unit": currency}
    )
    return converted, quote


class Flow(Model):
    id: Identifier
    payer: Sector
    payee: Sector
    kind: FlowKind
    amount: Amount

    @model_validator(mode="after")
    def _pair(self) -> Self:
        if self.payer == self.payee or Fraction(self.amount) < 0:
            raise inconsistent("flows move a nonnegative amount between distinct sectors")
        if self.kind == "exports" and (self.payer != "external" or self.payee == "external"):
            raise inconsistent("exports are paid for by the external sector")
        if self.kind == "imports" and (self.payee != "external" or self.payer == "external"):
            raise inconsistent("imports are paid to the external sector")
        if self.kind == "consumption" and (self.payer not in {"households", "government"} or self.payee == "external"):
            raise inconsistent("final expenditure is recorded through resident suppliers")
        if self.kind == "investment" and "external" in (self.payer, self.payee):
            raise inconsistent("domestic formation is recorded through resident suppliers")
        if self.kind in {"income_tax", "product_tax"} and self.payee != "government":
            raise inconsistent("taxes are paid to the government")
        if self.kind == "subsidy" and self.payer != "government":
            raise inconsistent("subsidies are paid by the government")
        return self


class Production(Model):
    sector: Sector
    output: Amount
    intermediate: Amount
    operating_surplus: Amount

    @model_validator(mode="after")
    def _domestic(self) -> Self:
        if self.sector == "external" or min(Fraction(self.output), Fraction(self.intermediate)) < 0:
            raise inconsistent("production records domestic output and intermediate consumption")
        return self


class Balance(Model):
    sector: Sector
    instrument: Identifier
    side: Literal["asset", "liability"]
    opening: Amount
    transactions: Amount
    valuation: Amount
    other_volume: Amount = "0"
    closing: Amount

    @model_validator(mode="after")
    def _stock(self) -> Self:
        if min(Fraction(self.opening), Fraction(self.closing)) < 0:
            raise inconsistent("gross positions are nonnegative on either side of the balance sheet")
        return self


class CreditEvent(Model):
    id: Identifier
    lender: Literal["banks", "central_bank"]
    borrower: Sector
    action: Literal["originate", "repay"]
    loan: Identifier
    deposit: Identifier
    principal: Amount

    @model_validator(mode="after")
    def _pair(self) -> Self:
        if self.lender == self.borrower or self.loan == self.deposit or Fraction(self.principal) <= 0:
            raise inconsistent("credit requires distinct counterparties, instruments and positive principal")
        return self


class EconomyAccounts(Model):
    format: Literal["gefi.economy-accounts.v1"] = "gefi.economy-accounts.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    economy: Identifier
    currency: Currency
    period: Period
    production: Annotated[tuple[Production, ...], Field(min_length=1, max_length=6)]
    flows: Annotated[tuple[Flow, ...], Field(min_length=1, max_length=10_000)]
    balances: Annotated[tuple[Balance, ...], Field(min_length=1, max_length=10_000)]
    credit: Annotated[tuple[CreditEvent, ...], Field(max_length=10_000)] = ()

    @model_validator(mode="after")
    def _identities(self) -> Self:
        require_unique([line.sector for line in self.production], "sector production")
        require_unique([line.id for line in self.flows], "flow")
        require_unique([event.id for event in self.credit], "credit event")
        require_unique([f"{b.sector}/{b.side}/{b.instrument}" for b in self.balances], "sector position")
        positioned = {b.sector for b in self.balances}
        participants = (
            {entry.sector for entry in self.production}
            | {sector for flow in self.flows for sector in (flow.payer, flow.payee)}
            | {event.borrower for event in self.credit}
        )
        if not (set(SECTORS) | participants) <= positioned:
            raise inconsistent("all core sectors and every participating sector must report positions")
        return self


def _credit_residuals(accounts: EconomyAccounts) -> dict[str, Fraction]:
    expected: defaultdict[tuple[str, str, str], Fraction] = defaultdict(Fraction)
    for event in accounts.credit:
        amount = Fraction(event.principal) * (1 if event.action == "originate" else -1)
        for key in (
            (event.lender, "asset", event.loan),
            (event.borrower, "liability", event.loan),
            (event.borrower, "asset", event.deposit),
            (event.lender, "liability", event.deposit),
        ):
            expected[key] += amount
    actual: dict[tuple[str, str, str], Fraction] = {
        (b.sector, b.side, b.instrument): Fraction(b.transactions) for b in accounts.balances
    }
    held: dict[str, Fraction] = {}
    instruments = {key[2] for key in expected}
    for position in expected.keys() | {key for key in actual if key[2] in instruments}:
        held["credit/" + "/".join(position)] = actual.get(position, Fraction(0)) - expected[position]
    return dict(sorted(held.items()))


class AccountReport(TypedDict):
    integration: Literal["mock"]
    qualifies: Literal["nothing"]
    economy: str
    currency: str
    reference_period: dict[str, str]
    basis: Literal["nominal"]
    gdp: dict[str, str]
    saving: dict[str, str]
    lending: dict[str, str]
    residuals: dict[str, str]
    balanced: bool


def reconcile(accounts: EconomyAccounts) -> AccountReport:
    """Report differences on each side of the accounts without adding a balancing entry."""
    totals: defaultdict[str, Fraction] = defaultdict(Fraction)
    sectors = (*SECTORS, "investors") if any(stock.sector == "investors" for stock in accounts.balances) else SECTORS
    lending = dict.fromkeys(sectors, Fraction(0))
    saving = dict.fromkeys(sectors, Fraction(0))
    domestic_wages = Fraction(0)
    for flow in accounts.flows:
        amount = Fraction(flow.amount)
        totals[flow.kind] += amount
        if flow.kind == "wages" and flow.payer != "external":
            domestic_wages += amount
        lending[flow.payer] -= amount
        lending[flow.payee] += amount
        if flow.kind != "investment":
            saving[flow.payer] -= amount
            saving[flow.payee] += amount
    taxes = totals["product_tax"] - totals["subsidy"]
    expenditure = totals["consumption"] + totals["investment"] + totals["exports"] - totals["imports"]
    output = (
        sum((Fraction(entry.output) - Fraction(entry.intermediate) for entry in accounts.production), Fraction(0))
        + taxes
    )
    income = (
        sum((Fraction(entry.operating_surplus) for entry in accounts.production), Fraction(0)) + domestic_wages + taxes
    )
    residuals: dict[str, Fraction] = {
        "expenditure_minus_output": expenditure - output,
        "expenditure_minus_income": expenditure - income,
    }
    financing = dict.fromkeys(sectors, Fraction(0))
    instruments: dict[tuple[str, str], Fraction] = {}
    for stock in accounts.balances:
        opening, transactions, valuation, other, closing = map(
            Fraction, (stock.opening, stock.transactions, stock.valuation, stock.other_volume, stock.closing)
        )
        residuals[f"bridge/{stock.sector}/{stock.side}/{stock.instrument}"] = (
            closing - opening - transactions - valuation - other
        )
        sign = 1 if stock.side == "asset" else -1
        financing[stock.sector] += sign * transactions
        for label, amount in (
            ("opening", opening),
            ("transactions", transactions),
            ("valuation", valuation),
            ("other_volume", other),
            ("closing", closing),
        ):
            key = stock.instrument, label
            instruments[key] = instruments.get(key, Fraction(0)) + sign * amount
    residuals.update(_credit_residuals(accounts))
    residuals.update({f"financing/{sector}": lending[sector] - financing[sector] for sector in sectors})
    residuals.update(
        {f"counterparty/{instrument}/{label}": amount for (instrument, label), amount in instruments.items()}
    )
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "economy": accounts.economy,
        "currency": accounts.currency,
        "reference_period": {"start": accounts.period.start, "end": accounts.period.end},
        "basis": "nominal",
        "gdp": {"expenditure": str(expenditure), "output": str(output), "income": str(income)},
        "saving": {s: str(v) for s, v in saving.items()},
        "lending": {s: str(v) for s, v in lending.items()},
        "residuals": {name: str(amount) for name, amount in residuals.items() if amount},
        "balanced": not any(residuals.values()),
    }

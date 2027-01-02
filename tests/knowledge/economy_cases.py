"""Two fictional economies, a versioned source register and a policy path (#263)."""

from __future__ import annotations

from itertools import pairwise
from typing import Literal

from gefi_model.canonical import digest
from gefi_model.knowledge.catalogue import SourceClaim, SpecialistProfile
from gefi_model.knowledge.economic_accounts import (
    Balance,
    CreditEvent,
    EconomyAccounts,
    Flow,
    FlowKind,
    Period,
    Production,
    Sector,
)
from gefi_model.knowledge.economic_graph import EconomicGraph, Evidence, Indicator, Lag, ProfileLink, Relationship, Sign

PERIOD = Period(start="2026-01-01", end="2026-03-31")
AT = "2026-04-15T00:00:00Z"
START = "2026-04-01T00:00:00Z"
END = "2027-01-01T00:00:00Z"


def economy(name: str) -> EconomyAccounts:
    island = name == "island"
    production = (
        Production(
            sector="firms",
            output="85" if island else "80",
            intermediate="18" if island else "38",
            operating_surplus="27" if island else "18",
        ),
        Production(
            sector="government",
            output="10" if island else "8",
            intermediate="0" if island else "2",
            operating_surplus="0" if island else "2",
        ),
    )
    plan: tuple[tuple[Sector, Sector, FlowKind, int, int], ...] = (
        ("households", "firms", "consumption", 50, 32),
        ("government", "firms", "consumption", 10, 12),
        ("firms", "government", "investment", 10, 0),
        ("government", "firms", "investment", 0, 16),
        ("external", "firms", "exports", 20, 6),
        ("firms", "external", "imports", 10, 0),
        ("government", "external", "imports", 0, 22),
        ("firms", "households", "wages", 45, 20),
        ("government", "households", "wages", 5, 8),
        ("households", "government", "income_tax", 10, 6),
        ("government", "households", "transfer", 5, 15),
        ("firms", "government", "product_tax", 5, 2),
        ("government", "firms", "subsidy", 2, 6),
        ("firms", "banks", "interest", 3, 0),
        ("households", "banks", "interest", 0, 2),
    )
    flows = tuple(
        Flow(id=f"flow-{i}", payer=payer, payee=payee, kind=kind, amount=str(amount))
        for i, (payer, payee, kind, a, b) in enumerate(plan)
        if (amount := a if island else b)
    )
    financing: tuple[tuple[Sector, int], ...] = (
        ("households", -5 if island else 3),
        ("firms", 9 if island else 50),
        ("government", 3 if island else -71),
        ("banks", 3 if island else 2),
        ("central_bank", 0),
        ("external", -10 if island else 16),
    )
    balances = [
        Balance(
            sector=s,
            instrument="settlement",
            side="asset" if n >= 0 else "liability",
            opening=str(10 * abs(n)),
            transactions=str(abs(n)),
            valuation="2" if s in {"firms", "external"} and island else "0",
            closing=str(11 * abs(n) + (2 if s in {"firms", "external"} and island else 0)),
        )
        for s, n in financing
    ]
    principal = 10 if island else 4
    borrower: Sector = "households" if island else "firms"
    positions: tuple[tuple[Sector, Literal["asset", "liability"], str], ...] = (
        ("banks", "asset", "loan"),
        (borrower, "liability", "loan"),
        (borrower, "asset", "deposit"),
        ("banks", "liability", "deposit"),
    )
    for sector, side, instrument in positions:
        change = principal if island else -principal
        balances.append(
            Balance(
                sector=sector,
                side=side,
                instrument=instrument,
                opening="20",
                transactions=str(change),
                valuation="0",
                closing=str(20 + change),
            )
        )
    return EconomyAccounts(
        economy=name,
        currency="USD" if island else "EUR",
        period=PERIOD,
        production=production,
        flows=flows,
        balances=tuple(balances),
        credit=(
            CreditEvent(
                id="loan-desk",
                lender="banks",
                borrower=borrower,
                loan="loan",
                deposit="deposit",
                action="originate" if island else "repay",
                principal=str(principal),
            ),
        ),
    )


def profiles() -> dict[tuple[str, str], SpecialistProfile]:
    return {
        (model, "synthetic-v1"): SpecialistProfile(
            model_id=model,
            version="synthetic-v1",
            kind="original",
            domain="fictional-macro",
            sources=(
                SourceClaim(
                    source_id=f"made-up-{model}", revision="r1", authority="research_register", row_sha256=digest(model)
                ),
            ),
            scope="Synthetic indicator-link rehearsal.",
            limitations=("No operational eligibility.",),
            author="fixture-author",
            owner="fixture-owner",
            lifecycle="specified",
        )
        for model in ("GF-M01", "GF-M04", "GF-M49", "GF-M55")
    }


def policy_path() -> EconomicGraph:
    indicators: tuple[Indicator, ...] = (
        Indicator(
            id="rate",
            metric="policy_rate",
            sector="central_bank",
            geography="island",
            unit="bps",
            basis="not_applicable",
            time_basis="level",
        ),
        Indicator(
            id="funding",
            metric="funding_cost",
            sector="banks",
            geography="island",
            unit="bps",
            basis="not_applicable",
            time_basis="level",
        ),
        Indicator(
            id="standards",
            metric="lending_conditions",
            sector="banks",
            geography="island",
            unit="index",
            basis="not_applicable",
            time_basis="level",
        ),
        Indicator(
            id="demand",
            metric="demand",
            sector="households",
            geography="island",
            unit="USD",
            basis="real",
            time_basis="flow",
        ),
        Indicator(
            id="inflation",
            metric="inflation",
            sector="households",
            geography="island",
            unit="ratio",
            basis="not_applicable",
            time_basis="qoq",
        ),
    )
    sources = tuple(
        Evidence(
            id=f"evidence-{i}",
            source="synthetic-design",
            revision="r1",
            digest=digest(["synthetic", i]),
            geography="island",
            known_at=START,
            valid_until=END,
            locator=f"scenario/{i}",
            kind="synthetic",
        )
        for i in range(4)
    )
    assumptions: tuple[tuple[str, tuple[Sign, ...], tuple[Lag, Lag], str], ...] = (
        ("floating-funding", ("positive",), (1, 15), "Fixed funding can reprice more slowly."),
        ("capital-buffer", ("positive", "zero"), (7, 45), "Banks may absorb the cost in margin."),
        ("credit-sensitive", ("negative", "zero"), (30, 180), "Cash-funded households may keep spending."),
        ("no-supply-shock", ("positive", "ambiguous"), (60, 360), "A supply shock can raise prices as demand falls."),
    )
    edges = tuple(
        Relationship(
            id=f"pass-through-{i}",
            source=a.id,
            target=b.id,
            kind="mechanism",
            geography="island",
            source_unit=a.unit,
            target_unit=b.unit,
            source_time=a.time_basis,
            target_time=b.time_basis,
            revision="r1",
            valid_from=START,
            valid_until=END,
            evidence=(f"evidence-{i}",),
            conditions=(condition,),
            signs=signs,
            lag_days=lag,
            alternatives=(alternate,),
            counterexamples=(alternate,),
        )
        for i, ((a, b), (condition, signs, lag, alternate)) in enumerate(
            zip(pairwise(indicators), assumptions, strict=True)
        )
    )
    declared = profiles()
    model_links: tuple[tuple[str, Literal["GF-M01", "GF-M04", "GF-M49", "GF-M55"]], ...] = (
        ("demand", "GF-M01"),
        ("rate", "GF-M04"),
        ("inflation", "GF-M49"),
        ("inflation", "GF-M55"),
    )
    return EconomicGraph(
        revision="synthetic-1",
        geography="island",
        indicators=indicators,
        relationships=edges,
        sources=sources,
        profiles=tuple(
            ProfileLink(
                indicator=indicator,
                model=model,
                version="synthetic-v1",
                profile_sha256=declared[(model, "synthetic-v1")].digest(),
                purpose="Fixture tests the indicator identity.",
            )
            for indicator, model in model_links
        ),
    )


def economic_shocks() -> EconomicGraph:
    """Five scenario families with distinct transmission assumptions and synthetic evidence."""
    graph = policy_path()
    fiscal = Indicator(
        id="income-tax",
        metric="taxation",
        sector="government",
        geography="island",
        unit="USD",
        basis="nominal",
        time_basis="flow",
    )
    exchange = Indicator(
        id="dollar-quote",
        metric="exchange_rate",
        sector="external",
        geography="island",
        unit="USD/EUR",
        basis="not_applicable",
        time_basis="level",
    )
    imports = Indicator(
        id="import-cost",
        metric="import_cost",
        sector="firms",
        geography="island",
        unit="USD",
        basis="nominal",
        time_basis="flow",
    )
    margin = Indicator(
        id="cash-margin",
        metric="cash_margin",
        sector="firms",
        geography="island",
        unit="USD",
        basis="nominal",
        time_basis="flow",
    )
    energy = Indicator(
        id="fuel-price",
        metric="energy_price",
        sector="external",
        geography="island",
        unit="USD/barrel",
        basis="nominal",
        time_basis="level",
    )
    credit = Indicator(
        id="credit-supply",
        metric="credit_supply",
        sector="banks",
        geography="island",
        unit="USD",
        basis="nominal",
        time_basis="flow",
    )
    indicators = (*graph.indicators, fiscal, exchange, imports, margin, energy, credit)
    known = {indicator.id: indicator for indicator in indicators}
    specs: tuple[tuple[str, str, str, str, Sign, tuple[Lag, Lag], str], ...] = (
        (
            "fiscal-demand",
            fiscal.id,
            "demand",
            "liquidity-constrained",
            "negative",
            (20, 90),
            "Households can smooth spending from accumulated savings.",
        ),
        (
            "fx-import",
            exchange.id,
            imports.id,
            "unhedged-eur-invoices",
            "positive",
            (0, 60),
            "Currency hedges or dollar invoices can defer pass-through.",
        ),
        (
            "imports-margin",
            imports.id,
            margin.id,
            "fixed-selling-price",
            "negative",
            (5, 90),
            "A seller with pricing power can pass costs to customers.",
        ),
        (
            "energy-inflation",
            energy.id,
            "inflation",
            "fuel-marginal",
            "positive",
            (10, 100),
            "Regulated energy tariffs can defer household price changes.",
        ),
        (
            "credit-demand",
            credit.id,
            "demand",
            "credit-constrained",
            "positive",
            (20, 180),
            "Borrowers may build liquid reserves instead of spending.",
        ),
    )
    edges = list(graph.relationships)
    sources = list(graph.sources)
    for name, origin, destination, condition, sign, lag, alternative in specs:
        source, target = known[origin], known[destination]
        sources.append(
            Evidence(
                id=f"study-{name}",
                source=f"note-{name}",
                revision="r1",
                digest=digest(["scenario", name]),
                geography=graph.geography,
                known_at=START,
                valid_until=END,
                locator=f"scenario/{name}",
                kind="synthetic",
            )
        )
        edges.append(
            Relationship(
                id=name,
                source=origin,
                target=destination,
                kind="hypothesis",
                geography=graph.geography,
                source_unit=source.unit,
                target_unit=target.unit,
                source_time=source.time_basis,
                target_time=target.time_basis,
                revision="r1",
                valid_from=START,
                valid_until=END,
                evidence=(sources[-1].id,),
                conditions=(condition,),
                signs=(sign, "zero"),
                lag_days=lag,
                alternatives=(alternative,),
                counterexamples=(alternative,),
            )
        )
    opposed = Evidence(
        id="study-hedged-imports",
        source="note-hedged-imports",
        revision="r1",
        digest=digest("hedged-invoices"),
        geography=graph.geography,
        known_at=START,
        valid_until=END,
        locator="scenario/hedges",
        kind="synthetic",
    )
    for index, edge in enumerate(edges):
        if edge.id == "fx-import":
            edges[index] = edge.model_copy(update={"counterevidence": (opposed.id,)})
    return EconomicGraph(
        revision="synthetic-shocks-1",
        geography=graph.geography,
        indicators=indicators,
        relationships=tuple(edges),
        sources=(*sources, opposed),
        profiles=graph.profiles,
    )

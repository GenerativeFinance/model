"""Reconcile synthetic sector accounts and separate documented policy paths from causal inference."""

from __future__ import annotations

import json

import pytest
from knowledge.economy_cases import AT, PERIOD, economy, policy_path, profiles
from knowledge.market_cases import ACCESS, FX, MACRO, MarketDesk, ask, seed
from knowledge_support import refuses
from pydantic import ValidationError

from gefi_model.knowledge.economic_accounts import (
    EconomyAccounts,
    Flow,
    Period,
    Quantity,
    additive_total,
    annualize,
    convert_currency,
    open_economic_value,
    real_value,
    reconcile,
)
from gefi_model.knowledge.economic_graph import EconomicGraph, Transmission, validate_profiles


@pytest.mark.parametrize(("name", "gdp", "lending"), [("island", "80", "-5"), ("mainland", "44", "3")])
def test_two_fictional_economies_close_exactly(name: str, gdp: str, lending: str) -> None:
    accounts = economy(name)
    assert EconomyAccounts.model_validate_json(accounts.model_dump_json()) == accounts
    report = reconcile(accounts)
    assert report["balanced"]
    assert report["gdp"] == dict.fromkeys(("expenditure", "output", "income"), gdp)
    assert report["lending"]["households"] == lending
    assert report["integration"] == "mock"
    assert report["qualifies"] == "nothing"


def test_double_counted_transfer_and_missing_stock_valuation_leave_residuals() -> None:
    accounts = economy("island")
    cloned = next(flow for flow in accounts.flows if flow.kind == "transfer").model_copy(
        update={"kind": "consumption", "payer": "households", "payee": "government"}
    )
    double_count = accounts.model_copy(
        update={"flows": tuple(cloned if f.id == cloned.id else f for f in accounts.flows)}
    )
    result = reconcile(double_count)
    assert result["gdp"] == {"expenditure": "85", "output": "80", "income": "80"}
    assert result["residuals"]["expenditure_minus_output"] == "5"
    balances = tuple(b.model_copy(update={"valuation": "0"}) if b.sector == "firms" else b for b in accounts.balances)
    report = reconcile(accounts.model_copy(update={"balances": balances}))
    assert report["residuals"]["bridge/firms/asset/settlement"] == "2"


def test_wages_from_external_production_affect_income_without_inflating_domestic_gdp() -> None:
    accounts = economy("island")
    foreign_income = Flow(id="foreign-employer", payer="external", payee="households", kind="wages", amount="4")
    report = reconcile(accounts.model_copy(update={"flows": (*accounts.flows, foreign_income)}))
    assert report["gdp"] == dict.fromkeys(("expenditure", "output", "income"), "80")
    assert report["saving"]["households"] == "-1"
    assert report["residuals"]["financing/households"] == "4"


def test_credit_creation_adds_both_positions_without_changing_gdp() -> None:
    accounts = economy("island")
    changed = tuple(
        b.model_copy(update={"transactions": "0", "closing": b.opening})
        if b.instrument == "deposit" and b.side == "liability"
        else b
        for b in accounts.balances
    )
    report = reconcile(accounts.model_copy(update={"balances": changed}))
    assert report["gdp"] == reconcile(accounts)["gdp"]
    assert report["residuals"]["credit/banks/liability/deposit"] == "-10"
    assert report["residuals"]["counterparty/deposit/transactions"] == "10"


def test_reference_period_nominal_real_and_annualization() -> None:
    next_period = Period(start="2026-04-01", end="2026-06-30")
    prior = Quantity(value="100", geography="island", unit="USD", period=PERIOD, time_basis="flow", basis="nominal")
    rising = prior.model_copy(update={"period": next_period, "value": "110"})
    base = Quantity(value="100", geography="island", unit="deflator", period=PERIOD, time_basis="index")
    higher_prices = base.model_copy(update={"period": next_period, "value": "125"})
    now = real_value(rising, higher_prices, base)
    assert now.value == "88"
    assert now.base_period == PERIOD
    assert real_value(prior, base, base).value == "100"
    refuses("economic_nonadditive_quantities", additive_total, (rising, now))
    refuses(
        "economic_nonadditive_quantities",
        additive_total,
        (rising, rising.model_copy(update={"aggregation": "per_capita"})),
    )
    refuses("economic_nonadditive_quantities", additive_total, (now.model_copy(update={"valuation": "chain_linked"}),))
    refuses(
        "economic_nonadditive_quantities", additive_total, (rising, rising.model_copy(update={"time_basis": "stock"}))
    )
    growth = Quantity(value="1/10", geography="island", unit="ratio", period=PERIOD, time_basis="qoq")
    assert annualize(growth).value == "4641/10000"
    refuses("economic_annualization_incompatible", annualize, growth.model_copy(update={"time_basis": "yoy"}))


def test_reopen_march_release_without_later_revision_and_exact_fx_mark() -> None:
    desk = MarketDesk()
    seed(desk)
    old = ask(start="2026-02-28", end="2026-02-28", cutoff="2026-03-12T12:00:01Z", resolution="day")
    before = desk.market.select(ACCESS, MACRO.series_id, old)
    release = open_economic_value(desk.market, ACCESS, before.receipt, "2026-02-28")
    assert (release.value, release.reference.start, release.available_at, release.vintage) == (
        "200.10",
        "2026-02-01",
        "2026-03-11T17:00:00Z",
        "first",
    )
    quote = desk.market.select(ACCESS, FX.series_id, ask(start="2026-03-09", end="2026-03-09"))
    incoming = Quantity(
        value="80",
        geography="island",
        unit="EUR",
        time_basis="stock",
        basis="nominal",
        period=Period(start="2026-03-09", end="2026-03-09"),
    )
    converted, mark = convert_currency(incoming, "USD", desk.market, ACCESS, quote.receipt, "2026-03-09")
    assert converted.value == "100"
    assert mark.unit == "USD/EUR"
    refuses(
        "economic_fx_requires_nominal_mark",
        convert_currency,
        incoming.model_copy(update={"time_basis": "flow"}),
        "USD",
        desk.market,
        ACCESS,
        quote.receipt,
        "2026-03-09",
    )


def test_policy_path_tracks_evidence_conditions_lags_and_counterexamples() -> None:
    graph = policy_path()
    assert EconomicGraph.model_validate_json(graph.model_dump_json()) == graph
    tracer = Transmission(graph)
    reviewed = {source.id: source.identity() for source in graph.sources}
    conditions = frozenset(c for link in graph.relationships for c in link.conditions)
    report = tracer.trace("rate", "inflation", at=AT, reviewed=reviewed, conditions=conditions)
    (path,) = report["paths"]
    assert path["indicators"] == ("rate", "funding", "standards", "demand", "inflation")
    assert path["status"] == "documented"
    assert not path["causal_established"]
    assert path["links"][2]["lag_days"] == (30, 180)
    assert all(link["sources"] and link["alternatives"] and link["counterexamples"] for link in path["links"])
    reviewed.pop("evidence-1")
    missing = tracer.trace("rate", "inflation", at=AT, reviewed=reviewed, conditions=conditions - {"no-supply-shock"})
    links = missing["paths"][0]["links"]
    assert links[1]["status"] == "unknown"
    assert links[3]["missing_conditions"] == ("no-supply-shock",)
    assert missing["paths"][0]["status"] == "unknown"
    limited = tracer.trace("rate", "inflation", at=AT, reviewed=reviewed, conditions=conditions, max_edges=2)
    assert limited["truncated"]
    assert limited["edges_examined"] == 2


def test_profile_identity_and_edge_dimensions_are_validated() -> None:
    graph = policy_path()
    available = profiles()
    reviewed = {key: value.digest() for key, value in available.items()}
    assert set(validate_profiles(graph, available, reviewed).values()) == {"bound"}
    reviewed.pop(("GF-M55", "synthetic-v1"))
    assert validate_profiles(graph, available, reviewed)["inflation/GF-M55/synthetic-v1"] == "unverified"
    body = graph.to_wire()
    body["relationships"][0]["target_unit"] = "USD"
    with pytest.raises(ValidationError, match="dimensions"):
        EconomicGraph.model_validate_json(json.dumps(body))


def test_expired_evidence_and_correlation_do_not_establish_a_mechanism() -> None:
    base = policy_path()
    report = base.to_wire()
    report["sources"][0]["valid_until"] = "2026-04-10T00:00:00Z"
    report["sources"][1]["kind"] = "descriptive"
    report["relationships"][1]["kind"] = "correlation"
    graph = EconomicGraph.model_validate_json(json.dumps(report))
    tracer = Transmission(graph)
    reviewed = {source.id: source.identity() for source in graph.sources}
    conditions = frozenset(c for link in graph.relationships for c in link.conditions)
    path = tracer.trace("rate", "inflation", at=AT, reviewed=reviewed, conditions=conditions)["paths"][0]
    assert path["links"][0]["status"] == "unknown"
    assert path["links"][1]["status"] == "documented"
    assert path["links"][1]["kind"] == "correlation"
    assert not path["causal_established"]
    assert path["status"] == "unknown"

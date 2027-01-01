"""Public synthetic scenarios for the cross-model graph."""

import pytest
from knowledge.financial_graph_cases import (
    ACCESS,
    AS_OF,
    FLOW,
    RATE,
    TRANSMISSION_CONDITIONS,
    build,
    explain_query,
    graph,
    link,
    node,
    pin,
    query,
    transmission_world,
)

from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.model_graph import Bridge, Explanation, FinancialGraph
from gefi_model.knowledge.policy import Refused
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.rights import RightsState, Subject


def test_rates_and_fx_paths_preserve_hypotheses_and_refuse_incomplete_contracts() -> None:
    nodes, edges, authority = graph()
    reader = build(nodes, edges, authority)
    rates = reader.impact(ACCESS, query("inflation"))
    assert [row.output for row in rates.affected] == ["debt-service", "yields"]
    assert rates.affected[0].links == ("a-policy", "b-curve", "c-finance", "d-service")
    assert rates.feedback_links == ("f-feedback",)
    assert rates.shared_exposures == ("rates",)
    assert rates.affected[0].hypothesis
    assert {gap.link for gap in rates.gaps if gap.reason == "missing_model_contract"} == {"e-runway", "i-m01"}
    assert not rates.executable
    assert rates.integration.value == "mock"
    assert reader.impact(ACCESS, query("fx")).affected[0].links == ("g-import", "h-margin")
    assert rates == build(reversed(nodes), reversed(edges), authority).impact(ACCESS, query("inflation"))


@pytest.mark.parametrize("difference", [{"currency": "CAD"}, {"unit": "bps"}, {"basis": "real"}, {"geography": "XB"}])
def test_bad_bridges_block_the_path(difference: dict[str, str]) -> None:
    nodes, _, authority = graph()
    fx = next(n for n in nodes if n.id == "fx")
    different = node("different", "statement", FLOW.model_copy(update=difference))
    edge = link("foreign", "fx", "different", bridge=Bridge(source=RATE, target=FLOW, contract=pin("proof")))
    impact = build((fx, different), (edge,), authority).impact(ACCESS, query("fx"))
    assert {gap.reason for gap in impact.gaps} == {"missing_bridge"}
    assert impact.visited_nodes == 1


def test_targeted_invalidation_preserves_unrelated_paths_and_withholds_denied_metadata() -> None:
    nodes, edges, authority = graph()
    reader = build(nodes, edges, authority)
    earlier = reader.impact(ACCESS, query("inflation"))
    rates = {row.output: row.path_digest for row in earlier.affected}
    margin = reader.impact(ACCESS, query("fx"))
    authority.changed.add("discount-to-interest")
    after = reader.impact(ACCESS, query("inflation"))
    assert [(row.output, row.path_digest) for row in after.affected] == [("yields", rates["yields"])]
    assert reader.impact(ACCESS, query("fx")) == margin
    assert "discount-to-interest" not in after.model_dump_json()
    authority.denied.add("fx-to-invoice")
    assert not reader.impact(ACCESS, query("fx")).affected


def test_expiry_and_budget_refuse_without_reading_extra_evidence() -> None:
    nodes, edges, authority = graph()
    start = next(n for n in nodes if n.id == "inflation")
    expired = start.model_copy(update={"evidence": (pin("expired", valid_until="2026-02-15T00:00:00Z"),)})
    before = authority.reads
    impact = build((expired, *[n for n in nodes if n.id != start.id]), edges, authority).impact(
        ACCESS, query("inflation")
    )
    assert not impact.affected
    assert authority.reads == before
    capped = build(nodes, edges, authority).impact(ACCESS, query("inflation", max_nodes=2, max_links=2, as_of=AS_OF))
    assert capped.visited_nodes <= 2
    assert capped.examined_links <= 2
    assert "query_limit" in {gap.reason for gap in capped.gaps}


def test_cross_edge_feedback_is_reported_even_when_neither_route_is_the_tree_parent() -> None:
    nodes = [node(name, "market_variable", RATE) for name in ("a", "b", "c")]
    edges = [link("a-b", "a", "b"), link("a-c", "a", "c"), link("b-c", "b", "c"), link("c-b", "c", "b")]
    _, _, authority = graph()
    impact = build(nodes, edges, authority).impact(ACCESS, query("a"))
    assert impact.feedback_links == ("c-b",)
    assert not impact.executable


def test_explanation_connects_economy_to_company_and_keeps_alternate_mechanisms() -> None:
    nodes, edges, authority = transmission_world()
    reader = build(nodes, edges, authority)
    routes = reader.explain(ACCESS, explain_query("inflation", "cash-flow"))
    assert [tuple(link.id for link in route.steps) for route in routes.paths] == [
        ("a-policy", "b-curve", "c-finance", "d-service", "service-cash"),
        ("a-policy", "policy-banks", "bank-funding", "d-service", "service-cash"),
    ]
    assert [p.lag_days for p in routes.paths] == [(30, 210), (60, 390)]
    for route in routes.paths:
        assert route.nodes[-1].id == "cash-flow"
        assert route.nodes[-1].dimension == FLOW
        assert route.shared_exposures == ("rates",)
        assert route.hypothesis
        assert pin("service-cash").revision in route.evidence
    assert "The firm could substitute bond funding." in routes.alternatives
    assert not routes.executable
    assert not routes.causal_established
    assert Explanation.model_validate_json(routes.model_dump_json()) == routes
    assert (
        build(reversed(nodes), reversed(edges), authority).explain(ACCESS, explain_query("inflation", "cash-flow"))
        == routes
    )
    trade = reader.explain(ACCESS, explain_query("fx", "cash-flow"))
    assert [step.id for step in trade.paths[0].steps] == ["g-import", "h-margin", "margin-cash"]
    valuation = reader.explain(ACCESS, explain_query("fiscal-spending", "equity-value"))
    assert [step.id for step in valuation.paths[0].steps] == [
        "fiscal-labour",
        "labour-inflation",
        "a-policy",
        "b-curve",
        "yields-discount",
        "discount-valuation",
    ]


def test_feedback_reports_timing_and_conditions_without_reusing_a_node_in_the_path() -> None:
    nodes, edges, authority = transmission_world()
    asked = explain_query("inflation", "cash-flow")
    reader = build(nodes, edges, authority)
    explained = reader.explain(ACCESS, asked)
    assert [loop.links for loop in explained.feedback] == [("b-curve", "f-feedback")]
    loop = explained.feedback[0]
    assert loop.lag_days == (1, 120)
    assert loop.conditions == ("reaction-function-in-scope",)
    assert pin("f-feedback").revision in loop.evidence
    assert loop.status == "documented"
    narrower = asked.model_copy(update={"conditions": TRANSMISSION_CONDITIONS[:-1]})
    conditional = reader.explain(ACCESS, narrower)
    assert conditional.paths == explained.paths
    assert conditional.feedback[0].status == "conditional"
    assert conditional.feedback[0].missing_conditions == ("reaction-function-in-scope",)
    zero = [edge.model_copy(update={"lag_days": (0, 0)}) if edge.id == "f-feedback" else edge for edge in edges]
    assert build(nodes, zero, authority).explain(ACCESS, asked).feedback[0].status == "underspecified"
    assert all(len({n.id for n in p.nodes}) == len(p.nodes) for p in explained.paths)


def test_missing_assumption_and_bridge_are_explicit_and_never_used() -> None:
    nodes, edges, authority = transmission_world()
    reader = build(nodes, edges, authority)
    result = reader.explain(
        ACCESS,
        explain_query(
            "inflation", "cash-flow", conditions=tuple(c for c in TRANSMISSION_CONDITIONS if c != "floating-debt")
        ),
    )
    assert len(result.paths) == 1
    assert "bank-funding" in {step.id for step in result.paths[0].steps}
    missing = next(gap for gap in result.gaps if gap.link == "c-finance")
    assert missing.missing_conditions == ("floating-debt",)
    assert (missing.source, missing.target, missing.reason) == (
        "yields",
        "financing",
        "missing_transmission_conditions",
    )
    no_deflator = reader.explain(ACCESS, explain_query("inflation", "unverified-real-cash"))
    assert not no_deflator.paths
    assert any(gap.link == "missing-deflator" and gap.reason == "missing_bridge" for gap in no_deflator.gaps)
    for endpoint in ("runway", "missing-m01"):
        assert not reader.explain(ACCESS, explain_query("inflation", endpoint)).paths


def test_explanation_refresh_invalidates_only_dependent_routes() -> None:
    nodes, edges, owner = transmission_world()
    reader = build(nodes, edges, owner)
    asked = explain_query("inflation", "cash-flow")
    first = reader.explain(ACCESS, asked)
    independent = reader.explain(ACCESS, explain_query("fx", "cash-flow"))
    owner.changed.add("bank-facility-schedule")
    after = reader.explain(ACCESS, asked)
    assert after.paths == first.paths[:1]
    assert reader.explain(ACCESS, explain_query("fx", "cash-flow")) == independent
    assert "bank-facility-schedule" not in after.model_dump_json()
    assert any(gap.link is None and gap.reason == "evidence_unavailable" for gap in after.gaps)


def test_explanation_withholds_paths_when_evidence_changes_mid_read() -> None:
    nodes, edges, owner = transmission_world()
    seen = 0

    # The resolver's revision changes on the second read of an included bridge.
    def revoke(access: Access, subject: Subject, use: DataUse, purpose: str) -> tuple[str, RightsState]:
        nonlocal seen
        if subject == pin("bank-facility-schedule").subject:
            seen += 1
            if seen == 2:
                owner.denied.add("bank-facility-schedule")
        return owner(access, subject, use, purpose)

    report = FinancialGraph(nodes, edges, revoke).explain(ACCESS, explain_query("inflation", "cash-flow"))
    assert not report.paths
    assert not report.alternatives
    assert [gap.reason for gap in report.gaps] == ["evidence_changed_during_read"]


def test_explanation_budgets_and_opaque_denial() -> None:
    nodes, edges, owner = transmission_world()
    reader = build(nodes, edges, owner)
    asked = explain_query("inflation", "cash-flow", max_links=3, max_nodes=2)
    result = reader.explain(ACCESS, asked)
    assert result.truncated
    assert result.examined_links <= 3
    assert result.visited_nodes <= 2
    one_path = reader.explain(ACCESS, explain_query("inflation", "cash-flow", max_paths=1))
    assert len(one_path.paths) == 1
    assert one_path.truncated
    owner.denied.add("cash-flow")
    hidden = reader.explain(ACCESS, asked)
    unknown = reader.explain(ACCESS, explain_query("inflation", "absent"))
    assert hidden == unknown
    assert not hidden.paths
    assert "cash-flow" not in hidden.model_dump_json()


def test_explanation_checks_tenant_and_expiry_before_exposing_any_route() -> None:
    nodes, edges, owner = transmission_world()

    def foreign(access: Access, subject: Subject, use: DataUse, purpose: str) -> tuple[str, RightsState]:
        revision, state = owner(access, subject, use, purpose)
        return revision, state.model_copy(update={"tenant": "tenant-b"})

    asked = explain_query("inflation", "cash-flow")
    denied = FinancialGraph(nodes, edges, foreign).explain(ACCESS, asked)
    assert [gap.reason for gap in denied.gaps] == ["evidence_unavailable"]
    assert not denied.paths
    now = "2026-04-01T00:00:00Z"
    reads = owner.reads
    assert build(nodes, edges, owner).explain(ACCESS, asked.model_copy(update={"now": now})) == denied
    assert owner.reads == reads


def test_unrelated_terminal_models_do_not_consume_the_target_query_node_or_rights_budget() -> None:
    small_nodes, small_edges, small_owner = transmission_world()
    large_nodes, large_edges, large_owner = transmission_world(400)
    asked = explain_query("inflation", "cash-flow")
    small = build(small_nodes, small_edges, small_owner).explain(ACCESS, asked)
    large = build(large_nodes, large_edges, large_owner).explain(ACCESS, asked)
    assert large.paths == small.paths
    assert len(large.paths) == 2
    assert not large.truncated
    assert large.visited_nodes == small.visited_nodes
    assert large_owner.reads == small_owner.reads
    assert large.examined_links > small.examined_links


def test_graph_rejects_duplicate_and_unknown_relationships() -> None:
    nodes, edges, owner = transmission_world()
    with pytest.raises(Refused, match="financial_node_duplicate"):
        build([*nodes, nodes[0]], edges, owner)
    with pytest.raises(Refused, match="financial_link_duplicate"):
        build(nodes, [*edges, edges[0]], owner)
    with pytest.raises(Refused, match="financial_endpoint_unknown"):
        build(nodes, [*edges, link("absent", "inflation", "unknown")], owner)

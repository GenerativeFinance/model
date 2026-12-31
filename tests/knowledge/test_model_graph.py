"""Public synthetic scenarios for the cross-model graph."""

import pytest
from knowledge.financial_graph_cases import ACCESS, AS_OF, FLOW, RATE, build, graph, link, node, pin, query

from gefi_model.knowledge.model_graph import Bridge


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


@pytest.mark.parametrize("difference", [{"currency": "CAD"}, {"basis": "real"}, {"geography": "XB"}])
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

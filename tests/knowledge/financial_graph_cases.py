"""Public demonstration graph. No node is a product-authorized computation."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from knowledge_support import H

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.model_graph import Bridge, Dimension, EvidencePin, FinancialGraph, Link, ModelPin, Node, Query
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.rights import RightsState, Subject

NOW = "2026-03-01T00:00:00Z"
EXPIRES = "2026-04-01T00:00:00Z"
AS_OF = "2026-02-01T00:00:00Z"
PRODUCT = "cc38353703a7134e98afc50ff41cb3a9e31203db"
CATALOGUE_SIZE = 92
ACCESS = Access("analyst", "tenant-a", frozenset({"compare"}))
RATE = Dimension(geography="XA", unit="ratio", basis="not_applicable", time_basis="rate", period="2026-01")
FLOW = Dimension(geography="XA", unit="USD", currency="USD", basis="nominal", time_basis="flow", period="2026-01")
MONTH = Dimension(geography="XA", unit="month", basis="not_applicable", time_basis="duration", period="2026-01")


def pin(name: str, *, valid_until: str = EXPIRES) -> EvidencePin:
    return EvidencePin(
        subject=Subject(kind="derivative", identity=f"answer:{name}"),
        revision=H(name),
        known_at=AS_OF,
        valid_until=valid_until,
    )


def model(name: str, contract: bool = True) -> ModelPin:
    return ModelPin(
        model=name, version="fixture-v1", profile=H(f"profile-{name}"), product_revision=PRODUCT,
        output_contract=H(f"contract-{name}") if contract else None,
    )  # fmt: skip


def node(name: str, kind: Any, dimensions: Dimension, profile: ModelPin | None = None) -> Node:
    return Node(id=name, kind=kind, dimension=dimensions, model=profile, evidence=(pin(name),))


def link(name: str, origin: str, result: str, **kwargs: Any) -> Link:
    return Link(**({
        "id": name, "source": origin, "target": result, "kind": "observed_input",
        "evidence": (pin(name),), "uncertainty": "exact_relation",
    } | kwargs))  # fmt: skip


class Owner:
    def __init__(self) -> None:
        self.denied: set[str] = set()
        self.changed: set[str] = set()
        self.reads = 0

    def __call__(self, access: Access, subject: Subject, use: DataUse, purpose: str) -> tuple[str, RightsState]:
        self.reads += 1
        name = subject.identity.removeprefix("answer:")
        denied = name in self.denied
        return H(f"changed-{name}" if name in self.changed else name), RightsState(
            tenant=access.tenant, purpose=purpose, use=use, subject=subject, state="denied" if denied else "allowed",
            reasons=("source_revoked",) if denied else (), catalogue_sha256=None, research_head=H("research"),
            data_head=H("data"), evaluated_at=NOW, next_change=EXPIRES, needed_clearances=(),
            integration=Integration.MOCK,
        )  # fmt: skip


def query(start: str, **options: Any) -> Query:
    return Query(**({"start": start, "as_of": AS_OF, "now": NOW, "purpose": "compare"} | options))


def graph(catalogue_size: int = 0) -> tuple[list[Node], list[Link], Owner]:
    nodes = [
        node("inflation", "external_series", RATE),
        node("policy", "sector", RATE),
        node("yields", "model_output", RATE, model("GF-M04")),
        node("financing", "market_variable", FLOW),
        node("debt-service", "model_output", FLOW, model("DEMO-DEBT")),
        node("runway", "model_output", MONTH, model("GF-M38", False)),
        node("fx", "market_variable", RATE),
        node("import-cost", "statement", FLOW),
        node("margin", "model_output", FLOW, model("DEMO-MARGIN")),
        node("missing-m01", "model_output", RATE, model("GF-M01", False)),
        node("base-policy", "assumption", RATE),
    ]
    edges = [
        link(
            "a-policy",
            "inflation",
            "policy",
            kind="empirical_association",
            uncertainty="conditional",
            alternatives=("Supply shocks can change prices without the same policy response.",),
            lag_days=(30, 180),
        ),
        link(
            "b-curve",
            "policy",
            "yields",
            kind="deterministic_output",
            model_contract=pin("contract-GF-M04"),
            shared_exposure="rates",
        ),
        link(
            "c-finance",
            "yields",
            "financing",
            kind="proxy",
            uncertainty="conditional",
            alternatives=("Spreads and maturity can change independently of the policy rate.",),
            bridge=Bridge(source=RATE, target=FLOW, contract=pin("discount-to-interest")),
            shared_exposure="rates",
        ),
        link(
            "d-service",
            "financing",
            "debt-service",
            kind="deterministic_output",
            model_contract=pin("contract-DEMO-DEBT"),
        ),
        link(
            "e-runway",
            "debt-service",
            "runway",
            kind="deterministic_output",
            bridge=Bridge(source=FLOW, target=MONTH, contract=pin("cash-schedule")),
        ),
        link(
            "f-feedback",
            "yields",
            "policy",
            kind="empirical_association",
            uncertainty="unknown",
            alternatives=("Policy can react to other financial conditions.",),
            lag_days=(1, 120),
        ),
        link("g-import", "fx", "import-cost", bridge=Bridge(source=RATE, target=FLOW, contract=pin("fx-to-invoice"))),
        link(
            "h-margin", "import-cost", "margin", kind="deterministic_output", model_contract=pin("contract-DEMO-MARGIN")
        ),
        link("i-m01", "inflation", "missing-m01", kind="deterministic_output"),
        link(
            "j-assumption",
            "base-policy",
            "policy",
            kind="scenario_assumption",
            uncertainty="conditional",
            alternatives=("A different policy path changes the scenario.",),
        ),
    ]
    if catalogue_size:
        for index in range(catalogue_size - 5):
            name = f"synthetic-output-{index:03}"
            pin_name = f"DEMO-{index:03}"
            nodes.append(node(name, "model_output", RATE, model(pin_name)))
            edges.append(
                link(
                    f"catalogue-{index:03}",
                    "policy",
                    name,
                    kind="deterministic_output",
                    model_contract=pin(f"contract-{pin_name}"),
                )
            )
    return nodes, edges, Owner()  # fmt: skip


def build(nodes: Iterable[Node], links: Iterable[Link], owner: Owner) -> FinancialGraph:
    return FinancialGraph(nodes, links, owner)

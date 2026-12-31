"""An evidence-scoped economic graph. Traversal describes paths and never verifies causation."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from typing import Annotated, Literal, Self, TypedDict

from pydantic import ConfigDict, Field, TypeAdapter, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Digest, Identifier, Integration, Model, Timestamp, inconsistent, require_unique
from gefi_model.knowledge.catalogue import SpecialistProfile
from gefi_model.knowledge.economic_accounts import Basis, Sector, TimeBasis
from gefi_model.knowledge.policy import require

Metric = Literal[
    "production",
    "consumption",
    "income",
    "employment",
    "inflation",
    "saving",
    "credit_creation",
    "debt",
    "debt_service",
    "investment",
    "taxation",
    "imports",
    "exports",
    "policy_rate",
    "funding_cost",
    "lending_conditions",
    "demand",
    "price_index",
    "balance_sheet",
]
Kind = Literal["definition", "accounting_identity", "empirical_estimate", "correlation", "mechanism", "hypothesis"]
Sign = Literal["positive", "negative", "zero", "ambiguous"]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Lag = Annotated[int, Field(ge=0, le=3650)]
_SUPPORT = {
    "empirical_estimate": {"observational", "design", "synthetic"},
    "correlation": {"descriptive", "observational", "synthetic"},
    "mechanism": {"observational", "design", "synthetic"},
    "hypothesis": {"design", "synthetic"},
}
_CLOCK = TypeAdapter(Timestamp, config=ConfigDict(regex_engine="python-re"))
_FLOW = frozenset(
    {
        "production",
        "consumption",
        "income",
        "saving",
        "credit_creation",
        "debt_service",
        "investment",
        "taxation",
        "imports",
        "exports",
        "demand",
    }
)


class Indicator(Model):
    id: Identifier
    metric: Metric
    sector: Sector
    geography: Identifier
    unit: Identifier
    time_basis: TimeBasis
    basis: Basis

    @model_validator(mode="after")
    def _dimension(self) -> Self:
        if self.metric in _FLOW and self.time_basis != "flow":
            raise inconsistent("this metric is a period flow")
        if self.metric in {"debt", "balance_sheet", "employment"} and self.time_basis != "stock":
            raise inconsistent("this metric is a position at a date")
        if self.metric == "inflation" and self.time_basis not in {"qoq", "yoy", "qoq_annualized"}:
            raise inconsistent("inflation is growth over a stated period")
        if self.metric == "price_index" and self.time_basis != "index":
            raise inconsistent("the price index is a level index")
        if self.metric in {"policy_rate", "funding_cost", "lending_conditions"} and self.time_basis != "level":
            raise inconsistent("a policy or financing measure needs a declared level basis")
        if self.time_basis in {"qoq", "yoy", "qoq_annualized"} and self.unit != "ratio":
            raise inconsistent("growth indicators declare a dimensionless ratio")
        return self


class Evidence(Model):
    id: Identifier
    source: Identifier
    revision: Identifier
    digest: Digest
    geography: Identifier
    known_at: Timestamp
    valid_until: Timestamp
    locator: Text
    kind: Literal["definition", "accounting_method", "descriptive", "observational", "design", "synthetic"]

    @model_validator(mode="after")
    def _window(self) -> Self:
        if self.valid_until <= self.known_at:
            raise inconsistent("evidence expires after it is known")
        return self

    def identity(self) -> str:
        return digest(self.to_wire())


class Relationship(Model):
    id: Identifier
    source: Identifier
    target: Identifier
    kind: Kind
    geography: Identifier
    source_unit: Identifier
    target_unit: Identifier
    source_time: TimeBasis
    target_time: TimeBasis
    revision: Identifier
    valid_from: Timestamp
    valid_until: Timestamp
    evidence: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()
    conditions: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()
    signs: Annotated[tuple[Sign, ...], Field(min_length=1, max_length=4)]
    lag_days: tuple[Lag, Lag]
    alternatives: Annotated[tuple[Text, ...], Field(max_length=16)] = ()
    counterexamples: Annotated[tuple[Text, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _meaning(self) -> Self:
        require_unique(self.evidence, "relationship source")
        require_unique(self.conditions, "condition")
        require_unique(self.signs, "possible sign")
        if self.source == self.target or self.valid_until <= self.valid_from or self.lag_days[1] < self.lag_days[0]:
            raise inconsistent("relationship needs distinct endpoints, ordered lags and a validity window")
        if self.kind in {"definition", "accounting_identity"} and self.lag_days != (0, 0):
            raise inconsistent("definitions and accounting identities cannot stipulate a transmission lag")
        if self.kind in {"mechanism", "hypothesis", "empirical_estimate", "correlation"} and (
            not self.conditions or not self.alternatives or not self.counterexamples
        ):
            raise inconsistent("non-accounting claims need conditions, alternatives and counterexamples")
        return self


class ProfileLink(Model):
    indicator: Identifier
    model: Literal["GF-M01", "GF-M04", "GF-M49", "GF-M55"]
    version: Identifier
    profile_sha256: Digest
    purpose: Text


class EconomicGraph(Model):
    format: Literal["gefi.economic-graph.v1"] = "gefi.economic-graph.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    revision: Identifier
    geography: Identifier
    indicators: Annotated[tuple[Indicator, ...], Field(min_length=1, max_length=512)]
    relationships: Annotated[tuple[Relationship, ...], Field(max_length=2048)]
    sources: Annotated[tuple[Evidence, ...], Field(max_length=1024)]
    profiles: Annotated[tuple[ProfileLink, ...], Field(max_length=128)] = ()

    @model_validator(mode="after")
    def _join(self) -> Self:
        require_unique([i.id for i in self.indicators], "indicator")
        require_unique([r.id for r in self.relationships], "relationship")
        require_unique([s.id for s in self.sources], "source")
        require_unique([f"{p.indicator}/{p.model}/{p.version}" for p in self.profiles], "profile link")
        indicators = {i.id: i for i in self.indicators}
        source_ids = {s.id for s in self.sources}
        if any(i.geography != self.geography for i in self.indicators):
            raise inconsistent("one graph covers one explicit geography")
        if any(p.indicator not in indicators for p in self.profiles):
            raise inconsistent("profile links require declared indicators")
        for edge in self.relationships:
            source, target = indicators.get(edge.source), indicators.get(edge.target)
            if source is None or target is None or edge.geography != self.geography:
                raise inconsistent("relationship endpoints must be in the declared geography")
            if (source.unit, source.time_basis, target.unit, target.time_basis) != (
                edge.source_unit,
                edge.source_time,
                edge.target_unit,
                edge.target_time,
            ):
                raise inconsistent("relationship dimensions must match endpoint declarations")
            if set(edge.evidence) - source_ids:
                raise inconsistent("relationship names an unknown source")
            if edge.kind == "accounting_identity" and (source.time_basis, source.unit, source.basis) != (
                target.time_basis,
                target.unit,
                target.basis,
            ):
                raise inconsistent("accounting identities require compatible quantities")
        return self


def validate_profiles(
    graph: EconomicGraph, profiles: Mapping[tuple[str, str], SpecialistProfile], reviewed: Mapping[tuple[str, str], str]
) -> dict[str, str]:
    """Bind exact reviewed profiles. This checks identity, not operational eligibility."""
    result = {}
    for link in graph.profiles:
        key = (link.model, link.version)
        name = f"{link.indicator}/{link.model}/{link.version}"
        current = profiles.get(key)
        result[name] = (
            "bound"
            if current is not None
            and (current.model_id, current.version) == key
            and current.lifecycle == "specified"
            and current.integration is Integration.MOCK
            and current.digest() == reviewed.get(key) == link.profile_sha256
            else "unverified"
        )
    return result


class TraceLink(TypedDict):
    relationship: str
    kind: Kind
    revision: str
    status: Literal["documented", "unknown"]
    valid: bool
    sources: list[dict[str, object]]
    missing_conditions: tuple[str, ...]
    possible_signs: tuple[Sign, ...]
    lag_days: tuple[Lag, Lag] | None
    alternatives: tuple[str, ...]
    counterexamples: tuple[str, ...]


class TracePath(TypedDict):
    indicators: tuple[str, ...]
    links: list[TraceLink]
    status: Literal["documented", "unknown"]
    causal_established: Literal[False]


class TraceReport(TypedDict):
    integration: Literal["mock"]
    qualifies: Literal["nothing"]
    graph_revision: str
    graph_sha256: str
    as_of: Timestamp
    paths: list[TracePath]
    edges_examined: int
    truncated: bool
    causal_established: Literal[False]


class Transmission:
    """Bounded traversal over policy links, with separately supplied reviewed source identities."""

    def __init__(self, graph: EconomicGraph) -> None:
        self._graph = graph
        self._graph_sha256 = digest(graph.to_wire())
        self._ids = {i.id for i in graph.indicators}
        self._sources = {source.id: source for source in graph.sources}
        edges: dict[str, list[Relationship]] = defaultdict(list)
        for edge in sorted(graph.relationships, key=lambda link: link.id):
            if edge.kind not in {"definition", "accounting_identity"}:
                edges[edge.source].append(edge)
        self._edges = edges

    def trace(
        self,
        start: str,
        end: str,
        *,
        at: Timestamp,
        reviewed: Mapping[str, str],
        conditions: frozenset[str],
        hops: int = 6,
        max_paths: int = 8,
        max_edges: int = 512,
    ) -> TraceReport:
        require(start in self._ids and end in self._ids and start != end, "economic_indicator_unknown")
        require(1 <= hops <= 8 and 1 <= max_paths <= 32 and 1 <= max_edges <= 2048, "economic_trace_budget")
        # Validate even programmatic callers before comparing timestamp strings lexicographically.
        at = _CLOCK.validate_python(at)
        queue: deque[tuple[str, tuple[str, ...], tuple[Relationship, ...]]] = deque([(start, (start,), ())])
        paths: list[TracePath] = []
        examined = 0
        steps: dict[str, TraceLink] = {}
        limited = False
        while queue and len(paths) < max_paths:
            node, seen, walked = queue.popleft()
            if node == end:
                reports = [steps[edge.id] for edge in walked]
                paths.append(
                    {
                        "indicators": seen,
                        "links": reports,
                        "status": "documented"
                        if all(link["status"] == "documented" for link in reports)
                        else "unknown",
                        "causal_established": False,
                    }
                )
                continue
            if len(walked) == hops:
                limited |= bool(self._edges.get(node))
                continue
            for edge in self._edges.get(node, ()):
                if examined >= max_edges:
                    limited = True
                    break
                examined += 1
                if edge.target in seen:
                    continue
                if edge.id not in steps:
                    sources = [
                        source.to_wire()
                        for source in (self._sources[ref] for ref in edge.evidence)
                        if source.geography == edge.geography
                        and source.known_at <= at < source.valid_until
                        and source.kind in _SUPPORT.get(edge.kind, set())
                        and reviewed.get(source.id) == source.identity()
                    ]
                    missing = tuple(c for c in edge.conditions if c not in conditions)
                    current = edge.valid_from <= at < edge.valid_until
                    state: Literal["documented", "unknown"] = (
                        "documented" if current and not missing and sources else "unknown"
                    )
                    steps[edge.id] = {
                        "relationship": edge.id,
                        "kind": edge.kind,
                        "revision": edge.revision,
                        "status": state,
                        "valid": current,
                        "sources": sources,
                        "missing_conditions": missing,
                        "possible_signs": edge.signs,
                        "lag_days": edge.lag_days,
                        "alternatives": edge.alternatives,
                        "counterexamples": edge.counterexamples,
                    }
                queue.append((edge.target, (*seen, edge.target), (*walked, edge)))
        return {
            "integration": "mock",
            "qualifies": "nothing",
            "graph_revision": self._graph.revision,
            "graph_sha256": self._graph_sha256,
            "as_of": at,
            "paths": paths,
            "edges_examined": examined,
            "truncated": limited or bool(queue),
            "causal_established": False,
        }

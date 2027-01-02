"""An evidence-scoped economic graph. Traversal describes paths and never verifies causation."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Any, Literal, Self, TypedDict

from pydantic import ConfigDict, Field, SerializerFunctionWrapHandler, TypeAdapter, model_serializer, model_validator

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
    "exchange_rate",
    "energy_price",
    "import_cost",
    "cash_margin",
    "credit_supply",
]
Kind = Literal["definition", "accounting_identity", "empirical_estimate", "correlation", "mechanism", "hypothesis"]
Sign = Literal["positive", "negative", "zero", "ambiguous"]
LinkState = Literal["documented", "contested", "unknown"]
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
        "import_cost",
        "cash_margin",
        "credit_supply",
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
        if self.metric in {"policy_rate", "funding_cost", "lending_conditions", "exchange_rate", "energy_price"} and (
            self.time_basis != "level"
        ):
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
    counterevidence: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()
    conditions: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()
    signs: Annotated[tuple[Sign, ...], Field(min_length=1, max_length=4)]
    lag_days: tuple[Lag, Lag]
    alternatives: Annotated[tuple[Text, ...], Field(max_length=16)] = ()
    counterexamples: Annotated[tuple[Text, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _meaning(self) -> Self:
        require_unique((*self.evidence, *self.counterevidence), "relationship source")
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

    @model_serializer(mode="wrap")
    def _wire(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        wire: dict[str, Any] = handler(self)
        if not self.counterevidence:
            wire.pop("counterevidence", None)
        return wire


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
        passages = {s.id: (s.source, s.revision, s.digest, s.locator) for s in self.sources}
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
            refs = (*edge.evidence, *edge.counterevidence)
            if set(refs) - passages.keys():
                raise inconsistent("relationship names an unknown source")
            if len({passages[ref] for ref in refs}) != len(refs):
                raise inconsistent("duplicate relationship passage")
            if edge.kind == "accounting_identity" and (source.time_basis, source.unit, source.basis) != (
                target.time_basis,
                target.unit,
                target.basis,
            ):
                raise inconsistent("accounting identities require compatible quantities")
        # Positive minimum lags can describe feedback across time. Reject cycles that can
        # complete immediately, leaving descriptive associations outside this timing rule.
        instantaneous: TopologicalSorter[str] = TopologicalSorter()
        for edge in self.relationships:
            if edge.kind in {"mechanism", "hypothesis"} and edge.lag_days[0] == 0:
                instantaneous.add(edge.target, edge.source)
        try:
            tuple(instantaneous.static_order())
        except CycleError as error:
            raise inconsistent("a feedback mechanism requires a positive minimum lag") from error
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
    status: LinkState
    valid: bool
    sources: list[dict[str, object]]
    opposing_sources: list[dict[str, object]]
    missing_conditions: tuple[str, ...]
    possible_signs: tuple[Sign, ...]
    lag_days: tuple[Lag, Lag] | None
    alternatives: tuple[str, ...]
    counterexamples: tuple[str, ...]


class TracePath(TypedDict):
    indicators: tuple[str, ...]
    links: list[TraceLink]
    status: LinkState
    causal_established: Literal[False]
    lag_days: tuple[int, int]
    path_sha256: Digest


class TraceReport(TypedDict):
    integration: Literal["mock"]
    qualifies: Literal["nothing"]
    graph_revision: str
    graph_sha256: str
    as_of: Timestamp
    paths: list[TracePath]
    edges_examined: int
    reachability_edges: int
    horizon_days: int | None
    truncated: bool
    causal_established: Literal[False]


class EvidenceHint(TypedDict):
    source_id: str
    revision: str
    sha256: str
    locator: str
    known_at: str
    relationship: str
    stance: Literal["supports", "opposes"]


def trace_evidence_hints(report: TraceReport) -> list[EvidenceHint]:
    """Project reviewed passages as retrieval hints. A consumer must independently admit each pin."""
    hints: dict[tuple[str, ...], EvidenceHint] = {}
    for path in report["paths"]:
        for link in path["links"]:
            if not link["valid"] or link["missing_conditions"]:
                continue
            stances: tuple[Literal["supports", "opposes"], ...] = ("supports", "opposes")
            for stance, rows in zip(stances, (link["sources"], link["opposing_sources"]), strict=True):
                for row in rows:
                    source, revision, sha, locator, known = (
                        str(row[key]) for key in ("source", "revision", "digest", "locator", "known_at")
                    )
                    relation = link["relationship"]
                    key = relation, stance, source, revision, sha, locator
                    hints[key] = {
                        "source_id": source,
                        "revision": revision,
                        "sha256": sha,
                        "locator": locator,
                        "known_at": known,
                        "relationship": relation,
                        "stance": stance,
                    }
    return [hints[key] for key in sorted(hints)]


class Transmission:
    """Bounded traversal over policy links, with separately supplied reviewed source identities."""

    def __init__(self, graph: EconomicGraph) -> None:
        self._graph = graph
        self._graph_sha256 = digest(graph.to_wire())
        self._indicator_ids = {i.id: digest(i.to_wire()) for i in graph.indicators}
        self._edge_ids = {edge.id: digest(edge.to_wire()) for edge in graph.relationships}
        self._sources = {source.id: source for source in graph.sources}
        self._source_ids = {source.id: source.identity() for source in graph.sources}
        edges: dict[str, list[Relationship]] = defaultdict(list)
        incoming: dict[str, list[str]] = defaultdict(list)
        for edge in sorted(graph.relationships, key=lambda link: link.id):
            if edge.kind not in {"definition", "accounting_identity"}:
                edges[edge.source].append(edge)
                incoming[edge.target].append(edge.source)
        self._edges = edges
        self._incoming = incoming

    def _distances(self, end: str) -> tuple[dict[str, int], int]:
        """Get optimistic shortest hop counts. Every indexed relationship is read at most once."""
        distance = {end: 0}
        queue = deque([end])
        checked = 0
        while queue:
            node = queue.popleft()
            for parent in self._incoming.get(node, ()):
                checked += 1
                if parent not in distance:
                    distance[parent] = distance[node] + 1
                    queue.append(parent)
        return distance, checked

    def _link(
        self, edge: Relationship, at: Timestamp, reviewed: Mapping[str, str], conditions: frozenset[str]
    ) -> TraceLink:
        current = edge.valid_from <= at < edge.valid_until
        missing = tuple(c for c in edge.conditions if c not in conditions)
        approved_kinds = _SUPPORT.get(edge.kind, set())

        def selected(refs: tuple[str, ...], kinds: set[str]) -> list[dict[str, object]]:
            return [
                source.to_wire()
                for source in (self._sources[ref] for ref in refs)
                if current
                and source.geography == edge.geography
                and source.known_at <= at < source.valid_until
                and source.kind in kinds
                and reviewed.get(source.id) == self._source_ids[source.id]
            ]

        sources = selected(edge.evidence, approved_kinds)
        opposing_kinds = approved_kinds | {"observational"} if edge.kind == "hypothesis" else approved_kinds
        opposing = selected(edge.counterevidence, opposing_kinds)
        state: LinkState = (
            "unknown" if not current or missing or not sources else "contested" if opposing else "documented"
        )
        return {
            "relationship": edge.id,
            "kind": edge.kind,
            "revision": edge.revision,
            "status": state,
            "valid": current,
            "sources": sources,
            "opposing_sources": opposing,
            "missing_conditions": missing,
            "possible_signs": edge.signs,
            "lag_days": edge.lag_days,
            "alternatives": edge.alternatives,
            "counterexamples": edge.counterexamples,
        }

    def _path(self, seen: tuple[str, ...], walked: tuple[Relationship, ...], reports: list[TraceLink]) -> TracePath:
        states = {link["status"] for link in reports}
        identity = [
            [self._indicator_ids[node] for node in seen],
            [
                [
                    self._edge_ids[link["relationship"]],
                    link["valid"],
                    list(link["missing_conditions"]),
                    [self._source_ids[str(source["id"])] for source in link["sources"]],
                    [self._source_ids[str(source["id"])] for source in link["opposing_sources"]],
                ]
                for link in reports
            ],
        ]
        return {
            "indicators": seen,
            "links": reports,
            "status": "unknown" if "unknown" in states else "contested" if "contested" in states else "documented",
            "lag_days": (sum(edge.lag_days[0] for edge in walked), sum(edge.lag_days[1] for edge in walked)),
            "path_sha256": digest(identity),
            "causal_established": False,
        }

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
        horizon_days: int | None = None,
    ) -> TraceReport:
        require(
            start in self._indicator_ids and end in self._indicator_ids and start != end, "economic_indicator_unknown"
        )
        require(1 <= hops <= 8 and 1 <= max_paths <= 32 and 1 <= max_edges <= 2048, "economic_trace_budget")
        require(
            horizon_days is None or (type(horizon_days) is int and 0 <= horizon_days <= 8 * 3650),
            "economic_trace_horizon",
        )
        # Validate even programmatic callers before comparing timestamp strings lexicographically.
        at = _CLOCK.validate_python(at)
        distance, reachable_scans = self._distances(end)
        queue: deque[tuple[str, tuple[str, ...], tuple[Relationship, ...], int]] = deque()
        if distance.get(start, hops + 1) <= hops:
            queue.append((start, (start,), (), 0))
        paths: list[TracePath] = []
        examined = 0
        steps: dict[str, TraceLink] = {}
        limited = start in distance and distance[start] > hops
        # Cache the structurally viable outgoing edges per node for this target.
        viable: dict[str, list[Relationship]] = {}
        while queue and len(paths) < max_paths:
            node, seen, walked, minimum_lag = queue.popleft()
            if node == end:
                paths.append(self._path(seen, walked, [steps[edge.id] for edge in walked]))
                continue
            if node not in viable:
                viable[node] = [edge for edge in self._edges.get(node, ()) if edge.target in distance]
            for edge in viable[node]:
                if examined >= max_edges:
                    limited = True
                    break
                examined += 1
                if edge.target in seen:
                    continue
                if len(walked) + 1 + distance[edge.target] > hops:
                    limited = True
                    continue
                lag = minimum_lag + edge.lag_days[0]
                if horizon_days is not None and lag > horizon_days:
                    continue
                if edge.id not in steps:
                    steps[edge.id] = self._link(edge, at, reviewed, conditions)
                queue.append((edge.target, (*seen, edge.target), (*walked, edge), lag))
        return {
            "integration": "mock",
            "qualifies": "nothing",
            "graph_revision": self._graph.revision,
            "graph_sha256": self._graph_sha256,
            "as_of": at,
            "paths": paths,
            "edges_examined": examined,
            "reachability_edges": reachable_scans,
            "horizon_days": horizon_days,
            "truncated": limited or bool(queue),
            "causal_established": False,
        }

"""Cross-model financial dependency explanations over current, versioned evidence."""

from __future__ import annotations

import sqlite3
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Code,
    Digest,
    GitSha,
    Identifier,
    Integration,
    Model,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.policy import require
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.rights import RightsState, Subject

NodeKind = Literal[
    "external_series", "market_variable", "statement", "sector", "assumption", "model_version", "model_output"
]
LinkKind = Literal[
    "observed_input",
    "deterministic_output",
    "accounting_identity",
    "proxy",
    "scenario_assumption",
    "empirical_association",
]
Lag = Annotated[int, Field(ge=0, le=3650)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$(?!\n)")]


class Dimension(Model):
    geography: Identifier
    unit: Identifier
    currency: Currency | None = None
    basis: Literal["nominal", "real", "not_applicable"]
    time_basis: Literal["stock", "flow", "rate", "index", "duration", "context"]
    period: Identifier


class ModelPin(Model):
    model: Identifier
    version: Identifier
    profile: Digest
    product_revision: GitSha
    output_contract: Digest | None = None


class EvidencePin(Model):
    subject: Subject
    revision: Digest
    known_at: Timestamp
    valid_until: Timestamp

    @model_validator(mode="after")
    def _time(self) -> Self:
        if self.valid_until <= self.known_at:
            raise inconsistent("an evidence pin expires after availability")
        return self


ReadEvidence = Callable[[Access, Subject, DataUse, str], tuple[Digest, RightsState]]
"""Host resolution of an exact evidence revision and its current rights. This callback is never graph input."""


class Node(Model):
    id: Identifier
    kind: NodeKind
    dimension: Dimension
    model: ModelPin | None = None
    evidence: Annotated[tuple[EvidencePin, ...], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def _model(self) -> Self:
        if (self.kind in ("model_version", "model_output")) != (self.model is not None):
            raise inconsistent("model nodes require an exact model pin")
        require_unique((digest(pin.to_wire()) for pin in self.evidence), "node evidence")
        return self


class Bridge(Model):
    source: Dimension
    target: Dimension
    contract: EvidencePin
    """A host-reviewed contract binding the two dimensions. The graph never invokes it."""


class Link(Model):
    id: Identifier
    source: Identifier
    target: Identifier
    kind: LinkKind
    evidence: Annotated[tuple[EvidencePin, ...], Field(min_length=1, max_length=8)]
    bridge: Bridge | None = None
    model_contract: EvidencePin | None = None
    shared_exposure: Identifier | None = None
    lag_days: tuple[Lag, Lag] = (0, 0)
    uncertainty: Literal["exact_relation", "conditional", "unknown"]
    alternatives: Annotated[tuple[ShortText, ...], Field(max_length=8)] = ()

    @model_validator(mode="after")
    def _link(self) -> Self:
        require_unique((digest(pin.to_wire()) for pin in self.evidence), "relationship evidence")
        if self.lag_days[1] < self.lag_days[0]:
            raise inconsistent("lag bounds must be ordered")
        if self.kind in ("proxy", "empirical_association", "scenario_assumption") and (
            self.uncertainty == "exact_relation" or not self.alternatives
        ):
            raise inconsistent("an uncertain mechanism requires a competing explanation")
        return self


class Query(Model):
    start: Identifier
    purpose: Identifier
    as_of: Timestamp
    now: Timestamp
    use: Literal["research", "computation"] = "research"
    max_depth: Annotated[int, Field(ge=1, le=16)] = 8
    max_nodes: Annotated[int, Field(ge=1, le=512)] = 128
    max_links: Annotated[int, Field(ge=1, le=2048)] = 512

    @model_validator(mode="after")
    def _window(self) -> Self:
        if self.as_of > self.now:
            raise inconsistent("the observation cutoff cannot be in the future")
        return self


class Path(Model):
    output: Identifier
    model: ModelPin
    links: tuple[Identifier, ...]
    evidence: tuple[Digest, ...]
    path_digest: Digest
    hypothesis: bool


class Gap(Model):
    link: Identifier | None
    reason: Code


class Impact(Model):
    contract: Literal["gefi.model.financial-impact.draft"] = "gefi.model.financial-impact.draft"
    affected: tuple[Path, ...]
    gaps: tuple[Gap, ...]
    feedback_links: tuple[Identifier, ...]
    shared_exposures: tuple[Identifier, ...]
    alternatives: tuple[ShortText, ...]
    depth: int
    visited_nodes: int
    examined_links: int
    executable: Literal[False] = False
    integration: Integration


def _pins(node: Node, link: Link | None = None) -> tuple[EvidencePin, ...]:
    if link is None:
        return node.evidence
    extra: tuple[EvidencePin, ...] = (link.bridge.contract,) if link.bridge else ()
    if link.model_contract:
        extra += (link.model_contract,)
    return (*node.evidence, *link.evidence, *extra)


def _problem(source: Node, target: Node, link: Link) -> str | None:
    bridge = link.bridge
    if (source.dimension != target.dimension or bridge is not None) and (
        bridge is None or (bridge.source, bridge.target) != (source.dimension, target.dimension)
    ):
        return "missing_bridge"
    if link.kind == "deterministic_output":
        pin = target.model
        if pin is None or pin.output_contract is None or link.model_contract is None:
            return "missing_model_contract"
        if pin.output_contract != link.model_contract.revision:
            return "incompatible_model_contract"
    return None


def _feedback(edges: Mapping[str, list[Link]]) -> tuple[str, ...]:
    """One or more back edges per reachable cycle, including cycles reached through alternate paths."""
    active: set[str] = set()
    seen: set[str] = set()
    feedback: set[str] = set()

    def walk(node: str) -> None:
        seen.add(node)
        active.add(node)
        for link in edges.get(node, ()):
            if link.target in active:
                feedback.add(link.id)
            elif link.target not in seen:
                walk(link.target)
        active.remove(node)

    for node in sorted(edges):
        if node not in seen:
            walk(node)
    return tuple(sorted(feedback))


class FinancialGraph:
    def __init__(
        self,
        nodes: Iterable[Node],
        links: Iterable[Link],
        read: ReadEvidence,
        *,
        integration: Integration = Integration.MOCK,
    ) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: dict[str, list[Link]] = defaultdict(list)
        self._read = read
        self._integration = integration
        for node in nodes:
            require(node.id not in self.nodes, "financial_node_duplicate")
            self.nodes[node.id] = node
        known: set[str] = set()
        for link in sorted(links, key=lambda row: row.id):
            require(link.id not in known, "financial_link_duplicate")
            require(link.source in self.nodes and link.target in self.nodes, "financial_endpoint_unknown")
            known.add(link.id)
            self.edges[link.source].append(link)

    def impact(self, access: Access, query: Query) -> Impact:
        """Return reachable, evidenced dependencies. A digest belongs to one path and excludes unrelated graph state."""
        checks: dict[EvidencePin, Integration | None] = {}

        def allowed(pins: tuple[EvidencePin, ...]) -> bool:
            for pin in pins:
                if pin not in checks:
                    checks[pin] = self._current(access, query, pin)
                if checks[pin] is None:
                    return False
            return True

        start = self.nodes.get(query.start)
        gaps: dict[tuple[str | None, str], Gap] = {}
        reached: dict[str, tuple[Link, ...]] = {}
        used: dict[str, list[Link]] = defaultdict(list)
        pending: deque[str] = deque()
        examined = 0

        def gap(reason: str, link_id: str | None = None) -> None:
            gaps.setdefault((link_id, reason), Gap(link=link_id, reason=reason))

        if start is None or query.purpose not in access.purposes or not allowed(start.evidence):
            gap("evidence_unavailable")
        else:
            reached[start.id] = ()
            pending.append(start.id)
        while pending:
            name = pending.popleft()
            path = reached[name]
            for link in self.edges.get(name, ()):
                if examined >= query.max_links:
                    gap("query_limit")
                    pending.clear()
                    break
                examined += 1
                target = self.nodes[link.target]
                if not allowed(_pins(target, link)):
                    gap("evidence_unavailable")
                elif refused := _problem(self.nodes[name], target, link):
                    gap(refused, link.id)
                elif link.target in reached:
                    used[name].append(link)
                elif len(path) >= query.max_depth or len(reached) >= query.max_nodes:
                    gap("query_limit")
                else:
                    used[name].append(link)
                    reached[target.id] = (*path, link)
                    pending.append(target.id)

        paths = []
        for name, links in reached.items():
            output = self.nodes[name]
            if links and output.kind == "model_output" and output.model is not None:
                if output.model.output_contract is None:
                    gap("missing_model_contract")
                    continue
                require(start is not None, "financial_start_unknown")
                assert start is not None  # noqa: S101 - implied by a nonempty reached map.
                paths.append(self._path(start, output, output.model, links))
        exposures: dict[str, int] = defaultdict(int)
        alternatives: set[str] = set()
        for rows in used.values():
            for link in rows:
                if link.shared_exposure:
                    exposures[link.shared_exposure] += 1
                alternatives.update(link.alternatives)
        return Impact(
            affected=tuple(sorted(paths, key=lambda row: row.output)),
            gaps=tuple(sorted(gaps.values(), key=lambda row: (row.link or "", row.reason))),
            feedback_links=_feedback(used),
            shared_exposures=tuple(sorted(name for name, count in exposures.items() if count > 1)),
            alternatives=tuple(sorted(alternatives)),
            depth=max(map(len, reached.values()), default=0),
            visited_nodes=len(reached),
            examined_links=examined,
            integration=self._integration
            if paths and all(value is Integration.INTEGRATED for value in checks.values())
            else Integration.MOCK,
        )

    def _current(self, access: Access, query: Query, pin: EvidencePin) -> Integration | None:
        if pin.known_at > query.as_of or pin.valid_until <= query.now:
            return None
        try:
            revision, state = self._read(access, pin.subject, query.use, query.purpose)
        except (sqlite3.Error, OSError, GefiModelError):
            return None
        if (
            revision == pin.revision
            and state.subject == pin.subject
            and state.state == "allowed"
            and state.tenant == access.tenant
            and state.purpose == query.purpose
            and state.use == query.use
            and query.now <= state.evaluated_at < pin.valid_until
            and set(state.needed_clearances) <= access.clearances
        ):
            return state.integration
        return None

    def _path(self, start: Node, output: Node, model: ModelPin, links: tuple[Link, ...]) -> Path:
        nodes = [start, *(self.nodes[link.target] for link in links)]
        pins = set(start.evidence).union(*(_pins(self.nodes[link.target], link) for link in links))
        return Path(
            output=output.id,
            model=model,
            links=tuple(link.id for link in links),
            evidence=tuple(sorted({pin.revision for pin in pins})),
            path_digest=digest({"nodes": [n.to_wire() for n in nodes], "links": [edge.to_wire() for edge in links]}),
            hypothesis=any(link.uncertainty != "exact_relation" for link in links),
        )

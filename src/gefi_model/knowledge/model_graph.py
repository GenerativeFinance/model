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
    "external_series",
    "market_variable",
    "statement",
    "sector",
    "institution",
    "assumption",
    "model_version",
    "model_output",
]
LinkKind = Literal[
    "observed_input",
    "deterministic_output",
    "accounting_identity",
    "proxy",
    "scenario_assumption",
    "empirical_association",
    "economic_mechanism",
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
    conditions: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _link(self) -> Self:
        require_unique((digest(pin.to_wire()) for pin in self.evidence), "relationship evidence")
        require_unique(self.conditions, "transmission condition")
        if self.lag_days[1] < self.lag_days[0]:
            raise inconsistent("lag bounds must be ordered")
        if self.kind in ("proxy", "empirical_association", "scenario_assumption", "economic_mechanism") and (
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


class ExplanationQuery(Query):
    target: Identifier
    conditions: Annotated[tuple[Identifier, ...], Field(max_length=64)] = ()
    max_paths: Annotated[int, Field(ge=1, le=32)] = 8

    @model_validator(mode="after")
    def _target(self) -> Self:
        require_unique(self.conditions, "asserted condition")
        if self.start == self.target:
            raise inconsistent("an explanation needs distinct start and target nodes")
        return self


class ExplanationPath(Model):
    nodes: tuple[Node, ...]
    steps: tuple[Link, ...]
    evidence: tuple[Digest, ...]
    path_digest: Digest
    lag_days: tuple[int, int]
    shared_exposures: tuple[Identifier, ...]
    hypothesis: bool


class ExplanationGap(Gap):
    source: Identifier | None = None
    target: Identifier | None = None
    missing_conditions: tuple[Identifier, ...] = ()


class FeedbackLoop(Model):
    links: tuple[Identifier, ...]
    lag_days: tuple[int, int]
    conditions: tuple[Identifier, ...]
    missing_conditions: tuple[Identifier, ...]
    evidence: tuple[Digest, ...]
    status: Literal["documented", "conditional", "underspecified"]


class Explanation(Model):
    contract: Literal["gefi.model.financial-explanation.draft"] = "gefi.model.financial-explanation.draft"
    paths: tuple[ExplanationPath, ...] = ()
    gaps: tuple[ExplanationGap, ...] = ()
    feedback: tuple[FeedbackLoop, ...] = ()
    alternatives: tuple[ShortText, ...] = ()
    visited_nodes: int = 0
    examined_links: int = 0
    truncated: bool = False
    executable: Literal[False] = False
    causal_established: Literal[False] = False
    integration: Integration = Integration.MOCK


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
    pin = target.model
    if target.kind == "model_output" and (pin is None or pin.output_contract is None):
        return "missing_model_contract"
    if link.kind == "deterministic_output":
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


def _lag(steps: tuple[Link, ...]) -> tuple[int, int]:
    return sum(link.lag_days[0] for link in steps), sum(link.lag_days[1] for link in steps)


def _loop(steps: tuple[Link, ...], asserted: set[str], nodes: Mapping[str, Node]) -> FeedbackLoop:
    ids = tuple(link.id for link in steps)
    identities = min(ids[at:] + ids[:at] for at in range(len(ids)))
    lower, upper = _lag(steps)
    conditions = {name for link in steps for name in link.conditions}
    missing = tuple(sorted(conditions - asserted))
    return FeedbackLoop(
        links=identities,
        lag_days=(lower, upper),
        conditions=tuple(sorted(conditions)),
        missing_conditions=missing,
        evidence=tuple(sorted({pin.revision for edge in steps for pin in _pins(nodes[edge.target], edge)})),
        status="underspecified" if not lower or not conditions else "conditional" if missing else "documented",
    )


def _path_digest(nodes: tuple[Node, ...], links: tuple[Link, ...]) -> str:
    # Keep the existing impact digest when a link declares no new condition.
    steps = [edge.model_dump(mode="json", exclude={"conditions"} if not edge.conditions else None) for edge in links]
    return digest({"nodes": [node.to_wire() for node in nodes], "links": steps})


def _permitted(
    pins: tuple[EvidencePin, ...],
    checks: dict[EvidencePin, Integration | None],
    current: Callable[[EvidencePin], Integration | None],
) -> bool:
    for pin in pins:
        if pin not in checks:
            checks[pin] = current(pin)
        if checks[pin] is None:
            return False
    return True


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
            return _permitted(pins, checks, lambda pin: self._current(access, query, pin))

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

    def explain(self, access: Access, query: ExplanationQuery) -> Explanation:
        """Find bounded simple routes and timed feedback hypotheses without executing any link."""
        checks: dict[EvidencePin, Integration | None] = {}

        def allowed(pins: tuple[EvidencePin, ...]) -> bool:
            return _permitted(pins, checks, lambda pin: self._current(access, query, pin))

        first, end = self.nodes.get(query.start), self.nodes.get(query.target)
        if (
            first is None
            or end is None
            or query.purpose not in access.purposes
            or not allowed((*first.evidence, *end.evidence))
        ):
            return Explanation(gaps=(ExplanationGap(link=None, reason="evidence_unavailable"),))

        gaps: dict[tuple[str | None, str], ExplanationGap] = {}
        loops: dict[tuple[str, ...], FeedbackLoop] = {}
        alternatives: set[str] = set()
        asserted = set(query.conditions)
        visited = {first.id}
        pending: deque[tuple[tuple[str, ...], tuple[Link, ...]]] = deque([((first.id,), ())])
        paths: list[ExplanationPath] = []
        examined = 0
        truncated = False

        while pending:
            route, steps = pending.popleft()
            name = route[-1]
            if name == end.id:
                if len(paths) == query.max_paths:
                    truncated = True
                    break
                paths.append(self._explanation_path(route, steps))
            for edge in self.edges.get(name, ()):
                if examined >= query.max_links or len(steps) >= query.max_depth:
                    truncated = True
                    break
                examined += 1
                if edge.target != end.id and not self.edges.get(edge.target):
                    continue
                target = self.nodes[edge.target]
                if not allowed(_pins(target, edge)):
                    gaps[None, "evidence_unavailable"] = ExplanationGap(link=None, reason="evidence_unavailable")
                    continue
                alternatives.update(edge.alternatives)
                problem = _problem(self.nodes[name], target, edge)
                missing = tuple(sorted(set(edge.conditions) - asserted))
                if problem or missing:
                    reason = problem or "missing_transmission_conditions"
                    gaps[edge.id, reason] = ExplanationGap(
                        link=edge.id, reason=reason, source=edge.source, target=edge.target, missing_conditions=missing
                    )
                if problem:
                    continue
                if edge.target in route:
                    feedback = _loop((*steps[route.index(edge.target) :], edge), asserted, self.nodes)
                    loops[feedback.links] = feedback
                elif not missing:
                    if edge.target not in visited and len(visited) >= query.max_nodes:
                        truncated = True
                        continue
                    visited.add(edge.target)
                    pending.append(((*route, edge.target), (*steps, edge)))

        if any(self._current(access, query, pin) != current for pin, current in checks.items() if current is not None):
            return Explanation(gaps=(ExplanationGap(link=None, reason="evidence_changed_during_read"),))
        if truncated:
            gaps[None, "query_limit"] = ExplanationGap(link=None, reason="query_limit")
        if not paths and not gaps:
            gaps[None, "no_path"] = ExplanationGap(link=None, reason="no_path")
        return Explanation(
            paths=tuple(paths),
            gaps=tuple(sorted(gaps.values(), key=lambda row: (row.link or "", row.reason))),
            feedback=tuple(loops[key] for key in sorted(loops)),
            alternatives=tuple(sorted(alternatives)),
            visited_nodes=len(visited),
            examined_links=examined,
            truncated=truncated,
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
        nodes = (start, *(self.nodes[link.target] for link in links))
        pins = set(start.evidence).union(*(_pins(self.nodes[link.target], link) for link in links))
        return Path(
            output=output.id,
            model=model,
            links=tuple(link.id for link in links),
            evidence=tuple(sorted({pin.revision for pin in pins})),
            path_digest=_path_digest(nodes, links),
            hypothesis=any(link.uncertainty != "exact_relation" or link.conditions for link in links),
        )

    def _explanation_path(self, route: tuple[str, ...], steps: tuple[Link, ...]) -> ExplanationPath:
        nodes = tuple(self.nodes[node] for node in route)
        pins = set(nodes[0].evidence).union(*(_pins(self.nodes[link.target], link) for link in steps))
        return ExplanationPath(
            nodes=nodes,
            steps=steps,
            evidence=tuple(sorted({pin.revision for pin in pins})),
            path_digest=_path_digest(nodes, steps),
            lag_days=_lag(steps),
            shared_exposures=tuple(
                sorted({link.shared_exposure for link in steps if link.shared_exposure is not None})
            ),
            hypothesis=any(link.uncertainty != "exact_relation" or link.conditions for link in steps),
        )

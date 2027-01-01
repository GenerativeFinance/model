"""Read-only economic explanations from the current, admitted research library."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from heapq import nsmallest
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.adapters.repo.extract import markdown_sections
from gefi_model.contracts.common import (
    Digest,
    GitSha,
    Identifier,
    Model,
    Positive,
    ShortText,
    Timestamp,
    format_timestamp,
    parse_timestamp,
    require_unique,
)
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.research import Library, ResearchError, Revision, Scope, Section, _words
from gefi_model.retrieval.untrusted import suspicion

MAX_SCOPE_PASSAGES = 4_096
MAX_CANDIDATES = 64
MAX_QUOTE_BYTES = 1_024
MAX_CONTEXT_BYTES = 24_576
MAX_SOURCE_BYTES = 1_048_576
MAX_SCOPE_SOURCE_BYTES = 8 * MAX_SOURCE_BYTES
Kind = Literal["methodology", "official_observation", "model_output", "commentary"]
Level = Literal["description", "association", "interpretation", "causal_claim", "verified_causal"]
Role = Literal["support", "counterevidence", "alternative", "background"]
Status = Literal["supported", "disputed", "abstained"]
Mode = Literal["lexical", "entity", "graph"]
Entities = Annotated[tuple[Identifier, ...], Field(max_length=16)]


class EntityScope(Model):
    entities: Entities = ()

    @model_validator(mode="after")
    def _distinct_entities(self) -> Self:
        require_unique(self.entities, "entity")
        return self


class EconomicSeries(Model):
    """The exact comparison basis. Different transformations need distinct units or series IDs."""

    claim: Identifier
    geography: Identifier
    series: ShortText
    period: Identifier
    unit: Identifier


class Chart(Model):
    product_revision: GitSha
    model: Identifier
    view: Identifier


class EconomicQuery(EntityScope):
    question: ShortText
    series: EconomicSeries
    mechanism: Identifier | None = None
    release: Identifier | None = None
    issuer: Identifier | None = None
    sector: Identifier | None = None
    chart: Chart | None = None
    event_cutoff: Timestamp | None = None
    retrospective: bool = False
    requires_causality: bool = False


class SourcePin(Model):
    source_id: Identifier
    revision: Identifier
    sha256: Digest


class Passage(SourcePin, EntityScope):
    """Host-reviewed metadata for one exact source line. Document text supplies none of these fields."""

    line: Positive
    series: EconomicSeries
    published_at: Timestamp
    origin: Identifier
    kind: Kind
    level: Literal["description", "association", "interpretation", "causal_claim"]
    stance: Literal["supports", "opposes", "context"]
    direct: bool
    mechanism: Identifier | None = None
    release: Identifier | None = None
    issuer: Identifier | None = None
    sector: Identifier | None = None
    chart: Chart | None = None
    parents: Annotated[tuple[SourcePin, ...], Field(max_length=8)] = ()


class EconomicLink(Model):
    """A host-reviewed retrieval link between two pinned publications."""

    source: SourcePin
    target: SourcePin
    known_at: Timestamp


class Evidence(Model):
    passage: Passage
    section: str
    section_lines: tuple[int, int]
    quote: str
    role: Role
    level: Level
    found_by: Literal["lexical", "entity", "relation"]
    relation_source: SourcePin | None = None
    available_after_event: bool


class EconomicReport(Model):
    contract: Literal["gefi.model.economic-report.draft"] = "gefi.model.economic-report.draft"
    query: EconomicQuery
    workspace: str
    requested_as_of: str
    effective_as_of: str
    checked_at: str
    mode: Mode
    limit: int
    context_byte_limit: int
    series_id: str
    status: Status
    reasons: tuple[str, ...]
    evidence: tuple[Evidence, ...]
    distinguish: str | None
    retrospective: bool
    context_bytes: int
    integration: Literal["mock", "integrated"]


CausalReview = Callable[[Passage, EconomicQuery, Scope], bool]
"""Host verification of an independent causal review bound to the passage, query and current scope."""


@dataclass(frozen=True)
class _Match:
    passage: Passage
    section: Section
    quote: str
    role: Role
    overlap: int
    entities: int
    text_key: str
    vintage: float
    via: _Match | None = None

    @property
    def mock(self) -> bool:
        return self.section.revision.system == "fixture" or (
            self.via is not None and self.via.section.revision.system == "fixture"
        )

    @property
    def order(self) -> tuple[bool, int, int, float, str, int]:
        return (
            not self.passage.direct,
            -self.entities,
            -self.overlap,
            -self.vintage,
            self.passage.source_id,
            self.passage.line,
        )


def _role(passage: Passage, query: EconomicQuery) -> Role:
    if passage.stance == "context":
        return "background"
    if query.mechanism is not None and passage.mechanism != query.mechanism:
        return "alternative" if passage.stance == "supports" and passage.mechanism else "background"
    return "support" if passage.stance == "supports" else "counterevidence"


def _matches_scope(passage: Passage, query: EconomicQuery, as_of: str) -> bool:
    return (
        passage.published_at <= as_of
        and (query.release is None or passage.release == query.release)
        and (query.issuer is None or passage.issuer == query.issuer)
        and (query.sector is None or passage.sector == query.sector)
        and (passage.chart is None or passage.chart == query.chart)
        and (query.chart is None or passage.kind != "model_output" or passage.chart == query.chart)
    )


def _scope_sources(passages: Iterable[Passage]) -> set[str]:
    return {pin.source_id for passage in passages for pin in (passage, *passage.parents)}


def _pin(pin: SourcePin) -> tuple[str, str, str]:
    return pin.source_id, pin.revision, pin.sha256


def _current(pin: SourcePin, visible: Mapping[str, Revision], scope: Scope, *, allow_mock: bool) -> bool:
    row = visible.get(pin.source_id)
    return (
        row is not None
        and (row.revision, row.sha256) == (pin.revision, pin.sha256)
        and parse_timestamp(row.fresh_until) > parse_timestamp(scope.now)
        and (allow_mock or row.system != "fixture")
    )


def _ordered(matches: Iterable[_Match]) -> list[_Match]:
    """Keep distinct publication origins and exact text before counting or cutting the pool."""
    origins: set[tuple[str, Role]] = set()
    texts: set[str] = set()
    ranked = []
    for hit in sorted(matches, key=lambda row: row.order):
        origin = hit.passage.origin, hit.role
        if origin not in origins and hit.text_key not in texts:
            ranked.append(hit)
            origins.add(origin)
            texts.add(hit.text_key)
    return ranked


def _pick(ranked: list[_Match], limit: int, budget: int) -> tuple[list[_Match], int]:
    support = next((h for h in ranked if h.role == "support" and h.passage.direct), None)
    counter = next((h for h in ranked if h.role == "counterevidence"), None)
    alternative = next((h for h in ranked if h.role == "alternative"), None)
    picked: list[_Match] = []
    size = 0
    for hit in (support, counter, alternative, *ranked):
        if hit is None or hit in picked:
            continue
        after = size + len(hit.quote.encode()) + bool(picked)
        if after <= budget:
            picked.append(hit)
            size = after
            if len(picked) == limit:
                break
    return picked, size


class EconomicRetriever:
    def __init__(
        self,
        library: Library,
        passages: Iterable[Passage],
        *,
        aliases: Mapping[tuple[str, str], str] | None = None,
        causal_review: CausalReview | None = None,
        links: Iterable[EconomicLink] | None = None,
    ) -> None:
        self.library = library
        self._aliases = {(country, name.casefold()): series for (country, name), series in (aliases or {}).items()}
        self._causal_review = causal_review
        self._passages: dict[EconomicSeries, list[Passage]] = defaultdict(list)
        identities: set[tuple[str, str, int, EconomicSeries]] = set()
        for passage in passages:
            key = passage.source_id, passage.revision, passage.line, passage.series
            if key in identities:
                raise ResearchError("economic_passage_ambiguous", "duplicate description of one source line")
            identities.add(key)
            self._passages[passage.series].append(passage)
        self._links: dict[tuple[str, str, str], dict[tuple[str, str, str], str]] = defaultdict(dict)
        for edge in links if links is not None else self._legacy_links():
            left, right = _pin(edge.source), _pin(edge.target)
            for start, end in ((left, right), (right, left)):
                prior = self._links[start].get(end, edge.known_at)
                self._links[start][end] = min(prior, edge.known_at)

    def _legacy_links(self) -> Iterable[EconomicLink]:
        """Only inherit undated links where both document IDs name one unambiguous revision."""
        by_source: dict[str, list[Revision]] = defaultdict(list)
        endpoints = {endpoint for link in self.library.relations for endpoint in (link.source, link.target)}
        for revision in self.library.revisions:
            if revision.source_id in endpoints:
                by_source[revision.source_id].append(revision)
        for link in self.library.relations:
            left, right = by_source.get(link.source, []), by_source.get(link.target, [])
            if link.kind in ("contradicts", "supports", "extends") and len(left) == len(right) == 1:
                first, second = left[0], right[0]
                yield EconomicLink(
                    source=SourcePin(source_id=first.source_id, revision=first.revision, sha256=first.sha256),
                    target=SourcePin(source_id=second.source_id, revision=second.revision, sha256=second.sha256),
                    known_at=max(first.known_at, second.known_at),
                )

    def retrieve(
        self,
        query: EconomicQuery,
        scope: Scope,
        *,
        mode: Mode = "graph",
        limit: int = 5,
        context_byte_limit: int = 4_096,
    ) -> EconomicReport:
        if (
            mode not in ("lexical", "entity", "graph")
            or not 1 <= limit <= 12
            or not 1 <= context_byte_limit <= MAX_CONTEXT_BYTES
        ):
            raise ResearchError("economic_invalid_budget", "choose a supported mode and bounded evidence budget")
        if query.retrospective and query.event_cutoff is None:
            raise ResearchError(
                "economic_event_cutoff_required", "retrospective queries require an earlier event cutoff"
            )
        as_of = format_timestamp(parse_timestamp(scope.as_of))
        if query.event_cutoff is not None and not query.retrospective:
            as_of = min(as_of, query.event_cutoff)
        effective = replace(scope, as_of=as_of, now=format_timestamp(parse_timestamp(scope.now)))
        series = query.series
        series_id = self._aliases.get((series.geography, series.series.casefold()), series.series)
        canonical = series.model_copy(update={"series": series_id})
        passages = self._passages.get(canonical, ())
        reasons: list[str] = []
        picked: list[_Match] = []
        size = 0
        matches = self._eligible(passages, query, effective)
        if matches is None:
            reasons.append("comparison_scope_too_broad")
        elif matches:
            ranked = self._rank(matches, mode, effective.as_of)
            picked, size = _pick(ranked, limit, context_byte_limit)
            competing = {"counterevidence", "alternative"}.intersection(h.role for h in ranked)
            if competing.difference(h.role for h in picked):
                reasons.append("competing_evidence_did_not_fit")
        evidence = tuple(self._evidence(hit, query, effective) for hit in picked)
        if picked:
            used = [(hit.passage, hit.section.revision.system == "fixture") for hit in picked]
            used.extend(
                (hit.via.passage, hit.via.section.revision.system == "fixture") for hit in picked if hit.via is not None
            )
            checked = self.library.visible(effective, source_ids=_scope_sources(p for p, _ in used)).revisions
            if any(
                not _current(pin, checked, effective, allow_mock=mock)
                for passage, mock in used
                for pin in (passage, *passage.parents)
            ):
                reasons.append("source_access_changed")
                evidence, picked, size = (), [], 0
        has_support = any(
            row.role == "support" and row.passage.direct and row.level != "causal_claim" for row in evidence
        )
        disputed = any(row.role in ("counterevidence", "alternative") for row in evidence)
        if not has_support:
            reasons.append("no_direct_support")
        causal = query.requires_causality or any(
            row.role == "support" and row.level == "causal_claim" for row in evidence
        )
        unverified = causal and not any(row.role == "support" and row.level == "verified_causal" for row in evidence)
        if unverified:
            reasons.append("causal_identification_unverified")
        if disputed:
            reasons.append("competing_evidence")
        status: Status = (
            "abstained"
            if unverified or not has_support
            else "disputed"
            if disputed
            else "abstained"
            if reasons
            else "supported"
        )
        return EconomicReport(
            query=query,
            workspace=scope.workspace,
            requested_as_of=scope.as_of,
            effective_as_of=as_of,
            checked_at=effective.now,
            mode=mode,
            limit=limit,
            context_byte_limit=context_byte_limit,
            series_id=series_id,
            status=status,
            reasons=tuple(reasons),
            evidence=evidence,
            retrospective=query.event_cutoff is not None and query.retrospective and query.event_cutoff < as_of,
            distinguish=(
                "Compare like-for-like release vintages, then test whether the move persists after accounting for "
                "other news and whether the same pattern appears in an unaffected comparison group."
                if disputed or causal
                else None
            ),
            context_bytes=size,
            integration="mock" if not picked or any(hit.mock for hit in picked) else "integrated",
        )

    def refresh(self, report: EconomicReport, scope: Scope) -> EconomicReport:
        """Rebuild from current authorization and current sources. Do not serve the saved quotes."""
        if (scope.workspace, scope.as_of) != (report.workspace, report.requested_as_of):
            raise ResearchError("economic_scope_changed", "the saved explanation belongs to a different scope")
        if parse_timestamp(scope.now) < parse_timestamp(report.checked_at):
            raise ResearchError("economic_clock_reversed", "the current observation predates the saved explanation")
        refreshed = self.retrieve(
            report.query, scope, mode=report.mode, limit=report.limit, context_byte_limit=report.context_byte_limit
        )
        if refreshed.series_id != report.series_id:
            raise ResearchError(
                "economic_series_changed", "the saved series alias now resolves to a different source series"
            )
        return refreshed

    def _eligible(self, passages: Iterable[Passage], query: EconomicQuery, scope: Scope) -> list[_Match] | None:
        scoped = [p for p in passages if _matches_scope(p, query, scope.as_of)]
        visible = self.library.visible(scope, source_ids=_scope_sources(scoped)).revisions
        admitted = [
            (passage, revision)
            for passage in scoped
            if (revision := visible.get(passage.source_id)) is not None
            and parse_timestamp(passage.published_at) <= parse_timestamp(revision.known_at)
            and (revision.system == "fixture" or self.library.admission is not None)
            and all(
                _current(pin, visible, scope, allow_mock=revision.system == "fixture")
                for pin in (passage, *passage.parents)
            )
        ]
        if len(admitted) > MAX_SCOPE_PASSAGES:
            return None
        documents = {revision.source_id: revision for _, revision in admitted}
        readable = set()
        total_bytes = 0
        for key, revision in documents.items():
            if len(revision.text) <= MAX_SOURCE_BYTES and (size := len(revision.text.encode())) <= MAX_SOURCE_BYTES:
                total_bytes += size
                if total_bytes > MAX_SCOPE_SOURCE_BYTES:
                    return None
                readable.add(key)
        terms = set(_words(query.question))
        entities = set(query.entities)
        prepared: dict[str, tuple[list[str], list[Section]]] = {}
        matches = []
        for passage, revision in admitted:
            if revision.source_id not in readable:
                continue
            if revision.source_id not in prepared:
                prepared[revision.source_id] = (
                    revision.text.split("\n"),
                    [Section(revision, s.name, s.start, s.end) for s in markdown_sections(revision.text)],
                )
            lines, sections = prepared[revision.source_id]
            at = bisect_right(sections, passage.line, key=lambda section: section.start) - 1
            if at < 0 or passage.line > sections[at].end:
                continue
            section = sections[at]
            if max(len(revision.title), len(section.heading)) > 500:
                continue
            quote = lines[passage.line - 1]
            if not quote.strip() or quote.lstrip().startswith("#") or len(quote.encode()) > MAX_QUOTE_BYTES:
                continue
            if any(suspicion(value) for value in (revision.title, section.heading, quote)):
                continue
            overlap = len(terms & set(_words(f"{section.heading} {quote}")))
            matches.append(
                _Match(
                    passage,
                    section,
                    quote,
                    _role(passage, query),
                    overlap,
                    len(entities.intersection(passage.entities)),
                    " ".join(quote.casefold().split()),
                    parse_timestamp(passage.published_at).timestamp(),
                )
            )
        return matches

    def _rank(self, matches: list[_Match], mode: Mode, as_of: str) -> list[_Match]:
        if mode == "lexical":
            ranked = _ordered(replace(hit, entities=0) for hit in matches if hit.overlap)
        elif mode == "entity":
            ranked = _ordered(replace(hit, overlap=0) for hit in matches if hit.entities)
        else:
            ranked = _ordered(hit for hit in matches if hit.overlap or hit.entities)
            seeds = [(hit, self._links.get(_pin(hit.passage), {})) for hit in ranked[:3]]
            related = []
            for hit in matches:
                if hit.overlap or hit.entities:
                    continue
                endpoint = _pin(hit.passage)
                for seed, neighbors in seeds:
                    if (known_at := neighbors.get(endpoint)) is not None and known_at <= as_of:
                        related.append(replace(hit, via=seed))
                        break
            ranked = _ordered([*ranked, *related])
        # Each role gets its own quota before final truncation, including at the maximum evidence limit.
        return sorted(
            (
                hit
                for role in ("support", "counterevidence", "alternative", "background")
                for hit in nsmallest(MAX_CANDIDATES // 4, (h for h in ranked if h.role == role), key=lambda h: h.order)
            ),
            key=lambda h: h.order,
        )

    def _evidence(self, hit: _Match, query: EconomicQuery, scope: Scope) -> Evidence:
        passage, revision = hit.passage, hit.section.revision
        level: Level = passage.level
        if level == "causal_claim" and passage.direct and not hit.mock and self._causal_review is not None:
            try:
                if self._causal_review(passage, query, scope) is True:
                    level = "verified_causal"
            except (OSError, GefiModelError):
                pass
        return Evidence(
            passage=passage,
            section=hit.section.heading,
            section_lines=(hit.section.start, hit.section.end),
            quote=hit.quote,
            role=hit.role,
            level=level,
            found_by="relation" if hit.via is not None else "entity" if hit.entities else "lexical",
            relation_source=(
                SourcePin(
                    source_id=hit.via.passage.source_id,
                    revision=hit.via.passage.revision,
                    sha256=hit.via.passage.sha256,
                )
                if hit.via is not None
                else None
            ),
            available_after_event=query.event_cutoff is not None
            and parse_timestamp(revision.known_at) > parse_timestamp(query.event_cutoff),
        )

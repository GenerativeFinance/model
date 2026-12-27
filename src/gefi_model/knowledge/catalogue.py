"""The specialist catalogue: which research ID is which specialist, and why it may or may not be used (issue #35).

A row of a register is a claim about an identity. This module compares the claims of all sources, reports what does not
fit, and never fills a gap or merges two records. A specialist is disabled unless every requirement is met, and
eligibility is computed at each call, so it cannot be written into a profile. The product owns the canonical IDs; here
they arrive as a reviewed export.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    Identifier,
    Integration,
    Model,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.cells import formula_risk
from gefi_model.knowledge.policy import Refused, identifier, require

Kind = Literal["original", "proposal", "extension"]
KINDS: tuple[Kind, ...] = ("original", "proposal", "extension")
CLAIMED: dict[Kind, int] = {"original": 92, "proposal": 168, "extension": 140}
"""What the programme says exists. These are figures to check, not evidence."""
Authority = Literal["product_export", "research_register", "public_issue"]
RANK: dict[Authority, int] = {"product_export": 0, "research_register": 1, "public_issue": 2}
MAX_ROWS = 10_000
MAX_CHAIN = 32

COLUMNS = ("model_id", "kind", "parent_id", "version", "domain", "title", "status")
ProfileCheck = Callable[[str, str], list[str]]
"""`(source_id, revision) -> problems`, normally from `ResearchStore.source_problems` with one use."""


Statement = Annotated[str, Field(min_length=1, max_length=4_000)]


class SourceClaim(Model):
    source_id: Identifier
    revision: Identifier
    authority: Authority
    row_sha256: Digest


class DatasetNeed(Model):
    contract: Identifier
    use: Literal["computation", "retrieval", "research"]
    point_in_time: bool = Field(description="Whether the input needs a dated view.")


class Engine(Model):
    """The deterministic code that owns the numbers. A specialist never calculates."""

    name: Identifier
    version: Identifier
    digest: Digest
    owner: Identifier


class EvaluationNeed(Model):
    requirement: Identifier
    oracle: Identifier = Field(description="Who or what gives the independent reference.")
    receipt_digest: Digest | None = None
    evaluator: Identifier | None = None
    integration: Integration = Integration.MOCK
    expires_at: Timestamp | None = None
    verdict: Literal["passed", "failed", "inconclusive"] | None = None
    binding_digest: Digest | None = Field(default=None, description="The exact runtime binding that was evaluated.")
    profile_digests: Annotated[tuple[Digest, ...], Field(max_length=64)] | None = Field(
        default=None, description="The runtime profiles that were evaluated."
    )

    @property
    def bound(self) -> bool:
        """Whether the receipt says what was evaluated and how it ended. Otherwise it speaks for nothing."""
        return None not in (self.verdict, self.binding_digest) and bool(self.profile_digests)

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if self.receipt_digest is None and (self.verdict, self.binding_digest, self.profile_digests) != (None,) * 3:
            raise inconsistent("a verdict and what it is about come with a receipt")
        require_unique(self.profile_digests or (), "evaluated profile")
        given = [self.receipt_digest is not None, self.evaluator is not None, self.expires_at is not None]
        if len(set(given)) != 1:
            raise inconsistent("a receipt comes with its evaluator and its end")
        return self


class SpecialistProfile(Contract):
    """One version of one specialist. It has no field for `enabled`, because no document can grant that."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-profile.v1"
    contract: Literal["gefi.model.specialist-profile.v1"] = "gefi.model.specialist-profile.v1"

    model_id: Identifier
    version: Identifier
    kind: Kind
    parent: Identifier | None = None
    aliases: Annotated[tuple[Identifier, ...], Field(max_length=16)] = ()
    domain: Identifier
    sources: Annotated[tuple[SourceClaim, ...], Field(min_length=1, max_length=16)]
    scope: Statement = Field(description="The mathematics it covers.")
    limitations: Annotated[tuple[Statement, ...], Field(min_length=1, max_length=64)]
    engine: Engine | None = None
    datasets: Annotated[tuple[DatasetNeed, ...], Field(max_length=32)] = ()
    input_contract: Identifier | None = None
    output_contract: Identifier | None = None
    tools: Annotated[tuple[Identifier, ...], Field(max_length=32)] = ()
    evaluations: Annotated[tuple[EvaluationNeed, ...], Field(max_length=16)] = ()
    dependencies: Annotated[tuple[Identifier, ...], Field(max_length=32)] = ()
    author: Identifier
    owner: Identifier
    lifecycle: Literal["proposed", "specified", "withdrawn"] = "proposed"
    integration: Integration = Integration.MOCK

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.kind == "extension") != (self.parent is not None):
            raise inconsistent("an extension has a parent, and only an extension has one")
        for names, what in ((self.aliases, "alias"), (self.dependencies, "dependency"), (self.tools, "tool")):
            require_unique(names, what)
        if self.model_id in (self.parent, *self.aliases, *self.dependencies):
            raise inconsistent("a specialist cannot refer to itself")
        require_unique([f"{s.source_id}@{s.revision}" for s in self.sources], "source")
        require_unique([e.requirement for e in self.evaluations], "evaluation requirement")
        return self


@dataclass(frozen=True)
class Row:
    """One identity claim of one source."""

    model_id: str
    kind: Kind
    parent_id: str | None
    version: str
    domain: str
    title_key: str
    withdrawn: bool
    source_id: str
    revision: str
    authority: Authority
    sha256: str


@dataclass(frozen=True)
class Export:
    """What one source says. `complete` means that its reader promises to have sent every row of the kinds in `covers`.

    A source that lists only originals says nothing about proposals. Their number stays unknown, not zero.
    """

    source_id: str
    revision: str
    authority: Authority
    complete: bool
    rows: tuple[Row, ...]
    staged: tuple[tuple[int, str], ...]
    covers: frozenset[Kind] = frozenset(KINDS)


def identity_key(model_id: str) -> str:
    """Two IDs that differ only in case, separators or leading zeros are easy to confuse, so they collide."""
    parts = re.findall(r"[a-z]+|\d+", model_id.casefold())
    return "-".join(part.lstrip("0") or "0" if part.isdigit() else part for part in parts)


def read_export(
    table: Sequence[Sequence[str]],
    *,
    source_id: str,
    revision: str,
    authority: Authority,
    complete: bool,
    covers: Iterable[Kind] = KINDS,
) -> Export:
    """Read a crosswalk. Every row is accepted or staged with a reason. An unknown column refuses the whole table.

    The columns are closed so that an answer, a label or a score can never slip in with an identity.
    """
    identifier(source_id)
    identifier(revision)
    require(authority in RANK, "authority_unknown")
    require(table and tuple(table[0]) == COLUMNS, "catalogue_columns_unexpected")
    require(len(table) - 1 <= MAX_ROWS, "catalogue_too_large")
    rows: list[Row] = []
    staged: list[tuple[int, str]] = []
    for number, cells in enumerate(table[1:], 2):
        reason = _row_problem(cells)
        if reason:
            staged.append((number, reason))
            continue
        values = [cell.strip() for cell in cells]
        model_id, kind, parent, version, domain, title, status = values
        rows.append(
            Row(
                model_id=model_id,
                kind=next(k for k in KINDS if k == kind),
                parent_id=parent or None,
                version=version,
                domain=domain,
                title_key=digest(re.findall(r"\w+", title.casefold())),
                withdrawn=status == "withdrawn",
                source_id=source_id,
                revision=revision,
                authority=authority,
                sha256=digest(values),
            )
        )
    kinds = frozenset(covers)
    require(kinds and all(row.kind in kinds for row in rows), "kind_not_covered")
    return Export(source_id, revision, authority, complete, tuple(rows), tuple(staged), kinds)


def _row_problem(cells: Sequence[str]) -> str | None:
    if len(cells) != len(COLUMNS):
        return "width_mismatch"
    if any(formula_risk(cell) for cell in cells):
        return "formula_cell"
    model_id, kind, parent, version, domain, _, status = (cell.strip() for cell in cells)
    if not model_id:
        return "identity_missing"
    try:
        for value in (model_id, domain, *([parent] if parent else [])):
            identifier(value)
    except Refused:
        return "identifier_invalid"
    if kind not in KINDS:
        return "kind_unknown"
    if status not in ("active", "withdrawn"):
        return "status_unknown"
    if version.casefold() in ("", "latest", "current", "tbd"):
        return "version_ambiguous"
    try:
        identifier(version)
    except Refused:
        return "version_ambiguous"
    if (kind == "extension") != bool(parent):
        return "parent_missing" if kind == "extension" else "parent_unexpected"
    return None


@dataclass(frozen=True)
class Entry:
    """One model ID after all sources were compared."""

    model_id: str
    row: Row
    claims: tuple[Row, ...]
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Catalogue:
    entries: Mapping[str, Entry]
    exports: tuple[Export, ...]
    duplicates: tuple[dict[str, Any], ...]
    digest: str
    _children: Mapping[str, tuple[str, ...]] = field(repr=False, default_factory=dict)

    def problems(self, model_id: str) -> list[str]:
        """What is wrong with an identity, with everything inherited from its parents."""
        line = self.lineage(model_id)
        if not line:
            return ["model_unknown"]
        found = [*line[0].problems, *(f"parent_{p}" for entry in line[1:] for p in entry.problems)]
        if len(line) > MAX_CHAIN:
            found.append("ancestry_too_long")
        return list(dict.fromkeys(found))

    def lineage(self, model_id: str) -> tuple[Entry, ...]:
        """The entry and its parents, nearest first. It stops one step after `MAX_CHAIN`, which is a problem itself."""
        found: dict[str, Entry] = {}
        current = self.entries.get(model_id)
        while current is not None and current.model_id not in found and len(found) <= MAX_CHAIN:
            found[current.model_id] = current
            current = self.entries.get(current.row.parent_id or "")
        return tuple(found.values())

    def affected(self, model_id: str) -> list[str]:
        """The ID with every extension below it. A change to one touches all of these and nothing else."""
        found, queue = {model_id}, [model_id]
        while queue:
            for child in self._children.get(queue.pop(), ()):
                if child not in found:
                    found.add(child)
                    queue.append(child)
        return sorted(found)

    def public(self) -> dict[str, Any]:
        """Counts and one digest of the IDs. Titles, sources and rows stay out."""
        counts = Counter(problem for model_id in self.entries for problem in self.problems(model_id))
        return {
            "entries": len(self.entries),
            "clean": sum(not self.problems(model_id) for model_id in self.entries),
            "problems": dict(sorted(counts.items())),
            "staged": dict(sorted(Counter(reason for e in self.exports for _, reason in e.staged).items())),
            "duplicate_proposals": len(self.duplicates),
            "ids_sha256": digest(sorted(self.entries)),
        }


def compile_catalogue(exports: Iterable[Export]) -> Catalogue:
    """Compare every source. The result does not depend on the order of the sources or their rows."""
    listed = tuple(sorted(exports, key=lambda e: (RANK[e.authority], e.source_id, e.revision)))
    names = [e.source_id for e in listed]
    require(len(set(names)) == len(names), "source_repeated")
    claims: dict[str, list[Row]] = defaultdict(list)
    for export in listed:
        for row in export.rows:
            claims[row.model_id].append(row)
    keys: dict[str, set[str]] = defaultdict(set)
    for model_id in claims:
        keys[identity_key(model_id)].add(model_id)
    looping = _cycles({m: {r.parent_id for r in rows if r.parent_id} for m, rows in claims.items()})
    entries, children = {}, defaultdict(set)
    for model_id, rows in sorted(claims.items()):
        rows.sort(key=lambda r: (RANK[r.authority], r.source_id, r.sha256))
        problems = _identity_problems(rows)
        if len(keys[identity_key(model_id)]) > 1:
            problems.append("identifier_collision")
        for parent in sorted({r.parent_id for r in rows if r.parent_id}):
            children[parent].add(model_id)
            if parent not in claims:
                problems.append("parent_unresolved")
        if model_id in looping:
            problems.append("extension_cycle")
        entries[model_id] = Entry(model_id, rows[0], tuple(rows), tuple(dict.fromkeys(problems)))
    body = [[m, [[r.source_id, r.revision, r.sha256] for r in e.claims], list(e.problems)] for m, e in entries.items()]
    below = {parent: tuple(sorted(found)) for parent, found in children.items()}
    return Catalogue(entries, listed, _duplicates(entries), digest(body), below)


def _identity_problems(rows: Sequence[Row]) -> list[str]:
    problems = []
    per_source = Counter(r.source_id for r in rows)
    if any(count > 1 for count in per_source.values()):
        same = len({(r.source_id, r.sha256) for r in rows}) == len(per_source)
        problems.append("identity_repeated" if same else "identity_conflict_in_source")
    for name in ("kind", "parent_id", "version", "domain"):
        if len({getattr(r, name) for r in rows}) > 1:
            problems.append(f"sources_disagree_on_{name.removesuffix('_id')}")
    if any(r.withdrawn for r in rows):
        problems.append("withdrawn")
    if not any(r.authority == "product_export" for r in rows):
        problems.append("not_in_product_export")
    return problems


def _cycles(parents: Mapping[str, set[str]]) -> set[str]:
    """IDs that reach themselves, through the parents named by any source."""
    found = set()
    for start in parents:
        seen, queue = set(), list(parents[start])
        while queue:
            current = queue.pop()
            if current == start:
                found.add(start)
                break
            if current not in seen:
                seen.add(current)
                queue += parents.get(current, ())
    return found


def _duplicates(entries: Mapping[str, Entry]) -> tuple[dict[str, Any], ...]:
    """Different IDs with the same title words, domain and parent. A person decides; nothing is merged."""
    groups: dict[tuple[str, str, str | None], list[str]] = defaultdict(list)
    for model_id, entry in entries.items():
        groups[(entry.row.title_key, entry.row.domain, entry.row.parent_id)].append(model_id)
    return tuple(
        {"proposal_id": digest(sorted(ids)), "members": sorted(ids), "status": "awaiting_decision"}
        for _, ids in sorted(groups.items(), key=lambda item: sorted(item[1]))
        if len(ids) > 1
    )


def reconcile(catalogue: Catalogue, claimed: Mapping[Kind, int] | None = None) -> dict[str, Any]:
    """Compare the claimed numbers with what the sources list.

    Without a complete export nothing was counted, so `found` is null. That is not the same as zero, and no missing
    entry is named or made up.
    """
    wanted = dict(claimed or CLAIMED)
    counted = {k for e in catalogue.exports if e.complete and e.authority != "public_issue" for k in e.covers}
    usable = [e.row.kind for e in catalogue.entries.values() if "sources_disagree_on_kind" not in e.problems]
    counts = Counter(usable)
    kinds = {}
    for kind in KINDS:
        found = counts[kind] if kind in counted else None
        difference = None if found is None else found - wanted[kind]
        state = "unavailable" if found is None else "agrees" if difference == 0 else "drift"
        kinds[kind] = {"claimed": wanted[kind], "found": found, "difference": difference, "state": state}
    return {
        "claimed_total": sum(wanted.values()),
        "kinds": kinds,
        "kind_disputed": len(catalogue.entries) - len(usable),
        "staged_rows": sum(len(e.staged) for e in catalogue.exports),
        "seen_without_complete_export": sum(e.row.kind not in counted for e in catalogue.entries.values()),
        "established": counted == set(KINDS)
        and all(item["state"] == "agrees" for item in kinds.values())
        and not any(catalogue.problems(model_id) for model_id in catalogue.entries),
    }


@dataclass(frozen=True)
class Checks:
    """The owners of the other answers. A missing one makes a specialist ineligible; it is never skipped."""

    source: ProfileCheck | None = None
    dataset: Callable[[DatasetNeed], list[str]] | None = None
    """Problems of one need, for one tenant and purpose: `DatasetStore.check(tenant, purpose)`."""
    tools: frozenset[str] = frozenset()
    engines: frozenset[str] = frozenset()
    """Digests of the engines that the product owner has registered."""


class Eligibility(Model):
    model_id: Identifier
    version: Identifier
    state: Literal["disabled", "eligible_for_supervised_use"]
    problems: tuple[Code, ...]
    profile_digest: Digest
    catalogue_digest: Digest


def eligibility(
    profile: SpecialistProfile,
    catalogue: Catalogue,
    checks: Checks,
    *,
    now: str,
    profiles: Mapping[str, SpecialistProfile] | None = None,
) -> Eligibility:
    """Why this version may not be used now. Even a clean result allows supervised use only."""
    problems = _eligibility(profile, catalogue, checks, now, profiles or {}, frozenset())
    return Eligibility(
        model_id=profile.model_id,
        version=profile.version,
        state="disabled" if problems else "eligible_for_supervised_use",
        problems=tuple(problems),
        profile_digest=profile.digest(),
        catalogue_digest=catalogue.digest,
    )


def _eligibility(
    profile: SpecialistProfile,
    catalogue: Catalogue,
    checks: Checks,
    now: str,
    profiles: Mapping[str, SpecialistProfile],
    seen: frozenset[str],
) -> list[str]:
    problems = [f"identity_{p}"[:64] for p in catalogue.problems(profile.model_id)]
    entry = catalogue.entries.get(profile.model_id)
    if entry:
        row = entry.row
        for name, mine, theirs in (
            ("kind", profile.kind, row.kind),
            ("parent", profile.parent, row.parent_id),
            ("version", profile.version, row.version),
            ("domain", profile.domain, row.domain),
        ):
            if mine != theirs:
                problems.append(f"profile_{name}_differs")
        cited = {(s.source_id, s.revision, s.row_sha256) for s in profile.sources}
        if not cited <= {(r.source_id, r.revision, r.sha256) for r in entry.claims}:
            problems.append("profile_cites_other_rows")
    if any(alias in catalogue.entries for alias in profile.aliases):
        problems.append("alias_is_another_model")
    if profile.lifecycle != "specified":
        problems.append(f"lifecycle_{profile.lifecycle}")
    if profile.integration is Integration.MOCK:
        problems.append("profile_is_mock")
    # Also what the profile does not cite: its identity rests on every source, and on those of its parents.
    rests_on = {(s.source_id, s.revision) for s in profile.sources}
    rests_on |= {(r.source_id, r.revision) for e in catalogue.lineage(profile.model_id) for r in e.claims}
    for source_id, revision in sorted(rests_on):
        found = checks.source(source_id, revision) if checks.source else ["source_check_unavailable"]
        problems += found[:1]
    if profile.engine is None:
        problems.append("engine_missing")
    elif profile.engine.digest not in checks.engines:
        problems.append("engine_not_registered")
    if profile.input_contract is None or profile.output_contract is None:
        problems.append("contracts_missing")
    if not set(profile.tools) <= checks.tools:
        problems.append("tool_not_registered")
    if not profile.datasets:
        problems.append("datasets_not_stated")
    for need in profile.datasets:
        found = checks.dataset(need) if checks.dataset else ["dataset_check_unavailable"]
        problems += found[:1]
    problems += _evaluation_problems(profile, now)
    for name in profile.dependencies:
        other = profiles.get(name)
        if name in seen or name == profile.model_id:
            problems.append("dependency_cycle")
        elif other is None:
            problems.append("dependency_unknown")
        elif _eligibility(other, catalogue, checks, now, profiles, seen | {profile.model_id}):
            problems.append("dependency_ineligible")
    return list(dict.fromkeys(problems))


def _evaluation_problems(profile: SpecialistProfile, now: str) -> list[str]:
    if not profile.evaluations:
        return ["evaluation_not_defined"]
    problems = []
    insiders = {profile.author.casefold(), profile.owner.casefold()}
    for need in profile.evaluations:
        if need.receipt_digest is None or need.evaluator is None or need.expires_at is None:
            problems.append("evaluation_missing")
        elif not need.bound:
            problems.append("evaluation_unbound")
        elif need.verdict != "passed":
            problems.append("evaluation_not_passed")
        elif need.evaluator.casefold() in insiders:
            problems.append("evaluation_not_independent")
        elif need.integration is Integration.MOCK:
            problems.append("evaluation_is_mock")
        elif need.expires_at <= now:
            problems.append("evaluation_expired")
    return problems

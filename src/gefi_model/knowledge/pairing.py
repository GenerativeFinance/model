"""Whether an input could already have shown the target that it is judged by (issue #133).

The same observation can arrive under another source, dataset, field or entity name, or inside derived data. This module
compares observations by their approved lineage, so it finds them under any name. What nobody has stated is
`unverified`, which is never usable. A refusal raises, and names neither a value nor a source.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any, ClassVar, Literal, NamedTuple

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Contract, Count, Digest, Identifier, Integration, Timestamp, inconsistent
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.policy import Refused, require
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.tabular import DatedView, Observation, TableRule, available_at, rows_digest, select

RULES: Literal["pair-rules-1"] = "pair-rules-1"
DEEPEST = 32
Totals = set[tuple[str, tuple[str, ...]]]
"""Metric of a total, and the metrics of its parts."""


class Cell(NamedTuple):
    """One observation, whatever a file calls it."""

    family: str
    scheme: str
    entity: str
    metric: str
    period: str


class PairDecision(Contract):
    """A decision on one input and one target. It holds digests and counts, and no value or source name."""

    CONTRACT: ClassVar[str] = "gefi.model.pair-decision.v1"
    contract: Literal["gefi.model.pair-decision.v1"] = "gefi.model.pair-decision.v1"

    rules: Literal["pair-rules-1"] = RULES
    tenant: Identifier
    standing: Literal["verified", "unverified"]
    reasons: tuple[Identifier, ...]
    input_view: Digest
    target_view: Digest
    input_sha256: Digest
    target_sha256: Digest
    input_cutoff: Timestamp
    target_cutoff: Timestamp
    purposes: tuple[Identifier, Identifier] = Field(description="Of the input and of the target.")
    uses: tuple[DataUse, DataUse]
    permission_digest: Digest = Field(description="All rights of every source behind both views, origins included.")
    lineage_digest: Digest = Field(description="Every approved statement that was used, with its revision.")
    corrections: Count = Field(description="Later versions of the values in both views and in their origins.")
    corrections_digest: Digest
    compared: dict[Literal["input", "target", "lookups"], Count]
    integration: Integration

    @model_validator(mode="after")
    def _reasoned(self) -> PairDecision:
        if (self.standing == "verified") == bool(self.reasons):
            raise inconsistent("exactly an unverified pair has reasons")
        return self


@dataclass
class _Trace:
    """What can be seen through one view: its own observations, and those of the views it was made from."""

    own: set[Cell] = field(default_factory=set)
    behind: set[Cell] = field(default_factory=set)
    records: dict[tuple[str, ...], set[tuple[str, Cell | None]]] = field(default_factory=lambda: defaultdict(set))
    totals: Totals = field(default_factory=set)
    gaps: set[str] = field(default_factory=set)
    statements: dict[tuple[str, str], Any] = field(default_factory=dict)
    permissions: dict[str, str] = field(default_factory=dict)
    later: set[tuple[str, ...]] = field(default_factory=set)

    @property
    def cells(self) -> set[Cell]:
        return self.own | self.behind

    def include(self, other: _Trace) -> None:
        self.behind |= other.cells
        self.totals |= other.totals
        self.gaps |= other.gaps
        self.later |= other.later
        self.statements.update(other.statements)
        self.permissions.update(other.permissions)
        for record, holders in other.records.items():
            self.records[record] |= holders


class Pairing:
    def __init__(self, data: DatasetStore) -> None:
        self.data = data

    def decide(self, access: Access, input_id: str, target_id: str) -> PairDecision:
        """Refuse a pair that leaks. Otherwise say whether the lineage proves that it does not."""
        for _ in range(3):
            now = self.data.now
            before = self._revision()
            next_change = next((stamp for stamp in self.data.changes() if stamp > now), None)
            found = self._decide(access, input_id, target_id)
            later = self.data.now
            if self._revision() == before and now <= later and (next_change is None or later < next_change):
                return found
        raise Refused("pair_changed_meanwhile")

    def confirm(self, access: Access, decision: PairDecision) -> None:
        """Before each use. Any correction, withdrawal, right or lineage that changed since needs a new decision."""
        require(decision.tenant == access.tenant, "view_unknown")
        require(self.decide(access, decision.input_view, decision.target_view) == decision, "pair_changed")
        require(decision.standing == "verified", "pair_unverified")

    def review(self, access: Access, bindings: Iterable[tuple[str, str, str]]) -> list[dict[str, str]]:
        """For bindings from before this module, what the present rules say. It changes nothing.

        An old binding never becomes a decision. It proves only that the two views once passed the weaker check.
        """
        found = []
        for input_id, target_id, binding in bindings:
            try:
                now = self.decide(access, input_id, target_id)
                old = {"input": input_id, "target": target_id, "target_vintage": now.target_cutoff}
                known = "reproduced" if digest(old) == binding else "not_reproduced"
                result = {"binding": known, "now": now.standing, "reason": next(iter(now.reasons), "")}
            except GefiModelError as problem:
                result = {"binding": "not_checked", "now": "refused", "reason": problem.code}
            found.append({"pair": digest([input_id, target_id]), "was": "unverified", **result})
        return found

    def _revision(self) -> tuple[str, str]:
        return self.data.audit_head(), self.data.research.revision()

    def _decide(self, access: Access, input_id: str, target_id: str) -> PairDecision:
        given, given_use = self.data.view(access, input_id)
        target, target_use = self.data.view(access, target_id)
        require((given.request.role, target.request.role) == ("input", "target"), "roles_wrong")
        for view_id, body in ((input_id, given), (target_id, target)):
            problems = self.data.problems(access, view_id)
            if problems:
                raise Refused(problems[0])
            self.data.cleared(access, body.dataset_id, body.request.fields)
        require(target.request.cutoff > given.request.cutoff, "target_not_later")
        judged = self.data.terms(target.dataset_id)
        require(judged is None or judged.kind != "scenario_assumptions", "target_is_an_assumption")
        if given.dataset_id == target.dataset_id:
            # Within one dataset the names already mean the same, so no statement is needed to refuse.
            wanted = (
                (getattr(given.request, n), getattr(target.request, n)) for n in ("entities", "fields", "periods")
            )
            require(not all(set(a) & set(b) for a, b in wanted), "target_in_input")
        done: dict[str, _Trace] = {}
        seen, judge = self._trace(access, input_id, (), done), self._trace(access, target_id, (), done)
        gaps = seen.gaps | judge.gaps
        require(not judge.own & seen.cells, "target_in_input")
        known = _derivable(seen.cells, seen.totals | judge.totals)
        require(not judge.own & known, "target_derivable")
        if judge.behind:
            # A derived target is known to whoever knows all that it was made from.
            require(not judge.behind <= known, "target_derivable")
            if judge.behind & known:
                gaps.add("target_origin_in_input")
        if {_anywhere(c) for c in judge.cells} & _across_families(seen.cells, seen.totals | judge.totals):
            # Two sources may report the same item differently, so this is no proof. It is no reason for trust either.
            gaps.add("derivable_across_families")
        families = {(c.family, c.scheme) for c in seen.cells | judge.cells}
        if len({family for family, _ in families}) != len(families):
            gaps.add("entity_scheme_differs")
        for record, holders in judge.records.items():
            # The same record under two identities is a copy that nobody has stated, or a wrong statement.
            others = seen.records.get(record, set())
            if any(a[0] != b[0] and (a[1] is None or a[1] != b[1]) for a in holders for b in others):
                gaps.add("copy_not_stated")
                break
        statements = {**seen.statements, **judge.statements}
        rights = {**seen.permissions, **judge.permissions}
        later = seen.later | judge.later
        return PairDecision(
            tenant=access.tenant,
            standing="unverified" if gaps else "verified",
            reasons=tuple(sorted(gaps)),
            input_view=input_id,
            target_view=target_id,
            input_sha256=given.view_sha256,
            target_sha256=target.view_sha256,
            input_cutoff=given.request.cutoff,
            target_cutoff=target.request.cutoff,
            purposes=(given.request.purpose, target.request.purpose),
            uses=(given_use, target_use),
            permission_digest=digest([list(item) for item in sorted(rights.items())]),
            lineage_digest=digest([[*key, statements[key]] for key in sorted(statements)]),
            corrections=len(later),
            corrections_digest=digest([list(item) for item in sorted(later)]),
            compared={
                "input": len(seen.cells),
                "target": len(judge.cells),
                "lookups": len(judge.cells) + len(judge.records),
            },
            integration=self.data.integration,
        )

    def _trace(self, access: Access, view_id: str, path: tuple[str, ...], done: dict[str, _Trace]) -> _Trace:
        if view_id in done:
            return done[view_id]
        found = _Trace()
        if view_id in path or len(path) >= DEEPEST:
            found.gaps.add("lineage_cycle" if view_id in path else "lineage_too_deep")
            return found
        body, _ = self.data.view(access, view_id)
        deliveries = [self.data.delivery(d) for d in body.deliveries]
        rows, _, _ = select(deliveries, body.request)
        require(rows_digest(rows) == body.view_sha256, "view_not_reproduced")
        found.permissions[view_id] = self.data.permissions(body.deliveries)
        meaning = self.data.lineage(access.tenant, "dataset", body.dataset_id)
        found.statements["dataset", body.dataset_id] = _stated(meaning)
        if meaning is None:
            found.gaps.add("mapping_missing")
        chosen = {_same_row(row) for row in rows}
        families: dict[tuple[str | None, ...], set[str]] = defaultdict(set)
        for delivery in deliveries:
            source = self.data.row("SELECT source_id FROM deliveries WHERE id = ?", delivery.delivery_id)["source_id"]
            stated = self.data.lineage(access.tenant, "source", source)
            found.statements["source", source] = _stated(stated)
            origins = self.data.origins(delivery.delivery_id)
            if stated is None:
                found.gaps.add("family_missing")
            elif (stated[1].origin == "derived") != bool(origins):
                found.gaps.add("origin_missing" if not origins else "origin_not_stated")
            for origin in origins:
                found.include(self._trace(access, origin, (*path, view_id), done))
            for row in delivery.rows if stated else ():
                if _same_row(row) in chosen:
                    families[_same_row(row)].add(stated[1].family)  # type: ignore[index]
        self._identify(found, body, rows, families, meaning[1] if meaning else None)
        self._corrected(found, access, body, {row.key for row in rows})
        done[view_id] = found
        return found

    def _identify(
        self,
        found: _Trace,
        body: DatedView,
        rows: tuple[Observation, ...],
        families: dict[tuple[str | None, ...], set[str]],
        meaning: Any,
    ) -> None:
        for row in rows:
            cells: list[Cell | None] = []
            if meaning:
                metric, name = meaning.metrics[row.field], meaning.entities.get(row.entity)
                if name is None:  # Nobody has said who this is. A later delivery can bring a name that is an alias.
                    found.gaps.add("entity_not_stated")
                    name = row.entity
                for family in families[_same_row(row)]:
                    cells.append(Cell(family, meaning.entity_scheme, name, metric, row.period))
            found.own.update(c for c in cells if c)
            found.records[_record(row)].update((body.dataset_id, c) for c in cells or [None])
        if meaning:
            stored = self.data.row("SELECT rule FROM datasets WHERE id = ?", body.dataset_id)["rule"]
            for total in TableRule.model_validate_json(stored).totals:
                parts = tuple(sorted(meaning.metrics[p] for p in total.parts))
                found.totals.add((meaning.metrics[total.total], parts))

    def _corrected(self, found: _Trace, access: Access, body: DatedView, keys: set[tuple[str, str, str]]) -> None:
        """Later versions of the same values. They change no vintage, but a decision must not outlive them unseen."""
        admitted = self.data.db.execute(
            "SELECT id FROM deliveries WHERE dataset = ? AND state = 'admitted' AND rows IS NOT NULL",
            (body.dataset_id,),
        ).fetchall()
        for item in admitted:
            delivery = self.data.delivery(item["id"])
            for row in delivery.rows:
                if (
                    row.key in keys
                    and available_at(row, delivery.available_from, body.request.basis) > body.request.cutoff
                ):
                    found.later.add((body.dataset_id, *row.key, row.known_at, delivery.delivery_id))


def _stated(statement: tuple[int, Any] | None) -> list[Any] | None:
    return [statement[0], digest(statement[1].model_dump(mode="json"))] if statement else None


def _same_row(row: Observation) -> tuple[str | None, ...]:
    return (*row.key, row.known_at, row.value)


def _record(row: Observation) -> tuple[str, ...]:
    """A record as its publisher made it, without the names that a copy may change."""
    value = "" if row.value is None else str(Decimal(row.value).normalize())
    return (row.record_id, row.period, value, row.known_at)


def _anywhere(cell: Cell) -> tuple[str, str, str, str]:
    return cell.scheme, cell.entity, cell.metric, cell.period


def _across_families(cells: set[Cell], totals: Totals) -> set[tuple[str, str, str, str]]:
    """What follows only when the parts of a total are taken from several families."""
    merged = {Cell("", *_anywhere(c)) for c in cells}
    return {_anywhere(c) for c in _derivable(merged, totals) - merged}


def _derivable(cells: set[Cell], totals: Totals) -> set[Cell]:
    """Add everything that the totals fix once these values are known, also by a combination of several totals."""
    if not totals:
        return cells
    groups: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for c in cells:
        groups[c.family, c.scheme, c.entity, c.period].add(c.metric)
    solved = {known: _solve(known, totals) for known in {frozenset(metrics) for metrics in groups.values()}}
    return {Cell(f, s, e, m, p) for (f, s, e, p), metrics in groups.items() for m in solved[frozenset(metrics)]}


def _solve(known: frozenset[str], totals: Totals) -> frozenset[str]:
    """Each total is one equation between its unknown metrics. A metric is fixed when an equation is left with it alone.

    The equations are reduced as far as they go. The values play no part, so this is the same for every entity.
    """
    reduced: dict[str, dict[str, Fraction]] = {}
    for total, parts in sorted(totals):
        row: dict[str, Fraction] = defaultdict(Fraction)
        row[total] -= 1
        for part in parts:
            row[part] += 1
        row = {name: factor for name, factor in row.items() if factor and name not in known}
        for pivot, other in reduced.items():
            if pivot in row:
                row = _minus(row, other, row[pivot])
        if not row:
            continue
        pivot = min(row)
        row = {name: factor / row[pivot] for name, factor in row.items()}
        reduced = {p: _minus(other, row, other[pivot]) if pivot in other else other for p, other in reduced.items()}
        reduced[pivot] = row
    return known | {pivot for pivot, row in reduced.items() if len(row) == 1}


def _minus(row: dict[str, Fraction], other: dict[str, Fraction], times: Fraction) -> dict[str, Fraction]:
    left = {name: row.get(name, Fraction(0)) - times * other.get(name, Fraction(0)) for name in row.keys() | other}
    return {name: factor for name, factor in left.items() if factor}

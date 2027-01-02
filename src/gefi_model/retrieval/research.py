"""Find dated research, compare what sources say, and write a cited brief or abstain (#38, retrieval side).

The library is filled by whoever admits sources (Session 5, #35). Nothing here decides rights. A section can be found
only when its workspace, right to read, date and withdrawal allow it, and that is decided before any text is compared,
so a hidden source changes neither ranking nor counts.

A brief keeps apart what a source says, what a recorded run computed, and what is open. Source statements are exact
quotes with a locator. Every number of a run names its run and field. Nothing is computed, paraphrased or recommended.
`verify` reads everything again when the brief is shown, because a source may have been withdrawn since.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any, Literal

from gefi_model.adapters.repo.extract import markdown_sections
from gefi_model.adapters.repo.query import terms
from gefi_model.canonical import digest
from gefi_model.contracts.common import parse_timestamp
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.search import stem
from gefi_model.retrieval.terminology import (
    ASKS_AMOUNT,
    ASKS_FORMULA,
    CONCEPTS,
    FILLER,
    FORMULA_WORDS,
    NAMES_FORMULA,
    common_unit,
    concepts,
    formula_lines,
    greek,
    is_concept,
    read,
    states_amount,
)
from gefi_model.retrieval.untrusted import suspicion

SHARED = "shared"
MIN_COVERAGE = 0.6
RELATIONS = ("supersedes", "contradicts", "supports", "extends")
OVERDUE = 0.8
"""A source past its review date ranks as if it matched this much. It stays findable and is marked."""
FORMULA_FIRST = 1.5
_AMOUNT = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?")
_MODEL = re.compile(r"\bGF-M[0-9]+\b", re.IGNORECASE)


Admission = Callable[[str, str], Mapping[str, Any]]
"""(source_id, revision) -> the current terms of the owner of the sources: `sha256`, `known_at`, `fresh_until`,
`read_until`, `withdrawn_at` and `problems`. Session 5 answers this with `release_terms`. It raises for a source it
does not hold. The library asks again each time a brief is made or shown."""


class ResearchError(GefiModelError):
    """A library, run or brief that contradicts itself."""


@dataclass(frozen=True)
class Measurement:
    """One figure that a source reports, with the line it stands on. Two sources conflict only on equal terms."""

    subject: str
    metric: str
    period: str
    unit: str
    value: str
    line: int


@dataclass(frozen=True)
class Revision:
    source_id: str
    revision: str
    title: str
    workspace: str
    system: Literal["drive", "git", "web", "register", "fixture"]
    text: str
    sha256: str
    known_at: str
    fresh_until: str
    read_until: str | None
    """Until when somebody with authority allowed reading. None: no such decision, so it cannot be found."""
    withdrawn_at: str | None = None
    models: tuple[str, ...] = ()
    measurements: tuple[Measurement, ...] = ()


@dataclass(frozen=True)
class Relation:
    kind: str
    source: str
    target: str


@dataclass(frozen=True)
class Run:
    """A recorded calculation. `accepted` means that the owner of the engine accepted this run, not that it is true."""

    run_id: str
    workspace: str
    model_id: str
    model_version: str
    state: Literal["accepted", "provisional", "failed", "recalled"]
    known_at: str
    fields: Mapping[str, Mapping[str, str]]

    @property
    def sha256(self) -> str:
        return digest({**self.__dict__, "fields": {k: dict(v) for k, v in self.fields.items()}})


@dataclass(frozen=True)
class Scope:
    workspace: str
    as_of: str
    """What was known at this time. Later research is not used."""
    now: str
    """When the question is asked. Withdrawals and rights count at this time, also for an older `as_of`."""

    def __post_init__(self) -> None:
        if parse_timestamp(self.as_of) > parse_timestamp(self.now):
            raise ResearchError("scope_in_the_future", self.as_of)


@dataclass(frozen=True)
class Section:
    revision: Revision
    heading: str
    start: int
    end: int

    @property
    def text(self) -> str:
        return "\n".join(self.revision.text.split("\n")[self.start - 1 : self.end])

    @property
    def key(self) -> tuple[str, str, int]:
        return self.revision.source_id, self.revision.revision, self.start

    def locator(self, line: int) -> dict[str, Any]:
        r = self.revision
        return {
            "source_id": r.source_id, "revision": r.revision, "source_sha256": r.sha256, "section": self.heading,
            "section_lines": [self.start, self.end], "line": line,
        }  # fmt: skip


@dataclass(frozen=True)
class Hit:
    section: Section
    score: float
    coverage: float
    why: str


@dataclass
class Seen:
    """What one scope may use, and what it may be told is missing."""

    revisions: dict[str, Revision] = field(default_factory=dict)
    withdrawn: list[Revision] = field(default_factory=list)
    refused: list[tuple[Revision, str]] = field(default_factory=list)
    """Revisions that the owner does not allow any more, with the reason."""
    older: Counter[str] = field(default_factory=Counter)
    newer: set[str] = field(default_factory=set)


class Library:
    def __init__(
        self,
        revisions: Iterable[Revision],
        relations: Iterable[Relation] = (),
        runs: Iterable[Run] = (),
        admission: Admission | None = None,
    ):
        self.admission = admission
        self.revisions, self.relations, self.runs = tuple(revisions), tuple(relations), tuple(runs)
        keys = [(r.source_id, r.revision) for r in self.revisions]
        if len(set(keys)) != len(keys) or len({r.run_id for r in self.runs}) != len(self.runs):
            raise ResearchError("library_duplicate_id", "two revisions or runs share an id")
        known = {r.source_id for r in self.revisions}
        for r in self.revisions:
            if hashlib.sha256(r.text.encode()).hexdigest() != r.sha256:
                raise ResearchError("source_digest_mismatch", f"{r.source_id}@{r.revision}")
            for stamp in (r.known_at, r.fresh_until, r.read_until, r.withdrawn_at):
                if stamp is not None:
                    parse_timestamp(stamp)
            lines = r.text.split("\n")
            for m in r.measurements:
                # A figure that is not on its line would be attributed to a source that never gave it.
                if not 1 <= m.line <= len(lines) or m.value not in _amounts(lines[m.line - 1]):
                    raise ResearchError("measurement_not_in_source", f"{r.source_id}@{r.revision}:{m.line}")
        for link in self.relations:
            if link.kind not in RELATIONS or link.source not in known or link.target not in known:
                raise ResearchError("relation_unknown", f"{link.source} {link.kind} {link.target}")
        self._replaced = sorted({(r.source, r.target) for r in self.relations if r.kind == "supersedes"})
        self._ranked: dict[tuple[tuple[str, str], ...], _Ranking] = {}
        self._indexed: tuple[tuple[Revision, ...], dict[str, list[Revision]]] = ((), {})

    def _snapshot(self, source_ids: Collection[str] | None) -> Iterable[Revision]:
        revisions = self.revisions
        indexed, by_source = self._indexed
        if indexed is not revisions:
            by_source = {}
            for revision in revisions:
                by_source.setdefault(revision.source_id, []).append(revision)
            self._ranked.clear()
            self._indexed = revisions, by_source
        if source_ids is None:
            return revisions
        return (revision for source in set(source_ids) for revision in by_source.get(source, ()))

    @classmethod
    def load(cls, document: Mapping[str, Any]) -> Library:
        try:
            if document["contract"] != "gefi.model.research-library.draft":
                raise ResearchError("library_unknown_contract", str(document["contract"])[:80])
            return cls(
                (
                    Revision(
                        **{
                            **r,
                            "models": tuple(r.get("models", ())),
                            "measurements": tuple(Measurement(**m) for m in r.get("measurements", ())),
                        }
                    )
                    for r in document["revisions"]
                ),
                (Relation(**r) for r in document.get("relations", ())),
                (Run(**r) for r in document.get("runs", ())),
            )
        except (KeyError, TypeError, AttributeError) as error:
            raise ResearchError("library_malformed", type(error).__name__) from error

    @classmethod
    def admitted(
        cls,
        items: Iterable[Mapping[str, Any]],
        admission: Admission,
        *,
        relations: Iterable[Relation] = (),
        runs: Iterable[Run] = (),
    ) -> tuple[Library, list[dict[str, Any]]]:
        """A library of what the owner of the sources admits now, and the refused revisions with their reasons.

        Each item gives `source_id`, `revision`, `title`, `system`, `text` and `workspace`, and may give `models` and
        `measurements`. Dates and rights come from the owner only. `workspace` has to be named by the caller, because
        the owner records none: a source without one is refused and not taken for a shared one.
        """
        kept, refused = [], []
        for item in items:
            who = {"source_id": item["source_id"], "revision": item["revision"]}
            row, problems = _ask(admission, item["source_id"], item["revision"])
            if row is not None and row["sha256"] != hashlib.sha256(str(item["text"]).encode()).hexdigest():
                problems = [*problems, "source_digest_mismatch"]
            if not item.get("workspace"):
                problems = [*problems, "workspace_not_named"]
            if row is None or problems:
                refused.append({**who, "problems": sorted(set(problems))})
                continue
            terms_now = {k: row[k] for k in ("sha256", "known_at", "fresh_until", "read_until", "withdrawn_at")}
            kept.append(
                Revision(
                    **who, title=item["title"], workspace=item["workspace"], system=item["system"], text=item["text"],
                    models=tuple(item.get("models", ())),
                    measurements=tuple(Measurement(**m) for m in item.get("measurements", ())), **terms_now,
                )
            )  # fmt: skip
        held = {r.source_id for r in kept}
        links = [link for link in relations if link.source in held and link.target in held]
        return cls(kept, links, runs, admission), refused

    def _still(self, r: Revision, now: str) -> str | None:
        """Why the owner no longer allows this revision, asked again now. None: it still does."""
        if self.admission is None:
            return None
        row, problems = _ask(self.admission, r.source_id, r.revision)
        if row is None or problems:
            return problems[0]
        if row["sha256"] != r.sha256:
            return "source_digest_mismatch"
        if (row["known_at"], row["fresh_until"]) != (r.known_at, r.fresh_until):
            return "source_terms_changed"
        if row["withdrawn_at"] is not None and parse_timestamp(row["withdrawn_at"]) <= parse_timestamp(now):
            return "source_withdrawn"
        if row["read_until"] is None or parse_timestamp(row["read_until"]) <= parse_timestamp(now):
            return "right_to_read_ended"
        return None

    # -- what may be seen ------------------------------------------------------------------------------------------

    def visible(self, scope: Scope, *, source_ids: Collection[str] | None = None) -> Seen:
        """The newest revision of each source that was known then, if it may be read now.

        Every reader starts here, so the owner is asked here. A source that is refused ranks nothing, takes no part in
        a conflict, replaces nothing and supports no quote.
        """
        seen, as_of, now = Seen(), parse_timestamp(scope.as_of), parse_timestamp(scope.now)
        by_source: dict[str, list[Revision]] = {}
        for r in self._snapshot(source_ids):
            if r.workspace not in (scope.workspace, SHARED):
                continue
            known = parse_timestamp(r.known_at)
            if known <= as_of:
                by_source.setdefault(r.source_id, []).append(r)
            elif known <= now and r.read_until is not None and parse_timestamp(r.read_until) > now:
                withdrawn = r.withdrawn_at is not None and parse_timestamp(r.withdrawn_at) <= now
                if not withdrawn and self._still(r, scope.now) is None:
                    seen.newer.add(r.source_id)
        for name, rows in sorted(by_source.items()):
            rows.sort(key=lambda r: (parse_timestamp(r.known_at), r.revision))
            newest = rows[-1]
            # An older revision never stands in for a withdrawn one: it holds what was withdrawn or corrected.
            if newest.withdrawn_at is not None and parse_timestamp(newest.withdrawn_at) <= now:
                seen.withdrawn.append(newest)
                continue
            if newest.read_until is None or parse_timestamp(newest.read_until) <= now:
                seen.refused.append((newest, "right_to_read_ended"))
                continue
            if reason := self._still(newest, scope.now):
                seen.refused.append((newest, reason))
                continue
            seen.revisions[name] = newest
            seen.older[name] = sum(
                row.read_until is not None
                and parse_timestamp(row.read_until) > now
                and (row.withdrawn_at is None or parse_timestamp(row.withdrawn_at) > now)
                and self._still(row, scope.now) is None
                for row in rows[:-1]
            )
        denied = {(row.source_id, row.revision) for row in seen.withdrawn}
        denied.update((row.source_id, row.revision) for row, _ in seen.refused)
        if denied:
            for key in list(self._ranked):
                if not denied.isdisjoint(key):
                    self._ranked.pop(key, None)
        return seen

    def history(self, source_id: str, scope: Scope) -> dict[str, Any]:
        """What changed between the revisions of one source that this reader may see. Figures are quoted, not judged."""
        if source_id not in self.visible(scope).revisions:
            raise ResearchError("source_not_available", source_id)
        as_of, now = parse_timestamp(scope.as_of), parse_timestamp(scope.now)
        rows = [
            r
            for r in self.revisions
            if r.source_id == source_id
            and r.workspace in (scope.workspace, SHARED)
            and parse_timestamp(r.known_at) <= as_of
            and r.read_until is not None
            and parse_timestamp(r.read_until) > now
            and (r.withdrawn_at is None or parse_timestamp(r.withdrawn_at) > now)
            and self._still(r, scope.now) is None
        ]
        rows.sort(key=lambda r: (parse_timestamp(r.known_at), r.revision))
        steps = []
        for old, new in pairwise(rows):
            before, after = (
                {s.name: hashlib.sha256(Section(r, s.name, s.start, s.end).text.strip().encode()).hexdigest()
                 for s in markdown_sections(r.text)}
                for r in (old, new)
            )  # fmt: skip
            values = [{_terms_of(m): (common_unit(m.value, m.unit), m) for m in r.measurements} for r in (old, new)]
            steps.append(
                {
                    "from": old.revision, "to": new.revision, "known_at": new.known_at,
                    "sections_added": sorted(set(after) - set(before)),
                    "sections_removed": sorted(set(before) - set(after)),
                    "sections_changed": sorted(k for k in set(before) & set(after) if before[k] != after[k]),
                    "figures_changed": [
                        {"subject": k[0], "metric": k[1], "period": k[2],
                         "from": f"{values[0][k][1].value} {values[0][k][1].unit}",
                         "to": f"{values[1][k][1].value} {values[1][k][1].unit}"}
                        for k in sorted(set(values[0]) & set(values[1]))
                        if values[0][k][0] != values[1][k][0]
                    ],
                }
            )  # fmt: skip
        return {"source_id": source_id, "revisions": [r.revision for r in rows], "changes": steps}

    # -- search ----------------------------------------------------------------------------------------------------

    def search(self, question: str, scope: Scope, limit: int = 5, *, expand: bool = True) -> list[Hit]:
        """BM25 over visible sections. `expand` adds the best section of each source related to a hit."""
        return self._ranking(self.visible(scope).revisions.values()).find(question, limit, expand, scope.now)

    def _ranking(self, revisions: Iterable[Revision]) -> _Ranking:
        rows = sorted(revisions, key=lambda r: r.source_id)
        key = tuple((r.source_id, r.revision) for r in rows)
        if key not in self._ranked:
            if len(self._ranked) >= 8:
                self._ranked.pop(next(iter(self._ranked)))
            self._ranked[key] = _Ranking(rows, self.relations)
        return self._ranked[key]

    # -- brief -----------------------------------------------------------------------------------------------------

    def brief(self, question: str, scope: Scope, limit: int = 5, *, expand: bool = True) -> dict[str, Any]:
        seen = self.visible(scope)
        hits = self._ranking(seen.revisions.values()).find(question, limit, expand, scope.now)
        statements, excluded, limitations = [], [], []
        used: list[Hit] = []
        texts: dict[str, str] = {}
        for hit in hits:
            r = hit.section.revision
            if reason := suspicion("\n".join((r.title, hit.section.heading, hit.section.text))):
                excluded.append({"source_id": r.source_id, "revision": r.revision, "reason": reason})
                continue
            line, quote = _quote(hit.section, question)
            formulas = _formulas(hit.section) if ASKS_FORMULA.search(question) else []
            stale = parse_timestamp(r.fresh_until) <= parse_timestamp(scope.now)
            statements.append(
                {
                    "kind": "source_statement", "title": r.title, "quote": quote, "citation": hit.section.locator(line),
                    "known_at": r.known_at, "fresh": not stale, "found_by": hit.why, "models": list(r.models),
                }
            )  # fmt: skip
            if by := self._replacements(r.source_id, seen):
                statements[-1]["replaced_by"] = by
            if formulas:
                statements[-1]["formulas"] = formulas
            same = hashlib.sha256(" ".join(hit.section.text.split("\n", 1)[-1].split()).encode()).hexdigest()
            if (first := texts.setdefault(same, r.source_id)) != r.source_id:
                statements[-1]["same_text_as"] = first
                limitations.append(f"{r.source_id} repeats {first} word for word and is no second support for it.")
            used.append(hit)
            if r.source_id in seen.newer:
                limitations.append(f"{r.source_id} has a newer revision since {scope.as_of}, not used.")
            if stale:
                limitations.append(f"{r.source_id} was to be reviewed by {r.fresh_until}.")
            if seen.older[r.source_id]:
                limitations.append(f"{r.source_id} replaces {seen.older[r.source_id]} older revision(s), not used.")
        values = self._values(question, scope, used)
        conflicts, replaced = self._conflicts([h.section for h in used], seen)
        limitations += [f"{a} replaces {b}, so its different figure is no open conflict." for a, b in replaced]
        failure = None
        if not statements and not values:
            code = "only_untrusted_text" if excluded else "no_supporting_source"
            failure = {"code": code, "message": "No source that may be used supports an answer."}
        elif not statements:
            limitations.append("No research source supports or explains the run values.")
        if statements and not values:
            limitations.append("No recorded run is linked. Figures in quotes are claims of their sources.")
        if excluded:
            limitations.append(f"{len(excluded)} matching section(s) seem to instruct the reader and are not repeated.")
        body = {
            "contract": "gefi.model.analyst-brief.draft",
            "question": question,
            "workspace": scope.workspace,
            "as_of": scope.as_of,
            "status": "abstained" if failure else "answered",
            "failure": failure,
            "source_statements": statements,
            "run_values": values,
            "conflicts": conflicts,
            "open_questions": [
                f"Which value holds for {c['subject']}?"
                if c["basis"] == "different_values"
                else f"What do {c['subject']} disagree on, and which one holds?"
                for c in conflicts
            ],
            "excluded": excluded,
            "limitations": sorted(set(limitations)),
            "next_step": "investigation_only" if conflicts or failure else "none",
            "integration": "mock" if self._synthetic(used) else "integrated",
        }
        made = {**body, "brief_sha256": digest(body)}
        self.verify(made, scope)
        return made

    @staticmethod
    def _synthetic(used: list[Hit]) -> bool:
        return not used or any(h.section.revision.system == "fixture" for h in used)

    def _values(self, question: str, scope: Scope, used: list[Hit]) -> list[dict[str, Any]]:
        """Fields of recorded runs that the question names, for a model that the question or a cited source names."""
        asked = {stem(w) for w in terms(question)}
        models = {m for h in used for m in h.section.revision.models}
        out = []
        for run in sorted(self.runs, key=lambda r: r.run_id):
            if run.workspace != scope.workspace or run.state in ("failed", "recalled"):
                continue
            if parse_timestamp(run.known_at) > parse_timestamp(scope.as_of):
                continue
            name = {stem(w) for w in terms(run.model_id)}
            if run.model_id not in models and not name <= asked:
                continue
            for key, value in sorted(run.fields.items()):
                if {stem(w) for w in terms(key)} <= asked:
                    out.append(
                        {
                            "kind": "run_value", "run_id": run.run_id, "field": key, "value": value["value"],
                            "unit": value["unit"], "model_id": run.model_id, "model_version": run.model_version,
                            "state": run.state, "run_sha256": run.sha256,
                        }
                    )  # fmt: skip
        return out

    def _conflicts(self, used: list[Section], seen: Seen) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
        """Open conflicts, and pairs in which one source replaced the other. Figures are compared in one unit."""
        ids = {section.revision.source_id for section in used}
        safe_sources = {name: r for name, r in seen.revisions.items() if not suspicion(r.text)}
        out = [
            {
                "subject": f"{a} and {b}",
                "basis": "stated_contradiction",
                "positions": [{"source_id": a}, {"source_id": b}],
            }
            for a, b in sorted({(r.source, r.target) for r in self.relations if r.kind == "contradicts"})
            if (a in ids or b in ids) and a in safe_sources and b in safe_sources
        ]
        groups: dict[tuple[str, str, str, str], list[tuple[Revision, Measurement]]] = {}
        for r in safe_sources.values():
            for m in r.measurements:
                unit = common_unit(m.value, m.unit)[1]
                groups.setdefault((m.subject, m.metric, m.period, unit), []).append((r, m))
        edges = set(self._replaced)
        gone = {(a, b) for a, b in edges if a in safe_sources and b in safe_sources and (b, a) not in edges}
        replaced = []
        for (subject, metric, period, _), rows in sorted(groups.items()):
            cited = any(s.revision == r and s.start <= m.line <= s.end for s in used for r, m in rows)
            here = {r.source_id: common_unit(m.value, m.unit)[0] for r, m in rows}
            old = {(a, b) for a, b in gone if a in here and b in here}
            if cited:
                replaced += sorted((a, b) for a, b in old if here[a] != here[b])
            superseded = {b for _, b in old}
            safe = [(r, m) for r, m in rows if r.source_id not in superseded]
            if cited and len({common_unit(m.value, m.unit)[0] for _, m in safe}) > 1:
                out.append(
                    {
                        "subject": f"{metric} of {subject}, {period}", "basis": "different_values",
                        "positions": [
                            {
                                "source_id": r.source_id, "revision": r.revision, "line": m.line, "value": m.value,
                                "unit": m.unit, "known_at": r.known_at,
                            }
                            for r, m in safe
                        ],
                    }
                )  # fmt: skip
        return out, replaced

    def _replacements(self, source_id: str, seen: Seen) -> list[str]:
        return [
            a
            for a, b in self._replaced
            if b == source_id
            and a in seen.revisions
            and (b, a) not in self._replaced
            and not suspicion(seen.revisions[a].text)
        ]

    # -- verification ----------------------------------------------------------------------------------------------

    def verify(self, brief: Mapping[str, Any], scope: Scope) -> int:
        """Read every citation and run field again, for this reader and time. Returns how many were checked."""
        try:
            return self._verify(brief, scope)
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise ResearchError("brief_malformed", type(error).__name__) from error

    def _verify(self, brief: Mapping[str, Any], scope: Scope) -> int:
        body = {k: v for k, v in brief.items() if k != "brief_sha256"}
        if digest(body) != brief.get("brief_sha256"):
            raise ResearchError("brief_changed", "the brief is not the one that was made")
        if brief["workspace"] != scope.workspace:
            raise ResearchError("brief_other_workspace", "the brief belongs to another workspace")
        if parse_timestamp(brief["as_of"]) > parse_timestamp(scope.as_of):
            raise ResearchError("brief_after_cutoff", "the brief uses a later evidence cutoff")
        # The brief keeps its own date. Rights and withdrawals are judged now.
        seen, count = self.visible(replace(scope, as_of=brief["as_of"])), 0
        positions = [p for c in brief["conflicts"] for p in c["positions"]]
        for name, code in ((r.source_id, "source_withdrawn") for r in seen.withdrawn):
            if any(name == p["source_id"] for p in positions) or any(
                name == s["citation"]["source_id"] for s in brief["source_statements"]
            ):
                raise ResearchError(code, name)
        refused = {r.source_id: f"{r.source_id}: {reason}" for r, reason in seen.refused}
        used: list[Section] = []
        for item in brief["source_statements"]:
            where = item["citation"]
            r = seen.revisions.get(where["source_id"])
            if r is None or r.revision != where["revision"] or r.sha256 != where["source_sha256"]:
                raise ResearchError("citation_not_current", refused.get(where["source_id"], where["source_id"]))
            line = where["line"]
            lines = r.text.split("\n")
            if type(line) is not int or not 1 <= line <= len(lines):
                raise ResearchError("brief_malformed", "citation line")
            section = next(
                (Section(r, s.name, s.start, s.end) for s in markdown_sections(r.text) if s.start <= line <= s.end),
                None,
            )
            if section is None or section.locator(line) != where:
                raise ResearchError("citation_not_current", r.source_id)
            if not isinstance(item["quote"], str) or not item["quote"].strip() or item["quote"] not in lines[line - 1]:
                raise ResearchError("quote_not_in_source", where["source_id"])
            fresh = parse_timestamp(r.fresh_until) > parse_timestamp(scope.now)
            if (
                item["title"] != r.title
                or item["known_at"] != r.known_at
                or item["models"] != list(r.models)
                or item["fresh"] is not fresh
                or item.get("replaced_by", []) != self._replacements(r.source_id, seen)
                or suspicion("\n".join((r.title, section.heading, section.text)))
            ):
                raise ResearchError("citation_not_current", r.source_id)
            for formula in item.get("formulas", ()):
                if formula not in _formulas(section):
                    raise ResearchError("quote_not_in_source", where["source_id"])
            used.append(section)
            count += 1
        conflicts, _ = self._conflicts(used, seen)
        if conflicts != brief["conflicts"]:
            raise ResearchError("citation_not_current", "conflict evidence has changed")
        count += len(positions)
        runs = {r.run_id: r for r in self.runs if r.workspace == scope.workspace}
        for item in brief["run_values"]:
            run = runs.get(item["run_id"])
            if (
                run is None
                or run.state not in ("accepted", "provisional")
                or parse_timestamp(run.known_at) > parse_timestamp(brief["as_of"])
                or run.sha256 != item["run_sha256"]
            ):
                raise ResearchError("run_not_current", item["run_id"])
            stored = run.fields[item["field"]]
            if (stored["value"], stored["unit"], run.state, run.model_id, run.model_version) != (
                item["value"],
                item["unit"],
                item["state"],
                item["model_id"],
                item["model_version"],
            ):
                raise ResearchError("run_value_differs", f"{run.run_id}.{item['field']}")
            count += 1
        return count

    def check_draft(self, sentences: Iterable[Mapping[str, Any]], scope: Scope) -> list[dict[str, Any]]:
        """Problems of a text that a person or a model wrote. Each sentence names what it rests on.

        `{"text", "quote", "source_id", "revision"}` or `{"text", "run_id", "field"}`. The check is about form: exact
        quotes, the right source, and no amount that its support does not contain. It cannot judge meaning.
        """
        seen = self.visible(scope).revisions
        runs = {
            r.run_id: r
            for r in self.runs
            if r.workspace == scope.workspace
            and r.state in ("accepted", "provisional")
            and parse_timestamp(r.known_at) <= parse_timestamp(scope.as_of)
        }
        out = []
        for number, item in enumerate(sentences):
            text, support, code = str(item.get("text", "")), "", None
            if "run_id" in item:
                run = runs.get(str(item["run_id"]))
                value = run.fields.get(str(item.get("field"))) if run else None
                support = f"{value['value']} {value['unit']}" if value else ""
                code = None if value else "run_not_available"
            elif "source_id" in item:
                r, quote = seen.get(str(item["source_id"])), str(item.get("quote", ""))
                if r is None or r.revision != item.get("revision"):
                    code = "source_not_available"
                elif not quote.strip() or quote not in r.text:
                    others = [o.source_id for o in seen.values() if quote.strip() and quote in o.text]
                    code = "quote_misattributed" if others else "quote_not_in_source"
                elif suspicion(r.title) or not any(
                    not suspicion("\n".join((section.heading, section.text)))
                    for span in markdown_sections(r.text)
                    if quote in (section := Section(r, span.name, span.start, span.end)).text
                ):
                    code = "source_context_untrusted"
                support = quote
            else:
                code = "no_support_named"
            if code is None and suspicion(text):
                code = "instruction_like_text"
            if code is None and (extra := _numbers(text) - _numbers(support)):
                code = "amount_not_in_support:" + ",".join(str(n) for n in sorted(extra))
            if code:
                out.append({"sentence": number, "problem": code})
        return out


def _ask(admission: Admission, source_id: str, revision: str) -> tuple[Mapping[str, Any] | None, list[str]]:
    """The terms and their problems. An owner that does not know the source, or cannot answer, admits nothing."""
    try:
        row = admission(source_id, revision)
        problems = [str(p) for p in row["problems"]]
        if (row["source_id"], row["revision"]) != (source_id, revision):
            return None, ["terms_of_another_source"]
        if problems:
            return row, problems
        if not isinstance(row["sha256"], str):
            return None, ["terms_malformed"]
        for name in ("known_at", "fresh_until"):
            parse_timestamp(row[name])
        for name in ("withdrawn_at", "read_until"):
            if row[name] is not None:
                parse_timestamp(row[name])
        if row["read_until"] is None:
            problems = ["right_to_read_missing"]
        return row, problems
    except GefiModelError as error:
        return None, [error.code]
    except OSError:
        return None, ["source_terms_unavailable"]
    except (KeyError, TypeError, ValueError):
        return None, ["terms_malformed"]


def _terms_of(m: Measurement) -> tuple[str, str, str]:
    return m.subject, m.metric, m.period


def _words(text: str) -> list[str]:
    """Search words with financial names as one token each. A concept is never cut to its stem."""
    return [w if is_concept(w) else stem(w) for w in terms(read(text)) if w not in FILLER]


def _formulas(section: Section) -> list[dict[str, Any]]:
    lines = section.text.split("\n")
    return [{"line": section.start + n, "text": lines[n].strip()} for n in formula_lines(section.text)][:5]


def _amounts(text: str) -> list[str]:
    return [m.rstrip(",") for m in _AMOUNT.findall(text)]


def _number(value: str) -> str:
    """`1,200.50` and `1200.5` are one amount. Text comparison would call them a conflict."""
    whole, _, part = value.replace(",", "").lstrip("+").partition(".")
    part = part.rstrip("0")
    return f"{whole}.{part}" if part else whole


def _numbers(text: str) -> set[str]:
    return {_number(a) for a in _amounts(text)}


def _quote(section: Section, question: str) -> tuple[int, str]:
    """The line of the section that shares most words with the question, or its formula when one was asked for."""
    asked = set(_words(question))
    lines = section.text.split("\n")
    rows = [(n, line) for n, line in enumerate(lines) if re.search(r"\w", line) and not line.startswith("#")]
    rows = rows or [(0, lines[0])]
    if ASKS_FORMULA.search(question) and (math_at := set(formula_lines(section.text))):
        rows = [r for r in rows if r[0] in math_at]
    at, line = max(rows, key=lambda r: (len(asked & set(_words(r[1]))), -r[0]))
    return section.start + at, line.strip()[:600]


class _Ranking:
    """Term statistics of the visible sections only. Statistics over everything would reveal hidden text."""

    def __init__(self, revisions: list[Revision], relations: Iterable[Relation]) -> None:
        # A heading without text states nothing, so it can be no statement of a source.
        places = [Section(r, s.name, s.start, s.end) for r in revisions for s in markdown_sections(r.text)]
        self.sections = [p for p in places if re.search(r"(?m)^(?!\s*#).*\w", p.text)]
        self.math = {n for n, p in enumerate(self.sections) if formula_lines(p.text)}
        self.formula_keys = {self.sections[n].key for n in self.math}
        self.about: dict[str, set[int]] = {}
        self.models: dict[tuple[str, str, int], frozenset[str]] = {}
        self.words: list[Counter[str]] = []
        self.postings: dict[str, list[int]] = {}
        for number, section in enumerate(self.sections):
            r = section.revision
            self.models[section.key] = frozenset(
                match.upper() for match in _MODEL.findall(" ".join((r.title, section.text, *r.models)))
            )
            words = Counter(
                stem(w) for w in terms_all(greek(f"{r.title} {section.heading} {section.text} {' '.join(r.models)}"))
            )
            # A name counts as its words and as one token. A question asks for the token, so parts are no match.
            words.update(concepts(f"{r.title} {section.heading} {section.text}"))
            if number in self.math and len(named := set(concepts(r.text))) == 1:
                # A formula rarely repeats the name. A text about one thing leaves no doubt which it is.
                self.about.setdefault(named.pop(), set()).add(number)
            self.words.append(words)
            for word in words:
                self.postings.setdefault(word, []).append(number)
        self.sizes = [sum(w.values()) for w in self.words]
        self.mean = sum(self.sizes) / len(self.sizes) if self.sizes else 1.0
        self.related: dict[str, set[tuple[str, str]]] = {}
        for link in relations:
            self.related.setdefault(link.source, set()).add((link.target, link.kind))
            self.related.setdefault(link.target, set()).add((link.source, link.kind))

    def find(self, question: str, limit: int, expand: bool, now: str) -> list[Hit]:
        math_wanted = bool(ASKS_FORMULA.search(question))
        # "Formula" says which kind of section is wanted. A source need not contain the word.
        asked = list(dict.fromkeys(_words(FORMULA_WORDS.sub(" ", question) if math_wanted else question)))
        if not asked or not self.sections or limit < 1:
            return []
        total = len(self.sections)
        wanted = [w for w in asked if is_concept(w)]
        models = {match.upper() for match in _MODEL.findall(question)}
        amount = bool(ASKS_AMOUNT.search(question)) and not math_wanted
        # A word that no visible source uses weighs most: the question is then about something else.
        weight = {w: math.log(1 + (total - (n := len(self.postings.get(w, ()))) + 0.5) / (n + 0.5)) for w in asked}
        mass = sum(weight.values())
        scores: dict[int, float] = {}
        covered: dict[int, float] = {}
        for word in asked:
            for number in self.postings.get(word, ()):
                count = self.words[number][word]
                gain = weight[word] * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * self.sizes[number] / self.mean))
                scores[number] = scores.get(number, 0.0) + gain
                covered[number] = covered.get(number, 0.0) + weight[word]
        if math_wanted:
            for word in wanted:
                for n in self.about.get(word, set()) - set(self.postings.get(word, ())):
                    scores[n], covered[n] = scores.get(n, 0.0) + weight[word], covered.get(n, 0.0) + weight[word]
        for n in list(scores):
            # A text that never names the thing cannot answer for it, however many other words agree. Nor can a text
            # without a figure say how high something is.
            named = any(w in self.words[n] or (math_wanted and n in self.about.get(w, ())) for w in wanted)
            if (
                (wanted and not named)
                or (amount and not states_amount(self.sections[n].text))
                or (models and models.isdisjoint(self.models[self.sections[n].key]))
            ):
                del scores[n]
                continue
            if math_wanted and n in self.math:
                scores[n] *= FORMULA_FIRST
            if parse_timestamp(self.sections[n].revision.fresh_until) <= parse_timestamp(now):
                scores[n] *= OVERDUE
        ranked = sorted(scores, key=lambda n: (-scores[n], self.sections[n].key))
        hits = [
            Hit(self.sections[n], scores[n], covered[n] / mass, "text")
            for n in ranked
            if covered[n] / mass >= MIN_COVERAGE
        ]
        # "How is it computed" can be answered in words. Who asks for the formula gets one or no answer.
        if math_wanted and (NAMES_FORMULA.search(question) or any(h.section.key in self.formula_keys for h in hits)):
            hits = [h for h in hits if h.section.key in self.formula_keys]
            ranked = [n for n in ranked if n in self.math]
        hits = hits[:limit]
        if models and not models.issubset({m for h in hits for m in self.models[h.section.key]}):
            return []
        if not expand or not hits:
            return hits
        best: dict[str, int] = {}
        for n in ranked:
            best.setdefault(self.sections[n].revision.source_id, n)
        have = {h.section.revision.source_id for h in hits}
        more = []
        for hit in hits[:3]:
            for other, kind in sorted(self.related.get(hit.section.revision.source_id, ())):
                if other in best and other not in have:
                    have.add(other)
                    n = best[other]
                    more.append(Hit(self.sections[n], hit.score / 2, covered[n] / mass, f"relation:{kind}"))
        # A related source gets a place even when text matches fill the list: it may say the opposite.
        kept = hits[: max(1, limit - len(more))]
        fused = sorted([*kept, *more[: limit - len(kept)]], key=lambda h: (-h.score, h.section.key))
        if models and not models.issubset({m for h in fused for m in self.models[h.section.key]}):
            return hits
        return fused


def terms_all(text: str) -> list[str]:
    """Every occurrence of a search term. `terms` keeps one of each, which is right for a question only."""
    allowed = set(terms(text))
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w in allowed]


def model_links(brief: Mapping[str, Any], lookup: Callable[[str], Mapping[str, Any] | None]) -> list[dict[str, Any]]:
    """The financial models that the cited sources name, with what the repository holds for each.

    `lookup` returns the graph row of a model id, or None. That a source names a model does not say that the model
    implements it, so the two are only put side by side. `tested_versions` have a declaration that
    matches its digest and a passed experiment for that very version. That is no approval, and no file records one.
    """
    named: dict[str, list[str]] = {}
    words: dict[str, set[str]] = {}
    for item in brief["source_statements"]:
        for model in item["models"]:
            named.setdefault(model, []).append(item["citation"]["source_id"])
            text = f"{item['title']} {item['citation']['section']} {item['quote']}"
            words.setdefault(model, set()).update(CONCEPTS[c.removeprefix("concept")][-1] for c in concepts(text))
    out = []
    for model, cited in sorted(named.items()):
        row = lookup(model)
        found = [f"{c['path']}#{c['symbol']}" for c in row["calculations"] if c["found"]] if row else []
        out.append(
            {
                "model_id": model, "named_by": sorted(set(cited)), "relation": "named_by_source",
                "status": row["status"] if row else "not_in_repository",
                "missing": list(row["missing"]) if row else [],
                "calculations": found,
                "concepts": sorted(words[model]),
                "versions": [_version(c) for c in row.get("contracts", ())] if row else [],
                "tested_versions": [c["version"] for c in row.get("contracts", ()) if _tested(c)] if row else [],
                "input_data": row.get("data") if row else None,
                "limits": list(row.get("limits", ())) if row else [],
                "qualification": "no_record",
            }
        )  # fmt: skip
    return out


def _tested(contract: Mapping[str, Any]) -> bool:
    states = contract.get("states") or {}
    return (
        states.get("declared") == "verified" and states.get("experiment") == "passed" and not contract.get("problems")
    )


def _version(contract: Mapping[str, Any]) -> dict[str, Any]:
    return {k: contract.get(k) for k in ("version", "input", "output", "states", "problems")}


def render(library: Library, brief: Mapping[str, Any], scope: Scope) -> str:
    """Plain text for a person, after `verify`. Quotes stay marked as quotes."""
    library.verify(brief, scope)
    out = [f"Question: {brief['question']}", f"Known at {brief['as_of']}, workspace {brief['workspace']}"]
    if brief["failure"]:
        out.append(f"No answer: {brief['failure']['code']}. {brief['failure']['message']}")
    for n, s in enumerate(brief["source_statements"], 1):
        where = s["citation"]
        old = "" if s["fresh"] else " (review overdue)"
        place = f"{where['source_id']}@{where['revision']}, line {where['line']}"
        out.append(f'{n}. {s["title"]}{old} says: "{s["quote"]}" [{place}]')
    out += [
        f"Run {v['run_id']} ({v['state']}, {v['model_version']}): {v['field']} = {v['value']} {v['unit']}"
        for v in brief["run_values"]
    ]
    for c in brief["conflicts"]:
        sides = [
            f"{p['source_id']}: {p['value']} {p['unit']}" if "value" in p else p["source_id"] for p in c["positions"]
        ]
        out.append(f"Conflict on {c['subject']}: {'; '.join(sides)}. Not resolved here.")
    out += [f"Open: {q}" for q in brief["open_questions"]]
    out += [f"Limitation: {x}" for x in brief["limitations"]]
    return "\n".join(out) + "\n"

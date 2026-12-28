"""Rank places in the index for a question: full text, symbol names, named paths and one step along the graph.

All signals are deterministic. A ranker is optional (`retrieval.rerank`). It chooses among places that this module found
and never adds one.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from gefi_model.adapters.repo.query import PRIOR, STOP, Index, Span, terms
from gefi_model.retrieval.rerank import Ranker, Reranking, diverse

CODE_KINDS = frozenset((
    "class", "const", "constant", "enum", "function", "impl", "interface", "method", "module", "static", "struct",
    "table", "trait", "type", "variable",
))  # fmt: skip
_NAMED = re.compile(r"`([^`\n]{2,200})`|(?<![\w/])((?:[\w.()\[\]-]+/)+[\w.()\[\]-]+\.\w{1,5})")
_CAMEL = re.compile(r"\b[a-z]+[a-z0-9]*[A-Z]\w+\b|\b[A-Z][a-z0-9]+[A-Z]\w+\b|\b\w+_\w+\b")
_ADR = re.compile(r"\bADR-?(\d{1,4})\b", re.IGNORECASE)
# A commit records code and text. It cannot show what is running now or what the business measured in a given month.
_LIVE = re.compile(
    r"\b(today|yesterday|currently|right now|at the moment|(this|last) (week|month|quarter|year))\b"
    r"|\bin (january|february|march|april|may|june|july|august|september|october|november|december) \d{4}\b",
    re.IGNORECASE,
)
_SUFFIX = re.compile(r"(ations?|ated?|ings?|ies|ied|ers?|ions?|es|ed|s|e)$")

Intent = Literal["decision", "code", "test", "workflow", "general"]


@dataclass
class Found:
    """`status` is `ok` or the reason why the question cannot be answered from this index."""

    status: str
    spans: list[Span] = field(default_factory=list)
    detail: str = ""
    ranking: dict[str, Any] | None = None  # what the ranker did, if there is one


def stem(word: str) -> str:
    base = _SUFFIX.sub("", word)
    return base if len(base) >= 3 else word


def intent_of(question: str) -> Intent:
    q = question.lower()
    if re.search(r"\badr\b|\badr-|\bdeci(de|ded|sion)|\bshould\b|\bpolicy\b|\breplaces?\b|\bowner\b|\bcanonical\b", q):
        return "decision"
    if re.match(r"(is|are|does|do)\b.*\bor\b", q):  # a choice between alternatives is what decision records settle
        return "decision"
    if re.search(r"\bwhich tests?\b|\bwhat tests?\b|\btests? cover|\btested\b", q):
        return "test"
    if re.search(r"\bworkflow|\bci (job|check|lane)|required check|platform / ", q):
        return "workflow"
    if re.search(r"\bwhere\b|\b(which|what) (function|module|file|code|class|checks|table)", q):
        return "code"
    return "general"


def _fits(span: Span, intent: Intent, is_test: bool) -> float:
    code, document = span.kind in CODE_KINDS, span.path.endswith(".md")
    if intent == "decision":
        return 2.0 if "/ADR-" in span.path else 1.3 if "/architecture/" in span.path else 1.0 if document else 0.7
    if intent == "test":
        return 1.6 if is_test else 0.6
    if intent == "workflow":
        return 1.8 if span.path.startswith(".github/workflows/") else 0.8
    if intent == "code":
        return 0.5 if is_test else 1.2 if code else 0.7
    return 0.6 if is_test else 1.0


class Retriever:
    def __init__(self, index: Index, ranker: Ranker | Reranking | None = None) -> None:
        self.index = index
        self.ranking = ranker if ranker is None or isinstance(ranker, Reranking) else Reranking(ranker)
        self.units = index.db.execute("SELECT count(*) FROM units").fetchone()[0]

    def _frequency(self, word: str) -> int:
        count: int = self.index.db.execute("SELECT count(*) FROM terms WHERE terms MATCH ?", (f'"{word}"',)).fetchone()[
            0
        ]
        return count

    def named(self, question: str) -> tuple[list[Span], list[str]]:
        """(places the question names outright, names that do not exist)."""
        found, missing = [], []
        for match in _NAMED.finditer(question):
            name = (match[1] or match[2]).strip().rstrip("()")
            row = self.index.db.execute("SELECT blob,class,lines FROM files WHERE path=?", (name,)).fetchone()
            if row:
                found.append(
                    Span(name, row[0], 1, max(1, min(row[2] or 1, 60)), name, "file", row[1], 1.0, ("named_path",))
                )
            elif spans := self.index.symbols(name, 3):
                found += [replace(s, why=("named_symbol",)) for s in spans]
            elif re.fullmatch(r"[\w.#:/\[\]()-]+", name):
                missing.append(name)
        for word in _CAMEL.findall(re.sub(r"`[^`]*`", " ", question)):
            if word.lower() in STOP:
                continue
            found += [replace(s, why=("named_symbol",)) for s in self.index.symbols(word, 3)]
            for table in self.index.tables(word)[:1]:
                row = self.index.file(table["file"])
                line = table["line"]
                found.append(Span(table["file"], row[1], line, line, word, "table", row[2], 1.0, ("named_table",)))
        for number in _ADR.findall(question):
            row = self.index.db.execute("SELECT path FROM decisions WHERE id=?", (number.zfill(4),)).fetchone()
            if row is None:
                missing.append(f"ADR-{number.zfill(4)}")
                continue
            blob, place, lines = self.index.db.execute(
                "SELECT blob,class,lines FROM files WHERE path=?", row
            ).fetchone()
            found.append(
                Span(
                    row[0],
                    blob,
                    1,
                    min(lines, 20),
                    f"ADR-{number.zfill(4)}",
                    "section",
                    place,
                    1.0,
                    ("named_decision",),
                )
            )
        return found, missing

    def find(self, question: str, limit: int = 5, *, graph: bool = True, symbols: bool = True) -> Found:
        words = terms(question)
        named, missing = self.named(question)
        if missing and not named:
            return Found("target_unknown", detail=", ".join(missing[:5]))
        if not named and (live := _LIVE.search(question)):
            return Found(
                "no_evidence", detail=f"`{live[0]}` asks for live or measured state, which a commit does not hold"
            )
        count = {w: self._frequency(w) for w in words}
        weight = {w: math.log(1 + self.units / (1 + n)) for w, n in count.items()}
        # A term is informative when at most one unit in 25 has it. `fix the model` has none in a real repository.
        informative = [w for w, n in count.items() if 0 < n <= max(10, self.units // 25)]
        very = [w for w, n in count.items() if 0 < n <= max(1, self.units // 400)]
        if not named and len(words) < 4 and len(informative) < 2 and not very:
            return Found("ambiguous_request", detail="name a file, a symbol or a more specific subject")
        intent = intent_of(question)
        pool = self.index.lexical(question, 150)
        if not pool and not named:
            return Found("no_evidence", detail="no indexed text has these terms")
        cover = self._coverage(pool, weight)
        self.index.prefetch(s.path for s in pool)
        top = pool[0].score if pool else 1.0
        stems = {stem(w) for w in words}
        scored: dict[tuple[str, int, int], Span] = {}
        for span in pool:
            why, score = ["text"], span.score / top * (0.4 + 0.6 * cover[span.key])
            parts = {stem(w) for w in terms(span.name)}
            if symbols and len(parts) >= 2 and parts <= stems:
                score, why = score + 0.4 * PRIOR[span.place], [*why, "symbol"]
            score *= _fits(span, intent, bool(self.index.file(span.path)[8]))
            scored[span.key] = replace(span, score=score, why=tuple(why))
        for span in named:
            scored[span.key] = replace(span, score=2.0 * PRIOR[span.place])
        if graph:
            self._neighbours(scored, stems)
        ranked = sorted(scored.values(), key=lambda s: (-s.score, s.path, s.start))
        ranking = None
        if self.ranking is not None:
            ranked, ranking = self.ranking.apply(self.index, question, ranked, limit)
        picked = diverse(ranked, limit)
        # Support is judged on what is returned, so a ranker that prefers weak places gets an abstention.
        best = max((cover.get(s.key, 0.0) for s in picked), default=0.0)
        if not named and best < 0.6:
            return Found("no_evidence", [], f"the best place covers {round(100 * best)}% of the question", ranking)
        return Found("ok", picked, ranking=ranking)

    def _coverage(self, pool: list[Span], weight: dict[str, float]) -> dict[tuple[str, int, int], float]:
        """For each place, the share of the question's terms it holds, rare terms counting more."""
        total, held = sum(weight.values()) or 1.0, {span.unit: 0.0 for span in pool}
        marks = ",".join(str(int(unit)) for unit in held)
        for word, value in weight.items():
            query = f"SELECT rowid FROM terms WHERE terms MATCH ? AND rowid IN ({marks})"  # noqa: S608 - integers
            for (unit,) in self.index.db.execute(query, (f'"{word}"',)):
                held[unit] += value
        out: dict[tuple[str, int, int], float] = {}
        for span in pool:  # Two names on the same lines are two units with one text.
            out[span.key] = max(out.get(span.key, 0.0), held[span.unit] / total)
        return out

    def _neighbours(self, scored: dict[tuple[str, int, int], Span], stems: set[str]) -> None:
        """Definitions that the three best places call, when their names share a term with the question."""
        for seed in sorted(scored.values(), key=lambda s: (-s.score, s.path, s.start))[:3]:
            rows = self.index.db.execute(
                "SELECT DISTINCT dst,symbol FROM edges WHERE src=? AND kind='call' AND status='resolved' "
                "AND line BETWEEN ? AND ? AND symbol IS NOT NULL ORDER BY id LIMIT 40",
                (seed.path, seed.start, seed.end),
            ).fetchall()
            for path, uid in rows:
                name = uid.split("#", 1)[1].rsplit("@", 1)[0]
                if not {stem(w) for w in terms(name)} & stems:
                    continue
                for target in (s for s in self.index.symbols(name) if s.path == path):
                    if target.key in scored:
                        old = scored[target.key]
                        scored[target.key] = replace(old, score=old.score + 0.15 * seed.score, why=(*old.why, "graph"))
                    else:
                        scored[target.key] = replace(target, score=0.45 * seed.score, why=("graph",))

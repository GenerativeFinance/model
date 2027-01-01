"""Read one published index: locate, search, read exact bytes, and follow what depends on a file, symbol or route.

Every result carries repository, commit, path, blob and lines. Text always comes from Git and is re-hashed on the way.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import sqlite3
from collections import deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from gefi_model.adapters.repo.build import split_terms
from gefi_model.adapters.repo.git import Git
from gefi_model.contracts import DataClass, EvidenceClass, EvidenceReference, Integration
from gefi_model.contracts.common import format_timestamp
from gefi_model.contracts.evidence import GitLocator
from gefi_model.errors import GefiModelError
from gefi_model.ports import RetrievedSource

REPOSITORY = "GenerativeFinance/gefi"
# How much a match counts by the kind of place it is in. A legacy file can still win, but only on a much better match.
PRIOR = {
    "canonical": 1.0, "transitional": 0.8, "unclassified": 0.6, "experimental": 0.6, "content": 0.5, "generated": 0.3,
    "legacy": 0.3,
}  # fmt: skip
CERTAINTY = ("proven", "likely", "possible")
STOP = frozenset((
    "a", "about", "all", "an", "and", "any", "are", "as", "at", "be", "been", "but", "by", "can", "decide",
    "decided", "did", "do", "does", "for", "from", "gefi", "has", "have", "how", "i", "if", "in", "into", "is",
    "it", "its", "me", "of", "on", "or", "our", "should", "so", "that", "the", "their", "them", "then", "there",
    "these", "they", "this", "to", "use", "used", "uses", "was", "we", "were", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your",
))  # fmt: skip


Step = tuple[str, str | None, int, str, int]


_PATHS = re.compile(rb"""(["'`])[^"'`]*/[^"'`]*\1""")
_NO_USE = re.compile(rb"\s*(import\b|from\b|//|\*|#)")
_SCRIPT = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def import_bindings(kind: str, names: str | None, specifier: str | None) -> list[tuple[str, str]]:
    """Normalize bindings from a resolved import, including Rust syntax omitted by the indexer."""
    pairs = [(str(original), str(local)) for original, local in json.loads(names or "[]")]
    if kind != "use":
        return pairs
    target = specifier or ""
    aliases = dict(re.findall(r"(\w+) as (\w+)", target))
    bindings = [(original, aliases.get(original, local)) for original, local in pairs]
    if target.endswith("::*"):
        bindings.append(("*", "*"))
    return bindings


class QueryError(GefiModelError):
    """The question names something the index does not hold."""


@dataclass(frozen=True)
class Span:
    path: str
    blob: str
    start: int
    end: int
    name: str
    kind: str
    place: str
    score: float = 0.0
    why: tuple[str, ...] = ()
    unit: int = field(default=0, compare=False, repr=False)  # its row in the search, where it came from there

    @property
    def key(self) -> tuple[str, int, int]:
        return self.path, self.start, self.end


def terms(text: str) -> list[str]:
    """Search terms of a question: words and identifier parts, without function words, in order, once each."""
    words = [w.lower() for w in split_terms(text).split()]
    return list(dict.fromkeys(w for w in words if w not in STOP and (len(w) > 1 or w.isdigit())))


def _collection(path: str | None) -> str | None:
    """`/v1/models/:id/calculations` and `/v1/calculations/:id` are both about `calculations`."""
    fixed = [s for s in (path or "").split("/") if s and not s.startswith((":", "{"))]
    return fixed[-1] if len(fixed) > 1 else None


@dataclass
class Impact:
    """Dependants of one target. `certainty` is the weakest link of the chain that reached the item."""

    target: list[dict[str, Any]]
    affected: list[dict[str, Any]] = field(default_factory=list)
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False


class Index:
    def __init__(self, git: Git, db: sqlite3.Connection, repo: str = REPOSITORY) -> None:
        self.git, self.db, self.repo = git, db, repo
        self.meta = dict(db.execute("SELECT key, value FROM meta"))
        self.commit = self.meta["commit"]
        self._text: dict[str, bytes] = {}
        self._rows: dict[str, tuple[Any, ...]] = {}
        self._routes: list[dict[str, Any]] | None = None

    def close(self) -> None:
        """Give the generation back. Without this it stays on the disk until Python collects the connection."""
        self.db.close()

    def __enter__(self) -> Index:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def integration(self) -> Integration:
        return Integration.INTEGRATED

    # -- files and text ------------------------------------------------------------------------------------------

    def file(self, path: str) -> tuple[Any, ...]:
        """(id, blob, class, status, lines, owner, decision, authority, test, rule)"""
        if path not in self._rows:
            row = self.db.execute(
                "SELECT id,blob,class,status,lines,owner,decision,authority,test,rule FROM files WHERE path=?", (path,)
            ).fetchone()
            if row is None:
                raise QueryError("path_not_in_index", path)
            self._rows[path] = row
        return self._rows[path]

    def prefetch(self, paths: Iterable[str]) -> None:
        """Remember the rows of many files with one statement. `file` reads one at a time."""
        wanted = sorted(set(paths) - set(self._rows))
        for row in self.db.execute(
            "SELECT path,id,blob,class,status,lines,owner,decision,authority,test,rule FROM files "
            "WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(wanted),),
        ):
            self._rows[row[0]] = row[1:]

    def preload(self, paths: Iterable[str]) -> None:
        """Read the text of many files with one call to Git. A withheld file is left out, and `data` refuses it."""
        wanted = [p for p in dict.fromkeys(paths) if p not in self._text]
        self.prefetch(wanted)
        blobs = {p: self.file(p)[1] for p in wanted if not str(self.file(p)[3]).startswith("withheld:")}
        found = self.git.blobs(blobs.values()) if blobs else {}
        self._text.update({path: found[blob] for path, blob in blobs.items()})

    def data(self, path: str) -> bytes:
        row = self.file(path)
        if str(row[3]).startswith("withheld:"):
            raise QueryError("path_withheld", path)
        if path not in self._text:
            self._text[path] = self.git.blobs([row[1]])[row[1]]
        return self._text[path]

    def lines(self, path: str, start: int, end: int) -> bytes:
        rows = self.data(path).split(b"\n")
        if rows and rows[-1] == b"":
            rows.pop()
        if not 1 <= start <= end <= len(rows):
            raise QueryError("lines_out_of_range", f"{path}:{start}-{end}")
        return b"\n".join(rows[start - 1 : end])

    def cite(
        self, path: str, start: int | None = None, end: int | None = None, *, at: datetime | None = None
    ) -> RetrievedSource:
        """The exact bytes of a file or a line range, with a reference whose digest is taken from those bytes."""
        content = self.data(path) if start is None or end is None else self.lines(path, start, end)
        where = path if start is None else f"{path}:{start}-{end}"
        reference = EvidenceReference(
            reference_id="git-" + hashlib.sha256(f"{self.commit}:{where}".encode()).hexdigest()[:32],
            title=where[-500:],
            locator=GitLocator(
                repo=self.repo,
                commit_sha=self.commit,
                path=path,
                blob_sha=self.file(path)[1],
                line_start=start,
                line_end=end,
            ),
            content_sha256=hashlib.sha256(content).hexdigest(),
            data_class=DataClass.INTERNAL,
            evidence_class=EvidenceClass.SPECIFICATION_ONLY,  # source text states intent; it measures nothing
            retrieved_at=format_timestamp(at or datetime.now(UTC)),
        )
        return RetrievedSource(reference, content)

    def _pinned(self, repo: str, commit_sha: str) -> None:
        if repo != self.repo:
            raise QueryError("repository_not_indexed", repo)
        if commit_sha != self.commit:
            raise QueryError("index_stale", f"index is at {self.commit}, asked for {commit_sha}")

    def read(self, repo: str, commit_sha: str, path: str) -> RetrievedSource:
        self._pinned(repo, commit_sha)
        return self.cite(path)

    def search(self, repo: str, commit_sha: str, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        self._pinned(repo, commit_sha)
        return tuple(self.cite(s.path, s.start, s.end) for s in self.lexical(query, limit))

    # -- lookup --------------------------------------------------------------------------------------------------

    def lexical(self, query: str, limit: int = 20, *, tests: bool | None = None) -> list[Span]:
        """BM25 over names, paths and text, weighted by where the file sits. `tests` keeps or drops test files."""
        words = terms(query)
        if not words or limit < 1:
            return []
        match = " OR ".join(f'"{w}"' for w in words)
        deepest = self.db.execute(
            "SELECT bm25(terms, 6.0, 4.0, 1.0) AS rank FROM terms WHERE terms MATCH ? ORDER BY rank LIMIT 1 OFFSET ?",
            (match, max(400, limit * 20) - 1),
        ).fetchone()
        # All places with the last rank that counts, so that row numbers never decide which of them is seen.
        rows = self.db.execute(
            "SELECT u.id,u.start,u.\"end\",u.name,u.kind,f.path,f.blob,f.class,f.test,m.rank FROM "
            "(SELECT rowid, bm25(terms, 6.0, 4.0, 1.0) AS rank FROM terms WHERE terms MATCH ?) m "
            "JOIN units u ON u.id=m.rowid JOIN files f ON f.id=u.file WHERE m.rank <= ?",
            (match, deepest[0] if deepest else 0.0),
        ).fetchall()  # fmt: skip
        asks_test = bool({"test", "tests", "tested", "spec", "cover", "coverage"} & set(words))
        found = []
        for unit, start, end, name, kind, path, blob, place, test, rank in rows:
            if tests is not None and bool(test) != tests:
                continue
            score = -rank * PRIOR[place] * (1.0 if asks_test or tests or not test else 0.7)
            found.append(Span(path, blob, start, end, name, kind, place, score, ("text",), unit))
        found.sort(key=lambda s: (-s.score, s.path, s.start))
        return found[:limit]

    def symbols(self, name: str, limit: int = 50, *, path: str | None = None) -> list[Span]:
        """Definitions with exactly this name, canonical code first."""
        leaf = name.rsplit(".", 1)[-1].rsplit("::", 1)[-1]
        rows = self.db.execute(
            'SELECT f.path,f.blob,s.start,s."end",s.qualname,s.kind,f.class,f.test,s.exported,s.name FROM symbols s '  # noqa: S608 - fixed clauses, all inputs bound
            "JOIN files f ON f.id=s.file WHERE (s.name=? COLLATE NOCASE OR s.qualname=?)"
            + (" AND f.path=?" if path is not None else ""),
            (leaf, name) if path is None else (leaf, name, path),
        ).fetchall()
        qualified = "." in name or "::" in name
        rows = [r for r in rows if not qualified or r[4] == name]
        rows.sort(key=lambda r: (r[9] != leaf, -PRIOR[r[6]], r[7], not r[8], r[0], r[2]))
        return [Span(r[0], r[1], r[2], r[3], r[4], r[5], r[6], 1.0, ("symbol",)) for r in rows[:limit]]

    def test_symbol(self, path: str, test_id: str) -> Span | None:
        """A unique indexed definition for a runner's test identity in this file."""
        name = test_id.partition("[")[0]
        if path.endswith(".py"):
            prefix, sep, rest = name.partition("::")
            if sep:
                if prefix not in (path, path.removeprefix("platform/")):
                    return None
                name = rest.replace("::", ".")
            else:
                module = posixpath.basename(path).removesuffix(".py")
                name = name.removeprefix(module + ".")
        found = [s for s in self.symbols(name, path=path) if s.name == name]
        if not found and "." not in name and "::" not in name:
            found = [s for s in self.symbols(name, path=path) if s.name.rsplit(".", 1)[-1] == name]
        return found[0] if len(found) == 1 else None

    def enclosing(self, path: str, line: int) -> Span | None:
        """The smallest symbol that contains the line."""
        row = self.db.execute(
            'SELECT s.start,s."end",s.qualname,s.kind FROM symbols s WHERE s.file=? AND s.start<=? AND s."end">=? '
            'ORDER BY s."end"-s.start, s.id LIMIT 1',
            (self.file(path)[0], line, line),
        ).fetchone()
        return Span(path, self.file(path)[1], row[0], row[1], row[2], row[3], self.file(path)[2]) if row else None

    def routes(self, path: str | None = None) -> list[dict[str, Any]]:
        if self._routes is None:
            keys = ("method", "path", "status", "file", "start", "end", "contracts")
            rows = self.db.execute('SELECT method,path,status,file,start,"end",contracts FROM routes ORDER BY id')
            self._routes = [dict(zip(keys, r, strict=True)) for r in rows]
        return [r for r in self._routes if path is None or r["file"] == path]

    def tables(self, name: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT name,folder,dialect,file,line,columns FROM tables WHERE name=? ORDER BY id", (name,)
        )
        keys = ("name", "folder", "dialect", "file", "line", "columns")
        found = [dict(zip(keys, r, strict=True)) for r in rows]
        return sorted(found, key=lambda t: -PRIOR[self.file(t["file"])[2]])

    # -- impact --------------------------------------------------------------------------------------------------

    def resolve(self, target: str) -> list[tuple[str, str | None, int]]:
        """[(path, symbol or None, line)] for `path`, `path#Symbol`, `table:name`, `route:METHOD /path` or a name."""
        if target.startswith("table:"):
            tables = self.tables(target[6:])
            if not tables:
                raise QueryError("target_unknown", target)
            best = tables[0]
            maps = self.db.execute(
                "SELECT src,line FROM edges WHERE kind='table-map' AND dst=? AND target=? ORDER BY id",
                (best["file"], best["name"]),
            ).fetchall()
            out = [(best["file"], best["name"], best["line"])]
            for path, line in maps:
                holder = self.enclosing(path, line)
                out.append((path, holder.name if holder else None, line))
            return out
        if target.startswith("route:"):
            method, _, path = target[6:].partition(" ")
            found = [r for r in self.routes() if r["method"] == method.upper() and r["path"] == path]
            if not found:
                raise QueryError("target_unknown", target)
            return [(r["file"], f"route {r['method']} {r['path']}", r["start"]) for r in found]
        path, _, name = target.partition("#")
        if self.db.execute("SELECT 1 FROM files WHERE path=?", (path,)).fetchone():
            if not name:
                return [(path, None, 1)]
            spans = self.symbols(name, path=path)
        else:
            spans = self.symbols(target)
            best_place = max((PRIOR[s.place] for s in spans), default=0)
            spans = [s for s in spans if PRIOR[s.place] == best_place]
        if len({(s.path, s.name) for s in spans}) > 1:
            listed = ", ".join(f"{s.path}#{s.name}" for s in spans[:8])
            raise QueryError("target_ambiguous", listed)
        if not spans:
            raise QueryError("target_unknown", target)
        return [(spans[0].path, spans[0].name, spans[0].start)]

    def _exported_as(self, path: str, name: str) -> set[str]:
        """The names under which other files can import `name`: its own, `default`, and an alias at the export."""
        out = {name}
        if path.endswith(_SCRIPT) and self.file(path)[3] == "ok":
            text, word = self.data(path).decode(errors="replace"), re.escape(name)
            if re.search(rf"\bexport\s+default\s+(?:async\s+)?(?:(?:function\*?|class)\s+)?{word}(?![\w$])", text):
                out.add("default")
            for group in re.findall(r"\bexport\s*\{([^}]*)\}(?!\s*from\b)", text):
                out.update(re.findall(rf"(?<![\w$]){word}\s+as\s+([\w$]+)", group))
        return out

    def _passed_on(self, path: str, line: int, kind: str) -> bool:
        """Whether an import gives the name to those who import this file."""
        if kind == "use":
            return bool(re.match(rb"\s*pub(\([^)]*\))?\s+use\b", self.lines(path, line, line)))
        return kind == "reexport" or (kind == "import" and path.endswith("/__init__.py"))

    def _mentions(
        self, path: str, name: str, skip: str | None, owner: str | None = None
    ) -> list[tuple[str | None, int]]:
        """Symbols of `path` whose text names `name`, plus (None, line) for a mention outside every symbol.

        With `owner` only `owner.name` counts, because the file imported all of a module under that name.
        """
        if self.file(path)[3] != "ok":
            return []
        before = rb"" if owner is None else re.escape(owner.encode()) + rb"(?:\s*(?:\??\.|::)\s*\w+)*\s*(?:\??\.|::)\s*"
        word = re.compile(rb"(?<![\w$])" + before + re.escape(name.encode()) + rb"(?![\w$])")
        out: dict[str | None, int] = {}
        for number, line in enumerate(self.data(path).split(b"\n"), 1):
            if (
                word.search(line)
                and word.search(_PATHS.sub(b"", line))
                and not re.match(rb"\s*(import\b|from\b|//|\*|#)", line)
            ):
                holder = self.enclosing(path, number)
                key = holder.name if holder else None
                same_named_definition = holder and holder.start == number and holder.name.rsplit(".", 1)[-1] == name
                if key != skip and not (skip is not None and same_named_definition):
                    out.setdefault(key, number)
        return list(out.items())

    def _behind(self, path: str, namespace: str, names: Collection[str]) -> list[Step]:
        """Uses of `namespace.name` in files that import a namespace which `path` exports."""
        out: list[Step] = []
        for src, listed in self.db.execute(
            "SELECT src,names FROM edges WHERE dst=? AND kind='import' AND names IS NOT NULL ORDER BY id", (path,)
        ).fetchall():
            for imported, local in json.loads(listed):
                if imported == namespace:
                    found = [m for n in sorted(names) for m in self._mentions(src, n, None, local)]
                    out += [(src, who, at, "import", 1) for who, at in found]
        return out

    def _next(self, path: str, symbol: str | None, first: bool) -> list[Step]:
        """[(path, symbol, line, edge kind, certainty rank)] of everything that uses this node directly."""
        out: list[Step] = []
        if symbol is not None and symbol.startswith("route "):
            links = self.db.execute(
                "SELECT src,line FROM edges WHERE kind='http-ref' AND dst=? AND detail=? ORDER BY id",
                (path, symbol[6:]),
            )
            for src, line in links.fetchall():
                holder = self.enclosing(src, line)
                out.append((src, holder.name if holder else None, line, "http-ref", 1))
            # What one route stores, a route for the same collection in the same file may read back.
            for other in self.routes(path):
                twin = f"route {other['method']} {other['path']}"
                if twin != symbol and _collection(other["path"]) == _collection(symbol.rsplit(" ", 1)[-1]):
                    out.append((path, twin, other["start"], "same-collection", 2))
            return out
        rows = self.db.execute(
            "SELECT kind,status,src,line,caller,symbol,names,target FROM edges WHERE dst=? ORDER BY id", (path,)
        ).fetchall()
        name = symbol.rsplit(".", 1)[-1] if symbol else None
        outside: set[str] = self._exported_as(path, symbol.split(".")[0]) if symbol else set()
        if name:
            outside.add(name)
        for kind, _, src, line, caller, uid, names, target in rows:
            if kind == "call":
                if symbol is None or (uid or "").split("#")[-1].rsplit("@", 1)[0] == symbol:
                    out.append((src, caller.split("#", 1)[1].rsplit("@", 1)[0] if caller else None, line, "call", 0))
            elif kind in ("import", "require", "reexport", "use", "mod", "dynamic-import"):
                pairs = import_bindings(kind, names, target)
                if symbol is None:
                    out.append((src, None, line, kind, 0 if first or kind == "reexport" else 2))
                    continue
                passed = self._passed_on(src, line, kind)
                hits = [local for imported, local in pairs if imported in outside]
                for local in hits:
                    # A method is reached through its class, and keeps its own name behind a re-export.
                    if passed:
                        out.append((src, name if "." in symbol else local, line, kind, 0))
                    if kind != "reexport" and (found := self._mentions(src, local, None)):
                        out += [(src, who, at, kind, 1) for who, at in found]
                    elif not passed:
                        out.append((src, None, line, kind, 0))
                stem = posixpath.basename(path).split(".")[0]
                for imported, local in pairs:
                    if kind == "reexport" and imported == "*":
                        # `export * from` keeps the names. `export * as local from` puts them behind one.
                        if local == "*":
                            out.append((src, name, line, kind, 0))
                        else:
                            out += self._behind(src, local, outside) or [(src, local, line, kind, 2)]
                    elif imported == local == "*":  # `from module import *`
                        if passed:
                            out.append((src, name, line, kind, 0))
                        found = [m for n in sorted(outside) for m in self._mentions(src, n, None)]
                        out += [(src, who, at, kind, 1) for who, at in found]
                    elif imported in ("*", "*module*") or (path.endswith(".py") and imported == stem and not hits):
                        found = [m for n in sorted(outside) for m in self._mentions(src, n, None, local)]
                        out += [(src, who, at, kind, 1) for who, at in found] or [(src, None, line, kind, 2)]
                if not pairs and kind == "dynamic-import":
                    found = [m for n in sorted(outside) for m in self._mentions(src, n, None)]
                    out += [(src, who, at, kind, 1) for who, at in found] or [(src, None, line, kind, 2)]
            elif kind in ("module-ref", "file-ref"):
                holder = self.enclosing(src, line)
                who = holder.name if holder else None
                # The string names the file. Which part of it is used shows only where the text names that part, too.
                near = name is None or any(at == who for at, _ in self._mentions(src, name, None))
                out.append((src, who, line, kind, 1 if near else 2))
            elif kind == "foreign-key" and symbol is not None and target == symbol:
                holder = self.enclosing(src, line)
                out.append((src, holder.name if holder else None, line, kind, 0))
            elif (kind == "table-map" and target == symbol) or (kind == "table-test" and target == symbol):
                holder = self.enclosing(src, line)
                out.append((src, holder.name if holder else None, line, kind, 1))
        if name is not None:
            out += [(path, who, at, "same-file", 1) for who, at in self._mentions(path, name, symbol)]
            for route in self.routes(path):
                text = self.lines(path, route["start"], route["end"])
                if re.search(rb"(?<![\w$])" + re.escape(name.encode()) + rb"(?![\w$])", text):
                    out.append((path, f"route {route['method']} {route['path']}", route["start"], "route", 1))
        elif first:
            out += [(path, f"route {r['method']} {r['path']}", r["start"], "route", 0) for r in self.routes(path)]
        return out

    def _through_routes(self, steps: list[Step]) -> list[Step]:
        """A use inside a route handler reaches that route. The function that registers the routes is only possible."""
        out: list[Step] = []
        for src, who, line, kind, rank in steps:
            route = None
            if kind != "route" and not (who or "").startswith("route "):
                route = next((r for r in self.routes(src) if r["start"] <= line <= r["end"]), None)
            if route:
                out.append((src, f"route {route['method']} {route['path']}", line, kind, rank))
            out.append((src, who, line, kind, 2 if route else rank))
        return out

    def impact(self, target: str, depth: int = 4, limit: int = 400) -> Impact:
        """Breadth-first over users. A chain is as certain as its weakest step."""
        starts = self.resolve(target)
        result = Impact([{"path": p, "symbol": s, "line": n, "class": self.file(p)[2]} for p, s, n in starts])
        best: dict[tuple[str, str | None], tuple[int, int]] = {(p, s): (0, 0) for p, s, _ in starts}
        queue = deque((p, s, 0, 0, ()) for p, s, _ in starts)  # type: deque[tuple[str, str | None, int, int, tuple[str, ...]]]
        found: dict[tuple[str, str | None], dict[str, Any]] = {}
        while queue:
            path, symbol, hops, weakest, chain = queue.popleft()
            if hops >= depth:
                continue
            for src, who, line, kind, rank in self._through_routes(self._next(path, symbol, hops == 0)):
                level = max(weakest, rank)
                known = best.get((src, who))
                if known is not None and known <= (level, hops + 1):
                    continue
                if len(found) >= limit and (src, who) not in found:
                    result.truncated = True
                    continue
                best[(src, who)] = (level, hops + 1)
                row = self.file(src)
                steps = (*chain, f"{kind} {src}:{line}")
                found[(src, who)] = {
                    "path": src, "symbol": who, "line": line, "class": row[2], "test": bool(row[8]), "hops": hops + 1,
                    "certainty": CERTAINTY[level], "chain": list(steps),
                }  # fmt: skip
                queue.append((src, who, hops + 1, level, steps))
        result.affected = sorted(
            found.values(), key=lambda a: (CERTAINTY.index(a["certainty"]), a["hops"], a["path"], a["line"])
        )
        result.unresolved = self._unresolved(starts)
        return result

    def _unresolved(self, starts: list[tuple[str, str | None, int]]) -> list[dict[str, Any]]:
        """Edges the resolver could not follow that name the target. They may be users; nothing proves it."""
        out = []
        for path, symbol, _ in starts:
            parts = [p for p in path.split("/") if p != "src"]
            stem = parts[-1].split(".")[0]
            if stem in ("index", "mod", "lib", "__init__", "main") and len(parts) > 1:
                stem = parts[-2]
            for kind, src, line, target, names, detail in self.db.execute(
                "SELECT kind,src,line,target,names,detail FROM edges WHERE status='unresolved' AND "
                "kind NOT IN ('doc-ref','workflow-ref','http-ref','adr-ref') ORDER BY id"
            ):
                named = symbol is not None and any(i == symbol for i, _ in json.loads(names or "[]"))
                if named or stem in re.split(r"[/.]", target or ""):
                    out.append({"kind": kind, "path": src, "line": line, "target": target, "reason": detail})
        return out[:50]

    def documents(self, path: str) -> list[dict[str, Any]]:
        """Documents and workflows that name this path."""
        rows = self.db.execute(
            "SELECT kind,src,line FROM edges WHERE dst=? AND kind IN ('doc-ref','workflow-ref','adr-ref') ORDER BY id",
            (path,),
        )
        return [{"kind": k, "path": s, "line": n, "class": self.file(s)[2]} for k, s, n in rows]

"""Which changed files could explain a failing test, in what order, and why or why not.

The order comes from reading, not running: what the failing test reaches in the code graph, what changed there, what the
message names, and what earlier repairs taught. It is a list of hypotheses. Only a replay can confirm one.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.overlay import is_test
from gefi_model.adapters.repo.query import Index, QueryError, import_bindings
from gefi_model.diagnosis.contracts import Symptom
from gefi_model.diagnosis.dependencies import reader, report
from gefi_model.diagnosis.lessons import Hint
from gefi_model.diagnosis.symbols import identifiers, symbol_changes

Arm = Literal["fingerprint", "graph", "graph_lessons"]
Kind = Literal["source", "test", "data", "dependency", "configuration", "document"]
WORD = re.compile(r"[A-Za-z_]\w*")
CODE = (".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".mjs", ".cjs", ".jsx", ".rs", ".sql")
MANIFESTS = re.compile(
    r"(^|/)(package\.json|pnpm-lock\.yaml|package-lock\.json|Cargo\.(toml|lock)|pyproject\.toml|uv\.lock|"
    r"requirements[\w.-]*\.(txt|lock|in))$"
)
MAX_REACHED = 4000
IMPORTS = {"import", "require", "reexport", "use", "mod", "dynamic-import"}


@dataclass
class Candidate:
    paths: tuple[str, ...]
    kind: Kind
    symbols: tuple[str, ...] = ()
    score: int = 0
    supports: list[str] = field(default_factory=list)
    against: list[str] = field(default_factory=list)
    lessons: list[str] = field(default_factory=list)


def kind_of(path: str) -> Kind:
    if MANIFESTS.search(path):
        return "dependency"
    if path.startswith(".github/") or path.endswith((".toml", ".yml", ".yaml", ".cfg", ".ini")):
        return "configuration"
    if is_test(path):
        return "test"
    if path.endswith((".md", ".txt", ".html")):
        return "document"
    return "source" if path.endswith(CODE) else "data"


def _digests(index: Index, path: str) -> dict[str, str]:
    rows = index.db.execute(
        "SELECT s.qualname,coalesce(s.digest,'') FROM symbols s JOIN files f ON f.id=s.file WHERE f.path=?", (path,)
    )
    return dict(rows)


def changed_symbols(good: Index | None, bad: Index, path: str) -> set[str]:
    """Symbols of `path` that differ between the two commits. All of them when the good index is not there."""
    now = _digests(bad, path)
    before = _digests(good, path) if good else {}
    differ = {n for n in now.keys() | before.keys() if now.get(n) != before.get(n)}
    # A class differs whenever one method does. Name the method.
    return {n for n in differ if not any(other.startswith(n + ".") for other in differ)}


def _links(index: Index | None, changed: Sequence[str], uneven: set[str]) -> Iterable[tuple[str, str]]:
    if index is None or not uneven:
        return
    yield from index.db.execute(
        "SELECT DISTINCT src,dst FROM edges WHERE status='resolved' AND src IN (SELECT value FROM json_each(?))"
        " AND dst IN (SELECT value FROM json_each(?))",
        (json.dumps(list(changed)), json.dumps(sorted(uneven))),
    )


def group(git: Git, good: str, bad: str, good_index: Index | None, bad_index: Index) -> list[tuple[str, ...]]:
    """Changed files, joined where one cannot be reverted alone: renames, and importers of a file that came or went."""
    changes = git.changes(good, bad)
    parent = {p: p for p in changes}

    def root(p: str) -> str:
        while parent[p] != p:
            p = parent[p]
        return p

    raw = git.run("diff-tree", "-r", "-z", "-M60%", "--name-status", "--diff-filter=R", "--no-commit-id", good, bad)
    parts = raw.decode("utf-8", "surrogateescape").split("\0")[:-1]
    for before, after in zip(parts[1::3], parts[2::3], strict=True):
        parent[root(before)] = root(after)
    uneven = {p for p, (_, a, b) in changes.items() if a is None or b is None}
    for index in (good_index, bad_index):
        for src, dst in _links(index, tuple(changes), uneven):
            parent[root(src)] = root(dst)
    out: dict[str, list[str]] = {}
    for path in sorted(changes):
        out.setdefault(root(path), []).append(path)
    return sorted(tuple(v) for v in out.values())


class Reach:
    """Code the failing test can run into, found by following names from the test method outwards."""

    def __init__(self, index: Index, path: str, test_id: str) -> None:
        self.index = index
        self.symbols: dict[tuple[str, str], tuple[int, int]] = {}
        self.files: dict[str, int] = {}
        self.references: dict[str, int] = {}
        self._edges: dict[str, list[tuple[str, str, int, str | None, str | None, str | None, str]]] = {}
        self._known: dict[str, dict[str, tuple[int, int]]] = {}
        self._walk_files(path)
        self._walk_symbols(path, test_id)

    def _outgoing(self, path: str) -> list[tuple[str, str, int, str | None, str | None, str | None, str]]:
        if path not in self._edges:
            self._edges[path] = self.index.db.execute(
                "SELECT kind,dst,line,caller,symbol,names,coalesce(target,'') FROM edges"
                " WHERE src=? AND dst IS NOT NULL"
                " AND (status='resolved' OR (status='lexical' AND kind IN ('file-ref', 'module-ref')))"
                " ORDER BY dst,id",
                (path,),
            ).fetchall()
        return self._edges[path]

    def _walk_files(self, path: str) -> None:
        queue = deque([(path, 0)])
        while queue and len(self.files) < MAX_REACHED:
            at, depth = queue.popleft()
            if at in self.files:
                continue
            self.files[at] = depth
            children = {dst for kind, dst, *_ in self._outgoing(at) if kind in IMPORTS or kind == "call"}
            queue.extend((dst, depth + 1) for dst in sorted(children) if dst not in self.files)

    def _spans(self, path: str) -> dict[str, tuple[int, int]]:
        if path not in self._known:
            rows = self.index.db.execute(
                'SELECT s.qualname,s.start,s."end" FROM symbols s JOIN files f ON f.id=s.file WHERE f.path=? '
                "ORDER BY s.id DESC",
                (path,),
            )
            self._known[path] = {name: (start, end) for name, start, end in rows}
        return self._known[path]

    def text(self, path: str, name: str | None = None) -> str:
        try:
            if name is None:
                return self.index.data(path).decode(errors="replace")
            return self.index.lines(path, *self._spans(path)[name]).decode(errors="replace")
        except (QueryError, KeyError):
            return ""

    def _walk_symbols(self, path: str, test_id: str) -> None:
        test = self.index.test_symbol(path, test_id)
        if test is None:
            return
        owner, sep, _ = test.name.rpartition(".")
        hooks = (f"{owner}.{name}" for name in ("setUp", "setUpClass", "tearDown")) if sep else ()
        exact = deque([(path, test.name, 0)])
        inferred = deque((path, name, 0) for name in hooks if name in self._spans(path))
        while (exact or inferred) and len(self.symbols) < MAX_REACHED:
            strength = 0 if exact else 1
            at, name, depth = (exact if exact else inferred).popleft()
            bounds = self._spans(at).get(name)
            if (at, name) in self.symbols or bounds is None:
                continue
            self.symbols[(at, name)] = strength, depth
            words = identifiers(at, self.text(at, name))
            owner, _, _ = name.rpartition(".")
            for other in self._spans(at):
                container, _, leaf = other.rpartition(".")
                if leaf in words and container in ("", owner) and (at, other) not in self.symbols:
                    inferred.append((at, other, depth + 1))
            for kind, dst, line, caller, uid, names, specifier in self._outgoing(at):
                if kind == "call" and caller and uid and _symbol(caller) == name and bounds[0] <= line <= bounds[1]:
                    (inferred if strength else exact).append((dst, _symbol(uid), depth + 1))
                elif kind in ("file-ref", "module-ref") and bounds[0] <= line <= bounds[1]:
                    self.references.setdefault(dst, depth + 1)
                elif kind in IMPORTS:
                    pairs = import_bindings(kind, names, specifier)
                    if not pairs:
                        continue
                    there = self._spans(dst)
                    for imported, local in pairs:
                        if local in words and imported in there:
                            inferred.append((dst, imported, depth + 1))
                        elif (imported == "*" and local == "*") or (imported in ("*module*", "*") and local in words):
                            inferred.extend((dst, n, depth + 1) for n in there if n.rsplit(".", 1)[-1] in words)


def _symbol(uid: str) -> str:
    return uid.partition("#")[2].rsplit("@", 1)[0]


def rank(
    arm: Arm, git: Git, good: str, bad: str, good_index: Index | None, bad_index: Index, symptom: Symptom,
    hints: Sequence[Hint] = (), past: Mapping[str, int] | None = None,
) -> list[Candidate]:  # fmt: skip
    """`past` counts, per path, earlier failures with this fingerprint whose cause that path turned out to be."""
    earlier = past or {}
    groups = group(git, good, bad, good_index, bad_index)
    out = []
    if arm == "fingerprint":
        for paths in groups:
            c = Candidate(paths, kind_of(paths[0]))
            if n := sum(earlier.get(p, 0) for p in paths):
                c.score = 100 * n
                c.supports.append(f"{n} earlier failures with this fingerprint had their cause here")
            else:
                c.against.append("No earlier failure with this fingerprint had its cause here")
            out.append(c)
        return sorted(out, key=lambda c: (-c.score, c.paths))

    reach = Reach(bad_index, symptom.test_path, symptom.test_id)
    said = set(WORD.findall(symptom.message or ""))
    names = {path for paths in groups for path in paths if kind_of(path) == "data" and path not in reach.files}
    # A bare filename is weaker than an indexed reference and only applies beside the code that names it.
    spoken = {key: reach.text(*key) for key in reach.symbols} if names else {}
    packages = report(git, good, bad, bad_index, reach.files) if any(reader(p) for g in groups for p in g) else None
    for paths in groups:
        kinds = [kind_of(p) for p in paths]
        c = Candidate(paths, next((k for k in ("source", "test", "data") if k in kinds), kinds[0]))
        best = 0
        symbols: list[str] = []
        for path in paths:
            differ = changed_symbols(good_index, bad_index, path) if path.endswith(CODE) else set()
            symbols += sorted(differ)
            hit = sorted((*reach.symbols[(path, n)], n) for n in differ if (path, n) in reach.symbols)
            if hit and good_index:
                changes = {c["symbol"]: c["change"] for c in symbol_changes(good_index, bad_index, path)}
                real = [h for h in hit if changes.get(h[2]) != "comments_or_layout"]
                if not real and path != symptom.test_path:
                    c.against.append(f"Only comments or layout differ in {hit[0][2]}"[:500])
                    best = max(best, 2)
                    continue
                hit = real or hit
            base = posixpath.basename(path)
            if path == symptom.test_path:
                test = bad_index.test_symbol(path, symptom.test_id)
                if test is not None and test.name in differ:
                    best = max(best, 45)
                    c.supports.append("The failing test itself changed")
                else:
                    best = max(best, 20 if hit else 8)
                    c.against.append("The test file changed, but not the failing test")
            elif hit:
                strength, depth, symbol = hit[0]
                best = max(best, (64 if strength == 0 else 56) - 4 * min(depth, 8))
                evidence = "indexed calls" if strength == 0 else "lexical references"
                c.supports.append(f"The failing test reaches changed {symbol} in {depth} steps via {evidence}"[:500])
            elif path in reach.references:
                best = max(best, 50)
                c.supports.append(f"The reached code has an indexed reference to {path}"[:500])
            elif path in names and any(path == posixpath.join(posixpath.dirname(src), base) and base in t
                                       for (src, _), t in spoken.items()):  # fmt: skip
                best = max(best, 50)
                c.supports.append(f"Code that the failing test reaches names {base}"[:500])
            elif path in reach.files:
                best = max(best, 25 - 2 * min(reach.files[path], 8))
                c.supports.append(f"The failing test loads this file in {reach.files[path]} steps")
                if differ:
                    c.against.append("It does not seem to reach what changed in it")
            if said & ({n.rsplit(".", 1)[-1] for n in differ} | {posixpath.splitext(base)[0]}):
                c.against.append("The message mentions it. A message alone supplies no dependency evidence")
            if path.endswith(CODE) and not differ and path in reach.files:
                best -= 10
                c.against.append("No function, class or constant differs")
        if not c.supports:
            locks = [p for p in paths if packages and reader(p) and p not in packages["unread"]]
            moved = [r for r in packages["changes"] if r["lock"] in paths] if packages else []
            loaded = [r for r in moved if r["loaded_by"]]
            if loaded:
                best = 40 + 15 * any(r["package"].lower() in (symptom.message or "").lower() for r in loaded)
                c.supports += [
                    f"The failing test loads {r['package']}, which went from {'/'.join(r['before']) or 'nothing'} to "
                    f"{'/'.join(r['after']) or 'nothing'}"[:500]
                    for r in loaded[:5]
                ]
            elif locks and len(locks) == len(paths) and not moved:
                best = 3
                c.against.append("No resolved package version differs")
            elif set(kinds) & {"dependency", "configuration"}:
                best = 12
                c.supports.append("It can affect every test")
            else:
                c.against.append("No path from the failing test to it is known")
        if arm == "graph_lessons":
            known = {h.lesson for h in hints if h.path in paths and (h.symbol in symbols or not symbols)}
            if known:
                best += 40
                c.lessons = sorted(known)
                c.supports.append("A verified lesson describes a defect at this place")
            if n := sum(earlier.get(p, 0) for p in paths):
                best += 12
                c.supports.append(f"{n} earlier failures with this fingerprint had their cause here")
        c.score, c.symbols = best, tuple(symbols)
        out.append(c)
    return sorted(out, key=lambda c: (-c.score, c.paths))

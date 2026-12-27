"""Which code calculates, exposes, shows, tests and hosts something, at one indexed commit.

Every link says how it is known. `resolved` follows the upstream parser. `names` is a text match in code: the file
writes the identifier, and nothing proves what it does with it. `declared` comes from a configuration or image file and
says what is meant to run, never what runs now.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict, deque
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from gefi_model.adapters.repo.manifests import cloudflare_map
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.services import endpoints, python_calls

LANGUAGES = ("typescript", "javascript", "python", "rust")
LIVE = ("canonical", "transitional")
_ID = re.compile(rb"[A-Za-z][A-Za-z0-9]*(?:[-_.][A-Za-z0-9]+)+")
_COMMENT = re.compile(rb"\s*(//|/?\*|#(?!\[))")
_WORD = re.compile(r"[A-Za-z_]\w*")
_PAGE = re.compile(r"(^|/)(page|layout)\.(tsx|jsx)$")
_IMAGE = re.compile(r"(^|/)(Dockerfile(\.[\w-]+)?|[\w-]+\.Dockerfile)$")
_CALLABLE = ("function", "class", "method", "struct", "enum", "trait")
MAX_FUNCTIONS = 400


class Links:
    """Answers over one index. What several questions share is read once."""

    def __init__(self, index: Index) -> None:
        self.index = index
        self.shared: dict[str, Any] = {}  # for the callers of one object, so that they read the records once
        self._users: dict[str, set[str]] | None = None
        self._routes: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
        self._parts: list[dict[str, Any]] | None = None
        self._ends: list[dict[str, Any]] | None = None
        self._roots: tuple[set[str], set[str]] | None = None

    # -- code ----------------------------------------------------------------------------------------------------

    def _names(self, path: str) -> dict[str, tuple[int, int, str]]:
        rows = self.index.db.execute(
            'SELECT s.qualname,s.start,s."end",s.kind FROM symbols s JOIN files f ON f.id=s.file WHERE f.path=? '
            "ORDER BY s.id DESC",
            (path,),
        )
        return {name: (start, end, kind) for name, start, end, kind in rows}

    def functions(self, path: str, name: str) -> list[dict[str, Any]]:
        """The function and what it calls inside the repository, nearest first.

        Calls to another file come from the upstream parser. It holds no edge for a call inside one file, and none for a
        call in Rust. In Python these come from the syntax tree (`syntax`), elsewhere from names in the text (`names`).
        """
        known: dict[str, dict[str, tuple[int, int, str]]] = {path: self._names(path)}
        if name not in known[path]:
            raise QueryError("symbol_unknown", f"{path}#{name}")
        found: dict[tuple[str, str], dict[str, Any]] = {}
        queue: deque[tuple[str, str, int, str]] = deque([(path, name, 0, "entry")])
        while queue and len(found) < MAX_FUNCTIONS:
            at, who, hops, basis = queue.popleft()
            if (at, who) in found:
                continue
            start, end, kind = known[at][who]
            found[(at, who)] = {
                "path": at, "symbol": who, "kind": kind, "line_start": start, "line_end": end, "hops": hops,
                "basis": basis,
            }  # fmt: skip
            queue += ((dst, other, hops + 1, why) for dst, other, why in self._nearby(known, at, who))
            called = self.index.db.execute(
                "SELECT DISTINCT dst,symbol FROM edges WHERE src=? AND kind='call' AND status='resolved' "
                "AND caller LIKE ? ORDER BY dst,symbol",
                (at, f"{at}#{who}@%"),
            )
            for dst, uid in called.fetchall():
                target = (uid or "").split("#")[-1].rsplit("@", 1)[0]
                if dst not in known:
                    known[dst] = self._names(dst)
                if target in known[dst]:
                    queue.append((dst, target, hops + 1, "resolved"))
        return list(found.values())

    def _nearby(
        self, known: dict[str, dict[str, tuple[int, int, str]]], at: str, who: str
    ) -> list[tuple[str, str, str]]:
        if at.endswith(".py") and (used := python_calls(self.index.data(at), who)) is not None:
            return [(at, name, "syntax") for name in sorted(used) if name in known[at]]
        start, end, _ = known[at][who]
        words = set(_WORD.findall(self.index.lines(at, start, end).decode(errors="replace")))
        out = [(at, n, "names") for n, (_, _, k) in known[at].items() if n != who and k in _CALLABLE and n in words]
        if at.endswith(".rs"):
            rows = self.index.db.execute(
                "SELECT DISTINCT dst,names FROM edges WHERE src=? AND kind='use' AND status='resolved'", (at,)
            )
            for dst, names in rows.fetchall():
                if dst not in known:
                    known[dst] = self._names(dst)
                pairs = json.loads(names or "[]")
                out += [(dst, there, "names") for there, here in pairs if here in words and there in known[dst]]
        return out

    def users(self, path: str, limit: int = 4000) -> dict[str, int]:
        """Non-test files that load `path`, directly or through others, with the number of steps."""
        if self._users is None:
            self._users = defaultdict(set)
            for src, dst in self.index.db.execute(
                "SELECT DISTINCT e.src,e.dst FROM edges e JOIN files f ON f.path=e.src WHERE e.status='resolved' "
                "AND e.dst IS NOT NULL AND f.test=0 AND e.kind IN "
                "('import','require','reexport','use','mod','dynamic-import')"
            ):
                self._users[dst].add(src)
        found = {path: 0}
        queue = deque([path])
        while queue and len(found) < limit:
            at = queue.popleft()
            for src in sorted(self._users.get(at, ())):
                if src not in found:
                    found[src] = found[at] + 1
                    queue.append(src)
        del found[path]
        return found

    def naming(self, names: Collection[str]) -> dict[str, list[dict[str, Any]]]:
        """Live, non-test code that writes one of these identifiers outside a comment line: {identifier: places}."""
        wanted = {n.encode() for n in names if n}
        out: dict[str, list[dict[str, Any]]] = {n: [] for n in names}
        rows = self.index.db.execute(
            "SELECT path,blob FROM files WHERE status='ok' AND test=0 AND language IN (?,?,?,?) AND class IN (?,?) "
            "ORDER BY path",
            (*LANGUAGES, *LIVE),
        ).fetchall()
        for at in range(0, len(rows), 500):
            blobs = self.index.git.blobs(blob for _, blob in rows[at : at + 500])
            for path, blob in rows[at : at + 500]:
                if not wanted.intersection(_ID.findall(blobs[blob])):
                    continue
                seen: set[bytes] = set()
                for number, line in enumerate(blobs[blob].split(b"\n"), 1):
                    if _COMMENT.match(line):
                        continue
                    for word in wanted.intersection(_ID.findall(line)) - seen:
                        seen.add(word)
                        out[word.decode()].append({"path": path, "line": number})
        return out

    # -- API and UI ----------------------------------------------------------------------------------------------

    def side(self, path: str) -> str | None:
        """`api` for a package that registers routes, `ui` for one with pages."""
        if self._roots is None:
            apis = {_package(r["file"]) for r in self.index.routes() if self.index.file(r["file"])[2] in LIVE}
            pages = {_package(p) for (p,) in self.index.db.execute("SELECT path FROM files") if _PAGE.search(p)}
            self._roots = (apis, pages - apis)
        home = _package(path)
        return "api" if home in self._roots[0] else "ui" if home in self._roots[1] else None

    def routes(self, path: str, symbol: str | None = None) -> list[dict[str, Any]]:
        """Routes that a proven or likely chain of uses leads to. A weaker chain is counted by `impact` only."""
        key = (path, symbol)
        if key not in self._routes:
            here = [r for r in self.index.routes(path) if symbol == f"route {r['method']} {r['path']}"]
            found = {(r["method"], r["path"]): {**_route(r), "certainty": "proven", "chain": []} for r in here}
            try:
                reached = self.index.impact(f"{path}#{symbol}" if symbol else path, depth=6, limit=2000).affected
            except QueryError:
                reached = []
            table = {(r["file"], f"route {r['method']} {r['path']}"): r for r in self.index.routes()}
            for item in reached:
                route = table.get((item["path"], item["symbol"] or ""))
                if route and item["certainty"] != "possible":
                    found.setdefault(
                        (route["method"], route["path"]),
                        {**_route(route), "certainty": item["certainty"], "chain": item["chain"]},
                    )
            self._routes[key] = list(found.values())
        return self._routes[key]

    def pages(self, path: str) -> list[dict[str, Any]]:
        """Pages that load this file. Loading is certain; showing the thing that was asked about is not."""
        found = {**self.users(path), path: 0}
        return [{"path": p, "hops": n} for p, n in sorted(found.items(), key=lambda x: (x[1], x[0])) if _PAGE.search(p)]

    def callers(self, routes: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Code of the user interface that writes the address of one of these routes."""
        names = {f"{r['method']} {r['path']}" for r in routes}
        rows = self.index.db.execute(
            "SELECT e.src,e.line,e.detail FROM edges e JOIN files f ON f.path=e.src WHERE e.kind='http-ref' "
            "AND e.status='lexical' AND f.test=0 ORDER BY e.src,e.line,e.detail"
        ).fetchall()
        return [
            {"path": s, "line": n, "route": d, "basis": "names"}
            for s, n, d in rows
            if d in names and self.side(s) == "ui"
        ]

    def endpoints(self) -> list[dict[str, Any]]:
        """Endpoints of the Python and Rust services, with the code that writes their address."""
        if self._ends is None:
            self._ends = endpoints(self.index)
        return self._ends

    # -- tests and hosting ---------------------------------------------------------------------------------------

    def tests(self, path: str, symbol: str | None = None) -> list[dict[str, Any]]:
        reached = self.index.impact(f"{path}#{symbol}" if symbol else path, depth=3).affected
        best: dict[str, dict[str, Any]] = {}
        for item in reached:
            if item["test"] and item["certainty"] != "possible":
                best.setdefault(item["path"], {k: item[k] for k in ("path", "certainty", "hops")})
        return list(best.values())

    def components(self) -> list[dict[str, Any]]:
        """Workers and container images as their files declare them."""
        if self._parts is None:
            self._parts = [
                {
                    "kind": "worker", "name": w["name"], "declared_in": w["path"], "entry": w["main"],
                    "entry_exists": w["main_exists"], "folder": posixpath.dirname(w["path"]), "class": w["class"],
                }
                for w in cloudflare_map(self.index)["workers"]
            ] + self._images()  # fmt: skip
        return self._parts

    def _images(self) -> list[dict[str, Any]]:
        tree = self.index.git.ls_tree(self.index.commit)
        folders = {p[:at] for p in tree for at, c in enumerate(p) if c == "/"}
        out = []
        for path in sorted(p for p in tree if _IMAGE.search(p) and "/fixtures/" not in p):
            text = self.index.git.blobs([tree[path][1]])[tree[path][1]].decode(errors="replace")
            copied = []
            for line in text.replace("\\\n", " ").split("\n"):
                words = line.split()
                if words[:1] in (["COPY"], ["ADD"]) and not any(w.startswith("--from=") for w in words):
                    copied += [w for w in words[1:-1] if not w.startswith("--")]
            # The build context is not in the file. It is the folder above it under which every source exists.
            context = self._context(path, copied, tree, folders)
            out.append(
                {
                    "kind": "image", "name": posixpath.basename(path), "declared_in": path,
                    "context": context, "class": self.index.file(path)[2],
                    "copies": [posixpath.normpath(posixpath.join(context, c)) for c in copied]
                    if context is not None else [],
                }
            )  # fmt: skip
        return out

    @staticmethod
    def _context(path: str, copied: list[str], tree: Collection[str], folders: Collection[str]) -> str | None:
        fits = []
        for home in (*_above(posixpath.dirname(path)), "") if copied else ():
            full = [posixpath.normpath(posixpath.join(home, c)) for c in copied]
            if all(f in tree or f in folders for f in full):
                fits.append(home)
        return fits[0] if len(fits) == 1 else None

    def hosts(self, path: str) -> list[dict[str, Any]]:
        """Components whose files say that they contain this file. None is an answer too: no file says it."""
        loads = {**self.users(path), path: 0}
        out = []
        for part in self.components():
            row = {k: part[k] for k in ("kind", "name", "declared_in", "class")}
            if part["kind"] == "image":
                source = next((c for c in part["copies"] if path == c or path.startswith(c + "/")), None)
                if source is not None:
                    out.append({**row, "basis": "copied", "through": source})
            elif part["entry"] in loads:
                out.append({**row, "basis": "entry_loads_it", "through": part["entry"]})
            elif part["entry_exists"] is False and part["folder"] and path.startswith(part["folder"] + "/"):
                # The entry is a build product, so only the folder connects the two.
                out.append({**row, "basis": "same_folder_as_a_built_entry", "through": part["folder"]})
        return out


def _above(folder: str) -> list[str]:
    out = []
    while folder:
        out.append(folder)
        folder = posixpath.dirname(folder)
    return out


def _package(path: str) -> str:
    """The folder above `src/` or `app/`, which is where a package of either kind keeps its code."""
    head, mark, _ = f"/{path}".partition("/src/")
    if not mark:
        head = posixpath.dirname(path)
    return head.lstrip("/")


def _route(route: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "method": route["method"], "path": route["path"], "file": route["file"], "line": route["start"],
        "contracts": json.loads(route["contracts"] or "[]"),
    }  # fmt: skip

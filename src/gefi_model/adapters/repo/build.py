"""Turn one commit into one SQLite database: files, symbols, text units, edges, routes, tables, migrations and jobs.

Input is Git objects plus the documents the pinned upstream package produces for the same commit. The database keeps
positions, never source text: a reader fetches the text from Git by blob id, so a citation cannot drift from its source.
Row order is fixed, so a clean rebuild and an incremental one give the same logical digest.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo import extract, members
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.overlay import OWNERSHIP, Overlay, is_test, withheld
from gefi_model.adapters.repo.upstream.reconcile import adr_status

VERSION = "gefi-model-index/3"
# Import roots that GeFi's own CI puts on PYTHONPATH. Without them upstream reports these imports as unresolved.
PYTHON_ROOTS = (
    "platform/services/quant-engine",
    "platform/services/contracts",
    "platform/services/fl-coordinator",
    "platform/evaluation",
)
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, blob TEXT, mode TEXT, language TEXT,
  status TEXT, lines INTEGER, class TEXT, rule TEXT, owner TEXT, decision TEXT, authority TEXT, test INTEGER);
CREATE TABLE symbols(id INTEGER PRIMARY KEY, file INTEGER, name TEXT, qualname TEXT, kind TEXT,
  container TEXT, start INTEGER, "end" INTEGER, exported INTEGER, digest TEXT, uid TEXT, source TEXT);
CREATE TABLE units(id INTEGER PRIMARY KEY, file INTEGER, kind TEXT, name TEXT, start INTEGER, "end" INTEGER);
CREATE VIRTUAL TABLE terms USING fts5(name, path, body, content='', tokenize='porter unicode61');
CREATE TABLE edges(id INTEGER PRIMARY KEY, kind TEXT, status TEXT, src TEXT, line INTEGER, caller TEXT, dst TEXT,
  symbol TEXT, target TEXT, names TEXT, detail TEXT);
CREATE TABLE decisions(id TEXT PRIMARY KEY, path TEXT, title TEXT, status TEXT, line INTEGER);
CREATE TABLE routes(id INTEGER PRIMARY KEY, method TEXT, path TEXT, status TEXT, file TEXT, start INTEGER,
  "end" INTEGER, contracts TEXT);
CREATE TABLE tables(id INTEGER PRIMARY KEY, name TEXT, folder TEXT, dialect TEXT, file TEXT, line INTEGER,
  columns TEXT);
CREATE TABLE migrations(id INTEGER PRIMARY KEY, folder TEXT, position INTEGER, tag TEXT, file TEXT, blob TEXT);
CREATE TABLE jobs(id INTEGER PRIMARY KEY, workflow TEXT, job TEXT, name TEXT, needs TEXT, uses TEXT, start INTEGER,
  "end" INTEGER);
"""
INDEXES = """
CREATE INDEX symbols_name ON symbols(name COLLATE NOCASE);
CREATE INDEX symbols_file ON symbols(file, start);
CREATE INDEX symbols_uid ON symbols(uid);
CREATE INDEX units_file ON units(file, start);
CREATE INDEX edges_src ON edges(src, kind);
CREATE INDEX edges_dst ON edges(dst, kind);
CREATE INDEX tables_name ON tables(name);
"""
CONTENT = ("files", "symbols", "units", "edges", "decisions", "routes", "tables", "migrations", "jobs")

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*|\d+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def split_terms(text: str) -> str:
    """Identifiers as written plus their camel-case parts: `openRunway` gives `openRunway open Runway`."""
    return " ".join(map(_expand, _WORD.findall(text)))


@lru_cache(maxsize=200_000)  # code repeats its words, so most of them are split once
def _expand(word: str) -> str:
    if word.islower() or word.isupper() or word[1:].islower():
        return word
    parts = _CAMEL.findall(word)
    return " ".join([word, *parts]) if len(parts) > 1 else word


def code_units(symbols: list[dict[str, Any]], total: int) -> list[extract.Section]:
    """One unit per symbol, and `module` units for the lines no symbol covers, such as imports and test calls.

    A symbol that contains others ends where its first member starts, so no line is counted twice.
    """
    spans = sorted((s["startLine"], s["endLine"], s["qualname"], s["kind"]) for s in symbols)
    out: list[extract.Section] = []
    covered = 0
    for position, (start, end, name, kind) in enumerate(spans):
        if start > covered + 1:
            out += extract.windows("(module)", covered + 1, start - 1, "module")
        inner = next((s[0] for s in spans[position + 1 :] if start < s[0] <= end), None)
        last = max(start, inner - 1) if inner and kind in ("class", "impl", "mod", "trait", "function") else end
        out += extract.windows(name, start, last, kind)
        covered = max(covered, last if inner else end)
    if covered < total:
        out += extract.windows("(module)", covered + 1, total, "module")
    return out


class Builder:
    def __init__(self, git: Git, commit: str, answer: dict[str, Any], target: Path, use_members: bool = True) -> None:
        self.git, self.commit, self.answer = git, git.commit(commit), answer
        self.db = sqlite3.connect(target)
        self.db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA page_size=8192;" + SCHEMA)
        self.tree = git.ls_tree(self.commit)
        self.paths = frozenset(self.tree)
        self.hash = hashlib.sha256()
        self.members, self.member_state = members.load() if use_members else (None, "off")
        self.http: list[tuple[str, extract.Link]] = []
        self.links: list[tuple[str, extract.Link]] = []
        self.named: list[tuple[str, extract.Link]] = []
        self.mapped: list[tuple[str, extract.Link]] = []
        self.adr_mentions: list[tuple[str, int, str]] = []
        self.unit_id = 0

    def build(self) -> str:
        """Fill the database and return its logical digest."""
        records = {f["path"]: f for f in self.answer["index"]["files"]}
        entry = self.tree.get(OWNERSHIP)
        overlay = Overlay(self.git.blobs([entry[1]])[entry[1]] if entry else None)
        sizes = self._sizes()
        batch: list[tuple[int, str, dict[str, Any] | None]] = []
        for number, path in enumerate(sorted(self.paths), 1):
            batch.append((number, path, records.get(path)))
            if len(batch) == 500:
                self._files(batch, overlay, sizes)
                batch = []
        self._files(batch, overlay, sizes)
        self._documents()
        self._edges()
        self.db.executescript(INDEXES)
        digest = self._digest()
        meta = {
            "version": VERSION,
            "commit": self.commit,
            "tree": self.git.tree_id(self.commit),
            "digest": digest,
            "upstream_commit": self.answer["upstream"]["commit"],
            "upstream_index": self.answer["index"]["digest"],
            "upstream_graph": self.answer["graph"]["digest"],
            "python_roots": json.dumps(self.answer["graph"]["pythonRoots"]),
            "ownership": overlay.status,
            "class_members": self.member_state,
            "codeowners": self.answer["graph"]["ownership"]["status"],
            "limitations": json.dumps(
                [
                    *self.answer["graph"]["limitations"],
                    *self.answer["routes"]["limitations"],
                    *self.answer["migrations"]["limitations"],
                    "HTTP, document, workflow, table, file and module links are text matches (status `lexical`)",
                    "Source text of credentials, sealed evaluation files and evidence JSON is not indexed",
                ]
            ),
        }
        self.db.executemany("INSERT INTO meta VALUES(?,?)", sorted(meta.items()))
        self.db.execute("INSERT INTO terms(terms) VALUES('optimize')")
        self.db.commit()
        self.db.close()
        return digest

    def _sizes(self) -> dict[str, int]:
        out = {}
        for line in self.git.run("ls-tree", "-r", "-l", "-z", "--full-tree", self.commit).split(b"\x00"):
            if line:
                meta, path = line.split(b"\t", 1)
                size = meta.split()[3]
                out[path.decode("utf-8", "surrogateescape")] = int(size) if size != b"-" else 0
        return out

    def _files(
        self, batch: list[tuple[int, str, dict[str, Any] | None]], overlay: Overlay, sizes: dict[str, int]
    ) -> None:
        plan = []
        for number, path, record in batch:
            mode, blob = self.tree[path]
            hidden = withheld(path)
            language = (record or {}).get("language") or extract.language_of(path)
            code = record is not None and record["status"] == "ok"
            if hidden:
                status = f"withheld:{hidden}"
            elif mode not in ("100644", "100755"):
                status = "not_indexed:mode"
            elif code:
                status = "ok"
            elif record is not None and record["status"] != "not_indexed:language":
                status = record["status"]
            else:
                status = extract.skipped_reason(path, sizes[path]) or "ok"
            plan.append((number, path, record if code else None, mode, blob, language, status))
        contents = self.git.blobs(p[4] for p in plan if p[6] == "ok")
        for number, path, record, mode, blob, language, status in plan:
            text = extract.text_of(contents[blob]) if status == "ok" else None
            if status == "ok" and text is None:
                status = "skipped:not_text"
            place = overlay.place(path)
            lines = extract.line_count(text) if text is not None else None
            self.db.execute(
                "INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    number, _clean(path), blob, mode, language, status, lines, place.kind, place.rule, place.owner,
                    place.decision, place.authority, int(is_test(path)),
                ),
            )  # fmt: skip
            if text is None:
                continue
            if record is not None:
                symbols = self._symbols(number, path, record, contents[blob])
                sections = code_units(symbols, lines or 0)
                self.mapped += [(path, link) for link in extract.table_links(text)]
                self.http += [(path, link) for link in extract.http_links(text)]
                self.named += [(path, link) for link in extract.literal_links(text)]
            else:
                sections = extract.sections(path, text)
                if language in ("markdown", "yaml", "shell"):
                    self.links += [(path, link) for link in extract.path_links(text)]
            if record is not None or language in ("yaml", "shell"):
                self.named += [(path, link) for link in extract.module_links(text)]
            self.adr_mentions += [
                (path, n, m[1])
                for n, line in enumerate(text.split("\n"), 1)
                if "ADR" in line
                for m in re.finditer(r"\bADR-?(\d{3,4})\b", line)
            ]
            self._units(number, path, text, sections)
            if path.startswith(".github/workflows/") and language == "yaml":
                for job in extract.workflow_jobs(text):
                    self.db.execute(
                        'INSERT INTO jobs(workflow,job,name,needs,uses,start,"end") VALUES(?,?,?,?,?,?,?)',
                        (
                            path,
                            job["job"],
                            job["name"],
                            json.dumps(job["needs"]),
                            job["uses"],
                            job["start"],
                            job["end"],
                        ),
                    )
            if found := re.search(r"/ADR-?(\d{3,4})[^/]*\.md$", path):
                title = next((line.lstrip("# ") for line in text.split("\n") if line.startswith("# ")), path)
                status_line = next((n for n, x in enumerate(text.split("\n")[:15], 1) if "status" in x.lower()), 1)
                self.db.execute(
                    "INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?)",
                    (found[1].zfill(4), path, title, adr_status(text), status_line),
                )

    def _symbols(self, number: int, path: str, record: dict[str, Any], data: bytes) -> list[dict[str, Any]]:
        symbols = [{**s, "source": "upstream"} for s in record["symbols"]]
        if self.members and record["language"] == "typescript" and any(s["kind"] == "class" for s in symbols):
            for owner, name, start, end in self.members(path, data):
                symbols.append(
                    {
                        "name": name, "qualname": f"{owner}.{name}", "kind": "method", "container": owner,
                        "startLine": start, "endLine": end,
                        "exported": None, "digest": None, "id": f"{path}#{owner}.{name}@method",
                        "source": "tree-sitter",
                    }
                )  # fmt: skip
        symbols.sort(key=lambda s: (s["startLine"], s["endLine"], s["qualname"], s["kind"]))
        self.db.executemany(
            'INSERT INTO symbols(file,name,qualname,kind,container,start,"end",exported,digest,uid,source) '
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    number, s["name"], s["qualname"], s["kind"], s["container"], s["startLine"], s["endLine"],
                    s["exported"], s["digest"], s["id"], s["source"],
                )
                for s in symbols
            ],
        )  # fmt: skip
        return symbols

    def _units(self, number: int, path: str, text: str, sections: Iterable[extract.Section]) -> None:
        lines, where = text.split("\n"), split_terms(path)
        for section in sections:
            body = split_terms("\n".join(lines[section.start - 1 : section.end]))
            if not body:
                continue
            self.unit_id += 1
            self.hash.update(body.encode())
            self.db.execute(
                "INSERT INTO units VALUES(?,?,?,?,?,?)",
                (self.unit_id, number, section.kind, section.name[:200], section.start, section.end),
            )
            self.db.execute(
                "INSERT INTO terms(rowid,name,path,body) VALUES(?,?,?,?)",
                (self.unit_id, split_terms(section.name), where, body),
            )

    def _documents(self) -> None:
        for route in self.answer["routes"]["routes"]:
            contracts = [f"{c['imported']}@{c['to']}" for c in route["contracts"] if c["status"] == "resolved"]
            self.db.execute(
                'INSERT INTO routes(method,path,status,file,start,"end",contracts) VALUES(?,?,?,?,?,?,?)',
                (
                    route["method"], route["path"], route["pathStatus"], route["file"], route["line"], route["endLine"],
                    json.dumps(sorted(contracts)),
                ),
            )  # fmt: skip
        for group in self.answer["migrations"]["sets"]:
            for name, table in sorted(group["tables"].items()):
                at = table["definedAt"]
                self.db.execute(
                    "INSERT INTO tables(name,folder,dialect,file,line,columns) VALUES(?,?,?,?,?,?)",
                    (
                        name,
                        group["dir"],
                        group["dialect"],
                        at["file"],
                        at["line"],
                        json.dumps(sorted(table["columns"])),
                    ),
                )
            for step in group["migrations"]:
                self.db.execute(
                    "INSERT INTO migrations(folder,position,tag,file,blob) VALUES(?,?,?,?,?)",
                    (group["dir"], step["position"], step.get("tag"), step["file"], step["blob"]),
                )

    def _edge_rows(self) -> Iterator[tuple[Any, ...]]:
        """(kind, status, src, line, caller, dst, symbol, target, names, detail)"""
        for e in self.answer["graph"]["edges"]:
            detail = e.get("reason") or e.get("via")
            names = json.dumps([[n["imported"], n["local"]] for n in e["names"]]) if e["names"] else None
            to, symbol = e.get("to"), e.get("toSymbol")
            if e["kind"] == "call" and to and symbol and (defined := symbol.split("#", 1)[0]) != to:
                # The parser names the module that was imported. The function may be defined behind it.
                to, detail = defined, f"through {to}"
            yield (
                e["kind"], e["status"], e["from"], e["line"], e.get("caller"), to, symbol,
                e["specifier"], names, detail,
            )  # fmt: skip
        routes: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for route in self.answer["routes"]["routes"]:
            if route["path"]:
                routes.setdefault(extract.route_key(route["path"]), []).append(route)
        for path, link in self.http:
            matches = routes.get(extract.route_key(link.target), ())
            if not matches:
                yield ("http-ref", "unresolved", path, link.line, None, None, None, link.target, None, "no_such_route")
            for route in matches:
                if route["file"] != path:
                    name = f"{route['method']} {route['path']}"
                    yield ("http-ref", "lexical", path, link.line, None, route["file"], None, link.target, None, name)
        tables: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for group in self.answer["migrations"]["sets"]:
            for name, table in group["tables"].items():
                tables.setdefault(name, []).append((group["dir"], table))
                for mention in table["testMentions"]:
                    test = mention.get("path") or mention.get("file")
                    yield (
                        "table-test", "lexical", test, mention["lines"][0], None, table["definedAt"]["file"], None,
                        name, None, "whole_word",
                    )  # fmt: skip
        for path, link in self.mapped:
            found = _nearest(path, tables.get(link.target, []))
            file = found["definedAt"]["file"] if found else None
            state = "lexical" if found else "unresolved"
            yield ("table-map", state, path, link.line, None, file, None, link.target, None, "pg_table_name")
        ends = extract.suffixes(sorted(self.paths))
        folders = frozenset(p[:at] for p in self.paths for at, c in enumerate(p) if c == "/")
        for path, link in self.links:
            found_path, rule = extract.resolve_path(path, link.target, self.paths, folders, ends)
            state = "lexical" if found_path else "unresolved"
            kind = "workflow-ref" if path.startswith(".github/") else "doc-ref"
            yield (kind, state, path, link.line, None, found_path, None, link.target, None, rule)
        known = extract.modules(self.paths)
        loaded = {(e["from"], e["line"], e.get("to")) for e in self.answer["graph"]["edges"] if e["kind"] != "call"}
        for path, link in self.named:
            rule = "only_match"
            if link.kind == "module-ref":
                found_path = extract.resolve_module(link.target, known)
            else:
                found_path, rule = extract.resolve_path(path, link.target, self.paths, folders, {})
            # Most strings that look like a path or a module name nothing here, so an open one is no finding.
            if found_path and rule != "folder" and found_path != path and (path, link.line, found_path) not in loaded:
                yield (link.kind, "lexical", path, link.line, None, found_path, None, link.target, None, rule)
        decisions = dict(self.db.execute("SELECT id, path FROM decisions"))
        for path, line, number in self.adr_mentions:
            file = decisions.get(number.zfill(4))
            if file != path:
                state = "lexical" if file else "unresolved"
                yield ("adr-ref", state, path, line, None, file, None, f"ADR-{number.zfill(4)}", None, None)

    def _edges(self) -> None:
        hidden = {path for path in self.paths if withheld(path)}
        rows: set[tuple[Any, ...]] = {r for r in self._edge_rows() if r[2] not in hidden}
        ordered = sorted(rows, key=lambda r: ["" if v is None else str(v) for v in r])
        self.db.executemany(
            "INSERT INTO edges(kind,status,src,line,caller,dst,symbol,target,names,detail) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ordered,
        )

    def _digest(self) -> str:
        whole = hashlib.sha256(f"{VERSION}\n{self.commit}\n{self.member_state}\n".encode())
        whole.update(self.hash.digest())
        for table in CONTENT:
            for row in self.db.execute(f"SELECT * FROM {table} ORDER BY 1"):  # noqa: S608 - fixed names
                whole.update(json.dumps(row, ensure_ascii=True).encode() + b"\n")
        return whole.hexdigest()


def _nearest(path: str, found: list[tuple[str, dict[str, Any]]]) -> dict[str, Any] | None:
    """The table whose migration folder shares the longest directory prefix with `path`. None on a tie or no overlap."""

    def shared(folder: str) -> int:
        count = 0
        for a, b in zip(path.split("/"), folder.split("/"), strict=False):
            if a != b:
                break
            count += 1
        return count

    ranked = sorted(((shared(folder), folder, table) for folder, table in found), key=lambda r: (-r[0], r[1]))
    if not ranked or ranked[0][0] == 0 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return None
    return ranked[0][2]


def _clean(path: str) -> str:
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")

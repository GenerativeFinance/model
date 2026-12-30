"""Turn one commit into one SQLite database: files, symbols, text units, edges, routes, tables, migrations and jobs.

Input is Git objects plus the documents the pinned upstream package produces for the same commit. The database keeps
positions, never source text: a reader fetches the text from Git by blob id, so a citation cannot drift from its source.

A build may start from a checked copy of an earlier index (#185). Three kinds of row are treated differently:

- `facts` hold what the bytes of a blob say by themselves: lines, links, jobs. They are found by blob and language, so a
  renamed or copied file keeps them.
- `symbols`, `units` and `terms` belong to one path. They stay if path, blob, status and upstream record are the same.
- Everything else depends on the whole commit, such as ownership and where a link leads. It is made anew every time.

If the rules themselves changed, nothing is reused. The logical digest does not see row numbers, so a clean build and an
incremental one have the same.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import shutil
import sqlite3
import time
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cache, lru_cache
from importlib import metadata
from itertools import batched
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo import extract, members, overlay
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.adapters.repo.overlay import OWNERSHIP, Overlay, is_test, withheld
from gefi_model.adapters.repo.upstream import reconcile
from gefi_model.adapters.repo.upstream.reconcile import adr_status

VERSION = "gefi-model-index/4"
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
  status TEXT, lines INTEGER, class TEXT, rule TEXT, owner TEXT, decision TEXT, authority TEXT, test INTEGER,
  record TEXT);
CREATE TABLE facts(blob TEXT, language TEXT, body TEXT NOT NULL, PRIMARY KEY(blob, language)) WITHOUT ROWID;
CREATE TABLE symbols(id INTEGER PRIMARY KEY, file INTEGER, name TEXT, qualname TEXT, kind TEXT,
  container TEXT, start INTEGER, "end" INTEGER, exported INTEGER, digest TEXT, uid TEXT, source TEXT);
CREATE TABLE units(id INTEGER PRIMARY KEY, file INTEGER, kind TEXT, name TEXT, start INTEGER, "end" INTEGER,
  words TEXT);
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
# Content rows are maintained by SQLite while a generation is built on its checked private copy.
# Only indexes over globally rebuilt rows need dropping. On a clean build all indexes are made after loading rows.
CONTENT_INDEXES = """
CREATE INDEX IF NOT EXISTS symbols_name ON symbols(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS symbols_file ON symbols(file, start);
CREATE INDEX IF NOT EXISTS symbols_uid ON symbols(uid);
CREATE INDEX IF NOT EXISTS units_file ON units(file, start);
"""
GRAPH_INDEXES = """
CREATE INDEX edges_src ON edges(src, kind);
CREATE INDEX edges_dst ON edges(dst, kind);
CREATE INDEX tables_name ON tables(name);
"""
DROP_GRAPH_INDEXES = "DROP INDEX IF EXISTS edges_src; DROP INDEX IF EXISTS edges_dst; DROP INDEX IF EXISTS tables_name;"
CONTENT = ("files", "facts", "symbols", "units", "edges", "decisions", "routes", "tables", "migrations", "jobs")
WHOLE = ("files", "edges", "decisions", "routes", "tables", "migrations", "jobs", "meta")
"""Made anew by every build, because a row can depend on any file of the commit."""
LOGICAL = (
    "SELECT path,blob,mode,language,status,lines,class,rule,owner,decision,authority,test,record FROM files "
    "ORDER BY path",
    "SELECT blob,language,body FROM facts ORDER BY blob,language",
    'SELECT f.path,s.name,s.qualname,s.kind,s.container,s.start,s."end",s.exported,s.digest,s.uid,s.source '
    "FROM symbols s JOIN files f ON f.id=s.file ORDER BY f.path,s.id",
    'SELECT f.path,u.kind,u.name,u.start,u."end",u.words FROM units u JOIN files f ON f.id=u.file ORDER BY f.path,u.id',
    *(
        f"SELECT * FROM {table} ORDER BY 1"  # noqa: S608 - fixed names
        for table in ("edges", "decisions", "routes", "tables", "migrations", "jobs")
    ),
)
READ_AT_ONCE = 500
SHARED_BLOBS = 4096
SHARED_BYTES = 8 * 1024 * 1024

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*|\d+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


@cache
def rules(member_state: str) -> str:
    """The digest of everything that decides what is read out of a file. Another digest means that nothing is reused."""
    parts = [VERSION, member_state, sqlite3.sqlite_version, platform.python_version()]
    if member_state not in ("off", "not_installed"):
        parts += [metadata.version("tree-sitter"), metadata.version("tree-sitter-typescript")]
    for module in (extract, members, overlay, reconcile):
        parts.append(hashlib.sha256(Path(str(module.__file__)).read_bytes()).hexdigest())
    parts.append(hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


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
    starts = [span[0] for span in spans]
    out: list[extract.Section] = []
    covered = 0
    for position, (start, end, name, kind) in enumerate(spans):
        if start > covered + 1:
            out += extract.windows("(module)", covered + 1, start - 1, "module")
        following = bisect_right(starts, start, lo=position + 1)
        inner = starts[following] if following < len(starts) and starts[following] <= end else None
        last = max(start, inner - 1) if inner and kind in ("class", "impl", "mod", "trait", "function") else end
        out += extract.windows(name, start, last, kind)
        covered = max(covered, last if inner else end)
    if covered < total:
        out += extract.windows("(module)", covered + 1, total, "module")
    return out


@dataclass(frozen=True)
class Plan:
    """What one file of the commit needs. `record` is the digest of its upstream symbols, or empty."""

    path: str
    mode: str
    blob: str
    language: str | None
    status: str
    record: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """Where its facts are. Code is read in one way whatever its language."""
        return self.blob, "code" if self.record else str(self.language)


class Builder:
    def __init__(
        self,
        git: Git,
        commit: str,
        answer: dict[str, Any],
        target: Path,
        use_members: bool = True,
        previous: Path | None = None,
    ) -> None:
        """`previous` is the database of an earlier generation that has passed its checks."""
        self.git, self.commit, self.answer = git, git.commit(commit), answer
        self.tree = git.ls_tree(self.commit)
        self.paths = frozenset(self.tree)
        self.records = {f["path"]: f for f in answer["index"]["files"]}
        self.members, self.member_state = members.load() if use_members else (None, "off")
        self.rules = rules(self.member_state)
        self.target = target
        self.seconds: dict[str, float] = {}
        self.work: dict[str, Any] = {}
        self.http: list[tuple[str, extract.Link]] = []
        self.links: list[tuple[str, extract.Link]] = []
        self.named: list[tuple[str, extract.Link]] = []
        self.mapped: list[tuple[str, extract.Link]] = []
        self.adr_mentions: list[tuple[str, int, str]] = []
        with self._timed("open"):
            self.db, self.reused = self._start(target, previous)

    @contextmanager
    def _timed(self, name: str) -> Iterator[None]:
        began = time.perf_counter()
        yield
        self.seconds[name] = self.seconds.get(name, 0.0) + time.perf_counter() - began

    def _start(self, target: Path, previous: Path | None) -> tuple[sqlite3.Connection, str]:
        """(database, whether the earlier rows count). A database made by other rules is not used at all."""
        why = "no_previous"
        if previous is not None:
            shutil.copyfile(previous, target)
            db = sqlite3.connect(target)
            if db.execute("SELECT value FROM meta WHERE key='rules'").fetchone() == (self.rules,):
                # Freed pages are overwritten, so what left the index leaves the file too.
                db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA secure_delete=ON;")
                return db, "yes"
            db.close()
            target.unlink()
            why = "rules_changed"
        db = sqlite3.connect(target)
        db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA page_size=8192;" + SCHEMA)
        return db, why

    def build(self) -> str:
        """Fill the database and return its logical digest."""
        entry = self.tree.get(OWNERSHIP)
        placing = Overlay(self.git.blobs([entry[1]])[entry[1]] if entry else None)
        before = {
            str(path): (number, (blob, language, status, record))
            for number, path, blob, language, status, record in self.db.execute(
                "SELECT id,path,blob,language,status,record FROM files"
            )
        }
        with self._timed("plan"):
            plans = self._plans(before)
        with self._timed("content"):
            facts, numbers = self._contents(plans, before)
        with self._timed("whole"):
            self._files(plans, facts, numbers, placing)
            self._documents()
            self._edges()
        with self._timed("indexes"):
            if self.reused != "yes":
                self.db.executescript(CONTENT_INDEXES)
            self.db.executescript(GRAPH_INDEXES)
        with self._timed("digest"):
            digest = self._digest()
        meta = {
            "version": VERSION,
            "commit": self.commit,
            "tree": self.git.tree_id(self.commit),
            "digest": digest,
            "rules": self.rules,
            "upstream_commit": self.answer["upstream"]["commit"],
            "upstream_index": self.answer["index"]["digest"],
            "upstream_graph": self.answer["graph"]["digest"],
            "python_roots": json.dumps(self.answer["graph"]["pythonRoots"]),
            "ownership": placing.status,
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
        with self._timed("search"):
            if self.work["files_read_into_search"] or self.work["files_removed_from_search"]:
                # One segment without the words of files that are gone.
                self.db.execute("INSERT INTO terms(terms) VALUES('optimize')")
            self.db.commit()
        self.db.close()
        self.work["seconds"] = {name: round(value, 3) for name, value in self.seconds.items()}
        return digest

    def _plans(self, before: dict[str, tuple[int, tuple[Any, ...]]]) -> list[Plan]:
        plans, open_ = [], {}
        for path in sorted(self.paths):
            mode, blob = self.tree[path]
            record = self.records.get(path)
            if record and mode in ("100644", "100755") and (record["mode"], record["blob"]) != (mode, blob):
                raise GitError("index_record_mismatch", path)
            language = (record or {}).get("language") or extract.language_of(path)
            made = ""
            if hidden := withheld(path):
                status = f"withheld:{hidden}"
            elif mode not in ("100644", "100755"):
                status = "not_indexed:mode"
            elif record is not None and record["status"] == "ok":
                status, made = "ok", _record_digest(record)
            elif record is not None and record["status"] != "not_indexed:language":
                status = record["status"]
            elif reason := extract.skipped_reason(path, 0):
                status = reason
            else:
                status = "ok"
                open_[path] = blob
            plans.append(Plan(path, mode, blob, language, status, made))
        # A file whose facts are known was small enough. The size of the others is asked for once.
        known = {blob for (blob,) in self.db.execute("SELECT blob FROM facts WHERE language <> 'code'")}
        sizes = self.git.sizes(blob for blob in open_.values() if blob not in known)
        out = []
        for plan in plans:
            if plan.path in open_ and (reason := extract.skipped_reason(plan.path, sizes.get(plan.blob, 0))):
                plan = replace(plan, status=reason)
            elif plan.path in open_ and _row(before, plan.path, plan.blob) == NOT_TEXT:
                plan = replace(plan, status=NOT_TEXT)
            out.append(plan)
        return out

    def _contents(
        self, plans: list[Plan], before: dict[str, tuple[int, tuple[Any, ...]]]
    ) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
        """Read and take apart what is new, and drop what is gone. Returns all facts, and a number for each path."""
        blobs = self.git.read_blobs, self.git.read_bytes
        wanted = {p.key for p in plans if p.status == "ok"}
        facts = {
            (str(blob), str(language)): json.loads(body)
            for blob, language, body in self.db.execute("SELECT blob,language,body FROM facts")
            if (blob, language) in wanted
        }
        reused_facts = len(facts)
        self.db.execute("CREATE TEMP TABLE wanted(blob TEXT, language TEXT, PRIMARY KEY(blob, language)) WITHOUT ROWID")
        self.db.executemany("INSERT INTO wanted VALUES(?,?)", facts)
        self.db.execute("DELETE FROM facts WHERE (blob,language) NOT IN (SELECT blob,language FROM wanted)")
        numbers = {path: number for path, (number, _) in before.items() if path in self.paths_as_stored}
        same = {
            p.path
            for p in plans
            if (old := before.get(_clean(p.path))) and old[1] == (p.blob, p.language, p.status, p.record)
        }
        gone = [
            (number, path, str(blob))
            for path, (number, (blob, _, status, _)) in before.items()
            if status == "ok" and self.paths_as_stored.get(path) not in same
        ]
        try:
            self._forget(gone)
        except GitError as error:
            if error.code not in ("blob_unavailable", "earlier_text_differs"):
                raise
            self.db.close()
            self.target.unlink()
            self.db, _ = self._start(self.target, None)
            self.reused = "earlier_text_missing"
            return self._contents(plans, {})
        following = max((number for number, _ in before.values()), default=0)
        for plan in plans:
            if _clean(plan.path) not in numbers:
                following += 1
                numbers[_clean(plan.path)] = following
        todo = [p for p in plans if p.status == "ok" and p.path not in same]
        parsed, units = 0, 0
        # Keep path order for SQLite writes. Share verified bytes across batches only while another path needs them.
        remaining = Counter(p.blob for p in todo)
        shared: dict[str, bytes] = {}
        shared_bytes = 0
        for batch in batched(todo, READ_AT_ONCE):
            counts = Counter(p.blob for p in batch)
            contents = self.git.blobs(blob for blob in counts if blob not in shared)
            contents.update((blob, shared[blob]) for blob in counts if blob in shared)
            texts = {blob: extract.text_of(data) for blob, data in contents.items()}
            for plan in batch:
                text = texts[plan.blob]
                if plan.key not in facts:
                    facts[plan.key] = _facts(plan, text)
                    if text is not None:
                        self.db.execute("INSERT INTO facts VALUES(?,?,?)", (*plan.key, json.dumps(facts[plan.key])))
                    parsed += 1
                if text is not None:
                    units += self._text(numbers[_clean(plan.path)], plan, text, contents[plan.blob])
            for blob, count in counts.items():
                remaining[blob] -= count
                if not remaining[blob]:
                    shared_bytes -= len(shared.pop(blob, b""))
                elif blob not in shared and len(shared) < SHARED_BLOBS:
                    data = contents[blob]
                    if shared_bytes + len(data) <= SHARED_BYTES:
                        shared[blob] = data
                        shared_bytes += len(data)
        self.work = {
            "reuse": self.reused,
            "files": len(plans),
            "files_kept": sum(p.status == "ok" and p.path in same for p in plans),
            "files_read_into_search": len(todo),
            "files_removed_from_search": len(gone),
            "facts_kept": reused_facts,
            "contents_taken_apart": parsed,
            "blobs_read": self.git.read_blobs - blobs[0],
            "bytes_read": self.git.read_bytes - blobs[1],
            "units_written": units,
            "why": _why(plans, before, same, self.paths_as_stored),
        }
        return facts, numbers

    def _forget(self, gone: list[tuple[int, str, str]]) -> None:
        """Take files out of the search. It holds no text, so it has to be told again which words leave it.

        SQLite can also delete by number alone, but then it keeps the length of what left, and every score shifts.
        """
        for at in range(0, len(gone), READ_AT_ONCE):
            batch = gone[at : at + READ_AT_ONCE]
            contents = self.git.blobs(blob for _, _, blob in batch)
            for number, path, blob in batch:
                lines, where = (extract.text_of(contents[blob]) or "").split("\n"), split_terms(path)
                for unit, name, start, end, words in self.db.execute(
                    'SELECT id,name,start,"end",words FROM units WHERE file=?', (number,)
                ).fetchall():
                    body = split_terms("\n".join(lines[start - 1 : end]))
                    if _words(body) != words:
                        raise GitError("earlier_text_differs", path)
                    self.db.execute(
                        "INSERT INTO terms(terms,rowid,name,path,body) VALUES('delete',?,?,?,?)",
                        (unit, split_terms(name), where, body),
                    )
                self.db.execute("DELETE FROM units WHERE file=?", (number,))
                self.db.execute("DELETE FROM symbols WHERE file=?", (number,))

    @property
    def paths_as_stored(self) -> dict[str, str]:
        if not hasattr(self, "_stored"):
            self._stored = {_clean(path): path for path in self.paths}
        return self._stored

    def _text(self, number: int, plan: Plan, text: str, data: bytes) -> int:
        if plan.record:
            symbols = self._symbols(number, plan.path, self.records[plan.path], data)
            return self._units(number, plan.path, text, code_units(symbols, extract.line_count(text)))
        return self._units(number, plan.path, text, extract.sections(plan.path, text))

    def _files(
        self,
        plans: list[Plan],
        facts: dict[tuple[str, str], dict[str, Any]],
        numbers: dict[str, int],
        placing: Overlay,
    ) -> None:
        """The rows that name a place: who owns a file, and what its links, jobs and decisions are in this commit."""
        self.db.executescript(DROP_GRAPH_INDEXES)
        for table in WHOLE:
            self.db.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names
        for plan in plans:
            path, place = plan.path, placing.place(plan.path)
            fact = facts[plan.key] if plan.status == "ok" else None
            status = NOT_TEXT if fact is not None and not fact else plan.status
            self.db.execute(
                "INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    numbers[_clean(path)], _clean(path), plan.blob, plan.mode, plan.language, status,
                    fact["lines"] if fact else None, place.kind, place.rule, place.owner, place.decision,
                    place.authority, int(is_test(path)), plan.record,
                ),
            )  # fmt: skip
            if not fact:
                continue
            for name in ("mapped", "http", "named", "links"):
                getattr(self, name).extend((path, extract.Link(*link)) for link in fact.get(name, ()))
            self.adr_mentions += [(path, line, number) for line, number in fact["adr"]]
            if path.startswith(".github/workflows/"):
                for job in fact.get("jobs", ()):
                    self.db.execute(
                        'INSERT INTO jobs(workflow,job,name,needs,uses,start,"end") VALUES(?,?,?,?,?,?,?)', (path, *job)
                    )
            if found := re.search(r"/ADR-?(\d{3,4})[^/]*\.md$", path):
                title, state, line = fact["head"]
                self.db.execute(
                    "INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?)",
                    (found[1].zfill(4), path, title or path, state, line),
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

    def _units(self, number: int, path: str, text: str, sections: Iterable[extract.Section]) -> int:
        lines, where, made = text.split("\n"), split_terms(_clean(path)), 0
        for section in sections:
            body = split_terms("\n".join(lines[section.start - 1 : section.end]))
            if not body:
                continue
            made += 1
            name = section.name[:200]
            row = self.db.execute(
                'INSERT INTO units(file,kind,name,start,"end",words) VALUES(?,?,?,?,?,?)',
                (
                    number, section.kind, name, section.start, section.end, _words(body),
                ),
            )  # fmt: skip
            self.db.execute(
                "INSERT INTO terms(rowid,name,path,body) VALUES(?,?,?,?)",
                (row.lastrowid, split_terms(name), where, body),
            )
        return made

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
        whole = hashlib.sha256(f"{VERSION}\n{self.commit}\n{self.rules}\n".encode())
        for statement in LOGICAL:
            for row in self.db.execute(statement):
                whole.update(json.dumps(row, ensure_ascii=True).encode() + b"\n")
        return whole.hexdigest()


NOT_TEXT = "skipped:not_text"


def _words(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()[:32]


def _record_digest(record: dict[str, Any]) -> str:
    """Which symbols upstream found. Another parser that finds the same ones changes nothing."""
    return hashlib.sha256(json.dumps([record["language"], record["symbols"]], sort_keys=True).encode()).hexdigest()[:32]


def _facts(plan: Plan, text: str | None) -> dict[str, Any]:
    """What the text says wherever it stands. Nothing here may depend on the path. Empty when it is not text."""
    if text is None:
        return {}
    lines = text.split("\n")
    out: dict[str, Any] = {
        "lines": extract.line_count(text),
        "adr": [
            (number, found[1])
            for number, line in enumerate(lines, 1)
            if "ADR" in line
            for found in re.finditer(r"\bADR-?(\d{3,4})\b", line)
        ],
    }
    if plan.record:
        out["mapped"], out["http"] = extract.table_links(text), extract.http_links(text)
        out["named"] = extract.literal_links(text) + extract.module_links(text)
    elif plan.language in ("markdown", "yaml", "shell"):
        out["links"] = extract.path_links(text)
        if plan.language != "markdown":
            out["named"] = extract.module_links(text)
    if plan.language == "yaml":
        out["jobs"] = [
            (job["job"], job["name"], json.dumps(job["needs"]), job["uses"], job["start"], job["end"])
            for job in extract.workflow_jobs(text)
        ]
    if plan.language == "markdown":
        title = next((line.lstrip("# ") for line in lines if line.startswith("# ")), None)
        status_line = next((n for n, line in enumerate(lines[:15], 1) if "status" in line.lower()), 1)
        out["head"] = (title, adr_status(text), status_line)
    return {
        key: [(link.kind, link.line, link.target) for link in value] if key in LINKS else value
        for key, value in out.items()
        if value or key in ("lines", "adr")
    }


LINKS = ("mapped", "http", "named", "links")


def _row(before: dict[str, tuple[int, tuple[Any, ...]]], path: str, blob: str) -> str | None:
    """The earlier status of this path, if it had the same bytes."""
    old = before.get(_clean(path))
    return str(old[1][2]) if old and old[1][0] == blob else None


def _why(
    plans: list[Plan],
    before: dict[str, tuple[int, tuple[Any, ...]]],
    same: set[str],
    stored: dict[str, str],
) -> dict[str, int]:
    """Why rows of the earlier index were not kept, by the first reason that applies to a file."""
    count = dict.fromkeys(("added", "removed", "bytes", "symbols", "eligibility"), 0)
    count["removed"] = sum(path not in stored for path in before)
    for plan in plans:
        if plan.path in same:
            continue
        old = before.get(_clean(plan.path))
        if old is None:
            count["added"] += 1
        elif old[1][0] != plan.blob:
            count["bytes"] += 1
        elif old[1][2] != plan.status:
            count["eligibility"] += 1
        else:
            count["symbols"] += 1
    return count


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

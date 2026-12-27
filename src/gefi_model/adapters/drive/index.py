"""Import approved Drive files into generations, and answer searches with exact citations.

One import reads metadata, checks rights, reads only the allowed files, checks everything again, and then replaces the
previous generation in one transaction. An interruption leaves the previous generation as it was.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from gefi_model.adapters.drive.chunks import CHUNKER, Chunk, chunk
from gefi_model.adapters.drive.parsers import Block, ParseError, parse_isolated
from gefi_model.adapters.drive.source import FOLDER, MAX_BYTES, READ_AS, SHORTCUT, DriveGone, DriveReader, FileMeta
from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts import EvidenceReference
from gefi_model.contracts.common import (
    DataClass,
    EvidenceClass,
    Integration,
    format_timestamp,
    parse_timestamp,
)
from gefi_model.contracts.evidence import DriveLocator
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.contracts import ImportManifest, ManifestConflict, ManifestItem, SourceRevision
from gefi_model.knowledge.holdout import HoldoutGuard, check
from gefi_model.knowledge.policy import Refused, identifier, require
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.storage import Clock, Store, utc_now
from gefi_model.ports import RetrievedSource

SCHEMA = """
CREATE TABLE imports (
  alias TEXT PRIMARY KEY, generation INTEGER NOT NULL, checked_at TEXT NOT NULL, max_age INTEGER NOT NULL,
  integration TEXT NOT NULL, manifest TEXT NOT NULL
) STRICT;
CREATE TABLE documents (
  alias TEXT NOT NULL REFERENCES imports, file_id TEXT NOT NULL, revision TEXT NOT NULL, title TEXT NOT NULL,
  url TEXT NOT NULL, content_sha256 TEXT NOT NULL, chunker TEXT NOT NULL, retrieved_at TEXT NOT NULL,
  PRIMARY KEY (alias, file_id)
) STRICT;
CREATE TABLE chunks (
  alias TEXT NOT NULL, chunk_id TEXT NOT NULL, file_id TEXT NOT NULL, position INTEGER NOT NULL, section TEXT NOT NULL,
  text TEXT NOT NULL, sha256 TEXT NOT NULL, detail TEXT NOT NULL, quarantined INTEGER NOT NULL,
  PRIMARY KEY (alias, chunk_id), FOREIGN KEY (alias, file_id) REFERENCES documents ON DELETE CASCADE
) STRICT;
CREATE TABLE staged (
  alias TEXT NOT NULL, file_id TEXT NOT NULL, revision TEXT NOT NULL, content_sha256 TEXT NOT NULL,
  retrieved_at TEXT NOT NULL, chunker TEXT NOT NULL, integration TEXT NOT NULL, chunks TEXT NOT NULL,
  PRIMARY KEY (alias, file_id)
) STRICT;
CREATE TABLE cleared (sha256 TEXT PRIMARY KEY, reviewer TEXT NOT NULL, at TEXT NOT NULL) STRICT;
CREATE VIRTUAL TABLE chunk_text USING fts5(text, alias UNINDEXED, chunk_id UNINDEXED);
INSERT INTO chunk_text (chunk_text, rank) VALUES ('secure-delete', 1);
"""
MAX_FILES = 10_000
MAX_DEPTH = 16


@dataclass(frozen=True)
class DriveScope:
    """What one alias may read. A folder that is not listed is not opened, and files are not read by default.

    `folders` maps a folder ID to `all` (its files are allowed) or `listed` (only those in `files`). `excluded` comes
    from the evaluation custodian and wins over everything else.
    """

    alias: str
    root: str
    folders: dict[str, Literal["all", "listed"]]
    files: frozenset[str] = frozenset()
    excluded: frozenset[str] = frozenset()
    fresh_hours: int = 24

    def __post_init__(self) -> None:
        identifier(self.alias)
        require(self.root in self.folders and set(self.folders.values()) <= {"all", "listed"}, "scope_invalid")
        require(self.root not in self.excluded and 1 <= self.fresh_hours <= 24 * 30, "scope_invalid")

    @classmethod
    def load(cls, path: Path) -> DriveScope:
        try:
            raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{**raw, **{name: frozenset(raw.get(name, ())) for name in ("files", "excluded")}})
        except (OSError, AttributeError, TypeError, ValueError):
            raise Refused("scope_invalid") from None


@dataclass
class _Item:
    meta: FileMeta
    reason: str | None = None
    content_sha256: str | None = None
    retrieved_at: str = ""
    chunks: list[Chunk] = field(default_factory=list)


@dataclass(frozen=True)
class Hit:
    """One cited piece. `source_node` is the parent to register when a cache or answer is built from it."""

    source: RetrievedSource
    chunk_id: str
    source_alias: str
    url: str
    generation: int
    source_node: str
    flags: tuple[str, ...]
    also_at: tuple[str, ...]


UNREADABLE = "metadata-invalid"


def _safe(meta: FileMeta) -> FileMeta:
    """Replace metadata that no record can hold, so that one odd file is refused and does not stop the import."""
    try:
        json.dumps(asdict(meta), ensure_ascii=False).encode()
        for value in (meta.file_id, meta.revision):
            identifier(value)
        require(meta.media_type, "media_type_missing")
    except (Refused, UnicodeEncodeError):
        reference = sha256_hex(meta.file_id.encode("utf-8", "replace"))[:32]
        return FileMeta(f"unreadable-{reference}", "unreadable", "application/octet-stream", UNREADABLE)
    return meta


Parser = Callable[[bytes, str], list[Block]]


class DriveIndex(Store):
    """Implements `gefi_model.ports.KnowledgeStore` for approved Drive research."""

    system = "drive_index"
    migrations = (SCHEMA,)

    def __init__(
        self,
        path: Path | str,
        research: ResearchStore,
        *,
        guard: HoldoutGuard | None,
        actor: str = "drive-importer",
        parser: Parser = parse_isolated,
        clock: Clock = utc_now,
    ) -> None:
        self._research, self._guard, self._actor, self._parser = research, guard, actor, parser
        super().__init__(path, clock=clock)

    @property
    def integration(self) -> Integration:
        """`integrated` only when every import came from the live service."""
        kinds = {row["integration"] for row in self.db.execute("SELECT integration FROM imports")}
        return Integration.INTEGRATED if kinds == {"integrated"} else Integration.MOCK

    # Import

    def sync(self, reader: DriveReader, scope: DriveScope, *, dry_run: bool = False) -> ImportManifest:
        """Import one scope. A dry run reads metadata only, and writes nothing anywhere."""
        require(self._guard is not None, "holdout_guard_unavailable")
        started = self._generation(scope.alias)
        # Text from a fixture must never be shown as if Drive had returned it, so one alias keeps one kind of reader.
        before = self.row("SELECT integration FROM imports WHERE alias = ?", scope.alias)
        require(before is None or before["integration"] == reader.integration, "alias_used_by_other_reader")
        items = self._discover(reader, scope)
        if dry_run:
            for item in items:
                if item.reason is None:
                    item.reason = self._rights_problem(item.meta) or "dry_run"
            return self._manifest(scope, items, started, "private")
        for item in items:
            if item.reason is None:
                self._load(reader, scope, item)
        self._recheck(reader, items)
        return self._publish(reader, scope, items, started)

    def _generation(self, alias: str) -> int:
        row = self.row("SELECT generation FROM imports WHERE alias = ?", alias)
        return int(row["generation"]) if row else 0

    def _discover(self, reader: DriveReader, scope: DriveScope) -> list[_Item]:
        """List allowed folders. A folder is opened once, so a cycle ends, and a shortcut is never followed."""
        found: dict[str, _Item] = {}
        queue, opened = [(scope.root, 0)], {scope.root}
        while queue:
            folder, depth = queue.pop(0)
            require(depth <= MAX_DEPTH, "folder_too_deep")
            try:
                children = reader.children(folder)
            except DriveGone:
                continue  # Its files are missing from this import, so they are withdrawn.
            for meta in map(_safe, children):
                if meta.file_id in found:
                    continue
                reason = self._scope_problem(meta, scope, folder)
                found[meta.file_id] = _Item(meta, reason)
                require(len(found) <= MAX_FILES, "too_many_files")
                if meta.media_type == FOLDER and reason is None and meta.file_id not in opened:
                    opened.add(meta.file_id)
                    queue.append((meta.file_id, depth + 1))
        included = {key for key, item in found.items() if item.reason is None and item.meta.media_type != FOLDER}
        for item in found.values():
            if item.reason == "shortcut":
                inside = item.meta.shortcut_target in included
                item.reason = "shortcut_to_included_file" if inside else "shortcut_outside_scope"
        return [item for _, item in sorted(found.items()) if item.meta.media_type != FOLDER or item.reason]

    @staticmethod
    def _scope_problem(meta: FileMeta, scope: DriveScope, folder: str) -> str | None:
        if meta.file_id in scope.excluded:
            return "excluded_by_custodian"
        if meta.revision == UNREADABLE:
            return "metadata_invalid"
        if meta.trashed:
            return "source_gone"
        if meta.media_type == SHORTCUT:
            return "shortcut"
        if meta.media_type == FOLDER:
            return None if meta.file_id in scope.folders else "folder_not_allowed"
        if scope.folders[folder] != "all" and meta.file_id not in scope.files:
            return "file_not_allowed"
        if meta.media_type not in READ_AS:
            return "media_type_unsupported"
        if not meta.can_download:
            return "download_not_permitted"
        return "source_too_large" if (meta.size or 0) > MAX_BYTES else None

    def _rights_problem(self, meta: FileMeta) -> str | None:
        """Storage and indexing must be granted for this revision before any bytes are read."""
        problems = self._research.source_problems(meta.file_id, meta.revision, "index")
        return problems[0] if problems else None

    def _register(self, scope: DriveScope, meta: FileMeta, content_sha256: str | None) -> None:
        now = self.now
        until = format_timestamp(parse_timestamp(now) + timedelta(hours=scope.fresh_hours))
        self._research.register_source(
            SourceRevision(
                source_id=meta.file_id,
                system="drive",
                alias=meta.name[:500] or "untitled",
                revision=meta.revision,
                content_sha256=content_sha256,
                observed_at=now,
                fresh_until=until,
                registered_by=self._actor,
            )
        )
        self._research.confirm_fresh(meta.file_id, meta.revision, actor=self._actor, fresh_until=until)

    def _load(self, reader: DriveReader, scope: DriveScope, item: _Item) -> None:
        """Fill in one item's chunks, or the reason why not. Each finished file is staged for a later retry."""
        meta = item.meta
        try:
            self._register(scope, meta, None)
            item.reason = self._rights_problem(meta)
            if item.reason or self._reuse(reader, scope.alias, item):
                return
            raw = reader.content(meta)
            require(len(raw) <= MAX_BYTES, "source_too_large")
            exported = READ_AS[meta.media_type] != meta.media_type
            require(exported or meta.size in (None, len(raw)), "content_mismatch")
            content = sha256_hex(raw)
            require(meta.sha256 in (None, content), "content_mismatch")
            blocks = self._parser(raw, READ_AS[meta.media_type])
            check(self._guard, meta.name, "\n".join(block.text for block in blocks))
            item.content_sha256, item.retrieved_at = content, self.now
            item.chunks = chunk(meta.file_id, meta.revision, blocks)
            self._register(scope, meta, content)
        except ParseError as error:
            item.reason = str(error)
        except GefiModelError as error:
            if error.code == "drive_unavailable":
                raise
            item.reason = error.code
        if item.reason:
            item.chunks = []
            return
        with self.transaction():
            self.db.execute(
                "INSERT OR REPLACE INTO staged VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    scope.alias,
                    meta.file_id,
                    meta.revision,
                    item.content_sha256,
                    item.retrieved_at,
                    CHUNKER,
                    reader.integration.value,
                    json.dumps([asdict(c) for c in item.chunks]),
                ),
            )

    def _reuse(self, reader: DriveReader, alias: str, item: _Item) -> bool:
        """Take an unchanged revision from the current generation, or from an import that was interrupted."""
        key = (alias, item.meta.file_id, item.meta.revision, CHUNKER)
        row = self.row(
            "SELECT * FROM staged WHERE alias = ? AND file_id = ? AND revision = ? AND chunker = ? AND integration = ?",
            *key,
            reader.integration.value,
        )
        if row:
            stored = json.loads(row["chunks"])
        else:
            row = self.row(
                "SELECT * FROM documents WHERE alias = ? AND file_id = ? AND revision = ? AND chunker = ?", *key
            )
            if row is None:
                return False
            found = self.db.execute(
                "SELECT * FROM chunks WHERE alias = ? AND file_id = ? ORDER BY position", (alias, item.meta.file_id)
            )
            stored = [{**json.loads(c["detail"]), "text": c["text"], "sha256": c["sha256"]} for c in found]
        require(item.meta.sha256 in (None, row["content_sha256"]), "content_mismatch")
        chunks = [Chunk(**{**c, "flags": tuple(c["flags"])}) for c in stored]
        # The custodian may have protected something since this text was first read.
        check(self._guard, item.meta.name, "\n".join(c.text for c in chunks))
        item.content_sha256, item.retrieved_at, item.chunks = row["content_sha256"], row["retrieved_at"], chunks
        return True

    def _recheck(self, reader: DriveReader, items: list[_Item]) -> None:
        """Ask again for every accepted file. Anything that changed since discovery is left out of this generation."""
        for item in items:
            if item.reason is None:
                try:
                    now = reader.metadata(item.meta.file_id)
                except DriveGone:
                    item.reason = "source_gone"
                    continue
                if now != item.meta:
                    lost = now.trashed or not now.can_download
                    item.reason = "source_gone" if lost else "changed_during_import"

    def _publish(self, reader: DriveReader, scope: DriveScope, items: list[_Item], started: int) -> ImportManifest:
        alias = scope.alias
        with self.transaction():
            require(self._generation(alias) == started, "concurrent_import")
            for item in items:
                if item.reason is None:
                    item.reason = self._rights_problem(item.meta)
            present = {item.meta.file_id for item in items}
            for row in self.db.execute("SELECT * FROM documents WHERE alias = ? ORDER BY file_id", (alias,)).fetchall():
                if row["file_id"] not in present:
                    gone = FileMeta(row["file_id"], row["title"], "application/octet-stream", row["revision"])
                    items.append(_Item(gone, "source_withdrawn"))
            for item in items:
                if item.reason and not item.reason.startswith("right_"):
                    # Claims that cite a refused file stop now. Missing rights already stop them on their own.
                    # This is another database, so it goes first.
                    self._research.mark_unavailable(item.meta.file_id, actor=self._actor)
            manifest = self._manifest(scope, items, started + 1, "private")
            previous = self.row("SELECT manifest FROM imports WHERE alias = ?", alias)
            self.db.execute("DELETE FROM staged WHERE alias = ?", (alias,))
            if previous:
                old = ImportManifest.model_validate_json(previous["manifest"])
                if self._outcome(old) == self._outcome(manifest):
                    self.db.execute(
                        "UPDATE imports SET checked_at = ?, max_age = ? WHERE alias = ?",
                        (self.now, scope.fresh_hours, alias),
                    )
                    return old
            self._replace(reader, scope, items, manifest)
        return manifest

    @staticmethod
    def _outcome(manifest: ImportManifest) -> str:
        """Everything that matters about a result except when it was seen."""
        wire = manifest.to_wire()
        items = [item for item in wire["items"] if item["reason"] != "source_withdrawn"]
        return digest([[{**item, "item": ""} for item in items], len(wire["conflicts"])])

    def _replace(self, reader: DriveReader, scope: DriveScope, items: list[_Item], manifest: ImportManifest) -> None:
        alias = scope.alias
        self.db.execute("DELETE FROM chunk_text WHERE alias = ?", (alias,))
        self.db.execute("DELETE FROM documents WHERE alias = ?", (alias,))
        self.db.execute(
            "INSERT INTO imports VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET generation = excluded.generation,"
            " checked_at = excluded.checked_at, max_age = excluded.max_age, integration = excluded.integration,"
            " manifest = excluded.manifest",
            (
                alias,
                manifest.generation,
                self.now,
                scope.fresh_hours,
                reader.integration.value,
                manifest.canonical().decode(),
            ),
        )
        for item in items:
            if item.reason:
                continue
            meta = item.meta
            self.db.execute(
                "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    alias,
                    meta.file_id,
                    meta.revision,
                    meta.name,
                    meta.url,
                    item.content_sha256,
                    CHUNKER,
                    item.retrieved_at,
                ),
            )
            for position, piece in enumerate(item.chunks):
                held = piece.quarantined and not self._cleared(piece.sha256)
                rest = {k: v for k, v in asdict(piece).items() if k not in ("text", "sha256")}
                self.db.execute(
                    "INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        alias,
                        piece.chunk_id,
                        meta.file_id,
                        position,
                        piece.section,
                        piece.text,
                        piece.sha256,
                        json.dumps(rest),
                        int(held),
                    ),
                )
                if not held:
                    self.db.execute("INSERT INTO chunk_text VALUES (?, ?, ?)", (piece.text, alias, piece.chunk_id))
        detail = {"generation": manifest.generation, "manifest": manifest.digest()}
        self._audit(self._actor, "import_published", alias, detail)

    def _manifest(
        self, scope: DriveScope, items: list[_Item], generation: int, visibility: Literal["private", "public"]
    ) -> ImportManifest:
        entries, titles, contents = [], defaultdict(list), defaultdict(list)
        for number, item in enumerate(items, 1):
            label, meta = f"item-{number:05d}", item.meta
            refused = item.reason is not None
            status: Literal["published", "refused", "withdrawn"] = "refused" if refused else "published"
            entries.append(
                ManifestItem(
                    item=label,
                    title=meta.name[:500] or "untitled",
                    file_id=meta.file_id,
                    media_type=meta.media_type[:500],
                    revision=meta.revision,
                    content_sha256=item.content_sha256,
                    status="withdrawn" if item.reason == "source_withdrawn" else status,
                    reason=item.reason,
                    rights=self._research.rights_state(meta.file_id, meta.revision),
                    chunks=0 if refused else len(item.chunks),
                    quarantined_chunks=0
                    if refused
                    else sum(c.quarantined and not self._cleared(c.sha256) for c in item.chunks),
                )
            )
            titles[" ".join(meta.name.casefold().split())].append(label)
            if item.content_sha256 and not refused:
                contents[item.content_sha256].append(label)
        conflicts = [ManifestConflict(kind="same_title", items=tuple(v)) for v in titles.values() if len(v) > 1]
        conflicts += [ManifestConflict(kind="same_content", items=tuple(v)) for v in contents.values() if len(v) > 1]
        return ImportManifest(
            source_alias=scope.alias,
            generation=generation,
            visibility=visibility,
            observed_at=self.now,
            items=tuple(entries),
            conflicts=tuple(conflicts),
        )

    def manifest(self, alias: str) -> ImportManifest:
        row = self.row("SELECT manifest FROM imports WHERE alias = ?", alias)
        require(row, "import_unknown")
        return ImportManifest.model_validate_json(row["manifest"])

    def purge_withdrawn(self) -> list[tuple[str, str]]:
        """Erase text that may no longer be stored or indexed, without waiting for an import. Returns `(alias, file)`.

        A file that is only stale keeps its text, because the next import may confirm it. The title of a purged file
        leaves the manifest as well.
        """
        gone: dict[tuple[str, str], str] = {}
        with self.transaction():
            for table in ("documents", "staged"):
                names = f"SELECT alias, file_id, revision FROM {table}"  # noqa: S608 - fixed names
                for alias, file_id, revision in self.db.execute(names).fetchall():
                    problems = self._research.source_problems(file_id, revision, "index")
                    lasting = [p for p in problems if p == "source_revoked" or p.startswith("right_")]
                    if lasting:
                        gone[(alias, file_id)] = lasting[0]
            for alias, file_id in gone:
                pieces = "SELECT chunk_id FROM chunks WHERE alias = ? AND file_id = ?"
                self.db.execute(
                    f"DELETE FROM chunk_text WHERE alias = ? AND chunk_id IN ({pieces})",  # noqa: S608 - fixed text
                    (alias, alias, file_id),
                )
                for table in ("documents", "staged"):
                    self.db.execute(f"DELETE FROM {table} WHERE alias = ? AND file_id = ?", (alias, file_id))  # noqa: S608
            for row in self.db.execute("SELECT alias, manifest FROM imports").fetchall():
                self._forget(row["alias"], ImportManifest.model_validate_json(row["manifest"]))
            for (alias, file_id), reason in sorted(gone.items()):
                self._audit(self._actor, "file_purged", f"{alias}:{file_id}", {"because": reason})
        return sorted(gone)

    def _forget(self, alias: str, manifest: ImportManifest) -> None:
        """Drop the titles of revoked files, also of files that were never read."""
        items = []
        for item in manifest.items:
            known = item.file_id and item.revision
            problems = self._research.source_problems(item.file_id or "", item.revision or "", "index") if known else []
            held = self.row("SELECT 1 FROM documents WHERE alias = ? AND file_id = ?", alias, item.file_id)
            if item.title and ("source_revoked" in problems or (item.status == "published" and held is None)):
                item = item.model_copy(
                    update={"title": None, "status": "withdrawn", "reason": "text_purged", "chunks": 0}
                )
            items.append(item)
        if tuple(items) != manifest.items:
            changed = ImportManifest(**{**dict(manifest), "items": tuple(items)})
            self.db.execute("UPDATE imports SET manifest = ? WHERE alias = ?", (changed.canonical().decode(), alias))
            self._audit(self._actor, "manifest_reduced", alias, {"manifest": changed.digest()})

    # Review of quarantined text

    def _cleared(self, sha256: str) -> bool:
        return self.row("SELECT 1 FROM cleared WHERE sha256 = ?", sha256) is not None

    def quarantined(self, alias: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT chunk_id, section, text, sha256, detail FROM chunks WHERE alias = ? AND quarantined = 1", (alias,)
        )
        keep = ("chunk_id", "section", "text", "sha256")
        return [{**{k: row[k] for k in keep}, "flags": json.loads(row["detail"])["flags"]} for row in rows]

    def clear(self, sha256: str, *, reviewer: str) -> None:
        """Let one exact text be cited after a person read it. It keeps its warning flags."""
        self._research.policy.check("reviewers", reviewer)
        with self.transaction():
            rows = self.db.execute("SELECT * FROM chunks WHERE sha256 = ? AND quarantined = 1", (sha256,)).fetchall()
            require(rows, "chunk_unknown")
            self.db.execute("INSERT INTO cleared VALUES (?, ?, ?)", (sha256, reviewer, self.now))
            self.db.execute("UPDATE chunks SET quarantined = 0 WHERE sha256 = ?", (sha256,))
            values = [(row["text"], row["alias"], row["chunk_id"]) for row in rows]
            self.db.executemany("INSERT INTO chunk_text VALUES (?, ?, ?)", values)
            self._audit(reviewer, "chunk_cleared", sha256)

    # Search

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        """The `KnowledgeStore` port. Use `find` for warnings, duplicates and the node to register."""
        return tuple(hit.source for hit in self.find(query, limit))

    def find(self, query: str, limit: int = 10) -> list[Hit]:
        """Best matches that may be used for retrieval now. Words are matched literally; there is no query syntax."""
        require(1 <= limit <= 50, "limit_invalid")
        words = list(dict.fromkeys(re.findall(r"\w+", query.casefold())))[:32]
        require(words, "query_empty")
        rows = self.db.execute(
            "SELECT alias, chunk_id FROM chunk_text WHERE chunk_text MATCH ? ORDER BY rank, chunk_id",
            (" OR ".join(f'"{word}"' for word in words),),
        ).fetchall()
        hits: dict[str, Hit] = {}
        also: dict[str, list[str]] = defaultdict(list)
        usable: dict[tuple[str, str], bool] = {}
        for row in rows:
            key = (row["alias"], row["chunk_id"])
            data = self._chunk(*key)
            source = (data["alias"], data["file_id"])
            if source not in usable:
                usable[source] = not self._chunk_problems(data)
            if not usable[source]:
                continue
            if self._protected(data):
                continue
            if data["sha256"] in hits:
                also[data["sha256"]].append(f"{data['title']}: {data['section']}"[:500])
            elif len(hits) < limit:
                hits[data["sha256"]] = self._hit(data)
        return [Hit(**{**hit.__dict__, "also_at": tuple(also[key])}) for key, hit in hits.items()]

    def trace(self, chunk_id: str) -> Hit:
        """The exact source behind an earlier citation. Refused as soon as that source may no longer be used."""
        rows = self.db.execute("SELECT alias FROM chunks WHERE chunk_id = ? AND quarantined = 0", (chunk_id,))
        for row in rows.fetchall():
            data = self._chunk(row["alias"], chunk_id)
            problems = self._chunk_problems(data) or (["holdout_content"] if self._protected(data) else [])
            if problems:
                raise Refused(problems[0])
            return self._hit(data)
        raise Refused("citation_withdrawn")

    def _chunk(self, alias: str, chunk_id: str) -> Any:
        return self.row(
            "SELECT c.*, d.revision, d.title, d.url, d.retrieved_at, i.generation, i.checked_at, i.max_age,"
            " i.integration FROM chunks c JOIN documents d USING (alias, file_id) JOIN imports i USING (alias)"
            " WHERE c.alias = ? AND c.chunk_id = ?",
            alias,
            chunk_id,
        )

    def _chunk_problems(self, data: Any) -> list[str]:
        oldest = format_timestamp(parse_timestamp(self.now) - timedelta(hours=data["max_age"]))
        stale = ["import_stale"] if data["checked_at"] <= oldest else []
        return stale + self._research.source_problems(data["file_id"], data["revision"], "rag")

    def _protected(self, data: Any) -> bool:
        """The custodian may have protected something after the import. Without a guard nothing is served."""
        return self._guard is None or self._guard.overlaps(data["title"]) or self._guard.overlaps(data["text"])

    def _hit(self, data: Any) -> Hit:
        reference = EvidenceReference(
            reference_id=data["chunk_id"],
            title=data["title"][:500] or "untitled",
            locator=DriveLocator(file_id=data["file_id"], revision=data["revision"], section=data["section"]),
            content_sha256=data["sha256"],
            data_class=DataClass.SYNTHETIC if data["integration"] == "mock" else DataClass.INTERNAL,
            evidence_class=EvidenceClass.RESEARCH_ONLY,
            retrieved_at=data["retrieved_at"],
        )
        return Hit(
            source=RetrievedSource(reference, data["text"].encode()),
            chunk_id=data["chunk_id"],
            source_alias=data["alias"],
            url=data["url"],
            generation=data["generation"],
            source_node=f"source:{data['file_id']}@{data['revision']}",
            flags=tuple(json.loads(data["detail"])["flags"]),
            also_at=(),
        )


def public_manifest(manifest: ImportManifest) -> ImportManifest:
    """The form that may leave the private store: counts, statuses and reasons only."""
    blank = {"title": None, "file_id": None, "revision": None, "content_sha256": None}
    # Whoever uploads a file chooses its media type, so an unknown one could carry a private word.
    known = {*READ_AS, FOLDER, SHORTCUT}
    items = tuple(
        item.model_copy(update={**blank, "media_type": item.media_type if item.media_type in known else "other"})
        for item in manifest.items
    )
    return ImportManifest(**{**dict(manifest), "visibility": "public", "items": items})

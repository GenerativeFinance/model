"""Import approved Drive files into generations, and answer searches with exact citations.

One import reads metadata, checks rights, reads only the allowed files, checks everything again, and then changes in one
transaction only what differs from the previous generation. An interruption leaves the previous generation as it was,
except that a file which Drive no longer shows stops being served at once.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from gefi_model.adapters.drive.chunks import CHUNKER, Chunk, chunk
from gefi_model.adapters.drive.parsers import Block, ParseError, parse_isolated
from gefi_model.adapters.drive.source import (
    DOCUMENT,
    DOCX,
    FOLDER,
    MAX_BYTES,
    MAX_FILES,
    READ_AS,
    SHEET,
    SHORTCUT,
    XLSX,
    DriveGone,
    DriveReader,
    DriveUnavailable,
    FileMeta,
)
from gefi_model.canonical import canonical_bytes, digest, sha256_hex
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
from gefi_model.knowledge.contracts import (
    ClaimEvidence,
    ImportManifest,
    ManifestConflict,
    ManifestItem,
    SourceLocator,
    SourceRevision,
)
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
GENERATIONS = """
ALTER TABLE imports ADD COLUMN scope TEXT NOT NULL DEFAULT '';
ALTER TABLE imports ADD COLUMN authority TEXT NOT NULL DEFAULT '';
ALTER TABLE imports ADD COLUMN identity TEXT NOT NULL DEFAULT '';
ALTER TABLE imports ADD COLUMN research_head TEXT NOT NULL DEFAULT '';
ALTER TABLE documents ADD COLUMN guard TEXT NOT NULL DEFAULT '';
ALTER TABLE documents ADD COLUMN total INTEGER NOT NULL DEFAULT 0;
UPDATE documents SET total = (SELECT count(*) FROM chunks c WHERE c.alias = documents.alias
  AND c.file_id = documents.file_id);
CREATE TABLE numbered (
  id INTEGER PRIMARY KEY, alias TEXT NOT NULL, chunk_id TEXT NOT NULL, file_id TEXT NOT NULL, position INTEGER NOT NULL,
  section TEXT NOT NULL, text TEXT NOT NULL, sha256 TEXT NOT NULL, detail TEXT NOT NULL, quarantined INTEGER NOT NULL,
  UNIQUE (alias, chunk_id), UNIQUE (alias, file_id, position),
  FOREIGN KEY (alias, file_id) REFERENCES documents ON DELETE CASCADE
) STRICT;
INSERT INTO numbered (alias, chunk_id, file_id, position, section, text, sha256, detail, quarantined)
  SELECT alias, chunk_id, file_id, position, section, text, sha256, detail, quarantined FROM chunks
  ORDER BY alias, file_id, position;
DROP TABLE chunks;
ALTER TABLE numbered RENAME TO chunks;
CREATE INDEX held_chunks ON chunks (alias, file_id) WHERE quarantined = 1;
DROP TABLE chunk_text;
CREATE VIRTUAL TABLE chunk_text USING fts5(text);
INSERT INTO chunk_text (chunk_text, rank) VALUES ('secure-delete', 1);
INSERT INTO chunk_text (rowid, text) SELECT id, text FROM chunks WHERE quarantined = 0;
DROP TABLE staged;
CREATE TABLE staged (
  alias TEXT NOT NULL, file_id TEXT NOT NULL, revision TEXT NOT NULL, content_sha256 TEXT NOT NULL,
  retrieved_at TEXT NOT NULL, chunker TEXT NOT NULL, guard TEXT NOT NULL, integration TEXT NOT NULL,
  chunks TEXT NOT NULL, PRIMARY KEY (alias, file_id)
) STRICT;
CREATE TABLE accepted_scopes (
  alias TEXT PRIMARY KEY, before TEXT NOT NULL, after TEXT NOT NULL, officer TEXT NOT NULL, at TEXT NOT NULL
) STRICT;
"""
"""Text and search row share one number, so that one file can be replaced without reading the others."""
BY_CONTENT = """
CREATE INDEX chunk_content ON chunks (sha256, chunk_id, alias);
"""
BATCH = 200
FIRST_PAGE, LAST_PAGE = 200, 4_000
"""Matches fetched at once. Pages grow, because every page ranks all matches again."""
MAX_PLACES = 100
MAX_DEPTH = 16
WORD_EXTRACTION = f"{CHUNKER}-docx-2"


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

    def normal(self) -> dict[str, Any]:
        """The same value for the same permission, whatever the order in the file. It names private files."""
        return {
            "root": self.root,
            "folders": dict(sorted(self.folders.items())),
            "files": sorted(self.files),
            "excluded": sorted(self.excluded),
            "fresh_hours": self.fresh_hours,
        }

    def digest(self) -> str:
        return digest(self.normal())

    def wider_than(self, before: dict[str, Any]) -> list[str]:
        """In which ways this scope allows more than `before`. The list names nothing private."""
        folders = before["folders"]
        ways = {
            "root_changed": self.root != before["root"],
            "folder_added": bool(self.folders.keys() - folders.keys()),
            "folder_opened": any(self.folders.get(k) == "all" and v == "listed" for k, v in folders.items()),
            "file_added": bool(self.files - set(before["files"])),
            "exclusion_removed": bool(set(before["excluded"]) - self.excluded),
            "served_longer": self.fresh_hours > before["fresh_hours"],
        }
        return [way for way, found in ways.items() if found]


@dataclass
class _Item:
    meta: FileMeta
    reason: str | None = None
    content_sha256: str | None = None
    retrieved_at: str = ""
    folder: str | None = None
    kept: bool = False
    """The current generation has this text already. Otherwise it is staged."""
    total: int = 0
    flagged: tuple[str, ...] = ()
    """Digests of new pieces that need a reviewer. The text itself is never held for more than one file."""


@dataclass(frozen=True)
class Generation:
    """Which import answers now. `identity` differs whenever the content, the scope, the policy or the guard differs."""

    alias: str
    number: int
    identity: str
    scope: str
    authority: str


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
    """Other usable places with the same text."""
    more_places: bool = False
    """There are more such places than `MAX_PLACES`. They are left out here, but not forgotten silently."""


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
    migrations = (SCHEMA, GENERATIONS, BY_CONTENT)

    def __init__(
        self,
        path: Path | str,
        research: ResearchStore,
        *,
        guard: HoldoutGuard | None,
        actor: str = "drive-importer",
        parser: Parser = parse_isolated,
        clock: Clock = utc_now,
        read_only: bool = False,
    ) -> None:
        self._research, self._guard, self._actor, self._parser = research, guard, actor, parser
        super().__init__(path, clock=clock, read_only=read_only)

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
        require(dry_run or self.scope_is_accepted(scope), "scope_widened")
        items, parents = self._discover(reader, scope)
        if dry_run:
            for item in items:
                if item.reason is None:
                    item.reason = self._rights_problem(item.meta, checking=True) or "dry_run"
            return self._manifest(scope, items, started, "private")
        require(self._generation(scope.alias) == started, "concurrent_import")
        self._stop(items + self._missing(scope.alias, items))
        wanted = [item for item in items if item.reason is None]
        for start in range(0, len(wanted), BATCH):
            # Drive is not asked and nothing is parsed here, so a withdrawal waits for one short batch at most.
            with self._research.transaction():
                for item in wanted[start : start + BATCH]:
                    self._admit(scope, item)
        self._prune_staged(scope.alias, wanted, started)
        confirmed: dict[str, bool] = {}
        for item in wanted:
            if item.reason is None:
                self._load(reader, scope, item, parents, confirmed)
        self._recheck(reader, items, parents)
        return self._publish(reader, scope, items, started)

    def scope_change(self, scope: DriveScope) -> list[str]:
        """What this scope allows beyond the last import. Empty before the first one, and for a narrower scope."""
        row = self.row("SELECT scope FROM imports WHERE alias = ?", scope.alias)
        if row is None:
            return []
        return scope.wider_than(json.loads(row["scope"])) if row["scope"] else ["scope_not_recorded"]

    def scope_is_accepted(self, scope: DriveScope) -> bool:
        if not self.scope_change(scope):
            return True
        row = self.row("SELECT * FROM accepted_scopes WHERE alias = ?", scope.alias)
        return bool(row and (row["before"], row["after"]) == (self._last_scope(scope.alias), scope.digest()))

    def _last_scope(self, alias: str) -> str:
        row = self.row("SELECT scope FROM imports WHERE alias = ?", alias)
        return digest(json.loads(row["scope"])) if row and row["scope"] else ""

    def accept_scope(self, scope: DriveScope, scope_digest: str, *, officer: str) -> None:
        """A rights officer lets the next import use one exact wider scope. It counts once, from this scope only."""
        self._research.policy.check("rights_officers", officer)
        require(scope.digest() == scope_digest, "scope_digest_mismatch")
        with self.transaction():
            require(self.scope_change(scope), "scope_not_wider")
            before = self._last_scope(scope.alias)
            self.db.execute(
                "INSERT OR REPLACE INTO accepted_scopes VALUES (?, ?, ?, ?, ?)",
                (scope.alias, before, scope_digest, officer, self.now),
            )
            self._audit(officer, "scope_accepted", scope.alias, {"before": before, "after": scope_digest})

    def generation(self, alias: str) -> Generation:
        row = self.row("SELECT * FROM imports WHERE alias = ?", alias)
        require(row, "import_unknown")
        return Generation(alias, row["generation"], row["identity"], self._last_scope(alias), row["authority"])

    def _authority(self) -> str:
        """The policy and guard under which something was found acceptable."""
        guard = self._guard.digest if self._guard else None
        return digest({"policy": self._research.policy.digest(), "guard": guard})

    def _missing(self, alias: str, items: list[_Item]) -> list[_Item]:
        """Files of the last generation that Drive no longer shows."""
        present = {item.meta.file_id for item in items}
        rows = self.db.execute(
            "SELECT file_id, title, revision FROM documents WHERE alias = ? ORDER BY file_id", (alias,)
        )
        return [
            _Item(
                FileMeta(row["file_id"], row["title"], "application/octet-stream", row["revision"]), "source_withdrawn"
            )
            for row in rows
            if row["file_id"] not in present
        ]

    def _stop(self, items: list[_Item]) -> None:
        """Claims that cite a refused file stop now, and so do answers from it. Missing rights stop them on their own.

        This is another database, so it always goes first. A crash afterwards leaves less available, never more.
        """
        with self._research.transaction():
            for item in items:
                if item.reason and not item.reason.startswith("right_"):
                    self._research.mark_unavailable(item.meta.file_id, actor=self._actor, system="drive")

    def _generation(self, alias: str) -> int:
        row = self.row("SELECT generation FROM imports WHERE alias = ?", alias)
        return int(row["generation"]) if row else 0

    def _discover(self, reader: DriveReader, scope: DriveScope) -> tuple[list[_Item], dict[str, str | None]]:
        """List allowed folders. A folder is opened once, so a cycle ends, and a shortcut is never followed."""
        found: dict[str, _Item] = {}
        queue = deque([(scope.root, 0)])
        parents: dict[str, str | None] = {scope.root: None}
        while queue:
            folder, depth = queue.popleft()
            require(depth <= MAX_DEPTH, "folder_too_deep")
            try:
                children = reader.children(folder)
            except DriveGone:
                if folder in found:
                    found[folder].reason = "folder_inaccessible"
                else:
                    found[folder] = _Item(
                        FileMeta(folder, "Unavailable root", FOLDER, UNREADABLE), "folder_inaccessible"
                    )
                continue  # Its files are missing from this import, so they are withdrawn.
            for meta in map(_safe, children):
                if prior := found.get(meta.file_id):
                    if prior.meta != meta:
                        raise DriveUnavailable("the listing contains conflicting file revisions")
                    continue
                reason = self._scope_problem(meta, scope, folder)
                found[meta.file_id] = _Item(meta, reason, folder=folder)
                require(len(found) <= MAX_FILES, "too_many_files")
                if meta.media_type == FOLDER and reason is None and meta.file_id not in parents:
                    parents[meta.file_id] = folder
                    queue.append((meta.file_id, depth + 1))
        included = {key for key, item in found.items() if item.reason is None and item.meta.media_type != FOLDER}
        for item in found.values():
            if item.reason == "shortcut":
                inside = item.meta.shortcut_target in included
                item.reason = "shortcut_to_included_file" if inside else "shortcut_outside_scope"
        return [item for _, item in sorted(found.items()) if item.meta.media_type != FOLDER or item.reason], parents

    @staticmethod
    def _extraction_version(meta: FileMeta) -> str:
        return {DOCX: WORD_EXTRACTION, XLSX: f"{CHUNKER}-xlsx-2"}.get(READ_AS.get(meta.media_type, ""), CHUNKER)

    @staticmethod
    def _scope_problem(meta: FileMeta, scope: DriveScope, folder: str) -> str | None:
        if meta.file_id in scope.excluded:
            return "excluded_by_custodian"
        if meta.revision == UNREADABLE:
            return "metadata_invalid"
        if folder not in meta.parents:
            return "listing_parent_mismatch"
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

    def _rights_problem(self, meta: FileMeta, *, checking: bool = False) -> str | None:
        """Storage and indexing must be granted for this revision before any bytes are read."""
        problems = self._research.source_problems(meta.file_id, meta.revision, "index", system="drive")
        return next((code for code in problems if not (checking and code == "source_stale")), None)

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
            ),
            ordered_revision=meta.media_type in (DOCUMENT, SHEET),
            pending_confirmation=True,
        )

    def _admit(self, scope: DriveScope, item: _Item) -> None:
        """Make the revision known and ask for its rights, before any bytes are read."""
        try:
            self._register(scope, item.meta, None)
            item.reason = self._rights_problem(item.meta, checking=True)
        except GefiModelError as error:
            item.reason = error.code

    def _prune_staged(self, alias: str, items: list[_Item], started: int) -> None:
        staged = self.db.execute("SELECT file_id, revision, chunker FROM staged WHERE alias = ?", (alias,)).fetchall()
        if not staged:
            return
        current = {
            (item.meta.file_id, item.meta.revision, self._extraction_version(item.meta))
            for item in items
            if item.reason is None
        }
        expired = [(alias, *row) for row in staged if tuple(row) not in current]
        if expired:
            with self.transaction():
                require(self._generation(alias) == started, "concurrent_import")
                self.db.executemany(
                    "DELETE FROM staged WHERE alias = ? AND file_id = ? AND revision = ? AND chunker = ?", expired
                )

    def _load(
        self,
        reader: DriveReader,
        scope: DriveScope,
        item: _Item,
        parents: dict[str, str | None],
        confirmed: dict[str, bool],
    ) -> None:
        """Have one item's text ready, or the reason why not. Each finished file is staged, also for a later retry."""
        meta, chunks = item.meta, []
        try:
            if self._reuse(reader, scope.alias, item):
                return
            item.reason = self._metadata_problem(reader, item, parents, confirmed)
            if item.reason:
                self._invalidate(item)
                return
            raw = reader.content(meta)
            require(len(raw) <= MAX_BYTES, "source_too_large")
            exported = READ_AS[meta.media_type] != meta.media_type
            require(exported or meta.size in (None, len(raw)), "content_mismatch")
            content = sha256_hex(raw)
            require(meta.sha256 in (None, content), "content_mismatch")
            blocks = self._parser(raw, READ_AS[meta.media_type])
            check(self._guard, meta.name, "\n".join(block.text for block in blocks))
            if any(block.source_text is not None for block in blocks):
                check(self._guard, "\n".join(block.source_text or block.text for block in blocks))
            item.content_sha256, item.retrieved_at = content, self.now
            chunks = chunk(meta.file_id, meta.revision, blocks)
            self._register(scope, meta, content)
        except ParseError as error:
            item.reason = str(error)
        except GefiModelError as error:
            if error.code == "drive_unavailable":
                raise
            item.reason = error.code
        if item.reason:
            self._invalidate(item)
            return
        self._sized(item, chunks)
        with self.transaction():
            self.db.execute(
                "INSERT OR REPLACE INTO staged VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    scope.alias,
                    meta.file_id,
                    meta.revision,
                    item.content_sha256,
                    item.retrieved_at,
                    self._extraction_version(meta),
                    self._guard_digest,
                    reader.integration.value,
                    json.dumps([asdict(c) for c in chunks]),
                ),
            )

    @property
    def _guard_digest(self) -> str:
        return self._guard.digest if self._guard else ""

    @staticmethod
    def _sized(item: _Item, chunks: list[Chunk]) -> None:
        item.total, item.flagged = len(chunks), tuple(c.sha256 for c in chunks if c.quarantined)

    def _reuse(self, reader: DriveReader, alias: str, item: _Item) -> bool:
        """Take an unchanged revision from the current generation, or from an import that was interrupted.

        Whether the file may be used was decided again by now. Only its text is taken over, and that is compared with
        the guard again when the custodian has another one.
        """
        meta = item.meta
        key = (alias, meta.file_id, meta.revision, self._extraction_version(meta))
        row = self.row("SELECT * FROM documents WHERE alias = ? AND file_id = ? AND revision = ? AND chunker = ?", *key)
        kept = row is not None
        if not kept:
            row = self.row(
                "SELECT * FROM staged WHERE alias = ? AND file_id = ? AND revision = ? AND chunker = ?"
                " AND integration = ?",
                *key,
                reader.integration.value,
            )
        if row is None:
            return False
        require(meta.sha256 in (None, row["content_sha256"]), "content_mismatch")
        if row["chunker"] == WORD_EXTRACTION and row["guard"] != self._guard_digest:
            # Cached excerpts omit the extra source text used to check normalized Word content.
            return False
        if kept:
            item.kept, item.total = True, row["total"]
        else:
            self._sized(item, _staged_chunks(row["chunks"]))
        # A new name comes without a new revision.
        check(self._guard, meta.name)
        if row["guard"] != self._guard_digest:
            if item.kept:
                found = self.db.execute(
                    "SELECT text FROM chunks WHERE alias = ? AND file_id = ? ORDER BY position", (alias, meta.file_id)
                )
                check(self._guard, "\n".join(text for (text,) in found))
            else:
                check(self._guard, "\n".join(c.text for c in _staged_chunks(row["chunks"])))
        item.content_sha256, item.retrieved_at = row["content_sha256"], row["retrieved_at"]
        return True

    @staticmethod
    def _folder_in_scope(
        reader: DriveReader, folder: str, parents: dict[str, str | None], confirmed: dict[str, bool]
    ) -> bool:
        if folder in confirmed:
            return confirmed[folder]
        parent = parents[folder]
        valid = False
        if parent is None or DriveIndex._folder_in_scope(reader, parent, parents, confirmed):
            try:
                meta = reader.metadata(folder)
            except DriveGone:
                pass
            else:
                valid = (
                    meta.file_id == folder
                    and meta.media_type == FOLDER
                    and not meta.trashed
                    and (parent is None or parent in meta.parents)
                )
        confirmed[folder] = valid
        return valid

    def _metadata_problem(
        self, reader: DriveReader, item: _Item, parents: dict[str, str | None], confirmed: dict[str, bool]
    ) -> str | None:
        if item.folder is None or not self._folder_in_scope(reader, item.folder, parents, confirmed):
            return "folder_scope_changed"
        try:
            now = reader.metadata(item.meta.file_id)
        except DriveGone:
            return "source_gone"
        if now != item.meta:
            return "source_gone" if now.trashed or not now.can_download else "changed_during_import"
        return None

    def _recheck(self, reader: DriveReader, items: list[_Item], parents: dict[str, str | None]) -> None:
        """Recheck accepted files and the route from their folders to the approved root."""
        confirmed: dict[str, bool] = {}
        for item in items:
            if item.reason is None:
                item.reason = self._metadata_problem(reader, item, parents, confirmed)
                if item.reason:
                    self._invalidate(item)

    def _invalidate(self, item: _Item) -> None:
        """Keep a definite file refusal even when the next provider request aborts the import."""
        self._research.mark_unavailable(
            item.meta.file_id, actor=self._actor, system="drive", revision=item.meta.revision
        )

    def _confirmed_head(self, scope: DriveScope, items: list[_Item]) -> str:
        """Renew only checked bytes after final scope checks and the index write. Capture the matching audit head."""
        until = format_timestamp(parse_timestamp(self.now) + timedelta(hours=scope.fresh_hours))
        with self._research.transaction():
            for item in items:
                if item.reason is None:
                    require(not self._rights_problem(item.meta, checking=True), "rights_changed_during_import")
                    require(item.content_sha256 is not None, "content_missing")
                    self._research.confirm_fresh(
                        item.meta.file_id,
                        item.meta.revision,
                        actor=self._actor,
                        fresh_until=until,
                        content_sha256=item.content_sha256,
                    )
            return self._research.audit_head()

    def _publish(self, reader: DriveReader, scope: DriveScope, items: list[_Item], started: int) -> ImportManifest:
        alias = scope.alias
        with self.transaction():
            require(self._generation(alias) == started and self.scope_is_accepted(scope), "concurrent_import")
            for item in items:
                if item.reason is None:
                    item.reason = self._rights_problem(item.meta, checking=True)
                if item.reason is None:
                    # Another import or a purge may have taken the text away without publishing a generation.
                    table = "documents" if item.kept else "staged"
                    held = (
                        "SELECT 1 FROM {} WHERE alias = ? AND file_id = ? AND revision = ?"
                        " AND content_sha256 = ? AND chunker = ?"
                    )
                    values = (alias, item.meta.file_id, item.meta.revision, item.content_sha256)
                    require(
                        self.row(held.format(table), *values, self._extraction_version(item.meta)), "concurrent_import"
                    )
            items += self._missing(alias, items)
            self._stop(items)
            manifest = self._manifest(scope, items, started + 1, "private")
            authority = self._authority()
            previous = self.row("SELECT * FROM imports WHERE alias = ?", alias)
            if previous and (digest(json.loads(previous["scope"] or "null")), previous["authority"]) == (
                scope.digest(),
                authority,
            ):
                old = ImportManifest.model_validate_json(previous["manifest"])
                if all(item.kept or item.reason for item in items) and self._outcome(old) == self._outcome(manifest):
                    self.db.execute("DELETE FROM staged WHERE alias = ?", (alias,))
                    self.db.execute(
                        "UPDATE imports SET checked_at = ?, research_head = ? WHERE alias = ?",
                        (self.now, self._confirmed_head(scope, items), alias),
                    )
                    return old
            identity = digest(
                {
                    "alias": alias,
                    "manifest": manifest.digest(),
                    "scope": scope.digest(),
                    "authority": authority,
                    "integration": reader.integration.value,
                    "after": previous["identity"] if previous else "",
                }
            )
            self.db.execute(
                "INSERT INTO imports VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
                " generation = excluded.generation, checked_at = excluded.checked_at, max_age = excluded.max_age,"
                " integration = excluded.integration, manifest = excluded.manifest, scope = excluded.scope,"
                " authority = excluded.authority, identity = excluded.identity, research_head = excluded.research_head",
                (
                    alias,
                    manifest.generation,
                    self.now,
                    scope.fresh_hours,
                    reader.integration.value,
                    manifest.canonical().decode(),
                    canonical_bytes(scope.normal()).decode(),
                    authority,
                    identity,
                    "",
                ),
            )
            for item in items:
                self._apply(alias, item)
            self.db.execute("DELETE FROM staged WHERE alias = ?", (alias,))
            self.db.execute("DELETE FROM accepted_scopes WHERE alias = ?", (alias,))
            detail = {"generation": manifest.generation, "manifest": manifest.digest(), "identity": identity}
            self._audit(self._actor, "import_published", alias, detail)
            self.db.execute(
                "UPDATE imports SET research_head = ? WHERE alias = ?", (self._confirmed_head(scope, items), alias)
            )
        return manifest

    @staticmethod
    def _outcome(manifest: ImportManifest) -> str:
        """Everything that matters about a result except when it was seen."""
        wire = manifest.to_wire()
        items = [item for item in wire["items"] if item["reason"] != "source_withdrawn"]
        return digest([[{**item, "item": ""} for item in items], len(wire["conflicts"])])

    def _erase(self, alias: str, file_id: str) -> None:
        """Remove one file's document, pieces and search rows."""
        ids = self.db.execute("SELECT id FROM chunks WHERE alias = ? AND file_id = ?", (alias, file_id)).fetchall()
        self.db.executemany("DELETE FROM chunk_text WHERE rowid = ?", (tuple(row) for row in ids))
        self.db.execute("DELETE FROM documents WHERE alias = ? AND file_id = ?", (alias, file_id))

    def _apply(self, alias: str, item: _Item) -> None:
        """Bring one file to its new state. A file whose text is unchanged costs one row at most."""
        meta = item.meta
        if item.reason is None and item.kept:
            self.db.execute(
                "UPDATE documents SET title = ?, url = ?, guard = ? WHERE alias = ? AND file_id = ?"
                " AND (title, url, guard) IS NOT (?, ?, ?)",
                (*(now := (meta.name, meta.url, self._guard_digest)), alias, meta.file_id, *now),
            )
            return
        self._erase(alias, meta.file_id)
        if item.reason:
            return
        self.db.execute(
            "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                alias,
                meta.file_id,
                meta.revision,
                meta.name,
                meta.url,
                item.content_sha256,
                self._extraction_version(meta),
                item.retrieved_at,
                self._guard_digest,
                item.total,
            ),
        )
        stored = self.row("SELECT chunks FROM staged WHERE alias = ? AND file_id = ?", alias, meta.file_id)
        for position, piece in enumerate(_staged_chunks(stored["chunks"])):
            held = piece.quarantined and not self._cleared(piece.sha256)
            rest = {k: v for k, v in asdict(piece).items() if k not in ("text", "sha256")}
            number = self.db.execute(
                "INSERT INTO chunks (alias, chunk_id, file_id, position, section, text, sha256, detail, quarantined)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
            ).lastrowid
            if not held:
                self.db.execute("INSERT INTO chunk_text (rowid, text) VALUES (?, ?)", (number, piece.text))

    def _waiting(self, alias: str, item: _Item) -> int:
        """How many pieces of an accepted file still wait for a reviewer."""
        if not item.kept:
            return sum(not self._cleared(sha256) for sha256 in item.flagged)
        found = "SELECT count(*) FROM chunks WHERE alias = ? AND file_id = ? AND quarantined = 1"
        return int(self.row(found, alias, item.meta.file_id)[0])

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
                    chunks=0 if refused else item.total,
                    quarantined_chunks=0 if refused else self._waiting(scope.alias, item),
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
                self._erase(alias, file_id)
                self.db.execute("DELETE FROM staged WHERE alias = ? AND file_id = ?", (alias, file_id))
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
            values = [(row["id"], row["text"]) for row in rows]
            self.db.executemany("INSERT INTO chunk_text (rowid, text) VALUES (?, ?)", values)
            self._audit(reviewer, "chunk_cleared", sha256)

    # Search

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        """The `KnowledgeStore` port. Use `find` for warnings, duplicates and the node to register."""
        return tuple(hit.source for hit in self.find(query, limit))

    def find(self, query: str, limit: int = 10) -> list[Hit]:
        """Best matches that may be used for retrieval now. Words are matched literally; there is no query syntax.

        All text comes from one import generation. If a right, a claim or a source changes while the search runs, the
        search starts again.
        """
        require(1 <= limit <= 50, "limit_invalid")
        words = list(dict.fromkeys(re.findall(r"\w+", query.casefold())))[:32]
        require(words, "query_empty")
        for _ in range(3):
            before = self._research.audit_head()
            with self._snapshot():
                hits = self._search(" OR ".join(f'"{word}"' for word in words), limit)
            if self._research.audit_head() == before:
                return hits
        raise Refused("rights_changed_during_search")

    @contextmanager
    def _snapshot(self) -> Iterator[None]:
        """Read one state of the index. An import may work meanwhile and waits only to finish its transaction."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.execute("ROLLBACK")

    def _ranked(self, match: str, denied: set[str]) -> Iterator[Any]:
        """Matches from best to worst, one page in memory. `denied` grows while the caller reads, and is left out."""
        size, last = FIRST_PAGE, None
        while True:
            after = "" if last is None else " AND (t.rank, c.chunk_id, c.alias) > (?, ?, ?)"
            page = self.db.execute(
                "SELECT c.id, c.alias, c.file_id, c.chunk_id, c.sha256, t.rank FROM chunk_text t"  # noqa: S608
                " JOIN chunks c ON c.id = t.rowid WHERE chunk_text MATCH ?"
                f" AND c.alias || char(31) || c.file_id NOT IN (SELECT value FROM json_each(?)){after}"
                " ORDER BY t.rank, c.chunk_id, c.alias LIMIT ?",
                (match, json.dumps(sorted(denied)), *(last or ()), size),
            ).fetchall()
            yield from page
            if len(page) < size:
                return
            last = (page[-1]["rank"], page[-1]["chunk_id"], page[-1]["alias"])
            size = min(size * 4, LAST_PAGE)

    def _search(self, match: str, limit: int) -> list[Hit]:
        sources: dict[str, bool] = {}
        denied: set[str] = set()

        def usable(row: Any) -> bool:
            key = f"{row['alias']}\x1f{row['file_id']}"
            if key not in sources:
                sources[key] = not self._chunk_problems(self._document(row["alias"], row["file_id"]))
                if not sources[key]:
                    denied.add(key)
            return sources[key]

        hits: dict[str, tuple[int, Hit]] = {}
        for row in self._ranked(match, denied):
            # Rights come first and the limit counts only what passed them.
            if row["sha256"] in hits or not usable(row):
                continue
            data = self._chunk(row["alias"], row["chunk_id"])
            if not self._protected(data):
                hits[row["sha256"]] = (row["id"], self._hit(data))
                if len(hits) == limit:
                    break
        return [self._with_places(number, sha256, hit, usable) for sha256, (number, hit) in hits.items()]

    def _with_places(self, number: int, sha256: str, hit: Hit, usable: Callable[[Any], bool]) -> Hit:
        """Add where else the same text lies. The same text has the same rank, so every such place is a match too."""
        places: list[str] = []
        same = self.db.execute(
            "SELECT id, alias, file_id, chunk_id FROM chunks WHERE sha256 = ? AND quarantined = 0 AND id <> ?"
            " ORDER BY chunk_id, alias",
            (sha256, number),
        )
        for row in same:
            if usable(row):
                data = self._chunk(row["alias"], row["chunk_id"])
                if not self._protected(data):
                    if len(places) == MAX_PLACES:
                        return replace(hit, also_at=tuple(places), more_places=True)
                    places.append(f"{data['title']}: {data['section']}"[:500])
        return replace(hit, also_at=tuple(places))

    def trace(self, chunk_id: str) -> Hit:
        """The exact source behind an earlier citation, from a consistent generation and rights view."""
        for _ in range(3):
            before = self._research.audit_head()
            with self._snapshot():
                # Probe the existing (alias, chunk_id) key for each import. Searching by chunk alone scans the index.
                ref = self.row(
                    "SELECT i.alias FROM imports i WHERE EXISTS (SELECT 1 FROM chunks c"
                    " WHERE c.alias = i.alias AND c.chunk_id = ? AND c.quarantined = 0) ORDER BY i.alias LIMIT 1",
                    chunk_id,
                )
                if ref is None:
                    raise Refused("citation_withdrawn")
                data = self._chunk(ref["alias"], chunk_id)
                problems = self._chunk_problems(data) or (["holdout_content"] if self._protected(data) else [])
                hit = None if problems else self._hit(data)
            if self._research.audit_head() == before:
                if hit is None:
                    raise Refused(problems[0])
                return hit
        raise Refused("rights_changed_during_search")

    def claim_evidence(
        self, chunk_id: str, *, stance: Literal["supports", "refutes"], integration: Integration
    ) -> ClaimEvidence:
        """Prepare private evidence for a claim candidate from one currently usable, whole chunk."""
        hit = self.trace(chunk_id)
        reference = hit.source.reference
        expected = DataClass.SYNTHETIC if integration == Integration.MOCK else DataClass.INTERNAL
        require(reference.data_class == expected, "drive_citation_integration_mismatch")
        locator = reference.locator
        if not isinstance(locator, DriveLocator):
            raise Refused("drive_citation_invalid")
        structured = {"word_table_row", "office_math"}.intersection(hit.flags)
        require(
            "table_layout_unresolved" not in hit.flags and not (structured and "@" in (locator.section or "")),
            "drive_citation_structure_incomplete",
        )
        quote = sha256_hex(hit.source.content)
        require(quote == reference.content_sha256, "drive_citation_digest_mismatch")
        return ClaimEvidence(
            source_id=locator.file_id,
            revision=locator.revision,
            locator=SourceLocator(kind="record", value=chunk_id),
            quote_sha256=quote,
            stance=stance,
        )

    def confirm_claim_evidence(self, evidence: ClaimEvidence, *, integration: Integration) -> None:
        """Re-read a candidate's chunk and check its exact identity before independent review."""
        require(evidence.locator.kind == "record", "drive_citation_invalid")
        current = self.claim_evidence(evidence.locator.value, stance=evidence.stance, integration=integration)
        require(current == evidence, "drive_citation_mismatch")

    def _document(self, alias: str, file_id: str) -> Any:
        return self.row(
            "SELECT d.file_id, d.revision, d.chunker, d.guard, i.checked_at, i.max_age, i.research_head"
            " FROM documents d"
            " JOIN imports i USING (alias) WHERE d.alias = ? AND d.file_id = ?",
            alias,
            file_id,
        )

    def _chunk(self, alias: str, chunk_id: str) -> Any:
        return self.row(
            "SELECT c.*, d.revision, d.title, d.url, d.retrieved_at, d.chunker, d.guard,"
            " i.generation, i.checked_at, i.max_age,"
            " i.integration, i.research_head FROM chunks c JOIN documents d USING (alias, file_id)"
            " JOIN imports i USING (alias) WHERE c.alias = ? AND c.chunk_id = ?",
            alias,
            chunk_id,
        )

    def _chunk_problems(self, data: Any) -> list[str]:
        oldest = format_timestamp(parse_timestamp(self.now) - timedelta(hours=data["max_age"]))
        stale = ["import_stale"] if data["checked_at"] <= oldest else []
        if data["chunker"] == WORD_EXTRACTION and data["guard"] != self._guard_digest:
            stale.append("drive_guard_recheck_required")
        # A copy of the research store from before this import may have forgotten a withdrawal.
        if data["research_head"] and not self._research.has_event(data["research_head"]):
            stale.append("research_store_older_than_import")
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


def _staged_chunks(stored: str) -> list[Chunk]:
    return [Chunk(**{**piece, "flags": tuple(piece["flags"])}) for piece in json.loads(stored)]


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

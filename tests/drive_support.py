"""A small synthetic Drive with one approved folder and one private folder."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

from knowledge_support import GUARD, POLICY, READ, FakeClock, right, store

from gefi_model.adapters.drive.index import DriveIndex, DriveScope
from gefi_model.adapters.drive.parsers import parse
from gefi_model.adapters.drive.source import FOLDER, MARKDOWN, DriveUnavailable, FileMeta, FixtureDrive
from gefi_model.canonical import sha256_hex as body
from gefi_model.knowledge.contracts import ImportManifest

ROOT, FOLDER_ID, PRIVATE, NOTE = "folder-root", "folder-research", "folder-private", "file-note1"
BODY = b"""# Caching

Unrelated introduction.

Keep the parsed index between runs, keyed by commit.
"""

__all__ = ["BODY", "FOLDER_ID", "NOTE", "PRIVATE", "ROOT", "World", "body", "meta"]


def meta(file_id: str, name: str, **over: Any) -> FileMeta:
    fields: dict[str, Any] = {"media_type": MARKDOWN, "revision": "rev-1", "parents": (FOLDER_ID,)}
    return FileMeta(file_id, name, **{**fields, **over})


class Drive(FixtureDrive):
    world: World

    def content(self, meta: FileMeta) -> bytes:
        limit = self.world.fail_after_content
        if limit is not None:
            if limit == 0:
                raise DriveUnavailable("synthetic interruption")
            self.world.fail_after_content = limit - 1
        raw = super().content(meta)
        if self.world.after_content:
            self.world.after_content()
        return raw


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = FakeClock()
        self.research = store(tmp_path / "research.db", self.clock)
        self.index = DriveIndex(
            tmp_path / "drive.db", self.research, guard=GUARD, actor="importer", parser=parse, clock=self.clock
        )
        self.scope = DriveScope("research", ROOT, {ROOT: "listed", FOLDER_ID: "all"})
        self.fail_after_content: int | None = None
        self.after_content: Callable[[], None] | None = None
        self.drive = Drive()
        self.drive.world = self
        for folder, name, parents in (
            (ROOT, "Root", ()),
            (FOLDER_ID, "Research", (ROOT,)),
            (PRIVATE, "Private", (ROOT,)),
        ):
            self.drive.files[folder] = meta(folder, name, media_type=FOLDER, parents=parents)
        self.add(NOTE, "Caching note", BODY)
        assert POLICY.producers >= {"importer"}

    def add(self, file_id: str, name: str, raw: bytes, *, parent: str = FOLDER_ID, media_type: str = MARKDOWN) -> str:
        self.drive.files[file_id] = meta(file_id, name, parents=(parent,), media_type=media_type)
        self.drive.bodies[file_id] = raw
        return file_id

    def change(self, file_id: str, raw: bytes) -> None:
        old = self.drive.files[file_id]
        number = int(old.revision.removeprefix("rev-")) + 1
        self.drive.files[file_id] = dataclasses.replace(old, revision=f"rev-{number}")
        self.drive.bodies[file_id] = raw

    def approve(self, file_id: str, revision: str = "rev-1", kinds: tuple[str, ...] = READ, **over: Any) -> None:
        """Discover the revision first, then record the rights officer's decisions."""
        self.index.sync(self.drive, self.scope)
        for kind in kinds:
            self.research.decide_right(right(kind, file_id, revision, **over))

    def sync(self) -> ImportManifest:
        return self.index.sync(self.drive, self.scope)

    def read_bytes(self) -> list[str]:
        return [file_id for operation, file_id in self.drive.calls if operation == "content"]

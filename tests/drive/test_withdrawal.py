"""Withdrawal drill: a source leaves every store, including the bytes on disk (issues #4 and #8)."""

from __future__ import annotations

from pathlib import Path

import pytest
from drive_support import BODY, NOTE, World
from knowledge_support import admit, claim, refuses, right

from gefi_model.knowledge.contracts import Claim
from gefi_model.knowledge.status import readable, residue

SECRET = b"keyed by commit"
KEPT = b"A second note that stays available."


def prepared(tmp_path: Path) -> tuple[World, Claim]:
    world = World(tmp_path)
    world.add("file-note2", "Second note", b"# Other\n\n" + KEPT + b"\n")
    for name in (NOTE, "file-note2"):
        world.approve(name)
    world.sync()
    item = claim("c1", NOTE, "rev-1", statement="The index is keyed by commit.")
    admit(world.research, item)
    assert SECRET in BODY
    return world, item


@pytest.mark.parametrize("how", ["revoked", "storage_denied", "index_denied"])
def test_purge_does_not_wait_for_an_import(tmp_path: Path, how: str) -> None:
    world, _ = prepared(tmp_path)
    files = [tmp_path / "drive.db", tmp_path / "research.db"]
    assert residue(files, [SECRET]) == ["drive.db", "research.db"]
    chunk_id = world.index.find("commit")[0].chunk_id
    if how == "revoked":
        world.research.revoke(f"source:{NOTE}", actor="rights-officer", reason="withdrawn", purge=True)
    else:
        kind = how.removesuffix("_denied")
        world.research.decide_right(right(kind, NOTE, "rev-1", decision="denied", decided_at=world.clock.now))
        world.research.revoke("claim:c1", actor="reviewer", reason="withdrawn", purge=True)
    assert world.index.find("commit") == []
    assert world.index.purge_withdrawn() == [("research", NOTE)]
    assert world.index.purge_withdrawn() == []
    refuses("citation_withdrawn", world.index.trace, chunk_id)
    (hit,) = world.index.find("second")
    assert KEPT in hit.source.content
    for store in (world.index, world.research):
        store.verify_audit()
        store.close()
    assert residue([files[0]], [SECRET, b"Caching note"]) == []
    assert residue([files[1]], [SECRET, *([b"Caching note"] if how == "revoked" else [])]) == []
    assert all(readable(path) for path in files)


def test_a_missing_or_damaged_file_is_not_readable(tmp_path: Path) -> None:
    assert not readable(tmp_path / "missing.db")
    assert not (tmp_path / "missing.db").exists()
    (tmp_path / "damaged.db").write_bytes(b"not a database " * 100)
    assert not readable(tmp_path / "damaged.db")


def test_a_stale_file_keeps_its_text(tmp_path: Path) -> None:
    world, _ = prepared(tmp_path)
    world.clock.now = "2026-01-20T00:00:00Z"
    assert world.index.find("commit") == []
    assert world.index.purge_withdrawn() == []
    world.sync()
    assert len(world.index.find("commit")) == 1


def test_a_right_that_returns_brings_the_text_back_by_a_new_import(tmp_path: Path) -> None:
    world, _ = prepared(tmp_path)
    decide = world.research.decide_right
    decide(right("storage", NOTE, "rev-1", decision="denied", decided_at="2026-01-05T00:00:00Z"))
    world.index.purge_withdrawn()
    assert {i.title for i in world.index.manifest("research").items} == {None, "Second note", "Private"}
    decide(right("storage", NOTE, "rev-1", decided_at="2026-01-06T00:00:00Z"))
    world.sync()
    assert len(world.index.find("commit")) == 1


def test_an_interrupted_import_leaves_nothing_after_a_purge(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.add("file-note2", "Second note", KEPT)
    world.sync()
    for name in (NOTE, "file-note2"):
        for kind in ("storage", "index", "rag"):
            world.research.decide_right(right(kind, name, "rev-1"))
    world.fail_after_content = 1
    with pytest.raises(Exception, match="interruption"):
        world.sync()
    assert world.index.row("SELECT count(*) FROM staged")[0] == 1
    world.research.revoke(f"source:{NOTE}", actor="rights-officer", reason="withdrawn", purge=True)
    world.research.revoke("source:file-note2", actor="rights-officer", reason="withdrawn", purge=True)
    world.index.purge_withdrawn()
    world.index.close()
    assert residue([tmp_path / "drive.db"], [SECRET, KEPT, b"Caching note", b"Second note"]) == []

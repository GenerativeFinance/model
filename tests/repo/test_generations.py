"""One writer, many readers, and a stop at any moment (#184). A reader gets one whole generation, or a refusal."""

from __future__ import annotations

import errno
import gc
import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from repo.conftest import World, make_world
from repo.store_worker import Worker, content

from gefi_model.adapters.repo import store as module
from gefi_model.adapters.repo.build import Builder
from gefi_model.adapters.repo.files import pretty, seal
from gefi_model.adapters.repo.store import CATALOGUE, STEPS, IndexStoreError, Snapshot, Store

BEFORE = STEPS[: STEPS.index("published")]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path, "double")


@pytest.fixture
def workers(world: World) -> Iterator[Callable[..., Worker]]:
    made: list[Worker] = []

    def start(**options: Any) -> Worker:
        made.append(Worker(world.store.root, Path(world.repo.path), **options))
        return made[-1]

    yield start
    for worker in made:
        worker.end()


def _next(world: World, number: object) -> str:
    return world.repo.commit(f"n{number}", {"platform/n.ts": f"export const n{number} = 1;\n"})


def _build(world: World, commit: str | None = None) -> None:
    world.build(commit).close()


def _blobs(world: World, commit: str) -> dict[str, str]:
    return {path: entry[1] for path, entry in world.git.ls_tree(commit).items()}


def _whole(world: World, commit: str | None = None) -> str:
    """The commit that a reader gets, after a look at every file of the answer."""
    db, receipt = world.store.open(commit)
    assert content(db) == _blobs(world, receipt["commit"])
    db.close()
    return str(receipt["commit"])


def _tidy(world: World) -> None:
    names = {f.name for f in world.store.generations.iterdir()}
    assert names == set(world.store.history())


def _code(call: Callable[[], object]) -> str:
    with pytest.raises(IndexStoreError) as caught:
        call()
    return caught.value.code


def test_twenty_seven_readers_and_builders_that_overlap(world: World, workers: Callable[..., Worker]) -> None:
    """The builder waits at each of its steps, and the reader runs through or waits at one of two places of its own.

    Only one generation is kept, so every build wants to remove the one that the reader has or is about to take.
    """
    builder, reader = workers(keep=1), workers(keep=1)
    old, pairs = world.commit, 0
    world.store.keep = 1
    _build(world, old)
    for step in STEPS:
        for place in ("through", "chosen", "checked"):
            new = _next(world, pairs)
            builder.start("build", new, step)
            assert builder.answer() == ("at", step)
            reader.start("read", None, *([] if place == "through" else [place]))
            said = reader.answer()
            if place != "through":
                assert said == ("at", place)
            builder.go()
            built, (name, in_use) = builder.answer()
            assert built == "done"
            assert name.startswith(new)
            if place != "through":
                reader.go()
                said = reader.answer()
            # Chosen but not yet held: the old one is gone, and the reader takes the new one. Held: it stays readable.
            expected = old if step in BEFORE and place != "chosen" else new
            assert said == ("done", (expected, _blobs(world, expected))), (step, place)
            held = step in BEFORE and place == "checked"
            assert [n[:40] for n in in_use] == ([old] if held else []), (step, place)
            old, pairs = new, pairs + 1
    _build(world, _next(world, "last"))
    _tidy(world)  # Also what had to stay for a reader is gone by now.
    assert pairs == 27


def test_a_wanted_commit_that_is_removed_meanwhile_is_refused(world: World, workers: Callable[..., Worker]) -> None:
    world.store.keep = 1
    _build(world)
    reader = workers(keep=1)
    reader.start("read", world.commit, "chosen")
    assert reader.answer() == ("at", "chosen")
    _build(world, _next(world, 1))
    reader.go()
    assert reader.answer() == ("refused", "index_stale")


@pytest.mark.parametrize("step", STEPS)
def test_a_killed_build_leaves_the_old_state_or_the_new_one(
    world: World, workers: Callable[..., Worker], step: str
) -> None:
    old = world.commit
    _build(world)
    new, builder = _next(world, 1), workers()
    builder.start("build", new, step)
    assert builder.answer() == ("at", step)
    builder.end()  # SIGKILL
    now = old if step in BEFORE else new
    assert _whole(world) == now
    if now == old:
        assert _code(lambda: world.store.open(new)) == "index_stale"  # Also when its folder is finished.
        assert _code(world.store.rollback) == "index_no_earlier_generation"
    assert _whole(world, old) == old
    _build(world, new)
    assert (_whole(world), _whole(world, old)) == (new, old)
    _tidy(world)


def test_a_same_commit_replacement_never_moves_the_published_directory(
    world: World, workers: Callable[..., Worker]
) -> None:
    world.bridge.identity = "original-parser"
    world.store.keep = 1
    _build(world)
    original = str(world.store.current())
    reader, writer = workers(keep=1), workers(keep=1)
    reader.start("read", world.commit, "checked")
    assert reader.answer() == ("at", "checked")
    writer.start("build", world.commit, "placed")
    assert writer.answer() == ("at", "placed")
    writer.end()
    assert world.store.current() == original
    assert _whole(world, world.commit) == world.commit
    reader.go()
    assert reader.answer() == ("done", (world.commit, _blobs(world, world.commit)))

    old, receipt = world.store.open(world.commit)
    world.bridge.identity = "double"
    made = world.store.build(world.git, world.bridge, world.commit, use_members=False)
    assert made["logical_digest"] == receipt["logical_digest"]
    assert made["generation"] != original
    assert made["in_use"] == [original]
    assert _whole(world) == world.commit
    assert content(old) == _blobs(world, world.commit)
    old.close()
    _build(world)
    _tidy(world)


def test_a_store_path_may_contain_uri_metacharacters(world: World, tmp_path: Path) -> None:
    world.store = Store(tmp_path / "index # 50%?")
    _build(world)
    assert _whole(world, world.commit) == world.commit


CALLS = ("fsync", "replace", "rename", "unlink")


def _failing(monkeypatch: pytest.MonkeyPatch, turn: int) -> list[str]:
    """The `turn`-th call that changes the disk fails as on a full one. Returns the calls that were made."""
    made: list[str] = []

    def wrap(name: str) -> Callable[..., Any]:
        real = getattr(os, name)

        def call(*args: Any, **options: Any) -> Any:
            made.append(name)
            if len(made) == turn:
                raise OSError(errno.ENOSPC, "no space left")
            return real(*args, **options)

        return call

    for name in CALLS:
        monkeypatch.setattr(os, name, wrap(name))
    return made


@pytest.mark.parametrize("action", ["build", "rollback"])
def test_any_write_may_fail(world: World, monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    old = world.commit
    _build(world)
    seen, turn = {old}, 0
    while True:
        turn += 1
        new = _next(world, turn)
        if action == "rollback":
            _build(world, new)
        before = world.store.catalogue()
        with monkeypatch.context() as patched:
            calls = _failing(patched, turn)
            try:
                if action == "build":
                    world.store.build(world.git, world.bridge, new, use_members=False)
                else:
                    world.store.rollback()
                code = None
            except IndexStoreError as error:
                code = error.code
        after = world.store.catalogue()
        assert code in (None, "index_write_failed")
        assert after.sequence - before.sequence in (0, 1)
        assert _whole(world) == str(after.current)[:40]
        if after.sequence == before.sequence:
            assert after == before
            assert code == "index_write_failed"
        seen.add(str(after.current)[:40])
        if len(calls) < turn:
            break
    assert code is None
    assert turn > (3 if action == "rollback" else 8)
    _build(world, _next(world, "last"))
    _tidy(world)


def test_a_database_that_cannot_be_written_is_one_refusal(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(world)

    def full(_: object) -> str:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(Builder, "build", full)
    new = _next(world, 1)
    assert _code(lambda: world.store.build(world.git, world.bridge, new, use_members=False)) == "index_write_failed"
    assert _whole(world) == world.commit
    _tidy(world)


def test_two_builders_take_turns(world: World, workers: Callable[..., Worker]) -> None:
    _build(world)
    one, two, three = workers(), workers(), workers(wait=30)
    first, second = _next(world, 1), _next(world, 2)
    one.start("build", first, "indexed")
    assert one.answer() == ("at", "indexed")
    two.start("build", second)
    assert two.answer() == ("refused", "index_busy")
    three.start("build", second)
    one.go()
    assert one.answer()[0] == three.answer()[0] == "done"
    assert _whole(world) == second
    assert [n[:40] for n in world.store.history()] == [world.commit, first, second]


def test_a_reader_keeps_its_generation_until_it_ends(world: World) -> None:
    world.store.keep = 1
    old = world.build()
    name = str(world.store.current())
    made = world.store.build(world.git, world.bridge, _next(world, 1), use_members=False)
    assert made["in_use"] == [name]
    assert [(u["kept"], u["in_use"]) for u in world.store.usage() if u["name"] == name] == [(False, True)]
    assert content(old.db) == _blobs(world, old.commit)
    assert old.symbols("cashRunway")
    assert _code(lambda: world.store.open(world.commit)) == "index_stale"  # It is no longer offered to anybody new.
    del old  # Nobody closed it.
    gc.collect()
    assert world.store.build(world.git, world.bridge, _next(world, 2), use_members=False)["in_use"] == []
    _tidy(world)


def test_what_the_store_did_not_make_is_left_alone(world: World, tmp_path: Path) -> None:
    world.store.keep = 1
    _build(world)
    notes, away = world.store.generations / "my-notes", tmp_path / "away"
    for folder in (notes, away):
        folder.mkdir()
        (folder / "text").write_text("mine")
    link, work = world.store.generations / f"{'a' * 40}-{'b' * 16}", world.store.generations / ".work-link"
    lookalike = world.store.generations / f"{'a' * 40}-{'c' * 16}"
    lookalike.mkdir()
    (lookalike / "text").write_text("mine")
    link.symlink_to(away)
    work.symlink_to(away)
    _build(world, _next(world, 1))
    assert (notes / "text").read_text() == (away / "text").read_text() == "mine"
    assert link.is_symlink()
    assert work.is_symlink()
    assert (lookalike / "text").read_text() == "mine"


def test_going_back_to_a_commit_is_the_same_twice(world: World) -> None:
    commits = [world.commit, _next(world, 1), _next(world, 2)]
    for commit in commits:
        _build(world, commit)
    name = world.store.rollback(commits[0])
    state = world.store.catalogue()
    assert name.startswith(commits[0])
    assert world.store.rollback(commits[0]) == name
    assert world.store.catalogue() == state
    assert _whole(world) == commits[0]
    assert _code(lambda: world.store.rollback(commits[2])) == "index_stale"
    _build(world, commits[2])  # Its folder is still there. It is checked, and published again.
    assert _whole(world) == commits[2]


def test_going_back_skips_what_is_damaged_but_never_a_commit_that_was_named(world: World) -> None:
    commits = [world.commit, _next(world, 1), _next(world, 2)]
    for commit in commits:
        _build(world, commit)
    (world.store.generations / world.store.history()[1] / "upstream.json").write_text("{}")
    assert _code(lambda: world.store.rollback(commits[1])) == "index_corrupt"
    assert _whole(world) == commits[2]
    assert world.store.rollback().startswith(commits[0])


def _catalogue(world: World) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((world.store.root / CATALOGUE).read_bytes())
    return found


def test_a_catalogue_that_was_changed_is_refused_and_a_build_replaces_it(world: World) -> None:
    _build(world)
    good, file = _catalogue(world), world.store.root / CATALOGUE
    outside: dict[str, Any] = {"name": "../../elsewhere", "receipt": None}
    changes: list[bytes] = [
        b"", b"[]", b"\xff", pretty({**good, "sequence": 9}), pretty({**good, "sequence": 2.5}),
        pretty(seal({**good, "kept": []})), pretty(seal({**good, "kept": [outside], "current": outside["name"]})),
        pretty(seal({**good, "kept": good["kept"] * 2})), pretty(seal({**good, "format": "x/9"})),
        pretty(seal({**good, "kept": [{**good["kept"][0], "receipt": "x"}]})),
    ]  # fmt: skip
    for data in changes:
        file.write_bytes(data)
        assert _code(world.store.open) == "index_corrupt", data
        assert _code(world.store.rollback) == "index_corrupt", data
    new = _next(world, 1)
    made = world.store.build(world.git, world.bridge, new, use_members=False)
    assert (made["catalogue"], made["built_from"], _whole(world)) == ("damaged_and_replaced", None, new)
    assert len(world.store.usage()) == 2  # Nothing is removed on the word of a damaged catalogue.


def test_a_receipt_that_was_not_published_is_refused(world: World) -> None:
    _build(world)
    name = str(world.store.current())
    folder = world.store.generations / name
    receipt = json.loads((folder / "receipt.json").read_bytes())
    (folder / "receipt.json").write_bytes(pretty(seal({**receipt, "built_from": "something else"})))
    assert _code(world.store.open) == "index_corrupt"
    others: list[Any] = [{**receipt, "files": {}}, {**receipt, "files": {**receipt["files"], "../lock": "0" * 64}}, []]
    for wrong in others:
        (folder / "receipt.json").write_bytes(pretty(seal(wrong) if isinstance(wrong, dict) else wrong))
        assert _code(lambda: world.store.receipt(name)) == "index_corrupt"
    assert _code(lambda: world.store.receipt("../generations")) == "index_generation_missing"


def test_a_database_of_another_generation_is_refused(world: World) -> None:
    """Every digest fits, but the database under this name was made for another commit."""
    _build(world)
    first = str(world.store.current())
    _build(world, _next(world, 1))
    name = str(world.store.current())
    folder, state = world.store.generations / name, _catalogue(world)
    shutil.copy(world.store.generations / first / "index.sqlite", folder / "index.sqlite")
    receipt = json.loads((folder / "receipt.json").read_bytes())
    receipt["files"]["index.sqlite"] = module._sha256(folder / "index.sqlite")
    (folder / "receipt.json").write_bytes(pretty(seal(receipt)))
    state["kept"][-1]["receipt"] = seal(receipt)["digest"]
    (world.store.root / CATALOGUE).write_bytes(pretty(seal(state)))
    assert _code(world.store.open) == "index_corrupt"


def test_the_two_pointers_of_the_older_format(world: World) -> None:
    """A crash of the older code could leave a name in HISTORY that was never published."""
    old, new = world.commit, _next(world, 1)
    for commit in (old, new):
        _build(world, commit)
    names, root = world.store.history(), world.store.root
    (root / CATALOGUE).unlink()
    assert _code(world.store.open) == "index_missing"
    (root / "HISTORY").write_text("\n".join(names) + "\n")
    (root / "CURRENT").write_text(names[0] + "\n")
    assert _whole(world) == old
    assert _code(lambda: world.store.open(new)) == "index_stale"
    _build(world, new)
    assert world.store.history() == names
    assert not {"CURRENT", "HISTORY"} & {f.name for f in root.iterdir()}
    (root / CATALOGUE).unlink()
    (root / "CURRENT").write_text("../../etc\n")
    assert _code(world.store.open) == "index_corrupt"


def test_a_store_that_the_older_code_wrote(world: World) -> None:
    """Format 3 has another version in the receipt and the index, no `made_by`, and two pointer files.

    Building its own commit again ended with a `KeyError` (found by session F in review).
    """
    _build(world)
    root, name = world.store.root, str(world.store.current())
    folder = world.store.generations / name
    db = sqlite3.connect(folder / "index.sqlite")
    db.execute("UPDATE meta SET value='gefi-model-index/3' WHERE key='version'")
    db.execute("DELETE FROM meta WHERE key='rules'")
    db.commit()
    db.close()
    kept = ("made_by", "digest")
    receipt = {k: v for k, v in json.loads((folder / "receipt.json").read_bytes()).items() if k not in kept}
    receipt["version"] = "gefi-model-index/3"
    receipt["files"]["index.sqlite"] = hashlib.sha256((folder / "index.sqlite").read_bytes()).hexdigest()
    (folder / "receipt.json").write_bytes(pretty(seal(receipt)))
    (root / CATALOGUE).unlink()
    for pointer in ("CURRENT", "HISTORY"):
        (root / pointer).write_text(name + "\n")

    assert _code(world.store.open) == "index_version"
    made = world.store.build(world.git, world.bridge, world.commit, use_members=False)
    assert made["work"]["reuse"] == "rules_changed"
    assert _whole(world) == world.commit
    assert not {"CURRENT", "HISTORY"} & {f.name for f in root.iterdir()}


def test_a_store_that_may_only_be_read(world: World) -> None:
    """Readers write nothing, so they work where the folder belongs to somebody else."""
    _build(world)
    files = {f: f.stat().st_mtime_ns for f in world.store.root.rglob("*")}
    db, _ = Store(world.store.root).open()
    assert isinstance(db, Snapshot)
    assert {f: f.stat().st_mtime_ns for f in world.store.root.rglob("*")} == files
    with pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM files")
    db.close()
    assert _code(lambda: Store(world.store.root, keep=0)) == "index_keep_invalid"


def test_a_damaged_generation_is_replaced_under_a_reader(world: World) -> None:
    """The same commit is built again while somebody still has the damaged files open."""
    old = world.build()
    name = str(world.store.current())
    (world.store.generations / name / "upstream.json").write_text("{}")
    _build(world)
    assert world.store.current() != name
    assert _whole(world) == world.commit
    assert (world.store.generations / name).is_dir()
    assert content(old.db) == _blobs(world, world.commit)
    old.close()
    _tidy(world)

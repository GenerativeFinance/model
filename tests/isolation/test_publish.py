"""Backup and restore put a folder in its place once, and touch nothing that somebody else made. All synthetic."""

from __future__ import annotations

import ctypes
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from gefi_model.errors import GefiModelError
from gefi_model.ops import backup as backup_module
from gefi_model.ops import publish
from gefi_model.ops.backup import read_backup, restore
from gefi_model.ops.contracts import Withdrawn
from gefi_model.ops.drill import Site
from gefi_model.ops.service import Operations


def refused(code: str, call: Callable[[], Any]) -> GefiModelError:
    with pytest.raises(GefiModelError) as caught:
        call()
    assert caught.value.code == code, caught.value
    return caught.value


@pytest.fixture
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


@pytest.fixture
def ops(site: Site) -> Operations:
    operations = site.operations(None)
    site.release(operations)
    site.knowledge.add("lesson-a", None)
    return operations


def again(site: Site, manifest: str, ops: Operations) -> Any:
    request = site.restore_request("b1", manifest, ops.noted_trust_head)
    return restore(request, open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)


def hidden(site: Site) -> set[str]:
    return {item.name for item in site.root.iterdir() if item.name.startswith(".")}


def lay_out(site: Site, name: str) -> dict[Path, bytes]:
    """Things of other people under the names that the version before used and deleted, and one that looks like ours."""
    kept = {}
    for folder in (f".{name}.partial", f".{name}.restoring", f".{name}.partial-abandoned"):
        (site.root / folder).mkdir()
        kept[site.root / folder / "evidence"] = folder.encode()
    kept[site.root / f".{name}.lock"] = b"notes of a person"
    for path, content in kept.items():
        path.write_bytes(content)
    (site.root / f".{name}.link").symlink_to(site.root / "nowhere")
    return kept


def test_what_lies_beside_the_target_survives_success_and_failure(
    site: Site, ops: Operations, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = lay_out(site, "b1") | lay_out(site, "state")
    before = hidden(site)

    def intact() -> None:
        assert {path: path.read_bytes() for path in kept} == kept
        assert hidden(site) == before
        assert os.readlink(site.root / ".b1.link") == str(site.root / "nowhere")

    with monkeypatch.context() as patch:
        patch.setattr(backup_module, "_describe", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            site.back_up("b1", ops)
    intact()
    manifest = site.back_up("b1", ops)
    intact()
    shutil.rmtree(site.folder)
    with monkeypatch.context() as patch:
        patch.setattr(backup_module, "_checks", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            again(site, manifest, ops)
    intact()
    assert not site.folder.exists()
    again(site, manifest, ops)
    intact()
    assert site.ledger(site.folder / "authority.sqlite3").status()["halted"]


def test_staging_cleanup_leaves_a_directory_it_did_not_create(tmp_path: Path) -> None:
    target = tmp_path / "backup"
    with publish.staged(target, "partial") as stage:
        stage.folder.rename(tmp_path / "retained")
        stage.folder.mkdir()
        sentinel = stage.folder / "other"
        sentinel.write_text("retained")
        refused("target_busy", stage.publish)
    assert sentinel.read_text() == "retained"
    assert not target.exists()


@pytest.mark.parametrize("kind", ["empty folder", "folder", "file", "link"])
def test_a_target_that_appears_at_the_last_moment_is_not_replaced(
    site: Site, ops: Operations, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The other program knows nothing of the lock. The version before replaced an empty folder without a word."""
    target = site.root / "b1"
    original = publish.rename_new

    def late(source: Path, to: Path) -> None:
        if kind == "file":
            to.write_text("theirs")
        elif kind == "link":
            to.symlink_to(site.root / "nowhere")
        else:
            to.mkdir()
            if kind == "folder":
                (to / "theirs").touch()
        original(source, to)

    monkeypatch.setattr(publish, "rename_new", late)
    refused("target_not_empty", lambda: site.back_up("b1", ops))
    assert os.path.lexists(target)
    assert not (target / "manifest.json").exists()
    assert hidden(site) == set()


def test_a_failure_before_the_rename_leaves_nothing_and_one_after_it_leaves_the_result(
    site: Site, ops: Operations, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise OSError(5, "synthetic")

    for module, name in ((backup_module, "_copy_database"), (backup_module, "sync"), (publish, "rename_new")):
        with monkeypatch.context() as patch:
            patch.setattr(module, name, broken)
            with pytest.raises(OSError, match="synthetic"):
                site.back_up("b1", ops)
        assert not (site.root / "b1").exists()
        assert hidden(site) == set()

    with monkeypatch.context() as patch:
        patch.setattr(publish, "sync", broken)
        error = refused("publication_uncertain", lambda: site.back_up("b1", ops))
    manifest = error.detail["manifest_digest"]  # Without it the backup could not be identified later.
    read_backup(site.root / "b1", manifest)
    refused("target_not_empty", lambda: site.back_up("b1", ops))  # A second try deletes nothing.
    read_backup(site.root / "b1", manifest)

    shutil.rmtree(site.folder)
    with monkeypatch.context() as patch:
        patch.setattr(publish, "sync", broken)
        refused("publication_uncertain", lambda: again(site, manifest, ops))
    assert site.ledger(site.folder / "authority.sqlite3").status()["halted"]


@pytest.mark.parametrize("code", ["EINVAL", "ENOSYS", "ENOTSUP"])
def test_a_file_system_that_cannot_refuse_to_replace_is_refused(
    site: Site, ops: Operations, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    class Library:
        @staticmethod
        def renameat2(*_: object) -> int:
            ctypes.set_errno(getattr(errno, code))
            return -1

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "CDLL", lambda *_, **__: Library)
    refused("publication_unsupported", lambda: site.back_up("b1", ops))
    monkeypatch.setattr(sys, "platform", "other")
    refused("publication_unsupported", lambda: site.back_up("b1", ops))
    assert not (site.root / "b1").exists()


def test_a_lock_holds_one_target_only(site: Site, ops: Operations) -> None:
    with publish.staged(site.root / "b1", "partial"):
        refused("target_busy", lambda: site.back_up("b1", ops))
        began = time.monotonic()
        site.back_up("b2", ops)
        assert time.monotonic() - began < 5
    site.back_up("b1", ops)
    (site.root / ".b3.lock").symlink_to(site.root / "elsewhere")
    refused("target_busy", lambda: site.back_up("b3", ops))
    assert not (site.root / "elsewhere").exists()


RACER = """
import json, os, sys, time
from pathlib import Path
from gefi_model.errors import GefiModelError
from gefi_model.ops import publish
root, wait = Path(sys.argv[1]), sys.argv[2] == "at the rename"
line = sys.stdin
if wait:  # Without the lock, so that only the rename decides.
    from contextlib import nullcontext
    publish._alone = lambda target: nullcontext()
for number in range(int(sys.argv[3])):
    target = root / f"t{number}"
    print("ready", flush=True)
    line.readline()
    try:
        with publish.staged(target, "partial") as place:
            (place.folder / "who").write_text(str(os.getpid()))
            if wait:
                print("staged", flush=True)
                line.readline()
            place.publish()
        print("won", flush=True)
    except GefiModelError as error:
        print(error.code, flush=True)
"""


@pytest.mark.parametrize("meeting", ["at the start", "at the rename"])
def test_two_processes_make_one_result_twenty_five_times(tmp_path: Path, meeting: str) -> None:
    rounds, began = 25, time.monotonic()
    command = [sys.executable, "-c", RACER, str(tmp_path), meeting, str(rounds)]
    racers = [subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(2)]

    def stop(*_: object) -> None:
        for racer in racers:
            racer.kill()

    guard = signal.signal(signal.SIGALRM, stop)
    signal.alarm(60)

    def both(expected: str | None) -> list[str]:
        said = [racer.stdout.readline().strip() for racer in racers]  # type: ignore[union-attr]
        assert expected is None or said == [expected] * 2, said
        return said

    def go() -> None:
        for racer in racers:
            racer.stdin.write("go\n")  # type: ignore[union-attr]
            racer.stdin.flush()  # type: ignore[union-attr]

    try:
        for number in range(rounds):
            both("ready")
            go()
            if meeting == "at the rename":
                both("staged")
                go()
            said = both(None)
            winner = said.index("won")
            assert said[1 - winner] in ("target_busy", "target_not_empty"), said
            assert (tmp_path / f"t{number}" / "who").read_text() == str(racers[winner].pid)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, guard)
        for racer in racers:
            racer.kill()
            racer.communicate()
    orphans = [item.name for item in tmp_path.iterdir() if item.name.startswith(".")]
    print(json.dumps({"rounds": rounds, "seconds": round(time.monotonic() - began, 2), "orphans": len(orphans)}))
    assert orphans == []


def test_a_kill_during_a_backup_frees_the_target_and_leaves_its_folder(site: Site, ops: Operations) -> None:
    script = (
        "import sys, time\nfrom pathlib import Path\nfrom gefi_model.ops.publish import staged\n"
        "with staged(Path(sys.argv[1]), 'partial') as place:\n"
        "    (place.folder / 'half').write_text('x')\n    print('staged', flush=True)\n    time.sleep(60)\n"
    )
    with subprocess.Popen([sys.executable, "-c", script, str(site.root / "b1")], stdout=subprocess.PIPE) as child:
        assert child.stdout is not None
        assert child.stdout.readline() == b"staged\n"
        refused("target_busy", lambda: site.back_up("b1", ops))
        child.kill()
        assert child.wait() == -signal.SIGKILL
    (left,) = site.root.glob(".b1.partial-*")
    manifest = site.back_up("b1", ops)
    assert (left / "half").read_text() == "x"
    assert hidden(site) == {left.name, ".b1.lock"}
    shutil.rmtree(site.folder)
    again(site, manifest, ops)


def test_an_existing_target_is_refused_before_any_work(tmp_path: Path) -> None:
    for name in ("folder", "link"):
        target = tmp_path / name
        target.mkdir() if name == "folder" else target.symlink_to(tmp_path / "nowhere")
        with pytest.raises(GefiModelError, match="does not exist yet"), publish.staged(target, "partial"):
            pytest.fail("work began")
        assert {item.name for item in tmp_path.iterdir()} <= {"folder", "link"}


def test_a_lock_on_a_file_that_was_removed_meanwhile_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, turns, path = publish._found, [], tmp_path / ".b1.lock"

    def found_late(lock: Path) -> int | None:
        turns.append(lock)
        if len(turns) > gone:
            return original(lock)
        lock.write_text("")
        handle = original(lock)
        lock.unlink()  # Its owner finished just now, and the next run makes a new file with the same name.
        return handle

    monkeypatch.setattr(publish, "_found", found_late)
    gone = 1
    with publish.staged(tmp_path / "b1", "partial"):
        assert (len(turns), path.exists()) == (2, True)
    assert list(tmp_path.iterdir()) == []
    gone = 1_000
    with pytest.raises(GefiModelError, match="same target"), publish.staged(tmp_path / "b1", "partial"):
        pytest.fail("work began without a lock")


@pytest.mark.parametrize("step", ["_found", "_made"])
def test_a_run_that_overtakes_another_one_leaves_no_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Issue 146. The second run begins after the first one saw no lock file, or just before it names its own."""
    target = tmp_path / "t"
    second = publish.staged(target, "partial")
    entered: list[publish.Staging] = []
    name = "_found" if step == "_found" else "_rename"
    original = getattr(publish, name)

    def overtaken(*args: Path) -> object:
        monkeypatch.setattr(publish, name, original)
        result = original(*args) if step == "_found" else None
        entered.append(second.__enter__())
        return result if step == "_found" else original(*args)

    monkeypatch.setattr(publish, name, overtaken)
    with pytest.raises(GefiModelError, match="same target"), publish.staged(target, "partial"):
        pytest.fail("two runs at once")
    entered[0].publish()
    second.__exit__(None, None, None)
    assert [item.name for item in tmp_path.iterdir()] == ["t"]


def test_a_lock_file_is_locked_from_the_moment_it_has_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target, original = tmp_path / "t", publish._rename
    asked: list[str] = []

    def named(source: Path, to: Path) -> None:
        original(source, to)
        if to.name == ".t.lock" and not asked:
            asked.append("yes")
            with pytest.raises(GefiModelError, match="same target"), publish.staged(target, "partial"):
                pytest.fail("the second run took the lock")

    monkeypatch.setattr(publish, "_rename", named)
    with publish.staged(target, "partial") as place:
        place.publish()
    assert asked == ["yes"]
    assert [item.name for item in tmp_path.iterdir()] == ["t"]


def test_a_failure_before_the_lock_has_its_name_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_: Path) -> None:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(publish, "_rename", denied)
    with pytest.raises(GefiModelError) as caught, publish.staged(tmp_path / "t", "partial"):
        pytest.fail("work began")
    assert caught.value.code == "target_denied"
    assert list(tmp_path.iterdir()) == []


REAL = """
import sys
from pathlib import Path
from gefi_model.errors import GefiModelError
from gefi_model.ops.drill import Site
site = Site(Path(sys.argv[1]))
ops = site.operations(sys.argv[2])
for number in range(int(sys.argv[3])):
    print("ready", flush=True)
    sys.stdin.readline()
    try:
        print(site.back_up(f"b{number}", ops), flush=True)
    except GefiModelError as error:
        print(error.code, flush=True)
"""


def test_two_real_backups_at_once_give_one_that_verifies(site: Site, ops: Operations) -> None:
    head = ops.withdraw(Withdrawn(system="research", node="lesson", identity="lesson-a"), actor="op", reason="rights")
    command = [sys.executable, "-c", REAL, str(site.root), head, "5"]
    racers = [subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    try:
        for number in range(5):
            assert [racer.stdout.readline().strip() for racer in racers] == ["ready"] * 2  # type: ignore[union-attr]
            for racer in racers:
                racer.stdin.write("go\n")  # type: ignore[union-attr]
                racer.stdin.flush()  # type: ignore[union-attr]
            said = sorted(racer.stdout.readline().strip() for racer in racers)  # type: ignore[union-attr]
            (manifest,) = (word for word in said if len(word) == 64)
            assert {*said} - {manifest} <= {"target_busy", "target_not_empty"}
            read_backup(site.root / f"b{number}", manifest)
    finally:
        for racer in racers:
            racer.kill()
            racer.communicate()
    assert hidden(site) == set()


def test_competing_restores_publish_once_and_keep_the_restored_state_halted(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)
    item = Withdrawn(system="research", node="lesson", identity="lesson-a")
    ops.withdraw(item, actor="op", reason="rights")
    gate = threading.Barrier(2)
    target_folder = site.root / "restored"
    request = replace(site.restore_request("b1", manifest, ops.noted_trust_head), target=target_folder)

    def restore_once() -> str:
        gate.wait(5)
        try:
            result = restore(request, open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)
        except GefiModelError as error:
            return error.code
        assert result.withdrawals_replayed == 1
        return "published"

    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = [workers.submit(restore_once) for _ in range(2)]
        results = [attempt.result(timeout=10) for attempt in attempts]
    assert results.count("published") == 1
    assert set(results) - {"published"} <= {"target_busy", "target_not_empty"}
    assert site.ledger(target_folder / "authority.sqlite3").status()["halted"]
    assert all(not target.serves(item) for target in site.targets(target_folder))
    assert hidden(site) == set()

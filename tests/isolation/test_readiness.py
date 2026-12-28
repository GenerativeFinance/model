"""Hostile and unlucky moments of backup and restore, and what a folder can promise beforehand. All synthetic."""

from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gefi_model.cli import main
from gefi_model.errors import GefiModelError
from gefi_model.ops import backup as backup_module
from gefi_model.ops import publish, readiness
from gefi_model.ops.backup import read_backup, restore
from gefi_model.ops.contracts import BackupManifest
from gefi_model.ops.drill import Site, grant_item, knowledge_item, outcome
from gefi_model.ops.service import Operations


@pytest.fixture
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


@pytest.fixture
def ops(site: Site) -> Operations:
    operations = site.operations(None)
    site.release(operations)
    site.knowledge.add("lesson-a", None)
    site.knowledge.add("lesson-b", None)
    return operations


def refused(code: str, call: Callable[[], Any]) -> GefiModelError:
    with pytest.raises(GefiModelError) as caught:
        call()
    assert caught.value.code == code, caught.value
    return caught.value


def again(site: Site, manifest: str, head: str | None, **changes: Any) -> Any:
    request = site.restore_request("b1", manifest, head)
    tools: dict[str, Any] = {"open_ledger": site.ledger, "open_targets": site.targets, "clock": site.clock}
    return restore(request, **(tools | changes))


def everything(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): f"-> {os.readlink(p)}" if p.is_symlink() else "folder" if p.is_dir() else "file"
        for p in root.rglob("*")
    }


# Links


def test_a_link_in_place_of_the_target_leads_nowhere(site: Site, ops: Operations, tmp_path: Path) -> None:
    """Somebody who may write beside the target could otherwise choose where unpublished text goes."""
    elsewhere = tmp_path / "of-somebody-else"
    elsewhere.mkdir()
    (site.root / "b1").symlink_to(elsewhere / "chosen")
    refused("target_not_empty", lambda: site.back_up("b1", ops))
    (site.root / "b1").unlink()
    manifest = site.back_up("b1", ops)

    shutil.rmtree(site.folder)
    site.folder.symlink_to(elsewhere / "chosen")
    refused("target_not_empty", lambda: again(site, manifest, ops.noted_trust_head))
    assert list(elsewhere.iterdir()) == []
    site.folder.unlink()
    again(site, manifest, ops.noted_trust_head)


def test_a_link_inside_a_backup_is_not_followed(site: Site, ops: Operations, tmp_path: Path) -> None:
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    stored = site.root / "b1" / "research.sqlite3"
    copy = shutil.copy(stored, tmp_path / "copy.sqlite3")
    stored.unlink()
    stored.symlink_to(copy)  # The bytes are right now, and may be others at the next look.
    refused("backup_corrupt", lambda: again(site, manifest, ops.noted_trust_head))
    stored.unlink()
    os.mkfifo(stored)  # Opening it for reading would wait for ever.
    refused("backup_corrupt", lambda: again(site, manifest, ops.noted_trust_head))
    assert not site.folder.exists()


# Rights


AS_NOBODY = """
import os, sys
from pathlib import Path
from gefi_model.errors import GefiModelError
from gefi_model.ops import publish, readiness
os.setgroups([]); os.setgid(65534); os.setuid(65534)
try:
    with publish.staged(Path(sys.argv[1]), "partial") as place:
        (place.folder / "half").write_text("x")
        if len(sys.argv) > 2:
            print("staged", flush=True); sys.stdin.readline()
        place.publish()
    print("won")
except GefiModelError as error:
    print(error.code)
"""


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can become somebody else")
def test_a_place_that_may_not_be_written_is_refused_by_name(tmp_path: Path) -> None:
    for item in (tmp_path, *tmp_path.parents):
        if item == tmp_path or item.name.startswith("pytest"):
            item.chmod(0o755)
    look = [sys.executable, "-c", f"import os; os.setuid(65534); os.stat({str(tmp_path / 'x')!r})"]
    if "FileNotFoundError" not in subprocess.run(look, capture_output=True, text=True, check=False).stderr:
        pytest.skip("another user cannot reach the temporary folder")
    closed, open_to_all = tmp_path / "closed", tmp_path / "open"
    closed.mkdir(mode=0o755)
    open_to_all.mkdir()
    open_to_all.chmod(0o777)

    def run(target: Path, *more: str) -> str:
        command = [sys.executable, "-c", AS_NOBODY, str(target), *more]
        return subprocess.run(command, capture_output=True, text=True, check=True, timeout=30).stdout.strip()

    assert run(closed / "b1") == "target_denied"
    assert list(closed.iterdir()) == []
    (open_to_all / ".b2.lock").write_text("of the administrator")
    (open_to_all / ".b2.lock").chmod(0o600)
    assert run(open_to_all / "b2") == "target_busy"
    assert run(open_to_all / "b1") == "won"
    # The right is taken away while the run works. What it cannot delete stays, and the target does not appear.
    command = [sys.executable, "-c", AS_NOBODY, str(open_to_all / "b3"), "wait"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        assert child.stdout is not None
        assert child.stdout.readline() == "staged\n"
        open_to_all.chmod(0o755)
        said, _ = child.communicate("go\n", timeout=30)
    assert said.strip() == "target_denied"
    assert not (open_to_all / "b3").exists()


@pytest.mark.parametrize("code", ["EACCES", "EPERM", "EROFS", "ENOSPC", "EDQUOT"])
def test_a_refusal_by_the_system_has_a_reason_and_leaves_nothing(
    site: Site, ops: Operations, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    def broken(*_: object, **__: object) -> None:
        number = getattr(errno, code)
        raise OSError(number, os.strerror(number), "/a/private/path")

    before = everything(site.root)
    for module, name in ((backup_module, "_write"), (publish, "rename_new")):
        with monkeypatch.context() as patch:
            patch.setattr(module, name, broken)
            error = refused("target_denied", lambda: site.back_up("b1", ops))
        assert error.detail == {"system": code}
        assert "private" not in str(error)
        assert everything(site.root) == before


# Interruption


STOP_AT = """
import signal, sys, os
from pathlib import Path
from gefi_model.ops import publish, readiness
from gefi_model.ops.drill import Site
site = Site(Path(sys.argv[1]))
real_rename, real_sync = publish.rename_new, publish.sync
def stop(*_): os.kill(os.getpid(), getattr(signal, sys.argv[3]))
def rename(*args):
    if sys.argv[2] == "before": stop()
    real_rename(*args)
def sync(*args):
    if sys.argv[2] == "after": stop()
    real_sync(*args)
publish.rename_new, publish.sync = rename, sync
site.back_up("b1", site.operations(sys.argv[4]))
"""


@pytest.mark.parametrize("how", ["SIGKILL", "SIGTERM", "SIGINT"])
@pytest.mark.parametrize("moment", ["before", "after"])
def test_an_end_around_the_rename_leaves_nothing_or_all_of_it(
    site: Site, ops: Operations, moment: str, how: str
) -> None:
    kept = site.root / ".b1.partial-of-somebody"
    kept.mkdir()
    command = [sys.executable, "-c", STOP_AT, str(site.root), moment, how, str(ops.noted_trust_head)]
    ended = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    assert ended.returncode != 0
    assert kept.is_dir()
    if moment == "before":
        assert not (site.root / "b1").exists()
        manifest = site.back_up("b1", ops)
    else:
        # The process could not say the digest. A person takes it from the folder and has to compare the content.
        manifest = BackupManifest.model_validate_json((site.root / "b1" / "manifest.json").read_bytes()).digest()
        refused("target_not_empty", lambda: site.back_up("b1", ops))
    read_backup(site.root / "b1", manifest)
    shutil.rmtree(site.folder)
    again(site, manifest, ops.noted_trust_head)


# Several people


RESTORER = """
import sys
from pathlib import Path
from gefi_model.errors import GefiModelError
from gefi_model.ops.backup import restore
from gefi_model.ops.drill import Site
site = Site(Path(sys.argv[1]))
request = site.restore_request("b1", sys.argv[2], sys.argv[3])
print("ready", flush=True); sys.stdin.readline()
try:
    restore(request, open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)
    print("won", flush=True)
except GefiModelError as error:
    print(error.code, flush=True)
"""


def test_three_restores_at_once_give_one_state(site: Site, ops: Operations) -> None:
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    command = [sys.executable, "-c", RESTORER, str(site.root), manifest, str(ops.noted_trust_head)]
    people = [subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(3)]
    try:
        for person in people:
            assert person.stdout is not None
            assert person.stdout.readline() == "ready\n"
        for person in people:
            assert person.stdin is not None
            person.stdin.write("go\n")
            person.stdin.flush()
        said = sorted(person.communicate(timeout=60)[0].strip() for person in people)
    finally:
        for person in people:
            person.kill()
    assert said.count("won") == 1
    assert {*said} <= {"won", "target_busy", "target_not_empty"}
    status = site.ledger(site.folder / "authority.sqlite3").status()
    assert (status["halted"], status["halt_seq"]) == (True, 2)
    assert [name for name in everything(site.root) if ".restoring-" in name] == []


# The register moves on


def test_what_is_withdrawn_during_a_restore_is_applied_when_the_copy_is_opened(site: Site, ops: Operations) -> None:
    """The restore works with the register as it was at the start. Nobody can open the copy without catching up."""
    signed, grant = site.authority.grant("grant-1", ops.ledger.status()["epoch"], site.now)
    ops.ledger.register_grant(signed)
    manifest = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    heads: list[str] = []

    def late(folder: Path) -> Any:
        for item in (knowledge_item("lesson-a"), grant_item(grant)):
            heads.append(site.register.note(item, actor="op", reason="rights"))
        return site.targets(folder)

    receipt = again(site, manifest, ops.noted_trust_head, open_targets=late)
    assert receipt.withdrawals_replayed == 0
    assert "lesson-a" in site.knowledge.served()
    copy = site.operations(heads[-1])  # Whoever opens the state applies the register first.
    assert site.knowledge.served() == ["lesson-b"]
    assert copy.ledger.grant_states()[grant]
    assert outcome(lambda: site.release(copy)) == "allowed"


def test_a_backup_of_withdrawn_knowledge_does_not_bring_it_back(site: Site, ops: Operations) -> None:
    """Two generations: the older one still serves the lesson, the newer one was made after its withdrawal."""
    old = site.back_up("b1", ops)
    head = ops.withdraw(knowledge_item("lesson-a"), actor="op", reason="rights")
    (site.root / "b1").rename(site.root / "older")
    new = site.back_up("b1", ops)
    shutil.rmtree(site.folder)
    assert again(site, new, head).trust_entries_after_backup == 0
    assert site.knowledge.served() == ["lesson-b"]
    shutil.rmtree(site.folder)
    (site.root / "b1").rename(site.root / "newer")
    (site.root / "older").rename(site.root / "b1")
    assert again(site, old, head).trust_entries_after_backup > 0
    assert site.knowledge.served() == ["lesson-b"]


# What a folder can promise


def states(folder: Path) -> dict[str, tuple[str, str | None]]:
    return {found.name: (found.state, found.code) for found in readiness.probe(folder)}


PRIMITIVES = ("create", "rename_to_a_new_name", "keep_an_existing_file", "keep_an_existing_folder", "keep_a_link",
              "lock_between_processes", "confirm_on_disk")  # fmt: skip


def test_a_local_folder_is_ready_and_stays_as_it_was(tmp_path: Path) -> None:
    (tmp_path / "of-somebody").write_text("x")
    before = everything(tmp_path)
    assert states(tmp_path) == dict.fromkeys(PRIMITIVES, ("available", None))
    assert everything(tmp_path) == before


def test_what_the_system_cannot_do_is_unavailable_and_never_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Library:
        @staticmethod
        def renameat2(*_: object) -> int:
            ctypes.set_errno(errno.EINVAL)
            return -1

    with monkeypatch.context() as patch:
        patch.setattr(ctypes, "CDLL", lambda *_, **__: Library)
        found = states(tmp_path)
    renames = PRIMITIVES[1:5]
    assert {name: found[name] for name in renames} == dict.fromkeys(renames, ("unavailable", "publication_unsupported"))
    assert found["lock_between_processes"] == ("available", None)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        assert states(tmp_path)["rename_to_a_new_name"] == ("unavailable", "publication_unsupported")
    assert everything(tmp_path) == {}


def test_a_folder_that_breaks_a_promise_has_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(
            readiness, "rename_new", lambda a, b: b.unlink(missing_ok=True) if not b.is_dir() else os.rename(a, b)
        )
        found = states(tmp_path)
    assert found["rename_to_a_new_name"] == ("failed", "result_missing")
    assert found["keep_an_existing_file"] == ("failed", "target_replaced")
    assert found["keep_an_existing_folder"] == ("failed", "target_replaced")
    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "flock", lambda *_: None)
        assert states(tmp_path)["lock_between_processes"] == ("failed", "lock_not_exclusive")
    with monkeypatch.context() as patch:
        patch.setattr(readiness, "sync", lambda *_: (_ for _ in ()).throw(OSError(errno.EINVAL, "x")))
        assert states(tmp_path)["confirm_on_disk"] == ("unavailable", "EINVAL")
    assert everything(tmp_path) == {}


def test_the_command_says_which_platform_was_tried(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ops", "probe", str(tmp_path)]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["ready"] is True
    assert said["platform"] == "linux"
    assert said["not_tried_here"] == ["darwin"]
    assert [item["name"] for item in said["primitives"]] == list(PRIMITIVES)
    assert main(["ops", "probe", str(tmp_path / "missing")]) == 1
    assert json.loads(capsys.readouterr().out)["ready"] is False

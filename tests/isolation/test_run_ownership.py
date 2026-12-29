"""Two runs on one host at the same moment. One ends, crashes or is recovered, and the other notices nothing.

Real guests on the shared-kernel prototype, with invented programs. integration: mock
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from isolation import image
from isolation.bench import FIXED, Bench
from isolation.guests import BASE, traces
from isolation.test_interruption import SLOW, killed

from gefi_model.policy.common import Denied
from gefi_model.runner import namespaces, residue
from gefi_model.runner.boundary import GUARANTEES, GuestSpec
from gefi_model.runner.journal import Journal, RunKey
from gefi_model.runner.namespaces import CGROUPS, CONTROLLERS, ControlGroups, NamespaceBackend, proof_owner
from gefi_model.runner.owner import Owner, _began
from gefi_model.runner.supervisor import RunRecord, Supervisor

PAIRS = int(os.environ.get("GEFI_OVERLAP_PAIRS", "3"))
DEADLINE = 20.0
WAITS = "import os, time\nwhile not os.path.exists('/work/go'):\n    time.sleep(0.01)\n"
FOREVER = "import time\ndef rounded(value):\n    time.sleep(60)\n"


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + DEADLINE
    while not condition():
        assert time.monotonic() < deadline, "nothing happened in time"
        time.sleep(0.005)


def members(run_id: str) -> dict[int, int | None]:
    """The processes of a run with the moment each began, so that a replaced process is not mistaken for the first."""
    try:
        listed = (CGROUPS / "pids" / f"gefi-run-{run_id}" / "cgroup.procs").read_text().split()
    except OSError:
        return {}
    return {int(pid): _began(int(pid)) for pid in listed}


class Side:
    """One supervisor with its own folders, and its run in a thread."""

    def __init__(self, folder: Path, backend: NamespaceBackend, root: Path) -> None:
        folder.mkdir(mode=0o711)
        self.bench = Bench(folder, backend, root)
        self.bench.edits = {"budget.wall_seconds": 20}
        self.bench.supervisor._proven = frozenset(GUARANTEES)  # shown for this host by the fixture `backend`
        self.count = 0
        self.records: list[RunRecord] = []

    def begin(self, program: str) -> str:
        """Returns the id of the run once its test is running: guest.py, the harness, the test and its child."""
        self.count += 1
        self.name = f"request-{self.count}"
        manifest = self.bench.manifest()
        ticket = self.bench.ticket({"app/calc.py": program}, manifest)
        known = set(self.bench.run_ids())
        call = lambda: self.records.append(self.bench.supervisor.run(self.bench.key(self.name), ticket, manifest))  # noqa: E731
        self.thread = threading.Thread(target=call, daemon=True)
        self.thread.start()
        until(lambda: bool(set(self.bench.run_ids()) - known))
        (run_id,) = set(self.bench.run_ids()) - known
        until(lambda: len(members(run_id)) >= 3)
        return run_id

    def release(self, run_id: str) -> None:
        (self.bench.scratch / f"gefi-run-{run_id}/work/go").touch()

    def ended(self) -> tuple[str, str | None, list[str]]:
        self.thread.join(DEADLINE)
        assert not self.thread.is_alive(), "the run did not end in time"
        receipt = self.records[-1].receipt
        return receipt["state"], receipt["reason"], [item["outcome"] for item in receipt["tests"]]


@pytest.fixture
def sides(folder: Path, backend: NamespaceBackend, root: Path) -> Iterator[tuple[Side, Side]]:
    pair = Side(folder / "a", backend, root), Side(folder / "b", backend, root)
    yield pair
    for side in pair:
        side.bench.supervisor.close()
        assert (side.bench.traces(), side.bench.left_behind()) == ([], [])


@contextmanager
def neighbour(folder: Path, backend: NamespaceBackend) -> Iterator[tuple[int, str]]:
    """Another process with a healthy guest and an open journal. It must be there, unchanged, at the end."""
    place = folder / "neighbour"
    place.mkdir(mode=0o711)
    reading, writing = os.pipe()
    child = os.fork()
    if child == 0:
        try:
            run_id, _ = Journal(place / "state").begin(RunKey("r", "0" * 64, "task-1", 1))
            os.write(writing, run_id.encode())
            spec = _spec(place, backend, run_id)
            backend.run(spec, lambda: None)
        finally:
            os._exit(1)
    os.close(writing)
    run_id = os.read(reading, 100).decode()
    os.close(reading)
    try:
        until(lambda: len(members(run_id)) >= 2)
        time.sleep(0.05)
        before = members(run_id)
        yield child, run_id
        assert members(run_id) == before != {}, "a healthy neighbour was touched"
        assert os.waitpid(child, os.WNOHANG) == (0, 0)
    finally:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
        ControlGroups(run_id).remove()


def _spec(place: Path, backend: NamespaceBackend, run_id: str) -> GuestSpec:
    for name in ("work", "in"):
        (place / name).mkdir()
    (place / "work/main.py").write_text("import time\ntime.sleep(60)\n")
    argv = (image.python(), "-I", "-B", "/work/main.py")
    return GuestSpec(run_id, backend._image, place / "work", place / "in", argv, {}, replace(BASE, wall_seconds=60))


# Pairs


def test_a_cancelled_run_leaves_the_healthy_one_beside_it_alone(sides: tuple[Side, Side]) -> None:
    """As many pairs as GEFI_OVERLAP_PAIRS says. Each side first runs alone, and has to end the same way in a pair."""
    a, b = sides

    def cancel(run_id: str) -> tuple[str, str | None, list[str]]:
        a.bench.supervisor.cancel(a.name)
        ended = a.ended()
        assert (traces(run_id), a.bench.left_behind()) == ([], [])
        return ended

    began = time.monotonic()
    alone_a = cancel(a.begin(FOREVER))
    run_b = b.begin(WAITS + FIXED)
    b.release(run_b)
    alone_b = b.ended()
    alone = time.monotonic() - began
    assert (alone_a[0], alone_b) == ("run_cancelled", ("exited", None, ["passed"]))
    took = []
    for number in range(PAIRS):
        began = time.monotonic()
        run_b = b.begin(WAITS + FIXED)
        run_a = a.begin(FOREVER)
        healthy = members(run_b)
        assert not set(healthy) & set(members(run_a))
        assert cancel(run_a) == alone_a
        assert members(run_b) == healthy
        assert a.bench.restart().recovered == []  # A starts again while B still runs.
        a.bench.supervisor._proven = frozenset(GUARANTEES)
        assert members(run_b) == healthy, number
        assert traces(run_b)  # What a test over the whole host would have called a leak.
        b.release(run_b)
        assert b.ended() == alone_b
        assert b.bench.traces() == []
        took.append(time.monotonic() - began)
    took.sort()
    print(json.dumps({"pairs": PAIRS, "alone_s": round(alone, 2), "median_pair_s": round(took[PAIRS // 2], 2),
                      "slowest_pair_s": round(took[-1], 2)}))  # fmt: skip


def test_something_left_by_the_run_itself_is_always_seen(sides: tuple[Side, Side]) -> None:
    a, b = sides
    run_b = b.begin(WAITS + FIXED)
    run_a = a.begin(FIXED + "import time\ntime.sleep(0.3)\n")
    assert a.ended()[0] == "exited"
    assert a.bench.traces() == []
    left = CGROUPS / "pids" / f"gefi-run-{run_a}"
    left.mkdir()
    try:
        assert a.bench.traces() == [f"pids/gefi-run-{run_a}"]
        assert f"pids/gefi-run-{run_b}" in b.bench.traces()
    finally:
        left.rmdir()
    b.release(run_b)
    assert b.ended()[0] == "exited"


# Crashes and restarts


def test_recovery_after_a_crash_ends_only_the_runs_of_its_journal(
    folder: Path, backend: NamespaceBackend, root: Path
) -> None:
    with neighbour(folder, backend):
        (folder / "a").mkdir(mode=0o711)
        bench = Bench(folder / "a", backend, root)
        bench.edits = {"budget.wall_seconds": 20}
        manifest = bench.manifest()
        run_id = killed(bench, bench.ticket({"app/calc.py": SLOW}, manifest), manifest, None)
        assert (traces(run_id), bench.left_behind()) == ([], [])
        bench.supervisor.close()


def _orphan(bench: Bench, monkeypatch: pytest.MonkeyPatch, owner: Owner | None) -> str:
    """An open run with the files and the empty group that a crash leaves, and this owner in the journal."""
    with monkeypatch.context() as patch:
        patch.setattr(Owner, "here", classmethod(lambda _: owner))
        run_id, _ = bench.supervisor.journal.begin(bench.key())
    bench.supervisor.close()
    (bench.scratch / f"gefi-run-{run_id}").mkdir()
    for kind in CONTROLLERS:
        (CGROUPS / kind / f"gefi-run-{run_id}").mkdir()
    return run_id


def _here() -> Owner:
    here = Owner.here()
    assert here is not None
    return here


@pytest.mark.parametrize("case", ["used again", "ended", "another boot"])
def test_an_orphan_whose_owner_is_gone_is_recovered(
    folder: Path, backend: NamespaceBackend, root: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    with neighbour(folder, backend) as (pid, _):
        here, began = _here(), _began(pid)
        assert began is not None
        owner = {
            "used again": replace(here, pid=pid, began=began - 1),  # the number of the neighbour, of an older process
            "ended": replace(here, pid=2**22 + 1),
            "another boot": replace(here, pid=pid, began=began, boot="0" * 32),
        }[case]
        (folder / "a").mkdir(mode=0o711)
        bench = Bench(folder / "a", backend, root)
        run_id = _orphan(bench, monkeypatch, owner)
        assert bench.restart().recovered == [run_id]
        assert (traces(run_id), bench.left_behind()) == ([], [])
        bench.supervisor.close()


@pytest.mark.parametrize("case", ["alive", "another namespace", "nobody noted it"])
def test_an_orphan_whose_owner_may_live_is_not_touched(
    folder: Path, backend: NamespaceBackend, root: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    with neighbour(folder, backend) as (pid, _):
        here, began = _here(), _began(pid)
        assert began is not None
        owner = {
            "alive": replace(here, pid=pid, began=began),
            "another namespace": replace(here, namespace="1"),
            "nobody noted it": None,
        }[case]
        (folder / "a").mkdir(mode=0o711)
        bench = Bench(folder / "a", backend, root)
        run_id = _orphan(bench, monkeypatch, owner)
        try:
            for _ in range(2):  # It keeps no lock either.
                with pytest.raises(Denied, match="supervisor_busy"):
                    bench.supervise()
            assert bench.left_behind() == [f"gefi-run-{run_id}"]
            assert len(traces(run_id)) == len(CONTROLLERS)
            wanted = "in_use" if case == "alive" else "unclear"
            found = residue.report(folder / "a/state", bench.scratch)
            assert {item.verdict for item in found if item.name.endswith(run_id)} == {wanted}
            assert len([item for item in found if item.name.endswith(run_id)]) == 3
            Journal(folder / "a/state", adopt=True).close()  # An operator has looked. That never covers a living one.
            if case == "alive":
                with pytest.raises(Denied, match="supervisor_busy"):
                    bench.supervise()
            else:
                assert bench.restart().recovered == [run_id]
                bench.supervisor.journal.verify()
                bench.supervisor.close()
        finally:
            ControlGroups(run_id).remove()


def test_a_copy_of_a_journal_does_not_end_the_runs_of_the_original(
    folder: Path, backend: NamespaceBackend, root: Path
) -> None:
    """Somebody restores the state into a second folder while the first supervisor still works."""
    with neighbour(folder, backend) as (_, run_id):
        (folder / "a").mkdir(mode=0o711)
        bench = Bench(folder / "a", backend, root)
        bench.supervisor.close()
        shutil.rmtree(folder / "a/state")
        shutil.copytree(folder / "neighbour/state", folder / "a/state")
        assert bench.run_ids() == [run_id]
        with pytest.raises(Denied, match="supervisor_busy"):
            bench.supervise()


@pytest.mark.parametrize("which", ["a copy", "the journal itself, closed too early"])
def test_a_second_supervisor_in_one_process_does_not_end_the_runs_of_the_first(
    folder: Path, backend: NamespaceBackend, root: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    """The owner of the run is this process. That is no reason to end it."""
    first = Bench(folder, backend, root)
    first.supervisor._proven = frozenset(GUARANTEES)
    original: Callable[..., Any] = backend.run

    def second() -> Supervisor:
        if which == "a copy":
            monkeypatch.setattr(first, "folder", folder / "b")
        return first.supervise()

    def beside(spec: Any, stop: Any) -> Any:
        if which == "a copy":
            shutil.copytree(folder / "state", folder / "b/state")
        else:
            first.supervisor.close()
        with pytest.raises(Denied, match="supervisor_busy"):
            second()
        return original(spec, stop)

    monkeypatch.setattr(backend, "run", beside)
    receipt = first.run({"app/calc.py": FIXED}).receipt
    assert receipt["state"] == "exited"
    made = second()  # It has ended. The copy does not know that, and may close it now.
    assert made.recovered == ([receipt["run_id"]] if which == "a copy" else [])
    made.close()
    first.supervisor.close()


def test_a_name_that_is_taken_is_refused_and_its_guest_lives(folder: Path, backend: NamespaceBackend) -> None:
    with neighbour(folder, backend) as (_, run_id):
        with pytest.raises(Denied, match="isolation_unavailable"):
            ControlGroups(run_id).create(BASE, frozenset())
        taken = f"t{os.urandom(8).hex()}"
        half = CGROUPS / "memory" / f"gefi-run-{taken}"
        half.mkdir()  # The first group can be made, the second one exists.
        try:
            with pytest.raises(Denied, match="isolation_unavailable"):
                ControlGroups(taken).create(BASE, frozenset())
            assert traces(taken) == [f"memory/{half.name}"]
        finally:
            ControlGroups(taken).remove()


# Owners and the report


def test_an_owner_is_known_by_more_than_a_number() -> None:
    here = _here()
    assert here.state() == "own"
    assert Owner.parse(str(here)) == here
    child = os.fork()
    if child == 0:
        os._exit(0)
    until(lambda: _began(child) is None)  # It ended. Nobody has waited for it, so its number is still taken.
    assert replace(here, pid=child).state() == "gone"
    os.waitpid(child, 0)
    for text in (None, 5, "", "1x2", "1x2xabc", f"{here}x", f"x{here}", str(here).upper(), f"{here}\n", f"-{here}"):
        assert Owner.parse(text) is None, text
    for name in ("", str(here), f"{here.pid}x{here.began}x0123456789abcdef", f"{here.pid}x{here.began}xaxbxc"):
        assert proof_owner(name) is None, name
    assert proof_owner(f"{here}xa_xb") == here


def test_an_unreadable_process_is_not_an_abandoned_run(monkeypatch: pytest.MonkeyPatch) -> None:
    here = _here()
    foreign = replace(here, pid=here.pid + 1)
    original = Path.read_text

    def read(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == Path(f"/proc/{foreign.pid}/stat"):
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert foreign.state() == "unknown"


def test_cleanup_rechecks_ownership_after_opening_a_process_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    membership = tmp_path / "cgroup.procs"
    membership.write_text("91\n")
    handle = os.open(membership, os.O_RDONLY)
    sent = []

    def open_process(pid: int) -> int:
        assert pid == 91
        membership.write_text("92\n")  # The old process left the run before we could check it again.
        return handle

    monkeypatch.setattr(os, "pidfd_open", open_process, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *args: sent.append(args), raising=False)
    namespaces._stop_member(tmp_path, "91")
    assert not sent
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(handle)


def test_the_report_lists_everybody_and_changes_nothing(
    folder: Path, backend: NamespaceBackend, capsys: pytest.CaptureFixture[str]
) -> None:
    with neighbour(folder, backend) as (_, run_id):
        name = f"gefi-run-{run_id}"
        count = len(members(run_id))
        assert residue.Residue("group", name, "unclear", count) in residue.report()
        residue.main(["--state", str(folder / "neighbour/state")])
        said = json.loads(capsys.readouterr().out)
        assert {"kind": "group", "name": name, "verdict": "in_use", "processes": count} in said
        assert {"kind": "run", "name": run_id, "verdict": "in_use", "processes": 0} in said
        dead = CGROUPS / "pids" / f"gefi-run-proof{replace(_here(), pid=2**22 + 1)}xaa"
        dead.mkdir()
        try:
            assert residue.Residue("group", dead.name, "abandoned") in residue.report()
            assert residue.main([]) == 1
            capsys.readouterr()
            assert dead.exists()
        finally:
            dead.rmdir()


def test_the_exit_code_says_whether_a_person_is_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    for verdict, code in (("in_use", 0), ("abandoned", 1), ("unclear", 1)):
        monkeypatch.setattr(residue, "report", lambda *_, v=verdict: [residue.Residue("group", "gefi-run-a", v)])
        assert residue.main([]) == code
    monkeypatch.setattr(residue, "report", lambda *_: [])
    assert residue.main([]) == 0

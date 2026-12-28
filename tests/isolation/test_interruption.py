"""The supervisor process is killed with SIGKILL at chosen points of a real run, and another one takes over.

A child process does the run, so nothing in it gets a chance to clean up. Each point is reached for certain: the child
says that it has arrived and then waits to be killed.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from isolation.bench import Bench
from isolation.guests import traces

from gefi_model.policy.common import Denied
from gefi_model.runner import namespaces
from gefi_model.runner import supervisor as module
from gefi_model.runner.boundary import GUARANTEES
from gefi_model.runner.journal import Journal
from gefi_model.runner.namespaces import ControlGroups, NamespaceBackend
from gefi_model.runner.supervisor import RunRecord, Supervisor

SLOW = "import os, time\ndef rounded(value):\n    if os.fork() == 0: os.setsid()\n    time.sleep(60)\n"


@pytest.fixture
def bench(folder: Path, root: Path, backend: NamespaceBackend) -> Iterator[Bench]:
    made = Bench(folder, backend, root)
    made.edits = {"budget.wall_seconds": 20}
    yield made
    made.supervisor.close()


def after(owner: Any, name: str, *, before: bool = False) -> Callable[[Callable[[], None]], None]:
    """Stop at the end, or at the beginning, of one function."""

    def install(arrive: Callable[[], None]) -> None:
        original = getattr(owner, name)

        def replaced(*args: Any, **kwargs: Any) -> Any:
            if before:
                arrive()
            result = original(*args, **kwargs)
            arrive()
            return result

        setattr(owner, name, replaced)

    return install


# name -> (where it stops, whether the ticket is spent by then)
POINTS: dict[str, tuple[Callable[[Callable[[], None]], None], bool]] = {
    "run opened": (after(Journal, "begin"), False),
    "ticket redeemed": (after(Supervisor, "_check", before=True), True),
    "files half written": (after(module, "materialize"), True),
    "groups made": (after(ControlGroups, "create"), True),
    "guest ended": (after(NamespaceBackend, "_run"), True),
    "result known": (after(Supervisor, "_record"), True),
    "folder removed": (after(Supervisor, "_discard"), True),
}


def killed(bench: Bench, ticket: str, manifest: bytes, install: Callable[[Callable[[], None]], None] | None) -> str:
    """Run in a child, kill it at the point, or while the guest runs. Returns the id of the run."""
    bench.supervisor.close()  # the child takes the lock
    reading, writing = os.pipe()
    child = os.fork()
    if child == 0:
        try:

            def arrive() -> None:
                os.write(writing, b"x")
                time.sleep(60)

            supervisor = bench.supervise()
            supervisor._proven = frozenset(GUARANTEES)  # shown for this host by the fixture `backend`
            if install is not None:
                install(arrive)
            supervisor.run(bench.key(), ticket, manifest)
        finally:
            os._exit(1)
    os.close(writing)
    if install is not None:
        assert os.read(reading, 1) == b"x", "the child ended before it reached the point"
    else:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:  # the parent half, the harness, the test and its child
            members = [
                namespaces.CGROUPS / "pids" / f"gefi-run-{run_id}" / "cgroup.procs" for run_id in bench.run_ids()
            ]
            if any(len(path.read_text().split()) >= 4 for path in members if path.exists()):
                break
            time.sleep(0.01)
    os.kill(child, signal.SIGKILL)
    assert os.WTERMSIG(os.waitpid(child, 0)[1]) == signal.SIGKILL
    os.close(reading)
    bench.supervisor = bench.supervise()
    (run_id,) = bench.supervisor.recovered
    return run_id


def check(bench: Bench, run_id: str, ticket: str, manifest: bytes, *, spent: bool) -> None:
    assert (traces(run_id), bench.traces(), bench.left_behind()) == ([], [], [])
    (receipt,) = bench.supervisor.journal.receipts()
    assert (receipt["run_id"], receipt["state"], receipt["reason"], receipt["tests"]) == (
        run_id, "refused", "run_interrupted", [],
    )  # fmt: skip
    starts: list[str] = []
    original = bench.backend.run
    bench.backend.run = lambda spec, stop: starts.append(spec.run_id) or original(spec, stop)  # type: ignore[method-assign, func-returns-value]
    try:
        bench.supervisor._proven = frozenset(GUARANTEES)
        assert bench.supervisor.run(bench.key(), ticket, manifest).receipt == receipt, "asking again changes nothing"
        assert starts == []
        with bench.world.ledger.connect() as conn:
            assert conn.execute("SELECT redeemed FROM tickets").fetchall() == [(int(spent),)]
        if spent:
            again = bench.supervisor.run(bench.key("request-2"), ticket, manifest)
            assert again.receipt["reason"] == "ticket_consumed"
            assert starts == []
    finally:
        del bench.backend.run
    bench.supervisor.journal.verify()
    assert bench.restart().recovered == []


@pytest.mark.parametrize("point", POINTS)
def test_a_killed_supervisor_leaves_nothing_and_runs_nothing_twice(bench: Bench, point: str) -> None:
    install, spent = POINTS[point]
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": "x = 1\n"}, manifest)
    before = bench.repository_state()
    run_id = killed(bench, ticket, manifest, install)
    check(bench, run_id, ticket, manifest, spent=spent)
    assert bench.repository_state() == before


def test_a_running_guest_with_a_daemon_ends_with_its_supervisor(bench: Bench) -> None:
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": SLOW}, manifest)
    run_id = killed(bench, ticket, manifest, None)
    check(bench, run_id, ticket, manifest, spent=True)


def test_a_run_that_was_closed_before_the_kill_keeps_its_result(bench: Bench) -> None:
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": "x = 1\n"}, manifest)
    with pytest.raises(ValueError, match="not enough values"):  # nothing was open, so nothing had to be recovered
        killed(bench, ticket, manifest, after(Journal, "finish"))
    (receipt,) = bench.supervisor.journal.receipts()
    assert receipt["state"] == "exited"
    assert (bench.traces(), bench.left_behind()) == ([], [])


def test_recovery_that_fails_starts_nothing_and_can_be_tried_again(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _ = bench.supervisor.journal.begin(bench.key())
    bench.supervisor.close()

    def fail(_: str) -> None:
        raise Denied("containment_unproven")

    with monkeypatch.context() as patch:
        patch.setattr(bench.backend, "reap", fail)
        for _ in range(2):  # the second attempt would find the lock taken if the first had kept it
            with pytest.raises(Denied, match="containment_unproven"):
                bench.supervise()
    bench.supervisor = bench.supervise()
    assert bench.supervisor.recovered == [run_id]


@pytest.mark.parametrize("full", ["state", "scratch"])
def test_a_full_disk_gives_no_result_and_leaves_nothing(bench: Bench, full: str) -> None:
    """The journal, or the copy of the files, finds no space. The ticket stays spent and nothing keeps running."""
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": "x = 1\n" * 1000}, manifest)
    bench.supervisor.close()
    place = bench.folder / full
    mode = "700" if full == "state" else "711"  # Guests enter the scratch folder and never the state.
    subprocess.run(["mount", "-t", "tmpfs", "-o", f"size=128k,mode={mode}", "none", str(place)], check=True)
    try:
        bench.supervisor = bench.supervise()
        bench.supervisor._proven = frozenset(GUARANTEES)

        def fill(*_: Any) -> None:
            with contextlib.suppress(OSError), (place / "ballast").open("wb", buffering=0) as handle:
                while True:
                    handle.write(bytes(4096))

        if full == "scratch":
            fill()
            with pytest.raises(OSError, match="No space left"):
                bench.supervisor.run(bench.key(), ticket, manifest)
        else:
            original = bench.supervisor._record

            def record(*args: Any) -> RunRecord:
                made = original(*args)
                fill()
                return made

            bench.supervisor._record = record  # type: ignore[method-assign, assignment]
            with pytest.raises(sqlite3.OperationalError):
                bench.supervisor.run(bench.key(), ticket, manifest)
        assert bench.traces() == []
        (place / "ballast").unlink()
        assert bench.left_behind() == []
        assert len(bench.restart().recovered) == int(full == "state")
        (receipt,) = bench.supervisor.journal.receipts()
        assert (receipt["state"], receipt["reason"]) == ("refused", "run_interrupted")
        bench.supervisor._proven = frozenset(GUARANTEES)
        assert bench.supervisor.run(bench.key("request-2"), ticket, manifest).receipt["reason"] == "ticket_consumed"
        bench.supervisor.close()
    finally:
        subprocess.run(["umount", str(place)], check=True)


def test_a_proof_that_was_killed_is_swept_by_the_next(bench: Bench, backend: NamespaceBackend) -> None:
    child = os.fork()
    if child == 0:
        try:
            NamespaceBackend(backend._image, backend._python).prove()
        finally:
            os._exit(1)
    mark = f"proof{child}x"
    deadline = time.monotonic() + 10
    while not traces(mark) and time.monotonic() < deadline:
        time.sleep(0.005)
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)
    folder = [path for path in Path("/tmp").iterdir() if path.name.startswith(f"gefi-proof-{child}x")]
    assert (bool(traces(mark)), len(folder)) == (True, 1), "the kill left something to sweep"
    backend.prove()
    assert (traces(mark), folder[0].exists()) == ([], False)

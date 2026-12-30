"""Measures how long an authority ledger takes to start, and how much memory it needs (#183).

    PYTHONPATH=tests python -m isolation.audit_load make FOLDER 1000 10000 100000
    PYTHONPATH=tests python -m isolation.audit_load measure FOLDER

`make` writes ledgers with the real broker and synthetic keys. Every grant is registered, proposes a change, gets an
approval, runs and redeems a ticket, reads, and is refused some calls that it pays for. Some are revoked, and now and
then the ledger is halted and released. `measure` opens each one in a new process. It asserts nothing about time.
"""

from __future__ import annotations

import json
import os
import resource
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from isolation.world import COMMANDS, KEYS, NOW, World, stamp

from gefi_model.policy.broker import Broker
from gefi_model.policy.common import Denied
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.signing import Keyring


class _OneConnection(Ledger):
    """The same ledger without a new connection for each decision. Only to write a large one in a short time."""

    shared: sqlite3.Connection | None = None

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if self.shared is None:
            self.shared = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            self.shared.execute("PRAGMA foreign_keys = ON")
            self.shared.execute("PRAGMA synchronous = OFF")
        yield self.shared
        if self.shared.in_transaction:  # What closing the connection does otherwise.
            self.shared.execute("ROLLBACK")


def make(folder: Path, rows: int) -> Path:
    folder.mkdir(parents=True, mode=0o700)
    world = World(folder)
    fast = world.ledger = _OneConnection(world.path, Keyring(KEYS), clock=lambda: world.now)
    world.broker = Broker(fast, world.source, command_digest=COMMANDS.get)
    world.start()
    seq, number = 0, 0
    while seq < rows:
        number += 1
        world.now += 1
        body = world.grant_body() | {"grant_id": f"grant-{number}", "task_id": f"task-{number}"}
        body |= {"not_before": stamp(world.now), "expires_at": stamp(world.now + 3600)}
        grant = world.register(body)
        world.invoke(grant, "patch_propose", path="app/main.py", content=f"print({number})\n")
        candidate = world.candidate(grant)
        world.approve(world.approval_body(grant, candidate) | {"approval_id": f"approval-{number}"})
        ticket = world.invoke(grant, "test_execute", command="unit-tests", candidate_digest=candidate)["ticket_id"]
        world.ledger.redeem_ticket(ticket, command_digest=COMMANDS.get)
        for turn in range(12):
            with suppress(Denied):
                world.invoke(grant, "repo_read", path="docs/readme.md" if turn % 3 else "secrets/key.txt")
        if number % 5 == 0:
            world.revoke(grant)
        if number % 200 == 0:
            world.halt_release(world.ledger.engage_halt())
        assert fast.shared is not None
        seq = fast.shared.execute("SELECT max(seq) FROM audit").fetchone()[0]
    assert fast.shared is not None
    fast.shared.close()
    return world.path


def open_once(path: Path) -> dict[str, object]:
    """One start, as a new process does it."""
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    began, busy = time.perf_counter(), time.process_time()
    ledger = Ledger(path, Keyring(KEYS), clock=lambda: NOW)
    started, used = time.perf_counter() - began, time.process_time() - busy
    began = time.perf_counter()
    head = ledger.verify_audit()
    warm = time.perf_counter() - began
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with closing(sqlite3.connect(path)) as conn:
        counts = {
            table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 (our own names)
            for table in ("audit", "grants", "approvals", "tickets")
        }
    return {
        **counts,
        "integration": "mock",
        "verified_head": head,
        "file_mb": round(path.stat().st_size / 1e6, 1),
        "start_s": round(started, 3),
        "start_cpu_s": round(used, 3),
        "again_s": round(warm, 3),
        "added_peak_mb": round((peak - before) / 1024, 1),
    }


def main() -> None:
    action, folder = sys.argv[1], Path(sys.argv[2])
    if action == "make":
        for size in map(int, sys.argv[3:]):
            began = time.perf_counter()
            made = make(folder / str(size), size)
            print(json.dumps({"made": made.parent.name, "seconds": round(time.perf_counter() - began, 1)}))
    elif action == "measure":
        for path in sorted(folder.glob("*/ledger.sqlite3"), key=lambda p: int(p.parent.name)):
            command = [sys.executable, "-m", "isolation.audit_load", "one", str(path)]
            print(subprocess.run(command, env=os.environ, capture_output=True, text=True, check=True).stdout, end="")
    else:
        print(json.dumps(open_once(folder)))


if __name__ == "__main__":
    main()

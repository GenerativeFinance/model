"""A recovery drill on synthetic state: kill a worker, lose the state folder, restore it, and try to bring back what
was withdrawn.

It uses the real ledgers, register, backup and restore code. The knowledge store, the signing keys and the tasks are
stand-ins, so every result is a mock. The times say how long this drill took on this machine, and promise nothing.
"""

from __future__ import annotations

import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts.common import Capability, Principal, ResourceBudget
from gefi_model.errors import GefiModelError
from gefi_model.ops.backup import EVENTS, RestoreRequest, back_up, file_of, restore
from gefi_model.ops.common import private_file, stamp
from gefi_model.ops.contracts import OpsLimits, Reviewed, TaskClosed, Usage, Withdrawn
from gefi_model.ops.events import EventLedger
from gefi_model.ops.score import scorecard
from gefi_model.ops.service import Operations, approved_limits, binding, state_files
from gefi_model.ops.trust import TrustRegister, WithdrawalTarget
from gefi_model.policy.grants import Grant, GrantLimits
from gefi_model.policy.ledger import HALT_RELEASE, Ledger
from gefi_model.policy.signing import Key, Keyring, sign

REPO = "GenerativeFinance/model"
BUILD = "0" * 40
START = 1_800_000_000
KNOWLEDGE = "research"
_BUDGET = ResourceBudget(
    wall_seconds=60,
    cpu_seconds=60,
    memory_mb=512,
    disk_mb=64,
    max_processes=16,
    output_bytes=4096,
    tool_calls=8,
    model_tokens=0,
    max_attempts=1,
)
_BYTES = GrantLimits(read_bytes=4096, proposal_bytes=0, proposal_files=0, artifact_bytes=0, artifact_files=0)


class SyntheticKnowledge:
    """A stand-in for a knowledge store: entries, one derived from another, that are served until withdrawn."""

    system = KNOWLEDGE

    def __init__(self, path: Path) -> None:
        self.path = path
        private_file(path)
        with self._open() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, parent TEXT, withdrawn INTEGER)")

    def _open(self) -> Any:
        return closing(sqlite3.connect(self.path, isolation_level=None))

    def add(self, identity: str, parent: str | None = None) -> None:
        with self._open() as conn:
            conn.execute("INSERT INTO entries VALUES (?, ?, 0)", (identity, parent))

    def withdraw(self, item: Withdrawn) -> None:
        with self._open() as conn:
            conn.execute("INSERT OR IGNORE INTO entries VALUES (?, NULL, 1)", (item.identity,))
            conn.execute("UPDATE entries SET withdrawn = 1 WHERE id = ?", (item.identity,))

    def served(self) -> list[str]:
        with self._open() as conn:
            rows = conn.execute(
                "SELECT e.id FROM entries e LEFT JOIN entries p ON p.id = e.parent"
                " WHERE NOT e.withdrawn AND NOT coalesce(p.withdrawn, 0) ORDER BY e.id"
            )
            return [row[0] for row in rows]

    def serves(self, item: Withdrawn) -> bool:
        return item.identity in self.served()

    def withdrawn(self) -> list[Withdrawn]:
        with self._open() as conn:
            rows = conn.execute("SELECT id FROM entries WHERE withdrawn").fetchall()
        return [knowledge_item(identity) for (identity,) in rows]


def knowledge_item(identity: str) -> Withdrawn:
    return Withdrawn(system="research", node="lesson", identity=identity)


def grant_item(identity: str) -> Withdrawn:
    return Withdrawn(system="authority", node="grant", identity=identity)


@dataclass
class Authority:
    """Throwaway keys, made for one drill and never stored."""

    keys: dict[str, Key] = field(
        default_factory=lambda: {
            "issuer-1": Key("drill-issuer", "issuer", secrets.token_bytes(32)),
            "operator-1": Key("drill-operator", "operator", secrets.token_bytes(32)),
        }
    )

    @property
    def ring(self) -> Keyring:
        return Keyring(self.keys)

    def sign(self, key: str, body: object) -> dict[str, Any]:
        return sign(key, self.keys[key], body)

    def limits(self, now: int, **changes: Any) -> dict[str, Any]:
        body = {
            "limits_id": "drill-limits",
            "max_attempts": 3,
            "machine_ms_per_day": 3_600_000,
            "hosted_microusd_per_day": 0,
            "hosted_approval": None,
            "stale_after_seconds": 60,
            "retention_days": 30,
            "max_state_bytes": 64 * 1024 * 1024,
            "issued_at": stamp(now),
            "expires_at": stamp(now + 86_400),
        }
        return self.sign("operator-1", OpsLimits.model_validate({**body, **changes}).to_wire())

    def grant(self, name: str, epoch: int, now: int) -> tuple[dict[str, Any], str]:
        grant = Grant.model_validate(
            {
                "grant_id": name,
                "task_id": "task-1",
                "task_digest": digest("synthetic task"),
                "principal": Principal(kind="agent", id="drill-agent"),
                "session": "drill",
                "repo": REPO,
                "base_sha": BUILD,
                "capabilities": (Capability.REPO_READ,),
                "read_paths": ("docs",),
                "write_paths": (),
                "commands": (),
                "network": "denied",
                "budget": _BUDGET,
                "limits": _BYTES,
                "policy_epoch": epoch,
                "reviewers": (),
                "not_before": stamp(now),
                "expires_at": stamp(now + 3_600),
            }
        )
        return self.sign("issuer-1", grant.to_wire()), grant.digest()


@dataclass
class Site:
    """One synthetic installation: a state folder, and a trust folder that no backup contains."""

    root: Path
    authority: Authority = field(default_factory=Authority)
    now: int = START
    state: str = "state"

    @property
    def folder(self) -> Path:
        return self.root / self.state

    def clock(self) -> int:
        return self.now

    def ledger(self, path: Path) -> Ledger:
        return Ledger(path, self.authority.ring, clock=self.clock)

    def targets(self, folder: Path) -> Sequence[WithdrawalTarget]:
        return (SyntheticKnowledge(file_of(folder, KNOWLEDGE)),)

    @property
    def knowledge(self) -> SyntheticKnowledge:
        return SyntheticKnowledge(file_of(self.folder, KNOWLEDGE))

    @property
    def events(self) -> EventLedger:
        return EventLedger(file_of(self.folder, EVENTS), clock=self.clock)

    @property
    def register(self) -> TrustRegister:
        return TrustRegister(self.root / "trust" / "register.sqlite3", clock=self.clock)

    def operations(self, noted_trust_head: str | None, **changes: Any) -> Operations:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        settings: dict[str, Any] = {
            "ledger": self.ledger(file_of(self.folder, "authority")),
            "events": self.events,
            "trust": self.register,
            "targets": self.targets(self.folder),
            "limits": approved_limits(self.authority.limits(self.now), self.authority.ring),
            "runtime": lambda: True,
            "clock": self.clock,
        }
        return Operations(noted_trust_head=noted_trust_head, **(settings | changes))

    def release(self, operations: Operations) -> int:
        body = {"contract": HALT_RELEASE, "halt_seq": operations.ledger.status()["halt_seq"]}
        return operations.resume(self.authority.sign("operator-1", body))

    def back_up(self, name: str, operations: Operations) -> str:
        return back_up(
            state_files(self.folder),
            self.root / name,
            created_by="drill-operator",
            build=BUILD,
            trust=self.register.checked(operations.noted_trust_head),
            clock=self.clock,
        )

    def restore_request(self, name: str, noted_manifest: str, noted_trust_head: str | None) -> RestoreRequest:
        return RestoreRequest(
            backup=self.root / name,
            target=self.folder,
            noted_manifest=noted_manifest,
            restored_by="second-operator",
            trust=self.register.checked(noted_trust_head),
        )


def about(name: str) -> dict[str, Any]:
    return {
        "role": "writer",
        "model_id": None,
        "build": BUILD,
        "binding": binding({"task": name}),
        "reserved_machine_ms": 60_000,
        "reserved_hosted_microusd": 0,
        "hosted_approval": None,
    }


def hold_open_write(path: str) -> None:  # pragma: no cover - runs in the process that the drill kills
    """Leave a checkpoint, then stop in the middle of the next write."""
    events = EventLedger(Path(path), clock=lambda: START)
    events.checkpoint("run-1", "patch-applied", "a" * 64)
    with events.write() as conn:
        # More pages than the cache holds, so part of the unfinished write is already in the file.
        conn.execute("PRAGMA cache_size = 1")
        conn.execute("UPDATE runs SET ended = 1, outcome = 'succeeded'")
        conn.executemany("INSERT INTO tasks VALUES (?, 'x', 'accepted')", ((f"forged-{n}",) for n in range(5000)))
        sys.stdout.write("writing\n")
        sys.stdout.flush()
        time.sleep(60)


def kill_worker_mid_write(path: Path) -> int:
    """Kill a real process with an open transaction. Returns its exit status."""
    code = "import sys; from gefi_model.ops.drill import hold_open_write; hold_open_write(sys.argv[1])"
    with subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE) as child:  # noqa: S603
        if child.stdout is None or child.stdout.readline() != b"writing\n":
            raise RuntimeError("the drill worker did not start")
        os.kill(child.pid, signal.SIGKILL)
        return child.wait()


def outcome(call: Callable[[], object]) -> str:
    try:
        call()
    except GefiModelError as error:
        return error.code
    return "allowed"


def run_drill(root: Path) -> dict[str, Any]:
    """`root` is an empty folder outside any Git worktree. Everything in it is synthetic."""
    steps: list[dict[str, Any]] = []

    def step(name: str, expected: object, observed: object) -> None:
        steps.append({"step": name, "expected": expected, "observed": observed, "ok": expected == observed})

    site = Site(root)
    ops = site.operations(None)
    step("a new installation is halted", "read_only", ops.health().mode)
    epoch = site.release(ops)
    for lesson, parent in (("lesson-a", None), ("note-from-a", "lesson-a"), ("lesson-b", None)):
        site.knowledge.add(lesson, parent)
    signed_grant, grant = site.authority.grant("grant-1", epoch, site.now)
    ops.ledger.register_grant(signed_grant)

    # A worker dies in the middle of a write.
    ops.start_run(repo=REPO, task_id="task-1", run_id="run-1", **about("task-1"))
    status = kill_worker_mid_write(ops.events.path)
    step("the worker was killed", -signal.SIGKILL, status)
    journal = ops.events.path.with_name(ops.events.path.name + "-journal")
    step("half of its write is in the file", True, journal.exists() and ops.events.path.stat().st_size > 100_000)
    step("its unfinished write left nothing", ["run-1"], site.events.open_runs())
    step("the ledger is intact", "allowed", outcome(site.events.verify))
    site.now += 61
    step("silence makes the run lost", ["run-1"], ops.sweep())
    late = outcome(lambda: ops.events.finish("run-1", "succeeded", Usage()))
    step("its late result is refused", "attempt_closed", late)
    length = len(ops.trust.checked(ops.noted_trust_head))
    point = ops.events.resume_point("task-1", "writer", binding({"task": "task-1"}), length)
    step("work can go on from its checkpoint", "patch-applied", point.stage if point else None)

    manifest = site.back_up("backup-1", ops)

    # After the backup: withdrawals, and one more event that will be lost.
    ops.withdraw(knowledge_item("lesson-a"), actor="drill-operator", reason="rights_withdrawn")
    noted = ops.withdraw(grant_item(grant), actor="drill-operator", reason="task_cancelled")
    step("withdrawn knowledge and what derives from it are gone", ["lesson-b"], site.knowledge.served())
    length = len(ops.trust.checked(noted))
    stale = ops.events.resume_point("task-1", "writer", binding({"task": "task-1"}), length)
    step("the checkpoint from before the withdrawal no longer counts", None, stale)
    ops.start_run(repo=REPO, task_id="task-1", run_id="run-2", **about("task-1"))
    before = ops.events.head()[0]

    # The state folder is lost. The raw backup still serves what was withdrawn, which is the danger.
    backed_up_events = EventLedger(file_of(_copy(root / "backup-1", root / "look"), EVENTS), clock=site.clock)
    lost = before - backed_up_events.head()[0]
    raw = SyntheticKnowledge(file_of(root / "look", KNOWLEDGE)).served()
    step("control: the raw backup still holds the withdrawn lesson", ["lesson-a", "lesson-b", "note-from-a"], raw)
    shutil.rmtree(site.folder)

    def again(trust_head: str | None) -> Any:
        request = site.restore_request("backup-1", manifest, trust_head)
        return restore(request, open_ledger=site.ledger, open_targets=site.targets, clock=site.clock)

    step("no restore without the noted register head", "head_missing", outcome(lambda: again(None)))
    step("nor with one the register does not hold", "head_missing", outcome(lambda: again("f" * 64)))
    step("a refused restore leaves nothing", False, site.folder.exists())
    receipt = again(noted)
    ops = site.operations(noted)
    step("the restored state is halted", True, ops.ledger.status()["halted"])
    step("withdrawn knowledge did not come back", ["lesson-b"], site.knowledge.served())
    step("the withdrawn grant did not come back", {grant: True}, ops.ledger.grant_states())
    step("no run starts before an operator resumes", "not_ready", outcome(lambda: _start(ops, "run-3")))
    site.release(ops)
    step("the old grant cannot be registered again", "grant_stale_epoch", outcome(lambda: _register(ops, signed_grant)))

    # The interrupted task is finished and accepted once, whatever the number of tries.
    _start(ops, "run-3")
    ops.events.finish("run-3", "succeeded", Usage(machine_ms=1200, test_ms=900, hosted_microusd=0))
    ops.events.review("run-3", Reviewed(verdict="approved", receipt_digest="b" * 64, reviewer_ms=5000))
    ops.events.close_task("task-1", TaskClosed(decision="accepted", decision_digest="c" * 64))
    card = scorecard(ops.events.events())
    step("one accepted task counts once", [1, 2], [card.rows[0].accepted_tasks, card.rows[0].attempts])
    step("its cost is incomplete, not zero", "cost_incomplete", card.unit_cost_unavailable)
    return {
        "integration": "mock",
        "ok": all(item["ok"] for item in steps),
        "steps": steps,
        "measured": {
            "recovery_ms": receipt.recovery_ms,
            "backup_age_seconds_simulated": receipt.backup_age_seconds,
            "events_lost": lost,
            "events_lost_note": "Events after the backup are lost. Withdrawals are not: the register has them.",
        },
        "receipt": receipt.to_wire(),
        "not_shown": [
            "a real knowledge store",
            "a second person",
            "real signing keys",
            "loss of the disk that holds the trust register",
        ],
    }


def _start(operations: Operations, run_id: str) -> int:
    return operations.start_run(repo=REPO, task_id="task-1", run_id=run_id, **about("task-1"))


def _register(operations: Operations, envelope: object) -> str:
    return operations.ledger.register_grant(envelope)


def _copy(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target

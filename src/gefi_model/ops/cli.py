"""`gefi-model ops`. It reads no key: it can stop, inspect, withdraw, back up and restore, and it cannot resume work."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.config import Settings
from gefi_model.errors import GefiModelError
from gefi_model.ops.authority_drill import run_authority_drill
from gefi_model.ops.backup import AUTHORITY, EVENTS, RestoreRequest, back_up, file_of, restore
from gefi_model.ops.common import Refused, outside_git
from gefi_model.ops.contracts import CostRates, Withdrawn
from gefi_model.ops.drill import run_drill
from gefi_model.ops.events import EventLedger
from gefi_model.ops.readiness import PLATFORMS, probe
from gefi_model.ops.score import scorecard
from gefi_model.ops.service import Operations, state_files
from gefi_model.ops.trust import TrustRegister
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.signing import Keyring

REGISTER = "register.sqlite3"


def _now() -> int:
    return int(time.time())


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)

    def action(name: str, text: str, *, state: bool = True, trust: bool = True) -> argparse.ArgumentParser:
        added = actions.add_parser(name, help=text, description=text)
        if state:
            added.add_argument("--state", type=Path, help="state folder, by default the configured one")
        if trust:
            added.add_argument("--trust", type=Path, required=True, help="folder of the trust register")
            added.add_argument("--trust-head", required=True, help="register head from your own note, or `none`")
        return added

    action("init", "Create empty, halted state and an empty trust register.", trust=False).add_argument(
        "--trust", type=Path, required=True
    )
    status = action("status", "Check everything and report health. Exit code 1 unless ready.")
    status.add_argument("--audit-head", help="head of the authority audit from your own note")
    status.add_argument("--audit-time", type=int, help="authority time in Unix seconds from your own note")
    status.add_argument("--event-head", help="head of the event ledger from your own note")
    action("halt", "Stop now. Needs no key and no register.", trust=False)
    score = action("scorecard", "Report attempts, time and cost from the event ledger.", trust=False)
    score.add_argument("--rates", type=Path, help="a gefi.model.cost-rates.v1 file")
    item = action("withdraw", "Withdraw one item for good.")
    for name in ("system", "node", "identity"):
        item.add_argument(name)
    item.add_argument("--actor", required=True)
    item.add_argument("--reason", required=True, help="a short code, no text")
    backup = action("backup", "Copy permitted state into a new folder.")
    backup.add_argument("destination", type=Path)
    backup.add_argument("--by", required=True)
    backup.add_argument("--build", required=True, help="commit of the assistant's code")
    again = action("restore", "Restore a backup to a place that does not exist yet. It ends halted.", state=False)
    again.add_argument("backup", type=Path)
    again.add_argument("target", type=Path)
    again.add_argument("--manifest", required=True, help="manifest digest from your own note")
    again.add_argument("--by", required=True)
    again.add_argument("--omit", action="append", default=[], help="leave out a knowledge store; may be repeated")
    ready = actions.add_parser(
        "probe", help="Try whether a folder can hold backups and state. Exit code 1 unless it can."
    )
    ready.add_argument("folder", type=Path, help="an existing folder, the later parent of the target")
    actions.add_parser("drill", help="Run the recovery drill on synthetic state in a temporary folder.")
    actions.add_parser("authority-drill", help="Run the halt and authority drill on synthetic state.")


def _emit(value: Any) -> None:
    sys.stdout.buffer.write(canonical_bytes(value) + b"\n")


def _ledger(path: Path) -> Ledger:
    return Ledger(path, Keyring({}), clock=_now)


def _operations(args: argparse.Namespace, state: Path) -> Operations:
    register = args.trust / REGISTER
    if not {AUTHORITY, EVENTS} <= set(state_files(state)) or not register.is_file():
        raise Refused("state_missing")
    return Operations(
        ledger=_ledger(file_of(state, AUTHORITY)),
        events=EventLedger(file_of(state, EVENTS), clock=_now),
        trust=TrustRegister(register, clock=_now),
        noted_trust_head=_head(args),
        noted_audit_head=getattr(args, "audit_head", None),
        noted_audit_time=getattr(args, "audit_time", None),
        noted_event_head=getattr(args, "event_head", None),
        clock=_now,
    )


def _head(args: argparse.Namespace) -> str | None:
    return None if args.trust_head == "none" else str(args.trust_head)


def run(args: argparse.Namespace, settings: Settings) -> int:
    if args.action in _DRILLS:
        with tempfile.TemporaryDirectory() as folder:
            report = _DRILLS[args.action](Path(folder))
        _emit(report)
        return 0 if report["ok"] else 1
    if args.action == "probe":
        return _probe(args.folder)
    if args.action == "restore":
        return _restore(args)
    state = args.state or settings.state_dir
    result: int = _ACTIONS[args.action](args, outside_git(state))
    return result


def _probe(folder: Path) -> int:
    found = probe(folder)
    ready = all(item.state == "available" for item in found)
    others = [name for name in PLATFORMS if name != sys.platform]
    primitives = [asdict(item) for item in found]
    _emit({"ready": ready, "platform": sys.platform, "not_tried_here": others, "primitives": primitives})
    return 0 if ready else 1


def _init(args: argparse.Namespace, state: Path) -> int:
    trust = outside_git(args.trust)
    if state_files(state) or (trust / REGISTER).exists():
        raise Refused("target_not_empty")
    if trust.is_relative_to(state):
        raise Refused("trust_inside_state")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ledger(file_of(state, AUTHORITY))
    EventLedger(file_of(state, EVENTS), clock=_now)
    TrustRegister(trust / REGISTER, clock=_now)
    _emit({"created": True, "halted": True, "trust_head": None})
    return 0


def _status(args: argparse.Namespace, state: Path) -> int:
    operations = _operations(args, state)
    report = operations.health()
    # A damaged ledger is what the report is about, so it must not prevent the report. It has nothing worth noting.
    found: dict[str, Any] = {"note_elsewhere": None, "open_runs": None}
    with suppress(GefiModelError, sqlite3.Error):
        found = {"note_elsewhere": _notes(operations), "open_runs": operations.events.open_runs()}
    _emit({"health": report.to_wire()} | found)
    return 0 if report.mode == "ready" else 1


def _notes(operations: Operations) -> dict[str, Any]:
    """Values that show a cut-off record later, if someone keeps them somewhere else."""
    audit = operations.audit_checkpoint()
    return {
        "trust_head": operations.trust.head()[1],
        "audit_head": audit.head,
        "audit_time": audit.last_time,
        "event_head": operations.events.head()[1],
        "policy_epoch": operations.ledger.status()["epoch"],
    }


def _halt(args: argparse.Namespace, state: Path) -> int:
    if AUTHORITY not in state_files(state):
        raise Refused("state_missing")
    sequence = _ledger(file_of(state, AUTHORITY)).engage_halt()
    runs: list[str] = []
    if EVENTS in state_files(state):
        runs = EventLedger(file_of(state, EVENTS), clock=_now).halt("operator")
    # A supervisor polls the authority ledger and stops its guest. This command stops no process itself.
    _emit({"halted": True, "halt_seq": sequence, "runs_closed": runs})
    return 0


def _scorecard(args: argparse.Namespace, state: Path) -> int:
    if EVENTS not in state_files(state):
        raise Refused("state_missing")
    rates = CostRates.model_validate(strict_loads(args.rates.read_bytes())) if args.rates else None
    _emit(scorecard(EventLedger(file_of(state, EVENTS), clock=_now).events(), rates).to_wire())
    return 0


def _withdraw(args: argparse.Namespace, state: Path) -> int:
    operations = _operations(args, state)
    try:
        item = Withdrawn(system=args.system, node=args.node, identity=args.identity)
    except ValidationError:
        raise Refused("event_invalid") from None
    head = operations.withdraw(item, actor=args.actor, reason=args.reason)
    applied = any(target.system == item.system for target in operations.targets)
    # Without an adapter the item is registered but its store still serves it, so nothing is ready until one exists.
    _emit({"registered": True, "applied_to_store": applied, "trust_head": head, "mode": operations.health().mode})
    return 0 if applied or item.system == "backup" else 1


def _backup(args: argparse.Namespace, state: Path) -> int:
    operations = _operations(args, state)
    trust = operations.trust.checked(operations.noted_trust_head)
    identity = back_up(
        state_files(state), args.destination, created_by=args.by, build=args.build, trust=trust, clock=_now
    )
    _emit({"manifest_digest": identity, "note_elsewhere": _notes(operations)})
    return 0


def _restore(args: argparse.Namespace) -> int:
    register = args.trust / REGISTER
    if not register.is_file():
        raise Refused("head_missing", file="trust")
    request = RestoreRequest(
        backup=args.backup,
        target=args.target,
        noted_manifest=args.manifest,
        restored_by=args.by,
        trust=TrustRegister(register, clock=_now).checked(_head(args)),
        omit=frozenset(args.omit),
    )
    receipt = restore(request, open_ledger=_ledger, open_targets=lambda folder: (), clock=_now)
    _emit(receipt.to_wire())
    return 0


_DRILLS = {"drill": run_drill, "authority-drill": run_authority_drill}
_ACTIONS = {
    "init": _init,
    "status": _status,
    "halt": _halt,
    "scorecard": _scorecard,
    "withdraw": _withdraw,
    "backup": _backup,
}

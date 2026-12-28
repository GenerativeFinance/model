"""Back up permitted local state and restore it into an empty place.

A backup is a folder with SQLite copies and a manifest. The manifest digest is its identity, and it is noted outside
the backup. Files are not encrypted, because the standard library has no authenticated cipher: a backup may hold
unpublished patches and research text, so it stays on an encrypted disk of the same owner and never leaves it.

Restore works on a hidden sibling folder. The halt, the epoch and every withdrawal are applied there, and only a folder
that passed is renamed into place. Stopping at any moment leaves either nothing or a finished, halted state.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, parse_timestamp
from gefi_model.errors import GefiModelError
from gefi_model.ops.common import Clock, Refused, objects, outside_git, stamp, sync
from gefi_model.ops.contracts import (
    BackupManifest,
    Check,
    ComponentState,
    Restored,
    RestoreReceipt,
    TableState,
    TrustEntry,
    Withdrawn,
)
from gefi_model.ops.events import EventLedger
from gefi_model.ops.publish import must_be_absent, staged
from gefi_model.ops.trust import NoStore, WithdrawalTarget, highest_epoch, problems, reconcile, withdrawals
from gefi_model.policy import private
from gefi_model.policy.ledger import Ledger
from gefi_model.policy.signing import Keyring

AUTHORITY = "authority"
EVENTS = "events"
COMPONENTS = (AUTHORITY, EVENTS, "runs", "controller", "research", "repository", "task_memory", "experience", "routes")
"""Allowed local state. Held-out evaluation references are left out on purpose, and so are keys and model weights."""
KNOWLEDGE = frozenset({"research", "repository", "task_memory", "experience", "routes"})
HELD_OUT_APPLICATION = 0x47460005  # stamped into evaluation reference stores, whatever their file is called
MANIFEST = "manifest.json"
OpenTargets = Callable[[Path], Sequence[WithdrawalTarget]]
"""Open the knowledge stores whose files lie in a restored folder. The authority ledger is added by `restore`."""


def file_of(folder: Path, component: str) -> Path:
    return folder / f"{component}.sqlite3"


def _describe(name: str, path: Path) -> ComponentState:
    """Check a copy and describe it. Any damage that SQLite can see is refused."""
    raw = path.read_bytes()
    try:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise Refused("backup_corrupt", component=name)
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise Refused("backup_corrupt", component=name)
            application = conn.execute("PRAGMA application_id").fetchone()[0]
            if application == HELD_OUT_APPLICATION:
                raise Refused("component_not_permitted", component=name)
            names = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
            tables = [
                TableState(name=table, rows=conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])  # noqa: S608
                for (table,) in names
                if '"' not in table and not table.startswith("sqlite_")
            ]
            return ComponentState(
                name=name,
                sha256=hashlib.sha256(raw).hexdigest(),
                bytes=len(raw),
                application_id=application,
                user_version=conn.execute("PRAGMA user_version").fetchone()[0],
                schema_sha256=digest([list(item) for item in objects(conn)]),
                tables=tuple(tables),
            )
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        raise Refused("backup_corrupt", component=name) from None


def back_up(
    state: Mapping[str, Path],
    destination: Path,
    *,
    created_by: str,
    build: str,
    trust: Sequence[TrustEntry],
    clock: Clock,
) -> str:
    """Copy all components at one common moment. Returns the manifest digest, which must be noted elsewhere."""
    if not {AUTHORITY, EVENTS} <= set(state) or not set(state) <= set(COMPONENTS):
        raise Refused("component_not_permitted")
    must_be_absent(destination)
    destination = outside_git(destination)
    with staged(destination, "partial") as staging:
        partial = staging.folder
        with ExitStack() as held:
            # A write lock on every file before the first copy. No other program can then commit to one but not another.
            for name in sorted(state):
                if not state[name].is_file():
                    raise Refused("backup_corrupt", component=name)
                lock = private.connect(state[name], timeout=5)
                held.callback(lock.close)
                try:
                    lock.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    raise Refused("state_locked", component=name) from None
                except sqlite3.DatabaseError:
                    raise Refused("backup_corrupt", component=name) from None
            for name in sorted(state):
                _copy_database(state[name], file_of(partial, name))
        # Opening checks the audit chains. A damaged state is found now, not when the backup is needed.
        ledger = Ledger(file_of(partial, AUTHORITY), Keyring({}), clock=clock)
        EventLedger(file_of(partial, EVENTS), clock=clock).verify()
        manifest = BackupManifest(
            created_at=stamp(clock()),
            created_by=created_by,
            build=build,
            policy_epoch=ledger.status()["epoch"],
            trust_entries=len(trust),
            trust_head=trust[-1].digest() if trust else None,
            components=tuple(_describe(name, file_of(partial, name)) for name in sorted(state)),
        )
        _write(partial / MANIFEST, manifest.canonical())
        sync(partial)
        staging.publish(manifest_digest=manifest.digest())
    return manifest.digest()


def _copy_database(source: Path, target: Path) -> None:
    os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    reader, writer = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        reader.backup(writer)
        writer.execute("PRAGMA journal_mode=DELETE")
    except sqlite3.DatabaseError:
        raise Refused("backup_corrupt", component=source.stem) from None
    finally:
        reader.close()
        writer.close()
    sync(target)


def _write(path: Path, data: bytes) -> None:
    handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def _read(path: Path) -> bytes:
    """An ordinary file only. A link could show other bytes at the next look, and a pipe would never answer."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise OSError("not an ordinary file")
        return source.read()


def _stored(folder: Path, component: str) -> bytes:
    try:
        return _read(file_of(folder, component))
    except OSError:
        raise Refused("backup_corrupt", component=component) from None


def read_backup(folder: Path, noted_digest: str) -> BackupManifest:
    """The manifest, only if it is the noted one and the folder holds exactly what it lists."""
    try:
        manifest = BackupManifest.model_validate_json(_read(folder / MANIFEST))
    except (OSError, ValueError):
        raise Refused("backup_corrupt") from None
    if manifest.digest() != noted_digest:
        raise Refused("backup_identity_mismatch")
    expected = {MANIFEST, *(f"{c.name}.sqlite3" for c in manifest.components)}
    if {item.name for item in folder.iterdir()} != expected:
        raise Refused("backup_corrupt")
    return manifest


@dataclass(frozen=True)
class RestoreRequest:
    """What the operator brings. The two noted values come from outside the backup and outside the register."""

    backup: Path
    target: Path
    noted_manifest: str
    restored_by: str
    trust: Sequence[TrustEntry]
    """From `TrustRegister.checked(noted_head)`."""
    omit: frozenset[str] = frozenset()
    """Knowledge stores to leave out, for example because no adapter can check them."""


def restore(
    request: RestoreRequest,
    *,
    open_ledger: Callable[[Path], Ledger],
    open_targets: OpenTargets,
    clock: Clock,
    integration: Integration = Integration.MOCK,
) -> RestoreReceipt:
    """Restore into a place that does not exist yet. It ends halted, and only an operator can resume."""
    began = time.perf_counter()
    must_be_absent(request.target)
    target = outside_git(request.target)
    if not request.omit <= KNOWLEDGE:
        raise Refused("component_not_permitted")
    manifest = read_backup(request.backup, request.noted_manifest)
    listed = withdrawals(request.trust)
    if any(item.system == "backup" and item.identity == request.noted_manifest for item in listed):
        raise Refused("backup_withdrawn")
    heads = {None, *(entry.digest() for entry in request.trust)}
    if len(request.trust) < manifest.trust_entries or manifest.trust_head not in heads:
        raise Refused("head_missing", file="trust")
    with staged(target, "restoring") as place:
        staging = place.folder
        kept = [component for component in manifest.components if component.name not in request.omit]
        for component in kept:
            copy = file_of(staging, component.name)
            _write(copy, _stored(request.backup, component.name))
            if _describe(component.name, copy) != component:
                raise Refused("backup_corrupt", component=component.name)
        epoch = max(manifest.policy_epoch, highest_epoch(request.trust))
        ledger = open_ledger(file_of(staging, AUTHORITY))
        ledger.engage_halt(minimum_epoch=epoch)
        # Every listed grant is blocked again, and every knowledge store withdraws again. Both can only remove.
        replayed = ledger.block_grants(item.identity for item in listed if item.system == AUTHORITY)
        absent = KNOWLEDGE - {component.name for component in kept}
        targets = [*(t for t in open_targets(staging) if t.system not in absent), *map(NoStore, sorted(absent))]
        replayed += reconcile(request.trust, targets)
        events = EventLedger(file_of(staging, EVENTS), clock=clock)
        events.halt("restore", "lost")
        events.note_restore(Restored(manifest_digest=request.noted_manifest, withdrawals_replayed=replayed))
        checks = _checks(ledger, events, request.trust, targets, epoch)
        checks += (verdict("stores_checked", unchecked_store(staging, targets)),)
        failed = [f"{check.name}:{check.code}" for check in checks if check.status != "ok"]
        if failed:  # Withdrawn text must not even lie in the state folder, so nothing is put in place.
            raise Refused("restore_blocked", checks=failed)
        for path in staging.iterdir():
            sync(path)
        sync(staging)
        place.publish(manifest_digest=request.noted_manifest)
    now = int(clock())
    return RestoreReceipt(
        manifest_digest=request.noted_manifest,
        restored_by=request.restored_by,
        backup_created_by=manifest.created_by,
        restored_at=stamp(now),
        backup_age_seconds=max(0, now - int(parse_timestamp(manifest.created_at).timestamp())),
        recovery_ms=round((time.perf_counter() - began) * 1000),
        trust_entries_after_backup=len(request.trust) - manifest.trust_entries,
        withdrawals_replayed=replayed,
        minimum_epoch=epoch,
        integration=integration,
        checks=checks,
        omitted=tuple(sorted(request.omit)),
    )


def _checks(
    ledger: Ledger,
    events: EventLedger,
    trust: Sequence[TrustEntry],
    targets: Sequence[WithdrawalTarget],
    epoch: int,
) -> tuple[Check, ...]:
    status = ledger.status()
    revoked = ledger.grant_states()
    grants = [item.identity for item in withdrawals(trust) if item.system == AUTHORITY]
    knowledge = [entry for entry in trust if not _is_authority(entry)]
    return (
        attempt("authority_audit", ledger.verify_audit),
        attempt("event_ledger", events.verify),
        verdict("halted", None if status["halted"] else "halt_not_engaged"),
        verdict("policy_epoch", None if status["epoch"] >= epoch else "epoch_too_low"),
        verdict("grants_revoked", None if all(revoked.get(g, True) for g in grants) else "revocation_not_applied"),
        verdict("knowledge_withdrawn", problems(knowledge, targets)),
        verdict("no_open_runs", "attempt_open" if events.open_runs() else None),
    )


def unchecked_store(folder: Path, targets: Sequence[WithdrawalTarget]) -> str | None:
    """A knowledge file that no adapter can question might serve anything."""
    present = {name for name in KNOWLEDGE if file_of(folder, name).exists()}
    adapted = {target.system for target in targets if not isinstance(target, NoStore)}
    return "store_without_adapter" if present - adapted else None


def absent_stores(folder: Path) -> list[NoStore]:
    return [NoStore(name) for name in sorted(KNOWLEDGE) if not file_of(folder, name).exists()]


def _is_authority(entry: TrustEntry) -> bool:
    return isinstance(entry.item, Withdrawn) and entry.item.system == AUTHORITY


def verdict(name: str, code: str | None) -> Check:
    return Check(name=name, status="failed" if code else "ok", code=code)


def attempt(name: str, call: Callable[[], Any]) -> Check:
    try:
        call()
    except GefiModelError as error:
        return verdict(name, error.code)
    except sqlite3.Error:  # Busy or out of reach. A check that cannot run has not passed.
        return Check(name=name, status="unknown", code="check_failed_to_run")
    return verdict(name, None)

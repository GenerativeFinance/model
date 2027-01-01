"""Run, watch, stop and resume the local assistant.

Every way to start work goes through `start_run`, which asks `health` first. Unknown is never ready.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration
from gefi_model.ops.backup import COMPONENTS, absent_stores, attempt, file_of, unchecked_store, verdict
from gefi_model.ops.common import Clock, Refused, stamp
from gefi_model.ops.contracts import AttemptStarted, Check, EpochSeen, HealthReport, OpsLimits, TrustEntry, Withdrawn
from gefi_model.ops.events import EventLedger
from gefi_model.ops.trust import AuthorityTarget, TrustRegister, WithdrawalTarget, highest_epoch, problems, reconcile
from gefi_model.policy.common import Denied
from gefi_model.policy.grants import parse_as
from gefi_model.policy.ledger import AuditCheckpoint, Ledger
from gefi_model.policy.signing import Keyring

# When one of these fails, stored state cannot be trusted, so nothing may even be read from it.
INTEGRITY = frozenset(
    {"authority_audit", "event_ledger", "trust_register", "withdrawals", "stores_checked", "policy_epoch"}
)
Probe = Callable[[], bool]


def approved_limits(envelope: object, keyring: Keyring) -> OpsLimits:
    """Limits count only with an operator's signature over exactly these values."""
    try:
        _, body = keyring.verify(envelope, "operator")
        return parse_as(OpsLimits, body, "request_malformed")
    except Denied:
        raise Refused("limits_missing") from None


class Operations:
    def __init__(
        self,
        *,
        ledger: Ledger,
        events: EventLedger,
        trust: TrustRegister,
        noted_trust_head: str | None,
        noted_audit_head: str | None = None,
        noted_audit_time: int | None = None,
        noted_event_head: str | None = None,
        targets: Sequence[WithdrawalTarget] = (),
        limits: OpsLimits | None = None,
        runtime: Probe | None = None,
        stop_worker: Callable[[str], None] = lambda run_id: None,
        clock: Clock,
    ) -> None:
        """The noted heads come from the operator's own note, not from the files beside them.

        Without `noted_audit_head` and `noted_event_head`, a file that was put back to an earlier state looks sound.
        """
        if trust.path.resolve().is_relative_to(ledger.path.resolve().parent):
            raise Refused("trust_inside_state")
        self.ledger, self.events, self.trust = ledger, events, trust
        folder = ledger.path.parent
        self.targets = (AuthorityTarget(ledger), *targets, *absent_stores(folder))
        self.limits, self._runtime, self._stop_worker, self._clock = limits, runtime, stop_worker, clock
        self.noted_trust_head = noted_trust_head
        self._noted_audit_head, self._noted_event_head = noted_audit_head, noted_event_head
        self._noted_audit_time = noted_audit_time
        self._draining = False
        with suppress(Refused):  # Finish a withdrawal that a crash cut short. `health` reports a broken register.
            reconcile(self._trusted(), self.targets)

    def _trusted(self) -> list[TrustEntry]:
        return self.trust.checked(self.noted_trust_head)

    # Health

    def audit_checkpoint(self) -> AuditCheckpoint:
        return self.ledger.audit_checkpoint(self._noted_audit_head, minimum_time=self._noted_audit_time)

    def health(self) -> HealthReport:
        checks = [
            attempt("authority_audit", self.audit_checkpoint),
            attempt("event_ledger", lambda: self.events.verify(self._noted_event_head)),
            attempt("trust_register", self._trusted),
            self._guarded("withdrawals", lambda: problems(self._trusted(), self.targets)),
            self._guarded("stores_checked", lambda: unchecked_store(self.ledger.path.parent, self.targets)),
            self._guarded("policy_epoch", self._epoch_problem),
            self._guarded("halt", lambda: "halted" if self.ledger.status()["halted"] else None),
            self._guarded("limits", self._limits_problem),
            self._guarded("stale_workers", self._stale_problem),
            self._guarded("state_size", self._size_problem),
            self._runtime_check(),
        ]
        bad = {check.name for check in checks if check.status != "ok"}
        mode: Any = "stopped" if bad & INTEGRITY else "read_only" if bad else "ready"
        return HealthReport(at=stamp(int(self._clock())), mode=mode, checks=tuple(checks))

    @staticmethod
    def _guarded(name: str, problem: Callable[[], str | None]) -> Check:
        try:
            return verdict(name, problem())
        except Refused as error:
            return verdict(name, error.code)
        except Exception:  # noqa: BLE001 - a check that cannot run has not passed
            return Check(name=name, status="unknown", code="check_failed_to_run")

    def _epoch_problem(self) -> str | None:
        return "epoch_not_noted" if self.ledger.status()["epoch"] > highest_epoch(self._trusted()) else None

    def _limits_problem(self) -> str | None:
        if self.limits is None:
            return "limits_missing"
        begun = self.limits.issued_at <= stamp(int(self._clock()))
        return None if begun and stamp(self.ledger.observe()) < self.limits.expires_at else "limits_expired"

    def _stale_problem(self) -> str | None:
        if self.limits is None:
            return "limits_missing"
        return "worker_stale" if self.events.stale_runs(self.limits) else None

    def _size_problem(self) -> str | None:
        if self.limits is None:
            return "limits_missing"
        used = sum(path.stat().st_size for path in (self.ledger.path, self.events.path))
        return "state_too_large" if used > self.limits.max_state_bytes else None

    def _runtime_check(self) -> Check:
        if self._runtime is None:
            return Check(name="runtime", status="unknown", code="runtime_not_configured")
        try:
            return verdict("runtime", None if self._runtime() is True else "runtime_lost")
        except Exception:  # noqa: BLE001
            return verdict("runtime", "runtime_lost")

    # Work

    def start_run(
        self,
        *,
        repo: str,
        task_id: str,
        run_id: str,
        integration: Integration = Integration.MOCK,
        **about: Any,
    ) -> int:
        """Start only when every check is ok. The refusal names the checks that are not."""
        if self._draining:
            raise Refused("halted")
        try:
            epoch = self.ledger.status()["epoch"]
        except (Denied, sqlite3.Error):
            raise Refused("not_ready", checks=["authority_audit:check_failed_to_run"]) from None
        failed = [f"{check.name}:{check.code}" for check in self.health().checks if check.status != "ok"]
        if failed:
            raise Refused("not_ready", checks=failed)
        if self.limits is None:
            raise Refused("limits_missing")
        try:
            started = AttemptStarted(trust_entries=len(self._trusted()), **about)
        except ValidationError:
            raise Refused("event_invalid") from None
        try:
            with self.ledger.admitting_run(epoch) as observed:
                # Never queue on the event-store writer while holding the authority writer lock.
                return self.events.start(
                    repo=repo,
                    task_id=task_id,
                    run_id=run_id,
                    started=started,
                    limits=self.limits,
                    integration=integration,
                    not_before=observed,
                    timeout=0,
                )
        except (Denied, sqlite3.Error) as error:
            code = error.code if isinstance(error, Denied) else "check_failed_to_run"
            raise Refused("not_ready", checks=[f"authority_audit:{code}"]) from None

    def withdraw(self, item: Withdrawn, *, actor: str, reason: str) -> str:
        """Register first, then apply. Returns the new head of the register, which the operator notes elsewhere.

        If the register is unusable the item is still withdrawn from its store, and then the refusal is raised.
        """
        try:
            self._trusted()
            self.noted_trust_head = self.trust.note(item, actor=actor, reason=reason)
        finally:
            for target in self.targets:
                if target.system == item.system:
                    target.withdraw(item)
        return self.noted_trust_head

    # Stopping

    def sweep(self) -> list[str]:
        """Declare silent workers lost, then stop them. A late result from them is refused either way."""
        if self.limits is None:
            raise Refused("limits_missing")
        lost = self.events.close_stale(self.limits)
        self._stop(lost)
        return lost

    def emergency_halt(self, cause: str = "operator") -> list[str]:
        """Stop now. The authority ledger is halted first and alone suffices: it refuses every later request."""
        self.ledger.engage_halt()
        stopped = self.events.halt(cause)
        self._stop(stopped)
        return stopped

    def shutdown(self, *, grace_seconds: float, wait: Callable[[float], None] = time.sleep) -> list[str]:
        """Take no new work, let open runs end for a while, then halt. Returns the runs that were cut off.

        The halt comes last, because a supervisor stops its guest as soon as it sees one.
        """
        self._draining = True
        for _ in range(max(0, round(grace_seconds * 10))):
            if not self.events.open_runs():
                break
            wait(0.1)
        return self.emergency_halt("shutdown")

    def _stop(self, runs: Iterable[str]) -> None:
        failed = 0
        for run_id in runs:
            try:
                self._stop_worker(run_id)
            except Exception:  # noqa: BLE001
                failed += 1  # Keep stopping the others.
        if failed:
            raise Refused("worker_not_stopped", count=failed)

    def resume(self, envelope: object) -> int:
        """Release the halt with an operator's signature, only if the halt is the one thing that is not ok."""
        failed = [c for c in self.health().checks if c.status != "ok" and c.name != "halt"]
        if failed:
            raise Refused("resume_blocked", checks=[f"{c.name}:{c.code}" for c in failed])
        if self.ledger.status()["halted"] and self.events.open_runs():
            raise Refused("resume_blocked", checks=["halt_cleanup:halt_cleanup_pending"])
        # Noted before it is used. A crash in between wastes an epoch, which is harmless.
        self.note_epoch(self.ledger.status()["epoch"] + 1)
        epoch = self.ledger.release_halt(envelope)
        self._draining = False
        return epoch

    def note_epoch(self, epoch: int) -> str:
        self._trusted()
        self.noted_trust_head = self.trust.note(EpochSeen(epoch=epoch), actor="operations", reason="epoch_in_use")
        return self.noted_trust_head


def binding(value: Mapping[str, Any]) -> str:
    """Digest of the exact task, base commit and inputs of a run."""
    return digest(dict(value))


def state_files(folder: Path) -> dict[str, Path]:
    """The components that exist in a state folder, by name."""
    return {name: file_of(folder, name) for name in COMPONENTS if file_of(folder, name).is_file()}

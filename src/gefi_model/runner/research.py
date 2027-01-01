"""Offline study execution with separately authorized publication and checkpoint reuse."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Any

from gefi_model.canonical import digest, sha256_hex, strict_loads
from gefi_model.contracts import Integration
from gefi_model.errors import ContractError
from gefi_model.policy import private
from gefi_model.policy.broker import Caller
from gefi_model.policy.common import Denied
from gefi_model.policy.research import (
    DatasetGeneration,
    StudyAction,
    StudyAuthority,
    StudyLimits,
    StudyPhase,
    StudyPlan,
)
from gefi_model.runner.boundary import ENDED, GUARANTEES, Backend, Boundary, CleanupIncomplete, GuestLimits, GuestSpec
from gefi_model.runner.images import ImageRegistry, fingerprint
from gefi_model.runner.journal import Journal, RunKey

ReadDataset = Callable[[DatasetGeneration, int], bytes]
_MIB = 1024 * 1024
_STAGE_POLL_SECONDS = 0.025


@dataclass(frozen=True)
class StudyCommand:
    """Fixed by the host. A study request supplies neither a command nor an image path."""

    action: StudyAction
    image: str
    argv: tuple[str, ...]

    def environment(self, image_sha256: str, backend: str) -> str:
        return digest(
            ["gefi.model.financial-study-environment.v1", self.action, image_sha256, list(self.argv), backend]
        )


@dataclass(frozen=True)
class StudyResult:
    receipt: dict[str, Any]
    payload: bytes | None = None


class StudyRunner:
    def __init__(
        self,
        *,
        authority: StudyAuthority,
        backend: Backend,
        images: ImageRegistry,
        command: StudyCommand,
        state: Path,
        read: ReadDataset,
        synthetic_fixtures: bool = False,
    ) -> None:
        self._authority, self._backend, self._images, self._command = authority, backend, images, command
        self._read = read
        self._scratch, self._artifacts = state / "scratch", state / "artifacts"
        if any((folder / ".git").exists() for folder in (state.resolve(), *state.resolve().parents)):
            raise Denied("private_state_unsafe")
        private.folder(state)
        private.folder(self._scratch)
        private.folder(self._artifacts)
        image = images.get(command.image)
        if image is None:
            raise Denied("image_not_approved")
        if synthetic_fixtures:
            if image.status != "synthetic_fixture":
                raise Denied("image_not_approved")
        elif backend.boundary < Boundary.CERTIFIED_VM or image.status != "approved":
            raise Denied("evidence_class_insufficient")
        if backend.boundary > Boundary.TEST_DOUBLE and not set(GUARANTEES) <= backend.prove():
            raise Denied("containment_unproven")
        self.integration = Integration.MOCK if synthetic_fixtures else Integration.INTEGRATED
        self.environment = command.environment(image.digest, backend.name)
        self._journal = Journal(state)
        self._needs_recovery = False
        try:
            self.recovered = self._recover()
        except BaseException:
            self._journal.close()
            raise

    def close(self) -> None:
        self._journal.close()

    def _scope(self, plan: StudyPlan) -> None:
        if (plan.action, plan.environment) != (self._command.action, self.environment):
            raise Denied("research_scope_mismatch")

    def cancel(self, caller: Caller, plan: StudyPlan, attempt: str) -> None:
        """Cancellation is bound to the task's private request identity and cannot stop a different plan."""
        self._scope(plan)
        with self._authority.permit(caller, plan, "start"):
            pass
        self._journal.cancel(_attempt(plan, attempt))

    def _recover(self) -> tuple[str, ...]:
        pending = self._journal.orphans()
        if any(self._journal.owner_state(run_id) != "gone" for run_id, _ in pending):
            raise Denied("supervisor_busy")
        for run_id, request in pending:
            self._backend.reap(run_id)
            self._clean(run_id, discard_artifact=True)
            self._journal.finish(run_id, self._receipt(run_id, request, "run_interrupted"))
        return tuple(run_id for run_id, _ in pending)

    def _clean(self, run_id: str, *, discard_artifact: bool) -> None:
        path = self._scratch / run_id
        try:
            if path.exists():
                shutil.rmtree(path)
            if discard_artifact:
                (self._artifacts / run_id).unlink(missing_ok=True)
        except OSError as error:
            raise CleanupIncomplete() from error

    def run(self, caller: Caller, plan: StudyPlan, attempt: str, *, checkpoint: str | None = None) -> StudyResult:
        """Run one accepted attempt. Resuming a prior retained step uses a fresh attempt and the same plan."""
        if self._needs_recovery:
            raise CleanupIncomplete()
        self._scope(plan)
        key = _attempt(plan, attempt)
        request = _request(plan, attempt, checkpoint)
        with self._authority.permit(caller, plan, "start") as limits:
            initial = self._checkpoint(plan, checkpoint, limits)
        run_id, earlier = self._journal.begin(RunKey(key, request, plan.identity(), 1))
        if earlier is not None:
            if earlier.get("retained") is True:
                return StudyResult(earlier, self.reuse(caller, plan, attempt, checkpoint=checkpoint))
            return StudyResult(earlier)
        return self._run(caller, plan, run_id, request, limits, initial)

    def _checkpoint(self, plan: StudyPlan, checkpoint: str | None, limits: StudyLimits) -> bytes | None:
        if checkpoint is None:
            return None
        if not plan.retain:
            raise Denied("research_use_denied")
        # A step names the exact predecessor request digest, including any earlier checkpoint used by that step.
        receipt = self._journal.receipt_of(checkpoint)
        return self._retained(receipt, plan, limits)

    def _run(
        self,
        caller: Caller,
        plan: StudyPlan,
        run_id: str,
        request: str,
        limits: StudyLimits,
        initial: bytes | None,
    ) -> StudyResult:
        result = StudyResult(self._receipt(run_id, request, "run_interrupted"))
        leave_open = False
        try:
            started = monotonic()

            def stop() -> str | None:
                if self._journal.cancelled(run_id):
                    return "run_cancelled"
                try:
                    reason = self._authority.stop(plan)
                except (Denied, sqlite3.Error):
                    return "research_authority_unavailable"
                if reason is None and monotonic() - started >= limits.budget.wall_seconds:
                    return "wall_exceeded"
                return reason

            if reason := stop():
                raise Denied(reason)
            image = self._images.verified(self._command.image)
            fingerprint_at_start = fingerprint(image)
            spec = self._prepare(plan, run_id, image, limits, initial, stop)
            if reason := stop():
                raise Denied(reason)
            left = limits.budget.wall_seconds - (monotonic() - started)
            if left <= 0:
                raise Denied("wall_exceeded")
            guest = self._backend.run(replace(spec, limits=replace(spec.limits, wall_seconds=left)), stop)
            if guest.state != "exited" or guest.exit_code != 0:
                raise Denied(guest.state if guest.state in ENDED else "run_interrupted")
            if fingerprint(image) != fingerprint_at_start:
                raise Denied("image_not_approved")
            if reason := stop():
                raise Denied(reason)
            if set(guest.artifacts) != {"result.json"}:
                raise Denied("artifact_kind_forbidden")
            payload = guest.artifacts["result.json"]
            if len(payload) + len(guest.log) > spec.limits.output_bytes or len(payload) > limits.artifact_bytes:
                raise Denied("artifact_limit_exceeded")
            # Results and logs remain private. Only the structured JSON artifact is eligible for publication.
            _parse_rows_or_result(payload, expect_rows=False)
            # Input cleanup can outlive a permission. Finish it before the final authorization.
            self._clean(run_id, discard_artifact=False)
            with self._authority.permit(caller, plan, "publish"):
                if self._journal.cancelled(run_id):
                    raise Denied("run_cancelled")
                if plan.retain:
                    self._retain(run_id, payload)
                receipt = {
                    **self._receipt(run_id, request, None),
                    "plan": plan.identity(),
                    "artifact_sha256": sha256_hex(payload),
                    "retained": plan.retain,
                }
            result = StudyResult(receipt, payload)
        except CleanupIncomplete:
            self._needs_recovery = leave_open = True
            raise
        except Denied as error:
            result = StudyResult(self._receipt(run_id, request, error.code))
        finally:
            if not leave_open:
                try:
                    if result.payload is not None and not self._journal.finish(
                        run_id, result.receipt, unless_cancelled=True
                    ):
                        if not self._journal.cancelled(run_id):
                            raise CleanupIncomplete()
                        result = StudyResult(self._receipt(run_id, request, "run_cancelled"))
                    if result.payload is None:
                        self._clean(run_id, discard_artifact=True)
                        self._journal.finish(run_id, result.receipt)
                except (CleanupIncomplete, OSError, sqlite3.Error) as error:
                    self._needs_recovery = True
                    raise CleanupIncomplete() from error
        return result

    def _prepare(
        self,
        plan: StudyPlan,
        run_id: str,
        image: Path,
        limits: StudyLimits,
        initial: bytes | None,
        stop: Callable[[], str | None],
    ) -> GuestSpec:
        budget = limits.budget
        remaining = min(limits.input_bytes, budget.disk_mb * _MIB)
        folder = self._scratch / run_id
        folder.mkdir(mode=0o700)
        work, inputs = folder / "work", folder / "inputs"
        work.mkdir()
        inputs.mkdir()
        if initial is not None:
            remaining -= len(initial)
            if remaining < 0:
                raise Denied("research_input_limit")
            (inputs / "checkpoint.json").write_bytes(initial)
        # Keep checks between bounded reads without reloading every grant for every parent file.
        next_poll = monotonic() + _STAGE_POLL_SECONDS
        for index, parent in enumerate(sorted(plan.parents, key=lambda parent: parent.grant)):
            if monotonic() >= next_poll:
                if reason := stop():
                    raise Denied(reason)
                next_poll = monotonic() + _STAGE_POLL_SECONDS
            identity = parent.scope.parent
            try:
                raw = self._read(identity, remaining)
            except OSError:
                raise Denied("blob_mismatch") from None
            if len(raw) > remaining:
                raise Denied("research_input_limit")
            if (
                sha256_hex(raw) != identity.content_sha256
                or _parse_rows_or_result(raw, expect_rows=True) != identity.rows
            ):
                raise Denied("blob_mismatch")
            (inputs / f"{index:03d}.json").write_bytes(raw)
            remaining -= len(raw)
        return GuestSpec(
            run_id,
            image,
            work,
            inputs,
            self._command.argv,
            {},
            GuestLimits(
                budget.wall_seconds,
                budget.cpu_seconds,
                budget.memory_mb * _MIB,
                budget.max_processes,
                budget.disk_mb * _MIB,
                budget.output_bytes,
                limits.artifact_bytes,
                int(limits.artifact_bytes > 0),
            ),
        )

    def _receipt(self, run_id: str, request: str, error: str | None) -> dict[str, Any]:
        return {
            "format": "gefi.model.financial-study-receipt.v1",
            "run_id": run_id,
            "request_sha256": request,
            "integration": self.integration.value,
            "state": "withheld" if error else "published",
            "reason": error,
        }

    def _retain(self, run_id: str, payload: bytes) -> None:
        path = self._artifacts / run_id
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "wb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())

    def reuse(self, caller: Caller, plan: StudyPlan, attempt: str, *, checkpoint: str | None = None) -> bytes:
        return self._open(caller, plan, attempt, checkpoint, "reuse")

    def export(self, caller: Caller, plan: StudyPlan, attempt: str, *, checkpoint: str | None = None) -> bytes:
        """Hand bytes to the authenticated host only. It decides any destination separately."""
        return self._open(caller, plan, attempt, checkpoint, "export")

    def _open(
        self,
        caller: Caller,
        plan: StudyPlan,
        attempt: str,
        checkpoint: str | None,
        phase: StudyPhase,
    ) -> bytes:
        self._scope(plan)
        with self._authority.permit(caller, plan, phase) as limits:
            receipt = self._journal.receipt_of(_request(plan, attempt, checkpoint))
            return self._retained(receipt, plan, limits)

    def _retained(self, receipt: dict[str, Any] | None, plan: StudyPlan, limits: StudyLimits) -> bytes:
        if receipt is None or receipt.get("retained") is not True:
            raise Denied("research_cache_unavailable")
        if receipt.get("plan") != plan.identity() or receipt.get("integration") != self.integration.value:
            raise Denied("research_scope_mismatch")
        path = self._artifacts / receipt["run_id"]
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                found = os.fstat(file.fileno())
                if (
                    not stat.S_ISREG(found.st_mode)
                    or found.st_uid != os.geteuid()
                    or found.st_nlink != 1
                    or found.st_mode & 0o077
                ):
                    raise Denied("artifact_integrity_failed")
                payload = file.read(limits.artifact_bytes + 1)
        except OSError:
            raise Denied("artifact_integrity_failed") from None
        if len(payload) > limits.artifact_bytes or sha256_hex(payload) != receipt["artifact_sha256"]:
            raise Denied("artifact_integrity_failed")
        return payload


def _attempt(plan: StudyPlan, attempt: str) -> str:
    return digest(["gefi.model.financial-study-attempt.v1", plan.identity(), attempt])


def _request(plan: StudyPlan, attempt: str, checkpoint: str | None) -> str:
    return digest([_attempt(plan, attempt), checkpoint])


def _parse_rows_or_result(raw: bytes, *, expect_rows: bool) -> int:
    try:
        body = strict_loads(raw)
    except ContractError:
        raise Denied("blob_mismatch") from None
    if expect_rows and isinstance(body, list):
        return len(body)
    if not expect_rows and isinstance(body, dict):
        return 0
    raise Denied("blob_mismatch")

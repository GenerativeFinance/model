"""Runs one approved candidate in a disposable guest and writes the receipt outside it.

Order matters. The boundary is checked before a ticket is spent, and the ticket, image, tests and files are checked
before anything starts. Whatever happens next, the guest is gone and its folder removed before a receipt is written.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from gefi_model.canonical import digest, sha256_hex, strict_loads
from gefi_model.contracts import Integration, ResourceBudget, TestOutcome, format_timestamp
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied, has_secret, path_key
from gefi_model.policy.ledger import Ledger, RedeemedRun
from gefi_model.policy.source import Source
from gefi_model.ports import TestManifest
from gefi_model.runner.boundary import (
    GUARANTEES,
    Backend,
    Boundary,
    CleanupIncomplete,
    GuestLimits,
    GuestResult,
    GuestSpec,
    StopReason,
)
from gefi_model.runner.catalogue import HARNESSES, Catalogue, Command
from gefi_model.runner.dependencies import LOCKS, check_locks
from gefi_model.runner.evidence import RECEIPT, REPORT
from gefi_model.runner.images import Image, ImageRegistry, fingerprint
from gefi_model.runner.independence import (
    SUPPORTED,
    BaseOutcome,
    Notes,
    Outcome,
    RunIndependence,
    identify,
    judge,
)
from gefi_model.runner.interference import interferes
from gefi_model.runner.journal import Journal, RunKey
from gefi_model.runner.trees import materialize

_MIB = 1024 * 1024
_active: Counter[str] = Counter()  # Requests that this process works on now, whichever supervisor started them.
_counting = threading.Lock()


@contextmanager
def _at_work(request_digest: str) -> Iterator[None]:
    with _counting:
        _active[request_digest] += 1
    try:
        yield
    finally:
        with _counting:
            _active[request_digest] -= 1
            if not _active[request_digest]:
                del _active[request_digest]


RECORDER, SETUP = Path(__file__).with_name("recorder.py"), "setup.json"
_PASSED_LIMITS = {
    "wall_exceeded", "cpu_exceeded", "memory_exceeded", "output_exceeded", "artifact_kind_forbidden",
    "artifact_limit_exceeded",
}  # fmt: skip
_NOTES_BYTES, _KEPT_NOTES = 2 * _MIB, 64


@dataclass
class RunRecord:
    """`log` is empty when the run was replayed from the journal or when the log looked like it held a credential."""

    receipt: dict[str, Any]
    log: bytes = b""
    artifacts: dict[str, bytes] = field(default_factory=dict)

    @property
    def tests(self) -> tuple[TestOutcome, ...]:
        return tuple(TestOutcome(**item) for item in self.receipt["tests"])


@dataclass(frozen=True)
class Checked:
    """A redeemed run whose command, image and tests have been verified."""

    run: RedeemedRun
    manifest: TestManifest
    command: Command
    root: Path
    image: Image
    seen: str  # the image as it was just before it was hashed


class Supervisor:
    def __init__(
        self,
        *,
        ledger: Ledger,
        source: Source,
        catalogue: Catalogue,
        images: ImageRegistry,
        backend: Backend,
        state: Path,
        scratch: Path,
        clock: Callable[[], int],
        synthetic_fixtures: bool = False,
        independence: bool = False,
    ) -> None:
        """`synthetic_fixtures` accepts a weaker boundary, and then only images registered as synthetic.

        Set it only when the source, the tests and the patch are all invented for a test. `scratch` must be reachable
        by an unprivileged user, because the guest runs as one.

        `independence` first runs the tests on the base commit, inside the same budget, and adds to the receipt whether
        the candidate could change how it is judged. See independence.py.
        """
        self._ledger, self._source, self._catalogue, self._images = ledger, source, catalogue, images
        self._backend, self._scratch, self._clock, self._synthetic = backend, scratch, clock, synthetic_fixtures
        self.journal = Journal(state)
        self._proven: frozenset[str] | None = None
        self._needs_recovery = False
        self._independence = independence
        self._notes: dict[str, Notes] = {}  # of this process only, so nobody can place notes for it
        try:
            self.recovered = self._recover()
        except BaseException:
            self.journal.close()  # Nothing may run before the orphans are gone, and a later attempt needs the lock.
            raise

    def now(self) -> int:
        """Authority time, which never goes back."""
        return self._ledger.observe()

    @property
    def boundary(self) -> Boundary:
        return self._backend.boundary

    @property
    def backend_name(self) -> str:
        return self._backend.name

    def close(self) -> None:
        self.journal.close()

    def cancel(self, request_id: str) -> None:
        self.journal.cancel(request_id)

    def _recover(self) -> list[str]:
        """End what an earlier supervisor left running and close its runs. Their tickets stay spent.

        The lock on the journal shows that no other supervisor uses this file. It does not show that this file is the
        only one: beside a restored copy, the original may still be running. So the owner of every open run has to be
        gone, or nothing is touched. If this process is the owner, it must not be working on the run any more.
        """
        orphans = self.journal.orphans()
        for run_id, request_digest in orphans:
            state = self.journal.owner_state(run_id)
            if state not in ("own", "gone") or (state == "own" and _active[request_digest]):
                raise Denied("supervisor_busy")
        for run_id, request_digest in orphans:
            self._backend.reap(run_id)
            self._discard(run_id)
            self.journal.finish(run_id, self._receipt(run_id, request_digest, "refused", "run_interrupted"))
        return [run_id for run_id, _ in orphans]

    def _folder(self, run_id: str) -> Path:
        return self._scratch / f"gefi-run-{run_id}"

    def _discard(self, run_id: str, owned: os.stat_result | None = None) -> None:
        folder = self._folder(run_id)
        try:
            found = folder.lstat()
        except FileNotFoundError:
            return
        if (
            found.st_uid != os.geteuid()
            or not stat.S_ISDIR(found.st_mode)
            or (owned is not None and not os.path.samestat(owned, found))
        ):
            raise CleanupIncomplete()
        shutil.rmtree(folder)

    def check_boundary(self) -> frozenset[str]:
        """Refuse unless this host contains a guest well enough for this work. Needs no ticket."""
        if self._backend.boundary < Boundary.CERTIFIED_VM and not self._synthetic:
            raise Denied("evidence_class_insufficient")
        if self._proven is None:
            self._proven = self._backend.prove()
        if self._backend.boundary > Boundary.TEST_DOUBLE and not set(GUARANTEES) <= self._proven:
            raise Denied("containment_unproven")
        return self._proven

    def current_receipt(self, request_digest: str, *, grant_digest: str, command: str) -> dict[str, Any] | None:
        """A usable result is distinct from the original receipt retained for audit."""
        receipt = self.journal.receipt_of(request_digest, require_current=True)
        if receipt is not None and "grant_digest" in receipt:
            if receipt["grant_digest"] != grant_digest:
                raise Denied("operation_denied")
            if receipt["command"] != command:
                raise Denied("command_policy_changed")
            self._check_receipt_authority(receipt)
        return receipt

    def _check_receipt_authority(self, receipt: dict[str, Any]) -> None:
        if "grant_digest" not in receipt:
            return
        if reason := self._ledger.still_authorized(receipt["grant_digest"]):
            raise Denied(reason)
        candidate = receipt["candidate"]
        if (self._source.repo, self._source.base_sha) != (candidate["repo"], candidate["base_sha"]):
            raise Denied("revision_mismatch")
        if self._catalogue.digest(receipt["command"]) != receipt["command_digest"]:
            raise Denied("command_policy_changed")

    def run(
        self,
        key: RunKey,
        ticket_id: str,
        manifest: bytes,
        budget: ResourceBudget | None = None,
        *,
        not_after: int | None = None,
    ) -> RunRecord:
        """One attempt. Always returns a receipt; a refusal before the start is a receipt too."""
        with _at_work(key.request_digest):
            return self._run(key, ticket_id, manifest, budget, not_after)

    def _run(
        self, key: RunKey, ticket_id: str, manifest: bytes, budget: ResourceBudget | None, not_after: int | None
    ) -> RunRecord:
        if self._needs_recovery:
            raise CleanupIncomplete()
        run_id, earlier = self.journal.begin(key)
        if earlier is not None:
            try:
                if not_after is not None and self.now() >= not_after:
                    raise Denied("grant_expired")
                self._check_receipt_authority(earlier)
            except Denied as error:
                return RunRecord(self._receipt(run_id, key.request_digest, "refused", error.code))
            return RunRecord(earlier)
        started = self._clock()
        record: RunRecord | None = None
        owned: os.stat_result | None = None
        leave_open = False
        try:
            try:
                if self.journal.cancelled(run_id):  # before a ticket is spent
                    raise Denied("run_cancelled")
                if not_after is not None and self.now() >= not_after:
                    raise Denied("grant_expired")
                proven = self.check_boundary()
                run = self._ledger.redeem_ticket(ticket_id, command_digest=self._catalogue.digest)
                checked = self._check(run, manifest)
                folder = self._folder(run_id)
                try:
                    folder.mkdir(mode=0o711)
                except FileExistsError:
                    raise Denied("containment_unproven") from None
                owned = folder.lstat()
                folder.chmod(0o711)
                result, verdict = self._execute(run_id, checked, budget or run.grant.budget, not_after)
                if fingerprint(checked.root) != checked.seen:
                    raise Denied("image_not_approved")  # Nobody knows which bytes the guest had.
                record = self._record(run_id, key, checked, result, proven, started, verdict)
                if result.state == "exited" and (reason := self._stop_reason(run_id, run.grant_digest)):
                    raise Denied(reason)
            except Denied as error:
                if isinstance(error, CleanupIncomplete):
                    self._needs_recovery = True
                    leave_open = True
                    raise
                record = RunRecord(self._receipt(run_id, key.request_digest, "refused", error.code, started=started))
        finally:
            if not leave_open:
                try:
                    if owned is not None:
                        self._discard(run_id, owned)
                except (CleanupIncomplete, OSError) as error:
                    self._needs_recovery = True
                    raise CleanupIncomplete() from error
                if record is None:  # Something unforeseen was raised, but cleanup completed.
                    record = RunRecord(
                        self._receipt(run_id, key.request_digest, "refused", "run_interrupted", started=started)
                    )
                try:
                    record = self._publish(run_id, key, record, started, not_after)
                except (OSError, sqlite3.Error) as error:
                    self._needs_recovery = True
                    raise CleanupIncomplete() from error
        return record

    def _publish(self, run_id: str, key: RunKey, record: RunRecord, started: int, not_after: int | None) -> RunRecord:
        if record.receipt["state"] == "exited":
            record.receipt["finished_at"] = _stamp(max(started, self._clock()))
            try:
                with self._ledger.finalizing_run(record.receipt["grant_digest"], not_after) as recheck:
                    if self.journal.finish(run_id, record.receipt, unless_cancelled=True, recheck=recheck):
                        return record
                if not self.journal.cancelled(run_id):
                    raise CleanupIncomplete()
                raise Denied("run_cancelled")
            except CleanupIncomplete:
                self._needs_recovery = True
                raise
            except Denied as error:
                if error.code == "ledger_integrity_failed":
                    self._needs_recovery = True
                    raise
                record = RunRecord(self._receipt(run_id, key.request_digest, "refused", error.code, started=started))
        if not self.journal.finish(run_id, record.receipt):
            self._needs_recovery = True
            raise CleanupIncomplete()
        return record

    def _check(self, run: RedeemedRun, manifest: bytes) -> Checked:
        if (self._source.repo, self._source.base_sha) != (run.grant.repo, run.grant.base_sha):
            raise Denied("revision_mismatch")
        if sha256_hex(manifest) != run.ticket["test_manifest_digest"]:
            raise Denied("test_manifest_mismatch")
        try:
            parsed = TestManifest.model_validate_json(manifest)
        except ValueError:
            raise Denied("test_manifest_mismatch") from None
        for item in parsed.protected:
            held = self._source.read(item.path, None)
            if held is None or sha256_hex(held) != item.sha256 or item.path in run.files:
                raise Denied("test_manifest_mismatch")
        command = self._catalogue.get(run.ticket["command"])
        kept = [item.path for item in parsed.protected]
        if interferes(run.files, lambda path: self._source.read(path, None), kept, parsed.test_ids, command.harness):
            raise Denied("test_manifest_mismatch")
        image = self._images.get(command.image)
        needed = "approved" if self.boundary is Boundary.CERTIFIED_VM else "synthetic_fixture"
        if image is None or image.status != needed:
            raise Denied("image_not_approved")
        if image.contract is not None and image.contract.harness != command.harness:
            raise Denied("image_contract_mismatch")
        self._check_dependencies(run, image)
        place = self._images.place(command.image)
        seen = fingerprint(place)
        return Checked(run, parsed, command, self._images.verified(command.image), image, seen)

    def _check_dependencies(self, run: RedeemedRun, image: Image) -> None:
        """The image has to hold what the candidate's lock files ask for. A guest cannot install anything."""
        contract = image.contract
        named = () if contract is None else contract.locks
        if any(path.rpartition("/")[2] in LOCKS and path not in named for path in run.files):
            raise Denied("dependency_mismatch")  # Nobody compared this lock with the image.
        if contract is None or not named:
            return
        locks = {path: run.files[path] if path in run.files else self._source.read(path, None) for path in named}
        known = {path: raw for path, raw in locks.items() if raw is not None}
        if len(known) != len(named) or check_locks(known, contract.packages, contract.omitted):
            raise Denied("dependency_mismatch")

    def _execute(
        self, run_id: str, checked: Checked, budget: ResourceBudget, not_after: int | None
    ) -> tuple[GuestResult, RunIndependence | None]:
        run, granted = checked.run, checked.run.grant.budget
        folder = self._folder(run_id)
        scopes = tuple(
            sorted({*run.grant.read_paths, *run.grant.write_paths, *(p.path for p in checked.manifest.protected)})
        )
        storage = min(budget.disk_mb, granted.disk_mb) * _MIB
        spec = self._spec(
            run_id,
            checked,
            folder,
            scopes,
            run.files,
            limits=GuestLimits(
                wall_seconds=min(budget.wall_seconds, granted.wall_seconds),
                cpu_seconds=min(budget.cpu_seconds, granted.cpu_seconds),
                memory_bytes=min(budget.memory_mb, granted.memory_mb) * _MIB,
                processes=min(budget.max_processes, granted.max_processes),
                storage_bytes=max(storage, _MIB),
                output_bytes=min(budget.output_bytes, granted.output_bytes),
                artifact_bytes=run.grant.limits.artifact_bytes,
                artifact_files=run.grant.limits.artifact_files,
            ),
        )

        newest = self._clock()

        def stop() -> str | None:
            nonlocal newest
            now = self._clock()
            if now < newest:
                return "clock_moved_backwards"  # The end of the grant would otherwise move away.
            newest = now
            reason = self._stop_reason(run_id, run.grant_digest)
            return reason or ("grant_expired" if not_after is not None and now >= not_after else None)

        if reason := stop():
            raise Denied(reason)
        if not self._independence:
            return self._backend.run(spec, stop), None
        notes, base = self._look(checked, folder, scopes, spec, stop)
        if base is not None:  # Both runs share what was granted.
            wall, cpu = spec.limits.wall_seconds, spec.limits.cpu_seconds
            # What nobody measured counts with all that it could have used.
            wall -= wall / 2 if base.wall_ms is None else base.wall_ms / 1000
            cpu -= cpu / 2 if base.cpu_ms is None else base.cpu_ms / 1000
            left = replace(spec.limits, wall_seconds=max(wall, 0.01), cpu_seconds=max(cpu, 0.01))
            spec = replace(spec, limits=left)
            if reason := stop():
                raise Denied(reason)
        result = self._backend.run(spec, stop)
        verdict = self._independent(checked, notes, base, result, scopes, spec.limits.storage_bytes)
        return (result if base is None else _both(base, result)), verdict

    def _stop_reason(self, run_id: str, grant_digest: str) -> str | None:
        if self.journal.cancelled(run_id):
            return "run_cancelled"
        return self._ledger.still_authorized(grant_digest)

    def _spec(
        self,
        run_id: str,
        checked: Checked,
        folder: Path,
        scopes: tuple[str, ...],
        files: Mapping[str, bytes],
        limits: GuestLimits,
    ) -> GuestSpec:
        materialize(self._source, scopes, files, folder / "work", limits.storage_bytes)
        inputs = folder / "in"
        inputs.mkdir(mode=0o755)
        (inputs / "tests.json").write_text(json.dumps(list(checked.manifest.test_ids)), "utf-8")
        harness = HARNESSES[checked.command.harness]
        shutil.copyfile(harness, inputs / harness.name)
        return GuestSpec(
            run_id=run_id,
            image=checked.root,
            work=folder / "work",
            inputs=inputs,
            argv=checked.command.argv,
            env=dict(checked.command.env),
            limits=limits,
        )

    def _look(
        self, checked: Checked, folder: Path, scopes: tuple[str, ...], spec: GuestSpec, stop: StopReason
    ) -> tuple[Notes | None, GuestResult | None]:
        """What decides the tests on the base commit. No file of the candidate is in this guest."""
        name = f"/in/{HARNESSES[checked.command.harness].name}"
        if checked.command.harness not in SUPPORTED or name not in spec.argv:
            return None, None
        run = checked.run
        known = digest(
            {
                "base_sha": run.grant.base_sha,
                "scopes": list(scopes),
                "command": run.ticket["command_digest"],
                "tests": run.ticket["test_manifest_digest"],
                "image": checked.image.digest,
                "fingerprint": checked.seen,
                "harness": sha256_hex(HARNESSES[checked.command.harness].read_bytes()),
                "recorder": sha256_hex(RECORDER.read_bytes()),
            }
        )
        if known in self._notes:
            return self._notes[known], None
        base = folder / "base"
        base.mkdir(mode=0o711)
        base.chmod(0o711)
        limits = replace(
            spec.limits,
            wall_seconds=spec.limits.wall_seconds / 2,
            cpu_seconds=spec.limits.cpu_seconds / 2,
            artifact_bytes=_NOTES_BYTES,
            artifact_files=1,
        )
        looking = self._spec(spec.run_id, checked, base, scopes, {}, limits)
        shutil.copyfile(RECORDER, looking.inputs / RECORDER.name)
        place = looking.argv.index(name)
        argv = (*looking.argv[:place], f"/in/{RECORDER.name}", *looking.argv[place:])
        result = self._backend.run(replace(looking, argv=argv), stop)
        if result.state != "exited" and result.state not in _PASSED_LIMITS:
            raise Denied(result.state)  # Somebody stopped the run, or its grant ended.
        shutil.rmtree(base)
        whole = result.state == "exited" and result.exit_code == 0
        notes = Notes.parse(result.artifacts.get(SETUP, b""), checked.manifest.test_ids) if whole else None
        if notes is not None:
            if len(self._notes) >= _KEPT_NOTES:
                del self._notes[next(iter(self._notes))]
            self._notes[known] = notes
        return notes, result

    def _independent(
        self,
        checked: Checked,
        notes: Notes | None,
        base: GuestResult | None,
        result: GuestResult,
        scopes: tuple[str, ...],
        storage: int,
    ) -> RunIndependence:
        run, harness = checked.run, checked.command.harness
        files = [item.path for item in checked.manifest.protected if item.path.endswith(".py")]
        tree = {item.path: item.data for item in self._source.tree(scopes, storage)}
        found = judge(harness, notes, files, run.files, tree)
        verdict, codes = found.verdict, set(found.codes)
        held = {} if notes is None else notes.tests
        outcomes = _outcomes(checked.manifest.test_ids, result)
        changed = any(
            (item["outcome"] == "not_run" and held.get(item["test_id"], "not_run") != "not_run")
            or (item["outcome"] == "skipped" and held.get(item["test_id"]) in ("passed", "failed"))
            for item in outcomes
        )
        if result.state == "exited" and changed:
            codes.add("discovery_changed")
            verdict = "not_independent"
        certified = self.boundary is Boundary.CERTIFIED_VM
        return RunIndependence(
            verdict=verdict,
            codes=tuple(sorted(codes)),
            harness=harness,
            harness_sha256=sha256_hex(HARNESSES[harness].read_bytes()),
            recorder_sha256=sha256_hex(RECORDER.read_bytes()),
            base_sha=run.grant.base_sha,
            candidate_digest=run.ticket["candidate_digest"],
            test_manifest_digest=run.ticket["test_manifest_digest"],
            command_digest=run.ticket["command_digest"],
            image_digest=checked.image.digest,
            setup=identify(found.setup, tree),
            under_test=found.under_test,
            base_tests=tuple(BaseOutcome(test_id=name, outcome=cast(Outcome, held[name])) for name in sorted(held)),
            base_run_ms=None if base is None else base.wall_ms,
            integration=Integration.INTEGRATED if certified else Integration.MOCK,
        )

    def _record(
        self,
        run_id: str,
        key: RunKey,
        checked: Checked,
        result: GuestResult,
        proven: frozenset[str],
        started: int,
        verdict: RunIndependence | None,
    ) -> RunRecord:
        for name, content in result.artifacts.items():
            path_key(name)
            if has_secret(content):
                raise Denied("secret_material_detected")
        withheld = has_secret(result.log)
        ticket = checked.run.ticket
        receipt = self._receipt(run_id, key.request_digest, result.state, None, started=started)
        receipt |= {
            "ticket_sha256": sha256_hex(ticket["ticket_id"].encode()),
            "grant_digest": checked.run.grant_digest,
            "candidate": checked.run.manifest,
            "candidate_digest": ticket["candidate_digest"],
            "test_manifest_digest": ticket["test_manifest_digest"],
            "reviewer": ticket["reviewer"],
            "command": ticket["command"],
            "command_digest": ticket["command_digest"],
            "harness": checked.command.harness,
            "image_digest": checked.image.digest,
            "image_contract_digest": None if checked.image.contract is None else checked.image.contract.digest(),
            "guarantees_proven": sorted(proven),
            "exit_code": result.exit_code,
            "tests": _outcomes(checked.manifest.test_ids, result),
            "tests_reported_by": "guest",
            "log": {
                "sha256": sha256_hex(result.log),
                "bytes": len(result.log),
                "truncated": result.log_truncated,
                "withheld": withheld,
            },
            "artifacts": [
                {"path": name, "sha256": sha256_hex(content), "bytes": len(content)}
                for name, content in sorted(result.artifacts.items())
            ],
            "usage": {
                "wall_ms": result.wall_ms,
                "cpu_ms": result.cpu_ms,
                "peak_memory_bytes": result.peak_memory_bytes,
            },
        }
        if verdict is not None and result.state == "exited":
            receipt["independence"] = verdict.to_wire()
        return RunRecord(receipt, b"" if withheld else result.log, dict(result.artifacts))

    def _receipt(
        self, run_id: str, request_digest: str, state: str, reason: str | None, *, started: int | None = None
    ) -> dict[str, Any]:
        now = self._clock()
        return {
            "contract": RECEIPT,
            "run_id": run_id,
            "request_digest": request_digest,
            "state": state,
            "reason": reason,
            "backend": self._backend.name,
            "boundary": self._backend.boundary.name.lower(),
            "synthetic": self._synthetic,
            "started_at": None if started is None else _stamp(started),
            "finished_at": _stamp(now if started is None else max(started, now)),
            "tests": [],
        }


def _stamp(moment: int) -> str:
    return format_timestamp(datetime.fromtimestamp(moment, UTC))


def _both(base: GuestResult, result: GuestResult) -> GuestResult:
    """What the two guests used together. A part that nobody measured leaves the sum unknown."""

    def sum_of(one: int | None, other: int | None) -> int | None:
        return None if one is None or other is None else one + other

    peaks = (base.peak_memory_bytes, result.peak_memory_bytes)
    return replace(
        result,
        wall_ms=sum_of(base.wall_ms, result.wall_ms),
        cpu_ms=sum_of(base.cpu_ms, result.cpu_ms),
        peak_memory_bytes=None if None in peaks else max(peak or 0 for peak in peaks),
    )


def _outcomes(test_ids: Sequence[str], result: GuestResult) -> list[dict[str, str]]:
    """The guest's own report, believed only if it is complete, well formed and agrees with the exit code."""
    allowed = {"passed", "failed", "skipped", "not_run"}
    try:
        claimed = strict_loads(result.artifacts.get(REPORT, b""))
    except ContractError:
        claimed = None
    if (
        result.state != "exited"
        or result.exit_code not in (0, 1)  # A harness that failed did not write the report that is there.
        or not isinstance(claimed, dict)
        or set(claimed) != set(test_ids)
        or not all(value in allowed for value in claimed.values() if isinstance(value, str))
        or not all(isinstance(value, str) for value in claimed.values())
        or (result.exit_code == 0) != (set(claimed.values()) <= {"passed", "skipped"})
    ):
        claimed = dict.fromkeys(test_ids, "not_run")
    return [{"test_id": test_id, "outcome": claimed[test_id]} for test_id in test_ids]


def receipt_digest(receipt: dict[str, Any]) -> str:
    return digest(receipt)

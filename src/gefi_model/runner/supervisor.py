"""Runs one approved candidate in a disposable guest and writes the receipt outside it.

Order matters. The boundary is checked before a ticket is spent, and the ticket, image, tests and files are checked
before anything starts. Whatever happens next, the guest is gone and its folder removed before a receipt is written.
"""

from __future__ import annotations

import json
import shutil
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gefi_model.canonical import digest, sha256_hex, strict_loads
from gefi_model.contracts import ResourceBudget, TestOutcome, format_timestamp
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied, has_secret, path_key
from gefi_model.policy.ledger import Ledger, RedeemedRun
from gefi_model.policy.source import Source
from gefi_model.ports import TestManifest
from gefi_model.runner.boundary import GUARANTEES, Backend, Boundary, GuestLimits, GuestResult, GuestSpec
from gefi_model.runner.catalogue import HARNESSES, Catalogue, Command
from gefi_model.runner.dependencies import LOCKS, check_locks
from gefi_model.runner.evidence import RECEIPT, REPORT
from gefi_model.runner.images import Image, ImageRegistry, fingerprint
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
    ) -> None:
        """`synthetic_fixtures` accepts a weaker boundary, and then only images registered as synthetic.

        Set it only when the source, the tests and the patch are all invented for a test. `scratch` must be reachable
        by an unprivileged user, because the guest runs as one.
        """
        self._ledger, self._source, self._catalogue, self._images = ledger, source, catalogue, images
        self._backend, self._scratch, self._clock, self._synthetic = backend, scratch, clock, synthetic_fixtures
        self.journal = Journal(state)
        self._proven: frozenset[str] | None = None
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

    def _discard(self, run_id: str) -> None:
        folder = self._folder(run_id)
        if folder.exists():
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

    def run(self, key: RunKey, ticket_id: str, manifest: bytes, budget: ResourceBudget | None = None) -> RunRecord:
        """One attempt. Always returns a receipt; a refusal before the start is a receipt too."""
        with _at_work(key.request_digest):
            return self._run(key, ticket_id, manifest, budget)

    def _run(self, key: RunKey, ticket_id: str, manifest: bytes, budget: ResourceBudget | None) -> RunRecord:
        run_id, earlier = self.journal.begin(key)
        if earlier is not None:
            return RunRecord(earlier)
        started = self._clock()
        record: RunRecord | None = None
        try:
            try:
                if self.journal.cancelled(run_id):  # before a ticket is spent
                    raise Denied("run_cancelled")
                proven = self.check_boundary()
                run = self._ledger.redeem_ticket(ticket_id, command_digest=self._catalogue.digest)
                checked = self._check(run, manifest)
                result = self._execute(run_id, checked, budget or run.grant.budget)
                if fingerprint(checked.root) != checked.seen:
                    raise Denied("image_not_approved")  # Nobody knows which bytes the guest had.
                record = self._record(run_id, key, checked, result, proven, started)
            except Denied as error:
                record = RunRecord(self._receipt(run_id, key.request_digest, "refused", error.code, started=started))
        finally:
            self._discard(run_id)
            if record is None:  # Something unforeseen was raised. The run still gets an end.
                interrupted = self._receipt(run_id, key.request_digest, "refused", "run_interrupted", started=started)
                self.journal.finish(run_id, interrupted)
            else:
                self.journal.finish(run_id, record.receipt)
        return record

    def _check(self, run: RedeemedRun, manifest: bytes) -> Checked:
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

    def _execute(self, run_id: str, checked: Checked, budget: ResourceBudget) -> GuestResult:
        run, granted = checked.run, checked.run.grant.budget
        folder = self._folder(run_id)
        folder.mkdir(mode=0o711)
        folder.chmod(0o711)
        scopes = tuple(
            sorted({*run.grant.read_paths, *run.grant.write_paths, *(p.path for p in checked.manifest.protected)})
        )
        storage = min(budget.disk_mb, granted.disk_mb) * _MIB
        materialize(self._source, scopes, run.files, folder / "work", max(storage, _MIB))
        inputs = folder / "in"
        inputs.mkdir(mode=0o755)
        (inputs / "tests.json").write_text(json.dumps(list(checked.manifest.test_ids)), "utf-8")
        command = checked.command
        harness = HARNESSES[command.harness]
        shutil.copyfile(harness, inputs / harness.name)
        spec = GuestSpec(
            run_id=run_id,
            image=checked.root,
            work=folder / "work",
            inputs=inputs,
            argv=command.argv,
            env=dict(command.env),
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
            if self.journal.cancelled(run_id):
                return "run_cancelled"
            return self._ledger.still_authorized(run.grant_digest)

        if reason := stop():
            raise Denied(reason)
        return self._backend.run(spec, stop)

    def _record(
        self, run_id: str, key: RunKey, checked: Checked, result: GuestResult, proven: frozenset[str], started: int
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
        return RunRecord(receipt, b"" if withheld else result.log, dict(result.artifacts))

    def _receipt(
        self, run_id: str, request_digest: str, state: str, reason: str | None, *, started: int | None = None
    ) -> dict[str, Any]:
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
            "finished_at": _stamp(self._clock()),
            "tests": [],
        }


def _stamp(moment: int) -> str:
    return format_timestamp(datetime.fromtimestamp(moment, UTC))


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

"""Prototype interface to a runner in a virtual machine. No real launcher exists, so no machine has ever run here.

It fixes what a machine has to be before anybody writes a launcher: a declared contract, a qualification record that a
reviewer signed for that contract on that host, a look at the real machine before each use, and an end that is checked.

The strongest boundary it reports is `UNCERTIFIED_VM`. A record lets the backend start; it does not certify it, and the
supervisor runs only synthetic fixtures below `CERTIFIED_VM`. Raising that is a reviewed change to this code.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Protocol, Self

from pydantic import Field, model_validator

from gefi_model.contracts import Contract
from gefi_model.contracts.common import Digest, Identifier, Model, Positive, ShortText, Timestamp
from gefi_model.policy.common import Denied, path_key
from gefi_model.policy.grants import parse_as
from gefi_model.policy.ledger import seconds
from gefi_model.policy.signing import Keyring
from gefi_model.runner import proofs
from gefi_model.runner.boundary import GUARANTEES, Boundary, GuestLimits, GuestResult, GuestSpec, StopReason

MAX_RECORD_SECONDS = 90 * 86_400
_MIB = 1024 * 1024


class SharedFolder(Model):
    name: Literal["image", "work", "in"]
    read_only: Literal[True]


class MachineContract(Contract):
    """What the machine is. Most fields have one value, because no other one is acceptable."""

    CONTRACT: ClassVar[str] = "gefi.model.machine-contract.v1"
    contract: Literal["gefi.model.machine-contract.v1"] = "gefi.model.machine-contract.v1"

    product: Identifier
    product_version: Identifier
    architecture: Literal["arm64", "amd64"]
    kernel_digest: Digest
    kernel_arguments: Annotated[tuple[ShortText, ...], Field(max_length=64)] = Field(
        description="In order. They choose the first program and the root disk, so they belong to what was reviewed."
    )
    initial_ramdisk_digest: Digest | None
    root_disk_digest: Digest
    root_disk_read_only: Literal[True]
    network_devices: Annotated[int, Field(ge=0, le=0)] = Field(
        description="No device at all, and not a device that is configured to be idle."
    )
    shared_folders: Annotated[tuple[SharedFolder, ...], Field(max_length=3)]
    vsock: Literal["absent", "control_only"] = Field(
        description="`control_only` is one port, opened by the host, that the command under test cannot reach."
    )
    one_machine_per_run: Literal[True]
    memory_mb: Annotated[int, Field(ge=128, le=65_536)]
    processors: Annotated[int, Field(ge=1, le=64)]
    scratch_mb: Annotated[int, Field(ge=1, le=65_536)]


class MachineQualification(Contract):
    """A reviewer's decision about one machine contract on one host. It travels in a signed envelope."""

    CONTRACT: ClassVar[str] = "gefi.model.machine-qualification.v1"
    contract: Literal["gefi.model.machine-qualification.v1"] = "gefi.model.machine-qualification.v1"

    machine_digest: Digest
    host_id: Identifier
    launcher: Identifier
    launcher_digest: Digest = Field(description="Of the launcher program that was reviewed.")
    evidence: Mapping[str, Digest] = Field(description="For every guarantee, the digest of the evidence for it.")
    built_by: Identifier
    decision: Literal["accepted", "rejected"]
    runs: Positive = Field(description="How many teardown runs the reviewer saw. One shows little.")
    issued_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if set(self.evidence) != set(GUARANTEES):
            raise ValueError("every guarantee needs evidence, and nothing else is one")
        if not 0 < seconds(self.expires_at) - seconds(self.issued_at) <= MAX_RECORD_SECONDS:
            raise ValueError("a record is valid for 90 days at most")
        return self


@dataclass(frozen=True)
class Observed:
    """What the launcher reads from the machine that it is about to use, and not from its configuration."""

    kernel_digest: str
    kernel_arguments: tuple[str, ...]
    initial_ramdisk_digest: str | None
    root_disk_digest: str
    root_disk_read_only: bool
    network_devices: int
    shared_folders: Mapping[str, bool]  # name -> read-only
    vsock: str
    memory_mb: int
    processors: int
    scratch_mb: int


class Launcher(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def program_digest(self) -> str:
        """SHA-256 of the program that starts machines, as it is on disk now."""
        ...

    @property
    def synthetic(self) -> bool:
        """True when no machine is started. The results are then invented, and the backend says so."""
        ...

    def create(self, run_id: str, machine: MachineContract) -> Observed:
        """Create a stopped machine and read back what it is. Nothing of the run is given to it yet."""
        ...

    def start(self, run_id: str, spec: GuestSpec, stop: StopReason) -> GuestResult: ...

    def destroy(self, run_id: str) -> None:
        """End the machine and delete its disk and its folders. Repeating it is no error."""
        ...

    def exists(self, run_id: str) -> bool:
        """Ask the host, not the launcher's memory."""
        ...


class MachineBackend:
    def __init__(
        self,
        *,
        machine: MachineContract,
        record: object | None,
        keyring: Keyring,
        launcher: Launcher,
        host_id: str,
        clock: Callable[[], int],
        probe_image: Path,
        probe_python: str,
    ) -> None:
        """`record` is a signed `MachineQualification`, or None. Without a valid one nothing starts."""
        self._machine, self._record, self._keyring, self._launcher = machine, record, keyring, launcher
        self._host, self._clock, self._image, self._python = host_id, clock, probe_image, probe_python

    @property
    def name(self) -> str:
        return f"machine-prototype:{self._launcher.name}"

    @property
    def boundary(self) -> Boundary:
        return Boundary.UNCERTIFIED_VM if self._launcher.synthetic is False else Boundary.TEST_DOUBLE

    def _qualified(self) -> None:
        """Read again before every start, because a record ends and a program can be replaced."""
        if self._record is None:
            raise Denied("machine_not_qualified")
        reviewer, body = self._keyring.verify(self._record, "reviewer")
        record = parse_as(MachineQualification, body, "machine_not_qualified")
        if (
            record.decision != "accepted"
            or record.machine_digest != self._machine.digest()
            or (record.host_id, record.launcher) != (self._host, self._launcher.name)
            or record.launcher_digest != self._launcher.program_digest
            or record.built_by.casefold() == reviewer.casefold()
            or not seconds(record.issued_at) <= self._clock() < seconds(record.expires_at)
        ):
            raise Denied("machine_not_qualified")

    def _expected(self) -> Observed:
        machine = self._machine
        return Observed(
            kernel_digest=machine.kernel_digest,
            kernel_arguments=machine.kernel_arguments,
            initial_ramdisk_digest=machine.initial_ramdisk_digest,
            root_disk_digest=machine.root_disk_digest,
            root_disk_read_only=True,
            network_devices=0,
            shared_folders={folder.name: True for folder in machine.shared_folders},
            vsock=machine.vsock,
            memory_mb=machine.memory_mb,
            processors=machine.processors,
            scratch_mb=machine.scratch_mb,
        )

    def reap(self, run_id: str) -> None:
        self._launcher.destroy(run_id)
        if self._launcher.exists(run_id):
            raise Denied("containment_unproven")

    def run(self, spec: GuestSpec, stop: StopReason) -> GuestResult:
        self._qualified()
        limits = spec.limits
        if (
            limits.memory_bytes > self._machine.memory_mb * _MIB
            or limits.storage_bytes > self._machine.scratch_mb * _MIB
        ):
            raise Denied("count_out_of_range")
        try:
            if self._launcher.exists(spec.run_id):
                raise Denied("containment_unproven")  # One machine per run, and never one that was used before.
            if self._launcher.create(spec.run_id, self._machine) != self._expected():
                raise Denied("machine_mismatch")
            if reason := stop():
                raise Denied(reason)
            result = self._launcher.start(spec.run_id, spec, stop)
        finally:
            self.reap(spec.run_id)
        return _bounded(result, limits)

    def prove(self) -> frozenset[str]:
        """The same attempts as in the shared-kernel prototype, made inside a machine of this contract."""
        self._qualified()
        if self.boundary == Boundary.TEST_DOUBLE:
            return frozenset()  # An invented machine shows nothing about a real one.
        with tempfile.TemporaryDirectory(prefix="gefi-machine-proof-", dir="/tmp") as folder:
            base = Path(folder)
            base.chmod(0o711)
            with proofs.targets(base) as described:
                outside = proofs.outside(described)
                jobs = {"escapes": proofs.ESCAPES, **proofs.EXHAUSTIONS}
                results = {name: self._probe(base, described, name, program) for name, program in jobs.items()}
        return frozenset(proofs.judge(results, outside)) & frozenset(GUARANTEES)

    def _probe(self, base: Path, described: dict[str, object], name: str, program: str) -> GuestResult:
        work, inputs = base / name, base / f"{name}-in"
        for path in (work, inputs):
            path.mkdir()
            path.chmod(0o777)  # so that only the machine's read-only share can refuse a write
        (work / "probe.py").write_text(program)
        (inputs / "targets.json").write_text(json.dumps(described))
        argv = (self._python, "-I", "-B", "/work/probe.py")
        run_id = "proof" + os.urandom(8).hex()
        spec = GuestSpec(run_id, self._image, work, inputs, argv, {"PATH": "/usr/bin"}, proofs.LIMITS[name])
        return self.run(spec, lambda: None)


def _bounded(result: GuestResult, limits: GuestLimits) -> GuestResult:
    """The host applies the output limits again. A launcher may only add to them, not replace them."""
    kept: dict[str, Any] = {"log": result.log[: limits.output_bytes]}
    if len(result.log) > limits.output_bytes:
        kept |= {"log_truncated": True, "state": "output_exceeded"}
    if (
        len(result.artifacts) > limits.artifact_files
        or sum(map(len, result.artifacts.values())) > limits.artifact_bytes
    ):
        kept |= {"state": "artifact_limit_exceeded"}
    for name in result.artifacts:
        path_key(name)
    bounded = replace(result, **kept)
    return bounded if bounded.state == "exited" else replace(bounded, exit_code=None, artifacts={})

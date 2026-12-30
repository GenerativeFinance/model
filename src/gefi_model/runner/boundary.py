"""What a backend must offer, and how strong its boundary is.

A backend does not state that it contains a process: it proves each guarantee by trying to break it on this host. A
missing proof blocks execution. There is no fallback to running on the host.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Protocol

from gefi_model.policy.common import Denied


class Boundary(IntEnum):
    """Ordered by strength. Only a certified virtual machine may run untrusted product code."""

    TEST_DOUBLE = 0  # nothing runs; answers are invented
    SHARED_KERNEL = 1  # real Linux containment, but a kernel fault escapes it
    UNCERTIFIED_VM = 2  # own kernel, but nobody independent has accepted the product and the host
    CERTIFIED_VM = 3  # own kernel, reviewed by someone else on the intended host


GUARANTEES = (
    "no_network",
    "no_host_files",
    "no_host_sockets",
    "no_host_processes",
    "no_host_environment",
    "no_devices",
    "no_new_privileges",
    "non_root",
    "read_only_inputs",
    "cpu_limit",
    "memory_limit",
    "process_limit",
    "storage_limit",
    "wall_limit",
    "output_limit",
)

ENDED = {
    "wall_exceeded", "cpu_exceeded", "memory_exceeded", "output_exceeded", "artifact_kind_forbidden",
    "artifact_limit_exceeded", "run_cancelled", "emergency_halt", "grant_revoked", "grant_expired",
    "grant_stale_epoch", "clock_moved_backwards", "research_use_denied", "research_authority_unavailable",
}  # fmt: skip
"""How a run that started can end, besides `exited`."""
SLACK_MS = 2000  # a limit is polled, so a run may pass it a little before it is stopped

StopReason = Callable[[], str | None]


class CleanupIncomplete(Denied):
    """The run may still hold resources. Leave its journal open for recovery."""

    def __init__(self) -> None:
        super().__init__("containment_unproven")


@dataclass(frozen=True)
class GuestLimits:
    wall_seconds: float
    cpu_seconds: float
    memory_bytes: int
    processes: int
    storage_bytes: int
    output_bytes: int
    artifact_bytes: int
    artifact_files: int


@dataclass(frozen=True)
class GuestSpec:
    """`work` appears at /work and `inputs` at /in, both read-only. /tmp and /out are private and disappear."""

    run_id: str
    image: Path
    work: Path
    inputs: Path
    argv: tuple[str, ...]
    env: dict[str, str]
    limits: GuestLimits


@dataclass(frozen=True)
class GuestResult:
    """`state` is `exited`, a limit such as `wall_exceeded`, or the denial code that stopped the run."""

    state: str
    exit_code: int | None
    log: bytes = b""
    log_truncated: bool = False
    artifacts: dict[str, bytes] = field(default_factory=dict)
    wall_ms: int | None = None
    cpu_ms: int | None = None
    peak_memory_bytes: int | None = None


class Backend(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def boundary(self) -> Boundary: ...

    def prove(self) -> frozenset[str]:
        """Guarantees demonstrated on this host now. Raises `isolation_unavailable` if nothing can start."""
        ...

    def run(self, spec: GuestSpec, stop: StopReason) -> GuestResult:
        """Run to an end state with everything the guest started gone. `stop` is polled and names a reason to stop."""
        ...

    def reap(self, run_id: str) -> None:
        """Remove anything a crashed supervisor left behind for this run."""
        ...


class TestDouble:
    """Runs nothing. `answer` invents the result. For interface and failure-path tests only."""

    __test__ = False  # not a pytest class
    name = "test-double"
    boundary = Boundary.TEST_DOUBLE

    def __init__(self, answer: Callable[[GuestSpec, StopReason], GuestResult]) -> None:
        self._answer = answer
        self.reaped: list[str] = []

    def prove(self) -> frozenset[str]:
        return frozenset()

    def run(self, spec: GuestSpec, stop: StopReason) -> GuestResult:
        return self._answer(spec, stop)

    def reap(self, run_id: str) -> None:
        self.reaped.append(run_id)


class AppleVirtualMachine:
    """Placeholder for the intended boundary on Apple Silicon. It always refuses.

    No virtual machine product, image or host has been qualified, so there is nothing safe to start. policy/runner.md
    lists the evidence that has to exist before this class may run anything.
    """

    name = "apple-silicon-vm"
    boundary = Boundary.CERTIFIED_VM

    def prove(self) -> frozenset[str]:
        raise Denied("isolation_unavailable")

    def run(self, spec: GuestSpec, stop: StopReason) -> GuestResult:
        raise Denied("isolation_unavailable")

    def reap(self, run_id: str) -> None:
        """Nothing was ever started."""

"""The interface to a virtual machine, with a launcher that starts nothing.

No machine has run. This host has no hypervisor, and no launcher for a real one exists. What passes here shows only that
the backend refuses, compares and cleans up as it says.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from isolation.bench import FIXED, TEST_ID, Bench
from isolation.world import KEYS, NOW, Json, stamp

from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.policy.common import Denied
from gefi_model.policy.signing import Keyring, sign
from gefi_model.runner import machine as module
from gefi_model.runner import proofs
from gefi_model.runner.boundary import (
    GUARANTEES,
    Boundary,
    CleanupIncomplete,
    GuestLimits,
    GuestResult,
    GuestSpec,
    StopReason,
)
from gefi_model.runner.images import MOUNT_POINTS
from gefi_model.runner.machine import MachineBackend, MachineContract, MachineQualification, Observed

A, B, C = (letter * 64 for letter in "abc")
MACHINE: Json = {
    "contract": "gefi.model.machine-contract.v1",
    "product": "synthetic-vm",
    "product_version": "0",
    "architecture": "arm64",
    "kernel_digest": A,
    "kernel_arguments": ["root=/dev/vda", "ro"],
    "initial_ramdisk_digest": None,
    "root_disk_digest": B,
    "root_disk_read_only": True,
    "network_devices": 0,
    "shared_folders": [{"name": name, "read_only": True} for name in ("image", "work", "in")],
    "vsock": "control_only",
    "one_machine_per_run": True,
    "memory_mb": 512,
    "processors": 2,
    "scratch_mb": 64,
}
SEEN = Observed(
    A,
    ("root=/dev/vda", "ro"),
    None,
    B,
    True,
    0,
    dict.fromkeys(("image", "work", "in"), True),
    "control_only",
    512,
    2,
    64,
)


def machine(**changes: Any) -> MachineContract:
    return MachineContract.model_validate_json(json.dumps(MACHINE | changes))


RECORD: Json = {
    "contract": "gefi.model.machine-qualification.v1",
    "machine_digest": machine().digest(),
    "host_id": "host-1",
    "launcher": "synthetic",
    "launcher_digest": C,
    "evidence": {name: digest(name) for name in GUARANTEES},
    "built_by": "builder-1",
    "decision": "accepted",
    "runs": 10,
    "issued_at": stamp(NOW - 10),
    "expires_at": stamp(NOW + 3600),
}


def signed(key: str = "k-reviewer", **changes: Any) -> Json:
    return sign(key, KEYS[key], RECORD | changes)


class SyntheticLauncher:
    """Starts no machine. It keeps a list of names and gives the answers that a test chose."""

    name = "synthetic"

    def __init__(self) -> None:
        self.program_digest, self.synthetic = C, True
        self.observed = SEEN
        self.answer: Callable[[GuestSpec, StopReason], GuestResult] = lambda spec, stop: GuestResult("exited", 0)
        self.held: set[str] = set()
        self.log: list[str] = []
        self.stuck = False

    def create(self, run_id: str, machine: MachineContract) -> Observed:
        self.log.append("create")
        self.held.add(run_id)
        return self.observed

    def start(self, run_id: str, spec: GuestSpec, stop: StopReason) -> GuestResult:
        self.log.append("start")
        return self.answer(spec, stop)

    def destroy(self, run_id: str) -> None:
        self.log.append("destroy")
        if not self.stuck:
            self.held.discard(run_id)

    def exists(self, run_id: str) -> bool:
        return run_id in self.held

    def machines(self) -> list[str]:
        return sorted(self.held)


@pytest.fixture
def launcher() -> SyntheticLauncher:
    return SyntheticLauncher()


def backend(launcher: SyntheticLauncher, record: object | None = None, **changes: Any) -> MachineBackend:
    values: dict[str, Any] = {
        "machine": machine(), "record": record, "keyring": Keyring(KEYS), "launcher": launcher, "host_id": "host-1",
        "clock": lambda: NOW, "probe_image": Path("/image"), "probe_python": "/usr/bin/python3",
    }  # fmt: skip
    return MachineBackend(**values | changes)


LIMITS = GuestLimits(10, 5, 2**28, 16, 2**23, 100, 100, 2)
SPEC = GuestSpec("run1", Path("/image"), Path("/w"), Path("/i"), ("/x",), {}, LIMITS)


def refused(code: str, call: Callable[..., Any], *args: Any) -> None:
    with pytest.raises(Denied) as caught:
        call(*args)
    assert caught.value.code == code


@pytest.mark.parametrize(
    "changes",
    [
        {"network_devices": 1},
        {"network_devices": False},
        {"root_disk_read_only": False},
        {"shared_folders": [{"name": "work", "read_only": False}]},
        {"shared_folders": [{"name": "home", "read_only": True}]},
        {"vsock": "open"},
        {"one_machine_per_run": False},
        {"kernel_digest": "latest"},
        {"memory_mb": 0},
        {"extra": 1},
    ],
)
def test_a_machine_with_an_open_door_cannot_be_declared(changes: Json) -> None:
    with pytest.raises(ValueError, match="MachineContract"):
        machine(**changes)


def test_the_strongest_boundary_it_claims_is_uncertified(launcher: SyntheticLauncher) -> None:
    made = backend(launcher, signed())
    assert made.boundary == Boundary.TEST_DOUBLE, "no machine was started, so there is no boundary at all"
    launcher.synthetic = None  # type: ignore[assignment]  # an answer that is not a clear no
    assert made.boundary == Boundary.TEST_DOUBLE
    launcher.synthetic = False
    real = made.boundary
    assert (real, real < Boundary.CERTIFIED_VM) == (Boundary.UNCERTIFIED_VM, True)


BAD_RECORDS: list[tuple[str, Any, str]] = [
    ("none", None, "machine_not_qualified"),
    ("unsigned", RECORD, "signature_invalid"),
    ("signed by an issuer", signed("k-issuer"), "signer_role_denied"),
    ("altered", signed() | {"body": RECORD | {"host_id": "host-2"}}, "signature_invalid"),
    ("rejected", signed(decision="rejected"), "machine_not_qualified"),
    ("another machine", signed(machine_digest=A), "machine_not_qualified"),
    ("another host", signed(host_id="host-2"), "machine_not_qualified"),
    ("another launcher", signed(launcher="other"), "machine_not_qualified"),
    ("another program", signed(launcher_digest=A), "machine_not_qualified"),
    ("own work", signed(built_by="Reviewer-1"), "machine_not_qualified"),
    ("ended", signed(expires_at=stamp(NOW)), "machine_not_qualified"),
    ("not yet", signed(issued_at=stamp(NOW + 1)), "machine_not_qualified"),
    ("too long", signed(expires_at=stamp(NOW + 91 * 86_400)), "machine_not_qualified"),
    ("a guarantee without evidence", signed(evidence={"no_network": A}), "machine_not_qualified"),
    ("a field left out", signed(evidence=None), "machine_not_qualified"),
]


@pytest.mark.parametrize(("record", "code"), [r[1:] for r in BAD_RECORDS], ids=[r[0] for r in BAD_RECORDS])
def test_nothing_starts_without_a_valid_record(launcher: SyntheticLauncher, record: Any, code: str) -> None:
    made = backend(launcher, record)
    refused(code, made.run, SPEC, lambda: None)
    refused(code, made.prove)
    assert launcher.log == []


def test_a_record_is_read_again_before_every_start(launcher: SyntheticLauncher) -> None:
    now = [NOW]
    made = backend(launcher, signed(), clock=lambda: now[0])
    assert made.run(SPEC, lambda: None).state == "exited"
    launcher.program_digest = A
    refused("machine_not_qualified", made.run, SPEC, lambda: None)
    launcher.program_digest, now[0] = C, NOW + 3600
    refused("machine_not_qualified", made.run, SPEC, lambda: None)
    assert launcher.log.count("start") == 1


@pytest.mark.parametrize(
    "change",
    [
        {"kernel_digest": B},
        {"kernel_arguments": ("root=/dev/vda", "rw")},
        {"kernel_arguments": ("ro", "root=/dev/vda")},
        {"initial_ramdisk_digest": A},
        {"root_disk_digest": A},
        {"root_disk_read_only": False},
        {"network_devices": 1},
        {"shared_folders": {**SEEN.shared_folders, "work": False}},
        {"shared_folders": {**SEEN.shared_folders, "home": True}},
        {"vsock": "open"},
        {"memory_mb": 1024},
        {"processors": 4},
        {"scratch_mb": 65},
    ],
)
def test_a_machine_that_differs_from_its_contract_never_starts(launcher: SyntheticLauncher, change: Json) -> None:
    launcher.observed = replace(SEEN, **change)
    refused("machine_mismatch", backend(launcher, signed()).run, SPEC, lambda: None)
    assert (launcher.log, launcher.held) == (["create", "destroy"], set())


def test_what_boots_comes_from_the_contract(launcher: SyntheticLauncher) -> None:
    for change in ({"kernel_arguments": ["ro"]}, {"initial_ramdisk_digest": A}):
        other = machine(**change)
        made = backend(launcher, signed(machine_digest=other.digest()), machine=other)
        launcher.observed = SEEN
        refused("machine_mismatch", made.run, SPEC, lambda: None)
        launcher.observed = replace(
            SEEN, kernel_arguments=other.kernel_arguments, initial_ramdisk_digest=other.initial_ramdisk_digest
        )
        assert made.run(SPEC, lambda: None).state == "exited"


def test_every_end_destroys_the_machine_and_looks_again(launcher: SyntheticLauncher) -> None:
    made = backend(launcher, signed())

    def fail(spec: GuestSpec, stop: StopReason) -> GuestResult:
        raise MemoryError

    refused("emergency_halt", made.run, SPEC, lambda: "emergency_halt")
    assert "start" not in launcher.log
    launcher.answer = fail
    with pytest.raises(MemoryError):
        made.run(SPEC, lambda: None)
    assert launcher.held == set()
    launcher.held.add("run1")
    refused("containment_unproven", made.run, SPEC, lambda: None)  # never a machine that was used before
    assert launcher.held == {"run1"}
    launcher.stuck = True
    refused("containment_unproven", made.run, SPEC, lambda: None)
    refused("containment_unproven", made.reap, "run1")


def test_the_host_limits_what_a_launcher_returns(launcher: SyntheticLauncher) -> None:
    made = backend(launcher, signed())

    def returned(**values: Any) -> GuestResult:
        launcher.answer = lambda spec, stop: GuestResult("exited", 0, **values)
        return made.run(SPEC, lambda: None)

    assert returned(log=b"x" * 100, artifacts={"a": b"1", "b": b"2"}).artifacts == {"a": b"1", "b": b"2"}
    long = returned(log=b"x" * 101, artifacts={"a": b"1"})
    assert (long.state, len(long.log), long.exit_code, long.artifacts) == ("output_exceeded", 100, None, {})
    for artifacts in ({"a": b"1" * 101}, {"a": b"", "b": b"", "c": b""}):
        assert returned(artifacts=artifacts).state == "artifact_limit_exceeded"
    launcher.answer = lambda spec, stop: GuestResult("exited", 0, artifacts={"../a": b""})
    refused("path_malformed", made.run, SPEC, lambda: None)
    for limits in (replace(LIMITS, memory_bytes=2**30), replace(LIMITS, storage_bytes=2**27)):
        refused("count_out_of_range", made.run, replace(SPEC, limits=limits), lambda: None)


@pytest.mark.parametrize(
    ("used", "state"),
    [
        ({"wall_ms": 12_001}, "wall_exceeded"),
        ({"cpu_ms": 7_001}, "cpu_exceeded"),
        ({"peak_memory_bytes": 2**28 + 1}, "memory_exceeded"),
        ({"wall_ms": 12_000, "cpu_ms": 7_000, "peak_memory_bytes": 2**28}, "exited"),
    ],
)
def test_a_launcher_that_lets_a_guest_pass_its_limits_gives_no_result(
    launcher: SyntheticLauncher, used: Json, state: str
) -> None:
    launcher.answer = lambda spec, stop: GuestResult("exited", 0, artifacts={"a": b""}, **used)
    result = backend(launcher, signed()).run(SPEC, lambda: None)
    assert (result.state, len(result.artifacts)) == (state, int(state == "exited"))


def test_the_host_keeps_its_own_time_and_asks_again_at_the_end(
    launcher: SyntheticLauncher, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = backend(launcher, signed())
    launcher.answer = lambda spec, stop: GuestResult("exited", 0, wall_ms=1)
    with monkeypatch.context() as patch:
        clock = iter((100.0, 113.0))
        patch.setattr(module, "monotonic", lambda: next(clock))
        slow = made.run(SPEC, lambda: None)
    assert (slow.state, slow.wall_ms) == ("wall_exceeded", 13_000)
    asked = iter((None, "run_cancelled"))
    assert made.run(SPEC, lambda: next(asked)).state == "run_cancelled", "the launcher did not ask, so the host does"


@pytest.mark.parametrize("answer", [("fine", 0), ("exited", None), ("exited", True), ("exited", 256), ("exited", -9)])
def test_an_answer_that_is_no_result_is_refused(launcher: SyntheticLauncher, answer: Any) -> None:
    launcher.answer = lambda spec, stop: GuestResult(*answer)
    refused("artifact_integrity_failed", backend(launcher, signed()).run, SPEC, lambda: None)
    assert launcher.held == set()


def test_the_machines_of_a_proof_that_was_killed_are_ended_by_the_next(launcher: SyntheticLauncher) -> None:
    """No journal names them. A supervisor that still lives keeps its own."""
    made = backend(launcher, signed())
    folders: list[Path] = []
    bare = f"proof{'f' * 16}{'0' * 16}"

    def incomplete() -> None:
        with module.proof_folder() as living:
            folders.append(living)
            dead = living.with_name(living.name[:-4] + "dead")
            dead.mkdir()
            mine, gone = (f"proof{folder.name[-16:]}{'0' * 16}" for folder in (living, dead))
            launcher.held = {mine, gone, bare, "run1"}
            made.prove()
            assert launcher.held == {mine, bare, "run1"}
            assert (living.exists(), dead.exists()) == (True, False)
            raise CleanupIncomplete()

    refused("containment_unproven", incomplete)
    assert folders[0].is_dir()
    made.prove()
    assert (launcher.held, folders[0].exists()) == ({bare, "run1"}, False)


@pytest.mark.skipif(sys.platform != "linux", reason="the attempts use Linux names")
def test_a_guarantee_counts_only_if_the_attempt_fails_inside(launcher: SyntheticLauncher) -> None:
    contained = dict.fromkeys((f"{prefix}: x" for prefix in proofs._BY_PREFIX), "OSError")
    states = {"cpu": "cpu_exceeded", "wall": "wall_exceeded", "output": "output_exceeded", "memory": "memory_exceeded"}

    def answer(spec: GuestSpec, stop: StopReason) -> GuestResult:
        name = spec.work.name
        logs = {"escapes": json.dumps(contained), "processes": "5", "storage": str(2**20)}
        return GuestResult(states.get(name, "exited"), 0, logs.get(name, "").encode())

    launcher.answer = answer
    made = backend(launcher, signed())
    assert made.prove() == set(), "a launcher that starts nothing proves nothing, whatever it answers"
    launcher.synthetic = False
    assert made.prove() == set(GUARANTEES)
    contained["network: x"] = True  # type: ignore[assignment]
    states["memory"] = "exited"
    assert made.prove() == set(GUARANTEES) - {"no_network", "memory_limit"}
    assert launcher.held == set()


def test_a_supervised_run_on_it_stays_a_mock(launcher: SyntheticLauncher, tmp_path: Path) -> None:
    root = tmp_path / "image"
    for name in MOUNT_POINTS:
        (root / name).mkdir(parents=True)
    report = json.dumps({TEST_ID: "passed"}).encode()
    launcher.answer = lambda spec, stop: GuestResult("exited", 0, artifacts={"tests.json": report})
    made = backend(launcher, signed())
    made.prove = lambda: frozenset()  # type: ignore[method-assign]
    bench = Bench(tmp_path, made, root)
    record = bench.run()
    assert (record.receipt["state"], record.receipt["boundary"]) == ("exited", "test_double")
    assert bench.executor()[0].integration is Integration.MOCK
    launcher.synthetic = False
    bench.restart()
    assert bench.executor()[0].integration is Integration.MOCK
    assert bench.run({"app/calc.py": FIXED}, name="request-2").receipt["reason"] == "containment_unproven"
    bench.synthetic = False
    bench.restart()
    assert bench.run(name="request-3").receipt["reason"] == "evidence_class_insufficient"
    bench.supervisor.close()


def test_a_record_names_one_machine_contract() -> None:
    record = MachineQualification.model_validate_json(json.dumps(RECORD))
    assert record.machine_digest == machine().digest() != machine(memory_mb=1024).digest()

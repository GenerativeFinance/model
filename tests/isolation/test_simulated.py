"""Everything around a virtual machine, with a host that starts none.

What passes here is about the supervisor, the machine backend and the output block. It says nothing about a real
machine, and the last tests make sure that no receipt from here can be used as if it did.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from isolation.bench import FIXED, TEST_ID, Bench
from isolation.test_evidence import run_once
from isolation.test_machine import LIMITS, MACHINE, RECORD, refused
from isolation.world import KEYS, NOW, Json

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import Integration
from gefi_model.policy.signing import Keyring, sign
from gefi_model.runner.boundary import GUARANTEES, Boundary, GuestResult, GuestSpec
from gefi_model.runner.evidence import verify_run
from gefi_model.runner.images import MOUNT_POINTS
from gefi_model.runner.machine import MachineBackend, MachineContract
from gefi_model.runner.simulated import STEPS, Guest, Program, SimulatedHost
from gefi_model.runner.supervisor import RunRecord
from gefi_model.runner.transfer import largest, pack, unpack

KERNEL, DISK = b"synthetic kernel", b"synthetic disk"


def suite(guest: Guest) -> int:
    """Stands in for a harness: the outcome depends on the candidate that the guest sees."""
    wanted = json.loads(guest.read("/in/tests.json"))
    outcome = "passed" if b"round(value)" in guest.read("/work/app/calc.py") else "failed"
    guest.print(b"ran\n")
    guest.write("/out/tests.json", json.dumps(dict.fromkeys(wanted, outcome)).encode())
    return int(outcome == "failed")


@dataclass
class Lab:
    """A bench whose backend is the simulated host. What the next host does wrong can be chosen."""

    folder: Path
    program: Program = suite
    defects: Json = field(default_factory=dict)
    at: Callable[[str, Path], None] = lambda step, folder: None

    def __post_init__(self) -> None:
        (self.folder / "kernel").write_bytes(KERNEL)
        (self.folder / "disk").write_bytes(DISK)
        self.root = self.folder / "image"
        for name in MOUNT_POINTS:
            (self.root / name).mkdir(parents=True)
        self.bench = Bench(self.folder, self.backend(), self.root)

    def host(self) -> SimulatedHost:
        return SimulatedHost(
            self.folder / "machines", kernel=self.folder / "kernel", root_disk=self.folder / "disk",
            program=lambda guest: self.program(guest), defects=self.defects, at=lambda *said: self.at(*said),
        )  # fmt: skip

    def backend(self) -> MachineBackend:
        body = MACHINE | {"kernel_digest": sha256_hex(KERNEL), "root_disk_digest": sha256_hex(DISK)}
        machine, host = MachineContract.model_validate_json(json.dumps(body)), self.host()
        record = RECORD | {
            "machine_digest": machine.digest(), "launcher": host.name, "launcher_digest": host.program_digest,
        }  # fmt: skip
        return MachineBackend(
            machine=machine, record=sign("k-reviewer", KEYS["k-reviewer"], record), keyring=Keyring(KEYS),
            launcher=host, host_id="host-1", clock=lambda: NOW, probe_image=self.root, probe_python="/none",
        )  # fmt: skip

    def run(self, name: str = "request-1", files: dict[str, str] | None = None) -> RunRecord:
        self.bench.supervisor.close()
        self.bench.backend = self.backend()
        self.bench.supervisor = self.bench.supervise()
        record = self.bench.run(files, name=name)
        assert (self.host().machines(), self.bench.left_behind()) == ([], [])
        return record


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    made = Lab(tmp_path)
    yield made
    made.bench.supervisor.close()


def end(record: RunRecord) -> tuple[Any, ...]:
    return record.receipt["state"], record.receipt["reason"], [item["outcome"] for item in record.receipt["tests"]]


def test_a_run_uses_a_fresh_machine_and_a_fresh_tree(lab: Lab) -> None:
    before = lab.bench.repository_state()
    assert end(lab.run()) == ("exited", None, ["passed"])
    assert end(lab.run("request-2", {"app/calc.py": "x = 1\n"})) == ("exited", None, ["failed"])

    def remembers(guest: Guest) -> int:
        with pytest.raises(FileNotFoundError):
            guest.read("/tmp/kept")
        guest.write("/tmp/kept", b"x")
        return suite(guest)

    lab.program = remembers
    for name in ("request-3", "request-4"):
        assert end(lab.run(name)) == ("exited", None, ["passed"])
    assert lab.bench.repository_state() == before


def test_unfinished_machine_cleanup_is_recoverable_before_another_run(lab: Lab) -> None:
    def fail(step: str, _: Path) -> None:
        if step == "machine stopped":
            raise PermissionError("test cleanup interruption")

    lab.at = fail
    refused("containment_unproven", lab.run)
    held = lab.bench.supervisor
    [(run_id, _)] = held.journal.orphans()
    assert lab.host().machines() == [run_id]
    assert held.journal.receipts() == []
    refused("containment_unproven", lambda: lab.bench.run(name="request-2"))
    lab.at = lambda *_: None
    assert lab.bench.restart().recovered == [run_id]
    assert (lab.host().machines(), lab.bench.left_behind()) == ([], [])
    receipt = held.journal.receipt_of(lab.bench.key().request_digest)
    assert receipt is not None
    assert receipt["reason"] == "run_interrupted"


def test_the_guest_sees_its_shares_and_nothing_else(lab: Lab) -> None:
    (lab.folder / "secret").write_text("x")

    def tries(guest: Guest) -> int:
        for path in ("/work/app/calc.py", "/work/new", "/in/tests.json", "/image/x"):
            with pytest.raises(PermissionError):
                guest.write(path, b"x")
        with pytest.raises(PermissionError):
            guest.link("/work/link", "/")
        guest.link("/tmp/link", str(lab.folder))
        for path in ("/tmp/link/secret", str(lab.folder / "secret"), "/work/../../secret", "/", "work/app/calc.py"):
            with pytest.raises(FileNotFoundError):
                guest.read(path)
        with pytest.raises(FileNotFoundError):
            guest.write("/tmp/link/planted", b"x")
        with pytest.raises(OSError, match="unreachable"):
            guest.connect()
        return suite(guest)

    lab.program = tries
    assert end(lab.run()) == ("exited", None, ["passed"])
    assert not (lab.folder / "planted").exists()


def spin(guest: Guest) -> int:
    guest.hang()
    return 0


def _busy(guest: Guest) -> int:
    while True:
        guest.spend(cpu_ms=500)


def _loud(guest: Guest) -> int:
    while True:
        guest.print(b"x" * 1000)


def _swallows(guest: Guest) -> int:
    while True:
        with contextlib.suppress(Exception):  # a guest that ignores what it can
            guest.allocate(2**26)


@pytest.mark.parametrize(
    ("program", "state"),
    [
        (spin, "wall_exceeded"),
        (_busy, "cpu_exceeded"),
        (_loud, "output_exceeded"),
        (_swallows, "memory_exceeded"),
    ],
)
def test_a_limit_ends_the_machine_and_the_result(lab: Lab, program: Program, state: str) -> None:
    seen: list[Guest] = []

    def reports_first(guest: Guest) -> int:
        seen.append(guest)
        suite(guest)
        return program(guest)

    lab.program = reports_first
    record = lab.run()
    assert end(record) == (state, None, ["not_run"])
    assert (record.receipt["exit_code"], record.artifacts) == (None, {})
    (guest,) = seen
    limits = guest.spec.limits
    assert guest.memory <= limits.memory_bytes + 2**26, "stopped by the first step over the limit"
    assert len(guest.log) <= limits.output_bytes + 1000
    assert record.receipt["log"]["bytes"] <= limits.output_bytes


def test_processes_storage_and_files_are_limited_too(lab: Lab) -> None:
    counted: list[int] = []

    def forks(guest: Guest) -> int:
        for _ in range(guest.spec.limits.processes - 1):
            guest.fork()
        with pytest.raises(BlockingIOError):
            guest.fork()
        with pytest.raises(OSError, match="no space"):
            guest.write("/tmp/large", b"x" * (guest.spec.limits.storage_bytes + 1))
        counted.append(guest.processes - guest.spec.limits.processes)
        return suite(guest)

    lab.program = forks
    assert end(lab.run()) == ("exited", None, ["passed"])
    assert counted == [0]

    def many(guest: Guest) -> int:
        for number in range(guest.spec.limits.artifact_files):
            guest.write(f"/out/{number}", b"")
        return suite(guest)

    lab.program = many
    assert end(lab.run("request-2")) == ("refused", "artifact_limit_exceeded", [])


def test_a_guest_that_does_not_end_is_stopped_from_outside(lab: Lab) -> None:
    def cancelled(guest: Guest) -> int:
        lab.bench.supervisor.cancel("request-1")
        return spin(guest)

    lab.program = cancelled
    assert end(lab.run()) == ("run_cancelled", None, ["not_run"])


@pytest.mark.parametrize(
    "defects",
    [
        {"network_devices": 1},
        {"root_disk_read_only": False},
        {"shared_folders": {"image": True, "work": False, "in": True}},
        {"shared_folders": {"image": True, "work": True, "in": True, "home": True}},
        {"vsock": "open"},
        {"kernel_arguments": ["init=/bin/other"]},
        {"memory_mb": 1024},
    ],
)
def test_a_machine_that_was_built_differently_is_never_started(lab: Lab, defects: Json) -> None:
    started: list[str] = []
    lab.defects, lab.at = defects, lambda step, _: started.append(step)
    assert end(lab.run()) == ("refused", "machine_mismatch", [])
    assert "guest started" not in started


@pytest.mark.parametrize("name", ["kernel", "disk"])
def test_another_kernel_or_disk_is_never_started(lab: Lab, name: str) -> None:
    (lab.folder / name).write_bytes(b"another one")
    assert end(lab.run()) == ("refused", "machine_mismatch", [])


@pytest.mark.parametrize("name", ["kernel", "root_disk"])
def test_a_copy_that_differs_from_its_source_is_never_started(lab: Lab, name: str) -> None:
    def spoil(step: str, machine: Path) -> None:
        if step == "disk copied":
            (machine / name).write_bytes(b"x")

    lab.at = spoil
    assert end(lab.run()) == ("refused", "machine_mismatch", [])


# Output that the host cannot trust


def _damage(change: Callable[[bytes], bytes]) -> Callable[[str, Path], None]:
    def at(step: str, machine: Path) -> None:
        if step == "output written":
            (machine / "output").write_bytes(change((machine / "output").read_bytes()))

    return at


OTHER = pack("another-run", 0, b"", {"tests.json": json.dumps({TEST_ID: "passed"}).encode()})
DAMAGE: dict[str, Callable[[bytes], bytes]] = {
    "empty": lambda raw: b"",
    "cut": lambda raw: raw[:-1],
    "cut in half": lambda raw: raw[: len(raw) // 2],
    "padded": lambda raw: raw + b"\0",
    "one bit": lambda raw: raw[:-40] + bytes([raw[-40] ^ 1]) + raw[-39:],
    "of another run": lambda raw: OTHER,
}


@pytest.mark.parametrize("name", DAMAGE)
def test_damaged_output_gives_no_result(lab: Lab, name: str) -> None:
    lab.at = _damage(DAMAGE[name])
    assert end(lab.run()) == ("refused", "artifact_integrity_failed", [])


def test_output_that_is_too_large_is_not_read(lab: Lab) -> None:
    lab.at = _damage(lambda raw: raw + b"\0" * 2**26)
    assert end(lab.run())[:2] == ("refused", "artifact_limit_exceeded")


def _reports(body: object, code: int = 0) -> Program:
    def program(guest: Guest) -> int:
        guest.write("/out/tests.json", json.dumps(body).encode())
        return code

    return program


@pytest.mark.parametrize(
    "program",
    [
        _reports({TEST_ID: "passed"}, 1),
        _reports({TEST_ID: "failed"}, 0),
        _reports({TEST_ID: "passed", "other": "passed"}),
        _reports({"other": "passed"}),
        _reports({TEST_ID: "PASSED"}),
        _reports([TEST_ID]),
        lambda guest: 0,
    ],
)
def test_a_report_that_contradicts_itself_gives_no_outcome(lab: Lab, program: Program) -> None:
    lab.program = program
    assert end(lab.run()) == ("exited", None, ["not_run"])


def test_a_link_in_the_output_is_refused(lab: Lab) -> None:
    def links(guest: Guest) -> int:
        guest.link("/out/passwd", "/etc/passwd")
        return suite(guest)

    lab.program = links
    assert end(lab.run()) == ("refused", "artifact_kind_forbidden", [])


GOOD = pack("run1", 3, b"log", {"b": b"2", "a/c": b""})


def test_the_block_carries_exactly_one_result() -> None:
    assert unpack(GOOD, "run1", LIMITS) == GuestResult("exited", 3, b"log", artifacts={"a/c": b"", "b": b"2"})
    assert len(GOOD) < largest(LIMITS)
    for number in range(len(GOOD)):
        refused("artifact_integrity_failed", unpack, GOOD[:number], "run1", LIMITS)
        refused(
            "artifact_integrity_failed", unpack,
            GOOD[:number] + bytes([GOOD[number] ^ 1]) + GOOD[number + 1 :], "run1", LIMITS,
        )  # fmt: skip
    refused("artifact_integrity_failed", unpack, GOOD, "run2", LIMITS)
    refused("path_malformed", unpack, pack("run1", 0, b"", {"../x": b""}), "run1", LIMITS)
    refused("artifact_limit_exceeded", unpack, pack("run1", 0, b"", dict.fromkeys("abc", b"")), "run1", LIMITS)
    for code in (-1, 256, True, None):
        refused("artifact_integrity_failed", unpack, pack("run1", code, b"", {}), "run1", LIMITS)  # type: ignore[arg-type]


def sealed(header: Json, body: bytes = b"", mark: bytes = b"GEFIOUT1") -> bytes:
    """A block whose seal is right, as a hostile guest would make it."""
    raw = canonical_bytes(header)
    block = mark + len(raw).to_bytes(4, "big") + raw + body
    return block + hashlib.sha256(block).digest()


HEADER: Json = {"run_id": "run1", "exit_code": 0, "log": [1, sha256_hex(b"x")], "artifacts": []}


@pytest.mark.parametrize(
    ("header", "body"),
    [
        (HEADER, b"xy"),
        (HEADER, b""),
        (HEADER | {"log": [-1, sha256_hex(b"")]}, b""),
        (HEADER | {"log": [True, sha256_hex(b"x")]}, b"x"),
        (HEADER | {"log": [1]}, b"x"),
        (HEADER | {"more": 1}, b"x"),
        (HEADER | {"artifacts": [["a", 0, sha256_hex(b"")]] * 2}, b"x"),
        (HEADER | {"artifacts": [["a", 1, sha256_hex(b"y")]]}, b"xz"),
        (HEADER | {"artifacts": 1}, b"x"),
        # A negative length steps back, so that one byte would count twice.
        (HEADER | {"artifacts": [["a", -1, sha256_hex(b"")], ["b", 1, sha256_hex(b"x")]]}, b"x"),
        ({"run_id": "run1"}, b""),
    ],
)
def test_a_wrong_block_with_a_right_seal_is_refused(header: Json, body: bytes) -> None:
    assert unpack(sealed(HEADER, b"x"), "run1", LIMITS).log == b"x"
    refused("artifact_integrity_failed", unpack, sealed(header, body), "run1", LIMITS)
    refused("artifact_integrity_failed", unpack, sealed(HEADER, b"x", b"GEFIOUT2"), "run1", LIMITS)


# Killed and started again


@pytest.mark.parametrize("point", STEPS)
def test_a_host_killed_at_any_step_leaves_no_machine_and_repeats_nothing(lab: Lab, point: str) -> None:
    bench = lab.bench
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    before = bench.repository_state()
    bench.supervisor.close()
    child = os.fork()
    if child == 0:
        try:
            lab.at = lambda step, _: os._exit(9) if step == point else None
            bench.backend = lab.backend()
            bench.supervise().run(bench.key(), ticket, manifest)
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9, "the child never reached the step"
    assert len(lab.host().machines()) == (point != "machine gone")

    steps: list[str] = []
    lab.at = lambda step, _: steps.append(step)
    bench.backend = lab.backend()
    bench.supervisor = bench.supervise()
    (run_id,) = bench.supervisor.recovered
    assert (lab.host().machines(), bench.left_behind()) == ([], [])
    (receipt,) = bench.supervisor.journal.receipts()
    assert (receipt["run_id"], receipt["state"], receipt["reason"], receipt["tests"]) == (
        run_id, "refused", "run_interrupted", [],
    )  # fmt: skip
    assert bench.supervisor.run(bench.key(), ticket, manifest).receipt == receipt
    assert bench.supervisor.run(bench.key("request-2"), ticket, manifest).receipt["reason"] == "ticket_consumed"
    assert "guest started" not in steps
    bench.supervisor.journal.verify()
    assert bench.repository_state() == before


def test_a_recovery_that_is_killed_too_is_finished_by_the_next(lab: Lab) -> None:
    host = lab.host()
    host.create("run1", lab.backend()._machine)
    for point in ("machine stopped", "disk deleted"):
        child = os.fork()
        if child == 0:
            lab.at = lambda step, _, point=point: os._exit(9) if step == point else None  # type: ignore[misc]
            host.destroy("run1")
            os._exit(1)
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9
        assert host.exists("run1"), "until nothing is left, the host says that the machine is there"
    host.destroy("run1")
    host.destroy("run1")
    assert not host.exists("run1")


def test_a_name_leads_to_one_machine_below_the_folder(lab: Lab) -> None:
    host, machine = lab.host(), lab.backend()._machine
    host.create("run1", machine)
    refused("containment_unproven", host.create, "run1", machine)
    for name in ("../image", "a/b", ""):
        refused("path_malformed", host.destroy, name)
        refused("path_malformed", host.exists, name)
    host.destroy("run1")


# What a receipt from here is worth


def test_a_simulated_receipt_is_never_verified_and_never_qualifies(lab: Lab) -> None:
    case = run_once(lab.bench, lab.root)
    receipt, facts = case.record.receipt, case.facts
    found = verify_run(receipt, facts)
    assert found.contradictions == ()
    assert [item.code for item in found.missing] == ["containment_missing"], "every other fact is there and agrees"
    assert (found.verdict, found.qualifies, found.integration) == ("incomplete", False, Integration.MOCK)
    assert (receipt["boundary"], receipt["guarantees_proven"], receipt["synthetic"]) == ("test_double", [], True)
    assert receipt["backend"] == "machine-prototype:simulated-host"
    for forged in (
        {"boundary": "uncertified_vm", "guarantees_proven": sorted(GUARANTEES)},
        {"boundary": "shared_kernel", "guarantees_proven": sorted(GUARANTEES)},
        {"boundary": "certified_vm", "guarantees_proven": sorted(GUARANTEES)},
        {"guarantees_proven": sorted(GUARANTEES)},
    ):
        said = verify_run(receipt | forged, facts)
        assert said.verdict == "contradicted"
        assert {"boundary_overstated", "receipt_not_in_journal"} <= {item.code for item in said.contradictions}


def test_nothing_makes_the_simulated_host_a_boundary(lab: Lab) -> None:
    host = lab.host()
    with pytest.raises(AttributeError):
        host.synthetic = False  # type: ignore[misc, assignment]
    made = lab.backend()
    assert (made.boundary, made.prove()) == (Boundary.TEST_DOUBLE, frozenset())
    assert lab.bench.executor()[0].integration is Integration.MOCK
    lab.bench.synthetic = False
    lab.bench.restart()
    refused("evidence_class_insufficient", lab.bench.supervisor.check_boundary)
    lab.bench.synthetic = True


def test_a_wrong_machine_would_be_noticed_by_the_guest(lab: Lab) -> None:
    """The simulated guest follows the machine that was built. So these tests would see a check that was left out."""
    lab.defects = {"network_devices": 1, "shared_folders": {"image": True, "work": False, "in": True}}
    host, machine = lab.host(), lab.backend()._machine
    work = lab.folder / "shared"
    work.mkdir()

    def reaches(guest: Guest) -> int:
        guest.connect()
        guest.write("/work/planted", b"x")
        return 0

    lab.program = reaches
    host.create("run1", machine)
    spec = GuestSpec("run1", lab.root, work, lab.folder, ("/x",), {}, LIMITS)
    assert host.start("run1", spec, lambda: None).exit_code == 0
    assert (work / "planted").exists()
    host.destroy("run1")

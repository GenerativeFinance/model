"""What the readiness report says, and what the drill of a launcher notices. No machine has been started for this."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from isolation.test_machine import LIMITS
from isolation.test_simulated import Lab
from isolation.world import KEYS, NOW

from gefi_model.policy.signing import Keyring
from gefi_model.runner import namespaces, readiness
from gefi_model.runner.boundary import GuestSpec
from gefi_model.runner.machine import MachineBackend, MachineContract, Observed, expected
from gefi_model.runner.readiness import Finding, checklist, drill, host
from gefi_model.runner.simulated import SimulatedHost

ROOT = Path(__file__).resolve().parents[2]


def test_the_report_says_the_same_as_the_checklist() -> None:
    text = (ROOT / "policy/vm-qualification.md").read_text("utf-8")
    rows = re.findall(r"^\| (\d+) \| .*? \| (.*?) \|", text, re.MULTILINE)
    said = {f"step {number}": "unavailable" if "`unavailable`" in command else "not_run" for number, command in rows}
    assert {item.subject: item.status for item in checklist()} == said
    drilled = {int(number) for number, command in rows if "then E" in command}
    assert drilled == set(readiness.DRILLED)


def test_nothing_is_ever_ready_here() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "gefi_model.runner.readiness"], capture_output=True, check=False, text=True
    )
    found = json.loads(done.stdout)
    assert done.returncode == 1
    assert len(found) == 19
    assert {item["status"] for item in found} <= {"not_run", "unavailable"}
    assert all(item["reason"] for item in found)


def test_a_missing_requirement_is_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(namespaces, "CGROUPS", tmp_path)
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    found = {item.subject: item for item in host()}
    assert found["shared-kernel prototype"].status == "unavailable"
    for name in ("root", "pids", "memory", "cpuacct"):
        assert name in found["shared-kernel prototype"].reason
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "Linux" in host()[2].reason


# The drill


class Real(SimulatedHost):
    """Says that it starts machines, so that the drill may pass. Nothing else in the repository can say so."""

    synthetic = False  # type: ignore[assignment]


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    made = Lab(tmp_path)
    made.program = lambda guest: guest.hang() or 0  # type: ignore[func-returns-value]
    yield made
    made.bench.supervisor.close()


def rehearse(lab: Lab, kind: type[SimulatedHost] = SimulatedHost) -> tuple[Finding, ...]:
    ready = lab.backend()
    launcher = kind(
        lab.folder / "machines", kernel=lab.folder / "kernel", root_disk=lab.folder / "disk",
        program=lambda guest: lab.program(guest), defects=lab.defects,
    )  # fmt: skip

    def backend(changes: Mapping[str, Any]) -> MachineBackend:
        values: dict[str, Any] = {
            "machine": ready._machine, "record": ready._record, "keyring": Keyring(KEYS), "launcher": launcher,
            "host_id": "host-1", "clock": lambda: NOW, "probe_image": lab.root, "probe_python": "/none",
        }  # fmt: skip
        return MachineBackend(**(values | dict(changes)))

    def endless(run_id: str) -> GuestSpec:
        return GuestSpec(run_id, lab.root, lab.folder, lab.folder, ("/x",), {}, LIMITS)

    found = drill(launcher, ready._machine, backend, endless)
    assert tuple(int(item.subject.split()[1]) for item in found) == readiness.DRILLED
    return found


def test_a_launcher_that_starts_nothing_can_hold_and_never_pass(lab: Lab) -> None:
    assert {item.status for item in rehearse(lab)} == {"unavailable"}
    assert {item.status for item in rehearse(lab, Real)} == {"passed"}
    assert lab.host().machines() == []


class Echo(Real):
    """Answers with what was ordered, and not with what it built."""

    def create(self, run_id: str, machine: MachineContract) -> Observed:
        super().create(run_id, machine)
        return expected(machine)


class Keeps(Real):
    def destroy(self, run_id: str) -> None:
        """Forgets it."""


class Hides(Real):
    def exists(self, run_id: str) -> bool:
        return False


class Raises(Real):
    def create(self, run_id: str, machine: MachineContract) -> Observed:
        raise OSError


@pytest.mark.parametrize(
    ("kind", "failed"),
    [(Echo, {"step 14"}), (Keeps, {"step 5", "step 10", "step 14"}), (Hides, {"step 5"})],
)
def test_a_launcher_that_breaks_a_rule_fails_the_step(lab: Lab, kind: type[SimulatedHost], failed: set[str]) -> None:
    assert {item.subject for item in rehearse(lab, kind) if item.status == "failed"} == failed


def test_an_error_of_the_launcher_and_a_wrong_machine_are_failures(lab: Lab) -> None:
    found = {item.subject: item for item in rehearse(lab, Raises)}
    assert (found["step 5"].status, found["step 5"].reason) == ("failed", "Did not hold: it raised OSError.")
    lab.defects = {"network_devices": 1}
    assert {item.subject for item in rehearse(lab) if item.status == "failed"} == {"step 5", "step 10"}


def test_a_backend_that_asks_for_no_record_fails_step_six(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(MachineBackend, "_qualified", lambda _: None)
    assert [item.subject for item in rehearse(lab) if item.status == "failed"] == ["step 6"]

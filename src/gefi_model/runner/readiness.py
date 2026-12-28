"""What still stands between this host and a qualified machine, by the steps of policy/vm-qualification.md.

    python -m gefi_model.runner.readiness

It starts nothing and approves nothing. What cannot be tried here is `unavailable`, with the reason. `drill` does the
steps that need only a launcher. With a launcher that starts no machine it can fail, and it can never pass.
"""

from __future__ import annotations

import json
import os
import platform
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

from gefi_model.policy.common import Denied
from gefi_model.runner.boundary import GuestSpec
from gefi_model.runner.machine import Launcher, MachineBackend, MachineContract, expected
from gefi_model.runner.namespaces import missing_controls

Status = Literal["passed", "failed", "not_run", "unavailable"]
_PERSON = "A person runs the command of the checklist and records its output."
_LAUNCHER = "No launcher for a real machine exists."
_PRODUCT = "No product is chosen, so nobody knows the command."
STEPS: Mapping[int, tuple[Status, str]] = {
    **dict.fromkeys((1, 2, 3, 4), ("not_run", _PERSON)),
    **dict.fromkeys((5, 6, 7, 10, 11, 13, 14, 15), ("unavailable", _LAUNCHER)),
    **dict.fromkeys((8, 9, 12), ("unavailable", _PRODUCT)),
    16: ("not_run", "`gefi-model host-review` compares the records. Nobody has supplied one of a real host."),
}
DRILLED = (5, 6, 10, 14)


@dataclass(frozen=True)
class Finding:
    subject: str
    status: Status
    reason: str


def host() -> tuple[Finding, ...]:
    """Requirements that this host lacks. One that is met is `not_run`, because to be there is not to work."""
    kind = f"{sys.platform} {platform.machine()}"
    intended = kind in ("darwin arm64", "linux aarch64")
    device = Path("/dev/kvm")
    if sys.platform != "linux":
        hypervisor = Finding("hypervisor", "not_run", "Nothing here asks this system for one.")
    elif os.access(device, os.R_OK | os.W_OK):
        hypervisor = Finding("hypervisor", "not_run", "/dev/kvm can be opened. No machine was started with it.")
    else:
        hypervisor = Finding("hypervisor", "unavailable", "/dev/kvm is absent or closed to this user.")
    missing = missing_controls()
    return (
        Finding("architecture", "not_run" if intended else "unavailable", f"This host is {kind}. arm64 is intended."),
        hypervisor,
        Finding(
            "shared-kernel prototype",
            "unavailable" if missing else "not_run",
            f"Missing: {', '.join(missing)}." if missing else "Only prove() shows whether it contains a guest.",
        ),
    )


def checklist() -> tuple[Finding, ...]:
    return tuple(Finding(f"step {number}", *STEPS[number]) for number in sorted(STEPS))


def drill(
    launcher: Launcher,
    machine: MachineContract,
    backend: Callable[[Mapping[str, Any]], MachineBackend],
    endless: Callable[[str], GuestSpec],
) -> tuple[Finding, ...]:
    """Steps 5, 6, 10 and 14 of the checklist. For step 15, repeat it.

    `backend` makes a backend with a valid record, and with the arguments that it is given in place of its own.
    `endless` makes the specification of a guest that never ends by itself.
    """
    found = []
    for number, attempts in (
        (5, _reads_back(launcher, machine)),
        (6, _needs_a_record(launcher, backend, endless)),
        (10, _ends(launcher, backend, endless)),
        (14, _notices_another_boot(launcher, machine)),
    ):
        try:
            broken = next((what for what, held in attempts if not held), None)
        except Exception as error:  # noqa: BLE001 - a launcher may raise anything, and that is a result
            broken = f"it raised {error.code if isinstance(error, Denied) else type(error).__name__}"
        if broken is not None:
            found.append(Finding(f"step {number}", "failed", f"Did not hold: {broken}."))
        elif launcher.synthetic is not False:
            found.append(Finding(f"step {number}", "unavailable", "It held, but this launcher starts no machine."))
        else:
            found.append(Finding(f"step {number}", "passed", "It held once. The reviewer decides what that shows."))
    return tuple(found)


Attempts = Iterator[tuple[str, bool]]


def _name() -> str:
    return "drill" + os.urandom(8).hex()


def _gone(launcher: Launcher, run_id: str) -> bool:
    return not launcher.exists(run_id) and run_id not in launcher.machines()


def _reads_back(launcher: Launcher, machine: MachineContract) -> Attempts:
    run_id = _name()
    try:
        yield "the machine is the one of the contract", launcher.create(run_id, machine) == expected(machine)
        yield "the host lists the machine", launcher.exists(run_id) and run_id in launcher.machines()
    finally:
        launcher.destroy(run_id)
    yield "nothing is left after destroy", _gone(launcher, run_id)


def _needs_a_record(
    launcher: Launcher, backend: Callable[[Mapping[str, Any]], MachineBackend], endless: Callable[[str], GuestSpec]
) -> Attempts:
    before = set(launcher.machines())
    changes: dict[str, Mapping[str, Any]] = {
        "without a record": {"record": None},
        "with an ended record": {"clock": lambda: 2**40},
        "on another host": {"host_id": "another-host"},
    }
    for name, change in changes.items():
        code = ""
        try:
            backend(change).run(endless(_name()), lambda: "run_cancelled")
        except Denied as error:
            code = error.code
        yield f"nothing starts {name}", code == "machine_not_qualified" and set(launcher.machines()) == before


def _ends(
    launcher: Launcher, backend: Callable[[Mapping[str, Any]], MachineBackend], endless: Callable[[str], GuestSpec]
) -> Attempts:
    for reason in ("run_cancelled", "emergency_halt"):
        spec, asked = endless(_name()), iter((None, None))
        state = backend({}).run(spec, lambda asked=asked, reason=reason: next(asked, reason)).state  # type: ignore[misc]
        yield f"{reason} ends a guest", state == reason and _gone(launcher, spec.run_id)
    spec = endless(_name())
    spec = replace(spec, limits=replace(spec.limits, wall_seconds=1))
    state = backend({}).run(spec, lambda: None).state
    yield "the time limit ends a guest", state == "wall_exceeded" and _gone(launcher, spec.run_id)


def _notices_another_boot(launcher: Launcher, machine: MachineContract) -> Attempts:
    """Asked for a kernel or disk that it does not have, a launcher must not say that it built with it."""
    for field in ("kernel_digest", "root_disk_digest"):
        other, run_id = machine.model_copy(update={field: "0" * 64}), _name()
        try:
            same = launcher.create(run_id, other) == expected(other)
        except Denied:
            same = False
        finally:
            launcher.destroy(run_id)
        yield f"another {field} is noticed", not same and _gone(launcher, run_id)


def main() -> int:
    """Exit code 1 as long as anything is missing, and today that is always."""
    findings = (*host(), *checklist())
    sys.stdout.write(json.dumps([asdict(item) for item in findings], indent=2) + "\n")
    return int(any(item.status != "passed" for item in findings))


if __name__ == "__main__":
    raise SystemExit(main())

"""Starts one program straight on a backend, without a supervisor, and lists what a run left behind."""

from __future__ import annotations

import os
import textwrap
from dataclasses import replace
from pathlib import Path
from typing import Any

from isolation import image

from gefi_model.runner.boundary import GuestLimits, GuestResult, GuestSpec, StopReason
from gefi_model.runner.namespaces import CGROUPS, CONTROLLERS, NamespaceBackend

MIB = 1024 * 1024


def leftovers() -> list[str]:
    return [path.name for path in (CGROUPS / "pids").glob("gefi-run-*") if not path.name.startswith("gefi-run-proof")]


BASE = GuestLimits(
    wall_seconds=10, cpu_seconds=5, memory_bytes=128 * MIB, processes=16, storage_bytes=8 * MIB,
    output_bytes=65536, artifact_bytes=1000, artifact_files=3,
)  # fmt: skip


started: list[str] = []  # names of the guests of this test process, so that nobody else's run counts as a trace


def start(
    backend: NamespaceBackend,
    folder: Path,
    argv: tuple[str, ...],
    files: dict[str, str],
    stop: StopReason,
    **limits: Any,
) -> GuestResult:
    name = f"t{os.urandom(8).hex()}"
    started.append(name)
    work, inputs = folder / name, folder / f"{name}-in"
    for path in (work, inputs):
        path.mkdir()
    for place, text in files.items():
        (work / place).write_text(textwrap.dedent(text))
    return backend.run(GuestSpec(name, backend._image, work, inputs, argv, {}, replace(BASE, **limits)), stop)


def guest(
    backend: NamespaceBackend, folder: Path, program: str, stop: StopReason = lambda: None, **limits: Any
) -> GuestResult:
    """Run one Python program straight on the backend."""
    argv = (image.python(), "-I", "-B", "/work/main.py")
    return start(backend, folder, argv, {"main.py": program}, stop, **limits)


def traces(*names: str) -> list[str]:
    """Control groups, mounts and processes of these guests, or of all that `start` ran."""
    mine = names or tuple(started)
    groups = [f"{kind}/{path.name}" for kind in CONTROLLERS for path in (CGROUPS / kind).glob("gefi-run-*")]
    mounts = Path("/proc/self/mountinfo").read_text().splitlines()
    members = []
    for place in Path("/proc").glob("[0-9]*/cgroup"):
        try:
            members.append(f"process {place.parent.name} {place.read_text()}")
        except OSError:  # it ended while this looked
            continue
    return [item for item in groups + mounts + members if any(name in item for name in mine)]

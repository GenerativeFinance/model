"""A host for virtual machines that starts none. It exists to exercise everything around a machine.

It keeps its machines on disk, so it can be killed at any step and asked again afterwards. The "guest" is a Python
function in this process, and it meets the rules of a machine only as far as it uses the `Guest` that it is given. **It
contains nothing.** `synthetic` cannot be switched off, so its boundary is `test_double`, it proves no guarantee, and
`verify_run` never calls a run on it verified.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from collections.abc import Callable, Mapping
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from gefi_model.canonical import sha256_hex
from gefi_model.policy.common import Denied, path_key
from gefi_model.runner.boundary import CleanupIncomplete, GuestResult, GuestSpec, StopReason
from gefi_model.runner.machine import MachineContract, Observed
from gefi_model.runner.transfer import largest, pack, unpack

# In the order in which they are reached. A test can stop the host at each.
STEPS = (
    "machine noted", "disk copied", "machine made", "guest started", "guest ended", "output written",
    "machine stopped", "disk deleted", "machine gone",
)  # fmt: skip


class _Ended(BaseException):
    """The host stopped the guest. Not an `Exception`, so code of a guest does not catch it by accident."""

    def __init__(self, state: str) -> None:
        self.state = state


class Guest:
    """What a program can do in the machine that was built, which need not be the machine that was ordered."""

    def __init__(self, spec: GuestSpec, built: Observed, scratch: Path, stop: StopReason) -> None:
        self.spec, self._built, self._scratch, self._stop = spec, built, scratch, stop
        self._shares = {"image": spec.image, "work": spec.work, "in": spec.inputs}
        self.log = b""
        self.wall_ms = self.cpu_ms = self.memory = self.peak = self.stored = 0
        self.processes = 1

    def spend(self, *, wall_ms: int = 0, cpu_ms: int = 0) -> None:
        self.wall_ms, self.cpu_ms = self.wall_ms + max(wall_ms, cpu_ms), self.cpu_ms + cpu_ms
        if reason := self._stop():
            raise _Ended(reason)
        if self.wall_ms > self.spec.limits.wall_seconds * 1000:
            raise _Ended("wall_exceeded")
        if self.cpu_ms > self.spec.limits.cpu_seconds * 1000:
            raise _Ended("cpu_exceeded")

    def hang(self) -> None:
        """Never ends by itself."""
        while True:
            self.spend(wall_ms=100)

    def allocate(self, size: int) -> None:
        self.spend()
        self.memory += size
        if self.memory > self.spec.limits.memory_bytes:
            raise _Ended("memory_exceeded")
        self.peak = max(self.peak, self.memory)

    def fork(self) -> None:
        self.spend()
        if self.processes >= self.spec.limits.processes:
            raise BlockingIOError("no more processes")
        self.processes += 1

    def print(self, data: bytes) -> None:
        self.spend()
        self.log += data
        if len(self.log) > self.spec.limits.output_bytes:
            raise _Ended("output_exceeded")

    def connect(self) -> None:
        self.spend()
        if self._built.network_devices == 0:
            raise OSError("network is unreachable")

    def read(self, path: str) -> bytes:
        self.spend()
        return self._place(path)[0].read_bytes()

    def write(self, path: str, data: bytes) -> None:
        self.spend()
        place, writable = self._place(path)
        if not writable:
            raise PermissionError("read-only file system")
        if self.stored + len(data) > min(self.spec.limits.storage_bytes, self._built.scratch_mb * 1024 * 1024):
            raise OSError("no space left on device")
        self.stored += len(data)
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)

    def link(self, path: str, target: str) -> None:
        self.spend()
        place, writable = self._place(path)
        if not writable:
            raise PermissionError("read-only file system")
        place.symlink_to(target)

    def _place(self, path: str) -> tuple[Path, bool]:
        """Where a guest path lies on the host. Links are followed, and one that leads out finds nothing."""
        if not path.startswith("/") or not (parts := PurePosixPath(path).parts[1:]):
            raise FileNotFoundError(path)
        if parts[0] in ("tmp", "out"):
            base, writable = self._scratch / parts[0], True
        elif parts[0] in self._built.shared_folders:
            base, writable = self._shares[parts[0]], not self._built.shared_folders[parts[0]]
        else:
            raise FileNotFoundError(path)
        place = base.joinpath(*parts[1:])
        if not place.resolve().is_relative_to(base.resolve()):
            raise FileNotFoundError(path)
        return place, writable


Program = Callable[[Guest], int]


class SimulatedHost:
    name = "simulated-host"

    def __init__(
        self,
        folder: Path,
        *,
        kernel: Path,
        root_disk: Path,
        program: Program,
        ramdisk: Path | None = None,
        defects: Mapping[str, Any] | None = None,
        at: Callable[[str, Path], None] = lambda step, folder: None,
    ) -> None:
        """`defects` are fields of `Observed` that the host builds wrongly. `at` is called at each of `STEPS`."""
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._folder, self._program, self._defects, self._at = folder, program, dict(defects or {}), at
        self._boot = {"kernel": kernel, "root_disk": root_disk} | ({"ramdisk": ramdisk} if ramdisk else {})

    @property
    def synthetic(self) -> Literal[True]:
        return True

    @property
    def program_digest(self) -> str:
        return sha256_hex(Path(__file__).read_bytes())

    def machines(self) -> list[str]:
        return sorted(path.name for path in self._folder.iterdir())

    def _machine(self, run_id: str) -> Path:
        if "/" in path_key(run_id):
            raise Denied("path_malformed")
        return self._folder / run_id

    def create(self, run_id: str, machine: MachineContract) -> Observed:
        place = self._machine(run_id)
        try:
            place.mkdir(mode=0o700)  # Its name is on disk before anything else, so a killed host still finds it.
        except FileExistsError:
            raise Denied("containment_unproven") from None
        try:
            return self._prepare(place, machine)
        except Exception:
            try:
                self.destroy(run_id)
            except (Denied, OSError) as error:
                raise CleanupIncomplete() from error
            raise

    def _prepare(self, place: Path, machine: MachineContract) -> Observed:
        self._at("machine noted", place)
        for name, source in self._boot.items():
            shutil.copyfile(source, place / name)
        for name in ("tmp", "out"):
            (place / "scratch" / name).mkdir(parents=True)
        self._at("disk copied", place)
        # Of the copies that would start, and not of their sources.
        digests = {name: sha256_hex((place / name).read_bytes()) for name in self._boot}
        built = {
            "kernel_digest": digests["kernel"],
            "kernel_arguments": list(machine.kernel_arguments),
            "initial_ramdisk_digest": digests.get("ramdisk"),
            "root_disk_digest": digests["root_disk"],
            "root_disk_read_only": True,
            "network_devices": 0,
            "shared_folders": {item.name: True for item in machine.shared_folders},
            "vsock": machine.vsock,
            "memory_mb": machine.memory_mb,
            "processors": machine.processors,
            "scratch_mb": machine.scratch_mb,
        }
        (place / "machine.json").write_text(json.dumps(built | self._defects), "utf-8")
        self._at("machine made", place)
        return self._read(place)

    def _read(self, place: Path) -> Observed:
        held = json.loads((place / "machine.json").read_text("utf-8"))
        return Observed(**held | {"kernel_arguments": tuple(held["kernel_arguments"])})

    def start(self, run_id: str, spec: GuestSpec, stop: StopReason) -> GuestResult:
        place = self._machine(run_id)
        guest = Guest(spec, self._read(place), place / "scratch", stop)
        self._at("guest started", place)
        state = "exited"
        code = 1
        try:
            guest.spend()
            code = self._program(guest)
        except _Ended as ended:
            state = ended.state
        except Exception as error:  # noqa: BLE001 - a guest that fails is a result
            guest.log += f"{type(error).__name__}\n".encode()
        self._at("guest ended", place)
        used = {"wall_ms": guest.wall_ms, "cpu_ms": guest.cpu_ms, "peak_memory_bytes": guest.peak}
        if state != "exited":
            log = guest.log[: spec.limits.output_bytes]
            return GuestResult(state, None, log, len(guest.log) > len(log), {}, **used)
        output = place / "output"
        output.write_bytes(pack(run_id, code, guest.log, _collect(place / "scratch/out")))
        self._at("output written", place)
        with output.open("rb") as handle:
            result = unpack(handle.read(largest(spec.limits) + 1), run_id, spec.limits)
        return GuestResult(**asdict(result) | used)

    def destroy(self, run_id: str) -> None:
        place = self._machine(run_id)
        if not place.exists():
            return
        self._at("machine stopped", place)
        for path in place.iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        self._at("disk deleted", place)
        place.rmdir()  # The name goes last, so `exists` is true until nothing is left.
        self._at("machine gone", place)

    def exists(self, run_id: str) -> bool:
        return self._machine(run_id).exists()


def _collect(folder: Path) -> dict[str, bytes]:
    found = {}
    for above, folders, files in os.walk(folder):
        for name in (*folders, *files):
            path = Path(above, name)
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                found[path.relative_to(folder).as_posix()] = path.read_bytes()
            elif not stat.S_ISDIR(mode):
                raise Denied("artifact_kind_forbidden")
    return found

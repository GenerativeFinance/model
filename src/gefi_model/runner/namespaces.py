"""Shared-kernel prototype: Linux namespaces, a system-call filter and version 1 control groups.

This is real containment of a real process, and it is still not a certified boundary: the guest shares the host's
kernel. The supervisor therefore runs only synthetic fixtures on it. It needs root, x86_64 and writable `pids`, `memory`
and `cpuacct` control groups. Anywhere else it refuses.

Compared with the reviewed scope of GeFi pull request 1997 (`isolated.py`), it adds limits on processes, total memory
and total CPU time, a system-call filter, a non-root user on both sides, a pinned image in place of the host's /usr,
artifact collection, cancellation and recovery of orphans.
"""

from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gefi_model.policy.common import Denied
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
from gefi_model.runner.owner import Owner

CGROUPS = Path("/sys/fs/cgroup")
CONTROLLERS = ("pids", "memory", "cpuacct")
_INIT = Path(__file__).with_name("guest.py")
_TICK = 0.05
PROOF_FOLDER = "gefi-proof-"
PROOF_RUN = "proof"


def missing_controls() -> list[str]:
    """What this host lacks for the prototype. An empty list proves nothing: that takes `NamespaceBackend.prove`."""
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        return ["Linux on x86_64"]
    missing = [] if os.geteuid() == 0 else ["root"]
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        missing.append("process references (pidfd) for cleanup")
    groups = (name for name in CONTROLLERS if not os.access(CGROUPS / name / "cgroup.procs", os.W_OK))
    return missing + [f"a writable version 1 control group for {name}" for name in groups]


def _proof_name() -> str:
    """Goes into the name of everything that `prove` makes, because no journal knows about it."""
    owner = Owner.here()
    if owner is None:
        raise Denied("isolation_unavailable")
    return f"{owner}x"


def proof_owner(name: str) -> Owner | None:
    """The owner in a name that `_proof_name` began, or None if it is not clear."""
    parts = name.split("x", 4)
    return Owner.parse("x".join(parts[:4])) if len(parts) == 5 else None


def _abandoned(name: str) -> bool:
    owner = proof_owner(name)
    return owner is not None and owner.state() == "gone"


class ControlGroups:
    """One group per run and controller. Its member list is how a run, and an orphan of a run, is found and ended."""

    def __init__(self, run_id: str) -> None:
        if not run_id.isalnum():
            raise Denied("identity_malformed")
        self.paths = {name: CGROUPS / name / f"gefi-run-{run_id}" for name in CONTROLLERS}

    def create(self, limits: GuestLimits, omit: frozenset[str]) -> None:
        """Refuses if a group has this name already. Its members belong to another run, so they are left alone."""
        made: list[Path] = []
        try:
            for path in self.paths.values():
                path.mkdir()
                made.append(path)
            if "process_limit" not in omit:  # one more for the parent half of guest.py
                (self.paths["pids"] / "pids.max").write_text(str(limits.processes + 1))
            if "memory_limit" not in omit:
                (self.paths["memory"] / "memory.limit_in_bytes").write_text(str(limits.memory_bytes))
                (self.paths["memory"] / "memory.swappiness").write_text("0")
        except OSError:
            try:
                for path in made:  # Nobody has joined them yet.
                    path.rmdir()
            except OSError as cleanup:
                raise CleanupIncomplete() from cleanup
            raise Denied("isolation_unavailable") from None

    def cpu_seconds(self) -> float:
        return int((self.paths["cpuacct"] / "cpuacct.usage").read_text()) / 1e9

    def peak_memory(self) -> int:
        return int((self.paths["memory"] / "memory.max_usage_in_bytes").read_text())

    def out_of_memory(self) -> bool:
        text = (self.paths["memory"] / "memory.oom_control").read_text()
        return any(line.startswith("oom_kill ") and line != "oom_kill 0" for line in text.splitlines())

    def kill(self) -> None:
        """End every member. Repeats, because a member may fork while the list is read."""
        deadline = time.monotonic() + 10
        for path in self.paths.values():
            while path.exists() and (members := (path / "cgroup.procs").read_text().split()):
                for pid in members:
                    _stop_member(path, pid)
                if time.monotonic() > deadline:
                    raise Denied("containment_unproven")
                time.sleep(0.005)

    def remove(self) -> None:
        self.kill()
        for path in self.paths.values():
            if path.exists():
                path.rmdir()


def _stop_member(group: Path, pid: str) -> None:
    """Signal a process reference only after it still appears in this run's group."""
    try:
        handle = os.pidfd_open(int(pid))
    except ProcessLookupError:
        return
    try:
        if pid in (group / "cgroup.procs").read_text().split():
            signal.pidfd_send_signal(handle, signal.SIGKILL)
    except (FileNotFoundError, ProcessLookupError):
        pass
    finally:
        os.close(handle)


class _Control:
    """Decodes the frames that guest.py writes."""

    def __init__(self, limits: GuestLimits) -> None:
        self._limits, self._buffer = limits, b""
        self.started = self.complete = False
        self.failure: str | None = None
        self.exit_code: int | None = None
        self.refusal: str | None = None
        self.files: dict[str, bytearray] = {}
        self._current: bytearray | None = None

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        while self.refusal is None and len(self._buffer) >= 5:
            size = struct.unpack(">I", self._buffer[1:5])[0]
            if len(self._buffer) < 5 + size:
                return
            kind, payload = self._buffer[:1], self._buffer[5 : 5 + size]
            self._buffer = self._buffer[5 + size :]
            self._frame(kind, payload)

    def _frame(self, kind: bytes, payload: bytes) -> None:
        if kind == b"R":
            self.started = True
        elif kind == b"F":
            self.failure = payload.decode("utf-8", "replace")
        elif kind == b"X":
            self.exit_code = int(payload)
        elif kind == b"K":
            self.refusal = "artifact_kind_forbidden"
        elif kind == b"N":
            self._current = self.files.setdefault(os.fsdecode(payload), bytearray())
        elif kind == b"D" and self._current is not None:
            self._current += payload
        elif kind == b"E":
            self.complete = True
        if (
            len(self.files) > self._limits.artifact_files
            or sum(map(len, self.files.values())) > self._limits.artifact_bytes
        ):
            self.refusal = "artifact_limit_exceeded"


class NamespaceBackend:
    name = "linux-namespaces-shared-kernel-prototype"
    boundary = Boundary.SHARED_KERNEL

    def __init__(self, probe_image: Path, probe_python: str, *, omit: frozenset[str] = frozenset()) -> None:
        """`omit` switches controls off, so that a test can show that `prove` notices. Never set it otherwise."""
        self._image, self._python, self._omit = probe_image, probe_python, omit
        self.setup_failure: str | None = None  # why the last guest could not start, for the operator

    def _available(self) -> None:
        if missing_controls():
            raise Denied("isolation_unavailable")

    def reap(self, run_id: str) -> None:
        if sys.platform == "linux":
            ControlGroups(run_id).remove()

    def sweep(self) -> None:
        """Remove what proofs of dead supervisors left behind. A living one keeps its own."""
        prefix = f"gefi-run-{PROOF_RUN}"
        for path in {path.name for name in CONTROLLERS for path in (CGROUPS / name).glob(f"{prefix}*")}:
            if _abandoned(path.removeprefix(prefix)):
                ControlGroups(path.removeprefix("gefi-run-")).remove()
        for folder in Path("/tmp").glob(f"{PROOF_FOLDER}*"):  # noqa: S108 - only folders with a dead owner's name
            if _abandoned(folder.name.removeprefix(PROOF_FOLDER)) and folder.lstat().st_uid == os.geteuid():
                shutil.rmtree(folder)

    def run(self, spec: GuestSpec, stop: StopReason) -> GuestResult:
        self._available()
        groups = ControlGroups(spec.run_id)
        groups.create(spec.limits, self._omit)
        try:
            return self._run(spec, stop, groups)
        finally:
            try:
                groups.remove()
            except (Denied, OSError) as error:
                raise CleanupIncomplete() from error

    def _run(self, spec: GuestSpec, stop: StopReason, groups: ControlGroups) -> GuestResult:
        limits, started = spec.limits, time.monotonic()
        control_read, control_write = os.pipe()
        config = {
            "supervisor": os.getpid(),
            "control": control_write,
            "omit": sorted(self._omit),
            "cgroups": [str(path) for path in groups.paths.values()],
            "image": str(spec.image),
            "work": str(spec.work),
            "inputs": str(spec.inputs),
            "argv": list(spec.argv),
            "env": spec.env,
            "limits": {
                "cpu_seconds": limits.cpu_seconds,
                "storage_bytes": limits.storage_bytes,
                "artifact_bytes": limits.artifact_bytes,
                "artifact_files": limits.artifact_files,
            },
        }
        environment = {proofs.VARIABLE: "set"} if "no_host_environment" in self._omit else {}
        with (
            os.fdopen(control_read, "rb", buffering=0) as control_pipe,
            subprocess.Popen(  # noqa: S603 - fixed program; the configuration travels on standard input
                [sys.executable, "-I", "-B", str(_INIT)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=environment,
                cwd="/",
                pass_fds=(control_write,),
                start_new_session=True,
            ) as process,
        ):
            os.close(control_write)
            if process.stdin is None or process.stdout is None:
                raise AssertionError("pipes were requested")
            process.stdin.write(json.dumps(config).encode())
            process.stdin.close()
            control, log, state = _Control(limits), bytearray(), "exited"

            def verdict() -> str | None:
                if control.refusal:
                    return control.refusal
                if len(log) > limits.output_bytes and "output_limit" not in self._omit:
                    return "output_exceeded"
                if time.monotonic() - started > limits.wall_seconds and "wall_limit" not in self._omit:
                    return "wall_exceeded"
                if groups.cpu_seconds() > limits.cpu_seconds and "cpu_limit" not in self._omit:
                    return "cpu_exceeded"
                return stop()

            try:
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ, log.extend)
                    ready.register(control_pipe, selectors.EVENT_READ, control.feed)
                    while ready.get_map():
                        for key, _ in ready.select(_TICK):
                            chunk = os.read(key.fd, 65536)
                            if chunk:
                                sink: Callable[[bytes], None] = key.data
                                sink(chunk)
                            else:
                                ready.unregister(key.fileobj)
                        if ended := verdict():
                            state = ended
                            break
            finally:
                cpu, peak, starved = groups.cpu_seconds(), groups.peak_memory(), groups.out_of_memory()
                groups.kill()
                process.kill()
                process.wait()
        if state == "exited":
            self.setup_failure = control.failure
            if control.failure or not control.started:
                raise Denied("isolation_unavailable")
            if starved:
                state = "memory_exceeded"
            elif not control.complete:
                raise Denied("containment_unproven")
        kept = control.files if state == "exited" else {}
        return GuestResult(
            state=state,
            exit_code=control.exit_code if state == "exited" else None,
            log=bytes(log[: limits.output_bytes]),
            log_truncated=len(log) > limits.output_bytes,
            artifacts={name: bytes(content) for name, content in kept.items()},
            wall_ms=int((time.monotonic() - started) * 1000),
            cpu_ms=int(cpu * 1000),
            peak_memory_bytes=peak,
        )

    def prove(self) -> frozenset[str]:
        """Try to break each guarantee. An attempt counts only if it fails inside and works outside."""
        self._available()
        self.sweep()
        with tempfile.TemporaryDirectory(prefix=PROOF_FOLDER + _proof_name(), dir="/tmp") as folder:
            base = Path(folder)
            base.chmod(0o711)
            with proofs.targets(base) as described:
                outside = proofs.outside(described)
                jobs = {"escapes": proofs.ESCAPES, **proofs.EXHAUSTIONS}
                with ThreadPoolExecutor(len(jobs)) as pool:
                    results = dict(
                        zip(jobs, pool.map(lambda item: self._probe(base, described, *item), jobs.items()), strict=True)
                    )
        return frozenset(proofs.judge(results, outside)) & frozenset(GUARANTEES)

    def _probe(self, base: Path, described: dict[str, object], name: str, program: str) -> GuestResult:
        work, inputs = base / name, base / f"{name}-in"
        for path in (work, inputs):
            path.mkdir()
            path.chmod(0o777)  # so that only the read-only mount can refuse a write
        (work / "probe.py").write_text(program)
        (inputs / "targets.json").write_text(json.dumps(described))
        spec = GuestSpec(
            run_id=PROOF_RUN + _proof_name() + os.urandom(8).hex(),
            image=self._image,
            work=work,
            inputs=inputs,
            argv=(self._python, "-I", "-B", "/work/probe.py"),
            env={"PATH": "/usr/bin"},
            limits=proofs.LIMITS[name],
        )
        return self.run(spec, lambda: None)

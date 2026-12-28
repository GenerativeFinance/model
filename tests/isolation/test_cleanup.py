"""What hostile files and processes leave behind: nothing, whatever way a run ends. Real guests, invented programs."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pytest
from isolation.guests import guest, traces

from gefi_model.policy.common import Denied, path_key
from gefi_model.runner.boundary import GUARANTEES
from gefi_model.runner.namespaces import CGROUPS, CONTROLLERS, ControlGroups, NamespaceBackend
from gefi_model.runner.owner import Owner

# Files


@pytest.mark.parametrize(
    ("program", "state"),
    [
        ("import os; os.makedirs('/out/' + 'd/' * 7); open('/out/' + 'd/' * 7 + 'f', 'w').close()", "exited"),
        ("import os; os.makedirs('/out/' + 'd/' * 8)", "exited"),
        ("import os; os.makedirs('/out/' + 'd/' * 9)", "artifact_kind_forbidden"),
        ("import os; os.makedirs('/out/' + 'd/' * 18)", "artifact_kind_forbidden"),
        ("open('/out/a', 'wb').truncate(2**40)", "exited"),
        ("open('/out/a', 'wb').truncate(1001)", "artifact_limit_exceeded"),
        ("import os; os.mkdir('/out/d'); os.symlink('/work', '/out/d/work')", "artifact_kind_forbidden"),
        ("import os; os.symlink('nowhere', '/out/a')", "artifact_kind_forbidden"),
        ("import os; os.mkfifo('/out/a'); os.mkfifo('/out/b')", "artifact_kind_forbidden"),
    ],
    ids=["deep", "deepest", "too-deep", "far-too-deep", "huge", "sparse", "inner-link", "dangling", "pipes"],
)
def test_odd_trees_are_refused_or_arrive_as_plain_files(
    backend: NamespaceBackend, folder: Path, program: str, state: str
) -> None:
    result = guest(backend, folder, program)
    assert (result.state, result.exit_code is None) == (state, state != "exited")
    assert all(content == b"" for content in result.artifacts.values())
    assert traces() == []


def test_a_hard_link_is_two_files_with_the_same_bytes_and_counts_twice(backend: NamespaceBackend, folder: Path) -> None:
    program = "import os\nopen('/out/a', 'wb').write(b'x' * SIZE)\nos.link('/out/a', '/out/b')"
    result = guest(backend, folder, program.replace("SIZE", "500"))
    assert result.artifacts == {"a": b"x" * 500, "b": b"x" * 500}
    assert guest(backend, folder, program.replace("SIZE", "501")).state == "artifact_limit_exceeded"


def test_no_link_reaches_a_file_outside_the_output(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import os
        for source in ("/work/main.py", "/in/x", "/usr", "/dev/null"):
            for attempt in (os.link, os.rename):
                try: attempt(source, "/out/a")
                except OSError: continue
                print(attempt.__name__, source)
    """
    result = guest(backend, folder, program)
    assert (result.state, result.log, result.artifacts) == ("exited", b"", {})


def test_a_name_no_path_may_have_reaches_the_host_only_as_text(backend: NamespaceBackend, folder: Path) -> None:
    names = [b"a\\nb", b"-rf", b"\\xff", b" ", b".git", b"a\\\\b", "\u202e".encode()]
    for name in names:
        result = guest(
            backend, folder, f"open(b'/out/' + {name!r}.decode('unicode_escape').encode('latin1'), 'w').close()"
        )
        assert result.state == "exited", result.log
        (found,) = result.artifacts
        with pytest.raises(Denied, match="path_malformed"):
            path_key(found)


def test_a_file_that_keeps_changing_its_kind_never_leads_outside(backend: NamespaceBackend, folder: Path) -> None:
    """Children swap a file and a link as fast as they can while the command ends. They die before the host looks."""
    program = """
        import os, sys
        open("/out/plain", "w").write("plain")
        for worker in range(4):
            if os.fork() == 0:
                os.setsid()
                while True:
                    for make in (lambda p: os.symlink("/work/main.py", p), lambda p: open(p, "w").write("plain")):
                        try:
                            make(f"/out/.{worker}"); os.rename(f"/out/.{worker}", "/out/moving")
                        except OSError: pass
        os._exit(0)
    """
    states = set()
    for _ in range(12):
        result = guest(backend, folder, program, artifact_files=8)
        states.add(result.state)
        assert set(result.artifacts.values()) <= {b"plain", b""}
    assert states <= {"exited", "artifact_kind_forbidden"}
    assert traces() == []


def test_the_two_writable_folders_are_the_only_ones(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import os
        for folder, _, _ in os.walk("/"):
            try: open(folder + "/.mark", "w").close(); print(folder)
            except OSError: pass
    """
    assert set(guest(backend, folder, program, artifact_files=8).log.split()) == {b"/tmp", b"/out"}


# Processes

DAEMON = """
    import os, signal, sys, time
    for kind in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT): signal.signal(kind, signal.SIG_IGN)
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            for fd in range(3): os.close(fd)
            while True: time.sleep(1)
        os._exit(0)
    print("up", flush=True)
"""
ENDS: dict[str, tuple[str, dict[str, float]]] = {
    "exited": ("os._exit(0)", {}),
    "crash": ("os.kill(os.getpid(), 9)", {}),
    "wall_exceeded": ("time.sleep(60)", {"wall_seconds": 0.5}),
    "cpu_exceeded": ("while True: pass", {"cpu_seconds": 0.4}),
    "memory_exceeded": ("held = bytearray(2**29)", {}),
    "output_exceeded": ("while True: print('x' * 1000)", {"output_bytes": 5000}),
    "artifact_kind_forbidden": ("os.symlink('/', '/out/a'); os._exit(0)", {}),
    "run_cancelled": ("time.sleep(60)", {}),
}


@pytest.mark.parametrize("end", ENDS)
def test_a_daemon_ends_with_the_run_however_it_ends(backend: NamespaceBackend, folder: Path, end: str) -> None:
    last, limits = ENDS[end]
    started = time.monotonic()

    def stop() -> str | None:
        return end if end == "run_cancelled" and time.monotonic() - started > 0.5 else None

    result = guest(backend, folder, DAEMON + "    " + last, stop, **limits)
    assert result.log.startswith(b"up\n")
    assert result.state == ("exited" if end == "crash" else end)
    assert time.monotonic() - started < 6
    assert traces() == []
    assert not [name for name in os.listdir("/tmp") if name.startswith(f"gefi-proof-{os.getpid()}x")]


def test_a_fork_bomb_stays_inside_its_limit(backend: NamespaceBackend, folder: Path) -> None:
    program = "import os\nwhile True:\n    try: os.fork()\n    except OSError: pass"
    result = guest(backend, folder, program, processes=8, cpu_seconds=1.0)
    assert result.state == "cpu_exceeded"
    assert traces() == []


def test_a_call_newer_than_the_filter_is_absent(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        for number in (457, 458, 462, 467, 999, 425, 435):
            print(number, libc.syscall(number, 0, 0, 0, 0, 0), ctypes.get_errno())
    """
    lines = guest(backend, folder, program).log.decode().split("\n")[:-1]
    assert lines == [f"{number} -1 {1 if number == 425 else 38}" for number in (457, 458, 462, 467, 999, 425, 435)]


def test_a_crash_starts_no_program_of_the_host(backend: NamespaceBackend, folder: Path) -> None:
    """A host may pass core dumps to a program that runs as root. A limit of 0 does not stop that. A limit of 1 does."""
    program = """
        import os, resource
        for limits in ((0, 0), (0, 1), (1, 1)):
            try: resource.setrlimit(resource.RLIMIT_CORE, limits); print("changed", limits)
            except ValueError: pass  # how Python says EPERM here
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        print(resource.getrlimit(resource.RLIMIT_CORE), resource.getrlimit(resource.RLIMIT_NOFILE), flush=True)
        os.abort()
    """
    result = guest(backend, folder, program)
    assert (result.exit_code, result.log) == (-11, b"(1, 1) (64, 64)\n")


# What a dead supervisor's proof left behind


def test_only_the_proofs_of_dead_supervisors_are_swept(backend: NamespaceBackend) -> None:
    here = Owner.here()
    assert here is not None
    dead, reused, alive, elsewhere = (
        f"{owner}x"
        for owner in (
            replace(here, pid=2**22 + 1), replace(here, began=here.began - 1), here, replace(here, namespace="1"),
        )
    )  # fmt: skip
    old = f"{here.pid}x5x"  # of a version that noted less, so nobody can say whose it is
    names = (dead, reused, alive, elsewhere, old)
    wanted = {dead: False, reused: False, alive: True, elsewhere: True, old: True}
    folders = {name: Path(tempfile.mkdtemp(prefix=f"gefi-proof-{name}", dir="/tmp")) for name in names}
    groups = {name: [CGROUPS / kind / f"gefi-run-proof{name}aa" for kind in CONTROLLERS] for name in folders}
    try:
        for paths in groups.values():
            for path in paths:
                path.mkdir()
        foreign = Path(tempfile.mkdtemp(prefix=f"gefi-proof-{dead}", dir="/tmp"))
        os.chown(foreign, 65534, 65534)  # another user can choose any name, and gets nothing deleted by it
        backend.sweep()
        assert foreign.exists()
        foreign.rmdir()
        assert {name: folder.exists() for name, folder in folders.items()} == wanted
        assert {name: paths[0].exists() for name, paths in groups.items()} == wanted
        assert backend.prove() == set(GUARANTEES)
    finally:
        for name, paths in groups.items():
            shutil.rmtree(folders[name], ignore_errors=True)
            for path in paths:
                if path.exists():
                    path.rmdir()


def test_a_group_name_cannot_leave_its_folder() -> None:
    for name in ("../x", "", "a/b", "a-b"):
        with pytest.raises(Denied, match="identity_malformed"):
            ControlGroups(name)

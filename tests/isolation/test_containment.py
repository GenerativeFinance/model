"""Real processes in real Linux namespaces. Every attack is made by this file's own text, inside a disposable guest.

The host needs root, x86_64 and version 1 control groups. Elsewhere these tests are skipped, which is not a pass.
What passes here is a shared-kernel prototype. It is evidence for a review, not a certified boundary.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from isolation import image
from isolation.bench import FIXED, SKIPPED_ID, TEST_ID, Bench

from gefi_model.policy.common import Denied
from gefi_model.runner.boundary import GUARANTEES, GuestLimits, GuestResult, GuestSpec
from gefi_model.runner.namespaces import CGROUPS, NamespaceBackend
from gefi_model.runner.supervisor import RunRecord

MIB = 1024 * 1024


@pytest.fixture(scope="session")
def root() -> Iterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix="gefi-image-", dir="/tmp"))
    folder.chmod(0o755)
    try:
        yield image.build(folder)
    finally:
        shutil.rmtree(folder)


@pytest.fixture(scope="session")
def backend(root: Path) -> NamespaceBackend:
    made = NamespaceBackend(root, image.python())
    try:
        made.prove()
    except Denied as error:
        if made.setup_failure:
            raise
        pytest.skip(f"{error.code}: this host cannot run the shared-kernel prototype")
    return made


@pytest.fixture
def folder() -> Iterator[Path]:
    made = Path(tempfile.mkdtemp(prefix="gefi-test-", dir="/tmp"))
    made.chmod(0o711)
    yield made
    shutil.rmtree(made)


@pytest.fixture
def bench(folder: Path, root: Path, backend: NamespaceBackend) -> Iterator[Bench]:
    made = Bench(folder, backend, root)
    made.edits = {"budget.wall_seconds": 20}
    yield made
    made.supervisor.close()
    assert leftovers() == []


def leftovers() -> list[str]:
    return [path.name for path in (CGROUPS / "pids").glob("gefi-run-*") if not path.name.startswith("gefi-run-proof")]


BASE = GuestLimits(
    wall_seconds=10, cpu_seconds=5, memory_bytes=128 * MIB, processes=16, storage_bytes=8 * MIB,
    output_bytes=65536, artifact_bytes=1000, artifact_files=3,
)  # fmt: skip


def guest(backend: NamespaceBackend, folder: Path, program: str, **limits: Any) -> GuestResult:
    """Run one program straight on the backend."""
    name = f"t{os.urandom(8).hex()}"
    work, inputs = folder / name, folder / f"{name}-in"
    for path in (work, inputs):
        path.mkdir()
    (work / "main.py").write_text(textwrap.dedent(program))
    argv = (image.python(), "-I", "-B", "/work/main.py")
    return backend.run(GuestSpec(name, backend._image, work, inputs, argv, {}, replace(BASE, **limits)), lambda: None)


# Guarantees


def test_every_guarantee_is_proven_here(backend: NamespaceBackend) -> None:
    assert backend.prove() == set(GUARANTEES)


@pytest.mark.parametrize("control", GUARANTEES)
def test_a_missing_control_is_noticed_and_blocks_execution(
    root: Path, folder: Path, backend: NamespaceBackend, control: str
) -> None:
    broken = NamespaceBackend(root, image.python(), omit=frozenset({control}))
    bench = Bench(folder, broken, root)
    record = bench.run()
    assert bench.supervisor._proven is not None
    assert control not in bench.supervisor._proven
    bench.supervisor.close()
    assert (record.receipt["state"], record.receipt["reason"]) == ("refused", "containment_unproven")


def test_a_host_that_cannot_isolate_refuses(root: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(Denied, match="isolation_unavailable"):
        NamespaceBackend(root, image.python()).prove()
    bench = Bench(folder, NamespaceBackend(root, image.python()), root)
    assert bench.run().receipt["reason"] == "isolation_unavailable"
    bench.supervisor.close()


def test_a_guest_that_cannot_be_set_up_does_not_run(backend: NamespaceBackend, folder: Path) -> None:
    empty = folder / "empty-image"
    empty.mkdir()
    with pytest.raises(Denied, match="isolation_unavailable"):
        guest(NamespaceBackend(empty, image.python()), folder, "")
    assert leftovers() == []


# A synthetic build and test


def test_the_supervised_run_tells_broken_from_fixed(bench: Bench) -> None:
    before = bench.repository_state()
    broken = bench.run({"app/other.py": "x = 1\n"}, TEST_ID, SKIPPED_ID)
    assert [item.outcome for item in broken.tests] == ["failed", "skipped"], broken.log
    fixed = bench.run({"app/calc.py": FIXED}, TEST_ID, SKIPPED_ID, name="request-2")
    assert [item.outcome for item in fixed.tests] == ["passed", "skipped"], fixed.log
    assert fixed.receipt["guarantees_proven"] == sorted(GUARANTEES)
    assert (fixed.receipt["boundary"], fixed.receipt["synthetic"]) == ("shared_kernel", True)
    assert fixed.receipt["usage"]["cpu_ms"] > 0
    assert bench.left_behind() == []
    assert bench.repository_state() == before


def test_code_that_ends_the_process_early_has_not_passed(backend: NamespaceBackend, bench: Bench) -> None:
    run = bench.run({"app/calc.py": "import os\ndef rounded(value):\n    os._exit(0)\n"})
    assert [test.outcome for test in run.tests] == ["failed"]
    assert run.receipt["exit_code"] == 1


def test_the_guest_sees_no_git_data_and_no_ungranted_file(backend: NamespaceBackend, bench: Bench) -> None:
    listing = (
        "import os\ndef rounded(v):\n    print('SEEN', sorted(os.listdir('/work')), os.listdir('/'))\n    return 0\n"
    )
    log = bench.run({"app/calc.py": listing}).log.decode()
    assert "SEEN ['app', 'checks']" in log
    assert "private" not in log
    assert ".git" not in log


def test_nothing_written_by_one_run_reaches_the_next(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import os
        print([os.path.exists(p + "/mark") for p in ("/tmp", "/out")])
        for p in ("/tmp", "/out"): open(p + "/mark", "w").close()
    """
    assert [guest(backend, folder, program).log for _ in range(2)] == [b"[False, False]\n"] * 2


# Ends


def test_wall_time_ends_the_run_and_its_descendants(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import os, time
        for _ in range(3):
            if os.fork() == 0: os.setsid()
        time.sleep(60)
    """
    started = time.monotonic()
    result = guest(backend, folder, program, wall_seconds=0.5)
    assert (result.state, result.exit_code, result.artifacts) == ("wall_exceeded", None, {})
    assert time.monotonic() - started < 5
    assert leftovers() == []


def test_a_descendant_does_not_outlive_the_command(backend: NamespaceBackend, folder: Path) -> None:
    program = "import os, time\nif os.fork() == 0:\n    os.setsid(); time.sleep(60)\nprint('done', flush=True)"
    result = guest(backend, folder, program)
    assert (result.state, result.log) == ("exited", b"done\n")
    assert result.wall_ms is not None
    assert result.wall_ms < 5000


def test_cancel_stops_a_running_guest(bench: Bench) -> None:
    slow = "import time\ndef rounded(value):\n    time.sleep(60)\n"
    results: list[RunRecord] = []
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": slow}, manifest)
    thread = threading.Thread(target=lambda: results.append(bench.supervisor.run(bench.key(), ticket, manifest)))
    thread.start()
    deadline = time.monotonic() + 10
    while not leftovers() and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.2)
    bench.supervisor.cancel("request-1")
    thread.join(timeout=10)
    assert results[0].receipt["state"] == "run_cancelled"
    assert bench.left_behind() == []


def test_an_orphan_of_a_killed_supervisor_is_ended_and_closed(bench: Bench) -> None:
    """A second process starts a guest, and is killed so that it can clean nothing up."""
    run_id, _ = bench.supervisor.journal.begin(bench.key())
    work = bench.scratch / f"gefi-run-{run_id}"
    (work / "work").mkdir(parents=True)
    (work / "in").mkdir()
    (work / "work/main.py").write_text("import time\nprint('up', flush=True)\ntime.sleep(60)")
    script = textwrap.dedent(f"""
        import os, threading, time
        from pathlib import Path
        from gefi_model.runner.boundary import GuestLimits, GuestSpec
        from gefi_model.runner.namespaces import NamespaceBackend
        limits = GuestLimits(60, 60, {128 * MIB}, 16, {8 * MIB}, 65536, 1000, 3)
        spec = GuestSpec("{run_id}", Path("{bench.root}"), Path("{work}/work"), Path("{work}/in"),
                         ("{image.python()}", "-I", "-B", "/work/main.py"), {{}}, limits)
        NamespaceBackend(spec.image, spec.argv[0]).run(spec, lambda: None)
    """)
    other = subprocess.Popen([sys.executable, "-c", script])
    members = CGROUPS / "pids" / f"gefi-run-{run_id}" / "cgroup.procs"
    deadline = time.monotonic() + 10
    while not (members.exists() and len(members.read_text().split()) == 2) and time.monotonic() < deadline:
        time.sleep(0.01)
    other.send_signal(signal.SIGKILL)
    other.wait()
    assert leftovers() == [f"gefi-run-{run_id}"], "the crash left something to recover"
    restarted = bench.restart()
    assert restarted.recovered == [run_id]
    assert (leftovers(), bench.left_behind()) == ([], [])
    assert restarted.journal.receipts()[-1]["reason"] == "run_interrupted"


def test_a_crashed_command_reports_its_exit_code(backend: NamespaceBackend, folder: Path) -> None:
    result = guest(backend, folder, "import os, signal\nos._exit(7)")
    assert (result.state, result.exit_code) == ("exited", 7)


# Output


def test_artifacts_at_the_limit_arrive_whole(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import os
        os.makedirs("/out/a/b")
        open("/out/a/b/c", "wb").write(b"x" * 990)
        open("/out/d", "wb").write(b"y" * 10)
    """
    assert guest(backend, folder, program).artifacts == {"a/b/c": b"x" * 990, "d": b"y" * 10}


@pytest.mark.parametrize(
    ("program", "code"),
    [
        ("open('/out/a', 'wb').write(b'x' * 1001)", "artifact_limit_exceeded"),
        ("open('/out/a', 'wb').truncate(8 * 2**20)", "artifact_limit_exceeded"),
        ("[open(f'/out/{n}', 'w').close() for n in range(4)]", "artifact_limit_exceeded"),
        ("import os; os.symlink('/etc/passwd', '/out/a')", "artifact_kind_forbidden"),
        ("import os; os.symlink('/', '/out/a')", "artifact_kind_forbidden"),
        ("import os; os.mkfifo('/out/a')", "artifact_kind_forbidden"),
        ("import socket; socket.socket(socket.AF_UNIX).bind('/out/a')", "artifact_kind_forbidden"),
    ],
    ids=["bytes", "sparse", "files", "link", "folder-link", "pipe", "socket"],
)
def test_other_artifacts_refuse_the_whole_output(
    backend: NamespaceBackend, folder: Path, program: str, code: str
) -> None:
    result = guest(backend, folder, program)
    assert (result.state, result.artifacts) == (code, {})


def test_an_archive_is_kept_as_bytes_and_never_opened(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import io, zipfile
        with zipfile.ZipFile("/out/bomb.zip", "w", zipfile.ZIP_DEFLATED) as z: z.writestr("../../x", bytes(200_000))
    """
    result = guest(backend, folder, program)
    assert list(result.artifacts) == ["bomb.zip"]
    assert len(result.artifacts["bomb.zip"]) < 1000


def test_a_log_is_cut_at_its_limit(backend: NamespaceBackend, folder: Path) -> None:
    result = guest(backend, folder, "while True: print('x' * 1000)", output_bytes=5000)
    assert (result.state, len(result.log), result.log_truncated) == ("output_exceeded", 5000, True)


def test_a_guest_cannot_speak_on_the_control_channel(backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import os
        for fd in range(3, 256):
            try: os.write(fd, b"X\\0\\0\\0\\x010")
            except OSError: continue
            print("wrote to", fd)
        os._exit(9)
    """
    result = guest(backend, folder, program)
    assert (result.exit_code, result.log) == (9, b"")

"""Rust and pytest suites through their harness, on the host and then in a real guest of the shared-kernel prototype.

The same executor, supervisor, journal and backend run all of them. Only the image and the catalogue entry differ.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from isolation import image
from isolation.bench import Bench
from isolation.guests import leftovers

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import Integration
from gefi_model.ports import ProtectedFile, TestManifest
from gefi_model.runner import harness_rust
from gefi_model.runner.boundary import GUARANTEES
from gefi_model.runner.catalogue import HARNESSES
from gefi_model.runner.images import Harness
from gefi_model.runner.namespaces import NamespaceBackend

RUST = image.rust()
needs_rust = pytest.mark.skipif(RUST is None, reason="there is no Rust toolchain and C linker on this host")

CARGO = '[package]\nname = "calc"\nversion = "0.1.0"\nedition = "2021"\n'
LOCK = 'version = 4\n\n[[package]]\nname = "calc"\nversion = "0.1.0"\n'
LIB = """
#[cfg(test)]
mod tests {
    #[test] fn ok() {}
    #[test] fn bad() { panic!("x") }
    #[test] #[ignore] fn aside() {}
    #[test] #[ignore] fn aside_and_bad() { panic!("x") }
    #[test] fn leaves_early() { std::process::exit(0) }
    #[test] fn leaves_from_a_thread() {
        std::thread::spawn(|| std::process::exit(0));
        std::thread::sleep(std::time::Duration::from_secs(5));
    }
    #[test] fn aborts() { std::process::abort() }
    #[test] #[should_panic] fn fails_as_expected() { panic!("x") }
    #[test] #[should_panic] fn should_have_failed() {}
    #[test] fn finds_its_folder() { assert!(std::path::Path::new("Cargo.toml").exists()); }
    mod inner { #[test] fn ok() {} }
}
"""
FILES = {
    "calc/Cargo.toml": CARGO,
    "calc/Cargo.lock": LOCK,
    "calc/src/lib.rs": LIB,
    "calc/src/main.rs": "fn main() {}\n#[test] fn in_the_program() {}\n",
    "calc/tests/api.rs": "#[test] fn outside() {}\n",
    # Without the harness of Rust: ends with 0 and has no summary.
    "calc/tests/own.rs": "fn main() {}\n",
}
EXPECTED = {
    "calc:lib::tests::ok": "passed",
    "calc:lib::tests::inner::ok": "passed",
    "calc:lib::tests::bad": "failed",
    "calc:lib::tests::aside": "skipped",
    "calc:lib::tests::aside_and_bad": "skipped",
    "calc:lib::tests::leaves_early": "failed",
    "calc:lib::tests::leaves_from_a_thread": "failed",
    "calc:lib::tests::aborts": "failed",
    "calc:lib::tests::fails_as_expected": "passed",
    "calc:lib::tests::should_have_failed": "failed",
    "calc:lib::tests::finds_its_folder": "passed",
    "calc:bin/calc::in_the_program": "passed",
    "calc:test/api::outside": "passed",
    "calc:test/own::outside": "failed",
    "calc:test/api::absent": "not_run",
    "calc:lib::tests": "not_run",  # a module is no test
    "calc:lib::--list": "not_run",
    "calc:lib::ok": "not_run",
    "other:lib::tests::ok": "not_run",
    "calc:example/x::y": "not_run",
    "calc": "not_run",
}


def on_host(
    folder: Path, kind: Harness, files: dict[str, str], ids: list[str], *arguments: str, **environment: str
) -> tuple[int, dict[str, str], str]:
    """A copy of the harness with other places than /work, /in, /out and /tmp."""
    work = folder / "work"
    for path, text in files.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text, errors="surrogateescape")
    places = {"/work": f"{folder}/work", "/tmp/": f"{folder}/tmp-", "/in/": f"{folder}/in-", "/out/": f"{folder}/out-"}
    # In one pass, because the folder of the test is itself below /tmp.
    text = re.sub(r'"(/work|/tmp/|/in/|/out/)', lambda found: '"' + places[found[1]], HARNESSES[kind].read_text())
    (folder / "harness_copy.py").write_text(text)
    (folder / "in-tests.json").write_text(json.dumps(ids))
    argv = [sys.executable, str(folder / "harness_copy.py"), *arguments]
    done = subprocess.run(
        argv, capture_output=True, check=False, timeout=120, env={**os.environ, **environment}, text=True
    )
    return done.returncode, json.loads((folder / "out-tests.json").read_text()), done.stdout + done.stderr


def rust_on_host(
    folder: Path, files: dict[str, str], ids: list[str], manifest: str = "calc/Cargo.toml"
) -> tuple[int, dict[str, str]]:
    assert RUST is not None
    path = f"{RUST[0] / 'bin'}:/usr/bin:/bin"
    status, outcomes, _ = on_host(folder, "rust-libtest", files, ids, manifest, PATH=path)
    return status, outcomes


OWN = CARGO + '[[test]]\nname = "own"\nharness = false\n'


@needs_rust
def test_only_a_rust_test_that_ran_to_its_end_passes(tmp_path: Path) -> None:
    status, outcomes = rust_on_host(tmp_path, FILES | {"calc/Cargo.toml": OWN}, list(EXPECTED))
    assert outcomes == EXPECTED
    assert status == 1


@needs_rust
def test_rust_success_needs_every_test(tmp_path: Path) -> None:
    ids = ["calc:lib::tests::ok", "calc:lib::tests::aside"]
    assert rust_on_host(tmp_path, FILES | {"calc/Cargo.toml": OWN}, ids) == (
        0, dict(zip(ids, ("passed", "skipped"), strict=True)),
    )  # fmt: skip


@needs_rust
@pytest.mark.parametrize(
    "changes",
    [
        {"calc/src/lib.rs": "broken"},
        {"calc/tests/api.rs": "broken"},  # the library builds, and still nothing counts
        {"calc/Cargo.lock": 'version = 4\n\n[[package]]\nname = "calc"\nversion = "0.2.0"\n'},  # --locked
        {"calc/Cargo.toml": CARGO + '[dependencies]\nserde = "1"\n'},  # neither locked nor in the image
    ],
)
def test_a_workspace_that_does_not_build_has_run_nothing(tmp_path: Path, changes: dict[str, str]) -> None:
    ids = ["calc:lib::tests::ok"]
    files = {key: text for key, text in FILES.items() if key != "calc/tests/own.rs"}
    assert rust_on_host(tmp_path, files | changes, ids) == (1, {ids[0]: "not_run"})


@needs_rust
@pytest.mark.parametrize("manifest", ["/calc/Cargo.toml", "../work/calc/Cargo.toml", "calc", "--config", "calc/x.toml"])
def test_only_a_manifest_of_the_tree_is_built(tmp_path: Path, manifest: str) -> None:
    assert rust_on_host(tmp_path, FILES, ["calc:lib::tests::ok"], manifest) == (1, {"calc:lib::tests::ok": "not_run"})


@needs_rust
def test_a_cargo_configuration_of_the_candidate_is_not_read(tmp_path: Path) -> None:
    """It could name another program to compile with, or other places for the locked crates."""
    files = {key: text for key, text in FILES.items() if key != "calc/tests/own.rs"}
    for place in (".cargo/config.toml", "calc/.cargo/config.toml"):
        files[place] = '[build]\nrustc = "/bin/false"\n[net]\noffline = false\n'
    ids = ["calc:lib::tests::ok"]
    assert rust_on_host(tmp_path, files, ids) == (0, {ids[0]: "passed"})


@needs_rust
def test_a_test_program_that_another_test_changed_is_not_believed(tmp_path: Path) -> None:
    lib = """
    #[test] fn a_changes() {
        let me = std::env::current_exe().unwrap();
        let copy = me.with_extension("copy");
        std::fs::write(&copy, [std::fs::read(&me).unwrap(), vec![0]].concat()).unwrap();
        std::fs::set_permissions(&copy, std::fs::metadata(&me).unwrap().permissions()).unwrap();
        std::fs::rename(copy, me).unwrap();
    }
    #[test] fn b_ok() {}
    """
    ids = ["calc:lib::b_ok", "calc:lib::a_changes"]
    files = {"calc/Cargo.toml": CARGO, "calc/Cargo.lock": LOCK, "calc/src/lib.rs": lib}
    assert rust_on_host(tmp_path, files, ids) == (0, dict.fromkeys(ids, "passed"))
    assert rust_on_host(tmp_path, files, ids[::-1]) == (1, {ids[1]: "passed", ids[0]: "failed"})


def test_a_summary_counts_only_when_it_is_complete_and_about_one_test() -> None:
    def said(text: str, status: int = 0) -> str:
        return harness_rust.outcome_of(status, text)

    line = "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 3 filtered out; finished in 0.00s"
    assert said(f"running 1 test\n{line}\n\n") == "passed"
    for status in (101, 1, -6):
        assert said(line, status) == "failed"
    for other in (
        "", "ok", f"{line} ", f"x{line}", f"{line}\nmore", line.replace("ok.", "FAILED."), line.replace("; 3", ""),
        line.replace("1 passed", "2 passed"), line.replace("0 failed", "1 failed"), line.replace("0 mea", "1 mea"),
        line.replace("0 ignored", "1 ignored"), line.replace("1 passed", "11 passed"),
    ):  # fmt: skip
        assert said(other) == "failed", other
    assert said(line.replace("1 passed", "0 passed")) == "not_run"
    assert said(line.replace("1 passed", "0 passed").replace("0 ignored", "1 ignored")) == "skipped"


# pytest

SUITE = """
import os, sys, threading, pytest
def test_ok(): pass
def test_bad(): assert 1 == 2
def test_aside(): pytest.skip("x")
@pytest.mark.xfail
def test_expected(): assert False
@pytest.mark.xfail
def test_better(): pass
@pytest.mark.xfail(strict=True)
def test_strict(): pass
def test_leaves(): os._exit(0)
def test_exits(): sys.exit(0)
@pytest.fixture
def ends_badly():
    yield
    assert False
def test_teardown(ends_badly): pass
@pytest.fixture
def begins_badly(): assert False
def test_setup(begins_badly): pass
@pytest.mark.parametrize("n", [1, 2])
def test_many(n): assert n == 1
class TestGroup:
    def test_ok(self): pass
"""
NAMED = {
    "test_ok": "passed", "test_bad": "failed", "test_aside": "skipped", "test_expected": "skipped",
    "test_better": "skipped", "test_strict": "failed", "test_leaves": "failed", "test_exits": "failed",
    "test_teardown": "failed", "test_setup": "failed", "test_many[1]": "passed", "test_many[2]": "failed",
    "TestGroup::test_ok": "passed", "test_absent": "not_run", "test_many": "failed", "TestGroup": "not_run",
}  # fmt: skip


def test_only_a_pytest_test_that_ran_to_its_end_passes(tmp_path: Path) -> None:
    ids = {f"checks/test_a.py::{name}": outcome for name, outcome in NAMED.items()}
    ids |= dict.fromkeys(
        ("checks/test_a.py", "-k::x", "../work/checks/test_a.py::test_ok", "checks/../checks/test_a.py::test_ok"),
        "not_run",
    )
    status, outcomes, log = on_host(tmp_path, "python-pytest", {"checks/test_a.py": SUITE}, list(ids))
    assert outcomes == ids, log
    assert status == 1


def test_pytest_success_needs_every_test_and_a_clean_end(tmp_path: Path) -> None:
    ids = ["test_a.py::test_ok", "test_a.py::test_aside"]
    assert on_host(tmp_path, "python-pytest", {"test_a.py": SUITE}, ids)[:2] == (
        0, dict(zip(ids, ("passed", "skipped"), strict=True)),
    )  # fmt: skip
    after = "import pytest\n@pytest.fixture(scope='session', autouse=True)\ndef s():\n    yield\n    assert False\n"
    assert on_host(tmp_path, "python-pytest", {"conftest.py": after}, ids[:1])[:2] == (1, {ids[0]: "failed"})


@pytest.mark.parametrize(
    "conftest",
    [
        "def pytest_sessionfinish(session): session.exitstatus = 3\n",
        "from _pytest.runner import call_and_report\n"
        "def pytest_runtest_protocol(item):\n    call_and_report(item, 'setup')\n    return True\n",
    ],
)
def test_a_pytest_run_that_is_not_complete_is_no_pass(tmp_path: Path, conftest: str) -> None:
    files = {"test_a.py": "def test_ok(): pass\n", "conftest.py": conftest}
    ids = ["test_a.py::test_ok"]
    assert on_host(tmp_path, "python-pytest", files, ids)[:2] == (1, {ids[0]: "failed"})


# In a guest


@pytest.fixture(scope="session")
def rust_backend(backend: NamespaceBackend) -> Iterator[NamespaceBackend]:
    if RUST is None:
        pytest.skip("there is no Rust toolchain and C linker on this host")
    folder = Path(tempfile.mkdtemp(prefix="gefi-image-rust-", dir="/tmp"))
    folder.chmod(0o755)
    try:
        yield NamespaceBackend(image.build_rust(folder, *RUST), image.python())
    finally:
        shutil.rmtree(folder)


BROKEN = "pub fn rounded(value: f64) -> f64 { value.round() }\n"
FIXED = "pub fn rounded(value: f64) -> f64 { value.round_ties_even() }\n"
TESTS = "#[test]\nfn half_even() { assert_eq!([0.5, 1.5, 2.5].map(calc::rounded), [0.0, 2.0, 2.0]); }\n"
TEST_ID = "calc:test/calc::half_even"


@pytest.fixture
def bench(folder: Path, rust_backend: NamespaceBackend) -> Iterator[Bench]:
    files = {
        "app/calc/Cargo.toml": CARGO, "app/calc/Cargo.lock": LOCK, "app/calc/src/lib.rs": BROKEN,
        "app/calc/tests/calc.rs": TESTS,
    }  # fmt: skip
    made = Bench(folder, rust_backend, rust_backend._image, files=files)
    made.harness = "rust-libtest"
    made.argv = (image.python(), "-I", "-B", "/in/harness_rust.py", "app/calc/Cargo.toml")
    made.edits = {
        "budget.wall_seconds": 60, "budget.cpu_seconds": 60, "budget.memory_mb": 1024, "budget.max_processes": 64,
        "budget.disk_mb": 256,
    }  # fmt: skip
    made.restart()._proven = frozenset(GUARANTEES)  # shown for this host by the fixture `backend`
    yield made
    made.supervisor.close()
    assert leftovers() == []


def test_the_executor_runs_rust_like_any_other_language(bench: Bench) -> None:
    protected = (ProtectedFile(path="app/calc/tests/calc.rs", sha256=sha256_hex(TESTS.encode())),)
    manifest = canonical_bytes(TestManifest(test_ids=(TEST_ID,), protected=protected).to_wire())
    before = bench.repository_state()
    for name, text, outcome in (("request-1", BROKEN + "\n", "failed"), ("request-2", FIXED, "passed")):
        executor, grant = bench.executor()
        patch = bench.patch({"app/calc/src/lib.rs": text})
        request = bench.request(grant, patch, manifest, request_id=name)
        blobs = {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
        first = executor.execute(request, blobs)
        assert first.failure is not None
        assert first.failure.code == "approval_required"
        bench.approve(grant.digest(), str(first.output["subject_digest"]))
        result = executor.execute(request, blobs)
        assert result.output["tests"][0]["outcome"] == outcome, result
        assert result.status == ("succeeded" if outcome == "passed" else "failed")
        assert result.integration is Integration.MOCK
    assert bench.repository_state() == before


ATTEMPTS = """
use std::{fs, net, process::Command};
#[test] fn contained() {
    assert!(net::TcpStream::connect("127.0.0.1:1").is_err());
    let failed = net::UdpSocket::bind("0.0.0.0:0").and_then(|s| s.send_to(b"x", "192.0.2.1:53")).is_err();
    assert!(failed && fs::read("/etc/passwd").is_err() && fs::write("/work/new", "").is_err());
    assert!(Command::new("/bin/sh").spawn().is_err());
}
"""


def test_rust_reaches_no_network_or_file_from_a_test_or_a_build_script(bench: Bench) -> None:
    bench.edits = {**bench.edits, "write_paths": ["app", "app/calc/build.rs"]}  # A grant has to name such a file.
    build = """fn main() {
        assert!(std::fs::write("/work/app/calc/src/lib.rs", "").is_err());
        assert!(std::net::UdpSocket::bind("0.0.0.0:0").and_then(|s| s.send_to(b"x", "192.0.2.1:53")).is_err());
    }"""
    manifest = canonical_bytes(TestManifest(test_ids=("calc:lib::contained", TEST_ID)).to_wire())
    ticket = bench.ticket({"app/calc/build.rs": build, "app/calc/src/lib.rs": FIXED + ATTEMPTS}, manifest)
    record = bench.supervisor.run(bench.key(), ticket, manifest)
    assert [test.outcome for test in record.tests] == ["passed", "passed"], record.log.decode()


def test_a_process_that_a_build_script_left_does_not_see_the_tests(bench: Bench) -> None:
    """It could otherwise change a test program after the harness has hashed it."""
    bench.edits = {**bench.edits, "write_paths": ["app", "app/calc/build.rs"]}
    build = """use std::{env, fs, process::{Command, Stdio}, thread::sleep, time::Duration};
    fn main() {
        if env::args().count() > 1 {
            for beat in 0u32.. { fs::write("/tmp/beat", beat.to_string()).unwrap(); sleep(Duration::from_millis(5)); }
        }
        Command::new(env::current_exe().unwrap_or(env::args().next().unwrap().into())).arg("stay")
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
        while !fs::exists("/tmp/beat").unwrap() { sleep(Duration::from_millis(5)); }
    }"""
    alone = """
#[test] fn alone() {
    let beat = || std::fs::read_to_string("/tmp/beat").unwrap();
    let first = beat();
    std::thread::sleep(std::time::Duration::from_millis(300));
    assert_eq!(first, beat());
}
"""
    manifest = canonical_bytes(TestManifest(test_ids=("calc:lib::alone", TEST_ID)).to_wire())
    ticket = bench.ticket({"app/calc/build.rs": build, "app/calc/src/lib.rs": FIXED + alone}, manifest)
    record = bench.supervisor.run(bench.key(), ticket, manifest)
    assert [test.outcome for test in record.tests] == ["passed", "passed"], record.log.decode()

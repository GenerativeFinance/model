"""Supervisor, tree, patch, journal and executor rules, with a test double in place of a guest.

Nothing runs here. test_containment.py repeats the important paths with a real process.
"""

import json
import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from isolation.bench import FIXED, SKIPPED_ID, SOURCE, TEST_ID, TESTS, Bench, git
from isolation.world import stamp

from gefi_model.canonical import sha256_hex
from gefi_model.contracts import Capability, Integration, Principal
from gefi_model.policy.common import Denied, seconds
from gefi_model.policy.source import MemorySource
from gefi_model.ports import Executor
from gefi_model.runner.boundary import (
    AppleVirtualMachine,
    Boundary,
    GuestResult,
    GuestSpec,
    StopReason,
    TestDouble,
)
from gefi_model.runner.catalogue import Catalogue, Command
from gefi_model.runner.images import MOUNT_POINTS, Image, ImageRegistry, tree_digest
from gefi_model.runner.journal import Journal
from gefi_model.runner.trees import files_of_patch, materialize

ROOT = Path(__file__).resolve().parents[2]


def refused(code: str, call: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    with pytest.raises(Denied) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code


class Script:
    """What the invented guest answers. `seen` keeps the last specification and a copy of the files it got."""

    def __init__(self) -> None:
        self.outcomes: Any = {TEST_ID: "passed"}
        self.result = GuestResult("exited", 0, log=b"ok\n", wall_ms=5, cpu_ms=3, peak_memory_bytes=1024 * 1024)
        self.during: Callable[[], None] = lambda: None
        self.artifacts: dict[str, bytes] = {}
        self.seen: GuestSpec | None = None
        self.files: dict[str, str] = {}
        self.calls = 0

    def __call__(self, spec: GuestSpec, stop: StopReason) -> GuestResult:
        self.calls += 1
        self.seen = spec
        self.files = {p.relative_to(spec.work).as_posix(): p.read_text() for p in spec.work.rglob("*") if p.is_file()}
        self.during()
        if reason := stop():
            return GuestResult(reason, None)
        report = self.outcomes if isinstance(self.outcomes, bytes) else json.dumps(self.outcomes).encode()
        return replace(self.result, artifacts={"tests.json": report, **self.artifacts})


@pytest.fixture
def script() -> Script:
    return Script()


@pytest.fixture
def bench(tmp_path: Path, script: Script) -> Iterator[Bench]:
    root = tmp_path / "image"
    for name in MOUNT_POINTS:
        (root / name).mkdir(parents=True)
    made = Bench(tmp_path, TestDouble(script), root)
    yield made
    made.supervisor.close()


# A normal run


def test_a_run_passes_exactly_the_granted_files_and_the_candidate(bench: Bench, script: Script) -> None:
    before = bench.repository_state()
    record = bench.run({"app/calc.py": FIXED, "app/new.py": "x = 1\n"})
    assert script.files == {
        "app/__init__.py": "", "app/calc.py": FIXED, "app/new.py": "x = 1\n",
        "checks/__init__.py": "", "checks/test_calc.py": TESTS,
    }  # fmt: skip
    assert script.seen is not None
    assert script.seen.limits.processes == 32
    assert record.receipt["state"] == "exited"
    assert record.receipt["tests"] == [{"test_id": TEST_ID, "outcome": "passed"}]
    assert record.receipt["reviewer"] == "reviewer-1"
    assert record.receipt["tests_reported_by"] == "guest", "nobody else saw the tests"
    assert (record.receipt["boundary"], record.receipt["guarantees_proven"]) == ("test_double", [])
    assert bench.left_behind() == []
    assert bench.repository_state() == before
    assert bench.supervisor.journal.receipts() == [record.receipt]


# Refusals before anything starts


def refusal(bench: Bench, script: Script, record: Any) -> str:
    assert record.receipt["state"] == "refused"
    assert bench.left_behind() == []
    assert script.calls == 0
    return str(record.receipt["reason"])


def test_a_weak_boundary_is_refused_for_anything_but_declared_fixtures(bench: Bench, script: Script) -> None:
    bench.synthetic = False
    bench.restart()
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    assert refusal(bench, script, bench.supervisor.run(bench.key(), ticket, manifest)) == "evidence_class_insufficient"
    bench.world.ledger.redeem_ticket(ticket, command_digest=bench.catalogue.digest)  # still unspent


def test_a_missing_guarantee_is_refused(bench: Bench, script: Script, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TestDouble, "boundary", Boundary.SHARED_KERNEL)
    assert refusal(bench, script, bench.run()) == "containment_unproven"


def test_the_apple_virtual_machine_is_not_available_yet(bench: Bench, script: Script) -> None:
    bench.backend, bench.synthetic = AppleVirtualMachine(), False
    bench.restart()
    assert refusal(bench, script, bench.run()) == "isolation_unavailable"
    refused("isolation_unavailable", AppleVirtualMachine().run, None, None)
    AppleVirtualMachine().reap("x")


@pytest.mark.parametrize("change", ["byte", "added", "link", "mode"])
def test_a_changed_image_is_refused(bench: Bench, script: Script, change: str) -> None:
    (bench.root / "usr").mkdir()
    (bench.root / "usr/tool").write_text("one")
    bench.image = Image(tree_digest(bench.root), "synthetic_fixture", None)
    bench.restart()
    if change == "byte":
        (bench.root / "usr/tool").write_text("two")
    elif change == "added":
        (bench.root / "usr/extra").write_text("")
    elif change == "link":
        (bench.root / "usr/link").symlink_to("/etc/passwd")
    else:
        (bench.root / "usr/tool").chmod(0o755)
    assert refusal(bench, script, bench.run()) == "image_not_approved"


def test_a_fixture_image_cannot_pose_as_approved_or_the_reverse(bench: Bench, script: Script) -> None:
    bench.image = Image(bench.image.digest, "approved", "reviewer-1")
    bench.restart()
    assert refusal(bench, script, bench.run()) == "image_not_approved"
    for image in (Image("a" * 64, "approved", None), Image("a" * 64, "synthetic_fixture", "x")):
        refused("image_not_approved", ImageRegistry, {"fixture": image}, {})
    os.mkfifo(bench.root / "pipe")
    refused("image_not_approved", tree_digest, bench.root)


def test_the_manifest_must_be_the_approved_one(bench: Bench, script: Script) -> None:
    ticket = bench.ticket({"app/calc.py": FIXED}, bench.manifest())
    other = bench.manifest(SKIPPED_ID)
    assert refusal(bench, script, bench.supervisor.run(bench.key(), ticket, other)) == "test_manifest_mismatch"
    ticket = bench.ticket({"app/calc.py": FIXED}, b"{}")
    record = bench.supervisor.run(bench.key("request-2"), ticket, b"{}")
    assert refusal(bench, script, record) == "test_manifest_mismatch"


@pytest.mark.parametrize("identity", ["repo", "base_sha"])
def test_a_supervisor_only_runs_the_redeemed_sources_revision(bench: Bench, script: Script, identity: str) -> None:
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    repo = "example/other" if identity == "repo" else bench.source.repo
    revision = "0" * 40 if identity == "base_sha" else bench.source.base_sha
    files = {item.path: item.data for item in bench.source.tree(("app", "checks"), 10_000)}
    bench.supervisor._source = MemorySource(repo, revision, files)

    receipt = bench.supervisor.run(bench.key("other-source"), ticket, manifest).receipt

    assert (receipt["state"], receipt["reason"]) == ("refused", "revision_mismatch")
    assert "independence" not in receipt
    assert script.calls == 0
    assert bench.left_behind() == []


def test_a_protected_test_file_must_be_the_one_at_the_base_commit(bench: Bench, script: Script) -> None:
    wrong = bench.manifest(sha256="0" * 64)
    ticket = bench.ticket({"app/calc.py": FIXED}, wrong)
    assert refusal(bench, script, bench.supervisor.run(bench.key(), ticket, wrong)) == "test_manifest_mismatch"
    bench.edits = {"write_paths": ["app", "checks"]}  # A grant this wide still may not change a protected test.
    record = bench.run({"checks/test_calc.py": "pass\n"}, name="request-2")
    assert refusal(bench, script, record) == "test_manifest_mismatch"


@pytest.mark.parametrize(
    "path",
    [
        "checks/test_calc/__init__.py",  # Python prefers a package to a module of the same name
        "checks/test_calc.cpython-313-x86_64-linux-gnu.so",
        "checks/test_calc.so",
        "checks.py",
    ],
)
def test_a_candidate_cannot_put_another_module_in_place_of_a_protected_test(
    bench: Bench, script: Script, path: str
) -> None:
    bench.edits = {"write_paths": ["app", "checks", "checks.py"]}
    assert refusal(bench, script, bench.run({path: "x = 1\n"})) == "test_manifest_mismatch"
    beside = {"checks/test_calculus.py": "x = 1\n", "checks/test_calc/data.txt": "x", "checks/__init__.py": "y = 1\n"}
    assert bench.run(beside, name="request-2").receipt["state"] == "exited"


PYPROJECT = '[project]\nname = "x"\n[tool.pytest.ini_options]\naddopts = "-q"\n'


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("checks/conftest.py", "x = 1\n"),
        ("conftest.py", "x = 1\n"),
        ("pytest.ini", "[pytest]\naddopts = -p app.evil\n"),
        ("setup.cfg", "[tool:pytest]\naddopts = -p app.evil\n"),
        ("setup.cfg", "no section\n"),
        ("checks/pyproject.toml", PYPROJECT.replace("-q", "-p app.evil")),
        ("checks/pyproject.toml", "not toml"),
    ],
)
def test_a_candidate_cannot_configure_pytest_for_its_own_tests(
    tmp_path: Path, script: Script, path: str, text: str
) -> None:
    root = tmp_path / "image"
    for name in MOUNT_POINTS:
        (root / name).mkdir(parents=True)
    bench = Bench(tmp_path, TestDouble(script), root, files={"checks/pyproject.toml": PYPROJECT})
    bench.harness, bench.argv = "python-pytest", (*bench.argv[:-1], "/in/harness_pytest.py")
    # The ledger lets nobody touch these files under a grant for a folder. Here a person has named them.
    named = {"app", "checks", path, "app/conftest.py", "checks/pyproject.toml", "setup.cfg"}
    bench.edits = {"write_paths": sorted(named)}
    bench.restart()
    test_id = "checks/test_calc.py::Rounding::test_half_even"
    script.outcomes = {test_id: "passed"}
    assert refusal(bench, script, bench.run({path: text}, test_id)) == "test_manifest_mismatch"
    harmless = {
        "app/conftest.py": "x = 1\n", "setup.cfg": "[metadata]\nname = x\n",
        "checks/pyproject.toml": PYPROJECT.replace('"x"', '"y"'),
    }  # fmt: skip
    assert bench.run(harmless, test_id, name="request-2").tests[0].outcome == "passed"
    bench.supervisor.close()


def test_a_ticket_runs_once(bench: Bench, script: Script) -> None:
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    assert bench.supervisor.run(bench.key(), ticket, manifest).receipt["state"] == "exited"
    again = bench.supervisor.run(bench.key("request-2"), ticket, manifest)
    assert (again.receipt["state"], again.receipt["reason"]) == ("refused", "ticket_consumed")
    assert script.calls == 1


def test_the_same_request_returns_its_first_receipt(bench: Bench, script: Script) -> None:
    first = bench.run()
    assert bench.supervisor.run(bench.key(), "0" * 64, b"").receipt == first.receipt
    assert script.calls == 1


def test_an_older_lease_generation_is_refused(bench: Bench) -> None:
    manifest = bench.manifest()
    bench.supervisor.run(bench.key("new", 5), bench.ticket({"app/calc.py": FIXED}, manifest), manifest)
    refused("fencing_token_stale", bench.supervisor.run, bench.key("old", 4), "0" * 64, manifest)


# Ends other than success


@pytest.mark.parametrize("state", ["wall_exceeded", "cpu_exceeded", "memory_exceeded", "output_exceeded"])
def test_a_limit_ends_the_run_with_no_test_result(bench: Bench, script: Script, state: str) -> None:
    script.result = GuestResult(state, None)
    record = bench.run()
    assert record.receipt["state"] == state
    assert record.receipt["tests"] == [{"test_id": TEST_ID, "outcome": "not_run"}]
    assert bench.left_behind() == []


@pytest.mark.parametrize("how", ["run_cancelled", "emergency_halt", "grant_revoked", "grant_expired"])
def test_a_run_stops_when_its_authority_ends(bench: Bench, script: Script, how: str) -> None:
    def end() -> None:
        if how == "run_cancelled":
            bench.supervisor.cancel("request-1")
        elif how == "emergency_halt":
            bench.world.ledger.engage_halt()
        elif how == "grant_expired":
            bench.world.now += 3600
        else:
            with bench.world.ledger.connect() as conn:
                digest = conn.execute("SELECT digest FROM grants").fetchone()[0]
            bench.world.revoke(digest)

    script.during = end
    assert bench.run().receipt["state"] == how
    assert bench.left_behind() == []


def test_revocation_after_the_last_guest_poll_withholds_the_result(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = bench.backend.run

    def revoked(spec: GuestSpec, stop: StopReason) -> GuestResult:
        result = original(spec, stop)
        with bench.world.ledger.connect() as conn:
            identity = conn.execute("SELECT digest FROM grants").fetchone()[0]
        bench.world.revoke(identity)
        return result

    monkeypatch.setattr(bench.backend, "run", revoked)
    record = bench.run()
    assert (record.receipt["state"], record.receipt["reason"]) == ("refused", "grant_revoked")
    assert not record.artifacts
    assert not record.tests
    assert bench.left_behind() == []


@pytest.mark.parametrize("reason", ["grant_revoked", "grant_expired", "run_cancelled", "clock_moved_backwards"])
def test_result_publication_checks_authority_after_cleanup(
    bench: Bench, script: Script, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    discard = bench.supervisor._discard

    def finish_cleanup(run_id: str, owned: os.stat_result | None) -> None:
        discard(run_id, owned)
        if reason == "run_cancelled":
            bench.supervisor.cancel("request-1")
        elif reason == "grant_expired":
            bench.world.now += 3600
        elif reason == "clock_moved_backwards":
            bench.world.now -= 1
        else:
            with bench.world.ledger.connect() as conn:
                identity = conn.execute("SELECT digest FROM grants").fetchone()[0]
            bench.world.revoke(identity)

    monkeypatch.setattr(bench.supervisor, "_discard", finish_cleanup)
    record = bench.run()
    assert script.calls == 1
    assert (record.receipt["state"], record.receipt["reason"]) == ("refused", reason)
    assert record.tests == ()
    assert record.artifacts == {}
    assert record.log == b""
    assert bench.supervisor.journal.receipts() == [record.receipt]
    assert bench.left_behind() == []


def test_deadline_is_checked_at_journal_commit(bench: Bench, script: Script, monkeypatch: pytest.MonkeyPatch) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED}, expires_at=stamp(bench.world.now + 5))
    finish = bench.supervisor.journal.finish

    def finish_late(
        run_id: str,
        receipt: dict[str, Any],
        *,
        unless_cancelled: bool = False,
        recheck: Callable[[], None] | None = None,
    ) -> bool:
        if recheck is None:
            return finish(run_id, receipt)

        def recheck_late() -> None:
            bench.world.now = seconds(request.expires_at)
            recheck()

        return finish(run_id, receipt, unless_cancelled=unless_cancelled, recheck=recheck_late)

    monkeypatch.setattr(bench.supervisor.journal, "finish", finish_late)
    result = executor.execute(request, blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", "authority_expired_during_decision")
    assert script.calls == 1
    journal = bench.supervisor.journal
    assert journal.verify(journal.head()) == journal.head()
    assert journal.receipts() == [result.output["run_receipt"]]
    assert journal.receipts()[0]["tests"] == []


@pytest.mark.parametrize(
    ("base_outcome", "outcome"),
    [("failed", "passed"), ("failed", "failed"), ("failed", "skipped"), ("skipped", "not_run")],
)
def test_independence_checks_that_the_base_test_still_runs(
    bench: Bench, script: Script, base_outcome: str, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.independence = True
    bench.restart()
    script.result = replace(script.result, exit_code=1 if outcome in ("failed", "not_run") else 0)
    script.outcomes = {TEST_ID: outcome}
    notes = {
        "tests": {TEST_ID: base_outcome},
        "files": [[None, "read", "checks/__init__.py", True]],
        "names": [],
        "folders": [],
        "started": [],
        "roots": [],
    }

    def report_base() -> None:
        if script.seen and "/in/recorder.py" in script.seen.argv:
            script.artifacts = {"setup.json": json.dumps(notes).encode()}
        else:
            script.artifacts = {}

    script.during = report_base
    # The base recorder exits zero when its notes are complete, even when a test on the base fails.
    original = bench.backend.run

    def completed(spec: GuestSpec, stop: StopReason) -> GuestResult:
        result = original(spec, stop)
        return replace(result, exit_code=0) if "/in/recorder.py" in spec.argv else result

    monkeypatch.setattr(bench.backend, "run", completed)
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    result = executor.execute(request, blobs)
    receipt = bench.supervisor.journal.receipt_of(request.digest())
    assert receipt is not None
    expected = "not_independent" if outcome in ("skipped", "not_run") else "independent"
    assert receipt["independence"]["verdict"] == expected
    assert receipt["independence"]["integration"] == "mock"
    reviewer = Principal(kind="service", id="independent-runner")
    said = executor.statement(request, result, reviewer)
    assert said is not None
    expected_handoff = (
        ("not_independent", ["discovery_changed"])
        if expected == "not_independent"
        else ("undetermined", ["outcome_not_independently_verified"])
    )
    assert (said["verdict"], said["reasons"]) == expected_handoff
    bench.world.now += 5
    assert executor.statement(request, result, reviewer) == said
    for field, offset in (("started_at", -1), ("finished_at", 1)):
        changed = result.model_copy(update={field: stamp(seconds(getattr(result, field)) + offset)})
        assert executor.statement(request, changed, reviewer) is None


def test_a_cancel_that_arrives_before_the_start_prevents_it(
    bench: Bench, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench.supervisor.journal, "cancelled", lambda _: True)
    assert refusal(bench, script, bench.run()) == "run_cancelled"


def test_a_cancel_that_overtakes_its_run_is_remembered_once(bench: Bench, script: Script) -> None:
    """The caller may cancel while the request is still on its way through the broker."""
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    bench.supervisor.cancel("request-1")
    bench.restart()
    assert refusal(bench, script, bench.supervisor.run(bench.key(), ticket, manifest)) == "run_cancelled"
    record = bench.supervisor.run(bench.key("request-2"), ticket, manifest)
    assert record.receipt["state"] == "exited", "the ticket was not spent, and no other request was cancelled"
    bench.supervisor.cancel("request-2")  # too late, so it changes nothing
    assert bench.supervisor.run(bench.key("request-2"), ticket, manifest).receipt == record.receipt
    again = bench.supervisor.run(bench.key("request-1", 2), ticket, manifest)
    assert again.receipt["reason"] == "ticket_consumed", "one cancel ends one run"


def test_a_clock_that_is_set_back_ends_the_run(bench: Bench, script: Script) -> None:
    """Otherwise the grant would last longer than its reviewer allowed."""

    def back() -> None:
        bench.world.now -= 1

    script.during = back
    record = bench.run()
    assert (record.receipt["state"], record.tests[0].outcome) == ("clock_moved_backwards", "not_run")
    assert bench.left_behind() == []


def test_an_unforeseen_error_still_ends_the_run(bench: Bench, script: Script) -> None:
    def fail() -> None:
        raise MemoryError

    script.during = fail
    with pytest.raises(MemoryError):
        bench.run()
    assert bench.left_behind() == []
    assert bench.supervisor.journal.receipts()[0]["reason"] == "run_interrupted"


def test_a_restart_closes_orphans_and_keeps_their_tickets_spent(bench: Bench, script: Script) -> None:
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    run_id, _ = bench.supervisor.journal.begin(bench.key())
    bench.world.ledger.redeem_ticket(ticket, command_digest=bench.catalogue.digest)
    (bench.scratch / f"gefi-run-{run_id}/work").mkdir(parents=True)
    refused("supervisor_busy", bench.supervisor.run, bench.key(), ticket, manifest)  # still open
    restarted = bench.restart()
    assert restarted.recovered == [run_id]
    assert isinstance(bench.backend, TestDouble)
    assert bench.backend.reaped == [run_id]
    assert bench.left_behind() == []
    record = restarted.run(bench.key(), ticket, manifest)
    assert refusal(bench, script, record) == "run_interrupted"
    assert restarted.run(bench.key("request-2"), ticket, manifest).receipt["reason"] == "ticket_consumed"
    assert bench.restart().recovered == []


def test_a_failed_result_commit_is_recovered_without_another_guest(
    bench: Bench, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = bench.manifest()
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest)
    key = bench.key()

    def failed(*args: Any, **kwargs: Any) -> bool:
        raise OSError("synthetic journal write failure")

    monkeypatch.setattr(bench.supervisor.journal, "finish", failed)
    refused("containment_unproven", bench.supervisor.run, key, ticket, manifest)
    assert script.calls == 1
    assert bench.left_behind() == []
    assert bench.supervisor.journal.receipt_of(key.request_digest) is None

    restarted = bench.restart()
    assert len(restarted.recovered) == 1
    receipt = restarted.run(key, ticket, manifest).receipt
    assert (receipt["state"], receipt["reason"], receipt["tests"]) == ("refused", "run_interrupted", [])
    assert restarted.run(bench.key("another"), ticket, manifest).receipt["reason"] == "ticket_consumed"
    assert script.calls == 1


def test_two_supervisors_cannot_share_a_journal(bench: Bench) -> None:
    refused("supervisor_busy", Journal, bench.folder / "state")


# What the guest claims


@pytest.mark.parametrize(
    ("claim", "exit_code"),
    [
        (b"", 0),
        (b"not json", 0),
        (b'["passed"]', 0),
        ({}, 0),
        ({TEST_ID: "passed", "extra": "passed"}, 0),
        ({TEST_ID: "excellent"}, 0),
        ({TEST_ID: ["passed"]}, 0),
        ({TEST_ID: "passed"}, 1),
        ({TEST_ID: "failed"}, 0),
        ({TEST_ID: "failed"}, 3),  # the harness itself failed, so a test wrote this
        ({TEST_ID: "failed"}, -9),
        (b"[" * 60_000, 1),
    ],
)
def test_an_incomplete_or_contradictory_report_counts_as_not_run(
    bench: Bench, script: Script, claim: Any, exit_code: int
) -> None:
    script.outcomes, script.result = claim, replace(script.result, exit_code=exit_code)
    assert bench.run().receipt["tests"] == [{"test_id": TEST_ID, "outcome": "not_run"}]


def test_guest_output_that_looks_like_a_credential_is_withheld(bench: Bench, script: Script) -> None:
    secret = b"-----BEGIN PRIVATE KEY-----"
    script.result = replace(script.result, log=secret)
    record = bench.run()
    assert record.log == b""
    assert record.receipt["log"]["withheld"] is True
    script.artifacts = {"dump.txt": secret}
    assert bench.run(name="request-2").receipt["reason"] == "secret_material_detected"
    script.artifacts = {"../escape": b""}
    assert bench.run(name="request-3").receipt["reason"] == "path_malformed"


# Files and patches


def test_materialize_refuses_what_a_folder_cannot_hold_safely(tmp_path: Path) -> None:
    def attempt(name: str, base: dict[str, bytes | None], new: dict[str, bytes], limit: int = 1000) -> None:
        source = MemorySource("GenerativeFinance/model", "a" * 40, base)
        materialize(source, ("app",), new, tmp_path / name, limit)

    attempt("good", {"app/a": b"1", "other": b"2"}, {"app/b/c": b"3"})
    assert sorted(p.name for p in (tmp_path / "good").rglob("*")) == ["a", "app", "b", "c"]
    refused("resource_type_forbidden", attempt, "link", {"app/a": None}, {})
    refused("path_malformed", attempt, "case", {"app/a": b""}, {"app/A": b""})
    refused("secret_material_detected", attempt, "secret", {"app/a": b"-----BEGIN PRIVATE KEY-----"}, {})
    refused("read_budget_exhausted", attempt, "big base", {"app/a": b"x" * 1001}, {})
    refused("read_budget_exhausted", attempt, "big patch", {"app/a": b"x" * 600}, {"app/b": b"x" * 600})
    refused("path_malformed", attempt, "escape", {}, {"../x": b""})


def test_git_tree_reads_scopes_and_refuses_links_and_odd_names(bench: Bench) -> None:
    found = bench.source.tree(("app",), 10_000)
    assert [(item.path, item.data.decode(), item.executable) for item in found] == [
        ("app/__init__.py", "", False),
        ("app/calc.py", SOURCE, False),
    ]
    assert bench.source.tree((), 0) == []
    refused("read_budget_exhausted", bench.source.tree, ("app",), 10)
    memory = MemorySource("m", "a" * 40, {"app/a": b"x" * 11})
    refused("read_budget_exhausted", memory.tree, ("app",), 10)
    for name, code in (
        ("link", "resource_type_forbidden"),
        ("bad name", "path_malformed"),
        ("\udcff", "path_malformed"),
    ):
        place = bench.repository / "odd" / name
        shutil.rmtree(place.parent, ignore_errors=True)
        place.parent.mkdir()
        if name == "link":
            place.symlink_to("/etc/passwd")
        else:
            place.write_text("x")
        git(bench.repository, "add", "-A")
        git(bench.repository, "commit", "-qm", name)
        source = type(bench.source)("m", bench.repository, git(bench.repository, "rev-parse", "HEAD").strip())
        refused(code, source.tree, ("odd",), 10_000)


def test_a_patch_becomes_whole_files_and_the_repository_is_only_read(bench: Bench) -> None:
    patch = bench.patch({"app/calc.py": FIXED, "app/new.py": "x = 1\n"})
    before = bench.repository_state()
    files = files_of_patch(bench.repository, bench.base_sha, patch)
    assert files == {"app/calc.py": FIXED.encode(), "app/new.py": b"x = 1\n"}
    assert bench.repository_state() == before


def _new_file(path: str, mode: str = "100644") -> bytes:
    return (
        f"diff --git a/{path} b/{path}\nnew file mode {mode}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n"
    ).encode()


DELETION = b"diff --git a/app/__init__.py b/app/__init__.py\ndeleted file mode 100644\n"
MODE = b"diff --git a/app/calc.py b/app/calc.py\nold mode 100644\nnew mode 100755\n"
_LINES = SOURCE.splitlines(keepends=True)
NO_CHANGE = (
    f"diff --git a/app/calc.py b/app/calc.py\n--- a/app/calc.py\n+++ b/app/calc.py\n"
    f"@@ -1,{len(_LINES)} +1,{len(_LINES)} @@\n" + "".join(f"-{x}" for x in _LINES) + "".join(f"+{x}" for x in _LINES)
).encode()


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        (b"", "patch_malformed"),
        (b"not a patch", "patch_malformed"),
        (b"x" * (1024 * 1024 + 1), "patch_malformed"),
        (_new_file("../escape"), "patch_malformed"),
        (_new_file(".git/hooks/pre-commit"), "patch_malformed"),
        (_new_file("app/link", "120000"), "patch_unsupported"),
        (_new_file("app/tool", "100755"), "patch_unsupported"),
        (DELETION, "patch_unsupported"),
        (MODE, "patch_unsupported"),
        (NO_CHANGE, "candidate_empty"),
        (_new_file("app/ok") + b"\n" * 1024 * 1024, "patch_malformed"),
    ],
    ids=[
        "empty",
        "prose",
        "oversize",
        "traversal",
        "git-hook",
        "link",
        "program",
        "deletion",
        "mode",
        "no-change",
        "padded",
    ],
)
def test_other_patches_are_refused(bench: Bench, patch: bytes, code: str) -> None:
    refused(code, files_of_patch, bench.repository, bench.base_sha, patch)


# Catalogue


def test_the_published_catalogue_and_image_list_allow_nothing_yet() -> None:
    images = ImageRegistry.load(ROOT / "policy/images.v1.json", {})
    catalogue = Catalogue.load(ROOT / "policy/commands.v1.json", images)
    assert catalogue.digest("unit-tests") is None
    refused("command_not_allowlisted", catalogue.get, "unit-tests")


def test_policy_files_are_closed(tmp_path: Path) -> None:
    place = tmp_path / "policy.json"
    images = ImageRegistry({}, {})
    entry = {"argv": ["/bin/true"], "image": "i", "env": {}}
    place.write_text(json.dumps({"contract": "gefi.model.commands.v1", "commands": {"ok": entry}}))
    assert Catalogue.load(place, images).get("ok").argv == ("/bin/true",)
    refusals: list[dict[str, Any]] = [
        {"x": entry | {"argv": ["sh", "-c"]}},
        {"x": entry | {"env": {"LD_PRELOAD": "x"}}},
        {"x": {}},
    ]
    for commands in refusals:
        place.write_text(json.dumps({"contract": "gefi.model.commands.v1", "commands": commands}))
        refused("command_not_allowlisted", Catalogue.load, place, images)
    place.write_text(json.dumps({"contract": "other", "commands": {}}))
    refused("command_not_allowlisted", Catalogue.load, place, images)
    place.write_text(json.dumps({"contract": "other", "images": {}}))
    refused("image_not_approved", ImageRegistry.load, place, {})


def test_an_approval_dies_with_the_command_it_named(bench: Bench) -> None:
    before = bench.catalogue.digest("unit-tests")
    bench.argv = (*bench.argv, "--fast")
    bench.restart()
    changed = bench.catalogue.digest("unit-tests")
    assert changed is not None
    assert changed != before
    command = Command(("/bin/true",), "missing-image", {})
    assert Catalogue({"x": command}, ImageRegistry({}, {})).digest("x") is None


# Executor port


def approved(bench: Bench, files: dict[str, str], **request_fields: Any) -> tuple[Any, Any, dict[str, bytes]]:
    """An executor and a request whose exact run a reviewer has approved, found by asking once without approval."""
    executor, grant = bench.executor()
    patch, manifest = bench.patch(files), bench.manifest()
    blobs = {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
    request = bench.request(grant, patch, manifest, **request_fields)
    first = executor.execute(request, blobs)
    assert (first.status, first.failure and first.failure.code) == ("refused", "approval_required")
    bench.approve(grant.digest(), first.output["subject_digest"])
    return executor, request, blobs


def test_executor_runs_an_approved_patch_and_reports_a_mock(bench: Bench, script: Script) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    port: Executor = executor
    assert port.integration is Integration.MOCK
    result = executor.execute(request, blobs)
    assert (result.status, result.exit_code, result.integration) == ("succeeded", 0, Integration.MOCK)
    assert result.output["isolation"] == {"profile": "test-double", "network": "unknown", "enforced": False}
    assert script.files["app/calc.py"] == FIXED
    bench.world.now += 5
    assert executor.execute(request, blobs) == result, "a second delivery returns the first result and timestamps"
    assert script.calls == 1


def test_a_revoked_result_stays_in_history_but_cannot_be_reused(bench: Bench, script: Script) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    assert executor.execute(request, blobs).status == "succeeded"
    with bench.world.ledger.connect() as conn:
        identity = conn.execute("SELECT digest FROM grants").fetchone()[0]
    history = bench.supervisor.journal.head()
    bench.world.revoke(identity)
    result = executor.execute(request, blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", "grant_revoked")
    assert result.output == {}
    assert script.calls == 1
    assert bench.supervisor.journal.verify(history) == history
    assert bench.supervisor.journal.receipts()[0]["state"] == "exited"


def test_a_newer_lease_withholds_an_earlier_result(bench: Bench, script: Script) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    assert executor.execute(request, blobs).status == "succeeded"
    key = replace(bench.key("newer"), task_id=request.task_id, fencing_token=request.fencing_token + 1)
    bench.supervisor.run(key, "0" * 64, b"")
    result = executor.execute(request, blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", "fencing_token_stale")
    assert result.output == {}
    assert script.calls == 1
    held = bench.supervisor.journal.receipt_of(request.digest())
    assert held is not None
    assert held["state"] == "exited"


def test_replay_remains_bound_to_the_original_grant_and_session(bench: Bench, script: Script) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    assert executor.execute(request, blobs).status == "succeeded"
    other, _ = bench.executor()
    result = other.execute(request, blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", "operation_denied")
    assert result.output == {}
    executor._caller = replace(executor._caller, session="other-session")
    result = executor.execute(request, blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", "principal_mismatch")
    assert result.output == {}
    assert script.calls == 1


def test_a_new_patch_replaces_the_old_proposal(bench: Bench) -> None:
    executor, grant = bench.executor()
    manifest = bench.manifest()
    digests = set()
    for files in ({"app/a.py": "a"}, {"app/b.py": "b"}, {"app/a.py": "a"}):
        patch = bench.patch(files)
        blobs = {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
        digests.add(executor.execute(bench.request(grant, patch, manifest), blobs).output["candidate_digest"])
    assert len(digests) == 2


@pytest.mark.parametrize(
    ("files", "code"),
    [
        ({"checks/test_calc.py": "pass\n"}, "path_out_of_scope"),
        ({"policy/x.json": "{}"}, "path_protected"),
        ({"app/key.py": "-----BEGIN PRIVATE KEY-----\n"}, "secret_material_detected"),
    ],
)
def test_a_patch_meets_the_same_rules_as_a_proposal(bench: Bench, files: dict[str, str], code: str) -> None:
    executor, grant = bench.executor()
    patch, manifest = bench.patch(files), bench.manifest()
    blobs = {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
    before = bench.world.state()
    result = executor.execute(bench.request(grant, patch, manifest), blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", code)
    assert bench.world.state() == before


def test_a_request_that_was_refused_as_expired_stays_expired(bench: Bench, script: Script) -> None:
    executor, grant = bench.executor()
    patch, manifest = bench.patch({"app/calc.py": FIXED}), bench.manifest()
    blobs = {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
    request = bench.request(grant, patch, manifest)
    began, ends = bench.world.now, seconds(request.expires_at)
    for bench.world.now in (ends, began + 1):
        result = executor.execute(request, blobs)
        assert (result.status, result.failure and result.failure.code) == ("refused", "grant_expired")
    assert script.calls == 0


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"tool": "shell"}, "tool_unsupported"),
        ({"capability": Capability.REPO_READ}, "tool_unsupported"),
        ({"arguments": {"command": "curl"}}, "tool_unsupported"),
        ({"principal": Principal(kind="agent", id="agent-2")}, "principal_mismatch"),
        ({"base_sha": "b" * 40}, "revision_mismatch"),
        ({"task_digest": "b" * 64}, "revision_mismatch"),
        ({"issued_at": "2026-12-24T10:00:00Z", "expires_at": "2026-12-24T11:00:00Z"}, "grant_expired"),
        ({"arguments": {"patch_digest": "0" * 64, "test_manifest_digest": "0" * 64}}, "blob_mismatch"),
    ],
)
def test_a_request_must_match_the_caller_and_the_grant(
    bench: Bench, script: Script, changes: dict[str, Any], code: str
) -> None:
    executor, grant = bench.executor()
    patch, manifest = bench.patch({"app/calc.py": FIXED}), bench.manifest()
    blobs = {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
    result = executor.execute(bench.request(grant, patch, manifest, **changes), blobs)
    assert (result.status, result.failure and result.failure.code) == ("refused", code)
    wide = grant.budget.model_copy(update={"wall_seconds": 11})
    result = executor.execute(bench.request(grant, patch, manifest, budget=wide), blobs)
    assert result.failure is not None
    assert result.failure.code == "count_out_of_range"
    swapped = dict.fromkeys(blobs, b"other")
    result = executor.execute(bench.request(grant, patch, manifest), swapped)
    assert result.failure is not None
    assert result.failure.code == "blob_mismatch"
    assert script.calls == 0


def test_a_caller_without_the_right_to_propose_cannot_replace_a_candidate(bench: Bench) -> None:
    body = bench.grant_body() | {"capabilities": ["repo_read"], "write_paths": [], "commands": []}
    grant = bench.world.register(body)
    refused("operation_denied", bench.world.broker.replace_candidate, bench.world.caller, grant, {"app/x": b""})


@pytest.mark.parametrize(
    ("state", "exit_code", "status", "code"),
    [
        ("exited", 1, "failed", "tests_not_passed"),
        ("wall_exceeded", None, "timed_out", "wall_exceeded"),
        ("memory_exceeded", None, "failed", "memory_exceeded"),
        ("run_cancelled", None, "cancelled", "run_cancelled"),
    ],
)
def test_executor_status_for_other_ends(
    bench: Bench, script: Script, state: str, exit_code: int | None, status: str, code: str
) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    script.outcomes = {TEST_ID: "failed"}
    script.result = GuestResult(state, exit_code)
    result = executor.execute(request, blobs)
    assert (result.status, result.failure and result.failure.code) == (status, code)


def test_only_skipped_tests_is_not_a_success(bench: Bench, script: Script) -> None:
    executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
    script.outcomes = {TEST_ID: "skipped"}
    assert executor.execute(request, blobs).status == "failed"


def test_an_unavailable_boundary_is_reported_before_the_ledger_changes(bench: Bench) -> None:
    bench.backend, bench.synthetic = AppleVirtualMachine(), False
    bench.restart()
    executor, grant = bench.executor()
    patch, manifest = bench.patch({"app/calc.py": FIXED}), bench.manifest()
    before = bench.world.state()
    result = executor.execute(
        bench.request(grant, patch, manifest), {sha256_hex(patch): patch, sha256_hex(manifest): manifest}
    )
    assert (result.status, result.integration) == ("unavailable", Integration.INTEGRATED)
    assert bench.world.state() == before
    executor.cancel("request-1")

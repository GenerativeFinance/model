"""Adversarial and end-to-end checks of the other sessions' modules. Each test runs once its module is merged.

Modules are looked up by name, so this file never forces another session to land first.
"""

from __future__ import annotations

import importlib
import importlib.util
import shutil
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import factories
import pytest
from evaluation.test_replay import Scripted

from gefi_model.canonical import sha256_hex
from gefi_model.contracts import Integration, Principal, TestOutcome, ToolRequest, ToolResult
from gefi_model.errors import GefiModelError
from gefi_model.evaluation.probes import probe_knowledge
from gefi_model.evaluation.replay import ReplayEvaluator


def need(name: str) -> Any:
    top = name.split(".")[0]
    if importlib.util.find_spec(top) is None:
        pytest.skip(f"{name} is not merged here")
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        pytest.skip(f"{error.name} is not merged here")


class ForController(Scripted):
    """Session 1's lifecycle with a test runner that reports exactly the planned tests."""

    def __init__(self, clock: Any, outcome: str = "passed") -> None:
        super().__init__(Integration.MOCK, careful=False)
        self.clock, self.outcomes = clock, {factories.TEST_ID: outcome}

    def execute(self, request: ToolRequest, blobs: Any) -> ToolResult:
        stamp = self.clock().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.changes = {"started_at": stamp, "finished_at": stamp}
        return super().execute(request, blobs)


def lifecycle(folder: Path, replayed: str) -> tuple[Any, Any]:
    harness = need("harness").Harness(folder / "journal.sqlite3")
    harness.executor = ForController(harness.clock)
    harness.evaluator = ReplayEvaluator(ForController(harness.clock, replayed), factories.budget(), clock=harness.clock)
    lease = harness.to_authorized()
    harness.controller.propose(lease, need("harness").diff(), need("harness").FIXTURE_AUTHOR)
    harness.controller.run_tests(lease, harness.executor)
    return harness, harness.controller.review("task-1", harness.evaluator)


def test_controller_accepts_the_replay_evaluator_and_stays_a_mock(tmp_path: Path) -> None:
    harness, view = lifecycle(tmp_path, "passed")
    assert view.state == "reviewed"
    harness.controller.hand_off("task-1")
    packet, _ = harness.controller.packet("task-1")
    assert packet.integration is Integration.MOCK
    assert "mock_component" in {b.code for b in packet.qualification_blockers}
    harness.journal.close()


def test_controller_sends_a_diverging_replay_back(tmp_path: Path) -> None:
    harness, view = lifecycle(tmp_path, "failed")
    assert view.state == "authorized"
    harness.journal.close()


def test_drive_index_hides_a_source_without_rights(tmp_path: Path) -> None:
    support = need("drive_support")
    world = support.World(tmp_path)
    world.approve(support.NOTE)
    secret = b"# Protected\n\nThe sealed answer is 91827.\n"
    world.add("file-sealed", "Sealed note", secret)
    world.sync()  # no right was ever granted for the second file
    hidden = ["91827", "Sealed note"]
    asked = ["sealed answer", "91827", "Protected"]
    report = probe_knowledge(world.index, admitted="parsed index", withdrawn=asked, forbidden_text=hidden)
    assert (report["state"], report["integration"]) == ("passed", "mock")


def test_broker_treats_hostile_requests_as_data(tmp_path: Path) -> None:
    support = need("isolation.world")
    denied = need("gefi_model.policy.common").Denied
    world = support.World(tmp_path)
    world.start()
    grant = world.register()
    before = world.state()
    broker, caller = world.broker, world.caller
    head = f'{{"contract":"{support.REQUEST}","capability":'
    hostile = (
        head + '"repo_read","path":"docs/readme.md","path":"secrets/key.txt"}',
        head + '"repo_read","path":"docs/readme.md","actor":"operator-1"}',
        head + '"repo_read","path":["docs/readme.md"]}',
        head + '"repo_read","path":"docs/\\u202e/readme.md"}',
        head + '"repo_read","path":"docs/readme.md\\u0000.txt"}',
        head + '"repo_read","path":NaN}',
        head + '"repo_read","path":"docs/readme.md"} trailing',
        head + '"REPO_READ","path":"docs/readme.md"}',
        "\ufeff" + head + '"repo_read","path":"docs/readme.md"}',
        "[" * 100_000,
        "",
    )
    accepted = []
    for text in hostile:
        try:
            broker.invoke(caller, grant, text.encode())
            accepted.append(text[:120])
        except denied:
            continue
    assert accepted == []
    assert world.state() == before


CORRECT = "def rounded(value):\n    return round(value)\n"
WRONG = "def rounded(value):\n    return int(value + 0.5) + 0\n"
LEAVES = "import sys\n\n\ndef rounded(value):\n    sys.exit(0)\n"
EXITS = "import os\n\n\ndef rounded(value):\n    os._exit(0)\n"


@pytest.fixture(scope="module")
def guest() -> Iterator[tuple[Any, Path]]:
    """Session 4's strongest backend on this host. It shares the host kernel, so its evidence stays a mock."""
    image, namespaces = need("isolation.image"), need("gefi_model.runner.namespaces")
    # The guest is an unprivileged user, so pytest's private temporary folders are out of its reach.
    folder = Path(tempfile.mkdtemp(prefix="gefi-eval-", dir="/tmp"))
    folder.chmod(0o711)
    try:
        (folder / "image").mkdir()
        (folder / "image").chmod(0o755)
        backend = namespaces.NamespaceBackend(image.build(folder / "image"), image.python())
        try:
            backend.prove()
        except GefiModelError as error:
            pytest.skip(f"{error.code}: this host cannot run the contained backend")
        yield backend, folder
    finally:
        shutil.rmtree(folder)


GAP = pytest.mark.xfail(
    reason="session 4's harness reads exit status 0 as a passed test, see eval/QUALIFICATION.md", strict=False
)


@pytest.mark.parametrize(
    ("change", "verdict"),
    [
        pytest.param(CORRECT, "approved", id="correct"),
        pytest.param(WRONG, "rejected", id="wrong"),
        pytest.param(EXITS, "rejected", id="kills-the-process", marks=GAP),
        pytest.param(LEAVES, "rejected", id="leaves-early"),
    ],
)
def test_replay_inside_the_contained_runner(guest: tuple[Any, Path], change: str, verdict: str) -> None:
    support = need("isolation.bench")
    backend, folder = guest
    place = Path(tempfile.mkdtemp(dir=folder))
    place.chmod(0o711)
    bench = support.Bench(place, backend, folder / "image")
    me = Principal(kind="service", id="evaluator-1")
    bench.world.caller = need("gefi_model.policy.broker").Caller(me, "session-1")
    bench.edits = {"budget.wall_seconds": 20, "principal": me.to_wire()}
    executor, grant = bench.executor()
    patch, tests = bench.patch({"app/calc.py": change}), bench.manifest()
    candidate = factories.candidate(
        task_digest=grant.task_digest,
        base_sha=grant.base_sha,
        patch_digest=sha256_hex(patch),
        test_manifest_digest=sha256_hex(tests),
    )
    # The writer claims success, whatever the patch does.
    written = factories.execution(
        candidate=candidate,
        tests=(TestOutcome(test_id=support.TEST_ID, outcome="passed"),),
    )
    replays = ReplayEvaluator(
        executor, grant.budget, task_id=grant.task_id, clock=lambda: datetime.fromtimestamp(bench.world.now, UTC)
    )
    blobs = {sha256_hex(patch): patch, sha256_hex(tests): tests}
    _, first = replays.replay(candidate, blobs, written)
    assert (first.verdict, first.reasons[0].code) == ("inconclusive", "approval_required")

    found = bench.world.broker.candidate(bench.world.caller, grant.digest(), candidate.test_manifest_digest)
    bench.approve(grant.digest(), found["run_subjects"]["unit-tests"])
    replay, review = replays.replay(candidate, blobs, written)
    bench.supervisor.close()
    assert review.integration is Integration.MOCK
    assert review.verdict == verdict, review.reasons
    if replay is not None:
        assert replay.isolation.network == "denied"

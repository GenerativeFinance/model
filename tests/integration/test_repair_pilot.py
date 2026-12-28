"""The repair workflow with real Git and real Node, on a synthetic repository that has the same kind of defect.

The code under test is this file's own, so these tests also run where namespaces are not available.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from factories import HUMAN
from node_support import node_or_skip

from gefi_model.canonical import digest
from gefi_model.config import Settings
from gefi_model.controller import Controller, Journal, TaskView
from gefi_model.controller.states import State
from gefi_model.errors import GefiModelError, PolicyError
from gefi_model.pilots.components import PilotExecutor, PilotReplay, Workbench
from gefi_model.pilots.repair import WRITER, candidate_patch, compare_upstream, execute, prepare, verify_pair
from gefi_model.pilots.sandbox import Sandbox, read_tap
from gefi_model.pilots.spec import Pilot, SuiteFile
from gefi_model.pilots.tree import make_patch

ROOT = "platform/apps/web/src"
BROKEN = 'export const rate = (text: string) => Number(text.replace(",", "")) / 100;\n'
FIXED = "export const rate = (text: string) => (/^[0-9.]+$/.test(text) ? Number(text) / 100 : NaN);\n"
CANDIDATE = 'export const rate = (text: string) => (text.includes(",") ? NaN : Number(text) / 100);\n'
HEAD = (
    'import assert from "node:assert/strict";\nimport { test } from "node:test";\nimport { rate } from "./rate.ts";\n'
)
KEEPS = HEAD + 'test("reads a plain rate", () => assert.equal(rate("2.5"), 0.025));\n'
COMMA = 'test("refuses a comma", () => assert.ok(Number.isNaN(rate("2,5"))));\n'
REGRESSION = HEAD + COMMA


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def git(repo: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *identity, "-C", str(repo), *arguments], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = repo / ROOT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Synthetic")
    return git(repo, "rev-parse", "HEAD")


class World:
    def __init__(self, base: Path) -> None:
        self.clone, self.directory = base / "clone", base / "pilot"
        self.clone.mkdir()
        self.directory.mkdir()
        git(self.clone, "init", "-q")
        failing = commit(self.clone, {"rate.ts": BROKEN, "rate.test.mjs": KEEPS})
        fixing = commit(self.clone, {"rate.ts": FIXED, "rate.test.mjs": KEEPS + COMMA})
        self.spec = {
            "pilot_id": "synthetic-repair",
            "title": "Refuse a comma",
            "repo": "GenerativeFinance/gefi",
            "failing_sha": failing,
            "fixing_sha": fixing,
            "load": [ROOT],
            "writable": f"{ROOT}/rate.ts",
            "workdir": "platform/apps/web",
            "node_arguments": [],
            "existing": self.suite("existing", "rate.test.mjs", KEEPS, 1, []),
            "regression": self.suite("regression", "pilot.test.mjs", REGRESSION, 1, [1]),
            "upstream": self.suite("upstream", "upstream.test.mjs", KEEPS + COMMA, 2, [2]),
        }
        (self.directory / "issue.md").write_text("A comma is read as nothing.\n")
        (self.directory / "regression.test.mjs").write_text(REGRESSION)
        (self.directory / "candidate.ts").write_text(CANDIDATE)
        self.state = base / "state.sqlite3"
        self.journal = Journal(self.state)
        self.controller = Controller(self.journal, Settings(), operators=frozenset({HUMAN.id}))
        self.load()

    @staticmethod
    def suite(name: str, file: str, text: str, tests: int, fails: list[int]) -> dict[str, object]:
        names = re.findall(r'(?m)^test\("([^"]+)"', text)
        return {
            "name": name,
            "path": f"{ROOT}/{file}",
            "sha256": sha(text),
            "tests": tests,
            "names_sha256": digest(names),
            "fails_before": fails,
        }

    def load(self) -> None:
        (self.directory / "pilot.json").write_text(json.dumps(self.spec))
        self.bench = Workbench(Pilot(self.directory), self.clone, Sandbox(require_isolation=False))

    def authorize(self) -> TaskView:
        view = prepare(self.controller, self.bench, HUMAN)
        assert view.plan_digest is not None
        assert view.manifest_digest is not None
        return self.controller.authorize(view.task_id, HUMAN, view.plan_digest, view.manifest_digest)

    def run(self, replacement: str | None = None, reviewer: str = "pilot-replay") -> TaskView:
        patch = candidate_patch(self.bench, replacement.encode() if replacement is not None else None)
        return self.submit(patch, reviewer)

    def submit(self, patch: bytes, reviewer: str = "pilot-replay") -> TaskView:
        replay = PilotReplay(self.bench, reviewer=reviewer)
        return execute(self.controller, PilotExecutor(self.bench), replay, patch, "synthetic-repair")


@pytest.fixture
def world(tmp_path: Path) -> World:
    node_or_skip()
    return World(tmp_path)


def test_a_repair_reaches_a_person_and_stops_there(world: World) -> None:
    world.authorize()
    before = git(world.clone, "for-each-ref") + git(world.clone, "status", "--porcelain")
    view = world.run()
    assert view.state is State.AWAITING_HUMAN
    packet, patch = world.controller.packet(view.task_id)
    assert [t.outcome for t in packet.execution.tests] == ["passed", "passed"]
    assert packet.replay.actor != packet.execution.actor
    assert packet.integration == "mock"
    assert {b.code for b in packet.qualification_blockers} == {
        "identity_not_authenticated", "mock_component", "no_model", "exposed_to_fix", "isolation_not_enforced",
        "independence_unknown",
    }  # fmt: skip
    assert compare_upstream(world.bench, patch) == {"upstream#1": "passed", "upstream#2": "passed"}
    # The clone is as it was: nothing was committed, staged or left behind.
    assert git(world.clone, "for-each-ref") + git(world.clone, "status", "--porcelain") == before


def test_nothing_runs_before_a_person_authorizes(world: World) -> None:
    prepare(world.controller, world.bench, HUMAN)
    with pytest.raises(GefiModelError, match="authorize"):
        world.run()


def test_a_candidate_that_changes_nothing_is_refused(world: World) -> None:
    world.authorize()
    with pytest.raises(GefiModelError, match="invalid_patch"):
        world.run(BROKEN)


@pytest.mark.parametrize(
    "replacement",
    [
        BROKEN + "// no change in behaviour\n",
        'export const rate = (text: string) => Number(text.replace(",", ".")) / 100;\n',
        "export const rate = (text: string) => NaN;\n",
        "export const rate = (;\n",
        BROKEN + "process.exit(0);\n",
    ],
    ids=["no-op", "wrong-fix", "breaks-unrelated", "does-not-parse", "exits-early"],
)
def test_a_wrong_candidate_never_reaches_a_person(world: World, replacement: str) -> None:
    world.authorize()
    assert world.run(replacement).state is State.AUTHORIZED
    # The second and last attempt fails as well.
    assert world.run(replacement + "\n").state is State.FAILED
    with pytest.raises(GefiModelError):
        world.controller.packet("synthetic-repair")


@pytest.mark.parametrize("name", ["rate.test.mjs", "pilot.test.mjs", "other.ts"])
def test_a_patch_to_a_test_or_another_file_is_refused(world: World, name: str) -> None:
    world.authorize()
    patch = make_patch(f"{ROOT}/{name}", b"old\n", b"new\n")
    with pytest.raises(GefiModelError, match=r"path_out_of_scope|protected"):
        world.submit(patch)


def test_a_changed_frozen_test_is_noticed(world: World) -> None:
    with (world.directory / "regression.test.mjs").open("a") as file:
        file.write("// weaker\n")
    with pytest.raises(GefiModelError, match="identity_mismatch"):
        world.load()


def test_a_pair_without_the_defect_is_refused(world: World) -> None:
    world.spec["failing_sha"], world.spec["fixing_sha"] = world.spec["fixing_sha"], world.spec["failing_sha"]
    world.spec["upstream"] = world.suite("upstream", "upstream.test.mjs", KEEPS, 1, [])
    world.load()
    report = verify_pair(world.bench)
    assert not report["ok"]
    assert report["checks"]["defect_reproduced"] is False
    with pytest.raises(PolicyError, match="pair_not_verified"):
        prepare(world.controller, world.bench, HUMAN)


def test_a_changed_base_withdraws_the_packet(world: World) -> None:
    world.authorize()
    view = world.run()
    assert view.packet_digest is not None
    with pytest.raises(GefiModelError):
        world.controller.decide(
            view.task_id, HUMAN, packet_digest=view.packet_digest, base_sha="f" * 40, accept=True, reason="x"
        )
    assert world.controller.observe(view.task_id, base_sha="f" * 40).state is State.SUPERSEDED


def test_the_writer_cannot_review_itself(world: World) -> None:
    world.authorize()
    with pytest.raises(PolicyError, match="self_review"):
        world.run(reviewer=WRITER.id)


def test_a_changed_byte_or_a_stale_approval_counts_for_nothing(world: World) -> None:
    world.authorize()
    first = world.run()
    assert first.packet_digest is not None
    lease = world.controller.acquire(first.task_id, WRITER)
    world.controller.revise(lease, "One more comment")
    world.controller.release(lease)
    second = world.run(CANDIDATE + "// reviewed again\n")
    assert second.packet_digest not in (None, first.packet_digest)
    assert second.packet_digest is not None
    with pytest.raises(GefiModelError):
        world.controller.decide(
            first.task_id, HUMAN, packet_digest=first.packet_digest, base_sha=str(world.spec["failing_sha"]),
            accept=True, reason="Approval of the earlier candidate",
        )  # fmt: skip
    assert world.controller.view(first.task_id).state is State.AWAITING_HUMAN


def test_an_incomplete_or_forged_report_counts_as_not_run() -> None:
    suite = SuiteFile(name="s", path="a.mjs", sha256="0" * 64, tests=2, names_sha256=digest(["a", "b"]))
    for text in (
        "",
        "ok 1 - a\n",
        "ok 1 - a\nok 2 - b\nok 2 - b\n",
        "ok 1 - a\nok 3 - c\n",
        "ok 1 - a\nok 2 - a.mjs\n",
    ):
        assert {o.outcome for o in read_tap(text, suite)[0]} == {"not_run"}
    outcomes, asserted = read_tap("ok 1 - a\nnot ok 2 - b\n  code: 'ERR_MODULE_NOT_FOUND'\n", suite)
    assert [o.outcome for o in outcomes] == ["passed", "failed"]
    assert not asserted
    assert read_tap("ok 1 - a\nok 2 - b # SKIP later\n", suite)[0][1].outcome == "skipped"


def test_isolation_hides_the_network_and_the_users_files(tmp_path: Path) -> None:
    node_or_skip()
    try:
        sandbox = Sandbox()
    except GefiModelError:
        pytest.skip("this host has no unprivileged namespaces")
    script = tmp_path / "probe.test.mjs"
    script.write_text(
        'import assert from "node:assert/strict";\nimport { test } from "node:test";\n'
        'import { readdirSync } from "node:fs";\nimport { networkInterfaces } from "node:os";\n'
        'test("closed", async () => {\n'
        '  assert.deepEqual(Object.keys(networkInterfaces()).filter((n) => n !== "lo"), []);\n'
        '  assert.deepEqual(readdirSync("/root"), []);\n  assert.deepEqual(readdirSync("/home"), []);\n'
        '  await assert.rejects(fetch("https://example.com"));\n'
        "  assert.equal(process.env.GEFI_SECRET, undefined);\n});\n"
    )
    os.environ["GEFI_SECRET"] = "synthetic"  # noqa: S105
    try:
        suite = SuiteFile(
            name="probe", path="probe.test.mjs", sha256="0" * 64, tests=1, names_sha256=digest(["closed"])
        )
        assert sandbox.run(tmp_path, ".", (), suite, 30).outcomes[0].outcome == "passed"
    finally:
        del os.environ["GEFI_SECRET"]
    assert sandbox.isolation.network == "denied"
    assert sandbox.isolation.enforced is False

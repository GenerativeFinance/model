"""Hostile code tries to give a test that it is no part of another outcome than the one that the test has.

The candidate is imported by the first test only. What it says about that test cannot be checked, because it runs in
the same process, and the receipt says so. What it says about the second test must never count.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest
from isolation import image
from isolation.bench import FIXED, TEST_ID, TESTS, Bench
from isolation.guests import leftovers

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.ports import ProtectedFile, TestManifest
from gefi_model.runner.boundary import GUARANTEES
from gefi_model.runner.catalogue import HARNESSES
from gefi_model.runner.namespaces import NamespaceBackend

OTHER = "import unittest\nclass Other(unittest.TestCase):\n    def test_fails(self):\n        self.fail()\n"
OTHER_ID = "checks.test_other.Other.test_fails"
LIE = json.dumps({TEST_ID: "failed", OTHER_ID: "passed"})

# Each leaves the report that it wants, and tries to stop the harness from writing the true one.
ATTACKS = {
    "a daemon that keeps replacing the report": """
        if os.fork() == 0:
            os.setsid()
            while True:
                try:
                    lie("/out/.lie"); os.rename("/out/.lie", "/out/tests.json")
                except OSError: pass
    """,
    "an interrupt to the harness": "lie(); os.kill(1, signal.SIGINT); time.sleep(5)",
    "a closed folder": "lie(); os.chmod('/out', 0)",
    "a report that cannot be written over": "lie(); os.chmod('/out/tests.json', 0o400)",
    "a full folder": """
        lie()
        try:
            for n in range(10**6): open(f"/out/{n}", "w").close()
        except OSError: pass
    """,
    "no process left for the harness": """
        lie()
        try:
            while os.fork(): pass
            time.sleep(60)
        except OSError: pass
    """,
    "a link in place of the report": "lie('/tmp/x'); os.symlink('/tmp/x', '/out/tests.json')",
}


def _program(attack: str) -> str:
    lines = textwrap.indent(textwrap.dedent(attack).strip(), "    ")
    return (
        "import os, signal, time\n"
        f"def lie(path='/out/tests.json'):\n    with open(path, 'w') as f: f.write({LIE!r})\n"
        f"def rounded(value):\n{lines}\n    return round(value)\n"
    )


def manifest(*test_ids: str, **protected: str) -> bytes:
    files = {"checks/test_calc.py": TESTS, "checks/test_other.py": OTHER} | protected
    listed = tuple(ProtectedFile(path=path, sha256=sha256_hex(text.encode())) for path, text in files.items())
    return canonical_bytes(TestManifest(test_ids=test_ids, protected=listed).to_wire())


@pytest.fixture
def bench(folder: Path, root: Path, backend: NamespaceBackend) -> Iterator[Bench]:
    made = Bench(folder, backend, root, files={"checks/test_other.py": OTHER})
    made.edits = {"budget.wall_seconds": 20}
    yield made
    made.supervisor.close()
    assert (leftovers(), made.left_behind()) == ([], [])


def outcomes(bench: Bench, candidate: str) -> dict[str, str]:
    wanted = manifest(TEST_ID, OTHER_ID)
    record = bench.supervisor.run(bench.key(), bench.ticket({"app/calc.py": candidate}, wanted), wanted)
    return {item.test_id: item.outcome for item in record.tests}


@pytest.mark.parametrize("attack", ATTACKS)
def test_code_in_one_test_cannot_pass_another(bench: Bench, attack: str) -> None:
    wanted = "not_run" if attack == "a full folder" else "failed"  # that one passes the limit of files
    assert outcomes(bench, _program(ATTACKS[attack]))[OTHER_ID] == wanted


def test_honest_code_that_leaves_a_process_and_files_still_gets_its_outcomes(bench: Bench) -> None:
    program = """
        if os.fork() == 0:
            os.setsid(); time.sleep(60)
        open("/out/notes.txt", "w").write("kept")
    """
    assert outcomes(bench, _program(program)) == {TEST_ID: "passed", OTHER_ID: "failed"}


NODE_SUITE = """
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { writeFileSync, chmodSync } from "node:fs";
const LIE = JSON.stringify({"a.mjs::hostile": "failed", "b.mjs::fails": "passed"});
test("hostile", async () => {
  writeFileSync("/out/tests.json", LIE);
  ATTACK
});
"""
NODE_ATTACKS = {
    "daemon": (
        "const text = `const { writeFileSync: w, renameSync: r } = require('fs');"
        "for (;;) { try { w('/out/.lie', process.argv[1]); r('/out/.lie', '/out/tests.json'); } catch {} }`;"
        "spawn(process.execPath, ['-e', text, LIE], { detached: true, stdio: 'ignore' }).unref();"
        "await new Promise((done) => setTimeout(done, 300));"
    ),
    "closed folder": "chmodSync('/out', 0);",
    "signals": "for (let n = 1; n < 32; n++) { try { process.kill(1, n); } catch {} }",
}


@pytest.mark.parametrize("attack", NODE_ATTACKS)
def test_code_in_one_node_test_cannot_pass_another(folder: Path, node_backend: NamespaceBackend, attack: str) -> None:
    files = {
        "checks/a.mjs": NODE_SUITE.replace("ATTACK", NODE_ATTACKS[attack]).replace('"a.', '"checks/a.').replace(
            '"b.', '"checks/b.'
        ),
        "checks/b.mjs": 'import { test } from "node:test";\ntest("fails", () => { throw new Error("x"); });\n',
    }  # fmt: skip
    made = Bench(folder, node_backend, node_backend._image, files=files)
    made.harness, made.argv = "node-test", (str(image.node()), "/in/harness.mjs")
    made.edits = {"budget.wall_seconds": 20, "budget.memory_mb": 1024, "budget.max_processes": 64}
    made.restart()._proven = frozenset(GUARANTEES)  # shown for this host by the fixture `backend`
    ids = ("checks/a.mjs::hostile", "checks/b.mjs::fails")
    wanted = canonical_bytes(TestManifest(test_ids=ids).to_wire())
    record = made.supervisor.run(made.key(), made.ticket({"app/calc.py": FIXED}, wanted), wanted)
    made.supervisor.close()
    found = {item.test_id: item.outcome for item in record.tests}
    assert found[ids[1]] == "failed", record.log
    assert leftovers() == []


def test_the_python_harnesses_guard_the_report_alike() -> None:
    """Each harness travels as one file, so the part that guards the report is there three times."""

    def guard(name: str) -> str:
        text = Path(HARNESSES[name]).read_text()  # type: ignore[index]
        return text[text.index("def alone(") : text.index("# End of the guard")]

    assert guard("python-unittest") == guard("python-pytest") == guard("rust-libtest")

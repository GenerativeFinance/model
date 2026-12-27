"""Node.js tests through the harness, first on the host and then in a real guest of the shared-kernel prototype."""

from __future__ import annotations

import json
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from isolation import image
from isolation.bench import Bench
from isolation.guests import MIB, leftovers, start, traces

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.ports import ProtectedFile, TestManifest
from gefi_model.runner.boundary import GUARANTEES
from gefi_model.runner.catalogue import HARNESSES
from gefi_model.runner.namespaces import NamespaceBackend

NODE = image.node()
pytestmark = pytest.mark.skipif(NODE is None, reason="there is no Node program on this host")

SUITE = """
import { describe, it, test } from "node:test";
import assert from "node:assert/strict";
test("ok", () => {});
test("bad", () => assert.equal(1, 2));
test("set aside", { skip: true }, () => {});
test("still to do", { todo: true }, () => assert.fail());
test("leaves early", () => process.exit(0));
test("leaves with the status of a pass, unknown to the harness", () => process.exit(7));
test("never ends", () => new Promise(() => {}));
test("same", () => {});
test("same", () => {});
test("a+b (c) [d]", () => {});
test("outer", async (t) => { await t.test("inner", () => {}); });
test("outer fails", async (t) => { await t.test("inner", () => assert.fail()); });
describe("group", () => { it("ok", () => assert.fail()); it("only here", () => {}); });
"""
EXPECTED = {
    "ok": "passed",  # and not the failing "group > ok"
    "bad": "failed",
    "set aside": "skipped",
    "still to do": "skipped",
    "leaves early": "failed",
    "leaves with the status of a pass, unknown to the harness": "failed",
    "never ends": "failed",
    "same": "not_run",
    "a+b (c) [d]": "passed",
    "outer": "passed",
    "outer fails": "failed",
    "group > ok": "failed",
    "group > only here": "passed",
    "only here": "not_run",  # a test is named with its suites
    "group": "not_run",
    "absent": "not_run",
}


def on_host(tmp_path: Path, files: dict[str, str], ids: list[str]) -> tuple[int, dict[str, str]]:
    """The harness has fixed places, so a copy with other places runs on the host."""
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    text = HARNESSES["node-test"].read_text()
    for place in ("/in/tests.json", "/out/tests.json"):
        text = text.replace(f'"{place}"', json.dumps(str(tmp_path / place[1:].replace("/", "-"))))
    (tmp_path / "harness.mjs").write_text(text.replace('"/work"', json.dumps(str(tmp_path))))
    (tmp_path / "in-tests.json").write_text(json.dumps(ids))
    assert NODE is not None
    done = subprocess.run([NODE, str(tmp_path / "harness.mjs")], capture_output=True, check=False, timeout=60)
    return done.returncode, json.loads((tmp_path / "out-tests.json").read_text())


def test_only_a_test_that_ran_to_its_end_passes(tmp_path: Path) -> None:
    status, outcomes = on_host(tmp_path, {"a.test.mjs": SUITE}, [f"a.test.mjs::{name}" for name in EXPECTED])
    assert outcomes == {f"a.test.mjs::{name}": outcome for name, outcome in EXPECTED.items()}
    assert status == 1


def test_success_needs_every_test(tmp_path: Path) -> None:
    ids = ["a.test.mjs::ok", "a.test.mjs::set aside"]
    assert on_host(tmp_path, {"a.test.mjs": SUITE}, ids) == (0, dict(zip(ids, ("passed", "skipped"), strict=True)))


HOOKS = """
import { after, afterEach, describe, test } from "node:test";
describe("ends badly", () => { after(() => { throw new Error("x"); }); test("inner", () => {}); });
describe("each ends badly", () => { afterEach(() => { throw new Error("x"); }); test("inner", () => {}); });
describe("ends well", () => { after(() => {}); test("inner", () => {}); });
test("throws later", () => { setTimeout(() => { throw new Error("x"); }, 20); });
test("nobody waits", () => { Promise.reject(new Error("x")); });
"""


def test_an_error_after_the_test_is_no_pass(tmp_path: Path) -> None:
    wanted = {
        "ends badly > inner": "failed",
        "each ends badly > inner": "failed",
        "ends well > inner": "passed",
        "throws later": "failed",
        "nobody waits": "failed",
    }
    outcomes = on_host(tmp_path, {"a.test.mjs": HOOKS}, [f"a.test.mjs::{name}" for name in wanted])[1]
    assert outcomes == {f"a.test.mjs::{name}": outcome for name, outcome in wanted.items()}
    # Node ends with 0 when only a hook of the whole file fails.
    text = 'import { after, test } from "node:test"; after(() => { throw new Error("x"); }); test("ok", () => {});'
    assert on_host(tmp_path, {"b.test.mjs": text}, ["b.test.mjs::ok"]) == (1, {"b.test.mjs::ok": "failed"})


def test_types_are_removed_by_node_itself(tmp_path: Path) -> None:
    text = 'import { test } from "node:test";\nconst n: number = 1;\ntest("typed", () => { n satisfies number; });\n'
    assert on_host(tmp_path, {"b.test.mts": text}, ["b.test.mts::typed"]) == (0, {"b.test.mts::typed": "passed"})


@pytest.mark.parametrize(
    "name",
    ["../a.test.mjs::ok", "/etc/a.mjs::ok", "-e.mjs::ok", "a.test.mjs", "a.test.mjs::", "a.json::ok", "a.mjs::x::y"],
)
def test_a_name_that_is_no_test_does_not_run(tmp_path: Path, name: str) -> None:
    assert on_host(tmp_path, {"a.test.mjs": SUITE}, [name]) == (1, {name: "not_run"})


def test_a_file_that_does_not_load_has_not_passed(tmp_path: Path) -> None:
    for text in ("throw new Error('x');", "import 'missing';", "process.exit(0);", "syntax error here"):
        assert on_host(tmp_path, {"a.mjs": text}, ["a.mjs::ok"])[1] == {"a.mjs::ok": "failed"}


def test_a_harness_that_fails_says_that_no_report_counts() -> None:
    """There is no /in on the host. The host believes a report only after 0 and 1."""
    done = subprocess.run([str(NODE), str(HARNESSES["node-test"])], capture_output=True, check=False, timeout=60)
    assert done.returncode == 3


# In a guest

CALC = "export const rounded = (value) => Math.round(value);\n"
FIXED = """export const rounded = (value) => {
  const low = Math.floor(value);
  return value - low === 0.5 ? low + (low % 2) : Math.round(value);
};
"""
TESTS = """
import { test } from "node:test";
import assert from "node:assert/strict";
import { rounded } from "../app/calc.mjs";
test("half even", () => assert.deepEqual([0.5, 1.5, 2.5].map(rounded), [0, 2, 2]));
"""
TEST_ID = "checks/calc.test.mjs::half even"


@pytest.fixture
def bench(folder: Path, node_backend: NamespaceBackend) -> Iterator[Bench]:
    made = Bench(folder, node_backend, node_backend._image, files={"app/calc.mjs": CALC, "checks/calc.test.mjs": TESTS})
    made.harness, made.argv = "node-test", (str(NODE), "/in/harness.mjs")
    made.edits = {
        "budget.wall_seconds": 30,
        "budget.cpu_seconds": 20,
        "budget.memory_mb": 512,
        "budget.max_processes": 64,
    }
    made.restart()._proven = frozenset(GUARANTEES)  # shown for this host by the fixture `backend`
    yield made
    made.supervisor.close()
    assert leftovers() == []


def test_the_supervised_run_tells_broken_from_fixed(bench: Bench) -> None:
    protected = (ProtectedFile(path="checks/calc.test.mjs", sha256=sha256_hex(TESTS.encode())),)
    manifest = canonical_bytes(TestManifest(test_ids=(TEST_ID,), protected=protected).to_wire())
    for name, text, outcome in (("request-1", CALC + "\n", "failed"), ("request-2", FIXED, "passed")):
        ticket = bench.ticket({"app/calc.mjs": text}, manifest)
        record = bench.supervisor.run(bench.key(name), ticket, manifest)
        assert [test.outcome for test in record.tests] == [outcome], (record.receipt, record.log)
        assert (record.receipt["harness"], record.receipt["exit_code"]) == ("node-test", int(outcome == "failed"))


ATTEMPTS = """
import net from "node:net";
import dgram from "node:dgram";
import dns from "node:dns/promises";
import fs from "node:fs";
import { spawnSync } from "node:child_process";
const connect = (options) => new Promise((good, bad) => {
  const socket = net.connect(options, () => { socket.destroy(); good(); });
  socket.on("error", bad); socket.setTimeout(1000, () => bad(new Error("silent")));
});
const send = () => new Promise((good, bad) => {
  dgram.createSocket("udp4").send("x", 53, "192.0.2.1", (error) => (error ? bad(error) : good()));
});
const attempts = {
  tcp: () => connect({ host: "127.0.0.1", port: PORT }), tcp6: () => connect({ host: "::1", port: PORT }),
  outside: () => connect({ host: "192.0.2.1", port: 443 }), udp: send, name: () => dns.lookup("example.invalid"),
  fetch: () => fetch("http://127.0.0.1:PORT/"), socket: () => connect({ path: "/run/docker.sock" }),
  file: () => fs.readFileSync("/etc/passwd"), work: () => fs.writeFileSync("/work/new", ""),
  processes: () => fs.readdirSync("/proc/1"), shell: () => { if (spawnSync("/bin/sh", ["-c", "true"]).error) throw 1; },
};
const through = [];
for (const [name, attempt] of Object.entries(attempts)) { try { await attempt(); through.push(name); } catch {} }
console.log(JSON.stringify(through), JSON.stringify(Object.keys(process.env)));
process.exit(0);
"""


def test_node_reaches_no_network_file_or_program(node_backend: NamespaceBackend, folder: Path) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        text = ATTEMPTS.replace("PORT", str(listener.getsockname()[1]))
        argv = (str(NODE), "/work/main.mjs")
        result = start(
            node_backend, folder, argv, {"main.mjs": text}, lambda: None, memory_bytes=512 * MIB, processes=64
        )
        assert (result.state, result.log) == ("exited", b"[] []\n")
        only = text.replace("Object.entries(attempts)", "[['tcp', attempts.tcp], ['file', attempts.file]]")
        outside = subprocess.run(
            [str(NODE), "--input-type=module", "-e", only], capture_output=True, timeout=20, check=True
        )
    assert outside.stdout.startswith(b'["tcp","file"]'), "the attempts work where nothing stops them"


@pytest.mark.parametrize(
    ("program", "limits", "state"),
    [
        ("for (;;) {}", {"cpu_seconds": 0.5}, "cpu_exceeded"),
        ("setInterval(() => {}, 1000);", {"wall_seconds": 1.0}, "wall_exceeded"),
        ("const held = []; for (;;) held.push(Buffer.alloc(2 ** 24, 1));", {}, "memory_exceeded"),
        ("for (;;) console.log('x'.repeat(1000));", {"output_bytes": 5000}, "output_exceeded"),
    ],
)
def test_node_meets_every_limit(
    node_backend: NamespaceBackend, folder: Path, program: str, limits: dict[str, float], state: str
) -> None:
    room = {"memory_bytes": 256 * MIB, "processes": 64, **limits}
    result = start(node_backend, folder, (str(NODE), "/work/main.mjs"), {"main.mjs": program}, lambda: None, **room)
    assert (result.state, result.artifacts) == (state, {})
    assert traces() == []


def test_a_detached_child_of_node_ends_with_it(node_backend: NamespaceBackend, folder: Path) -> None:
    program = """
        import { spawn } from "node:child_process";
        spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { detached: true, stdio: "ignore" }).unref();
        console.log("done");
    """
    argv = (str(NODE), "/work/main.mjs")
    result = start(
        node_backend, folder, argv, {"main.mjs": program}, lambda: None, memory_bytes=512 * MIB, processes=64
    )
    assert (result.state, result.log) == ("exited", b"done\n")
    assert traces() == []

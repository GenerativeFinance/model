"""Builds one Rust workspace offline inside the guest, runs named tests of it and writes /out/tests.json.

    python harness_rust.py platform/services/zk-verifier/Cargo.toml

A test is named `package:lib::path::to::test`, `package:bin/name::…` or `package:test/name::…`. Each one gets a process
of its own. libtest ends with 0 when the code under test leaves early with 0, so the exit code alone is no pass: the
last line has to be libtest's own summary, and it has to count exactly this test.

As with harness.py the report is a claim by the guest. Here the reach is even wider: build scripts and procedural macros
run while the crate is built, as the same user, and could change any test program. The programs are compared before each
test, which stops an accident and not an attacker.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PASSED, FAILED, SKIPPED, NOT_RUN = "passed", "failed", "skipped", "not_run"
WORK, TARGET = "/work", "/tmp/target"  # noqa: S108 - private to this guest
_ID = re.compile(r"([A-Za-z0-9_-]{1,64}):(lib|(?:bin|test)/[A-Za-z0-9_-]{1,64})::([A-Za-z0-9_]+(?:::[A-Za-z0-9_]+)*)")
_MANIFEST = re.compile(r"(?:[A-Za-z0-9_@()+-][A-Za-z0-9_.@()+-]*/)*Cargo\.toml")
_SUMMARY = re.compile(
    r"test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; (\d+) measured; \d+ filtered out; "
    r"finished in [0-9.]+s"
)
_LIBRARIES = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}


def environment() -> dict[str, str]:
    """Nothing of cargo's own is read from the tree. HOME and CARGO_HOME are empty folders of this run."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin"), "HOME": "/tmp/home", "CARGO_HOME": "/tmp/cargo",  # noqa: S108
        "CARGO_TARGET_DIR": TARGET, "CARGO_NET_OFFLINE": "true", "CARGO_INCREMENTAL": "0", "CARGO_TERM_COLOR": "never",
    }  # fmt: skip


def build(manifest: str) -> dict[tuple[str, str], tuple[str, str]]:
    """The test program and the folder of every target, by package and target. Empty when the build failed.

    cargo starts in `/`, so a `.cargo/config.toml` of the candidate is not read. It could name other sources or another
    program to run the tests with. `/.cargo/config.toml` of the image counts: it says where the reviewed crates are.
    """
    place = ("--offline", "--locked", "--manifest-path", f"{WORK}/{manifest}")
    listed = _cargo("metadata", "--format-version", "1", "--no-deps", *place)
    if listed is None:
        return {}
    names = {
        package["id"]: (package["name"], str(Path(package["manifest_path"]).parent))
        for package in json.loads(listed)["packages"]
    }
    built = _cargo("test", "--no-run", "--workspace", "--lib", "--bins", "--tests", "--message-format", "json", *place)
    programs: dict[tuple[str, str], tuple[str, str]] = {}
    for line in (built or "").splitlines():
        message: dict[str, Any] = json.loads(line) if line.startswith("{") else {}
        program = message.get("executable")
        if message.get("reason") != "compiler-artifact" or not program or not message["profile"]["test"]:
            continue
        kind, name = message["target"]["kind"], message["target"]["name"]
        target = "lib" if _LIBRARIES & set(kind) else f"{kind[0]}/{name}"
        package, folder = names[message["package_id"]]
        programs[package, target] = (program, folder)
    return programs


def _cargo(*arguments: str) -> str | None:
    done = subprocess.run(["cargo", *arguments], cwd="/", env=environment(), stdout=subprocess.PIPE, check=False)  # noqa: S603, S607 - the image's cargo
    if done.returncode == 0:
        return done.stdout.decode()
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        rendered = json.loads(line).get("message", {}) if line.startswith("{") else {}
        if isinstance(rendered, dict) and rendered.get("rendered"):
            sys.stderr.write(rendered["rendered"])
    return None


def outcome_of(status: int, output: str) -> str:
    """What one run of one test says. Anything that is not libtest's complete summary for one test is a failure."""
    found = _SUMMARY.fullmatch(output.rstrip("\n").rpartition("\n")[2])
    if found is None:
        return FAILED
    word, *counts = found.groups()
    if status == 0 and word == "ok":
        return {"1000": PASSED, "0010": SKIPPED, "0000": NOT_RUN}.get("".join(counts), FAILED)
    return FAILED


def one(program: str, folder: str, name: str) -> str:
    argv = [program, "--exact", name, "--test-threads", "1", "--color", "never"]
    done = subprocess.run(argv, cwd=folder, stdout=subprocess.PIPE, check=False)  # noqa: S603 - built from the tree
    output = done.stdout.decode("utf-8", "replace")
    sys.stdout.write(output)
    sys.stdout.flush()
    return outcome_of(done.returncode, output)


def digest_of(program: str) -> str:
    with Path(program).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def main(arguments: list[str]) -> int:
    with open("/in/tests.json", encoding="utf-8") as handle:
        test_ids = json.load(handle)
    outcomes = dict.fromkeys(test_ids, NOT_RUN)
    if len(arguments) == 1 and _MANIFEST.fullmatch(arguments[0]):
        programs = build(arguments[0])
        digests = {program: digest_of(program) for program, _ in programs.values()}
        for test_id in test_ids:
            named = _ID.fullmatch(test_id)
            found = programs.get((named[1], named[2])) if named else None
            if named and found:
                program, folder = found
                same = Path(program).exists() and digest_of(program) == digests[program]
                outcomes[test_id] = one(program, folder, named[3]) if same else FAILED
    with open("/out/tests.json", "w", encoding="utf-8") as handle:
        json.dump(outcomes, handle)
    return 0 if set(outcomes.values()) <= {PASSED, SKIPPED} else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

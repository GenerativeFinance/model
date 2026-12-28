"""Run a test that a model proposed: it must fail on the new code and pass on the old.

The test is untrusted code. It runs in the pilot's sandbox, which has no network and no files of the user, and which is
not a qualified executor. A test can still be wrong about what the code should do, so a person reads it.
"""

from __future__ import annotations

import posixpath
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from gefi_model.canonical import digest, sha256_hex
from gefi_model.errors import GefiModelError
from gefi_model.paths import normalize_path
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.spec import SuiteFile

Outcome = Literal["passed", "failed", "crashed", "not_run"]
Standing = Literal["reproduced", "also_before", "not_reproduced", "not_run"]

MAX_TEST_BYTES = 20_000
_NAME = re.compile(r"(?m)^(?:test|it)\(\s*([\"'])((?:(?!\1)[^\\\n])+)\1")
_ANY_TEST = re.compile(r"(?<![\w.])(?:test|it|describe)(?:\.\w+)?\s*\(")
_IMPORT = re.compile(r"\b(?:from|import)\s*\(?\s*([\"'`])([^\"'`\n]*)\1")
_COMPUTED = re.compile(r"\bimport\s*\(\s*(?![\"'])")
_REACHES_OUT = re.compile(r"\b(?:process|globalThis|global|eval|Function|require|WebAssembly|fetch\s*\()\b")
_MODULES = frozenset({"node:test", "node:assert", "node:assert/strict", "node:crypto"})


@dataclass(frozen=True)
class Replayed:
    standing: Standing
    before: Outcome = "not_run"
    after: Outcome = "not_run"
    reason: str = ""


class Replay(Protocol):
    def run(self, before: Mapping[str, str], after: Mapping[str, str], beside: str, test: str) -> Replayed: ...


def refuse_test(test: str, beside: str, files: Mapping[str, str]) -> str | None:
    """Why the test may not run, or None. The sandbox is what holds; this keeps tests plain and readable."""
    if len(test.encode()) > MAX_TEST_BYTES:
        return "the test is too long"
    names = [m[2] for m in _NAME.finditer(test)]
    if not 1 <= len(names) <= 10 or len(_ANY_TEST.findall(test)) != len(names):
        return "the test file needs one to ten top-level tests with plain names"
    if _COMPUTED.search(test) or _REACHES_OUT.search(test):
        return "the test uses something other than the code and its assertions"
    folder = posixpath.dirname(beside)
    used = False
    for match in _IMPORT.finditer(test):
        target = match[2]
        if target in _MODULES:
            continue
        path = posixpath.normpath(posixpath.join(folder, target))
        if not target.startswith(".") or path not in files:
            return "the test imports something other than the code under review"
        used = True
    return None if used else "the test imports no code under review"


class SandboxReplay:
    def __init__(self, sandbox: Sandbox, support: Mapping[str, str] | None = None, seconds: int = 20) -> None:
        """`support` holds helper files, the same in both versions."""
        self._sandbox, self._support, self._seconds = sandbox, dict(support or {}), seconds

    def run(self, before: Mapping[str, str], after: Mapping[str, str], beside: str, test: str) -> Replayed:
        if beside not in before:
            return Replayed("not_run", reason="the file is new, so no earlier version can pass the test")
        if not beside.endswith((".ts", ".mts", ".js", ".mjs")):
            return Replayed("not_run", reason="Node cannot run this kind of file")
        if (why := refuse_test(test, beside, {**self._support, **before, **after})) is not None:
            return Replayed("not_run", reason=why)
        new, old = self._outcome(after, beside, test), self._outcome(before, beside, test)
        if "crashed" in (new, old) or "not_run" in (new, old):
            return Replayed("not_run", old, new, "the test did not run to an assertion on both versions")
        if new == "passed":
            return Replayed("not_reproduced", old, new)
        # A test that depends on chance or on the clock can split the versions once. It does not do so twice in turn.
        if (self._outcome(before, beside, test), self._outcome(after, beside, test)) != (old, new):
            return Replayed("not_run", reason="the test gave another result when it ran again")
        return Replayed("reproduced" if old == "passed" else "also_before", old, new)

    def _outcome(self, files: Mapping[str, str], beside: str, test: str) -> Outcome:
        names = [m[2] for m in _NAME.finditer(test)]
        path = posixpath.join(posixpath.dirname(beside), "proposed.replay.test.mjs")
        suite = SuiteFile(
            name="replay", path=path, sha256=sha256_hex(test.encode()), tests=len(names), names_sha256=digest(names)
        )
        with tempfile.TemporaryDirectory(prefix="gefi-replay-") as folder:
            tree = Path(folder)
            for name, text in {**self._support, **files, path: test}.items():
                target = tree / normalize_path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            try:
                run = self._sandbox.run(tree, ".", (), suite, self._seconds)
            except GefiModelError:
                return "crashed"
        outcomes = {o.outcome for o in run.outcomes}
        if outcomes == {"passed"}:
            return "passed"
        if "failed" in outcomes and "not_run" not in outcomes:
            return "failed" if run.assertion_failures else "crashed"
        return "not_run"


__all__ = ["Outcome", "Replay", "Replayed", "SandboxReplay", "Standing", "refuse_test"]

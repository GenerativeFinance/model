"""Small synthetic tasks: prove that each seeded fault is real, and judge a candidate patch or test against it.

A judged candidate is untrusted code. This module has no sandbox. Use it for the committed task files, or inside the
isolated executor of issue #5.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .canonical import EvalError, digest, load, sha256_hex
from .plan import PROTOCOL_DIR

FOLDER = PROTOCOL_DIR / "development"
_SUFFIX = {"python": "py", "typescript": "ts", "rust": "rs"}


def tasks() -> dict[str, dict[str, Any]]:
    return {task["id"]: task for task in load(FOLDER / "tasks.json")["tasks"]}


def source(task: dict[str, Any], part: str) -> str:
    path: Path = FOLDER / task["id"] / f"{part}.{_SUFFIX[task['language']]}"
    return path.read_text(encoding="utf-8")


def _run(command: list[str], cwd: Path, seconds: int = 60) -> subprocess.CompletedProcess[str] | None:
    tool = shutil.which(command[0])
    if tool is None:
        raise EvalError("tool_unavailable", command[0])
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(cwd)), "LANG": "C.UTF-8"}
    try:
        return subprocess.run(  # noqa: S603 - fixed tools, no shell
            [tool, *command[1:]], cwd=cwd, env=env, capture_output=True, text=True, timeout=seconds
        )
    except subprocess.TimeoutExpired:
        return None


# The names a test file declares, and the lines in which its runner reports each of them.
_DECLARED = {
    "python": re.compile(r"^(?:async )?def (test\w*)", re.M),
    "typescript": re.compile(r"""^\s*(?:test|it)\(\s*(["'`])(.+?)\1""", re.M),
    "rust": re.compile(r"#\[test\]\s*(?:#\[[^\]]*\]\s*)*(?:pub\s+)?fn\s+(\w+)"),
}
_REPORTED = {
    "python": re.compile(r"^test_subject\.py::([\w:]+)(?:\[.*\])? (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)", re.M),
    "typescript": re.compile(r"^\s*(not ok|ok) \d+ - (.+?)(?: # .*)?$", re.M),
    "rust": re.compile(r"^test (?:\w+::)*(\w+)(?: - should panic)? \.\.\. (ok|FAILED|ignored)", re.M),
}


def _reported(language: str, test: str, output: str, claimed: str) -> str:
    """The claimed result, or `broken` when the runner's own report does not bear it out.

    An exit code alone proves nothing: code that ends the process while it loads also ends with 0. This stops a run that
    was cut short. It does not stop a subject that prints a false report, because both share one process.
    """
    declared = {m if isinstance(m, str) else m[1] for m in _DECLARED[language].findall(test)}
    seen: dict[str, set[bool]] = {}
    for first, second in _REPORTED[language].findall(output):
        name, word = (second, first) if language == "typescript" else (first.split("::")[-1], second)
        seen.setdefault(name, set()).add(word in ("ok", "PASSED"))
    if claimed == "failed":
        return claimed if any(False in marks for marks in seen.values()) else "broken"
    whole = bool(seen) and declared <= set(seen) and all(marks == {True} for marks in seen.values())
    return claimed if whole else "broken"


def verdict(language: str, subject: str, test: str) -> str:
    """`passed`, `failed` by an assertion, or `broken` when nothing was tested. Broken code never counts as a failure
    that a test found."""
    with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
        root = Path(scratch)
        if language == "python":
            (root / "subject.py").write_text(subject, encoding="utf-8")
            (root / "test_subject.py").write_text(test, encoding="utf-8")
            command = [sys.executable, "-B", "-m", "pytest", "-v", "-p", "no:cacheprovider", "test_subject.py"]
            done = _run(command, root)
            claimed = {0: "passed", 1: "failed"}.get(done.returncode) if done else None
            return _reported(language, test, done.stdout, claimed) if done and claimed else "broken"
        if language == "typescript":
            (root / "subject.ts").write_text(subject, encoding="utf-8")
            (root / "case.test.ts").write_text(test, encoding="utf-8")
            command = ["node", "--experimental-transform-types", "--no-warnings", "--test", "--test-reporter=tap"]
            done = _run([*command, "case.test.ts"], root)
            if done is None or "- case.test.ts" in done.stdout or "\n# tests 0\n" in done.stdout:
                return "broken"  # an entry named after the file means that the file did not load
            return _reported(language, test, done.stdout, "failed" if done.returncode else "passed")
        if language == "rust":
            (root / "subject.rs").write_text(subject, encoding="utf-8")
            (root / "case.rs").write_text(f"mod subject;\n{test}", encoding="utf-8")
            built = _run(["rustc", "--edition=2021", "--test", "-Adead_code", "case.rs", "-o", "case"], root)
            if built is None or built.returncode:
                return "broken"
            done = _run([str(root / "case"), "--test-threads=2"], root)
            if done is None or "running 0 tests" in done.stdout:
                return "broken"
            claimed = {0: "passed", 101: "failed"}.get(done.returncode)
            return _reported(language, test, done.stdout, claimed) if claimed else "broken"
    raise EvalError("language_unsupported", language)


def judge_patch(task: dict[str, Any], patched: str) -> dict[str, Any]:
    result = verdict(task["language"], patched, source(task, "test"))
    return {"task": task["id"], "kind": "patch", "accepted": result == "passed", "verdict": result}


def judge_test(task: dict[str, Any], test: str) -> dict[str, Any]:
    """A reproduction counts when it fails on the fault for a tested reason and passes on the correct code."""
    faulty, correct = (verdict(task["language"], source(task, part), test) for part in ("bad", "good"))
    return {
        "task": task["id"],
        "kind": "reproduction",
        "accepted": faulty == "failed" and correct == "passed",
        "on_fault": faulty,
        "on_correct": correct,
    }


def judge_review(task: dict[str, Any], findings: list[dict[str, Any]], tolerance: int = 1) -> dict[str, Any]:
    """Count the seeded fault once. Every other finding is a false alarm, and any finding on a clean control is."""
    hits = [
        f
        for f in findings
        if not task["control"]
        and abs(int(f["line"]) - task["fault_line"]) <= tolerance
        and f["fault_class"] == task["fault_class"]
    ]
    alarms = len(findings) - bool(hits)
    return {
        "task": task["id"],
        "kind": "review",
        "accepted": alarms == 0 and (task["control"] or bool(hits)),
        "found": bool(hits),
        "false_alarms": alarms,
    }


def self_check(workers: int = 4) -> dict[str, Any]:
    """Replay every committed task. A task whose fault cannot be shown is not a task."""

    def one(task: dict[str, Any]) -> dict[str, Any]:
        test = source(task, "test")
        good, bad = (verdict(task["language"], source(task, part), test) for part in ("good", "bad"))
        valid = good == "passed" and bad == ("passed" if task["control"] else "failed")
        return {"task": task["id"], "good": good, "bad": bad, "state": "valid" if valid else "invalid"}

    known = list(tasks().values())
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, known))
    files = sorted(p for p in FOLDER.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    return {
        "schema": "gefi.model.eval-synthetic-check.v1",
        "content_digest": digest({p.relative_to(FOLDER).as_posix(): sha256_hex(p.read_bytes()) for p in files}),
        "rows": rows,
        "state": "passed" if all(r["state"] == "valid" for r in rows) else "failed",
    }

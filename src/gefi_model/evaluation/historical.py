"""Check that a public historical slot is a real task: its named tests fail before the fix and pass after it.

Compares individual test IDs. An exit status is not enough: a suite can fail before the fix because it could not be
imported, and can fail after it for an unrelated reason. The product repository is only read, through `git archive`.

This runs code from the product's own history. Run it in a disposable container only.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # commands below are fixed argument lists without a shell
import sys
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .canonical import EvalError

_TEST_FILE = re.compile(r"(^|/)(tests?|fixtures)/|\.test\.|(^|/)test_[^/]*$")
_PY_ROOTS = (
    "evaluation",
    "ci",
    "services/quant-engine",
    "services/fl-coordinator",
    "services/fl-coordinator/contribution-evaluation",
)
_SHA = re.compile(r"[0-9a-f]{40}")


def _tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise EvalError("tool_unavailable", name)
    return path


def git(repo: Path, *args: str) -> str:
    done = subprocess.run([_tool("git"), "-C", str(repo), *args], capture_output=True, text=True)  # noqa: S603
    if done.returncode:
        raise EvalError("git_object_unavailable", done.stderr.strip()[:200])
    return done.stdout


def _export(repo: Path, revision: str, target: Path) -> None:
    """Copy the platform tree and workflows. Built web documents are large and no slot needs them."""
    present = set(git(repo, "ls-tree", "--name-only", revision).split())
    paths = [name for name in ("platform", ".github", "infrastructure", "package.json") if name in present]
    target.mkdir(parents=True)
    command = [_tool("git"), "-C", str(repo), "archive", revision, *paths]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as archive:  # noqa: S603
        subprocess.run([_tool("tar"), "-x", "-C", str(target)], stdin=archive.stdout, check=True)  # noqa: S603
    if archive.returncode:
        raise EvalError("git_object_unavailable", revision)


def run_tests(root: Path, runner: str, test_path: str, timeout: int = 90) -> dict[str, str]:
    """Return {test id: passed|failed|error|skipped}. A file that cannot be loaded gives one `error` entry."""
    report = root / ".eval-junit.xml"
    env = {"PATH": os.environ["PATH"], "HOME": str(root), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    if runner == "pytest":
        env["PYTHONPATH"] = os.pathsep.join(str(root / "platform" / part) for part in _PY_ROOTS)
        command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", test_path]
    elif runner == "node":
        command = [
            "node",
            "--experimental-transform-types",
            "--no-warnings",
            "--test",
            "--test-reporter=junit",
            f"--test-reporter-destination={report}",
            test_path,
        ]
    else:
        raise EvalError("runner_unknown", runner)
    try:
        subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=timeout)  # noqa: S603
    except subprocess.TimeoutExpired:
        return {"<suite>": "error"}
    if not report.exists():
        return {"<suite>": "error"}
    out: dict[str, str] = {}
    for case in ET.parse(report).iter("testcase"):  # noqa: S314 - expat here expands no external entity
        name = case.get("name") or ""
        identity = f"{case.get('classname') or ''}::{name}" if runner == "pytest" else name
        if name.endswith(Path(test_path).name) or (runner == "pytest" and not case.get("classname")):
            out["<suite>"] = "error"  # the file itself failed to load
        elif case.find("error") is not None:
            out[identity] = "error"
        elif case.find("failure") is not None:
            out[identity] = "failed"
        else:
            out[identity] = "skipped" if case.find("skipped") is not None else "passed"
    return out or {"<suite>": "error"}


def classify(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    """`valid` needs a test that ran and failed before the fix, and passes after it."""
    fixed = sorted(k for k, v in after.items() if v == "passed" and before.get(k) == "failed")
    broken = sorted(k for k, v in after.items() if v in ("failed", "error") and before.get(k) == "passed")
    if fixed and not broken:
        state = "valid"
    elif broken:
        state = "regression_after_fix"
    elif before.get("<suite>") == "error" and "passed" in after.values():
        state = "before_not_loadable"
    else:
        state = "not_reproduced"
    return {
        "state": state,
        "fail_to_pass": fixed,
        "pass_to_pass": sum(1 for k, v in after.items() if v == "passed" and before.get(k) == "passed"),
        "failing_both": sorted(k for k, v in after.items() if v != "passed" and before.get(k) == v and v != "skipped"),
    }


def replay(repo: Path, fix: str, runner: str, test_path: str) -> dict[str, Any]:
    if not _SHA.fullmatch(fix):
        raise EvalError("full_sha_required", fix)
    parents = git(repo, "rev-parse", f"{fix}^@").split()
    if len(parents) != 1:
        raise EvalError("single_parent_required", fix)
    base = parents[0]
    scratch = Path(tempfile.mkdtemp(prefix="gefi-eval-"))
    try:
        fixed, stale = scratch / "after", scratch / "before"
        _export(repo, fix, fixed)
        _export(repo, base, stale)
        for name in git(repo, "diff", "--name-only", "--diff-filter=AMR", base, fix).splitlines():
            if _TEST_FILE.search(name):
                (stale / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(fixed / name, stale / name)
        before, after = run_tests(stale, runner, test_path), run_tests(fixed, runner, test_path)
        return {"base": base, "fix": fix, "runner": runner, "test_path": test_path, **classify(before, after)}
    finally:
        shutil.rmtree(scratch)


def replay_all(repo: Path, jobs: list[tuple[str, str, str]], workers: int = 4) -> list[dict[str, Any]]:
    def one(job: tuple[str, str, str]) -> dict[str, Any]:
        try:
            return replay(repo, *job)
        except EvalError as error:
            return {"fix": job[0], "runner": job[1], "test_path": job[2], "state": "unavailable", "reason": error.code}

    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(one, jobs))

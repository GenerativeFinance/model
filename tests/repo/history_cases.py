"""Regressions rebuilt from GeFi's own history, to compare the three rankings on code nobody wrote for this (#23).

From `tests/`, with GEFI_MODEL_PRODUCT_REPO set: `python -m repo.history_cases SCRATCH [cases] [window] [budget]`.

Rule, applied to first-parent commits of the pinned base, newest first:
1. the commit modified a test and an implementation file under `platform/ci`, and at most 40 files;
2. good = its tree; bad = the same tests with the implementation files of `window` commits earlier;
3. the symptom is the first test, by name, in the modified test files that runs and passes on good and fails on bad;
4. every changed group is reverted alone. The cause is the only group that makes the test pass. Cases with none or
   several are left out and counted.

The cause is therefore mechanical, not a judgement. These are reversed improvements, not incidents that happened. Trees
hold only SCOPE. Tests run without network in a scratch copy. The GeFi clone is only read, and no text from it is
printed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from repo.local_executor import LocalExecutor, factory
from repo.support import GEFI, ROOT

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.store import Store
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.diagnosis.contracts import Symptom
from gefi_model.diagnosis.evaluate import Scored, summary
from gefi_model.diagnosis.investigate import investigate
from gefi_model.diagnosis.replay import PortReplayer
from gefi_model.diagnosis.suspects import Arm, group

ARMS: tuple[Arm, ...] = ("fingerprint", "graph")
CI = "platform/ci/"
SCOPE = (CI, ".github/", "platform/services/contracts/", "platform/package.json")
ROOTS = ("platform/evaluation", "platform/services/contracts", "platform/ci", "platform/ci/tests")
ISOLATED = ("unshare", "-rn")
Tree = dict[str, tuple[str, str]]


def _write(repo: Path, tree: Tree, parent: str | None) -> str:
    env = {**os.environ, "GIT_INDEX_FILE": str(repo / f"index-{time.monotonic_ns()}")}
    for who in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{who}_NAME": "x", f"GIT_{who}_EMAIL": "x@example.invalid", f"GIT_{who}_DATE": "2026-01-01T00:00Z"}
    git = ["git", "-C", str(repo)]
    listing = "".join(f"{mode} {blob}\t{path}\0" for path, (mode, blob) in tree.items())
    subprocess.run([*git, "update-index", "-z", "--index-info"], input=listing.encode(), env=env, check=True)
    name = subprocess.run([*git, "write-tree"], env=env, check=True, capture_output=True, text=True).stdout.strip()
    command = [*git, "commit-tree", name, "-m", "case", *(("-p", parent) if parent else ())]
    return subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout.strip()


def _before(git: Git, commit: str, steps: int) -> str:
    return git.run("rev-parse", f"{commit}~{steps}").decode().strip()


def _implementation(path: str) -> bool:
    return path.startswith(CI) and "/tests/" not in path


def _module(executor: LocalExecutor, commit: str, module: str) -> tuple[dict[str, str], dict[str, str]]:
    """({test: outcome}, {test: last error line})"""
    tree = executor._base(commit)
    env = {"PATH": os.environ["PATH"], "HOME": str(executor.folder), "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": ":".join(str(tree / r) for r in ROOTS)}  # fmt: skip
    command = [*ISOLATED, sys.executable, "-m", "unittest", "-v", module]
    try:
        done = subprocess.run(command, cwd=tree / "platform", env=env, capture_output=True, text=True, timeout=100)
    except subprocess.TimeoutExpired:
        return {}, {}
    found = re.findall(r"^\w+ \(([\w.]+)\)(?:\n[^\n]*?)? \.\.\. .*?(ok|FAIL|ERROR|skipped)\b", done.stderr, re.M)
    why = {}
    for part in re.split(r"^={70}$", done.stderr, flags=re.M)[1:]:
        if m := re.match(r"\s*(?:FAIL|ERROR): \w+ \(([\w.]+)\)", part):
            lines = [x for x in part.split("\n") if re.match(r"[\w.]+(Error|Exception|Exit)\b", x)]
            why[m[1]] = lines[-1][:400] if lines else ""
    return dict(found), why


def prepare(source: Git, commit: str, window: int, scratch: Path, bridge: Any) -> dict[str, Any]:
    """One commit as a case, or the reason why it is not one."""
    out: dict[str, Any] = {"commit": commit}
    old = _before(source, commit, window)
    changed = source.changes(_before(source, commit, 1), commit)
    now = {p: e for p, e in source.ls_tree(commit).items() if p.startswith(SCOPE)}
    before = {p: e for p, e in source.ls_tree(old).items() if p.startswith(SCOPE)}
    bad_tree = {p: e for p, e in now.items() if not _implementation(p)}
    bad_tree |= {p: e for p, e in before.items() if _implementation(p)}
    folder = scratch / commit
    folder.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "-q", "--shared", "--no-checkout", str(source.repo), str(folder / "repo")], check=True
    )
    good = _write(folder / "repo", now, None)
    bad = _write(folder / "repo", bad_tree, good)
    git = Git(folder / "repo")
    executor = LocalExecutor(git, ROOTS, prefix=ISOLATED)
    symptom, why = None, ""
    for path in sorted(p for p in changed if re.fullmatch(r"platform/ci/tests/test_\w+\.py", p) and p in now):
        module = Path(path).stem
        passing, broken = _module(executor, good, module)[0], _module(executor, bad, module)
        both = sorted(t for t, o in broken[0].items() if o in ("FAIL", "ERROR") and passing.get(t) == "ok")
        if both:
            symptom, why = (both[0], path), broken[1].get(both[0], "")
            break
    if symptom is None:
        executor.close()
        return {**out, "left_out": "no_test_separates_the_commits"}
    store = Store(folder / "index")
    for sha in (good, bad):
        store.build(git, bridge, sha, use_members=False)
    indexes = [Index(git, store.open(sha)[0]) for sha in (good, bad)]
    replayer = PortReplayer(executor, factory(bad), git, good, bad, symptom[0])
    groups = group(git, good, bad, *indexes)
    single = [g for g in groups if replayer.run(g).outcome == "passed"]
    if len(single) != 1:
        executor.close()
        return {**out, "left_out": "no_single_cause" if not single else "several_single_causes", "groups": len(groups)}
    return {
        **out, "git": git, "good": good, "bad": bad, "store": store, "executor": executor, "cause": single[0],
        "groups": len(groups),
        "symptom": Symptom(test_id=symptom[0], test_path=symptom[1], message=why or None,
                           seen_at="2026-12-24T00:00:00Z"),
    }  # fmt: skip


def main() -> None:
    scratch = Path(sys.argv[1])
    wanted, window, budget = (int(sys.argv[n]) if len(sys.argv) > n else d for n, d in ((2, 20), (3, 10), (4, 12)))
    assert GEFI, "set GEFI_MODEL_PRODUCT_REPO"
    source, lock = Git(GEFI), json.loads((ROOT / "contracts/gefi-lock.json").read_bytes())
    bridge = Bridge(GEFI, lock, scratch / "cache")
    bridge.materialize()
    commits = []
    for commit in source.run("rev-list", "--first-parent", "-n", "1500", lock["base"]["commit"]).decode().split():
        changes = source.changes(_before(source, commit, 1), commit)
        edited = [p for p, (_, a, b) in changes.items() if a and b and p.startswith(CI) and p.endswith(".py")]
        if len(changes) <= 40 and any(map(_implementation, edited)) and not all(map(_implementation, edited)):
            commits.append(commit)
        if len(commits) == wanted:
            break
    with ThreadPoolExecutor(4) as pool:
        cases = list(pool.map(lambda c: prepare(source, c, window, scratch / "cases", bridge), commits))
    usable = [c for c in cases if "cause" in c]
    seen: dict[str, dict[str, int]] = {}
    rows: dict[str, list[Scored]] = {arm: [] for arm in ARMS}
    for case in reversed(usable):  # oldest first: a case may use only the causes of older ones
        key = re.sub(r"\d+", "N", case["symptom"].message or "")
        good_index, bad_index = (Index(case["git"], case["store"].open(case[k])[0]) for k in ("good", "bad"))
        for arm in ARMS:
            replayer = PortReplayer(
                case["executor"], factory(case["bad"]), case["git"], case["good"], case["bad"], case["symptom"].test_id
            )
            started = time.monotonic()
            result = investigate(
                case["git"], case["good"], case["bad"], bad_index, case["symptom"],
                good_index=good_index, replayer=replayer, past=seen.get(key), budget=budget, arm=arm,
            )  # fmt: skip
            wall = int(1000 * (time.monotonic() - started))
            rows[arm].append(Scored(case["commit"][:12], "history", case["cause"], result, wall))
        for path in case["cause"]:
            seen.setdefault(key, {}).setdefault(path, 0)
            seen[key][path] += 1
        case["executor"].close()
    left = [c["left_out"] for c in cases if "left_out" in c]
    groups = sorted(c["groups"] for c in usable)
    document = {
        "suite": "GeFi history, reversed improvements", "base": lock["base"]["commit"], "window": window,
        "budget": budget, "commits_tried": len(commits), "left_out": {k: left.count(k) for k in sorted(set(left))},
        "cases": len(usable), "changed_groups_per_case": groups, "integration": "mock",
        "cause_labels": "mechanical: exhaustive single reverts", "independent_adjudication": "not_run",
        "arms": {arm: summary(items) for arm, items in rows.items()},
    }  # fmt: skip
    print(json.dumps(document, indent=1))


if __name__ == "__main__":
    main()

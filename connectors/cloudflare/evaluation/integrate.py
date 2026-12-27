"""Merge reviewed commits of Sessions A to E into a disposable checkout, then build and test all of it.

    python3 evaluation/integrate.py --pins evaluation/pins.json --tooling DIR [--out FILE] [--working-tree]
        [--python VENV/bin/python] [--gefi CLONE]

A pin names one exact commit. Code runs only when `reviewed_sha`, which a reader writes after reading, is that commit.
Never derive either value from a branch name. DIR holds the node_modules that Session A's lock file gives. The merges
stay in the checkout, which has no branch and is deleted. Nothing is fetched, pushed or installed.

`--python` adds all Python checks, of the connector and of the repository. `--gefi` gives the tests that read the
product a clone of it. Whatever is left out is listed under `skips`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import Any

BASE = "connectors/cloudflare/"
#: Owned paths from model issue #48, below connectors/cloudflare/.
OWNED = {
    "A": [
        "architecture/",
        "contracts/",
        "registry/",
        "transport/",
        "package",
        "tsconfig",
        "index.ts",
        "src/",
        "tests/A/",
        "tests/run",
        "notes/A/",
        "docs/architecture/",
        "testing.ts",
        "README.md",
        ".gitignore",
        ".npmrc",
    ],
    "B": ["identity/", "policy/", "audit/", "posture/", "tests/B/", "notes/B/"],
    "C": ["inventory/", "workers/read/", "storage/read/", "compute/read/", "edge/read/", "tests/C/", "notes/C/"],
    "D": ["plans/", "release/", "changes/", "tests/D/", "notes/D/"],
    "E": ["metrics/", "events/", "cost/", "incident/", "automation/", "tests/E/", "notes/E/"],
    "F": ["simulator/", "mcp/", "clients/", "evaluation/", "docs/reference/", "docs/runbooks/", "tests/F/", "notes/F/"],
}
#: The same six sessions also own Python paths, under other names in ownership.toml.
PYTHON_NAME = {
    "A": "inference",
    "B": "isolation",
    "C": "repository",
    "D": "evaluation",
    "E": "knowledge",
    "F": "workspace",
}
COMPILER = {
    "target": "es2024",
    "lib": ["es2024", "esnext.disposable"],
    "module": "nodenext",
    "moduleResolution": "nodenext",
    "strict": True,
    "noUncheckedIndexedAccess": True,
    "erasableSyntaxOnly": True,
    "verbatimModuleSyntax": True,
    "allowImportingTsExtensions": True,
    "noEmit": True,
    "types": ["node"],
    "skipLibCheck": True,
}


def git(*arguments: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout


def owner(path: str, sections: dict[str, Any]) -> str | None:
    """The session that may write `path`. In ownership.toml the longest entry wins."""
    if path.startswith(BASE):
        return next((k for k, starts in OWNED.items() if any(path.startswith(BASE + s) for s in starts)), None)
    claims = [
        (len(entry), name)
        for name, section in sections.items()
        for entry in section["paths"]
        if path == entry or path.startswith(entry + "/")
    ]
    best = max(claims, default=(0, ""))[1]
    return next((k for k, name in PYTHON_NAME.items() if name == best), None)


Job = tuple[list[str], Path, dict[str, str]]


@cache
def search_path() -> str:
    """PATH with the real Rust compiler first. rustup's stand-in for it reads the home folder, which the tests lack."""
    path = os.environ["PATH"]
    if shutil.which("rustc"):
        found = subprocess.run(["rustc", "--print", "sysroot"], capture_output=True, text=True)
        if found.returncode == 0:
            return f"{found.stdout.strip()}/bin:{path}"
    return path


def run(job: Job) -> dict[str, Any]:
    command, cwd, extra = job
    # An empty environment: no token, proxy or cloud setting can reach the code under test.
    env = {"PATH": search_path(), "HOME": str(cwd), "TMPDIR": tempfile.gettempdir(), **extra}
    began = time.monotonic()
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return {"status": "failed", "detail": ["timeout"]}
    text = done.stdout + done.stderr
    counts = {k: int(v) for k, v in re.findall(r"^(?:#|\u2139) (pass|fail|skipped|cancelled) (\d+)$", text, re.M)}
    if (tests := re.search(r"^Ran (\d+) tests? in", text, re.M)) and not counts:
        bad = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", text))
        left = sum(int(n) for n in re.findall(r"skipped=(\d+)", text))
        counts = {"pass": int(tests[1]) - bad - left, "fail": bad, "skipped": left}
    elif last := re.findall(r"^=*\s*((?:\d+ \w+(?:, )?)+) in [\d.]+s", text, re.M):
        named = {k: int(n) for n, k in re.findall(r"(\d+) (\w+)", last[-1])}
        counts = {
            "pass": named.get("passed", 0),
            "fail": named.get("failed", 0) + named.get("error", 0) + named.get("errors", 0),
            "skipped": named.get("skipped", 0),
        }
    seconds = round(time.monotonic() - began)
    result: dict[str, Any] = {"status": "passed" if done.returncode == 0 else "failed", **counts, "seconds": seconds}
    # Node, pytest and unittest each write the reason of a skip in their own way.
    reasons = re.findall(r"# SKIP (.+)$", text, re.M)
    for count, reason in re.findall(r"^SKIPPED \[(\d+)\] [^:]+(?::\d+)?: (.+)$", text, re.M):
        reasons += [reason] * int(count)
    reasons += re.findall(r"\.\.\. skipped ['\"](.+)['\"]$", text, re.M)
    if counts.get("skipped", 0) or reasons:
        found = {reason: reasons.count(reason) for reason in sorted(set(reasons))}
        if unnamed := counts.get("skipped", 0) - len(reasons):
            found["no reason was printed"] = unnamed
        result["skips"] = found
    if done.returncode:
        result["detail"] = [
            line.strip()[:240] for line in text.splitlines() if re.search(r"error TS|^not ok|✖|Error:", line)
        ][:20] or text.strip().splitlines()[:5]
        # Compiler errors per file, so that each session sees its own.
        files = re.findall(r"^([^\s(]+\.ts)\(\d+,\d+\): error TS", text, re.M)
        if files:
            result["errors_by_file"] = {name: files.count(name) for name in sorted(set(files))}
            result["errors_by_session"] = {
                k: n for k in OWNED if (n := sum(any(f.startswith(p) for p in OWNED[k]) for f in files))
            }
    return result


def python_jobs(python: str, tree: Path, gefi: Path | None) -> dict[tuple[str, str], Job]:
    """The commands of `evaluation/python.sh` and of AGENTS.md, without uv, which would want the network."""
    own, source = BASE.rstrip("/"), {"PYTHONPATH": str(tree / "src")}
    ruff, mypy = [python, "-m", "ruff"], [python, "-m", "mypy"]
    rules = f"{own}/evaluation/ruff.toml"
    agent = {**source, "GEFI_MODEL_SRC": str(tree / "src"), "GEFI_INFERENCE_TREE": str(tree)}
    commands: dict[tuple[str, str], tuple[list[str], dict[str, str]]] = {
        ("connector_python", "lint"): ([*ruff, "check", "--output-format=concise", "--config", rules, own], source),
        ("connector_python", "format"): ([*ruff, "format", "--check", "--config", rules, own], source),
        ("connector_python", "types"): (
            [*mypy, "--config-file", f"{own}/evaluation/mypy.ini", f"{own}/clients", f"{own}/evaluation"],
            source,
        ),
        ("repository_python", "lint"): ([*ruff, "check"], source),
        ("repository_python", "format"): ([*ruff, "format", "--check"], source),
        ("repository_python", "types"): ([*mypy], source),
        ("repository_python", "schemas"): ([python, "-m", "gefi_model", "schema", "check"], source),
    }
    # One job for each folder, so that the long ones run side by side. A test beside the folders would be left out.
    if loose := [p.name for p in (tree / "tests").glob("test_*.py")]:
        raise SystemExit(f"tests beside the folders: {loose}")
    product = {"GEFI_MODEL_PRODUCT_REPO": str(gefi.resolve())} if gefi else {}
    for folder in sorted({p.relative_to(tree / "tests").parts[0] for p in (tree / "tests").rglob("test_*.py")}):
        pytest = [python, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", f"tests/{folder}"]
        commands["repository_python", f"tests_{folder}"] = (pytest, {**source, **product})
    for name in sorted(p.name.removesuffix("_test.py") for p in (tree / BASE / "tests/F").glob("*_test.py")):
        commands["connector_python", name] = ([python, "-B", f"{own}/tests/F/{name}_test.py", "-v"], agent)
    return {key: (command, tree, env) for key, (command, env) in commands.items()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True, type=Path)
    parser.add_argument("--tooling", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--working-tree", action="store_true", help="add Session F's files as they are now, also uncommitted"
    )
    parser.add_argument("--python", type=Path, help="interpreter with this repository's development packages")
    parser.add_argument("--gefi", type=Path, help="clone of the product repository that holds the pinned commits")
    options = parser.parse_args()
    pins = json.loads(options.pins.read_text())
    root = Path(git("rev-parse", "--show-toplevel").strip())
    base = pins["base"]
    sections = tomllib.loads((root / "ownership.toml").read_text())["sessions"]
    report: dict[str, Any] = {
        "contract": "cf.integration.report.v1",
        "integration": "mock",
        "base": base,
        "sessions": {},
        "problems": [],
    }
    pinned = [pin["sha"] for pin in pins["sessions"]]
    with tempfile.TemporaryDirectory(prefix="cf-integration-") as folder:
        tree = Path(folder, "tree")
        git("worktree", "add", "--quiet", "--detach", str(tree), base, cwd=root)
        try:
            for pin in pins["sessions"]:
                name, sha = pin["session"], pin["sha"]
                entry: dict[str, Any] = {"sha": sha, "review": pin.get("review")}
                report["sessions"][name] = entry
                if not re.fullmatch(r"[0-9a-f]{40}", sha) or pin.get("reviewed_sha") != sha or not pin.get("review"):
                    entry["status"] = "refused"
                    report["problems"].append(f"{name}: needs a full commit that somebody read")
                    continue
                # Commits that another pin holds as well are counted there. A branch may contain its predecessors.
                # `foreign` names merged commits of a session without a pin, such as an older state of Session F.
                others = [f"^{other}" for other in (*pinned, *pin.get("foreign", [])) if other != sha]
                log = git("log", "--no-merges", "--format=", "--name-only", f"{base}..{sha}", *others, cwd=root)
                files = sorted(set(log.split()))
                outside = [f for f in files if owner(f, sections) != name]
                entry |= {"files": len(files), "outside_owned_paths": outside}
                if outside:
                    report["problems"].append(f"{name}: files outside its paths")
                who = ["-c", "user.name=integration", "-c", "user.email=none@example.invalid"]
                merge = ["git", *who, "merge", "--quiet", "--no-ff", "--no-verify", "-m", f"trial: {name}", sha]
                if subprocess.run(merge, cwd=tree, capture_output=True, text=True).returncode:
                    entry["conflicts"] = git("diff", "--name-only", "--diff-filter=U", cwd=tree).split()
                    git("merge", "--abort", cwd=tree)
                    entry["status"] = "refused"
                    report["problems"].append(f"{name}: conflicts with the sessions before it")
                    continue
                entry["status"] = "combined"
            if options.working_tree:
                for path in git("ls-files", "--cached", "--others", "--exclude-standard", "--", BASE, cwd=root).split():
                    if (root / path).is_file():
                        (tree / path).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(root / path, tree / path)
                report["sessions"]["F"] = {"sha": None, "review": "working tree", "status": "combined"}
            work = tree / BASE
            (work / "node_modules").symlink_to((options.tooling / "node_modules").resolve())
            if not (work / "package.json").exists():
                (work / "package.json").write_text('{"private": true, "type": "module"}')
                report["package"] = "temporary, because Session A has none in these pins"
            config = work / "tsconfig.json"
            if not config.exists():
                config.write_text(json.dumps({"compilerOptions": COMPILER, "include": ["./**/*.ts"]}))
            node = ["node", "--no-warnings"]
            given: dict[str, str] = {}
            python = options.python.absolute() if options.python else None
            if python:
                given |= {"KNOWLEDGE_PYTHON": str(python), "GEFI_MODEL_PYTHON": str(python)}
                # A test looks for the interpreter inside the tree. PYTHONPATH makes it load the tree's own source.
                if python.parent.parent.name == ".venv":
                    (tree / ".venv").symlink_to(python.parent.parent)
                    given["GEFI_MODEL_TREES"] = str(tree)
                given["PYTHONPATH"] = str(tree / "src")
            if options.gefi:
                given["GEFI_REPO"] = str(options.gefi.resolve())
            given["GEFI_MODEL_SRC"] = str(tree / "src")
            jobs: dict[tuple[str, str], Job] = {
                ("typecheck", ""): (["node", "node_modules/typescript/bin/tsc", "-p", config.name], work, {})
            }
            for name in ("contracts", "architecture"):
                if (work / name / "generate.ts").exists():
                    jobs[f"generated_{name}", ""] = ([*node, f"{name}/generate.ts", "--check"], work, {})
            for name, entry in report["sessions"].items():
                tests = sorted(
                    str(p.relative_to(work))
                    for p in (work / "tests" / name).rglob("*.test.ts")
                    if "integration" not in p.parts
                )
                entry["tests"] = {"status": "not_run"}
                if entry["status"] == "combined" and tests:
                    jobs["sessions", name] = ([*node, "--test", "--test-reporter=tap", *tests], work, given)
            for found in sorted((work / "tests/F/integration").glob("*.test.ts")):
                place = str(found.relative_to(work))
                command = [*node, "--test", "--test-reporter=tap", place]
                jobs["cross_session", found.name.removesuffix(".test.ts")] = (command, work, given)
            if python:
                jobs |= python_jobs(str(python), tree, options.gefi)
            with ThreadPoolExecutor(4) as pool:
                for (group, name), result in zip(jobs, pool.map(run, jobs.values()), strict=True):
                    if group == "sessions":
                        report[group][name]["tests"] = result
                    elif name:
                        report.setdefault(group, {})[name] = result
                    else:
                        report[group] = result
            for key, wanted in (("python", python), ("gefi", options.gefi)):
                if not wanted:
                    report.setdefault("not_run", []).append(key)
        finally:
            git("worktree", "remove", "--force", str(tree), cwd=root)
    report["missing_sessions"] = sorted(set(OWNED) - set(report["sessions"]))
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if options.out:
        options.out.write_text(text)
    print(text, end="")
    single = [v for k, v in report.items() if k == "typecheck" or k.startswith("generated_")]
    groups = [r for k in ("cross_session", "connector_python", "repository_python") for r in report.get(k, {}).values()]
    own = [e.get("tests", {}) for e in report["sessions"].values()]
    failed = any(r.get("status") == "failed" for r in (*single, *groups, *own))
    return 1 if failed or report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

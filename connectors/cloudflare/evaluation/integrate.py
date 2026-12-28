"""Build and test one exact tree in a disposable checkout: either one commit, or a base with reviewed commits merged in.

    python3 evaluation/integrate.py (--revision COMMIT | --pins evaluation/pins.json [--historic]) --tooling DIR
        [--out FILE] [--python VENV/bin/python] [--gefi CLONE] [--working-tree]

The two answer different questions, and the report's `mode` says which one was asked. `single` says what holds at one
commit, with no code of an open pull request. `composite` says what would hold if the pinned commits were merged.

A pin names one exact commit. Code runs only when `reviewed_sha`, which a reader writes after reading, is that commit.
Never derive either value from a branch name. A pin whose branch has moved on is stale and refused, and so is a base
that main has left behind. `--historic` replays old pins as they were, and the report says so. Fetch first: this file
compares with `origin/...` as it is known here. DIR holds the node_modules that Session A's lock file gives. The merges
stay in the checkout, which has no branch and is deleted. Nothing is fetched, pushed or installed.

`--python` adds all Python checks, of the connector and of the repository. `--gefi` gives the tests that read the
product a clone of it. Whatever is left out is listed under `skips`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))  # Also under `python3 -I`.
from evidence import Suite, judge, read_node, read_pytest, read_unittest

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


def why(text: str) -> list[str]:
    """The lines that say what failed and where. A test that fails now and then is of no use with its name alone."""
    lines, found = [line.strip() for line in text.splitlines()], []
    for n, line in enumerate(lines):
        if re.search(r"error TS|^not ok|✖|Error:|^(?:error|location): ", line):
            # Node puts a longer message on the lines after this mark.
            found.append((" ".join(lines[n : n + 5]) if line == "error: |-" else line)[:240])
    return found[:20] or text.strip().splitlines()[:5]


def run(job: Job, name: str = "") -> dict[str, Any]:
    command, cwd, extra = job
    # An empty environment: no token, proxy or cloud setting can reach the code under test.
    env = {"PATH": search_path(), "HOME": str(cwd), "TMPDIR": tempfile.gettempdir(), **extra}
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="cf-report-") as folder:
        file = Path(folder, "pytest.xml")
        whole = [*command, "-o", "junit_family=xunit1", f"--junitxml={file}"] if "pytest" in command else command
        try:
            done = subprocess.run(whole, cwd=cwd, env=env, capture_output=True, text=True, timeout=900)
        except subprocess.TimeoutExpired:
            return {"status": "failed", "detail": ["timeout"], "command": command_hash(job)}
        text = done.stdout + done.stderr
        suite: Suite | None = None
        if "pytest" in command:
            found = read_pytest(file.read_text(encoding="utf-8")) if file.is_file() else {}
            suite = next(iter(found.values())) if len(found) == 1 else Suite(name, problems=["report_is_cut_off"])
        elif "--test" in command:
            suite = read_node(text, name)
        elif command[-1] == "-v":
            suite = read_unittest(text, name)
    result: dict[str, Any] = {
        "status": "passed" if done.returncode == 0 else "failed",
        **(suite.to_json() if suite else {}),
        "seconds": round(time.monotonic() - began),
        "command": command_hash(job),
    }
    if suite and suite.skipped_in:
        result["skipped_in"] = {place: sorted(codes) for place, codes in sorted(suite.skipped_in.items())}
    if done.returncode:
        # Also when the report of the suite looks good: a process that failed after its last test did fail.
        result["status"] = "failed"
        result["detail"] = why(text)
        # Compiler errors per file, so that each session sees its own.
        files = re.findall(r"^([^\s(]+\.ts)\(\d+,\d+\): error TS", text, re.M)
        if files:
            result["errors_by_file"] = {name: files.count(name) for name in sorted(set(files))}
            result["errors_by_session"] = {
                k: n for k in OWNED if (n := sum(any(f.startswith(p) for p in OWNED[k]) for f in files))
            }
    return result


def command_hash(job: Job) -> str:
    """The same for the same command in another checkout, so that two reports can be compared."""
    command, cwd, extra = job
    tree = re.compile(r"/[^ ]*/cf-integration-[^/ ]+/tree")
    said: list[object] = [
        [Path(c).name if n == 0 else tree.sub("TREE", c) for n, c in enumerate(command)],
        sorted(extra),
    ]
    said.append(tree.sub("TREE", str(cwd)))
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()


def inputs(tree: Path, options: argparse.Namespace) -> dict[str, Any]:
    """Everything besides the tree that can change a result."""

    def told(*command: str) -> str | None:
        if shutil.which(command[0]) is None:
            return None
        done = subprocess.run(command, capture_output=True, text=True)
        return (done.stdout + done.stderr).strip().splitlines()[0] if done.returncode == 0 else None

    def sha(path: Path) -> str | None:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

    python = str(options.python.absolute()) if options.python else None
    compiler = options.tooling / "node_modules/typescript/package.json"
    return {
        "tree": git("rev-parse", "HEAD^{tree}", cwd=tree).strip(),
        "locks": {name: sha(tree / name) for name in ("uv.lock", BASE + "package-lock.json")},
        "product": git("rev-parse", "HEAD", cwd=options.gefi).strip() if options.gefi else None,
        "tools": {
            "git": told("git", "--version"),
            "node": told("node", "--version"),
            "typescript": json.loads(compiler.read_text())["version"] if compiler.is_file() else None,
            **({name: told(python, "-m", name, "--version") for name in ("ruff", "mypy", "pytest")} if python else {}),
            **({"python": told(python, "--version")} if python else {}),
        },
    }


def known(name: str, root: Path) -> str | None:
    """The commit of a remote branch as this clone knows it."""
    asked = ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}"]
    done = subprocess.run(asked, cwd=root, capture_output=True, text=True)
    return done.stdout.strip() or None


def stale(pins: dict[str, Any], root: Path) -> dict[str, str]:
    """Pins that no longer say what is on the server. An unknown branch is not a reason to trust its pin."""
    problems = {}
    if known("main", root) != pins["base"]:
        problems["base"] = "main has moved on"
    for pin in pins["sessions"]:
        name = pin.get("id", pin["session"])
        head = known(pin["branch"], root)
        if head != pin["sha"]:
            problems[name] = "the branch is not known here" if head is None else "the branch has moved on"
    return problems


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


GROUPS = ("connector", "cross_session", "connector_python", "repository_python")


def turns(jobs: dict[tuple[str, str], Job]) -> list[dict[tuple[str, str], Job]]:
    """What may run at the same time. The isolation tests check that no contained run is left on the whole computer, and
    other suites start such runs, so they get a turn of their own."""
    alone = ("repository_python", "tests_isolation")
    rest = {key: job for key, job in jobs.items() if key != alone}
    return [rest, {alone: jobs[alone]}] if alone in jobs else [rest]


def shortfalls(report: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """The floors and the listed skips of the tree's own `expected.json`, for the suites that this run covered."""
    suites = {}
    for group in GROUPS:
        for name, result in report.get(group, {}).items():
            if "selected" not in result:
                if result["status"] == "not_run":
                    suites[f"{group}/{name}"] = Suite(name, problems=["not_run"])
                continue
            places = {place: set(codes) for place, codes in result.get("skipped_in", {}).items()}
            counts = {k: result[k] for k in ("selected", "passed", "failed", "skipped", "cancelled")}
            suites[f"{group}/{name}"] = Suite(
                name,
                **counts,
                reasons=dict(result.get("skip_reasons", {})),
                skipped_in=places,
                problems=list(result.get("problems", [])),
            )
    # CI runs the connector's TypeScript as one suite, and here it has several. They share one floor.
    parts = [s for key, s in suites.items() if key.split("/")[0] in ("connector", "cross_session")]
    kept = {k: s for k, s in suites.items() if k.split("/")[0] not in ("connector", "cross_session")}
    whole = Suite("all")
    for part in parts:
        for name in ("selected", "passed", "failed", "skipped", "cancelled"):
            setattr(whole, name, getattr(whole, name) + getattr(part, name))
        for reason, times in part.reasons.items():
            whole.skip(reason, times=times)
        whole.problems += [f"{part.name}_{problem}" for problem in part.problems]
    kept["connector/all"] = whole
    covered = ["connector/", *(["repository_python/", "connector_python/"] if "repository_python" in report else [])]
    return judge(kept, expected, covered)


def main() -> int:
    parser = argparse.ArgumentParser()
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--revision", help="full commit to test alone, without any pull request")
    which.add_argument("--pins", type=Path)
    parser.add_argument("--historic", action="store_true", help="replay pins although their branches moved on")
    parser.add_argument("--tooling", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--working-tree", action="store_true", help="add Session F's files as they are now, also uncommitted"
    )
    parser.add_argument("--own", metavar="SHA", help="also merge this commit of Session F, which wrote this tool")
    parser.add_argument("--python", type=Path, help="interpreter with this repository's development packages")
    parser.add_argument("--gefi", type=Path, help="clone of the product repository that holds the pinned commits")
    options = parser.parse_args()
    root = Path(git("rev-parse", "--show-toplevel").strip())
    single = options.revision is not None
    if single and (options.working_tree or options.historic or options.own):
        parser.error("one revision is tested as it is")
    if options.own and not re.fullmatch(r"[0-9a-f]{40}", options.own):
        parser.error("a full commit is needed, because a name can move")
    pins = {"base": options.revision, "sessions": []} if single else json.loads(options.pins.read_text())
    base = pins["base"]
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        parser.error("a full commit is needed, because a name can move")
    old = {} if single else stale(pins, root)
    if options.own:
        # Its author runs it, so this is no review. Without it nobody sees whether the others fit to Session F.
        # It is added after the check for moved branches, because it need not be on the server yet.
        pins["sessions"].append(
            {"session": "F", "sha": options.own, "reviewed_sha": options.own, "review": "its author"}
        )
    sections = tomllib.loads((root / "ownership.toml").read_text())["sessions"]
    report: dict[str, Any] = {
        "contract": "cf.integration.report.v2",
        "integration": "mock",
        "mode": "single" if single else "composite",
        "on_main": subprocess.run(["git", "merge-base", "--is-ancestor", base, "origin/main"], cwd=root).returncode
        == 0,
        "base": base,
        "sessions": {},
        "problems": [],
    }
    if options.historic:
        report["historic"] = old
    elif old:
        report["stale"] = old
        report["problems"] += [f"{name}: {why}" for name, why in old.items()]
    pinned = [pin["sha"] for pin in pins["sessions"]]
    with tempfile.TemporaryDirectory(prefix="cf-integration-") as folder:
        tree = Path(folder, "tree")
        git("worktree", "add", "--quiet", "--detach", str(tree), base, cwd=root)
        try:
            for pin in pins["sessions"]:
                name, letter, sha = pin.get("id", pin["session"]), pin["session"], pin["sha"]
                entry: dict[str, Any] = {"session": letter, "sha": sha, "review": pin.get("review")}
                report["sessions"][name] = entry
                if not re.fullmatch(r"[0-9a-f]{40}", sha) or pin.get("reviewed_sha") != sha or not pin.get("review"):
                    entry["status"] = "refused"
                    report["problems"].append(f"{name}: needs a full commit that somebody read")
                    continue
                if name in report.get("stale", {}):
                    entry["status"] = "refused"
                    continue
                # Commits that another pin holds as well are counted there. A branch may contain its predecessors.
                # `foreign` names merged commits of a session without a pin, such as an older state of Session F.
                others = [f"^{other}" for other in (*pinned, *pin.get("foreign", [])) if other != sha]
                log = git("log", "--no-merges", "--format=", "--name-only", f"{base}..{sha}", *others, cwd=root)
                files = sorted(set(log.split()))
                outside = [f for f in files if owner(f, sections) != letter]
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
            report["inputs"] = inputs(tree, options)
            listed = tree / BASE / "evaluation/expected.json"
            expected = json.loads(listed.read_text(encoding="utf-8")) if listed.is_file() else None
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
            for name in OWNED:
                tests = sorted(
                    str(p.relative_to(work))
                    for p in (work / "tests" / name).rglob("*.test.ts")
                    if "integration" not in p.parts
                )
                report.setdefault("connector", {})[name] = {"status": "not_run"}
                if tests:
                    jobs["connector", name] = ([*node, "--test", "--test-reporter=tap", *tests], work, given)
            for found in sorted((work / "tests/F/integration").glob("*.test.ts")):
                place = str(found.relative_to(work))
                command = [*node, "--test", "--test-reporter=tap", place]
                jobs["cross_session", found.name.removesuffix(".test.ts")] = (command, work, given)
            if python:
                jobs |= python_jobs(str(python), tree, options.gefi)
            with ThreadPoolExecutor(4) as pool:
                for turn in turns(jobs):
                    names = ["/".join(key) for key in turn]
                    for (group, name), result in zip(turn, pool.map(run, turn.values(), names), strict=True):
                        if name:
                            report.setdefault(group, {})[name] = result
                        else:
                            report[group] = result
            for key, wanted in (("python", python), ("gefi", options.gefi)):
                if not wanted:
                    report.setdefault("not_run", []).append(key)
        finally:
            git("worktree", "remove", "--force", str(tree), cwd=root)
    if not single:
        report["missing_sessions"] = sorted(set(OWNED) - {e.get("session", k) for k, e in report["sessions"].items()})
    if expected is None:
        report["expected"] = "this tree has no list of expected suites, so nothing could be compared with it"
    else:
        report["problems"] += shortfalls(report, expected)
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if options.out:
        options.out.write_text(text)
    print(text, end="")
    alone = [v for k, v in report.items() if k == "typecheck" or k.startswith("generated_")]
    groups = [r for k in GROUPS for r in report.get(k, {}).values()]
    failed = any(r.get("status") == "failed" for r in (*alone, *groups))
    return 1 if failed or report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

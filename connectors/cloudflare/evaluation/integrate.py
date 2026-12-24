"""Combine reviewed commits of Sessions A to F in a disposable checkout, then build and test all of it.

    python3 evaluation/integrate.py --pins evaluation/pins.json --tooling DIR [--out FILE]

A pin names one exact commit, and code runs only when the pin says who read it. DIR holds node_modules with TypeScript
and Node's types. When Session A's package files are in the pins, they are used as they are. No branch changes, and
nothing is fetched, pushed or installed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

BASE = "connectors/cloudflare/"
#: Owned paths from model issue #48, below connectors/cloudflare/.
OWNED = {
    "A": ["architecture/", "contracts/", "registry/", "transport/", "package", "tsconfig", "index.ts", "src/", "tests/A/", "tests/run", "notes/A/", "docs/architecture/", "README.md", ".gitignore"],
    "B": ["identity/", "policy/", "audit/", "posture/", "tests/B/", "notes/B/"],
    "C": ["inventory/", "workers/read/", "storage/read/", "compute/read/", "edge/read/", "tests/C/", "notes/C/"],
    "D": ["plans/", "release/", "changes/", "tests/D/", "notes/D/"],
    "E": ["metrics/", "events/", "cost/", "incident/", "automation/", "tests/E/", "notes/E/"],
    "F": ["simulator/", "mcp/", "clients/", "evaluation/", "docs/reference/", "docs/runbooks/", "tests/F/", "notes/F/"],
}
COMPILER = {
    "target": "es2024", "lib": ["es2024", "esnext.disposable"], "module": "nodenext", "moduleResolution": "nodenext", "strict": True, "noUncheckedIndexedAccess": True,
    "erasableSyntaxOnly": True, "verbatimModuleSyntax": True, "allowImportingTsExtensions": True, "noEmit": True, "types": ["node"], "skipLibCheck": True,
}


def git(*arguments: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout


def run(command: list[str], cwd: Path) -> dict[str, Any]:
    # An empty environment: no token, proxy or cloud setting can reach the code under test.
    env = {"PATH": os.environ["PATH"], "HOME": str(cwd), "TMPDIR": str(cwd.parent)}
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return {"status": "failed", "detail": ["timeout"]}
    text = done.stdout + done.stderr
    counts = {k: int(v) for k, v in re.findall(r"^(?:#|ℹ) (pass|fail|skipped|cancelled) (\d+)$", text, re.M)}
    result: dict[str, Any] = {"status": "passed" if done.returncode == 0 else "failed", **counts}
    if done.returncode:
        result["detail"] = [line.strip()[:240] for line in text.splitlines() if re.search(r"error TS|^not ok|✖|Error:", line)][:20]
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True, type=Path)
    parser.add_argument("--tooling", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    pins = json.loads(options.pins.read_text())
    root = Path(git("rev-parse", "--show-toplevel").strip())
    base = pins["base"]
    report: dict[str, Any] = {"contract": "cf.integration.report.v1", "integration": "mock", "base": base, "sessions": {}, "problems": []}
    taken: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="cf-integration-") as folder:
        tree = Path(folder, "tree")
        git("worktree", "add", "--quiet", "--detach", str(tree), base, cwd=root)
        try:
            for pin in pins["sessions"]:
                name, sha = pin["session"], pin["sha"]
                entry: dict[str, Any] = {"sha": sha, "reviewed_by": pin.get("reviewed_by")}
                report["sessions"][name] = entry
                if not re.fullmatch(r"[0-9a-f]{40}", sha) or not pin.get("reviewed_by"):
                    entry["status"] = "refused"
                    report["problems"].append(f"{name}: needs a full commit and a reviewer")
                    continue
                files = git("diff", "--name-only", "--diff-filter=d", f"{base}...{sha}", cwd=root).split()
                outside = [f for f in files if not any(f.startswith(BASE + p) for p in OWNED[name])]
                clash = [f"{f} ({taken[f]})" for f in files if f in taken]
                entry |= {"files": len(files), "outside_owned_paths": outside, "conflicts": clash}
                if outside or clash:
                    report["problems"].append(f"{name}: files outside its paths or in conflict")
                    entry["status"] = "refused"
                    continue
                taken |= dict.fromkeys(files, name)
                git("checkout", "--quiet", sha, "--", *files, cwd=tree)
                entry["status"] = "combined"
            work = tree / BASE
            (work / "node_modules").symlink_to((options.tooling / "node_modules").resolve())
            if not (work / "package.json").exists():
                (work / "package.json").write_text('{"private": true, "type": "module"}')
                report["package"] = "temporary, because Session A has none in these pins"
            config = work / "tsconfig.integration.json"
            config.write_text(json.dumps({"compilerOptions": COMPILER, "include": ["./**/*.ts"]}))
            report["typecheck"] = run(["node", "node_modules/typescript/bin/tsc", "-p", config.name], work)
            for name, entry in report["sessions"].items():
                tests = sorted(str(p.relative_to(work)) for p in (work / "tests" / name).glob("*.test.ts"))
                entry["tests"] = run(["node", "--no-warnings", "--test", *tests], work) if entry["status"] == "combined" and tests else {"status": "not_run"}
            for path in sorted((work / "tests/F/integration").glob("*.test.ts")):
                report.setdefault("cross_session", {})[path.name.removesuffix(".test.ts")] = run(["node", "--no-warnings", "--test", str(path.relative_to(work))], work)
        finally:
            git("worktree", "remove", "--force", str(tree), cwd=root)
    report["missing_sessions"] = sorted(set(OWNED) - set(report["sessions"]))
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if options.out:
        options.out.write_text(text)
    print(text, end="")
    failed = report["typecheck"]["status"] == "failed" or any(e.get("tests", {}).get("status") == "failed" for e in report["sessions"].values())
    failed = failed or any(r["status"] == "failed" for r in report.get("cross_session", {}).values())
    return 1 if failed or report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

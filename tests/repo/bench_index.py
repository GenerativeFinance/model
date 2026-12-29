"""How much of an index build a change costs, on synthetic histories (#184, #185). Not a test: it prints JSON.

    uv run python tests/repo/bench_index.py --files 1000 10000 --rounds 3

The parser is the test double, so its time is given apart and says nothing about the real one. Every build runs in a
process of its own, so that peak memory belongs to one build. Results carry `integration: mock`.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repo.support import Repo
from repo.upstream_double import DoubleBridge

from gefi_model.adapters.repo.build import Builder
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.store import Store

OWNERS = "platform/docs/architecture/service-ownership.csv"
HEAD = "source_path,decision,owner,authority_path\n"
CHANGES = ("start", "same_commit", "same", "edit", "rename", "remove", "owner")
PLACES = 40  # folders that own files


def text(number: int) -> tuple[str, str]:
    """(path, content) of one synthetic file. One in twenty has the bytes of its neighbour."""
    body = number - 1 if number % 20 == 7 else number
    folder = f"platform/packages/p{number % PLACES}"
    words = " ".join(f"ledger{(body * k) % 997}" for k in range(1, 25))
    if number % 5 == 0:
        link = f"platform/packages/p{(number + 1) % PLACES}/src/f{number + 1}.ts"
        return (
            f"{folder}/docs/f{number}.md",
            f"# Note {body}\n\n{words}\n\nSee {link} and ADR-0001.\n\n## More\n\n{words}\n",
        )
    lines = "\n".join(f"  const v{k} = value * {body + k};" for k in range(12))
    if number % 20 in (6, 7):
        return f"{folder}/src/f{number}.ts", f"export function compute{body}(value: number) {{ return value; }}\n"
    near = number - PLACES
    load = f'import {{ compute{near} }} from "./f{near}.js";\n' if near > 0 and near % 5 else ""
    use = f"compute{near}(value)" if load else "value"
    return (
        f"{folder}/src/f{number}.ts",
        f"{load}export function compute{number}(value: number) {{\n  // {words}\n{lines}\n  return {use};\n}}\n",
    )


def history(folder: Path, files: int) -> tuple[Path, dict[str, str]]:
    """A repository with one commit per kind of change, each on top of the first."""
    repo = Repo(folder)
    owners = HEAD + "".join(f"platform/packages/p{n},retain,team{n},\n" for n in range(PLACES))
    parts = []

    def commit(name: str, base: str | None, changed: dict[str, str | None]) -> None:
        parts.append(f"commit refs/heads/{name}\ncommitter t <t@example.invalid> 1700000000 +0000\ndata 1\nx\n")
        parts.append(f"from refs/heads/{base}\n" if base else "")
        for path, content in changed.items():
            data = None if content is None else content.encode()
            parts.append(f"D {path}\n" if data is None else f"M 100644 inline {path}\ndata {len(data)}\n{content}\n")
        parts.append("\n")

    start: dict[str, str | None] = {OWNERS: owners, "platform/docs/architecture/ADR-0001-x.md": "# ADR-0001: x\n"}
    start |= dict(text(n) for n in range(1, files + 1))
    (path, content), (note, words) = text(7), text(10)
    commit("start", None, start)
    commit("same", "start", {})
    commit("edit", "start", {path: content.replace("return", "// edited\n  return")})
    commit("rename", "start", {note: None, "platform/packages/p1/docs/renamed.md": words})
    commit("remove", "start", {path: None})
    commit("owner", "start", {OWNERS: owners.replace("p7,retain,team7", "p7,retire-shell,team7")})
    subprocess.run(
        ["git", "-C", str(folder), "fast-import", "--quiet"], input="".join(parts).encode(), check=True
    )  # fmt: skip
    names = ("start", "same", "edit", "rename", "remove", "owner")
    return Path(repo.path), {name: repo.git("rev-parse", name) for name in names}


def one(repo: str, root: str, commit: str, incremental: bool) -> dict[str, Any]:
    """One build. The counters sit around the public calls, so older code can be measured in the same way."""
    count = {"blobs": 0, "bytes": 0, "parser": 0.0, "builder": 0.0}
    blobs, real, build = Git.blobs, DoubleBridge.call, Builder.build

    def counted(self: Git, oids: Any) -> dict[str, bytes]:
        found = blobs(self, oids)
        count["blobs"] += len(found)
        count["bytes"] += sum(map(len, found.values()))
        return found

    def parsed(self: Any, *args: Any, **options: Any) -> Any:
        began, before = time.perf_counter(), dict(count)
        answer = real(self, *args, **options)
        count.update(before, parser=time.perf_counter() - began)  # What the parser read is not ours.
        return answer

    def built(self: Any) -> str:
        began = time.perf_counter()
        digest = str(build(self))
        count["builder"] = time.perf_counter() - began
        return digest

    Git.blobs, DoubleBridge.call, Builder.build = counted, parsed, built  # type: ignore[method-assign]
    began = time.perf_counter()
    parser: Any = DoubleBridge()
    made = Store(Path(root), keep=1).build(Git(repo), parser, commit, incremental=incremental, use_members=False)
    total = time.perf_counter() - began
    began = time.perf_counter()
    db, _ = Store(Path(root)).open(commit)
    opened = time.perf_counter() - began
    db.close()
    return {
        "digest": made["logical_digest"], "blobs_read": count["blobs"], "bytes_read": count["bytes"],
        "seconds": {"total": total, "parser_double": count["parser"], "builder": count["builder"], "open": opened},
        "publishing": made.get("seconds", {}).get("publishing"),
        "peak_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
        "database_mib": round(sum(f.stat().st_size for f in Path(root).rglob("index.sqlite")) / 2**20, 1),
        "work": made.get("work"),
    }  # fmt: skip


def measure(files: int, rounds: int, folder: Path, changes: tuple[str, ...] = CHANGES) -> list[dict[str, Any]]:
    repo, commits = history(folder / f"repo{files}", files)
    commits["same_commit"] = commits["start"]
    rows: list[dict[str, Any]] = []

    def run(root: Path, commit: str, incremental: bool) -> dict[str, Any]:
        order = [sys.executable, __file__, "--one", str(repo), str(root), commit, str(int(incremental))]
        done = subprocess.run(order, check=True, capture_output=True)
        found: dict[str, Any] = json.loads(done.stdout)
        return found

    for name in changes:
        commit = commits[name]
        times: dict[str, list[float]] = {"total": [], "parser_double": [], "builder": [], "open": []}
        last: dict[str, Any] = {}
        memory = []
        for number in range(rounds):
            root = folder / f"i{files}-{name}-{number}"
            if name != "start":
                shutil.copytree(folder / f"i{files}-start-0", root)
            last = run(root, commit, name != "start")
            for key, value in last["seconds"].items():
                times[key].append(value)
            memory.append(last["peak_mib"])
            if name != "start" or number != 0:
                shutil.rmtree(root)
        if name == "same_commit":
            last["same_as_clean"] = last["digest"] == rows[0]["digest"]
        elif name != "start":
            clean_root = folder / f"c{files}-{name}"
            clean = run(clean_root, commit, False)
            last["same_as_clean"] = clean["digest"] == last["digest"]
            shutil.rmtree(clean_root)
        last["peak_mib"] = max(memory)
        middle = {key: round(statistics.median(value), 3) for key, value in times.items()}
        worst = {key: round(max(value), 3) for key, value in times.items()}
        rows.append({"files": files, "change": name, "rounds": rounds, **last, "seconds": middle, "slowest": worst})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, nargs="+", default=[1000])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--changes", nargs="+", choices=CHANGES[1:], default=CHANGES[1:])
    parser.add_argument("--one", nargs=4)
    args = parser.parse_args()
    if args.one:
        repo, root, commit, incremental = args.one
        print(json.dumps(one(repo, root, commit, incremental == "1")))
        return
    with tempfile.TemporaryDirectory() as folder:
        for files in args.files:
            for row in measure(files, args.rounds, Path(folder), ("start", *args.changes)):
                print(json.dumps({"integration": "mock", **row}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()

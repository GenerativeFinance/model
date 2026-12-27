"""Replay session 1's first repair without using its runner, and test the candidate against cases it was not given.

Usage: python eval/inspections/replay_repair_01.py MODEL_CHECKOUT GEFI_CLONE

The extra cases follow from `pilots/repair-01/issue.md` alone. Node runs them without a sandbox, so read the candidate
first. Exit code 1 means that a frozen test failed. A differing extra case is reported, not judged.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MONEY, RATES = ("A-01", "A-02", "A-05"), ("A-03", "A-04", "A-06")
CASES = (
    *(("refuse", i, t) for i in RATES for t in ("5,", ",5", "2,5%", "1,000.5", "2,5 ", "2\u00a0,5", "2 5%")),
    *(
        ("refuse", i, t)
        for i in MONEY
        for t in ("5,400,00", "5,,400,000", "5,400,000,", "5400,000", "5, 400,000", "1,00")
    ),
    *(
        ("keep", i, t)
        for i in MONEY
        for t in ("12,345", "999", "1,234.5", "  7,000  ", "7000.", "+5,400", "+5400", "5e3")
    ),
    *(("keep", i, t) for i in RATES for t in ("2", "2.50", "+2.5", "0", "2.5%", "\t3", "1e0")),
)
PROBE = """
import { readFileSync } from "node:fs";
import { baselineDraft, reportBundle } from "./src/lib/m8/model-workspace.ts";
import { calculateRunwayForm } from "./src/lib/site/runway-inputs.ts";
const out = JSON.parse(readFileSync(0, "utf8")).map(([, id, text]) => {
  const result = calculateRunwayForm({ ...baselineDraft(), [id]: text }, 1);
  return result.ok ? reportBundle(result.run).assumptions.find((a) => a.id === id).value : null;
});
console.log(JSON.stringify(out));
"""


def git(repo: Path, *arguments: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True, check=True).stdout  # noqa: S603, S607


def node(folder: Path, *arguments: str, stdin: str = "") -> str:
    done = subprocess.run(  # noqa: S603
        ["node", "--import", "./scripts/ts-extension-hook.mjs", *arguments],  # noqa: S607
        cwd=folder,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.stdout


def outcomes(folder: Path, test: str) -> list[bool]:
    text = node(folder, "--test", "--test-reporter=tap", test)
    return [state == "ok" for state in re.findall(r"^(?: {4})?(ok|not ok) \d+ - (?!.*\.mjs$)", text, re.M)]


def main(model: Path, product: Path) -> int:
    pilot = model / "pilots" / "repair-01"
    spec = json.loads((pilot / "pilot.json").read_text(encoding="utf-8"))
    parent = git(product, "rev-parse", f"{spec['fixing_sha']}^").decode().strip()
    versions = {"before": None, "candidate": (pilot / "candidate.ts").read_bytes(), "product_fix": b""}
    site = Path(spec["writable"]).parent.relative_to(spec["workdir"])

    def one(name: str) -> dict[str, object]:
        commit = spec["fixing_sha"] if name == "product_fix" else spec["failing_sha"]
        with tempfile.TemporaryDirectory() as scratch:
            with tarfile.open(fileobj=io.BytesIO(git(product, "archive", commit, *spec["load"]))) as bundle:
                bundle.extractall(scratch, filter="data")
            folder = Path(scratch) / spec["workdir"]
            if name == "candidate":
                (Path(scratch) / spec["writable"]).write_bytes(versions["candidate"] or b"")
            (folder / site / "a.test.mjs").write_bytes((pilot / "regression.test.mjs").read_bytes())
            (folder / site / "b.test.mjs").write_bytes(
                git(product, "show", f"{spec['fixing_sha']}:{spec['existing']['path']}")
            )
            (folder / "probe.mjs").write_text(PROBE, encoding="utf-8")
            return {
                "existing": outcomes(folder, str(site / "runway-inputs.test.mjs")),
                "regression": outcomes(folder, str(site / "a.test.mjs")),
                "product_later_tests": outcomes(folder, str(site / "b.test.mjs")),
                "extra": json.loads(node(folder, "probe.mjs", stdin=json.dumps(CASES)) or "null"),
            }

    with ThreadPoolExecutor(3) as pool:
        found = dict(zip(versions, pool.map(one, versions), strict=True))
    before, after = found["before"], found["candidate"]
    odd = []
    for (want, field, text), old, new, fix in zip(
        CASES, before.pop("extra"), after.pop("extra"), found["product_fix"].pop("extra"), strict=True
    ):
        if (want == "refuse" and new is not None) or (want == "keep" and new != old):
            odd.append(
                {"field": field, "text": text, "want": want, "before": old, "candidate": new, "product_fix": fix}
            )
    good = (
        parent == spec["failing_sha"]
        and all(before["existing"])
        and before["regression"] == [False, False, False, True]
        and after["existing"] == [True] * 5
        and after["regression"] == [True] * 4
    )
    report = {"frozen_tests_reproduced": good, "parent_is_failing": parent == spec["failing_sha"], "tests": found}
    sys.stdout.write(json.dumps({**report, "extra_cases": len(CASES), "extra_differences": odd}, indent=1) + "\n")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))

"""Compare what commits showed alone with what they showed together.

    python3 evaluation/compare.py --together ALL.json --alone ONE.json [--alone TWO.json ...]

All files are reports of `integrate.py`, the first made with `--pins` and the others with `--revision`. A green
combination can hide that one commit fails alone, and two green commits can break each other or lose tests in a merge.
A test that nobody ran is never counted as equal. Nothing here qualifies anything.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

CONTRACT = "cf.integration.report.v2"
GROUPS = ("connector", "cross_session", "connector_python", "repository_python")
ALONE = ("typecheck", "generated_contracts", "generated_architecture")


def steps(report: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Every check of a report by one name."""
    found = {name: report[name] for name in ALONE if isinstance(report.get(name), Mapping)}
    for group in GROUPS:
        found |= {f"{group}/{name}": result for name, result in report.get(group, {}).items()}
    return found


def unfit(report: object, mode: str) -> list[str]:
    """Why this file cannot be compared at all."""
    if not isinstance(report, Mapping) or report.get("contract") != CONTRACT:
        return ["not_a_report"]
    problems = []
    if report.get("mode") != mode:
        problems.append(f"not_{mode}")
    if report.get("integration") != "mock":
        problems.append("integration_not_stated")
    if report.get("stale") or report.get("historic"):
        problems.append("pins_are_stale")
    if not steps(report):
        problems.append("nothing_was_run")
    if not (report.get("inputs") or {}).get("tools"):
        problems.append("tools_not_recorded")
    return problems


def compare(together: Mapping[str, Any], alone: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    problems = [f"together: {p}" for p in unfit(together, "composite")]
    if not alone:
        problems.append("no commit was tested alone")
    for n, one in enumerate(alone):
        problems += [f"alone {n + 1}: {p}" for p in unfit(one, "single")]
    if problems:
        return {"contract": "cf.integration.comparison.v1", "comparable": False, "problems": problems}
    merged = {s["sha"]: name for name, s in together["sessions"].items() if s.get("status") == "combined"}
    left = {s["sha"] for s in together["sessions"].values() if s.get("status") != "combined"}
    names: dict[str, str] = {together["base"]: "base", **{sha: name for sha, name in merged.items() if sha}}
    all_together = steps(together)
    commits: dict[str, Any] = {}
    seen: set[str] = set()
    for one in alone:
        sha = one["base"]
        name = names.get(sha)
        if name is None:
            problems.append(f"{sha[:9]}: {'was refused by' if sha in left else 'is not in'} the combination")
            continue
        if name in commits:
            problems.append(f"{name}: was given twice")
            continue
        for key in ("tools", "product"):
            if one["inputs"].get(key) != together["inputs"].get(key):
                problems.append(f"{name}: ran with another {'set of tools' if key == 'tools' else 'product commit'}")
        own = steps(one)
        rows: dict[str, list[str]] = {k: [] for k in ("fails_alone", "broken_together", "not_run_together", "fewer")}
        for step, was in sorted(own.items()):
            now = all_together.get(step)
            if was.get("status") == "failed":
                # Also when the combination is green: this commit would break main if it came first.
                rows["fails_alone"].append(step)
            if was.get("status") != "passed":
                continue
            seen.add(step)
            if now is None or now.get("status") == "not_run":
                rows["not_run_together"].append(step)
            elif now.get("status") != "passed":
                rows["broken_together"].append(step)
            elif now.get("passed", 0) < was.get("passed", 0):
                rows["fewer"].append(f"{step}: {now['passed']} of {was['passed']}")
        commits[name] = {"sha": sha, **{key: found for key, found in rows.items() if found}}
        problems += [f"{name}: {key.replace('_', ' ')}: {entry}" for key, found in rows.items() for entry in found]
    missing = sorted(set(names.values()) - set(commits))
    # Failing together, although nobody who was asked had it green alone.
    only = sorted(k for k, v in all_together.items() if v.get("status") == "failed" and k not in seen)
    problems += [f"together: fails: {step}" for step in only]
    return {
        "contract": "cf.integration.comparison.v1",
        "comparable": True,
        "integration": "mock",
        "base": together["base"],
        "tree": together["inputs"].get("tree"),
        "commits": commits,
        "not_run_alone": missing,
        "problems": problems,
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--together", required=True, type=Path)
    parser.add_argument("--alone", required=True, type=Path, action="append")
    options = parser.parse_args(arguments)
    found = compare(json.loads(options.together.read_text()), [json.loads(p.read_text()) for p in options.alone])
    print(json.dumps(found, indent=2))
    return 1 if found["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())

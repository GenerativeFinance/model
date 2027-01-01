"""Say what a test run really showed: how many tests ran, which did not, and why.

    python3 evidence.py ci --pytest FILE.xml --node FILE.txt --python FILE.txt [--summary FILE]
    python3 evidence.py hosted --run RUN.json --jobs JOBS.json --commit COMMIT.json --sha COMMIT --tree TREE

`ci` reads the output of the suites that need no network, no product clone and no person. It fails for a suite that is
missing or shrank, for a test that was skipped for a reason nobody listed in `expected.json`, and for counts that do not
add up. `hosted` reads the jobs of one GitHub Actions run, as the API gives them. Neither runs anything.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

EXPECTED = Path(__file__).with_name("expected.json")
#: Why a test did not run. The first pattern that is found in the reason counts. Anything else is unexpected.
REASONS: tuple[tuple[str, str], ...] = (
    (
        "product_clone_missing",
        r"GEFI_MODEL_PRODUCT_REPO|GEFI_REPO|clone of the product|product repository|product checkout"
        r"|the checkout does",
    ),
    ("model_runtime_missing", r"GEFI_TINY_MODELS|GEFI_LLAMA_SERVER|GEFI_MLX_PYTHON"),
    ("human_evaluation_missing", r"human (?:label|evaluation|review)|independent (?:label|review)er"),
    ("optional_service_missing", r"PostgreSQL|wrangler"),
    (
        "host_cannot",
        r"this host|unprivileged namespaces|shared-kernel|Linux names|OpenSSL 3|\broot\b|another user cannot",
    ),
    ("optional_program_missing", r"[Nn]eeds Node|[Nn]ode is not installed|\brustc\b|\bcargo\b"),
    ("optional_package_missing", r"could not import|No module named|needs numpy"),
    (
        "optional_part_missing",
        r"not_run: |is not in this tree|is not merged here|is not here$|_(?:TREES?|SRC) is not set|_PYTHON",
    ),
)  # fmt: skip

Reader = Callable[[str], dict[str, "Suite"]]


def reason_code(text: str) -> str:
    return next((code for code, pattern in REASONS if re.search(pattern, text)), "unexpected")


@dataclass
class Suite:
    """One suite. `selected` is what the runner says it chose, and the parts have to add up to it."""

    name: str
    selected: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    skipped_in: dict[str, set[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def skip(self, reason: str, place: str | None = None, times: int = 1) -> None:
        self.reasons[reason] = self.reasons.get(reason, 0) + times
        if place:
            self.skipped_in.setdefault(place, set()).add(reason_code(reason))

    @property
    def codes(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for reason, times in self.reasons.items():
            found[reason_code(reason)] = found.get(reason_code(reason), 0) + times
        return dict(sorted(found.items()))

    def close(self) -> Suite:
        if self.selected != self.passed + self.failed + self.skipped + self.cancelled:
            self.problems.append("counts_do_not_add_up")
        if unnamed := self.skipped - sum(self.reasons.values()):
            self.problems.append("skip_without_a_reason" if unnamed > 0 else "more_reasons_than_skips")
        return self

    def to_json(self) -> dict[str, Any]:
        ok = not self.problems and not self.failed and not self.cancelled and self.passed > 0
        return {
            "status": "passed" if ok else "failed" if self.failed or self.problems else "not_run",
            "selected": self.selected,
            "passed": self.passed,
            "failed": self.failed,
            "cancelled": self.cancelled,
            "skipped": self.skipped,
            "skips": self.codes,
            **({"skip_reasons": dict(sorted(self.reasons.items()))} if self.reasons else {}),
            **({"problems": self.problems} if self.problems else {}),
        }


def skip_reason(element: ET.Element) -> str:
    """For a whole file, pytest puts the reason behind the path of the file, and a path must not count as a reason."""
    message = element.get("message") or ""
    whole = re.search(r"Skipped: (.*)['\"]\)$", element.text or "", re.S)
    return whole[1] if message == "collection skipped" and whole else message


def read_pytest(xml: str) -> dict[str, Suite]:
    """The JUnit report of pytest with `junit_family=xunit1`, one suite for each folder below `tests`."""
    if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise ValueError("a report has no document type")
    suites: dict[str, Suite] = {}
    total = 0
    root = ET.fromstring(xml)  # noqa: S314 - made by our own run, and entities are refused above
    for part in root.iter("testsuite"):
        total += int(part.get("tests", "0"))
    for case in root.iter("testcase"):
        file = case.get("file") or ""
        folder = Path(file).parts[1] if len(Path(file).parts) > 2 else "unknown"
        suite = suites.setdefault(f"repository_python/tests_{folder}", Suite(f"tests_{folder}"))
        suite.selected += 1
        kinds = {child.tag for child in case}
        if kinds & {"failure", "error"}:
            suite.failed += 1
        elif "skipped" in kinds:
            suite.skipped += 1
            suite.skip(next(skip_reason(c) for c in case if c.tag == "skipped") or "no reason", file)
        else:
            suite.passed += 1
    for suite in suites.values():
        suite.close()
    if total != sum(s.selected for s in suites.values()) and suites:
        next(iter(suites.values())).problems.append("report_is_cut_off")
    return suites


def read_node(text: str, name: str) -> Suite:
    """TAP or the `spec` form of Node's test runner."""
    suite = Suite(name)
    ends = {
        k: int(n) for k, n in re.findall(r"^(?:#|\u2139) (tests|pass|fail|cancelled|skipped|todo) (\d+)$", text, re.M)
    }
    if set(ends) != {"tests", "pass", "fail", "cancelled", "skipped", "todo"}:
        suite.problems.append("report_is_cut_off")
        return suite
    suite.selected, suite.passed, suite.failed = ends["tests"], ends["pass"], ends["fail"]
    # An open TODO is no result either.
    suite.cancelled, suite.skipped = ends["cancelled"], ends["skipped"] + ends["todo"]
    for reason in re.findall(r"^\s*(?:not )?ok .*# (?:SKIP|TODO)(?: (.+))?$", text, re.M | re.I):
        suite.skip(reason or "no reason")
    for reason in re.findall(r"^\s*\ufe63 .*?(?:\([\d.]+ms\))? # (.+)$", text, re.M):
        suite.skip(reason)
    return suite.close()


def read_unittest(text: str, name: str) -> Suite:
    """The output of `unittest -v`."""
    suite = Suite(name)
    ran = re.findall(r"^Ran (\d+) tests? in", text, re.M)
    end = re.findall(r"^(OK|FAILED)(?: \((.+)\))?$", text, re.M)
    if len(ran) != 1 or len(end) != 1:
        suite.problems.append("report_is_cut_off")
        return suite
    told = {k.strip(): int(v) for k, v in re.findall(r"([a-z ]+)=(\d+)", end[0][1])}
    suite.selected, suite.skipped = int(ran[0]), told.get("skipped", 0)
    suite.failed = told.get("failures", 0) + told.get("errors", 0) + told.get("unexpected successes", 0)
    if known := told.get("expected failures", 0):
        # `OK` for Python, but a test that fails as expected shows nothing. It counts like one that did not run.
        suite.skipped += known
        suite.skip("expected to fail", times=known)
    suite.passed = max(0, suite.selected - suite.failed - suite.skipped)
    for reason in re.findall(r"skipped ['\"](.+)['\"]$", text, re.M):
        suite.skip(reason)
    if end[0][0] == "FAILED" and not suite.failed:
        suite.failed, suite.passed = 1, max(0, suite.passed - 1)
    return suite.close()


def read_python_sh(text: str) -> dict[str, Suite]:
    """The output of `python.sh`: one part for each file, after a line `== name`."""
    parts = re.split(r"^== (\w+)$", text, flags=re.M)[1:]
    pairs = zip(parts[::2], parts[1::2], strict=True)
    return {f"connector_python/{name}": read_unittest(body, name) for name, body in pairs}


def judge(suites: Mapping[str, Suite], expected: Mapping[str, Any], places: Iterable[str] = ("",)) -> list[str]:
    """What keeps this run from being evidence. `places` are beginnings of suite names that this run had to cover."""
    problems = []
    floors: Mapping[str, int] = expected["least_passed"]
    may_skip: Mapping[str, list[str]] = expected["may_skip"]
    # Suites of branches that are not merged yet. They may be absent, and they have to pass as soon as they are there.
    floors = {**{name: least for name, least in expected.get("when_present", {}).items() if name in suites}, **floors}
    for name, least in sorted(floors.items()):
        if not any(name.startswith(place) for place in places):
            continue
        suite = suites.get(name)
        if suite is None or suite.selected == 0:
            problems.append(f"{name}: missing or empty")
        elif suite.passed < least:
            problems.append(f"{name}: {suite.passed} tests passed, and {least} have to")
    for name, suite in sorted(suites.items()):
        problems += [f"{name}: {problem}" for problem in suite.problems]
        if suite.failed or suite.cancelled:
            problems.append(f"{name}: {suite.failed} failed, {suite.cancelled} cancelled")
        if name not in floors:
            problems.append(f"{name}: not listed in expected.json")
        if suite.skipped_in:
            for file, codes in sorted(suite.skipped_in.items()):
                for code in sorted(codes - set(may_skip.get(file, []))):
                    problems.append(f"{file}: skipped a test, {code}")
        else:
            for code in sorted(set(suite.codes) - set(may_skip.get(name, []))):
                problems.append(f"{name}: skipped a test, {code}")
    return problems


def summary(suites: Mapping[str, Suite], problems: list[str], unmeasured: Mapping[str, str]) -> str:
    """Markdown for a person. It names what was not measured before anything else can look complete."""
    rows = [
        f"| {name} | {s.selected} | {s.passed} | {s.failed + s.cancelled} | {s.skipped} | "
        f"{', '.join(f'{code} {n}' for code, n in s.codes.items())} |"
        for name, s in sorted(suites.items())
    ]
    left = [f"- `{code}`: {text}" for code, text in unmeasured.items()]
    state = "The offline suites passed." if not problems else f"**{len(problems)} open points**"
    return "\n".join(
        [
            "## Offline evidence",
            "",
            state,
            "",
            *(f"- {p}" for p in problems),
            "",
            "| Suite | Selected | Passed | Failed | Skipped | Reasons |",
            "| --- | --- | --- | --- | --- | --- |",
            *rows,
            "",
            "Never measured here, and not implied by a green check:",
            "",
            *left,
            "",
        ]
    )


def _duration(job: Mapping[str, Any]) -> float | None:
    try:
        start = datetime.fromisoformat(job["started_at"])
        end = datetime.fromisoformat(job["completed_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if start.tzinfo is None or end.tzinfo is None or start > end:
        return None
    return (end - start).total_seconds() / 60


def hosted(
    run: Mapping[str, Any], jobs: Mapping[str, Any], commit: object, sha: str, tree: str, budget_minutes: int
) -> dict[str, Any]:
    """Match one main push and run attempt to a commit and its separately supplied Git tree."""
    repository = "GenerativeFinance/model"
    run_id, attempt = run.get("id"), run.get("run_attempt")
    problems = []
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or run.get("head_sha") != sha:
        problems.append("wrong_commit")
    if not isinstance(commit, Mapping) or commit.get("sha") != sha:
        problems.append("wrong_commit_object")
    commit_tree = commit.get("tree") if isinstance(commit, Mapping) else None
    if not re.fullmatch(r"[a-f0-9]{40}", tree) or not isinstance(commit_tree, dict) or commit_tree.get("sha") != tree:
        problems.append("wrong_tree")
    if run.get("event") != "push" or run.get("head_branch") != "main":
        problems.append("not_main_push")
    for role in ("repository", "head_repository"):
        repo = run.get(role)
        if not isinstance(repo, dict) or repo.get("full_name") != repository:
            problems.append(f"wrong_{role}")
    if run.get("path") != ".github/workflows/ci.yml":
        problems.append("wrong_workflow")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        problems.append("run_unsuccessful")
    if type(run_id) is not int or type(attempt) is not int or run_id < 1 or attempt < 1:
        problems.append("missing_run_identity")

    rows = jobs.get("jobs")
    found: dict[str, Any] = {}
    if not isinstance(rows, list) or type(jobs.get("total_count")) is not int or len(rows) != jobs["total_count"]:
        problems.append("incomplete_jobs")
        rows = []
    if any(not isinstance(job, dict) for job in rows):
        problems.append("invalid_jobs")
        rows = []
    for name in ("check", "connector"):
        mine = [j for j in rows if j.get("name") == name]
        if len(mine) != 1:
            found[name] = {"status": "missing" if not mine else "several"}
            continue
        job = mine[0]
        minutes = _duration(job)
        conclusion = job.get("conclusion")
        if (
            type(job.get("run_id")) is not int
            or type(job.get("run_attempt")) is not int
            or (job.get("head_sha"), job.get("run_id"), job.get("run_attempt")) != (sha, run_id, attempt)
        ):
            state = "wrong_run"
        elif job.get("status") != "completed":
            state = "unfinished"
        elif conclusion != "success":
            state = conclusion if conclusion in ("cancelled", "skipped", "failure", "timed_out") else "unsuccessful"
        elif minutes is None:
            state = "timing_unknown"
        elif minutes > budget_minutes:
            state = "over_budget"
        else:
            state = "passed"
        found[name] = {
            "status": state,
            "minutes": round(minutes, 2) if minutes is not None else None,
            "budget_minutes": budget_minutes,
            "url": job.get("html_url"),
        }
    return {
        "sha": sha,
        "tree": tree,
        "run_id": run_id,
        "run_attempt": attempt,
        "ok": not problems and all(j["status"] == "passed" for j in found.values()),
        "problems": problems,
        "jobs": found,
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    kinds = parser.add_subparsers(dest="kind", required=True)
    ci = kinds.add_parser("ci")
    ci.add_argument("--pytest", type=Path, nargs="+", default=[])
    ci.add_argument("--node", type=Path)
    ci.add_argument("--python", type=Path)
    ci.add_argument("--summary", type=Path)
    online = kinds.add_parser("hosted")
    online.add_argument("--run", type=Path, required=True)
    online.add_argument("--jobs", type=Path, required=True)
    online.add_argument("--commit", type=Path, required=True, help="GitHub Git commit API response")
    online.add_argument("--sha", required=True)
    online.add_argument("--tree", required=True)
    options = parser.parse_args(arguments)
    if options.kind == "hosted":
        report = hosted(
            json.loads(options.run.read_text()),
            json.loads(options.jobs.read_text()),
            json.loads(options.commit.read_text()),
            options.sha,
            options.tree,
            15,
        )
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    suites: dict[str, Suite] = {}
    places = []
    problems = []
    reports: list[tuple[Path | None, str, Reader]] = [
        *((path, "repository_python/", read_pytest) for path in options.pytest),
        (options.node, "connector/", lambda text: {"connector/all": read_node(text, "all")}),
        (options.python, "connector_python/", read_python_sh),
    ]
    for path, place, read in reports:
        if path is None:
            continue
        places.append(place)
        if path.is_file():
            found = read(path.read_text(encoding="utf-8"))
            problems += [f"{name}: in two reports" for name in sorted(set(found) & set(suites))]
            suites |= found
        else:
            problems.append(f"{place}: there is no report")
    if not places:
        parser.error("no report was named")
    problems += judge(suites, expected, places)
    text = summary(suites, problems, expected["not_measured_offline"])
    if options.summary:
        with options.summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

"""What counts as evidence of a test run. The reports here are invented, except that their form is the runners' own."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evaluation"))
from compare import compare  # noqa: E402
from evidence import (  # noqa: E402
    EXPECTED,
    hosted,
    judge,
    main,
    read_node,
    read_pytest,
    read_python_sh,
    read_unittest,
    reason_code,
)
from integrate import command_hash, run, shortfalls, stale, turns, why  # noqa: E402

SHA = "a" * 40
TREE = "c" * 40
COMMIT = {"sha": SHA, "tree": {"sha": TREE}}


def junit(*cases: tuple[str, str], total: int | None = None) -> str:
    kinds = {
        "pass": "",
        "fail": "<failure message='x'/>",
        "clone": "<skipped message='GEFI_MODEL_PRODUCT_REPO is not set'/>",
        "odd": "<skipped message='flaky'/>",
    }
    body = "".join(f"<testcase name='t' file='{file}'>{kinds[kind]}</testcase>" for file, kind in cases)
    size = len(cases) if total is None else total
    return f"<testsuites><testsuite tests='{size}'>{body}</testsuite></testsuites>"


def tap(passed: int, skipped: int = 0, cancelled: int = 0, reason: str = "GEFI_REPO names no clone") -> str:
    rows = [f"ok {n} - t # SKIP {reason}" for n in range(skipped)]
    ends = {"tests": passed + skipped + cancelled, "suites": 0, "pass": passed, "fail": 0, "cancelled": cancelled}
    return "\n".join([*rows, *(f"# {k} {v}" for k, v in (ends | {"skipped": skipped, "todo": 0}).items())])


class ReadTest(unittest.TestCase):
    def test_pytest_folders_and_reasons(self) -> None:
        found = read_pytest(junit(("tests/unit/test_a.py", "pass"), ("tests/repo/test_b.py", "clone")))
        self.assertEqual(found["repository_python/tests_unit"].to_json()["status"], "passed")
        repo = found["repository_python/tests_repo"].to_json()
        self.assertEqual((repo["status"], repo["skips"]), ("not_run", {"product_clone_missing": 1}))
        cut = read_pytest(junit(("tests/unit/test_a.py", "pass"), total=2))
        self.assertIn("report_is_cut_off", cut["repository_python/tests_unit"].problems)
        with self.assertRaises(ValueError):
            read_pytest("<!DOCTYPE x><testsuites/>")

    def test_a_file_that_is_skipped_as_a_whole_keeps_its_reason(self) -> None:
        def skips(text: str) -> dict[str, int]:
            """As pytest writes it. The folder `root` in the path would match a reason of its own."""
            whole = f"<skipped message='collection skipped'>('/root/tests/unit/test_a.py', 7, \"{text}\")</skipped>"
            xml = junit(("tests/unit/test_a.py", "odd")).replace("<skipped message='flaky'/>", whole)
            self.assertIn(whole, xml)
            return read_pytest(xml)["repository_python/tests_unit"].codes

        self.assertEqual(skips("Skipped: not_run: a part is not in this tree"), {"optional_part_missing": 1})
        self.assertEqual(skips("Skipped: no time today"), {"unexpected": 1})
        self.assertEqual(skips("something else"), {"unexpected": 1})

    def test_node_and_a_cancelled_or_unfinished_run(self) -> None:
        good = read_node(tap(3, 1), "n")
        self.assertEqual((good.passed, good.codes, good.problems), (3, {"product_clone_missing": 1}, []))
        self.assertEqual(read_node(tap(3, cancelled=1), "n").to_json()["status"], "not_run")
        self.assertEqual(read_node("ok 1 - t", "n").problems, ["report_is_cut_off"])
        self.assertEqual(read_node(tap(3).replace("# pass 3", "# pass 2"), "n").problems, ["counts_do_not_add_up"])

    def test_unittest_as_it_prints(self) -> None:
        source = """
import unittest
class T(unittest.TestCase):
    def test_a(self): pass
    @unittest.skip("needs a clone of the product repository")
    def test_b(self): pass
    def test_c(self): self.fail("no")
unittest.main()
"""
        done = subprocess.run([sys.executable, "-c", source, "-v"], capture_output=True, text=True)
        found = read_unittest(done.stderr, "u")
        self.assertEqual((found.selected, found.passed, found.failed, found.skipped), (3, 1, 1, 1))
        self.assertEqual((found.codes, found.problems), ({"product_clone_missing": 1}, []))
        self.assertEqual(read_unittest("Traceback", "u").problems, ["report_is_cut_off"])
        known = read_unittest(
            "Ran 3 tests in 0.1s\n\nOK (skipped=1, expected failures=1)\nx ... skipped 'flaky'\n", "u"
        )
        self.assertEqual((known.passed, known.skipped, known.codes, known.problems), (1, 2, {"unexpected": 2}, []))
        self.assertEqual(read_unittest("Ran 2 tests in 0.1s\n\nFAILED (unexpected successes=1)\n", "u").failed, 1)
        self.assertEqual(
            set(read_python_sh(f"x\n== a\n{done.stderr}\n== b\n")), {"connector_python/a", "connector_python/b"}
        )

    def test_every_reason_has_its_own_code(self) -> None:
        for text, code in (
            ("GEFI_MODEL_PRODUCT_REPO is not set", "product_clone_missing"),
            ("could not import 'pypdf'", "optional_package_missing"),
            ("this host has no unprivileged namespaces", "host_cannot"),
            ("GEFI_TINY_MODELS and GEFI_LLAMA_SERVER are not set", "model_runtime_missing"),
            ("needs an independent reviewer", "human_evaluation_missing"),
            ("not_run: session E's file is not in this tree", "optional_part_missing"),
            ("flaky on Tuesdays", "unexpected"),
        ):
            self.assertEqual(reason_code(text), code)


def report(mode: str, base: str, sessions: dict[str, str] | None = None, **suites: Any) -> dict[str, Any]:
    """A report of `integrate.py` with one group. A number is a suite that passed with so many tests."""
    rows = {k: {"status": "passed", "passed": v} if isinstance(v, int) else {"status": v} for k, v in suites.items()}
    return {
        "contract": "cf.integration.report.v2",
        "integration": "mock",
        "mode": mode,
        "base": base,
        "inputs": {"tree": "t", "product": None, "tools": {"node": "v22"}},
        "sessions": {k: {"sha": sha, "status": "combined"} for k, sha in (sessions or {}).items()},
        "repository_python": rows,
    }


class CompareTest(unittest.TestCase):
    def test_what_only_the_comparison_shows(self) -> None:
        base, one, two = "a" * 40, "b" * 40, "c" * 40
        together = report("composite", base, {"A": one, "B": two}, unit=12, repo=7, late="failed", quiet="not_run")
        fine = [report("single", base, unit=10), report("single", one, unit=12), report("single", two, repo=7)]
        clean = report("composite", base, {"A": one, "B": two}, unit=12, repo=7)
        self.assertEqual(compare(clean, fine)["problems"], [])
        self.assertEqual(compare(clean, fine[:2])["not_run_alone"], ["B"])
        found = compare(together, [*fine[:2], report("single", two, unit=14, repo="failed", quiet=3, gone=1, late=2)])
        self.assertEqual(
            found["problems"],
            [
                "B: fails alone: repository_python/repo",
                "B: broken together: repository_python/late",
                "B: not run together: repository_python/gone",
                "B: not run together: repository_python/quiet",
                "B: fewer: repository_python/unit: 12 of 14",
            ],
        )
        self.assertEqual(compare(together, fine)["problems"], ["together: fails: repository_python/late"])

    def test_reports_that_cannot_be_compared(self) -> None:
        base, one = "a" * 40, "b" * 40
        together, alone = report("composite", base, {"A": one}, unit=1), report("single", one, unit=1)
        for first, second, problem in (
            (alone, [alone], "together: not_composite"),
            (together, [together], "alone 1: not_single"),
            (together, [], "no commit was tested alone"),
            (together, [{}], "alone 1: not_a_report"),
            ({**together, "stale": {"A": "moved"}}, [alone], "together: pins_are_stale"),
            (together, [report("single", one)], "alone 1: nothing_was_run"),
            (together, [{**alone, "inputs": {}}], "alone 1: tools_not_recorded"),
        ):
            with self.subTest(problem):
                self.assertEqual(
                    (compare(first, second)["comparable"], compare(first, second)["problems"]), (False, [problem])
                )
        other = {**alone, "inputs": {"product": "x", "tools": {"node": "v24"}}}
        self.assertEqual(
            compare(together, [other])["problems"],
            ["A: ran with another set of tools", "A: ran with another product commit"],
        )
        self.assertEqual(
            compare(together, [alone, alone, report("single", "d" * 40, unit=1)])["problems"],
            ["A: was given twice", "ddddddddd: is not in the combination"],
        )


LISTED: dict[str, Any] = {
    "least_passed": {"repository_python/tests_unit": 1, "repository_python/tests_repo": 1},
    "when_present": {"repository_python/tests_later": 2},
    "may_skip": {"tests/repo/test_b.py": ["product_clone_missing"]},
}


class JudgeTest(unittest.TestCase):
    def asked(self, *cases: tuple[str, str]) -> list[str]:
        return judge(read_pytest(junit(*cases)), LISTED, ["repository_python/"])

    def test_only_a_whole_run_is_evidence(self) -> None:
        unit, repo = ("tests/unit/test_a.py", "pass"), ("tests/repo/test_b.py", "pass")
        self.assertEqual(self.asked(unit, repo, ("tests/repo/test_b.py", "clone")), [])
        for cases, problem in (
            ((unit,), "repository_python/tests_repo: missing or empty"),
            ((unit, ("tests/repo/test_b.py", "clone")), "repository_python/tests_repo: 0 tests passed, and 1 have to"),
            ((unit, repo, ("tests/repo/test_b.py", "odd")), "tests/repo/test_b.py: skipped a test, unexpected"),
            (
                (unit, repo, ("tests/unit/test_a.py", "clone")),
                "tests/unit/test_a.py: skipped a test, product_clone_missing",
            ),
            ((unit, repo, ("tests/new/test_c.py", "pass")), "repository_python/tests_new: not listed in expected.json"),
            ((unit, repo, ("tests/unit/test_a.py", "fail")), "repository_python/tests_unit: 1 failed, 0 cancelled"),
        ):
            self.assertEqual(self.asked(*cases), [problem])

    def test_a_suite_of_an_open_branch_may_be_absent_but_not_weak(self) -> None:
        both = (("tests/unit/test_a.py", "pass"), ("tests/repo/test_b.py", "pass"))
        later = ("tests/later/test_d.py", "pass")
        self.assertEqual(self.asked(*both), [])
        self.assertEqual(self.asked(*both, later, later), [])
        self.assertEqual(self.asked(*both, later), ["repository_python/tests_later: 1 tests passed, and 2 have to"])

    def test_parts_of_one_run_are_read_together_and_no_suite_twice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parts = [Path(folder, name) for name in ("unit.xml", "repo.xml", "again.xml", "gone.xml")]
            for part, suite in zip(parts, ("unit", "repo", "unit"), strict=False):
                part.write_text(junit((f"tests/{suite}/test_a.py", "pass")), encoding="utf-8")
            page = Path(folder, "summary.md")
            self.assertEqual(main(["ci", "--pytest", *map(str, parts), "--summary", str(page)]), 1)
            text = page.read_text(encoding="utf-8")
        self.assertIn("repository_python/tests_unit: in two reports", text)
        self.assertNotIn("repository_python/tests_repo: in two reports", text)
        self.assertIn("repository_python/tests_repo | 1 | 1", text)
        self.assertIn("repository_python/: there is no report", text)

    def test_the_command_fails_without_a_report_and_names_what_is_unmeasured(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder, "summary.md")
            self.assertEqual(main(["ci", "--node", str(Path(folder, "none")), "--summary", str(page)]), 1)
            text = page.read_text(encoding="utf-8")
        self.assertIn("connector/: there is no report", text)
        self.assertIn("connector/all: missing or empty", text)
        for code in json.loads(EXPECTED.read_text(encoding="utf-8"))["not_measured_offline"]:
            self.assertIn(code, text)


class HostedTest(unittest.TestCase):
    def setUp(self) -> None:
        repo = {"full_name": "GenerativeFinance/model"}
        self.run_metadata = {
            "id": 457,
            "run_attempt": 2,
            "repository": repo,
            "head_repository": repo,
            "event": "push",
            "head_branch": "main",
            "head_sha": SHA,
            "path": ".github/workflows/ci.yml",
            "status": "completed",
            "conclusion": "success",
        }

    def job(self, name: str, **changes: Any) -> dict[str, Any]:
        return {
            "name": name,
            "run_id": 457,
            "run_attempt": 2,
            "head_sha": SHA,
            "status": "completed",
            "conclusion": "success",
            "started_at": "2026-01-01T00:00:00Z",
            "completed_at": "2026-01-01T00:03:00Z",
            **changes,
        }

    def test_only_two_finished_successes_at_this_commit_pass(self) -> None:
        for changes, state in (
            ({}, "passed"),
            ({"conclusion": "cancelled"}, "cancelled"),
            ({"conclusion": "skipped"}, "skipped"),
            ({"conclusion": "passed"}, "unsuccessful"),
            ({"status": "in_progress"}, "unfinished"),
            ({"head_sha": "b" * 40}, "wrong_run"),
            ({"run_id": 456}, "wrong_run"),
            ({"run_attempt": 1}, "wrong_run"),
            ({"completed_at": None}, "timing_unknown"),
            ({"completed_at": "2026-01-01T00:15:01Z"}, "over_budget"),
            ({"completed_at": "2026-01-01T00:15:00Z"}, "passed"),
        ):
            with self.subTest(changes=changes):
                jobs = {"total_count": 2, "jobs": [self.job("check"), self.job("connector", **changes)]}
                found = hosted(self.run_metadata, jobs, COMMIT, SHA, TREE, 15)
                self.assertEqual((found["ok"], found["jobs"]["connector"]["status"]), (state == "passed", state))
                self.assertEqual(found["jobs"]["check"]["minutes"], 3.0)
                self.assertEqual(found["tree"], TREE)

    def test_candidate_workflows_and_partial_or_conflicting_reports_do_not_count(self) -> None:
        rows = [self.job("check"), self.job("connector")]
        for changes, code in (
            ({"event": "pull_request"}, "not_main_push"),
            ({"head_branch": "other"}, "not_main_push"),
            ({"head_repository": {"full_name": "elsewhere/model"}}, "wrong_head_repository"),
            ({"path": ".github/workflows/other.yml"}, "wrong_workflow"),
            ({"conclusion": "failure"}, "run_unsuccessful"),
        ):
            with self.subTest(changes=changes):
                result = hosted(self.run_metadata | changes, {"total_count": 2, "jobs": rows}, COMMIT, SHA, TREE, 15)
                self.assertFalse(result["ok"])
                self.assertIn(code, result["problems"])
        for jobs in ({}, {"total_count": 3, "jobs": rows}, {"total_count": 3, "jobs": [*rows, rows[0]]}):
            self.assertFalse(hosted(self.run_metadata, jobs, COMMIT, SHA, TREE, 15)["ok"])

    def test_successful_jobs_cannot_borrow_the_tree_of_another_commit(self) -> None:
        jobs = {"total_count": 2, "jobs": [self.job("check"), self.job("connector")]}
        for commit, tree, code in (
            (None, TREE, "wrong_commit_object"),
            ({**COMMIT, "sha": "b" * 40}, TREE, "wrong_commit_object"),
            ({"sha": SHA}, TREE, "wrong_tree"),
            ({**COMMIT, "tree": {"sha": "d" * 40}}, TREE, "wrong_tree"),
            (COMMIT, "tree-ish", "wrong_tree"),
        ):
            with self.subTest(commit=commit, tree=tree):
                found = hosted(self.run_metadata, jobs, commit, SHA, tree, 15)
                self.assertFalse(found["ok"])
                self.assertIn(code, found["problems"])
                self.assertEqual(found["jobs"]["check"]["status"], "passed")


class IntegrateTest(unittest.TestCase):
    def test_a_pin_that_its_branch_left_behind_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*arguments: str) -> str:
                who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
                done = subprocess.run(["git", *who, *arguments], cwd=root, check=True, capture_output=True, text=True)
                return done.stdout.strip()

            git("init", "-q")
            shas = []
            for n in range(2):
                git("commit", "-q", "--allow-empty", "-m", str(n))
                shas.append(git("rev-parse", "HEAD"))
            git("update-ref", "refs/remotes/origin/main", shas[0])
            git("update-ref", "refs/remotes/origin/part", shas[1])
            pin = {"session": "A", "branch": "part", "sha": shas[1]}
            self.assertEqual(stale({"base": shas[0], "sessions": [pin]}, root), {})
            old = {"base": shas[1], "sessions": [{**pin, "sha": shas[0]}, {**pin, "id": "A2", "branch": "gone"}]}
            self.assertEqual(
                stale(old, root),
                {"base": "main has moved on", "A": "the branch has moved on", "A2": "the branch is not known here"},
            )

    def test_a_process_that_fails_after_its_tests_has_failed(self) -> None:
        source = "import sys; print('Ran 1 test in 0s\\n\\nOK', file=sys.stderr); sys.exit(3)"
        found = run(([sys.executable, "-c", source, "-v"], ROOT, {}), "x")
        self.assertEqual((found["passed"], found["status"]), (1, "failed"))

    def test_the_report_of_a_failure_says_what_and_where(self) -> None:
        tap_of_node = (
            "ok 1 - a\nnot ok 2 - b\n  ---\n  location: '/t/b.test.ts:1:51'\n"
            "  error: |-\n    Expected 1\n    \n    499 !== 500"
        )
        self.assertEqual(
            why(tap_of_node), ["not ok 2 - b", "location: '/t/b.test.ts:1:51'", "error: |- Expected 1  499 !== 500"]
        )
        self.assertEqual(why("killed\n"), ["killed"])

    def test_a_command_has_the_same_name_in_every_checkout(self) -> None:
        def of(place: str, value: str) -> str:
            tree = f"/tmp/cf-integration-{place}/tree"  # noqa: S108
            return command_hash((["/venv/python", f"{tree}/a.py"], Path(tree), {value: tree}))

        self.assertEqual(of("one", "X"), of("two", "X"))
        self.assertNotEqual(of("one", "X"), of("one", "Y"))

    def test_the_parts_of_the_connector_share_one_floor(self) -> None:
        part = {"selected": 2, "passed": 2, "failed": 0, "skipped": 0, "cancelled": 0, "status": "passed"}
        report = {"connector": {"A": part, "B": dict(part)}}
        listed = {"least_passed": {"connector/all": 4}, "may_skip": {}}
        self.assertEqual(shortfalls(report, listed), [])
        report["connector"]["B"] = {"status": "not_run"}
        self.assertIn("connector/all: 2 tests passed, and 4 have to", shortfalls(report, listed))

    def test_the_isolation_suite_shares_the_computer_with_no_other(self) -> None:
        job: Any = (["true"], Path("."), {})
        isolation = ("repository_python", "tests_isolation")
        others = {("repository_python", "tests_integration"): job, ("typecheck", ""): job}
        self.assertEqual(turns({isolation: job, **others}), [others, {isolation: job}])
        self.assertEqual(turns(others), [others])


if __name__ == "__main__":
    unittest.main()

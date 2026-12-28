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
from integrate import command_hash, run, shortfalls, stale, turns  # noqa: E402

SHA = "a" * 40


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
    def job(self, name: str, **changes: Any) -> dict[str, Any]:
        times = {"started_at": "2026-01-01T00:00:00Z", "completed_at": "2026-01-01T00:03:00Z"}
        base = {"name": name, "head_sha": SHA, "status": "completed", "conclusion": "success", "html_url": "u"}
        return base | times | changes

    def test_only_two_finished_successes_at_this_commit_pass(self) -> None:
        both = [self.job("check"), self.job("connector")]
        good = hosted({"jobs": both}, SHA, ("check", "connector"), 15)
        self.assertEqual((good["ok"], good["jobs"]["check"]["minutes"]), (True, 3.0))
        for changes, state in (
            ({"conclusion": "cancelled"}, "cancelled"),
            ({"conclusion": "skipped"}, "skipped"),
            ({"status": "in_progress", "conclusion": None, "completed_at": None}, "unfinished"),
            ({"head_sha": "b" * 40}, "missing"),
        ):
            found = hosted({"jobs": [both[0], self.job("connector", **changes)]}, SHA, ("check", "connector"), 15)
            self.assertEqual((found["ok"], found["jobs"]["connector"]["status"]), (False, state))
        self.assertFalse(hosted({}, SHA, ("check",), 15)["ok"])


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

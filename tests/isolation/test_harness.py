"""The guest harness, run directly. Needs no container."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from gefi_model.runner import harness


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("pass", harness.PASSED),
        ("self.fail()", harness.FAILED),
        ("self.skipTest('x')", harness.SKIPPED),
        ("import os; os._exit(0)", 0),
        ("import sys; sys.exit(0)", harness.FAILED),
        ("import unittest; raise unittest.SkipTest('x')", harness.SKIPPED),
    ],
)
def test_only_a_test_that_ran_to_its_end_passes(tmp_path: Path, body: str, expected: int) -> None:
    (tmp_path / "probe.py").write_text(
        f"import unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n        {body}\n"
    )
    code = "import sys; from gefi_model.runner import harness; sys.path.insert(0, sys.argv[1])\n"
    code += "raise SystemExit(harness.one('probe.T.test_it'))"
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, check=False)
    assert done.returncode == expected


def test_a_test_that_was_expected_to_fail_is_no_pass(tmp_path: Path) -> None:
    text = (
        "import unittest\nclass T(unittest.TestCase):\n    @unittest.expectedFailure\n    def test_it(self):\n        "
    )
    code = "import sys; from gefi_model.runner import harness; sys.path.insert(0, sys.argv[1])\n"
    code += "raise SystemExit(harness.one('probe.T.test_it'))"
    for number, (body, expected) in enumerate({"self.fail()": harness.SKIPPED, "pass": harness.FAILED}.items()):
        folder = tmp_path / str(number)
        folder.mkdir()
        (folder / "probe.py").write_text(text + body + "\n")
        done = subprocess.run([sys.executable, "-c", code, str(folder)], capture_output=True, check=False)
        assert done.returncode == expected, body


def test_a_harness_that_fails_says_that_no_report_counts(capfd: pytest.CaptureFixture[str]) -> None:
    def fail() -> dict[str, str]:
        raise BlockingIOError("no more processes")

    assert harness.guarded(fail) == harness.NO_REPORT
    assert harness.NO_REPORT not in (0, 1), "the host believes a report after these two"
    assert "no more processes" in capfd.readouterr().err


def test_an_early_exit_is_no_known_outcome() -> None:
    assert 0 not in (harness.PASSED, harness.SKIPPED, harness.NOT_RUN)
    assert len({harness.PASSED, harness.FAILED, harness.SKIPPED, harness.NOT_RUN}) == 4

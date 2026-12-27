"""The reference against hand values. Comparison with the product needs its checkout: see test_with_gefi.py."""

from __future__ import annotations

import json
import shutil
from typing import Any

import pytest

from gefi_model.evaluation.corporate import reference, runner
from gefi_model.evaluation.synthetic import judge_patch, judge_review, judge_test, source, tasks, verdict


def test_reference_meets_every_hand_value() -> None:
    cases = runner.load_cases()
    assert len({c["case_id"] for c in cases}) == len(cases) > 100
    aligned: list[dict[str, Any]] = [c for c in cases if c["convention"] == "aligned"]
    answers = {c["case_id"]: reference.answer(c["operation"], c["input"]) for c in aligned}
    assert {c["case_id"]: found for c in aligned if (found := runner.against_hand(c, answers[c["case_id"]]))} == {}


def test_no_case_holds_a_binary_float() -> None:
    assert '"nan"' not in json.dumps(runner.load_cases()).casefold()

    def walk(value: object) -> None:
        assert not isinstance(value, float)
        for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
            walk(item)

    walk(runner.load_cases())


def test_synthetic_judges_reject_wrong_work() -> None:
    task = tasks()["py-path-scope"]
    good, bad, test = (source(task, part) for part in ("good", "bad", "test"))
    assert judge_patch(task, good)["accepted"] is True
    assert judge_patch(task, bad)["accepted"] is False
    assert judge_patch(task, "def broken(")["accepted"] is False
    assert judge_test(task, test)["accepted"] is True
    assert judge_test(task, "def test_nothing() -> None:\n    assert True\n")["accepted"] is False
    assert judge_review(task, [])["accepted"] is False


def test_a_run_that_was_cut_short_is_not_a_pass() -> None:
    """The process ends with 0 before the runner can say anything."""
    test = source(tasks()["py-path-scope"], "test")
    assert verdict("python", "import os\nos._exit(0)\n", test) == "broken"
    assert verdict("python", "import os\nos._exit(1)\n", test) == "broken"
    early = "import os\ndef a():\n    os._exit(0)\n"
    two = "import subject\ndef test_one():\n    assert True\ndef test_two():\n    subject.a()\n"
    assert verdict("python", early, two) == "broken"
    skipped = "import pytest\n@pytest.mark.skip\ndef test_one():\n    assert False\n"
    assert verdict("python", "", skipped) == "broken"
    several = "import pytest\n@pytest.mark.parametrize('n', [1, 2])\ndef test_one(n):\n    assert n\n"
    assert verdict("python", "", several) == "passed"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_typescript_run_that_was_cut_short_is_not_a_pass() -> None:
    test = 'import { test } from "node:test";\nimport { a } from "./subject.ts";\n'
    test += 'test("one", () => {});\ntest("two", () => { a(); });\n'
    assert verdict("typescript", "export const a = () => {};\n", test) == "passed"
    assert verdict("typescript", "export const a = () => {};\nprocess.exit(0);\n", test) == "broken"
    assert verdict("typescript", "export const a = () => process.exit(0);\n", test) == "broken"


@pytest.mark.skipif(shutil.which("rustc") is None, reason="rustc is not installed")
def test_a_rust_run_that_was_cut_short_is_not_a_pass() -> None:
    test = "#[test]\nfn one() { subject::a(); }\n#[test]\n#[should_panic]\nfn two() { panic!(); }\n"
    assert verdict("rust", "pub fn a() {}\n", test) == "passed"
    assert verdict("rust", "pub fn a() { std::process::exit(0) }\n", test) == "broken"

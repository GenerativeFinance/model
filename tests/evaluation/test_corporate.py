"""The reference against hand values. Comparison with the product needs its checkout: see test_with_gefi.py."""

from __future__ import annotations

import json
from typing import Any

from gefi_model.evaluation.corporate import reference, runner
from gefi_model.evaluation.synthetic import judge_patch, judge_review, judge_test, source, tasks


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

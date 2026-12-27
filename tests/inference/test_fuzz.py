"""Whatever a runtime sends, the result is a checked answer or a refusal with a known meaning. Seeds are fixed."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference import contract, faults
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.schema import check_value
from gefi_model.routing import figures, runtime

GOOD = json.dumps({"path": "src/a.py", "start_line": 3})
CLAIMS = json.dumps({"claims": [{"text": "Rose 5%.", "sources": ["p1"]}]})
PIECES = [
    "{", "}", "[", "]", '"', ":", ",", "\\", "\\ud800", "\\u0000", "\x00", "null", "NaN", "1e999", "-0",
    "9" * 5000, "true", "<tool_call>", "</tool_call>", "[TOOL_CALLS]", "\ud800", "\u202e", "[" * 3000, '{"a":' * 500,
    '"path":"/etc/passwd"', '"__proto__":{}', "Infinity", " ", "\n", "\ufeff",
]  # fmt: skip


def damage(source: random.Random, text: str) -> str:
    for _ in range(source.randint(1, 4)):
        at = source.randint(0, len(text))
        what = source.randint(0, 3)
        if what == 0:
            text = text[:at] + source.choice(PIECES) + text[at:]
        elif what == 1:
            text = text[:at] + text[at + source.randint(1, 8) :]
        elif what == 2:
            text = text[:at] + text[max(0, at - 6) :]
        else:
            text = text[:at]
    return text


def answer(request: Any, **raw: Any) -> Any:
    found, reason = None, None
    try:
        found = contract.interpret(request, **raw)
    except Refusal as refusal:
        reason = refusal.reason
    if reason is not None:
        assert faults.classify(reason).known, reason
        assert "passwd" not in reason, "a refusal never quotes the model"
    return found


@pytest.mark.parametrize("seed", range(4))
def test_damaged_tool_calls_never_pass_unchecked(seed: int) -> None:
    source, request, seen = random.Random(seed), s.ask(tools=[s.READ_FILE]), 0  # noqa: S311
    for _ in range(1500):
        name = source.choice(["read_file", "read_file", "abstain", "deploy", "read_file ", ""])
        calls = [{"name": name, "arguments": damage(source, GOOD)}] * source.choice([1, 1, 1, 2])
        found = answer(request, text=damage(source, "ok"), calls=calls, finish_reason=source.choice(contract.FINISH))
        if found and found["kind"] == "tool_proposal":
            seen += 1
            assert (found["tool"], found["executed"]) == ("read_file", False)
            check_value(found["arguments"], s.READ_FILE["parameters"])
    assert seen, "some damage is harmless, or the test proves nothing"


@pytest.mark.parametrize("seed", range(4))
def test_damaged_structured_output_never_passes_unchecked(seed: int) -> None:
    source, seen = random.Random(seed), 0  # noqa: S311
    request = s.ask(response_schema=runtime.CLAIMS)
    for _ in range(1500):
        found = answer(request, text=damage(source, CLAIMS), calls=[], finish_reason=source.choice(contract.FINISH))
        if found:
            seen += 1
            assert found["kind"] == "structured"
            check_value(found["value"], runtime.CLAIMS)
    assert seen


def test_random_text_never_breaks_the_check_of_figures() -> None:
    source = random.Random(1)  # noqa: S311
    letters = "0123456789.,-+()%$ EURkmx\u2212\u00bd\u0663\u216b\n"
    for _ in range(3000):
        text = "".join(source.choice(letters) for _ in range(source.randint(0, 60)))
        assert not figures.invented(text, [text])
        if any(c.isnumeric() for c in text):
            assert figures.states_figure(text), text
    assert figures.invented("5", [])
    long = "1" * 200_000 + "." * 200_000 + "(-" * 100_000
    assert figures.numbers(long)

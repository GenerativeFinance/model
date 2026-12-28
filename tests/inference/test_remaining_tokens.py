"""The specialist's remaining allowance can be smaller than a loaded model's context window."""

from collections.abc import Generator
from pathlib import Path
from typing import Any

from inference import support as s

from gefi_model.adapters.inference.context import fit_session, segment
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Record, Refusal


def test_retry_keeps_whole_sources_in_priority_order(tmp_path: Path) -> None:
    session = s.session(tmp_path, script=[{"text": "ok"}])
    session.load()
    try:
        parts = [
            segment("task", [{"role": "user", "content": "two words"}]),
            segment("extra", [{"role": "user", "content": "more"}], priority=1),
            segment("fact", [{"role": "user", "content": "cash available"}], priority=2),
        ]
        request = s.ask(max_output_tokens=1)
        _, full = fit_session(session, request, parts)
        assert full["complete"]
        body, plan = fit_session(session, request, parts, max_total_tokens=5)
        assert plan["kept"] == ["task", "fact"]
        assert plan["dropped"] == ["extra"]
        assert plan["headroom_tokens"] == 0
        assert session.generate(body, max_total_tokens=5)["usage"]["prompt_tokens"] == 4
        try:
            fit_session(session, request, parts, max_total_tokens=2)
        except Refusal as error:
            reason = error.reason
        else:
            raise AssertionError("required prompt must never be dropped")
        assert reason == "budget_exceeded:model_tokens"
    finally:
        session.unload()


class MorePromptTokens(MockBackend):
    def stream(self, *args: Any) -> Generator[Record]:
        for event in super().stream(*args):
            if event["type"] == "end":
                event["prompt_tokens"] += 1
            yield event


def test_reported_overrun_is_charged_but_returns_no_answer(tmp_path: Path) -> None:
    session = s.session(tmp_path, backend=MorePromptTokens([{"text": "ok"}]))
    session.load()
    try:
        try:
            session.generate(s.ask("one", max_output_tokens=1), max_total_tokens=2)
        except Refusal as error:
            reason = error.reason
        else:
            raise AssertionError("backend exceeded the remaining allowance")
        assert reason == "budget_exceeded:model_tokens"
        assert session.budget.spent["tokens"] == 3
    finally:
        session.unload()

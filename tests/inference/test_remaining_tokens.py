"""The specialist's remaining allowance can be smaller than a loaded model's context window."""

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference.context import fit_session, segment
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Record, Refusal
from gefi_model.adapters.inference.session import Budget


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


@pytest.mark.parametrize("request_limit", [None, 3])
def test_reported_overrun_of_session_budget_withholds_the_response(tmp_path: Path, request_limit: int | None) -> None:
    backend = MorePromptTokens([{"text": "ok"}])
    budget = Budget(calls=5, tokens=5, time_us=100_000_000)
    session = s.session(tmp_path, backend=backend, budget=budget)
    session.load()
    request = s.ask("one", max_output_tokens=1)
    try:
        assert session.generate(request, max_total_tokens=request_limit)["result"]["text"] == "ok"
        assert budget.spent["tokens"] == 3
        # Two tokens are reserved, the runtime reports three, and the caller's separate cap still permits it.
        with pytest.raises(Refusal, match="budget_exhausted:tokens"):
            session.generate(request, max_total_tokens=request_limit, request_id="overrun")
        assert budget.spent["tokens"] == 6
        receipt = json.loads(session.log.path.read_text().splitlines()[-1])
        assert receipt["request_id"] == "overrun"
        assert receipt["outcome"] == "refused:budget_exhausted:tokens"
        assert receipt["usage"]["prompt_tokens"] == 2
        assert receipt["result_sha256"] is None
        with pytest.raises(Refusal, match="budget_exhausted:tokens"):
            session.generate(request)
        assert len(backend.requests) == 2
    finally:
        session.unload()


def test_final_memory_refusal_keeps_reported_token_usage(tmp_path: Path) -> None:
    backend = MorePromptTokens([{"text": "ok"}])
    session = s.session(tmp_path, backend=backend)
    session.load()
    plan = session.profile["memory_plan"]
    backend.peak_bytes = plan["gpu_required_bytes"] + plan["workload"]["margin_bytes"] + 1
    with pytest.raises(Refusal, match="memory_plan_exceeded"):
        session.generate(s.ask("one", max_output_tokens=1))
    assert session.loaded is None
    assert session.budget.spent["tokens"] == 3  # preflight reserved two
    receipt = json.loads(session.log.path.read_text().splitlines()[-1])
    assert receipt["usage"]["prompt_tokens"] == 2
    assert receipt["usage"]["completion_tokens"] == 1
    assert receipt["result_sha256"] is None


def test_reported_usage_can_reach_the_exact_session_limit(tmp_path: Path) -> None:
    backend = MorePromptTokens([{"text": "ok"}])
    budget = Budget(calls=5, tokens=3, time_us=100_000_000)
    session = s.session(tmp_path, backend=backend, budget=budget)
    session.load()
    request = s.ask("one", max_output_tokens=1)
    try:
        assert session.generate(request)["result"]["text"] == "ok"
        assert budget.spent["tokens"] == 3
        with pytest.raises(Refusal, match="budget_exhausted:tokens"):
            session.generate(request)
        assert len(backend.requests) == 1
        assert budget.spent["calls"] == 1
    finally:
        session.unload()

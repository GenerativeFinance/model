"""One request, one reply, one end: what a runtime sends is refused as soon as it stops making sense."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference import mlx, protocol
from gefi_model.adapters.inference import session as session_module
from gefi_model.adapters.inference.contract import interpret, offered_tools
from gefi_model.adapters.inference.llama_cpp import LlamaCppBackend
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import measure
from gefi_model.adapters.inference.profiling.canon import Record, Refusal
from gefi_model.adapters.inference.session import InferenceSession

END = {"type": "end", "finish_reason": "stop", "prompt_tokens": 2, "completion_tokens": 2}
CALL = {"type": "call", "name": "read_file", "arguments": '{"path":"a"}'}
MALFORMED, AFTER = "transport_event_malformed", "transport_event_after_end"
TOO_LARGE = "transport_response_too_large"
MARKER = "private-marker"


def text(value: Any) -> Record:
    return {"type": "text", "text": value}


class Sends(MockBackend):
    """Sends exactly these events, whatever was asked. A function among them is called when its turn comes."""

    def __init__(self, *events: Any, **options: Any) -> None:
        super().__init__(**options)
        self.events = events

    def stream(self, *args: Any) -> Generator[Any]:
        for event in self.events:
            if callable(event):
                event()
            else:
                yield event


def loaded(folder: Path, backend: Any, **options: Any) -> InferenceSession:
    session: InferenceSession = s.session(str(folder), backend=backend, **options)
    session.load()
    return session


def refusal(call: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(Refusal) as caught:
        call(*args, **kwargs)
    return caught.value.reason


def receipts(folder: Path) -> list[Record]:
    return [json.loads(line) for line in (folder / "state/receipts.jsonl").read_text().splitlines()]


BAD: dict[str, tuple[str, list[Any]]] = {
    "two ends": (AFTER, [text("a"), END, END]),
    "two ends that differ": (AFTER, [text("a"), {**END, "finish_reason": "length"}, END]),
    "text after the end": (AFTER, [text("The answer is no"), END, text("t")]),
    "a call after the end": (AFTER, [{**END, "finish_reason": "tool_calls"}, CALL]),
    "progress after the end": (AFTER, [text("a"), END, {"type": "progress"}]),
    "an unknown kind": (MALFORMED, [text("a"), {"type": "approve", "tool": MARKER}, END]),
    "no kind": (MALFORMED, [{"text": MARKER}, END]),
    "a kind that cannot be looked up": (MALFORMED, [{"type": [MARKER]}, END]),
    "no event": (MALFORMED, [MARKER, END]),
    "text that is a number": (MALFORMED, [text(7), END]),
    "an additional field": (MALFORMED, [{**text("a"), "final": MARKER}, END]),
    "a call without arguments": (MALFORMED, [{"type": "call", "name": MARKER}, END]),
    "arguments that are no text": (MALFORMED, [{**CALL, "arguments": {"path": MARKER}}, END]),
    "an end without a count": (MALFORMED, [text("a"), {"type": "end", "finish_reason": "stop"}]),
    "no end": ("transport_interrupted", [text("a")]),
    "nothing": ("transport_interrupted", []),
    "no reason": ("usage_or_finish_reason_missing", [text("a"), {**END, "finish_reason": None}]),
    "text that cost nothing": ("usage_completion_tokens_invalid", [text("a"), {**END, "completion_tokens": 0}]),
    "a call that cost nothing": ("usage_completion_tokens_invalid", [CALL, {**END, "completion_tokens": 0}]),
    "a negative count": ("usage_completion_tokens_invalid", [text("a"), {**END, "completion_tokens": -5}]),
    "a count that is true": ("usage_completion_tokens_invalid", [text("a"), {**END, "completion_tokens": True}]),
    "a broken count": ("usage_prompt_tokens_invalid", [text("a"), {**END, "prompt_tokens": 2.0}]),
    "too many events": (TOO_LARGE, [text("a")] * 600 + [END]),
    "too many signs of life": (TOO_LARGE, [{"type": "progress"}] * 600 + [text("a"), END]),
    "too much text": (TOO_LARGE, [text("a" * 65), text("é" * (32 << 10)), END]),
    "too much reasoning": (TOO_LARGE, [{"type": "reasoning", "text": "a" * (65 << 10)}, text("a"), END]),
    "too many calls": (TOO_LARGE, [CALL] * 9 + [END]),
}


@pytest.mark.parametrize("name", BAD)
def test_a_stream_that_makes_no_sense_gives_no_answer(tmp_path: Path, name: str) -> None:
    reason, events = BAD[name]
    session = loaded(tmp_path, Sends(*events))
    seen: list[Record] = []
    asked = s.ask("two words", tools=[s.READ_FILE] if CALL in events else [])
    assert refusal(lambda: seen.extend(session.stream(asked))) == reason
    assert all(set(event) == {"provisional"} for event in seen), "nothing was handed over as an answer"
    receipt = receipts(tmp_path)[-1]
    assert (receipt["outcome"], receipt["result_sha256"], receipt["usage"]) == (f"refused:{reason}", None, None)
    assert MARKER not in json.dumps(receipt)
    assert session.loaded is None, "the state of this runtime is unknown"
    worst = session.backend.count_prompt(asked, offered_tools(asked), 1) + 64
    assert session.budget.spent["tokens"] == worst, "charged for the worst case, since its own count is not believed"


def test_the_smallest_valid_streams_still_work(tmp_path: Path) -> None:
    session = loaded(tmp_path, Sends(text("a"), END))
    assert session.generate(s.ask("two words"))["result"]["text"] == "a"
    session.backend.events = (CALL, {**END, "finish_reason": "tool_calls"})  # type: ignore[attr-defined]
    assert session.generate(s.ask("two words", tools=[s.READ_FILE]))["result"]["kind"] == "tool_proposal"
    session.unload()


def test_a_reply_may_be_as_long_as_its_limits_and_no_longer() -> None:
    most = protocol.max_events(2)
    reply = protocol.Reply(2)
    for _ in range(most - 1):
        reply.take({"type": "progress"}, 0)
    reply.take(END, 0)
    assert (reply.end(), reply.events) == (END, most)
    endless = protocol.Reply(2)
    for _ in range(most):
        endless.take({"type": "progress"}, 0)
    assert refusal(endless.take, END, 0) == TOO_LARGE
    whole = protocol.Reply(1)
    whole.take(text("a" * protocol.BYTES_PER_TOKEN), 0)
    assert whole.bytes == protocol.max_bytes(1) == 1024
    assert refusal(whole.take, text("a"), 0) == TOO_LARGE
    assert protocol.max_bytes(10**9) == protocol.MAX_BYTES


def test_after_a_refusal_nothing_is_taken_any_more() -> None:
    reply = protocol.Reply(8)
    assert refusal(reply.take, {"type": "approve"}, 0) == MALFORMED
    assert refusal(reply.take, END, 0) == AFTER
    assert refusal(reply.end) == "transport_interrupted"


def test_random_streams_are_accepted_exactly_when_they_are_well_formed() -> None:
    """An independent description of a good stream, compared with the machine on 3,000 random ones."""
    kinds = [text("a"), text(""), {"type": "reasoning", "text": "r"}, {"type": "progress"}, {"type": "fragment"}]
    kinds += [CALL, END, END, {**END, "completion_tokens": 0}, {"type": "stop"}, {**END, "type": "text"}]
    draw, accepted = random.Random(7), 0  # noqa: S311 - a fixed draw, no secret
    for _ in range(3000):
        events = [draw.choice(kinds) for _ in range(draw.randint(0, 5))]
        reply = protocol.Reply(4)
        try:
            shown = [reply.take(event, 1) for event in events]
            reply.end()
            taken = True
        except Refusal:
            taken = False
        names = [event["type"] for event in events]
        generated = any(e["type"] in ("reasoning", "fragment", "call") or e == text("a") for e in events)
        good = names.count("end") == 1 and names[-1] == "end" and "stop" not in names
        good = good and {**END, "type": "text"} not in events and (events[-1]["completion_tokens"] > 0 or not generated)
        assert taken == good, events
        if taken:
            accepted += 1
            assert [item for item in shown if item] == ["a"] * events.count(text("a"))
            assert reply.text == "a" * events.count(text("a"))
    assert accepted > 200


# Time


def test_the_first_token_is_timed_when_one_comes(tmp_path: Path) -> None:
    clock = s.Clock()
    wait = lambda: clock.advance(1000)  # noqa: E731
    reasoning = {"type": "reasoning", "text": "hm"}
    session = loaded(
        tmp_path,
        Sends(wait, {"type": "progress"}, text(""), wait, reasoning, wait, text("a"), wait, END),
        clock=clock,
    )
    usage = session.generate(s.ask("two words"))["usage"]
    assert (usage["first_token_us"], usage["latency_us"]) == (2000, 4000)
    seen = receipts(tmp_path)[-1]["stream"]
    assert seen == {"events": 5, "bytes": 3, "first_token_us": 2000, "first_text_us": 3000, "stop_us": None}
    session.unload()


def test_a_time_that_nobody_saw_stays_unknown(tmp_path: Path) -> None:
    session = loaded(tmp_path, Sends({"type": "progress"}, CALL, {**END, "finish_reason": "tool_calls"}))
    usage = session.generate(s.ask("two words", tools=[s.READ_FILE]))["usage"]
    assert usage["first_token_us"] is None
    assert measure.throughput_milli(usage) is None
    known = {**usage, "first_token_us": 5}
    assert measure.first_tokens([known, known]) == [5, 5]
    assert measure.first_tokens([known, usage]) == [], "the times that are there would look like all of them"
    session.unload()


def test_a_low_count_of_the_prompt_does_not_make_it_cheaper(tmp_path: Path) -> None:
    session = loaded(tmp_path, Sends(text("a"), {**END, "prompt_tokens": 1}))
    usage = session.generate(s.ask("two words"))["usage"]
    assert (usage["prompt_tokens"], usage["counted_prompt_tokens"]) == (1, 2)
    assert session.budget.spent["tokens"] == 4
    session.unload()


# Stopping


def test_a_stop_with_the_last_event_still_counts(tmp_path: Path) -> None:
    backend = Sends()
    session = loaded(tmp_path, backend)
    backend.events = (text("a"), END, session.cancel)
    assert refusal(session.generate, s.ask("two words")) == "cancelled"
    assert receipts(tmp_path)[-1]["usage"]["completion_tokens"] == 2, "it was generated and is paid for"
    assert session.budget.spent["tokens"] == 4
    assert session.loaded is not None
    session.unload()


def test_cancel_during_final_validation_withholds_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = loaded(tmp_path, Sends(text("a"), END))

    def stop_after_validation(*args: Any, **kwargs: Any) -> Record:
        result = interpret(*args, **kwargs)
        session.cancel("r1")
        return result

    monkeypatch.setattr(session_module, "interpret", stop_after_validation)
    assert refusal(session.generate, s.ask("two words"), request_id="r1") == "cancelled"
    assert session.budget.spent["tokens"] == 4
    session.unload()


def test_count_and_generation_share_a_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Time:
        now = 0.0

        def monotonic(self) -> float:
            return self.now

    clock = Time()
    monkeypatch.setattr(session_module, "time", clock)

    class Slow(Sends):
        def count_prompt(self, req: Record, tools: Any, timeout: float) -> int:
            clock.now += 3
            return int(super().count_prompt(req, tools, timeout))

        def stream(self, req: Record, tools: Any, timeout: float) -> Generator[Record]:
            assert timeout == 2
            yield text("a")
            clock.now += 2
            yield END

    session = loaded(tmp_path, Slow())
    assert refusal(session.generate, s.ask("two words")) == "request_timeout"
    assert session.loaded is None
    assert session.budget.spent["tokens"] == 66


def test_load_and_unload_cannot_overlap(tmp_path: Path) -> None:
    entered, finish = threading.Event(), threading.Event()

    class Loading(MockBackend):
        def open(self, profile: Record, entry: Record, timeout: float) -> Record:
            entered.set()
            assert finish.wait(3)
            return super().open(profile, entry, timeout)

    session: InferenceSession = s.session(tmp_path, backend=Loading())
    outcome = []
    loader = threading.Thread(target=lambda: outcome.append(session.load()))
    loader.start()
    try:
        assert entered.wait(3)
        assert refusal(session.unload) == "session_busy"
        assert refusal(session.load) == "session_busy"
        assert refusal(session.generate, s.ask()) == "session_busy"
    finally:
        finish.set()
        loader.join(3)
    assert len(outcome) == 1
    session.unload()


def test_a_stop_reaches_only_the_request_that_it_names(tmp_path: Path) -> None:
    session = loaded(tmp_path, Sends(text("a"), text("b"), END))
    first = session.stream(s.ask("two words"), request_id="first")
    next(first)
    first.close()
    session.cancel("first")  # late: it ended already
    second = session.stream(s.ask("two words"), request_id="second")
    next(second)
    for _ in range(3):
        session.cancel("first")
    assert next(second) == {"provisional": "b"}
    session.cancel("second")
    session.cancel("second")
    assert refusal(next, second) == "cancelled"
    third = session.stream(s.ask("two words"))
    next(third)
    session.cancel()  # without a name it stops whatever runs
    assert refusal(next, third) == "cancelled"
    assert [r["request_id"] for r in receipts(tmp_path)] == ["first", "second", None]
    session.unload()


def test_a_request_name_is_short_and_plain(tmp_path: Path) -> None:
    session = loaded(tmp_path, Sends(text("a"), END))
    for name in ("", "a b", "x" * 129, 7):
        assert refusal(session.generate, s.ask(), request_id=name) == "request_id_invalid"
    assert session.generate(s.ask("two words"), request_id="r-1")["result"]["text"] == "a"
    session.unload()


def test_the_receipt_says_how_long_the_runtime_took_to_obey(tmp_path: Path) -> None:
    clock: Any = s.Clock()

    def stop() -> None:
        session.cancel()
        clock.advance(7000)

    session = loaded(tmp_path, Sends(text("a"), stop, stop, text("b"), END), clock=clock)
    assert refusal(session.generate, s.ask("two words")) == "cancelled"
    assert receipts(tmp_path)[-1]["stream"]["stop_us"] == 14000, "counted from the first stop"
    session.backend.events = (text("a"), END)  # type: ignore[attr-defined]
    session.generate(s.ask("two words"))
    assert receipts(tmp_path)[-1]["stream"]["stop_us"] is None
    session.unload()


# llama.cpp


class Wire:
    """Stands in for the HTTP transport and gives these chunks."""

    def __init__(self, *chunks: Any) -> None:
        self.chunks = chunks

    def events(self, *_: Any, **__: Any) -> Any:
        return iter(self.chunks)


def chunk(finish: Any = None, usage: Any = None, name: str = "one", **delta: Any) -> Record:
    return {"id": name, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], "usage": usage}


def part(index: Any, name: Any = None, arguments: Any = "") -> Record:
    return chunk(tool_calls=[{"index": index, "function": {"name": name, "arguments": arguments}}])


DONE = {"id": "one", "choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
STOP = chunk("stop")
WIRE: dict[str, tuple[str | None, list[Record]]] = {
    "text": (None, [chunk(content="a"), STOP, DONE]),
    "a call in parts": (None, [part(0, "f", "{"), part(0, None, "}"), part(1, "g", "{}"), chunk("tool_calls"), DONE]),
    "usage with the end": (None, [chunk(content="a"), {**STOP, "usage": DONE["usage"]}]),
    "text after the end": (AFTER, [STOP, chunk(content="a"), DONE]),
    "a second end": (AFTER, [STOP, chunk("length"), DONE]),
    "a second usage": (MALFORMED, [STOP, DONE, DONE]),
    "text after the usage": (MALFORMED, [DONE, chunk(content="a"), STOP]),
    "a part of another reply": (MALFORMED, [chunk(content="a"), chunk(name="two", content="b"), STOP, DONE]),
    "a call that starts in the middle": (MALFORMED, [part(1, "f", "{}")]),
    "a call without a name": (MALFORMED, [part(0, None, "{}")]),
    "a call with two names": (MALFORMED, [part(0, "read", ""), part(0, "_file", "{}")]),
    "a part of an earlier call": (MALFORMED, [part(0, "f", "{"), part(1, "g", "{}"), part(0, None, "}")]),
    "negative first index": (MALFORMED, [part(-1)]),
    "a blank non-string argument": (MALFORMED, [part(0, "f", 0)]),
    "a blank non-string name": (MALFORMED, [part(0, False)]),
    "non-string text": (MALFORMED, [chunk(content=False)]),
    "multiple choices": (MALFORMED, [{**STOP, "choices": STOP["choices"] * 2}]),
    "a negative call": (MALFORMED, [part(0, "f"), part(-1, None, "{}")]),
    "a call without a number": (MALFORMED, [part(True, "f")]),
    "arguments that are no text": (MALFORMED, [part(0, "f", {"path": "a"})]),
    "endless arguments": (TOO_LARGE, [part(0, "f"), *[part(0, None, "x" * 5000)] * 14]),
    "endless calls": (TOO_LARGE, [part(i, "f") for i in range(9)]),
    "chunks without content": (TOO_LARGE, [{"id": "one", "choices": []}] * 600),
}


@pytest.mark.parametrize("name", WIRE)
def test_the_chunks_of_llama_cpp(name: str) -> None:
    reason, chunks = WIRE[name]
    backend = LlamaCppBackend(models_dir=".", transport=Wire(*chunks))  # type: ignore[arg-type]
    read = lambda: list(backend.stream(s.ask(), [], 1))  # noqa: E731
    if reason is not None:
        assert refusal(read) == reason
        return
    reply = protocol.Reply(64)
    for event in read():  # type: ignore[no-untyped-call]
        reply.take(event, 1)
    assert reply.end()["completion_tokens"] == 2
    if name == "a call in parts":
        assert reply.calls == [{"name": "f", "arguments": "{}"}, {"name": "g", "arguments": "{}"}]


# MLX: the real worker with a stand-in for the library, which is not installed here

STUB = textwrap.dedent("""
    import importlib.metadata, runpy, sys, time, types
    class Tokenizer:
        chat_template, has_tool_calling, has_thinking, tool_call_end = "synthetic-template", True, False, "</t>"
        response_initial_state = None
        def apply_chat_template(self, messages, **_): return messages[-1]["content"].split()
        def tool_parser(self, text, tools): return {"name": "read_file", "arguments": {"path": text}}
    class Machine:
        def make_state(self, name): return (name,)
        def split(self, state, text):
            return state, [("tool", text[1:]), ("normal", "")] if text[0] == "@" else [("normal", text)]
        def flush(self, state): return state, "", "normal"
    def stream_generate(model, tokenizer, prompt, max_tokens, sampler):
        for n, word in enumerate(prompt, 1):
            while word == "wait" and n > 1:
                time.sleep(0.01)
                yield types.SimpleNamespace(text="w", finish_reason=None, generation_tokens=n)
            yield types.SimpleNamespace(
                text=word, finish_reason="stop" if n == len(prompt) else None, generation_tokens=n)
    def module(name, **parts):
        sys.modules[name] = types.ModuleType(name)
        vars(sys.modules[name]).update(parts)
        return sys.modules[name]
    core = module("mlx.core", get_peak_memory=lambda: 5, reset_peak_memory=lambda: None,
                  random=types.SimpleNamespace(seed=lambda _: None))
    module("mlx", core=core)
    module("mlx_lm", load=lambda *a, **k: (None, Tokenizer()), stream_generate=stream_generate)
    module("mlx_lm.generate", make_text_state_machine=lambda _: Machine())
    module("mlx_lm.sample_utils", make_sampler=lambda **_: None)
    importlib.metadata.version = lambda _: "0.32.2"
    runpy.run_path(WORKER, run_name="__main__")
""")


@pytest.fixture
def worker(tmp_path: Path) -> Path:
    path = tmp_path / "worker.py"
    path.write_text(f"WORKER = {str(mlx.WORKER)!r}\n{STUB}")
    return path


class Pipe:
    """The worker without its backend, to send what the backend never would."""

    def __init__(self, path: Path) -> None:
        self.child = subprocess.Popen(
            [sys.executable, "-I", str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def send(self, line: Any) -> None:
        assert self.child.stdin
        self.child.stdin.write((line if isinstance(line, str) else json.dumps(line)) + "\n")
        self.child.stdin.flush()

    def read(self, number: int) -> list[Any]:
        """Everything up to the end of this command."""
        assert self.child.stdout
        found = []
        for line in self.child.stdout:
            found.append(json.loads(line))
            assert found[-1]["id"] == number
            if "ok" in found[-1]:
                break
            if found[-1]["event"] == "end":
                assert json.loads(self.child.stdout.readline()) == {"id": number, "event": "done"}
                break
        return found


@pytest.fixture
def pipe(worker: Path, tmp_path: Path) -> Generator[Pipe]:
    made = Pipe(worker)
    made.send({"op": "load", "id": 1, "path": str(tmp_path)})
    assert made.read(1)[0]["ok"]
    yield made
    made.child.kill()
    made.child.communicate()


def generate(number: int, words: str) -> Record:
    tools = [{"type": "function"}]
    asked = [{"role": "user", "content": words}]
    return {"op": "generate", "id": number, "messages": asked, "tools": tools, "max_tokens": 64, "seed": 0}


def test_the_worker_stops_only_the_command_that_is_named(pipe: Pipe) -> None:
    for line in (generate(2, "a wait"), {"op": "cancel", "id": 2}, generate(3, "b c")):
        pipe.send(line)
    assert pipe.read(2)[-1]["finish_reason"] == "cancelled"
    pipe.send({"op": "cancel", "id": 2})  # again, and too late
    assert pipe.read(3)[-1]["finish_reason"] == "stop"
    pipe.send({"op": "cancel", "id": 3})  # after its end
    pipe.send(generate(4, "d"))
    assert [e["event"] for e in pipe.read(4)] == ["text", "progress", "end"]


def test_the_worker_tells_a_hidden_token_from_a_sign_of_life(pipe: Pipe) -> None:
    pipe.send(generate(2, "Hi @src"))
    assert [e["event"] for e in pipe.read(2)] == ["text", "progress", "call", "fragment", "end"]


@pytest.mark.parametrize(
    "line",
    ["no json", "[1]", {"op": "count"}, {"id": 2}, {"op": "count", "id": 1}, {"op": "count", "id": True},
     {"op": "cancel", "id": 2}, {"op": "cancel", "id": 0}],
)  # fmt: skip
def test_the_worker_ends_when_it_cannot_understand(pipe: Pipe, line: Any) -> None:
    """Before, the thread that reads died alone and the next request waited for its whole time."""
    pipe.send(line)
    assert pipe.child.wait(5) == 2


def test_an_unknown_command_is_answered(pipe: Pipe) -> None:
    pipe.send({"op": "delete", "id": 2})
    assert pipe.read(2) == [{"id": 2, "ok": False, "error": "worker_operation_unknown"}]


@pytest.fixture
def through(worker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[InferenceSession]:
    """A whole session on the real worker."""
    monkeypatch.setattr(mlx, "WORKER", worker)
    monkeypatch.setattr(mlx, "CANCEL_GRACE", 2)
    models = tmp_path / "m"
    models.mkdir()
    (models / "model.safetensors").write_text("w")
    artifact = s.sha("mlx")
    model = s.entry("mlx", [{"path": "model.safetensors", "sha256": s.sha("w"), "bytes": 1}])
    kind = {"kind": "mlx", "version": "0.32.2", "artifact_sha256": artifact}
    machine = s.host(runtimes=[{**kind, "status": "present"}])
    prof = s.profile(model, machine, runtime={**kind, "backend": "metal"})
    backend = mlx.MlxBackend(python=sys.executable, models_dir=models, artifact_check=lambda: artifact)
    session: InferenceSession = s.session(
        str(tmp_path), model=model, machine=machine, prof=prof, backend=backend, models_dir=models
    )
    session.load()
    yield session
    session.unload()


def test_an_mlx_session_survives_stops_at_any_moment(through: InferenceSession) -> None:
    for pause in (0, 0.001, 0.01, 0.05):
        name = f"r{pause}"
        ask = s.ask("a wait")
        timers = [threading.Timer(pause + more, through.cancel, [name]) for more in (0.05, 0.06, 0.3)]
        for timer in timers:
            timer.start()
        started = time.monotonic()
        assert refusal(through.generate, ask, request_id=name) == "cancelled"
        assert time.monotonic() - started < 1.5
        assert through.generate(s.ask("b c"))["result"]["text"] == "bc", "a late stop of the one before changes nothing"
        for timer in timers:
            timer.join()
    result = through.generate(s.ask("@src/a.py", tools=[s.READ_FILE]))
    assert result["result"]["arguments"] == {"path": "src/a.py"}
    assert result["usage"]["first_token_us"] is not None


def test_a_stop_between_two_commands_is_not_lost(through: InferenceSession) -> None:
    """It names the count that has just ended. The next one, with the watchdog's repeat, has to reach the reply."""
    backend: Any = through.backend
    begin = backend.stream

    def stream(*args: Any) -> Any:
        backend.cancel()
        return begin(*args)

    backend.stream = stream
    threading.Timer(0.1, through.cancel).start()
    started = time.monotonic()
    assert refusal(through.generate, s.ask("a wait")) == "cancelled"
    assert time.monotonic() - started < 1.5
    assert through.loaded is not None


@pytest.mark.parametrize("extra", [{"id": 2, "event": "end"}, {"event": "text", "text": "a"}, {"id": 99, "ok": True}])
def test_a_line_of_another_request_ends_the_runtime(through: InferenceSession, extra: Record) -> None:
    backend: Any = through.backend
    assert through.generate(s.ask("a"))["result"]["text"] == "a"
    backend.lines.put(json.dumps(extra).encode() + b"\n")  # as if the worker had sent something after its end
    assert refusal(through.generate, s.ask("b")) == "transport_reply_of_other_request"
    assert through.loaded is None
    through.load()
    assert through.generate(s.ask("b"))["result"]["text"] == "b"


def test_an_error_of_the_worker_is_kept_only_if_it_is_a_name(through: InferenceSession) -> None:
    backend: Any = through.backend
    for error in ("the prompt was: secret", "x" * 65, {"a": 1}, None):
        backend.lines.put(json.dumps({"id": backend._last, "ok": False, "error": error}).encode() + b"\n")
        assert refusal(backend._receive, time.monotonic() + 1) == "runtime_error:unnamed"

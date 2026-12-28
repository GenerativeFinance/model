"""Receipts of the inference session for programs that read them, `gefi.model.receipt-examples.v1`.

A reader needs to see every field when it is there, when it is null and why. Each example runs the real session with a
scripted model on an invented machine, and gives the lines of its receipt log in order. The first line belongs to the
first of `requests`. Receipts hold no text of a request or of an answer, so they can be given to others.

`joined` is one request to the specialist runtime which two models tried. Its result and the receipts belong together by
the `session_request_id` of each attempt, which is the `request_id` in the receipts. One attempt has several receipts,
because the session also counts the tokens of the request.

Everything is `simulated`. The numbers come from the script and say nothing about a model or a machine.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.batches import Rows
from gefi_model.adapters.inference.contract import request
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, seal, strict_loads
from gefi_model.adapters.inference.session import RECEIPT_SCHEMA, Budget, InferenceSession
from gefi_model.routing import rehearsal

SCHEMA = "gefi.model.receipt-examples.v1"
PEAK = 5 * rehearsal.GIB
Work = Callable[[InferenceSession, str], Any]


class _Scripted(MockBackend):
    """`uncounted`: the runtime does not say how many tokens a batch had. `fails_at`: this batch breaks off."""

    def __init__(self, *args: Any, uncounted: bool = False, fails_at: int | None = None, **options: Any) -> None:
        super().__init__(*args, **options)
        self.uncounted, self.fails_at, self.batches = uncounted, fails_at, 0

    def _seen(self, rows: Rows) -> Rows:
        self._pass(20_000)
        self.batches += 1
        if self.batches == self.fails_at:
            raise Refusal("transport_interrupted")
        return Rows(rows.rows, None) if self.uncounted else rows

    def embed(self, texts: Sequence[str], timeout: float) -> Rows:
        return self._seen(super().embed(texts, timeout))

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> Rows:
        return self._seen(super().rerank(query, documents, timeout))


def _ask(tokens: int = 64, **options: Any) -> Work:
    raw = request([{"role": "user", "content": "Why does the invented test fail?"}], max_output_tokens=tokens)

    def work(session: InferenceSession, name: str) -> Any:
        return session.generate(raw, data_class="internal", request_id=name, **options)

    return work


def _tool(session: InferenceSession, name: str) -> Any:
    raw = request(
        [{"role": "user", "content": "Propose the invented repair."}],
        max_output_tokens=64,
        tools=[rehearsal.TOOLS["propose_patch"]],
    )
    return session.generate(raw, data_class="internal", request_id=name)


def _stop(session: InferenceSession, name: str) -> Any:
    raw = request([{"role": "user", "content": "Tell a long invented story."}], max_output_tokens=64)
    for _ in session.stream(raw, data_class="internal", request_id=name):
        session.cancel(name)


def _texts(count: int) -> list[str]:
    return [f"Invented passage {n} about a loading dock." for n in range(count)]


def _embed(count: int) -> Work:
    return lambda session, name: session.embed(_texts(count), data_class="internal", request_id=name)


def _rerank(session: InferenceSession, name: str) -> Any:
    return session.rerank("loading dock", _texts(300), data_class="internal", request_id=name)


# name, what a reader can learn, task of the model, what is done with it, options of the backend, budget of the session
Case = tuple[str, str, str, Sequence[Work], Record, Budget | None]
OK: Record = {"text": "The type is wider than the caller expects."}
CASES: tuple[Case, ...] = (
    ("text", "Usage, stream and peak memory are all known.", "chat", [_ask()], {"script": [OK]}, None),
    (
        "tool-proposed",
        "A proposal has no text, so `first_text_us` is null.",
        "chat",
        [_tool],
        {"script": [rehearsal.PATCH]},
        None,
    ),
    (
        "memory-unknown",
        "The runtime gave no peak. It is null and not zero.",
        "chat",
        [_ask()],
        {"script": [OK], "peak_bytes": None},
        None,
    ),
    (
        "broken-off",
        "No usage, but `stream` says what had arrived.",
        "chat",
        [_ask()],
        {"script": [rehearsal.BROKEN]},
        None,
    ),
    (
        "invalid-answer",
        "The model wrote, and the answer was refused. Its usage still counts.",
        "chat",
        [_tool],
        {"script": [{"calls": [{"name": "propose_patch", "arguments": {}}]}]},
        None,
    ),
    (
        "stopped",
        "`stop_us` is the time from the stop to the end of the request.",
        "chat",
        [_stop],
        {"script": [{"text": "one two three four"}]},
        None,
    ),
    (
        "never-sent",
        "Refused before the model was asked: no usage and no stream.",
        "chat",
        [_ask(100_000)],
        {"script": [OK]},
        None,
    ),
    (
        "own-limit",
        "The request did not fit into the tokens that its caller had left.",
        "chat",
        [_ask(max_total_tokens=5)],
        {"script": [OK]},
        None,
    ),
    (
        "budget-spent",
        "The second request finds the session budget used up.",
        "chat",
        [_ask(), _ask()],
        {"script": [OK]},
        Budget(calls=1, tokens=10**6, time_us=10**12),
    ),
    ("vectors", "150 texts in three batches.", "embedding", [_embed(150)], {}, None),
    ("scores", "300 texts in two batches.", "reranking", [_rerank], {}, None),
    (
        "vectors-uncounted",
        "The runtime counted no tokens. The estimate is charged.",
        "embedding",
        [_embed(3)],
        {"uncounted": True},
        None,
    ),
    (
        "vectors-broken-off",
        "The second batch failed. The caller got no rows at all.",
        "embedding",
        [_embed(150)],
        {"fails_at": 2},
        None,
    ),
    ("vectors-too-many", "Refused before the first batch.", "embedding", [_embed(4097)], {}, None),
)


def _lines(folder: Path) -> list[Record]:
    return [strict_loads(line) for line in (folder / "receipts.jsonl").read_bytes().splitlines()]


def _example(folder: Path, case: Case) -> Record:
    name, shows, task, work, backend, budget = case
    clock = rehearsal.Clock()
    scripted = _Scripted(**{"peak_bytes": PEAK, **backend}, clock=clock)
    session = rehearsal.scripted_session(folder / name, "only", scripted, clock, task, budget)
    names = [f"{name}-{number}" for number, _ in enumerate(work, 1)]
    session.load()
    for request_id, call in zip(names, work, strict=True):
        with suppress(Refusal):
            call(session, request_id)
    if session.loaded:
        session.unload()
    return {"name": name, "shows": shows, "requests": names, "receipts": _lines(folder / name / "only-state")}


def _joined(folder: Path, bindings: Mapping[tuple[str, str], Record]) -> Record:
    scenario = next(item for item in rehearsal.SCENARIOS if item[0] == "second-model-answers")
    made = rehearsal.example(folder, bindings, scenario)
    places = [folder / scenario[0] / f"{route}-state" for route in ("first", "second")]
    return {
        "shows": "One request that two models tried. The runtime made the result, each session its receipts.",
        "result": made["result"],
        "receipts": {place.name.removesuffix("-state"): _lines(place) for place in places},
    }


def examples(state_dir: Path, bindings: Mapping[tuple[str, str], Record]) -> Record:
    return seal(
        {
            "schema": SCHEMA,
            "note": "Invented requests, scripted answers and declared numbers. They show the form of a receipt only.",
            "integration": "mock",
            "receipt_schema": RECEIPT_SCHEMA,
            "examples": [_example(state_dir, case) for case in CASES],
            "joined": _joined(state_dir, bindings),
        }
    )

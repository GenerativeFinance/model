"""Many texts at once: the same rows as one by one, limits before anything is sent, and all rows or none."""

from __future__ import annotations

import base64
import itertools
import json
import random
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference import batches
from gefi_model.adapters.inference.batches import Rows
from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.llama_cpp import LlamaCppBackend
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Record, Refusal
from gefi_model.adapters.inference.session import Budget, InferenceSession
from gefi_model.routing import retrieval

VECTOR, SCORE = "embedding_response_malformed", "rerank_response_malformed"


class Counting(MockBackend):
    """Keeps the size of every batch. `before` is called with its number, `change` may alter what comes back."""

    def __init__(self, before: Any = None, change: Any = None, **options: Any) -> None:
        super().__init__(**options)
        self.sizes: list[int] = []
        self.before, self.change = before, change

    def _one(self, texts: Sequence[str], found: Rows) -> Rows:
        self.sizes.append(len(texts))
        if self.before:
            self.before(len(self.sizes))
        return self.change(len(self.sizes), found) if self.change else found

    def embed(self, texts: Sequence[str], timeout: float) -> Rows:
        return self._one(texts, super().embed(texts, timeout))

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> Rows:
        return self._one(documents, super().rerank(query, documents, timeout))


def opened(folder: Path, backend: Any = None, task: str = "embedding", **options: Any) -> InferenceSession:
    session: InferenceSession = s.session(
        str(folder), model=s.entry(task=task), backend=backend or Counting(), **options
    )
    session.load()
    return session


def refusal(call: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(Refusal) as caught:
        call(*args, **kwargs)
    return caught.value.reason


def last(folder: Path) -> Record:
    found: Record = json.loads((folder / "state/receipts.jsonl").read_text().splitlines()[-1])
    return found


def words(count: int) -> list[str]:
    kinds = ("plain {}", "größer {}", "金利 {}", "🧾 {}", "line\nbreak {}", 'quote " {}')
    return [kinds[i % len(kinds)].format(i // 2) for i in range(count)]  # some texts are there twice


@pytest.mark.parametrize("count", [1, 16, 63, 64, 65, 256, 1000])
def test_batches_give_the_rows_of_single_texts_in_their_order(tmp_path: Path, count: int) -> None:
    (tmp_path / "e").mkdir()
    (tmp_path / "r").mkdir()
    texts, vectors, scores = words(count), opened(tmp_path / "e"), opened(tmp_path / "r", task="reranking")
    assert vectors.embed(texts) == [MockBackend().embed([text], 1).rows[0] for text in texts]
    assert vectors.backend.sizes == [64] * (count // 64) + [count % 64] * (count % 64 > 0)  # type: ignore[attr-defined]
    assert scores.rerank("plain 3", texts) == [MockBackend().rerank("plain 3", [text], 1).rows[0] for text in texts]
    seen = last(tmp_path / "e")["batch"]
    assert (seen["items"], seen["done"], seen["batches"], seen["dimensions"]) == (count, count, -(-count // 64), 8)
    assert seen["bytes"] == sum(len(text.encode()) for text in texts)
    assert 0 < seen["measured_tokens"] <= seen["estimated_tokens"] == seen["bytes"] + 8 * count
    assert vectors.budget.spent["tokens"] == seen["charged_tokens"] == seen["estimated_tokens"]
    assert vectors.budget.spent["calls"] == 1
    assert "plain" not in json.dumps(last(tmp_path / "e")), "a receipt holds no text"
    for session in (vectors, scores):
        session.unload()


def test_a_plan_covers_every_text_once_and_keeps_its_limits() -> None:
    draw = random.Random(3)  # noqa: S311 - a fixed draw, no secret
    for _ in range(200):
        sizes = [draw.choice((1, 50, 5000, 60000)) for _ in range(draw.randint(1, 300))]
        texts = ["x" * size for size in sizes]
        query = draw.choice((None, "q" * 1000))
        if sum(sizes) + len(query or "") * len(texts) > batches.MAX_BYTES:
            continue
        plan = batches.plan("embedding" if query is None else "reranking", texts, 70000, query)
        assert [at for start, end, _ in plan.parts for at in range(start, end)] == list(range(len(texts)))
        held = [sum(sizes[start:end]) + len(query or "") for start, end, _ in plan.parts]
        assert max(held) == plan.largest <= batches.BATCH_BYTES
        assert sum(tokens for _, _, tokens in plan.parts) == plan.tokens == plan.bytes + 8 * len(texts)
        assert plan.bytes == sum(sizes) + len(query or "") * len(texts), "the query is read again for each document"


BEFORE: dict[str, tuple[str, Any]] = {
    "nothing": ("batch_malformed", []),
    "one text instead of a list": ("batch_malformed", "abc"),
    "an empty text": ("batch_malformed", ["a", ""]),
    "no text": ("batch_malformed", ["a", None]),
    "half a character": ("batch_malformed", ["a", "\ud83e"]),
    "too many": ("batch_too_many_items", ["a"] * 4097),
    "one that is too long": ("context_exceeded", ["a", "x" * 4097]),
    "one whose bytes are too many": ("context_exceeded", ["é" * 2049]),
    "one that leaves no room for framing": ("context_exceeded", ["a", "x" * 4089]),
}


@pytest.mark.parametrize("name", BEFORE)
def test_limits_hold_before_anything_is_sent(tmp_path: Path, name: str) -> None:
    reason, texts = BEFORE[name]
    session = opened(tmp_path)
    assert refusal(session.embed, texts) == reason
    assert session.backend.sizes == []  # type: ignore[attr-defined]
    assert session.budget.spent == {"calls": 0, "tokens": 0, "time_us": 0}
    receipt = last(tmp_path)
    assert (receipt["outcome"], receipt["batch"]["done"], receipt["batch"]["batches"]) == (f"refused:{reason}", 0, 0)
    assert session.loaded is not None
    session.unload()


@pytest.mark.parametrize("texts", [None, 7, "text", b"text", {"a": 1}, {"a"}, iter(["a"]), [], ()])
def test_what_is_no_list_of_texts_is_refused_with_a_receipt(tmp_path: Path, texts: Any) -> None:
    for task, call in (
        ("embedding", lambda session: session.embed(texts)),
        ("reranking", lambda session: session.rerank("q", texts)),
    ):
        folder = tmp_path / task
        folder.mkdir()
        session = opened(folder, task=task)
        assert refusal(call, session) == "batch_malformed"
        assert last(folder)["outcome"] == "refused:batch_malformed"
        session.unload()


@pytest.mark.parametrize("reason", ["runtime_serves_other_model", "embedding_dimensions_changed"])
def test_a_runtime_with_another_model_is_stopped_and_not_asked_again(tmp_path: Path, reason: str) -> None:
    class Other(MockBackend):
        def embed(self, texts: Sequence[str], timeout: float) -> Rows:
            raise Refusal(reason)

    session = opened(tmp_path, Other())
    assert refusal(session.embed, ["a"]) == reason
    assert (session.loaded, session.backend.opened) == (None, False)  # type: ignore[attr-defined]
    assert refusal(session.embed, ["a"]) == "model_not_loaded"
    assert not classify(reason).retry, "a person has to look at it first"


def test_the_whole_operation_has_a_limit_too() -> None:
    texts = ["x" * 4096] * 4096
    assert batches.plan("embedding", texts, 4104).bytes == batches.MAX_BYTES
    assert refusal(batches.plan, "reranking", texts, 4105, "q") == "batch_too_large"
    assert batches.plan("reranking", ["x" * 4087], 4096, "q").tokens == 4096
    assert refusal(batches.plan, "reranking", ["x" * 4087], 4096, "qq") == "context_exceeded"
    assert refusal(batches.plan, "embedding", ["x" * (batches.MAX_BYTES + 1)], 1 << 30) == "batch_too_large"


def test_mixed_text_preserves_order_and_exact_reservation() -> None:
    query = "変動率"
    texts = ["2026-01-01,USD", "yield 🟢", "Café", "2026-01-01,USD"]
    sizes = [len(query.encode()) + len(text.encode()) for text in texts]
    required = max(sizes) + batches.SPARE_TOKENS
    found = batches.plan("reranking", texts, required, query)
    assert found.texts == tuple(texts)
    assert found.parts == [(0, len(texts), sum(sizes) + len(texts) * batches.SPARE_TOKENS)]
    assert found.bytes == sum(sizes)
    assert refusal(batches.plan, "reranking", texts, required - 1, query) == "context_exceeded"
    assert refusal(batches.plan, "reranking", texts, required, "\ud83e") == "batch_malformed"


def test_one_item_and_repeated_query_must_fit_the_wire_limit() -> None:
    limit = batches.BATCH_BYTES
    largest = "é" * (limit // 2)
    context = limit + 1 + batches.SPARE_TOKENS
    assert batches.plan("embedding", [largest], context).largest == limit
    assert refusal(batches.plan, "embedding", [largest + "x"], context) == "batch_too_large"
    assert refusal(batches.plan, "reranking", ["x"], context, largest) == "batch_too_large"
    assert refusal(batches.plan, "reranking", ["x"], context) == "batch_malformed"


def test_rerank_reserves_framing_and_multibyte_query_before_first_batch(tmp_path: Path) -> None:
    backend = Counting()
    session = opened(tmp_path, backend, task="reranking")
    try:
        query = "金利"
        size = session.profile["limits"]["context_tokens"] - len(query.encode()) - batches.SPARE_TOKENS
        texts = ["short"] * batches.BATCH_ITEMS["reranking"] + ["x" * (size + 1)]
        assert refusal(session.rerank, query, texts) == "context_exceeded"
        assert backend.sizes == []
        assert session.budget.spent["tokens"] == 0
        texts[-1] = "x" * size
        assert len(session.rerank(query, texts)) == len(texts)
        assert backend.sizes == [256, 1]
        assert last(tmp_path)["batch"]["charged_tokens"] == session.budget.spent["tokens"]
    finally:
        session.unload()


def test_later_batches_receive_the_validated_input_snapshot(tmp_path: Path) -> None:
    texts = words(65)
    expected = MockBackend().embed(texts, 1).rows

    def replace(number: int, reply: Rows) -> Rows:
        if number == 1:
            texts[-1] = "changed"
        return reply

    session = opened(tmp_path, Counting(change=replace))
    assert session.embed(texts) == expected
    session.unload()


def test_aggregate_vector_limit_is_checked_once_dimensions_are_known(tmp_path: Path) -> None:
    def wide(_: int, found: Rows) -> Rows:
        return Rows([[1] * batches.MAX_DIMENSIONS for _ in found.rows], found.prompt_tokens)

    backend = Counting(change=wide)
    session = opened(tmp_path, backend)
    count = batches.MAX_OUTPUT_VALUES // batches.MAX_DIMENSIONS
    assert refusal(session.embed, ["x"] * (count + 1)) == "batch_output_too_large"
    assert backend.sizes == [64]
    assert last(tmp_path)["batch"]["done"] == 64
    assert refusal(session.embed, ["x"] * (count + 1)) == "batch_output_too_large"
    assert backend.sizes == [64]
    assert len(session.embed(["x"] * count)) == count
    session.unload()


@pytest.mark.parametrize("charged", [790, 900])
def test_measured_tokens_can_stop_follow_up_batches(tmp_path: Path, charged: int) -> None:
    backend = Counting(change=lambda _, found: Rows(found.rows, charged))
    session = opened(tmp_path, backend, budget=Budget(calls=2, tokens=800, time_us=10**12))
    assert refusal(session.embed, ["four"] * 65) == "budget_exhausted:tokens"
    assert backend.sizes == [64]
    assert session.budget.spent["tokens"] == charged
    assert last(tmp_path)["batch"]["done"] == 64
    session.unload()


def test_the_budget_is_reserved_for_the_whole_operation(tmp_path: Path) -> None:
    texts = ["four"] * 100  # 12 tokens each at most
    session = opened(tmp_path, budget=Budget(calls=9, tokens=1199, time_us=10**12))
    assert refusal(session.embed, texts) == "budget_exhausted:tokens"
    assert session.backend.sizes == []  # type: ignore[attr-defined]
    session.budget = Budget(calls=9, tokens=1200, time_us=10**12)
    assert len(session.embed(texts)) == 100
    session.unload()


# In the middle


def test_nothing_is_kept_of_an_operation_that_breaks_off(tmp_path: Path) -> None:
    def fail(number: int) -> None:
        if number == 2:
            raise Refusal("transport_interrupted")

    session = opened(tmp_path, Counting(fail))
    assert refusal(session.embed, ["four"] * 200) == "transport_interrupted"
    receipt = last(tmp_path)
    assert (receipt["batch"]["items"], receipt["batch"]["done"], receipt["batch"]["batches"]) == (200, 64, 2)
    assert receipt["batch"]["charged_tokens"] == session.budget.spent["tokens"] == 2 * 64 * 12, "also what failed"
    assert session.loaded is None


@pytest.mark.parametrize("what", ["approval", "clearance", "cancel", "other"])
def test_what_is_withdrawn_between_two_batches_counts(tmp_path: Path, what: str) -> None:
    revoked: list[Any] = []
    given: list[Any] = []

    def change(number: int) -> None:
        if number != 1:
            return
        if what == "approval":
            revoked.append({"model_id": "synthetic-8b", "reason": "leak"})
        elif what == "clearance":
            given.clear()
        else:
            session.cancel("mine" if what == "cancel" else "someone-else")

    backend = Counting(change)
    session = opened(tmp_path, backend, revocations={**s.NO_REVOCATIONS, "revoked": revoked})
    if what == "clearance":
        given.append(s.cleared(session.profile, "internal"))
        session.clearance = lambda: next(iter(given), None)
        backend.measurement = "measured"
    label = "internal" if what == "clearance" else "public"
    if what == "other":
        assert len(session.embed(["four"] * 200, request_id="mine")) == 200
    else:
        reason = refusal(session.embed, ["four"] * 200, data_class=label, request_id="mine")
        assert reason.startswith({"approval": "model_revoked", "clearance": "clearance_", "cancel": "cancelled"}[what])
        assert backend.sizes == [64], "the second batch was not sent"
        assert last(tmp_path)["batch"]["done"] == 64
    if session.loaded:
        session.unload()


def test_all_batches_share_one_time_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gefi_model.adapters.inference import session as module

    clock, limits = [0.0], []

    class Time:
        monotonic = staticmethod(lambda: clock[0])
        monotonic_ns = staticmethod(lambda: int(clock[0] * 10**9))

    class Slow(Counting):
        def embed(self, texts: Sequence[str], timeout: float) -> Rows:
            limits.append(timeout)
            clock[0] += 2
            return super().embed(texts, timeout)

    session = opened(tmp_path, Slow())
    session.watch_seconds = 60  # so that only the operation itself looks at the time
    monkeypatch.setattr(module, "time", Time)
    assert refusal(session.embed, ["four"] * 300) == "request_timeout"
    assert limits == [5, 3, 1]
    assert session.loaded is None


def zero(at: int, value: Any) -> Any:
    """Replaces one row of the second batch."""

    def change(number: int, found: Rows) -> Rows:
        rows = list(found.rows)
        if number == 2:
            rows[at] = value
        return found._replace(rows=rows)

    return change


WRONG: dict[str, tuple[str, str, Any]] = {
    "an empty vector": ("embedding", VECTOR, zero(0, [])),
    "a vector of zeros": ("embedding", VECTOR, zero(0, [0] * 8)),
    "a number that is none": ("embedding", VECTOR, zero(0, [1, 2, 3, 4, 5, 6, 7, None])),
    "true as a number": ("embedding", VECTOR, zero(0, [1, 2, 3, 4, 5, 6, 7, True])),
    "a fraction": ("embedding", VECTOR, zero(0, [1, 2, 3, 4, 5, 6, 7, 0.5])),
    "a number out of range": ("embedding", VECTOR, zero(0, [1, 2, 3, 4, 5, 6, 7, 10**12 + 1])),
    "text": ("embedding", VECTOR, zero(0, "12345678")),
    "a vector that is too long": ("embedding", VECTOR, zero(0, [1] * 4097)),
    "one length less": ("embedding", "embedding_dimensions_changed", zero(-1, [1] * 7)),
    "another length for a whole batch": (
        "embedding",
        "embedding_dimensions_changed",
        lambda n, found: found if n == 1 else found._replace(rows=[row[:4] for row in found.rows]),
    ),
    "a row less": ("embedding", VECTOR, lambda n, found: found._replace(rows=found.rows[1:])),
    "a row more": ("embedding", VECTOR, lambda n, found: found._replace(rows=[*found.rows, found.rows[0]])),
    "fewer tokens than texts": (
        "embedding",
        "usage_prompt_tokens_invalid",
        lambda n, found: found._replace(prompt_tokens=63),
    ),
    "a score that is none": ("reranking", SCORE, zero(0, None)),
    "a score out of range": ("reranking", SCORE, zero(0, -(10**12) - 1)),
    "a score less": ("reranking", SCORE, lambda n, found: found._replace(rows=found.rows[1:])),
}


@pytest.mark.parametrize("name", WRONG)
def test_rows_that_cannot_be_right_refuse_the_operation(tmp_path: Path, name: str) -> None:
    task, reason, change = WRONG[name]
    session = opened(tmp_path, Counting(change=change), task=task)
    texts = ["four"] * 300
    call = (lambda: session.embed(texts)) if task == "embedding" else (lambda: session.rerank("q", texts))
    assert refusal(call) == reason
    assert last(tmp_path)["outcome"] == f"refused:{reason}"
    if session.loaded:
        session.unload()


def test_the_length_of_the_vectors_holds_for_as_long_as_the_model_is_loaded(tmp_path: Path) -> None:
    session = opened(tmp_path)
    session.embed(["a"])
    session.backend.change = lambda _, found: Rows([row[:4] for row in found.rows], None)  # type: ignore[attr-defined]
    assert refusal(session.embed, ["a"]) == "embedding_dimensions_changed"
    session.unload()
    session.load()
    assert len(session.embed(["a"])[0]) == 4
    session.unload()


def test_tokens_that_nobody_counted_stay_unknown_and_more_than_expected_are_paid(tmp_path: Path) -> None:
    counts = iter([10, None, 10])
    session = opened(tmp_path, Counting(change=lambda _, found: found._replace(prompt_tokens=next(counts))))
    session.embed(["four"] * 1)
    assert last(tmp_path)["batch"]["measured_tokens"] == 10
    session.backend.change = lambda n, found: found._replace(  # type: ignore[attr-defined]
        prompt_tokens=None if n == 2 else 5000
    )
    session.embed(["four"] * 130)
    batch = last(tmp_path)["batch"]
    assert (batch["measured_tokens"], batch["estimated_tokens"]) == (None, 1560)
    assert batch["charged_tokens"] == 64 * 12 + 5000 + 5000
    session.unload()


# llama.cpp


class Wire:
    """Stands in for the HTTP transport and gives these replies."""

    def __init__(self, *replies: Any) -> None:
        self.replies, self.bodies = list(replies), list[Any]()

    def call(self, method: str, path: str, body: Any = None, *, timeout: float) -> tuple[int, Any]:
        self.bodies.append(body)
        status, reply = self.replies.pop(0)
        return status, reply


def packed(*numbers: float) -> str:
    return base64.b64encode(array("f", numbers).tobytes()).decode()


def item(index: Any, *numbers: float) -> Record:
    return {"index": index, "embedding": packed(*numbers)}


def llama(*replies: Any) -> LlamaCppBackend:
    return LlamaCppBackend(models_dir=".", transport=Wire(*replies))  # type: ignore[arg-type]


def test_vectors_are_put_into_the_order_of_the_texts() -> None:
    usage = {"prompt_tokens": 5}
    backend = llama((200, {"data": [item(2, 3), item(0, 1), item(1, 2)], "usage": usage}))
    assert backend.embed(["a", "b", "c"], 1) == Rows([[10**6], [2 * 10**6], [3 * 10**6]], 5)
    scores = [{"index": 1, "relevance_score": 0.5}, {"index": 0, "relevance_score": -2}]
    assert llama((200, {"results": scores})).rerank("q", ["a", "b"], 1) == Rows([-2 * 10**6, 500000], None)


ITEMS: dict[str, Any] = {
    "an index twice": [item(0, 1), item(0, 1)],
    "an index too high": [item(0, 1), item(2, 1)],
    "a negative index": [item(0, 1), item(-1, 1)],
    "an index that is true": [item(0, 1), item(True, 1)],
    "an index that is a fraction": [item(0, 1), item(1.0, 1)],
    "no index": [item(0, 1), {"embedding": packed(1)}],
    "one missing": [item(0, 1)],
    "one too many": [item(0, 1), item(1, 1), item(1, 1)],
    "no list": {"0": item(0, 1), "1": item(1, 1)},
    "an item that is no object": [item(0, 1), None],
    "no number": [item(0, 1), item(1, float("nan"))],
    "endless": [item(0, 1), item(1, float("inf"))],
    "decimal numbers, which nobody asked for": [item(0, 1), {"index": 1, "embedding": [0.5]}],
    "broken base64": [item(0, 1), {"index": 1, "embedding": "AAA"}],
    "foreign characters": [item(0, 1), {"index": 1, "embedding": "AAAA AAA="}],
    "half a number": [item(0, 1), {"index": 1, "embedding": base64.b64encode(b"12345").decode()}],
}


@pytest.mark.parametrize("name", ITEMS)
def test_items_that_do_not_fit_the_texts_are_refused(name: str) -> None:
    assert refusal(llama((200, {"data": ITEMS[name]})).embed, ["a", "b"], 1) == VECTOR


def test_replies_that_are_none() -> None:
    replies: list[Any] = [[], None, {}, {"data": None}, "x"]
    for reply in replies:
        assert refusal(llama((200, reply)).embed, ["a"], 1) == VECTOR
        assert refusal(llama((200, reply)).rerank, "q", ["a"], 1) == SCORE
    assert refusal(llama((400, {"error": {}})).embed, ["a"], 1) == "batch_refused_by_runtime:400"
    assert refusal(llama((503, {"error": {}})).rerank, "q", ["a"], 1) == "transport_status:503"


def test_a_server_that_changes_its_model_is_refused() -> None:
    one, two = ({"data": [item(0, 1)], "model": name} for name in ("one", "two"))
    backend = llama((200, one), (200, one), (200, two))
    backend.embed(["a"], 1)
    backend.embed(["a"], 1)
    assert refusal(backend.embed, ["a"], 1) == "runtime_serves_other_model"


def test_a_server_for_vectors_or_scores_reads_a_text_as_long_as_the_context(tmp_path: Path) -> None:
    """In one piece. Its own default of 512 tokens refuses a longer text for which the profile was approved."""
    for task, whole in (("chat", False), ("embedding", True), ("reranking", True)):
        given = llama().arguments(s.profile(), s.entry(task=task), "model.gguf", "a.sock", "key")
        pairs = dict(itertools.pairwise(given))
        assert [pairs.get(name) for name in ("--batch-size", "--ubatch-size")] == (
            ["4096"] * 2 if whole else [None] * 2
        )


# Search


class Library:
    corpus_digest = "c" * 64

    def __init__(self, documents: dict[str, str]) -> None:
        self.documents = documents

    def rank(self, method: str, query: str) -> list[str]:
        return []


class Table:
    """An embedder that knows its vectors by heart."""

    identity, evidence_class = "e" * 64, "synthetic"

    def __init__(self, rows: dict[str, list[int]]) -> None:
        self.rows = rows

    def embed(self, texts: Sequence[str]) -> list[list[int]]:
        return [self.rows[text] for text in texts]

    def embed_query(self, text: str) -> list[int]:
        return self.rows[text]


def test_the_faster_search_gives_exactly_the_order_of_the_plain_one() -> None:
    draw = random.Random(5)  # noqa: S311 - a fixed draw, no secret
    for size in (1, 3, 40):
        rows = {f"d{i}": [draw.randint(-(10**6), 10**6) for _ in range(size)] for i in range(120)}
        rows |= {"d5": rows["d4"], "d6": [2 * x for x in rows["d4"]], "d7": [0] * size, "d8": [10**12] * size}
        rows["q"] = [draw.randint(-(10**6), 10**6) for _ in range(size)]
        documents = {name: name for name in rows if name != "q"}
        table, library = Table(rows), Library(documents)
        found = retrieval.VectorIndex(library, table).rank("q", table, library)

        def plain(name: str, rows: Any = rows) -> tuple[int, str]:
            dot = sum(a * b for a, b in zip(rows["q"], rows[name], strict=True))
            norm = sum(b * b for b in rows[name])
            return (-(dot * abs(dot) * 10**6 // norm) if norm else 1, name)

        assert found == sorted(documents, key=plain)


def test_a_session_can_order_the_places_that_session_2_found(tmp_path: Path) -> None:
    model = retrieval.SessionModel(opened(tmp_path, task="reranking"), data_class="public")
    texts = [b"nothing", b"red car", b"a red car", b"car", "größer red".encode()]
    order = model.order("red car", texts)
    assert order == [1, 2, 3, 4, 0], "equal scores keep the order that was given"
    assert model.order("red car", []) == []
    assert refusal(model.order, "red car", [b"\xff"]) == "batch_malformed"
    model.session.unload()

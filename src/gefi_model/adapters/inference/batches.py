"""How many texts go to a runtime at once, and what has to come back: one row for each text, in their order.

An operation is what a caller asks for. It is cut into batches here, so that no request and no reply grows with it. All
limits are checked before anything is sent. An operation gives every row or none.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple

from gefi_model.adapters.inference.profiling.canon import Refusal

MAX_ITEMS, MAX_BYTES = 4096, 16 << 20  # of one operation
BATCH_BYTES = 256 << 10  # of text in one request. As JSON it can take six times as much
MAX_DIMENSIONS = 4096
MAX_OUTPUT_VALUES = 1 << 20  # aggregate result kept in memory across embedding batches
# 64 vectors of 4,096 numbers are 1.4 MiB in base64, and `transport` reads up to 4 MiB.
BATCH_ITEMS = {"embedding": 64, "reranking": 256}
MAX_VALUE = 10**6  # of one number as the runtime gives it. Rows hold it times 10^6
# The runtime may add marks around each text, and "a" with two marks has more tokens than bytes.
SPARE_TOKENS = 8


class Rows(NamedTuple):
    """What a backend returns: vectors or scores in the order of the texts, and the tokens that the runtime counted."""

    rows: list[Any]
    prompt_tokens: int | None


class Plan(NamedTuple):
    texts: tuple[str, ...]  # the exact inputs checked by this plan
    parts: list[tuple[int, int, int]]  # start, end and estimated tokens of each batch
    bytes: int
    tokens: int  # an upper estimate, to reserve before anything is sent
    largest: int  # bytes of text in the largest batch


def plan(task: str, texts: Sequence[str], context_tokens: int, query: str | None = None) -> Plan:
    """Reserve UTF-8 bytes and framing overhead for each input. A reranking query is counted with each document.

    The estimate assumes a byte-bounded tokenizer and at most SPARE_TOKENS framing tokens per input. A runtime profile
    still needs to verify these assumptions with its own tokenizer and template.
    """
    if task not in BATCH_ITEMS or (task == "reranking") != (query is not None):
        raise Refusal("batch_malformed")
    if not isinstance(texts, list | tuple) or not texts:
        raise Refusal("batch_malformed")
    if len(texts) > MAX_ITEMS:
        raise Refusal("batch_too_many_items")
    snapshot = tuple(texts[: MAX_ITEMS + 1])
    if not snapshot:
        raise Refusal("batch_malformed")
    if len(snapshot) > MAX_ITEMS:
        raise Refusal("batch_too_many_items")
    asked = 0 if query is None else _size(query)
    parts: list[tuple[int, int, int]] = []
    start, held, total, before, largest = 0, asked, 0, 0, 0

    def close(end: int, upto: int) -> None:
        parts.append((start, end, upto - before + SPARE_TOKENS * (end - start)))

    for at, text in enumerate(snapshot):
        size = _size(text)
        if asked + size + SPARE_TOKENS > context_tokens:
            raise Refusal("context_exceeded")
        if asked + size > BATCH_BYTES or total + asked + size > MAX_BYTES:
            raise Refusal("batch_too_large")
        if at > start and (at - start == BATCH_ITEMS[task] or held + size > BATCH_BYTES):
            close(at, total)
            start, held, before = at, asked, total
        total += asked + size
        held += size
        largest = max(largest, held)
    close(len(snapshot), total)
    return Plan(snapshot, parts, total, total + SPARE_TOKENS * len(snapshot), largest)


def _size(text: Any) -> int:
    if not isinstance(text, str) or not text:
        raise Refusal("batch_malformed")
    characters = len(text)
    if characters > MAX_BYTES:  # before it is copied
        raise Refusal("batch_too_large")
    if type(text) is str and text.isascii():  # exact UTF-8 length without a temporary copy
        return characters
    try:
        return len(text.encode())
    except UnicodeEncodeError:
        raise Refusal("batch_malformed") from None


def check(task: str, found: Rows, count: int, dimensions: int | None) -> int | None:
    """Refuse rows that cannot be the answer. Returns the length of the vectors, which never changes for one model."""
    reason = {"embedding": "embedding_response_malformed", "reranking": "rerank_response_malformed"}[task]
    if len(found.rows) != count:
        raise Refusal(reason)
    if task == "reranking":
        _numbers(found.rows, reason)
        return None
    for row in found.rows:
        if not isinstance(row, list) or not 0 < len(row) <= MAX_DIMENSIONS:
            raise Refusal(reason)
        if len(row) != (dimensions := dimensions or len(row)):
            raise Refusal("embedding_dimensions_changed")
        _numbers(row, reason)
        if not any(row):  # it is near to nothing and to everything
            raise Refusal(reason)
    return dimensions


def check_output_size(count: int, dimensions: int | None) -> None:
    if dimensions is not None and count * dimensions > MAX_OUTPUT_VALUES:
        raise Refusal("batch_output_too_large")


def _numbers(row: list[Any], reason: str) -> None:
    if set(map(type, row)) != {int} or max(row) > (limit := MAX_VALUE * 10**6) or min(row) < -limit:
        raise Refusal(reason)


def in_order(items: Any, count: int) -> Iterator[Any]:
    """The items of a reply by their own `index`. Each has to be there once. A `ValueError` says that one is not."""
    if not isinstance(items, list) or len(items) != count:
        raise ValueError("count")
    found: list[Any] = [None] * count
    for item in items:
        at = item["index"]
        if type(at) is not int or not 0 <= at < count or found[at] is not None:
            raise ValueError("index")
        found[at] = item
    yield from found

"""Deterministic scripted backend. It runs no model, opens no file or socket and always reports `simulated`."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Generator, Sequence
from typing import Any

from gefi_model.adapters.inference.batches import Rows
from gefi_model.adapters.inference.profiling.canon import Record, Refusal


class MockBackend:
    """`script` holds one reply per request, reused in order. A reply may be:

    - `{"text": ...}` or `{"calls": [{"name", "arguments"}]}`, with an optional `finish_reason`;
    - `{"refuse": reason}`, raised after the first event, to stand in for a transport fault;
    - a function of the request that returns one of these.

    Without a script it returns words derived from the request digest. Times advance `clock` instead of sleeping.
    """

    measurement = "simulated"
    hold: tuple[int, ...] = ()

    def __init__(
        self,
        script: Sequence[Any] = (),
        *,
        clock: Any = None,
        first_token_us: int = 50_000,
        token_us: int = 10_000,
        load_us: int = 1_000_000,
        peak_bytes: Any = None,
    ) -> None:
        self.script, self.clock = list(script), clock
        self.first_token_us, self.token_us, self.load_us, self.peak_bytes = (
            first_token_us,
            token_us,
            load_us,
            peak_bytes,
        )
        self.requests: list[Record] = []
        self.opened = self.cancelled = False

    def _pass(self, microseconds: int) -> None:
        if self.clock is not None:
            self.clock.advance(microseconds)

    def open(self, profile: Record, entry: Record, timeout: float) -> Record:
        self.opened = True
        self._pass(self.load_us)
        return {
            "runtime_version": profile["runtime"]["version"],
            "context_tokens": profile["limits"]["context_tokens"],
            "template_sha256": entry["template_sha256"],
            "identity": "simulated",
        }

    def count_prompt(self, req: Record, tools: Sequence[Any], timeout: float) -> Any:
        words = sum(len(item["content"].split()) for item in req["messages"])
        return words + (len(json.dumps(tools).split()) if tools else 0)

    def stream(self, req: Record, tools: Sequence[Any], timeout: float) -> Generator[Record]:
        self.cancelled = False
        self.requests.append(req)
        reply = self.script[(len(self.requests) - 1) % len(self.script)] if self.script else None
        if callable(reply):
            reply = reply(req)
        if reply is None:
            seed = hashlib.sha256(json.dumps([req["messages"], req["seed"]], sort_keys=True).encode()).hexdigest()
            reply = {"text": " ".join(f"tok{seed[i : i + 4]}" for i in range(0, 64, 4))}
        words = reply.get("text", "").split(" ") if reply.get("text") else []
        cut = len(words) > req["max_output_tokens"]
        self._pass(self.first_token_us)
        for index, word in enumerate(words[: req["max_output_tokens"]]):
            if self.cancelled:
                raise Refusal("transport_interrupted")
            if index:
                self._pass(self.token_us)
            yield {"type": "text", "text": word if not index else " " + word}
        if "refuse" in reply:
            raise Refusal(reply["refuse"])
        for call in reply.get("calls", []):
            yield {"type": "fragment"}
            yield {
                "type": "call",
                "name": call["name"],
                "arguments": call["arguments"] if isinstance(call["arguments"], str) else json.dumps(call["arguments"]),
            }
        count = min(len(words), req["max_output_tokens"]) + len(reply.get("calls", []))
        yield {
            "type": "end",
            "finish_reason": reply.get("finish_reason")
            or ("tool_calls" if reply.get("calls") else "length" if cut else "stop"),
            "prompt_tokens": self.count_prompt(req, tools, timeout),
            "completion_tokens": count,
        }

    def embed(self, texts: Sequence[str], timeout: float) -> Rows:
        rows = [
            [int(hashlib.sha256(text.encode()).hexdigest()[i : i + 4], 16) for i in range(0, 32, 4)] for text in texts
        ]
        return Rows(rows, sum(len(text.split()) + 1 for text in texts))

    def rerank(self, query: str, documents: Sequence[str], timeout: float) -> Rows:
        words = set(query.lower().split())
        scores = [len(words & set(text.lower().split())) * 10**6 for text in documents]
        return Rows(scores, sum(len(query.split()) + len(text.split()) + 1 for text in documents))

    def cancel(self) -> None:
        self.cancelled = True

    def memory(self) -> Any:
        return self.peak_bytes, "simulated" if self.peak_bytes is not None else None

    def close(self) -> None:
        self.opened = False

"""What a runtime may send for one request, checked while it arrives and independent of the runtime.

    open --text | reasoning | fragment | progress | call--> open --end--> ended

`Reply` is that machine. It refuses whatever does not fit, and after a refusal it takes nothing more. Every limit
follows from the request, never from what the runtime reports about itself. Nothing here means that an answer is valid:
`contract.interpret` decides that from a reply that ended.

| event | fields | meaning |
| --- | --- | --- |
| `text` | `text` | generated output that a person may see at once, always provisional |
| `reasoning` | `text` | generated, never passed on |
| `fragment` | | something was generated that is not shown yet, such as a part of a tool call |
| `progress` | | the runtime is alive; nothing was generated |
| `call` | `name`, `arguments` | one whole tool call, as JSON text |
| `end` | `finish_reason`, `prompt_tokens`, `completion_tokens` | the only end, and the last event |
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, need_int

FIELDS = {
    "text": {"text"},
    "reasoning": {"text"},
    "fragment": set[str](),
    "progress": set[str](),
    "call": {"name", "arguments"},
    "end": {"finish_reason", "prompt_tokens", "completion_tokens"},
}
GENERATED = ("text", "reasoning", "fragment")
# A runtime sends at most a few events for a token, and some that belong to none.
EVENTS_PER_TOKEN, SPARE_EVENTS = 8, 64
# Longer than any entry of a known vocabulary. The second number is the most for a whole reply.
BYTES_PER_TOKEN, MAX_BYTES = 1024, 4 << 20
MAX_CALLS = 8


def max_events(max_output_tokens: int) -> int:
    return max_output_tokens * EVENTS_PER_TOKEN + SPARE_EVENTS


def max_bytes(max_output_tokens: int) -> int:
    return min(max_output_tokens * BYTES_PER_TOKEN, MAX_BYTES)


def _malformed() -> Refusal:
    """It names no content, because the text came from a model or from a runtime in an unknown state."""
    return Refusal("transport_event_malformed")


def _size(value: Any) -> int:
    if not isinstance(value, str):
        raise _malformed()
    return len(value.encode("utf-8", "surrogatepass"))


class Fragments:
    """The parts of tool calls of a runtime that sends them in pieces. They arrive one call after the other."""

    def __init__(self, max_output_tokens: int) -> None:
        self._parts: list[tuple[str, list[str]]] = []
        self.left = max_bytes(max_output_tokens)

    @property
    def calls(self) -> list[Record]:
        return [{"name": name, "arguments": "".join(arguments)} for name, arguments in self._parts]

    def add(self, index: Any, name: Any, arguments: Any) -> None:
        if type(index) is not int or index < 0:
            raise _malformed()
        self.left -= _size(name) + _size(arguments)
        if self.left < 0 or index >= MAX_CALLS:
            raise Refusal("transport_response_too_large")
        if index == len(self._parts) and name:
            self._parts.append((name, [arguments]))
        elif index == len(self._parts) - 1 and not name:
            self._parts[index][1].append(arguments)
        else:  # a gap, a part of an earlier call, a call without a name or with a second one
            raise _malformed()


class Reply:
    """The state of one reply. `take` gets every event with the time at which it came."""

    def __init__(self, max_output_tokens: int) -> None:
        self.max_events, self.left = max_events(max_output_tokens), max_bytes(max_output_tokens)
        self.max_bytes = self.left
        self.events = 0
        self.first_token_us: int | None = None
        self.first_text_us: int | None = None
        self.calls: list[Record] = []
        self._text: list[str] = []
        self._end: Record | None = None
        self._broken = False

    @property
    def text(self) -> str:
        return "".join(self._text)

    @property
    def bytes(self) -> int:
        return self.max_bytes - max(self.left, 0)

    def take(self, event: Any, at_us: int) -> str | None:
        """The text to show, if there is any."""
        if self._broken:
            raise Refusal("transport_event_after_end")
        try:
            return self._take(event, at_us)
        except Refusal:
            self._broken = True
            raise

    def _take(self, event: Any, at_us: int) -> str | None:
        if self._end is not None:
            raise Refusal("transport_event_after_end")
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or FIELDS.get(kind) != event.keys() - {"type"}:
            raise _malformed()
        self.events += 1
        if self.events > self.max_events:
            raise Refusal("transport_response_too_large")
        for name in ("text", "name", "arguments"):
            if name in event:
                self.left -= _size(event[name])
        if self.left < 0 or (len(self.calls) >= MAX_CALLS and kind == "call"):
            raise Refusal("transport_response_too_large")
        if kind in GENERATED and event.get("text", "-"):
            self.first_token_us = at_us if self.first_token_us is None else self.first_token_us
        if kind == "end":
            self._end = event
        elif kind == "call":
            self.calls.append({"name": event["name"], "arguments": event["arguments"]})
        elif kind == "text" and event["text"]:
            self.first_text_us = at_us if self.first_text_us is None else self.first_text_us
            self._text.append(event["text"])
            return str(event["text"])
        return None

    def end(self) -> Record:
        """The one end, with a count of tokens that can be true. Text for which none was counted would cost nothing."""
        if self._end is None or self._broken:
            raise Refusal("transport_interrupted")
        generated = self.first_token_us is not None or bool(self.calls)
        need_int(self._end["prompt_tokens"], "usage_prompt_tokens", 1)
        need_int(self._end["completion_tokens"], "usage_completion_tokens", int(generated))
        if not isinstance(self._end["finish_reason"], str):
            raise Refusal("usage_or_finish_reason_missing")
        return self._end

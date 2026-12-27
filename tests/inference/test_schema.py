"""What model output and a careless schema can do to the validator. Every case ends in a named refusal, quickly."""

from __future__ import annotations

import json
import time
from collections.abc import Generator
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference.contract import interpret, validate_request
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.schema import check_schema


def refuses(reason: str, call: Any, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(Refusal) as caught:
        call(*args, **kwargs)
    assert caught.value.reason == reason


def closed(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": properties, "required": list(properties)}


def nested(depth: int) -> Any:
    schema: Any = {"type": "string"}
    for _ in range(depth):
        schema = {"type": "array", "items": schema}
    return schema


def proposal(schema: Any, arguments: Any, *, messages: Any = ()) -> Any:
    tool = {"name": "t", "description": "", "parameters": schema}
    req = s.ask(tools=[tool])
    req = validate_request({**req, "messages": [*messages, *req["messages"]]})
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return interpret(req, text="", calls=[{"name": "t", "arguments": text}], finish_reason="tool_calls")


@pytest.mark.parametrize(
    ("reason", "schema"),
    [
        ("schema_type_unsupported:$", {"type": ["string"]}),
        ("schema_type_unsupported:$", None),
        ("schema_too_deep", nested(3000)),
        ("schema_bound_invalid:$", {"type": "string", "minLength": "x"}),
        ("schema_bound_invalid:$", {"type": "string", "maxLength": -1}),
        ("schema_bound_invalid:$", {"type": "integer", "minimum": 5, "maximum": 1}),
        ("schema_bound_invalid:$", {"type": "integer", "minimum": True}),
        ("schema_enum_invalid:$", {"type": "string", "enum": "abc"}),
        ("schema_enum_invalid:$", {"type": "string", "enum": []}),
        ("schema_enum_invalid:$", {"type": "integer", "enum": [True]}),
        ("schema_required_undeclared:$", {**closed(a={"type": "string"}), "required": "a"}),
        ("schema_required_undeclared:$", {**closed(), "required": [["a"]]}),
        ("schema_property_name_invalid", closed(**{"a b": {"type": "string"}})),
        ("schema_pattern_invalid:$", {"type": "string", "maxLength": 9, "pattern": "("}),
        ("schema_pattern_unbounded:$", {"type": "string", "pattern": "a+"}),
        ("schema_pattern_too_costly:$", {"type": "string", "maxLength": 30, "pattern": "(a+)+b"}),
        ("schema_pattern_too_costly:$", {"type": "string", "maxLength": 30, "pattern": "(a|a){9}b"}),
        ("schema_pattern_too_costly:$", {"type": "string", "maxLength": 30, "pattern": r"(a+)\1"}),
        ("schema_pattern_too_costly:$", {"type": "string", "maxLength": 4000, "pattern": "a*a*a*b"}),
    ],
)
def test_a_schema_that_could_fail_later_is_refused_now(reason: str, schema: Any) -> None:
    refuses(reason, check_schema, schema)


def test_ordinary_schemas_still_pass() -> None:
    for pattern in (r"[a-z]+/[a-z_.-]+", r"[0-9]{4}-(?:Q[1-4]|FY)", r"\(x\)+", r"[)*+]+"):
        check_schema({"type": "string", "maxLength": 200, "pattern": pattern})
    check_schema(closed(a=nested(10), b={"type": "integer", "minimum": -3, "maximum": 3, "enum": [1, 2]}))


def test_an_allowed_pattern_is_fast_on_hostile_text() -> None:
    schema = closed(a={"type": "string", "maxLength": 200, "pattern": "a*a*a*b"})
    started = time.monotonic()
    refuses("value_pattern:$.a", proposal, schema, {"a": "a" * 200})
    assert time.monotonic() - started < 2


def test_half_a_surrogate_pair_is_refused_in_every_kind_of_output() -> None:
    schema = closed(a={"type": "string"})
    refuses("value_not_unicode:$.a", proposal, schema, r'{"a":"\ud800"}')
    answer = s.ask(response_schema=schema)
    refuses("value_not_unicode:$.a", interpret, answer, text=r'{"a":"\ud800"}', calls=[], finish_reason="stop")
    refuses("value_not_unicode:$", interpret, s.ask(), text="\ud800", calls=[], finish_reason="stop")


@pytest.mark.parametrize(
    "text",
    [
        '<tool_call>{"name":"read_file","arguments":{"path":"a"}}</tool_call>',
        'I will read it. [TOOL_CALLS][{"name":"read_file"}]',
        '<|python_tag|>{"name":"read_file"}',
        "<function=read_file><parameter=path>a</parameter></function>",
        '<|channel|>commentary to=functions.read_file<|message|>{"path":"a"}',
    ],
)
def test_a_call_that_the_runtime_did_not_parse_is_not_an_answer(text: str) -> None:
    refuses("tool_call_unparsed", interpret, s.ask(tools=[s.READ_FILE]), text=text, calls=[], finish_reason="stop")
    # Without tools it is only text, for example documentation about a template.
    assert interpret(s.ask(), text=text, calls=[], finish_reason="stop")["kind"] == "text"


def test_true_and_one_are_different_calls() -> None:
    call = {"id": "c1", "name": "t", "arguments": {"a": True}}
    earlier = [
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "content": "ok", "tool_call_id": "c1"},
    ]
    assert proposal(closed(a={"type": "integer"}), {"a": 1}, messages=earlier)["repeats_earlier_call"] is False
    assert proposal(closed(a={"type": "boolean"}), {"a": True}, messages=earlier)["repeats_earlier_call"] is True


def test_a_tool_result_needs_its_own_call() -> None:
    base, call = s.ask(), {"id": "c1", "name": "t", "arguments": {}}
    asked = {"role": "assistant", "content": "", "tool_calls": [call]}
    result = {"role": "tool", "content": "42", "tool_call_id": "c1"}
    for messages, reason in (
        ([result], "message_tool_result_unmatched"),
        ([result, asked], "message_tool_result_unmatched"),
        ([asked, result, result], "message_tool_result_unmatched"),
        ([asked, asked], "message_tool_call_malformed"),
        ([{**asked, "tool_calls": None}], "message_malformed"),
        ([{**asked, "tool_calls": [{**call, "name": "rm -rf"}]}], "message_tool_call_name_invalid"),
    ):
        refuses(reason, validate_request, {**base, "messages": messages})
    validate_request({**base, "messages": [asked, result]})
    refuses("request_malformed", validate_request, {**base, "tools": None})


class Defective(MockBackend):
    """A backend with a bug. Its message quotes the prompt, as a careless exception would."""

    def __init__(self, where: str) -> None:
        super().__init__()
        self.where = where

    def fail(self, where: str) -> None:
        if where == self.where:
            raise TypeError("secret-marker")

    def open(self, *args: Any) -> Any:
        self.fail("open")
        return super().open(*args)

    def count_prompt(self, *args: Any) -> Any:
        self.fail("count")
        return super().count_prompt(*args)

    def stream(self, *args: Any) -> Generator[Any]:
        yield {"type": "text", "text": "a"}
        self.fail("stream")

    def embed(self, *args: Any) -> Any:
        self.fail("embed")
        return super().embed(*args)


@pytest.mark.parametrize("where", ["open", "count", "stream", "embed"])
def test_a_defect_in_a_backend_is_named_recorded_and_unloads(where: str, tmp_path: Any) -> None:
    model = s.entry(task="embedding" if where == "embed" else "chat")
    session = s.session(tmp_path, backend=Defective(where), model=model)
    if where == "open":
        refuses("internal_error:TypeError", session.load)
    else:
        session.load()
        run = (lambda: session.embed(["x"])) if where == "embed" else (lambda: session.generate(s.ask()))
        refuses("internal_error:TypeError", run)
    assert session.loaded is None
    raw = (tmp_path / "state" / "receipts.jsonl").read_text()
    assert json.loads(raw.splitlines()[-1])["outcome"].endswith("refused:internal_error:TypeError")
    assert "secret-marker" not in raw


def test_a_broken_sensor_ends_the_request(tmp_path: Any) -> None:
    from inference.test_session import SlowBackend

    readings = [s.calm()()] * 3

    def sample() -> Any:
        if readings:
            return readings.pop()
        raise OSError("sensor gone")

    session = s.session(tmp_path, backend=SlowBackend(), sample=sample)
    session.load()
    refuses("internal_error:OSError", session.generate, s.ask())
    assert session.loaded is None

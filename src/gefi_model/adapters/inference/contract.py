"""Requests, tools and validated responses.

A model can only *propose* a tool call. The proposal is checked against a closed schema and returned as data with
`executed: false`; nothing here invokes a tool or grants a capability. Refusal reasons never quote model output, so
they are safe to store in receipts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    canonical,
    digest,
    need_int,
    need_keys,
    need_str,
    strict_loads,
)
from gefi_model.adapters.inference.schema import check_schema, check_text, check_value

REQUEST_SCHEMA = "gefi.model.inference-request.v1"
RESPONSE_SCHEMA = "gefi.model.inference-response.v1"
TOOL_NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}")
ROLES = ("system", "user", "assistant", "tool")
FINISH = ("stop", "length", "tool_calls")
ABSTAIN = {
    "name": "abstain",
    "description": "Decline when the evidence or tools given are not enough. Say what is missing.",
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["reason"],
        "properties": {"reason": {"type": "string", "minLength": 1, "maxLength": 1000}},
    },
}
# How the chat templates we support open a call. A runtime that fails to parse one hands it over as plain text.
TOOL_MARKUP = re.compile(
    r"<tool_call\b|<\|tool_call|<\|python_tag\|>|\[TOOL_CALLS\]|<function=|<\|channel\|>[^<]{0,64}\bto=", re.IGNORECASE
)


def request(
    messages: list[Record],
    *,
    max_output_tokens: int,
    tools: Sequence[Any] = (),
    response_schema: Any = None,
    seed: int = 0,
) -> Any:
    return validate_request(
        {
            "schema": REQUEST_SCHEMA,
            "messages": list(messages),
            "tools": list(tools),
            "response_schema": response_schema,
            "max_output_tokens": max_output_tokens,
            "seed": seed,
        }
    )


def validate_request(raw: Record) -> Record:
    need_keys(raw, "request", ("schema", "messages", "tools", "response_schema", "max_output_tokens", "seed"))
    if raw["schema"] != REQUEST_SCHEMA or not isinstance(raw["messages"], list) or not raw["messages"]:
        raise Refusal("request_malformed")
    called: dict[str, bool] = {}  # call id -> answered
    for item in raw["messages"]:
        # Text only. Multimodal parts can carry URLs, which a local server would fetch.
        need_keys(item, "message", ("role", "content"), ("tool_call_id", "tool_calls"))
        calls = item.get("tool_calls", [])
        if item["role"] not in ROLES or not isinstance(item["content"], str) or not isinstance(calls, list):
            raise Refusal("message_malformed")
        for call in calls:
            need_keys(call, "message_tool_call", ("id", "name", "arguments"))
            if (
                item["role"] != "assistant"
                or not isinstance(call["arguments"], dict)
                or not isinstance(call["id"], str)
                or not call["id"]
                or call["id"] in called
            ):
                raise Refusal("message_tool_call_malformed")
            need_str(call["name"], "message_tool_call_name", TOOL_NAME)
            called[call["id"]] = False
        if (item["role"] == "tool") != ("tool_call_id" in item):
            raise Refusal("message_tool_call_id")
        if item["role"] == "tool":
            # A result without its call would be read as a fact that somebody else established.
            answer = item["tool_call_id"]
            if not isinstance(answer, str) or called.get(answer) is not False:
                raise Refusal("message_tool_result_unmatched")
            called[answer] = True
    if not isinstance(raw["tools"], list):
        raise Refusal("request_malformed")
    names = set()
    for tool in raw["tools"]:
        need_keys(tool, "tool", ("name", "description", "parameters"))
        need_str(tool["name"], "tool_name", TOOL_NAME)
        if tool["name"] in names or tool["name"] == ABSTAIN["name"]:
            raise Refusal("tool_name_duplicate_or_reserved")
        if not isinstance(tool["description"], str):
            raise Refusal("tool_malformed")
        names.add(tool["name"])
        if check_schema(tool["parameters"])["type"] != "object":
            raise Refusal("tool_parameters_not_object")
    if raw["response_schema"] is not None:
        if raw["tools"]:
            raise Refusal("response_schema_with_tools")
        check_schema(raw["response_schema"])
    need_int(raw["max_output_tokens"], "max_output_tokens", 1)
    need_int(raw["seed"], "seed", 0, 2**31 - 1)
    digest(REQUEST_SCHEMA, raw)  # refuses floats and non-JSON values
    return raw


def offered_tools(req: Record) -> list[Record]:
    return [*req["tools"], ABSTAIN] if req["tools"] else []


def interpret(req: Record, *, text: str, calls: list[Record], finish_reason: str) -> Record:
    """Turn raw model output into one typed result, or refuse. `calls` is [{"name", "arguments": <JSON text>}]."""
    if finish_reason not in FINISH:
        raise Refusal("finish_reason_unknown")
    if calls:
        if finish_reason == "length":
            raise Refusal("tool_call_truncated")
        if not req["tools"]:
            raise Refusal("tool_call_without_tools")
        parsed = []
        for call in calls:
            tool = next((t for t in offered_tools(req) if t["name"] == call["name"]), None)
            if tool is None:
                raise Refusal("tool_unknown")
            try:
                arguments = strict_loads(call["arguments"])
            except Refusal as error:
                raise Refusal("tool_arguments_malformed") from error
            parsed.append((tool["name"], check_value(arguments, tool["parameters"])))
        if len(parsed) > 1:
            raise Refusal("tool_call_duplicate" if parsed[0] in parsed[1:] else "tool_calls_multiple")
        name, arguments = parsed[0]
        if name == ABSTAIN["name"]:
            return {"kind": "abstention", "reason": arguments["reason"]}
        # Compared as canonical bytes: Python holds `True == 1`, but these are two different calls.
        earlier = [canonical([c["name"], c["arguments"]]) for m in req["messages"] for c in m.get("tool_calls", [])]
        return {
            "kind": "tool_proposal",
            "tool": name,
            "arguments": arguments,
            "executed": False,
            "repeats_earlier_call": canonical([name, arguments]) in earlier,
            "proposal_id": digest(
                "gefi.model.tool-proposal.v1",
                {"request": digest(REQUEST_SCHEMA, req), "tool": name, "arguments": arguments},
            ),
        }
    if finish_reason == "tool_calls":
        raise Refusal("tool_call_missing")
    if req["response_schema"] is not None:
        if finish_reason == "length":
            raise Refusal("structured_output_truncated")
        return {"kind": "structured", "value": check_value(strict_loads(text), req["response_schema"])}
    if not text.strip():
        raise Refusal("response_empty")
    check_text(text)
    if req["tools"] and TOOL_MARKUP.search(text):
        raise Refusal("tool_call_unparsed")
    return {"kind": "text", "text": text, "truncated": finish_reason == "length"}


def wire_message(item: Record) -> Record:
    """The OpenAI-style form both runtimes' chat templates expect."""
    out = {"role": item["role"], "content": item["content"]}
    if "tool_call_id" in item:
        out["tool_call_id"] = item["tool_call_id"]
    if item.get("tool_calls"):
        out["tool_calls"] = [
            {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], sort_keys=True)},
            }
            for c in item["tool_calls"]
        ]
    return out


def wire_tools(tools: Sequence[Any]) -> list[Record]:
    return [{"type": "function", "function": tool} for tool in tools]

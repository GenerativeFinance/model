"""What one specialist needs, `gefi.model.specialist-binding.v1`, and one request to it.

A specialist is data and not a runtime. A binding names the kind of work, the instruction, the knowledge it must be
given, the tools it may propose, how it may use figures, its limits and the evaluations that have to exist. All of
them run through `runtime.SpecialistRuntime` on whatever model qualifies for the kind of work.

A binding says nothing about permission: tools and sources come from the host with each request, and the binding only
narrows them. It cannot say that the specialist is enabled or evaluated, because no document can grant that.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import Any

from gefi_model.adapters.inference import clearance
from gefi_model.adapters.inference.contract import TOOL_NAME
from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    digest,
    need_int,
    need_keys,
    need_str,
    when,
)
from gefi_model.routing.capability import FACTS
from gefi_model.routing.engine import SKILLS
from gefi_model.routing.finance import LABEL, VERSION

SET_SCHEMA = "gefi.model.specialist-bindings.v1"
SCHEMA = "gefi.model.specialist-binding.v1"
REQUEST_SCHEMA = "gefi.model.specialist-request.v1"
AREAS = (
    "engineering",
    "typescript",
    "python-quant",
    "rust",
    "infrastructure",
    "financial-reasoning",
    "financial-research",
    "financial-model",
)
FINANCIAL = AREAS[5:]
# `free`: engineering text. `quoted`: only as they stand in a cited source. `none`: a figure has to come from an engine.
FIGURES = ("free", "quoted", "none")
OUTPUTS = ("text", "claims", "tool")
FIELDS = (
    "specialist_id",
    "version",
    "area",
    "skill",
    "status",
    "description",
    "words",
    "examples",
    "instruction",
    "knowledge",
    "tools",
    "figures",
    "output",
    "limits",
    "evaluations",
)
LIMITS = ("max_output_tokens", "max_total_tokens", "max_wall_ms", "max_attempts", "latency_p95_us")
SOURCE = ("source_id", "kind", "project", "sha256", "text", "data_class", "as_of", "priority")
REQUEST = (
    "schema",
    "request_id",
    "specialist_id",
    "version",
    "project",
    "data_class",
    "text",
    "facts",
    "sources",
    "tools",
    "numeric_result",
    "author_weights",
    "seed",
)
MAX_SOURCES = 64
RESERVED = ("instruction", "task")  # names of the other parts of a prompt
MAX_TEXT = 200_000
CODE = re.compile(r"[a-z][a-z0-9_]{0,47}")


def validate(raw: Any) -> Record:
    need_keys(raw, "binding", FIELDS)
    need_str(raw["specialist_id"], "specialist_id", LABEL)
    need_str(raw["version"], "specialist_version", VERSION)
    if raw["area"] not in AREAS or raw["skill"] not in SKILLS or SKILLS[raw["skill"]][0] != "chat":
        raise Refusal("binding_area_or_skill_unknown")
    if raw["status"] not in ("rehearsal", "withdrawn"):
        raise Refusal("binding_status_unknown")
    if raw["figures"] not in FIGURES or raw["output"] not in OUTPUTS:
        raise Refusal("binding_output_unknown")
    # A financial specialist never writes a figure of its own, whatever its file says.
    if raw["area"] in FINANCIAL and raw["figures"] == "free":
        raise Refusal("binding_financial_figures_free")
    if (raw["figures"] == "quoted") != (raw["output"] == "claims"):
        raise Refusal("binding_quotes_need_claims")
    for name in ("description", "instruction"):
        need_str(raw[name], name)
    for name in ("words", "examples"):
        if not isinstance(raw[name], list) or not all(isinstance(item, str) and item for item in raw[name]):
            raise Refusal("binding_malformed")
    for kind, item in need_keys(raw["knowledge"], "binding_knowledge", (), tuple(raw["knowledge"])).items():
        need_str(kind, "knowledge_kind", LABEL)
        need_keys(item, "binding_knowledge", ("required", "max_age_days"))
        if type(item["required"]) is not bool:
            raise Refusal("binding_malformed")
        if item["max_age_days"] is not None:
            need_int(item["max_age_days"], "max_age_days", 1)
    for tool, needed in need_keys(raw["tools"], "binding_tools", (), tuple(raw["tools"])).items():
        need_str(tool, "binding_tool", TOOL_NAME)
        if needed not in ("required", "optional"):
            raise Refusal("binding_malformed")
    if raw["output"] == "tool" and "required" not in raw["tools"].values():
        raise Refusal("binding_output_needs_tool")
    if raw["output"] == "claims" and raw["tools"]:
        raise Refusal("binding_claims_with_tools")  # one answer cannot be both a schema and a call
    need_keys(raw["limits"], "binding_limits", LIMITS)
    for name in LIMITS[:4]:
        need_int(raw["limits"][name], name, 1)
    if raw["limits"]["latency_p95_us"] is not None:
        need_int(raw["limits"]["latency_p95_us"], "latency_p95_us", 1)
    wanted = raw["evaluations"]
    if not isinstance(wanted, list) or not wanted or len(set(wanted)) != len(wanted):
        raise Refusal("binding_without_evaluation")
    for name in wanted:
        need_str(name, "evaluation_requirement", IDENT)
    return dict(raw)


def validate_set(raw: Any) -> dict[tuple[str, str], Record]:
    need_keys(raw, "bindings", ("schema", "note", "bindings"))
    if raw["schema"] != SET_SCHEMA or not isinstance(raw["bindings"], list):
        raise Refusal("bindings_malformed")
    found: dict[tuple[str, str], Record] = {}
    for item in map(validate, raw["bindings"]):
        key = item["specialist_id"], item["version"]
        if key in found:
            raise Refusal("binding_duplicate")
        found[key] = item
    return found


def for_operation(template: Record, entry: Record) -> Record:
    """The specialist of one financial model, from the shared template and one entry of the finance catalogue. A new
    financial model so needs a catalogue entry and an evaluation, and no code and no runtime of its own."""
    if template["area"] != "financial-model":
        raise Refusal("binding_not_a_template")
    return validate(
        {
            **template,
            "specialist_id": entry["specialist"],
            "version": entry["specialist_version"],
            "status": "rehearsal" if (entry["status"], template["status"]) == ("rehearsal",) * 2 else "withdrawn",
            "description": entry["description"],
            "words": list(entry["words"]),
            "examples": list(entry["examples"]),
            "instruction": f"{template['instruction']}\nThe model: {entry['description']}",
            "knowledge": {
                name: {"required": True, "max_age_days": days} for name, days in sorted(entry["datasets"].items())
            },
            "evaluations": [f"{name}.{entry['operation']}" for name in template["evaluations"]],
        }
    )


def binding_digest(binding: Record) -> str:
    return digest(SCHEMA, binding)


def view(binding: Record) -> Record:
    """What a dispatcher may see. The form is that of `finance.view`, so the same routers work on both."""
    return {
        "operation": binding["specialist_id"],
        "kind": binding["area"],
        **{name: binding[name] for name in ("description", "words", "examples")},
    }


# Requests


def source(
    source_id: str,
    kind: str,
    text: str,
    *,
    project: str | None,
    data_class: str | None,
    as_of: str | None = None,
    priority: int | None = None,
) -> Record:
    """`project` None means shared by all, which only public text can be. `priority` None means required."""
    return {
        "source_id": source_id,
        "kind": kind,
        "project": project,
        "sha256": hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
        "text": text,
        "data_class": clearance.label(data_class),
        "as_of": as_of,
        "priority": priority,
    }


def request(
    binding: Record,
    text: str,
    *,
    request_id: str,
    project: str,
    data_class: str | None = None,
    facts: Mapping[str, int | None] | None = None,
    sources: Sequence[Record] = (),
    tools: Sequence[Record] = (),
    numeric_result: bool = False,
    author_weights: str | None = None,
    seed: int = 0,
) -> Record:
    """`tools` are the definitions that the host grants for this request. `numeric_result` says that the answer is a
    financial figure."""
    return validate_request(
        {
            "schema": REQUEST_SCHEMA,
            "request_id": request_id,
            "specialist_id": binding["specialist_id"],
            "version": binding["version"],
            "project": project,
            "data_class": clearance.label(data_class),
            "text": text,
            "facts": dict(facts or {}),
            "sources": list(sources),
            "tools": list(tools),
            "numeric_result": numeric_result,
            "author_weights": author_weights,
            "seed": seed,
        }
    )


def validate_request(raw: Any) -> Record:
    need_keys(raw, "specialist_request", REQUEST)
    if raw["schema"] != REQUEST_SCHEMA:
        raise Refusal("specialist_request_malformed")
    need_str(raw["request_id"], "request_id", IDENT)
    need_str(raw["specialist_id"], "specialist_id", LABEL)
    need_str(raw["version"], "specialist_version", VERSION)
    need_str(raw["project"], "project", LABEL)
    clearance.label(need_str(raw["data_class"], "data_class"))
    text = raw["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise Refusal("specialist_request_text_invalid")
    if not isinstance(raw["facts"], dict) or set(raw["facts"]) - set(FACTS):
        raise Refusal("demand_fact_unknown")
    if type(raw["numeric_result"]) is not bool:
        raise Refusal("specialist_request_malformed")
    if not isinstance(raw["sources"], list) or len(raw["sources"]) > MAX_SOURCES or not isinstance(raw["tools"], list):
        raise Refusal("specialist_request_malformed")
    seen = set()
    for item in raw["sources"]:
        need_keys(item, "specialist_source", SOURCE)
        if need_str(item["source_id"], "source_id", IDENT) in seen:
            raise Refusal("source_duplicate")
        if item["source_id"] in RESERVED:
            raise Refusal("source_id_reserved")
        seen.add(item["source_id"])
        need_str(item["kind"], "source_kind", LABEL)
        clearance.label(need_str(item["data_class"], "data_class"))
        if not isinstance(item["text"], str):
            raise Refusal("source_malformed")
        if hashlib.sha256(item["text"].encode("utf-8", "surrogatepass")).hexdigest() != need_str(
            item["sha256"], "source_sha256", HEX64
        ):
            raise Refusal("source_changed")
        if item["project"] != raw["project"] and (item["project"] is not None or item["data_class"] != "public"):
            raise Refusal("source_of_other_project")
        if item["as_of"] is not None:
            when(item["as_of"], "source_as_of")
        if item["priority"] is not None:
            need_int(item["priority"], "source_priority")
    return dict(raw)


def knowledge_problems(binding: Record, asked: Record, now: str) -> list[str]:
    """What the specialist lacks. A source of a kind that it did not declare is a problem and not a bonus."""
    problems = []
    for item in asked["sources"]:
        spec = binding["knowledge"].get(item["kind"])
        if spec is None:
            problems.append(f"knowledge_not_declared:{item['kind']}")
        elif spec["max_age_days"] is not None:
            if item["as_of"] is None:
                problems.append(f"knowledge_age_unknown:{item['kind']}")
            elif when(item["as_of"]) > when(now):
                problems.append(f"knowledge_from_the_future:{item['kind']}")
            elif when(now) - when(item["as_of"]) > timedelta(days=spec["max_age_days"]):
                problems.append(f"knowledge_stale:{item['kind']}")
    given = {item["kind"] for item in asked["sources"] if item["text"].strip()}  # an empty source tells nothing
    problems += [
        f"knowledge_missing:{kind}"
        for kind, spec in binding["knowledge"].items()
        if spec["required"] and kind not in given
    ]
    return sorted(set(problems))


def granted_tools(binding: Record, asked: Record) -> tuple[list[Record], list[str]]:
    """Tools that both the host grants and the binding declares, and the required ones that are missing."""
    names = {tool.get("name") for tool in asked["tools"] if isinstance(tool, dict)}
    tools = [tool for tool in asked["tools"] if isinstance(tool, dict) and tool.get("name") in binding["tools"]]
    missing = [name for name, needed in binding["tools"].items() if needed == "required" and name not in names]
    return tools, [f"tool_missing:{name}" for name in sorted(missing)]


RECEIPT = (
    "receipt_digest",
    "evaluator",
    "integration",
    "expires_at",
    "verdict",
    "binding_digest",
    "profile_digests",
)


def open_evaluations(binding: Record, receipts: Mapping[str, Record], now: str) -> list[str]:
    """Which declared evaluations have no usable receipt. `receipts` maps a requirement to its receipt.

    A receipt names the exact binding and the model profiles that were evaluated. One that names neither says nothing
    about this specialist, because its instruction or tools may have changed under the same version."""
    current = binding_digest(binding)
    problems = []
    for name in binding["evaluations"]:
        item = receipts.get(name)
        if item is None or item.get("receipt_digest") is None:
            problems.append(f"evaluation_missing:{name}")
            continue
        if any(item.get(field) is None for field in ("verdict", "binding_digest", "profile_digests")):
            problems.append(f"evaluation_unbound:{name}")
            continue
        try:
            need_keys(item, "evaluation_receipt", RECEIPT)
            need_str(item["receipt_digest"], "receipt_digest", HEX64)
            need_str(item["evaluator"], "evaluator", IDENT)
            when(item["expires_at"])
            if not isinstance(item["profile_digests"], list):
                raise Refusal("profile_digests_invalid")
        except Refusal:  # another store wrote it; one that cannot be read confirms nothing
            problems.append(f"evaluation_unreadable:{name}")
            continue
        if item["integration"] != "integrated":
            problems.append(f"evaluation_is_mock:{name}")
        elif when(item["expires_at"]) <= when(now):
            problems.append(f"evaluation_expired:{name}")
        elif item["verdict"] != "passed":
            problems.append(f"evaluation_not_passed:{name}")
        elif item["binding_digest"] != current:
            problems.append(f"evaluation_of_other_binding:{name}")
    return problems


def evaluated(binding: Record, receipts: Mapping[str, Record], profile_digest: str) -> bool:
    """True if every declared evaluation was done with this model profile. Call it when none is open."""
    return all(profile_digest in receipts[name]["profile_digests"] for name in binding["evaluations"])


def left_out(binding: Record, asked: Record, kept: Iterable[str]) -> list[str]:
    """Required kinds of knowledge of which nothing reached the model."""
    names = set(kept)
    shown = {item["kind"] for item in asked["sources"] if item["source_id"] in names and item["text"].strip()}
    return sorted(kind for kind, spec in binding["knowledge"].items() if spec["required"] and kind not in shown)


def readiness(bindings: Iterable[Record], receipts: Mapping[tuple[str, str], Mapping[str, Record]], now: str) -> Record:
    """Per specialist, what is still open before it may be used outside a rehearsal."""
    rows = {}
    for item in bindings:
        key = item["specialist_id"], item["version"]
        rows["@".join(key)] = {
            "area": item["area"],
            "skill": item["skill"],
            "status": item["status"],
            "binding_digest": binding_digest(item),
            "open": open_evaluations(item, receipts.get(key, {}), now),
        }
    return dict(sorted(rows.items()))

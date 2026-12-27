"""Route one task to one qualified local model, or refuse.

`decide` is a pure function of the task, the routing table, a state snapshot and the time, so a decision can be replayed
exactly. Every route is checked in the same order and keeps every reason that rules it out:

1. permission: data class, tools and reviewer independence;
2. hardware: runtime profile, revocation and free memory on this host;
3. freshness: table, evidence and approval expiry;
4. skill: measured evidence for this kind of work;
5. context: prompt plus output within the profile limits;
6. cost: the task's own budget.

Only then does cost choose among what is left. There is no default route. `routing.select` may name further routes to
try after a failure, but each has to pass all of these checks itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any

from gefi_model.adapters.inference.clearance import DATA_CLASSES
from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    digest,
    need_int,
    need_keys,
    need_str,
    seal,
    when,
)

TASK_SCHEMA = "gefi.model.route-task.v1"
STATE_SCHEMA = "gefi.model.route-state.v1"
TABLE_SCHEMA = "gefi.model.route-table.v1"
DECISION_SCHEMA = "gefi.model.route-decision.v1"
# skill -> the model task it needs and whether it needs valid tool calls
SKILLS = {
    "planning": ("chat", False),
    "typescript": ("chat", True),
    "python-quant": ("chat", True),
    "rust-protocol": ("chat", True),
    "documentation": ("chat", False),
    "code-review": ("chat", False),
    "root-cause": ("chat", True),
    "engineering": ("chat", True),
    "infrastructure": ("chat", True),
    "financial-reasoning": ("chat", True),
    "financial-research": ("chat", False),
    "financial-model": ("chat", True),
    "embedding": ("embedding", False),
    "reranking": ("reranking", False),
}
MINIMUM_VALID_TOOL_MILLI = 950
_SUFFIXES = {
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "typescript",
    ".mjs": "typescript",
    ".py": "python-quant",
    ".rs": "rust-protocol",
    ".proto": "rust-protocol",
    ".md": "documentation",
    ".mdx": "documentation",
}


def coding_skill(paths: Sequence[str]) -> Any:
    """Coding skill implied by file types. Mixed languages are refused: the planner must split the task."""
    found = {_SUFFIXES.get(PurePosixPath(path).suffix) for path in paths}
    code = found - {"documentation"} or found
    if len(code) != 1 or None in code:
        raise Refusal("skill_ambiguous_or_unknown")
    return code.pop()


def task(
    *,
    task_id: str,
    skill: str,
    data_class: str,
    prompt_tokens: int,
    output_tokens: int,
    tools: Sequence[Any] = (),
    budget_microusd: Any = None,
    author_weights: Any = None,
) -> Record:
    return validate_task(
        {
            "schema": TASK_SCHEMA,
            "task_id": task_id,
            "skill": skill,
            "data_class": data_class,
            "tools": sorted(tools),
            "prompt_tokens": prompt_tokens,
            "output_tokens": output_tokens,
            "budget_microusd": budget_microusd,
            "author_weights": author_weights,
        }
    )


def validate_task(raw: Record) -> Record:
    need_keys(
        raw,
        "route_task",
        (
            "schema",
            "task_id",
            "skill",
            "data_class",
            "tools",
            "prompt_tokens",
            "output_tokens",
            "budget_microusd",
            "author_weights",
        ),
    )
    need_str(raw["task_id"], "task_id", IDENT)
    if raw["skill"] not in SKILLS:
        raise Refusal("skill_unknown")
    if raw["data_class"] not in DATA_CLASSES:
        raise Refusal("data_class_unknown")
    need_int(raw["prompt_tokens"], "context_empty", 1)
    need_int(raw["output_tokens"], "output_tokens", 0)
    if raw["budget_microusd"] is not None:
        need_int(raw["budget_microusd"], "budget_microusd")
    if raw["author_weights"] is not None:
        need_str(raw["author_weights"], "author_weights", HEX64)
    elif raw["skill"] == "code-review":
        raise Refusal("review_without_author_identity")
    return raw


def state(*, routes: Any, available_bytes: int) -> Record:
    """`routes` maps route_id to {profile_digest, reasons, needs_bytes, loaded}, with reasons from `approval.check`."""
    for item in routes.values():
        need_keys(item, "route_state", ("profile_digest", "reasons", "needs_bytes", "loaded"))
    return {"schema": STATE_SCHEMA, "routes": routes, "available_bytes": available_bytes}


def validate_table(table: Record) -> Record:
    check_seal(table, TABLE_SCHEMA)
    need_keys(
        table,
        "route_table",
        ("schema", "generation", "previous", "created_at", "expires_at", "controls", "routes", "digest"),
    )
    need_int(table["generation"], "generation", 1)
    if (table["previous"] is None) != (table["generation"] == 1):
        raise Refusal("route_table_history")
    if when(table["created_at"]) >= when(table["expires_at"]):
        raise Refusal("route_table_window")
    ids = set()
    for route in table["routes"]:
        need_keys(
            route,
            "route",
            (
                "route_id",
                "location",
                "task",
                "model_id",
                "profile_digest",
                "weight_digest",
                "context_tokens",
                "max_output_tokens",
                "data_classes",
                "tools",
                "evidence",
            ),
        )
        if need_str(route["route_id"], "route_id", IDENT) in ids:
            raise Refusal("route_duplicate")
        ids.add(route["route_id"])
        if route["location"] != "local":  # hosted models need a per-payload approval that does not exist
            raise Refusal("route_not_local")
        for skill, item in route["evidence"].items():
            need_keys(
                item,
                "route_evidence",
                (
                    "evidence_class",
                    "qualification_digest",
                    "measurement_digest",
                    "assessment_digest",
                    "attempted",
                    "accepted",
                    "valid_tool_milli",
                    "microusd_per_accepted_task",
                    "latency_p95_us",
                    "expires_at",
                ),
            )
            if skill not in SKILLS or SKILLS[skill][0] != route["task"]:
                raise Refusal("route_skill_mismatch")
            need_int(item["accepted"], "accepted", 0, need_int(item["attempted"], "attempted", 1))
    for skill, control in table["controls"].items():
        if skill not in SKILLS or control not in ids:
            raise Refusal("route_control_unknown")
    return table


def _reasons(route: Record, job: Record, table: Record, now: str, snapshot: Record) -> list[str]:
    skill, reasons = job["skill"], []
    if job["data_class"] not in route["data_classes"]:
        reasons.append("permission:data_class")
    if set(job["tools"]) - set(route["tools"]):
        reasons.append("permission:tool")
    if skill == "code-review" and route["weight_digest"] == job["author_weights"]:
        reasons.append("permission:reviewer_is_author")
    live = snapshot["routes"].get(route["route_id"])
    if live is None:
        reasons.append("hardware:unavailable")
    else:
        if live["profile_digest"] != route["profile_digest"]:
            reasons.append("hardware:profile_changed")
        reasons += [f"hardware:{reason}" for reason in live["reasons"]]
        if snapshot["available_bytes"] is None:
            reasons.append("hardware:memory_unknown")
        elif not live["loaded"] and live["needs_bytes"] > snapshot["available_bytes"]:
            reasons.append("hardware:insufficient_available_memory")
    evidence = route["evidence"].get(skill)
    if evidence is None:
        return [*reasons, "skill:unqualified"]
    if when(evidence["expires_at"]) <= when(now):
        reasons.append("freshness:evidence_expired")
    if evidence["evidence_class"] != "measured":
        reasons.append(f"skill:evidence_{evidence['evidence_class']}")
    if table["controls"].get(skill) != route["route_id"] and evidence["assessment_digest"] is None:
        reasons.append("skill:not_compared_with_control")
    if evidence["qualification_digest"] is None:
        reasons.append("skill:no_qualification")
    if evidence["accepted"] == 0:
        reasons.append("skill:no_accepted_task")
    if SKILLS[skill][1] and (
        evidence["valid_tool_milli"] is None or evidence["valid_tool_milli"] < MINIMUM_VALID_TOOL_MILLI
    ):
        reasons.append("skill:tool_calls_unreliable")
    if (
        job["prompt_tokens"] + job["output_tokens"] > route["context_tokens"]
        or job["output_tokens"] > route["max_output_tokens"]
    ):
        reasons.append("context:exceeds_profile")
    if job["budget_microusd"] is not None:
        if evidence["microusd_per_accepted_task"] is None:
            reasons.append("cost:unmeasured")
        elif evidence["microusd_per_accepted_task"] > job["budget_microusd"]:
            reasons.append("cost:over_budget")
    return reasons


def preference(item: Record) -> tuple[bool, int, bool, int, str]:
    """Order among eligible entries of `considered`: cheaper first, then faster, then by name."""
    cost = item["tradeoff"]["microusd_per_accepted_task"]
    # An unmeasured cost sorts last: unknown is not cheap.
    late = item["tradeoff"]["latency_p95_us"]
    return cost is None, cost or 0, late is None, late or 0, item["route_id"]


def decide(job: Record, table: Record, snapshot: Record, now: str) -> Record:
    validate_task(job)
    validate_table(table)
    fresh = when(table["created_at"]) <= when(now) < when(table["expires_at"])
    considered, eligible = [], []
    for route in sorted(table["routes"], key=lambda r: r["route_id"]):
        reasons = ([] if fresh else ["freshness:table_expired"]) + _reasons(route, job, table, now, snapshot)
        evidence = route["evidence"].get(job["skill"])
        considered.append(
            {
                "route_id": route["route_id"],
                "eligible": not reasons,
                "reasons": reasons,
                "tradeoff": evidence
                and {
                    key: evidence[key]
                    for key in ("attempted", "accepted", "microusd_per_accepted_task", "latency_p95_us")
                },
            }
        )
        if not reasons:
            eligible.append((preference(considered[-1]), route))
    chosen = min(eligible, key=lambda pair: pair[0])[1] if eligible else None
    return seal(
        {
            "schema": DECISION_SCHEMA,
            "at": now,
            "task_digest": digest(TASK_SCHEMA, job),
            "table_digest": table["digest"],
            "table_generation": table["generation"],
            "state_digest": digest(STATE_SCHEMA, snapshot),
            "status": "routed" if chosen else "refused",
            "route_id": chosen and chosen["route_id"],
            "profile_digest": chosen and chosen["profile_digest"],
            "considered": considered,
        }
    )


def replay(decision: Record, job: Record, table: Record, snapshot: Record) -> bool:
    """True if the recorded decision is exactly what these inputs give."""
    check_seal(decision, DECISION_SCHEMA)
    return decide(job, table, snapshot, decision["at"]) == decision

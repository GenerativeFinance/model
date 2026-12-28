"""Choose a model for a task, name what may be tried after it, or say plainly that nothing is suitable.

`engine.decide` answers whether a route is allowed, present, fresh, qualified, large enough and affordable. This module
adds whether the model has been shown to handle this difficulty, and what happens when it fails.

A fallback is never a weaker standard. Every route in the plan passed every check on its own evidence, and `run` asks
again before each attempt. There is no hosted route and no default one. When nothing is left the result is an
abstention with the reasons, which is a normal outcome. A task whose answer is a financial figure never goes to a
model: a registered calculation does it, or nobody.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, digest, need_int, seal
from gefi_model.routing import engine
from gefi_model.routing.capability import DEMAND_SCHEMA, gaps
from gefi_model.routing.history import troubles

SCHEMA = "gefi.model.route-selection.v1"
RUN_SCHEMA = "gefi.model.route-run.v1"
MAX_ATTEMPTS = 3
# Another model can only help when this one failed. A bad request, a spent budget or a person's stop ends the task.
NEXT_ROUTE = ("output", "runtime", "capacity", "policy")
Inputs = tuple[Record, Record, str]  # table, state snapshot, now


def select(
    job: Record,
    demand: Record,
    table: Record,
    snapshot: Record,
    now: str,
    *,
    capabilities: Mapping[str, Record],
    calculations: Sequence[str] = (),
    max_attempts: int = 2,
    latency_p95_us: int | None = None,
    history: Sequence[Record] = (),
) -> Record:
    """`capabilities` maps a runtime profile digest to its capability profile. `calculations` are the registered
    deterministic operations that produce the figure this task asks for. `history` are receipts of earlier runs. They
    can only rule a route out: working well in use is no evidence that the answers were right."""
    check_seal(demand, DEMAND_SCHEMA)
    need_int(max_attempts, "max_attempts", 1, MAX_ATTEMPTS)
    if latency_p95_us is not None:
        need_int(latency_p95_us, "latency_p95_us", 1)
    past = troubles(history, job["skill"], now)
    if demand["skill"] != job["skill"]:
        raise Refusal("demand_for_other_skill")
    decision = engine.decide(job, table, snapshot, now)
    why: list[str]
    routes = {route["route_id"]: route for route in table["routes"]}
    considered, ranked = [], []
    for item in decision["considered"]:
        name = item["route_id"]
        profile = routes[name]["profile_digest"]
        record = capabilities.get(profile)
        reasons = [*item["reasons"], *gaps(record, demand, now)]
        reasons += past.get(profile, [])
        if latency_p95_us is not None and item["tradeoff"] is not None:
            seen = item["tradeoff"]["latency_p95_us"]
            if seen is None or seen > latency_p95_us:
                reasons.append("latency:unmeasured" if seen is None else "latency:over_limit")
        if record is not None and record["profile_digest"] != profile:
            reasons.append("capability:for_other_profile")
        considered.append({"route_id": name, "profile_digest": profile, "eligible": not reasons, "reasons": reasons})
        if not reasons:
            ranked.append((engine.preference(item), name))
    order = [name for _, name in sorted(ranked)][:max_attempts]
    if demand["numeric_result"]:
        status, order = ("calculation" if len(calculations) == 1 else "abstain"), []
        why = [] if status == "calculation" else [f"calculation:{'ambiguous' if calculations else 'not_registered'}"]
    else:
        status = "model" if order else "abstain"
        why = [] if order else sorted({reason for item in considered for reason in item["reasons"]}) or ["no_routes"]
    return seal(
        {
            "schema": SCHEMA,
            "at": now,
            "status": status,
            "routes": order,
            "calculation": calculations[0] if status == "calculation" else None,
            "abstention": why,
            "considered": considered,
            "latency_limit_us": latency_p95_us,
            "history_digest": digest("gefi.model.route-outcomes.v1", list(history)),
            "task_digest": decision["task_digest"],
            "decision_digest": decision["digest"],
            "demand_digest": demand["digest"],
            "capability_digests": sorted(
                {
                    capabilities[r["profile_digest"]]["digest"]
                    for r in table["routes"]
                    if r["profile_digest"] in capabilities
                }
            ),
        }
    )


def run(choose: Callable[[Inputs], Record], refresh: Callable[[], Inputs], attempt: Callable[[str], Record]) -> Record:
    """Try the selected routes in order. `refresh` reads table, state and time again before every attempt, `choose`
    calls `select` with them, and `attempt` runs one route through its own guarded session."""
    tried: list[Record] = []
    planned: list[str] | None = None
    result: Record | None = None
    why: list[str] = []
    while result is None:
        selection = choose(refresh())
        if selection["status"] != "model":
            why = selection["abstention"] or [f"{selection['status']}_required"]
            break
        planned = planned if planned is not None else list(selection["routes"])
        used = {item["route_id"] for item in tried}
        # Only routes of the first plan, and only while they still qualify.
        left = [name for name in planned if name not in used and name in eligible(selection)]
        if not left:
            why = ["all_routes_failed"] if tried else ["no_routes"]
            break
        try:
            result = attempt(left[0])
            tried.append({"route_id": left[0], "outcome": "completed", "kind": None})
        except Refusal as refusal:
            fault = classify(refusal.reason)
            tried.append({"route_id": left[0], "outcome": refusal.reason, "kind": fault.kind})
            if fault.kind not in NEXT_ROUTE:
                why = [f"stopped:{fault.kind}"]
                break
    return {
        "receipt": seal(
            {
                "schema": RUN_SCHEMA,
                "status": "completed" if result is not None else "abstained",
                "route_id": tried[-1]["route_id"] if result is not None else None,
                "attempts": tried,
                "abstention": why,
            }
        ),
        "result": result,
    }


def eligible(selection: Record) -> set[Any]:
    """The routes of a selection that qualified, chosen or not."""
    return {item["route_id"] for item in selection["considered"] if item["eligible"]}

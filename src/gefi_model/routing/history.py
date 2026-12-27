"""What happened when routes were used, `gefi.model.route-outcome.v1`, and when that rules one out.

An outcome says how one attempt ended, and whether a person or an independent check accepted the answer. It never
qualifies a model: that takes an evaluation on cases that nobody chose after the fact. It can only take a route out:

- `history:failing`: the last attempts all ended in a fault of the runtime or of the form of the output;
- `history:rejected`: a rejection rate above the limit is supported by an exact test, not merely observed.

Both end by themselves after `COOL_DOWN` without a further failure. The route then has to prove itself again.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from fractions import Fraction
from typing import Any

from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.profiling.canon import HEX64, Record, Refusal, need_keys, need_str, when
from gefi_model.routing.capability import supported
from gefi_model.routing.engine import SKILLS

SCHEMA = "gefi.model.route-outcome.v1"
IN_A_ROW = 3
WINDOW = timedelta(days=30)
COOL_DOWN = timedelta(days=1)
MOST_REJECTED_MILLI = 300
ALPHA = Fraction(1, 100)
FAULTS = ("output", "runtime")  # a full queue, a spent budget or a stop says nothing about the model


def outcome(profile_digest: str, skill: str, at: str, ended: str, accepted: bool | None = None) -> Record:
    """`ended` is `completed` or the refusal that ended the attempt. `accepted` None means that nobody checked."""
    return validate(
        {
            "schema": SCHEMA,
            "profile_digest": profile_digest,
            "skill": skill,
            "at": at,
            "ended": ended,
            "accepted": accepted,
        }
    )


def validate(raw: Any) -> Record:
    need_keys(raw, "route_outcome", ("schema", "profile_digest", "skill", "at", "ended", "accepted"))
    need_str(raw["profile_digest"], "profile_digest", HEX64)
    need_str(raw["ended"], "route_outcome_end")
    when(raw["at"], "route_outcome_at")
    if raw["schema"] != SCHEMA or raw["skill"] not in SKILLS or type(raw["accepted"]) not in (bool, type(None)):
        raise Refusal("route_outcome_malformed")
    if raw["accepted"] is not None and raw["ended"] != "completed":
        raise Refusal("route_outcome_malformed")  # there was no answer that anybody could accept
    return dict(raw)


def troubles(history: Sequence[Record], skill: str, now: str) -> dict[str, list[str]]:
    """Profile digest to the reasons against it. The order of the records does not matter."""
    by_profile: dict[str, list[Record]] = {}
    for item in map(validate, history):
        if item["skill"] == skill and timedelta(0) <= when(now) - when(item["at"]) <= WINDOW:
            by_profile.setdefault(item["profile_digest"], []).append(item)
    found = {}
    for profile, items in by_profile.items():
        # Within one second a failure counts as the later one: the times cannot tell.
        items.sort(key=lambda i: (i["at"], i["ended"] != "completed"))
        told = [i for i in items if i["ended"] == "completed" or classify(i["ended"]).kind in FAULTS]
        last = told[-IN_A_ROW:]
        checked = [i for i in items if i["accepted"] is not None]
        rejected = [i for i in checked if not i["accepted"]]
        reasons = []
        if len(last) == IN_A_ROW and all(i["ended"] != "completed" for i in last) and _recent(last[-1], now):
            reasons.append("history:failing")
        if (
            rejected
            and _recent(rejected[-1], now)
            and supported(len(rejected), len(checked), MOST_REJECTED_MILLI, ALPHA)
        ):
            reasons.append("history:rejected")
        if reasons:
            found[profile] = reasons
    return found


def _recent(item: Record, now: str) -> bool:
    return when(now) - when(item["at"]) < COOL_DOWN


def from_result(result: Record, skill: str, profiles: dict[str, str]) -> list[Record]:
    """Outcomes of a specialist's result. `profiles` maps route_id to profile digest. Nobody has checked them yet."""
    return [
        outcome(profiles[item["route_id"]], skill, result["at"], item["outcome"])
        for item in result["attempts"]
        if item["route_id"] in profiles
    ]

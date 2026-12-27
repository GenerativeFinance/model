"""What a model has been shown to do, and how hard a task is.

A capability profile holds counted results per capability and difficulty for one exact runtime profile. A level counts
only when an exact binomial test supports it, so three successes out of three show nothing. Model cards, sizes and
benchmark scores from elsewhere are not evidence here. A capability without results is unknown, and unknown is zero.

`demand` estimates difficulty from countable facts about the task. The text of the task is not read, so a prompt
cannot talk itself into a smaller or larger model. A fact that is not known makes the task harder, never easier.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from math import comb
from typing import Any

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
from gefi_model.routing.engine import SKILLS

SCHEMA = "gefi.model.capability-profile.v1"
DEMAND_SCHEMA = "gefi.model.task-demand.v1"
CAPABILITIES = ("reasoning", "coding", "retrieval", "structured_output", "tool_use")
TIERS = (1, 2, 3)  # routine, involved, hard
REQUIRED_MILLI = 700  # success rate that has to be supported at a level
ALPHA = Fraction(1, 20 * len(CAPABILITIES) * len(TIERS))  # one error rate for the whole table of tests
# What a kind of work needs. The first capability carries the difficulty; the others are needed at the first level.
NEEDS: dict[str, tuple[str, ...]] = {
    "planning": ("reasoning", "retrieval", "structured_output"),
    "typescript": ("coding", "tool_use"),
    "python-quant": ("coding", "reasoning", "tool_use"),
    "rust-protocol": ("coding", "reasoning", "tool_use"),
    "documentation": ("retrieval",),
    "code-review": ("reasoning", "coding"),
    "root-cause": ("reasoning", "coding", "tool_use"),
    "engineering": ("reasoning", "coding", "tool_use"),
    "infrastructure": ("reasoning", "retrieval", "tool_use"),
    "financial-reasoning": ("reasoning", "tool_use"),
    "financial-research": ("retrieval", "reasoning", "structured_output"),
    "financial-model": ("reasoning", "tool_use"),
    "embedding": ("retrieval",),
    "reranking": ("retrieval",),
}
FACTS = ("files", "changed_lines", "languages", "steps", "context_tokens")
_LIMITS = {  # at most the first number: level 1; at most the second: level 2; above: level 3
    "files": (2, 6),
    "changed_lines": (60, 300),
    "languages": (1, 2),
    "steps": (3, 8),
    "context_tokens": (8_000, 32_000),
}


def supported(accepted: int, attempted: int, required_milli: int = REQUIRED_MILLI, alpha: Fraction = ALPHA) -> bool:
    """True if a success rate of `required_milli` or less would give this many successes with probability `alpha` at
    most. Exact, one-sided."""
    need_int(accepted, "accepted", 0, need_int(attempted, "attempted"))
    rate = Fraction(need_int(required_milli, "required_milli", 1, 999), 1000)
    tail = sum(comb(attempted, k) * rate**k * (1 - rate) ** (attempted - k) for k in range(accepted, attempted + 1))
    return tail <= alpha


def needed_attempts(required_milli: int = REQUIRED_MILLI, alpha: Fraction = ALPHA) -> int:
    """The fewest cases that can support a level at all, when every one of them succeeds."""
    count = 1
    while not supported(count, count, required_milli, alpha):
        count += 1
    return count


def build(
    *,
    profile_digest: str,
    suite_digest: str,
    evidence_class: str,
    evaluator: str,
    proposer: str,
    measured_at: str,
    expires_at: str,
    results: Record,
) -> Record:
    """`results` maps capability to {tier: {attempted, accepted}} with the tier as text."""
    return validate(
        seal(
            {
                "schema": SCHEMA,
                "profile_digest": profile_digest,
                "suite_digest": suite_digest,
                "evidence_class": evidence_class,
                "evaluator": evaluator,
                "proposer": proposer,
                "measured_at": measured_at,
                "expires_at": expires_at,
                "results": results,
            }
        )
    )


def validate(raw: Any) -> Record:
    record = check_seal(raw, SCHEMA)
    need_keys(
        record,
        "capability_profile",
        (
            "schema",
            "profile_digest",
            "suite_digest",
            "evidence_class",
            "evaluator",
            "proposer",
            "measured_at",
            "expires_at",
            "results",
            "digest",
        ),
    )
    need_str(record["profile_digest"], "profile_digest", HEX64)
    need_str(record["suite_digest"], "suite_digest", HEX64)
    if record["evidence_class"] not in ("measured", "synthetic"):
        raise Refusal("capability_evidence_class_unknown")
    if need_str(record["evaluator"], "evaluator", IDENT) == need_str(record["proposer"], "proposer", IDENT):
        raise Refusal("evaluator_is_proposer")
    if when(record["measured_at"]) >= when(record["expires_at"]):
        raise Refusal("capability_window_invalid")
    for name, levels in need_keys(record["results"], "capability_results", (), CAPABILITIES).items():
        for item in need_keys(levels, f"capability_{name}", (), tuple(map(str, TIERS))).values():
            need_keys(item, "capability_result", ("attempted", "accepted"))
            need_int(item["accepted"], "accepted", 0, need_int(item["attempted"], "attempted", 1))
    return record


def level(record: Record, capability: str) -> int:
    """The highest difficulty that is supported together with every easier one. 0 means nothing is shown."""
    if capability not in CAPABILITIES:
        raise Refusal("capability_unknown")
    shown = 0
    for tier in TIERS:
        item = record["results"].get(capability, {}).get(str(tier))
        if item is None or not supported(item["accepted"], item["attempted"]):
            break
        shown = tier
    return shown


def demand(
    skill: str, facts: Mapping[str, int | None], *, numeric_result: bool = False, structured: bool = False
) -> Record:
    """`facts` are counts from the task itself; see FACTS. `numeric_result` means that the answer states a financial
    figure, which only a registered calculation may produce."""
    if skill not in NEEDS:
        raise Refusal("skill_unknown")
    if set(facts) - set(FACTS):
        raise Refusal("demand_fact_unknown")
    levels = {}
    for name in FACTS:
        value = facts.get(name)
        if value is None:
            levels[name] = TIERS[-1] if SKILLS[skill][0] == "chat" else TIERS[0]
        else:
            low, high = _LIMITS[name]
            levels[name] = 1 if need_int(value, name) <= low else 2 if value <= high else 3
    tier = max(levels.values())
    first, *others = NEEDS[skill]
    needs = {first: tier, **dict.fromkeys(others, 1)}
    if structured:
        needs["structured_output"] = max(needs.get("structured_output", 0), 1)
    return seal(
        {
            "schema": DEMAND_SCHEMA,
            "skill": skill,
            "tier": tier,
            "needs": needs,
            "because": sorted(name for name, found in levels.items() if found == tier),
            "unknown": sorted(name for name in FACTS if facts.get(name) is None),
            "numeric_result": numeric_result,
            "facts_digest": digest("gefi.model.task-facts.v1", {name: facts.get(name) for name in FACTS}),
        }
    )


def gaps(record: Record | None, wanted: Record, now: str) -> Sequence[str]:
    """Why this model has not been shown to be able to do the task. Empty means that it has."""
    if record is None:
        return ["capability:unmeasured"]
    validate(record)
    reasons = []
    if record["evidence_class"] != "measured":
        reasons.append(f"capability:evidence_{record['evidence_class']}")
    if not when(record["measured_at"]) <= when(now) < when(record["expires_at"]):
        reasons.append("capability:evidence_expired")
    for name, tier in sorted(wanted["needs"].items()):
        shown = level(record, name)
        if shown < tier:
            reasons.append(f"capability:{name}_{shown}_of_{tier}")
    return reasons

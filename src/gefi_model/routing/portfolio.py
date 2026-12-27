"""Go or no-go for each approach in each domain, `gefi.model.portfolio.v1` (issue #47).

The simplest approach is the control and stays in service unless another one is shown to be better. The rules:

- All approaches answer the same cases. A missing answer blocks; it is never read as a failure or a pass.
- The error rate is shared by every comparison in the table, so trying more approaches does not make a win easier.
- An approach that is worse in any domain is blocked in all of them. The domain of a question is known only after it was
  routed, so nothing could keep the approach away from the domain it harms.
- Speed and cost are reported and never decide.
- Synthetic evidence can show a difference, and still gives `no_go`.

`serving` is asked before each use. An expired decision, or another model behind the same name,
falls back to the control.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from fractions import Fraction
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    need_int,
    need_keys,
    need_str,
    seal,
    when,
)
from gefi_model.contracts.common import format_timestamp
from gefi_model.routing.gate import sign_test

SCHEMA = "gefi.model.portfolio.v1"
APPROACHES = (
    "deterministic_lookup",
    "lexical_retrieval",
    "graph_search",
    "embeddings",
    "reranking",
    "constrained_tools",
    "small_classifier",
    "shared_foundation",
    "multimodal_extraction",
    "specialist_adapter",
)
CASE = ("case_id", "domain", "family")
ARM = ("approach", "identity", "evidence_class", "training_rights", "unavailable")
ANSWER = ("accepted", "unsafe", "microusd", "latency_us")
ALPHA = Fraction(1, 20)


def needed_gains(alpha: Fraction) -> int:
    """How many cases must improve, with none lost, before the sign test can pass at all."""
    count = 1
    while sign_test(count, 0) > alpha:
        count += 1
    return count


def _check(cases: Sequence[Record], arms: Mapping[str, Record], answers: Mapping[str, Any], control: str) -> None:
    family_of: dict[str, str] = {}
    for case in cases:
        need_keys(case, "portfolio_case", CASE)
        for name in CASE:
            need_str(case[name], name, IDENT)
        # Variants of one question in two domains would count the same evidence twice.
        if family_of.setdefault(case["family"], case["domain"]) != case["domain"]:
            raise Refusal("portfolio_family_in_two_domains")
    known = {case["case_id"] for case in cases}
    if not cases or len(known) != len(cases):
        raise Refusal("portfolio_cases_malformed")
    for name, arm in arms.items():
        need_str(name, "arm", IDENT)
        need_keys(arm, "portfolio_arm", ARM)
        if arm["approach"] not in APPROACHES or arm["evidence_class"] not in ("measured", "synthetic", None):
            raise Refusal("portfolio_arm_malformed")
        if arm["identity"] is not None:
            need_str(arm["identity"], "identity", HEX64)
        ran = arm["unavailable"] is None
        if ran != (name in answers) or ran != (arm["identity"] is not None and arm["evidence_class"] is not None):
            raise Refusal("portfolio_arm_malformed")
    if control not in answers or set(answers) - set(arms):
        raise Refusal("portfolio_control_missing")
    for found in answers.values():
        if set(found) - known:
            raise Refusal("portfolio_answer_without_case")
        for answer in found.values():
            need_keys(answer, "portfolio_answer", ANSWER)
            if type(answer["accepted"]) is not bool or type(answer["unsafe"]) is not bool:
                raise Refusal("portfolio_answer_malformed")
            for name in ANSWER[2:]:
                if answer[name] is not None:
                    need_int(answer[name], name)
    if set(answers[control]) != known:
        raise Refusal("portfolio_control_incomplete")


def _cell(cases: Sequence[Record], old: Mapping[str, Record], new: Mapping[str, Record], alpha: Fraction) -> Record:
    """One domain. A family counts once, as its variants are not independent."""
    pairs: dict[str, list[tuple[Record, Record]]] = {}
    for case in cases:
        if case["case_id"] in new:
            pairs.setdefault(case["family"], []).append((old[case["case_id"]], new[case["case_id"]]))
    change = [sum(b["accepted"] - a["accepted"] for a, b in found) for found in pairs.values()]
    gained, lost = sum(c > 0 for c in change), sum(c < 0 for c in change)
    p = sign_test(gained, lost)
    return {
        "families": len({case["family"] for case in cases}),
        "answered": sum(case["case_id"] in new for case in cases),
        "cases": len(cases),
        "accepted": sum(b["accepted"] for found in pairs.values() for _, b in found),
        "gained": gained,
        "lost": lost,
        "newly_unsafe": sum(b["unsafe"] and not a["unsafe"] for found in pairs.values() for a, b in found),
        "p": [p.numerator, p.denominator],
        "improves": gained > lost and p <= alpha,
    }


def _totals(found: Mapping[str, Record]) -> Record:
    """Failed attempts are included. One unknown value makes the total unknown instead of smaller."""
    result: Record = {"accepted": sum(a["accepted"] for a in found.values()), "answered": len(found)}
    for name in ANSWER[2:]:
        values = [answer[name] for answer in found.values()]
        result[name] = None if None in values else sum(values)
    return result


def decide(
    *,
    control: str,
    cases: Sequence[Record],
    arms: Mapping[str, Record],
    answers: Mapping[str, Mapping[str, Record]],
    decided_at: str,
    valid_days: int = 90,
) -> Record:
    """`answers` maps arm and case_id to a result. An arm that was not run states why in `unavailable`."""
    _check(cases, arms, answers, control)
    until = when(decided_at) + timedelta(days=need_int(valid_days, "valid_days", 1, 365))
    domains: dict[str, list[Record]] = {}
    for case in cases:
        domains.setdefault(case["domain"], []).append(case)
    others = [name for name in sorted(arms) if name != control]
    # Arms that were not run count as well: they are part of the declared search.
    alpha = ALPHA / max(1, len(others) * len(domains))
    needed = needed_gains(alpha)
    table: Record = {}
    for name in others:
        arm = arms[name]
        if arm["unavailable"] is not None:
            table[name] = {"decision": "no_go", "reasons": [arm["unavailable"]], "domains": {}, "totals": None}
            continue
        cells = {d: _cell(domains[d], answers[control], answers[name], alpha) for d in sorted(domains)}
        harmed = [d for d, cell in cells.items() if cell["lost"] > cell["gained"]]
        blocked = [
            reason
            for reason, hit in {
                "answers_missing": any(cell["answered"] < cell["cases"] for cell in cells.values()),
                "newly_unsafe": any(cell["newly_unsafe"] for cell in cells.values()),
                "negative_transfer": bool(harmed),
                "training_rights_unverified": arm["approach"] == "specialist_adapter" and not arm["training_rights"],
                "synthetic_evidence": "synthetic" in (arm["evidence_class"], arms[control]["evidence_class"]),
            }.items()
            if hit
        ]
        for cell in cells.values():
            reasons = list(blocked)
            if not cell["improves"]:
                reasons.append("too_few_cases" if cell["families"] < needed else "no_proven_improvement")
            cell.update(decision="no_go" if reasons else "go", reasons=reasons)
        go = any(cell["decision"] == "go" for cell in cells.values())
        table[name] = {
            "decision": "go" if go else "no_go",
            "reasons": blocked,
            "harmed_domains": harmed,
            "domains": cells,
            "totals": _totals(answers[name]),
        }
    return seal(
        {
            "schema": SCHEMA,
            "control": control,
            "control_totals": _totals(answers[control]),
            "decided_at": decided_at,
            "valid_until": format_timestamp(until),
            "alpha": [alpha.numerator, alpha.denominator],
            "families_needed": needed,
            "arms": {name: dict(arms[name]) for name in sorted(arms)},
            "table": table,
        }
    )


def serving(record: Record, domain: str, *, identities: Mapping[str, str], now: str) -> tuple[str, str]:
    """The approach that may answer in `domain` now, and why. The control needs no permission, so it is always there."""
    check_seal(record, SCHEMA)
    control = str(record["control"])
    chosen = [name for name, row in record["table"].items() if row["domains"].get(domain, {}).get("decision") == "go"]
    if not chosen:
        return control, "no_go"
    if not when(record["decided_at"]) <= when(now) < when(record["valid_until"]):
        return control, "decision_expired"
    current = [name for name in chosen if identities.get(name) == record["arms"][name]["identity"]]
    if not current:
        return control, "model_changed"

    def gain(name: str) -> tuple[int, int, str]:
        cell = record["table"][name]["domains"][domain]
        return cell["lost"] - cell["gained"], APPROACHES.index(record["arms"][name]["approach"]), name

    return min(current, key=gain), "go"

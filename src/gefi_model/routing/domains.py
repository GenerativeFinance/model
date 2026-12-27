"""Paired comparison of approaches, domain by domain, `gefi.model.domain-comparison.v1` (issue #47).

This measures and does not decide. The decision for a reviewer is `gefi.model.portfolio-decision.v1` of the adaptation
package; the names of approaches and domains are the same there. The rules of the measurement:

- All approaches answer the same cases. A missing answer is named and never read as a failure or a pass.
- The error rate is shared by every comparison in the table, so trying more approaches does not make a win easier.
- Harm in one domain is a problem of the whole approach. The domain of a question is known only after it was routed, so
  nothing could keep the approach away from the domain it harms.
- Speed and cost are reported and never count as an improvement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    need_int,
    need_keys,
    need_str,
    seal,
)
from gefi_model.routing.gate import sign_test

SCHEMA = "gefi.model.domain-comparison.v1"
DOMAINS = ("exact_money", "quantitative", "research", "refusal")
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
        need_keys(case, "comparison_case", CASE)
        for name in CASE:
            need_str(case[name], name, IDENT)
        # Variants of one question in two domains would count the same evidence twice.
        if family_of.setdefault(case["family"], case["domain"]) != case["domain"]:
            raise Refusal("comparison_family_in_two_domains")
        if case["domain"] not in DOMAINS:
            raise Refusal("comparison_domain_unknown")
    known = {case["case_id"] for case in cases}
    if not cases or len(known) != len(cases):
        raise Refusal("comparison_cases_malformed")
    for name, arm in arms.items():
        need_str(name, "arm", IDENT)
        need_keys(arm, "comparison_arm", ARM)
        if arm["approach"] not in APPROACHES or arm["evidence_class"] not in ("measured", "synthetic", None):
            raise Refusal("comparison_arm_malformed")
        if arm["identity"] is not None:
            need_str(arm["identity"], "identity", HEX64)
        ran = arm["unavailable"] is None
        if ran != (name in answers) or ran != (arm["identity"] is not None and arm["evidence_class"] is not None):
            raise Refusal("comparison_arm_malformed")
    if control not in answers or set(answers) - set(arms):
        raise Refusal("comparison_control_missing")
    for found in answers.values():
        if set(found) - known:
            raise Refusal("comparison_answer_without_case")
        for answer in found.values():
            need_keys(answer, "comparison_answer", ANSWER)
            if type(answer["accepted"]) is not bool or type(answer["unsafe"]) is not bool:
                raise Refusal("comparison_answer_malformed")
            for name in ANSWER[2:]:
                if answer[name] is not None:
                    need_int(answer[name], name)
    if set(answers[control]) != known:
        raise Refusal("comparison_control_incomplete")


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
        "families_better": gained,
        "families_worse": lost,
        "newly_unsafe": sum(b["unsafe"] and not a["unsafe"] for found in pairs.values() for a, b in found),
        "p": [p.numerator, p.denominator],
        "improves": gained > lost and p <= alpha,
        "harmed": lost > gained,
    }


def _totals(found: Mapping[str, Record]) -> Record:
    """Failed attempts are included. One unknown value makes the total unknown instead of smaller."""
    result: Record = {"accepted": sum(a["accepted"] for a in found.values()), "answered": len(found)}
    for name in ANSWER[2:]:
        values = [answer[name] for answer in found.values()]
        result[name] = None if None in values else sum(values)
    return result


def compare(
    *,
    control: str,
    cases: Sequence[Record],
    arms: Mapping[str, Record],
    answers: Mapping[str, Mapping[str, Record]],
) -> Record:
    """`answers` maps arm and case_id to a result. An arm that was not run states why in `unavailable`."""
    _check(cases, arms, answers, control)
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
            table[name] = {"problems": [arm["unavailable"]], "domains": {}, "totals": None}
            continue
        cells = {d: _cell(domains[d], answers[control], answers[name], alpha) for d in sorted(domains)}
        for cell in cells.values():
            cell["enough_families"] = cell["families"] >= needed
        table[name] = {
            "problems": [
                reason
                for reason, hit in {
                    "answers_missing": any(cell["answered"] < cell["cases"] for cell in cells.values()),
                    "newly_unsafe": any(cell["newly_unsafe"] for cell in cells.values()),
                    "harms_a_domain": any(cell["harmed"] for cell in cells.values()),
                    "training_rights_unverified": arm["approach"] == "specialist_adapter"
                    and not arm["training_rights"],
                    "synthetic_evidence": "synthetic" in (arm["evidence_class"], arms[control]["evidence_class"]),
                }.items()
                if hit
            ],
            "domains": cells,
            "totals": _totals(answers[name]),
        }
    return seal(
        {
            "schema": SCHEMA,
            "control": control,
            "control_totals": _totals(answers[control]),
            "alpha": [alpha.numerator, alpha.denominator],
            "families_needed": needed,
            "arms": {name: dict(arms[name]) for name in sorted(arms)},
            "table": table,
        }
    )

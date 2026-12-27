"""What a run of the shared evaluation may be used for.

The evidence names the product commit, each kernel file, the capability, the cases and the oracles, all by digest. A
report that is incomplete, contaminated, altered or about other code is refused, with a reason. The best state is
`verified_synthetic`: the calculation is right for these synthetic cases. That never qualifies a model.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .canonical import digest
from .capability import SCHEMA, Capability

Json = dict[str, Any]
REPOSITORY = "GenerativeFinance/gefi"
# Nothing in this package can close these. Each needs a person, or data that nobody here may see.
UNRESOLVED = ("independent_review_of_expected_values", "blinded_cases", "real_records")


def refusals(report: Json, item: Capability) -> list[str]:
    """Every reason why this report is no evidence for this capability."""
    if digest({k: v for k, v in report.items() if k != "digest"}) != report.get("digest"):
        return ["report_altered"]
    cases, stress = report["cases"], report["stress"]
    found = {
        "schema": report["schema"] != SCHEMA,
        "other_capability": report["capability_digest"] != digest(item.identity()),
        "engine_not_the_pinned_product": report["engine"]["authority"] != "product_kernel",
        "engine_is_its_own_oracle": report["engine"]["digest"] in {o["digest"] for o in report["oracles"]},
        "oracle_missing": len(report["oracles"]) != len(item.oracles),
        "no_case_with_a_hand_value": not any(c["oracle"] == "hand_and_reference" for c in cases),
        "oracles_disagree": any(c["oracle_disputed"] for c in cases),
        "case_failed": any(c["state"] == "failed" for c in cases),
        "relation_failed": any(s["state"] == "failed" for s in stress),
        "relation_not_exercised": any(s["state"] == "not_exercised" for s in stress),
        "relation_missing": {s["relation"] for s in stress} != set(item.relations),
        "contaminated": bool(report["dataset"]["contamination"]),
        "not_synthetic": report["dataset"]["origin"] != "synthetic",
        "not_passed": report["state"] != "passed",
    }
    return [name for name, wrong in found.items() if wrong]


def bind(reports: Iterable[Json], items: Iterable[Capability], *, commit: str, kernels: dict[str, str]) -> Json:
    """The evidence of a set of capabilities. Each of `items` needs its own report, and no other report is taken."""
    held = {r["capability"]: r for r in reports}
    wanted = {c.key: c for c in items}
    rows: list[Json] = []
    for key, item in sorted(wanted.items()):
        report = held.pop(key, None)
        if report is None:
            rows.append({"capability": key, "refused": ["report_missing"]})
            continue
        refused = refusals(report, item)
        if report["engine"]["digest"] != digest(kernels):
            refused.append("engine_of_another_commit")
        rows.append(
            {
                "capability": key,
                "capability_digest": report["capability_digest"],
                "report_digest": report["digest"],
                "dataset": report["dataset"],
                "oracles": report["oracles"],
                "cases": len(report["cases"]),
                "with_hand_value": sum(c["oracle"] == "hand_and_reference" for c in report["cases"]),
                "refused": refused,
            }
        )
    rows += [{"capability": key, "refused": ["capability_not_asked_for"]} for key in sorted(held)]
    body = {
        "schema": "gefi.model.calculation-evidence.v1",
        "source": {"repository": REPOSITORY, "commit": commit, "kernels": dict(sorted(kernels.items()))},
        "capabilities": rows,
        "unresolved": list(UNRESOLVED),
        "evidence_class": "synthetic_benchmark",
        "qualified": False,
        "state": "refused" if not rows or any(r["refused"] for r in rows) else "verified_synthetic",
    }
    return {**body, "digest": digest(body)}

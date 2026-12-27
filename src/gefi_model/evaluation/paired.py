"""Paired comparison of two arms on identical tasks, with regression detection."""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
from typing import Any

from .canonical import EvalError, frac
from .stats import cluster_bootstrap_bps, holm, mcnemar_exact

ALPHA = Fraction(1, 20)


def compare(
    plan: dict[str, Any],
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    seed: int,
    families: dict[str, str] | None = None,
    protected: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Compare two scored arms. A missing result on either side widens the bounds and blocks a positive reading."""
    if baseline["split"] != candidate["split"]:
        raise EvalError("split_mismatch")
    if baseline["arm"] == candidate["arm"]:
        raise EvalError("arm_mismatch", "both sides are the same arm")
    old = {v["slot_id"]: v for v in baseline["verdicts"]}
    new = {v["slot_id"]: v for v in candidate["verdicts"]}
    slots = {s["slot_id"]: s for s in plan["slots"] if s["split"] == baseline["split"]}
    if set(old) != set(new) or set(old) != set(slots):
        raise EvalError("population_mismatch")
    clusters: dict[str, list[int]] = defaultdict(list)
    strata: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    gained, lost, gaps = [], [], []
    for name in sorted(slots):
        a, b = old[name], new[name]
        if ["missing"] in (a["reasons"], b["reasons"]):
            gaps.append(name)
            continue
        change = int(b["accepted"]) - int(a["accepted"])
        cluster = (families or {}).get(name) or slots[name]["failure_family"]
        if cluster is None:
            raise EvalError("failure_family_unknown", name)
        clusters[cluster].append(change)
        if change > 0:
            gained.append(name)
            strata[slots[name]["family"]][0] += 1
        elif change < 0:
            lost.append(name)
            strata[slots[name]["family"]][1] += 1
    n, net = len(slots), len(gained) - len(lost)
    p_value = mcnemar_exact(len(gained), len(lost))
    interval = cluster_bootstrap_bps(list(clusters.values()), seed)
    regressed = sorted(name for name, (up, down) in strata.items() if down > up)
    stops = sorted(k for k, v in candidate["hard_stops"].items() if v)
    lost_protected = sorted(set(lost) & protected)
    if stops or lost_protected or (not gaps and net < 0):
        reading = "regression"
    elif gaps or regressed or p_value > ALPHA or net <= 0 or interval is None or interval[0] <= 0:
        reading = "inconclusive"
    else:
        reading = "improvement_for_review"
    return {
        "baseline": baseline["arm"],
        "candidate": candidate["arm"],
        "pairs": n - len(gaps),
        "missing_pairs": gaps,
        "gained": gained,
        "lost": lost,
        "lost_protected": lost_protected,
        "families_regressed": regressed,
        "candidate_hard_stops": stops,
        "net_difference": frac(Fraction(net, n)),
        "net_difference_bounds": [frac(Fraction(net - len(gaps), n)), frac(Fraction(net + len(gaps), n))],
        "exact_p": frac(p_value),
        "alpha": frac(ALPHA),
        "bootstrap_seed": seed,
        "failure_families": len(clusters),
        "net_interval_95_bps": list(interval) if interval else None,
        "reading": reading,
        "promotion_authorized": False,
    }


def adjust(comparisons: list[dict[str, Any]], alpha: Fraction = ALPHA) -> list[dict[str, Any]]:
    """Holm correction across the comparisons given here. It cannot see one that was run and left out, so the caller
    has to name them all: `comparisons_corrected` says how many it was."""
    keep = holm([Fraction(c["exact_p"]) for c in comparisons], alpha)
    return [
        {
            **c,
            "holm_significant": ok,
            "comparisons_corrected": len(comparisons),
            "reading": c["reading"] if ok or c["reading"] != "improvement_for_review" else "inconclusive",
        }
        for c, ok in zip(comparisons, keep, strict=True)
    ]

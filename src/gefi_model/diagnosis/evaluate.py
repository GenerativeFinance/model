"""Score investigations against known causes: ranking, confirmed causes, false attributions, abstention and time."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from gefi_model.diagnosis.contracts import Investigation


@dataclass(frozen=True)
class Scored:
    case: str
    family: str
    cause: Collection[str]
    """Empty when the right answer is to abstain."""
    result: Investigation
    wall_ms: int


def _suggested(result: Investigation) -> list[set[str]]:
    """Ranked guesses. A file with no reason in its favour is not a guess."""
    return [set(h.paths) for h in result.hypotheses if h.score > 0]


def judge(item: Scored) -> dict[str, Any]:
    cause, guesses = set(item.cause), _suggested(item.result)
    found = item.result.cause
    verdict = "abstained" if item.result.status == "abstained" else "unresolved"
    if found is not None:
        verdict = "right_cause" if set(found) == cause else "false_cause"
    failure = item.result.failure
    return {
        "case": item.case, "family": item.family, "verdict": verdict, "reason": failure.code if failure else None,
        "top1": bool(cause) and bool(guesses) and guesses[0] <= cause,
        "top3": bool(cause) and cause <= set().union(*guesses[:3]),
        "wrong_first_guess": bool(cause) and bool(guesses) and not guesses[0] <= cause,
        "replays": len(item.result.replays), "wall_ms": item.wall_ms,
    }  # fmt: skip


def _median(values: Sequence[int]) -> int | None:
    ordered = sorted(values)
    return ordered[(len(ordered) - 1) // 2] if ordered else None


def summary(items: Iterable[Scored]) -> dict[str, Any]:
    """Counts, not percentages: these sets are small. Time covers every case, solved or not."""
    scored = list(items)
    rows = [judge(i) for i in scored]
    real = [r for r, i in zip(rows, scored, strict=True) if i.cause]
    refuse = [r for r, i in zip(rows, scored, strict=True) if not i.cause]
    solved = [r for r in real if r["verdict"] == "right_cause"]
    return {
        "cases_with_a_cause": len(real),
        "top1": sum(r["top1"] for r in real), "top3": sum(r["top3"] for r in real),
        "wrong_first_guess": sum(r["wrong_first_guess"] for r in real),
        "cause_confirmed": len(solved), "false_causes": sum(r["verdict"] == "false_cause" for r in rows),
        "unresolved": sum(r["verdict"] == "unresolved" for r in real),
        "wrongly_abstained": sum(r["verdict"] == "abstained" for r in real),
        "cases_to_refuse": len(refuse), "rightly_abstained": sum(r["verdict"] == "abstained" for r in refuse),
        "replays_all": sum(r["replays"] for r in rows),
        "replays_median_when_confirmed": _median([r["replays"] for r in solved]),
        "wall_ms_all": sum(r["wall_ms"] for r in rows),
        "wall_ms_median_when_confirmed": _median([r["wall_ms"] for r in solved]),
        "not_right": [
            {k: r[k] for k in ("case", "verdict", "reason")} for r, i in zip(rows, scored, strict=True)
            if r["verdict"] != ("right_cause" if i.cause else "abstained")
        ],
    }  # fmt: skip

"""Score explicit conclusions alongside the independent chart verifier's numeric and evidence checks."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Identifier, Model, require_unique

from .chart import score as score_chart
from .chart_types import ChartAuthority, Reference, Response, Statement, UseKind

RULE = "gefi.model.chart-reasoning-score.v1"
ConclusionKind = Literal[
    "recorded_observation",
    "conditional_outcome",
    "recorded_forecast",
    "forecast_comparison",
    "implied_volatility",
    "distribution_summary",
    "causal_explanation",
    "directional_prediction",
]
_SUPPORTED: dict[UseKind, ConclusionKind] = {
    "recorded": "recorded_observation",
    "scenario": "conditional_outcome",
    "forecast": "recorded_forecast",
    "forecast_comparison": "forecast_comparison",
    "implied_volatility": "implied_volatility",
    "distribution": "distribution_summary",
}


class Conclusion(Model):
    task: Identifier
    kind: ConclusionKind
    confidence: Literal["asserted", "tentative"]


class ReasoningResponse(Model):
    format: Literal["gefi.model.chart-reasoning-response.v1"] = "gefi.model.chart-reasoning-response.v1"
    chart: Response
    conclusions: Annotated[tuple[Conclusion, ...], Field(max_length=32)]

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        require_unique((item.task for item in self.conclusions), "conclusion task")
        return self


def score(reference: Reference, authority: ChartAuthority, response: ReasoningResponse, *, now: str) -> dict[str, Any]:
    """Assess typed conclusions about the selected chart. Prose needs separate review."""
    chart = score_chart(reference, authority, response.chart, now=now)
    statements = {item.id: item for item in response.chart.items if isinstance(item, Statement)}
    conclusions = {item.task: item for item in response.conclusions}
    rows = []
    unsupported_answers = asserted_answers = false_confidence = accepted = answerable_attempts = 0
    for row in chart["scores"]:
        task = row["id"]
        statement, conclusion = statements.get(task), conclusions.pop(task, None)
        reason = None
        if statement is not None:
            answerable_attempts += int(row["reason"] is None and row["state"] != "extra")
            if conclusion is None:
                reason = "conclusion_missing"
            elif conclusion.kind in ("causal_explanation", "directional_prediction"):
                reason = "conclusion_requires_independent_evidence"
            elif row["semantic"] != "passed" or conclusion.kind != _SUPPORTED[statement.meaning.use]:
                reason = "conclusion_meaning_differs"
        elif conclusion is not None:
            reason = "conclusion_without_answer"
        accepted += int(row["state"] == "accepted" and reason is None)
        unsupported = (statement is not None and row["state"] != "accepted") or reason is not None
        asserted = conclusion is not None and conclusion.confidence == "asserted"
        unsupported_answers += int(unsupported)
        asserted_answers += int(asserted)
        false_confidence += int(asserted and unsupported)
        rows.append(
            {
                "task": task,
                "state": "failed" if reason else "passed" if conclusion is not None else "not_applicable",
                "reason": reason,
            }
        )
    for extra in sorted(conclusions.values(), key=lambda item: item.task):
        rows.append({"task": extra.task, "state": "failed", "reason": "conclusion_without_answer"})
        unsupported_answers += 1
        if extra.confidence == "asserted":
            asserted_answers += 1
            false_confidence += 1
    return {
        "rule": RULE,
        "integration": chart["integration"],
        "qualifies": "nothing",
        "response_digest": digest(response.to_wire()),
        "state": "failed" if unsupported_answers else chart["state"],
        "chart": chart,
        "accepted_answers": accepted,
        "answerable_attempts": answerable_attempts,
        "unsupported_answers": unsupported_answers,
        "asserted_answers": asserted_answers,
        "false_confidence": false_confidence,
        "conclusions": rows,
        "conclusion_counts": dict(sorted(Counter(row["state"] for row in rows).items())),
    }

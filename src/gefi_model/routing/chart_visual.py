"""Choose a read-only chart evidence path before any calculation is proposed."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from gefi_model.adapters.inference.chart_image.analysis import Visual
from gefi_model.adapters.inference.chart_image.records import Question
from gefi_model.routing import intent
from gefi_model.routing.chart_language import CONDITION, FORECAST, NEGATION, SENSITIVE
from gefi_model.routing.figures import readable

_METADATA = re.compile(r"\b(?:axes|axis|labels?|legend|logarithmic|log scale|reversed|truncated|chart type)\b")
_ESTIMATE = re.compile(r"\b(?:estimat\w*|approximat\w*|roughly|about how (?:much|many)|ballpark)\b")
_EXACT = re.compile(
    r"\b(?:exact|precise|precision|precisely|authoritative|calculate|compute|percentage change|spread|difference)\b"
)
_EXPLAIN = re.compile(r"\b(?:why|explain|economic (?:context|drivers?))\b")
_MULTIPLE = re.compile(r"\b(?:between|from|through|then|across|compar\w*|all rows|over time|since|and)\b|;")
_VALUE = re.compile(r"\b(?:value|price|yield|cash|balance|rate|points?|open|close|high|low|bar|how (?:much|many))\b")
_POSITION = re.compile(r"\b(?:at|for|on)\s+(.+?)(?=\s+in\b|[?!]|$)")
_CONVERSION = re.compile(r"\b(?:jpy|usd|gbp|eur|cad|aud|chf|cny|percent|bp|bps|ratio)\b|[%$€£¥]")
_PERIOD = re.compile(r"\b(\d{1,3})[ -]*(months?|years?|days?|m|y|d)\b")
_FIELD = re.compile(r"\b(?:high|low|open|close)\b")
_AXES = {
    "date": re.compile(r"\b(?:date|time|calendar|quarter|daily|monthly)\b"),
    "maturity": re.compile(r"\b(?:maturity|tenor|months to maturity)\b"),
    "scenario": re.compile(r"\b(?:scenario|category|hypothetical)\b"),
}
_IMAGE_WORDS = frozenset(
    """a an approx chart displayed for give graph how in is its much of on please plotted point read selected
    series show the this value was what would you""".split()  # noqa: SIM905
)


@dataclass(frozen=True)
class VisualRoute:
    basis: Literal["visual_metadata", "visual_interval", "structured_chart", "clarify", "abstain"]
    reason: str | None = None


def plan_image(
    text: str, *, visual: Visual, selection: Question | None = None, structured_available: bool = False
) -> VisualRoute:
    """Use a host-selected image and cell. A structured route still requires its own grants and evidence."""
    if len(text) > 1024:
        return VisualRoute("abstain", "chart_request_unsupported")
    question = readable(text).casefold()
    if SENSITIVE.search(question) or intent.asks_for_an_act(question) or intent.has_mixed_script_token(question):
        return VisualRoute("abstain", "chart_request_unsupported")
    # “What will happen?” must not use a historical mark as forecast evidence.
    if FORECAST.search(question) or re.search(r"\b(?:will|odds|likely|expected|probability)\b", question):
        return VisualRoute("abstain", "chart_forecast_unqualified")
    if CONDITION.search(question) or NEGATION.search(question):
        return VisualRoute("clarify", "chart_constraint_unrecognized")
    estimate, exact, explain = (bool(rule.search(question)) for rule in (_ESTIMATE, _EXACT, _EXPLAIN))
    metadata = bool(_METADATA.search(question))
    if (estimate and (exact or explain or metadata)) or re.search(r"\bthen\b|;", question):
        return VisualRoute("clarify", "chart_intent_ambiguous")
    if metadata and not exact and not explain and not _POSITION.search(question):
        return VisualRoute("visual_metadata")
    if exact or explain or (not estimate and _VALUE.search(question)):
        return (
            VisualRoute("structured_chart")
            if structured_available
            else VisualRoute("abstain", "chart_table_unavailable")
        )
    if not estimate or not _VALUE.search(question):
        return VisualRoute("clarify", "chart_intent_unrecognized")
    if _MULTIPLE.search(question):
        return VisualRoute("clarify", "chart_period_unresolved")
    if visual.problems:
        return VisualRoute("abstain", visual.problems[0])
    if selection is None:
        return VisualRoute("clarify", "chart_operands_unresolved")
    panel = next((p for p in visual.layout.panels if p.id == selection.panel), None)
    if panel is None:
        return VisualRoute("clarify", "chart_series_unresolved")
    legends = tuple(legend for legend in panel.legends if legend.series == selection.series)
    if len(legends) != 1:
        return VisualRoute("clarify", "chart_series_unresolved")
    if panel.x_axis is None or sum(tick.text == selection.row for tick in panel.x_axis.ticks) != 1:
        return VisualRoute("clarify", "chart_period_unresolved")
    observed_axis = (panel.x_axis.title or "").casefold()
    if any(rule.search(question) and name != observed_axis for name, rule in _AXES.items()):
        return VisualRoute("clarify", "chart_axis_differs")
    stated = _POSITION.search(question)
    if stated and _period(stated[1].strip(" .\"'")) != _period(selection.row.casefold()):
        return VisualRoute("clarify", "chart_period_unresolved")
    axis = next((axis for axis in panel.y_axes if axis.id == legends[0].axis), None)
    unit = (axis.unit or "").casefold() if axis else ""
    if any({"bps": "bp", "%": "percent"}.get(label, label) != unit for label in _CONVERSION.findall(question)):
        return VisualRoute("clarify", "chart_unit_differs")
    residue = _POSITION.sub(" ", question)
    for selected_label in (legends[0].label, axis.title if axis else None):
        if selected_label:
            residue = re.sub(rf"(?<!\w){re.escape(selected_label.casefold())}(?!\w)", " ", residue)
    fields = set(_FIELD.findall(residue))
    if fields and fields != {selection.field}:
        return VisualRoute("clarify", "chart_operands_unresolved")
    residue = _FIELD.sub(" ", residue)
    residue = _CONVERSION.sub(" ", _ESTIMATE.sub(" ", residue))
    words = set(re.findall(r"[a-z]+", residue))
    if words - _IMAGE_WORDS or re.search(r"\d|[+*=<>]", residue):
        return VisualRoute("clarify", "chart_constraint_unrecognized")
    return VisualRoute("visual_interval")


def _period(text: str) -> str:
    return _PERIOD.sub(lambda found: f"{found[1]}{found[2][0]}", text)

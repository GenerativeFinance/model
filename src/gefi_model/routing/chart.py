"""Plan bounded read-only chart work over trusted selections and exact source evidence (#259)."""

from __future__ import annotations

import re
from collections import defaultdict

from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.canonical import digest
from gefi_model.contracts.chart import ChartCell
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.routing import intent
from gefi_model.routing.chart_language import CLAUSES, CONDITION, FORECAST, NEGATION, SENSITIVE, UNSUPPORTED, classify
from gefi_model.routing.chart_selection import Clarify, Selection, check_units, parse
from gefi_model.routing.chart_types import (
    MAX_STEPS,
    ChartIntent,
    ChartRoute,
    ChartRouteAuthority,
    ChartStep,
    Limitation,
    Operation,
    PlannedSeries,
    Port,
    RouteReference,
)
from gefi_model.routing.figures import readable
from gefi_model.routing.finance import Grants

_FORECAST_QUESTION = re.compile(r"\b(?:will|shall|expected|probability|chance|odds|likely|predictive)\b")
_OTHER_SELECTION = re.compile(
    r"\b(?:another|different|other|second|third|first|last|next)\s+(?:chart|view|model|series|company|dataset)\b"
)
_MIXED_SCOPE = re.compile(r"\b(?:team|project|tenant|company|dataset|branch)\s+(?:id|named|called)\b")
_FUTURE_DATA = {"scenario", "forecast"}
_WINDOW_SCANS = {
    "describe",
    "select_view",
    "minimum",
    "maximum",
    "turning_points",
    "economic_context",
}
_PAIR = {"difference", "percent_change", "spread_bp", "compare", "slope", "curve_inversion"}
_META = {"select_view", "describe"}
_CLARIFICATIONS = {
    "chart_intent_ambiguous": "Which chart operation should I plan?",
    "chart_intent_unrecognized": "What would you like to find in this chart?",
    "chart_constraint_unrecognized": "Which chart value, operation or constraint did you intend?",
    "chart_series_unresolved": "Which visible series should I use?",
    "chart_series_unavailable": "Which series in the current selection should I use?",
    "chart_operands_unresolved": "Which two chart observations should I compare, and in what order?",
    "chart_period_unresolved": "Which recorded period or axis position should I use?",
    "chart_axis_differs": "Do you mean the chart's displayed axis, or a different chart?",
    "chart_axis_unit_unresolved": "Which tenor in the chart's displayed unit should I use?",
    "chart_currency_unresolved": "Which currency do you mean?",
    "chart_unit_unresolved": "Which documented unit applies to the selected series?",
    "chart_unit_differs": "Can I use the recorded chart unit?",
    "chart_units_incomparable": "Which series with comparable units should I use?",
    "chart_model_differs": "Which model's chart should I use?",
    "chart_model_version_differs": "Which pinned model version should I use?",
    "chart_view_differs": "Which selected chart did you mean?",
    "chart_scenario_unresolved": "Which recorded scenario and observation should I use?",
    "chart_baseline_unresolved": "Which two recorded periods or tenors define the change?",
    "chart_negation_unresolved": "Which chart operation should I do, and what should it include?",
}
Cells = dict[tuple[int, str], tuple[str, ...]]


class _Refuse(Exception):
    """The stable reason for returning a proposal-free abstention."""


def route(reference: RouteReference, authority: ChartRouteAuthority, grants: Grants, *, now: str) -> ChartRoute:
    """Propose bounded chart steps or ask back. No tools or model inference run here."""
    question = reference.question
    intents: list[ChartIntent] = []

    def result(state: str, reason: str | None = None, steps: tuple[ChartStep, ...] = (), cells: int = 0) -> ChartRoute:
        return ChartRoute.model_validate(
            {
                "question_digest": question.digest(),
                "scope": question.scope,
                "view_id": question.view.id,
                "view_digest": question.view.digest,
                "evidence_digest": authority.evidence_digest if state == "proposed" else None,
                "authority_digest": digest(authority.to_wire()) if state == "proposed" else None,
                "integration": question.scope.integration,
                "state": state,
                "intents": tuple(intents),
                "reason": reason,
                "clarification": _CLARIFICATIONS.get(reason or "", "Which part of the selected chart do you mean?")
                if state == "clarify"
                else None,
                "steps": steps,
                "checked_at": now,
                "expires_at": authority.expires_at,
                "calls": len(steps),
                "cells": cells,
            }
        )

    # The host clock is required. An invalid clock cannot be represented in a proposal or refusal record.
    try:
        if format_timestamp(parse_timestamp(now)) != now:
            raise ValueError
    except ValueError:
        raise Refusal("chart_clock_invalid") from None
    try:
        _bound(reference, authority, grants, now)
        text = readable(question.question).lower()
        if intent.has_mixed_script_token(text):
            raise Clarify("chart_constraint_unrecognized")
        if SENSITIVE.search(text) or intent.asks_for_an_act(text) or _MIXED_SCOPE.search(text):
            raise _Refuse("chart_request_unsupported")
        if question.intent == "forecast" or FORECAST.search(text) or _FORECAST_QUESTION.search(text):
            intents.append("forecast")
            raise _Refuse("chart_forecast_unqualified")
        if UNSUPPORTED.search(text) or intent.non_financial_goal(text):
            raise _Refuse("chart_request_unsupported")
        if NEGATION.search(text):
            raise Clarify("chart_negation_unresolved")
        if CONDITION.search(text):
            intents.append("scenario")
            raise _Refuse("chart_scenario_assumption_unbound")
        if _OTHER_SELECTION.search(text):
            raise Clarify("chart_view_differs")
        clauses = CLAUSES.split(text)
        if len(clauses) > authority.budget.calls or len(clauses) > MAX_STEPS:
            raise _Refuse("chart_call_budget_exceeded")
        evidences = _locations(reference)
        steps: list[ChartStep] = []
        spent = 0
        for clause in clauses:
            selected = parse(clause, question, reference.view)
            operation, meaning, reason = classify(selected.text)
            if meaning is not None:
                intents.append(meaning)
            if operation is None or meaning is None:
                raise Clarify(reason)
            if operation not in authority.permitted or not _operation_allowed(reference, operation, grants):
                raise _Refuse("chart_operation_not_permitted")
            step, read = _step(reference, selected, operation, meaning, evidences, authority.budget.cells - spent)
            spent += read
            steps.append(step)
        return result("proposed", steps=tuple(steps), cells=spent)
    except _Refuse as error:
        return result("abstained", str(error))
    except Clarify as error:
        return result("clarify", str(error))


def _bound(reference: RouteReference, authority: ChartRouteAuthority, grants: Grants, now: str) -> None:
    question, view, evidence = reference.question, reference.view, reference.evidence
    if not question.scope == view.scope == evidence.scope == authority.scope:
        raise _Refuse("chart_scope_denied")
    if question.scope.as_of > now or authority.expires_at <= now:
        raise _Refuse("chart_authority_unavailable")
    sha = view.digest()
    if (
        question.view.id != view.view_id
        or not question.view.digest == sha == evidence.view_digest == authority.view_digest
        or authority.evidence_digest != evidence.digest()
        or authority.question_digest != question.digest()
    ):
        raise _Refuse("chart_reference_changed")
    scope = question.scope
    try:
        allowed = grants.dataset(scope.tenant, scope.principal, scope.dataset.id) is True
    except Exception:  # noqa: BLE001 - a policy resolver cannot grant permission by failing
        allowed = False
    if not allowed:
        raise _Refuse("chart_scope_denied")
    visible = {item.id.casefold(): item.id for item in view.series if item.visible}
    if not (view.row_range.start <= question.rows.start < question.rows.stop <= view.row_range.stop):
        raise _Refuse("chart_selection_invalid")
    if any(visible.get(key.casefold()) != key for key in question.series):
        raise _Refuse("chart_selection_invalid")
    if len({item.id.casefold() for item in view.series}) != len(view.series):
        raise Clarify("chart_series_unresolved")


def _operation_allowed(reference: RouteReference, operation: Operation, grants: Grants) -> bool:
    scope = reference.question.scope
    try:
        return grants.operation(scope.tenant, scope.principal, f"chart_{operation}") is True
    except Exception:  # noqa: BLE001 - an unavailable resolver is not authority
        return False


def _locations(reference: RouteReference) -> Cells:
    sources = {item.id: item for item in reference.view.sources}
    series = {item.id for item in reference.view.series}
    table: dict[tuple[int, str], set[str]] = defaultdict(set)
    bounds = reference.view.row_range
    for entry in reference.evidence.records:
        if entry.source != sources.get(entry.source.id):
            raise _Refuse("chart_evidence_changed")
        keys = {cell.key() for cell in entry.cells}
        if len(keys) != len(entry.cells) or any(
            row < bounds.start or row >= bounds.stop or key not in series for row, key in keys
        ):
            raise _Refuse("chart_evidence_changed")
        if entry.known_at <= reference.question.scope.as_of:
            for key in keys:
                table[key].add(entry.id)
    return {key: tuple(sorted(ids)) for key, ids in table.items()}


def _operands(reference: RouteReference, selection: Selection, operation: Operation) -> tuple[ChartCell, ...]:
    rows, series = selection.rows, selection.series
    if operation in ("observation", "scenario_observation"):
        if len(series) != 1 or rows.stop - rows.start != 1:
            raise Clarify("chart_period_unresolved" if len(series) == 1 else "chart_series_unresolved")
        return (ChartCell(row=rows.start, series=series[0].id),)
    if operation not in _PAIR:
        return ()
    if len(series) == 2 and rows.stop - rows.start == 1 and operation in ("compare", "difference", "spread_bp"):
        cells = tuple(ChartCell(row=rows.start, series=item.id) for item in series)
    elif len(series) == 1:
        cells = _row_operands(reference, selection, operation)
    else:
        raise Clarify("chart_operands_unresolved")
    if operation == "difference":
        if re.search(r"\bsubtract\b", selection.text):
            if not re.search(r"\bfrom\b", selection.text) or re.search(r"\bminus\b", selection.text):
                raise Clarify("chart_operands_unresolved")
            return cells[::-1]
        if re.search(r"\bhow much lower\b", selection.text):
            return cells[::-1]
    return cells


def _row_operands(reference: RouteReference, selection: Selection, operation: Operation) -> tuple[ChartCell, ...]:
    rows, coordinates = selection.rows, selection.coordinates
    if len(coordinates) == 2 and coordinates[0] != coordinates[1]:
        a, b = coordinates
    elif (
        not selection.positions
        and rows.stop - rows.start >= 2
        and operation in ("slope", "curve_inversion", "percent_change")
    ):
        a, b = rows.start, rows.stop - 1
    else:
        raise Clarify("chart_operands_unresolved")
    if operation in ("slope", "curve_inversion", "percent_change") and a >= b:
        raise Clarify("chart_operands_unresolved")
    signed_change = re.search(r"\bchange\b", selection.text) or (
        "from" in selection.text.split() and "to" in selection.text.split() and "subtract" not in selection.text
    )
    if operation == "difference" and signed_change:
        # The deterministic difference port's convention is minuend minus subtrahend.
        if reference.view.axis.kind == "category":
            raise Clarify("chart_axis_differs")
        if a >= b:
            raise Clarify("chart_operands_unresolved")
        a, b = b, a
    key = selection.series[0].id
    return (ChartCell(row=a, series=key), ChartCell(row=b, series=key))


def _step(
    reference: RouteReference,
    selection: Selection,
    operation: Operation,
    meaning: ChartIntent,
    evidences: Cells,
    remaining_cells: int,
) -> tuple[ChartStep, int]:
    axis = reference.view.axis
    roles: set[str] = {item.role for item in selection.series}
    if "forecast" in roles:
        raise _Refuse("chart_forecast_unqualified")
    if operation == "economic_context" and (len(selection.series) != 1 or len(selection.coordinates) != 2):
        raise Clarify("chart_baseline_unresolved")
    if "scenario" in roles and operation not in ("scenario_observation", "describe", "select_view"):
        raise Clarify("chart_scenario_unresolved")
    if operation == "scenario_observation" and roles != {"scenario"}:
        raise Clarify("chart_scenario_unresolved")
    if re.search(r"\b(?:actuals?|observed)\b", selection.text) and roles != {"actual"}:
        raise Clarify("chart_series_unresolved")
    if operation == "curve_inversion" and (axis.kind != "maturity" or roles != {"actual"}):
        raise Clarify("chart_axis_differs")
    if operation == "percent_change" and axis.kind != "date":
        raise Clarify("chart_axis_differs")
    if operation in ("slope", "turning_points") and axis.kind not in ("date", "maturity"):
        raise Clarify("chart_axis_differs")
    if operation == "turning_points" and selection.rows.stop - selection.rows.start < 3:
        raise Clarify("chart_period_unresolved")
    if operation in ("minimum", "maximum", "turning_points") and len(selection.series) != 1:
        raise Clarify("chart_series_unresolved")
    if (
        operation in _WINDOW_SCANS
        and len(selection.positions) == 2
        and (
            selection.positions[0][-1] >= selection.positions[1][0]
            or not re.search(r"\b(?:between|from|through|to)\b", selection.text)
        )
    ):
        raise Clarify("chart_period_unresolved")
    check_units(selection, operation)
    operands = _operands(reference, selection, operation)
    read = len(operands) or (selection.rows.stop - selection.rows.start) * len(selection.series)
    if read > remaining_cells:
        raise _Refuse("chart_cell_budget_exceeded")
    keys = (
        [(item.row, item.series) for item in operands]
        if operands
        else [(row, item.id) for row in range(selection.rows.start, selection.rows.stop) for item in selection.series]
    )
    ids = _evidence(reference, keys, evidences, operation in _META)
    port, limits = _port(operation, roles)
    unit = axis.unit if axis.kind == "maturity" else "days" if axis.kind == "date" else None
    return ChartStep(
        intent=meaning,
        operation=operation,
        port=port,
        rows=selection.rows,
        series=tuple(
            PlannedSeries(series=item.id, unit=item.unit, role=item.role, scenario=item.scenario)
            for item in selection.series
            if item.unit is not None
        ),
        axis=axis.kind,
        axis_unit=unit,
        operands=operands,
        evidence_ids=ids,
        limitations=limits,
    ), read


def _port(operation: Operation, roles: set[str]) -> tuple[Port, tuple[Limitation, ...]]:
    if operation == "economic_context":
        return "admitted_economic_context", ("selected_view_only", "context_is_not_causation")
    if operation in _META or operation == "scenario_observation":
        return "recorded_chart", (
            ("selected_view_only", "hypothetical_only") if "scenario" in roles else ("selected_view_only",)
        )
    if operation in _PAIR:
        return "deterministic_chart", ("selected_view_only", "endpoint_comparison")
    return "deterministic_chart", ("selected_view_only",)


def _evidence(
    reference: RouteReference, keys: list[tuple[int, str]], allowed: Cells, allow_missing: bool
) -> tuple[str, ...]:
    view = reference.view
    slots = {item.id: (index, item.role) for index, item in enumerate(view.series)}
    evidence: set[str] = set()
    for row, series in keys:
        sources = allowed.get((row, series))
        record = view.rows[row - view.row_range.start]
        col, role = slots[series]
        if (
            not sources
            or (record.values[col] is None and not allow_missing)
            or (
                view.axis.kind == "date"
                and record.axis > reference.question.scope.as_of[:10]
                and role not in _FUTURE_DATA
            )
        ):
            raise _Refuse("chart_evidence_unavailable")
        evidence.update(sources)
    return tuple(sorted(evidence))

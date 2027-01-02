"""Check source binding, row membership, and exact values for a recorded chart view."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from pydantic import ValidationError

from gefi_model.adapters.repo.chart_contract import Column, Level, Series, Statement, View
from gefi_model.adapters.repo.chart_rows import (
    CellTrace,
    ChartError,
    Record,
    Selection,
    axis_key,
    expected_rows,
    follow,
    label_traces,
    number_form,
    order_trace,
    pointer,
    recorded,
    reference,
    selection,
    trace,
)


@dataclass(frozen=True)
class SourceBlob:
    oid: str
    sha256: str | None
    root: Any = None
    problem: str | None = None


@dataclass(frozen=True)
class CheckedView:
    raw: Record
    points: dict[str, tuple[CellTrace, ...]]
    references: dict[str, tuple[CellTrace, ...]]
    reasons: tuple[str, ...]
    sources_unresolved: dict[str, str] | None = None
    presentation: str = "unavailable"


def _unique(items: list[str]) -> None:
    if len(set(items)) != len(items):
        raise ChartError("chart_duplicate_id", "view metadata repeats an identifier")


def _validate_shape(view: View) -> None:
    fields: tuple[Series | Column, ...] = (*view.series, *view.columns)
    quantities: tuple[Series | Column | Level, ...] = (*fields, *view.levels)
    _unique([item.id for item in quantities])
    _unique([src.id for src in view.sources])
    _unique([unit.label for unit in view.units])
    sources = {src.id for src in view.sources}
    used = {item.source for item in view.lists} | {item.source for item in view.levels}
    used.update(item.source for item in view.test.because)
    used.update(s.source for unit in view.units for s in unit.stated)
    used.update(s for s in (view.test.source, view.data.stated.source if view.data.stated else None) if s is not None)
    if sources != used:
        raise ChartError("chart_source_id_mismatch", "view source IDs and references differ")
    labels = {unit.label for unit in view.units}
    if any(field.list >= len(view.lists) for field in fields):
        raise ChartError("chart_list_unknown", "a series or column names a missing list")
    if any(field.unit is not None and field.unit not in labels for field in quantities):
        raise ChartError("chart_unit_unknown", "a quantity names an undeclared unit")
    if view.form == "table":
        if view.series or view.levels or view.unit is not None or not view.columns or view.periods is not None:
            raise ChartError("chart_form_invalid", "table must use columns without a plot axis")
    elif (
        not view.series
        or not any(item.opening for item in view.series)
        or any(item.unit != view.unit for item in quantities if not isinstance(item, Column))
    ):
        raise ChartError("chart_form_invalid", "plot must declare a common axis unit and initially visible series")
    if any(number_form(level.value) is None for level in view.levels):
        raise ChartError("chart_value_invalid", "level must hold an exact quantity")
    if (view.order.field is not None) != (view.order.origin == "field") or (view.order.first is not None) != (
        view.order.origin == "position"
    ):
        raise ChartError("chart_axis_invalid", "axis origin does not match its field or offset")
    if view.order.kind == "name":
        _unique([row.name or row.order for row in view.rows])
        if view.order.repeats is not None or view.form == "line":
            raise ChartError("chart_axis_invalid", "categorical axis cannot claim continuous ordering")
    else:
        keys = [axis_key(view.order.kind, row.order) for row in view.rows]
        if any(a > b for a, b in pairwise(keys)):
            raise ChartError("chart_row_order_invalid", "ordered rows run backwards")
        if (view.order.repeats is not None) != any(a == b for a, b in pairwise(keys)):
            raise ChartError("chart_row_order_invalid", "repeated order labels must be identified")
    if view.form == "line" and len(view.rows) < 2:
        raise ChartError("chart_form_invalid", "line view needs multiple rows")
    gaps = False
    kept: Counter[int] = Counter()
    for row in view.rows:
        if (len(row.at), len(row.values), len(row.cells)) != (len(view.lists), len(view.series), len(view.columns)):
            raise ChartError("chart_row_shape_invalid", "row dimensions differ from the view")
        if all(at is None for at in row.at):
            raise ChartError("chart_row_shape_invalid", "a row has no source positions")
        kept.update(i for i, at in enumerate(row.at) if at is not None)
        cells: tuple[tuple[Series | Column, str | None, str], ...] = (
            *((item, value, item.number) for item, value in zip(view.series, row.values, strict=True)),
            *((item, value, item.value) for item, value in zip(view.columns, row.cells, strict=True)),
        )
        for field, value, form in cells:
            if value is None:
                gaps = True
            elif row.at[field.list] is None or (form != "text" and number_form(value) != form):
                raise ChartError("chart_value_invalid", "non-null value has no position or the wrong form")
    if (view.missing is not None) != gaps:
        raise ChartError("chart_gap_invalid", "null gaps and their description disagree")
    for i, rows in enumerate(view.lists):
        if (
            rows.kept != kept[i]
            or rows.kept > rows.recorded
            or (rows.kept < rows.recorded) != (rows.subset is not None)
        ):
            raise ChartError("chart_list_count_mismatch", "rows do not account for the declared list size or subset")


def _bind(model: str, view: View, files: Record, blobs: dict[str, SourceBlob]) -> tuple[dict[str, Any], dict[str, str]]:
    roots, problems = {}, {}
    for src in view.sources:
        file = files.get(src.id)
        if not isinstance(file, dict) or file.get("path") != src.path:
            problems[src.id] = "source_definition_mismatch"
            continue
        blob = blobs[src.path]
        if blob.problem:
            problems[src.id] = blob.problem
        elif blob.sha256 != src.sha256:
            problems[src.id] = "source_digest_mismatch"
        else:
            try:
                owner = recorded(follow(blob.root, file["names"])[0]) if "names" in file else src.path
                if owner is None or re.search(rf"(?<![a-z])gf-?m{model[4:]}(?![0-9])", owner, re.I) is None:
                    problems[src.id] = "source_model_mismatch"
                else:
                    roots[src.id] = blob.root
            except (ChartError, TypeError):
                problems[src.id] = "source_model_unresolved"
    return roots, problems


def _verify_positions(raw: Record, view: View, definition: Record, roots: dict[str, Any]) -> list[Selection]:
    specs = definition["lists"]
    if len(specs) != len(view.lists):
        raise ChartError("chart_list_definition_mismatch", "declared list count differs from the chart")
    selected = [selection(spec, roots) for spec in specs]
    for spec, item, held in zip(specs, view.lists, selected, strict=True):
        if item.recorded != held.recorded or item.kept != len(held.members) or item.subset != spec.get("subset"):
            raise ChartError("chart_list_count_mismatch", "source selection disagrees with list counts")
        name, _ = reference(spec["rows"])
        if item.source != name or follow(roots[name], item.place)[1] != held.steps:
            raise ChartError("chart_list_pointer_mismatch", "list pointer differs from the declared one")
    expected = expected_rows(definition, selected, view.order.kind)
    if expected != [(row.order, tuple(row.at)) for row in view.rows]:
        raise ChartError("chart_row_position_mismatch", "row order, selection or join differs from the source")
    first = specs[0]["order"]
    origin: tuple[str, str | None, int | None]
    if isinstance(first, str):
        origin = ("field", first, None)
    elif first == {"key": True}:
        origin = ("key", None, None)
    else:
        origin = ("position", None, first["position"])
    if (view.order.origin, view.order.field, view.order.first) != origin:
        raise ChartError("chart_axis_mismatch", "chart axis does not use the declared source order")
    for key in ("label", "kind", "unit", "repeats"):
        if raw["order"].get(key) != definition["order"].get(key):
            raise ChartError("chart_axis_mismatch", "chart axis differs from the source definition")
    return selected


def _field_map(definition: Record, key: str) -> dict[str, Record]:
    fields = definition.get(key, [])
    mapped = {item["id"]: item for item in fields}
    _unique([item["id"] for item in fields])
    return mapped


def _matches_field(item: Record, field: Record, view: View, key: str) -> bool:
    return (
        item["list"] == field.get("list", 0)
        and item["label"] == field["label"]
        and item["role"] == field.get("role", "note")
        and item["unit"] == (None if field.get("text") else field.get("unit", view.unit))
        and (key != "series" or item["opening"] == field.get("opening", True))
        and (key != "columns" or (item["value"] == "text") == field.get("text", False))
    )


def _statement(
    source: str,
    place: str,
    text: str,
    roots: dict[str, Any],
    problems: dict[str, str],
) -> CellTrace:
    if source in problems:
        return CellTrace("unresolved", problems[source])
    try:
        actual, steps = follow(roots[source], place)
        if recorded(actual) == text:
            return CellTrace("verified", source=source, pointer=pointer(steps))
    except ChartError as error:
        return CellTrace("unresolved", error.code)
    return CellTrace("unresolved", "source_value_mismatch")


def _metadata(view: View, definition: Record, model: Record, roots: dict[str, Any]) -> None:
    def require(matches: bool, label: str) -> None:
        if not matches:
            raise ChartError("chart_metadata_mismatch", f"{label} differs from the chart manifest")

    def statements(items: list[Statement], refs: object, label: str) -> None:
        if not isinstance(refs, list):
            raise ChartError("chart_definition_unresolved", f"{label} has no list of source references")
        require(len(items) == len(refs), label)
        for item, ref in zip(items, refs, strict=True):
            if not isinstance(ref, str):
                raise ChartError("chart_definition_unresolved", f"{label} has no source reference")
            source, place = reference(ref)
            require(item.source == source, label)
            if source in roots:
                require(follow(roots[source], place)[1] == follow(roots[source], item.place)[1], label)

    for label, recorded_value in (
        ("title", view.title), ("shows", view.shows), ("doesNotShow", view.doesNotShow),
        ("missing", view.missing), ("periods", view.periods.model_dump() if view.periods else None),
    ):  # fmt: skip
        require(recorded_value == definition.get(label), label)
    levels = _field_map(definition, "levels")
    require(list(levels) == [level.id for level in view.levels], "levels")
    for level in view.levels:
        expected = levels[level.id]
        require(level.label == expected["label"] and level.unit == expected.get("unit", view.unit), "level")

    units = model["units"] | definition.get("units", {})
    quantities: tuple[Series | Column | Level, ...] = (*view.levels, *view.series, *view.columns)
    used = {item.unit for item in quantities if item.unit is not None}
    if view.unit is not None:
        used.add(view.unit)
    require(used == {unit.label for unit in view.units}, "units")
    for unit in view.units:
        require(unit.label in units, "unit")
        statements(unit.stated, units[unit.label], "unit sources")

    test = definition.get("test", model["test"])
    data = definition.get("data", model["data"])
    if not isinstance(test, dict) or not isinstance(data, dict):
        raise ChartError("chart_definition_unresolved", "test and data metadata must have manifest definitions")
    require(view.test.name == test["name"] and view.test.note == test.get("note"), "test description")
    statements(view.test.because, test.get("because", []), "test reasons")
    require(view.data.label == data["label"], "data description")
    statements(
        [view.data.stated] if view.data.stated else [],
        [] if data["stated"] is None else [data["stated"]],
        "data source",
    )


def _checks(
    view: View, definition: Record, default_test: Record, roots: dict[str, Any], problems: dict[str, str]
) -> dict[str, tuple[CellTrace, ...]]:
    units = [s for u in view.units for s in u.stated]
    data = [view.data.stated] if view.data.stated else []
    output = {
        label: tuple(_statement(s.source, s.place, s.text, roots, problems) for s in statements)
        for label, statements in (("unit", units), ("test_reason", view.test.because), ("data", data))
    }
    levels = _field_map(definition, "levels")
    output["level"] = tuple(_level(item, levels.get(item.id), roots, problems) for item in view.levels)
    test = definition.get("test", default_test)
    if not isinstance(test, dict):
        raise ChartError("chart_test_definition_invalid", "test definition must be an object")
    outcome = _trial(view, test.get("outcome"), roots, problems)
    if outcome is not None:
        output["test_outcome"] = (outcome,)
    return output


def _trial(view: View, expected: object, roots: dict[str, Any], problems: dict[str, str]) -> CellTrace | None:
    test = view.test
    sources = (test.source, test.place, test.recorded)
    declared_outcome = (
        test.recorded if test.recorded in {"not_run", "blocked", "failed", "passed", "inconclusive"} else None
    )
    if declared_outcome != test.outcome or (any(s is None for s in sources) and any(s is not None for s in sources)):
        return CellTrace("unresolved", "chart_test_outcome_mismatch")
    if expected is None and all(s is None for s in sources):
        return None
    if not isinstance(expected, str) or test.source is None or test.place is None or test.recorded is None:
        return CellTrace("unresolved", "chart_test_reference_unbound")
    name, place = reference(expected)
    if name != test.source:
        return CellTrace("unresolved", "chart_test_reference_unbound")
    declared = _statement(name, place, test.recorded, roots, problems)
    reported = _statement(name, test.place, test.recorded, roots, problems)
    return reported if reported == declared else CellTrace("unresolved", "chart_test_reference_unbound")


def _level(level: Level, definition: Record | None, roots: dict[str, Any], problems: dict[str, str]) -> CellTrace:
    if level.source in problems:
        return CellTrace("unresolved", problems[level.source])
    if not definition or not isinstance(definition.get("value"), str):
        return CellTrace("unresolved", "source_level_definition_mismatch")
    try:
        name, place = reference(definition["value"])
        if name != level.source or follow(roots[name], place)[1] != follow(roots[name], level.place)[1]:
            return CellTrace("unresolved", "source_level_definition_mismatch")
    except (ChartError, KeyError):
        return CellTrace("unresolved", "source_level_definition_mismatch")
    return _statement(level.source, level.place, level.value, roots, problems)


def _presentation(view: View, definition: Record, spec: Record, roots: dict[str, Any], strict: bool) -> str:
    if strict or {"units", "test", "data"} & spec.keys():
        _metadata(view, definition, spec, roots)
        return "manifest_bound"
    # Compact projections can establish quantities and axes. They carry no presentation evidence.
    if (
        view.levels or view.periods or view.data.stated or view.test.recorded or view.test.because
        or view.test.outcome or view.test.source or view.test.place
        or any(unit.stated for unit in view.units)
    ):  # fmt: skip
        raise ChartError("chart_metadata_mismatch", "a compact manifest cannot bind these presentation claims")
    return "unattested"


def check_view(
    model: str, raw: Record, definition: Record, spec: Record, blobs: dict[str, SourceBlob], *, strict: bool
) -> CheckedView:
    try:
        view = View.model_validate(raw)
        _validate_shape(view)
    except ValidationError:
        return CheckedView(raw, {}, {}, ("chart_view_invalid",))
    except ChartError as error:
        return CheckedView(raw, {}, {}, (error.code,))

    roots, problems = _bind(model, view, spec["files"], blobs)
    refs: dict[str, tuple[CellTrace, ...]] = {}
    tracks: dict[str, tuple[CellTrace, ...]] = {}
    try:
        presentation = _presentation(view, definition, spec, roots, strict)
        refs = _checks(view, definition, spec.get("test", {}), roots, problems)
        unverified = {
            item.reason or "chart_metadata_unresolved"
            for group in (refs["unit"], refs["data"])
            for item in group
            if item.state == "unresolved"
        }
        if unverified:
            return CheckedView(raw, {}, refs, tuple(sorted(unverified | set(problems.values()))), problems)
        if raw["form"] != definition["form"] or raw["unit"] != definition.get("unit"):
            raise ChartError("chart_view_definition_mismatch", "view form or unit differs from definition")
        names = {reference(item["rows"])[0] for item in definition["lists"]}
        if names - roots.keys():
            raise ChartError("chart_source_unavailable", "one or more row sources could not be verified")
        selected = _verify_positions(raw, view, definition, roots)
        refs["order"] = tuple(order_trace(roots, selected, definition["lists"], row.at) for row in view.rows)
        labels = label_traces(roots, selected, definition["order"].get("names"), raw["rows"])
        if labels:
            refs["row_label"] = labels
        for key, values in (("series", "values"), ("columns", "cells")):
            fields = _field_map(definition, key)
            if list(fields) != [item["id"] for item in raw[key]]:
                raise ChartError("chart_field_definition_mismatch", "expected fields differ from the chart")
            for column, item in enumerate(raw[key]):
                field = fields[item["id"]]
                if not _matches_field(item, field, view, key):
                    raise ChartError("chart_field_definition_mismatch", "series or column differs from the definition")
                part = selected[item["list"]]
                tracks[item["id"]] = tuple(
                    trace(roots, part, row["at"][item["list"]], item, field, row[values][column]) for row in raw["rows"]
                )
    except (KeyError, TypeError, IndexError, ValueError):
        return CheckedView(raw, {}, refs, tuple(sorted({"chart_definition_unresolved", *problems.values()})), problems)
    except ChartError as error:
        return CheckedView(raw, {}, refs, tuple(sorted({error.code, *problems.values()})), problems)
    reasons = {p.reason for group in (*tracks.values(), *refs.values()) for p in group if p.state == "unresolved"}
    return CheckedView(
        raw,
        tracks,
        refs,
        tuple(sorted(set(problems.values()) | {r for r in reasons if r is not None})),
        problems,
        presentation,
    )

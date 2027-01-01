"""Verify recorded chart row selections against pinned source documents."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from typing import Any

from gefi_model.errors import GefiModelError

Position = int | str
Record = dict[str, Any]
_STEP = re.compile(r'(?:^|\.)([A-Za-z_]\w*)|\[([0-9]+)\]|\[("(?:[^"\\]|\\.)*")\]|\[([A-Za-z_]\w*)=([^\]]+)\]', re.ASCII)
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,4})?")
_FRACTION = re.compile(r"-?(?:0|[1-9][0-9]*)/[1-9][0-9]*")
_LABEL_FIELD = re.compile(r"\{([^}]+)\}")
_MISSING = object()


class ChartError(GefiModelError):
    """Chart metadata or source evidence cannot support an indexed result."""


@dataclass(frozen=True, slots=True)
class Digits:
    text: str


@dataclass(frozen=True)
class Selection:
    index: str
    steps: tuple[Position, ...]
    recorded: int
    members: tuple[tuple[Position, Any], ...]


def number_form(text: str) -> str | None:
    if len(text) > 1024:
        return None
    if _DECIMAL.fullmatch(text):
        return "decimal"
    return "fraction" if _FRACTION.fullmatch(text) else None


def recorded(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Digits):
        return value.text
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict) and {"numerator", "denominator"} <= value.keys():
        top, bottom = recorded(value["numerator"]), recorded(value["denominator"])
        return None if top is None or bottom is None else f"{top}/{bottom}"
    raise ChartError("chart_source_value_invalid", "expected a recorded scalar or fraction")


def load(raw: bytes, *, exact: bool = False) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> Record:
        out: Record = {}
        for key, value in pairs:
            if key in out:
                raise ChartError("chart_duplicate_key", "duplicate key in chart input")
            out[key] = value
        return out

    def reject(_: str) -> Any:
        raise ChartError("chart_number_invalid", "unexpected JSON number in chart input")

    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_int=Digits if exact else int,
            parse_float=Digits if exact else reject,
            parse_constant=reject,
        )
    except (ValueError, RecursionError):
        raise ChartError("chart_json_invalid", "invalid chart JSON") from None


@lru_cache(maxsize=4096)
def _steps(place: str) -> tuple[Position | tuple[str, str], ...]:
    if len(place) > 4096:
        raise ChartError("chart_pointer_invalid", "oversized source pointer")
    steps: list[Position | tuple[str, str]] = []
    end = 0
    while end < len(place):
        match = _STEP.match(place, end)
        if match is None:
            raise ChartError("chart_pointer_invalid", "unrecognized source pointer")
        name, index, quoted, field, wanted = match.groups()
        if field is not None:
            steps.append((field, wanted))
        elif index is not None:
            if len(index) > 10:
                raise ChartError("chart_pointer_invalid", "oversized row position")
            steps.append(int(index))
        else:
            steps.append(name if name is not None else json.loads(quoted))
        end = match.end()
    return tuple(steps)


def follow(node: Any, place: str) -> tuple[Any, tuple[Position, ...]]:
    resolved: list[Position] = []
    for step in _steps(place):
        if node is None:
            break
        if isinstance(step, tuple):
            if not isinstance(node, list):
                return _MISSING, tuple(resolved)
            field, wanted = step
            choices = [
                i
                for i, row in enumerate(node)
                if isinstance(row, dict) and field in row and recorded(row[field]) == wanted
            ]
            if len(choices) > 1:
                raise ChartError("chart_pointer_ambiguous", "selector matches multiple source rows")
            if not choices:
                return _MISSING, tuple(resolved)
            step = choices[0]
        if isinstance(step, int):
            if not isinstance(node, list) or not 0 <= step < len(node):
                return _MISSING, tuple(resolved)
            node = node[step]
        else:
            if not isinstance(node, dict) or step not in node:
                return _MISSING, tuple(resolved)
            node = node[step]
        resolved.append(step)
    return node, tuple(resolved)


def pointer(steps: Iterable[Position]) -> str:
    """An RFC 6901 pointer, with source-file identity supplied separately."""
    return "".join("/" + str(step).replace("~", "~0").replace("/", "~1") for step in steps)


def reference(ref: str) -> tuple[str, str]:
    name, separator, place = ref.partition(":")
    if not name or not separator:
        raise ChartError("chart_reference_invalid", "expected source ID and source pointer")
    return name, place


def _members(node: Any) -> list[tuple[Position, Any]]:
    if isinstance(node, list):
        return list(enumerate(node))
    if isinstance(node, dict):
        # The published catalogue orders integer-like object keys numerically before other keys.
        indices = [key for key in node if re.fullmatch(r"0|[1-9][0-9]{0,9}", key) and int(key) < 2**32 - 1]
        indexed = set(indices)
        return [(key, node[key]) for key in (*sorted(indices, key=int), *(key for key in node if key not in indexed))]
    raise ChartError("chart_list_unresolved", "source list pointer does not identify a collection")


def _where(item: Any, filters: Record) -> bool:
    for field, targets in filters.items():
        value, _ = follow(item, field)
        if value is _MISSING:
            raise ChartError("chart_selection_unresolved", "filter field absent from source row")
        text = recorded(value)
        if ("null" if text is None else text) not in (targets if isinstance(targets, list) else [targets]):
            return False
    return True


def selection(definition: Record, sources: dict[str, Any]) -> Selection:
    name, place = reference(definition["rows"])
    node, steps = follow(sources[name], place)
    items = _members(node)
    filtered = [(key, item) for key, item in items if _where(item, definition.get("where", {}))]
    if "keys" in definition:
        keyed = {str(key): (key, item) for key, item in filtered}
        filtered = [keyed[key] for key in definition["keys"]]
    if "take" in definition:
        start = definition["take"]["from"]
        filtered = filtered[start : start + definition["take"]["count"]]
    return Selection(name, steps, len(items), tuple(filtered))


def axis_key(kind: str, text: str) -> int | Fraction:
    try:
        if kind == "date" and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            return date.fromisoformat(text).toordinal()
        if kind == "month" and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", text):
            return int(text[:4]) * 12 + int(text[5:])
        if kind == "quarter" and re.fullmatch(r"[0-9]{4}Q[1-4]", text):
            return int(text[:4]) * 4 + int(text[-1])
        if kind == "step" and re.fullmatch(r"-?[0-9]{1,100}", text):
            return int(text)
        if kind in {"size", "probability"} and number_form(text):
            value = Fraction(text) if "/" in text else Fraction(Decimal(text))
            if kind == "size" or 0 <= value <= 1:
                return value
    except (ValueError, ArithmeticError):
        pass
    raise ChartError("chart_axis_invalid", "invalid order value for chart axis")


def _order(member: tuple[Position, Any], spec: object) -> str:
    key, item = member
    if isinstance(spec, str):
        value, _ = follow(item, spec)
        return _text_key(value)
    if isinstance(spec, dict):
        if spec == {"key": True}:
            return str(key)
        if isinstance(key, int) and type(spec.get("position")) is int:
            return str(key + spec["position"])
    raise ChartError("chart_axis_invalid", "unsupported order definition")


def _text_key(value: Any) -> str:
    text = recorded(value)
    if text is None:
        raise ChartError("chart_selection_unresolved", "null order or join key")
    return text


def _keys(items: Iterable[tuple[str, Position]]) -> dict[str, Position]:
    out: dict[str, Position] = {}
    for key, pos in items:
        if key in out:
            raise ChartError("chart_selection_unresolved", "nonunique join key")
        out[key] = pos
    return out


def expected_rows(
    definition: Record,
    selected: list[Selection],
    kind: str,
) -> list[tuple[str, tuple[Position | None, ...]]]:
    pool, mode = definition["lists"], definition.get("join")
    lead = selected[0].members
    rows: list[tuple[str, tuple[Position | None, ...]]]
    if len(selected) == 1:
        rows = [(_order(member, pool[0]["order"]), (member[0],)) for member in lead]
    elif mode == "position":
        if any(len(part.members) > len(lead) for part in selected[1:]):
            raise ChartError("chart_selection_unresolved", "position join exceeds leading list")
        rows = [
            (
                _order(item, pool[0]["order"]),
                tuple(part.members[i][0] if i < len(part.members) else None for part in selected),
            )
            for i, item in enumerate(lead)
        ]
    elif mode == "key":
        maps = [
            _keys((_text_key(follow(item, spec["key"])[0]), pos) for pos, item in part.members)
            for spec, part in zip(pool, selected, strict=True)
        ]
        if any(keys.keys() - maps[0].keys() for keys in maps[1:]):
            raise ChartError("chart_selection_unresolved", "key join is missing a leading row")
        rows = [
            (_order(item, pool[0]["order"]), tuple(keys.get(key) for keys in maps))
            for key, item in zip(maps[0], lead, strict=True)
        ]
    elif mode == "order":
        maps = [
            _keys((_order(member, spec["order"]), member[0]) for member in part.members)
            for spec, part in zip(pool, selected, strict=True)
        ]
        order = dict.fromkeys(key for keys in maps for key in keys)
        rows = [(key, tuple(keys.get(key) for keys in maps)) for key in order]
    else:
        raise ChartError("chart_join_unsupported", "expected a key, order or position join")
    if mode == "order" and kind != "name":
        rows.sort(key=lambda row: axis_key(kind, row[0]))
    return rows


@dataclass(frozen=True)
class CellTrace:
    state: str
    reason: str | None = None
    source: str | None = None
    pointer: str | None = None


def _item(root: Any, parts: Iterable[Position]) -> Any:
    for step in parts:
        root = root[step]
    return root


def order_trace(
    roots: dict[str, Any], selections: list[Selection], specs: list[Record], positions: list[Position | None]
) -> CellTrace:
    for at, selection, spec in zip(positions, selections, specs, strict=True):
        if at is None:
            continue
        parts = (*selection.steps, at)
        order = spec.get("order")
        if isinstance(order, str):
            _, tail = follow(_item(roots[selection.index], parts), order)
            parts += tail
        return CellTrace("verified", source=selection.index, pointer=pointer(parts))
    raise ChartError("chart_row_shape_invalid", "row order lacks a source position")


def label_traces(
    roots: dict[str, Any], selections: list[Selection], names: Any, rows: list[Record]
) -> tuple[CellTrace, ...]:
    """Verify displayed names without using them as row identities."""
    if isinstance(names, dict) and set(names) != {row["order"] for row in rows}:
        raise ChartError("chart_row_label_mismatch", "declared row names do not cover the recorded order keys")
    citations: list[CellTrace] = []
    for row in rows:
        label = names.get(row["order"]) if isinstance(names, dict) else None
        if isinstance(names, str):
            part, at = next((part, at) for part, at in zip(selections, row["at"], strict=True) if at is not None)
            path = (*part.steps, at)
            source_row = _item(roots[part.index], path)

            def expand(
                match: re.Match[str], source_row: Any = source_row, source: str = part.index,
                path: tuple[Position, ...] = path,
            ) -> str:  # fmt: skip
                value, tail = follow(source_row, match[1])
                if value is _MISSING or (text := recorded(value)) is None:
                    raise ChartError("chart_row_label_unresolved", "row name template has no source value")
                citations.append(CellTrace("verified", source=source, pointer=pointer((*path, *tail))))
                return text

            label = _LABEL_FIELD.sub(expand, names)
        if (names is not None and not isinstance(label, str)) or row.get("name") != label:
            raise ChartError("chart_row_label_mismatch", "recorded row name differs from the declared one")
    return tuple(citations)


def trace(
    rooted: dict[str, Any],
    chosen: Selection,
    at: Position | None,
    item: Record,
    field: Record,
    value: str | None,
) -> CellTrace:
    if at is None:
        return CellTrace("gap", "unmatched_join") if value is None else CellTrace("unresolved", "missing_row_pointer")
    # The independent selection check already established this position.
    source_row = _item(rooted[chosen.index], (*chosen.steps, at))
    observed, tail = follow(source_row, field["field"])
    if observed is _MISSING:
        if value is None and field.get("optional") is True:
            return CellTrace("gap", "optional_field_absent", chosen.index, pointer((*chosen.steps, at)))
        return CellTrace("unresolved", "source_field_missing")
    location = pointer((*chosen.steps, at, *tail))
    published, declared = follow(source_row, item["field"])
    if published is _MISSING or recorded(observed) != value or recorded(published) != value:
        return CellTrace("unresolved", "source_value_mismatch")
    # Distinct fields may hold identical numbers. The declared field must resolve to the same location.
    if declared != tail:
        return CellTrace("unresolved", "source_field_mismatch")
    if value is None:
        reason = "source_null" if observed is None else "source_null_fraction"
        return CellTrace("gap", reason, chosen.index, location)
    return CellTrace("verified", source=chosen.index, pointer=location)

"""Project rights-checked Session 04 market windows onto the existing pattern tape."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from fractions import Fraction
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.errors import ContractError, GefiModelError
from gefi_model.evaluation.canonical import EvalError, digest, identical
from gefi_model.evaluation.patterns.records import OHLC, Bar, BarState, FieldName, Market
from gefi_model.evaluation.patterns.study_spec import Tape, keyed_hash

Wire = dict[str, Any]
_AMOUNT = re.compile(r"-?(?:0|[1-9][0-9]{0,20})(?:\.[0-9]{1,12})?")
_ACTIONS: dict[str, BarState] = {"split": "split", "roll": "roll", "dividend": "missing", "membership": "missing"}


class MarketWindows(Protocol):
    def __call__(self, receipts: tuple[Wire, ...], /) -> Sequence[Wire]:
        """Reopen all receipts for the current caller under one authority snapshot.

        Return Session 04 ``MarketWindow.to_wire()`` objects in receipt order. The
        caller's adapter owns authorization, and must fail if any leg is unavailable.
        """
        ...


@dataclass(frozen=True)
class Projection:
    tape: Tape
    receipt_sha256: tuple[str, ...]
    input_sha256: str
    omissions: dict[str, int]


@dataclass(frozen=True)
class _Reading:
    visible_at: int
    amount: str | None
    provenance: str


@dataclass(frozen=True)
class _Action:
    state: BarState
    visible_at: int
    provenance: str


def _timestamp(value: str) -> int:
    moment = parse_timestamp(value)
    if format_timestamp(moment) != value:
        raise EvalError("pattern_window_clock_invalid")
    return int(moment.timestamp())


def _amount(value: str, multiplier: int, *, volume: bool = False) -> int:
    if _AMOUNT.fullmatch(value) is None:
        raise EvalError("pattern_window_amount_invalid")
    quantity = Fraction(value) * multiplier
    if quantity.denominator != 1 or not (int(not volume) <= quantity <= 10**14):
        raise EvalError("pattern_window_tick_invalid")
    return quantity.numerator


def _read_current(reader: MarketWindows, ordered: tuple[Wire, ...]) -> tuple[Wire, ...]:
    expected = tuple(digest(item) for item in ordered)
    try:
        windows = tuple(reader(ordered))
    except GefiModelError:
        raise EvalError("pattern_window_unavailable") from None
    if len(windows) != len(expected) or any(
        not isinstance(window, dict) or digest(window.get("receipt")) != pinned
        for window, pinned in zip(windows, expected, strict=True)
    ):
        raise EvalError("pattern_window_receipt_changed")
    return windows


def _visible(item: Wire, record: Wire, effective: int, cutoff: int) -> int:
    visible = max(
        effective,
        _timestamp(item["received_at"]),
        _timestamp(item["admitted_at"]),
        _timestamp(record["published_at"]),
        _timestamp(record["available_at"]) if record.get("available_at") is not None else effective,
    )
    if visible > cutoff:
        raise EvalError("pattern_window_future_record")
    return visible


def _reading(
    field: FieldName, window: Wire, market: Market, request: Wire, unit: str
) -> tuple[dict[int, _Reading], dict[int, list[_Action]], list[str]]:
    series, receipt, rows, missing = (window[key] for key in ("series", "receipt", "records", "missing_sessions"))
    if (
        receipt["format"] != "gefi.market-receipt.v1"
        or series["series_id"] != receipt["series_id"]
        or digest(series) != receipt["series_sha256"]
        or digest([[item["record"] for item in rows], missing]) != receipt["data_sha256"]
    ):
        raise EvalError("pattern_window_content_changed")
    if (
        series["instrument"],
        series["asset"],
        series["provider"],
        series["unit"],
        series["metric"],
        series["basis"],
    ) != (market.id, market.asset, market.source, unit, field, "raw") or series["integration"] != receipt[
        "integration"
    ]:
        raise EvalError("pattern_window_series_mismatch")
    cutoff = _timestamp(request["cutoff"])
    zone = ZoneInfo(series["calendar"]["timezone"])
    readings: dict[int, _Reading] = {}
    actions: dict[int, list[_Action]] = {}
    missing_days = list(missing)
    for item in rows:
        record = item["record"]
        if type(record["revision"]) is not int or record["revision"] != 1 or record.get("simulated") is not False:
            raise EvalError("pattern_window_first_observed_vintage_required")
        day = record["effective_on"]
        if not request["start"] <= day <= request["end"]:
            raise EvalError("pattern_window_scope_mismatch")
        payload = record["payload"]
        kind = payload["kind"]
        if (
            record.get("event_at") is None
            and kind == "value"
            and payload["unit"] == unit
            and payload["status"] in {"missing", "withdrawn"}
            and payload["amount"] is None
        ):
            _visible(item, record, 0, cutoff)
            missing_days.append(day)
            continue
        effective = _timestamp(record["event_at"])
        # The current evaluator consumes a fixed UTC daily grid. A timezone shift cannot move a quote to another bar.
        slot = (effective - market.epoch - 1) // market.step_seconds
        close = market.close_time(slot)
        if (
            slot < 0
            or datetime.fromtimestamp(close, UTC).astimezone(zone).date().isoformat() != day
            or (close != effective and kind == "value")
        ):
            raise EvalError("pattern_window_grid_mismatch")
        known = _visible(item, record, effective, cutoff)
        if kind in _ACTIONS:
            actions.setdefault(slot, []).append(_Action(_ACTIONS[kind], known, digest(item)))
            continue
        if kind != "value" or payload["unit"] != unit or record.get("reference_start") not in (None, day):
            raise EvalError("pattern_window_series_mismatch")
        if slot in readings:
            raise EvalError("pattern_window_duplicate_bar")
        amount = payload["amount"] if payload["status"] == "reported" else None
        if (payload["status"] == "reported") != isinstance(payload["amount"], str):
            raise EvalError("pattern_window_amount_invalid")
        readings[slot] = _Reading(known, amount, digest(item))
    return readings, actions, missing_days


def project_daily(
    market: Market,
    receipts: Mapping[FieldName, Wire],
    open_current: MarketWindows,
    *,
    ticks_per_unit: int,
    volume_unit: str | None = None,
) -> Projection:
    """Join independently registered OHLC legs without filling absent or late prices."""
    if not set(OHLC) <= receipts.keys() or ("volume" in receipts) != (volume_unit is not None):
        raise EvalError("pattern_window_ohlc_required")
    if (
        market.step_seconds != 86400
        or market.price_basis != "price"
        or type(ticks_per_unit) is not int
        or not 1 <= ticks_per_unit <= 10**12
    ):
        raise EvalError("pattern_window_grid_mismatch")
    fields: tuple[FieldName, ...] = (*OHLC, "volume") if volume_unit is not None else OHLC
    ordered = tuple(receipts[field] for field in fields)
    try:
        if len(ordered) != len(receipts) or len({digest(receipt) for receipt in ordered}) != len(ordered):
            raise EvalError("pattern_window_scope_mismatch")
        return _project(market, fields, ordered, open_current, ticks_per_unit, volume_unit)
    except (ContractError, KeyError, TypeError, ValueError, OverflowError, ZoneInfoNotFoundError):
        raise EvalError("pattern_window_invalid") from None


def _project(
    market: Market,
    fields: tuple[FieldName, ...],
    ordered: tuple[Wire, ...],
    reader: MarketWindows,
    ticks: int,
    volume_unit: str | None,
) -> Projection:
    request = ordered[0]["request"]
    span = (date.fromisoformat(request["end"]) - date.fromisoformat(request["start"])).days
    if not 0 <= span <= 3660 or any(
        request[key] != value
        for key, value in (
            ("mode", "as_received"),
            ("role", "input"),
            ("simulation", "observed"),
            ("use", "computation"),
        )
    ):
        raise EvalError("pattern_window_input_permission_required")
    scope = tuple(ordered[0][key] for key in ("tenant", "project", "integration"))
    if any(
        not identical(receipt["request"], request)
        or tuple(receipt[key] for key in ("tenant", "project", "integration")) != scope
        for receipt in ordered
    ):
        raise EvalError("pattern_window_scope_mismatch")
    windows = _read_current(reader, ordered)
    if any(not identical(window["series"]["calendar"], windows[0]["series"]["calendar"]) for window in windows):
        raise EvalError("pattern_window_calendar_mismatch")
    prices: dict[FieldName, dict[int, _Reading]] = {}
    boundaries: dict[int, list[_Action]] = {}
    missing_days: set[str] = set()
    for field, window in zip(fields, windows, strict=True):
        unit = volume_unit if field == "volume" and volume_unit is not None else market.unit
        readings, actions, missing = _reading(field, window, market, request, unit)
        prices[field] = readings
        if field in OHLC:
            missing_days.update(missing)
        for slot, disclosures in actions.items():
            boundaries.setdefault(slot, []).extend(disclosures)
    bars, omissions = _join(market, prices, boundaries, ticks)
    if missing_days:
        omissions["declared_missing_sessions"] = len(missing_days)
    manifest = keyed_hash([market.to_wire(), ticks, volume_unit, list(ordered)])
    return Projection(Tape(market, tuple(bars)), tuple(digest(receipt) for receipt in ordered), manifest,
                      dict(sorted(omissions.items())))  # fmt: skip


def _join(
    market: Market, prices: dict[FieldName, dict[int, _Reading]], boundaries: dict[int, list[_Action]], ticks: int
) -> tuple[list[Bar], Counter[str]]:
    slots = sorted(set(boundaries).union(*(prices[field] for field in OHLC)))
    bars: list[Bar] = []
    omissions: Counter[str] = Counter()
    for slot in slots:
        close = market.close_time(slot)
        observations = [prices[field].get(slot) for field in OHLC]
        present = [read for read in observations if read is not None and read.amount is not None]
        disclosed = boundaries.get(slot, [])
        if len(present) != 4:
            omissions["incomplete_ohlc"] += 1
            continue
        at = max(read.visible_at for read in present)
        if any(action.visible_at > at for action in disclosed):
            raise EvalError("pattern_window_late_action")
        if at >= market.close_time(slot + 1):
            omissions["late_ohlc"] += 1
            continue
        if disclosed:
            state = disclosed[0].state if len({item.state for item in disclosed}) == 1 else "missing"
            bars.append(Bar(market=market.id, unit=market.unit, slot=slot, observed_at=at, state=state,
                            revision=digest([sorted({item.provenance for item in disclosed}), close])))  # fmt: skip
            continue
        volume = prices.get("volume", {}).get(slot)
        size = None
        if volume is not None and volume.visible_at <= at and volume.amount is not None:
            size = _amount(volume.amount, 1, volume=True)
        elif "volume" in prices:
            omissions["volume_unavailable_at_close"] += 1
        volume_evidence = volume.provenance if size is not None and volume is not None else None
        revision = digest([ticks, [read.provenance for read in present], volume_evidence])
        values = [_amount(read.amount, ticks) for read in present if read.amount is not None]
        bars.append(Bar(market=market.id, unit=market.unit, slot=slot, observed_at=at, revision=revision,
                        open=values[0], high=values[1], low=values[2], close=values[3], volume=size))  # fmt: skip
    return bars, omissions

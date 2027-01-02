"""Exact point-in-time window interoperability through the Session 04 wire boundary."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from gefi_model.contracts.common import format_timestamp
from gefi_model.evaluation.canonical import EvalError, digest, load
from gefi_model.evaluation.patterns.market_input import project_daily
from gefi_model.evaluation.patterns.records import OHLC, FieldName, Market

FIXTURE = Path(__file__).parents[1] / "knowledge" / "market-fixture.v1.json"
EPOCH = datetime(2026, 3, 5, 16, tzinfo=UTC)
INPUT = Market(id="SYN-EQ", asset="equity", unit="USD", step_seconds=86400, epoch=int(EPOCH.timestamp()),
               source="synthetic-feed")  # fmt: skip


def _bind(window: dict[str, Any]) -> None:
    window["receipt"].update(
        data_sha256=digest([[item["record"] for item in window["records"]], window["missing_sessions"]]),
        series_sha256=digest(window["series"]),
    )


def _window(field: FieldName) -> dict[str, Any]:
    # Use the public Session 04 envelope and construct independent invented legs for this test.
    wire: dict[str, Any] = deepcopy(load(FIXTURE)["windows"]["equity_input"])
    unit = "shares" if field == "volume" else "USD"
    wire["series"].update(metric=field, series_id=f"synthetic-{field}", unit=unit)
    wire["series"]["calendar"].update(timezone="UTC", weekdays=list(range(7)), holidays=[], special_closes={})
    wire["receipt"].update(series_id=wire["series"]["series_id"])
    wire["receipt"]["request"].update(start="2026-03-06", end="2026-03-12", cutoff="2026-03-13T23:00:00Z")
    wire["records"] = []
    wire["missing_sessions"] = []
    amount = {"open": "118.3", "high": "119.45", "low": "117.80", "close": "118.40", "volume": "400"}[field]
    for slot in (0, 1, 2, 3, 4, 5, 6):
        instant = EPOCH + timedelta(days=slot + 1)
        day = instant.date().isoformat()
        entry = {
            "record": {"effective_on": day, "published_on": None, "reference_start": None,
                       "published_at": format_timestamp(instant), "vintage": f"{field}-{slot}", "revision": 1,
                       "event_at": format_timestamp(instant), "available_at": format_timestamp(instant),
                       "simulated": False, "payload": {"kind": "value", "unit": unit, "amount": amount,
                                                      "status": "reported", "adjusted_through": None}},
            "source": f"synthetic-{field}-{slot}", "source_revision": "fixed",
            "content_sha256": digest([field, day, amount]),
            "received_at": format_timestamp(instant), "admitted_at": format_timestamp(instant + timedelta(minutes=5)),
        }  # fmt: skip
        wire["records"].append(entry)
    _bind(wire)
    return wire


class MockSource:
    def __init__(self) -> None:
        fields: tuple[FieldName, ...] = (*OHLC, "volume")
        self.windows = {key: _window(key) for key in fields}
        self.authorized = True
        self.open_calls = 0

    def __call__(self, receipts: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
        self.open_calls += 1
        if not self.authorized:
            raise EvalError("source_revoked")
        windows = {window["receipt"]["series_id"]: window for window in self.windows.values()}
        return tuple(windows[receipt["series_id"]] for receipt in receipts)

    def receipts(self) -> dict[FieldName, dict[str, Any]]:
        return {key: deepcopy(wire["receipt"]) for key, wire in self.windows.items()}


def test_snapshot_projects_exact_ticks_and_uses_the_last_admission_clock() -> None:
    reader = MockSource()
    receipts = reader.receipts()
    projection = project_daily(INPUT, receipts, reader, ticks_per_unit=100, volume_unit="shares")
    assert reader.open_calls == 1
    assert projection.omissions == {}
    assert len(projection.receipt_sha256) == 5
    first, *_ = projection.tape.bars
    assert (first.open, first.high, first.low, first.close, first.volume) == (11830, 11945, 11780, 11840, 400)
    assert first.observed_at == INPUT.close_time(0) + 300
    assert project_daily(INPUT, receipts, reader, ticks_per_unit=1_000, volume_unit="shares").input_sha256 != (
        projection.input_sha256
    )
    reader.authorized = False
    with pytest.raises(EvalError, match="pattern_window_unavailable"):
        project_daily(INPUT, receipts, reader, ticks_per_unit=100, volume_unit="shares")


def test_close_only_session04_fixture_is_never_reinterpreted_as_ohlc() -> None:
    window = load(FIXTURE)["windows"]["equity_input"]
    adapter = MockSource()
    with pytest.raises(EvalError, match="pattern_window_ohlc_required"):
        project_daily(INPUT, {"close": window["receipt"]}, adapter, ticks_per_unit=100)
    assert adapter.open_calls == 0


def test_partial_and_late_legs_and_late_volume_are_not_filled() -> None:
    reader = MockSource()
    opening = reader.windows["open"]
    later = reader.windows["high"]
    later_volume = reader.windows["volume"]
    del opening["records"][1]
    opening["missing_sessions"] = ["2026-03-07"]
    later["records"][2]["record"]["available_at"] = "2026-03-09T16:30:00Z"
    later_volume["records"][3]["record"]["available_at"] = "2026-03-09T16:10:00Z"
    for item in (opening, later, later_volume):
        _bind(item)
    verified = project_daily(INPUT, reader.receipts(), reader, ticks_per_unit=100, volume_unit="shares")
    assert [bar.slot for bar in verified.tape.bars] == [0, 3, 4, 5, 6]
    assert verified.tape.bars[1].volume is None
    assert verified.omissions == {"declared_missing_sessions": 1, "incomplete_ohlc": 1,
                                  "late_ohlc": 1, "volume_unavailable_at_close": 1}  # fmt: skip


def test_known_action_breaks_price_history_and_later_disclosures_fail_closed() -> None:
    reader = MockSource()
    window = reader.windows["close"]
    action = deepcopy(window["records"][2])
    action["record"].update(
        event_at="2026-03-08T12:00:00Z",
        payload={"kind": "split", "old_shares": 1, "new_shares": 2},
        vintage="split-notice",
    )
    window["records"].append(action)
    _bind(window)
    projected = project_daily(INPUT, reader.receipts(), reader, ticks_per_unit=100, volume_unit="shares")
    assert projected.tape.bars[2].state == "split"
    assert projected.tape.bars[2].close is None
    action["record"]["available_at"] = "2026-03-09T14:00:00Z"
    _bind(window)
    with pytest.raises(EvalError, match="pattern_window_late_action"):
        project_daily(INPUT, reader.receipts(), reader, ticks_per_unit=100, volume_unit="shares")


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        ("foreign", "pattern_window_scope_mismatch"),
        ("latest", "pattern_window_input_permission_required"),
        ("target", "pattern_window_input_permission_required"),
        ("revised", "pattern_window_first_observed_vintage_required"),
        ("future", "pattern_window_future_record"),
        ("grid", "pattern_window_grid_mismatch"),
        ("unit", "pattern_window_series_mismatch"),
        ("inexact", "pattern_window_tick_invalid"),
        ("tampered", "pattern_window_content_changed"),
    ],
)
def test_join_refuses_wrong_scope_or_retroactive_prices(mutation: str, code: str) -> None:
    reader = MockSource()
    window = reader.windows["open"]
    receipt, series, record = window["receipt"], window["series"], window["records"][0]["record"]
    if mutation == "foreign":
        receipt["tenant"] = "other"
    elif mutation in ("latest", "target"):
        for page in reader.windows.values():
            key = "mode" if mutation == "latest" else "role"
            page["receipt"]["request"][key] = mutation
    elif mutation == "revised":
        record["revision"] = 2
    elif mutation == "future":
        record["available_at"] = "2026-03-14T01:00:00Z"
    elif mutation == "grid":
        record["event_at"] = "2026-03-06T15:00:00Z"
    elif mutation == "unit":
        series["unit"] = "EUR"
    elif mutation in ("inexact", "tampered"):
        record["payload"]["amount"] = "118.33333333"
    if mutation != "tampered":
        _bind(window)
    with pytest.raises(EvalError, match=code):
        project_daily(INPUT, reader.receipts(), reader, ticks_per_unit=100, volume_unit="shares")


def test_future_tape_suffix_cannot_rewrite_digests_of_earlier_bars() -> None:
    reader = MockSource()
    original = project_daily(INPUT, reader.receipts(), reader, ticks_per_unit=100, volume_unit="shares")
    modified = reader.windows["close"]
    last = modified["records"][-1]
    last["record"]["payload"]["amount"] = "118.41"
    last["content_sha256"] = digest(["replacement", "2026-03-12"])
    _bind(modified)
    replay = project_daily(INPUT, reader.receipts(), reader, ticks_per_unit=100, volume_unit="shares")
    assert original.tape.bars[:-1] == replay.tape.bars[:-1]
    assert original.tape.bars[-1] != replay.tape.bars[-1]
    assert original.input_sha256 != replay.input_sha256

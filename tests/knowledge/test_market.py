"""Public and received clocks, lane separation, and current rights on market windows."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from knowledge.market_cases import (
    ACCESS,
    ADJUSTED,
    COMMODITY,
    EQUITY,
    FUTURE,
    FX,
    MACRO,
    NY,
    RATE,
    REVIEWER,
    MarketDesk,
    ask,
    fixture_bytes,
    quote,
    seed,
)
from knowledge_support import refuses, right, source
from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts.common import Integration, format_timestamp, parse_timestamp
from gefi_model.knowledge.datasets import DatasetStore
from gefi_model.knowledge.market_records import (
    MarketCalendar,
    MarketReceipt,
    MarketRecord,
    MarketTape,
    MarketValue,
    Membership,
    Split,
    inverse_fx,
)
from gefi_model.knowledge.pairing import Pairing


@pytest.fixture
def desk() -> MarketDesk:
    here = MarketDesk()
    seed(here)
    return here


def test_future_mutations_leave_historical_inputs_identical(desk: MarketDesk) -> None:
    alternate = MarketDesk()
    seed(alternate, future_split=7, corrected_index="499.23")
    early = ask(end="2026-03-16")
    original = desk.market.select(ACCESS, EQUITY.series_id, early)
    assert original == alternate.market.select(ACCESS, EQUITY.series_id, early)
    assert [entry.record.payload.kind for entry in original.records] == ["membership", "value"]
    assert original.missing_sessions == ("2026-03-09", "2026-03-11")
    macro = ask(start="2026-02-28", end="2026-02-28", resolution="day")
    assert desk.market.select(ACCESS, MACRO.series_id, macro) == alternate.market.select(ACCESS, MACRO.series_id, macro)
    assert desk.market.open(ACCESS, original.receipt) == original
    assert MarketReceipt.model_validate_json(original.receipt.model_dump_json()) == original.receipt
    assert original.receipt.integration is Integration.MOCK


def test_modes_give_distinct_as_of_answers_for_late_and_revised_data(desk: MarketDesk) -> None:
    base = {"start": "2026-02-28", "end": "2026-02-28", "resolution": "day"}
    before_ingestion = "2026-03-10T12:00:00Z"
    assert desk.market.select(ACCESS, MACRO.series_id, ask(**base, cutoff=before_ingestion)).records == ()
    published = desk.market.select(
        ACCESS,
        MACRO.series_id,
        ask(**base, mode="as_published", role="research", cutoff=before_ingestion),
    )
    assert published.records[0].record.vintage == "first"
    assert published.records[0].received_at == "2026-03-11T17:00:00Z"
    target = desk.market.select(
        ACCESS,
        MACRO.series_id,
        ask(**base, mode="latest", role="target", cutoff=before_ingestion),
    )
    assert target.records[0].record.payload == MarketValue(unit="index", amount="202.05")
    assert target.records[0].record.revision == 2
    assert target.receipt.data_sha256 != published.receipt.data_sha256
    assert target.receipt.authority_sha256 != published.receipt.authority_sha256
    assert (
        desk.market.select(
            ACCESS,
            MACRO.series_id,
            ask(start="2026-02-28", end="2026-02-28", mode="as_published", role="research", cutoff=before_ingestion),
        ).records
        == ()
    )
    # Day-resolution remains conservative up to the end of the source's local release day.
    assert (
        desk.market.select(
            ACCESS,
            MACRO.series_id,
            ask(**base, mode="as_published", role="research", cutoff="2026-03-10T03:59:59Z"),
        ).records
        == ()
    )
    assert (
        desk.market.select(
            ACCESS,
            MACRO.series_id,
            ask(**base, mode="as_published", role="research", cutoff="2026-03-10T04:00:00Z"),
        ).records
        == published.records
    )


def test_delisting_and_actions_preserve_unadjusted_history(desk: MarketDesk) -> None:
    opening = ask(end="2026-03-16", cutoff="2026-03-17T10:00:00Z")
    before = desk.market.select(ACCESS, EQUITY.series_id, opening)
    assert [row.record.payload.kind for row in before.records] == [
        "membership",
        "value",
        "value",
        "dividend",
        "split",
        "membership",
    ]
    prices = [row.record.payload.amount for row in before.records if isinstance(row.record.payload, MarketValue)]
    assert prices == ["118.40", "120.00"]
    assert before.records[-1].record.payload.to_wire()["state"] == "delisted"
    rolls = desk.market.select(ACCESS, FUTURE.series_id, opening)
    assert [row.record.payload.kind for row in rolls.records] == ["value", "roll"]
    adjusted = desk.market.select(ACCESS, ADJUSTED.series_id, opening)
    assert adjusted.records[0].record.payload == MarketValue(
        unit="USD",
        amount="60.00",
        adjusted_through="2026-03-12T13:30:00Z",
    )
    assert desk.market.select(ACCESS, ADJUSTED.series_id, ask()).records == ()
    limited = replace(ACCESS, clearances=ACCESS.clearances - {"market:adjusted"})
    refuses("market_adjustment_not_permitted", desk.market.select, limited, ADJUSTED.series_id, opening)


def test_dst_holiday_and_non_overlapping_closes(desk: MarketDesk) -> None:
    assert NY.close(date(2026, 3, 6)) == "2026-03-06T21:00:00Z"
    assert NY.close(date(2026, 3, 9)) == "2026-03-09T20:00:00Z"
    assert NY.close(date(2026, 3, 10)) is None
    assert NY.close(date(2026, 3, 13)) == "2026-03-13T17:00:00Z"
    ambiguous = MarketCalendar(
        calendar_id="syn",
        revision="v1",
        timezone="America/New_York",
        weekdays=(6,),
        closes_at="01:30",
    )
    refuses("market_clock_ambiguous", ambiguous.close, date(2026, 11, 1))
    nonexistent = ambiguous.model_copy(update={"closes_at": "02:30"})
    refuses("market_clock_ambiguous", nonexistent.close, date(2026, 3, 8))
    by_noon = ask(start="2026-03-09", end="2026-03-09", cutoff="2026-03-09T12:00:00Z")
    bond = desk.market.select(ACCESS, RATE.series_id, by_noon)
    assert bond.series.tenor == "10Y"
    assert len(bond.records) == 1
    assert desk.market.select(ACCESS, FX.series_id, by_noon).records == ()
    assert desk.market.select(ACCESS, EQUITY.series_id, by_noon).missing_sessions == ()
    latest = by_noon.model_copy(update={"mode": "latest", "role": "target"})
    assert desk.market.select(ACCESS, EQUITY.series_id, latest).records == ()
    later = by_noon.model_copy(update={"cutoff": "2026-03-09T18:00:00Z"})
    fx = desk.market.select(ACCESS, FX.series_id, later)
    quote_value = fx.records[0].record.payload
    assert isinstance(quote_value, MarketValue)
    assert inverse_fx(fx.series, quote_value) == (Fraction(4, 5), "EUR/USD")
    assert desk.market.select(ACCESS, COMMODITY.series_id, later).records == ()


def test_scope_and_protected_uses(desk: MarketDesk) -> None:
    other = replace(ACCESS, tenant="other")
    refuses("market_series_unknown", desk.market.select, other, EQUITY.series_id, ask())
    no_grants = replace(ACCESS, clearances=frozenset())
    refuses("market_mode_not_permitted", desk.market.select, no_grants, EQUITY.series_id, ask())
    refuses("purpose_not_permitted", desk.market.select, ACCESS, EQUITY.series_id, ask(purpose="another"))
    refuses("market_input_requires_observed_receipt", desk.market.select, ACCESS, EQUITY.series_id, ask(mode="latest"))
    refuses(
        "market_input_requires_observed_receipt",
        desk.market.select,
        ACCESS,
        EQUITY.series_id,
        ask(simulation="simulated"),
    )
    refuses(
        "market_target_use_refused", desk.market.select, ACCESS, EQUITY.series_id, ask(role="target", use="retrieval")
    )
    receipt = desk.market.select(ACCESS, EQUITY.series_id, ask()).receipt
    refuses("market_series_unknown", desk.market.open, other, receipt)
    # Legacy input/target checking never treats an arbitrary market digest as an admitted dated view.
    refuses("view_unknown", Pairing(desk.data).decide, ACCESS, receipt.data_sha256, receipt.data_sha256)


def test_duplicate_aliases_and_providers_stay_separate(desk: MarketDesk) -> None:
    refuses("market_series_alias", desk.market.define, ACCESS, EQUITY.model_copy(update={"series_id": "equity-alias"}))
    disguised = EQUITY.model_copy(update={"series_id": "case-alias", "provider": EQUITY.provider.upper()})
    refuses("market_series_alias", desk.market.define, ACCESS, disguised)
    upgraded = EQUITY.model_copy(
        update={"series_id": "calendar-v2", "calendar": NY.model_copy(update={"revision": "v2"})}
    )
    desk.market.define(ACCESS, upgraded)
    foreign_feed = EQUITY.model_copy(update={"series_id": "other-equity-close", "provider": "another-feed"})
    desk.add("other-source", foreign_feed, quote(foreign_feed, "2026-03-06", "1.25"), at="2026-03-06T21:15:00Z")
    desk.clock.now = "2026-03-18T00:00:00Z"
    assert desk.market.select(ACCESS, foreign_feed.series_id, ask()).records[0].source == "other-source"
    assert desk.market.select(ACCESS, EQUITY.series_id, ask()).records[-1].source == "syn-equity-start"
    other_tenant = replace(ACCESS, tenant="other")
    desk.market.define(other_tenant, EQUITY)
    refuses(
        "market_tape_scope_mismatch",
        desk.stage,
        "cross-tenant",
        EQUITY,
        desk.raw(EQUITY, quote(EQUITY, "2026-03-06", "15.00")),
        at="2026-03-07T00:00:00Z",
        access=other_tenant,
    )


def test_staged_ingestion_and_admission_are_distinct() -> None:
    desk = MarketDesk()
    desk.market.define(ACCESS, EQUITY)
    raw = desk.raw(EQUITY, quote(EQUITY, "2026-03-06", "12.00"))
    batch, seal = desk.stage("staged", EQUITY, raw, at="2026-03-07T00:00:00Z")
    desk.clock.now = "2026-03-13T00:00:00Z"
    assert desk.market.select(ACCESS, EQUITY.series_id, ask()).records == ()
    refuses("role_not_authorized", desk.market.decide, ACCESS, batch, admit=True, content_sha256=seal)
    refuses("market_review_content_differs", desk.market.decide, REVIEWER, batch, admit=True, content_sha256="b" * 64)
    desk.market.decide(REVIEWER, batch, admit=True, content_sha256=seal)
    desk.clock.now = "2026-03-14T00:00:00Z"
    assert desk.market.select(ACCESS, EQUITY.series_id, ask()).records == ()
    raw_view = desk.market.select(ACCESS, EQUITY.series_id, ask(mode="as_published", role="research"))
    assert raw_view.records[0].admitted_at == "2026-03-13T00:00:00Z"


def test_revoking_a_selected_batch_invalidates_warm_reads_without_fallback(desk: MarketDesk) -> None:
    wanted = ask(start="2026-02-28", end="2026-02-28", resolution="day", mode="latest", role="target")
    stale = desk.market.select(ACCESS, MACRO.series_id, wanted)
    early_request = wanted.model_copy(update={"mode": "as_received", "role": "input"})
    first = desk.market.select(ACCESS, MACRO.series_id, early_request)
    unrelated = desk.market.select(ACCESS, EQUITY.series_id, ask())
    desk.research.revoke("source:syn-macro-revision", actor="rights-officer", reason="withdrawn")
    refuses("source_revoked", desk.market.open, ACCESS, stale.receipt)
    assert desk.market.open(ACCESS, first.receipt) == first
    assert desk.market.open(ACCESS, unrelated.receipt) == unrelated
    assert len(desk.market.purge_withdrawn(actor="rights-officer")) == 1
    assert desk.market.purge_withdrawn(actor="rights-officer") == ()
    assert desk.data.row("SELECT COUNT(*) FROM market_events WHERE body IS NULL")[0] == 1
    refuses("source_revoked", desk.market.open, ACCESS, stale.receipt)
    assert desk.market.open(ACCESS, unrelated.receipt) == unrelated


def test_late_day_only_correction_cannot_be_intraday_or_resurrect_a_prior_value(desk: MarketDesk) -> None:
    desk.add(
        "syn-day-correction",
        EQUITY,
        quote(EQUITY, "2026-03-06", "117.66", published_on="2026-03-09", vintage="new", revision=2),
        at="2026-03-10T05:30:00Z",
    )
    desk.clock.now = "2026-03-18T00:00:00Z"
    day = {"start": "2026-03-06", "end": "2026-03-06"}
    intraday = desk.market.select(ACCESS, EQUITY.series_id, ask(**day))
    assert [row.record.payload.kind for row in intraday.records] == ["membership"]
    assert intraday.missing_sessions == ("2026-03-06",)
    assert desk.market.select(ACCESS, EQUITY.series_id, ask(**day, resolution="day")).records[-1].record.revision == 2


def test_simulated_lane_and_missing_values(desk: MarketDesk) -> None:
    desk.add(
        "syn-forecast",
        EQUITY,
        quote(EQUITY, "2026-03-09", "376.20", simulated=True),
        quote(EQUITY, "2026-03-11", None, simulated=True),
        at="2026-03-11T21:01:00Z",
    )
    desk.clock.now = "2026-03-18T00:00:00Z"
    options = {"start": "2026-03-09", "cutoff": "2026-03-12T00:00:00Z", "role": "research"}
    sim = desk.market.select(ACCESS, EQUITY.series_id, ask(**options, simulation="simulated"))
    assert len(sim.records) == 2
    assert sim.missing_sessions == ("2026-03-11",)
    live = desk.market.select(ACCESS, EQUITY.series_id, ask(**options))
    assert live.records == ()
    assert live.missing_sessions == ("2026-03-09", "2026-03-11")


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"unit": "EUR"}, "market_unit_mismatch"),
        ({"adjusted_through": "2026-03-06T22:00:00Z"}, "market_raw_adjustment"),
        ({"amount": 1.25}, "market_tape_invalid"),
        ({"amount": True}, "market_tape_invalid"),
        ({"amount": "1e10"}, "market_tape_invalid"),
    ],
)
def test_invalid_amounts_and_adjustments_are_refused(payload: dict[str, object], code: str) -> None:
    desk = MarketDesk()
    desk.market.define(ACCESS, EQUITY)
    good = quote(EQUITY, "2026-03-06", "3.13").to_wire()
    body = {
        "format": "gefi.market-tape.v1",
        "tenant": ACCESS.tenant,
        "project": "gefi",
        "series_sha256": EQUITY.identity(),
        "records": [{**good, "payload": {**good["payload"], **payload}}],
    }
    if isinstance(payload.get("amount"), float):
        raw = canonical_bytes({**body, "records": [good]}).replace(b'"3.13"', b"1.25")
    else:
        raw = canonical_bytes(body)
    refuses(code, desk.stage, "bad-payload", EQUITY, raw, at="2026-03-07T01:00:00Z")


@pytest.mark.parametrize(
    ("published", "revision", "vintage", "code"),
    [
        ("2026-03-12T15:00:00Z", 3, "new", "market_revision_not_next"),
        ("2026-03-06T21:00:00Z", 2, "new", "market_revision_backdated"),
        ("2026-03-12T15:00:00Z", 2, "first", "market_duplicate_vintage"),
    ],
)
def test_inconsistent_correction_rolls_back_the_entire_index(
    desk: MarketDesk,
    published: str,
    revision: int,
    vintage: str,
    code: str,
) -> None:
    rows = (
        quote(EQUITY, "2026-03-05", "4.00"),
        quote(EQUITY, "2026-03-06", "3.00", published=published, revision=revision, vintage=vintage),
    )
    batch, seal = desk.stage("bad-revision", EQUITY, desk.raw(EQUITY, *rows), at="2026-03-15T00:00:00Z")
    refuses(code, desk.market.decide, REVIEWER, batch, admit=True, content_sha256=seal)
    assert desk.data.row("SELECT COUNT(*) FROM market_events WHERE batch = ?", batch)[0] == 0


def test_wrong_bytes_and_untrusted_clocks(desk: MarketDesk) -> None:
    desk.clock.now = "2026-03-18T00:00:00Z"
    raw = desk.raw(EQUITY, quote(EQUITY, "2026-03-13", "3.13"))
    desk.research.register_source(source("same", content_sha256=sha256_hex(raw + b"\n")))
    desk.research.decide_right(right("storage", "same"))
    refuses("content_differs_from_source", desk.market.load, ACCESS, EQUITY.series_id, "same", "r1", raw)
    refuses("market_publication_after_receipt", desk.stage, "from-future", EQUITY, raw, at="2026-03-13T20:00:00Z")
    with pytest.raises(ValidationError):
        ask(cutoff="2026-03-09T16:30:00")
    with pytest.raises(ValidationError):
        ask(cutoff="2026-03-09T16:30:00+00:00")
    with pytest.raises(ValidationError):
        ask(start="2026-02-30")


def test_a_current_window_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    desk = MarketDesk(path)
    seed(desk)
    old = desk.market.select(ACCESS, EQUITY.series_id, ask())
    desk.data.close()
    with DatasetStore(path, desk.research) as reopened:
        assert reopened.market.open(ACCESS, old.receipt) == old
        assert reopened.verify_audit() > 0


def test_fixture_for_evaluation_and_inference_is_reproducible() -> None:
    public = Path(__file__).with_name("market-fixture.v1.json").read_bytes()
    assert public == fixture_bytes()


def test_future_events_in_the_same_source_leave_the_economic_digest_unchanged() -> None:
    def replay(ratio: int, index: str) -> MarketReceipt:
        desk = MarketDesk()
        desk.add(
            "same-tape",
            EQUITY,
            quote(EQUITY, "2026-03-06", "118.40"),
            MarketRecord(
                effective_on="2026-03-12",
                published_at="2026-03-06T15:00:00Z",
                vintage="actions",
                payload=Split(new_shares=ratio, old_shares=1),
            ),
            MarketRecord(
                effective_on="2026-03-16",
                published_at="2026-03-06T15:00:00Z",
                vintage="constituents",
                payload=Membership(universe=index, state="added"),
            ),
            at="2026-03-06T21:15:00Z",
        )
        desk.clock.now = "2026-03-18T00:00:00Z"
        return desk.market.select(ACCESS, EQUITY.series_id, ask(end="2026-03-16")).receipt

    first, second = replay(2, "SYN-100"), replay(7, "SYN-200")
    assert first.data_sha256 == second.data_sha256
    assert first.authority_sha256 != second.authority_sha256


def test_release_on_receipt_day_is_still_day_resolution_only() -> None:
    desk = MarketDesk()
    desk.add(
        "same-day-release",
        MACRO,
        quote(MACRO, "2026-02-28", "200.10", published_on="2026-03-09", period_start="2026-02-01"),
        at="2026-03-09T17:00:00Z",
    )
    desk.clock.now = "2026-03-18T00:00:00Z"
    day = {"start": "2026-02-28", "end": "2026-02-28", "resolution": "day"}
    assert desk.market.select(ACCESS, MACRO.series_id, ask(**day, cutoff="2026-03-09T20:00:00Z")).records == ()
    result = desk.market.select(ACCESS, MACRO.series_id, ask(**day, cutoff="2026-03-10T04:00:00Z"))
    assert len(result.records) == 1


def test_provider_availability_is_separate_from_release_receipt_and_admission() -> None:
    desk = MarketDesk()
    day = "2026-02-28"
    event = day + "T17:00:00Z"
    first = quote(MACRO, day, "200.10", published="2026-03-09T14:00:00Z", period_start="2026-02-01")
    first = first.model_copy(update={"event_at": event, "available_at": "2026-03-10T13:15:00Z"})
    second = first.model_copy(
        update={
            "revision": 2,
            "vintage": "corrected",
            "published_at": "2026-03-11T14:00:00Z",
            "available_at": "2026-03-13T13:15:00Z",
            "payload": MarketValue(unit="index", amount="201.25"),
        }
    )
    desk.add("first-delayed-distribution", MACRO, first, at="2026-03-09T15:00:00Z")
    desk.add("next-delayed-distribution", MACRO, second, at="2026-03-11T15:00:00Z")
    desk.clock.now = "2026-03-12T00:00:00Z"
    request = ask(start=day, end=day, cutoff="2026-03-10T13:14:59Z")
    assert desk.market.select(ACCESS, MACRO.series_id, request).records == ()
    published = request.model_copy(update={"mode": "as_published", "role": "research"})
    [theoretical] = desk.market.select(ACCESS, MACRO.series_id, published).records
    assert theoretical.record == first
    assert theoretical.received_at == theoretical.admitted_at == "2026-03-09T15:00:00Z"
    assert theoretical.usable_from(MACRO) == "2026-03-10T13:15:00Z"
    exact = request.model_copy(update={"cutoff": first.available_at})
    original = desk.market.select(ACCESS, MACRO.series_id, exact)
    assert original.records == (theoretical,)
    latest = exact.model_copy(update={"mode": "latest", "role": "target"})
    assert desk.market.select(ACCESS, MACRO.series_id, latest).records == (theoretical,)

    desk.clock.now = "2026-03-18T00:00:00Z"
    timeline = (("2026-03-10T13:15:00Z", first), ("2026-03-13T13:15:00Z", second))
    for boundary, _ in timeline:
        for offset in (-3600, -60, -1, 0, 1, 60, 3600):
            cutoff = format_timestamp(parse_timestamp(boundary) + timedelta(seconds=offset))
            records = desk.market.select(ACCESS, MACRO.series_id, exact.model_copy(update={"cutoff": cutoff})).records
            eligible = [record for available, record in timeline if available <= cutoff]
            assert [entry.record for entry in records] == eligible[-1:]
    assert desk.market.open(ACCESS, original.receipt) == original
    assert desk.market.select(ACCESS, MACRO.series_id, latest).records[0].record == second
    desk.research.revoke("source:next-delayed-distribution", actor="rights-officer", reason="withdrawn")
    desk.market.purge_withdrawn(actor="rights-officer")
    assert desk.market.open(ACCESS, original.receipt) == original
    refuses("source_revoked", desk.market.select, ACCESS, MACRO.series_id, latest)


def test_tape_serialization_schema_keeps_typed_optional_clocks() -> None:
    schema = MarketTape.model_json_schema(mode="serialization")["$defs"]["MarketRecord"]
    for field in ("event_at", "available_at"):
        assert field not in schema["required"]
        assert {choice["type"] for choice in schema["properties"][field]["anyOf"]} == {"string", "null"}
    assert schema["properties"]["payload"]["discriminator"]["propertyName"] == "kind"


def test_future_same_day_action_is_withheld_until_the_effective_instant() -> None:
    desk = MarketDesk()
    day = "2026-03-09"
    split = MarketRecord(
        effective_on=day,
        event_at=day + "T15:00:00Z",
        published_at="2026-03-06T14:00:00Z",
        vintage="planned",
        payload=Split(old_shares=1, new_shares=2),
    )
    desk.add("announced-action", EQUITY, split, at="2026-03-06T14:00:00Z")
    desk.clock.now = "2026-03-18T00:00:00Z"
    early = ask(start=day, end=day, cutoff=day + "T14:59:59Z")
    assert desk.market.select(ACCESS, EQUITY.series_id, early).records == ()
    due = early.model_copy(update={"cutoff": split.event_at})
    assert desk.market.select(ACCESS, EQUITY.series_id, due).records[0].record == split
    moved = split.model_copy(
        update={"event_at": day + "T16:00:00Z", "published_at": day + "T15:30:00Z", "revision": 2, "vintage": "moved"}
    )
    refuses("market_event_time_changed", desk.add, "moved-action", EQUITY, moved, at=day + "T16:00:00Z")


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"event_at": "2026-03-09T19:59:59Z"}, "market_value_event_off_close"),
        ({"event_at": "2026-03-08T20:00:00Z"}, "market_event_day_mismatch"),
        ({"available_at": "2026-03-09T19:59:59Z"}, "market_availability_before_publication"),
    ],
)
def test_source_clocks_do_not_relabel_daily_close_or_predate_release(updates: dict[str, str], reason: str) -> None:
    desk = MarketDesk()
    base = quote(EQUITY, "2026-03-09", "128", published="2026-03-09T20:00:00Z")
    refuses(reason, desk.add, "wrong-clock", EQUITY, base.model_copy(update=updates), at="2026-03-10T01:00:00Z")


def test_clock_migration_reopens_legacy_v1_tapes_and_receipts(tmp_path: Path) -> None:
    path = tmp_path / "legacy-market.db"
    desk = MarketDesk(path)
    record = quote(EQUITY, "2026-03-06", "27.30")
    desk.add("legacy-price", EQUITY, record, at="2026-03-06T22:00:00Z")
    desk.clock.now = "2026-03-18T00:00:00Z"
    before = desk.market.select(ACCESS, EQUITY.series_id, ask(end="2026-03-06"))
    assert "event_at" not in record.to_wire()
    assert "available_at" not in record.to_wire()
    # The former physical layout, with its original stamped migration chain and unchanged rows.
    desk.data.db.execute("ALTER TABLE market_events DROP COLUMN event_at")
    desk.data.db.execute("ALTER TABLE market_events DROP COLUMN available_at")
    desk.data.db.execute("DELETE FROM schema_migrations WHERE version = (SELECT MAX(version) FROM schema_migrations)")
    desk.data.close()
    with DatasetStore(path, desk.research) as migrated:
        assert migrated.market.open(ACCESS, before.receipt) == before
        row = migrated.db.execute("SELECT event_at, available_at FROM market_events").fetchone()
        assert tuple(row) == (None, None)


def test_a_clock_rollback_cannot_admit_a_correction_before_its_predecessor() -> None:
    desk = MarketDesk()
    day = "2026-03-06"
    first = quote(EQUITY, day, "12.30")
    desk.add("first-admitted-late", EQUITY, first, at="2026-03-14T22:00:00Z")
    corrected = quote(EQUITY, day, "12.40", published="2026-03-11T21:00:00Z", vintage="correction", revision=2)
    refuses(
        "market_revision_admission_backdated",
        desk.add,
        "rollback-correction",
        EQUITY,
        corrected,
        at="2026-03-12T22:00:00Z",
    )
    desk.clock.now = "2026-03-18T00:00:00Z"
    earlier = ask(start=day, end=day, cutoff="2026-03-13T21:00:00Z")
    assert desk.market.select(ACCESS, EQUITY.series_id, earlier).records == ()
    later = earlier.model_copy(update={"cutoff": "2026-03-15T21:00:00Z"})
    assert desk.market.select(ACCESS, EQUITY.series_id, later).records[0].record == first


def test_generated_calendar_closes_keep_local_hours_across_dst_and_exceptions() -> None:
    calendar = MarketCalendar(
        calendar_id="synthetic-NY",
        revision="v1",
        timezone="America/New_York",
        holidays=("2026-03-09",),
        special_closes={"2026-10-31": "12:15"},
    )
    local = ZoneInfo(calendar.timezone)
    for first in (date(2026, 2, 20), date(2026, 10, 20)):
        for shift in range(32):
            day = first + timedelta(days=shift)
            actual = calendar.close(day)
            if day == date(2026, 10, 31):
                assert actual == "2026-10-31T16:15:00Z"
            elif day.weekday() >= 5 or day == date(2026, 3, 9):
                assert actual is None
            else:
                assert actual is not None
                timestamp = parse_timestamp(actual)
                local_close = timestamp.astimezone(local)
                assert (local_close.date(), local_close.hour, local_close.minute) == (day, 16, 0)
                is_summer = date(2026, 3, 8) <= day < date(2026, 11, 1)
                assert timestamp.hour == (20 if is_summer else 21)


def test_generated_fx_quotes_invert_as_exact_reciprocals() -> None:
    for scale in (10, 100, 1000):
        for numerator in range(1, 257, 7):
            places = len(str(scale)) - 1
            amount = f"{numerator // scale}.{numerator % scale:0{places}d}"
            value = MarketValue(unit=FX.unit, amount=amount)
            inverse, unit = inverse_fx(FX, value)
            assert inverse * Fraction(numerator, scale) == 1
            assert unit == f"{FX.base_currency}/{FX.quote_currency}"

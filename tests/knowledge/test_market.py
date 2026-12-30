"""Public and received clocks, lane separation, and current rights on market windows."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from fractions import Fraction
from pathlib import Path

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
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.datasets import DatasetStore
from gefi_model.knowledge.market_records import (
    MarketCalendar,
    MarketReceipt,
    MarketRecord,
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

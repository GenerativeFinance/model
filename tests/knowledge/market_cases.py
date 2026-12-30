"""Public-safe invented daily market and macro tapes for evaluation and inference (#258)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from knowledge_support import FakeClock, right, source, store

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.market_records import (
    Dividend,
    MarketCalendar,
    MarketRecord,
    MarketRequest,
    MarketSeries,
    MarketTape,
    MarketValue,
    Membership,
    Roll,
    Split,
)

PURPOSE = "market_rehearsal"
ACCESS = Access(
    "importer",
    "synthetic-market",
    frozenset({PURPOSE}),
    frozenset({"market:as_received", "market:as_published", "market:latest", "market:adjusted", "market:simulated"}),
)
REVIEWER = replace(ACCESS, principal="reviewer")
NY = MarketCalendar(
    calendar_id="SYN-NY",
    revision="v1",
    timezone="America/New_York",
    holidays=("2026-03-10",),
    special_closes={"2026-03-13": "13:00"},
)
LONDON = MarketCalendar(
    calendar_id="SYN-LONDON",
    revision="v1",
    timezone="Europe/London",
    closes_at="16:30",
)
JP = MarketCalendar(calendar_id="SYN-JP", revision="v1", timezone="Asia/Tokyo", closes_at="15:30")


def series(**changes: Any) -> MarketSeries:
    return MarketSeries.model_validate(
        {
            "series_id": "equity-close",
            "instrument": "SYN-EQ",
            "metric": "close",
            "asset": "equity",
            "provider": "synthetic-feed",
            "geography": "US",
            "calendar": NY,
            "unit": "USD",
            "purposes": (PURPOSE,),
            "uses": ("research", "retrieval", "computation", "training"),
            "integration": Integration.MOCK,
            **changes,
        }
    )


EQUITY = series()
ADJUSTED = series(series_id="equity-adjusted", basis="split_adjusted")
FX = series(
    series_id="fx-close",
    instrument="SYN-EUR-USD",
    geography="EU",
    asset="fx",
    calendar=LONDON,
    unit="USD/EUR",
    base_currency="EUR",
    quote_currency="USD",
)
RATE = series(
    series_id="rate-close",
    instrument="SYN-JGB",
    geography="JP",
    asset="rate",
    calendar=JP,
    unit="percent",
    tenor="10Y",
)
FUTURE = series(series_id="future-close", instrument="SYN-OIL", asset="future", unit="USD/bbl")
COMMODITY = series(series_id="commodity-close", instrument="SYN-GOLD", asset="commodity", unit="USD/oz")
MACRO = series(series_id="macro-release", instrument="SYN-CPI", metric="cpi", asset="macro", unit="index")


def ask(**changes: Any) -> MarketRequest:
    return MarketRequest.model_validate(
        {
            "mode": "as_received",
            "role": "input",
            "purpose": PURPOSE,
            "use": "computation",
            "start": "2026-03-06",
            "end": "2026-03-11",
            "cutoff": "2026-03-11T21:00:00Z",
            "resolution": "intraday",
            **changes,
        }
    )


def quote(
    spec: MarketSeries,
    day: str,
    amount: str | None,
    *,
    published: str | None = None,
    published_on: str | None = None,
    vintage: str = "first",
    revision: int = 1,
    period_start: str | None = None,
    simulated: bool = False,
    adjusted_through: str | None = None,
) -> MarketRecord:
    return MarketRecord(
        effective_on=day,
        reference_start=period_start,
        published_at=published or (day + "T21:00:00Z" if published_on is None else None),
        published_on=published_on,
        vintage=vintage,
        revision=revision,
        simulated=simulated,
        payload=MarketValue(
            unit=spec.unit,
            amount=amount,
            status="reported" if amount is not None else "missing",
            adjusted_through=adjusted_through,
        ),
    )


class MarketDesk:
    def __init__(self, path: Path | str = ":memory:") -> None:
        self.clock = FakeClock("2026-03-18T00:00:00Z")
        self.research = store(clock=self.clock)
        self.data = DatasetStore(path, self.research)
        self.market = self.data.market

    def raw(self, spec: MarketSeries, *records: MarketRecord, access: Access = ACCESS) -> bytes:
        return canonical_bytes(
            MarketTape(
                records=records,
                series_sha256=spec.identity(),
                tenant=access.tenant,
                project=self.research.policy.project,
            ).to_wire()
        )

    def stage(
        self,
        name: str,
        spec: MarketSeries,
        raw: bytes,
        *,
        at: str,
        access: Access = ACCESS,
        rights: tuple[str, ...] = ("storage", "index", "rag", "commercial", "training"),
    ) -> tuple[str, str]:
        self.clock.now = at
        seal = sha256_hex(raw)
        self.research.register_source(source(name, content_sha256=seal))
        for kind in rights:
            self.research.decide_right(right(kind, name))
        return self.market.load(access, spec.series_id, name, "r1", raw), seal

    def add(
        self,
        name: str,
        spec: MarketSeries,
        *rows: MarketRecord,
        at: str,
        access: Access = ACCESS,
    ) -> str:
        self.market.define(access, spec)
        batch, seal = self.stage(name, spec, self.raw(spec, *rows, access=access), at=at, access=access)
        self.market.decide(replace(access, principal="reviewer"), batch, admit=True, content_sha256=seal)
        return batch


def seed(desk: MarketDesk, *, future_split: int = 2, corrected_index: str = "202.05") -> None:
    desk.add(
        "syn-equity-start",
        EQUITY,
        quote(EQUITY, "2026-03-06", "118.40"),
        MarketRecord(
            effective_on="2026-03-06",
            published_at="2026-03-06T15:00:00Z",
            vintage="register-1",
            payload=Membership(universe="SYN-100", state="added"),
        ),
        at="2026-03-06T21:15:00Z",
    )
    desk.add("syn-fx", FX, quote(FX, "2026-03-09", "1.25", published="2026-03-09T16:30:00Z"), at="2026-03-09T16:35:00Z")
    desk.add(
        "syn-jgb", RATE, quote(RATE, "2026-03-09", "1.83", published="2026-03-09T06:30:00Z"), at="2026-03-09T06:35:00Z"
    )
    desk.add("syn-commodity", COMMODITY, quote(COMMODITY, "2026-03-09", "2219.01"), at="2026-03-09T21:15:00Z")
    desk.add(
        "syn-macro-first",
        MACRO,
        quote(MACRO, "2026-02-28", "200.10", published_on="2026-03-09", period_start="2026-02-01"),
        at="2026-03-11T17:00:00Z",
    )
    desk.add(
        "syn-equity-late",
        EQUITY,
        quote(EQUITY, "2026-03-09", "120.00", published="2026-03-09T20:00:00Z"),
        at="2026-03-12T12:00:00Z",
    )
    desk.add(
        "syn-futures",
        FUTURE,
        quote(FUTURE, "2026-03-11", "74.30"),
        MarketRecord(
            effective_on="2026-03-12",
            published_at="2026-03-11T18:00:00Z",
            vintage="roll-notice",
            payload=Roll(outgoing="SYN-OIL-MAR26", incoming="SYN-OIL-APR26"),
        ),
        at="2026-03-12T12:00:00Z",
    )
    desk.add(
        "syn-equity-actions",
        EQUITY,
        MarketRecord(
            effective_on="2026-03-12",
            published_at="2026-03-11T18:00:00Z",
            vintage="split-notice",
            payload=Split(new_shares=future_split, old_shares=1),
        ),
        MarketRecord(
            effective_on="2026-03-12",
            published_at="2026-03-11T18:00:00Z",
            vintage="dividend-notice",
            payload=Dividend(per_share="0.35", currency="USD"),
        ),
        MarketRecord(
            effective_on="2026-03-16",
            published_at="2026-03-11T18:00:00Z",
            vintage="register-2",
            payload=Membership(universe="SYN-100", state="delisted"),
        ),
        at="2026-03-12T15:00:00Z",
    )
    desk.add(
        "syn-equity-adjusted",
        ADJUSTED,
        quote(
            ADJUSTED, "2026-03-09", "60.00", published="2026-03-12T20:00:00Z", adjusted_through="2026-03-12T13:30:00Z"
        ),
        at="2026-03-12T20:15:00Z",
    )
    desk.add(
        "syn-macro-revision",
        MACRO,
        quote(
            MACRO,
            "2026-02-28",
            corrected_index,
            published="2026-03-15T13:30:00Z",
            vintage="second",
            revision=2,
            period_start="2026-02-01",
        ),
        at="2026-03-16T13:00:00Z",
    )
    desk.clock.now = "2026-03-18T00:00:00Z"


def fixture_bytes() -> bytes:
    """Emit the stable interchange fixture from the same API that the tests exercise."""
    desk = MarketDesk()
    try:
        seed(desk)
        macro = {"start": "2026-02-28", "end": "2026-02-28", "resolution": "day"}
        window = ask(end="2026-03-16", cutoff="2026-03-17T10:00:00Z")
        vectors = {
            "equity_input": (EQUITY, ask()),
            "equity_events_and_raw": (EQUITY, window),
            "equity_adjusted": (ADJUSTED, window),
            "fx": (FX, ask()),
            "bond_tenor": (RATE, ask()),
            "futures_roll": (FUTURE, window),
            "commodity": (COMMODITY, ask()),
            "macro_published": (MACRO, ask(**macro, mode="as_published", role="research")),
            "macro_received": (MACRO, ask(**macro)),
            "macro_latest_target": (MACRO, ask(**macro, mode="latest", role="target")),
        }
        return (
            canonical_bytes(
                {
                    "format": "gefi.market-fixture.v1",
                    "integration": "mock",
                    "windows": {
                        name: desk.market.select(ACCESS, spec.series_id, query).to_wire()
                        for name, (spec, query) in vectors.items()
                    },
                }
            )
            + b"\n"
        )
    finally:
        desk.data.close()
        desk.research.close()

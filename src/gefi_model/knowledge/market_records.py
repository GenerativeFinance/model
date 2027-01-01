"""Versioned records for daily market observations and dated reference-period releases."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer, model_validator
from pydantic.json_schema import JsonSchemaValue

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Digest,
    Identifier,
    Integration,
    Model,
    Timestamp,
    format_timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.policy import Refused
from gefi_model.knowledge.products import DataUse

MarketMode = Literal["as_published", "as_received", "latest"]
MarketRole = Literal["input", "target", "research"]
Amount = Annotated[str, Field(pattern=r"^-?(0|[1-9][0-9]{0,20})(\.[0-9]{1,12})?$(?!\n)")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$(?!\n)")]
Close = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$(?!\n)")]


def _day(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value or not "1900-01-01" <= value <= "2299-12-31":
        raise ValueError("use an ISO date from 1900 through 2299")
    return value


Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$(?!\n)"), AfterValidator(_day)]


def local_instant(day: date, clock: time, zone: ZoneInfo) -> str:
    """Resolve a wall clock only if it denotes a unique instant in its declared timezone."""
    wall = datetime.combine(day, clock)
    first, second = (wall.replace(tzinfo=zone, fold=fold) for fold in (0, 1))
    if first.utcoffset() != second.utcoffset() or first.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != wall:
        raise Refused("market_clock_ambiguous")
    return format_timestamp(first)


class MarketCalendar(Model):
    calendar_id: Identifier
    revision: Identifier
    timezone: Identifier
    weekdays: tuple[Annotated[int, Field(ge=0, le=6)], ...] = (0, 1, 2, 3, 4)
    closes_at: Close = "16:00"
    holidays: tuple[Day, ...] = ()
    special_closes: dict[Day, Close] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _calendar(self) -> Self:
        if self.timezone != "UTC" and "/" not in self.timezone:
            raise inconsistent("calendar needs an IANA timezone")
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise inconsistent("calendar needs an IANA timezone") from None
        if len(set(self.weekdays)) != len(self.weekdays):
            raise inconsistent("calendar weekdays must be unique")
        require_unique(self.holidays, "holiday")
        if not self.weekdays or set(self.holidays) & self.special_closes.keys():
            raise inconsistent("calendar needs trading weekdays and one rule per exceptional day")
        return self

    def close(self, day: date) -> str | None:
        key = day.isoformat()
        special = self.special_closes.get(key)
        if special is None and (day.weekday() not in self.weekdays or key in self.holidays):
            return None
        return local_instant(day, time.fromisoformat(special or self.closes_at), ZoneInfo(self.timezone))


class MarketSeries(Model):
    series_id: Identifier
    instrument: Identifier
    metric: Identifier
    asset: Literal["equity", "fx", "rate", "commodity", "future", "macro"]
    provider: Identifier
    geography: Identifier
    calendar: MarketCalendar
    unit: Identifier
    basis: Literal["raw", "split_adjusted", "total_return", "roll_adjusted"] = "raw"
    base_currency: Currency | None = None
    quote_currency: Currency | None = None
    tenor: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,2}[DWMY]$(?!\n)")] | None = None
    purposes: Annotated[tuple[Identifier, ...], Field(min_length=1)]
    uses: Annotated[tuple[DataUse, ...], Field(min_length=1)]
    integration: Integration

    @model_validator(mode="after")
    def _shape(self) -> Self:
        require_unique(self.purposes, "purpose")
        require_unique(self.uses, "use")
        if self.asset == "fx":
            if not self.base_currency or not self.quote_currency or self.base_currency == self.quote_currency:
                raise inconsistent("FX requires distinct base and quote currencies")
            if self.unit != f"{self.quote_currency}/{self.base_currency}":
                raise inconsistent("FX unit is quote currency per base currency")
        elif self.base_currency or self.quote_currency:
            raise inconsistent("quote direction belongs to FX")
        if (self.asset == "rate") != (self.tenor is not None):
            raise inconsistent("rates require a tenor, other assets omit it")
        if (self.basis in ("split_adjusted", "total_return") and self.asset != "equity") or (
            self.basis == "roll_adjusted" and self.asset != "future"
        ):
            raise inconsistent("adjustment basis does not apply to this asset")
        return self

    def semantic_key(self) -> str:
        # Keep different providers separate, but do not admit a second ID for the same provider's economic series.
        return digest(
            [
                self.provider.casefold(),
                self.instrument.casefold(),
                self.metric.casefold(),
                self.asset,
                self.geography.casefold(),
                self.basis,
                self.calendar.revision,
                self.base_currency,
                self.quote_currency,
                self.tenor,
            ]
        )

    def identity(self) -> str:
        return digest(self.to_wire())


class MarketValue(Model):
    kind: Literal["value"] = "value"
    unit: Identifier
    amount: Amount | None = None
    status: Literal["reported", "missing", "withdrawn"] = "reported"
    adjusted_through: Timestamp | None = None

    @model_validator(mode="after")
    def _value(self) -> Self:
        if (self.status == "reported") != (self.amount is not None):
            raise inconsistent("reported values need amounts, missing or withdrawn values must be null")
        return self


class Split(Model):
    kind: Literal["split"] = "split"
    new_shares: Annotated[int, Field(gt=0, le=1_000_000)]
    old_shares: Annotated[int, Field(gt=0, le=1_000_000)]


class Dividend(Model):
    kind: Literal["dividend"] = "dividend"
    per_share: Amount
    currency: Currency

    @model_validator(mode="after")
    def _amount(self) -> Self:
        if Decimal(self.per_share) < 0:
            raise inconsistent("cash dividend cannot be negative")
        return self


class Roll(Model):
    kind: Literal["roll"] = "roll"
    outgoing: Identifier
    incoming: Identifier

    @model_validator(mode="after")
    def _contracts(self) -> Self:
        if self.outgoing == self.incoming:
            raise inconsistent("a roll must identify distinct contracts")
        return self


class Membership(Model):
    kind: Literal["membership"] = "membership"
    universe: Identifier
    state: Literal["added", "removed", "delisted"]


Payload = Annotated[MarketValue | Split | Dividend | Roll | Membership, Field(discriminator="kind")]


_OPTIONAL_CLOCKS = ("event_at", "available_at")


def _wire_optional_clocks(schema: JsonSchemaValue) -> None:
    schema["required"] = [name for name in schema.get("required", ()) if name not in _OPTIONAL_CLOCKS]


class MarketRecord(Model):
    """One exact vintage of a value or dated event, with a separate reference and publication clock."""

    model_config = ConfigDict(json_schema_extra=_wire_optional_clocks)

    effective_on: Day
    reference_start: Day | None = None
    event_at: Timestamp | None = None
    available_at: Timestamp | None = None
    published_at: Timestamp | None = None
    published_on: Day | None = None
    vintage: Identifier
    revision: Annotated[int, Field(ge=1, le=2**31 - 1)] = 1
    simulated: bool = False
    payload: Payload

    @model_validator(mode="after")
    def _dates(self) -> Self:
        if (self.published_at is None) == (self.published_on is None):
            raise inconsistent("give exactly one public timestamp or local publication date")
        if self.reference_start is not None and (
            self.reference_start > self.effective_on or not isinstance(self.payload, MarketValue)
        ):
            raise inconsistent("a value's reference period must start on or before its end")
        return self

    @model_serializer(mode="wrap")
    def _wire_clocks(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]
        """Keep existing v1 tape and receipt digests exact when no new clocks were supplied."""
        # Without a return annotation, Pydantic keeps the declared model fields in the serialization schema.
        fields: dict[str, Any] = handler(self)
        for name in _OPTIONAL_CLOCKS:
            if fields.get(name) is None:
                fields.pop(name, None)
        return fields

    def slot(self) -> str:
        if isinstance(self.payload, Membership):
            return f"membership:{self.payload.universe}"
        return self.payload.kind

    def public_from(self, series: MarketSeries) -> str:
        """When a public observation can be used, including the provider's distribution clock."""
        published = self.published_from(series)
        return max(published, self.available_at) if self.available_at is not None else published

    def published_from(self, series: MarketSeries) -> str:
        """Conservative public release boundary for publication-only research."""
        if self.published_at is not None:
            return self.published_at
        if self.published_on is None:
            raise Refused("market_publication_unknown")
        tomorrow = date.fromisoformat(self.published_on) + timedelta(days=1)
        return local_instant(tomorrow, time(), ZoneInfo(series.calendar.timezone))


class MarketTape(Model):
    """The registered source bytes for one series, bound to its exact metadata and policy."""

    format: Literal["gefi.market-tape.v1"] = "gefi.market-tape.v1"
    tenant: Identifier
    project: Identifier
    series_sha256: Digest
    records: Annotated[tuple[MarketRecord, ...], Field(min_length=1, max_length=100_000)]


class MarketRequest(Model):
    mode: MarketMode
    role: MarketRole
    purpose: Identifier
    use: DataUse
    start: Day
    end: Day
    cutoff: Timestamp
    resolution: Literal["day", "intraday"]
    simulation: Literal["observed", "simulated"] = "observed"

    @model_validator(mode="after")
    def _window(self) -> Self:
        days = (date.fromisoformat(self.end) - date.fromisoformat(self.start)).days
        if not 0 <= days <= 3660:
            raise inconsistent("request a window between one day and 3661 days inclusive")
        return self


class SelectedRecord(Model):
    record: MarketRecord
    source: Identifier
    source_revision: Identifier
    content_sha256: Digest
    received_at: Timestamp
    admitted_at: Timestamp

    def usable_from(self, series: MarketSeries) -> str:
        """When this admitted observation can first be used as a feature."""
        return max(self.record.public_from(series), self.record.event_at or "", self.received_at, self.admitted_at)


class MarketReceipt(Model):
    """A re-openable identity. It makes no claim that its contents remain permitted."""

    format: Literal["gefi.market-receipt.v1"] = "gefi.market-receipt.v1"
    series_id: Identifier
    series_sha256: Digest
    tenant: Identifier
    project: Identifier
    request: MarketRequest
    data_sha256: Digest
    authority_sha256: Digest
    integration: Integration


class MarketWindow(Model):
    receipt: MarketReceipt
    series: MarketSeries
    records: tuple[SelectedRecord, ...]
    missing_sessions: tuple[Day, ...]


def inverse_fx(series: MarketSeries, value: MarketValue) -> tuple[Fraction, str]:
    """Return an exact reciprocal and its unit. The original observation and its lineage stay intact."""
    if series.asset != "fx" or value.unit != series.unit or value.amount is None:
        raise inconsistent("FX inversion requires a reported quote in the series unit")
    amount = Fraction(Decimal(value.amount))
    if amount <= 0:
        raise inconsistent("FX quotes must be positive")
    return 1 / amount, f"{series.base_currency}/{series.quote_currency}"

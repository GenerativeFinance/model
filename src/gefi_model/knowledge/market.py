"""Private market tapes and point-in-time windows in the existing dataset store (issue #258)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from gefi_model.canonical import MAX_DOCUMENT_BYTES, digest, sha256_hex, strict_loads
from gefi_model.contracts.common import Integration, parse_timestamp
from gefi_model.errors import ContractError
from gefi_model.knowledge.market_records import (
    Dividend,
    MarketReceipt,
    MarketRecord,
    MarketRequest,
    MarketSeries,
    MarketTape,
    MarketValue,
    MarketWindow,
    Membership,
    Roll,
    SelectedRecord,
    Split,
)
from gefi_model.knowledge.policy import Refused, identifier, require, same

if TYPE_CHECKING:
    from gefi_model.knowledge.datasets import Access, DatasetStore

MARKET = """
CREATE TABLE market_series (
  tenant TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL, meaning TEXT NOT NULL, body TEXT NOT NULL,
  PRIMARY KEY (tenant, project, id), UNIQUE (tenant, project, meaning)
) STRICT;
CREATE TABLE market_batches (
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL, series TEXT NOT NULL,
  source TEXT NOT NULL UNIQUE, source_revision TEXT NOT NULL, content_sha256 TEXT NOT NULL,
  producer TEXT NOT NULL, policy TEXT NOT NULL, received_at TEXT NOT NULL, admitted_at TEXT,
  state TEXT NOT NULL CHECK (state IN ('candidate', 'admitted', 'rejected', 'purged')), pending BLOB,
  FOREIGN KEY (tenant, project, series) REFERENCES market_series (tenant, project, id)
) STRICT;
CREATE TABLE market_events (
  tenant TEXT NOT NULL, project TEXT NOT NULL, series TEXT NOT NULL, simulated INTEGER NOT NULL,
  day TEXT NOT NULL, slot TEXT NOT NULL, version INTEGER NOT NULL, vintage TEXT NOT NULL,
  public_from TEXT NOT NULL, date_only INTEGER NOT NULL, reference_start TEXT,
  batch TEXT NOT NULL REFERENCES market_batches, body TEXT,
  PRIMARY KEY (tenant, project, series, simulated, day, slot, version),
  UNIQUE (tenant, project, series, simulated, day, slot, vintage)
) STRICT, WITHOUT ROWID;
CREATE INDEX market_events_batch ON market_events (batch);
CREATE TRIGGER market_series_no_update BEFORE UPDATE ON market_series
  BEGIN SELECT RAISE(ABORT, 'market_series_immutable'); END;
CREATE TRIGGER market_series_no_delete BEFORE DELETE ON market_series
  BEGIN SELECT RAISE(ABORT, 'market_series_immutable'); END;
CREATE TRIGGER market_series_no_replace BEFORE INSERT ON market_series WHEN EXISTS (
  SELECT 1 FROM market_series WHERE tenant = NEW.tenant AND project = NEW.project
    AND (id = NEW.id OR meaning = NEW.meaning)
) BEGIN SELECT RAISE(ABORT, 'market_series_immutable'); END;
"""

MARKET_CLOCKS = """
ALTER TABLE market_events ADD COLUMN event_at TEXT;
ALTER TABLE market_events ADD COLUMN available_at TEXT;
"""

_NEXT = """
SELECT e.version, e.public_from, e.reference_start, e.event_at, b.admitted_at
FROM market_events e JOIN market_batches b ON e.batch = b.id
WHERE e.tenant = ? AND e.project = ? AND e.series = ? AND e.simulated = ? AND e.day = ? AND e.slot = ?
ORDER BY e.version DESC LIMIT 1
"""
_WINDOW = """
SELECT e.day, e.slot, e.body, e.date_only, b.*
FROM market_events e JOIN market_batches b ON e.batch = b.id
WHERE e.tenant = ? AND e.project = ? AND e.series = ? AND e.simulated = ? AND e.day BETWEEN ? AND ?
  AND e.public_from <= ? AND b.admitted_at <= ?
  AND (NOT ? OR b.admitted_at <= ?)
  AND (e.event_at IS NULL OR e.event_at <= ?)
  AND (? OR e.available_at IS NULL OR e.available_at <= ?)
ORDER BY e.day, e.slot, e.version DESC
LIMIT 200001
"""


class MarketStore:
    """The authenticated caller provides Access. This class never accepts identity or clearances from a tape."""

    def __init__(self, data: DatasetStore) -> None:
        self._data = data
        self._db = data.db
        self._research = data.research

    @property
    def _project(self) -> str:
        return self._research.policy.project

    def define(self, access: Access, series: MarketSeries) -> None:
        self._research.policy.check("producers", access.principal)
        identifier(access.tenant)
        require(series.integration == self._data.integration, "market_integration_mismatch")
        _permit_series(access, series)
        with self._data.transaction():
            known = self._find_series(access, series.series_id)
            if known is not None:
                require(known == series, "market_series_conflict")
                return
            try:
                self._db.execute(
                    "INSERT INTO market_series VALUES (?, ?, ?, ?, ?)",
                    (access.tenant, self._project, series.series_id, series.semantic_key(), series.model_dump_json()),
                )
            except sqlite3.IntegrityError:
                raise Refused("market_series_alias") from None
            self._data._audit(
                access.principal, "market_series_defined", series.series_id, {"series": series.identity()}
            )

    def _find_series(self, access: Access, series_id: str) -> MarketSeries | None:
        row = self._data.row(
            "SELECT body FROM market_series WHERE tenant = ? AND project = ? AND id = ?",
            access.tenant,
            self._project,
            series_id,
        )
        return MarketSeries.model_validate_json(row["body"]) if row else None

    def _series(self, access: Access, series_id: str) -> MarketSeries:
        found = self._find_series(access, series_id)
        if found is None:
            raise Refused("market_series_unknown")
        return found

    def load(self, access: Access, series_id: str, source: str, revision: str, raw: bytes) -> str:
        """Stage an exact registered tape, with receipt time set by the store's trusted clock."""
        self._research.policy.check("producers", access.principal)
        series = self._series(access, series_id)
        _permit_series(access, series)
        require(0 < len(raw) <= MAX_DOCUMENT_BYTES, "market_tape_size")
        identity = sha256_hex(raw)
        authority = self._research.audit_head()
        known = self._source(source, revision, "storage")
        require(known["content_sha256"] == identity, "content_differs_from_source")
        received = self._data.now
        tape = self._tape(raw, series, access.tenant)
        for record in tape.records:
            _valid_record(series, record, received)
            require(not record.simulated or "market:simulated" in access.clearances, "market_simulation_not_permitted")
        batch_id = digest([access.tenant, self._project, series_id, source, revision, identity])
        with self._data.transaction():
            old = self._data.row("SELECT id, state FROM market_batches WHERE source = ?", source)
            if old:
                require(old["id"] == batch_id and old["state"] != "purged", "market_source_already_loaded")
                return batch_id
            self._same_authority(authority)
            self._db.execute(
                "INSERT INTO market_batches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'candidate', ?)",
                (
                    batch_id,
                    access.tenant,
                    self._project,
                    series_id,
                    source,
                    revision,
                    identity,
                    access.principal,
                    self._research.policy.digest(),
                    received,
                    raw,
                ),
            )
            self._data._audit(access.principal, "market_tape_loaded", batch_id, {"content": identity})
        return batch_id

    def _source(self, source: str, revision: str, use: str) -> sqlite3.Row:
        problems = self._research.source_problems(source, revision, use)
        if problems:
            raise Refused(problems[0])
        row: sqlite3.Row = self._research.row(
            "SELECT content_sha256, observed_at FROM revisions WHERE source_id = ? AND revision = ?",
            source,
            revision,
        )
        return row

    def _tape(self, raw: bytes, series: MarketSeries, tenant: str) -> MarketTape:
        try:
            strict_loads(raw)
            tape = MarketTape.model_validate_json(raw)
        except (ContractError, ValidationError, ValueError, RecursionError):
            raise Refused("market_tape_invalid") from None
        require(
            (tape.tenant, tape.project, tape.series_sha256) == (tenant, self._project, series.identity()),
            "market_tape_scope_mismatch",
        )
        return tape

    def decide(self, access: Access, batch_id: str, *, admit: bool, content_sha256: str) -> None:
        """An independent reviewer decides against the exact bytes staged for this tenant."""
        self._research.policy.check("reviewers", access.principal)
        with self._data.transaction():
            batch = self._data.row(
                "SELECT * FROM market_batches WHERE id = ? AND tenant = ? AND project = ?",
                batch_id,
                access.tenant,
                self._project,
            )
            if batch is None:
                raise Refused("market_batch_unknown")
            require(batch["state"] == "candidate", "transition_refused")
            require(not same(batch["producer"], access.principal), "reviewer_is_author")
            require(batch["content_sha256"] == content_sha256, "market_review_content_differs")
            action = "rejected"
            approved = None
            if admit:
                approved = self._data.now
                require(approved >= batch["received_at"], "market_clock_rolled_back")
                self._index(access, batch, approved)
                action = "admitted"
            self._db.execute(
                "UPDATE market_batches SET state = ?, pending = NULL, admitted_at = ? WHERE id = ?",
                (action, approved, batch_id),
            )
            self._data._audit(access.principal, f"market_tape_{action}", batch_id, {"content": content_sha256})

    def _index(self, access: Access, batch: sqlite3.Row, admitted_at: str) -> None:
        authority = self._research.audit_head()
        known = self._source(batch["source"], batch["source_revision"], "storage")
        require(batch["policy"] == self._research.policy.digest(), "market_policy_changed")
        require(
            known["content_sha256"] == sha256_hex(batch["pending"]) == batch["content_sha256"],
            "content_differs_from_source",
        )
        series = self._series(access, batch["series"])
        _permit_series(access, series)
        tape = self._tape(batch["pending"], series, access.tenant)
        for record in sorted(tape.records, key=lambda row: (row.effective_on, row.slot(), row.revision)):
            require(not record.simulated or "market:simulated" in access.clearances, "market_simulation_not_permitted")
            public = record.published_from(series)
            key = (
                access.tenant,
                self._project,
                series.series_id,
                int(record.simulated),
                record.effective_on,
                record.slot(),
            )
            previous = self._data.row(_NEXT, *key)
            if previous is None:
                require(record.revision == 1, "market_revision_missing")
            else:
                require(record.revision == previous["version"] + 1, "market_revision_not_next")
                require(public > previous["public_from"], "market_revision_backdated")
                require(record.reference_start == previous["reference_start"], "market_reference_period_changed")
                require(record.event_at == previous["event_at"], "market_event_time_changed")
                require(
                    previous["admitted_at"] is None or admitted_at >= previous["admitted_at"],
                    "market_revision_admission_backdated",
                )
            try:
                self._db.execute(
                    "INSERT INTO market_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *key,
                        record.revision,
                        record.vintage,
                        public,
                        int(record.published_on is not None),
                        record.reference_start,
                        batch["id"],
                        record.model_dump_json(),
                        record.event_at,
                        record.available_at,
                    ),
                )
            except sqlite3.IntegrityError:
                raise Refused("market_duplicate_vintage") from None
        self._same_authority(authority)

    def select(self, access: Access, series_id: str, request: MarketRequest) -> MarketWindow:
        """Return one bounded window for one provider. No fallback or implicit price adjustment is applied."""
        from gefi_model.knowledge.datasets import RIGHTS_USE

        series = self._series(access, series_id)
        _permit(access, series, request)
        now = self._data.now
        require(request.cutoff < now, "cutoff_not_in_past")
        knowledge_cutoff = now if request.mode == "latest" else request.cutoff
        authority = self._research.audit_head()
        zone = ZoneInfo(series.calendar.timezone)
        local_day = parse_timestamp(request.cutoff).astimezone(zone).date()
        end = min(date.fromisoformat(request.end), local_day)
        start = date.fromisoformat(request.start)
        rows = self._db.execute(
            _WINDOW,
            (
                access.tenant,
                self._project,
                series_id,
                int(request.simulation == "simulated"),
                request.start,
                end.isoformat(),
                knowledge_cutoff,
                now,
                request.mode == "as_received",
                request.cutoff,
                request.cutoff,
                request.mode == "as_published",
                knowledge_cutoff,
            ),
        )
        checked: dict[str, list[object]] = {}
        selected: list[SelectedRecord] = []
        last = None
        for count, row in enumerate(rows, 1):
            require(count <= 200_000, "market_window_too_dense")
            key = (row["day"], row["slot"])
            if key == last:
                continue
            last = key
            if row["date_only"] and request.resolution == "intraday":
                continue
            if row["slot"] == "value" and series.asset != "macro":
                close = series.calendar.close(date.fromisoformat(row["day"]))
                if close is None or close > request.cutoff:
                    continue
            if row["id"] not in checked:
                use = RIGHTS_USE[request.use]
                source = self._source(row["source"], row["source_revision"], use)
                require(row["policy"] == self._research.policy.digest(), "market_policy_changed")
                require(source["content_sha256"] == row["content_sha256"], "content_differs_from_source")
                require(row["state"] == "admitted", "market_batch_unavailable")
                checked[row["id"]] = [
                    row["id"],
                    [
                        list(right)
                        for right in self._research.db.execute(
                            "SELECT kind, digest FROM rights WHERE source_id = ? AND revision = ? ORDER BY kind",
                            (row["source"], row["source_revision"]),
                        )
                    ],
                ]
            selected.append(
                SelectedRecord(
                    record=MarketRecord.model_validate_json(row["body"]),
                    source=row["source"],
                    source_revision=row["source_revision"],
                    content_sha256=row["content_sha256"],
                    received_at=row["received_at"],
                    admitted_at=row["admitted_at"],
                )
            )
        self._same_authority(authority)
        missing = _missing(series, request, start, end, selected)
        receipt = MarketReceipt(
            series_id=series_id,
            series_sha256=series.identity(),
            tenant=access.tenant,
            project=self._project,
            request=request,
            # Scope the economic digest to the selected rows. The authority digest below binds the entire
            # registered tape, so newer records in a replayed tape cannot change past economic values.
            data_sha256=digest([[item.record.to_wire() for item in selected], list(missing)]),
            authority_sha256=digest(
                [self._research.policy.digest(), sorted(checked.values(), key=lambda row: str(row[0]))]
            ),
            integration=series.integration,
        )
        # Recheck after computing the response, including rights that expired during this read.
        for item in {entry.source: entry for entry in selected}.values():
            self._source(item.source, item.source_revision, RIGHTS_USE[request.use])
        self._same_authority(authority)
        return MarketWindow(receipt=receipt, series=series, records=tuple(selected), missing_sessions=missing)

    def open(self, access: Access, receipt: MarketReceipt) -> MarketWindow:
        """Recheck a cached identity before using data. Never replay a stale or withdrawn window."""
        require(receipt.tenant == access.tenant and receipt.project == self._project, "market_series_unknown")
        window = self.select(access, receipt.series_id, receipt.request)
        require(window.receipt == receipt, "market_window_changed")
        return window

    def open_comparison(self, access: Access, receipts: tuple[MarketReceipt, ...]) -> tuple[MarketWindow, ...]:
        """Reopen all legs against the same source-rights snapshot."""
        require("market:compare" in access.clearances, "market_comparison_not_permitted")
        require(2 <= len(receipts) <= 3, "market_comparison_arity")
        authority = self._research.audit_head()
        windows = tuple(self.open(access, receipt) for receipt in receipts)
        self._same_authority(authority)
        return windows

    def _same_authority(self, head: str) -> None:
        require(head == self._research.audit_head(), "market_authority_changed")

    def purge_withdrawn(self, *, actor: str) -> tuple[str, ...]:
        """Erase inaccessible stored payloads; keep version positions so a read cannot resurrect earlier values."""
        policy = self._research.policy
        require(actor in policy.producers | policy.reviewers | policy.rights_officers, "role_not_authorized")
        purged = []
        with self._data.transaction():
            batches = self._db.execute(
                "SELECT id, source, source_revision FROM market_batches"
                " WHERE state IN ('candidate', 'admitted') ORDER BY id"
            )
            for batch, source, revision in batches:
                problems = self._research.source_problems(source, revision, "storage")
                if any(problem == "source_revoked" or problem.startswith("right_") for problem in problems):
                    self._db.execute("UPDATE market_events SET body = NULL WHERE batch = ?", (batch,))
                    self._db.execute(
                        "UPDATE market_batches SET state = 'purged', pending = NULL WHERE id = ?", (batch,)
                    )
                    self._data._audit(actor, "market_tape_purged", batch)
                    purged.append(batch)
        return tuple(purged)


def _permit_series(access: Access, series: MarketSeries) -> None:
    require(set(series.purposes) <= access.purposes, "purpose_not_permitted")
    require(series.basis == "raw" or "market:adjusted" in access.clearances, "market_adjustment_not_permitted")


def _permit(access: Access, series: MarketSeries, request: MarketRequest) -> None:
    require(request.purpose in access.purposes and request.purpose in series.purposes, "purpose_not_permitted")
    require(request.use in series.uses, "use_not_in_terms")
    require(f"market:{request.mode}" in access.clearances, "market_mode_not_permitted")
    require(series.basis == "raw" or "market:adjusted" in access.clearances, "market_adjustment_not_permitted")
    if request.simulation == "simulated":
        require("market:simulated" in access.clearances, "market_simulation_not_permitted")
    if request.role == "input" or request.use == "training":
        require(
            request.role == "input" and request.mode == "as_received" and request.simulation == "observed",
            "market_input_requires_observed_receipt",
        )
    if request.role == "target":
        require(request.use in ("research", "computation"), "market_target_use_refused")
    if request.mode == "latest":
        require(request.use in ("research", "computation"), "market_latest_use_refused")


def _valid_record(series: MarketSeries, record: MarketRecord, received: str) -> None:
    payload = record.payload
    public = record.published_from(series)
    zone = ZoneInfo(series.calendar.timezone)
    day = date.fromisoformat(record.effective_on)
    if record.published_on is None:
        require(public <= received, "market_publication_after_receipt")
    else:
        arrived_on = parse_timestamp(received).astimezone(zone).date().isoformat()
        require(record.published_on <= arrived_on, "market_publication_after_receipt")
    if record.available_at is not None:
        if record.published_on is None:
            available_after_publication = record.available_at >= public
        else:
            available_after_publication = (
                parse_timestamp(record.available_at).astimezone(zone).date().isoformat() >= record.published_on
            )
        require(available_after_publication, "market_availability_before_publication")
    if record.event_at is not None:
        require(parse_timestamp(record.event_at).astimezone(zone).date() == day, "market_event_day_mismatch")
    require(not record.simulated or series.integration == Integration.MOCK, "market_simulation_in_integrated_series")
    if isinstance(payload, MarketValue):
        require(payload.unit == series.unit, "market_unit_mismatch")
        if series.asset == "macro":
            released = record.published_on or parse_timestamp(public).astimezone(zone).date().isoformat()
            require(
                released >= record.effective_on and (record.event_at is None or record.event_at <= public),
                "market_release_before_reference",
            )
        else:
            close = series.calendar.close(day)
            require(close is not None and public >= close and received >= close, "market_value_before_close_or_closed")
            require(record.event_at is None or record.event_at == close, "market_value_event_off_close")
        if series.asset == "fx" and payload.amount is not None:
            require(Decimal(payload.amount) > 0, "market_fx_quote_not_positive")
        if series.basis == "raw":
            require(payload.adjusted_through is None, "market_raw_adjustment")
        else:
            require(
                payload.adjusted_through is not None
                and day <= parse_timestamp(payload.adjusted_through).astimezone(zone).date()
                and payload.adjusted_through <= public,
                "market_adjustment_after_publication_or_unknown",
            )
    elif isinstance(payload, Split | Dividend | Membership):
        require(series.asset == "equity" and series.basis == "raw", "market_equity_event_mismatch")
        if isinstance(payload, Dividend):
            require(payload.currency == series.unit, "market_dividend_currency_mismatch")
    elif isinstance(payload, Roll):
        require(series.asset == "future" and series.basis == "raw", "market_roll_event_mismatch")


def _missing(
    series: MarketSeries,
    request: MarketRequest,
    start: date,
    end: date,
    rows: list[SelectedRecord],
) -> tuple[str, ...]:
    seen = {
        row.record.effective_on
        for row in rows
        if isinstance(row.record.payload, MarketValue) and row.record.payload.status == "reported"
    }
    # Macro releases are irregular. Missing periods must be named by the source rather than inferred from weekdays.
    if series.asset == "macro":
        return tuple(
            row.record.effective_on
            for row in rows
            if isinstance(row.record.payload, MarketValue) and row.record.payload.status != "reported"
        )
    wanted = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        close = series.calendar.close(day)
        if close is not None and close <= request.cutoff and day.isoformat() not in seen:
            wanted.append(day.isoformat())
    return tuple(wanted)

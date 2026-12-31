"""Private, append-only observation and receipt storage for the shadow monitor."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, sha256_hex, strict_loads
from gefi_model.contracts.common import Model
from gefi_model.errors import PolicyError
from gefi_model.ops.common import CHAIN, ChainStore, Clock, outside_git
from gefi_model.ops.monitoring_records import Forecast, MonitorReport, Observation, Outcome
from gefi_model.policy.common import has_secret

MAX_BATCH = 1024
_TABLES = """
CREATE TABLE observations (
  event TEXT NOT NULL, revision INTEGER NOT NULL, at INTEGER NOT NULL, recorded INTEGER NOT NULL,
  batch INTEGER NOT NULL, ordinal INTEGER NOT NULL, identity TEXT NOT NULL, body BLOB NOT NULL,
  PRIMARY KEY (event, revision), UNIQUE (batch, ordinal)
) WITHOUT ROWID;
CREATE INDEX forecast_windows ON observations (at, event) WHERE revision = 0;
CREATE TRIGGER monitor_obs_no_update BEFORE UPDATE ON observations BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER monitor_obs_no_delete BEFORE DELETE ON observations BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TABLE decisions (key TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE,
  degraded INTEGER NOT NULL, alert_at INTEGER, FOREIGN KEY (seq) REFERENCES chain (seq));
CREATE INDEX monitoring_alerts ON decisions (alert_at) WHERE alert_at IS NOT NULL;
CREATE INDEX monitoring_degraded ON decisions (degraded) WHERE degraded = 1;
CREATE TRIGGER monitor_dec_no_update BEFORE UPDATE ON decisions BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER monitor_dec_no_delete BEFORE DELETE ON decisions BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""
_WINDOW = """
SELECT p.identity, p.body, l.identity, l.body
FROM observations p
LEFT JOIN observations l ON l.event = p.event AND l.revision = (
  SELECT x.revision FROM observations x
  WHERE x.event = p.event AND x.revision > 0 AND x.recorded <= ?
  ORDER BY x.revision DESC LIMIT 1
)
WHERE p.revision = 0 AND p.at >= ? AND p.at < ? AND p.recorded <= ?
ORDER BY p.at, p.event
"""


class MonitorError(PolicyError):
    def __init__(self, code: str) -> None:
        super().__init__(code, code.replace("_", " "))


def require(condition: object, code: str) -> None:
    if not condition:
        raise MonitorError(code)


def fields(item: Observation) -> tuple[str, int, int]:
    if isinstance(item, Forecast):
        return item.id, 0, item.predicted_at
    return item.prediction, item.revision, item.released_at


def _parse[T: Model](kind: type[T], raw: bytes) -> T:
    try:
        return kind.model_validate_json(raw)
    except ValidationError:
        raise MonitorError("monitor_integrity_failed") from None


class MonitorStore(ChainStore):
    schema = CHAIN + _TABLES

    def __init__(self, path: Path, *, clock: Clock, feed: str, expected_head: str | None) -> None:
        self.feed = feed
        self._lock = RLock()
        self._seen: tuple[int, str] | None = None
        # Reject worktree paths, but preserve the caller's path for the private-file symlink checks.
        outside_git(path)
        require(not path.is_symlink(), "monitor_path_invalid")
        require(expected_head is None or path.is_file(), "monitor_checkpoint_missing")
        super().__init__(path, clock=clock)
        with self.write() as conn:
            if self.last(conn) == (0, None):
                require(expected_head is None, "monitor_checkpoint_missing")
                self._append(conn, {"kind": "origin", "feed": feed})
            else:
                require(expected_head is not None, "monitor_checkpoint_required")
            self._verify(conn, expected_head)

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            with super().write() as conn:
                self._check_seen(conn)
                yield conn
                seq, identity = self.last(conn)
            if identity is not None:
                self._seen = (seq, identity)

    def _check_seen(self, conn: sqlite3.Connection) -> None:
        if self._seen is None:
            return
        seq, identity = self._seen
        require(
            conn.execute("SELECT digest FROM chain WHERE seq = ?", (seq,)).fetchone() == (identity,),
            "monitor_checkpoint_missing",
        )

    def head(self) -> tuple[int, str | None]:
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN")
            self._check_seen(conn)
            seq, identity = self.last(conn)
            if identity is not None:
                self._seen = (seq, identity)
            return seq, identity

    def verify(self, expected_head: str) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN")
            self._check_seen(conn)
            self._verify(conn, expected_head)

    def _verify(self, conn: sqlite3.Connection, expected_head: str | None) -> None:
        require(conn.execute("SELECT seq, digest FROM anchor").fetchone() == (0, None), "monitor_integrity_failed")
        observations = decisions = 0
        for _, body in self.walk(conn, expected_head):
            seq, kind = body["seq"], body.get("kind")
            if seq == 1:
                require(kind == "origin" and body.get("feed") == self.feed, "monitor_feed_mismatch")
            elif kind == "observations":
                bits = hashlib.sha256()
                count = 0
                for event, rev, at, recorded, ordinal, identity, raw in conn.execute(
                    "SELECT event, revision, at, recorded, ordinal, identity, body FROM observations"
                    " WHERE batch = ? ORDER BY ordinal",
                    (seq,),
                ):
                    item: Observation = _parse(Forecast, raw) if rev == 0 else _parse(Outcome, raw)
                    require(
                        count == ordinal
                        and (event, rev, at) == fields(item)
                        and recorded == body["recorded"]
                        and item.feed_sha256 == self.feed
                        and sha256_hex(raw) == identity,
                        "monitor_integrity_failed",
                    )
                    bits.update(bytes.fromhex(identity))
                    count += 1
                require(
                    count == body.get("count") and bits.hexdigest() == body.get("observations_sha256"),
                    "monitor_integrity_failed",
                )
                observations += count
            elif kind == "decision":
                report = self._report(body)
                require(report.feed_sha256 == self.feed, "monitor_integrity_failed")
                stored = conn.execute("SELECT key, degraded, alert_at FROM decisions WHERE seq = ?", (seq,)).fetchone()
                require(
                    stored == (body.get("key"), report.verdict == "degraded", report.alert_at),
                    "monitor_integrity_failed",
                )
                decisions += 1
            else:
                raise MonitorError("monitor_integrity_failed")
        require(
            conn.execute("SELECT count(*) FROM observations").fetchone()[0] == observations
            and conn.execute("SELECT count(*) FROM decisions").fetchone()[0] == decisions,
            "monitor_integrity_failed",
        )

    def _append(self, conn: sqlite3.Connection, body: dict[str, Any]) -> str:
        seq, previous = self.last(conn)
        return self.add(conn, {"seq": seq + 1, "previous": previous, **body})

    def add_batch(self, conn: sqlite3.Connection, rows: tuple[Observation, ...], now: int, horizon: int) -> int:
        seq = self.last(conn)[0] + 1
        bits = hashlib.sha256()
        count = 0
        for item in rows:
            require(item.feed_sha256 == self.feed, "monitor_feed_mismatch")
            event, rev, at = fields(item)
            raw = canonical_bytes(item.to_wire())
            require(not has_secret(raw), "monitor_secret_in_record")
            identity = sha256_hex(raw)
            prior = conn.execute(
                "SELECT identity FROM observations WHERE event = ? AND revision = ?", (event, rev)
            ).fetchone()
            if prior is not None:
                require(prior[0] == identity, "monitor_conflicting_observation")
                continue
            require(at <= now, "monitor_future_observation")
            if isinstance(item, Forecast):
                require(item.matures_at - item.predicted_at == horizon, "monitor_horizon_mismatch")
            else:
                self._check_label(conn, item)
            conn.execute(
                "INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (event, rev, at, now, seq, count, identity, raw),
            )
            bits.update(bytes.fromhex(identity))
            count += 1
        if count:
            self._append(
                conn, {"kind": "observations", "count": count, "recorded": now, "observations_sha256": bits.hexdigest()}
            )
        return count

    @staticmethod
    def _check_label(conn: sqlite3.Connection, label: Outcome) -> None:
        prediction = conn.execute(
            "SELECT body FROM observations WHERE event = ? AND revision = 0", (label.prediction,)
        ).fetchone()
        if prediction is None:
            raise MonitorError("monitor_prediction_missing")
        forecast = _parse(Forecast, prediction[0])
        require(label.released_at >= forecast.matures_at, "monitor_label_before_maturity")
        latest = conn.execute(
            "SELECT revision, at FROM observations WHERE event = ? ORDER BY revision DESC LIMIT 1",
            (label.prediction,),
        ).fetchone()
        require(
            latest is not None and label.revision > latest[0] and label.released_at >= latest[1],
            "monitor_stale_revision",
        )

    def window(
        self, conn: sqlite3.Connection, start: int, end: int, now: int
    ) -> Iterator[tuple[str, Forecast, str | None, Outcome | None]]:
        for p_id, raw, o_id, label in conn.execute(_WINDOW, (now, start, end, now)):
            require(
                sha256_hex(raw) == p_id and (label is None or sha256_hex(label) == o_id),
                "monitor_integrity_failed",
            )
            yield p_id, _parse(Forecast, raw), o_id, _parse(Outcome, label) if label is not None else None

    @staticmethod
    def _report(body: dict[str, Any]) -> MonitorReport:
        require(isinstance(body.get("report"), dict), "monitor_integrity_failed")
        return _parse(MonitorReport, canonical_bytes(body["report"]))

    def decision(self, conn: sqlite3.Connection, key: str) -> tuple[str, MonitorReport] | None:
        row = conn.execute("SELECT digest, body FROM decisions JOIN chain USING (seq) WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        identity, raw = row
        require(sha256_hex(raw) == identity, "monitor_integrity_failed")
        body = strict_loads(raw)
        require(body.get("kind") == "decision" and body.get("key") == key, "monitor_integrity_failed")
        return identity, self._report(body)

    def record_decision(self, conn: sqlite3.Connection, key: str, report: MonitorReport) -> str:
        seq = self.last(conn)[0] + 1
        identity = self._append(conn, {"kind": "decision", "key": key, "report": report.to_wire()})
        conn.execute(
            "INSERT INTO decisions VALUES (?, ?, ?, ?)", (key, seq, report.verdict == "degraded", report.alert_at)
        )
        return identity

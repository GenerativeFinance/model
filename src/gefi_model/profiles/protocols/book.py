"""The time of a book. What was once too late stays too late, also when the clock goes back and after a restart."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from gefi_model.contracts.common import parse_timestamp
from gefi_model.ops.common import ChainStore, stamp

TIME = "gefi.model.federated-book-time.v1"
"""An entry that says nothing but how late it was."""


class TimedBook(ChainStore):
    def _newest(self, conn: sqlite3.Connection) -> int | None:
        latest = conn.execute("SELECT max(json_extract(body, '$.at')) FROM chain").fetchone()[0]
        return None if latest is None else int(parse_timestamp(latest).timestamp())

    def _now(self, conn: sqlite3.Connection) -> int:
        return max(int(self.clock()), self._newest(conn) or 0)

    def now(self) -> int:
        with self.connect() as conn:
            return self._now(conn)

    def _note_time(self, conn: sqlite3.Connection, now: int) -> None:
        seq, previous = self.last(conn)
        self.add(conn, {"contract": TIME, "seq": seq + 1, "previous": previous, "at": stamp(now)})

    def _checked_at(self, conn: sqlite3.Connection, end: str | None) -> int | None:
        """Check expiry under the write lock and retain any newly observed expiry."""
        if end is None:
            return None
        cutoff = int(parse_timestamp(end).timestamp())
        newest = self._newest(conn) or 0
        now = max(newest, int(self.clock()))
        if newest < cutoff <= now:
            self._note_time(conn, now)
        return now if now < cutoff else None

    def decided(self, answer: Callable[[int], Any], now: int) -> None:
        """Note the time of an answer, if it is in no entry and time alone changed it.

        `answer` gives what the same documents would have led to at another moment.
        """
        with self.connect() as conn:
            before = self._newest(conn)
        if before is not None and (before >= now or answer(before) == answer(now)):
            return
        with self.write() as conn:
            if (self._newest(conn) or 0) < now:
                self._note_time(conn, now)

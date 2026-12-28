"""The history of every row that can change, and what may never happen in it.

Tasks, leases, operations, permits and effects are rows that change. Each commit that changes one of them, or adds an
event or a document, appends one record with exactly these changes. The records form a hash chain, and each names the
newest event. So the rows can be built again from the chain and compared with what the tables say now.

`Replay` does that, and refuses a history that the controller could not have made: a fencing token used twice, a permit
that is no longer withdrawn, a counter that went back, a task that left a final state. Someone who can write the file
can also write a new chain. Only a head that was noted elsewhere shows that, or that the end was cut off.
"""

from __future__ import annotations

from typing import Any

from gefi_model.contracts import Principal
from gefi_model.controller.states import TERMINAL, Event, State, next_state
from gefi_model.errors import GefiModelError

CHANGE, BASELINE, VOIDED = "change", "baseline", "voided"
#: The tables whose rows change, and the column that names a row.
TRACKED = {"tasks": "task_id", "leases": "task_id", "operations": "key", "permits": "digest", "effects": "key"}
COUNTERS = ("token", "epoch")
_FIXED = {
    "tasks": ("task_id", "repo", "task_digest", "expires_at", "snapshot_digest"),
    "leases": ("task_id", "repo", "holder", "token", "paths"),
    "operations": ("key", "task_id", "kind", "attempt", "token", "request_id", "deadline"),
    "permits": ("digest", "task_id", "kind"),
    "effects": ("key", "task_id", "kind", "attempt"),
}
_GROWS = {"tasks": ("attempt", "mock"), "leases": ("expires_at",), "permits": ("calls", "withdrawn"),
          "effects": ("token", "tries")}  # fmt: skip
_FINAL = frozenset(str(state) for state in TERMINAL)

Row = dict[str, Any]


def corrupt(message: str, **detail: Any) -> GefiModelError:
    return GefiModelError("journal_corrupt", message, detail=detail)


class Replay:
    def __init__(self, columns: dict[str, tuple[str, ...]]) -> None:
        self._columns = columns
        self.rows: dict[str, dict[str, Row]] = {name: {} for name in TRACKED}
        self.counters = dict.fromkeys(COUNTERS, 0)
        self.documents: set[str] = set()
        self.at = 0

    def apply(self, record: Row) -> None:
        kind, changed = record["kind"], record["rows"]
        if record["at"] < self.at:
            raise corrupt("the time went back", sequence=record["sequence"])
        self.at = record["at"]
        before = self.counters["token"]
        for name, value in changed.get("meta", {}).items():
            if name not in self.counters or value <= self.counters[name]:
                raise corrupt("a counter went back", sequence=record["sequence"], counter=name)
            self.counters[name] = value
        fresh = set(record["documents"])
        if len(fresh) != len(record["documents"]) or fresh & self.documents:
            raise corrupt("a document was added twice", sequence=record["sequence"])
        self.documents |= fresh
        for table, rows in changed.items():
            if table == "meta":
                continue
            for key, delta in rows.items():
                try:
                    self._row(table, key, delta, before, trusted=kind == BASELINE)
                except (KeyError, TypeError):
                    raise corrupt("a change is malformed", sequence=record["sequence"]) from None
                except GefiModelError as error:
                    raise corrupt(error.message, sequence=record["sequence"], table=table, key=key) from None

    def _row(self, table: str, key: str, delta: Row | None, before: int, *, trusted: bool) -> None:
        held, old = self.rows[table], self.rows[table].get(key)
        if delta is None:
            if old is None or table != "leases":
                raise corrupt("a row was removed")
            del held[key]
            return
        if set(delta) - set(self._columns[table]):
            raise corrupt("a change names an unknown column")
        if old is None:
            new = dict.fromkeys(self._columns[table]) | delta
            if new[TRACKED[table]] != key:
                raise corrupt("a row has another name than its change")
        else:
            new = old | delta
        # A baseline takes the rows of an older journal as they are. Nothing vouches for how they came about.
        if not trusted:
            self._allowed(table, old, new, before)
        held[key] = new

    def _allowed(self, table: str, old: Row | None, new: Row, before: int) -> None:
        fenced = table in ("leases", "effects") and (old is None or old["token"] != new["token"])
        # The token has to come from this very commit, so no earlier one can come back.
        if fenced and not before < new["token"] <= self.counters["token"]:
            raise corrupt("a fencing token was used again")
        if old is None:
            if table == "operations" and new["status"] != "started":
                raise corrupt("an operation ended before it started")
            if table == "permits" and (new["calls"] or new["withdrawn"]):
                raise corrupt("a permit began as used")
            return
        if table == "leases" and old["token"] != new["token"]:
            return  # The old lease expired in the commit that gave out the next one.
        for name in _FIXED[table]:
            if old[name] != new[name]:
                raise corrupt(f"the {name} of a row changed")
        for name in _GROWS.get(table, ()):
            if new[name] < old[name]:
                raise corrupt(f"the {name} of a row went back")
        if table == "tasks" and old["state"] in _FINAL and old["state"] != new["state"]:
            raise corrupt("a finished task changed its state")
        if table == "operations" and old["status"] != "started":
            raise corrupt("a finished operation changed")
        if table == "permits" and old["withdrawn"] and old["calls"] != new["calls"]:
            raise corrupt("a withdrawn permit was used")
        if table == "effects":
            # The answer to a question can be disputed and settled. What happened outside stays as it was recorded.
            over = old["status"] == "closed" or (old["status"] == "done" and old["kind"] != "consultation")
            if over and old != new:
                raise corrupt("a finished effect changed")


class TaskHistory:
    """Whether the events of each task follow the state machine."""

    def __init__(self) -> None:
        self.states: dict[str, str] = {}
        self._attempts: dict[str, int] = {}

    def apply(self, event: Row) -> None:
        task, source, target = event["task_id"], event["from"], event["to"]
        if source != self.states.get(task):
            raise corrupt("an event starts from another state", sequence=event["sequence"])
        if event["attempt"] < self._attempts.get(task, 0):
            raise corrupt("the attempt of a task went back", sequence=event["sequence"])
        if source is None:
            allowed = event["event"] == "submit" and target == State.RECEIVED
        elif event["event"] in Event:
            try:
                actor = Principal.model_validate(event["actor"])
                allowed = target == next_state(State(source), Event(event["event"]), actor)
            except (GefiModelError, ValueError):
                allowed = False
        else:
            allowed = source == target
        if not allowed:
            raise corrupt("an event is not a step that a task can take", sequence=event["sequence"])
        self.states[task], self._attempts[task] = target, event["attempt"]

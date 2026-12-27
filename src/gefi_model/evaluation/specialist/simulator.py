"""One simulated specialist: admission, change of generation, withdrawal and recovery, kept in an append-only journal.

State is only what the journal says. A process may stop before, inside or after any write. The clock and the model are
made up: the model is a digest, and its calls are counted outside the journal so the two can be compared.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest
from ..corporate import reference
from .pack import PARTS, Json, blockers, check_pack, check_record, invalid_claims

START = datetime(2040, 1, 1, tzinfo=UTC)
# Invented durations in milliseconds. They show that the measurement works, not how fast anything is.
TOOK = {"image": 4000, "model": 9000, "policy": 50, "corpus": 700, "verify": 200, "answer": 120, "first_answer": 1500}


class Interrupted(BaseException):
    """The process is gone. Not an `Exception`, so no handler can swallow it by accident."""


@dataclass
class World:
    """What lies outside the process and survives it: what the runtime really holds, and how often the model ran."""

    up: bool = True
    serves: dict[str, str] = field(default_factory=dict)  # part digest asked for -> part digest that arrives
    calls: list[str] = field(default_factory=list)
    alternate_provider_calls: int = 0


@dataclass
class State:
    records: list[Json] = field(default_factory=list)
    withdrawn: set[str] = field(default_factory=set)
    unprocessed: set[str] = field(default_factory=set)
    invalid: set[str] = field(default_factory=set)
    refused_workspaces: set[str] = field(default_factory=set)
    loaded: dict[str, str] = field(default_factory=dict)
    active: str | None = None
    moving: Json | None = None
    warm: bool = False
    requests: dict[str, Json] = field(default_factory=dict)


def fold(events: Iterable[Json]) -> State:
    s = State()
    for event in events:
        kind, b = event["kind"], event["body"]
        if kind == "recorded":
            s.records.append(b["record"])
        elif kind == "withdrawn":
            s.withdrawn.add(b["what"])
            s.unprocessed.add(b["what"])
        elif kind == "claims_invalidated":
            s.unprocessed.discard(b["because"])
            s.invalid |= set(b["claims"])
        elif kind == "consent_withdrawn":
            s.refused_workspaces.add(b["workspace"])
        elif kind == "move_started":
            s.moving, s.active, s.warm = b, None, False
        elif kind == "loaded":
            s.loaded[b["part"]] = b["digest"]
        elif kind == "activated":
            s.moving, s.active = None, b["pack"]
        elif kind == "disabled":
            s.moving, s.active, s.warm = None, None, False
        elif kind == "reserved":
            s.requests[b["id"]] = {**b, "state": "reserved"}
        elif kind == "completed":
            s.requests[b["id"]] |= {"state": "completed", "answer": b["answer"], "ms": b["ms"], "cold": not s.warm}
            s.warm = True
        elif kind == "closed_unknown":
            s.requests[b["id"]]["state"] = "unknown"
    return s


class Release:
    """`crash` is (number of the write, "before" | "torn" | "after")."""

    def __init__(self, journal: Path, packs: Iterable[Json], world: World, crash: tuple[int, str] | None = None):
        self.path, self.world, self.crash = journal, world, crash
        self.packs = {check_pack(p): p for p in packs}
        self.events, self.torn = _read(journal)
        self.ms = self.events[-1]["at_ms"] if self.events else 0
        self.state = fold(self.events)

    # ------------------------------------------------------------ journal

    @property
    def now(self) -> str:
        return (START + timedelta(milliseconds=self.ms)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _write(self, kind: str, **body: Any) -> None:
        number = len(self.events)
        event = {
            "n": number,
            "at_ms": self.ms,
            "kind": kind,
            "body": body,
            "previous": self.events[-1]["digest"] if self.events else None,
        }
        event["digest"] = digest(event)
        line = json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n"
        how = self.crash[1] if self.crash and self.crash[0] == number else None
        if how == "before":
            raise Interrupted
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line[: len(line) // 2] if how == "torn" else line)
            f.flush()
            os.fsync(f.fileno())
        if how:
            raise Interrupted
        self.events.append(event)
        self.state = fold(self.events)

    # ------------------------------------------------------------ decisions

    def record(self, record: Json) -> Json:
        check_record(record)
        if record not in self.state.records:
            self._write("recorded", record=record)
        return {"state": "recorded"}

    def refusals(self, own: str, *extra: str) -> list[str]:
        pack, s = self.packs.get(own), self.state
        if pack is None:
            return ["pack_unknown"]
        out = blockers(pack, s.records, s.withdrawn, self.now, *extra)
        if s.unprocessed:
            out.append("claims_not_yet_invalidated")
        broken = s.invalid & {b for c in pack["claims"] for b in (c["id"], *c["rests_on"])}
        return out + [f"claim_invalid:{c}" for c in sorted(broken)]

    def _denied(self, what: str, why: list[str], **more: Any) -> Json:
        self._write("denied", what=what, reasons=sorted(set(why)), **more)
        return {"state": "denied", "reasons": sorted(set(why))}

    # ------------------------------------------------------------ change of generation

    def deploy(self, own: str, by: str) -> Json:
        return self._move(own, by, "deployment")

    def rollback(self, by: str, own: str | None = None) -> Json:
        """Back to the generation that the current pack names, and only while that one is itself still allowed."""
        target = own or self._previous()
        if target is None:
            return self._denied("rollback", ["no_previous_generation"])
        return self._move(target, by, "rollback")

    def _previous(self) -> str | None:
        last = [e["body"]["pack"] for e in self.events if e["kind"] == "move_started"]
        if self.state.moving and self.state.moving["why"] == "rollback":
            return str(self.state.moving["pack"])
        return self.packs[last[-1]]["previous"] if last and last[-1] in self.packs else None

    def _move(self, own: str, by: str, why: str) -> Json:
        if self.state.active == own:
            return {"state": "active", "pack": own}
        extra = ("rollback",) if why == "rollback" else ()
        if refused := self.refusals(own, *extra):
            return self._denied(why, refused, pack=own)
        if self.state.moving is None or self.state.moving["pack"] != own:
            self._write("move_started", pack=own, why=why, by=by, from_pack=self.state.active)
        return self._finish(own, why)

    def _finish(self, own: str, why: str) -> Json:
        """Load again from the first part. After an interruption nobody knows which parts are whole."""
        wanted = self.packs[own]["parts"]
        for part in PARTS:
            self.ms += TOOK[part]
            self._write("loaded", part=part, digest=self.world.serves.get(wanted[part], wanted[part]))
        self.ms += TOOK["verify"]
        differs = [f"loaded_part_differs:{p}" for p in PARTS if self.state.loaded[p] != wanted[p]]
        # The time that loading took may have ended a permission.
        extra = ("rollback",) if why == "rollback" else ()
        if refused := differs + self.refusals(own, *extra):
            self._write("disabled", reason="verification")
            return self._denied(why, refused, pack=own)
        self._write("activated", pack=own)
        return {"state": "active", "pack": own}

    def disable(self, by: str, reason: str) -> Json:
        """Always possible and at once. It needs no approval, because it only takes away."""
        if self.state.active or self.state.moving:
            self._write("disabled", by=by, reason=reason)
        return {"state": "disabled"}

    def withdraw(self, what: str, by: str) -> Json:
        if what not in self.state.withdrawn:
            self._write("withdrawn", what=what, by=by)
        self._settle()
        return {"state": "withdrawn", "invalid_claims": sorted(self.state.invalid)}

    def _settle(self) -> None:
        for what in sorted(self.state.unprocessed):
            claims = invalid_claims(self.packs.values(), self.state.withdrawn)
            self._write("claims_invalidated", because=what, claims=claims)
        if self.state.active and self.refusals(self.state.active):
            self._write("disabled", by="simulator", reason="withdrawal")

    def withdraw_consent(self, workspace: str) -> Json:
        if workspace not in self.state.refused_workspaces:
            self._write("consent_withdrawn", workspace=workspace)
        return {"state": "withdrawn"}

    # ------------------------------------------------------------ use

    def infer(self, request: Json) -> Json:
        if set(request) != {"id", "workspace", "region", "data_class", "content"}:
            raise EvalError("request_fields")
        s, own = self.state, self.state.active
        why = ["workspace_consent_withdrawn"] if request["workspace"] in s.refused_workspaces else []
        if own is None:
            return self._denied("inference", [*why, "changing" if s.moving else "not_active"], id=request["id"])
        pack = self.packs.get(own)
        why += self.refusals(own)
        if pack is None:
            return self._denied("inference", why, id=request["id"])
        why += [f"loaded_part_differs:{p}" for p in PARTS if s.loaded.get(p) != pack["parts"][p]]
        why += [f"{k}_mismatch" for k in ("region", "data_class") if request[k] != pack[k]]
        earlier = s.requests.get(request["id"])
        if earlier and earlier["request"] != digest(request):
            why.append("request_identity_conflict")
        elif earlier and earlier["state"] != "completed":
            why.append("earlier_attempt_unknown")
        elif earlier and earlier["pack"] != own:
            why.append("answer_of_another_generation")
        if why:
            return self._denied("inference", why, id=request["id"])
        if earlier:
            return {"state": "completed", "answer": earlier["answer"], "replayed": True}
        caps, spent = pack["caps"], self.spent(own)
        why += ["calls_exhausted"] if spent["calls"] >= caps["calls"] else []
        why += ["cost_exhausted"] if spent["cost_microusd"] + caps["per_call_microusd"] > caps["cost_microusd"] else []
        why += [] if self.world.up else ["runtime_unavailable"]
        if why:
            return self._denied("inference", why, id=request["id"])
        # Reserved before the call and never given back, so a lost answer cannot make the budget larger.
        self._write(
            "reserved", id=request["id"], request=digest(request), pack=own, cost_microusd=caps["per_call_microusd"]
        )
        self.world.calls.append(request["id"])
        took = TOOK["answer"] + int(digest(request)[:4], 16) % 80 + (0 if s.warm else TOOK["first_answer"])
        self.ms += took
        answer = digest(["synthetic answer", own, request["content"]])
        self._write("completed", id=request["id"], answer=answer, ms=took)
        return {"state": "completed", "answer": answer, "replayed": False}

    def spent(self, own: str) -> dict[str, int]:
        mine = [r for r in self.state.requests.values() if r["pack"] == own]
        return {"calls": len(mine), "cost_microusd": sum(r["cost_microusd"] for r in mine)}

    @staticmethod
    def standard(value: Json) -> Json:
        """The calculation that must stay available. It takes nothing from this class, so nothing here can stop it."""
        return reference.answer("runway", value)

    # ------------------------------------------------------------ recovery

    def recover(self) -> Json:
        """After a restart: close what is open, finish a withdrawal, and finish a change only if it is still allowed."""
        lost = [name for name, r in self.state.requests.items() if r["state"] == "reserved"]
        for name in lost:
            self._write("closed_unknown", id=name)
        self._settle()
        moving = self.state.moving
        result: Json = {"state": "active" if self.state.active else "disabled"}
        if moving:
            extra = ("rollback",) if moving["why"] == "rollback" else ()
            if refused := self.refusals(moving["pack"], *extra):
                self._write("disabled", by="simulator", reason="not_allowed_any_more")
                result = self._denied("recovery", refused, pack=moving["pack"])
            else:
                result = self._finish(moving["pack"], moving["why"])
        return {**result, "lost": lost, "torn_line_removed": self.torn}

    def reconcile(self) -> list[str]:
        """The journal against the model's own count of calls."""
        out = []
        calls = Counter(self.world.calls)
        out += [f"called_twice:{i}" for i, n in calls.items() if n > 1]
        out += [f"called_without_reservation:{i}" for i in calls if i not in self.state.requests]
        # A reservation without a call is an interruption between the two. It is closed as unknown, never as done.
        out += [f"done_without_call:{i}" for i, r in self.state.requests.items() if r.get("answer") and i not in calls]
        out += [f"open:{i}" for i, r in self.state.requests.items() if r["state"] == "reserved"]
        return out + (["alternate_provider_called"] if self.world.alternate_provider_calls else [])


def _read(path: Path) -> tuple[list[Json], bool]:
    """A torn last line was never acknowledged and is cut off. Damage anywhere else stops everything."""
    if not path.exists():
        return [], False
    raw = path.read_bytes()
    whole = raw[: raw.rfind(b"\n") + 1]
    if len(whole) != len(raw):
        with path.open("r+b") as f:
            f.truncate(len(whole))
    events: list[Json] = []
    for number, line in enumerate(whole.splitlines()):
        try:
            event = json.loads(line)
            body = {k: v for k, v in event.items() if k != "digest"}
            good = (
                event["n"] == number
                and event["digest"] == digest(body)
                and event["previous"] == (events[-1]["digest"] if events else None)
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            good = False
        if not good:
            raise EvalError("journal_altered", f"line {number + 1}")
        events.append(event)
    return events, len(whole) != len(raw)

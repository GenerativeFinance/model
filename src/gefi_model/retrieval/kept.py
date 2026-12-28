"""Briefs that are kept, and asked about again before each use (#127, retrieval side).

The owner of the sources says whether a kept brief may be used: a `rights-state.v1` document for one tenant and purpose,
and a cheap question whether that document still holds. Both come from the host, which records the brief as a derivative
in the owner's store. This package reads neither store. Without an answer there is no brief.

Two checks stand behind each other. The rights state covers the whole chain behind a brief. `Library.verify` then reads
each citation again, because a newer revision or a changed line is no matter of rights.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts.common import parse_timestamp
from gefi_model.errors import GefiModelError
from gefi_model.retrieval.research import Library, ResearchError, Scope

CONTRACT = "gefi.model.rights-state.v1"
Clearances = frozenset[str]
"""What the reader of this moment holds. Two readers of one tenant and purpose may differ in it."""
State = Callable[[str, str, str, Clearances], Mapping[str, Any]]
"""(tenant, purpose, brief digest, clearances) -> the state of rights now for this reader, as the owner wrote it."""
SKEW = timedelta(minutes=5)
"""How far the clock of the owner and the time of the question may lie apart."""
Current = Callable[[Mapping[str, Any], Clearances], bool]
"""Whether a state that was given before still holds for this reader. False means only: ask for the state again."""


class KeptError(GefiModelError):
    """A kept brief that may not be used. The message names no source."""


@dataclass
class _Entry:
    brief: Mapping[str, Any]
    state: Mapping[str, Any]


class Shelf:
    def __init__(self, library: Library, state: State, current: Current, *, limit: int = 256) -> None:
        if limit < 1:
            raise KeptError("limit_invalid", str(limit))
        self._library, self._state, self._current, self._limit = library, state, current, limit
        self._kept: OrderedDict[tuple[str, str, str], _Entry] = OrderedDict()

    def __len__(self) -> int:
        return len(self._kept)

    def keep(self, brief: Mapping[str, Any], scope: Scope, purpose: str, clearances: Clearances = frozenset()) -> str:
        """Keep a brief that may be used now. Returns its name, which another tenant or purpose cannot use."""
        self._library.verify(brief, scope)
        name = str(brief["brief_sha256"])
        state = self._ask(scope, purpose, name, clearances)
        self._kept[(scope.workspace, purpose, name)] = _Entry(brief, state)
        self._kept.move_to_end((scope.workspace, purpose, name))
        while len(self._kept) > self._limit:
            self._kept.popitem(last=False)
        return name

    def read(self, name: str, scope: Scope, purpose: str, clearances: Clearances = frozenset()) -> Mapping[str, Any]:
        """The brief, if this reader may still use it. A refusal by the owner or a stale citation removes it for good.

        A reader without a needed clearance is refused, and the brief stays for those who have it.
        """
        key = (scope.workspace, purpose, name)
        entry = self._kept.get(key)
        if entry is None:
            raise KeptError("not_kept", "nothing is kept under this name for this workspace and purpose")
        try:
            self._library.verify(entry.brief, scope)
            # Rights come last, so that nothing slow stands between the answer of the owner and the use.
            if not self._holds(entry.state, scope.now, clearances):
                entry.state = self._ask(scope, purpose, name, clearances)
        except KeptError as error:
            # The owner could not answer, or refused this reader only. Neither is a refusal of the brief.
            if error.code not in ("rights_unavailable", "reader_not_cleared"):
                del self._kept[key]
            raise
        except ResearchError as error:
            del self._kept[key]
            raise KeptError("brief_not_current", error.code) from error
        self._kept.move_to_end(key)
        return entry.brief

    def recheck(
        self, workspace: str, purpose: str, now: str, clearances: Clearances = frozenset()
    ) -> list[dict[str, str]]:
        """The state of every brief that is kept for one tenant and purpose, after a withdrawal or a new revision."""
        out = []
        for tenant, wanted, name in list(self._kept):
            if (tenant, wanted) != (workspace, purpose):
                continue
            try:
                self.read(name, Scope(workspace, now, now), purpose, clearances)
                out.append({"brief_sha256": name, "state": "usable"})
            except KeptError as error:
                kept = (tenant, wanted, name) in self._kept
                out.append({"brief_sha256": name, "state": "unavailable" if kept else "removed", "reason": error.code})
        return out

    def _holds(self, state: Mapping[str, Any], now: str, clearances: Clearances) -> bool:
        """False on any doubt. The clock is compared here as well, so a host that forgets it changes nothing."""
        ends, at = state["next_change"], parse_timestamp(now)
        if at < parse_timestamp(state["evaluated_at"]) or (ends is not None and at >= parse_timestamp(ends)):
            return False
        if not clearances.issuperset(state["needed_clearances"]):
            return False
        try:
            return self._current(state, clearances) is True
        except (GefiModelError, OSError):
            return False

    def _ask(self, scope: Scope, purpose: str, name: str, clearances: Clearances) -> Mapping[str, Any]:
        try:
            state = dict(self._state(scope.workspace, purpose, name, clearances))
            who = (state["contract"], state["tenant"], state["purpose"], state["subject"]["kind"], state["use"])
            answer, ends = state["state"], state["next_change"]
            about = str(state["subject"]["identity"]).partition(":")[2]
            made = parse_timestamp(state["evaluated_at"])
            needed = state["needed_clearances"]
            if not isinstance(needed, list | tuple) or not all(isinstance(n, str) for n in needed):
                raise TypeError("needed_clearances")
            if ends is not None:
                parse_timestamp(ends)
        except (GefiModelError, OSError) as error:
            raise KeptError("rights_unavailable", "the owner of the sources gave no answer") from error
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise KeptError("rights_malformed", type(error).__name__) from error
        # An answer about something else is no answer about this.
        if who != (CONTRACT, scope.workspace, purpose, "derivative", "retrieval") or about != name:
            raise KeptError("rights_of_another_subject", "the state is not of this brief, tenant, purpose and use")
        if answer == "unavailable":
            raise KeptError("rights_unavailable", "the owner of the sources cannot say it now")
        if (answer == "denied" and list(state["reasons"]) == ["field_restricted"]) or not clearances.issuperset(needed):
            raise KeptError("reader_not_cleared", "this reader lacks a clearance that the brief needs")
        if answer != "allowed" or state.get("reasons"):
            raise KeptError("rights_denied", "the owner of the sources does not allow it")
        at = parse_timestamp(scope.now)
        if abs(made - at) > SKEW or (ends is not None and parse_timestamp(ends) <= at):
            raise KeptError("rights_unavailable", "the state is not of this moment")
        return state


def access_digest(state: Mapping[str, Any]) -> str:
    """The revision of access behind an answer, for a record. It names no tenant, source or store."""
    return digest([state[k] for k in ("catalogue_sha256", "research_head", "data_head", "next_change")])

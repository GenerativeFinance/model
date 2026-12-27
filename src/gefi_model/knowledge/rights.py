"""One record that says whether something may be read now, and until when (issue #127).

A reader that keeps an answer asks `current` before each use. It compares the stores, the catalogue and the clock with
the record, so a withdrawal shows at the next read, also for an answer that is already in a cache. The record permits
nothing by itself, and it holds no content and no source name.
"""

from __future__ import annotations

import sqlite3
from typing import ClassVar, Literal

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import Code, Contract, Digest, Identifier, Integration, Model, Timestamp, inconsistent
from gefi_model.knowledge.datasets import RIGHTS_USE, Access, DatasetStore
from gefi_model.knowledge.offer import Offer
from gefi_model.knowledge.policy import Refused, require
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.research import DERIVATIVE_KINDS

Kind = Literal["view", "specialist", "derivative"]
TRIES = 3


class Subject(Model):
    """What is asked about: a frozen view, `<model>@<version>`, or `<kind>:<id>` of something built from knowledge."""

    kind: Kind
    identity: Identifier


class RightsState(Contract):
    """The state of one subject for one tenant, purpose and use, at one revision of all stores."""

    CONTRACT: ClassVar[str] = "gefi.model.rights-state.v1"
    contract: Literal["gefi.model.rights-state.v1"] = "gefi.model.rights-state.v1"

    tenant: Identifier
    purpose: Identifier
    use: DataUse
    subject: Subject
    state: Literal["allowed", "denied", "unavailable"]
    reasons: tuple[Code, ...]
    catalogue_sha256: Digest | None = Field(description="Catalogue, profiles, terms and tools. Null without an offer.")
    research_head: Digest | None = Field(description="Null when the store could not be read, or was never written.")
    data_head: Digest | None
    evaluated_at: Timestamp
    next_change: Timestamp | None = Field(description="The first moment at which the answer can change by itself.")
    integration: Integration

    @model_validator(mode="after")
    def _reasoned(self) -> RightsState:
        if (self.state == "allowed") == bool(self.reasons):
            raise inconsistent("exactly a state that is not allowed has reasons")
        if self.next_change is not None and self.next_change <= self.evaluated_at:
            raise inconsistent("the next change lies ahead")
        return self


Heads = tuple[str | None, str | None, str | None]


class Rights:
    def __init__(self, data: DatasetStore, offer: Offer | None = None) -> None:
        self._data, self._offer = data, offer

    def state(self, access: Access, subject: Subject, use: DataUse, purpose: str) -> RightsState:
        """Ask everything again. A mixed revision never comes out: after three interrupted tries it is unavailable."""
        for _ in range(TRIES):
            now = self._data.now
            heads: Heads = (None, None, None)
            following = None
            try:
                heads = self._heads()
                reasons = self._reasons(access, subject, use, purpose)
                following = self._next(now)
                settled = self._heads() == heads
            except sqlite3.Error:
                return self._made(access, subject, use, purpose, "unavailable", ["store_unavailable"], heads, now, None)
            later = self._data.now
            if settled and now <= later and (following is None or later < following):
                state: Literal["allowed", "denied"] = "denied" if reasons else "allowed"
                return self._made(access, subject, use, purpose, state, reasons, heads, now, following)
        return self._made(access, subject, use, purpose, "unavailable", ["changed_meanwhile"], (None,) * 3, now, None)

    def current(self, access: Access, known: RightsState) -> bool:
        """Whether a kept answer may still be used. A cheap question, meant for every read of a cache.

        False only means that the state has to be asked again. Any write to a store has this effect.
        """
        if known.tenant != access.tenant or known.purpose not in access.purposes or known.state != "allowed":
            return False
        now = self._data.now
        if now < known.evaluated_at or (known.next_change is not None and now >= known.next_change):
            return False
        try:
            return self._heads() == (known.catalogue_sha256, known.research_head, known.data_head)
        except sqlite3.Error:
            return False

    def affected(self, access: Access, dataset_id: str) -> tuple[Subject, ...]:
        """What stands on a dataset: views, everything built on them, and the specialists that need such data."""
        found = {
            Subject(kind="view", identity=node.partition(":")[2])
            if self._is_view(node)
            else Subject(kind="derivative", identity=node)
            for node in self._data.dependents(access, dataset_id)
        }
        if self._offer:
            pairs = self._offer.users_of(access.tenant, dataset_id)
            found |= {Subject(kind="specialist", identity=f"{model}@{version}") for model, version in pairs}
        return tuple(sorted(found, key=lambda s: (s.kind, s.identity)))

    def _is_view(self, node: str) -> bool:
        kind, _, identity = node.partition(":")
        return kind == "dataset" and self._data.row("SELECT 1 FROM views WHERE id = ?", identity) is not None

    def _heads(self) -> Heads:
        research, data = (
            row[0] if (row := store.row("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1")) else None
            for store in (self._data.research, self._data)
        )
        return (self._offer.fixed() if self._offer else None, research, data)

    def _next(self, now: str) -> str | None:
        times = self._offer.changes() if self._offer else self._data.changes()
        return next((t for t in times if t > now), None)

    def _reasons(self, access: Access, subject: Subject, use: DataUse, purpose: str) -> list[str]:
        require(use in RIGHTS_USE, "use_unknown")
        if purpose not in access.purposes:
            return ["purpose_not_permitted"]
        try:
            if subject.kind == "view":
                return self._view(access, subject.identity, use, purpose)
            if subject.kind == "specialist":
                return self._specialist(access, subject.identity, purpose)
            return self._derivative(access, subject.identity, use, purpose)
        except Refused as problem:
            return [problem.code]

    def _view(self, access: Access, view_id: str, use: DataUse, purpose: str) -> list[str]:
        body, frozen_for = self._data.view(access, view_id)
        found = [] if frozen_for == use else ["use_not_frozen"]
        if body.request.purpose != purpose:
            found.append("purpose_not_permitted")
        return found + self._data.problems(access, view_id)

    def _specialist(self, access: Access, name: str, purpose: str) -> list[str]:
        model, _, version = name.rpartition("@")
        if self._offer is None:
            return ["offer_unavailable"]
        return self._offer.problems(access.tenant, model, version, purpose, self._data.now)

    def _derivative(self, access: Access, node: str, use: DataUse, purpose: str) -> list[str]:
        """A brief, an answer or a cache. Each view behind it must be this tenant's, and usable for this purpose."""
        require(node.partition(":")[0] in DERIVATIVE_KINDS, "subject_unknown")
        research = self._data.research
        behind, open_ = {node}, [node]
        found = []
        while open_:
            for row in research.db.execute("SELECT parent FROM edges WHERE child = ?", (open_.pop(),)).fetchall():
                if row["parent"] not in behind:
                    behind.add(row["parent"])
                    open_.append(row["parent"])
        for item in sorted(behind):
            kind, _, identity = item.partition(":")
            if kind != "dataset":
                continue
            if self._is_view(item):
                body, _ = self._data.view(access, identity) if self._data.owns(access, identity) else (None, None)
                if body is None:
                    return ["subject_unknown"]  # The same answer as for something that does not exist.
                if body.request.purpose != purpose:
                    found.append("purpose_not_permitted")
                found += self._data.problems(access, identity)
            elif not self._data.owns(access, identity):
                return ["subject_unknown"]
        problems = research.node_problems(node, RIGHTS_USE[use])
        if "derivative_unknown" in problems:
            return ["subject_unknown"]
        return list(dict.fromkeys(found + problems))

    def _made(
        self,
        access: Access,
        subject: Subject,
        use: DataUse,
        purpose: str,
        state: Literal["allowed", "denied", "unavailable"],
        reasons: list[str],
        heads: Heads,
        now: str,
        following: str | None,
    ) -> RightsState:
        return RightsState(
            tenant=access.tenant,
            purpose=purpose,
            use=use,
            subject=subject,
            state=state,
            reasons=tuple(dict.fromkeys(reasons)),
            catalogue_sha256=heads[0],
            research_head=heads[1],
            data_head=heads[2],
            evaluated_at=now,
            next_change=following,
            integration=self._data.integration,
        )


def summary(state: RightsState) -> dict[str, object]:
    """What may leave the tenant's own system: no tenant, no identity, no store revision."""
    return {
        "subject_sha256": digest([state.tenant, state.subject.kind, state.subject.identity]),
        "kind": state.subject.kind,
        "state": state.state,
        "evaluated_at": state.evaluated_at,
        "integration": state.integration.value,
    }

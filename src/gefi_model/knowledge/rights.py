"""One record that says whether something may be read now, and until when (issue #127).

A reader that keeps an answer asks `current` before each use. It compares the stores, the catalogue and the clock with
the record, so a withdrawal shows at the next read, also for an answer that is already in a cache. The record permits
nothing by itself, and it holds no content and no source name.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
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
    research_head: Digest | None = Field(
        description="The knowledge stores, their policy and their guard. Null when unread."
    )
    data_head: Digest | None = Field(description="The data store. Null when it could not be read.")
    evaluated_at: Timestamp
    next_change: Timestamp | None = Field(description="The first moment at which the answer can change by itself.")
    needed_clearances: tuple[Identifier, ...] = Field(
        description="What a reader must hold besides tenant and purpose. Empty unless the state is allowed."
    )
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
            needed: set[str] = set()
            try:
                heads = self._heads()
                reasons, needed = self._reasons(access, subject, use, purpose)
                following = self._next(now)
                settled = self._heads() == heads
            except sqlite3.Error:
                return self._made(access, subject, use, purpose, "unavailable", ["store_unavailable"], heads, now, None)
            later = self._data.now
            if settled and now <= later and (following is None or later < following):
                state: Literal["allowed", "denied"] = "denied" if reasons else "allowed"
                return self._made(access, subject, use, purpose, state, reasons, heads, now, following, needed)
        return self._made(access, subject, use, purpose, "unavailable", ["changed_meanwhile"], (None,) * 3, now, None)

    def current(self, access: Access, known: RightsState) -> bool:
        """Whether a kept answer may still be used. A cheap question, meant for every read of a cache.

        False only means that the state has to be asked again. Any write to a store has this effect. The answer is about
        `known.subject` and `known.use` and nothing else, so a cache is keyed on both of them, tenant and purpose.
        """
        if not access.clearances.issuperset(known.needed_clearances) or known.integration != self._data.integration:
            return False
        if known.tenant != access.tenant or known.purpose not in access.purposes or known.state != "allowed":
            return False
        now = self._data.now
        if now < known.evaluated_at or (known.next_change is not None and now >= known.next_change):
            return False
        try:
            settled = self._heads() == (known.catalogue_sha256, known.research_head, known.data_head)
        except sqlite3.Error:
            return False
        later = self._data.now
        return settled and now <= later and (known.next_change is None or later < known.next_change)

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
        fixed = self._offer.fixed() if self._offer else None
        return (fixed, self._data.research.revision(), self._data.audit_head())

    def _next(self, now: str) -> str | None:
        times = self._offer.changes() if self._offer else self._data.changes()
        return next((t for t in times if t > now), None)

    def _reasons(self, access: Access, subject: Subject, use: DataUse, purpose: str) -> tuple[list[str], set[str]]:
        """The reasons, and the clearances that a reader needs."""
        require(use in RIGHTS_USE, "use_unknown")
        if purpose not in access.purposes:
            return ["purpose_not_permitted"], set()
        try:
            if subject.kind == "view":
                found, needed = self._view(access, subject.identity, use, purpose)
            elif subject.kind == "specialist":
                found, needed = self._specialist(access, subject.identity, purpose), set[str]()
            else:
                found, needed = self._derivative(access, subject.identity, use, purpose)
        except Refused as problem:
            return [problem.code], set()
        return found + ([] if needed <= access.clearances else ["field_restricted"]), needed

    def _view(self, access: Access, view_id: str, use: DataUse, purpose: str) -> tuple[list[str], set[str]]:
        body, frozen_for = self._data.view(access, view_id)
        found = [] if frozen_for == use else ["use_not_frozen"]
        if body.request.purpose != purpose:
            found.append("purpose_not_permitted")
        return found + self._data.problems(access, view_id), self._data.needed_for_view(access, view_id)

    def _specialist(self, access: Access, name: str, purpose: str) -> list[str]:
        model, _, version = name.rpartition("@")
        if self._offer is None:
            return ["offer_unavailable"]
        return self._offer.problems(access.tenant, model, version, purpose, self._data.now)

    def _derivative(self, access: Access, node: str, use: DataUse, purpose: str) -> tuple[list[str], set[str]]:
        """A brief, an answer or a cache. The nearest data behind it answers as if it were asked for itself.

        A source that somebody loaded as data counts as that delivery, so nobody gets around the data by quoting its
        file. A source that nobody loaded belongs to the project, and every tenant may use what rests on it.
        """
        require(node.partition(":")[0] in DERIVATIVE_KINDS, "subject_unknown")
        research, data = self._data.research, self._data
        if research.row("SELECT 1 FROM derivatives WHERE id = ?", node) is None:
            return ["subject_unknown"], set()
        found: list[str] = []
        needed: set[str] = set()
        seen, open_ = {node}, [node]
        while open_:
            item = open_.pop()
            kind, _, identity = item.partition(":")
            loaded = None
            if kind == "source":
                source, _, revision = identity.rpartition("@")
                if known := data.source_delivery(source):
                    loaded, tenant, imported = known
                    if tenant != access.tenant or revision != imported:
                        return ["subject_unknown"], set()  # The same answer as for something that does not exist.
            elif kind == "dataset":
                if not data.owns(access, identity):
                    return ["subject_unknown"], set()
                if self._is_view(item):
                    more, fields = self._view(access, identity, use, purpose)
                    found, needed = found + more, needed | fields
                    continue
                loaded = identity
            if loaded:
                found += data.delivery_problems(loaded, use, purpose)
                needed |= data.needed_for_delivery(loaded)
                continue
            parents = research.db.execute(
                "SELECT parent FROM edges WHERE child = ? ORDER BY parent", (item,)
            ).fetchall()
            open_ += [row["parent"] for row in parents if row["parent"] not in seen]
            seen |= {row["parent"] for row in parents}
        return found + research.node_problems(node, RIGHTS_USE[use]), needed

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
        needed: Iterable[str] = (),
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
            needed_clearances=tuple(sorted(needed)) if state == "allowed" else (),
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

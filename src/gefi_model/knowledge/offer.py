"""Whether one tenant may be offered one version of a specialist now, for one purpose (issues #35, #36 and #43).

It joins the catalogue, the profiles, the research store and the datasets. It keeps no answer and enables nothing: an
empty list only means that these owners know no objection. Licences, reviews and releases belong to others.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from gefi_model.canonical import digest
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.knowledge.catalogue import Catalogue, Checks, SpecialistProfile, eligibility
from gefi_model.knowledge.datasets import DatasetStore
from gefi_model.knowledge.policy import require

TOLERANCE = timedelta(minutes=1)


class Offer:
    def __init__(
        self,
        catalogue: Catalogue,
        profiles: Iterable[SpecialistProfile],
        data: DatasetStore,
        *,
        tools: frozenset[str],
        engines: frozenset[str],
    ) -> None:
        listed = tuple(profiles)
        self._profiles = {(p.model_id, p.version): p for p in listed}
        require(len(self._profiles) == len(listed), "profile_repeated")
        self._current = {
            p.model_id: p
            for p in listed
            if p.model_id in catalogue.entries and catalogue.entries[p.model_id].row.version == p.version
        }
        self._catalogue, self._data, self._tools, self._engines = catalogue, data, tools, engines

    def problems(self, tenant: str, model_id: str, version: str, purpose: str, now: str) -> list[str]:
        """Rights are only known for the present, so a question about another time is a problem and not an answer."""
        profile = self._profiles.get((model_id, version))
        if profile is None:
            return ["profile_unknown"]
        research = self._data.research
        clock = research.now
        if abs(parse_timestamp(now) - parse_timestamp(clock)) > TOLERANCE:
            return ["asked_for_another_time"]
        checks = Checks(
            source=lambda source_id, revision: research.source_problems(source_id, revision, "rag"),
            dataset=self._data.check(tenant, purpose),
            tools=self._tools,
            engines=self._engines,
        )
        at = max(now, clock)
        return list(eligibility(profile, self._catalogue, checks, now=at, profiles=self._current).problems)

    def changes(self) -> tuple[str, ...]:
        """Every later time at which an answer can change although nothing is written. It can name more than needed."""
        research = self._data.research
        # An answer may be asked up to the tolerance early, so times that have just passed still count.
        since = format_timestamp(parse_timestamp(research.now) - TOLERANCE)
        found = {n.expires_at for p in self._profiles.values() for n in p.evaluations if n.expires_at}
        found |= {row[0] for row in research.db.execute("SELECT fresh_until FROM revisions")}
        found |= {row[0] for row in research.db.execute("SELECT expires_at FROM rights WHERE decision = 'granted'")}
        return tuple(sorted(t for t in found if t > since))

    def revision(self) -> str:
        """Changes with every write to the stores and with every other catalogue, profile, tool or engine."""
        heads = [
            store.db.execute("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            for store in (self._data.research, self._data)
        ]
        return digest(
            {
                "catalogue": self._catalogue.digest,
                "profiles": sorted(p.digest() for p in self._profiles.values()),
                "allowed": [sorted(self._tools), sorted(self._engines)],
                "stores": [row[0] if row else None for row in heads],
            }
        )

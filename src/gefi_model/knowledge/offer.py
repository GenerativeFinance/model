"""Whether one tenant may be offered one version of a specialist now, for one purpose (issues #35, #36 and #43).

It joins the catalogue, the profiles, the terms of each version, the research store and the datasets. It keeps no answer
and enables nothing: an empty list only means that no owner objects. Reviews and releases have other owners.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    Identifier,
    Integration,
    Model,
    ShortText,
    Timestamp,
    format_timestamp,
    inconsistent,
    parse_timestamp,
    require_unique,
)
from gefi_model.knowledge.catalogue import Catalogue, Checks, SpecialistProfile, eligibility
from gefi_model.knowledge.datasets import DatasetStore
from gefi_model.knowledge.policy import Refused, require, same

TOLERANCE = timedelta(minutes=1)
Version = tuple[str, str]


class VersionTerms(Contract):
    """What a rights officer decided about offering one version. Without it, a version may be offered to nobody."""

    CONTRACT: ClassVar[str] = "gefi.model.version-terms.v1"
    contract: Literal["gefi.model.version-terms.v1"] = "gefi.model.version-terms.v1"

    model_id: Identifier
    version: Identifier
    licence_id: Identifier
    licence_sha256: Digest = Field(description="Of the text that was reviewed.")
    limitations: Annotated[tuple[ShortText, ...], Field(max_length=32)] = Field(description="Shown to every tenant.")
    tenants: Annotated[tuple[Identifier, ...], Field(max_length=1_000)] = Field(description="Empty means nobody.")
    purposes: Annotated[tuple[Identifier, ...], Field(max_length=64)]
    not_before: Timestamp
    expires_at: Timestamp
    withdrawn_at: Timestamp | None = None
    author: Identifier = Field(description="Who made the version.")
    decided_by: Identifier
    integration: Integration

    @model_validator(mode="after")
    def _whole(self) -> Self:
        require_unique(self.tenants, "tenant")
        require_unique(self.purposes, "purpose")
        if self.not_before >= self.expires_at:
            raise inconsistent("terms must hold for some time")
        if same(self.author, self.decided_by):
            raise inconsistent("the author of a version does not decide its rights")
        return self

    def problems(self, tenant: str, purpose: str, now: str) -> list[str]:
        wrong = {
            "version_withdrawn": self.withdrawn_at is not None and self.withdrawn_at <= now,
            "version_terms_not_yet_valid": self.not_before > now,
            "version_terms_expired": self.expires_at <= now,
            "tenant_not_eligible": tenant not in self.tenants,
            "purpose_not_licensed": purpose not in self.purposes,
            "version_terms_are_mock": self.integration is Integration.MOCK,
        }
        return [code for code, bad in wrong.items() if bad]


class PastEvaluation(Model):
    version: Identifier
    requirement: Identifier
    receipt_sha256: Digest | None = Field(description="Null when it was only required and never done.")
    expires_at: Timestamp | None
    standing: Literal["current", "expired", "not_done", "mock", "unbound", "not_passed"]


class OfferEvidence(Contract):
    """The facts for a marketplace review. It has no field for an approval, and it goes stale with `until`."""

    CONTRACT: ClassVar[str] = "gefi.model.offer-evidence.v1"
    contract: Literal["gefi.model.offer-evidence.v1"] = "gefi.model.offer-evidence.v1"

    tenant: Identifier
    model_id: Identifier
    version: Identifier
    purpose: Identifier
    problems: tuple[Code, ...]
    licence_id: Identifier | None
    limitations: tuple[ShortText, ...] = Field(description="Of the licence. The profile has those of the model.")
    evaluations: tuple[PastEvaluation, ...] = Field(
        description="Of every version of this model for which the tenant has terms."
    )
    not_checked: tuple[Code, ...]
    revision: Digest
    asked_at: Timestamp
    until: Timestamp | None = Field(description="The first moment at which the answer can change by itself.")
    approved: Literal[False] = False
    published: Literal[False] = False


class Offer:
    def __init__(
        self,
        catalogue: Catalogue,
        profiles: Iterable[SpecialistProfile],
        data: DatasetStore,
        *,
        tools: frozenset[str],
        engines: frozenset[str],
        terms: Iterable[VersionTerms] = (),
        knowledge: Mapping[Version, Callable[[], Iterable[str]]] | None = None,
    ) -> None:
        """`knowledge` answers for the assembly of a version, for example with `assembly.problems`."""
        listed = tuple(profiles)
        self._profiles = {(p.model_id, p.version): p for p in listed}
        require(len(self._profiles) == len(listed), "profile_repeated")
        self._current = {
            p.model_id: p
            for p in listed
            if p.model_id in catalogue.entries and catalogue.entries[p.model_id].row.version == p.version
        }
        given = tuple(terms)
        self._terms = {(t.model_id, t.version): t for t in given}
        require(len(self._terms) == len(given), "terms_repeated")
        # The same people may decide here as in the research store.
        for item in given:
            data.research.policy.check("rights_officers", item.decided_by)
        self._catalogue, self._data, self._tools, self._engines = catalogue, data, tools, engines
        self._knowledge = dict(knowledge or {})
        # Records are immutable, so their digest is made once and not at every question.
        self._given = digest(
            {
                "catalogue": catalogue.digest,
                "profiles": sorted(p.digest() for p in listed),
                "terms": sorted(t.digest() for t in given),
                "allowed": [sorted(tools), sorted(engines)],
            }
        )

    def problems(self, tenant: str, model_id: str, version: str, purpose: str, now: str) -> list[str]:
        """Rights are only known for the present, so a question about another time is a problem and not an answer.

        A version for which nobody can ask about the knowledge has the problem `knowledge_not_checked`.
        """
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
        held = self._terms.get((model_id, version))
        found = held.problems(tenant, purpose, at) if held else ["version_terms_missing"]
        ask = self._knowledge.get((model_id, version))
        found += ask() if ask else ["knowledge_not_checked"]
        found += eligibility(profile, self._catalogue, checks, now=at, profiles=self._current).problems
        return list(dict.fromkeys(found))

    def evidence(self, tenant: str, model_id: str, version: str, purpose: str, now: str) -> OfferEvidence:
        """The same answer with its licence, history and end, for whoever reviews an offer."""
        for _ in range(3):
            revision = self.revision()
            problems = self.problems(tenant, model_id, version, purpose, now)
            until = next((t for t in self.changes() if t > now), None)
            if self.revision() == revision:
                break
        else:  # An answer from before a write must not carry the revision from after it.
            raise Refused("offer_changed_meanwhile")
        # A tenant that may not have a version does not learn its licence or history either. This looks at the terms
        # themselves, because `problems` can end before it comes to the tenant.
        mine = {v for (m, v), t in self._terms.items() if m == model_id and tenant in t.tenants}
        held = self._terms[(model_id, version)] if version in mine else None
        versions = {v for m, v in self._profiles if m == model_id}
        unseen = [] if (model_id, version) in self._knowledge else ["knowledge_not_checked"]
        if versions - mine:
            unseen.append("other_versions_withheld")
        history = [] if held is None else [
            PastEvaluation(
                version=v, requirement=n.requirement, receipt_sha256=n.receipt_digest, expires_at=n.expires_at,
                standing="not_done" if n.receipt_digest is None or n.expires_at is None
                else "unbound" if not n.bound
                else "not_passed" if n.verdict != "passed"
                else "mock" if n.integration is Integration.MOCK
                else "expired" if n.expires_at <= now else "current",
            )
            for (m, v), p in sorted(self._profiles.items()) if m == model_id and v in mine for n in p.evaluations
        ]  # fmt: skip
        return OfferEvidence(
            tenant=tenant,
            model_id=model_id,
            version=version,
            purpose=purpose,
            problems=tuple(problems),
            licence_id=held.licence_id if held else None,
            limitations=held.limitations if held else (),
            evaluations=tuple(history),
            not_checked=tuple(unseen),
            revision=revision,
            asked_at=now,
            until=until,
        )

    def users_of(self, tenant: str, dataset_id: str) -> tuple[Version, ...]:
        """Every version that needs this kind of data, directly or through another specialist."""
        contract = self._data.contract_of(tenant, dataset_id)
        found = {key for key, p in self._profiles.items() if any(n.contract == contract for n in p.datasets)}
        while True:
            names = {model_id for model_id, _ in found}
            more = {key for key, p in self._profiles.items() if names & set(p.dependencies)} - found
            if not more:
                return tuple(sorted(found))
            found |= more

    def changes(self) -> tuple[str, ...]:
        """Every later time at which an answer can change although nothing is written. It can name more than needed."""
        research = self._data.research
        # An answer may be asked up to the tolerance early, so times that have just passed still count.
        since = format_timestamp(parse_timestamp(research.now) - TOLERANCE)
        found = {n.expires_at for p in self._profiles.values() for n in p.evaluations if n.expires_at}
        found |= set(self._data.changes())
        found |= {t for v in self._terms.values() for t in (v.not_before, v.expires_at, v.withdrawn_at) if t}
        return tuple(sorted(t for t in found if t > since))

    def revision(self) -> str:
        """Changes with every write to the stores and with every other catalogue, profile, tool or engine.

        What `knowledge` says is asked each time, since it can change without a write to these stores.
        """
        heads = [
            store.db.execute("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            for store in (self._data.research, self._data)
        ]
        return digest({"fixed": self.fixed(), "stores": [row[0] if row else None for row in heads]})

    def fixed(self) -> str:
        """The part of the revision that no store holds: catalogue, profiles, terms, tools, engines and knowledge."""
        return digest(
            {
                "given": self._given,
                "knowledge": [[*key, sorted(ask())] for key, ask in sorted(self._knowledge.items())],
            }
        )

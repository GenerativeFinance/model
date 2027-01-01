"""What one specialist may know, for one tenant and purpose, with the reason for every gap (issue #174).

A package lists knowledge slots. Each slot names the admitted claims that fill it, with their exact sources, rights and
end, or says why it is empty. It holds no text and no name of anything that the tenant may not use. It is always
disabled: `complete` only means that a person can review it.

Nothing here keeps a decision of its own. `Held` asks the owners again before every use, and once it has said no it
does not say yes again.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from typing import Annotated, Any, ClassVar, Literal, Self, get_args

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    GitSha,
    Identifier,
    Integration,
    Model,
    ShortText,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.assembly import SpecialistAssembly
from gefi_model.knowledge.assembly import problems as assembly_problems
from gefi_model.knowledge.contracts import Claim, ClaimKind
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.library import EngineCard, Library, Section, SpecialistCard
from gefi_model.knowledge.pairing import PairDecision, Pairing
from gefi_model.knowledge.policy import Refused, require, same
from gefi_model.knowledge.products import DataUse

Permission = Literal["retrieval", "display", "evaluation", "calculation", "adaptation"]
PERMISSIONS: tuple[Permission, ...] = get_args(Permission)
NEEDS: Mapping[Permission, tuple[str, DataUse]] = {
    "retrieval": ("rag", "retrieval"),
    "display": ("redistribution", "export"),
    "evaluation": ("rag", "research"),
    "calculation": ("commercial", "computation"),
    "adaptation": ("training", "training"),
}
"""The right to a source, and the use of data, that each permission needs. The product has no right for evaluation, so
only a grant that names it, or data of the tenant's own, can allow it."""
EngineFact = Literal["scope", "limitations", "inputs", "outputs", "units", "horizon", "rounding", "missingValues"]
Closure = Literal["complete", "incomplete", "unavailable"]
HIDDEN = "no_claim_available"
"""One answer for a claim that does not exist and for one that belongs to somebody else."""
TRIES = 3


class Slot(Model):
    """One thing that a specialist must know, as a person listed it."""

    name: Identifier
    asks: ShortText
    engine: tuple[EngineFact, ...] = Field(default=(), description="What the engine's declaration has to state too.")
    models: tuple[Identifier, ...] = Field(default=(), description="Definitions whose engines have to be sound.")


class SlotList(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.knowledge-slots.v1"
    contract: Literal["gefi.model.knowledge-slots.v1"] = "gefi.model.knowledge-slots.v1"

    model_id: Identifier
    engine_version: Identifier
    slots: Annotated[tuple[Slot, ...], Field(min_length=1, max_length=64)]
    author: Identifier

    @model_validator(mode="after")
    def _whole(self) -> Self:
        require_unique([s.name for s in self.slots], "slot")
        return self


class ProjectGrant(Contract):
    """A rights officer lets some tenants use one project source. Rights to the source are asked as well."""

    CONTRACT: ClassVar[str] = "gefi.model.project-grant.v1"
    contract: Literal["gefi.model.project-grant.v1"] = "gefi.model.project-grant.v1"

    source_id: Identifier
    revision: Identifier
    tenants: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=1_000)]
    purposes: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=64)]
    permissions: Annotated[tuple[Permission, ...], Field(min_length=1)]
    not_before: Timestamp
    expires_at: Timestamp
    withdrawn_at: Timestamp | None = None
    requested_by: Identifier
    decided_by: Identifier

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if self.not_before >= self.expires_at:
            raise inconsistent("a grant must hold for some time")
        if same(self.requested_by, self.decided_by):
            raise inconsistent("nobody grants their own request")
        return self

    def covers(self, tenant: str, purpose: str, permission: Permission, now: str) -> bool:
        return (
            tenant in self.tenants
            and purpose in self.purposes
            and permission in self.permissions
            and self.not_before <= now < self.expires_at
            and (self.withdrawn_at is None or now < self.withdrawn_at)
        )


class Dependencies(Model):
    """What a comparison of product revisions says about the files behind the engine. Session C owns it."""

    closure: Closure
    evidence_sha256: Digest | None

    @model_validator(mode="after")
    def _shown(self) -> Self:
        if (self.closure == "unavailable") != (self.evidence_sha256 is None):
            raise inconsistent("exactly an unavailable comparison has no evidence")
        return self


UNKNOWN = Dependencies(closure="unavailable", evidence_sha256=None)


class ExactEvidence(Model):
    source_id: Identifier
    revision: Identifier
    content_sha256: Digest | None
    quote_sha256: Digest


class UsedClaim(Model):
    claim_id: Identifier
    claim_sha256: Digest
    kind: ClaimKind
    evidence: tuple[ExactEvidence, ...]
    derived_from: tuple[Identifier, ...]
    rights_sha256: Digest = Field(description="Every decision about every source behind it, also about uses it lacks.")
    permissions: tuple[Permission, ...]
    known_at: Timestamp
    expires_at: Timestamp


class SlotState(Model):
    slot: Identifier
    claims: tuple[UsedClaim, ...]
    engine_sha256: Digest | None = Field(description="Of what the engine states for this slot.")
    blocked: tuple[Code, ...]


class PermissionState(Model):
    permission: Permission
    blocked: tuple[Code, ...] = Field(description="Empty means that the owners of the knowledge do not object.")


class KnowledgePackage(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.knowledge-package.v1"
    contract: Literal["gefi.model.knowledge-package.v1"] = "gefi.model.knowledge-package.v1"

    tenant: Identifier
    purpose: Identifier
    model_id: Identifier
    definition: Identifier
    engine_version: Identifier
    engine_sha256: Digest
    basis_sha256: Digest
    product_commit: GitSha
    dependencies: Dependencies
    slots_sha256: Digest
    assembly_sha256: Digest
    vintage_sha256: Digest | None = Field(default=None, description="A verified input/target pairing, when supplied.")
    slots: tuple[SlotState, ...]
    permissions: tuple[PermissionState, ...]
    problems: tuple[Code, ...] = Field(description="Everything that is open, over all slots and the engine.")
    complete: bool
    knowledge_as_of: Timestamp | None = Field(description="When the newest claim became known.")
    research_head: Digest
    data_head: Digest
    compiled_at: Timestamp
    expires_at: Timestamp | None = Field(description="The first moment at which a part of it ends. Null without parts.")
    integration: Integration
    enabled: Literal[False] = False
    qualified: Literal[False] = False

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if self.complete == bool(self.problems):
            raise inconsistent("exactly a package without problems is complete")
        if tuple(p.permission for p in self.permissions) != PERMISSIONS:
            raise inconsistent("a package names the state of every permission")
        return self

    def substance(self) -> str:
        """What the package rests on. Heads and times are left out: unrelated writes do not change it."""
        body = self.model_dump(mode="json", exclude={"research_head", "data_head", "compiled_at", "expires_at"})
        for slot in body["slots"]:
            for item in slot["claims"]:
                del item["expires_at"]
        return digest(body)


@dataclass(frozen=True)
class _Snapshot:
    heads: tuple[str, str]
    revision: str
    library: Library
    grants: tuple[ProjectGrant, ...]
    dependencies: Dependencies
    related: tuple[tuple[str, Dependencies], ...]


class Compiler:
    """Joins the owners. `grants` is asked at every use, so a withdrawn grant counts at once."""

    def __init__(
        self,
        library: Library,
        data: DatasetStore,
        grants: Callable[[], Iterable[ProjectGrant]] = tuple,
        *,
        dependency_reader: Callable[[str, str, Integration], Dependencies] | None = None,
    ) -> None:
        self.library, self.data, self.grants = library, data, grants
        self.dependency_reader = dependency_reader

    def package(
        self,
        assembly: SpecialistAssembly,
        wanted: SlotList,
        access: Access,
        purpose: str,
        dependencies: Dependencies = UNKNOWN,
        *,
        vintage: PairDecision | None = None,
    ) -> KnowledgePackage:
        """Ask everything. A state that changes meanwhile never comes out."""
        require(purpose in access.purposes, "purpose_not_permitted")
        for _ in range(TRIES):
            now = self.data.now
            observed = self._snapshot(assembly, wanted, access, purpose, dependencies)
            if vintage is not None:
                require(vintage.tenant == access.tenant, "view_unknown")
                require(vintage.purposes == (purpose, purpose), "vintage_purpose_mismatch")
                require(
                    vintage.integration == self.data.integration == assembly.integration, "vintage_integration_mismatch"
                )
                Pairing(self.data).confirm(access, vintage)
            made = self._package(assembly, wanted, access, purpose, observed, vintage, now)
            settled = self._snapshot(assembly, wanted, access, purpose, dependencies)
            later = self.data.now
            if observed == settled and now <= later and (made.expires_at is None or later < made.expires_at):
                return made
        raise Refused("changed_meanwhile")

    def heads(self) -> tuple[str, str]:
        return self.data.research.audit_head(), self.data.audit_head()

    def _snapshot(
        self, assembly: SpecialistAssembly, wanted: SlotList, access: Access, purpose: str, fallback: Dependencies
    ) -> _Snapshot:
        officers = self.data.research.policy.rights_officers
        library, read = self.library, self.dependency_reader
        grants = (
            g
            for g in self.grants()
            if g.decided_by in officers and access.tenant in g.tenants and purpose in g.purposes
        )
        roots = fallback
        related = []
        if read is not None:
            roots = read(assembly.model_id, assembly.engine_version, assembly.integration)
            for name in sorted({model for slot in wanted.slots for model in slot.models}):
                model_id = library.resolve(name)
                if model_id is not None and (routed := _routed(library.cards[model_id])) is not None:
                    related.append((name, read(model_id, routed.version, assembly.integration)))
        return _Snapshot(
            self.heads(),
            self.data.research.authority_revision(),
            library,
            tuple(sorted(grants, key=lambda grant: grant.digest())),
            roots,
            tuple(related),
        )

    def _package(
        self,
        assembly: SpecialistAssembly,
        wanted: SlotList,
        access: Access,
        purpose: str,
        observed: _Snapshot,
        vintage: PairDecision | None,
        now: str,
    ) -> KnowledgePackage:
        research, library = self.data.research, observed.library
        require(library.resolve(wanted.model_id) == assembly.model_id, "slots_of_another_model")
        require(wanted.engine_version == assembly.engine_version, "slots_of_another_engine")
        card = library.cards.get(assembly.model_id)
        engine = card.engine(assembly.engine_version) if card else None
        if card is None or engine is None:
            raise Refused("engine_version_unknown")
        by_slot: dict[str, dict[str, str]] = {}
        for item in assembly.knowledge:
            by_slot.setdefault(item.concept, {})[item.claim_id] = item.claim_sha256

        @cache
        def may(source: str, revision: str, permission: Permission) -> bool:
            return self._may(source, revision, permission, observed.grants, access, purpose)

        related = dict(observed.related)
        states = [
            self._slot(slot, by_slot.get(slot.name, {}), library, engine, observed.grants, access, may, now,
                       vintage.input_cutoff if vintage else None, related)
            for slot in sorted(wanted.slots, key=lambda s: s.name)
        ]  # fmt: skip
        open_ = [code for state in states for code in state.blocked]
        # What the assembly says about its knowledge can concern somebody else's, so this tells only what the tenant may
        # know. Each of the three cases blocks every permission.
        listed = {s.name for s in wanted.slots}
        if listed != set(assembly.concepts) or not by_slot.keys() <= listed:
            whole = ["concepts_differ_from_slots"]
        else:
            whole = [] if HIDDEN in open_ else self._withdrawn(assembly)
        own = [p for p in assembly_problems(assembly, library, research) if not p.startswith(_ABOUT_KNOWLEDGE)]
        dependencies = observed.dependencies
        engine_open = [*own, *([] if dependencies.closure == "complete" else [f"dependencies_{dependencies.closure}"])]
        if not assembly.evaluations:
            engine_open.append("evaluations_not_stated")
        problems = tuple(sorted(set(open_ + whole + engine_open)))
        claims = [c for state in states for c in state.claims]
        ends = [c.expires_at for c in claims]
        if vintage is not None:
            ends.extend(t for t in self.data.changes() if t > now)
        return KnowledgePackage(
            tenant=access.tenant,
            purpose=purpose,
            model_id=card.model_id,
            definition=card.version,
            engine_version=engine.version,
            engine_sha256=engine.digest(),
            basis_sha256=engine.basis(),
            product_commit=card.commit,
            dependencies=dependencies,
            slots_sha256=wanted.digest(),
            assembly_sha256=assembly.digest(),
            vintage_sha256=vintage.digest() if vintage is not None else None,
            slots=tuple(states),
            permissions=tuple(
                PermissionState(permission=p, blocked=_objections(p, states, whole, engine_open)) for p in PERMISSIONS
            ),
            problems=problems,
            complete=not problems,
            knowledge_as_of=max((c.known_at for c in claims), default=None),
            research_head=observed.heads[0],
            data_head=observed.heads[1],
            compiled_at=now,
            expires_at=min(ends, default=None),
            integration=assembly.integration,
        )

    def _withdrawn(self, assembly: SpecialistAssembly) -> list[str]:
        """Whether the assembly itself was withdrawn or never registered.

        It is withdrawn together with any claim in it, so it is asked only when the tenant may see all of them. With a
        hidden slot, or knowledge in no slot, every permission is blocked anyway.
        """
        found = self.data.research.node_problems(f"model:{assembly.digest()}", "rag")
        return [f"assembly_{code}" for code in found if code in ("derivative_unknown", "derivative_revoked")]

    def _slot(
        self,
        slot: Slot,
        claim_ids: Mapping[str, str],
        library: Library,
        engine: EngineCard,
        grants: Sequence[ProjectGrant],
        access: Access,
        may: Callable[[str, str, Permission], bool],
        now: str,
        cutoff: str | None,
        related: Mapping[str, Dependencies],
    ) -> SlotState:
        blocked: list[str] = []
        claims = []
        for claim_id, sha256 in sorted(claim_ids.items()):
            found = self._claim(claim_id, grants, access, may, now)
            if isinstance(found, UsedClaim) and found.claim_sha256 != sha256:
                blocked.append("claim_changed")
            elif isinstance(found, UsedClaim) and cutoff is not None and found.known_at > cutoff:
                blocked.append("knowledge_after_input_cutoff")
            elif isinstance(found, UsedClaim):
                claims.append(found)
            else:
                blocked.append(found)
        if not claims and not blocked:
            blocked.append(HIDDEN)
        if claims and all(c.kind is ClaimKind.RESEARCH_PROPOSAL for c in claims):
            blocked.append("rests_on_a_proposal")
        facts = {fact: _stated(engine, fact) for fact in slot.engine}
        blocked += [f"engine_{fact.lower()}_not_stated" for fact, value in facts.items() if not value]
        parts = {model: self._model(library, model, related.get(model)) for model in sorted(slot.models)}
        blocked += [code for _, code in parts.values() if code]
        stated = {"facts": facts, "models": {m: sha256 for m, (sha256, _) in parts.items()}}
        return SlotState(
            slot=slot.name,
            claims=tuple(claims),
            engine_sha256=digest(stated) if facts or parts else None,
            blocked=tuple(sorted(set(blocked))),
        )

    def _model(self, library: Library, name: str, evidence: Dependencies | None) -> tuple[str | None, str | None]:
        """The engines of a definition that this one leans on, and what is wrong with them."""
        found = library.resolve(name)
        card: SpecialistCard | None = library.cards[found] if found else None
        if card is None:
            return None, "dependency_model_unknown"
        routed = _routed(card)
        if routed is None:
            return None, "dependency_engine_not_routed"
        basis = routed.basis() if evidence is None else digest([routed.basis(), evidence.evidence_sha256])
        if routed.problems:
            return basis, "dependency_engine_has_problems"
        return basis, f"dependency_evidence_{evidence.closure}" if evidence and evidence.closure != "complete" else None

    def _claim(
        self,
        claim_id: str,
        grants: Sequence[ProjectGrant],
        access: Access,
        may: Callable[[str, str, Permission], bool],
        now: str,
    ) -> UsedClaim | str:
        research = self.data.research
        row = research.row("SELECT digest, body, state FROM claims WHERE claim_id = ?", claim_id)
        if row is None or row["body"] is None:
            return HIDDEN
        claim = Claim.model_validate_json(row["body"])
        whole = self._with_ancestors(claim)
        sources = sorted({(e.source_id, e.revision) for c in whole for e in c.evidence})
        shared = {p for p in PERMISSIONS if all(may(s, r, p) for s, r in sources)}
        if "retrieval" not in shared:
            return HIDDEN  # Nothing else about it is said, not even that it exists.
        problems = research.problems(claim_id, "rag")
        if problems:
            return f"claim_{problems[0].removeprefix('claim_')}"[:64]
        allowed = [p for p in PERMISSIONS if p in shared and not research.problems(claim_id, NEEDS[p][0])]
        return UsedClaim(
            claim_id=claim_id,
            claim_sha256=row["digest"],
            kind=claim.kind,
            evidence=tuple(
                ExactEvidence(
                    source_id=e.source_id,
                    revision=e.revision,
                    content_sha256=self._revision(e.source_id, e.revision)["content_sha256"],
                    quote_sha256=e.quote_sha256,
                )
                for e in sorted(claim.evidence, key=lambda e: (e.source_id, e.revision, e.quote_sha256))
            ),
            derived_from=tuple(sorted(claim.derived_from)),
            rights_sha256=self._rights(sources, grants, access.tenant),
            permissions=tuple(allowed),
            known_at=max(c.known_at for c in whole),
            expires_at=self._end(whole, sources, grants, access, now),
        )

    def _with_ancestors(self, claim: Claim) -> list[Claim]:
        found, waiting = {claim.claim_id: claim}, list(claim.derived_from)
        while waiting:
            name = waiting.pop()
            if name in found:
                continue
            row = self.data.research.row("SELECT body FROM claims WHERE claim_id = ? AND body IS NOT NULL", name)
            if row:  # A purged ancestor is a problem that `ResearchStore.problems` reports.
                found[name] = Claim.model_validate_json(row["body"])
                waiting += found[name].derived_from
        return list(found.values())

    def _may(
        self,
        source_id: str,
        revision: str,
        permission: Permission,
        grants: Sequence[ProjectGrant],
        access: Access,
        purpose: str,
    ) -> bool:
        """Positive evidence only: data of this tenant, or a grant of a source that nobody loaded as data."""
        loaded = self.data.source_delivery(source_id)
        if loaded:
            delivery, tenant, imported = loaded
            return (tenant, imported) == (access.tenant, revision) and not (
                self.data.delivery_problems(delivery, NEEDS[permission][1], purpose)
                or not self.data.needed_for_delivery(delivery) <= access.clearances
            )
        return any(
            (g.source_id, g.revision) == (source_id, revision)
            and g.covers(access.tenant, purpose, permission, self.data.now)
            for g in grants
        )

    def _revision(self, source_id: str, revision: str) -> Any:
        return self.data.research.row(
            "SELECT content_sha256, fresh_until FROM revisions WHERE source_id = ? AND revision = ?",
            source_id,
            revision,
        )

    def _rights(self, sources: Iterable[tuple[str, str]], grants: Sequence[ProjectGrant], tenant: str) -> str:
        rows: list[object] = []
        for source_id, revision in sources:
            decided = self.data.research.db.execute(
                "SELECT kind, digest FROM rights WHERE source_id = ? AND revision = ? ORDER BY kind",
                (source_id, revision),
            ).fetchall()
            given = sorted(
                g.digest() for g in grants if (g.source_id, g.revision) == (source_id, revision) and tenant in g.tenants
            )
            rows.append([source_id, revision, [[r["kind"], r["digest"]] for r in decided], given])
        return digest(rows)

    def _end(
        self,
        claims: Iterable[Claim],
        sources: Iterable[tuple[str, str]],
        grants: Sequence[ProjectGrant],
        access: Access,
        now: str,
    ) -> str:
        """The first end of any claim, right, grant, delivery or fresh reading behind it, whichever use it serves."""
        research = self.data.research
        ends = {c.expires_at for c in claims}
        for source_id, revision in sources:
            ends.add(self._revision(source_id, revision)["fresh_until"])
            ends |= {
                row["expires_at"]
                for row in research.db.execute(
                    "SELECT expires_at FROM rights WHERE source_id = ? AND revision = ? AND decision = 'granted'",
                    (source_id, revision),
                )
            }
            for grant in grants:
                if (grant.source_id, grant.revision) == (source_id, revision) and access.tenant in grant.tenants:
                    ends |= {grant.expires_at, *([grant.withdrawn_at] if grant.withdrawn_at else [])}
            if self.data.delivery_of(source_id):
                ends |= set(self.data.changes())  # It can name more than needed, and never less.
        return min((end for end in ends if end > now), default=now)


_ABOUT_KNOWLEDGE = ("knowledge_", "assembly_", "concept_", "concepts_")


def _routed(card: SpecialistCard) -> EngineCard | None:
    """Choose only the version explicitly routed in the product."""
    engines = [engine for engine in card.engines if engine.routed]
    return engines[0] if len(engines) == 1 else None


def _stated(engine: EngineCard, fact: EngineFact) -> object:
    match fact:
        case "scope":
            return list(engine.permitted_use)
        case "limitations":
            return list(engine.limitations)
        case "inputs":
            return engine.input.sha256 if engine.input else None
        case "outputs":
            return engine.output.sha256 if engine.output else None
        case _:
            return [[n.about, n.text] for n in engine.definitions if n.about.split(".")[0] == fact]


def _objections(
    permission: Permission, states: Iterable[SlotState], whole: Iterable[str], engine: Iterable[str]
) -> tuple[Code, ...]:
    found = set(whole)
    for state in states:
        found |= set(state.blocked)
        if any(permission not in claim.permissions for claim in state.claims):
            found.add(f"{permission}_not_granted")
    if permission == "calculation":
        found |= set(engine)
    if permission == "adaptation":
        found.add("training_not_authorized")  # Rights alone never start a training run.
    return tuple(sorted(found))


class Held:
    """A package that a process keeps. Ask `problems` before every retrieval, explanation or reuse.

    It ends for good at the first objection. Rights that are granted again, or an older copy of a store, need a new
    package, so an old decision never comes back.
    """

    def __init__(
        self,
        compiler: Compiler,
        package: KnowledgePackage,
        assembly: SpecialistAssembly,
        wanted: SlotList,
        access: Access,
        *,
        vintage: PairDecision | None = None,
    ) -> None:
        self.package = package
        self._compiler, self._assembly, self._wanted, self._access = compiler, assembly, wanted, access
        self._slots_sha256 = wanted.digest()
        self._vintage = vintage
        self._ended: str | None = None
        self._asked: _Snapshot | None = None
        self._watched: frozenset[str] = frozenset()
        self._seen = (package.research_head, package.data_head)
        self._last = package.compiled_at
        self._expires_at = package.expires_at

    def problems(self, permission: Permission) -> list[str]:
        """Why the package may not serve this now. It says no more than the package itself did."""
        if ended := self.objection():
            return [ended]
        return next(list(p.blocked) for p in self.package.permissions if p.permission == permission)

    def objection(self) -> str | None:
        """Whether the held evidence is still current, separately from its original permission findings."""
        if self._ended is None:
            try:
                self._ended = self._check()
            except Refused as problem:
                self._ended = str(problem.code)
            except (sqlite3.Error, OSError):
                self._ended = "package_evidence_unavailable"
        return self._ended

    def _check(self) -> str | None:
        package, data = self.package, self._compiler.data
        if (
            package.tenant != self._access.tenant
            or package.assembly_sha256 != self._assembly.digest()
            or package.slots_sha256 != self._slots_sha256
            or package.purpose not in self._access.purposes
            or package.vintage_sha256 != (self._vintage.digest() if self._vintage is not None else None)
        ):
            return "package_of_another_request"
        now = data.now
        if now < self._last:
            return "clock_went_back"
        self._last = now
        if self._expires_at is not None and now >= self._expires_at:
            return "package_expired"
        if not (data.research.has_event(self._seen[0]) and data.has_event(self._seen[1])):
            return "store_older_than_package"
        asked = self._compiler._snapshot(
            self._assembly, self._wanted, self._access, package.purpose, package.dependencies
        )
        if asked != self._asked:
            if self._only_unrelated_sources(asked):
                self._seen, self._asked = asked.heads, asked
            else:
                current = self._compiler.package(
                    self._assembly,
                    self._wanted,
                    self._access,
                    package.purpose,
                    package.dependencies,
                    vintage=self._vintage,
                )
                if current.substance() != package.substance():
                    return "package_changed"
                self._seen, self._asked = (current.research_head, current.data_head), asked
                if current.expires_at is not None and (
                    self._expires_at is None or current.expires_at < self._expires_at
                ):
                    self._expires_at = current.expires_at
                if current.complete and self._vintage is None:
                    sources = data.research.ancestor_sources(f"model:{self._assembly.digest()}")
                    self._watched = (
                        sources if not any(data.source_delivery(source) for source in sources) else frozenset()
                    )
        later = data.now
        if later < now:
            return "clock_went_back"
        self._last = later
        if self._expires_at is not None and later >= self._expires_at:
            return "package_expired"
        return None

    def _only_unrelated_sources(self, asked: _Snapshot) -> bool:
        previous = self._asked
        return (
            previous is not None
            and bool(self._watched)
            and previous.heads[1] == asked.heads[1]
            and replace(previous, heads=asked.heads) == asked
            and self._compiler.data.research.only_unrelated_sources(previous.heads[0], asked.heads[0], self._watched)
            and self._compiler.heads() == asked.heads
        )


def public(package: KnowledgePackage) -> dict[str, Any]:
    """What may leave the tenant's own system: which slots are open and why. No tenant, claim, source or revision."""
    return {
        "report": "gefi.model.knowledge-package-summary.v1",
        "model_id": package.model_id,
        "engine_version": package.engine_version,
        "engine_sha256": package.engine_sha256,
        "product_commit": package.product_commit,
        "slots": {s.slot: {"filled": not s.blocked, "blocked": list(s.blocked)} for s in package.slots},
        "permissions": {p.permission: list(p.blocked) for p in package.permissions},
        "problems": list(package.problems),
        "complete": package.complete,
        "enabled": False,
        "qualified": False,
        "integration": package.integration.value,
    }


def binding(package: KnowledgePackage, template: Mapping[str, Any], *, name: str, version: str) -> dict[str, Any]:
    """The package in the form of a `gefi.model.specialist-binding.v1`, made from session A's template.

    Whatever is not complete is `withdrawn`. A complete one is a rehearsal, which is all that the form can say.
    """
    return {
        **template,
        "specialist_id": name,
        "version": version,
        "status": "rehearsal" if package.complete and template["status"] == "rehearsal" else "withdrawn",
        "knowledge": {s.slot: {"required": True, "max_age_days": None} for s in package.slots},
    }


def _matches(card: SpecialistCard, engine: EngineCard, listed: SlotList, package: KnowledgePackage) -> bool:
    return (
        package.product_commit == card.commit
        and package.definition == card.version
        and package.engine_sha256 == engine.digest()
        and package.basis_sha256 == engine.basis()
        and package.slots_sha256 == listed.digest()
    )


def _family_version(
    card: SpecialistCard,
    version: str,
    listed: SlotList | None,
    package: KnowledgePackage | None,
    standing: str | None,
) -> dict[str, Any]:
    engine = card.engine(version)
    blockers: list[str] = list(engine.problems) if engine else ["engine_not_unique_or_unknown"]
    problems = []
    if listed is None:
        problems.append("slots_not_listed")
    if package is None:
        problems.append("no_package")
    elif engine is None or listed is None or not _matches(card, engine, listed, package):
        problems.append("package_revision_mismatch")
    elif standing is not None:
        problems.append(standing)

    # A previous package is never used for concept coverage when another read has invalidated it.
    current = package if not problems else None
    by_slot = {slot.slot: slot for slot in current.slots} if current else {}
    concepts: dict[str, list[str]] = {}
    for slot in listed.slots if listed else ():
        state = by_slot.get(slot.name)
        concepts[slot.name] = list(state.blocked) if state else problems or ["concept_not_attested"]
    unresolved = blockers + problems
    if current:
        unresolved.extend(current.problems)
        unresolved.extend(next(p.blocked for p in current.permissions if p.permission == "retrieval"))
    return {
        "concepts": dict(sorted(concepts.items())),
        "missing_concepts": sorted(name for name, why in concepts.items() if why),
        "unresolved_evidence": sorted(set(unresolved)),
        "ready_for_review": not unresolved and all(not why for why in concepts.values()),
    }


def coverage(
    library: Library, wanted: Iterable[SlotList], packages: Iterable[KnowledgePackage], *, live: Iterable[Held] = ()
) -> dict[str, Any]:
    """For every definition, why no package can be reviewed yet. It makes no card and suggests no specialist."""
    slots: dict[str, dict[str, SlotList]] = {}
    for wanted_slot in wanted:
        model_id = library.resolve(wanted_slot.model_id)
        if model_id is None:
            raise Refused("slots_of_unknown_model")
        versions = slots.setdefault(model_id, {})
        require(wanted_slot.engine_version not in versions, "slots_repeated")
        versions[wanted_slot.engine_version] = wanted_slot
    held = tuple(live)
    require(len({(item.package.tenant, item.package.purpose) for item in held}) <= 1, "coverage_scope_mixed")
    made: dict[tuple[str, str], KnowledgePackage] = {}
    for package in (*packages, *(item.package for item in held)):
        key = (package.model_id, package.engine_version)
        require(key not in made, "package_repeated")
        require(package.model_id in library.cards, "package_of_unknown_model")
        made[key] = package
    checked = {(item.package.model_id, item.package.engine_version): item.objection() for item in held}
    rows = {}
    families: dict[str, dict[str, Any]] = {}
    for model_id, card in sorted(library.cards.items()):
        reasons = [] if card.engines else ["no_engine_declared"]
        reasons += ["engine_has_problems"] if any(e.problems for e in card.engines) else []
        parts: tuple[Section, ...] = ("scope", "inputs", "limitations")
        reasons += [f"{part}_not_stated" for part in parts if card.sections[part] == "not_stated"]
        if card.evidence_state == "no_admitted_evidence":
            reasons.append("no_admitted_evidence")
        if model_id not in slots:
            reasons.append("slots_not_listed")
        else:
            gaps: list[tuple[str, ...]] = []
            for version, listed in slots[model_id].items():
                engine = card.engine(version)
                package_at = made.get((model_id, version))
                if engine is None:
                    gaps.append(("slot_engine_unknown",))
                elif package_at is None:
                    gaps.append(("no_package",))
                elif not _matches(card, engine, listed, package_at):
                    gaps.append(("package_revision_mismatch",))
                elif ended := checked.get((model_id, version)):
                    gaps.append((ended,))
                else:
                    gaps.append(package_at.problems)
            if all(gaps):
                reasons += [reason for gap in gaps for reason in gap]
        rows[model_id] = sorted(set(reasons))
        listed_versions = slots.get(model_id, {})
        engine_versions = {engine.version for engine in card.engines} | listed_versions.keys()
        families.setdefault(card.family, {})[model_id] = {
            "definition_gaps": rows[model_id],
            "versions": {
                version: _family_version(
                    card,
                    version,
                    listed_versions.get(version),
                    made.get((model_id, version)),
                    checked.get((model_id, version), "package_not_revalidated"),
                )
                for version in sorted(engine_versions)
            },
        }
    return {
        "report": "gefi.model.knowledge-coverage.v1",
        "product": dict(library.source),
        "definitions": len(rows),
        "refused_definitions": len(library.refused),
        "slots_listed": len(slots),
        "slot_versions_listed": sum(len(versions) for versions in slots.values()),
        "declared_engine_records": sum(len(card.engines) for card in library.cards.values()),
        "packages": len(made),
        "ready_for_review": sum(not r for r in rows.values()),
        "qualified": 0,
        "reasons": dict(sorted(Counter(r for reasons in rows.values() for r in reasons).items())),
        "rows": rows,
        "families": dict(sorted(families.items())),
    }

"""Put one specialist together from a card, admitted knowledge, a deterministic engine and evaluation needs (issue #35).

An assembly names its parts by digest and holds no text of them. It is registered under every claim that it uses, so a
withdrawal reaches it at once. `problems` asks all owners again at every call. An empty list allows a supervised trial
to be reviewed. It qualifies nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import (
    Contract,
    Digest,
    Identifier,
    Integration,
    Model,
    Timestamp,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.catalogue import (
    Catalogue,
    DatasetNeed,
    Engine,
    EvaluationNeed,
    SourceClaim,
    SpecialistProfile,
)
from gefi_model.knowledge.contracts import ClaimKind
from gefi_model.knowledge.library import EngineCard, Library, SpecialistCard, slug
from gefi_model.knowledge.policy import Refused, require
from gefi_model.knowledge.research import ResearchStore


class Knowledge(Model):
    concept: Identifier
    claim_id: Identifier
    claim_sha256: Digest


class SpecialistAssembly(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.specialist-assembly.v1"
    contract: Literal["gefi.model.specialist-assembly.v1"] = "gefi.model.specialist-assembly.v1"

    model_id: Identifier
    definition: Identifier = Field(description="Version of the definition on the card.")
    engine_version: Identifier
    basis_sha256: Digest = Field(description="The engine's code, shapes, units, limits and permitted use.")
    concepts: Annotated[tuple[Identifier, ...], Field(max_length=64)] = Field(
        description="What a user of the model has to know, as a person listed it."
    )
    knowledge: Annotated[tuple[Knowledge, ...], Field(max_length=256)]
    datasets: Annotated[tuple[DatasetNeed, ...], Field(max_length=32)]
    evaluations: Annotated[tuple[EvaluationNeed, ...], Field(max_length=16)]
    tools: Annotated[tuple[Identifier, ...], Field(max_length=32)]
    author: Identifier
    owner: Identifier
    integration: Integration
    assembled_at: Timestamp

    @model_validator(mode="after")
    def _whole(self) -> Self:
        require_unique(self.concepts, "concept")
        require_unique([f"{k.concept}|{k.claim_id}" for k in self.knowledge], "knowledge")
        if not {k.concept for k in self.knowledge} <= set(self.concepts):
            raise inconsistent("knowledge belongs to a listed concept")
        return self


def assemble(
    library: Library,
    research: ResearchStore,
    *,
    model: str,
    engine_version: str,
    concepts: Iterable[str],
    knowledge: Iterable[tuple[str, str]],
    datasets: Iterable[DatasetNeed],
    evaluations: Iterable[EvaluationNeed],
    tools: Iterable[str],
    author: str,
    owner: str,
    integration: Integration = Integration.MOCK,
) -> SpecialistAssembly:
    """Name the parts as they are now. A claim that may not be used, or an engine that nobody declared, is refused.

    The order in which concepts, claims and tools are given makes no difference.
    """
    card, engine = _parts(library, model, engine_version)
    parts = []
    for concept, claim_id in knowledge:
        problems = research.problems(claim_id, "rag")
        if problems:
            raise Refused(problems[0])
        parts.append(Knowledge(concept=concept, claim_id=claim_id, claim_sha256=_claim(research, claim_id)[0]))
    made = SpecialistAssembly(
        model_id=card.model_id,
        definition=card.version,
        engine_version=engine_version,
        basis_sha256=engine.basis(),
        concepts=tuple(sorted(concepts)),
        knowledge=tuple(sorted(parts, key=lambda k: (k.concept, k.claim_id))),
        datasets=tuple(datasets),
        evaluations=tuple(evaluations),
        tools=tuple(sorted(tools)),
        author=author,
        owner=owner,
        integration=integration,
        assembled_at=research.now,
    )
    if parts:
        research.register_derivative(
            made.digest(),
            kind="model",
            use="rag",
            parents=sorted({f"claim:{k.claim_id}" for k in parts}),
            actor=author,
        )
    return made


def _parts(library: Library, model: str, version: str) -> tuple[SpecialistCard, EngineCard]:
    name = library.resolve(model)
    if name is None:
        raise Refused("model_unknown")
    card = library.cards[name]
    engine = card.engine(version)
    if engine is None:
        raise Refused("engine_version_unknown")
    return card, engine


def _claim(research: ResearchStore, claim_id: str) -> tuple[str, str]:
    row = research.row("SELECT digest, kind FROM claims WHERE claim_id = ?", claim_id)
    require(row, "claim_unknown")
    return row["digest"], row["kind"]


def problems(assembly: SpecialistAssembly, library: Library, research: ResearchStore) -> list[str]:
    """Why this assembly may not be tried now. Engines, data and evaluations are judged by `catalogue.eligibility`."""
    try:
        card, engine = _parts(library, assembly.model_id, assembly.engine_version)
    except Refused as error:
        return [str(error.code)]
    found = []
    if card.version != assembly.definition:
        found.append("definition_changed")
    if engine.basis() != assembly.basis_sha256:
        found.append("engine_or_its_terms_changed")
    found += [*engine.problems, *(["product_records_disagree"] if card.sections["identity"] != "stated" else [])]
    for name, given in (
        ("scope", engine.permitted_use),
        ("inputs", engine.input),
        ("outputs", engine.output),
        ("limitations", engine.limitations),
    ):
        if not given:
            found.append(f"{name}_not_stated")
    if engine.data_requirement is None and not assembly.datasets:
        found.append("datasets_not_stated")
    if not assembly.concepts:
        found.append("concepts_not_listed")
    known = {k.concept for k in assembly.knowledge}
    if set(assembly.concepts) - known:
        found.append("concept_without_knowledge")
    usable, firm = set(), set()
    for item in assembly.knowledge:
        blocked = research.problems(item.claim_id, "rag")
        found += [f"knowledge_{p}"[:64] for p in blocked[:1]]
        if blocked:
            continue
        usable.add(item.concept)
        sha256, kind = _claim(research, item.claim_id)
        if sha256 != item.claim_sha256:
            found.append("knowledge_changed")
        elif kind != ClaimKind.RESEARCH_PROPOSAL:
            firm.add(item.concept)
    if usable - firm:
        # An admitted proposal may be read and cited. It does not say how a model works.
        found.append("concept_rests_on_a_proposal")
    if assembly.knowledge:
        found += [f"assembly_{p}"[:64] for p in research.node_problems(f"model:{assembly.digest()}", "rag")[:1]]
    return list(dict.fromkeys(found))


def profile_of(assembly: SpecialistAssembly, library: Library, catalogue: Catalogue) -> SpecialistProfile:
    """The profile that `catalogue.eligibility` and `offer.Offer` judge. What nobody stated is refused."""
    card, engine = _parts(library, assembly.model_id, assembly.engine_version)
    entry = catalogue.entries.get(card.model_id)
    if entry is None:
        raise Refused("model_not_in_catalogue")
    if not engine.permitted_use or not engine.limitations or engine.input is None or engine.output is None:
        raise Refused("engine_terms_not_stated")
    if engine.owner is None:
        raise Refused("engine_owner_not_stated")
    return SpecialistProfile(
        model_id=card.model_id,
        version=card.version,
        kind=entry.row.kind,
        parent=entry.row.parent_id,
        aliases=card.aliases,
        domain=slug(card.family),
        sources=tuple(
            SourceClaim(source_id=r.source_id, revision=r.revision, authority=r.authority, row_sha256=r.sha256)
            for r in entry.claims
        ),
        scope=" ".join(engine.permitted_use),
        limitations=(*engine.limitations, *(f"Prohibited: {use}" for use in engine.prohibited_uses)),
        engine=Engine(
            name=engine.entry, version=engine.version, digest=engine.digest(), owner=slug(engine.owner) or "unnamed"
        ),
        datasets=assembly.datasets,
        input_contract=f"sha256:{engine.input.sha256}",
        output_contract=f"sha256:{engine.output.sha256}",
        tools=assembly.tools,
        evaluations=assembly.evaluations,
        author=assembly.author,
        owner=assembly.owner,
        lifecycle="specified",
        integration=assembly.integration,
    )

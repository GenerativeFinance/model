"""The knowledge library of each specialist, compiled from records and never from guesses (issue #35).

A card joins what the product states about one model definition: identity, engines, units, limits, evaluations. What
nobody states has a named state and stays empty. A card is a description. It does not make a definition a qualified
financial model, and it has no field that could say so.

The cards repeat the product's own register, so they are private build output and never go into Git. `receipt` gives
the counts and digests that may.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal, NoReturn, Self, get_args

from pydantic import Field, ValidationError, model_validator

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    GitSha,
    Identifier,
    Model,
    RepoName,
    RepoPath,
    inconsistent,
    require_unique,
)
from gefi_model.knowledge.catalogue import COLUMNS, Catalogue, Export, read_export, reconcile
from gefi_model.knowledge.policy import Refused, require

Section = Literal[
    "identity",
    "scope",
    "concepts",
    "inputs",
    "outputs",
    "datasets",
    "research",
    "engines",
    "limitations",
    "evaluations",
    "rights",
    "lifecycle",
]
SECTIONS: tuple[Section, ...] = get_args(Section)
Standing = Literal["stated", "partly_stated", "not_stated", "not_decided", "contradicted"]
Text = Annotated[str, Field(min_length=1, max_length=4_000)]
Read = Callable[[str], bytes | None]
"""The bytes of a path at the commit of the map, or None when it does not exist there."""

CATALOGUE = "platform/packages/schemas/src/domain/catalogue.v1.json"
RESEARCH_LINKS = "platform/apps/web/src/lib/site/model-research-links.json"
MAX_DEFINITIONS = 10_000
_NAME = re.compile(r"[^A-Za-z0-9]+")


class Cite(Model):
    """A public file of the product repository at the commit of the card."""

    path: RepoPath
    sha256: Digest


class Note(Model):
    """One statement of the product, word for word. `about` is the key under which the product gives it."""

    about: Annotated[str, Field(min_length=1, max_length=200)]
    text: Text


class Shape(Model):
    sha256: Digest
    fields: tuple[str, ...]
    required: tuple[str, ...]


class EngineCard(Model):
    """One declared version of the deterministic code that owns the numbers."""

    version: Identifier
    declaration: Cite
    module: Cite
    entry: Annotated[str, Field(min_length=1, max_length=300)]
    capability: Identifier | None
    parts: tuple[Cite, ...]
    permitted_use: tuple[Text, ...]
    prohibited_uses: tuple[Text, ...]
    limitations: tuple[Text, ...]
    definitions: tuple[Note, ...] = Field(description="Units, horizon, rounding and missing values.")
    input: Shape | None
    output: Shape | None
    data_requirement: Text | None = Field(description="Null when the product does not say what data it needs.")
    owner: Annotated[str, Field(min_length=1, max_length=200)] | None
    routed: bool
    problems: tuple[Code, ...]

    def basis(self) -> str:
        """What an assembly rests on: the code, its shapes, and every word about its use. A new commit alone is none."""
        fields = self.model_dump(mode="json", exclude={"declaration", "routed", "owner", "problems"})
        return digest(fields)

    def digest(self) -> str:
        """Everything that produces the numbers: the module with all its parts, and the way in."""
        return digest([self.version, self.entry, *([p.path, p.sha256] for p in (self.module, *self.parts))])


class Study(Model):
    study: Identifier
    kind: Literal["experiment", "reference_study", "registered_study"]
    outcome: Identifier
    protocol_sha256: Digest | None


class SpecialistCard(Contract):
    """What is known about one definition. A passed study is a statement of the product, not a qualification."""

    CONTRACT: ClassVar[str] = "gefi.model.specialist-card.v1"
    contract: Literal["gefi.model.specialist-card.v1"] = "gefi.model.specialist-card.v1"

    model_id: Identifier
    aliases: tuple[Identifier, ...]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    family: Annotated[str, Field(min_length=1, max_length=200)]
    kind: Literal["original"] = "original"
    version: Identifier = Field(description="Digest of the definition. It changes only when the product changes it.")
    repository: RepoName
    commit: GitSha
    permitted_use: tuple[Text, ...] = Field(description="Of the definition itself.")
    availability: Identifier | None
    engines: tuple[EngineCard, ...]
    research: tuple[Cite, ...] = Field(description="Public pages of the product. No right follows from the link.")
    evaluation_requirements: tuple[Text, ...]
    studies: tuple[Study, ...]
    evidence_state: Identifier
    sections: dict[Section, Standing]
    problems: tuple[Code, ...]
    qualified: Literal[False] = Field(default=False, description="No card can say otherwise.")

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if set(self.sections) != set(SECTIONS):
            raise inconsistent("a card names the state of every section")
        require_unique([e.declaration.path for e in self.engines], "engine declaration")
        if (self.sections["engines"] == "not_stated") != (not self.engines):
            raise inconsistent("the state of the engines does not fit")
        return self

    def engine(self, version: str) -> EngineCard | None:
        """The engine of a version. Two declarations of one version name none: which is meant is unknown."""
        found = [e for e in self.engines if e.version == version]
        return found[0] if len(found) == 1 else None


@dataclass(frozen=True)
class Library:
    cards: Mapping[str, SpecialistCard]
    export: Export
    source: Mapping[str, str]
    refused: tuple[tuple[str, str], ...]
    """Definitions that could not become a card, with the reason. They are never left out silently."""

    @property
    def digest(self) -> str:
        return digest([[i, c.digest()] for i, c in sorted(self.cards.items())] + [list(r) for r in self.refused])

    def resolve(self, name: str) -> str | None:
        """The canonical ID of an ID or an alias."""
        if name in self.cards:
            return name
        found = [i for i, card in self.cards.items() if name in card.aliases]
        return found[0] if len(found) == 1 else None

    def users_of(self, path: str) -> dict[str, tuple[str, ...]]:
        """Specialists and engine versions whose numbers come from this file, directly or as a part."""
        found = {
            i: tuple(e.version for e in card.engines if path in (e.module.path, *(p.path for p in e.parts)))
            for i, card in self.cards.items()
        }
        return {i: versions for i, versions in found.items() if versions}


def read_product(document: Mapping[str, Any], read: Read) -> Library:
    """Compile the output of `gefi-model map models` with the files that it names.

    Each file is read again and compared with the digest that the product states. One bad definition is set aside with
    a reason. A map that is not whole is refused, because a part of it would look like a smaller product.
    """
    models = document.get("models")
    if not isinstance(models, list) or not models or len(models) > MAX_DEFINITIONS:
        raise_code("product_map_malformed")
    count = document.get("reconciliation", {}).get("originals", {}).get("found")
    require(count == len(models), "product_map_not_whole")
    commit, repository = str(document.get("commit")), str(document.get("repository"))
    sources = {str(s["path"]): str(s["sha256"]) for s in document.get("sources", [])}
    for path, stated in sources.items():
        body = read(path)
        require(body is not None and sha256_hex(body) == stated, "product_map_of_other_commit")
    known = {str(r.get("id")): r for r in _json(read, CATALOGUE, list)}
    links = _json(read, RESEARCH_LINKS, dict)
    cards: dict[str, SpecialistCard] = {}
    refused: list[tuple[str, str]] = []
    rows: list[list[str]] = [list(COLUMNS)]
    for item in models:
        name = str(item.get("id"))
        try:
            card = _card(item, known.get(name), links, read, repository, commit)
        except (KeyError, TypeError, ValueError, ValidationError):
            refused.append((name[:128], "definition_unreadable"))
            continue
        if card.model_id in cards:
            raise_code("definition_repeated")
        cards[name] = card
        rows.append([name, "original", "", card.version, slug(card.family), card.name, "active"])
    revision = digest([repository, commit, sources])[:16]
    export = read_export(
        rows,
        source_id="product:gefi",
        revision=revision,
        authority="product_export",
        complete=not refused,
        covers=("original",),
    )
    return Library(cards, export, {"repository": repository, "commit": commit, "revision": revision}, tuple(refused))


def raise_code(code: str) -> NoReturn:
    raise Refused(code)


def slug(text: str) -> str:
    return _NAME.sub("-", text).strip("-").casefold()


def _json(read: Read, path: str, kind: type) -> Any:
    """An optional record. Without it, what it would say is `not_stated`."""
    body = read(path)
    if body is None:
        return kind()
    try:
        value = json.loads(body)
    except ValueError:
        return kind()
    return value if isinstance(value, kind) else kind()


def _card(
    item: Mapping[str, Any],
    domain: Mapping[str, Any] | None,
    links: Mapping[str, Any],
    read: Read,
    repository: str,
    commit: str,
) -> SpecialistCard:
    engines = tuple(_engine(v, item.get("routed_versions") or [], read) for v in item["versions"])
    slug_ = str(item["slug"])
    pages = [item.get("page"), _link(links.get(slug_), repository)]
    research = tuple(c for c in (_cite(read, p) for p in pages) if c)
    evaluation = item["evaluation"]
    studies = _studies(evaluation)
    problems = ["definition_not_in_domain_catalogue"] if domain is None else []
    domain = domain or {}
    if domain and (domain.get("name"), domain.get("family"), domain.get("experimentId")) != (
        item["name"],
        item["family"],
        item.get("experiment_id"),
    ):
        problems.append("product_records_disagree")
    problems += [p for e in engines for p in e.problems]
    if len({e.version for e in engines}) != len(engines):
        problems.append("engine_version_repeated")
    if evaluation.get("disagreements"):
        problems.append("studies_disagree")
    aliases = tuple(dict.fromkeys(str(a) for a in (item.get("experiment_id"), slug_) if a and a != item["id"]))
    needs = tuple(str(t) for t in domain.get("evaluationRequirements") or ())
    identity = [item["id"], list(aliases), item["name"], item["family"]]
    return SpecialistCard(
        model_id=str(item["id"]),
        aliases=aliases,
        name=str(item["name"]),
        family=str(item["family"]),
        version=f"def-{digest(identity)[:16]}",
        repository=repository,
        commit=commit,
        permitted_use=tuple(str(t) for t in domain.get("permittedUse") or ()),
        availability=domain.get("availability"),
        engines=engines,
        research=research,
        evaluation_requirements=needs,
        studies=studies,
        evidence_state=str(evaluation["state"]),
        sections=_sections(engines, research, needs, studies, problems),
        problems=tuple(dict.fromkeys(problems)),
    )


def _sections(
    engines: tuple[EngineCard, ...],
    research: tuple[Cite, ...],
    needs: tuple[str, ...],
    studies: tuple[Study, ...],
    problems: list[str],
) -> dict[Section, Standing]:
    def each(given: Iterable[bool]) -> Standing:
        found = list(given)
        return "stated" if found and all(found) else "partly_stated" if any(found) else "not_stated"

    return {
        "identity": "contradicted" if "product_records_disagree" in problems else "stated",
        "scope": each(bool(e.permitted_use) for e in engines),
        "concepts": "not_stated",  # The product has no list of the concepts that a model needs.
        "inputs": each(e.input is not None for e in engines),
        "outputs": each(e.output is not None for e in engines),
        "datasets": each(e.data_requirement is not None for e in engines),
        "research": "stated" if research else "not_stated",
        "engines": "contradicted"
        if {"engine_file_differs", "engine_version_repeated"} & set(problems)
        else each([True] * len(engines)),
        "limitations": each(bool(e.limitations) for e in engines),
        "evaluations": "partly_stated" if studies and not needs else "stated" if needs else "not_stated",
        "rights": "not_decided",  # Only a rights officer decides, for each source. A public page grants nothing.
        "lifecycle": "stated",
    }


def _engine(row: Mapping[str, Any], routed: Iterable[str], read: Read) -> EngineCard:
    problems = []
    stated = row["declaration"]
    body = read(stated["path"])
    if body is None:
        raise ValueError(stated["path"])
    value = json.loads(body)
    beside = _json(read, stated["path"].replace("/declarations/", "/declarations/accountability/"), dict)
    files = [row["module"], *row.get("dependencies", [])]
    checks = {stated["check"], *(f["check"] for f in files)}
    if "differs" in checks:
        problems.append("engine_file_differs")
    if "no_digest_stated" in checks:
        problems.append("engine_digest_not_stated")
    cites = [_cite(read, f["path"]) for f in files]
    if None in cites:
        problems.append("engine_file_missing")
    kept = [c for c in cites if c]
    need = value.get("dataRequirement", beside.get("dataRequirement"))
    return EngineCard(
        version=str(row["version"]),
        declaration=Cite(path=stated["path"], sha256=sha256_hex(body)),
        module=kept[0],
        entry=str(row["entry"]),
        capability=slug(row["capability"])[:128] if row.get("capability") else None,
        parts=tuple(sorted(kept[1:], key=lambda c: c.path)),
        permitted_use=_texts(value.get("permittedUse", beside.get("permittedUse"))),
        prohibited_uses=_texts(value.get("prohibitedUses", beside.get("prohibitedUses"))),
        limitations=_texts(value.get("limitations")),
        definitions=tuple(n for key in ("units", "horizon", "rounding", "missingValues") for n in _notes(key, value)),
        input=_shape(row.get("input")),
        output=_shape(row.get("output")),
        data_requirement=_plain(need) if need else None,
        owner=row.get("owner"),
        routed=str(row["version"]).replace(".", "_") in {str(r).replace(".", "_") for r in routed},
        problems=tuple(problems),
    )


def _plain(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)
    # A text that is cut could lose its restriction, so a long one is refused instead.
    if len(text) > 4_000:
        raise ValueError("statement too long")
    return text


def _texts(value: Any) -> tuple[str, ...]:
    listed = value if isinstance(value, list) else [value] if value else []
    return tuple(_plain(item) for item in listed if item)


def _notes(key: str, value: Mapping[str, Any]) -> list[Note]:
    found = value.get(key)
    if not found:
        return []
    items = found.items() if isinstance(found, dict) else [("", found)]
    return [Note(about=f"{key}.{name}" if name else key, text=_plain(text)) for name, text in items if text != ""]


def _shape(value: Any) -> Shape | None:
    if not value or not value.get("fields"):
        return None
    return Shape(sha256=value["sha256"], fields=tuple(value["fields"]), required=tuple(value["required"]))


def _cite(read: Read, path: str | None) -> Cite | None:
    body = read(path) if path else None
    return None if path is None or body is None else Cite(path=path, sha256=sha256_hex(body))


def _link(url: Any, repository: str) -> str | None:
    """The path of a link into the product itself. Another host is not a source of the product."""
    start = f"https://github.com/{repository}/blob/main/"
    return url[len(start) :] if isinstance(url, str) and url.startswith(start) else None


def _studies(evaluation: Mapping[str, Any]) -> tuple[Study, ...]:
    found = []
    if evaluation.get("experiment"):
        protocol = evaluation.get("protocol_sha256")
        found.append(
            Study(study="preregistered", kind="experiment", outcome=evaluation["experiment"], protocol_sha256=protocol)
        )
    for item in evaluation.get("reference_studies", []):
        found.append(
            Study(study=item["id"], kind="reference_study", outcome=item["status"] or "unknown", protocol_sha256=None)
        )
    for item in evaluation.get("registered_studies", []):
        found.append(
            Study(
                study=item["id"],
                kind="registered_study",
                outcome=slug(str(item["outcome"])) or "unknown",
                protocol_sha256=item.get("protocol_sha256"),
            )
        )
    return tuple(found)


def receipt(library: Library, catalogue: Catalogue, previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """What may be published: counts, digests and the product commit. No name, statement or private ID.

    `ids` holds one digest for each entry, so that a later run can say how many were added, changed or removed.
    """
    ids = {digest(["id", m]): digest(["entry", *(r.sha256 for r in e.claims)]) for m, e in catalogue.entries.items()}
    cards = library.cards.values()
    result = {
        "product": dict(library.source),
        "library_sha256": library.digest,
        "catalogue_sha256": catalogue.digest,
        "cards": len(library.cards),
        "refused": dict(sorted(Counter(reason for _, reason in library.refused).items())),
        "sections": {
            s: dict(sorted(Counter(c.sections[s] for c in cards).items())) for s in SECTIONS
        },
        "engines": sum(len(c.engines) for c in cards),
        "cards_without_engine": sum(not c.engines for c in cards),
        "evidence_states": dict(sorted(Counter(c.evidence_state for c in cards).items())),
        "card_problems": dict(sorted(Counter(p for c in cards for p in c.problems).items())),
        "qualified": 0,
        "catalogue": catalogue.public(),
        "reconciliation": reconcile(catalogue),
        "ids": dict(sorted(ids.items())),
    }  # fmt: skip
    if previous is not None:
        old = previous.get("ids")
        if not isinstance(old, Mapping):
            raise_code("previous_receipt_malformed")
        result["since"] = {
            "added": len(set(ids) - set(old)),
            "removed": len(set(old) - set(ids)),
            "changed": sum(old[i] != ids[i] for i in set(ids) & set(old)),
        }
    return result


def render(card: SpecialistCard) -> str:
    """The card for a person. It repeats the product, so it stays private. Gaps come before the content."""

    def line(text: str) -> str:
        return " ".join(re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", text).split())

    def many(title: str, texts: Iterable[str], none: str = "not stated") -> list[str]:
        found = [line(t) for t in texts]
        return [f"**{title}:** " + (found[0] if len(found) == 1 else none if not found else ""),
                *(f"- {t}" for t in found if len(found) > 1), ""]  # fmt: skip

    open_ = [f"{name}: {state.replace('_', ' ')}" for name, state in card.sections.items() if state != "stated"]
    out = [
        f"# {line(card.name)}",
        "",
        f"`{card.model_id}` · {line(card.family)} · definition `{card.version}` · product commit `{card.commit[:12]}`",
        "",
        "**This is a description, not a qualified financial model.** No right, evaluation or approval follows from it.",
        "",
        *many("Not settled", open_, "nothing"),
        *many("Problems", card.problems, "none found"),
        *many("Permitted use of the definition", card.permitted_use),
        *many("Evaluation requirements", card.evaluation_requirements),
        *many("Studies", (f"{s.study} ({s.kind}): {s.outcome}" for s in card.studies)),
        *many("Research", (c.path for c in card.research)),
    ]
    for engine in card.engines:
        out += [
            f"## Engine {line(engine.version)}",
            "",
            f"`{engine.module.path}` · code `{engine.digest()[:16]}`",
            "",
            *many("Permitted use", engine.permitted_use),
            *many("Prohibited use", engine.prohibited_uses),
            *many("Limitations", engine.limitations),
            *many("Definitions", (f"{n.about}: {n.text}" for n in engine.definitions)),
            *many("Inputs", engine.input.fields if engine.input else ()),
            *many("Outputs", engine.output.fields if engine.output else ()),
            *many("Data needed", [engine.data_requirement] if engine.data_requirement else ()),
        ]
    return "\n".join(out).rstrip() + "\n"

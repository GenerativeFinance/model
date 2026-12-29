"""`gefi.model.answer.v1`: an extractive answer in which every claim cites exact bytes, or an explicit abstention.

Claims are templates around quoted source lines. Nothing here paraphrases, so nothing can be invented. Each citation is
read again from Git and compared before an answer leaves `ask`, and once more in `check` when somebody renders it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.overlay import OWNERSHIP, is_test
from gefi_model.adapters.repo.query import Index, Span, terms
from gefi_model.canonical import digest
from gefi_model.contracts import EvidenceReference, Integration
from gefi_model.contracts.common import (
    Code,
    Contract,
    Digest,
    FailureReason,
    GitSha,
    Identifier,
    LongText,
    Model,
    RepoName,
    ShortText,
    Timestamp,
    format_timestamp,
    inconsistent,
    parse_timestamp,
)
from gefi_model.errors import GefiModelError
from gefi_model.ports import KnowledgeStore, RetrievedSource
from gefi_model.retrieval.search import CODE_KINDS, Retriever, stem
from gefi_model.retrieval.untrusted import suspicion

SourceClass = Literal[
    "implementation", "test", "migration", "workflow", "configuration", "documentation", "ownership",
    "decision_accepted", "decision_accepted_in_part", "decision_proposed", "decision_other", "knowledge",
]  # fmt: skip


class Claim(Model):
    text: LongText = Field(description="A template around quoted source lines. Quoted text is untrusted data.")
    source_class: SourceClass
    place: Identifier = Field(
        description="canonical, transitional, legacy, experimental, content, generated, unclassified"
    )
    citation: EvidenceReference
    warnings: Annotated[tuple[Code, ...], Field(max_length=16)] = ()


class Conflict(Model):
    subject: ShortText
    positions: Annotated[tuple[ShortText, ...], Field(min_length=2, max_length=16)]
    resolution: ShortText


class Excluded(Model):
    """A matching place whose text is not repeated."""

    citation: EvidenceReference
    reason: Code


class Answer(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.answer.v1"
    contract: Literal["gefi.model.answer.v1"] = "gefi.model.answer.v1"

    answer_id: Identifier
    question: LongText
    repo: RepoName
    commit_sha: GitSha
    index_digest: Digest
    as_of: Timestamp = Field(description="Commit time of the indexed revision. Nothing later is known.")
    integration: Integration
    status: Literal["answered", "abstained"]
    failure: FailureReason | None = None
    claims: Annotated[tuple[Claim, ...], Field(max_length=32)] = ()
    conflicts: Annotated[tuple[Conflict, ...], Field(max_length=32)] = ()
    excluded: Annotated[tuple[Excluded, ...], Field(max_length=32)] = ()
    unknowns: Annotated[tuple[ShortText, ...], Field(max_length=32)] = ()

    @model_validator(mode="after")
    def _status(self) -> Self:
        if (self.status == "answered") != bool(self.claims):
            raise inconsistent("an answer needs claims, and an abstention has none")
        if (self.status == "abstained") != (self.failure is not None):
            raise inconsistent("an abstention needs a failure, and an answer has none")
        return self


def commit_time(git: Git, commit: str) -> str:
    seconds = int(git.run("show", "-s", "--format=%ct", git.commit(commit)).split()[0])
    return format_timestamp(datetime.fromtimestamp(seconds, UTC))


def source_class(index: Index, span: Span) -> SourceClass:
    if row := index.db.execute("SELECT status FROM decisions WHERE path=?", (span.path,)).fetchone():
        known: dict[str, SourceClass] = {
            "accepted": "decision_accepted",
            "accepted_in_part": "decision_accepted_in_part",
            "proposed": "decision_proposed",
        }
        return known.get(row[0], "decision_other")
    if is_test(span.path):
        return "test"
    if span.path.startswith(".github/workflows/"):
        return "workflow"
    if span.path.endswith(".sql"):
        return "migration"
    if span.path == OWNERSHIP:
        return "ownership"
    if span.path.endswith((".md", ".txt", ".html")):
        return "documentation"
    return "implementation" if span.kind in CODE_KINDS or span.kind in ("module", "file") else "configuration"


def _quote(content: str, question: str) -> str:
    """The source line with most of the question's terms; the first line that is not blank on a tie."""
    stems = {stem(w) for w in terms(question)}
    lines = [line.strip() for line in content.split("\n") if re.search(r"\w", line)]
    best = max(range(len(lines)), key=lambda n: (len(stems & {stem(w) for w in terms(lines[n])}), -n), default=None)
    return lines[best][:400] if best is not None else ""


_LEAD = {
    "decision_accepted": "Accepted decision",
    "decision_accepted_in_part": "Decision accepted only in part",
    "decision_proposed": "Proposal, not a decision",
    "decision_other": "Decision record with no accepted status",
}


def _claim(index: Index, span: Span, source: RetrievedSource, question: str) -> Claim:
    kind, text = source_class(index, span), source.content.decode("utf-8", "replace")
    warnings = []
    if span.place not in ("canonical", "content"):
        warnings.append(f"place_{span.place}")
    if index.db.execute(
        "SELECT 1 FROM edges WHERE src=? AND kind IN ('doc-ref','adr-ref') AND status='unresolved' "
        "AND line BETWEEN ? AND ?",
        (span.path, span.start, span.end),
    ).fetchone():
        warnings.append("names_a_missing_file")
    plain = (
        "File text"
        if span.name.startswith("(")
        else span.name
        if span.kind == "section"
        else f"{span.name} ({span.kind})"
    )
    lead = _LEAD.get(kind, plain)
    where = f"{span.path}:{span.start}-{span.end}"
    return Claim(
        text=f"{lead}, {where}: {_quote(text, question)}",
        source_class=kind,
        place=span.place,
        citation=source.reference,
        warnings=tuple(warnings),
    )


def _ownership(index: Index, spans: Sequence[Span]) -> list[Claim]:
    """For places that are not canonical: the ownership rows that say where new work belongs."""
    out: list[Claim] = []
    seen: set[str] = set()
    for span in spans:
        row = index.file(span.path)
        rule = str(row[9])
        if span.place in ("canonical", "content") or not rule.startswith("csv:") or rule in seen or not row[7]:
            continue
        seen.add(rule)
        prefix = rule.removeprefix("csv:")
        lines = index.data(OWNERSHIP).decode("utf-8", "replace").split("\n")
        number = next((n for n, line in enumerate(lines, 1) if prefix in line.split(",")), None)
        if number is None:
            continue
        out.append(
            Claim(
                text=f"{prefix} is {span.place} (decision `{row[6]}`). New work belongs in {row[7]}.",
                source_class="ownership",
                place="canonical",
                citation=index.cite(OWNERSHIP, number, number).reference,
            )
        )
    return out


def _conflicts(index: Index, spans: Sequence[Span], claims: Sequence[Claim]) -> list[Conflict]:
    """Same name defined in a canonical and a non-canonical place, and accepted next to proposed decisions."""
    out = []
    for name in sorted({s.name for s in spans if s.kind in CODE_KINDS and len(s.name) > 3}):
        twins = index.symbols(name, 20)
        places = {s.place for s in twins if not is_test(s.path)}
        if "canonical" in places and places & {"legacy", "transitional", "experimental"}:
            positions = tuple(dict.fromkeys(f"{s.place}: {s.path}:{s.start}" for s in twins if not is_test(s.path)))[
                :16
            ]
            if len(positions) > 1:
                out.append(
                    Conflict(
                        subject=f"`{name}` has more than one definition",
                        positions=positions,
                        resolution="The canonical definition governs (ADR-0001). The others are listed, not followed.",
                    )
                )
    proposed = [c for c in claims if c.source_class in ("decision_proposed", "decision_other")]
    settled = [c for c in claims if c.source_class in ("decision_accepted", "decision_accepted_in_part")]
    if proposed and settled:
        out.append(
            Conflict(
                subject="Accepted and proposed decision records both match",
                positions=tuple(f"{c.source_class}: {c.citation.title}"[:500] for c in (*settled, *proposed)),
                resolution="Only an accepted record states a decision. A proposal shows intent.",
            )
        )
    return out


def ask(
    index: Index,
    question: str,
    *,
    limit: int = 5,
    knowledge: Sequence[KnowledgeStore] = (),
    retriever: Retriever | None = None,
) -> Answer:
    """Answer from the index alone, or abstain. Knowledge sources come after repository evidence, never above it."""
    found = (retriever or Retriever(index)).find(question, limit)
    integration = index.integration
    claims: list[Claim] = []
    excluded: list[Excluded] = []
    unknowns: list[str] = []
    used: list[Span] = []
    for span in found.spans:
        source = index.cite(span.path, span.start, span.end)
        if reason := suspicion(source.content.decode("utf-8", "replace")):
            excluded.append(Excluded(citation=source.reference, reason=reason))
            continue
        used.append(span)
        claims.append(_claim(index, span, source, question))
    claims += _ownership(index, used)
    for store in knowledge:
        if store.integration is Integration.MOCK:
            integration = Integration.MOCK
        for source in store.search(question, 3):
            if hashlib.sha256(source.content).hexdigest() != source.reference.content_sha256:
                raise GefiModelError("citation_broken", source.reference.reference_id)
            text = f"Research source, not a statement about the code: {source.reference.title}"
            claims.append(
                Claim(text=text[:20_000], source_class="knowledge", place="unclassified", citation=source.reference)
            )
    failure = None
    if not claims:
        code = found.status if found.status != "ok" else "only_untrusted_text"
        failure = FailureReason(code=code, message=(found.detail or "every match seems to instruct the reader")[:500])
    elif found.status != "ok":
        unknowns.append(f"repository: {found.status}: {found.detail}"[:500])
    if found.ranking is not None and found.ranking["status"] == "fallback":
        unknowns.append(f"The ranker was not used: {found.ranking['reason']}. The order is the one without it.")
    if any("names_a_missing_file" in c.warnings for c in claims):
        unknowns.append("A cited document names files that do not exist at this commit. It may be out of date.")
    if claims and not any(c.source_class in ("implementation", "migration", "workflow", "test") for c in claims):
        unknowns.append("No implementation is cited. Documents state intent, not behaviour.")
    body: dict[str, Any] = {"question": question, "index": index.meta["digest"], "limit": limit}
    if found.ranking is not None:
        body["ranking"] = {k: v for k, v in found.ranking.items() if k != "ms"}
    answer = Answer(
        answer_id="answer-" + digest(body)[:32],
        question=question,
        repo=index.repo,
        commit_sha=index.commit,
        index_digest=index.meta["digest"],
        as_of=commit_time(index.git, index.commit),
        integration=integration,
        status="answered" if claims else "abstained",
        failure=failure,
        claims=tuple(claims),
        conflicts=tuple(_conflicts(index, used, claims)),
        excluded=tuple(excluded),
        unknowns=tuple(unknowns),
    )
    check(index.git, answer)
    return answer


def check(git: Git, answer: Answer) -> int:
    """Read every Git citation again. Returns how many were checked, and refuses an answer with a broken one."""
    parse_timestamp(answer.as_of)
    return check_git(
        git,
        answer.repo,
        answer.commit_sha,
        (*(c.citation for c in answer.claims), *(e.citation for e in answer.excluded)),
    )


def check_git(git: Git, repo: str, commit: str, references: Sequence[EvidenceReference]) -> int:
    """Verify admitted Git locators in one tree read and one batch of distinct blobs."""
    located = [(r, r.locator) for r in references if r.locator.kind == "git"]
    if not located:
        return 0
    entries = git.ls_tree(commit)
    for reference, where in located:
        if where.commit_sha != commit or where.repo != repo:
            raise GefiModelError("citation_other_revision", reference.reference_id)
        if entries.get(where.path) not in (("100644", where.blob_sha), ("100755", where.blob_sha)):
            raise GefiModelError("citation_broken", reference.reference_id)
    blobs = git.blobs(where.blob_sha for _, where in located)
    for reference, where in located:
        data = blobs[where.blob_sha]
        if where.line_start is not None and where.line_end is not None:
            rows = data.split(b"\n")
            if rows[-1] == b"":
                rows.pop()
            if not 1 <= where.line_start <= where.line_end <= len(rows):
                raise GefiModelError("citation_broken", reference.reference_id)
            data = b"\n".join(rows[where.line_start - 1 : where.line_end])
        if hashlib.sha256(data).hexdigest() != reference.content_sha256:
            raise GefiModelError("citation_broken", reference.reference_id)
    return len(located)


def render(git: Git, answer: Answer) -> str:
    """Plain text for a person, after `check`."""
    check(git, answer)
    head = [f"{answer.repo}@{answer.commit_sha[:12]} as of {answer.as_of}"]
    if answer.failure:
        return "\n".join([*head, f"No answer: {answer.failure.code}. {answer.failure.message}"]) + "\n"
    for number, claim in enumerate(answer.claims, 1):
        note = f" [{', '.join(claim.warnings)}]" if claim.warnings else ""
        head.append(f"{number}. {claim.text}{note}")
    head += [f"Conflict: {c.subject}. {c.resolution}" for c in answer.conflicts]
    head += [f"Not repeated ({e.reason}): {e.citation.title}" for e in answer.excluded]
    head += [f"Unknown: {u}" for u in answer.unknowns]
    return "\n".join(head) + "\n"

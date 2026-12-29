"""Which records could be used for training, and whether the splits are really separate.

Rejected records are counted by reason. They are never dropped quietly to make a dataset pass.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from gefi_model.adaptation.contracts import DatasetReport, SplitReport
from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.holdout import HoldoutGuard, fingerprint, near
from gefi_model.knowledge.policy import require
from gefi_model.knowledge.research import ResearchStore

StatedBy = Callable[[str], Iterable[str]]
"""The exact texts that a node states, normally `ExperienceLibrary.statements` or the statement of the claim."""
NodeCheck = Callable[[str, str], list[str]]
"""`(node, use) -> problems`, normally `ResearchStore.node_problems`."""


@dataclass(frozen=True)
class Record:
    """One candidate example. `node` is the admitted lesson or claim that it teaches."""

    record_id: str
    text: str
    node: str
    family: str
    lineage: frozenset[str]
    known_at: str
    integration: Integration = Integration.MOCK


def _protected(record: Record, guard: HoldoutGuard) -> bool:
    return (
        guard.knows_family(record.family)
        or guard.knows_digest(digest(record.text))
        or any(guard.knows_digest(item) for item in record.lineage)
        or guard.overlaps(record.text)
    )


def admit(
    records: Iterable[Record],
    *,
    check: NodeCheck,
    guard: HoldoutGuard | None,
    stated_by: StatedBy,
    refused_texts: Iterable[str] = (),
) -> tuple[tuple[Record, ...], DatasetReport]:
    """Keep records whose lesson or claim is admitted, independently validated and cleared for training.

    A verified node vouches for its own words and for nothing else, so `stated_by` must give the text of the record.
    `refused_texts` are rejected, withdrawn or unverified reasoning. A copy of one is refused under any name.
    """
    require(guard is not None, "holdout_guard_unavailable")
    assert guard is not None  # noqa: S101 - for the type checker; required above
    kept: list[Record] = []
    seen: dict[str, frozenset[str]] = {}
    ids: set[str] = set()
    refused = [fingerprint(text) for text in refused_texts]
    rejected: Counter[str] = Counter()
    for record in sorted(records, key=lambda item: item.record_id):
        whole, windows = fingerprint(record.text)
        problems = check(record.node, "training")
        if record.record_id in ids:
            reason = "record_id_duplicate"
        elif not record.node.startswith(("lesson:", "claim:")):
            reason = "not_independently_validated"
        elif problems:
            reason = problems[0]
        elif _protected(record, guard):
            reason = "holdout_contamination"
        elif any(whole == other or near(windows, theirs) for other, theirs in refused):
            reason = "rejected_lesson"
        elif whole not in {fingerprint(text)[0] for text in stated_by(record.node)}:
            reason = "text_not_from_its_source"
        elif whole in seen or any(near(windows, other) for other in seen.values()):
            reason = "record_duplicate"
        else:
            reason = ""
            kept.append(record)
            seen[whole] = windows
        ids.add(record.record_id)
        rejected.update([reason] if reason else [])
    real = bool(kept) and all(item.integration is Integration.INTEGRATED for item in kept)
    report = DatasetReport(
        dataset_digest=dataset_digest(kept),
        records=len(kept),
        families=len({item.family for item in kept}),
        rejected=dict(sorted(rejected.items())),
        integration=Integration.INTEGRATED if real else Integration.MOCK,
    )
    return tuple(kept), report


def dataset_digest(records: Iterable[Record]) -> str:
    rows: list[Any] = [[r.record_id, digest(r.text), r.node, r.family, sorted(r.lineage), r.known_at] for r in records]
    return digest(sorted(rows, key=lambda row: row[0]))


def register(records: Sequence[Record], research: ResearchStore, *, actor: str) -> str:
    """Make the dataset a derivative of its sources, so that revoking one of them reaches every model built on it."""
    require(records, "dataset_empty")
    parents = {record.node for record in records}
    return research.register_derivative(
        dataset_digest(records), kind="dataset", use="training", parents=parents, actor=actor
    )


def check_splits(
    training: Sequence[Record],
    validation: Sequence[Record],
    *,
    guard: HoldoutGuard | None,
    sealed_from: str,
    overlap_policy_digest: str | None,
    similar: Callable[[str, str], bool] | None = None,
) -> SplitReport:
    """Compare splits by text, incident family, lineage and time, and both of them with the sealed wave.

    `sealed_from` is when the sealed wave begins. `similar` is an approved judge of meaning. Word overlap cannot find a
    paraphrase, so without a judge the semantic check is `not_run` and the splits do not count as disjoint.
    """
    require(guard is not None, "holdout_guard_unavailable")
    assert guard is not None  # noqa: S101 - for the type checker; required above
    require(training and validation, "split_empty")
    found: Counter[str] = Counter()
    left = [(record, *fingerprint(record.text)) for record in training]
    right = [(record, *fingerprint(record.text)) for record in validation]
    families = {record.family for record in training}
    sources = {record.node for record in training}
    lineage = frozenset[str]().union(*(record.lineage for record in training))
    latest = max(record.known_at for record in training)
    semantic: Literal["passed", "failed", "not_run"] = "not_run" if similar is None else "passed"
    for record, whole, windows in right:
        found["text_repeated"] += any(whole == other or near(windows, theirs) for _, other, theirs in left)
        found["family_shared"] += record.family in families
        found["lineage_shared"] += record.node in sources or not record.lineage.isdisjoint(lineage)
        found["validation_not_later"] += record.known_at <= latest
        if similar is not None and any(similar(record.text, other.text) for other in training):
            semantic = "failed"
    for record in (*training, *validation):
        found["holdout_contamination"] += _protected(record, guard)
        found["not_before_sealed_wave"] += record.known_at >= sealed_from
    return SplitReport(
        dataset_digest=dataset_digest(training),
        validation_digest=dataset_digest(validation),
        findings={code: count for code, count in sorted(found.items()) if count},
        overlap_policy_digest=overlap_policy_digest,
        semantic_check=semantic,
    )

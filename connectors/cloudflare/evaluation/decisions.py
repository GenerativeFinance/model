"""Five decisions that must stay five: engineering, connector safety, financial specialist, independent review, release.

The first three are `QualificationReceipt`s of the repository's own contract, told apart by the kind of their subject
and by their suite. The fourth is a `ReviewReceipt` of a person for one of them. The fifth is made here from the others,
and the best that it says is that an owner may now decide. It approves nothing, and no receipt can stand in for another:
an agent that works well with tools has shown nothing about finance.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from gefi_model.canonical import digest
from gefi_model.contracts.common import EvidenceClass, FailureReason, Integration, Principal
from gefi_model.contracts.receipts import Metric, QualificationReceipt, QualificationSubject, ReviewReceipt


class Area(StrEnum):
    ENGINEERING = "engineering"
    CONNECTOR = "connector"
    SPECIALIST = "specialist"


# Kind of subject and beginning of the suite's name. Issue 6 owns the engineering suite, issue 82 the connector's,
# issue 42 the specialist's.
SCOPE: Mapping[Area, tuple[frozenset[str], str]] = {
    Area.ENGINEERING: (frozenset({"model", "workflow"}), "gefi.engineering."),
    Area.CONNECTOR: (frozenset({"tool"}), "gefi.connector."),
    Area.SPECIALIST: (frozenset({"specialist"}), "gefi.specialist."),
}
State = Literal["missing", "refused", "withdrawn", "expired", "not_qualified", "awaiting_review", "qualified"]


@dataclass(frozen=True)
class Decision:
    area: Area
    state: State
    reasons: tuple[str, ...]
    receipt: str | None


def decide(
    area: Area,
    subject: str,
    receipts: Iterable[QualificationReceipt],
    reviews: Iterable[ReviewReceipt],
    *,
    now: str,
    withdrawn: Iterable[str] = (),
) -> Decision:
    """The decision of one area about one exact subject. Only receipts of that area are looked at."""
    kinds, suite = SCOPE[area]
    offered = list(receipts)
    # A receipt that names the area only in one of its two marks was made for something else, or made up.
    if any((r.subject.kind in kinds) != r.suite_id.startswith(suite) for r in offered):
        return Decision(area, "refused", ("suite_and_subject_disagree",), None)
    mine = [r for r in offered if r.subject.kind in kinds and r.subject.digest == subject]
    if not mine:
        return Decision(area, "missing", ("no_receipt_for_this_subject",), None)
    if len({r.digest() for r in mine}) > 1:
        return Decision(area, "refused", ("several_receipts",), None)
    receipt, gone = mine[0], set(withdrawn)
    own = receipt.digest()
    if gone & {own, subject, receipt.suite_digest, *(e.content_sha256 for e in receipt.evidence)}:
        return Decision(area, "withdrawn", ("evidence_withdrawn",), own)
    if not receipt.valid_from <= now < receipt.valid_until:
        return Decision(area, "expired", ("outside_validity",), own)
    if receipt.outcome != "qualified":
        return Decision(area, "not_qualified", tuple(sorted(b.code for b in receipt.blockers)), own)
    about = [v for v in reviews if v.execution_receipt_digest == own and v.digest() not in gone]
    if any(v.verdict == "rejected" for v in about):
        return Decision(area, "not_qualified", ("rejected_by_reviewer",), own)
    problems = {p for v in about for p in _unfit(v, receipt, now)}
    if not any(not _unfit(v, receipt, now) for v in about):
        return Decision(area, "awaiting_review", tuple(sorted(problems)) or ("no_review",), own)
    return Decision(area, "qualified", (), own)


def _unfit(review: ReviewReceipt, receipt: QualificationReceipt, now: str) -> list[str]:
    involved = {p.id.casefold() for p in (receipt.owner, receipt.evaluator)}
    checks = {
        "reviewer_not_human": review.kind != "human" or review.reviewer.kind != "human",
        "reviewer_not_independent": review.reviewer.id.casefold() in involved,
        "review_names_another_proposer": review.proposer.id.casefold() != receipt.owner.id.casefold(),
        "review_inconclusive": review.verdict != "approved",
        "review_of_a_mock": review.integration is Integration.MOCK,
        "review_expired": not review.reviewed_at <= now < review.expires_at,
    }
    return [name for name, bad in checks.items() if bad]


@dataclass(frozen=True)
class Release:
    """What would go out together. An unused area is named in `without`, with the reason."""

    subjects: Mapping[Area, str]
    without: Mapping[Area, str]

    @property
    def digest(self) -> str:
        return digest(
            [
                sorted([a.value, d] for a, d in self.subjects.items()),
                sorted([a.value, w] for a, w in self.without.items()),
            ]
        )


@dataclass(frozen=True)
class Eligibility:
    release: str
    state: Literal["not_eligible", "ready_for_owner"]
    reasons: tuple[str, ...]
    decisions: tuple[Decision, ...]
    # Never anything else. The owner's decision is made and recorded elsewhere.
    approved: Literal[False] = False
    may_claim_finance: bool = False


def eligibility(
    release: Release,
    receipts: Sequence[QualificationReceipt],
    reviews: Sequence[ReviewReceipt],
    *,
    now: str,
    withdrawn: Iterable[str] = (),
) -> Eligibility:
    gone = tuple(withdrawn)
    decisions, reasons = [], []
    for area in Area:
        subject = release.subjects.get(area)
        if (subject is None) == (area not in release.without):
            reasons.append(f"{area.value}:not_declared")
        if subject is None:
            continue
        found = decide(area, subject, [r for r in receipts if _names(r, area)], reviews, now=now, withdrawn=gone)
        decisions.append(found)
        if found.state != "qualified":
            reasons.extend(f"{area.value}:{found.state}:{why}" for why in found.reasons)
    reasons += [f"receipt_of_no_area:{r.receipt_id}" for r in receipts if not any(_names(r, a) for a in Area)]
    if not decisions:
        reasons.append("nothing_to_release")
    if release.digest in gone:
        reasons.append("release_withdrawn")
    finance = any(d.area is Area.SPECIALIST and d.state == "qualified" for d in decisions)
    state: Literal["not_eligible", "ready_for_owner"] = "not_eligible" if reasons else "ready_for_owner"
    return Eligibility(release.digest, state, tuple(sorted(set(reasons))), tuple(decisions), may_claim_finance=finance)


def _names(receipt: QualificationReceipt, area: Area) -> bool:
    kinds, suite = SCOPE[area]
    return receipt.subject.kind in kinds or receipt.suite_id.startswith(suite)


# Gates of issue 48 that a connector has to pass before anything uses it. `gates.ts` decides about each of them.
CONNECTOR_GATES = ("read_only", "development", "security", "supervised_production")


def connector_receipt(
    report: Mapping[str, Any],
    *,
    receipt_id: str,
    subject: str,
    owner: Principal,
    evaluator: Principal,
    valid: tuple[str, str],
    needed: Sequence[str] = CONNECTOR_GATES,
) -> QualificationReceipt:
    """Puts the output of `evaluation/report.ts` into the repository's contract. It repeats what the gates say."""
    found = report.get("gates")
    gates = {str(k): str(v.get("state")) for k, v in found.items()} if isinstance(found, Mapping) else {}
    blockers = {f"gate_{name}": gates.get(name, "absent") for name in needed if gates.get(name) != "qualified"}
    if not needed:
        blockers["gate_none"] = "no gate was asked for"
    cards = [c for c in report.get("cards", []) if isinstance(c, Mapping) and c.get("cases")]
    if any(c.get("status") != "passed" for c in cards):
        blockers["card_not_passed"] = "a card failed or has no grade"
    mock = report.get("integration") != "live" or any(c.get("integration") != "live" for c in cards)
    if mock:
        blockers["mock_integration"] = "the provider was simulated"
    if not cards:
        blockers["nothing_measured"] = "the report has no card with cases"
    return QualificationReceipt(
        receipt_id=receipt_id,
        subject=QualificationSubject(kind="tool", id="gefi.cloudflare.connector", digest=subject),
        owner=owner,
        evaluator=evaluator,
        suite_id="gefi.connector.gates.v1",
        suite_digest=digest(_plain(report)),
        outcome="not_qualified" if blockers else "qualified",
        metrics=tuple(
            Metric(name=f"connector.{c['dimension']}.{i}", numerator=int(c["good"]), denominator=int(c["cases"]))
            for i, c in enumerate(cards)
        ),
        blockers=tuple(FailureReason(code=code, message=text) for code, text in sorted(blockers.items())),
        evidence_class=EvidenceClass.SYNTHETIC_BENCHMARK if mock else EvidenceClass.REPRODUCED,
        integration=Integration.MOCK if mock else Integration.INTEGRATED,
        valid_from=valid[0],
        valid_until=valid[1],
    )


def _plain(value: Any) -> Any:
    """Fractions have no canonical form, so they become text."""
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list | tuple) else value

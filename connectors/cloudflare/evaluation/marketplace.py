"""Which version of a financial specialist may be offered, to whom and for what. A read model for issue 43.

One snapshot holds what the owners of the answers said: identity and dataset rights from the catalogue, licences,
receipts, reviews, thresholds, releases. Nothing here is a place to approve something. Every question names a tenant, a
purpose and a time, and an answer that is missing counts as no. Five decisions stay apart in each answer, so
nobody has to guess which one is open.

Discovery returns eligible versions only. The start of a run asks again and does not trust what a screen showed. A
receipt of an earlier run keeps the labels it was given. integration: mock, until a real registry is connected.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal

from decisions import Area, Decision, Release, decide

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, Principal
from gefi_model.contracts.receipts import QualificationReceipt, ReviewReceipt
from gefi_model.errors import GefiModelError, ReasonCode

Key = tuple[str, str]
"""Model ID and version. No question is about a model without its version."""
Lifecycle = Literal["active", "suspended", "superseded", "withdrawn"]
CatalogueCheck = Callable[[str, str, str, str, str], list[str]]
"""`(tenant, model_id, version, purpose, now) -> problems` of identity, engine and data rights: session E's catalogue.
Rights belong to a tenant, so the rights of one say nothing about another."""


@dataclass(frozen=True)
class Version:
    model_id: str
    version: str
    release: Release
    """The exact configurations that would run together, by digest. An area that is not used names its reason."""
    purposes: frozenset[str]
    owner: Principal
    lifecycle: Lifecycle = "active"
    successor: str | None = None

    @property
    def key(self) -> Key:
        return self.model_id, self.version


@dataclass(frozen=True)
class Licence:
    """The right of one tenant to use one version for one purpose."""

    tenant: str
    model_id: str
    version: str
    purpose: str
    valid_from: str
    valid_until: str
    withdrawn: bool = False


@dataclass(frozen=True)
class Approval:
    """What a person decided about one digest: the suite whose thresholds hold, or the release that may go out."""

    kind: Literal["thresholds", "release"]
    subject: str
    by: Principal
    valid_from: str
    valid_until: str


@dataclass(frozen=True)
class PastRun:
    """A receipt of a run with the labels that were true and shown at its start. It is never rewritten."""

    run_id: str
    tenant: str
    model_id: str
    version: str
    purpose: str
    release: str
    labels: tuple[str, ...]
    evidence: tuple[str, ...]
    started_at: str
    record: str = ""

    def seal(self) -> str:
        return digest([list(v) if isinstance(v, tuple) else v for k, v in self.__dict__.items() if k != "record"])


@dataclass(frozen=True)
class Snapshot:
    """Everything that was known at one moment. A change makes a new snapshot."""

    versions: tuple[Version, ...]
    licences: tuple[Licence, ...] = ()
    receipts: tuple[QualificationReceipt, ...] = ()
    reviews: tuple[ReviewReceipt, ...] = ()
    approvals: tuple[Approval, ...] = ()
    withdrawn: frozenset[str] = frozenset()
    """Digests of receipts, evidence, suites, configurations, reviews or releases that no longer count."""
    exposed: frozenset[str] = frozenset()
    """Suites that the authors of a subject could have seen."""
    catalogue_revision: str = "none"
    catalogue_dates: tuple[str, ...] | None = None
    """When the catalogue's own answers can change. Unknown dates mean that no answer is kept."""

    def __post_init__(self) -> None:
        if len({v.key for v in self.versions}) != len(self.versions):
            raise GefiModelError(ReasonCode.CONFLICT, "a version is listed twice")

    @cached_property
    def revision(self) -> str:
        return digest(
            {
                "versions": sorted(
                    [*v.key, v.release.digest, sorted(v.purposes), v.owner.id, v.lifecycle, v.successor or ""]
                    for v in self.versions
                ),
                "licences": sorted([[str(x) for x in row.__dict__.values()] for row in self.licences]),
                "receipts": sorted(r.digest() for r in self.receipts),
                "reviews": sorted(r.digest() for r in self.reviews),
                "approvals": sorted([a.kind, a.subject, a.by.id, a.valid_from, a.valid_until] for a in self.approvals),
                "gone": [
                    sorted(self.withdrawn),
                    sorted(self.exposed),
                    self.catalogue_revision,
                    list(self.catalogue_dates or ()),
                ],
            }
        )

    @cached_property
    def by_subject(self) -> Mapping[str, tuple[QualificationReceipt, ...]]:
        found: dict[str, list[QualificationReceipt]] = {}
        for receipt in self.receipts:
            found.setdefault(receipt.subject.digest, []).append(receipt)
        return {subject: tuple(mine) for subject, mine in found.items()}

    @cached_property
    def by_key(self) -> Mapping[Key, Version]:
        return {v.key: v for v in self.versions}

    @cached_property
    def by_receipt(self) -> Mapping[str, tuple[ReviewReceipt, ...]]:
        found: dict[str, list[ReviewReceipt]] = {}
        for review in self.reviews:
            found.setdefault(review.execution_receipt_digest, []).append(review)
        return {receipt: tuple(mine) for receipt, mine in found.items()}

    @cached_property
    def by_licensee(self) -> Mapping[tuple[str, str, str, str], tuple[Licence, ...]]:
        found: dict[tuple[str, str, str, str], list[Licence]] = {}
        for row in self.licences:
            found.setdefault((row.tenant, row.model_id, row.version, row.purpose), []).append(row)
        return {key: tuple(mine) for key, mine in found.items()}

    @cached_property
    def instants(self) -> tuple[str, ...]:
        """The times at which an answer can change without a new snapshot."""
        times: set[str] = set(self.catalogue_dates or ())
        times |= {t for x in self.licences for t in (x.valid_from, x.valid_until)}
        times |= {t for r in self.receipts for t in (r.valid_from, r.valid_until)}
        times |= {t for a in self.approvals for t in (a.valid_from, a.valid_until)}
        for review in self.reviews:
            times |= {review.reviewed_at, review.expires_at}
        return tuple(sorted(times))


@dataclass(frozen=True)
class Standing:
    """The answer for one version, tenant, purpose and time."""

    model_id: str
    version: str
    purpose: str
    revision: str
    engineering: str
    connector: str
    financial_validity: str
    independent_review: str
    release: str
    problems: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.problems

    @property
    def actions(self) -> tuple[str, ...]:
        """What a screen may offer. Reading about a version is never a way to run it."""
        return ("read_evidence", "request_supervised_run") if self.eligible else ("read_reasons", "appeal")

    @property
    def label(self) -> str:
        return "available for supervised use" if self.eligible else "not available"

    def to_json(self) -> dict[str, object]:
        return {**self.__dict__, "problems": list(self.problems), "actions": list(self.actions), "label": self.label}


@dataclass(frozen=True)
class Comparison:
    comparable: bool
    missing: tuple[str, ...]
    suite: str | None = None
    metrics: Mapping[str, tuple[str, str]] = field(default_factory=dict)


@dataclass
class _Cached:
    since: str
    until: str | None
    listed: tuple[Standing, ...]


class Marketplace:
    """Answers from the newest snapshot. A cached answer ends with the snapshot or with the next date in it."""

    def __init__(self, snapshot: Snapshot, catalogue: CatalogueCheck | None = None, history: Iterable[PastRun] = ()):
        self._snapshot = snapshot
        self._catalogue = catalogue
        self._history: dict[str, PastRun] = {}
        self._cache: dict[tuple[str, str], _Cached] = {}
        for run in history:
            self.keep(run)

    @property
    def revision(self) -> str:
        return self._snapshot.revision

    def publish(self, snapshot: Snapshot) -> None:
        """Replace everything that was known. All cached answers end here. Records of runs stay as they are."""
        self._snapshot, self._cache = snapshot, {}

    def standing(self, tenant: str, key: Key, purpose: str, now: str) -> Standing:
        """All five decisions with every open point. A tenant without a licence learns nothing about the version."""
        version = self._snapshot.by_key.get(key)
        licences = self._snapshot.by_licensee.get((tenant, *key, purpose), ())
        if version is None or not licences:
            no, why = "not_shown", ("unknown_version_or_no_licence",)
            return Standing(*key, purpose, self.revision, no, no, no, no, no, why)
        problems = self._own_problems(version, licences, purpose, now)
        decisions = {area: self._decide(version, area, now, problems) for area in Area}
        review = self._review(decisions, problems)
        release = self._released(version, now, problems)
        states = {a: d.state if d else "not_used" for a, d in decisions.items()}
        shown = {a: "supported" if s in ("qualified", "awaiting_review") else s for a, s in states.items()}
        return Standing(
            *key,
            purpose,
            self.revision,
            engineering=shown[Area.ENGINEERING],
            connector=shown[Area.CONNECTOR],
            financial_validity=shown[Area.SPECIALIST],
            independent_review=review,
            release=release,
            problems=tuple(sorted(set(problems))),
        )

    def _own_problems(self, version: Version, licences: tuple[Licence, ...], purpose: str, now: str) -> list[str]:
        problems = []
        if version.lifecycle != "active":
            problems.append(f"version_{version.lifecycle}")
        if purpose not in version.purposes:
            problems.append("purpose_not_declared")
        if any(x.withdrawn for x in licences):
            problems.append("licence_withdrawn")
        elif not any(x.valid_from <= now < x.valid_until for x in licences):
            problems.append("licence_expired")
        if self._catalogue is None:
            problems.append("catalogue_unavailable")
        else:
            problems += [f"catalogue_{p}" for p in self._catalogue(licences[0].tenant, *version.key, purpose, now)]
        return problems

    def _decide(self, version: Version, area: Area, now: str, problems: list[str]) -> Decision | None:
        subject = version.release.subjects.get(area)
        if (subject is None) == (area not in version.release.without):
            problems.append(f"{area.value}_not_declared")
        if subject is None:
            if area is Area.SPECIALIST:
                problems.append("specialist_not_named")  # Otherwise good tool use would pass for financial validity.
            return None
        known = self._snapshot
        receipts = known.by_subject.get(subject, ())
        reviews = [v for r in receipts for v in known.by_receipt.get(r.digest(), ())]
        found = decide(area, subject, receipts, reviews, now=now, withdrawn=known.withdrawn)
        if found.state != "qualified":
            problems += [f"{area.value}_{found.state}_{why}" for why in found.reasons]
        for receipt in receipts:
            if receipt.suite_digest in known.exposed:
                problems.append(f"{area.value}_benchmark_exposed")
            if receipt.integration is Integration.MOCK:
                problems.append(f"{area.value}_evidence_is_mock")
            if receipt.owner.id.casefold() != version.owner.id.casefold():
                problems.append(f"{area.value}_receipt_names_another_owner")
            if area is Area.SPECIALIST and not self._approved("thresholds", receipt.suite_digest, version, now):
                problems.append("thresholds_not_approved")
        return found

    @staticmethod
    def _review(decisions: Mapping[Area, Decision | None], problems: list[str]) -> str:
        used = [d for d in decisions.values() if d]
        if any("rejected_by_reviewer" in d.reasons for d in used):
            return "rejected"
        if used and all(d.state == "qualified" for d in used):
            return "approved"
        problems.append("independent_review_open")
        return "missing"

    def _approved(self, kind: str, subject: str, version: Version, now: str) -> bool:
        """A person who neither owns nor evaluated any part of the version decided, and the decision still holds."""
        involved = {version.owner.id.casefold()}
        for own in version.release.subjects.values():
            involved |= {r.evaluator.id.casefold() for r in self._snapshot.by_subject.get(own, ())}
        return subject not in self._snapshot.withdrawn and any(
            a.kind == kind
            and a.subject == subject
            and a.by.kind == "human"
            and a.by.id.casefold() not in involved
            and a.valid_from <= now < a.valid_until
            for a in self._snapshot.approvals
        )

    def _released(self, version: Version, now: str, problems: list[str]) -> str:
        subject = version.release.digest
        if subject in self._snapshot.withdrawn:
            problems.append("release_withdrawn")
            return "withdrawn"
        if self._approved("release", subject, version, now):
            return "authorized"
        problems.append("release_not_authorized")
        return "not_authorized"

    def discover(self, tenant: str, purpose: str, now: str) -> tuple[Standing, ...]:
        """The eligible versions. What is not eligible does not appear, and neither does its number."""
        held = self._cache.get((tenant, purpose))
        if held and held.since <= now and (held.until is None or now < held.until):
            return held.listed
        keys = sorted({(x.model_id, x.version) for x in self._snapshot.licences if x.tenant == tenant})
        listed = tuple(s for key in keys if (s := self.standing(tenant, key, purpose, now)).eligible)
        until = next((t for t in self._snapshot.instants if t > now), None)
        if self._snapshot.catalogue_dates is not None:
            self._cache[(tenant, purpose)] = _Cached(now, until, listed)
        return listed

    def admit(self, tenant: str, key: Key, purpose: str, now: str, *, shown: str, run_id: str) -> PastRun:
        """Decide again at the start of a run. `shown` is the revision that the screen had; an older one is refused.

        The same run ID gives the same record, also after a withdrawal: that run had already begun.
        """
        if (before := self._history.get(run_id)) is not None:
            if (before.tenant, before.model_id, before.version, before.purpose) != (tenant, *key, purpose):
                raise GefiModelError(ReasonCode.CONFLICT, "this run ID belongs to another request")
            return before
        if shown != self.revision:
            raise GefiModelError(ReasonCode.CONFLICT, "what is known has changed; look at the version again")
        found = self.standing(tenant, key, purpose, now)
        if not found.eligible:
            raise GefiModelError(ReasonCode.CAPABILITY_DENIED, "this version may not start: " + found.problems[0])
        version = self._snapshot.by_key[key]
        rests = [r.digest() for s in version.release.subjects.values() for r in self._snapshot.by_subject.get(s, ())]
        run = PastRun(run_id, tenant, *key, purpose, version.release.digest, (found.label,), tuple(sorted(rests)), now)
        return self.keep(run)

    def keep(self, run: PastRun) -> PastRun:
        sealed = PastRun(**{**run.__dict__, "record": run.record or run.seal()})
        if sealed.record != run.seal():
            raise GefiModelError(ReasonCode.IDENTITY_MISMATCH, "the record of this run was changed")
        if self._history.setdefault(run.run_id, sealed) != sealed:
            raise GefiModelError(ReasonCode.CONFLICT, "this run ID has another record")
        return sealed

    def history(self, tenant: str) -> tuple[tuple[PastRun, tuple[str, ...]], ...]:
        """Runs of this tenant as they were recorded. What was withdrawn since then stands beside them."""
        found = []
        for run in sorted(self._history.values(), key=lambda r: (r.started_at, r.run_id)):
            if run.tenant == tenant:
                gone = sorted({run.release, *run.evidence} & self._snapshot.withdrawn)
                found.append((run, tuple(f"withdrawn_since:{d}" for d in gone)))
        return tuple(found)

    def compare(self, tenant: str, first: Key, second: Key, purpose: str, now: str) -> Comparison:
        """Only two eligible versions that were judged by the same suite on as many cases can be set side by side."""
        missing = []
        receipts: list[QualificationReceipt] = []
        for name, key in (("first", first), ("second", second)):
            if not self.standing(tenant, key, purpose, now).eligible:
                missing.append(f"{name}_not_eligible")
                continue
            version = self._snapshot.by_key[key]
            receipts += self._snapshot.by_subject[version.release.subjects[Area.SPECIALIST]]
        if missing:
            return Comparison(False, tuple(missing))
        a, b = receipts
        left, right = ({m.name: (m.numerator, m.denominator) for m in r.metrics} for r in (a, b))
        if a.suite_digest != b.suite_digest:
            missing.append("evaluated_on_different_cases")
        if left.keys() != right.keys():
            missing.append("different_metrics")
        elif any(left[n][1] != right[n][1] for n in left):
            missing.append("different_numbers_of_cases")
        if missing:
            return Comparison(False, tuple(missing))
        shown = {n: ("{}/{}".format(*left[n]), "{}/{}".format(*right[n])) for n in sorted(left)}
        return Comparison(True, (), a.suite_digest, shown)

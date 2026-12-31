"""Which version of a financial specialist may be offered, to whom and for what. A read model for issue 43.

One snapshot holds what the owners of the answers said: identity and dataset rights from the catalogue, licences,
receipts, reviews, thresholds, releases. Nothing here is a place to approve something. Every question names a tenant, a
purpose and a time, and an answer that is missing counts as no. Five decisions stay apart in each answer, so
nobody has to guess which one is open.

Discovery returns eligible versions only. The start of a run asks again and does not trust what a screen showed. A
receipt of an earlier run keeps the labels it was given. integration: mock, until a real registry is connected.

The catalogue changes without telling anyone here. So every answer first asks it for its revision, and asks again when
the answer is ready. If the revision moved, the work is done again. If it cannot be read, nothing is available.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Literal, Protocol

from decisions import Area, Decision, Release, decide

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.contracts.common import Integration, Principal
from gefi_model.contracts.receipts import QualificationReceipt, ReviewReceipt
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.science.capabilities import CapabilityAuthority, CapabilityMatrix, CapabilityRequest, capability_matrix

Key = tuple[str, str]
"""Model ID and version. No question is about a model without its version."""
Lifecycle = Literal["active", "suspended", "superseded", "withdrawn"]


class Catalogue(Protocol):
    """Identity, engine and data rights. Session E's `gefi_model.knowledge.offer.Offer` has this shape."""

    def problems(self, tenant: str, model_id: str, version: str, purpose: str, now: str) -> list[str]:
        """Rights belong to a tenant, so the rights of one say nothing about another."""
        ...

    def revision(self) -> str:
        """Another text after every change of what `problems` could say."""
        ...

    def changes(self) -> tuple[str, ...]:
        """Later times at which an answer can change although nothing is written."""
        ...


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

    @property
    def offer(self) -> str:
        """What a release approval is about: these configurations under this name, for these purposes, by this owner."""
        return digest([*self.key, self.owner.id, sorted(self.purposes), self.release.digest])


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
    """What a person decided about one digest: the suite whose thresholds hold, or a `Version.offer`."""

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
    revision: str = ""
    """What was known when it was admitted. Empty in records from before this field, which keep their seal."""
    request: str = ""
    """Digest of all that was asked for, such as the project and its datasets. A run ID stands for one request only."""

    def seal(self) -> str:
        parts = {k: v for k, v in self.__dict__.items() if k != "record" and (k not in ("revision", "request") or v)}
        return digest([list(v) if isinstance(v, tuple) else v for v in parts.values()])


@dataclass(frozen=True)
class Admission:
    """The record of a run, and whether whoever got this answer may begin it. A record alone permits nothing.

    Only the first answer to a run ID can say so. If it got lost, nothing began, and a new ID asks again.
    """

    run: PastRun
    repeated: bool
    may_begin: bool
    problems: tuple[str, ...] = ()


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
                "gone": [sorted(self.withdrawn), sorted(self.exposed)],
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
        times = {t for x in self.licences for t in (x.valid_from, x.valid_until)}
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
    revision: str
    since: str
    until: str | None
    listed: tuple[Standing, ...]
    complete: bool = True
    """False if the catalogue gave no answer about a version that nothing else keeps out."""


class RunBook:
    """The runs that were admitted, each once for its tenant. With a file it outlives the program and serves several."""

    def __init__(self, path: Path | None = None) -> None:
        self._sql = sqlite3.connect(path or ":memory:", timeout=30, isolation_level=None, check_same_thread=False)
        self._sql.execute(
            "CREATE TABLE IF NOT EXISTS runs (tenant TEXT, run_id TEXT, body TEXT, PRIMARY KEY (tenant, run_id))"
        )

    def claim(self, run: PastRun) -> bool:
        """Whether this call wrote the run. Of any number of callers exactly one hears yes."""
        body = canonical_bytes({k: list(v) if isinstance(v, tuple) else v for k, v in run.__dict__.items()}).decode()
        done = self._sql.execute("INSERT OR IGNORE INTO runs VALUES (?, ?, ?)", (run.tenant, run.run_id, body))
        return done.rowcount == 1

    def find(self, tenant: str, run_id: str) -> PastRun | None:
        row = self._sql.execute("SELECT body FROM runs WHERE tenant = ? AND run_id = ?", (tenant, run_id)).fetchone()
        return self._read(row[0]) if row else None

    def of(self, tenant: str) -> list[PastRun]:
        return [self._read(body) for (body,) in self._sql.execute("SELECT body FROM runs WHERE tenant = ?", (tenant,))]

    @staticmethod
    def _read(body: str) -> PastRun:
        found = json.loads(body)
        run = PastRun(**{**found, "labels": tuple(found["labels"]), "evidence": tuple(found["evidence"])})
        if run.record != run.seal():
            raise GefiModelError(ReasonCode.IDENTITY_MISMATCH, "the record of this run was changed")
        return run


class Marketplace:
    """Answers from the newest snapshot and catalogue. A kept list ends with either, or with the next date in them."""

    def __init__(self, snapshot: Snapshot, catalogue: Catalogue | None = None, history: Iterable[PastRun] = (),
                 book: RunBook | None = None):  # fmt: skip
        self._snapshot = snapshot
        self._catalogue = catalogue
        self._book = book or RunBook()
        self._cache: dict[tuple[str, str], _Cached] = {}
        self._one = threading.RLock()
        for run in history:
            self.keep(run)

    @property
    def revision(self) -> str:
        """Of all that the next answer would rest on. While the catalogue cannot be read it matches no other."""
        return digest([self._snapshot.revision, self._seen()])

    def _seen(self) -> str | None:
        if self._catalogue is None:
            return None
        try:
            return self._catalogue.revision()
        except Exception:  # noqa: BLE001 - whatever is wrong there, nothing may be offered here
            return None

    @property
    def readable(self) -> bool:
        return self._seen() is not None

    def recorded(self, tenant: str, run_id: str) -> bool:
        return self._book.find(tenant, run_id) is not None

    def about(
        self, tenant: str, key: Key, purpose: str
    ) -> tuple[Version, tuple[Licence, ...], QualificationReceipt | None]:
        """The records behind a standing, for a tenant that has a licence. The receipt is the specialist's own."""
        known = self._snapshot
        licences = known.by_licensee.get((tenant, *key, purpose), ())
        version = known.by_key.get(key)
        if version is None or not licences:
            raise GefiModelError(ReasonCode.NOT_FOUND, "no such version for this tenant")
        own = version.release.subjects.get(Area.SPECIALIST)
        receipts = {r.digest(): r for r in known.by_subject.get(own or "", ())}
        return version, licences, next(iter(receipts.values())) if len(receipts) == 1 else None

    def _settled[T](self, answer: Callable[[], T]) -> T | None:
        """An answer during which the catalogue did not change, or None. A change in between means another try."""
        for _ in range(3):
            before = self._seen()
            found = answer()
            if before == self._seen():
                return found
        return None

    def publish(self, snapshot: Snapshot) -> None:
        """Replace everything that was known. All cached answers end here. Records of runs stay as they are."""
        with self._one:
            self._snapshot, self._cache = snapshot, {}

    def standing(self, tenant: str, key: Key, purpose: str, now: str) -> Standing:
        """All five decisions with every open point. A tenant without a licence learns nothing about the version."""
        with self._one:
            found = self._settled(lambda: self._standing(tenant, key, purpose, now))
            if found is None:
                no = "unknown"
                return Standing(*key, purpose, self.revision, no, no, no, no, no, ("catalogue_keeps_changing",))
            return found

    def _standing(self, tenant: str, key: Key, purpose: str, now: str) -> Standing:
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
            try:
                own = self._catalogue.problems(licences[0].tenant, *version.key, purpose, now)
            except Exception:  # noqa: BLE001 - an answer that fails is no answer
                own = ["unavailable"]
            if self._seen() is None:
                own = ["unavailable"]
            problems += [f"catalogue_{p}" for p in own]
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
        subject = version.offer
        if self._snapshot.withdrawn & {subject, version.release.digest}:
            problems.append("release_withdrawn")
            return "withdrawn"
        if self._approved("release", subject, version, now):
            return "authorized"
        problems.append("release_not_authorized")
        return "not_authorized"

    def discover(self, tenant: str, purpose: str, now: str) -> tuple[Standing, ...]:
        """The eligible versions. What is not eligible does not appear, and neither does its number."""
        return self.look(tenant, purpose, now)[0]

    def capabilities(
        self,
        tenant: str,
        purpose: str,
        now: str,
        request: CapabilityRequest,
        authority: CapabilityAuthority | None = None,
    ) -> CapabilityMatrix | None:
        """Project a licensed version's capabilities for an authenticated tenant. The matrix cannot begin a run."""
        profile = request.specialist
        if profile.tenant != tenant or profile.purpose != purpose:
            return None
        key = profile.model_id, profile.version
        with self._one:
            found = self.standing(tenant, key, purpose, now)
            if found.engineering == "not_shown":
                return None
            version = self._snapshot.by_key.get(key)
            if version is None:
                return None
            blocked = []
            if not found.eligible:
                blocked.append("marketplace_not_eligible")
            if version.release.subjects.get(Area.SPECIALIST) != profile.configuration:
                blocked.append("marketplace_configuration_changed")
            report = capability_matrix(request, now, authority=authority, owner=version.owner, blocked=tuple(blocked))
            if found.revision != self.revision:
                return capability_matrix(request, now, blocked=("marketplace_changed_during_read",))
            return report

    def look(self, tenant: str, purpose: str, now: str) -> tuple[tuple[Standing, ...], bool]:
        """The eligible versions, and whether that is all of them. An incomplete list is never kept."""
        with self._one:
            revision = self.revision
            held = self._cache.get((tenant, purpose))
            if held and held.revision == revision and held.since <= now and (held.until is None or now < held.until):
                return held.listed, held.complete
            self._cache.pop((tenant, purpose), None)
            found = self._settled(lambda: self._listed(tenant, purpose, now))
            if found is None:
                return (), False
            current = self._seen()
            if current is None or found.revision != digest([self._snapshot.revision, current]):
                return (), False
            if found.complete:
                self._cache[(tenant, purpose)] = found
            return found.listed, found.complete

    def _listed(self, tenant: str, purpose: str, now: str) -> _Cached:
        keys = sorted({(x.model_id, x.version) for x in self._snapshot.licences if x.tenant == tenant})
        asked = [self._standing(tenant, key, purpose, now) for key in keys]
        complete = all("catalogue_unavailable" not in s.problems for s in asked)
        try:
            dates = self._catalogue.changes() if self._catalogue else ()
        except Exception:  # noqa: BLE001 - without its dates the list holds for this moment only
            dates = (now,)
        later = [t for t in (*self._snapshot.instants, *dates) if t > now]
        return _Cached(self.revision, now, now if now in dates else min(later, default=None),
                       tuple(s for s in asked if s.eligible), complete)  # fmt: skip

    def admit(
        self, tenant: str, key: Key, purpose: str, now: str, *, shown: str, run_id: str, request: str = ""
    ) -> Admission:
        """Decide again at the start of a run. `shown` is the revision that the screen had; an older one is refused.

        The same run ID of a tenant gives the same record, also after a withdrawal, with what speaks against it now.
        Only the first answer may begin it.
        """
        with self._one:
            if (before := self._book.find(tenant, run_id)) is not None:
                if (before.model_id, before.version, before.purpose) != (*key, purpose):
                    raise GefiModelError(ReasonCode.CONFLICT, "this run ID belongs to another request")
                if before.request != request:
                    raise GefiModelError(ReasonCode.CONFLICT, "this run ID belongs to other data or another project")
                problems = self.standing(tenant, key, purpose, now).problems
                version = self._snapshot.by_key.get(key)
                if version is not None and version.release.digest != before.release:
                    problems = (*problems, "release_changed")
                return Admission(before, True, False, problems)
            if shown != self.revision:
                raise GefiModelError(ReasonCode.CONFLICT, "what is known has changed; look at the version again")
            found = self.standing(tenant, key, purpose, now)
            if not found.eligible:
                raise GefiModelError(ReasonCode.CAPABILITY_DENIED, "this version may not start: " + found.problems[0])
            if not found.revision == shown == self.revision:
                raise GefiModelError(ReasonCode.CONFLICT, "what is known has changed; look at the version again")
            version = self._snapshot.by_key[key]
            subjects = version.release.subjects.values()
            rests = {r.digest() for s in subjects for r in self._snapshot.by_subject.get(s, ())}
            run = PastRun(
                run_id, tenant, *key, purpose, version.release.digest, (found.label,), tuple(sorted(rests)), now,
                revision=shown, request=request,
            )  # fmt: skip
            run = replace(run, record=run.seal())
            if not self._book.claim(run):  # Another program was faster.
                return self.admit(tenant, key, purpose, now, shown=shown, run_id=run_id, request=request)
            return Admission(run, False, True)

    def keep(self, run: PastRun) -> PastRun:
        sealed = PastRun(**{**run.__dict__, "record": run.record or run.seal()})
        if sealed.record != run.seal():
            raise GefiModelError(ReasonCode.IDENTITY_MISMATCH, "the record of this run was changed")
        if not self._book.claim(sealed) and self._book.find(run.tenant, run.run_id) != sealed:
            raise GefiModelError(ReasonCode.CONFLICT, "this run ID has another record")
        return sealed

    def history(self, tenant: str) -> tuple[tuple[PastRun, tuple[str, ...]], ...]:
        """Runs of this tenant as they were recorded. What was withdrawn since then stands beside them."""
        found = []
        for run in sorted(self._book.of(tenant), key=lambda r: (r.started_at, r.run_id)):
            gone = sorted({run.release, *run.evidence} & self._snapshot.withdrawn)
            found.append((run, tuple(f"withdrawn_since:{d}" for d in gone)))
        return tuple(found)

    def compare(self, tenant: str, first: Key, second: Key, purpose: str, now: str) -> Comparison:
        """Only two eligible versions that were judged by the same suite on as many cases can be set side by side."""
        with self._one:
            return self._settled(lambda: self._compared(tenant, first, second, purpose, now)) or Comparison(
                False, ("catalogue_keeps_changing",)
            )

    def _compared(self, tenant: str, first: Key, second: Key, purpose: str, now: str) -> Comparison:
        missing = []
        receipts: list[QualificationReceipt] = []
        for name, key in (("first", first), ("second", second)):
            if not self._standing(tenant, key, purpose, now).eligible:
                missing.append(f"{name}_not_eligible")
                continue
            subject = self._snapshot.by_key[key].release.subjects[Area.SPECIALIST]
            # The decision accepts one receipt, however often the same one was handed in.
            used = {r.digest(): r for r in self._snapshot.by_subject.get(subject, ())}
            if len(used) != 1:
                missing.append(f"{name}_evidence_conflicts")
                continue
            receipts += used.values()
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

"""The marketplace's answers as the documents that the product reads (`gefi_model.marketplace`).

It adds words, datasets and terms to what `marketplace.py` decided. It can only make an answer stricter.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from decisions import Area
from marketplace import Key, Marketplace, Standing

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, Principal
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.marketplace import (
    Admission,
    Appeal,
    AppealView,
    Comparison,
    DatasetNeed,
    DatasetOffer,
    Listing,
    RunRequest,
    Shelf,
    explain,
    fit,
)
from gefi_model.marketplace.documents import Decisions, Evaluation, Licence, MetricView


@dataclass(frozen=True)
class Description:
    """What the provider says about one version. A version without one is not shown as available."""

    title: str
    tasks: tuple[str, ...]
    limitations: tuple[str, ...]
    datasets: tuple[DatasetNeed, ...] = ()
    restrictions: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppealDecision:
    """What the product's own appeal process decided about one filed appeal."""

    record: str
    outcome: Literal["upheld", "rejected"]
    by: Principal
    at: str


@dataclass(frozen=True)
class ProductShelf:
    market: Marketplace
    descriptions: Mapping[Key, Description]
    integration: Integration = Integration.MOCK
    """`integrated` only when the catalogue, licences, receipts and approvals all come from their real owners."""
    serves: Callable[[str], bool] | None = None
    """Whether a runtime serves the specialist configuration with this digest now. None: no runtime is connected."""
    _appeals: dict[str, tuple[str, Appeal, str]] = field(default_factory=dict)
    _decided: dict[str, AppealDecision] = field(default_factory=dict)

    @property
    def revision(self) -> str:
        """Of all that a page shows: the marketplace's own, and what the provider says about each version."""
        return self._revision(self.market.revision)

    def _revision(self, market: str) -> str:
        about = [
            [*key, d.title, list(d.tasks), list(d.limitations), list(d.restrictions)]
            + [n.model_dump(mode="json") for n in d.datasets]
            for key, d in sorted(self.descriptions.items())
        ]
        return digest([market, about, self.integration])

    def shelf(self, tenant: str, project_id: str, purpose: str, now: str) -> Shelf:
        for _ in range(3):
            revision = self.revision
            standings, complete = self.market.look(tenant, purpose, now)
            found = [self._listing(s, tenant, now, {}) for s in standings]
            listed = tuple(x for x in found if x.availability == "available")
            if revision == self.revision:
                complete = complete and self.market.readable
                state = "listed" if listed else "empty" if complete else "unavailable"
                break
        else:
            state, listed, complete = "unavailable", (), False
        body = {
            "complete": complete,
            "project_id": project_id,
            "purpose": purpose,
            "revision": revision,
            "asked_at": now,
        }
        return Shelf.model_validate(
            {**body, "asked_at": now, "state": state, "listings": listed, "integration": self.integration}
        )

    def listing(
        self, tenant: str, key: Key, purpose: str, now: str, chosen: Mapping[str, DatasetOffer] | None = None
    ) -> Listing | None:
        """None without a licence of this tenant. The product answers that like a version that does not exist."""
        found = self.market.standing(tenant, key, purpose, now)
        return None if found.engineering == "not_shown" else self._listing(found, tenant, now, chosen or {})

    def _listing(self, found: Standing, tenant: str, now: str, chosen: Mapping[str, DatasetOffer]) -> Listing:
        key = (found.model_id, found.version)
        about = self.descriptions.get(key)
        version, licences, receipt = self.market.about(tenant, key, found.purpose)
        codes = list(found.problems)
        if about is None:
            codes.append("description_missing")
            about = Description(found.model_id, ("not described",), ("not described",))
        if self.integration is not Integration.INTEGRATED:
            codes.append("integration_is_mock")
        codes += self._unserved(version.release.subjects.get(Area.SPECIALIST))
        ends = [x.valid_until for x in licences if not x.withdrawn and x.valid_from <= now < x.valid_until]
        gone = version.lifecycle == "withdrawn" or "release_withdrawn" in codes
        return Listing(
            model_id=found.model_id,
            version=found.version,
            release_digest=version.release.digest,
            title=about.title,
            tasks=about.tasks,
            limitations=about.limitations,
            purpose=found.purpose,
            revision=self._revision(found.revision),
            asked_at=now,
            availability="withdrawn" if gone else "unavailable" if codes else "available",
            decisions=Decisions(
                engineering=found.engineering,
                connector=found.connector,
                financial_validity=found.financial_validity,
                independent_review=found.independent_review,
                release=found.release,
            ),
            explanations=tuple(explain(code) for code in sorted(set(codes))),
            datasets=about.datasets,
            fits=tuple(fit(need, chosen.get(need.need_id), now) for need in about.datasets) if chosen else (),
            licence=Licence(
                purpose=found.purpose, valid_until=max(ends, default=None), restrictions=about.restrictions
            ),
            evaluation=None
            if receipt is None
            else Evaluation(
                suite_id=receipt.suite_id,
                suite_digest=receipt.suite_digest,
                receipt_digest=receipt.digest(),
                outcome=receipt.outcome,
                metrics=tuple(
                    MetricView(name=m.name, numerator=m.numerator, denominator=m.denominator) for m in receipt.metrics
                ),
                limits=receipt.limits,
                valid_until=receipt.valid_until,
            ),
            successor=version.successor,
            actions=("read_reasons", "appeal") if codes else ("read_evidence", "request_supervised_run"),
            integration=self.integration,
        )

    def _unserved(self, configuration: str | None) -> list[str]:
        """The receipts are about exact configurations. A runtime with others would answer with something untested."""
        if self.serves is None:
            return ["runtime_not_connected"]
        try:
            return [] if configuration is not None and self.serves(configuration) else ["runtime_lacks_this_version"]
        except Exception:  # noqa: BLE001 - a runtime that fails to answer serves nothing
            return ["runtime_unavailable"]

    def request(self, tenant: str, asked: RunRequest, now: str) -> Admission:
        """`tenant` comes from the session of the product. The answer never starts anything."""
        key = (asked.model_id, asked.version)
        shown = self.listing(tenant, key, asked.purpose, now, asked.datasets)
        if shown is None:
            return self._refused(asked, "unknown_version_or_no_licence")
        codes = [x.code for x in shown.explanations]
        fits = [fit(need, asked.datasets.get(need.need_id), now) for need in shown.datasets]
        codes += [p.code for f in fits for p in f.problems]
        if set(asked.datasets) - {need.need_id for need in shown.datasets}:
            codes.append("dataset_not_needed")
        chosen = {need: (offer.snapshot_id, offer.snapshot_digest) for need, offer in sorted(asked.datasets.items())}
        request = digest([asked.project_id, asked.requested_by.id, [[n, *c] for n, c in chosen.items()]])
        try:
            known = self.market.recorded(tenant, asked.run_id)
            if codes and not known:
                return self._refused(asked, *codes)
            current = self.market.revision
            if not known and asked.shown_revision != self._revision(current):
                return self._refused(asked, "listing_changed")
            done = self.market.admit(
                tenant, key, asked.purpose, now, shown=current, run_id=asked.run_id, request=request
            )
        except GefiModelError as error:
            if error.code != ReasonCode.CONFLICT:
                raise
            return self._refused(
                asked, "run_id_reused" if self.market.recorded(tenant, asked.run_id) else "listing_changed"
            )
        codes += done.problems
        return Admission(
            run_id=asked.run_id,
            state="refused" if codes else "awaiting_person",
            explanations=tuple(explain(code) for code in sorted(set(codes))),
            look_again=False,
            repeated=done.repeated,
            record=done.run.record,
        )

    @staticmethod
    def _refused(asked: RunRequest, *codes: str) -> Admission:
        return Admission(
            run_id=asked.run_id,
            state="refused",
            explanations=tuple(explain(code) for code in sorted(set(codes))),
            look_again="listing_changed" in codes,
            repeated=False,
            record=None,
        )

    def appeal(self, tenant: str, asked: Appeal, now: str) -> AppealView | None:
        """Keep an appeal once. None for a tenant without a licence, as for a version that does not exist."""
        shown = self.listing(tenant, (asked.model_id, asked.version), asked.purpose, now)
        if shown is None:
            return None
        if (held := self._appeals.get(asked.appeal_id)) is not None:
            if held[0] != tenant or held[1] != asked:
                return self._no_appeal(asked, "appeal_id_reused")
            return self._standing(asked.appeal_id, shown, repeated=True)
        if shown.revision != asked.shown_revision:
            return self._no_appeal(asked, "listing_changed")
        if set(asked.about) - {x.code for x in shown.explanations}:
            return self._no_appeal(asked, "appeal_point_not_open")
        self._appeals[asked.appeal_id] = (tenant, asked, digest([tenant, asked.digest(), now]))
        return self._standing(asked.appeal_id, shown, repeated=False)

    def appealed(self, tenant: str, appeal_id: str, now: str) -> AppealView | None:
        held = self._appeals.get(appeal_id)
        if held is None or held[0] != tenant:
            return None
        shown = self.listing(tenant, (held[1].model_id, held[1].version), held[1].purpose, now)
        return None if shown is None else self._standing(appeal_id, shown, repeated=True)

    def decided(self, decision: AppealDecision) -> None:
        """Take over a decision of the product. It is only read back: the listing changes when its reasons do."""
        found = next(((k, h) for k, h in self._appeals.items() if h[2] == decision.record), None)
        if found is None:
            raise GefiModelError(ReasonCode.NOT_FOUND, "no such appeal")
        appeal_id, (tenant, appeal, _) = found
        version, _, receipt = self.market.about(tenant, (appeal.model_id, appeal.version), appeal.purpose)
        involved = {appeal.filed_by.id.casefold(), version.owner.id.casefold()}
        involved |= {receipt.evaluator.id.casefold()} if receipt else set()
        if decision.by.kind != "human" or decision.by.id.casefold() in involved:
            raise GefiModelError(ReasonCode.SELF_REVIEW, "a person who had no part in it decides an appeal")
        if self._decided.setdefault(appeal_id, decision) != decision:
            raise GefiModelError(ReasonCode.CONFLICT, "this appeal is decided; a new one can be filed")

    def _standing(self, appeal_id: str, shown: Listing, *, repeated: bool) -> AppealView:
        _, asked, record = self._appeals[appeal_id]
        done = self._decided.get(appeal_id)
        return AppealView(
            appeal_id=appeal_id,
            state=done.outcome if done else "received",
            explanations=(),
            still_open=tuple(x for x in shown.explanations if x.code in asked.about),
            look_again=shown.revision != asked.shown_revision,
            repeated=repeated,
            record=record,
            decided_at=done.at if done else None,
        )

    @staticmethod
    def _no_appeal(asked: Appeal, code: str) -> AppealView:
        return AppealView(
            appeal_id=asked.appeal_id, state="refused", explanations=(explain(code),), still_open=(),
            look_again=code != "appeal_id_reused", repeated=False, record=None, decided_at=None,
        )  # fmt: skip

    def comparison(self, tenant: str, first: Key, second: Key, purpose: str, now: str) -> Comparison:
        found = self.market.compare(tenant, first, second, purpose, now)
        codes = list(found.missing)
        if self.integration is not Integration.INTEGRATED:
            codes.append("integration_is_mock")

        def view(name: str, text: str) -> MetricView:
            top, bottom = text.split("/")
            return MetricView(name=name, numerator=int(top), denominator=int(bottom))

        return Comparison(
            first=first,
            second=second,
            comparable=not codes,
            explanations=tuple(explain(code) for code in sorted(set(codes))),
            suite_digest=None if codes else found.suite,
            metrics={} if codes else {n: (view(n, a), view(n, b)) for n, (a, b) in found.metrics.items()},
        )


__all__ = ["AppealDecision", "Description", "ProductShelf"]

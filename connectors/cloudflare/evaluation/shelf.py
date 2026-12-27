"""The marketplace's answers as the documents that the product reads (`gefi_model.marketplace`).

It adds words, datasets and terms to what `marketplace.py` decided. It can only make an answer stricter.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from marketplace import Key, Marketplace, Standing

from gefi_model.contracts.common import Integration
from gefi_model.errors import GefiModelError, ReasonCode
from gefi_model.marketplace import (
    Admission,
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
class ProductShelf:
    market: Marketplace
    descriptions: Mapping[Key, Description]
    integration: Integration = Integration.MOCK
    """`integrated` only when the catalogue, licences, receipts and approvals all come from their real owners."""

    def shelf(self, tenant: str, project_id: str, purpose: str, now: str) -> Shelf:
        for _ in range(3):
            revision = self.market.revision
            found = [self._listing(s, tenant, now, {}) for s in self.market.discover(tenant, purpose, now)]
            listed = tuple(x for x in found if x.availability == "available")
            if revision == self.market.revision:
                state = "listed" if listed else "empty" if self.market.readable else "unavailable"
                break
        else:
            state, listed = "unavailable", ()
        body = {"project_id": project_id, "purpose": purpose, "revision": revision, "asked_at": now}
        return Shelf.model_validate({**body, "state": state, "listings": listed, "integration": self.integration})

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
            revision=found.revision,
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
        try:
            known = self.market.recorded(asked.run_id)
            if codes and not known:
                return self._refused(asked, *codes)
            done = self.market.admit(tenant, key, asked.purpose, now, shown=asked.shown_revision, run_id=asked.run_id)
        except GefiModelError as error:
            if error.code != ReasonCode.CONFLICT:
                raise
            return self._refused(asked, "run_id_reused" if self.market.recorded(asked.run_id) else "listing_changed")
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


__all__ = ["Description", "ProductShelf"]

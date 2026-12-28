"""Does a project's snapshot fit an input of a version? Names, types and units must be equal; none is converted."""

from __future__ import annotations

from datetime import timedelta

from gefi_model.contracts.common import parse_timestamp
from gefi_model.marketplace.documents import DatasetNeed, DatasetOffer, Fit
from gefi_model.marketplace.explain import explain


def fit(need: DatasetNeed, offer: DatasetOffer | None, now: str) -> Fit:
    if offer is None:
        return Fit(need_id=need.need_id, snapshot_id=None, compatible=False, problems=(explain("dataset_missing"),))
    has = {f.name: f for f in offer.fields}
    problems = []
    for wanted in need.fields:
        found = has.get(wanted.name)
        if found is None:
            problems.append("dataset_field_missing")
        elif found.type != wanted.type:
            problems.append("dataset_field_type")
        elif found.unit != wanted.unit:
            problems.append("dataset_field_unit")
    if need.point_in_time and not offer.dated:
        problems.append("dataset_not_dated")
    age = parse_timestamp(now) - parse_timestamp(offer.as_of)
    if age < timedelta(0):
        problems.append("dataset_from_the_future")
    if need.max_age_days is not None and age > timedelta(days=need.max_age_days):
        problems.append("dataset_too_old")
    if not offer.quality_accepted:
        problems.append("dataset_quality_open")
    if offer.use_permitted is not True:
        problems.append("dataset_use_unknown" if offer.use_permitted is None else "dataset_use_denied")
    reasons = tuple(explain(code) for code in dict.fromkeys(problems))
    return Fit(need_id=need.need_id, snapshot_id=offer.snapshot_id, compatible=not reasons, problems=reasons)


__all__ = ["fit"]

"""Finance datasets that can be audited without fetching features, labels, or artifacts."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest
from gefi_model.contracts.common import (
    Digest,
    Identifier,
    Integration,
    Model,
    Positive,
    Timestamp,
    inconsistent,
    parse_timestamp,
)
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.rights import RightsState, Subject

Partition = Literal["train", "select"]
ReadInput = Callable[[Access, Subject, DataUse, str], tuple[Digest, RightsState]]
"""Resolve an admitted subject's exact data revision and current authorization, under the authenticated caller."""

Task = Literal["numeric_prediction", "retrieval_explanation"]


class Input(Model):
    kind: Literal["raw", "adjusted"]
    subject: Subject
    export_subject: Subject | None = None
    snapshot: Digest
    available_at: Timestamp
    expires_at: Timestamp
    parents: frozenset[Identifier] = frozenset()

    @model_validator(mode="after")
    def _vintage(self) -> Self:
        if self.expires_at <= self.available_at or (self.kind == "adjusted") != bool(self.parents):
            raise inconsistent("an adjusted vintage needs parents and each vintage has an availability window")
        return self


class Fit(Model):
    fold: Identifier
    fitted_at: Timestamp
    training_rows: frozenset[Identifier]
    uses_targets: bool = False


class Feature(Model):
    recipe: Digest
    inputs: frozenset[Identifier] = frozenset()
    parents: frozenset[Identifier] = frozenset()
    fit: Fit | None = None

    @model_validator(mode="after")
    def _lineage(self) -> Self:
        if not self.inputs and not self.parents:
            raise inconsistent("a feature has source or feature parents")
        return self


class Value(Model):
    digest: Digest
    available_at: Timestamp


class Target(Value):
    input: Identifier
    observed_through: Timestamp


class Slice(Model):
    asset: Identifier
    country: Identifier
    regime: Identifier
    quality: Identifier


class Example(Model):
    record: Digest
    instrument: Identifier
    fold: Identifier
    partition: Partition
    family: Identifier
    decision_at: Timestamp
    features: dict[Identifier, Value]
    target: Target
    slice: Slice


class Window(Model):
    start: Timestamp
    end: Timestamp

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start >= self.end:
            raise inconsistent("a split window has positive duration")
        return self

    def includes(self, time: Timestamp) -> bool:
        return self.start <= time < self.end


class Fold(Model):
    train: Window
    select: Window
    custody: Window
    embargo_seconds: Positive

    @model_validator(mode="after")
    def _purged(self) -> Self:
        if any(
            (parse_timestamp(right.start) - parse_timestamp(left.end)).total_seconds() < self.embargo_seconds
            for left, right in ((self.train, self.select), (self.select, self.custody))
        ):
            raise inconsistent("model selection and final custody have separate embargoed windows")
        return self


class FinanceDataset(Model):
    contract: Literal["gefi.model.finance-dataset.v1"] = "gefi.model.finance-dataset.v1"
    tenant: Identifier
    purpose: Identifier
    task: Task
    target_contract: Digest
    registered_at: Timestamp
    valid_until: Timestamp
    export_requested: bool = False
    integration: Integration
    universe: frozenset[Identifier]
    aliases: dict[Identifier, Identifier]
    inputs: Annotated[dict[Identifier, Input], Field(max_length=1024)]
    features: Annotated[dict[Identifier, Feature], Field(max_length=256)]
    folds: Annotated[dict[Identifier, Fold], Field(max_length=64)]
    rows: Annotated[dict[Identifier, Example], Field(max_length=100_000)]
    custody_commitment: Digest | None
    contamination_guard: Digest | None

    def identity(self) -> Digest:
        """Canonical wire identity with sets sorted and all named records order-independent."""
        return digest(self.canonical_fields())

    def canonical_fields(self) -> dict[str, object]:
        wire = self.to_wire()
        wire["universe"] = sorted(self.universe)
        for key, source in self.inputs.items():
            wire["inputs"][key]["parents"] = sorted(source.parents)
        for key, feature in self.features.items():
            wire["features"][key]["inputs"] = sorted(feature.inputs)
            wire["features"][key]["parents"] = sorted(feature.parents)
            if feature.fit:
                fit = wire["features"][key]["fit"]
                fit["training_rows"] = sorted(feature.fit.training_rows)
                if not feature.fit.uses_targets:
                    fit.pop("uses_targets")
        return wire


class Audit(Model):
    dataset: Digest
    checked_at: Timestamp
    valid_until: Timestamp
    rights_digests: tuple[Digest, ...]
    reasons: tuple[Identifier, ...]
    integration: Integration
    authority_snapshot: Digest | None = None

    @property
    def allowed(self) -> bool:
        return not self.reasons


def _dag(parent: Mapping[str, frozenset[str]]) -> bool:
    pending = dict(parent)
    while pending:
        roots = {key for key, parents in pending.items() if not parents}
        if not roots:
            return False
        pending = {key: link - roots for key, link in pending.items() if key not in roots}
    return True


def _sources(
    dataset: FinanceDataset, access: Access, now: Timestamp, read: ReadInput
) -> tuple[set[str], bool, Timestamp, set[Digest], Digest]:
    reasons: set[str] = set()
    live = True
    valid_until = dataset.valid_until
    rights_digests: set[Digest] = set()
    authority: set[Digest] = set()
    primary: DataUse = "training" if dataset.task == "numeric_prediction" else "retrieval"
    uses: tuple[DataUse, ...] = (primary, "export") if dataset.export_requested else (primary,)
    for source in dataset.inputs.values():
        valid_until = min(valid_until, source.expires_at)
        if not source.available_at <= dataset.registered_at <= now < source.expires_at:
            reasons.add("input_outside_validity")
        for parent in source.parents:
            origin = dataset.inputs.get(parent)
            if origin is None or origin.available_at > source.available_at:
                reasons.add("input_parent_unavailable")
        for use in uses:
            denial = {"training": "training_rights_denied", "retrieval": "retrieval_rights_denied",
                      "export": "redistribution_rights_denied"}[use]  # fmt: skip
            subject = source.export_subject if use == "export" and source.export_subject else source.subject
            try:
                revision, state = read(access, subject, use, dataset.purpose)
            except (OSError, sqlite3.Error, GefiModelError):
                reasons.add("input_rights_unavailable")
                continue
            if revision != source.snapshot:
                reasons.add("input_revision_changed")
            same_scope = (state.subject, state.tenant, state.use, state.purpose) == (
                subject,
                access.tenant,
                use,
                dataset.purpose,
            )
            if (
                not same_scope
                or state.state != "allowed"
                or not now <= state.evaluated_at < min(source.expires_at, dataset.valid_until)
                or not set(state.needed_clearances) <= access.clearances
            ):
                reasons.add(denial)
            if same_scope:
                rights_digests.add(state.digest())
                # The check timestamp changes on each read. Scope, ledger heads and expiry identify the grant.
                current = state.to_wire()
                current.pop("evaluated_at")
                authority.add(digest([revision, current]))
            live &= state.integration is Integration.INTEGRATED
            if state.next_change is not None:
                valid_until = min(valid_until, state.next_change)
    return reasons, live, valid_until, rights_digests, digest(sorted(authority))


def _features(dataset: FinanceDataset) -> set[str]:
    reasons = set()
    if not _dag({name: row.parents for name, row in dataset.features.items()}):
        reasons.add("feature_lineage_invalid")
    if any(not feature.inputs <= dataset.inputs.keys() for feature in dataset.features.values()):
        reasons.add("feature_input_unknown")
    pending = {name for feature in dataset.features.values() for name in feature.inputs}
    origins = set(pending)
    while pending:
        value = dataset.inputs.get(pending.pop())
        if value is not None:
            pending.update(value.parents - origins)
            origins.update(value.parents)
    origin_snapshots = {dataset.inputs[name].snapshot for name in origins if name in dataset.inputs}
    target_inputs = {row.target.input for row in dataset.rows.values()}
    if target_inputs & origins or any(
        dataset.inputs[name].snapshot in origin_snapshots for name in target_inputs if name in dataset.inputs
    ):
        reasons.add("target_in_feature_lineage")
    for feature in dataset.features.values():
        fit = feature.fit
        if fit is None:
            continue
        fold = dataset.folds.get(fit.fold)
        if (
            fold is None
            or not fit.training_rows
            or fit.fitted_at > fold.select.start
            or any(
                (row := dataset.rows.get(name)) is None
                or row.fold != fit.fold
                or row.partition != "train"
                or row.decision_at >= fit.fitted_at
                or (fit.uses_targets and row.target.available_at > fit.fitted_at)
                for name in fit.training_rows
            )
        ):
            reasons.add("fit_not_training_only")
    return reasons


def _rows(dataset: FinanceDataset, guard: HoldoutGuard | None) -> set[str]:
    reasons: set[str] = set()
    partitions: dict[tuple[str, str], Partition] = {}
    seen: set[tuple[str, str, str]] = set()
    covered: set[tuple[str, Partition]] = set()
    for row in dataset.rows.values():
        fold = dataset.folds.get(row.fold)
        if fold is None:
            reasons.add("fold_unknown")
            continue
        covered.add((row.fold, row.partition))
        instrument = dataset.aliases.get(row.instrument, row.instrument)
        if instrument not in dataset.universe:
            reasons.add("instrument_unknown")
        if (row.fold, instrument, row.decision_at) in seen:
            reasons.add("duplicate_instrument_observation")
        seen.add((row.fold, instrument, row.decision_at))
        tokens = (("instrument", instrument), ("record", row.record), ("family", row.family))
        if any(partitions.setdefault(token, row.partition) != row.partition for token in tokens):
            reasons.add("split_contamination")
        window = fold.train if row.partition == "train" else fold.select
        next_window = fold.select if row.partition == "train" else fold.custody
        if not window.includes(row.decision_at):
            reasons.add("row_outside_split")
        label = row.target
        label_input = dataset.inputs.get(label.input)
        if (
            label_input is None
            or label_input.available_at > label.available_at
            or not row.decision_at < label.observed_through <= label.available_at < next_window.start
            or label.available_at > dataset.registered_at
        ):
            reasons.add("target_unavailable_or_leaked")
        if row.features.keys() != dataset.features.keys():
            reasons.add("feature_fields_changed")
        for name, stamp in row.features.items():
            feature = dataset.features.get(name)
            if feature is None:
                continue
            if (
                stamp.available_at > row.decision_at
                or any(
                    (source := dataset.inputs.get(i)) is None or source.available_at > stamp.available_at
                    for i in feature.inputs
                )
                or any(
                    parent not in row.features or row.features[parent].available_at > stamp.available_at
                    for parent in feature.parents
                )
            ):
                reasons.add("feature_not_available_at_decision")
            if label.input in feature.inputs or stamp.digest == label.digest:
                reasons.add("target_in_feature_lineage")
            if feature.fit and (feature.fit.fold != row.fold or feature.fit.fitted_at > stamp.available_at):
                reasons.add("future_fitted_feature")
        if guard and (
            guard.knows_family(row.family)
            or any(
                guard.knows_digest(value)
                for value in (row.record, label.digest, *(v.digest for v in row.features.values()))
            )
        ):
            reasons.add("holdout_contamination")
    if any((fold, which) not in covered for fold in dataset.folds for which in ("train", "select")):
        reasons.add("split_empty")
    return reasons


def inspect_dataset(
    dataset: FinanceDataset, access: Access, now: Timestamp, read: ReadInput, guard: HoldoutGuard | None
) -> Audit:
    """Hold the entire manifest if any declared example, feature, split, origin or required right fails."""
    reasons: set[str] = set()
    live = False
    rights_digests: set[Digest] = set()
    authority_snapshot = None
    valid_until = dataset.valid_until
    if access.tenant != dataset.tenant or dataset.purpose not in access.purposes:
        reasons.add("dataset_scope_denied")
    else:
        if not dataset.registered_at <= now < dataset.valid_until:
            reasons.add("dataset_outside_validity")
        if not dataset.rows or not dataset.inputs or not dataset.features or not dataset.folds:
            reasons.add("dataset_empty")
        if guard is None or guard.digest != dataset.contamination_guard:
            reasons.add("contamination_guard_unavailable")
        elif any(guard.knows_digest(pin.snapshot) for pin in dataset.inputs.values()):
            reasons.add("holdout_contamination")
        if dataset.custody_commitment is None:
            reasons.add("custody_missing")
        if not set(dataset.aliases.values()) <= dataset.universe or dataset.aliases.keys() & dataset.universe:
            reasons.add("instrument_alias_invalid")
        if not _dag({name: pin.parents for name, pin in dataset.inputs.items()}):
            reasons.add("input_lineage_invalid")
        sources, live, valid_until, rights_digests, authority_snapshot = _sources(dataset, access, now, read)
        reasons.update(sources | _features(dataset) | _rows(dataset, guard))
    integration = Integration.INTEGRATED if live and dataset.integration is Integration.INTEGRATED else Integration.MOCK
    return Audit(
        dataset=dataset.identity(),
        checked_at=now,
        valid_until=valid_until,
        reasons=tuple(sorted(reasons)),
        rights_digests=tuple(sorted(rights_digests)),
        integration=integration,
        authority_snapshot=authority_snapshot,
    )

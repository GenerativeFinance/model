"""Synthetic trials and failure proofs for the finance dataset and registry."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest
from adaptation.test_portfolio import BASELINE, LIMITS, candidate
from knowledge.finance_ml_cases import ACCESS, LABEL_EXPIRY, NOW, Clock, Owner, attempts, corpus, score, trial
from knowledge_support import H
from pydantic import ValidationError

from gefi_model.adaptation.finance_data import FinanceDataset, Fit, inspect_dataset
from gefi_model.adaptation.finance_registry import Attempt, Decision, FinanceRegistry, Plan, Review, methodology_digest
from gefi_model.canonical import digest
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.holdout import HoldoutGuard
from gefi_model.knowledge.policy import Refused


def test_reorders_preserve_identity_and_development_scores_reproduce() -> None:
    for case, expected in (("normal", (Fraction(1, 2), Fraction(0))), ("reversal", (Fraction(0), Fraction(1, 2)))):
        manifest, guard, values = corpus(case)
        first = FinanceDataset.model_validate_json(manifest.model_dump_json())
        reordered = first.model_copy(update={"rows": dict(reversed(list(first.rows.items()))),
                                              "features": dict(reversed(list(first.features.items())))})  # fmt: skip
        assert first.identity() == reordered.identity() == manifest.identity()
        assert score(first, values) == score(reordered, values)
        assert score(first, values)[:2] == expected
        audit = inspect_dataset(reordered, ACCESS, NOW, Owner(Clock()), guard)
        assert audit.allowed
        assert audit.integration.value == "mock"
        assert len(audit.rights_digests) == 6


@pytest.mark.parametrize(
    ("problem", "expected"),
    [
        ("alias", "split_contamination"),
        ("future_fit", "future_fitted_feature"),
        ("future_target", "target_unavailable_or_leaked"),
        ("feature_stamp", "feature_not_available_at_decision"),
        ("adjusted_target", "target_in_feature_lineage"),
        ("guard", "contamination_guard_unavailable"),
    ],
)
def test_bad_lineage_and_split_bindings_never_pass(problem: str, expected: str) -> None:
    manifest, guard, _ = corpus()
    row = manifest.rows["v1"]
    if problem == "alias":
        manifest.rows["v1"] = row.model_copy(update={"instrument": "alternate-one"})
    elif problem == "future_fit":
        fit = Fit(fold="outer", fitted_at="2026-01-19T00:00:00Z", training_rows=frozenset({"r1", "r2"}))
        manifest.features["change"] = manifest.features["change"].model_copy(update={"fit": fit})
    elif problem == "future_target":
        manifest.rows["v1"] = row.model_copy(
            update={"target": row.target.model_copy(update={"available_at": "2026-02-05T00:00:00Z"})}
        )
    elif problem == "feature_stamp":
        row.features["price"] = row.features["price"].model_copy(update={"available_at": NOW})
    elif problem == "adjusted_target":
        manifest.inputs["adjusted"] = manifest.inputs["adjusted"].model_copy(update={"parents": frozenset({"labels"})})
    elif problem == "guard":
        assert expected in inspect_dataset(manifest, ACCESS, NOW, Owner(Clock()), None).reasons
        return
    assert expected in inspect_dataset(manifest, ACCESS, NOW, Owner(Clock()), guard).reasons


@pytest.mark.parametrize(
    ("operation", "code"),
    [
        ("changed", "input_revision_changed"),
        ("expired", "input_outside_validity"),
        ("withdrawn", "training_rights_denied"),
        ("licence", "redistribution_rights_denied"),
    ],
)
def test_current_rights_and_source_revisions_hold_old_training_manifests(operation: str, code: str) -> None:
    dataset, guard, _ = corpus()
    clock = Clock()
    reader = Owner(clock)
    assert inspect_dataset(dataset, ACCESS, NOW, reader, guard).allowed
    if operation == "changed":
        reader.changed.add("plain-raw")
    elif operation == "expired":
        clock.now = LABEL_EXPIRY
    elif operation == "withdrawn":
        reader.revoked.add("plain-raw")
    else:
        reader.no_export = True
    assert code in inspect_dataset(dataset, ACCESS, clock.now, reader, guard).reasons


def finish(
    registry: FinanceRegistry,
    name: str,
    holder: HoldoutGuard,
    source: Owner,
    recorded: tuple[Attempt, ...],
) -> None:
    for outcome in recorded:
        assert registry.note_preflight(ACCESS, name, outcome.configuration, source, holder).allowed
        registry.record(ACCESS, name, outcome)


def test_persistent_registry_retains_failed_attempts_and_synthetic_evidence_cannot_promote(tmp_path: Path) -> None:
    dataset, guard, values = corpus()
    design = trial(dataset)
    outcomes = attempts(dataset, values)
    reviewer_candidate = candidate("small_classifier")
    clock = Clock()
    source = Owner(clock)
    path = tmp_path / "finance.sqlite"
    with FinanceRegistry(path, clock=clock) as book:
        name = book.register(ACCESS, dataset, design)
        finish(book, name, guard, source, outcomes)
        with pytest.raises(Refused, match="finance_attempt_repeated"):
            book.record(ACCESS, name, outcomes[0])

    with FinanceRegistry(path, clock=clock) as book:
        before = book.history(ACCESS, name, source, guard)
        assert len(before) == 3
        assert sum(row.state == "failed" for row in before) == 1
        review = Review(
            dataset=dataset.identity(), plan=name, custody=H("sealed-cases"), control_artifact=H("control-artifact"),
            candidate_artifact=H("threshold:5"), baseline=digest(BASELINE.to_wire()),
            candidate=digest(reviewer_candidate.to_wire()),
            attempts=digest([item.to_wire() for item in before]), reviewer="outsider", evaluated_at=NOW,
            expires_at="2026-03-20T00:00:00Z",
        )  # fmt: skip

        def decide() -> Decision:
            return book.decide(
                ACCESS,
                name,
                read=source,
                guard=guard,
                baseline=BASELINE,
                candidate=reviewer_candidate,
                limits=LIMITS,
                read_review=lambda _: review,
            )

        decision = decide()
        assert decision.outcome == "no_go"
        assert not decision.effective
        assert "evidence_is_mock" in decision.reasons
        assert "training_disabled" in decision.reasons
        assert "review_artifact_mismatch" not in decision.reasons
        assert decision.rollback.keep == design.fallback_manifest
        assert decision.rollback.retire == reviewer_candidate.manifest_digest

        def retracted(_: str) -> Review:
            source.revoked.add("plain-raw")
            return review

        retract = book.decide(
            ACCESS,
            name,
            read=source,
            guard=guard,
            baseline=BASELINE,
            candidate=reviewer_candidate,
            limits=LIMITS,
            read_review=retracted,
        )
        assert "training_rights_denied" in retract.data.reasons
        assert retract.outcome == "no_go"
        source.revoked.clear()
        other, _, _ = corpus("reversal")
        second = book.register(ACCESS, other, trial(other))
        assert second != name
        assert book.affected(ACCESS, dataset.inputs["raw"].subject) == (name,)
        exporting = dataset.inputs["raw"].export_subject
        assert exporting is not None
        assert book.affected(ACCESS, exporting) == (name,)
        with pytest.raises(Refused, match="finance_plan_unavailable"):
            book.history(Access("writer", "foreign", ACCESS.purposes), name, source, guard)
        clock.now = LABEL_EXPIRY
        assert "input_outside_validity" in decide().reasons
        with pytest.raises(Refused, match="finance_history_not_current"):
            book.history(ACCESS, name, source, guard)


def test_a_hidden_failure_unadmitted_attempt_and_changed_features_hold_a_trial() -> None:
    dataset, guard, values = corpus()
    design = trial(dataset)
    source = Owner(Clock())
    with FinanceRegistry(":memory:", clock=source.clock) as book:
        changed = dataset.model_copy(update={"target_contract": H("changed")})
        with pytest.raises(Refused, match="finance_dataset_mismatch"):
            book.register(ACCESS, changed, design)
        name = book.register(ACCESS, dataset, design)
        book.record(ACCESS, name, attempts(dataset, values)[0])
        decision = book.decide(
            ACCESS,
            name,
            read=source,
            guard=guard,
            baseline=BASELINE,
            candidate=candidate("small_classifier"),
            limits=LIMITS,
        )
        assert {
            "attempt_history_incomplete",
            "attempt_admission_missing_or_stale",
            "independent_review_missing",
        } <= set(decision.reasons)


def test_target_vintage_alias_and_supervised_transform_cannot_hide_leakage() -> None:
    dataset, guard, _ = corpus()
    reader = Owner(Clock())
    raw, label = dataset.inputs["raw"], dataset.inputs["labels"]
    dataset.inputs["labels"] = label.model_copy(update={"snapshot": raw.snapshot})
    assert "target_in_feature_lineage" in inspect_dataset(dataset, ACCESS, NOW, reader, guard).reasons
    dataset.inputs["labels"] = label
    feature = dataset.features["change"]
    fit = Fit(fold="outer", fitted_at="2026-01-13T00:00:00Z", training_rows=frozenset({"r1"}))
    dataset.features["change"] = feature.model_copy(update={"fit": fit})
    assert "fit_not_training_only" not in inspect_dataset(dataset, ACCESS, NOW, reader, guard).reasons
    before = dataset.identity()
    dataset.features["change"] = feature.model_copy(update={"fit": fit.model_copy(update={"uses_targets": True})})
    assert dataset.identity() != before
    assert "fit_not_training_only" in inspect_dataset(dataset, ACCESS, NOW, reader, guard).reasons


def test_retrieval_uses_its_own_rights_and_no_training_grant() -> None:
    dataset, guard, _ = corpus()
    data = dataset.model_copy(update={"task": "retrieval_explanation"})
    reader = Owner(Clock())
    reader.denied_use = "training"
    assert inspect_dataset(data, ACCESS, NOW, reader, guard).allowed
    assert reader.uses == {"retrieval", "export"}
    reader.denied_use = "retrieval"
    assert "retrieval_rights_denied" in inspect_dataset(data, ACCESS, NOW, reader, guard).reasons
    assert inspect_dataset(dataset, ACCESS, NOW, reader, guard).allowed


def test_plan_identity_ignores_legacy_optional_field_and_rejects_configuration_alias() -> None:
    dataset, _, _ = corpus()
    plan = trial(dataset)
    wire = plan.to_wire()
    wire.pop("portfolio_limits")
    assert Plan.model_validate(wire).identity() == digest(wire) == plan.identity()
    renamed = {**wire, "configurations": dict(wire["configurations"])}
    renamed["configurations"]["failure"] = renamed["configurations"]["candidate"]
    with pytest.raises(ValidationError, match="distinct configuration"):
        Plan.model_validate(renamed)


def test_valid_replacement_grant_cannot_revalidate_old_attempts(tmp_path: Path) -> None:
    dataset, guard, values = corpus()
    clock = Clock()
    source = Owner(clock)
    path = tmp_path / "finance.sqlite"
    with FinanceRegistry(path, clock=clock) as book:
        name = book.register(ACCESS, dataset, trial(dataset))
        finish(book, name, guard, source, attempts(dataset, values))
        before = book.preflight(ACCESS, name, source, guard)
    clock.now = "2026-03-16T00:00:00Z"
    with FinanceRegistry(path, clock=clock) as book:
        after = book.preflight(ACCESS, name, source, guard)
        assert before.rights_digests != after.rights_digests
        assert before.authority_snapshot == after.authority_snapshot
        assert len(book.history(ACCESS, name, source, guard)) == 3
        source.authority = H("replacement-grant")
        assert book.preflight(ACCESS, name, source, guard).allowed
        with pytest.raises(Refused, match="finance_history_not_current"):
            book.history(ACCESS, name, source, guard)
        decision = book.decide(
            ACCESS, name, read=source, guard=guard, baseline=BASELINE,
            candidate=candidate("small_classifier"), limits=LIMITS,
        )  # fmt: skip
        assert "attempt_authority_changed" in decision.reasons
        assert decision.outcome == "no_go"


def test_changed_methodology_and_substituted_limits_hold_identical_data() -> None:
    dataset, guard, values = corpus()
    source = Owner(Clock())
    plan = Plan.model_validate(trial(dataset).to_wire() | {"portfolio_limits": digest(LIMITS.to_wire())})
    with FinanceRegistry(":memory:", clock=source.clock) as book:
        name = book.register(ACCESS, dataset, plan)
        finish(book, name, guard, source, attempts(dataset, values))
        expected = methodology_digest(dataset, plan)
        assert len(book.history(ACCESS, name, source, guard, read_methodology=lambda *_: expected)) == 3
        alternatives = (
            methodology_digest(dataset.model_copy(update={"target_contract": H("new-target")}), plan),
            methodology_digest(dataset, plan.model_copy(update={"independent_plan": H("new-protocol")})),
        )
        for revision in alternatives:
            with pytest.raises(Refused, match="finance_history_not_current"):
                book.history(ACCESS, name, source, guard, read_methodology=lambda *_, value=revision: value)

        def rework(_: str) -> None:
            nonlocal expected
            expected = alternatives[0]

        refusal = book.decide(
            ACCESS, name, read=source, guard=guard, baseline=BASELINE, candidate=candidate("small_classifier"),
            limits=LIMITS.model_copy(update={"most_cost_ratio_percent": 500}),
            read_methodology=lambda *_: expected, read_review=rework,
        )  # fmt: skip
        assert {"methodology_changed", "portfolio_limits_not_registered"} <= set(refusal.reasons)
        assert all(domain.proposed == "deterministic_lookup" for domain in refusal.portfolio.domains)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("ok", None),
        ("substituted", "review_artifact_digest_mismatch"),
        ("truncated", "review_artifact_size_mismatch"),
        ("appended", "review_artifact_size_mismatch"),
        ("missing", "review_artifact_unavailable"),
        ("read_error", "review_artifact_unavailable"),
        ("oversized_reference", "review_artifact_limit"),
        ("wrong_review", "review_artifact_mismatch"),
        ("withdrawn", "training_rights_denied"),
    ],
)
def test_review_reopens_only_bound_artifacts_and_rechecks_rights(case: str, reason: str | None) -> None:
    from io import BytesIO

    from gefi_model.adaptation.finance_registry import MAX_REVIEW_ARTIFACT_BYTES
    from gefi_model.canonical import canonical_bytes

    dataset, guard, values = corpus()
    clock = Clock()
    reader = Owner(clock)
    base_blob, model_blob = canonical_bytes("control-artifact"), canonical_bytes("threshold:5")
    blobs = {H("control-artifact"): base_blob, H("threshold:5"): model_blob}
    seen: list[str] = []
    design = trial(dataset)
    outcomes = tuple(
        item.model_copy(
            update={
                "artifact_bytes": (
                    MAX_REVIEW_ARTIFACT_BYTES + 1
                    if case == "oversized_reference" and item.artifact == H("threshold:5")
                    else len(blobs[item.artifact])
                )
            }
        )
        if item.artifact
        else item
        for item in attempts(dataset, values)
    )
    contender = candidate("small_classifier")
    assert dataset.custody_commitment is not None

    with FinanceRegistry(":memory:", clock=clock) as book:
        name = book.register(ACCESS, dataset, design)
        finish(book, name, guard, reader, outcomes)
        review = Review(
            dataset=design.dataset, plan=name, custody=dataset.custody_commitment,
            control_artifact=H("control-artifact"),
            candidate_artifact=H("other") if case == "wrong_review" else H("threshold:5"),
            baseline=digest(BASELINE.to_wire()), candidate=digest(contender.to_wire()),
            attempts=digest([row.to_wire() for row in sorted(outcomes, key=lambda row: row.configuration)]),
            reviewer="outsider", evaluated_at=NOW, expires_at="2026-03-20T00:00:00Z",
        )  # fmt: skip

        def open_artifact(access: Access, trial_id: str, artifact: str) -> BytesIO | None:
            assert (access, trial_id) == (ACCESS, name)
            seen.append(artifact)
            content = blobs[artifact]
            if artifact == H("threshold:5"):
                if case == "substituted":
                    content = b"x" * len(content)
                elif case == "truncated":
                    content = content[:-1]
                elif case == "appended":
                    content += b"x"
                elif case == "missing":
                    return None
                elif case == "read_error":
                    raise OSError("private provider failure")
                elif case == "withdrawn":
                    reader.revoked.add("plain-raw")
            return BytesIO(content)

        decision = book.decide(
            ACCESS, name, read=reader, guard=guard, baseline=BASELINE, candidate=contender, limits=LIMITS,
            read_review=lambda _: review, read_artifact=open_artifact,
        )  # fmt: skip
        assert decision.outcome == "no_go"
        assert not decision.effective
        if reason is None:
            assert not any(code.startswith("review_artifact_") for code in decision.reasons)
        else:
            assert reason in decision.reasons
        if case == "wrong_review":
            assert seen == []
        elif case == "oversized_reference":
            assert seen == [H("control-artifact")]
        else:
            assert set(seen) == set(blobs)

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from evaluation.support import (
    EVALUATOR,
    OWNER,
    PLAN,
    edited,
    evidence,
    identity,
    outcome,
    outcomes,
    scanned,
)

from gefi_model.cli import main
from gefi_model.contracts import QualificationReceipt
from gefi_model.evaluation import qualification, receipts
from gefi_model.evaluation.canonical import EvalError, canonical_bytes, digest
from gefi_model.evaluation.qualification import assessment, level_findings, sample_requirements, status

NOW, LATER = "2026-12-24T12:00:00Z", "2027-01-24T12:00:00Z"


def build(rows: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "identity": identity(),
        "evaluator": EVALUATOR,
        "subject_owner": OWNER,
        "split": "development",
        "evidence_class": "synthetic_benchmark",
        "integration": "mock",
        "commands": ["uv run gefi-model eval plan"],
        "contamination": [scanned("patch-d1")],
        "evaluator_source": digest("source"),
        "code": {"commit": None, "clean": False},
        "started_at": NOW,
        "finished_at": NOW,
        "seed": 1,
    }
    return receipts.build(PLAN, rows, **{**values, **changes})


def test_receipt_reproduces_and_every_edit_is_seen() -> None:
    rows = outcomes(bad=frozenset({"patch-d2"}))
    receipt = build(rows)
    assert receipts.verify(receipt, PLAN, rows) == []
    assert receipts.verify(receipt, PLAN, list(reversed(rows))) == []
    assert build(rows)["receipt_digest"] == receipt["receipt_digest"]
    for key in receipt:
        assert receipts.verify({**receipt, key: "x"}, PLAN, rows), key
    better = deepcopy(rows)
    better[0]["claims"] = 99
    assert receipts.verify(receipt, PLAN, better) == ["outcomes_digest_mismatch"]
    assert receipts.verify(receipt, edited("patch-d1", title="x"), rows) == ["plan_digest_mismatch"]


def test_a_resealed_false_score_is_recomputed() -> None:
    """An editor can fix the digest, but not the arithmetic."""
    rows = outcomes(bad=frozenset({"patch-d2"}))
    forged = deepcopy(build(rows))
    forged["score"]["accepted_repairs"]["numerator"] = 24
    del forged["receipt_digest"]
    forged["receipt_digest"] = digest(forged)
    assert receipts.verify(forged, PLAN, rows) == ["score_mismatch"]


def test_export_is_a_valid_contract_and_never_qualified() -> None:
    exported = receipts.to_qualification_receipt(build(outcomes()), valid_until=LATER)
    document = QualificationReceipt.model_validate_json(canonical_bytes(exported))
    assert (document.outcome, document.integration.value) == ("inconclusive", "mock")
    assert document.blockers[0].code == "independent_human_acceptance_absent"


def test_unscanned_slots_are_named() -> None:
    held = build(outcomes())["contamination"]
    assert held["exposed"] == []
    assert len(held["not_scanned"]) == 23


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"evidence_class": "production_measured"}, "evidence_class_not_supported"),
        ({"evidence_class": "reproduced"}, "mock_cannot_reproduce"),
        ({"integration": "partly"}, "integration_unknown"),
        ({"started_at": LATER}, "receipt_time_order"),
        ({"evaluator": OWNER}, "self_evaluation_refused"),
        ({"identity": identity(tools_digest="abc")}, "schema_violation"),
    ],
)
def test_bad_receipts_are_refused(changes: dict[str, Any], code: str) -> None:
    with pytest.raises(EvalError) as error:
        build(outcomes(), **changes)
    assert error.value.code == code


def test_floating_model_revision_is_refused() -> None:
    model = {
        "id": "m",
        "revision": "Main",
        "weights_digest": None,
        "quantization": None,
        "runtime": "r",
        "runtime_version": "1",
    }
    with pytest.raises(EvalError, match="model_revision_not_pinned"):
        receipts.check_identity(identity(model=model))


def test_a_perfect_pilot_supports_no_level() -> None:
    """The 48 slots hold no research case, and each product gate needs one."""
    rows = level_findings(PLAN, build(outcomes())["score"])
    assert [row["state"] for row in rows] == ["criteria_not_met"] * 6
    assert all("category_too_small:research" in row["findings"] for row in rows)
    for row in sample_requirements():
        assert row["statistical_minimum"] > row["policy_minimum"]


def assessed(level: int | None = 2, subject: str = "s", name: str = "r1", expires: str = LATER) -> dict[str, Any]:
    body: dict[str, Any] = {
        "subject_digest": subject,
        "receipt_digest": name,
        "evaluator": EVALUATOR,
        "subject_owner": OWNER,
        "blockers": [],
        "highest_reviewable": level,
        "issued_at": NOW,
        "expires_at": expires,
        "promotion_authorized": False,
    }
    return {**body, "digest": digest(body)}


def decided(item: dict[str, Any], level: int = 2, approver: str = "human-1") -> dict[str, Any]:
    return {
        "type": "decided",
        "assessment_digest": item["digest"],
        "level": level,
        "approver": approver,
        "decided_at": NOW,
    }


def state(events: list[dict[str, Any]], now: str = NOW, verified: bool = True) -> dict[str, Any]:
    yes = (lambda _: True) if verified else None
    return status("s", events, now=now, human_verifier=yes, assessment_verifier=lambda _: True)


def test_only_a_verified_independent_human_raises_a_level() -> None:
    item = assessed()
    seen = {"type": "assessed", "assessment": item}
    assert state([])["state"] == "unmeasured"
    assert state([seen])["state"] == "criteria_met_for_review"
    assert state([seen, decided(item)])["level"] == 2
    assert state([seen, decided(item)], verified=False)["ignored"] == ["human_decision_not_verified"]
    assert state([seen, decided(item, 3)])["ignored"] == ["decision_exceeds_evidence"]
    assert state([seen, decided(item, approver=EVALUATOR)])["ignored"] == ["approver_not_independent"]
    assert state([seen, decided(assessed(name="other"))])["ignored"] == ["decision_not_for_newest_assessment"]


def test_downgrades_happen_without_a_human() -> None:
    item, weaker = assessed(), assessed(1, name="r2")
    held = [{"type": "assessed", "assessment": item}, decided(item)]
    assert state([*held, {"type": "assessed", "assessment": weaker}])["level"] == 1
    assert state([*held, {"type": "assessed", "assessment": assessed(5, name="r3")}])["level"] == 2
    for event in ({"type": "regressed"}, {"type": "revoked", "digest": "r1"}):
        after = state([*held, event])
        assert (after["state"], after["level"]) == ("suspended", None)
    again = state([*held, {"type": "regressed"}, decided(item)])
    assert (again["state"], again["ignored"]) == ("suspended", ["new_assessment_required"])
    assert state(held, now=LATER)["state"] == "expired"
    other = {"type": "assessed", "assessment": assessed(subject="changed-prompt")}
    assert state([other])["ignored"] == ["assessment_for_other_configuration"]


def test_new_evidence_cannot_extend_the_previous_approvals_expiry() -> None:
    initial = assessed(expires=LATER)
    renewed = assessed(name="new-evidence", expires="2199-01-01T00:00:00Z")
    history = [
        {"type": "assessed", "assessment": initial},
        decided(initial),
        {"type": "assessed", "assessment": renewed},
    ]
    assert state(history)["level"] == 2
    found = state(history, now=LATER)
    assert (found["state"], found["level"]) == ("criteria_met_for_review", None)
    assert found["downgrades"] == ["human_decision_expired"]


def test_decision_level_must_be_an_exact_integer() -> None:
    item = assessed()
    history = [{"type": "assessed", "assessment": item}, {**decided(item), "level": True}]
    assert state(history)["ignored"] == ["decision_level_invalid"]
    assert state(history)["level"] is None


def test_development_results_are_never_reviewable_for_a_level() -> None:
    receipt, context = evidence("development", integration="mock")
    item = assessment(receipt, context, issued_at=context.now, expires_at=LATER)
    assert item["highest_reviewable"] is None
    assert item["blockers"] == ["split_not_protected", "integration_mock", "criteria_not_accepted_by_a_person"]
    with pytest.raises(EvalError, match="validity_window_invalid"):
        assessment(receipt, context, issued_at=context.now, expires_at=context.now)


PROTECTED = [s for s in PLAN["slots"] if s["split"] == "protected"]
EXPECTED = {s["slot_id"]: False for s in PROTECTED}  # Invented: the public plan does not state it.


def protected(**changes: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows = [outcome(slot) for slot in PROTECTED]
    clean = [scanned(n) for n in EXPECTED]
    values = {"split": "protected", "abstentions": EXPECTED, "integration": "integrated", "contamination": clean}
    return build(rows, **{**values, **changes}), rows


def test_a_protected_receipt_needs_the_custodians_expectations() -> None:
    receipt, rows = protected()
    assert receipts.verify(receipt, PLAN, rows, EXPECTED) == []
    assert receipts.verify(receipt, PLAN, rows) == ["score_not_reproducible:abstention_expectation_unknown"]
    other = {**EXPECTED, PROTECTED[0]["slot_id"]: True}
    assert receipts.verify(receipt, PLAN, rows, other) == ["score_mismatch"]
    with pytest.raises(EvalError, match="abstention_expectation_unknown"):
        protected(abstentions=None)


@pytest.mark.parametrize("name", ["Writer-1", " writer-1", "\uff57riter-1", "EVALUATOR-1"])
def test_another_spelling_is_not_another_person(name: str) -> None:
    item = assessed()
    claim = {**decided(item, approver=name), "evaluator": "somebody", "subject_owner": "somebody"}
    result = state([{"type": "assessed", "assessment": item}, claim])
    assert (result["level"], result["ignored"]) == (None, ["approver_not_independent"])


def test_a_blocked_assessment_cannot_name_a_level() -> None:
    item: dict[str, Any] = {**assessed(), "blockers": ["integration_mock"]}
    body = {k: v for k, v in item.items() if k != "digest"}
    with pytest.raises(EvalError, match="assessment_contradicts_itself"):
        state([{"type": "assessed", "assessment": {**body, "digest": digest(body)}}])


def test_many_checks_in_few_tasks_support_no_rate() -> None:
    """2,400 clean claims in 24 tasks are 24 observations of a cause, not 2,400."""
    rows = [{**row, "claims": 100, "regressions_checked": 100} for row in outcomes()]
    marks = build(rows)["score"]
    assert (marks["unsupported_claims"]["tasks"], marks["unsupported_claims"]["tasks_with_a_fault"]) == (24, 0)
    for gate in level_findings(PLAN, marks):
        assert {"regression", "unsupported_claims"} <= set(gate["point_estimate_only"]), gate["level"]


def test_a_run_that_saw_the_answers_says_so_in_the_export() -> None:
    seen = [scanned("patch-d1", found=True)]
    exported = receipts.to_qualification_receipt(build(outcomes(), contamination=seen), valid_until=LATER)
    document = QualificationReceipt.model_validate_json(canonical_bytes(exported))
    codes = [item.code for item in document.blockers]
    assert codes == ["independent_human_acceptance_absent", "benchmark_exposed", "exposure_not_checked"]


def test_compare_reads_only_receipts_that_reproduce(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    names = [s["slot_id"] for s in PLAN["slots"] if s["split"] == "development"]

    def compared(
        old: frozenset[str], new: frozenset[str], forge: bool = False, weak: tuple[str, dict[str, Any]] = ("", {})
    ) -> tuple[int, dict[str, Any]]:
        words = ["eval", "compare", "--seed", "3"]
        for side, arm, bad in (("baseline", "arm-a", old), ("candidate", "arm-b", new)):
            rows = outcomes(arm, bad)
            clean = {"integration": "integrated", "contamination": [scanned(n, arm) for n in names]}
            receipt = build(rows, identity=identity(arm), **(clean | (weak[1] if weak[0] == side else {})))
            if forge and side == "candidate":
                receipt["score"]["verdicts"][0]["accepted"] = True
                receipt["receipt_digest"] = digest({k: v for k, v in receipt.items() if k != "receipt_digest"})
            for name, value in ((side, receipt), (f"{side}-outcomes", rows)):
                (tmp_path / name).write_bytes(canonical_bytes(value))
            words += [str(tmp_path / side), f"--{side}-outcomes", str(tmp_path / f"{side}-outcomes")]
        code = main(words)
        return code, json.loads(capsys.readouterr().out)

    code, better = compared(frozenset(names[:12]), frozenset())
    assert (code, better["reading"], better["comparisons_corrected"]) == (0, "improvement_for_review", 1)
    assert better["blockers"] == {side: ["split_not_protected"] for side in ("baseline", "candidate")}
    for side, arm in (("baseline", "arm-a"), ("candidate", "arm-b")):
        for change, blocker in (
            ({"contamination": [scanned(n, arm, found=True) for n in names]}, "benchmark_exposed"),
            ({"contamination": []}, "exposure_not_checked"),
            ({"integration": "mock"}, "integration_mock"),
            ({"evidence_class": "demo"}, "evidence_class_not_supported"),
        ):
            code, held = compared(frozenset(names[:12]), frozenset(), weak=(side, dict(change)))
            assert (code, held["reading"], held["state"]) == (1, "inconclusive", "inconclusive")
            assert blocker in held["blockers"][side]
    code, worse = compared(frozenset(), frozenset(names[:1]))
    assert (code, worse["reading"], worse["state"]) == (1, "regression", "failed")
    assert compared(frozenset(), frozenset())[0] == 1
    code, forged = compared(frozenset(), frozenset(names[:1]), forge=True)
    assert (code, forged["problems"]) == (1, {"candidate": ["score_mismatch"]})


def test_a_mock_or_exposed_run_cannot_become_clean_evidence() -> None:
    clean = [scanned(n) for n in EXPECTED]
    rows = [outcome(slot) for slot in PROTECTED]
    held: dict[str, Any] = {"split": "protected", "abstentions": EXPECTED, "contamination": clean}
    mocked = [{**rows[0], "integration": "mock"}, *rows[1:]]
    with pytest.raises(EvalError, match="outcome_is_mock"):
        build(mocked, **held, integration="integrated")
    seen = [{**rows[0], "exposed_to_fix": True}, *rows[1:]]
    receipt = build(seen, **held, integration="integrated")
    assert receipt["contamination"]["exposed"] == [rows[0]["slot_id"]]
    assert "benchmark_exposed" in qualification.evidence_blockers(receipt)
    # A receipt that somebody wrote without these facts does not verify, whatever its own digest says.
    for made, wrong in ((mocked, "outcome_is_mock"), (seen, "exposure_not_reported")):
        forged = {**build(rows, **held, integration="integrated"), "outcomes_digest": digest(_ordered(made))}
        forged["receipt_digest"] = digest({k: v for k, v in forged.items() if k != "receipt_digest"})
        assert receipts.verify(forged, PLAN, made, EXPECTED) == [wrong]


def _ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: str(row["slot_id"]))


@pytest.mark.parametrize(
    ("report", "code"),
    [
        ({**scanned("patch-d1"), "findings": [1]}, "contamination_digest_mismatch"),
        (scanned("patch-d1", "arm-b"), "contamination_for_other_subject"),
        (scanned("patch-d1", state="contaminated"), "contamination_contradicts_itself"),
        (scanned("patch-d1", found=True, state="no_exposure_found"), "contamination_contradicts_itself"),
        (scanned("patch-d1", state="checked"), "contamination_contradicts_itself"),
    ],
)
def test_a_contamination_report_is_bound_to_its_subject_and_content(report: dict[str, Any], code: str) -> None:
    with pytest.raises(EvalError, match=code):
        build(outcomes(), contamination=[report])


def test_a_scan_of_no_documents_does_not_clear_an_arm_that_retrieves() -> None:
    reader = identity(retrieval_digest=digest("index"))
    report = scanned("patch-d1", documents=0, subject_digest=digest(reader))
    assert "patch-d1" in build(outcomes(), identity=reader, contamination=[report])["contamination"]["not_scanned"]
    none = build(outcomes(), contamination=[scanned("patch-d1", documents=0)])
    assert "patch-d1" not in none["contamination"]["not_scanned"]
    with pytest.raises(EvalError, match="contamination_duplicate"):
        build(outcomes(), contamination=[scanned("patch-d1"), scanned("patch-d1", found=True)])


def test_repeating_old_events_does_not_undo_a_regression() -> None:
    item = assessed()
    seen, yes, bad = {"type": "assessed", "assessment": item}, decided(item), {"type": "regressed"}
    after = state([seen, yes, bad, seen, yes])
    assert (after["state"], after["level"]) == ("suspended", None)
    assert after["ignored"] == ["assessment_not_new", "new_assessment_required"]
    # The same receipt under a new date is still the same evidence.
    redated = assessed(expires="2027-06-01T00:00:00Z")
    assert state([seen, yes, bad, {"type": "assessed", "assessment": redated}, decided(redated)])["level"] is None
    fresh = assessed(name="r2")
    assert state([seen, yes, bad, {"type": "assessed", "assessment": fresh}, decided(fresh)])["level"] == 2


def test_a_decision_counts_once_and_can_be_revoked() -> None:
    item, weaker = assessed(), assessed(1, name="r2")
    seen, yes = {"type": "assessed", "assessment": item}, decided(item)
    again = state([seen, yes, {"type": "assessed", "assessment": weaker}, seen, yes])
    assert (again["level"], again["ignored"]) == (1, ["decision_already_used"])
    gone = state([seen, yes, {"type": "revoked", "digest": digest(yes)}])
    assert (gone["state"], gone["level"], gone["ignored"]) == ("criteria_met_for_review", None, ["decision_revoked"])
    nothing = state([seen, yes, {"type": "revoked", "digest": "0" * 64}])
    assert (nothing["level"], nothing["ignored"]) == (2, ["revocation_names_nothing"])


def test_a_report_without_a_verdict_does_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from gefi_model.evaluation import cli
    from gefi_model.evaluation.forecast import harness

    assert main(["eval", "plan"]) == 0
    monkeypatch.setattr(cli, "_dispatch", lambda *_: {"rows": []})
    assert main(["eval", "tasks"]) == 1
    monkeypatch.undo()
    assert main(["eval", "forecast", "reference"]) == 0
    monkeypatch.setattr(harness, "audit", lambda *_: {"state": "leaked"})
    assert main(["eval", "forecast", "reference"]) == 1


def test_protected_comparison_keeps_slot_ids_and_private_family_names_off_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    labels, families = tmp_path / "labels", tmp_path / "families"
    labels.write_bytes(canonical_bytes(EXPECTED))
    groups = {s["slot_id"]: f"synthetic-private-family-{i}" for i, s in enumerate(PROTECTED)}
    families.write_bytes(canonical_bytes(groups))
    words = ["eval", "compare", "--seed", "3", "--abstentions", str(labels), "--families", str(families)]
    for side, arm in (("baseline", "arm-a"), ("candidate", "arm-b")):
        rows = [outcome(slot, arm, good=(side == "baseline" or i > 0)) for i, slot in enumerate(PROTECTED)]
        receipt = build(
            rows,
            identity=identity(arm),
            split="protected",
            abstentions=EXPECTED,
            integration="integrated",
            contamination=[scanned(slot, arm) for slot in EXPECTED],
        )
        path, outcomes_path = tmp_path / side, tmp_path / f"{side}-outcomes"
        path.write_bytes(canonical_bytes(receipt))
        outcomes_path.write_bytes(canonical_bytes(rows))
        words.extend((str(path), f"--{side}-outcomes", str(outcomes_path)))
    assert main(words) == 1
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert (result["reading"], result["lost_protected"], result["lost"]) == ("regression", 1, 1)
    assert "protected_provenance_required" in result["blockers"]["candidate"]
    assert not any(name in raw for name in (*EXPECTED, *groups.values()))

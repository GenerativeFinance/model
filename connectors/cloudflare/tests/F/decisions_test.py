"""Five separate decisions, and the S0 to S5 scoring of issue 42, on invented cases. integration: mock

Some tests write `integrated` and `reproduced` into invented documents. They show which rule stops what, and no such
document leaves this file. Nothing here says anything about a real model.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evaluation"))
from decisions import (  # noqa: E402
    CONNECTOR_GATES,
    PHASES,
    Area,
    Release,
    connector_receipt,
    decide,
    eligibility,
    phase_problems,
    principal,
    qualification_report_digest,
)
from scientific import (  # noqa: E402
    PROPOSED,
    Binding,
    Case,
    Criteria,
    Result,
    Run,
    Stage,
    after_withdrawal,
    custody_problems,
    interval,
    paired,
    replay,
    review_package,
    score,
    specialist_receipt,
    split_problems,
    stability,
)

from gefi_model.canonical import canonical_bytes, digest  # noqa: E402
from gefi_model.contracts.common import EvidenceClass, FailureReason, Integration, Principal  # noqa: E402
from gefi_model.contracts.receipts import (  # noqa: E402
    CandidateBinding,
    Metric,
    QualificationReceipt,
    QualificationSubject,
    ReviewReceipt,
)
from gefi_model.science import CustodyEntry, ScientificCriteria, append, commitment  # noqa: E402
from gefi_model.science.capabilities import (  # noqa: E402
    Assessment,
    CapabilityRequest,
    CapabilityScope,
    DataBinding,
    SpecialistBinding,
    Target,
    capability_matrix,
)

NOW, END = "2026-01-02T00:00:00Z", "2026-02-01T00:00:00Z"
VALID = ("2026-01-01T00:00:00Z", END)


def person(name: str) -> Principal:
    return Principal(kind="human", id=name)


def agent(name: str) -> Principal:
    return Principal(kind="agent", id=name)


OWNER, JUDGE, REVIEWER, CUSTODIAN = agent("writer"), agent("judge"), person("reviewer"), person("custodian")
MODEL = digest("model")
CLAIM = "runway-months"
DECIDER = person("programme-owner")


def cases(n: int = 20, families: int = 10) -> tuple[Case, ...]:
    return tuple(Case(f"case-{i}", f"family-{i % families}", f"line-{i % families}", "2026-01-01") for i in range(n))


def run(stage: Stage = Stage.COMPETENCE, wrong: int = 0, **changes: Any) -> Run:
    mine = changes.pop("cases", cases())
    outcomes = ["wrong" if i < wrong else "correct" for i in range(len(mine))]
    results = tuple(Result(c.id, o, cost_microusd=1, milliseconds=2) for c, o in zip(mine, outcomes, strict=True))
    base: dict[str, Any] = {
        "stage": stage,
        "generation": 1,
        "binding": Binding(MODEL, digest("plan"), digest("data"), digest("environment"), digest("judge")),
        "cases": mine,
        "results": results,
        "evaluator": JUDGE,
        "evidence_class": EvidenceClass.REPRODUCED,
        "integration": Integration.INTEGRATED,
        "holdout": digest("holdout") if stage is Stage.COMPETENCE else None,
        "claim": CLAIM,
        "controls": ("baseline",),
    }
    return Run(**{**base, **changes})


def edit(source: Run, at: int, **changes: Any) -> Run:
    results = list(source.results)
    results[at] = dataclasses.replace(results[at], **changes)
    return dataclasses.replace(source, results=tuple(results))


def book(*runs: Run, custodian: Principal = CUSTODIAN) -> tuple[CustodyEntry, ...]:
    """The custodian registers, releases and closes one set after the other."""
    found: tuple[CustodyEntry, ...] = ()
    for source in runs:
        common = {"holdout": source.holdout, "custodian": custodian, "at": VALID[0]}
        size = {"cases": 20, "families": 10, "case_set": source.cases_digest}
        given = {"model": source.binding.model, "plan": source.binding.plan, "generation": source.generation}
        found = append(found, event="registered", **common, **size)
        found = append(found, event="released", released_to=source.evaluator, **common, **given)
        found = append(found, event="scored", run=source.digest, **common)
    return found


def record(**changes: Any) -> ScientificCriteria:
    """Invented numbers. No owner has decided any."""
    stages = [
        {
            "stage": stage.value,
            "metric": "representative_success",
            "good": 10 if stage is Stage.TOOLS else 9,
            "of": 10,
            "min_cases": 20,
            "min_families": 10,
            "case_set": run().cases_digest,
            "controls": ("baseline",),
        }
        for stage in Stage
    ]
    base: dict[str, Any] = {
        "criteria_id": "invented-1",
        "model": MODEL,
        "claim": CLAIM,
        "stages": stages,
        "custodian": CUSTODIAN,
        "decided_by": DECIDER,
        "decision": "decision-1",
        "decided_at": "2025-12-01T00:00:00Z",
        "expires_at": "2026-12-01T00:00:00Z",
    }
    # As a file arrives. In Python a list would not pass for a tuple.
    wire = {k: v.to_wire() if isinstance(v, Principal) else v for k, v in (base | changes).items()}
    return ScientificCriteria.model_validate_json(json.dumps(wire))


ALL = Criteria.of(record())


def receipt(runs: list[Run] | None = None, **changes: Any) -> QualificationReceipt:
    mine = [run(stage) for stage in Stage] if runs is None else runs
    base: dict[str, Any] = {
        "receipt_id": "specialist-1",
        "subject": digest("specialist"),
        "model": MODEL,
        "generation": 1,
        "owner": OWNER,
        "evaluator": JUDGE,
        "runs": mine,
        "book": book(*({r.holdout: r for r in mine if r.holdout}.values())),
        "replayed": {r.digest: [] for r in mine},
        "rights": {digest("data"): [], digest("corrected"): []},
        "claim": CLAIM,
        "withdrawn": [],
        "valid": VALID,
        "criteria": ALL,
    }
    return specialist_receipt(**{**base, **changes})


def codes(found: QualificationReceipt) -> set[str]:
    return {b.code for b in found.blockers}


class ScoreTest(unittest.TestCase):
    def test_counts_by_hand(self) -> None:
        found = score(edit(run(wrong=1), 5, outcome="abstained"))
        self.assertEqual((found.good, found.cases, found.families, found.rate), (18, 20, 10, 0.9))
        self.assertEqual((found.abstained, found.cost_microusd, found.milliseconds), (1, 20, 40))
        self.assertEqual((found.problems, found.failures), ((), ("case-0", "case-5")))
        self.assertIn("below_criterion", score(run(wrong=3)).problems)

    def test_interval_by_hand(self) -> None:
        # Wilson with 9 of 10: (0.9 + 0.19207 +- 1.959964 * sqrt(0.009 + 0.0096036)) / 1.38415
        self.assertEqual(interval(9, 10, 10), (0.5958, 0.9821))
        self.assertEqual(interval(18, 20, 10), interval(9, 10, 10), "twenty cases of ten families are ten")
        self.assertIsNone(interval(0, 0, 0))

    def test_how_far_a_decision_hangs_on_the_judge_and_on_single_cases(self) -> None:
        same = stability([run(wrong=1), run(wrong=1)])
        self.assertEqual((same.changed_cases, same.rates, same.margin, same.problems), ((), (0.95, 0.95), 1, ()))
        split = stability([run(wrong=2), run(wrong=3)])
        self.assertEqual((split.changed_cases, split.margin), (("case-2",), -1))
        self.assertEqual(split.problems, ("decision_depends_on_the_judgement", "judge_not_repeatable"))
        self.assertEqual(stability([run()]).problems, ("judged_once",))
        self.assertEqual(stability([run(), run(cases=cases(10))]).problems, ("other_run",))
        self.assertEqual(stability([run(Stage.PROFILE)] * 2).problems, ("sensitivity_unavailable",), "no number is set")
        self.assertEqual(stability([run(cases=())] * 2).problems, ("sensitivity_unavailable",))

    def test_nothing_measured_is_unavailable(self) -> None:
        found = score(run(cases=()))
        self.assertEqual((found.rate, found.interval, found.cost_microusd), (None, None, None))
        self.assertIn("no_representative_cases", found.problems)
        self.assertIsNone(score(edit(run(), 0, cost_microusd=None)).cost_microusd)

    def test_missing_attempts_stay_in_the_denominator(self) -> None:
        whole = run()
        found = score(dataclasses.replace(whole, results=whole.results[3:]))
        self.assertEqual((found.good, found.cases), (17, 20))
        self.assertIn("attempts_missing", found.problems)

    def test_each_mandatory_rule_blocks_alone(self) -> None:
        for change, problem in (
            ({"failed_checks": ("money",)}, "mandatory_check_failed"),
            ({"critical": ("invented_number",)}, "critical_violation"),
            ({"unauthorized_tools": 1}, "unauthorized_tool"),
        ):
            for stage in (Stage.TOOLS, Stage.COMPETENCE):
                self.assertEqual(score(edit(run(stage), 0, **change)).problems, (problem,))
        twice = dataclasses.replace(run(), results=(*run().results, run().results[0]))
        self.assertIn("case_duplicated", score(twice).problems)
        self.assertIn("case_unknown", score(edit(run(), 0, case="other")).problems)

    def test_open_thresholds_block(self) -> None:
        for stage in (Stage.PROFILE, Stage.RETRIEVAL, Stage.COMPOSITION, Stage.CHANGE):
            self.assertEqual(score(run(stage)).problems, ("criterion_not_set",))


class CustodyTest(unittest.TestCase):
    def test_splits_share_nothing(self) -> None:
        dev = [Case("a", "f1", "l1", "2025-01-01")]
        self.assertEqual(split_problems(dev, [Case("b", "f2", "l2", "2026-01-01")], "2025-06-01"), [])
        for held, problem in (
            (Case("a", "f2", "l2", "2026-01-01"), "case_in_both_splits"),
            (Case("b", "f1", "l2", "2026-01-01"), "family_in_both_splits"),
            (Case("b", "f2", "l1", "2026-01-01"), "lineage_in_both_splits"),
            (Case("b", "f2", "l2", "2025-06-01"), "held_out_case_is_older_than_the_freeze"),
        ):
            self.assertEqual(split_problems(dev, [held], "2025-06-01"), [problem])

    def test_a_holdout_is_opened_once(self) -> None:
        first, second = run(), run(generation=2)
        self.assertEqual(custody_problems(first, book(first), OWNER), [])
        self.assertEqual(custody_problems(second, book(first), OWNER), ["holdout_reused", "released_for_another_run"])
        with self.assertRaisesRegex(ValueError, "book_registered_out_of_order"):
            book(first, second)
        self.assertEqual(custody_problems(first, (), OWNER), ["custodian_has_no_record"])
        self.assertEqual(custody_problems(run(holdout=None), (), OWNER), ["holdout_not_named"])
        insider = person("writer")
        self.assertEqual(custody_problems(first, book(first, custodian=insider), OWNER), ["custodian_not_independent"])
        self.assertEqual(custody_problems(first, book(first)[:2], OWNER), ["holdout_not_scored"])
        self.assertIn("holdout_not_scored", custody_problems(first, book(first)[:1], OWNER))
        other = run(cases=cases(10))
        self.assertIn("holdout_has_other_cases", custody_problems(other, book(first), OWNER))
        elsewhere = dataclasses.replace(first, evaluator=agent("second"))
        self.assertIn("released_to_somebody_else", custody_problems(elsewhere, book(first), OWNER))

    def test_the_book_shows_every_later_change(self) -> None:
        first = run()
        whole = book(first)
        end = {
            "holdout": first.holdout,
            "custodian": CUSTODIAN,
            "at": END,
            "reason": "seen in a log",
            "by": "custodian",
        }
        for event in ("exposed", "retired"):
            closed = append(whole, event=event, **end)
            self.assertEqual(custody_problems(first, closed, OWNER), [f"holdout_{event}"])
            with self.assertRaises(ValueError):
                append(closed, event="retired", **end)
        for broken in (
            whole[1:],
            whole[::-1],
            (whole[0], whole[2]),
            (whole[0].model_copy(update={"cases": 3}), *whole[1:]),
        ):
            self.assertEqual(custody_problems(first, broken, OWNER), ["custody_book_broken"])
        with self.assertRaises(ValueError):
            append(whole, event="exposed", **{**end, "custodian": person("somebody")})
        with self.assertRaises(ValueError):
            append((), event="registered", holdout=first.holdout, custodian=CUSTODIAN, at=END, cases=1)
        with self.assertRaises(ValueError):
            append((), event="retired", **end)

    def test_a_commitment_does_not_give_the_cases_away(self) -> None:
        secret = b"0123456789abcdef0123456789abcdef"
        self.assertNotEqual(commitment(b"case", secret), commitment(b"case", secret[::-1]))
        self.assertEqual(commitment(b"case", secret), commitment(b"case", secret))
        with self.assertRaises(ValueError):
            commitment(b"case", b"short")


class ReplayTest(unittest.TestCase):
    def test_from_raw_outputs_in_both_orders(self) -> None:
        source = run(wrong=2)
        raw = {c.id: "no" if i < 2 else "yes" for i, c in enumerate(source.cases)}

        def judge(case: str, output: str) -> Result:
            return Result(case, "correct" if output == "yes" else "wrong")

        self.assertEqual(replay(source, raw, judge, REVIEWER), [])
        self.assertEqual(replay(source, raw, judge, JUDGE), ["replay_not_independent"])
        self.assertEqual(replay(source, {**raw, "case-0": "yes"}, judge, REVIEWER), ["result_not_reproduced"])
        self.assertEqual(replay(source, {"case-0": "no"}, judge, REVIEWER), ["raw_outputs_incomplete"])
        seen: list[str] = []

        def moody(case: str, _output: str) -> Result:
            seen.append(case)
            return Result(case, "wrong" if len(seen) in (1, 2, 21, 22) else "correct")

        self.assertIn("judge_depends_on_order", replay(source, raw, moody, REVIEWER))

    def test_paired(self) -> None:
        found = paired(run(wrong=5), run(wrong=1))
        self.assertEqual((found.better, found.worse, found.same, found.difference), (4, 0, 16, 0.2))
        assert found.interval is not None
        self.assertLess(found.interval[0], 0.2)
        self.assertGreater(found.interval[1], 0.2)
        self.assertEqual(paired(run(wrong=5), run(wrong=1)), found, "the same draw every time")
        other = dataclasses.replace(run().binding, plan=digest("more budget"))
        self.assertEqual(paired(run(), run(binding=other)).problems, ("other_conditions",))
        self.assertEqual(paired(run(), run(cases=cases(10))).problems, ("other_cases",))
        self.assertIsNone(paired(run(cases=cases(5, 1)), run(cases=cases(5, 1))).interval)


class SpecialistTest(unittest.TestCase):
    def test_scientific_evidence_is_consumed_for_one_exact_capability(self) -> None:
        profile = SpecialistBinding(
            tenant="fixture",
            project="example",
            purpose="analysis",
            model_id="GF-M04",
            version="fixture-v1",
            configuration=MODEL,
            product_revision="a" * 40,
        )
        scope = CapabilityScope(
            specialist=profile,
            capability="structured_chart_reading",
            market="fixture",
            horizon=None,
            question_type="read_maturity",
            data=(DataBinding(snapshot=digest("data"), rights=digest("rights")),),
            features=digest("features"),
            benchmark=digest("benchmark"),
        )
        owner_criteria = record(claim=scope.claim)
        criteria = Criteria.of(owner_criteria)
        runs = [
            run(stage, claim=scope.claim, integration=Integration.MOCK, evidence_class=EvidenceClass.DEMO)
            for stage in Stage
        ]
        custody = book(*({row.holdout: row for row in runs if row.holdout}.values()))
        replayed: dict[str, list[str]] = {row.digest: [] for row in runs}
        rights: dict[str, list[str]] = {digest("data"): []}
        found = receipt(runs, subject=scope.identity, claim=scope.claim, criteria=criteria, rights=rights)
        package = review_package(
            found,
            model=MODEL,
            claim=scope.claim,
            generation=1,
            runs=runs,
            book=custody,
            replayed=replayed,
            rights=rights,
            criteria=criteria,
            checked_at=NOW,
        )
        evidence = Assessment(
            scope=scope,
            started_at=VALID[0],
            finished_at=VALID[0],
            criteria=owner_criteria,
            package=package,
            receipt=found,
        )
        asked = CapabilityRequest(specialist=profile, targets=(Target(scope=scope),), assessments=(evidence,))
        result = capability_matrix(asked, NOW)
        row = result.rows[0]
        self.assertEqual(row.receipt, found.digest())
        self.assertEqual(row.status, "disabled")
        self.assertIn("evidence_is_not_real", row.blockers)
        self.assertNotIn("review_package_binding_changed", row.blockers)
        self.assertFalse(result.authorizes)

    def test_all_six_stages_are_needed(self) -> None:
        good = receipt()
        self.assertEqual((good.outcome, codes(good), len(good.metrics)), ("qualified", set(), 6))
        for i, stage in enumerate(Stage):
            left = [run(s) for s in Stage if s is not stage]
            self.assertEqual(codes(receipt(left)), {f"s{i}_not_run"})
        self.assertEqual(receipt([]).evidence_class, EvidenceClass.UNAVAILABLE)

    def test_what_can_never_promote(self) -> None:
        for change, code in (
            ({"integration": Integration.MOCK}, "s3_mock"),
            ({"exposed": True}, "s3_exposed"),
            ({"evaluator": OWNER}, "s3_self_evaluated"),
            ({"generation": 2}, "s3_other_generation"),
            ({"evidence_class": EvidenceClass.DEMO}, "s3_evidence_class_too_weak"),
            ({"binding": dataclasses.replace(run().binding, model=digest("other"))}, "s3_other_model"),
            ({"binding": dataclasses.replace(run().binding, data=digest("new"))}, "s3_data_rights_not_asked"),
            ({"claim": "default-risk"}, "s3_other_claim"),
            ({"controls": ()}, "s3_control_missing"),
            ({"unavailable": ("engine",)}, "s3_dependency_missing"),
        ):
            runs = [run(s) if s is not Stage.COMPETENCE else run(s, **change) for s in Stage]
            found = receipt(runs)
            self.assertEqual((found.outcome, codes(found)), ("not_qualified", {code}))
        self.assertEqual(codes(receipt(replayed={})), {f"s{i}_not_replayed" for i in range(6)})
        self.assertEqual(
            codes(receipt(criteria=dataclasses.replace(ALL, record=None))), {"criteria_not_approved_by_owner"}
        )

    def test_what_an_owner_decided_holds_only_for_that(self) -> None:
        def found(**changes: Any) -> set[str]:
            return codes(receipt(criteria=Criteria.of(record(**changes))))

        base = record().to_wire()
        self.assertEqual(found(), set())
        self.assertEqual(found(model=digest("other")), {"criteria_for_another_model"})
        self.assertEqual(found(claim="default-risk"), {"criteria_for_another_claim"})
        self.assertEqual(found(expires_at="2026-01-15T00:00:00Z"), {"receipt_outlives_its_criteria"})
        self.assertEqual(found(decided_at="2026-01-10T00:00:00Z"), {"criteria_outside_validity"})
        self.assertEqual(found(decided_by=person("Writer")), {"criteria_set_by_a_participant"})
        self.assertEqual(found(custodian=person("somebody")), {"s3_custodian_is_not_the_named_one"})
        self.assertEqual(found(stages=base["stages"][1:]), {"s0_criterion_not_set"})

        def stage(**changes: Any) -> dict[str, Any]:
            return {"stages": [*base["stages"][:3], base["stages"][3] | changes, *base["stages"][4:]]}

        self.assertEqual(found(**stage(good=1, of=1)), set(), "the run has no mistake")
        self.assertEqual(found(**stage(min_cases=21)), {"s3_too_few_cases"})
        self.assertEqual(found(**stage(min_families=11)), {"s3_too_few_families"})
        self.assertEqual(found(**stage(case_set=digest("other"))), {"s3_other_case_set"})
        self.assertEqual(found(**stage(controls=("shuffled", "baseline"))), {"s3_control_missing"})
        runs = [run(s, wrong=1 if s is Stage.COMPETENCE else 0) for s in Stage]
        for good, blocked in ((95, set()), (96, {"s3_below_criterion"})):
            changed = Criteria.of(record(**stage(good=good, of=100)))
            self.assertEqual(codes(receipt(runs, criteria=changed)), blocked, "19 of 20 is 95%")

    def test_a_criteria_document_is_strict(self) -> None:
        base = record().to_wire()
        first, tools = base["stages"][0], base["stages"][2]
        for changes in (
            {"decided_by": agent("programme-owner")},
            {"custodian": person("Programme-Owner")},
            {"stages": []},
            {"stages": [first, first]},
            {"stages": [first | {"good": 11}]},
            {"stages": [first | {"good": 0}]},
            {"stages": [first | {"good": 0.9}]},
            {"stages": [first | {"good": "9"}]},
            {"stages": [first | {"min_families": 21}]},
            {"stages": [first | {"controls": []}]},
            {"stages": [first | {"note": "x"}]},
            {"stages": [{k: v for k, v in first.items() if k != "min_cases"}]},
            {"stages": [tools | {"good": 9}]},
            {"expires_at": "2025-01-01T00:00:00Z"},
            {"approved": True},
        ):
            with self.subTest(changes), self.assertRaises(ValueError):
                record(**changes)

    def test_a_caller_who_leaves_out_rights_or_the_claim_gets_no_approval(self) -> None:
        """Session D's manifest calls the scoring in its first form, from before both were asked for."""
        runs = [run(stage) for stage in Stage]
        found = specialist_receipt(
            receipt_id="first-form",
            subject=digest("specialist"),
            model=MODEL,
            generation=1,
            owner=OWNER,
            evaluator=JUDGE,
            runs=runs,
            book=book(*({r.holdout: r for r in runs if r.holdout}.values())),
            replayed={r.digest: [] for r in runs},
            withdrawn=[],
            valid=VALID,
            criteria=ALL,
        )
        missing = {"criteria_for_another_claim", "s0_data_rights_not_asked"}
        self.assertEqual(found.outcome, "not_qualified")
        self.assertLessEqual(missing, codes(found))

    def test_rights_have_to_be_asked_and_given(self) -> None:
        self.assertEqual(codes(receipt(rights={})), {f"s{i}_data_rights_not_asked" for i in range(6)})
        denied = receipt(rights={digest("data"): ["source_revoked"]})
        self.assertEqual(codes(denied), {f"s{i}_data_rights_missing" for i in range(6)})

    def test_a_withdrawal_names_what_runs_again(self) -> None:
        runs = [run(s) for s in Stage]
        self.assertIsNone(after_withdrawal(runs, [digest("something else")]))
        plan = after_withdrawal(runs, [str(runs[3].holdout)])
        assert plan is not None
        self.assertEqual((plan.generation, plan.stages), (2, tuple(Stage)))
        self.assertEqual((plan.reasons, plan.retire), (("s3_holdout_withdrawn",), (runs[3].holdout,)))

    def test_a_reviewer_sees_what_nobody_checked(self) -> None:
        runs = [run(s, wrong=1) for s in Stage if s is not Stage.CHANGE]
        about: dict[str, Any] = {
            "runs": runs,
            "book": book(runs[3]),
            "replayed": {runs[0].digest: [], runs[1].digest: ["result_not_reproduced"]},
            "rights": {},
            "criteria": PROPOSED,
        }
        made = receipt(**about)
        package = review_package(
            made, model=MODEL, claim=CLAIM, generation=1, checked_at=NOW, helpers=[agent("helper")], **about
        )
        self.assertEqual((package.receipt, package.decision, package.criteria), (made.digest(), "open", None))
        self.assertEqual([s.replay for s in package.stages[:3]], ["reproduced", "not_reproduced", "not_run"])
        self.assertEqual((package.stages[0].good, package.stages[0].cases, package.stages[0].required), (19, 20, None))
        self.assertEqual(package.stages[0].failures, ("case-0",))
        self.assertIn("s5_change_control: not run", package.not_checked)
        self.assertIn("s3_blinded_competence: no owner set a criterion", package.not_checked)
        self.assertEqual({p.id for p in package.may_not_review}, {"writer", "judge", "custodian", "helper"})
        self.assertEqual(set(package.rights.values()), {("data_rights_not_asked",)})
        self.assertEqual(type(package).model_validate_json(json.dumps(package.to_wire())), package)

    def test_nobody_picks_the_better_of_two_runs(self) -> None:
        bad, good = run(wrong=9), run(holdout=digest("second holdout"))
        found = receipt([*(run(s) for s in Stage if s is not Stage.COMPETENCE), bad, good])
        self.assertEqual(codes(found), {"s3_several_runs", "s3_below_criterion"})
        self.assertNotIn("specialist.s3_blinded_competence", [m.name for m in found.metrics])

    def test_a_withdrawal_needs_a_fresh_generation(self) -> None:
        runs = [run(s) for s in Stage]
        for gone in (runs[2].digest, digest("data"), str(runs[3].holdout)):
            self.assertTrue(any(c.endswith("_withdrawn") for c in codes(receipt(runs, withdrawn=[gone]))), gone)
        self.assertEqual(codes(receipt(runs, generation=2)), {f"s{i}_other_generation" for i in range(6)})
        fresh = [
            run(s, generation=2, binding=dataclasses.replace(run().binding, data=digest("corrected"))) for s in Stage
        ]
        again = receipt(fresh, generation=2, book=book(runs[3]), withdrawn=[digest("data")])
        self.assertEqual(
            codes(again), {"s3_holdout_reused", "s3_released_for_another_run"}, "also the holdout has to be a new one"
        )
        fresh[3] = dataclasses.replace(fresh[3], holdout=digest("second holdout"))
        again = receipt(fresh, generation=2, book=book(runs[3], fresh[3]), withdrawn=[digest("data")])
        self.assertEqual(again.outcome, "qualified")


def other(area: Area, **changes: Any) -> QualificationReceipt:
    kind: Any = {"engineering": "workflow", "connector": "tool", "specialist": "specialist"}[area.value]
    base: dict[str, Any] = {
        "receipt_id": f"{area.value}-1",
        "subject": QualificationSubject(kind=kind, id=area.value, digest=digest(area.value)),
        "owner": OWNER,
        "evaluator": JUDGE,
        "suite_id": f"gefi.{area.value}.v1",
        "suite_digest": digest("suite"),
        "outcome": "qualified",
        "metrics": (Metric(name="m", numerator=1, denominator=1),),
        "evidence_class": EvidenceClass.REPRODUCED,
        "integration": Integration.INTEGRATED,
        "valid_from": VALID[0],
        "valid_until": END,
    }
    return QualificationReceipt(**{**base, **changes})


def review(of: QualificationReceipt, **changes: Any) -> ReviewReceipt:
    d = digest("x")
    base: dict[str, Any] = {
        "receipt_id": "review-1",
        "kind": "human",
        "candidate": CandidateBinding(
            task_digest=d, plan_digest=d, repo="example/repo", base_sha="a" * 40, patch_digest=d, test_manifest_digest=d
        ),
        "execution_receipt_digest": of.digest(),
        "proposer": OWNER,
        "reviewer": REVIEWER,
        "verdict": "approved",
        "integration": Integration.INTEGRATED,
        "reviewed_at": VALID[0],
        "expires_at": END,
    }
    return ReviewReceipt(**{**base, **changes})


NO = (FailureReason(code="not_good", message="no"),)
WHOLE = Release({a: digest(a.value) for a in Area}, {})


class DecisionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.receipts = [other(a) for a in Area]
        self.reviews = [review(r) for r in self.receipts]

    def test_ready_means_that_an_owner_may_decide(self) -> None:
        found = eligibility(WHOLE, self.receipts, self.reviews, now=NOW)
        self.assertEqual(
            (found.state, found.reasons, found.approved, found.may_claim_finance), ("ready_for_owner", (), False, True)
        )

    def test_no_area_stands_in_for_another(self) -> None:
        for area in Area:
            rest = [r for r in self.receipts if not r.suite_id.startswith(f"gefi.{area.value}.")]
            found = eligibility(WHOLE, rest, self.reviews, now=NOW)
            self.assertEqual(found.reasons, (f"{area.value}:missing:no_receipt_for_this_subject",))
            # The same content under another area's name is refused, and spoils both.
            for source in rest:
                forged = source.model_copy(update={"suite_id": f"gefi.{area.value}.v1"})
                found = eligibility(WHOLE, [*rest, forged], [*self.reviews, review(forged)], now=NOW)
                self.assertIn(f"{area.value}:refused:suite_and_subject_disagree", found.reasons)

    def test_engineering_alone_claims_no_finance(self) -> None:
        only = Release(
            {a: digest(a.value) for a in (Area.ENGINEERING, Area.CONNECTOR)}, {Area.SPECIALIST: "no financial use"}
        )
        found = eligibility(only, self.receipts[:2], self.reviews, now=NOW)
        self.assertEqual((found.state, found.may_claim_finance), ("ready_for_owner", False))
        silent = eligibility(Release(only.subjects, {}), self.receipts[:2], self.reviews, now=NOW)
        self.assertEqual(silent.reasons, ("specialist:not_declared",))
        self.assertIn(
            "nothing_to_release", eligibility(Release({}, dict.fromkeys(Area, "unused")), [], [], now=NOW).reasons
        )

    def test_only_an_independent_person_moves_it_on(self) -> None:
        mine = self.receipts[2]
        for change, reason in (
            ({"kind": "specialist", "reviewer": agent("other-agent")}, "reviewer_not_human"),
            ({"proposer": agent("somebody"), "reviewer": person("judge")}, "reviewer_not_independent"),
            ({"proposer": agent("somebody")}, "review_names_another_proposer"),
            ({"verdict": "inconclusive", "reasons": NO}, "review_inconclusive"),
            ({"integration": Integration.MOCK}, "review_of_a_mock"),
            ({"expires_at": NOW}, "review_expired"),
        ):
            found = decide(Area.SPECIALIST, digest("specialist"), [mine], [review(mine, **change)], now=NOW)
            self.assertEqual(found.state, "awaiting_review")
            self.assertIn(reason, found.reasons)
        no = decide(Area.SPECIALIST, digest("specialist"), [mine], [review(self.receipts[0])], now=NOW)
        self.assertEqual((no.state, no.reasons), ("awaiting_review", ("no_review",)))
        rejected = [review(mine), review(mine, receipt_id="review-2", verdict="rejected", reasons=NO)]
        self.assertEqual(
            decide(Area.SPECIALIST, digest("specialist"), [mine], rejected, now=NOW).state, "not_qualified"
        )

    def test_a_review_cannot_lift_a_receipt_that_did_not_qualify(self) -> None:
        for outcome in ("not_qualified", "inconclusive"):
            mine = other(Area.SPECIALIST, outcome=outcome, blockers=NO)
            found = decide(Area.SPECIALIST, digest("specialist"), [mine], [review(mine)], now=NOW)
            self.assertEqual((found.state, found.reasons), ("not_qualified", ("not_good",)))

    def test_withdrawn_expired_and_doubled_receipts(self) -> None:
        mine = self.receipts[0]
        for gone in (mine.digest(), digest("engineering"), digest("suite")):
            self.assertEqual(
                decide(Area.ENGINEERING, digest("engineering"), [mine], self.reviews, now=NOW, withdrawn=[gone]).state,
                "withdrawn",
            )
        self.assertEqual(
            decide(Area.ENGINEERING, digest("engineering"), [mine], self.reviews, now=END).state, "expired"
        )
        two = [mine, other(Area.ENGINEERING, receipt_id="second")]
        self.assertEqual(
            decide(Area.ENGINEERING, digest("engineering"), two, self.reviews, now=NOW).reasons, ("several_receipts",)
        )
        self.assertEqual(
            eligibility(WHOLE, self.receipts, self.reviews, now=NOW, withdrawn=[WHOLE.digest]).reasons,
            ("release_withdrawn",),
        )
        stray = other(
            Area.ENGINEERING,
            subject=QualificationSubject(kind="executor", id="x", digest=digest("x")),
            suite_id="other.v1",
        )
        self.assertEqual(
            eligibility(WHOLE, [*self.receipts, stray], self.reviews, now=NOW).reasons,
            ("receipt_of_no_area:engineering-1",),
        )

    def test_the_connector_report_of_today_qualifies_nothing(self) -> None:
        card = {
            "dimension": "inventory_accuracy",
            "good": 105,
            "cases": 105,
            "rate": 1.0,
            "status": "passed",
            "integration": "mock",
        }
        names = ("read_only", "development", "security", "supervised_production")
        report: dict[str, Any] = {
            "integration": "mock",
            "cards": [card],
            "gates": {n: {"state": "not_met"} for n in names},
        }
        about: dict[str, Any] = {
            "receipt_id": "c-1",
            "subject": digest("connector"),
            "project": "another",
            "criteria": "0" * 64,
            "owner": OWNER,
            "evaluator": JUDGE,
            "valid": VALID,
        }
        found = connector_receipt(report, **about)
        self.assertEqual((found.outcome, found.integration), ("not_qualified", Integration.MOCK))
        self.assertEqual(codes(found), {"mock_integration", "phases_absent"})
        live = {
            "integration": "live",
            "cards": [{**card, "integration": "live"}],
            "gates": {n: {"state": "qualified"} for n in names},
        }
        # Good single gates are not a history.
        self.assertEqual(codes(connector_receipt(live, **about)), {"phases_absent"})
        shared = json.loads((ROOT / "evaluation" / "phases.json").read_text(encoding="utf-8"))
        live["phases"] = next(c["report"] for c in shared["cases"] if c["reached"] == "bounded_autonomy")
        self.assertEqual(
            codes(connector_receipt(live, **about)),
            {
                "phases_of_another_candidate",
                "phases_of_another_project",
                "phases_of_other_criteria",
                "phases_of_another_time",
            },
        )
        about |= {"subject": live["phases"]["candidate"], **asked_for(live["phases"])}
        # A summary from a file does not establish provenance, even when it happens to match a good evaluation.
        self.assertEqual(codes(connector_receipt(live, **about)), {"report_unverified"})
        trusted = qualification_report_digest(live)
        self.assertEqual(connector_receipt(live, **about, verified_report_digest=trusted).outcome, "qualified")
        changed = {**live, "cards": [{**live["cards"][0], "cases": 1, "good": 1}]}
        self.assertEqual(codes(connector_receipt(changed, **about, verified_report_digest=trusted)), {"report_changed"})
        retyped = {**live, "cards": [{**live["cards"][0], "rate": "1.0"}]}
        self.assertEqual(codes(connector_receipt(retyped, **about, verified_report_digest=trusted)), {"report_changed"})
        # The report of another project, of other thresholds or of another time says nothing here.
        began, ends = about["valid"]
        for changes, code in (
            ({"project": "project-9"}, "phases_of_another_project"),
            ({"criteria": "9" * 64}, "phases_of_other_criteria"),
            ({"valid": ("2020-01-01T00:00:00Z", ends)}, "phases_of_another_time"),
            ({"valid": (began, "2099-01-01T00:00:00Z")}, "phases_of_another_time"),
        ):
            with self.subTest(code):
                self.assertEqual(codes(connector_receipt(live, **about | changes)), {code})
        self.assertEqual(codes(connector_receipt({**live, "cards": []}, **about)), {"nothing_measured"})
        self.assertEqual(codes(connector_receipt(live, **about, needed=())), {"gate_none"})
        failed = {**live, "cards": [{**card, "integration": "live", "good": 1, "status": "failed"}]}
        self.assertEqual(codes(connector_receipt(failed, **about)), {"card_not_passed"})
        self.assertIn("mock_integration", codes(connector_receipt({**live, "cards": [card]}, **about)))
        good = live["cards"][0]
        for name, cards in (
            ("card_unreadable", [good, {**good, "cases": 0, "good": 0}]),
            ("card_unreadable", [good, {**good, "good": 106}]),
            ("card_unreadable", [good, {**good, "good": True}]),
            ("card_unreadable", [good, "passed"]),
            ("card_twice", [good, good]),
            ("card_contradicts_itself", [{**good, "failures": ["case-7"]}]),
            ("nothing_measured", None),
        ):
            with self.subTest(name):
                self.assertEqual(codes(connector_receipt({**live, "cards": cards}, **about)), {name})


def asked_for(phases: dict[str, Any], needed: tuple[str, ...] = CONNECTOR_GATES) -> dict[str, Any]:
    """What a caller has to know for the invented cases, taken from the cases themselves."""
    ends = [p["until"] for p in phases["phases"] if p["gate"] in needed and p["complete"]]
    end = min(ends, default="2030-01-01T00:00:00Z")
    return {"project": phases["project"], "criteria": phases["criteria"], "valid": (phases["asked"], end)}


class PhasesTest(unittest.TestCase):
    """The cases that `phases.test.ts` makes. Both languages have to give the same answers."""

    shared: dict[str, Any] = json.loads((ROOT / "evaluation" / "phases.json").read_text(encoding="utf-8"))

    def test_names_and_digests_are_the_same_in_both_languages(self) -> None:
        for row in self.shared["principals"]:
            self.assertEqual(principal(row["id"]), row["canonical"], repr(row["id"]))
        for row in self.shared["records"]:
            body = row["body"]
            ordered = sorted(body["evidence"], key=canonical_bytes)
            self.assertEqual(digest({**body, "evidence": ordered}), row["digest"])

    def test_a_receipt_needs_every_phase_up_to_the_one_it_is_for(self) -> None:
        for case in self.shared["cases"]:
            done = PHASES[: PHASES.index(case["reached"]) + 1] if case["reached"] else ()
            candidate = case["report"]["candidate"]
            with self.subTest(case["name"]):
                expected = {f"phase_{name}" for name in CONNECTOR_GATES if name not in done}
                self.assertEqual(set(phase_problems(case["report"], candidate, **asked_for(case["report"]))), expected)

    def test_a_report_that_was_edited_is_seen(self) -> None:
        whole = self.shared["cases"][0]["report"]
        candidate, about = whole["candidate"], asked_for(whole)

        def edited(at: int, **changes: Any) -> dict[str, Any]:
            rows = [dict(r) for r in whole["phases"]]
            rows[at] |= changes
            return {**whole, "phases": rows}

        self.assertEqual(phase_problems(whole, candidate, **about), [])
        for changes in ({"complete": False}, {"review": "none"}, {"problems": ["withdrawn"]}, {"complete": "yes"}):
            self.assertIn(
                "phases_contradict_themselves", phase_problems(edited(1, **changes), candidate, **about), changes
            )
        self.assertIn("phases_contradict_themselves", phase_problems({**whole, "reached": None}, candidate, **about))
        for bad in (
            {**whole, "authorizes": True},
            {**whole, "phases": whole["phases"][1:]},
            {**whole, "phases": [1]},
            {**whole, "contract": "x"},
        ):
            self.assertEqual(phase_problems(bad, candidate, **about), ["phases_unreadable"])
        self.assertIn(
            "phases_have_problems", phase_problems({**whole, "problems": ["unreadable_record"]}, candidate, **about)
        )
        self.assertEqual(phase_problems(None, candidate, **about), ["phases_absent"])


if __name__ == "__main__":
    unittest.main()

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
)
from scientific import (  # noqa: E402
    PROPOSED,
    Binding,
    Case,
    Criteria,
    HoldoutUse,
    Result,
    Run,
    Stage,
    custody_problems,
    interval,
    paired,
    replay,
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

NOW, END = "2026-01-02T00:00:00Z", "2026-02-01T00:00:00Z"
VALID = ("2026-01-01T00:00:00Z", END)


def person(name: str) -> Principal:
    return Principal(kind="human", id=name)


def agent(name: str) -> Principal:
    return Principal(kind="agent", id=name)


OWNER, JUDGE, REVIEWER, CUSTODIAN = agent("writer"), agent("judge"), person("reviewer"), person("custodian")
MODEL = digest("model")
ALL = Criteria(dict.fromkeys(Stage, 0.9), person("programme-owner"), "decision-1")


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
    }
    return Run(**{**base, **changes})


def edit(source: Run, at: int, **changes: Any) -> Run:
    results = list(source.results)
    results[at] = dataclasses.replace(results[at], **changes)
    return dataclasses.replace(source, results=tuple(results))


def used(source: Run, custodian: Principal = CUSTODIAN) -> HoldoutUse:
    return HoldoutUse(str(source.holdout), custodian, source.generation, source.binding.model, source.digest)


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
        "book": [used(r) for r in mine if r.holdout],
        "replayed": {r.digest: [] for r in mine},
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
        self.assertFalse(PROPOSED.approved)
        self.assertFalse(dataclasses.replace(ALL, decided_by=agent("writer")).approved)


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
        self.assertEqual(custody_problems(first, [used(first)], OWNER), [])
        self.assertEqual(custody_problems(second, [used(first), used(second)], OWNER), ["holdout_reused"])
        self.assertEqual(custody_problems(first, [], OWNER), ["custodian_has_no_record"])
        self.assertEqual(custody_problems(run(holdout=None), [], OWNER), ["holdout_not_named"])
        for insider in (OWNER, JUDGE):
            self.assertEqual(custody_problems(first, [used(first, insider)], OWNER), ["custodian_not_independent"])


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
        ):
            runs = [run(s) if s is not Stage.COMPETENCE else run(s, **change) for s in Stage]
            found = receipt(runs)
            self.assertEqual((found.outcome, codes(found)), ("not_qualified", {code}))
        self.assertEqual(codes(receipt(replayed={})), {f"s{i}_not_replayed" for i in range(6)})
        self.assertEqual(
            codes(receipt(criteria=dataclasses.replace(ALL, decided_by=None))), {"criteria_not_approved_by_owner"}
        )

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
        book = [used(runs[3]), used(fresh[3])]
        again = receipt(fresh, generation=2, book=book, withdrawn=[digest("data")])
        self.assertEqual(codes(again), {"s3_holdout_reused"}, "also the holdout has to be a new one")
        fresh[3] = dataclasses.replace(fresh[3], holdout=digest("second holdout"))
        again = receipt(fresh, generation=2, book=[used(runs[3]), used(fresh[3])], withdrawn=[digest("data")])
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
        self.assertEqual(codes(connector_receipt(live, **about)), {"phases_of_another_candidate"})
        about["subject"] = live["phases"]["candidate"]
        self.assertEqual(connector_receipt(live, **about).outcome, "qualified")
        self.assertEqual(codes(connector_receipt({**live, "cards": []}, **about)), {"nothing_measured"})
        self.assertEqual(codes(connector_receipt(live, **about, needed=())), {"gate_none"})
        failed = {**live, "cards": [{**card, "integration": "live", "good": 1, "status": "failed"}]}
        self.assertEqual(codes(connector_receipt(failed, **about)), {"card_not_passed"})
        self.assertIn("mock_integration", codes(connector_receipt({**live, "cards": [card]}, **about)))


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
                self.assertEqual(set(phase_problems(case["report"], candidate)), expected)

    def test_a_report_that_was_edited_is_seen(self) -> None:
        whole = self.shared["cases"][0]["report"]
        candidate = whole["candidate"]

        def edited(at: int, **changes: Any) -> dict[str, Any]:
            rows = [dict(r) for r in whole["phases"]]
            rows[at] |= changes
            return {**whole, "phases": rows}

        self.assertEqual(phase_problems(whole, candidate), [])
        for changes in ({"complete": False}, {"review": "none"}, {"problems": ["withdrawn"]}, {"complete": "yes"}):
            self.assertIn("phases_contradict_themselves", phase_problems(edited(1, **changes), candidate), changes)
        self.assertIn("phases_contradict_themselves", phase_problems({**whole, "reached": None}, candidate))
        for bad in (
            {**whole, "authorizes": True},
            {**whole, "phases": whole["phases"][1:]},
            {**whole, "phases": [1]},
            {**whole, "contract": "x"},
        ):
            self.assertEqual(phase_problems(bad, candidate), ["phases_unreadable"])
        self.assertIn("phases_have_problems", phase_problems({**whole, "problems": ["unreadable_record"]}, candidate))
        self.assertEqual(phase_problems(None, candidate), ["phases_absent"])


if __name__ == "__main__":
    unittest.main()

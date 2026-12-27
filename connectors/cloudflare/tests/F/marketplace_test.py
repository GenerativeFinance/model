"""Which version may be offered to whom, on invented versions, tenants and receipts. integration: mock

As in `decisions_test.py`, some invented documents say `integrated` to show which rule stops what. None is kept.
"""

from __future__ import annotations

import dataclasses
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decisions_test as shared
from decisions import Area, Release
from marketplace import Approval, Licence, Marketplace, PastRun, Snapshot, Version
from scientific import PROPOSED, Stage

from gefi_model.canonical import digest
from gefi_model.contracts.common import EvidenceClass, FailureReason, Integration
from gefi_model.contracts.receipts import Metric, QualificationReceipt
from gefi_model.errors import GefiModelError

NOW, END = shared.NOW, shared.END
VALID = shared.VALID
KEY, OTHER = ("runway", "1.0.0"), ("runway", "1.1.0")
BOARD = shared.person("release-board")
NORTH, SOUTH, USE = "north", "south", "cash_planning"


def fine(tenant: str, model_id: str, version: str, purpose: str, now: str) -> list[str]:
    return []


def parts(key: tuple[str, str]) -> Release:
    return Release({a: digest([*key, a.value]) for a in Area}, {})


def receipts(key: tuple[str, str], **changes: Any) -> tuple[QualificationReceipt, ...]:
    release = parts(key)
    found = []
    for area in Area:
        made = shared.other(area)
        subject = made.subject.model_copy(update={"digest": release.subjects[area]})
        body = made.model_dump() | {"subject": subject, "receipt_id": f"{area.value}-{key[1]}"}
        found.append(QualificationReceipt(**(body | (changes if area is Area.SPECIALIST else {}))))
    return tuple(found)


def snapshot(keys: tuple[tuple[str, str], ...] = (KEY,), **changes: Any) -> Snapshot:
    made = changes.pop("receipts", tuple(r for k in keys for r in receipts(k)))
    approvals = [Approval("release", parts(k).digest, BOARD, *VALID) for k in keys]
    approvals += [Approval("thresholds", d, BOARD, *VALID) for d in sorted({r.suite_digest for r in made})]
    base: dict[str, Any] = {
        "versions": tuple(Version(*k, parts(k), frozenset({USE}), shared.OWNER) for k in keys),
        "licences": tuple(Licence(NORTH, *k, USE, *VALID) for k in keys),
        "receipts": made,
        "reviews": tuple(shared.review(r) for r in made),
        "approvals": tuple(approvals),
        "catalogue_dates": (),
    }
    return Snapshot(**{**base, **changes})


def market(state: Snapshot | None = None, catalogue: Any = fine) -> Marketplace:
    return Marketplace(state or snapshot(), catalogue)


def problems(state: Snapshot, now: str = NOW, **named: Any) -> tuple[str, ...]:
    return market(state, **named).standing(NORTH, KEY, USE, now).problems


def edited(state: Snapshot, **changes: Any) -> Snapshot:
    return snapshot(versions=(dataclasses.replace(state.versions[0], **changes),))


class MarketplaceTest(unittest.TestCase):
    def refused(self, code: str, action: Callable[..., Any], *arguments: Any, **named: Any) -> None:
        with self.assertRaises(GefiModelError) as caught:
            action(*arguments, **named)
        self.assertEqual(caught.exception.code, code)

    def test_a_complete_version_is_offered_with_five_separate_answers(self) -> None:
        shop = market()
        (found,) = shop.discover(NORTH, USE, NOW)
        self.assertEqual(found.problems, ())
        self.assertEqual((found.engineering, found.connector, found.financial_validity), ("supported",) * 3)
        self.assertEqual((found.independent_review, found.release), ("approved", "authorized"))
        self.assertEqual(found.actions, ("read_evidence", "request_supervised_run"))

    def test_an_empty_registry_offers_nothing(self) -> None:
        self.assertEqual(market(Snapshot(versions=())).discover(NORTH, USE, NOW), ())

    def test_every_open_point_keeps_a_version_out(self) -> None:
        good = snapshot()
        specialist = good.receipts[-1]
        rest = good.receipts[:-1]
        reviews = good.reviews[:-1]
        blocked = (FailureReason(code="holdout_missing", message="no"),)
        weak = receipts(KEY, outcome="inconclusive", blockers=blocked)
        mock = {"integration": Integration.MOCK, "evidence_class": EvidenceClass.SYNTHETIC_BENCHMARK}
        mocked = receipts(KEY, outcome="inconclusive", blockers=blocked, **mock)
        own = shared.review(specialist, reviewer=shared.person("JUDGE"))
        by_agent = Approval("release", parts(KEY).digest, shared.agent("board"), *VALID)
        by_owner = Approval("release", parts(KEY).digest, shared.person("Writer"), *VALID)
        thresholds = tuple(a for a in good.approvals if a.kind == "thresholds")
        released = tuple(a for a in good.approvals if a.kind == "release")
        late = Licence(NORTH, *KEY, USE, "2025-01-01T00:00:00Z", NOW)
        cases: list[tuple[str, Snapshot]] = [
            ("version_withdrawn", edited(good, lifecycle="withdrawn")),
            ("version_suspended", edited(good, lifecycle="suspended")),
            ("version_superseded", edited(good, lifecycle="superseded", successor="1.1.0")),
            ("purpose_not_declared", edited(good, purposes=frozenset({"research"}))),
            ("licence_expired", snapshot(licences=(late,))),
            ("licence_withdrawn", snapshot(licences=(dataclasses.replace(good.licences[0], withdrawn=True),))),
            ("specialist_missing_no_receipt_for_this_subject", snapshot(receipts=rest)),
            ("specialist_not_qualified_holdout_missing", snapshot(receipts=weak)),
            ("specialist_evidence_is_mock", snapshot(receipts=mocked)),
            ("specialist_benchmark_exposed", snapshot(exposed=frozenset({specialist.suite_digest}))),
            ("specialist_withdrawn_evidence_withdrawn", snapshot(withdrawn=frozenset({specialist.digest()}))),
            ("specialist_awaiting_review_no_review", snapshot(reviews=reviews)),
            ("specialist_awaiting_review_reviewer_not_independent", snapshot(reviews=(*reviews, own))),
            ("independent_review_open", snapshot(reviews=())),
            ("thresholds_not_approved", snapshot(approvals=released)),
            ("release_not_authorized", snapshot(approvals=thresholds)),
            ("release_not_authorized", snapshot(approvals=(*thresholds, by_agent))),
            ("release_not_authorized", snapshot(approvals=(*thresholds, by_owner))),
            ("release_withdrawn", snapshot(withdrawn=frozenset({parts(KEY).digest}))),
        ]
        for code, state in cases:
            with self.subTest(code):
                self.assertIn(code, problems(state))
                shop = market(state)
                self.assertEqual(shop.discover(NORTH, USE, NOW), ())
                found = shop.standing(NORTH, KEY, USE, NOW)
                self.assertEqual((found.label, found.actions), ("not available", ("read_reasons", "appeal")))
                self.refused("capability_denied", shop.admit, NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run")

    def test_good_tool_use_is_not_financial_validity(self) -> None:
        release = Release(
            {a: digest([*KEY, a.value]) for a in Area if a is not Area.SPECIALIST}, {Area.SPECIALIST: "x"}
        )
        state = snapshot()
        version = dataclasses.replace(state.versions[0], release=release)
        approvals = (*state.approvals, Approval("release", release.digest, BOARD, *VALID))
        found = market(snapshot(versions=(version,), approvals=approvals)).standing(NORTH, KEY, USE, NOW)
        self.assertEqual(found.problems, ("specialist_not_named",))
        self.assertEqual((found.engineering, found.financial_validity), ("supported", "not_used"))

    def test_the_scoring_of_s0_to_s5_reaches_the_shelf_only_with_approved_thresholds(self) -> None:
        subject = parts(KEY).subjects[Area.SPECIALIST]
        runs = [shared.run(stage) for stage in Stage]
        for criteria, open_points in ((PROPOSED, True), (shared.ALL, False)):
            made = shared.receipt(runs, subject=subject, criteria=criteria)
            found = problems(snapshot(receipts=(*receipts(KEY)[:-1], made)))
            self.assertEqual(any(p.startswith("specialist_not_qualified") for p in found), open_points, found)

    def test_the_catalogue_is_asked_and_its_silence_counts(self) -> None:
        self.assertEqual(problems(snapshot(), catalogue=None), ("catalogue_unavailable",))
        asked = []

        def expired(*question: str) -> list[str]:
            asked.append(question)
            return ["consent_expired"]

        self.assertEqual(problems(snapshot(), catalogue=expired), ("catalogue_consent_expired",))
        self.assertEqual(asked, [(NORTH, *KEY, USE, NOW)])

    def test_another_tenant_cannot_tell_an_unlicensed_version_from_none(self) -> None:
        shop = market()
        real = shop.standing(SOUTH, KEY, USE, NOW)
        invented = shop.standing(SOUTH, ("invented", "9"), USE, NOW)
        self.assertEqual(real.problems, invented.problems)
        self.assertEqual(
            real.to_json() | {"model_id": "", "version": ""}, invented.to_json() | {"model_id": "", "version": ""}
        )
        self.assertEqual(shop.discover(SOUTH, USE, NOW), ())
        self.assertEqual(
            shop.standing(NORTH, KEY, "trading", NOW).problems, real.problems, "a licence names its purpose"
        )

    def test_one_version_says_nothing_about_the_next(self) -> None:
        state = snapshot((KEY, OTHER), receipts=receipts(KEY))
        shop = market(state)
        self.assertEqual([s.version for s in shop.discover(NORTH, USE, NOW)], [KEY[1]])
        self.assertIn("specialist_missing_no_receipt_for_this_subject", shop.standing(NORTH, OTHER, USE, NOW).problems)

    def test_a_kept_answer_ends_with_its_dates_and_with_new_knowledge(self) -> None:
        shop = market()
        self.assertEqual(len(shop.discover(NORTH, USE, NOW)), 1)
        self.assertEqual(shop.discover(NORTH, USE, END), (), "everything ends here, and no snapshot said so")
        shown = shop.revision
        gone = frozenset({snapshot().receipts[-1].digest()})
        shop.discover(NORTH, USE, NOW)
        shop.publish(snapshot(withdrawn=gone))
        self.assertEqual(shop.discover(NORTH, USE, NOW), ())
        self.refused("conflict", shop.admit, NORTH, KEY, USE, NOW, shown=shown, run_id="run-1")

    def test_a_past_run_keeps_its_labels_and_starts_nothing_new(self) -> None:
        shop = market()
        first = shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1")
        specialist = snapshot().receipts[-1].digest()
        shop.publish(snapshot(withdrawn=frozenset({specialist})))
        self.assertEqual(shop.admit(NORTH, KEY, USE, NOW, shown="any", run_id="run-1"), first, "a retry is one run")
        self.refused("conflict", shop.admit, SOUTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1")
        self.refused("capability_denied", shop.admit, NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-2")
        ((kept, since),) = shop.history(NORTH)
        self.assertEqual((kept, kept.labels), (first, ("available for supervised use",)))
        self.assertEqual(since, (f"withdrawn_since:{specialist}",))
        self.assertEqual(shop.history(SOUTH), ())

    def test_a_changed_record_is_refused(self) -> None:
        shop = market()
        first = shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1")
        forged = PastRun(**{**first.__dict__, "labels": ("approved for live use",)})
        self.refused("identity_mismatch", Marketplace, snapshot(), fine, [forged])
        resealed = dataclasses.replace(forged, record=forged.seal())
        self.refused("conflict", shop.keep, resealed)
        self.assertEqual(Marketplace(snapshot(), fine, [first]).history(NORTH), ((first, ()),))

    def test_a_comparison_needs_the_same_cases(self) -> None:
        both = (KEY, OTHER)
        same = market(snapshot(both)).compare(NORTH, KEY, OTHER, USE, NOW)
        self.assertTrue(same.comparable)
        self.assertTrue(all(a == b for a, b in same.metrics.values()))
        elsewhere = receipts(OTHER, suite_digest=digest("other cases"))
        fewer = receipts(OTHER, metrics=(Metric(name="m", numerator=2, denominator=2),))
        for made, code in ((elsewhere, "evaluated_on_different_cases"), (fewer, "different_numbers_of_cases")):
            state = snapshot(both, receipts=(*receipts(KEY), *made))
            self.assertIn(code, market(state).compare(NORTH, KEY, OTHER, USE, NOW).missing)
        alone = market(snapshot(both, receipts=receipts(KEY))).compare(NORTH, KEY, OTHER, USE, NOW)
        self.assertEqual((alone.comparable, alone.missing), (False, ("second_not_eligible",)))

    def test_order_does_not_matter_and_400_versions_are_fast(self) -> None:
        keys = tuple((f"model-{i}", "1.0.0") for i in range(400))
        state = snapshot(keys)
        turned = {
            f.name: tuple(reversed(getattr(state, f.name)))
            for f in dataclasses.fields(state)
            if isinstance(getattr(state, f.name), tuple)
        }
        self.assertEqual(dataclasses.replace(state, **turned).revision, state.revision)
        shop, took = market(state), []
        for step in (
            lambda: None,
            lambda: None,
            lambda: shop.publish(dataclasses.replace(state, versions=state.versions[1:])),
        ):
            step()
            begin = time.perf_counter()
            found = shop.discover(NORTH, USE, NOW)
            took.append(time.perf_counter() - begin)
        self.assertEqual(len(found), 399)
        print("cold, warm, after a change (ms):", *(round(t * 1000, 2) for t in took))
        self.assertLess(max(took), 20)
        self.assertLess(took[1], took[0])


if __name__ == "__main__":
    unittest.main()

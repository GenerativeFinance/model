"""Which version may be offered to whom, on invented versions, tenants and receipts. integration: mock

As in `decisions_test.py`, some invented documents say `integrated` to show which rule stops what. None is kept.
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decisions_test as shared
from decisions import Area, Release
from marketplace import Approval, Licence, Marketplace, PastRun, RunBook, Snapshot, Version
from scientific import PROPOSED, Stage

from gefi_model.canonical import digest
from gefi_model.contracts.common import EvidenceClass, FailureReason, Integration
from gefi_model.contracts.receipts import Metric, QualificationReceipt
from gefi_model.errors import GefiModelError
from gefi_model.science.capabilities import CapabilityRequest, SpecialistBinding

NOW, END = shared.NOW, shared.END
VALID = shared.VALID
KEY, OTHER = ("runway", "1.0.0"), ("runway", "1.1.0")
BOARD = shared.person("release-board")
NORTH, SOUTH, USE = "north", "south", "cash_planning"


class Shelf:
    """A catalogue whose answers a test can change, without telling the marketplace."""

    def __init__(self, *problems: str) -> None:
        self.found = list(problems)
        self.gone: set[tuple[str, str, str]] = set()
        self.asked: list[tuple[str, ...]] = []
        self.number = 0
        self.dates: tuple[str, ...] = ()
        self.broken = False
        self.during: Callable[[], None] = lambda: None

    def problems(self, *question: str) -> list[str]:
        self.asked.append(question)
        before = [*self.found, *(["source_revoked"] if question[:3] in self.gone else [])]
        self.during()
        return before

    def revision(self) -> str:
        if self.broken:
            raise OSError("the store is away")
        return str(self.number)

    def changes(self) -> tuple[str, ...]:
        return self.dates

    def revoke(self, tenant: str, key: tuple[str, str]) -> None:
        self.gone.add((tenant, *key))
        self.number += 1


def parts(key: tuple[str, str]) -> Release:
    return Release({a: digest([*key, a.value]) for a in Area}, {})


def offer(key: tuple[str, str]) -> str:
    return Version(*key, parts(key), frozenset({USE}), shared.OWNER).offer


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
    versions = changes.get("versions") or tuple(Version(*k, parts(k), frozenset({USE}), shared.OWNER) for k in keys)
    approvals = [Approval("release", v.offer, BOARD, *VALID) for v in versions]
    approvals += [Approval("thresholds", d, BOARD, *VALID) for d in sorted({r.suite_digest for r in made})]
    base: dict[str, Any] = {
        "versions": versions,
        "licences": tuple(Licence(NORTH, *k, USE, *VALID) for k in keys),
        "receipts": made,
        "reviews": tuple(shared.review(r) for r in made),
        "approvals": tuple(approvals),
    }
    return Snapshot(**{**base, **changes})


def market(state: Snapshot | None = None, catalogue: Any = "fine") -> Marketplace:
    return Marketplace(state or snapshot(), Shelf() if catalogue == "fine" else catalogue)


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
        by_agent = Approval("release", offer(KEY), shared.agent("board"), *VALID)
        by_owner = Approval("release", offer(KEY), shared.person("Writer"), *VALID)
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

    def test_an_approval_does_not_cover_another_purpose_name_or_owner(self) -> None:
        """The configurations are the same in each case, and so is every receipt."""
        good = snapshot()
        self.assertEqual(problems(good), ())
        changes: tuple[dict[str, Any], ...] = (
            {"purposes": frozenset({USE, "credit_decision"})},
            {"model_id": "credit-scoring"},
            {"version": "9.0.0"},
            {"owner": shared.person("another-owner")},
        )
        for change in changes:
            with self.subTest(change):
                version = dataclasses.replace(good.versions[0], **change)
                licence = dataclasses.replace(good.licences[0], model_id=version.model_id, version=version.version)
                state = dataclasses.replace(good, versions=(version,), licences=(licence,))
                found = market(state).standing(NORTH, version.key, USE, NOW)
                self.assertIn("release_not_authorized", found.problems)

    def test_good_tool_use_is_not_financial_validity(self) -> None:
        release = Release(
            {a: digest([*KEY, a.value]) for a in Area if a is not Area.SPECIALIST}, {Area.SPECIALIST: "x"}
        )
        state = snapshot()
        version = dataclasses.replace(state.versions[0], release=release)
        approvals = (*state.approvals, Approval("release", version.offer, BOARD, *VALID))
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
        expired = Shelf("consent_expired")
        self.assertEqual(problems(snapshot(), catalogue=expired), ("catalogue_consent_expired",))
        self.assertEqual(expired.asked, [(NORTH, *KEY, USE, NOW)])

    def two_tenants(self) -> tuple[Marketplace, Shelf]:
        shelf = Shelf()
        licences = tuple(Licence(t, *KEY, USE, *VALID) for t in (NORTH, SOUTH))
        return market(snapshot(licences=licences), shelf), shelf

    def test_a_right_that_ends_takes_a_warm_listing_away(self) -> None:
        shop, shelf = self.two_tenants()
        shown = shop.revision
        for tenant in (NORTH, SOUTH):
            self.assertEqual(len(shop.discover(tenant, USE, NOW)), 1)
        first = shop.admit(NORTH, KEY, USE, NOW, shown=shown, run_id="run-1")
        self.assertTrue(first.may_begin)
        shelf.revoke(NORTH, KEY)
        self.assertEqual(shop.discover(NORTH, USE, NOW), ())
        self.assertEqual(shop.standing(NORTH, KEY, USE, NOW).problems, ("catalogue_source_revoked",))
        self.assertEqual(shop.compare(NORTH, KEY, KEY, USE, NOW).missing, ("first_not_eligible", "second_not_eligible"))
        self.refused("conflict", shop.admit, NORTH, KEY, USE, NOW, shown=shown, run_id="run-2")
        self.refused("capability_denied", shop.admit, NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-2")
        again = shop.admit(NORTH, KEY, USE, NOW, shown=shown, run_id="run-1")
        self.assertEqual((again.run, again.repeated, again.may_begin), (first.run, True, False))
        self.assertEqual(len(shop.discover(SOUTH, USE, NOW)), 1, "the other tenant's right did not end")
        # After the refusal a screen looks again and uses the revision that it finds there.
        (seen,) = shop.discover(SOUTH, USE, NOW)
        self.assertTrue(shop.admit(SOUTH, KEY, USE, NOW, shown=seen.revision, run_id="run-3").may_begin)

    def test_rights_change_after_the_cold_snapshot_withholds_the_listing(self) -> None:
        shop, shelf = self.two_tenants()
        settled = shop._settled

        def late(answer: Callable[[], Any]) -> Any:
            found = settled(answer)
            shelf.revoke(NORTH, KEY)
            return found

        with patch.object(shop, "_settled", side_effect=late):
            self.assertEqual(shop.look(NORTH, USE, NOW), ((), False))
        self.assertEqual(len(shop.discover(SOUTH, USE, NOW)), 1)

    def test_capability_matrix_rechecks_the_marketplace_and_hides_other_tenants(self) -> None:
        shop, shelf = self.two_tenants()
        profile = SpecialistBinding(
            tenant=NORTH,
            project="synthetic",
            purpose=USE,
            model_id=KEY[0],
            version=KEY[1],
            configuration=parts(KEY).subjects[Area.SPECIALIST],
            product_revision="a" * 40,
        )
        asked = CapabilityRequest(specialist=profile, targets=())
        self.assertIsNone(shop.capabilities(SOUTH, USE, NOW, asked))
        self.assertIsNone(shop.capabilities(NORTH, "forecasting", NOW, asked))
        matrix = shop.capabilities(NORTH, USE, NOW, asked)
        self.assertIsNotNone(matrix)
        self.assertEqual({row.blockers for row in matrix.rows}, {("scope_not_requested",)})
        shelf.revoke(NORTH, KEY)
        renewed = shop.capabilities(NORTH, USE, NOW, asked)
        self.assertIsNotNone(renewed)
        self.assertTrue(all("marketplace_not_eligible" in row.blockers for row in renewed.rows))
        self.assertFalse(renewed.authorizes)

    def test_a_catalogue_that_cannot_be_read_offers_nothing(self) -> None:
        shop, shelf = self.two_tenants()
        shown = shop.revision
        self.assertEqual(len(shop.discover(NORTH, USE, NOW)), 1)
        shelf.broken = True
        self.assertEqual(shop.discover(NORTH, USE, NOW), ())
        self.assertEqual(shop.standing(NORTH, KEY, USE, NOW).problems, ("catalogue_unavailable",))
        self.refused("conflict", shop.admit, NORTH, KEY, USE, NOW, shown=shown, run_id="run")
        self.refused("capability_denied", shop.admit, NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run")
        shelf.broken = False
        self.assertEqual(len(shop.discover(NORTH, USE, NOW)), 1)

    def test_a_change_during_the_answer_is_noticed(self) -> None:
        shop, shelf = self.two_tenants()

        def once() -> None:
            shelf.during = lambda: None
            shelf.revoke(NORTH, KEY)

        shelf.during = once
        self.assertEqual(shop.discover(NORTH, USE, NOW), ())
        shop, shelf = self.two_tenants()
        shown, shelf.during = shop.revision, lambda: shelf.revoke(NORTH, KEY)
        self.refused("capability_denied", shop.admit, NORTH, KEY, USE, NOW, shown=shown, run_id="run")
        self.assertEqual(shop.discover(NORTH, USE, NOW), ())
        self.assertEqual(shop.compare(NORTH, KEY, KEY, USE, NOW).missing, ("catalogue_keeps_changing",))
        self.assertEqual(shop.history(NORTH), ())

    def test_a_catalogue_date_ends_a_kept_list_at_that_very_moment(self) -> None:
        shop, shelf = self.two_tenants()
        shelf.dates = ("2026-01-02T00:00:00Z", "2026-02-01T00:00:00Z")
        first = "2026-01-15T00:00:00Z"
        shop.discover(NORTH, USE, first)
        asked = len(shelf.asked)
        shop.discover(NORTH, USE, "2026-01-31T23:59:59Z")
        self.assertEqual(len(shelf.asked), asked, "nothing could have changed")
        shop.discover(NORTH, USE, "2026-02-01T00:00:00Z")
        self.assertGreater(len(shelf.asked), asked)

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
        first = shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1").run
        specialist = snapshot().receipts[-1].digest()
        shop.publish(snapshot(withdrawn=frozenset({specialist})))
        again = shop.admit(NORTH, KEY, USE, NOW, shown="any", run_id="run-1")
        self.assertEqual((again.run, again.may_begin), (first, False), "a retry is one run, and its evidence is gone")
        self.refused("capability_denied", shop.admit, SOUTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1")
        self.refused("capability_denied", shop.admit, NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-2")
        ((kept, since),) = shop.history(NORTH)
        self.assertEqual((kept, kept.labels), (first, ("available for supervised use",)))
        self.assertEqual(since, (f"withdrawn_since:{specialist}",))
        self.assertEqual(shop.history(SOUTH), ())

    def test_a_run_begins_once_for_all_programs_and_after_a_restart(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "runs.sqlite3"
            answers: list[bool] = []
            start = threading.Barrier(8)

            def program() -> None:
                shop = Marketplace(snapshot(), Shelf(), book=RunBook(file))
                start.wait()
                answers.append(shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1").may_begin)

            programs = [threading.Thread(target=program) for _ in range(8)]
            for one in programs:
                one.start()
            for one in programs:
                one.join()
            self.assertEqual(sorted(answers), [False] * 7 + [True])
            later = Marketplace(snapshot(), Shelf(), book=RunBook(file))
            again = later.admit(NORTH, KEY, USE, NOW, shown=later.revision, run_id="run-1")
            self.assertEqual((again.repeated, again.may_begin, again.problems), (True, False, ()))
            self.assertEqual(len(later.history(NORTH)), 1)

    def test_a_run_id_belongs_to_its_tenant(self) -> None:
        shop, _ = self.two_tenants()
        runs = [shop.admit(t, KEY, USE, NOW, shown=shop.revision, run_id="run-1") for t in (NORTH, SOUTH)]
        self.assertEqual([r.may_begin for r in runs], [True, True])
        self.assertEqual([len(shop.history(t)) for t in (NORTH, SOUTH)], [1, 1])

    def test_a_version_that_was_released_again_does_not_continue_an_old_run(self) -> None:
        shop = market()
        shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1")
        subjects = {**parts(KEY).subjects, Area.ENGINEERING: digest("another configuration")}
        version = dataclasses.replace(
            snapshot().versions[0], release=dataclasses.replace(parts(KEY), subjects=subjects)
        )
        shop.publish(snapshot(versions=(version,)))
        self.assertIn("release_changed", shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1").problems)

    def test_a_changed_record_is_refused(self) -> None:
        shop = market()
        first = shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run-1").run
        forged = PastRun(**{**first.__dict__, "labels": ("approved for live use",)})
        self.refused("identity_mismatch", Marketplace, snapshot(), Shelf(), [forged])
        resealed = dataclasses.replace(forged, record=forged.seal())
        self.refused("conflict", shop.keep, resealed)
        self.assertEqual(Marketplace(snapshot(), Shelf(), [first]).history(NORTH), ((first, ()),))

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

    def test_the_same_receipt_twice_changes_nothing_and_two_receipts_are_refused(self) -> None:
        both, once = (KEY, OTHER), (*receipts(KEY), *receipts(OTHER))
        plain = market(snapshot(both)).compare(NORTH, KEY, OTHER, USE, NOW)
        shop = market(snapshot(both, receipts=(*once, *receipts(KEY))))
        self.assertEqual(shop.compare(NORTH, KEY, OTHER, USE, NOW), plain)
        run = shop.admit(NORTH, KEY, USE, NOW, shown=shop.revision, run_id="run").run
        self.assertEqual(len(run.evidence), len(set(run.evidence)))
        other = receipts(KEY, metrics=(Metric(name="m", numerator=1, denominator=9),))[-1]
        shop = market(snapshot(both, receipts=(*once, other)))
        self.assertEqual(shop.compare(NORTH, KEY, OTHER, USE, NOW).missing, ("first_not_eligible",))
        self.assertIn("specialist_refused_several_receipts", shop.standing(NORTH, KEY, USE, NOW).problems)

    def test_an_old_record_without_a_revision_keeps_its_seal(self) -> None:
        old = PastRun("run-0", NORTH, *KEY, USE, "release", ("label",), ("receipt",), NOW)
        seal = digest(["run-0", NORTH, *KEY, USE, "release", ["label"], ["receipt"], NOW])
        self.assertEqual(old.seal(), seal)
        shop = Marketplace(snapshot(), Shelf(), [dataclasses.replace(old, record=seal)])
        self.assertEqual(shop.history(NORTH)[0][0].record, seal)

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
        self.assertLess(max(took), 5)
        self.assertLess(took[1], took[0])


if __name__ == "__main__":
    unittest.main()

"""The documents that the product reads, made from invented versions. integration: mock

`python -B shelf_test.py --write` makes `evaluation/product/examples.json` anew. A test compares it otherwise.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import marketplace_test as base
from decisions import Area
from marketplace_test import KEY, NORTH, NOW, OTHER, SOUTH, USE, Shelf
from shelf import AppealDecision, Description, ProductShelf

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, Principal
from gefi_model.errors import GefiModelError
from gefi_model.marketplace import (
    Admission,
    Appeal,
    AppealView,
    Comparison,
    DatasetField,
    DatasetNeed,
    DatasetOffer,
    Listing,
    RunRequest,
    explain,
    fit,
)
from gefi_model.marketplace import Shelf as ShelfDocument

EXAMPLES = Path(__file__).resolve().parents[2] / "evaluation" / "product" / "examples.json"
NEED = DatasetNeed(
    need_id="cash",
    contract="gefi.cash-observations.v1",
    fields=(DatasetField(name="balance", type="number", unit="EUR cents"),),
    point_in_time=True,
    max_age_days=31,
)
SNAPSHOT = DatasetOffer(
    snapshot_id="snap-1",
    snapshot_digest=digest("snapshot"),
    as_of="2025-12-20T00:00:00Z",
    fields=NEED.fields,
    dated=True,
    quality_accepted=True,
    use_permitted=True,
)
ABOUT = Description(
    "Cash runway",
    ("How many months of cash are left?",),
    ("Invented example. It has never been evaluated on real companies.",),
    (NEED,),
    ("Supervised use in one project",),
)


def product(catalogue: Shelf | None = None, real: bool = True, **changes: Any) -> ProductShelf:
    """`real` writes `integrated` into invented documents, to show what the rules let through. None is kept."""
    keys = changes.pop("keys", (KEY,))
    serves = changes.pop("serves", lambda configuration: True)
    market = base.market(base.snapshot(keys, **changes), catalogue or Shelf())
    return ProductShelf(
        market, dict.fromkeys(keys, ABOUT), Integration.INTEGRATED if real else Integration.MOCK, serves
    )


def ask(shop: ProductShelf, **changes: Any) -> RunRequest:
    body: dict[str, Any] = {
        "run_id": "run-1",
        "project_id": "project-1",
        "model_id": KEY[0],
        "version": KEY[1],
        "purpose": USE,
        "shown_revision": shop.revision,
        "datasets": {"cash": SNAPSHOT},
        "requested_by": Principal(kind="human", id="analyst"),
    }
    return RunRequest(**(body | changes))


def dispute(shop: ProductShelf, **changes: Any) -> Appeal:
    body: dict[str, Any] = {
        "appeal_id": "appeal-1", "project_id": "project-1", "model_id": KEY[0], "version": KEY[1], "purpose": USE,
        "shown_revision": shop.revision, "about": ("version_suspended",),
        "statement_digest": digest("what the person wrote"), "filed_by": Principal(kind="human", id="analyst"),
    }  # fmt: skip
    return Appeal(**(body | changes))


def suspended(**changes: Any) -> ProductShelf:
    return product(versions=(dataclasses.replace(base.snapshot().versions[0], lifecycle="suspended"),), **changes)


def codes(found: Any) -> list[str]:
    return [x.code for x in found.explanations]


class ProductShelfTest(unittest.TestCase):
    def test_a_complete_version_can_be_asked_for_and_starts_nothing(self) -> None:
        shop = product()
        (shown,) = shop.shelf(NORTH, "project-1", USE, NOW).listings
        self.assertEqual((shown.availability, shown.explanations), ("available", ()))
        found = shop.request(NORTH, ask(shop, shown_revision=shown.revision), NOW)
        self.assertEqual((found.state, found.executed, found.repeated), ("awaiting_person", False, False))
        again = shop.request(NORTH, ask(shop), NOW)
        self.assertEqual((again.state, again.repeated, again.record), ("awaiting_person", True, found.record))

    def test_mock_parts_make_nothing_available(self) -> None:
        shop = product(real=False)
        self.assertEqual(shop.shelf(NORTH, "project-1", USE, NOW).state, "empty")
        shown = shop.listing(NORTH, KEY, USE, NOW)
        assert shown is not None
        self.assertEqual((shown.availability, codes(shown)), ("unavailable", ["integration_is_mock"]))
        self.assertEqual(codes(shop.request(NORTH, ask(shop), NOW)), ["integration_is_mock"])
        self.assertEqual(shop.market.history(NORTH), ())
        self.assertFalse(shop.comparison(NORTH, KEY, KEY, USE, NOW).comparable)
        with self.assertRaisesRegex(ValueError, "not available"):
            Listing(**(shown.model_dump() | {"availability": "available", "explanations": (),
                                             "actions": ("request_supervised_run",)}))  # fmt: skip

    def test_empty_and_unavailable_are_two_answers(self) -> None:
        broken = Shelf()
        shop = product(broken)
        broken.broken = True
        self.assertEqual(shop.shelf(NORTH, "project-1", USE, NOW).state, "unavailable")
        self.assertEqual(shop.shelf(SOUTH, "project-1", USE, NOW).state, "unavailable")
        self.assertEqual(product().shelf(SOUTH, "project-1", USE, NOW).state, "empty")

    def test_another_tenant_gets_no_document_at_all(self) -> None:
        shop = product()
        self.assertIsNone(shop.listing(SOUTH, KEY, USE, NOW))
        self.assertIsNone(shop.listing(SOUTH, ("invented", "9"), USE, NOW))
        self.assertEqual(codes(shop.request(SOUTH, ask(shop), NOW)), ["unknown_version_or_no_licence"])

    def test_a_right_that_ends_reaches_every_document(self) -> None:
        shelf = Shelf()
        shop = product(shelf)
        early = ask(shop)
        first = shop.request(NORTH, early, NOW)
        shelf.revoke(NORTH, KEY)
        self.assertEqual(shop.shelf(NORTH, "project-1", USE, NOW).state, "empty")
        shown = shop.listing(NORTH, KEY, USE, NOW)
        assert shown is not None
        self.assertEqual((shown.actions, codes(shown)), (("read_reasons", "appeal"), ["catalogue_source_revoked"]))
        again = shop.request(NORTH, early, NOW)
        self.assertEqual((again.state, again.repeated, again.record), ("refused", True, first.record))
        self.assertEqual(codes(shop.request(NORTH, ask(shop, run_id="run-2"), NOW)), ["catalogue_source_revoked"])

    def test_a_changed_restriction_makes_the_screen_old(self) -> None:
        shop = product()
        early = ask(shop)
        described = {KEY: dataclasses.replace(ABOUT, restrictions=("Not for payments",))}
        now = dataclasses.replace(shop, descriptions=described)
        self.assertEqual(codes(now.request(NORTH, early, NOW)), ["listing_changed"])
        shown = now.listing(NORTH, KEY, USE, NOW)
        assert shown is not None
        self.assertEqual(shown.revision, now.revision)
        self.assertEqual(now.request(NORTH, ask(now), NOW).state, "awaiting_person")

    def test_an_old_screen_is_told_to_look_again(self) -> None:
        shop = product()
        found = shop.request(NORTH, ask(shop, shown_revision="0" * 64), NOW)
        self.assertEqual((found.look_again, codes(found)), (True, ["listing_changed"]))
        shop.request(NORTH, ask(shop), NOW)
        other = shop.request(NORTH, ask(shop, purpose="trading"), NOW)
        self.assertEqual(codes(other), ["unknown_version_or_no_licence"])

    def test_a_dataset_fits_only_as_it_is(self) -> None:
        def problems(**changes: Any) -> list[str]:
            return [x.code for x in fit(NEED, SNAPSHOT.model_copy(update=changes), NOW).problems]

        field = NEED.fields[0]
        self.assertEqual(problems(), [])
        cases: dict[str, dict[str, Any]] = {
            "dataset_field_missing": {"fields": (field.model_copy(update={"name": "cash"}),)},
            "dataset_field_type": {"fields": (field.model_copy(update={"type": "string"}),)},
            "dataset_field_unit": {"fields": (field.model_copy(update={"unit": "EUR"}),)},
            "dataset_not_dated": {"dated": False},
            "dataset_too_old": {"as_of": "2025-10-01T00:00:00Z"},
            "dataset_from_the_future": {"as_of": "2027-01-01T00:00:00Z"},
            "dataset_quality_open": {"quality_accepted": False},
            "dataset_use_denied": {"use_permitted": False},
            "dataset_use_unknown": {"use_permitted": None},
        }
        for code, change in cases.items():
            with self.subTest(code):
                self.assertEqual(problems(**change), [code])
                shop = product()
                asked = ask(shop, datasets={"cash": SNAPSHOT.model_copy(update=change)})
                self.assertEqual(codes(shop.request(NORTH, asked, NOW)), [code])
                self.assertEqual(shop.market.history(NORTH), ())
        shop = product()
        self.assertEqual(codes(shop.request(NORTH, ask(shop, datasets={}), NOW)), ["dataset_missing"])
        more = {"cash": SNAPSHOT, "extra": SNAPSHOT}
        self.assertEqual(codes(shop.request(NORTH, ask(shop, datasets=more), NOW)), ["dataset_not_needed"])

    def test_a_version_that_gave_no_answer_is_not_left_out_in_silence(self) -> None:
        class Partial(Shelf):
            def problems(self, *question: str) -> list[str]:
                if self.lost and question[2] == OTHER[1]:
                    raise OSError("one page is missing")
                return super().problems(*question)

            lost = True

        shelf = Partial()
        shop = product(shelf, keys=(KEY, OTHER))
        found = shop.shelf(NORTH, "project-1", USE, NOW)
        self.assertEqual((found.state, len(found.listings), found.complete), ("listed", 1, False))
        shelf.lost = False
        found = shop.shelf(NORTH, "project-1", USE, NOW)
        self.assertEqual((len(found.listings), found.complete), (2, True), "an incomplete list was kept")
        shelf.lost = True
        alone = product(shelf, keys=(OTHER,)).shelf(NORTH, "project-1", USE, NOW)
        self.assertEqual((alone.state, alone.complete), ("unavailable", False), "it looked empty")

    def test_a_run_id_stands_for_one_request(self) -> None:
        shop = product()
        first = shop.request(NORTH, ask(shop), NOW)
        self.assertEqual(first.state, "awaiting_person")
        other = SNAPSHOT.model_copy(update={"snapshot_digest": digest("another")})
        for change in (
            {"datasets": {"cash": other}},
            {"project_id": "project-2"},
            {"requested_by": Principal(kind="human", id="colleague")},
        ):
            found = shop.request(NORTH, ask(shop, **change), NOW)
            self.assertEqual((codes(found), found.record), (["run_id_reused"], None))
        self.assertEqual(shop.request(NORTH, ask(shop), NOW).record, first.record)
        self.assertEqual(len(shop.market.history(NORTH)), 1)

    def test_only_a_configuration_that_a_runtime_serves_is_available(self) -> None:
        def away(configuration: str) -> bool:
            raise OSError("no answer")

        served = base.parts(KEY).subjects[Area.SPECIALIST]
        cases: list[tuple[Any, list[str]]] = [
            (lambda d: d == served, []), (lambda d: False, ["runtime_lacks_this_version"]),
            (away, ["runtime_unavailable"]), (None, ["runtime_not_connected"]),
        ]  # fmt: skip
        for serves, wanted in cases:
            shown = product(serves=serves).listing(NORTH, KEY, USE, NOW)
            assert shown is not None
            self.assertEqual(codes(shown), wanted)

    def test_a_warm_list_ends_with_the_licence_and_with_the_evaluation(self) -> None:
        shop = product()
        self.assertEqual(shop.shelf(NORTH, "project-1", USE, NOW).state, "listed")
        self.assertEqual(shop.shelf(NORTH, "project-1", USE, base.END).state, "empty")
        shown = shop.listing(NORTH, KEY, USE, NOW)
        assert shown is not None
        assert shown.evaluation is not None
        for change in (
            {"asked_at": shown.licence.valid_until},
            {"evaluation": shown.evaluation.model_copy(update={"valid_until": NOW})},
            {"licence": shown.licence.model_copy(update={"purpose": "trading"})},
        ):
            with self.assertRaises(ValueError):
                Listing(**(shown.model_dump() | change))

    def test_an_appeal_is_kept_once_and_opens_nothing(self) -> None:
        shop = suspended()
        first = shop.appeal(NORTH, dispute(shop), NOW)
        assert first is not None
        assert first.record is not None
        self.assertEqual((first.state, first.changes_eligibility), ("received", False))
        again = shop.appeal(NORTH, dispute(shop), NOW)
        assert again is not None
        self.assertEqual((again.record, again.repeated), (first.record, True))
        for change, code in (
            ({"about": ("licence_expired",)}, "appeal_id_reused"),
            ({"appeal_id": "appeal-2", "about": ("licence_expired",)}, "appeal_point_not_open"),
            ({"appeal_id": "appeal-2", "shown_revision": "0" * 64}, "listing_changed"),
        ):
            refused = shop.appeal(NORTH, dispute(shop, **change), NOW)
            assert refused is not None
            self.assertEqual((refused.state, codes(refused), refused.record), ("refused", [code], None))
        self.assertIsNone(shop.appeal(SOUTH, dispute(shop, appeal_id="appeal-3"), NOW))
        self.assertIsNone(shop.appealed(SOUTH, "appeal-1", NOW))
        for who in ("analyst", "WRITER"):
            with self.assertRaises(GefiModelError):
                shop.decided(AppealDecision(first.record, "upheld", Principal(kind="human", id=who), NOW))
        decision = AppealDecision(first.record, "upheld", Principal(kind="human", id="ombudsperson"), NOW)
        shop.decided(decision)
        shop.decided(decision)
        with self.assertRaises(GefiModelError):
            shop.decided(dataclasses.replace(decision, outcome="rejected"))
        shown = shop.appealed(NORTH, "appeal-1", NOW)
        assert shown is not None
        self.assertEqual((shown.state, codes(shown)), ("upheld", []))
        self.assertEqual([x.code for x in shown.still_open], ["version_suspended"])
        self.assertEqual(shop.shelf(NORTH, "project-1", USE, NOW).state, "empty", "an appeal opened a version")
        shop.market.publish(base.snapshot())
        shown = shop.appealed(NORTH, "appeal-1", NOW)
        assert shown is not None
        self.assertEqual((shown.still_open, shown.look_again), ((), True))

    def test_a_withdrawn_version_says_so_and_names_the_next(self) -> None:
        state = base.snapshot()
        version = dataclasses.replace(state.versions[0], lifecycle="withdrawn", successor="1.1.0")
        shown = product(versions=(version,)).listing(NORTH, KEY, USE, NOW)
        assert shown is not None
        self.assertEqual((shown.availability, shown.successor), ("withdrawn", "1.1.0"))

    def test_every_reason_of_the_marketplace_has_words(self) -> None:
        found = set()
        for state in (
            base.snapshot(receipts=()),
            base.snapshot(reviews=(), approvals=()),
            base.edited(base.snapshot(), lifecycle="suspended", purposes=frozenset({"other"})),
            base.snapshot(withdrawn=frozenset(r.digest() for r in base.receipts(KEY))),
        ):
            found |= set(base.problems(state))
        self.assertGreater(len(found), 12)
        for code in found:
            self.assertNotIn("no description yet", explain(code).text, code)
        self.assertEqual(explain("something_new").resolved_by, "platform")

    def test_a_comparison_shows_both_numbers(self) -> None:
        found = product(keys=(KEY, OTHER)).comparison(NORTH, KEY, OTHER, USE, NOW)
        self.assertTrue(found.comparable)
        self.assertTrue(all(a.denominator and b.denominator for a, b in found.metrics.values()))

    def test_the_contracts_agree_with_the_cases_for_consumers(self) -> None:
        """`conformance.test.ts` runs the same file through the example for the product."""
        contracts = {c.CONTRACT: c for c in (ShelfDocument, Listing, Admission, Comparison, AppealView)}
        cases = json.loads(EXAMPLES.with_name("conformance.json").read_text(encoding="utf-8"))["cases"]
        kept = json.loads(EXAMPLES.read_text(encoding="utf-8"))
        self.assertGreater(len(cases), 30)
        for case in cases:
            body = json.loads(json.dumps(kept[case["example"]]))
            contract = contracts[body["contract"]]
            for key, value in case["patch"].items():
                if key.endswith("+"):
                    body[key[:-1]] += value
                elif key == "complete" and value is None:
                    del body[key]
                else:
                    body[key] = value
            with self.subTest(case["name"]):
                try:
                    contract.model_validate_json(json.dumps(body))
                    valid = True
                except ValueError:
                    valid = False
                self.assertEqual(valid, case["valid"])

    def test_the_examples_are_what_the_code_makes(self) -> None:
        self.assertEqual(json.loads(EXAMPLES.read_text(encoding="utf-8")), examples())


def examples() -> dict[str, Any]:
    """Only documents that an honest mock can give. So none of them shows an available version."""
    empty, broken = product(real=False), Shelf()
    away = product(broken, real=False)
    broken.broken = True
    state = base.snapshot()
    gone = dataclasses.replace(state.versions[0], lifecycle="withdrawn", successor="1.1.0")
    known = tuple(r for r in state.receipts if r.subject.kind != Area.SPECIALIST.value)
    bare = product(real=False, receipts=known)
    chosen = {"cash": SNAPSHOT.model_copy(update={"dated": False})}
    halted = suspended(real=False)

    def wire(found: Any) -> Any:
        return found.to_wire()

    return {
        "note": "Invented. integration: mock. Made by tests/F/shelf_test.py --write",
        "shelf_empty": wire(empty.shelf(NORTH, "project-1", USE, NOW)),
        "shelf_unavailable": wire(away.shelf(NORTH, "project-1", USE, NOW)),
        "listing_unavailable": wire(bare.listing(NORTH, KEY, USE, NOW, chosen)),
        "listing_withdrawn": wire(product(real=False, versions=(gone,), receipts=known).listing(NORTH, KEY, USE, NOW)),
        "run_request": wire(ask(empty)),
        "admission_refused": wire(empty.request(NORTH, ask(empty), NOW)),
        "admission_look_again": wire(product().request(NORTH, ask(empty, shown_revision="0" * 64), NOW)),
        "appeal": wire(dispute(halted)),
        "appeal_received": wire(halted.appeal(NORTH, dispute(halted), NOW)),
        "comparison_refused": wire(empty.comparison(NORTH, KEY, OTHER, USE, NOW)),
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        EXAMPLES.write_text(json.dumps(examples(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    else:
        unittest.main()

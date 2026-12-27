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
from shelf import Description, ProductShelf

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration, Principal
from gefi_model.marketplace import DatasetField, DatasetNeed, DatasetOffer, Listing, RunRequest, explain, fit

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
    market = base.market(base.snapshot(keys, **changes), catalogue or Shelf())
    return ProductShelf(market, dict.fromkeys(keys, ABOUT), Integration.INTEGRATED if real else Integration.MOCK)


def ask(shop: ProductShelf, **changes: Any) -> RunRequest:
    body: dict[str, Any] = {
        "run_id": "run-1",
        "project_id": "project-1",
        "model_id": KEY[0],
        "version": KEY[1],
        "purpose": USE,
        "shown_revision": shop.market.revision,
        "datasets": {"cash": SNAPSHOT},
        "requested_by": Principal(kind="human", id="analyst"),
    }
    return RunRequest(**(body | changes))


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
        "comparison_refused": wire(empty.comparison(NORTH, KEY, OTHER, USE, NOW)),
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        EXAMPLES.write_text(json.dumps(examples(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    else:
        unittest.main()

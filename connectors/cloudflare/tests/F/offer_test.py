"""The marketplace over Session E's real catalogue, research store and datasets. Every record is invented.

Skipped, not passed, until `gefi_model.knowledge.offer` is in this tree. integration: mock
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import marketplace_test as shelf
from marketplace import Licence, Marketplace, Snapshot, Version

from gefi_model.errors import GefiModelError

READY = importlib.util.find_spec("gefi_model.knowledge.offer") is not None
TENANT, MODEL, VERSION, USE = ("tenant-a", "SYN-1", "v1", "credit_review")
ASK = (TENANT, (MODEL, VERSION), USE)
NOW, SOON = "2026-01-20T00:00:00Z", "2026-02-01T00:00:00Z"


@unittest.skipUnless(READY, "not_run: session E's knowledge/offer.py is not in this tree")
class RealCatalogue(unittest.TestCase):
    def setUp(self) -> None:
        # Session E's own helpers build the stores, so that this file repeats none of its rules.
        support: Any = importlib.import_module("knowledge.test_offer")
        self.desk = support.desk.__wrapped__() if hasattr(support.desk, "__wrapped__") else None
        if self.desk is None:
            self.skipTest("not_run: the helper of session E cannot be called")
        self.offer = support.offer(self.desk)

    def market(self, tenant: str = TENANT) -> Marketplace:
        window = ("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z")
        key = (MODEL, VERSION)
        made: Snapshot = shelf.snapshot(
            (key,),
            versions=(Version(*key, shelf.parts(key), frozenset({USE}), shelf.shared.OWNER),),
            licences=(Licence(tenant, *key, USE, *window),),
        )
        return Marketplace(made, self.offer)

    def test_a_version_without_objections_is_listed_until_its_data_right_ends(self) -> None:
        market = self.market()
        self.assertEqual([x.problems for x in market.discover(TENANT, USE, NOW)], [()])
        self.assertIn(SOON, self.offer.changes())
        self.desk.clock.now = SOON
        # The same object: the list that it kept must not outlive the right.
        self.assertEqual(market.discover(TENANT, USE, SOON), ())
        self.assertIn("catalogue_dataset_not_admitted", market.standing(*ASK, SOON).problems)

    def test_the_rights_of_one_tenant_say_nothing_about_another(self) -> None:
        market = self.market("tenant-b")
        self.assertEqual(market.standing("tenant-b", *ASK[1:], NOW).problems, ("catalogue_dataset_not_admitted",))
        self.assertEqual(market.discover("tenant-b", USE, NOW), ())

    def test_a_withdrawn_source_takes_the_offer_away(self) -> None:
        market = self.market()
        shown = market.revision
        self.assertEqual(len(market.discover(TENANT, USE, NOW)), 1)
        self.desk.research.revoke("source:product", actor="rights-officer", reason="withdrawn")
        # The same marketplace, and nobody published anything to it.
        self.assertNotEqual(market.revision, shown)
        with self.assertRaises(GefiModelError):
            market.admit(*ASK, NOW, shown=shown, run_id="run-1")
        self.assertIn("catalogue_source_revoked", market.standing(*ASK, NOW).problems)
        self.assertEqual(market.discover(TENANT, USE, NOW), ())


if __name__ == "__main__":
    unittest.main()

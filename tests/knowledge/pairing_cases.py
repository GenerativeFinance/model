"""Pairs that leak, pairs that nobody can prove and pairs that hold (issue #133). All data is invented.

`uv run python tests/knowledge/pairing_cases.py` writes the file that other sessions read.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parents[1]))

from knowledge_support import FakeClock, right, source, store

from gefi_model.canonical import digest, sha256_hex
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import Access, DatasetStore
from gefi_model.knowledge.lineage import DatasetMeaning, SourceFamily
from gefi_model.knowledge.pairing import Pairing
from gefi_model.knowledge.products import ProductTerms
from gefi_model.knowledge.tabular import COLUMNS, FieldRule, TableRule, TotalRule, ViewRequest

if TYPE_CHECKING:
    from knowledge.test_datasets import Desk

FILE = Path(__file__).parents[2] / "experiments/adaptation/pairing-cases.v1.json"
PURPOSE = "credit_review"
A = Access("importer", "tenant-a", frozenset({PURPOSE}))
B = Access("importer", "tenant-b", frozenset({PURPOSE}))
REVIEWER = Access("reviewer", "tenant-a", frozenset())
DAY1, DAY2 = "2025-12-31", "2026-01-16"
EARLY, INPUT_CUTOFF = "2026-01-10T00:00:00Z", "2026-01-12T00:00:00Z"
LATE, TARGET_CUTOFF, TODAY = "2026-01-20T00:00:00Z", "2026-01-25T00:00:00Z", "2026-02-01T00:00:00Z"
RIGHTS = ("storage", "index", "rag", "commercial", "training", "redistribution")
Row = tuple[str, str, str, str, str]
"""Record, entity, field, period and value."""
BANKS = ("bank-a", "bank-b")


def rows(*found: Row, known: str = "2026-01-02T00:00:00Z") -> bytes:
    out = io.StringIO()
    lines = [
        [r, e, f, p, v, "EUR", known if p == DAY1 else "2026-01-17T00:00:00Z", "reported"] for r, e, f, p, v in found
    ]
    csv.writer(out).writerows([list(COLUMNS), *lines])
    return out.getvalue().encode()


CASH: tuple[Row, ...] = (("r1", "bank-a", "cash", DAY1, "10"), ("r2", "bank-b", "cash", DAY1, "20"))


class World:
    """One input dataset `in` and one target dataset `out`, with as much lineage as a case gives them."""

    def __init__(self, path: Any = ":memory:", *, desk: Desk | None = None) -> None:
        self.clock = desk.clock if desk else FakeClock(EARLY)
        self.research = desk.research if desk else store(clock=self.clock)
        self.data = desk.data if desk else DatasetStore(path, self.research)
        self.pairs = Pairing(self.data)

    def dataset(self, name: str, *fields: str, derived: bool = False, total: bool = False, access: Access = A) -> None:
        rule = TableRule(
            contract=f"syn.{name}.v1",
            fields=tuple(FieldRule(name=f, unit="EUR") for f in fields),
            totals=(TotalRule(total=fields[0], parts=fields[1:]),) if total else (),
        )
        terms = ProductTerms(kind="research_derived", uses=("computation",), max_age_days=60, keep_days=900)
        self.data.define(
            name,
            tenant=access.tenant,
            rule=rule,
            purposes=frozenset({PURPOSE}),
            owner="writer",
            terms=terms if derived else None,
        )

    def file(
        self, dataset: str, name: str, raw: bytes, *, at: str, made_from: tuple[str, ...] = (), access: Access = A
    ) -> str:
        self.clock.now = at
        self.research.register_source(source(name, content_sha256=sha256_hex(raw)))
        for kind in RIGHTS:
            self.research.decide_right(right(kind, name))
        got = self.data.load(access, dataset, name, "r1", raw, made_from=made_from)
        self.data.decide(
            got.delivery_id, reviewer="reviewer", decision="admit", quarantine_digest=got.quarantine_digest
        )
        return got.delivery_id

    def state(self, statement: SourceFamily | DatasetMeaning) -> int:
        seq = self.data.state_lineage(A, statement)
        self.data.decide_lineage(REVIEWER, seq, "approve")
        return seq

    def family(self, name: str, family: str, origin: str = "first_hand") -> int:
        return self.state(
            SourceFamily.model_validate(
                {"subject": name, "family": family, "origin": origin, "evidence_sha256": digest([name, family])}
            )
        )

    def meaning(
        self, dataset: str, *, scheme: str = "syn-banks", entities: tuple[str, ...] = BANKS, metrics: dict[str, str]
    ) -> int:
        return self.state(
            DatasetMeaning(
                subject=dataset,
                entity_scheme=scheme,
                entities={e: e for e in entities},
                metrics=metrics,
                evidence_sha256=digest(dataset),
            )
        )

    def view(
        self, dataset: str, *fields: str, target: bool = False, periods: tuple[str, ...] = (DAY1,), **over: Any
    ) -> str:
        self.clock.now = max(self.clock.now, TODAY)
        request = {
            "role": "target" if target else "input",
            "purpose": PURPOSE,
            "cutoff": TARGET_CUTOFF if target else INPUT_CUTOFF,
            "basis": "received",
            "entities": ("bank-a", "bank-b"),
            "fields": fields,
            "periods": periods,
            "max_age_days": 60,
            **over,
        }
        return self.data.freeze(A, dataset, ViewRequest.model_validate(request), "computation")[0]


Pair = tuple[World, str, str]


def aliased(
    *found: Row,
    name: str = "cash",
    metric: str = "cash",
    family: str = "wire",
    stated: bool = True,
    scheme: str = "syn-banks",
    known: str = "2026-01-02T00:00:00Z",
    desk: Desk | None = None,
) -> Pair:
    """The input holds two cash values. The target comes later, from another source and another dataset."""
    world = World(desk=desk)
    world.dataset("in", "cash")
    world.dataset("out", name)
    world.file("in", "file-1", rows(*CASH), at=EARLY)
    world.file("out", "file-2", rows(*found, known=known), at=LATE)
    world.family("file-1", "wire")
    world.meaning("in", metrics={"cash": "cash"})
    if stated:
        world.family("file-2", family)
        world.meaning("out", scheme=scheme, metrics={name: metric})
    periods = tuple(sorted({r[3] for r in found}))
    return (
        world,
        world.view("in", "cash"),
        world.view("out", name, target=True, periods=periods, entities=tuple(sorted({r[1] for r in found}))),
    )


def renamed(name: str = "liquid") -> tuple[Row, ...]:
    return tuple((r, e, name, p, v) for r, e, _, p, v in CASH)


def total(known_parts: tuple[str, ...]) -> Pair:
    """The target is a sum. The input holds some of its parts, from another file of the same family."""
    world = World()
    values = {"assets": "30", "cash": "10", "loans": "20"}
    found = [(f"{e}-{f}", e, f, DAY1, v) for e in ("bank-a", "bank-b") for f, v in values.items()]
    for name in ("in", "out"):
        world.dataset(name, "assets", "cash", "loans", total=True)
    world.file("in", "file-1", rows(*found), at=EARLY)
    world.file("out", "file-2", rows(*found), at=LATE)
    for name, file in (("in", "file-1"), ("out", "file-2")):
        world.family(file, "wire")
        world.meaning(name, metrics={f: f for f in values})
    return world, world.view("in", *known_parts), world.view("out", "assets", target=True)


def derived(*, side: str, days: tuple[str, ...] = (DAY1,), origin: str = "derived") -> Pair:
    """Derived data stands on one side, and the observations it was made from on the other."""
    world = World()
    world.dataset("raw", "cash")
    world.dataset("made", "score", derived=True)
    world.meaning("raw", metrics={"cash": "cash"})
    world.meaning("made", metrics={"score": "score"})
    world.file("raw", "file-1", rows(*CASH), at=EARLY)
    world.family("file-1", "wire")
    later = tuple((f"n-{r}", e, f, DAY2, f"{v}1") for r, e, f, _, v in CASH)
    if DAY2 in days or side == "input":
        world.file("raw", "file-2", rows(*later), at="2026-01-18T00:00:00Z")
        world.family("file-2", "wire")
    world.clock.now = "2026-01-19T00:00:00Z"
    cut = "2026-01-11T00:00:00Z" if days == (DAY1,) else "2026-01-18T12:00:00Z"
    base = ViewRequest(
        role="input",
        purpose=PURPOSE,
        cutoff=cut,
        basis="received",
        entities=("bank-a", "bank-b"),
        fields=("cash",),
        periods=days,
        max_age_days=60,
    )
    behind = world.data.freeze(A, "raw", base, "computation")[0]
    scores = tuple((f"s-{r}", e, "score", DAY1, "7") for r, e, _, _, _ in CASH)
    world.file("made", "file-3", rows(*scores), at=LATE, made_from=(behind,))
    world.family("file-3", "house", origin)
    if side == "target":
        return world, world.view("raw", "cash"), world.view("made", "score", target=True)
    given = world.view("made", "score", cutoff="2026-01-21T00:00:00Z")
    return world, given, world.view("raw", "cash", target=True, periods=(DAY1,))


def totals(*, families: tuple[str, str] = ("wire", "wire"), field: str = "liquid") -> Pair:
    """The input knows assets = cash + bonds + loans and the loans. Together they give liquid = cash + bonds.

    Only the target's table states the totals. The two input values come in one file each.
    """
    world = World()
    rules = (
        TotalRule(total="assets", parts=("bonds", "cash", "loans")),
        TotalRule(total="liquid", parts=("bonds", "cash")),
    )
    values = {"assets": "60", "bonds": "20", "cash": "10", "liquid": "30", "loans": "30"}
    for name, stated in (("in", ()), ("out", rules)):
        rule = TableRule(
            contract=f"syn.{name}.v1", fields=tuple(FieldRule(name=f, unit="EUR") for f in values), totals=stated
        )
        world.data.define(name, tenant="tenant-a", rule=rule, purposes=frozenset({PURPOSE}), owner="writer")
        world.meaning(name, metrics={f: f for f in values})
    files = (("in", ("assets",), families[0], EARLY), ("in", ("loans",), families[1], EARLY))
    for number, (name, fields, family, at) in enumerate((*files, ("out", tuple(values), "wire", LATE)), 1):
        found = [(f"{e}-{f}", e, f, DAY1, values[f]) for e in BANKS for f in fields]
        world.file(name, f"file-{number}", rows(*found), at=at)
        world.family(f"file-{number}", family)
    return world, world.view("in", "assets", "loans"), world.view("out", field, target=True)


def newcomer() -> Pair:
    """A bank that nobody named when the meaning of the dataset was approved."""
    return aliased(("n-r3", "id-77", "cash", DAY2, "10"))


OTHER_IDS: tuple[Row, ...] = tuple((f"x-{r}", e, f, p, v) for r, e, f, p, v in CASH)
NEXT: tuple[Row, ...] = tuple((f"n-{r}", e, f, DAY2, v) for r, e, f, _, v in CASH)

# Name, how to build it, and what must come out: a refusal, or a standing with its reasons.
CASES: tuple[tuple[str, Callable[[], Pair], str, tuple[str, ...]], ...] = (
    ("identical_bytes", lambda: aliased(*CASH), "refused", ("target_in_input",)),
    ("reordered_rows", lambda: aliased(*CASH[::-1]), "refused", ("target_in_input",)),
    ("renamed_field", lambda: aliased(*renamed(), name="liquid"), "refused", ("target_in_input",)),
    ("new_record_ids", lambda: aliased(*OTHER_IDS, known="2026-01-05T00:00:00Z"), "refused", ("target_in_input",)),
    ("known_values_among_new_ones", lambda: aliased(*CASH, *NEXT), "refused", ("target_in_input",)),
    ("sum_of_known_parts", lambda: total(("cash", "loans")), "refused", ("target_derivable",)),
    ("two_totals_together", totals, "refused", ("target_derivable",)),
    ("derived_target", lambda: derived(side="target"), "refused", ("target_derivable",)),
    ("derived_input", lambda: derived(side="input"), "refused", ("target_in_input",)),
    ("nothing_stated", lambda: aliased(*NEXT, stated=False), "unverified", ("family_missing", "mapping_missing")),
    (
        "copy_under_another_family",
        lambda: aliased(*CASH, family="other"),
        "unverified",
        ("copy_not_stated",),
    ),
    (
        "copy_under_another_metric",
        lambda: aliased(*renamed(), name="liquid", metric="liquid"),
        "unverified",
        ("copy_not_stated",),
    ),
    ("other_entity_list", lambda: aliased(*NEXT, scheme="other-list"), "unverified", ("entity_scheme_differs",)),
    (
        "target_made_partly_from_input",
        lambda: derived(side="target", days=(DAY1, DAY2)),
        "unverified",
        ("target_origin_in_input",),
    ),
    (
        "derived_data_called_first_hand",
        lambda: derived(side="target", days=(DAY2,), origin="first_hand"),
        "unverified",
        ("origin_not_stated",),
    ),
    (
        "parts_from_two_families",
        lambda: totals(families=("wire", "other")),
        "unverified",
        ("derivable_across_families",),
    ),
    ("entity_that_nobody_named", newcomer, "unverified", ("entity_not_stated",)),
    ("one_unknown_part_of_two_totals", lambda: totals(field="cash"), "verified", ()),
    ("part_of_a_sum", lambda: total(("cash",)), "verified", ()),
    ("equal_values_of_independent_sources", lambda: aliased(*OTHER_IDS, family="other"), "verified", ()),
    ("later_period_of_one_family", lambda: aliased(*NEXT), "verified", ()),
    ("target_made_from_later_data", lambda: derived(side="target", days=(DAY2,)), "verified", ()),
)


def outcome(build: Callable[[], Pair]) -> tuple[str, tuple[str, ...], Any]:
    world, given, target = build()
    try:
        found = world.pairs.decide(A, given, target)
    except GefiModelError as problem:
        return "refused", (problem.code,), None
    return found.standing, found.reasons, found.model_dump(mode="json")


def render() -> str:
    cases = []
    for name, build, _, _ in CASES:
        standing, reasons, decision = outcome(build)
        cases.append(
            {
                "case": name,
                "outcome": standing,
                "reasons": list(reasons),
                "usable": standing == "verified",
                "decision": decision,
            }
        )
    body = {
        "fixture": "gefi.model.pairing-cases.v1",
        "integration": "mock",
        "note": "Invented data. A decision in this file qualifies nothing. Ask the store again before each use.",
        "cases": cases,
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    FILE.write_text(render(), encoding="utf-8")

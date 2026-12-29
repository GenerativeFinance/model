"""An input must not hold its own answer under another name (issue #133). All data is invented."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from fractions import Fraction
from typing import Any

import pytest
from knowledge.pairing_cases import (
    CASES,
    CASH,
    DAY1,
    DAY2,
    EARLY,
    FILE,
    LATE,
    NEXT,
    OTHER_IDS,
    REVIEWER,
    TODAY,
    A,
    B,
    Pair,
    World,
    aliased,
    derived,
    outcome,
    render,
    rows,
)
from knowledge_support import refuses, right
from pydantic import ValidationError

from gefi_model.canonical import digest
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.datasets import DatasetStore
from gefi_model.knowledge.lineage import DatasetMeaning, SourceFamily
from gefi_model.knowledge.pairing import PairDecision, Pairing, _solve


@pytest.mark.parametrize(("name", "build", "standing", "reasons"), CASES, ids=[c[0] for c in CASES])
def test_each_case(name: str, build: Callable[[], Pair], standing: str, reasons: tuple[str, ...]) -> None:
    assert outcome(build)[:2] == (standing, reasons)


def test_the_file_for_other_sessions_is_current() -> None:
    assert FILE.read_text(encoding="utf-8") == render()
    for case in json.loads(render())["cases"]:
        if case["decision"]:
            assert PairDecision.model_validate_json(json.dumps(case["decision"])).standing == case["outcome"]


def test_a_decision_shows_no_value_and_no_name() -> None:
    world, given, target = aliased(*NEXT)
    text = world.pairs.decide(A, given, target).canonical().decode()
    assert not [word for word in ("bank-a", "file-1", "wire", "syn-banks", '"cash"') if word in text]


def test_another_order_of_rows_and_a_fresh_store_give_the_same_decision(tmp_path: Any) -> None:
    kept = tmp_path / "pairs.db"
    made = []
    for order in (NEXT, NEXT[::-1]):
        world, given, target = aliased(*order)
        found = world.pairs.decide(A, given, target)
        # The bytes of the file differ, so the delivery does. What is decided about it must not.
        made.append((found.standing, found.input_sha256, found.target_sha256, found.compared))
    assert made[0] == made[1]
    world = World(kept)
    world.dataset("in", "cash")
    world.file("in", "file-1", rows(*CASH), at=EARLY)
    world.file("in", "file-2", rows(*NEXT), at=LATE)
    world.meaning("in", metrics={"cash": "cash"})
    for name in ("file-1", "file-2"):
        world.family(name, "wire")
    given, target = world.view("in", "cash"), world.view("in", "cash", target=True, periods=(DAY2,))
    first = world.pairs.decide(A, given, target)
    assert first.standing == "verified"
    world.data.close()
    assert Pairing(DatasetStore(kept, world.research)).decide(A, given, target) == first


def test_a_decision_ends_with_each_change_behind_it() -> None:
    def correct(world: World) -> None:
        """A correction of a target value. The vintage stays, but the decision does not know about it."""
        world.file("out", "file-3", rows(("c1", "bank-a", "cash", DAY2, "11")), at=TODAY)

    def restate(world: World) -> None:
        world.family("file-2", "wire")

    for change in (correct, restate):
        world, given, target = aliased(*NEXT)
        found = world.pairs.decide(A, given, target)
        world.pairs.confirm(A, found)
        change(world)
        refuses("pair_changed", world.pairs.confirm, A, found)
        world.pairs.confirm(A, world.pairs.decide(A, given, target))


def test_a_decision_crossing_an_expiry_is_not_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    world, given, target = aliased(*NEXT)
    expires = "2026-02-02T00:00:00Z"
    world.research.decide_right(right("commercial", "file-1", decided_at=TODAY, expires_at=expires))
    inner = world.pairs._decide

    def cross(*args: Any, **kwargs: Any) -> PairDecision:
        decision = inner(*args, **kwargs)
        world.clock.now = expires
        return decision

    monkeypatch.setattr(world.pairs, "_decide", cross)
    with pytest.raises(GefiModelError, match="permission_changed"):
        world.pairs.decide(A, given, target)


def test_a_withdrawn_statement_or_source_ends_the_pair() -> None:
    world, given, target = aliased(*NEXT)
    found = world.pairs.decide(A, given, target)
    kept = world.data.lineage("tenant-a", "source", "file-2")
    assert kept is not None
    world.data.decide_lineage(REVIEWER, kept[0], "withdraw")
    refuses("pair_changed", world.pairs.confirm, A, found)
    left = world.pairs.decide(A, given, target)
    assert left.reasons == ("family_missing",)
    refuses("pair_unverified", world.pairs.confirm, A, left)
    world.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    refuses("derivative_revoked", world.pairs.decide, A, given, target)
    refuses("derivative_revoked", world.pairs.confirm, A, found)


def test_the_withdrawal_of_an_origin_reaches_the_pair() -> None:
    world, given, target = derived(side="target", days=(DAY2,))
    found = world.pairs.decide(A, given, target)
    world.research.revoke("source:file-2", actor="rights-officer", reason="withdrawn")
    refuses("derivative_revoked", world.pairs.confirm, A, found)


def test_another_tenant_learns_nothing() -> None:
    world, given, target = aliased(*NEXT)
    found = world.pairs.decide(A, given, target)
    refuses("view_unknown", world.pairs.decide, B, given, target)
    refuses("view_unknown", world.pairs.confirm, B, found)
    family = SourceFamily(subject="file-1", family="f", origin="first_hand", evidence_sha256=digest("e"))
    refuses("source_unknown", world.data.state_lineage, B, family)
    refuses("source_unknown", world.data.state_lineage, B, family.model_copy(update={"subject": "no-such"}))
    meaning = DatasetMeaning(subject="in", entity_scheme="s", metrics={"cash": "cash"}, evidence_sha256=digest("e"))
    refuses("dataset_unknown", world.data.state_lineage, B, meaning)
    refuses(
        "lineage_unknown", world.data.decide_lineage, B.__class__("reviewer", "tenant-b", frozenset()), 1, "withdraw"
    )


def test_a_statement_needs_a_second_person_and_a_whole_mapping() -> None:
    world, given, target = aliased(*NEXT, stated=False)
    family = SourceFamily(subject="file-2", family="wire", origin="first_hand", evidence_sha256=digest("e"))
    seq = world.data.state_lineage(A, family)
    assert "family_missing" in world.pairs.decide(A, given, target).reasons
    refuses("role_not_authorized", world.data.decide_lineage, A, seq, "approve")
    world.data.decide_lineage(REVIEWER, seq, "reject")
    refuses("transition_refused", world.data.decide_lineage, REVIEWER, seq, "approve")
    partial = DatasetMeaning(subject="out", entity_scheme="s", metrics={"loans": "l"}, evidence_sha256=digest("e"))
    refuses("mapping_incomplete", world.data.state_lineage, A, partial)
    for wrong in (
        {"metrics": {"a": "x", "b": "x"}},
        {"entities": {"a": "b", "b": "c"}},
        {"entities": {"a": "c", "b": "c"}},
    ):
        with pytest.raises(ValidationError):
            DatasetMeaning.model_validate(partial.model_dump() | wrong)


def test_an_entity_with_another_name_is_found() -> None:
    world, given, _ = aliased(*NEXT)
    world.dataset("codes", "cash")
    world.file("codes", "file-9", rows(("q1", "id-77", "cash", DAY1, "10")), at=LATE)
    world.family("file-9", "wire")
    alias = DatasetMeaning(
        subject="codes",
        entity_scheme="syn-banks",
        entities={"id-77": "bank-a"},
        metrics={"cash": "cash"},
        evidence_sha256=digest("e"),
    )
    world.state(alias)
    target = world.view("codes", "cash", target=True, entities=("id-77",))
    refuses("target_in_input", world.pairs.decide, A, given, target)


def test_a_circle_of_origins_is_never_proof() -> None:
    """The interface cannot make one, because a view exists before what is made from it. A damaged file can."""
    world, given, target = derived(side="target", days=(DAY2,))
    made = world.data.view(A, target)[0].deliveries[0]
    world.data.db.execute("INSERT INTO made_from VALUES (?, ?)", (made, target))
    assert "lineage_cycle" in world.pairs.decide(A, given, target).reasons


def test_a_write_in_between_gives_a_new_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    world, given, target = aliased(*NEXT)
    real, calls = world.pairs._decide, 0

    def busy(*args: Any) -> PairDecision:
        nonlocal calls
        calls += 1
        found: PairDecision = real(*args)
        if calls <= limit:
            world.family("file-2", "wire")
        return found

    monkeypatch.setattr(world.pairs, "_decide", busy)
    limit = 1
    found = world.pairs.decide(A, given, target)
    assert calls == 2
    limit = 99
    refuses("pair_changed_meanwhile", world.pairs.decide, A, given, target)
    monkeypatch.undo()
    refuses("pair_changed", world.pairs.confirm, A, found)


def test_old_bindings_are_reported_and_not_rewritten() -> None:
    world, given, target = aliased(*CASH)
    old = digest({"input": given, "target": target, "target_vintage": "2026-01-25T00:00:00Z"})
    good, given2, target2 = aliased(*NEXT)
    old2 = digest({"input": given2, "target": target2, "target_vintage": "2026-01-25T00:00:00Z"})
    head = good.data.audit_head(), good.research.audit_head()
    (leaked,) = world.pairs.review(A, [(given, target, old)])
    assert (leaked["was"], leaked["now"], leaked["reason"]) == ("unverified", "refused", "target_in_input")
    fine, other = good.pairs.review(A, [(given2, target2, old2), (given2, target2, "0" * 64)])
    assert (fine["binding"], fine["was"], fine["now"]) == ("reproduced", "unverified", "verified")
    assert other["binding"] == "not_reproduced"
    assert (good.data.audit_head(), good.research.audit_head()) == head


def big(size: int) -> Pair:
    names = tuple(f"e{n:05}" for n in range(size))
    world = World()
    for name in ("in", "out"):
        world.dataset(name, "cash")
        world.meaning(name, entities=names, metrics={"cash": "cash"})
    old = [(f"o{n}", e, "cash", DAY1, str(n + 1)) for n, e in enumerate(names)]
    new = [(f"n{n}", e, "cash", DAY2, str(n + 1)) for n, e in enumerate(names)]
    new.sort(key=lambda row: digest(row[0]))
    world.file("in", "file-1", rows(*old), at=EARLY)
    world.file("out", "file-2", rows(*new), at=LATE)
    for name in ("file-1", "file-2"):
        world.family(name, "wire")
    return (
        world,
        world.view("in", "cash", entities=names),
        world.view("out", "cash", target=True, periods=(DAY2,), entities=names),
    )


def test_the_work_grows_with_the_rows_and_not_with_their_product() -> None:
    took = {}
    for size in (1_000, 10_000):
        world, given, target = big(size)
        start = time.perf_counter()
        found = world.pairs.decide(A, given, target)
        took[size] = time.perf_counter() - start
        assert found.standing == "verified"
        assert found.compared == {"input": size, "target": size, "lookups": 2 * size}
    print({size: round(seconds, 3) for size, seconds in took.items()})
    assert took[10_000] < 30 * took[1_000]  # Linear is 10. The rest is room for a busy machine.


def test_equal_numbers_alone_mean_nothing() -> None:
    world, given, target = aliased(*OTHER_IDS, family="other")
    world.pairs.confirm(A, world.pairs.decide(A, given, target))


def test_totals_are_solved_like_equations() -> None:
    """Compared with a rank test on random rules: what follows is what adds nothing new."""

    def rank(rows: list[list[Fraction]]) -> int:
        rows, count = [list(r) for r in rows], 0
        for column in range(len(NAMES)):
            pivot = next((r for r in rows[count:] if r[column]), None)
            if pivot is None:
                continue
            rows.remove(pivot)
            rows = [[a - b * r[column] / pivot[column] for a, b in zip(r, pivot, strict=True)] for r in rows]
            rows.insert(count, pivot)
            count += 1
        return count

    def unit(name: str) -> list[Fraction]:
        return [Fraction(n == name) for n in NAMES]

    NAMES = "abcdefg"
    chance = random.Random(7)  # noqa: S311 - repeatable test data
    followed = 0
    for _ in range(300):
        rules = set()
        for _ in range(chance.randint(1, 4)):
            total, *parts = chance.sample(NAMES, chance.randint(3, 5))
            rules.add((total, tuple(sorted(parts))))
        known = frozenset(chance.sample(NAMES, chance.randint(1, 4)))
        rows = [[Fraction((n in parts) - (n == total)) for n in NAMES] for total, parts in rules]
        rows += [unit(n) for n in known]
        expected = {n for n in NAMES if rank([*rows, unit(n)]) == rank(rows)}
        assert _solve(known, rules) == expected
        followed += len(expected) > len(known)
    assert followed > 50

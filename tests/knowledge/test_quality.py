"""Deliveries that look wrong beside their history (issues #36 and #37). All values are invented."""

from __future__ import annotations

from typing import Any

from knowledge.pairing_cases import DAY1, DAY2, EARLY, LATE, PURPOSE, REVIEWER, RIGHTS, TODAY, A, B, World, rows
from knowledge_support import refuses, right, source

from gefi_model.canonical import sha256_hex
from gefi_model.knowledge.drill import beside_history
from gefi_model.knowledge.products import standard_table
from gefi_model.knowledge.quality import HOLDS, inspect
from gefi_model.knowledge.tabular import FieldRule, Observation, TableRule, TotalRule

RULE = TableRule(contract="syn.x.v1", fields=(FieldRule(name="cash", unit="EUR"), FieldRule(name="debt", unit="EUR")))
QUARTERS = ("2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31")
NOW = "2026-06-01T00:00:00Z"


def seen(
    period: str,
    value: str | None = "100",
    *,
    name: str = "cash",
    entity: str = "e1",
    known: str = "",
    unit: str = "EUR",
) -> Observation:
    known = known or f"{period}T20:00:00Z"
    return Observation(record_id=f"{entity}-{name}-{period}-{known[:10]}", entity=entity, field=name, period=period,
                       value=value, unit=unit, known_at=known)  # fmt: skip


def codes(rows: list[Observation], past: list[Observation], **over: Any) -> dict[str, int]:
    return inspect(rows, past, over.pop("rule", RULE), received_at=NOW, **over).counts()


PAST = [seen(p, str(100 + n)) for n, p in enumerate(QUARTERS)]


def test_the_drill_says_what_is_found_and_what_is_not() -> None:
    found = beside_history(seed=3, each=10)
    assert found["not_seen"] == [
        "financial_statements:first_delivery_all_in_thousands",
        "financial_statements:other_currency_under_the_same_unit",
        "market_observations:first_delivery_all_in_thousands",
    ]
    assert found["alarm_without_defect"] == ["financial_statements:merger_forty_times_the_size"]


def test_the_scale_is_judged_against_history_first() -> None:
    assert codes([seen("2026-03-31", "0.104")], PAST) == {"scale_suspected": 1}
    assert codes([seen("2026-03-31", "900")], PAST) == {}
    # A file that is wrong throughout is still consistent with itself.
    wrong = [seen(p, str(100_000 + n)) for n, p in enumerate(("2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31"))]
    assert codes(wrong, PAST)["scale_suspected"] == 4
    assert codes(wrong, []) == {}
    # Without history, one period among the others of the same file.
    assert codes([*PAST[:3], seen(QUARTERS[3], "100000")], []) == {"scale_suspected": 1}
    # One of two fields jumps. That can happen, so it is no question of scale.
    past = [*PAST, *(seen(p, "100", name="debt") for p in QUARTERS)]
    assert codes([seen("2026-03-31", "100000"), seen("2026-03-31", "100", name="debt")], past) == {}


def test_zero_negative_and_retracted_values_are_no_jump() -> None:
    for value in ("0", "-104", None):
        assert codes([seen("2026-03-31", value)], PAST) == {}


def test_periods_follow_the_rhythm() -> None:
    assert codes([seen("2026-03-31")], PAST) == {}
    assert codes([seen("2026-06-30")], PAST) == {"period_gap": 1}
    assert codes([seen("2026-02-10")], PAST) == {"period_irregular": 1}
    assert codes([seen("2026-06-30")], PAST[:2]) == {}  # Two periods are no rhythm.


def test_what_was_there_last_time_is_expected_again() -> None:
    past = [*PAST, *(seen(p, name="debt") for p in QUARTERS), *(seen(p, entity="e2") for p in QUARTERS)]
    result = inspect([seen("2026-03-31")], past, RULE, received_at=NOW)
    assert {f.code: f.records for f in result.findings} == {"entity_missing": ("e2",), "field_missing": ("e1:debt",)}
    # A correction of an old period need not be whole.
    late = seen(QUARTERS[3], "104", known="2026-02-01T00:00:00Z")
    assert codes([late], past) == {"restated": 1}


def test_a_late_row_with_an_early_date_is_noted_and_holds_nothing() -> None:
    result = inspect([seen("2024-12-31", "99")], PAST, RULE, received_at=NOW)
    assert (result.counts(), result.digest) == ({"backfilled": 1}, None)


def test_age_and_currency() -> None:
    assert codes([seen("2025-12-31")], [], max_age_days=90) == {"delivery_stale": 1}
    assert codes([seen("2025-12-31")], [], max_age_days=200) == {}
    assert codes([seen("2025-12-31")], [], origin_units=frozenset({"USD"})) == {"currency_not_in_origin": 1}
    assert codes([seen("2025-12-31")], [], origin_units=frozenset({"EUR"})) == {}


def test_a_correction_is_checked_against_what_it_leaves_unchanged() -> None:
    rule, day = standard_table("market_observations", currency="EUR"), "2026-03-02"
    first = [seen(day, v, name=n) for n, v in (("low", "10"), ("open", "11"), ("close", "12"), ("high", "13"))]
    later = "2026-03-02T23:00:00Z"
    close, high = seen(day, "20", name="close", known=later), seen(day, "21", name="high", known=later)
    assert codes([close], first, rule=rule) == {"correction_breaks_order": 1, "restated": 1}
    assert codes([close, high], first, rule=rule) == {"restated": 2}
    assert codes([*first, close], [], rule=rule) == {"correction_breaks_order": 1}  # Both in one file.
    assert codes([seen(day, None, name="high", known=later)], first, rule=rule) == {"restated": 1}


def test_a_late_correction_is_checked_against_what_was_reported_after_it() -> None:
    """Issue #151. Each report fits, but the late loans stay in force beside newer values that do not fit them."""
    total = TotalRule(total="assets", parts=("cash", "loans"))
    fields = tuple(FieldRule(name=n, unit="EUR") for n in ("assets", "cash", "loans"))
    rule = TableRule(contract="syn.x.v1", fields=fields, totals=(total,))

    def at(day: int, **values: str) -> list[Observation]:
        return [seen("2025-12-31", v, name=n, known=f"2026-01-0{day}T00:00:00Z") for n, v in values.items()]

    past = [*at(1, assets="30", cash="10", loans="20"), *at(5, assets="40", cash="20")]
    late = at(3, assets="35", loans="25")
    assert codes(late, past, rule=rule)["correction_breaks_total"] == 2
    assert codes(at(3, assets="35", cash="15"), past, rule=rule).get("correction_breaks_total") is None
    assert codes(at(6, assets="45", loans="25"), past, rule=rule) == {"restated": 2}
    # What was already wrong is not the fault of an unrelated late row.
    wrong = [*past[:3], *at(5, assets="99")]
    assert "correction_breaks_total" not in codes(at(3, cash="10"), wrong[:3], rule=rule)
    assert codes(at(2, loans="20"), wrong, rule=rule) == {}


def test_a_currency_that_the_origin_view_did_not_take_is_no_origin() -> None:
    """Issue #151. The origin's file holds dollars and euros, and the view took only dollars."""
    world = World()
    rule = TableRule(
        contract="syn.raw.v1", fields=(FieldRule(name="cash", unit="USD"), FieldRule(name="debt", unit="EUR"))
    )
    world.data.define("raw", tenant="tenant-a", rule=rule, purposes=frozenset({PURPOSE}), owner="writer")
    world.dataset("made", "score", derived=True)
    raw = rows(("r1", "bank-a", "cash", DAY1, "10"), ("r2", "bank-a", "debt", DAY1, "10"))
    world.file("raw", "file-1", raw.replace(b"10,EUR", b"10,USD", 1), at=EARLY)
    for number, (fields, holds) in enumerate(((("cash",), {"currency_not_in_origin": 1}), (("cash", "debt"), {})), 2):
        view = world.view("raw", *fields, entities=("bank-a",))
        delivery = candidate(world, f"file-{number}", rows((f"s{number}", "bank-a", "score", DAY1, "7")),
                             dataset="made", made_from=(view,))  # fmt: skip
        assert world.data.inspect(A, delivery).counts() == holds


def test_the_order_of_the_rows_does_not_matter() -> None:
    rows_ = [seen("2026-03-31", "0.1"), seen("2026-09-30", "0.1"), seen("2026-06-30", "105")]
    assert inspect(rows_, PAST, RULE, received_at=NOW) == inspect(rows_[::-1], PAST[::-1], RULE, received_at=NOW)


def candidate(world: World, name: str, raw: bytes, dataset: str = "in", made_from: tuple[str, ...] = ()) -> str:
    world.clock.now = max(world.clock.now, LATE)
    world.research.register_source(source(name, content_sha256=sha256_hex(raw)))
    for kind in RIGHTS:
        world.research.decide_right(right(kind, name))
    return world.data.load(A, dataset, name, "r1", raw, made_from=made_from).delivery_id


def test_a_reviewer_names_the_findings_and_nothing_admitted_changes() -> None:
    world = World()
    world.dataset("in", "cash")
    first = world.file("in", "file-1", rows(("r1", "bank-a", "cash", DAY1, "10")), at=EARLY)
    kept = world.data.delivery(first)
    delivery = candidate(world, "file-2", rows(("r2", "bank-a", "cash", DAY2, "10000")))
    (item,) = world.data.waiting(A, "in")
    assert (item["findings"], item["compared_with"]) == ({"scale_suspected": 1}, 1)
    assert item["findings_digest"] == world.data.inspect(A, delivery).digest
    assert "10000" not in str(item)
    refuses("delivery_unknown", world.data.inspect, B, delivery)
    refuses("dataset_unknown", world.data.waiting, B, "in")
    admit = {"reviewer": "reviewer", "decision": "admit"}
    refuses("findings_not_acknowledged", world.data.decide, delivery, **admit)
    refuses("findings_not_acknowledged", world.data.decide, delivery, **admit, findings_digest="0" * 64)
    world.data.decide(delivery, reviewer="reviewer", decision="admit", findings_digest=item["findings_digest"])
    assert world.data.delivery(first) == kept
    values = [v.value for v in world.data.history(A, "in", ("bank-a", "cash", DAY2), "computation", PURPOSE)]
    assert values == ["10000"]  # As it was delivered.
    assert world.data.waiting(A, "in") == []
    refuses("transition_refused", world.data.inspect, A, delivery)


def test_an_acknowledgement_holds_only_for_the_history_it_was_given_for() -> None:
    world = World()
    world.dataset("in", "cash")
    world.file(
        "in", "file-1", rows(("r1", "bank-a", "cash", DAY1, "10"), ("r2", "bank-b", "cash", DAY1, "10")), at=EARLY
    )
    big = candidate(world, "file-2", rows(("n1", "bank-a", "cash", DAY2, "10000")))
    old = world.data.inspect(A, big)
    assert set(old.counts()) == {"scale_suspected", "entity_missing"}
    world.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    assert world.data.inspect(A, big).compared_with == 0
    refuses("findings_not_acknowledged", world.data.decide, big, reviewer=REVIEWER.principal, decision="admit",
            findings_digest=old.digest)  # fmt: skip
    assert world.clock.now < TODAY
    assert set(old.counts()) <= set(HOLDS)

"""Dataset admission, tenants and dated views (issues #36 and #37). All values are invented."""

from __future__ import annotations

import csv
import io
import time
import tracemalloc
from typing import Any

import pytest
from knowledge_support import FAR, FakeClock, refuses, right, source, store

from gefi_model.canonical import sha256_hex
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.catalogue import DatasetNeed
from gefi_model.knowledge.datasets import Access, DatasetStore, Receipt
from gefi_model.knowledge.pairing import Pairing
from gefi_model.knowledge.products import DataUse
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.tabular import COLUMNS, FieldRule, TableRule, TotalRule, ViewRequest, check_rows

RULE = TableRule(
    contract="syn.balance.v1",
    fields=(
        FieldRule(name="assets", unit="EUR", minimum="0"),
        FieldRule(name="cash", unit="EUR", minimum="0"),
        FieldRule(name="loans", unit="EUR", minimum="0"),
        FieldRule(name="ratio", unit="ratio", minimum="0", maximum="1"),
    ),
    totals=(TotalRule(total="assets", parts=("cash", "loans")),),
)
RECEIVED = "2026-01-10T00:00:00Z"


def cell(
    record: str,
    value: str = "10.50",
    *,
    name: str = "cash",
    period: str = "2025-12-31",
    entity: str = "bank-a",
    known: str = "2026-01-02T00:00:00Z",
    unit: str = "EUR",
    status: str = "reported",
) -> list[str]:
    return [record, entity, name, period, value, unit, known, status]


def checked(*rows: object) -> Any:
    return check_rows([list(COLUMNS), *rows], RULE, received_at=RECEIVED)


# Rows


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (cell("r1")[:-1], "width_mismatch"),
        ({}, "width_mismatch"),
        ([*cell("r1")[:4], 10.5, *cell("r1")[5:]], "cell_not_text"),
        (cell("r1", "9" * 300), "cell_too_long"),
        (cell("r1\u202e"), "control_character"),
        (cell("=1+1"), "formula_cell"),
        (cell("r1", "@SUM(A1)"), "formula_cell"),
        (cell("r 1"), "identity_invalid"),
        (cell("r1", name="secret"), "field_unknown"),
        (cell("r1", period=""), "date_missing"),
        (cell("r1", known=""), "date_missing"),
        (cell("r1", period="2025-02-30"), "date_invalid"),
        (cell("r1", period="31/12/2025"), "date_invalid"),
        (cell("r1", known="2026-01-02"), "date_invalid"),
        (cell("r1", known="2026-02-02T00:00:00Z"), "known_after_receipt"),
        (cell("r1", unit=""), "unit_missing"),
        (cell("r1", unit="USD"), "unit_unexpected"),
        (cell("r1", status="final"), "status_unknown"),
        (cell("r1", status="retracted"), "retraction_with_value"),
        (cell("r1", ""), "value_missing"),
        (cell("r1", "1,000.00"), "amount_invalid"),
        (cell("r1", "1e6"), "amount_invalid"),
        (cell("r1", "NaN"), "amount_invalid"),
        (cell("r1", "010"), "amount_invalid"),
        (cell("r1", "1.5", name="ratio", unit="ratio"), "amount_out_of_range"),
    ],
)
def test_each_bad_row_is_set_aside(row: object, reason: str) -> None:
    result = checked(cell("ok", entity="bank-b"), row)
    assert result.quarantined == ((3, reason),)
    assert [r.record_id for r in result.rows] == ["ok"]


def test_negative_amounts_are_not_mistaken_for_formulas() -> None:
    result = checked(cell("r1", "-5"))
    assert result.quarantined == ((2, "amount_out_of_range"),)


def test_repeated_records() -> None:
    assert checked(cell("r1"), cell("r1")).quarantined == ((3, "duplicate_record"),)
    assert checked(cell("r1"), cell("r1", "11")).reasons() == {"record_id_conflict": 2}
    assert checked(cell("r1"), cell("r2")).reasons() == {"possible_double_entry": 2}
    assert checked(cell("r1"), cell("r2", "11")).reasons() == {"conflicting_values": 2}


def test_totals_must_add_up_exactly() -> None:
    parts = [cell("r1", "0.1"), cell("r2", "0.2", name="loans")]
    assert not checked(*parts, cell("r3", "0.3", name="assets")).quarantined
    assert checked(*parts, cell("r3", "0.31", name="assets")).reasons() == {"total_inconsistent": 3}
    assert checked(parts[0], cell("r3", "0.3", name="assets")).reasons() == {"total_not_checkable": 1}


@pytest.mark.parametrize("table", [{}, None, "rows", 3])
def test_something_that_is_no_table_is_refused(table: object) -> None:
    refuses("rows_not_a_list", check_rows, table, RULE, received_at=RECEIVED)


def test_a_table_without_its_header_is_refused() -> None:
    refuses("columns_unexpected", check_rows, [], RULE, received_at=RECEIVED)
    refuses("columns_unexpected", check_rows, [[*COLUMNS, "label"]], RULE, received_at=RECEIVED)


# Store

A = Access("importer", "tenant-a", frozenset({"credit_review"}))
B = Access("importer", "tenant-b", frozenset({"credit_review"}))
ALL = ("storage", "index", "rag", "commercial", "training", "redistribution")


class Desk:
    def __init__(self, path: Any = ":memory:", integration: Integration = Integration.MOCK) -> None:
        self.clock = FakeClock(RECEIVED)
        self.research: ResearchStore = store(clock=self.clock)
        self.data = DatasetStore(path, self.research, integration=integration)
        for access, name in ((A, "balances"), (B, "other")):
            self.data.define(
                name, tenant=access.tenant, rule=RULE, purposes=frozenset({"credit_review"}), owner="writer"
            )

    def deliver(
        self,
        name: str,
        *rows: list[str],
        at: str | None = None,
        rights: tuple[str, ...] = ALL,
        admit: bool = True,
        access: Access = A,
        dataset: str = "balances",
        **over: Any,
    ) -> Receipt:
        if at:
            self.clock.now = at
        out = io.StringIO()
        csv.writer(out).writerows([list(COLUMNS), *rows])
        raw = out.getvalue().encode()
        self.research.register_source(source(name, content_sha256=sha256_hex(raw)))
        for kind in rights:
            self.research.decide_right(right(kind, name, **over))
        receipt = self.data.load(access, dataset, name, "r1", raw)
        if admit:
            # The reviewer of these invented rows names what was set aside and what looks wrong.
            self.data.decide(
                receipt.delivery_id,
                reviewer="reviewer",
                decision="admit",
                quarantine_digest=receipt.quarantine_digest,
                findings_digest=self.data.inspect(access, receipt.delivery_id).digest,
            )
        return receipt


def ask(**over: Any) -> ViewRequest:
    fields: dict[str, Any] = {
        "role": "input",
        "purpose": "credit_review",
        "cutoff": "2026-01-15T00:00:00Z",
        "basis": "received",
        "entities": ("bank-a",),
        "fields": ("cash",),
        "periods": ("2025-12-31",),
        "max_age_days": 60,
    }
    return ViewRequest(**{**fields, **over})


@pytest.fixture
def desk() -> Desk:
    found = Desk()
    found.deliver("file-1", cell("r1", "10"))
    found.clock.now = "2026-01-20T00:00:00Z"
    return found


def test_a_view_shows_its_evidence_and_no_value(desk: Desk) -> None:
    view_id, view = desk.data.freeze(A, "balances", ask(), "computation")
    assert view.complete
    assert (view.selected, view.missing, view.excluded) == (1, 0, {})
    assert [r.value for r in desk.data.open(A, view_id)] == ["10"]
    assert '"10"' not in view.canonical().decode()
    assert desk.data.freeze(A, "balances", ask(), "computation")[0] == view_id
    desk.data.verify_audit()


def test_later_deliveries_never_change_a_received_view(desk: Desk) -> None:
    """Future-data mutation: a later correction, a late row and a retraction arrive after the freeze."""
    view_id, view = desk.data.freeze(A, "balances", ask(), "computation")
    # The correction claims that it was known before the cutoff.
    desk.deliver("file-2", cell("r2", "99", known="2026-01-03T00:00:00Z"))
    assert desk.data.replay(A, view_id) == "reproduced"
    assert [r.value for r in desk.data.open(A, view_id)] == ["10"]
    desk.clock.now = "2026-02-01T00:00:00Z"
    _, later = desk.data.freeze(A, "balances", ask(cutoff="2026-01-25T00:00:00Z"), "computation")
    assert later.view_sha256 != view.view_sha256
    assert later.superseded == 1


def test_a_published_view_is_a_reconstruction_and_says_when_it_changed(desk: Desk) -> None:
    view_id, _ = desk.data.freeze(A, "balances", ask(basis="published"), "computation")
    desk.deliver("file-2", cell("r2", "99", known="2026-01-03T00:00:00Z"))
    assert desk.data.replay(A, view_id) == "changed"


def test_the_order_of_deliveries_does_not_matter() -> None:
    rows = {"file-1": cell("r1", "10"), "file-2": cell("r2", "11", known="2026-01-05T00:00:00Z")}
    seen = set()
    for order in (["file-1", "file-2"], ["file-2", "file-1"]):
        desk = Desk()
        for name in order:
            desk.deliver(name, rows[name])
        desk.clock.now = "2026-01-20T00:00:00Z"
        seen.add(desk.data.freeze(A, "balances", ask(), "computation")[1].digest())
    assert len(seen) == 1


def test_an_admission_after_the_cutoff_does_not_count() -> None:
    desk = Desk()
    receipt = desk.deliver("file-1", cell("r1"), admit=False)
    desk.clock.now = "2026-01-16T00:00:00Z"
    desk.data.decide(receipt.delivery_id, reviewer="reviewer", decision="admit")
    desk.clock.now = "2026-01-20T00:00:00Z"
    refuses("nothing_to_freeze", desk.data.freeze, A, "balances", ask(), "computation")


def test_a_retracted_missing_or_old_value_blocks_use(desk: Desk) -> None:
    desk.deliver("file-2", cell("r2", "", known="2026-01-12T00:00:00Z", status="retracted"))
    desk.clock.now = "2026-02-20T00:00:00Z"
    late = "2026-02-01T00:00:00Z"
    for over, problem in (
        ({"cutoff": late}, "evidence_stale"),
        ({"periods": ("2025-12-31", "2026-01-05")}, "evidence_missing"),
        ({"max_age_days": 10}, "evidence_stale"),
    ):
        view_id, view = desk.data.freeze(A, "balances", ask(**over), "computation")
        assert not view.complete
        refuses(problem, desk.data.open, A, view_id)
    _, view = desk.data.freeze(A, "balances", ask(cutoff=late), "computation")
    assert (view.retracted, view.missing, view.selected) == (1, 0, 0)
    holiday = ask(periods=("2025-12-31", "2026-01-05"), closed=("2026-01-05",))
    assert desk.data.freeze(A, "balances", holiday, "computation")[1].complete


def test_two_deliveries_that_disagree_give_no_value() -> None:
    desk = Desk()
    desk.deliver("file-1", cell("r1", "10"))
    desk.deliver("file-2", cell("r2", "12"))
    desk.clock.now = "2026-01-20T00:00:00Z"
    view_id, view = desk.data.freeze(A, "balances", ask(), "computation")
    assert view.excluded == {"conflicting_deliveries": 1}
    assert "evidence_missing" in desk.data.problems(A, view_id)


def test_a_cutoff_must_be_past(desk: Desk) -> None:
    refuses("cutoff_not_in_past", desk.data.freeze, A, "balances", ask(cutoff=desk.clock.now), "computation")


def test_another_tenant_learns_nothing(desk: Desk) -> None:
    view_id, _ = desk.data.freeze(A, "balances", ask(), "computation")
    for name in ("balances", "no-such-dataset"):
        refuses("dataset_unknown", desk.data.freeze, B, name, ask(), "computation")
        refuses("dataset_unknown", desk.data.load, B, name, "file-1", "r1", b"")
    for call in (desk.data.open, desk.data.replay, desk.data.problems, desk.data.view):
        refuses("view_unknown", call, B, view_id)
    own = desk.deliver("file-b", cell("r9", "77"), access=B, dataset="other")
    assert own.delivery_id not in desk.data.permitted(A, "balances", "computation", "credit_review")


def test_one_file_belongs_to_one_dataset(desk: Desk) -> None:
    refuses("source_already_loaded", desk.deliver, "file-1", cell("r1", "10"), access=B, dataset="other")
    assert desk.deliver("file-1", cell("r1", "10"), admit=False).accepted == 1


def test_purpose_limits(desk: Desk) -> None:
    refuses("purpose_not_permitted", desk.data.freeze, A, "balances", ask(purpose="marketing"), "computation")
    wider = Access("importer", "tenant-a", frozenset({"marketing"}))
    for purpose in ("marketing", "credit_review"):
        refuses("purpose_not_permitted", desk.data.freeze, wider, "balances", ask(purpose=purpose), "computation")


@pytest.mark.parametrize(
    ("use", "needed"),
    [
        ("research", {"storage", "index", "rag"}),
        ("retrieval", {"storage", "index", "rag"}),
        ("computation", {"storage", "commercial"}),
        ("export", {"storage", "redistribution"}),
        ("training", {"storage", "training"}),
    ],
)
def test_each_use_needs_its_own_rights(use: DataUse, needed: set[str]) -> None:
    for missing in sorted(needed - {"storage"}):
        desk = Desk()
        receipt = desk.deliver("file-1", cell("r1"), rights=tuple(k for k in ALL if k != missing))
        found = desk.data.permitted(A, "balances", use, "credit_review")
        assert found[receipt.delivery_id] == [f"right_absent_{missing}"]
    desk = Desk()
    receipt = desk.deliver("file-1", cell("r1"), rights=tuple(sorted(needed)))
    assert desk.data.permitted(A, "balances", use, "credit_review")[receipt.delivery_id] == []


def test_without_the_storage_right_nothing_is_read() -> None:
    refuses("right_absent_storage", Desk().deliver, "file-1", cell("r1"), rights=("rag",))


def test_expired_and_changed_rights_stop_a_frozen_view() -> None:
    desk = Desk()
    desk.deliver("file-1", cell("r1"), expires_at="2026-01-25T00:00:00Z")
    desk.clock.now = "2026-01-20T00:00:00Z"
    view_id, _ = desk.data.freeze(A, "balances", ask(), "computation")
    desk.clock.now = "2026-01-26T00:00:00Z"
    refuses("right_expired_storage", desk.data.open, A, view_id)
    for kind in ALL:
        desk.research.decide_right(right(kind, "file-1", decided_at="2026-01-26T00:00:00Z", expires_at=FAR))
    assert desk.data.problems(A, view_id) == ["permission_changed"]


def test_a_delivery_that_is_not_permitted_may_hide_a_newer_value(desk: Desk) -> None:
    desk.deliver("file-2", cell("r2", "11", known="2026-01-05T00:00:00Z"), rights=("storage",))
    view_id, view = desk.data.freeze(A, "balances", ask(), "computation")
    assert view.excluded == {"delivery_not_permitted": 1}
    refuses("evidence_disputed", desk.data.open, A, view_id)


def test_admission_is_independent_and_names_the_bad_rows() -> None:
    desk = Desk()
    receipt = desk.deliver("file-1", cell("r1"), cell("r2", "x", entity="bank-b"), admit=False)
    assert dict(receipt.reasons) == {"amount_invalid": 1}
    decide = desk.data.decide
    refuses("role_not_authorized", decide, receipt.delivery_id, reviewer="importer", decision="admit")
    refuses("quarantine_not_acknowledged", decide, receipt.delivery_id, reviewer="reviewer", decision="admit")
    decide(receipt.delivery_id, reviewer="reviewer", decision="reject")
    refuses("transition_refused", decide, receipt.delivery_id, reviewer="reviewer", decision="admit")
    assert desk.data.permitted(A, "balances", "computation", "credit_review") == {}


def test_only_the_registered_bytes_are_read(desk: Desk) -> None:
    desk.research.register_source(source("file-3", content_sha256=sha256_hex(b"other")))
    desk.research.decide_right(right("storage", "file-3"))
    refuses("content_differs_from_source", desk.data.load, A, "balances", "file-3", "r1", b"changed")


def test_a_target_is_frozen_apart_from_its_input(desk: Desk) -> None:
    desk.deliver("file-2", cell("r2", "20", period="2026-01-16", known="2026-01-17T00:00:00Z"))
    desk.clock.now = "2026-02-01T00:00:00Z"
    freeze = desk.data.freeze
    given, _ = freeze(A, "balances", ask(), "computation")
    later = {"role": "target", "cutoff": "2026-01-25T00:00:00Z"}
    target, _ = freeze(A, "balances", ask(**later, periods=("2026-01-16",)), "computation")
    pair = Pairing(desk.data).decide
    bound = pair(A, given, target)
    assert (bound.standing, bound.reasons) == ("unverified", ("family_missing", "mapping_missing"))
    refuses("roles_wrong", pair, A, target, given)
    same, _ = freeze(A, "balances", ask(**later), "computation")
    refuses("target_in_input", pair, A, given, same)
    early, _ = freeze(A, "balances", ask(role="target"), "computation")
    refuses("target_not_later", pair, A, given, early)
    # A corrected target is another vintage with another binding.
    desk.deliver(
        "file-3", cell("r3", "21", period="2026-01-16", known="2026-02-02T00:00:00Z"), at="2026-02-03T00:00:00Z"
    )
    desk.clock.now = "2026-03-01T00:00:00Z"
    request = ask(role="target", cutoff="2026-02-10T00:00:00Z", periods=("2026-01-16",))
    assert pair(A, given, freeze(A, "balances", request, "computation")[0]) != bound


def test_withdrawal_reaches_views_and_erases_the_rows(tmp_path: Any) -> None:
    desk = Desk(tmp_path / "data.db")
    desk.deliver("file-1", cell("r1", "7345.6789"))
    kept = desk.deliver("file-2", cell("r2", "5", entity="bank-b"))
    desk.clock.now = "2026-01-20T00:00:00Z"
    view_id, _ = desk.data.freeze(A, "balances", ask(), "computation")
    began = time.perf_counter()
    result = desk.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    refuses("derivative_revoked", desk.data.open, A, view_id)
    assert time.perf_counter() - began < 1
    assert f"dataset:{view_id}" in result["invalidated"]
    assert len(desk.data.purge_withdrawn(actor="importer")) == 1
    assert desk.data.purge_withdrawn(actor="importer") == []
    desk.data.close()
    assert b"7345.6789" not in (tmp_path / "data.db").read_bytes()
    again = DatasetStore(tmp_path / "data.db", desk.research)
    assert again.permitted(A, "balances", "computation", "credit_review")[kept.delivery_id] == []
    _, view = again.freeze(A, "balances", ask(entities=("bank-b",)), "computation")
    assert view.excluded == {"delivery_withdrawn": 1}
    assert view.complete


def test_altered_rows_are_noticed(desk: Desk) -> None:
    view_id, _ = desk.data.freeze(A, "balances", ask(), "computation")
    desk.data.db.execute("UPDATE deliveries SET rows = replace(rows, '\"10\"', '\"11\"')")
    refuses("delivery_altered", desk.data.open, A, view_id)


def need(contract: str = "syn.balance.v1", *, dated: bool = False) -> DatasetNeed:
    return DatasetNeed(contract=contract, use="computation", point_in_time=dated)


def test_the_catalogue_asks_for_one_tenant_and_purpose() -> None:
    desk = Desk(integration=Integration.INTEGRATED)
    desk.deliver("file-1", cell("r1", "10"))
    desk.clock.now = "2026-01-20T00:00:00Z"
    check = desk.data.check("tenant-a", "credit_review")
    assert check(need()) == []
    assert check(need("syn.other.v1")) == ["dataset_not_admitted"]
    assert desk.data.check("tenant-b", "credit_review")(need()) == ["dataset_not_admitted"]
    assert desk.data.check("tenant-a", "marketing")(need()) == ["dataset_not_admitted"]
    assert check(need(dated=True)) == ["dated_view_missing"]
    desk.data.freeze(A, "balances", ask(basis="published"), "computation")
    desk.data.freeze(A, "balances", ask(role="target"), "computation")
    desk.data.freeze(A, "balances", ask(), "research")
    assert check(need(dated=True)) == ["dated_view_missing"]
    desk.data.freeze(A, "balances", ask(), "computation")
    assert check(need(dated=True)) == []
    desk.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    assert check(need()) == ["dataset_not_admitted"]


def test_synthetic_data_never_meets_a_need(desk: Desk) -> None:
    assert desk.data.check("tenant-a", "credit_review")(need()) == ["dataset_is_mock"]


def test_a_renewed_right_does_not_bring_erased_rows_back() -> None:
    desk = Desk(integration=Integration.INTEGRATED)
    delivery = desk.deliver("file-1", cell("r1"), expires_at="2026-01-25T00:00:00Z").delivery_id
    desk.clock.now = "2026-01-20T00:00:00Z"
    view_id, _ = desk.data.freeze(A, "balances", ask(), "computation")
    desk.clock.now = "2026-01-26T00:00:00Z"
    assert desk.data.purge_withdrawn(actor="importer") == [delivery]
    for kind in ALL:
        desk.research.decide_right(right(kind, "file-1", decided_at="2026-01-26T00:00:00Z", expires_at=FAR))
    assert desk.data.permitted(A, "balances", "computation", "credit_review") == {delivery: ["delivery_purged"]}
    assert desk.data.check("tenant-a", "credit_review")(need()) == ["dataset_not_admitted"]
    assert "delivery_purged" in desk.data.problems(A, view_id)


def test_a_long_total_is_added_exactly() -> None:
    big = "100000000000000000000"
    rows = cell("r1", f"{big}.000000000001"), cell("r2", "0.000000000001", name="loans")
    good = checked(*rows, cell("r3", f"{big}.000000000002", name="assets"))
    assert (len(good.rows), len(good.quarantined)) == (3, 0)
    wrong = checked(*rows, cell("r3", f"{big}.000000000003", name="assets"))
    assert wrong.reasons() == {"total_inconsistent": 3}


def test_a_thousand_rows() -> None:
    desk = Desk()
    rows = [cell(f"r{i}", str(i), entity=f"bank-{i}") for i in range(1000)]
    tracemalloc.start()
    began = time.perf_counter()
    desk.deliver("file-1", *rows)
    desk.clock.now = "2026-01-20T00:00:00Z"
    request = ask(entities=tuple(f"bank-{i}" for i in range(1000)))
    view_id, view = desk.data.freeze(A, "balances", request, "computation")
    assert len(desk.data.open(A, view_id)) == view.selected == 1000
    seconds, (_, peak) = time.perf_counter() - began, tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert seconds < 20
    assert peak < 100_000_000

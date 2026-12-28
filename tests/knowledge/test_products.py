"""Terms, standard tables, history and dependencies of data products (issues #36 and #37). All values are invented."""

from __future__ import annotations

import csv
import io
from typing import Any, get_args

import pytest
from knowledge.test_datasets import ALL, A, ask, cell
from knowledge_support import FakeClock, refuses, right, source, store

from gefi_model.canonical import sha256_hex
from gefi_model.knowledge.datasets import Access, DatasetStore, Receipt
from gefi_model.knowledge.pairing import Pairing
from gefi_model.knowledge.products import DERIVED, MEASURED, NEVER, ProductKind, ProductTerms, standard_table
from gefi_model.knowledge.tabular import COLUMNS, OrderRule, TableRule, check_rows

KINDS: tuple[ProductKind, ...] = get_args(ProductKind)
CLEARED = Access("importer", "tenant-a", frozenset({"credit_review"}), frozenset({"payroll"}))


def terms(kind: ProductKind = "financial_statements", **over: Any) -> ProductTerms:
    return ProductTerms(**{"kind": kind, "uses": ("computation",), "max_age_days": 60, "keep_days": 90, **over})


class Shop:
    """One tenant with a dataset of each kind that a test asks for."""

    def __init__(self) -> None:
        self.clock = FakeClock("2026-01-10T00:00:00Z")
        self.research = store(clock=self.clock)
        self.data = DatasetStore(":memory:", self.research)

    def define(self, name: str, given: ProductTerms, rule: TableRule | None = None) -> None:
        self.data.define(
            name,
            tenant="tenant-a",
            rule=rule or standard_table(given.kind, currency="EUR"),
            purposes=frozenset({"credit_review"}),
            owner="writer",
            terms=given,
        )

    def deliver(self, dataset: str, name: str, *rows: list[str], at: str | None = None, **over: Any) -> Receipt:
        self.clock.now = at or self.clock.now
        out = io.StringIO()
        csv.writer(out).writerows([list(COLUMNS), *rows])
        raw = out.getvalue().encode()
        self.research.register_source(source(name, content_sha256=sha256_hex(raw)))
        for kind in ALL:
            self.research.decide_right(right(kind, name))
        receipt = self.data.load(over.pop("access", A), dataset, name, "r1", raw, **over)
        self.data.decide(
            receipt.delivery_id, reviewer="reviewer", decision="admit", quarantine_digest=receipt.quarantine_digest
        )
        return receipt


def statement(record: str, assets: str = "100", *, known: str = "2026-01-02T00:00:00Z") -> list[list[str]]:
    debts = str(int(assets) - 40)
    return [
        cell(f"{record}-{name}", value, name=name, known=known)
        for name, value in (("assets", assets), ("liabilities", debts), ("equity", "40"))
    ]


@pytest.fixture
def shop() -> Shop:
    made = Shop()
    made.define("books", terms())
    made.deliver("books", "file-1", *statement("a"))
    made.clock.now = "2026-01-20T00:00:00Z"
    return made


@pytest.mark.parametrize("kind", KINDS)
def test_each_kind_has_a_standard_table(kind: ProductKind) -> None:
    table = standard_table(kind, currency="EUR")
    assert table.contract == f"gefi.data.{kind}.v1"
    assert table.measured == (kind in MEASURED)


@pytest.mark.parametrize(("kind", "use"), [(kind, use) for kind, uses in NEVER.items() for use in sorted(uses)])
def test_some_uses_never_fit_a_kind(kind: ProductKind, use: str) -> None:
    with pytest.raises(ValueError, match="never serves"):
        terms(kind, uses=(use,))


def test_malformed_statements_and_prices_are_set_aside() -> None:
    def reasons(kind: ProductKind, *rows: list[str]) -> dict[str, int]:
        table = standard_table(kind, currency="EUR")
        return check_rows([list(COLUMNS), *rows], table, received_at="2026-01-10T00:00:00Z").reasons()

    good = statement("a")
    assert reasons("financial_statements", *good) == {}
    good[0][4] = "101"
    assert reasons("financial_statements", *good) == {"total_inconsistent": 3}
    early = cell("e", name="equity", known="2025-12-30T00:00:00Z")
    assert reasons("financial_statements", early) == {"known_before_period": 1}

    def price(**values: str) -> list[list[str]]:
        return [cell(name, value, name=name) for name, value in values.items()]

    assert reasons("market_observations", *price(low="9", open="10", close="11", high="12")) == {}
    # Which of them is wrong is not known, so none is used. The opening price fits and stays.
    assert reasons("market_observations", *price(low="9", open="10", close="13", high="12")) == {
        "order_inconsistent": 3
    }
    assert reasons("market_observations", cell("v", "5", name="volume", unit="EUR")) == {"unit_unexpected": 1}
    # A plan may of course be made before its period.
    plan = cell("p", "0.02", name="growth", unit="ratio", period="2027-12-31")
    assert reasons("scenario_assumptions", plan) == {}


def test_ordered_fields_need_one_unit() -> None:
    table = standard_table("market_observations", currency="EUR")
    for names in (("low", "volume"), ("low", "unknown")):
        with pytest.raises(ValueError, match="one unit"):
            TableRule(contract="syn", fields=table.fields, orders=(OrderRule(ascending=names),))


def test_history_shows_a_late_correction_with_both_times(shop: Shop) -> None:
    shop.deliver("books", "file-2", *statement("b", "110", known="2026-01-19T00:00:00Z"))
    key = ("bank-a", "assets", "2025-12-31")
    found = shop.data.history(A, "books", key, "computation", "credit_review")
    assert [(v.value, v.known_at[:10], v.available_from[:10], v.standing) for v in found] == [
        ("100", "2026-01-02", "2026-01-10", "superseded"),
        ("110", "2026-01-19", "2026-01-20", "newest"),
    ]
    shop.deliver("books", "file-3", *statement("c", "120", known="2026-01-19T00:00:00Z"))
    found = shop.data.history(A, "books", key, "computation", "credit_review")
    assert [v.standing for v in found] == ["superseded", "disputed", "disputed"]
    quality = shop.data.quality(A, "books", "computation", "credit_review")
    assert (quality["corrected"], quality["disputed"], quality["values"]) == (3, 2, 3)
    assert quality["longest_reporting_lag_days"] == 19
    assert "bank-a" not in str(quality)


def test_a_restricted_field_needs_its_clearance(shop: Shop) -> None:
    shop.define("pay", terms(restricted={"net_income": ("payroll",)}))
    rows = [*statement("p"), cell("p-n", "7", name="net_income")]
    shop.deliver("pay", "file-p", *rows, at="2026-01-10T00:00:00Z")
    shop.clock.now = "2026-01-20T00:00:00Z"
    open_view, _ = shop.data.freeze(A, "pay", ask(fields=("assets",)), "computation")
    assert len(shop.data.open(A, open_view)) == 1
    secret = ask(fields=("assets", "net_income"))
    refuses("field_restricted", shop.data.freeze, A, "pay", secret, "computation")
    view_id, _ = shop.data.freeze(CLEARED, "pay", secret, "computation")
    assert len(shop.data.open(CLEARED, view_id)) == 2
    refuses("field_restricted", shop.data.open, A, view_id)
    key = ("bank-a", "net_income", "2025-12-31")
    refuses("field_restricted", shop.data.history, A, "pay", key, "computation", "credit_review")


def test_data_expires_by_its_own_terms(shop: Shop) -> None:
    view_id, _ = shop.data.freeze(A, "books", ask(fields=("assets",)), "computation")
    assert shop.data.expiries() == {"2026-04-10T00:00:00Z"}
    shop.clock.now = "2026-04-09T23:59:59Z"
    assert "data_expired" not in shop.data.problems(A, view_id)
    shop.clock.now = "2026-04-10T00:00:00Z"
    assert "data_expired" in shop.data.problems(A, view_id)
    assert len(shop.data.purge_withdrawn(actor="rights-officer")) == 1
    assert shop.data.expiries() == frozenset()
    assert "delivery_purged" in shop.data.problems(A, view_id)


def test_a_view_cannot_accept_older_or_other_data_than_the_terms(shop: Shop) -> None:
    refuses("older_than_terms_allow", shop.data.freeze, A, "books", ask(max_age_days=61), "computation")
    refuses("nothing_to_freeze", shop.data.freeze, A, "books", ask(fields=("assets",)), "research")
    assert shop.data.permitted(A, "books", "research", "credit_review").popitem()[1] == ["use_not_in_terms"]


def test_stale_records_are_named(shop: Shop) -> None:
    shop.clock.now = "2026-03-20T00:00:00Z"
    late = ask(fields=("assets",), cutoff="2026-03-15T00:00:00Z")
    view_id, view = shop.data.freeze(A, "books", late, "computation")
    assert view.stale == ("bank-a:assets",)
    refuses("evidence_stale", shop.data.open, A, view_id)


def test_terms_cannot_be_changed_or_name_an_unknown_field(shop: Shop) -> None:
    shop.define("books", terms())
    refuses("dataset_id_conflict", shop.define, "books", terms(keep_days=91))
    refuses("restricted_field_unknown", shop.define, "more", terms(restricted={"unknown": ("payroll",)}))


# Derived products


@pytest.fixture
def chain(shop: Shop) -> tuple[Shop, str, str]:
    """books -> view -> estimates -> view"""
    first, _ = shop.data.freeze(A, "books", ask(fields=("assets",)), "computation")
    shop.define("estimates", terms("research_derived"))
    row = cell("x", "0.4", name="estimate", unit="ratio")
    shop.deliver("estimates", "file-x", row, made_from=(first,))
    shop.clock.now = "2026-01-25T00:00:00Z"
    asked = ask(fields=("estimate",), cutoff="2026-01-24T00:00:00Z")
    second, _ = shop.data.freeze(A, "estimates", asked, "computation")
    return shop, first, second


def test_a_withdrawal_reaches_everything_that_was_derived(chain: tuple[Shop, str, str]) -> None:
    shop, first, second = chain
    assert shop.data.problems(A, second) == []
    assert {f"dataset:{first}", f"dataset:{second}"} <= set(shop.data.dependents(A, "books"))
    shop.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    assert "derivative_revoked" in shop.data.problems(A, second)
    refuses("derivative_revoked", shop.data.open, A, second)
    assert len(shop.data.purge_withdrawn(actor="rights-officer")) == 2


def test_a_right_that_the_origin_lost_is_lost_for_what_was_derived(chain: tuple[Shop, str, str]) -> None:
    shop, _, second = chain
    shop.research.decide_right(right("commercial", "file-1", decision="denied"))
    assert "right_denied_commercial" in " ".join(shop.data.problems(A, second))


def test_derived_data_names_its_origin(shop: Shop) -> None:
    view_id, _ = shop.data.freeze(A, "books", ask(fields=("assets",)), "computation")
    shop.define("estimates", terms("research_derived"))
    row = cell("x", "0.4", name="estimate", unit="ratio")
    refuses("origin_missing", shop.deliver, "estimates", "file-x", row)
    refuses("origin_not_expected", shop.deliver, "books", "file-y", *statement("y"), made_from=(view_id,))
    refuses("view_unknown", shop.deliver, "estimates", "file-z", row, made_from=("0" * 64,))
    assert set(DERIVED) == {"research_derived", "model_evaluation"}


def test_derived_data_does_not_lose_a_restriction(shop: Shop) -> None:
    shop.define("pay", terms(restricted={"net_income": ("payroll",)}))
    shop.deliver("pay", "file-p", *statement("p"), cell("p-n", "7", name="net_income"), at="2026-01-20T00:00:00Z")
    shop.clock.now = "2026-01-25T00:00:00Z"
    asked = ask(fields=("net_income",), cutoff="2026-01-24T00:00:00Z")
    view_id, _ = shop.data.freeze(CLEARED, "pay", asked, "computation")
    shop.define("open", terms("research_derived", restricted={"estimate": ("payroll",)}))
    row = cell("x", "0.4", name="estimate", unit="ratio")
    refuses("origin_more_restricted", shop.deliver, "open", "file-x", row, made_from=(view_id,), access=CLEARED)
    both = {"estimate": ("payroll",), "standard_error": ("payroll",)}
    shop.define("closed", terms("research_derived", restricted=both))
    shop.deliver("closed", "file-w", row, made_from=(view_id,), access=CLEARED)


def test_an_assumption_is_no_target(shop: Shop) -> None:
    shop.define("plan", terms("scenario_assumptions"))
    row = cell("g", "0.02", name="growth", unit="ratio")
    shop.deliver("plan", "file-g", row, at="2026-01-21T00:00:00Z")
    shop.clock.now = "2026-01-25T00:00:00Z"
    given, _ = shop.data.freeze(A, "books", ask(fields=("assets",)), "computation")
    asked = ask(role="target", fields=("growth",), cutoff="2026-01-24T00:00:00Z")
    target, _ = shop.data.freeze(A, "plan", asked, "computation")
    refuses("target_is_an_assumption", Pairing(shop.data).decide, A, given, target)


def test_another_tenant_sees_nothing(shop: Shop) -> None:
    other = Access("importer", "tenant-b", frozenset({"credit_review"}))
    refuses("dataset_unknown", shop.data.quality, other, "books", "computation", "credit_review")
    refuses("dataset_unknown", shop.data.dependents, other, "books")
    refuses("dataset_unknown", shop.data.history, other, "books", ("a", "b", "c"), "computation", "credit_review")

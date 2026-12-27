"""Terms and standard tables of financial data products (issues #36 and #37).

`tabular` checks the rows and `datasets` stores them. This module says what a product is: which kind of statement its
values are, what it may be used for, who may read which field, how old it may get, and when it must be gone.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import Contract, Identifier, inconsistent, require_unique
from gefi_model.knowledge.tabular import FieldRule, OrderRule, TableRule, TotalRule

DataUse = Literal["research", "retrieval", "computation", "export", "training"]
ProductKind = Literal[
    "time_series",
    "financial_statements",
    "corporate_finance",
    "market_observations",
    "scenario_assumptions",
    "research_derived",
    "model_evaluation",
]
MEASURED: frozenset[ProductKind] = frozenset(
    {"time_series", "financial_statements", "corporate_finance", "market_observations"}
)
"""Values that somebody observed. The others are assumed or made from other data, and never count as a measurement."""

DERIVED: frozenset[ProductKind] = frozenset({"research_derived", "model_evaluation"})
"""Made from other products. Each delivery names the views that it was made from, so their withdrawal reaches it."""

NEVER: Mapping[ProductKind, frozenset[DataUse]] = {
    "model_evaluation": frozenset({"training", "retrieval"}),  # Reading it, or learning from it, spoils the evaluation.
    "scenario_assumptions": frozenset({"training"}),  # An assumption is not something to learn as a fact.
}


class ProductTerms(Contract):
    """What the owner of a data product allows. The rights of each source still apply, and the narrower one wins."""

    CONTRACT: ClassVar[str] = "gefi.model.data-product-terms.v1"
    contract: Literal["gefi.model.data-product-terms.v1"] = "gefi.model.data-product-terms.v1"

    kind: ProductKind
    uses: Annotated[tuple[DataUse, ...], Field(min_length=1)]
    restricted: dict[Identifier, Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=8)]] = Field(
        default_factory=dict, description="Field, and every clearance that a reader needs for it."
    )
    max_age_days: Annotated[int, Field(ge=1, le=36_500)] = Field(description="No view may accept older values.")
    keep_days: Annotated[int, Field(ge=1, le=36_500)] = Field(description="A delivery expires this long after receipt.")

    @model_validator(mode="after")
    def _fits(self) -> Self:
        require_unique(self.uses, "use")
        for clearances in self.restricted.values():
            require_unique(clearances, "clearance")
        if set(self.uses) & NEVER.get(self.kind, frozenset()):
            raise inconsistent("this kind of data never serves such a use")
        return self


def _table(kind: str, fields: tuple[FieldRule, ...], **rules: object) -> TableRule:
    return TableRule.model_validate({"contract": f"gefi.data.{kind}.v1", "fields": fields, **rules})


def standard_table(kind: ProductKind, *, currency: str) -> TableRule:
    """A small table that holds for any institution. An owner may define a wider one with a contract of its own.

    It uses only general accounting and market identities. It contains no institution's chart of accounts.
    """

    def money(*names: str, minimum: str | None = None) -> tuple[FieldRule, ...]:
        return tuple(FieldRule(name=n, unit=currency, minimum=minimum) for n in names)

    if kind == "time_series":
        return _table(kind, (FieldRule(name="value", unit="index"),), measured=True)
    if kind == "financial_statements":
        fields = money("assets", "liabilities", minimum="0") + money("equity", "net_income")
        identity = TotalRule(total="assets", parts=("liabilities", "equity"))
        return _table(kind, fields, totals=(identity,), measured=True)
    if kind == "corporate_finance":
        fields = money("net_cash_flow", "operating_cash_flow", "investing_cash_flow", "financing_cash_flow")
        identity = TotalRule(total="net_cash_flow", parts=tuple(f.name for f in fields[1:]))
        return _table(kind, fields, totals=(identity,), measured=True)
    if kind == "market_observations":
        fields = (*money("low", "open", "close", "high"), FieldRule(name="volume", unit="units", minimum="0"))
        bounds = tuple(OrderRule(ascending=("low", middle, "high")) for middle in ("open", "close"))
        return _table(kind, fields, orders=bounds, measured=True)
    if kind == "scenario_assumptions":
        return _table(kind, tuple(FieldRule(name=n, unit="ratio") for n in ("growth", "inflation", "rate", "loss")))
    if kind == "research_derived":
        return _table(kind, (FieldRule(name="estimate", unit="ratio"), FieldRule(name="standard_error", unit="ratio",
                                                                               minimum="0")))  # fmt: skip
    return _table(kind, (FieldRule(name="error", unit="ratio", minimum="0"),
                         FieldRule(name="cases", unit="count", minimum="0")))  # fmt: skip

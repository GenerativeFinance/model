"""Replay a frozen family search and report every market, horizon and candidate."""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gefi_model.contracts.common import Identifier, Integration, Model, inconsistent, require_unique
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.patterns.records import Kind
from gefi_model.evaluation.patterns.study import Evaluator, Json
from gefi_model.evaluation.patterns.study_spec import Plan, Tape


class Campaign(Model):
    format: Literal["gefi.model.market-pattern-campaign.v1"] = "gefi.model.market-pattern-campaign.v1"
    integration: Literal[Integration.MOCK] = Integration.MOCK
    plan: Plan
    families: Annotated[tuple[Kind, ...], Field(min_length=2, max_length=8)]
    additional_sealed_markets: Annotated[tuple[Identifier, ...], Field(max_length=8)] = ()

    @model_validator(mode="after")
    def _registration(self) -> Self:
        require_unique(self.families, "campaign family")
        require_unique((self.plan.sealed_market, *self.additional_sealed_markets), "campaign held-out market")
        universe = {member.market.id for member in self.plan.universe}
        if (
            self.families[0] != self.plan.family
            or len({member.market.asset for member in self.plan.universe}) < 2
            or not self.sealed_markets < universe
            or self.plan.resamples < 40 * self.primary_looks
        ):
            raise inconsistent("campaign requires registered families, distinct assets and sufficient resamples")
        return self

    @property
    def sealed_markets(self) -> frozenset[str]:
        return frozenset((self.plan.sealed_market, *self.additional_sealed_markets))

    @property
    def primary_looks(self) -> int:
        # Two paired metrics for every variant, horizon and market in the joint market/time holdout.
        return 2 * len(self.families) * len(self.plan.variants) * len(self.plan.horizons) * len(self.sealed_markets)


def _forecast_status(arm: Json) -> str:
    band = arm["paired_brier_gain"]["interval_ppm"]
    if band is None:
        return "insufficient_paired_evidence"
    return "positive_fixture_interval" if Fraction(band[0]) > 0 else "no_demonstrated_edge"


def evaluate_campaign(campaign: Campaign, tapes: Sequence[Tape]) -> Json:
    """Keep confirmatory rows confined to untouched markets in the last time fold."""
    plan = campaign.plan
    looks = max(campaign.primary_looks, plan.looks)
    heldout = campaign.sealed_markets
    reports: list[Json] = [
        {
            "family": family,
            "study": Evaluator(
                plan.model_copy(update={"family": family}), tapes, confirmatory_looks=looks, sealed_markets=heldout
            ).run(),
        }
        for family in campaign.families
    ]
    complete = all(row["study"]["status"] == "synthetic_scored" for row in reports)
    variants = {variant.id for variant in plan.variants}
    primary = [
        {
            "family": row["family"],
            "market": arm["market"],
            "method": arm["method"],
            "horizon": arm["horizon"],
            "forecast_status": _forecast_status(arm) if complete else "incomplete_folds",
            "economic_status": arm["economic_status"] if complete else "incomplete_folds",
        }
        for row in reports
        for arm in row["study"]["results"]
        if arm["market"] in heldout and arm["partition"] == "holdout" and arm["method"] in variants
    ]
    return {
        "format": "gefi.model.market-pattern-campaign-result.v1",
        "integration": "mock",
        "qualifies": "nothing",
        "manifest_sha256": digest(campaign.to_wire()),
        "status": "synthetic_scored" if complete else "incomplete_folds",
        "primary_markets": sorted(heldout),
        "primary_baseline": plan.primary_baseline,
        "primary_multiplicity_looks": campaign.primary_looks,
        "primary_interval_looks": looks,
        "descriptive_interval_looks_per_family": plan.looks,
        "primary_results": primary,
        "families": reports,
    }


def verify_campaign(campaign: Campaign, tapes: Sequence[Tape], report: Json) -> None:
    """Use the independently retained registration and tapes to reject edits or omissions."""
    if digest(report) != digest(evaluate_campaign(campaign, tapes)):
        raise EvalError("market_pattern_campaign_report_mismatch")

"""A predeclared structural shift can affect only its held-out observations."""

from __future__ import annotations

from copy import deepcopy

import pytest
from evaluation.benchmark_pattern_regime_shift import compare_worlds, paired_campaigns

from gefi_model.evaluation.patterns.campaign import evaluate_campaign


def test_held_out_shock_cannot_affect_a_training_fit_or_omit_a_market() -> None:
    campaign, original, shifted, changed, boundary = paired_campaigns(280)
    for first, last in zip(original, changed, strict=True):
        if first.market.id in campaign.sealed_markets:
            assert first != last
            assert [r for r in first.bars if r.slot < boundary] == [r for r in last.bars if r.slot < boundary]
        else:
            assert first == last
    control, stress = evaluate_campaign(campaign, original), evaluate_campaign(shifted, changed)
    comparison = compare_worlds(control, stress)
    assert comparison["identical_training_folds"] == 16
    assert len(comparison["transfer_results"]) == 56
    assert {row["market"] for row in comparison["transfer_results"]} == {"fx", "futures"}
    assert any(row["control"] != row["shifted"] for row in comparison["transfer_results"])

    compromised = deepcopy(stress)
    compromised["families"][0]["study"]["folds"][-1]["training_sha256"] = "a" * 64
    with pytest.raises(ValueError, match="contaminated"):
        compare_worlds(control, compromised)
    omitted = deepcopy(stress)
    rows = omitted["families"][0]["study"]["results"]
    rows[:] = [row for row in rows if row["market"] != "fx"]
    with pytest.raises(ValueError, match="held-out result is missing"):
        compare_worlds(control, omitted)

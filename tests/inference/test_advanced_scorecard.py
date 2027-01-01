"""One failed holdout or missing pair must be visible in the offline selection scorecard."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from inference.benchmark_scorecard import (
    CONTRACTS,
    PORTFOLIO,
    SUPPLEMENTS,
    _read,
    capability_evidence,
    forecast_cells,
    optimization_pairs,
    regime_rehearsal,
    runtime_comparison,
)

from gefi_model.canonical import digest

HOLDS = (
    ("fold", "held_time"),
    *(("held_asset", asset) for asset in ("equity", "commodity", "fx", "rate")),
    *(("held_regime", state) for state in ("range", "trend", "volatile")),
)


def report() -> dict[str, Any]:
    base = {
        "eligible": 10,
        "coverage_ppm": 800_000,
        "balanced_accuracy_ppm": 700_000,
        "per_class_recall_ppm": dict.fromkeys(("range", "trend", "volatile"), 700_000),
    }
    candidates = ("threshold", "compact", "large")
    return {
        "arms": [
            {"arm": name, "artifact_bytes": size, "cpu_us_per_accepted": size}
            for name, size in zip(candidates, (100, 200, 300), strict=True)
        ],
        "groups": [
            {
                "group": group,
                "value": value,
                "arms": {name: dict(base, paired_vs_threshold={"paired": 10}) for name in candidates},
            }
            for group, value in HOLDS
        ],
    }


def test_resource_order_applies_only_after_all_holdouts_are_covered() -> None:
    raw = report()
    assert regime_rehearsal(raw)["smallest_nonregressing_alternative"] == "compact"
    group = raw["groups"][-1]
    group["arms"]["compact"]["coverage_ppm"] = 790_000
    chosen = regime_rehearsal(raw)
    assert chosen["smallest_nonregressing_alternative"] == "large"
    assert chosen["live_selection"] is None
    group["arms"]["large"]["paired_vs_threshold"]["paired"] = 9
    assert regime_rehearsal(raw)["smallest_nonregressing_alternative"] is None


def test_a_missing_holdout_cannot_disappear_from_the_selection() -> None:
    raw = report()
    raw["groups"].pop()
    with pytest.raises(ValueError, match="holdouts are incomplete"):
        regime_rehearsal(raw)


def test_a_single_class_holdout_uses_recall() -> None:
    raw = report()
    last = raw["groups"][-1]
    for arm in last["arms"].values():
        arm["balanced_accuracy_ppm"] = None
    last["arms"]["compact"]["per_class_recall_ppm"] = {"volatile": 600_000}
    assert regime_rehearsal(raw)["smallest_nonregressing_alternative"] == "large"


def test_scripted_evidence_has_scope_without_awarding_runtime_qualification() -> None:
    comparison = runtime_comparison(
        {"integration": "mock", "warm_requests": 100},
        [{"runtime": "llama_cpp", "routable": False, "status": "unavailable"}],
    )
    runtimes = comparison["configurations"]
    assert set(runtimes) == {"python_cpu", "rust_native_finance", "mlx", "llama_cpp"}
    assert runtimes["llama_cpp"]["declared_status_counts"] == {"unavailable": 1}
    assert runtimes["llama_cpp"]["scripted_samples"] == 100
    assert all(row["live_selection"] is None and row["qualified_samples"] is None for row in runtimes.values())
    assert all(row["measured_cost_per_accepted_microusd"] is None for row in runtimes.values())
    assert "scripted_samples" not in runtimes["mlx"]


@pytest.mark.parametrize(("integration", "routable"), [("live", False), ("mock", True)])
def test_offline_runtime_comparison_rejects_live_inputs(integration: str, routable: bool) -> None:
    with pytest.raises(ValueError, match="offline rehearsal evidence only"):
        runtime_comparison({"integration": integration}, [{"routable": routable}])


def test_supplemental_evidence_keeps_unmeasured_capabilities_and_product_scope() -> None:
    pin = "a" * 40
    sources: dict[str, Any] = {name: {"integration": "mock", "runs": []} for name in SUPPLEMENTS}
    sources["amount"] = {
        "evidence_class": "synthetic_benchmark",
        "qualified": False,
        "source": {"commit": pin},
        "state": "verified_synthetic",
        "capabilities": [],
        "digest": "a" * 64,
    }
    sources["retrieval"].update(questions=1, k=5, context_byte_cap=4096, comparisons=[])
    core: dict[str, Any] = {
        "capabilities": {"routing": {}, "vector_processing": [], "market_regime": {}, "explanation": {}}
    }
    result = capability_evidence(core, sources, pin)
    assert result["scenario_analysis"] == {"kind": "not_run", "observations": None}
    assert result["exact_amount"]["observations"]["latency_ms"] is None
    assert result["narrative_reasoning"]["kind"] == "scripted_claim_comparison"
    with pytest.raises(ValueError, match="locked product commit"):
        capability_evidence(core, sources, "b" * 40)
    sources["chart_image"]["integration"] = "live"
    with pytest.raises(ValueError, match="offline"):
        capability_evidence(core, sources, pin)


def test_optimization_pair_requires_the_same_vectors_and_full_regime_evidence() -> None:
    before: dict[str, Any] = {
        "vectors": {"integration": "mock", "runs": [{
            "dimensions": 128, "vectors": 64, "rounds": 21, "wire_sha256": "a" * 64, "result_sha256": "b" * 64,
            "p50_ms": 3, "p95_ms": 4,
        }]},
        "regimes": dict.fromkeys(("study_sha256", "predictions_sha256", "evidence_sha256"), "c" * 64)
        | {"integration": "mock", "study_cpu_ms": 20},
    }  # fmt: skip
    after = deepcopy(before)
    after["vectors"]["runs"][0]["p50_ms"] = 2
    after["regimes"]["study_cpu_ms"] = 15
    paired = optimization_pairs(before, after)
    assert paired["vector_decoding"][0]["after_ms"]["p50_ms"] == 2
    assert paired["regime_study"]["after_cpu_ms"] == 15
    after["regimes"]["evidence_sha256"] = "d" * 64
    with pytest.raises(ValueError, match="regime outcomes changed"):
        optimization_pairs(before, after)
    after["vectors"]["runs"][0]["wire_sha256"] = "e" * 64
    with pytest.raises(ValueError, match="vector workload"):
        optimization_pairs(before, after)


def test_forecast_cells_preserve_worse_and_incomplete_pairs() -> None:
    study = {
        "integration": "mock",
        "held_out_economy": "held",
        "evaluation": {
            "cells": [
                {"economy": "held", "method": "bridge", "paired_vs_last": {
                    "complete_comparison": complete, "paired_mae_difference": difference,
                }} for complete, difference in ((True, "-0.1"), (True, "0.2"), (False, "-0.1"))
            ],
        },
    }  # fmt: skip
    expected = {"bridge": {"lower_mae": 1, "higher_mae": 1, "incomplete": 1}}
    assert forecast_cells(study, digest(study))["paired_cells_vs_last_available"] == expected
    with pytest.raises(ValueError, match="does not match"):
        forecast_cells(study, "a" * 64)


def test_checked_in_portfolio_has_no_eligible_candidates_or_real_model_measurements() -> None:
    contracts, expected = _read(CONTRACTS)
    sample, _ = _read(CONTRACTS.with_name("next-stage-scorecard.v1.json"))
    assert sample["schema"] == PORTFOLIO
    assert sample["contract_sha256"] == expected
    assert sample["budget_status"] == "proposed"
    assert sample["qualified"] is False
    assert sample["capabilities"].keys() == contracts["capabilities"].keys()
    for name, result in sample["capabilities"].items():
        assert result["enabled"] is False
        assert result["live_selection"] is None
        assert result["real_model_measurements"] is None
        assert result["measured_cost_per_accepted_microusd"] is None
        assert {field: result[field] for field in contracts["capabilities"][name]} == contracts["capabilities"][name]

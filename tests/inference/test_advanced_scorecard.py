"""One failed holdout or missing pair must be visible in the offline selection scorecard."""

from __future__ import annotations

from typing import Any

import pytest
from inference.benchmark_scorecard import regime_rehearsal, runtime_comparison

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

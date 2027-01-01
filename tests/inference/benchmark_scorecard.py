"""Summarize the existing public synthetic comparisons without making a qualification decision."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
FILES = ("queue", "context", "runtime", "routing", "batches", "arms", "regimes", "fleet", "reliability")
GROUPS = {"fold", "held_asset", "held_regime"}
ENGINE_LIMITS = (
    "approved_model_and_rights",
    "approved_observed_host",
    "exact_runtime_and_artifact",
    "independent_financial_holdout",
    "measured_end_to_end_cost",
)


def _read(path: Path) -> tuple[Any, str]:
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def explanation(arms: dict[str, Any]) -> dict[str, Any]:
    cases = {example["example"]: example["report"] for example in arms["examples"]}
    demonstration = cases["known_gain_from_retrieval"]
    blocked = cases["one_cent_wrong"], cases["source_withdrawn"]
    if (
        demonstration["integration"] != "mock"
        or demonstration["qualified"]
        or arms["state"] != "passed"
        or any(report["readings"]["retrieval_over_tools"]["reading"] != "regression" for report in blocked)
    ):
        raise ValueError("the explanation evidence does not have the required synthetic controls")
    return {
        "rehearsal_control": "tools",
        "rehearsal_comparison": "tools_retrieval",
        "reading": demonstration["readings"]["retrieval_over_tools"]["reading"],
        "additional_model_reading": demonstration["readings"]["specialist_over_retrieval"]["reading"],
        "scripted_arms": demonstration["arms"],
        "blocked_examples": ["one_cent_wrong", "source_withdrawn"],
        "measured_cost_per_accepted_microusd": None,
        "live_selection": None,
    }


def regime_rehearsal(report: dict[str, Any]) -> dict[str, Any]:
    groups = [
        row
        for row in report["groups"]
        if row["group"] in GROUPS and not (row["group"] == "fold" and row["value"] != "held_time")
    ]
    expected_groups = (
        {("fold", "held_time")}
        | {("held_asset", asset) for asset in ("equity", "commodity", "fx", "rate")}
        | {("held_regime", state) for state in ("range", "trend", "volatile")}
    )
    if {(row["group"], row["value"]) for row in groups} != expected_groups or len(groups) != len(expected_groups):
        raise ValueError("the synthetic regime holdouts are incomplete")
    by_arm = {}
    for timing in report["arms"]:
        name = timing["arm"]
        results = []
        for row in groups:
            old, new = row["arms"]["threshold"], row["arms"][name]
            if row["group"] == "held_regime":
                # This holdout contains one class, so balanced accuracy is undefined by design.
                accuracy = "recall_ppm"
                a = old["per_class_recall_ppm"].get(row["value"])
                b = new["per_class_recall_ppm"].get(row["value"])
            else:
                accuracy = "balanced_accuracy_ppm"
                a, b = old[accuracy], new[accuracy]
            metrics = {
                accuracy: b,
                "coverage_ppm": new["coverage_ppm"],
                "brier_ppm": new.get("brier_ppm"),
                "missed_transitions": new.get("missed_transitions"),
            }
            failures = [
                field
                for field, base, candidate in (
                    (accuracy, a, b),
                    ("coverage_ppm", old["coverage_ppm"], new["coverage_ppm"]),
                )
                if base is None or candidate is None or candidate < base
            ]
            if name != "threshold" and new["paired_vs_threshold"]["paired"] != old["eligible"]:
                failures.append("unpaired")
            results.append(
                {
                    "group": row["group"],
                    "value": row["value"],
                    "eligible": new["eligible"],
                    "metrics": metrics,
                    "threshold_regressions": failures,
                }
            )
        by_arm[name] = {"timing": timing, "holdouts": results}
    alternatives = [
        (arm["timing"]["artifact_bytes"], arm["timing"]["cpu_us_per_accepted"], name)
        for name, arm in by_arm.items()
        if name != "threshold"
        and not any(row["threshold_regressions"] for row in arm["holdouts"])
        and arm["timing"]["cpu_us_per_accepted"] is not None
    ]
    return {
        "rehearsal_control": "threshold",
        "smallest_nonregressing_alternative": min(alternatives)[2] if alternatives else None,
        "gate": "complete pairs and no loss in coverage or applicable accuracy in every declared holdout",
        "arms": by_arm,
        "live_selection": None,
    }


def runtime_comparison(scripted: dict[str, Any], configurations: list[dict[str, Any]]) -> dict[str, Any]:
    """Plan one comparison per capability and deployment target. Results from different scopes are not paired."""
    if scripted.get("integration") != "mock" or any(row["routable"] for row in configurations):
        raise ValueError("the deployment comparison accepts offline rehearsal evidence only")
    runtime_plans: dict[str, dict[str, Any]] = {
        "python_cpu": {
            "role": "reference_calculations_and_orchestration",
            "rehearsal_control": "pinned_calculator_and_python_queue",
            "next_comparison": "trace end-to-end CPU and allocation at the intended request mix",
        },
        "rust_native_finance": {
            "role": "candidate_for_a_profiled_deterministic_hotspot",
            "rehearsal_control": None,
            "next_comparison": "pair exact amounts and refusals with Python, including FFI and serialization costs",
        },
        "mlx": {
            "role": "generation_on_apple_silicon",
            "rehearsal_control": "scripted_worker_protocol",
            "next_comparison": "measure sustained generation and unified-memory pressure on an approved Apple host",
        },
        "llama_cpp": {
            "role": "generation_or_vector_backend",
            "rehearsal_control": "scripted_unix_socket",
            "next_comparison": "test CPU and approved Apple builds separately with exact artifacts and templates",
            "scripted_samples": scripted["warm_requests"],
        },
    }
    for name, plan in runtime_plans.items():
        plan["declared_status_counts"] = dict(
            Counter(row["status"] for row in configurations if row["runtime"] == name)
        )
        plan["qualified_samples"] = None
        plan["measured_cost_per_accepted_microusd"] = None
        plan["live_selection"] = None
    return {
        "integration": "mock",
        "pairing_keys": ["capability", "workload_digest", "independent_cases_digest", "host_class", "concurrency"],
        "record_per_configuration": [
            "artifact_and_runtime_digests",
            "quantization_and_context",
            "tokenizer_template_and_limits",
            "authority_and_data_rights",
        ],
        "ordered_checks": [
            "match_exact_results_units_receipts_and_refusals",
            "meet_independent_coverage_and_correctness_thresholds_in_each_holdout",
            "measure_deadlines_cancellation_and_restart_under_load",
            "measure_peak_host_and_device_memory_and_latency_at_the_target_concurrency",
            "compare_total_cost_per_verified_accepted_task_including_review_and_retries",
        ],
        "configurations": runtime_plans,
    }


def build(directory: Path) -> dict[str, Any]:
    loaded = {name: _read(directory / f"{name}.json") for name in FILES}
    data = {name: body for name, (body, _) in loaded.items()}
    for name in ("queue", "context", "runtime", "routing", "arms", "regimes"):
        if data[name]["integration"] != "mock":
            raise ValueError(f"{name} must be a public mock report")
    if data["fleet"]["evidence_class"] != "synthetic" or data["reliability"]["evidence_class"] != "synthetic":
        raise ValueError("capacity estimates must be synthetic")
    batches = data["batches"]
    paired = []
    for task in ("embedding", "reranking"):
        for size in (1, 16, 64, 256, 1000):
            found = [row for row in batches if (row["task"], row["items"]) == (task, size)]
            rows = {row["mode"]: row for row in found}
            if len(found) != 2 or set(rows) != {"individual", "batch"}:
                raise ValueError("the paired batch coverage is incomplete")
            individual, batch = rows["individual"], rows["batch"]
            if (
                not batch["output_digest"]
                or individual["output_digest"] != batch["output_digest"]
                or not individual["completed_workloads"] == batch["completed_workloads"] > 0
                or any(row["integration"] != "mock" or row["failed_workloads"] for row in rows.values())
            ):
                raise ValueError("the paired batch evidence does not agree")
            paired.append({"capability": task, "items": size, "mock_processing_choice": "bounded_batch", "arms": rows})
    matrix, matrix_hash = _read(ROOT / "profiles" / "qualification-matrix.json")
    if any(row["routable"] for row in matrix["rows"]):
        raise ValueError("this offline scorecard expects the unqualified configuration matrix")
    return {
        "integration": "mock",
        "qualifies": False,
        "sources_sha256": {name: identity for name, (_, identity) in loaded.items()} | {"matrix": matrix_hash},
        "capabilities": {
            "authoritative_amount": {"rehearsal_control": "pinned_deterministic_tool", "live_selection": None},
            "explanation": explanation(data["arms"]),
            "routing": data["routing"] | {"rehearsal_control": "rule", "live_selection": None},
            "market_regime": regime_rehearsal(data["regimes"]),
            "vector_processing": paired,
        },
        "platforms": {
            runtime: {
                "configuration_status": dict(
                    Counter(row["status"] for row in matrix["rows"] if row["runtime"] == runtime)
                ),
                "declared_configurations": [
                    {
                        field: row.get(field)
                        for field in ("host", "model_id", "scheme", "context_tokens", "estimate", "status", "reasons")
                    }
                    for row in matrix["rows"]
                    if row["runtime"] == runtime
                ],
                "live_selection": None,
                "required": ENGINE_LIMITS,
            }
            for runtime in ("mlx", "llama_cpp")
        }
        | {
            "python_cpu": {"rehearsal": "rules_and_compact_market_candidates"},
            "rust_native_finance": {
                "evidence": "unavailable",
                "required": ["pinned_implementation", "exact_tool_parity", "paired_end_to_end_CPU_and_memory"],
            },
        },
        "economics": {
            "actual_cost_per_accepted_microusd": None,
            "fleet_evidence": "synthetic",
            "fleet_decision": data["fleet"]["decision"],
            "fleet_configurations": {
                name: {
                    field: row.get(field)
                    for field in ("status", "reason", "backlog_ms", "declared_economics", "with_crash")
                }
                for name, row in data["fleet"]["configurations"].items()
            },
            "reliability_evidence": "synthetic",
            "reliability_decision": data["reliability"]["decision"],
        },
        "runtime_comparison": runtime_comparison(data["runtime"], matrix["rows"]),
        "local_software": {name: data[name] for name in ("queue", "context", "runtime")},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    rendered = json.dumps(build(args.evidence), indent=2, allow_nan=False) + "\n"
    if args.out:
        args.out.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()

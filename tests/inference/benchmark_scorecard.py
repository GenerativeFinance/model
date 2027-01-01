"""Summarize the existing public synthetic comparisons without making a qualification decision."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import strict_loads
from gefi_model.canonical import digest

ROOT = Path(__file__).resolve().parents[2]
FILES = ("queue", "context", "runtime", "routing", "batches", "arms", "regimes", "fleet", "reliability")
PORTFOLIO = "gefi.model.capability-portfolio.v1"
CONTRACTS = ROOT / "experiments" / "capacity" / "next-stage-contracts.v1.json"
SUPPLEMENTS = ("amount", "chart_image", "retrieval", "patterns", "forecast", "vectors")
OPTIONAL_SUPPLEMENTS = ("forecast-study", "scenarios")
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
    return strict_loads(raw), hashlib.sha256(raw).hexdigest()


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


def optimization_pairs(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare only identical fixture outputs. Timings carry no live model evidence."""
    for arm in (before, after):
        if arm["vectors"]["integration"] != "mock" or arm["regimes"]["integration"] != "mock":
            raise ValueError("optimization measurements must be offline")
    vectors = []
    for old, new in zip(before["vectors"]["runs"], after["vectors"]["runs"], strict=True):
        keys = ("dimensions", "vectors", "rounds", "wire_sha256", "result_sha256")
        if any(old[key] != new[key] for key in keys):
            raise ValueError("vector workload or output changed")
        vectors.append(
            {key: new[key] for key in keys}
            | {
                "before_ms": {key: old[key] for key in ("p50_ms", "p95_ms")},
                "after_ms": {key: new[key] for key in ("p50_ms", "p95_ms")},
            }
        )
    old, new = before["regimes"], after["regimes"]
    regime_keys = ("study_sha256", "predictions_sha256", "evidence_sha256")
    if not vectors or any(not new.get(key) or old.get(key) != new[key] for key in regime_keys):
        raise ValueError("optimization comparison is missing evidence or regime outcomes changed")
    return {
        "vector_decoding": vectors,
        "regime_study": {key: new[key] for key in regime_keys}
        | {
            "before_cpu_ms": old["study_cpu_ms"],
            "after_cpu_ms": new["study_cpu_ms"],
        },
    }


def forecast_cells(study: dict[str, Any], report_digest: str) -> dict[str, Any]:
    if study.get("integration") != "mock" or digest(study) != report_digest:
        raise ValueError("forecast study does not match the offline benchmark")
    economy = study["held_out_economy"]
    counts: dict[str, Counter[str]] = {}
    for cell in study["evaluation"]["cells"]:
        if cell["economy"] == economy:
            paired = cell["paired_vs_last"]
            difference = paired["paired_mae_difference"]
            result = "incomplete"
            if paired["complete_comparison"] and difference is not None:
                delta = Decimal(difference)
                result = "lower_mae" if delta < 0 else "higher_mae" if delta > 0 else "tie"
            counts.setdefault(cell["method"], Counter())[result] += 1
    return {"held_out_economy": economy, "paired_cells_vs_last_available": counts}


def capability_evidence(
    core: dict[str, Any], data: dict[str, Any], pin: str, scenario_source: str | None = None
) -> dict[str, Any]:
    amount = data["amount"]
    if (amount.get("evidence_class"), amount.get("qualified"), amount["source"]["commit"]) != (
        "synthetic_benchmark",
        False,
        pin,
    ):
        raise ValueError("amount evidence must be a synthetic benchmark at the locked product commit")
    if any(data[name].get("integration") != "mock" for name in SUPPLEMENTS if name != "amount"):
        raise ValueError("supplemental measurements must be offline")
    reading = core["capabilities"]
    retrieval = data["retrieval"]
    regime = reading["market_regime"]
    forecast = data["forecast"]
    heldout = forecast_cells(data["forecast-study"], forecast["report_digest"]) if "forecast-study" in data else None
    scenarios = data.get("scenarios")
    scenario: dict[str, Any] = {"kind": "not_run", "observations": None}
    if scenarios is not None:
        if (
            scenarios.get("hypothetical") is not True
            or scenarios.get("evidence_class") != "synthetic_benchmark"
            or scenarios.get("judged") != "product"
            or not scenario_source
            or scenarios.get("source_sha256") != scenario_source
        ):
            raise ValueError("scenario replay must be synthetic and match the pinned artifact")
        scenario = {
            "kind": "pinned_product_software_on_synthetic_inputs",
            "observations": {
                "state": scenarios["state"], "commit": pin, "source_sha256": scenario_source,
                "cases": len(scenarios["rows"]), "mismatches": sum(bool(row["problems"]) for row in scenarios["rows"]),
                "latency_ms": None,
            },
        }  # fmt: skip
    return {
        "exact_amount": {
            "kind": "pinned_product_software_on_synthetic_inputs",
            "observations": {
                "state": amount["state"],
                "commit": pin,
                "digest": amount["digest"],
                "capabilities": [
                    {key: row[key] for key in ("capability", "cases", "with_hand_value", "report_digest")}
                    for row in amount["capabilities"]
                ],
                "latency_ms": None,
            },
        },
        "chart_reading": {
            "kind": "synthetic_native_table_fixture",
            "observations": [
                {key: row[key] for key in ("size", "queries", "table_only_median_ms", "combined_verified_table_cells")}
                for row in data["chart_image"]["runs"]
            ],
        },
        "question_routing": {"kind": "measured_rules_on_synthetic_inputs", "observations": reading["routing"]},
        "economic_retrieval": {
            "kind": "measured_synthetic_retrieval",
            "observations": {
                "questions": retrieval["questions"],
                "k": retrieval["k"],
                "context_byte_cap": retrieval["context_byte_cap"],
                "sizes": [
                    {
                        "sources": row["sources"],
                        "arms": {
                            name: {
                                key: arm[key]
                                for key in (
                                    "recall_at_5",
                                    "citation_support",
                                    "counterevidence",
                                    "unsupported_causal_claims",
                                    "latency_ms",
                                )
                            }
                            for name, arm in row["arms"].items()
                        },
                    }
                    for row in retrieval["comparisons"]
                ],
            },
        },
        "embedding": {
            "kind": "scripted_batch_and_measured_wire_decode",
            "observations": {
                "decoder": data["vectors"]["runs"],
                "batches": [row for row in reading["vector_processing"] if row["capability"] == "embedding"],
            },
        },
        "reranking": {
            "kind": "scripted_batches",
            "observations": [row for row in reading["vector_processing"] if row["capability"] == "reranking"],
        },
        "market_patterns": {"kind": "measured_synthetic_processing", "observations": data["patterns"]["runs"]},
        "market_regimes": {"kind": "measured_synthetic_fits_and_holdouts", "observations": regime},
        "macro_forecast": {
            "kind": "measured_synthetic_forecast_lab",
            "observations": forecast | {"heldout": heldout},
        },
        "scenario_analysis": scenario,
        "image_interpretation": {
            "kind": "scripted_ocr_with_measured_processing",
            "observations": data["chart_image"]["runs"],
        },
        "narrative_reasoning": {"kind": "scripted_claim_comparison", "observations": reading["explanation"]},
    }


def portfolio(directory: Path, baseline: Path | None = None) -> dict[str, Any]:
    """Extend the existing benchmark report with review targets and per-capability evidence."""
    core = build(directory)
    loaded = {name: _read(directory / f"{name}.json") for name in SUPPLEMENTS}
    for name in OPTIONAL_SUPPLEMENTS:
        path = directory / f"{name}.json"
        if path.is_file():
            loaded[name] = _read(path)
    data = {name: report for name, (report, _) in loaded.items()}
    policy, identity = _read(CONTRACTS)
    if policy["budget_status"] != "proposed" or policy["schema"] != "gefi.model.capability-rehearsal-contracts.v1":
        raise ValueError("expected proposed architecture contracts")
    locked, _ = _read(ROOT / "contracts" / "gefi-lock.json")
    if locked["base"]["commit"] != policy["pinned_product"]:
        raise ValueError("portfolio contracts need review for the current GeFi lock")
    measured = capability_evidence(core, data, policy["pinned_product"], policy["scenario_artifact_sha256"])
    if set(measured) != set(policy["capabilities"]):
        raise ValueError("portfolio capabilities and contracts must agree")
    paired = None
    baseline_hashes = {}
    if baseline:
        old = {name: _read(baseline / f"{name}.json") for name in ("vectors", "regimes")}
        paired = optimization_pairs(
            {name: item[0] for name, item in old.items()},
            {"vectors": data["vectors"], "regimes": _read(directory / "regimes.json")[0]},
        )
        baseline_hashes = {f"baseline_{name}": item[1] for name, item in old.items()}
    return {
        "schema": PORTFOLIO,
        "integration": "mock",
        "qualified": False,
        "pinned_product": policy["pinned_product"],
        "observed_product": policy["observed_product"],
        "contract_sha256": identity,
        "budget_status": policy["budget_status"],
        "report_generator": {
            "python": platform.python_version(),
            "system": platform.system(),
            "machine": platform.machine(),
        },
        "sources_sha256": (
            core["sources_sha256"] | {name: value[1] for name, value in loaded.items()} | baseline_hashes
        ),
        "capabilities": {
            name: contract
            | {
                "offline_evidence": measured[name],
                "live_selection": None,
                "enabled": False,
                "real_model_measurements": None,
                "measured_cost_per_accepted_microusd": None,
            }
            for name, contract in policy["capabilities"].items()
        },
        "runtime_comparison": core["runtime_comparison"],
        "runtime_fixture": core["local_software"]["runtime"],
        "paired_optimizations": paired,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--portfolio", action="store_true", help="add capability contracts and next-stage observations")
    parser.add_argument("--baseline", type=Path, help="directory with the before vector and regime benchmark JSON")
    args = parser.parse_args()
    if args.baseline and not args.portfolio:
        parser.error("--baseline requires --portfolio")
    report = portfolio(args.evidence, args.baseline) if args.portfolio else build(args.evidence)
    rendered = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.out:
        args.out.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()

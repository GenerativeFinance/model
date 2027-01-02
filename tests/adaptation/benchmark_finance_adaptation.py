"""Rehearse the finance diagnosis and tuning gate on public synthetic inputs."""

from __future__ import annotations

import argparse
import json
import tracemalloc
from decimal import Decimal
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from typing import Any

from adaptation.test_adaptation import manifest
from adaptation.test_diagnostics import case
from knowledge.benchmark_finance_ml import replay
from knowledge_support import NOW, H

from gefi_model.adaptation.contracts import AdaptationEvidence, Comparison
from gefi_model.adaptation.diagnostics import diagnose
from gefi_model.adaptation.gate import decide
from gefi_model.adaptation.improvement import Change, ImprovementExperiment, roll_back, rollback_manifest, try_out
from gefi_model.adaptation.study import compare
from gefi_model.canonical import digest, sha256_hex


def measure(count: int, repeats: int) -> dict[str, Any]:
    plan, protocol, primary, probes, findings, receipt = case(count)
    receipt_id = digest(receipt.to_wire())
    times = []
    identities = set()
    for _ in range(repeats):
        start = perf_counter_ns()
        report = diagnose(
            plan, protocol, primary, probes, findings, receipt_id=receipt_id, read_receipt=lambda _: receipt, now=NOW
        )
        times.append(perf_counter_ns() - start)
        identities.add(digest(report.to_wire()))
    tracemalloc.start()
    report = diagnose(
        plan, protocol, primary, probes, findings, receipt_id=receipt_id, read_receipt=lambda _: receipt, now=NOW
    )
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(identities) == 1
    guarded_tasks = tuple(
        task.model_copy(update={"protected": True}) if index % 8 == 7 else task for index, task in enumerate(plan.tasks)
    )
    comparison = plan.model_copy(update={"tasks": guarded_tasks, "comparisons": (
        Comparison(name="prompt", control=manifest().digest(), candidate=manifest("prompt").digest()),
        Comparison(name="context", control=manifest().digest(), candidate=manifest("knowledge_retrieval").digest()),
    )})  # fmt: skip
    results = {name: compare(comparison, name, primary, probe) for name, probe in probes.items()}
    assert all(result.protected_losses and result.disposition == "stop" for result in results.values())
    gate = decide(
        AdaptationEvidence(
            plan=plan, residuals=report.remedies, measured_arms=("base", "prompt", "knowledge_retrieval"),
            integration=plan.integration,
        ), decision_id="finance-diagnostic-study", author=plan.owner, decided_at=NOW,
    )  # fmt: skip
    state = {"prompt": H("prompt")}
    experiment = ImprovementExperiment(
        experiment_id="finance-prompt", author=plan.owner, error_family=report.remedies[0].family,
        remedy=report.remedies[0].remedy, hypothesis="Check the ideal-prompt remedy in a fresh paired experiment.",
        plan_digest=plan.digest(), changes=(Change(component="prompt", before=state["prompt"], after=H("improved")),),
        integration=plan.integration, registered_at=NOW,
    )  # fmt: skip
    rollback = rollback_manifest(experiment, state)
    restored = roll_back(rollback, try_out(experiment, state, rollback))
    assert restored == state
    assert gate.outcome == "no_go"
    return {
        "cases": count, "seeds": len(plan.seeds), "registered_runs": len(primary),
        "repetitions": repeats, "median_ms": round(median(times) / 1e6, 3), "peak_bytes": peak,
        "diagnostics_sha256": identities.pop(),
        "checks": {key: counts.to_wire() for key, counts in report.checks.items()},
        "runs": report.runs.to_wire(), "unattributed_failures": report.failed_runs_without_failed_check,
        "isolated_probes": {name: result.to_wire() for name, result in results.items()},
        "adapter_gate": gate.to_wire(), "rollback_sha256": rollback.digest(),
    }  # fmt: skip


def handoff(paths: list[Path]) -> dict[str, Any]:
    """Consume only redacted aggregate reports. These inputs confer no authority."""
    raw = [path.read_bytes() for path in paths]
    evaluation, patterns, regimes, forecasts = [json.loads(data) for data in raw]
    assert all(report["integration"] == "mock" for report in (evaluation, patterns, regimes, forecasts))
    pairs = evaluation["pairs"]
    shifted = patterns["summary"]["shifted"]
    assert regimes["qualifies"] == "nothing"
    assert forecasts["qualification"] == "unavailable"
    assert patterns["qualifies"] == "nothing"
    regime_report = regimes["report"]
    regime_receipt = regime_report["research_receipt"]
    if (
        digest(regime_report) != regimes["evidence_sha256"]
        or regime_receipt["format"] != "gefi.model.regime-research-receipt.v1"
        or regime_receipt["enabled"] is not False
        or regime_receipt["registry_status"] != "unavailable"
        or any(
            regime_receipt[field] != regime_report[field]
            for field in ("dataset_sha256", "study_sha256", "predictions_sha256", "label_sources")
        )
    ):
        raise ValueError("regime research receipt does not match the disabled study")
    trials = regime_receipt["trials"]
    if not trials or any(
        digest({key: value for key, value in trial.items() if key != "artifact_sha256"}) != trial["artifact_sha256"]
        for trial in trials
    ):
        raise ValueError("regime fold artifact digest mismatch")
    cells = forecasts["evaluation"]["cells"]
    late = [row for row in cells if row["horizon"] == "late" and row["vintage"] == "first_release"]
    scopes = {(c["economy"], c["cycle"], c["target"]) for c in late}
    selected = [
        min((row for row in late if (row["economy"], row["cycle"], row["target"]) == scope),
            key=lambda row: Decimal(row["metrics"]["coverage_adjusted_loss"]))["method"] for scope in sorted(scopes)
    ]  # fmt: skip
    return {
        "integration": "mock",
        "qualification": "unavailable",
        "raw_sha256": dict(zip(("evaluation", "patterns", "regimes", "forecasts"), map(sha256_hex, raw), strict=True)),
        "evaluation": {
            "cases": evaluation["cases"],
            "retrieval_extra_answers": pairs["retrieval_over_tools"]["net_on_decidable"],
            "specialist_extra_answers_over_retrieval": pairs["specialist_over_retrieval"]["net_on_decidable"],
        },
        "patterns": {
            "manifest": patterns["manifest_sha256"],
            "shifted_brier_improvements": shifted["forecast_status"]["positive_fixture_interval"],
            "shifted_economic_improvements": shifted["economic_status"].get("positive_fixture_interval", 0),
        },
        "regimes": {
            "evidence": regimes["evidence_sha256"],
            "disposition": regime_report["disposition"],
            "verified_fold_artifacts": len(trials),
        },
        "forecasts": {
            "report": digest(forecasts),
            "late_groups": len(scopes),
            "simpler_wins": sum(method != "ridge_lags" for method in selected),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, choices=range(1, 21), default=10)
    parser.add_argument("--reports", type=Path, nargs=4, metavar=("EVALUATION", "PATTERNS", "REGIMES", "FORECASTS"))
    args = parser.parse_args()
    result = {
        "integration": "mock",
        "diagnosis": [measure(count, args.repeats) for count in (32, 512)],
        "numeric_trials": replay(),
    }
    if args.reports:
        result["upstream_aggregates"] = handoff(args.reports)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

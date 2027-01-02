"""Public synthetic regime comparison and disabled-artifact resource measurements."""

from __future__ import annotations

import argparse
import json
import resource
import sys
import tracemalloc
from collections.abc import Callable, Iterable
from time import perf_counter_ns, process_time_ns
from typing import Any

from inference.regime_cases import fixture, transfer_fixture

from gefi_model.canonical import canonical_bytes, digest
from gefi_model.routing.regimes.candidates import Candidate, Control, ForwardFilter, Learner, Prediction
from gefi_model.routing.regimes.experiment import (
    Score,
    Study,
    TransferPlan,
    _fit_samples,
    _research_scores,
    evaluate,
    history,
)
from gefi_model.routing.regimes.features import FeaturePlan, FeatureRow
from gefi_model.routing.regimes.research import fit_tree, price_candidates


def _score_performance(
    fresh_scorer: Callable[[], Score],
    histories: Iterable[dict[int, FeatureRow]],
    start_slot: int,
    stop_slot: int,
) -> dict[str, Any]:
    samples: list[int] = []
    accepted = cpu = peak = 0
    missing = Prediction(None, None, "missing")
    for observed in histories:
        rows = tuple(observed.get(slot) for slot in range(start_slot, stop_slot))
        action = fresh_scorer()
        for row in rows:
            cpu_start, wall_start = process_time_ns(), perf_counter_ns()
            result = action(row) if row is not None else missing
            samples.append(perf_counter_ns() - wall_start)
            cpu += process_time_ns() - cpu_start
            accepted += result.state is not None
        memory_action = fresh_scorer()
        tracemalloc.start()
        for row in rows:
            if row is not None:
                memory_action(row)
        _, held_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        peak = max(held_peak, peak)
    samples.sort()
    return {
        "attempts": len(samples),
        "accepted": accepted,
        "p95_wall_us": round(samples[(95 * len(samples) + 99) // 100 - 1] / 1000, 3),
        "cpu_us_per_accepted": round(cpu / accepted / 1000, 3) if accepted else None,
        "peak_scoring_bytes": peak,
    }


def benchmark(*, transfer: bool = False, length: int | None = None) -> dict[str, Any]:
    plan, tapes = transfer_fixture(length or 360) if transfer else fixture(length or 180)
    start = process_time_ns()
    report = evaluate(plan, tapes)
    study_ms = (process_time_ns() - start) / 1e6
    artifact = next(
        Candidate.model_validate_json(canonical_bytes(item))
        for item in report["candidates"]
        if item["partition"] == "held_time" and item["method"] == "regularized_softmax"
    )
    fit = Learner.from_fit(artifact.parameters, plan.settings)
    slice_ = plan.folds[-1]
    started = process_time_ns()
    histories = [history(tape, plan.features) for tape in tapes]
    features_ms = (process_time_ns() - started) / 1e6
    factories: dict[str, Callable[[], Score]] = {
        "threshold": lambda: Control(plan.settings, False).push,
        "persistence": lambda: Control(plan.settings, True).push,
        "pooled": lambda: fit.push,
        "filtered": lambda: ForwardFilter(fit).push,
    }
    sizes = {
        "threshold": len(canonical_bytes(plan.settings.to_wire())),
        "persistence": len(canonical_bytes(plan.settings.to_wire())),
        "pooled": len(canonical_bytes(artifact.to_wire())),
        "filtered": len(canonical_bytes(artifact.model_copy(update={"method": "causal_change_filter"}).to_wire())),
    }
    timing = [
        {
            "arm": name,
            **_score_performance(scorer, histories, slice_.test_start, slice_.test_stop),
            "artifact_bytes": sizes[name],
        }
        for name, scorer in factories.items()
    ]
    ablation = None
    if transfer:
        legacy = plan.model_copy(update={"features": FeaturePlan(window=plan.features.window)})
        started = process_time_ns()
        comparison = evaluate(legacy, tapes)
        ablation = {
            "manifest": legacy.to_wire(),
            "cpu_ms": round((process_time_ns() - started) / 1e6, 2),
            "evidence_sha256": digest(comparison),
            "report": comparison,
        }
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "study_cpu_ms": round(study_ms, 2),
        "feature_cpu_ms": round(features_ms, 2),
        "peak_process_rss_mib": round(rss, 2),
        "arms": timing,
        "study_sha256": report["study_sha256"],
        "predictions_sha256": report["predictions_sha256"],
        "groups": report["groups"],
        "manifest": plan.to_wire(),
        "evidence_sha256": digest(report),
        "report": report,
        "legacy_feature_ablation": ablation,
    }


def research_benchmark(length: int, *, family_holdout: bool) -> dict[str, Any]:
    original, tapes = transfer_fixture(length)
    wire = original.to_wire()
    wire["research"] = TransferPlan(
        embargo_slots=original.features.window,
        held_asset="equity" if family_holdout else None,
        stress_start=(original.folds[-1].test_start + length) // 2,
    ).to_wire()
    study = Study.model_validate_json(canonical_bytes(wire))
    start_cpu, start_wall = process_time_ns(), perf_counter_ns()
    report = evaluate(study, tapes)
    wall_ns, cpu_ns = perf_counter_ns() - start_wall, process_time_ns() - start_cpu
    holdout = study.folds[-1]
    observed = {t.market.id: history(t, study.features) for t in tapes}
    pools = _fit_samples(study, holdout, tapes, observed)
    learn = [row for first, _ in pools.values() for row in first]
    calibration = [row for _, second in pools.values() for row in second]
    price, price_artifact = price_candidates(learn, calibration, study.settings)
    tree, tree_artifact = fit_tree(learn, calibration, study.settings)
    incumbent = next(
        Candidate.model_validate_json(canonical_bytes(item))
        for item in report["candidates"]
        if item["partition"] == holdout.id and item["method"] == "regularized_softmax"
    )
    pooled = Learner.from_fit(incumbent.parameters, study.settings)
    if price is None or tree is None:
        raise ValueError("the resource benchmark requires supported final-fold fits")
    tree_params = {k: v for k, v in tree_artifact.items() if k != "trials"}
    resources: dict[str, tuple[Callable[[], Score], dict[str, Any]]] = {
        "threshold": (lambda: Control(study.settings, False).push, study.settings.to_wire()),
        "pooled": (lambda: pooled.push, incumbent.to_wire()),
        "price_pooled": (lambda: _research_scores(price, tree)["price_pooled"], price_artifact),
        "price_filtered": (lambda: _research_scores(price, tree)["price_filtered"], price_artifact),
        "price_tree": (lambda: tree.push, tree_params),
    }
    timing = [
        {
            "arm": name,
            **_score_performance(scorer, observed.values(), holdout.test_start, holdout.test_stop),
            "serialized_bytes": len(canonical_bytes(parameters)),
        }
        for name, (scorer, parameters) in resources.items()
    ]
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    return {
        "integration": "mock",
        "qualifies": "nothing",
        "study_cpu_ms": round(cpu_ns / 1e6, 2),
        "study_wall_ms": round(wall_ns / 1e6, 2),
        "peak_process_rss_mib": round(rss, 2),
        "held_scoring": timing,
        "trial_receipt_bytes": len(canonical_bytes(report["research_receipt"])),
        "manifest": study.to_wire(),
        "evidence_sha256": digest(report),
        "report": report,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transfer", action="store_true", help="Run the weak-label and market-convention stress study")
    parser.add_argument("--research", choices=("market", "equity_family"), help="Run the embargoed study")
    parser.add_argument("--length", type=int, choices=(180, 360, 720), help="Scheduled slots per market")
    args = parser.parse_args()
    results = (
        research_benchmark(args.length or 720, family_holdout=args.research == "equity_family")
        if args.research
        else benchmark(transfer=args.transfer, length=args.length)
    )
    print(json.dumps(results, indent=2))

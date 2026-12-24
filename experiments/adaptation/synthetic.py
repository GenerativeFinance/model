"""Run all six arms on invented outcomes, to show the harness from start to finish.

No model runs and nothing is trained. Whether an arm passes a task is written in `PASSES` below, so the numbers say
nothing about any model. Everything is labelled `mock`, and the gate must therefore answer no-go.
"""

from __future__ import annotations

import json
import sys

from gefi_model.adaptation.contracts import ARMS, UNTRAINED, AdaptationEvidence, ExperimentPlan, ModelManifest, TaskRef
from gefi_model.adaptation.gate import decide
from gefi_model.adaptation.study import Run, collect, compare, residuals
from gefi_model.canonical import digest
from gefi_model.contracts.common import ResourceUsage

AT = "2026-12-24T00:00:00Z"
FAMILIES, PER_FAMILY = 16, 3
# The first family that each arm does not solve. Later families need more than the arm has.
PASSES = {
    "base": 2,
    "prompt": 3,
    "repository_retrieval": 11,
    "knowledge_retrieval": 13,
    "supervised": 13,
    "adapter": 14,
}


def manifests() -> list[ModelManifest]:
    """Each untrained arm adds one thing to the one before it. The trained arms start from the best untrained arm."""
    made, parts = [], dict[str, object]()
    data = digest("invented data")
    trained = {"dataset_digest": data, "training_seed": 1, "built_from": [f"dataset:{data}"]}
    added: dict[str, dict[str, object]] = {
        "base": {"prompt_digest": digest("plain")},
        "prompt": {"prompt_digest": digest("improved")},
        "repository_retrieval": {"repository_index_digest": digest("index")},
        "knowledge_retrieval": {"knowledge_digest": digest("knowledge"), "built_from": ["claim:invented"]},
        "supervised": {"trained_weights_digest": digest("invented weights"), **trained},
        "adapter": {"adapter_digest": digest("invented adapter"), **trained},
    }
    for arm in ARMS:
        fields = {**parts, **added[arm]}
        if arm in UNTRAINED:
            parts = fields
        common = {
            "manifest_id": f"synthetic-{arm}",
            "arm": arm,
            "model": {"model_id": "none", "revision": "invented", "weights_digest": None, "runtime": "none"},
            "tokenizer_digest": digest("none"),
            "code_sha": "0" * 40,
            "licence": {"licence_id": "none", "derivatives_allowed": None, "evidence_digest": None},
            "integration": "mock",
            "created_at": AT,
        }
        made.append(ModelManifest.model_validate_json(json.dumps({**common, **fields})))
    return made


def run(arm: ModelManifest, task: TaskRef, seed: int) -> Run:
    solved = int(task.family.removeprefix("family-")) < PASSES[arm.arm]
    usage = ResourceUsage(wall_ms=1, model_tokens=100, cost_microusd=0)
    return Run(task.task_digest, seed, "passed" if solved else "failed", usage)


def study() -> dict[str, object]:
    arms = {item.arm: item for item in manifests()}
    controls = {"prompt": "base", "repository_retrieval": "prompt", "knowledge_retrieval": "repository_retrieval"}
    pairs = [(arm, controls.get(arm, "knowledge_retrieval")) for arm in ARMS if arm != "base"]
    plan = {
        "plan_id": "synthetic-1",
        "owner": "knowledge-session",
        "evaluator": "synthetic-evaluator",
        "comparisons": [
            {"name": f"{new}-vs-{old}", "control": arms[old].digest(), "candidate": arms[new].digest()}
            for new, old in pairs
        ],
        "tasks": [
            {
                "task_digest": digest(["invented task", family, number]),
                "family": f"family-{family:02}",
                "slice": "typescript" if family % 2 else "python",
                "protected": family == 0,
            }
            for family in range(FAMILIES)
            for number in range(PER_FAMILY)
        ],
        "seeds": [1, 2, 3],
        "wave": 1,
        "max_waves": 1,
        "minimum_gain_bps": 500,
        "alpha_bps": 500,
        "budget_per_run": {
            **{"wall_seconds": 60, "cpu_seconds": 60, "memory_mb": 1024, "disk_mb": 0, "max_processes": 1},
            **{"output_bytes": 1000, "tool_calls": 0, "model_tokens": 500, "max_attempts": 1, "cost_microusd": 0},
        },
        "integration": "mock",
        "registered_at": AT,
    }
    registered = ExperimentPlan.model_validate_json(json.dumps(plan))
    done = collect(registered, arms.values(), run)
    results = tuple(
        compare(registered, pair.name, done[pair.control], done[pair.candidate]) for pair in registered.comparisons
    )
    best = done[arms["knowledge_retrieval"].digest()]

    def probe(first_unsolved: int) -> list[Run]:
        order = {task.task_digest: int(task.family.removeprefix("family-")) for task in registered.tasks}
        return [
            Run(
                item.task_digest,
                item.seed,
                "passed" if order[item.task_digest] < first_unsolved else "failed",
                item.usage,
            )
            for item in best
        ]

    left = residuals(registered, best, {"prompt": probe(13), "context": probe(15)})
    evidence = AdaptationEvidence(measured_arms=ARMS, plan=registered, results=results, residuals=left)
    decision = decide(evidence, decision_id="synthetic-1", author="knowledge-session", decided_at=AT)
    shown = ("comparison", "gain_bps", "interval_low_bps", "interval_high_bps", "p_ppm", "alpha_ppm", "disposition")
    return {
        "integration": "mock",
        "plan_digest": registered.digest(),
        "results": [{**{key: item.to_wire()[key] for key in shown}, "reasons": list(item.reasons)} for item in results],
        "residuals": [{"family": i.family, "remedy": i.remedy} for i in left if i.failures],
        "outcome": decision.outcome,
        "failed_prerequisites": [item.code for item in decision.failed_prerequisites],
    }


if __name__ == "__main__":
    sys.stdout.write(json.dumps(study(), indent=2, sort_keys=True) + "\n")

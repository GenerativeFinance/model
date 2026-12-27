"""A broken worker and a busy project, on one and on four simulated Macs: `gefi.model.reliability-comparison.v1`.

    gefi-model inference reliability --out experiments/capacity/reliability.json

The broken worker fails each inference job after five seconds. It is therefore always free, takes the next job and
spends its attempts. The question is how many tasks are lost for good, with and without the rule that lets it rest.
The second part asks what a project that queues everything at once does to another project of the same tenant. Speeds
are declared. Nothing here was measured on a Mac, and the result recommends no hardware.
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from typing import Any

from gefi_model.adapters.inference.capacity.compare import MODELS, RATES
from gefi_model.adapters.inference.capacity.fleet import configurations
from gefi_model.adapters.inference.capacity.health import Health
from gefi_model.adapters.inference.capacity.simulate import run, scenario, task_mix
from gefi_model.adapters.inference.profiling.canon import Record, ceil_div, seal

SCHEMA = "gefi.model.reliability-comparison.v1"
NAMES = ("one-48", "four-48")
SEEDS = tuple(range(1, 5))
BROKEN = {"at_ms": 1_800_000, "kind": "broken", "worker_id": "w1", "for_ms": 4 * 3_600_000}


def build(name: str, tasks: list[Record], *, health: bool, faults: Sequence[Record] = (), fair: bool = True) -> Record:
    hosts, workers, options = configurations()[name]
    return scenario(
        name=name,
        hosts=hosts,
        workers=workers,
        models=MODELS,
        tasks=tasks,
        rates=RATES,
        reviewers=len(tasks),
        faults=faults,
        fair=fair,
        health=asdict(Health()) if health else None,
        **options,
    )


def backlog(seed: int, count: int) -> list[Record]:
    return task_mix(seed=seed, count=count, mean_gap_ms=1, models=sorted(MODELS), accept_milli=600)


def two_projects(seed: int, count: int) -> list[Record]:
    few = task_mix(seed=seed + 1000, count=count // 10, mean_gap_ms=600_000, models=sorted(MODELS), accept_milli=600)
    return [
        *({**task, "project": "large"} for task in backlog(seed, count)),
        *({**task, "task_id": f"s{task['task_id']}", "project": "small"} for task in few),
    ]


def reuse_milli(loads: Record) -> int:
    """The share of inference jobs that found their model loaded and usable."""
    total = sum(loads[name] for name in ("resident", "cold", "swap", "clean"))
    return int(loads["resident"]) * 1000 // total if total else 0


def compare(*, seeds: Sequence[int] = SEEDS, count: int = 80, workers: Any = None) -> Record:
    arms = {"calm": (False, ()), "broken_no_rule": (False, (BROKEN,)), "broken_with_rule": (True, (BROKEN,))}
    raws = [
        build(name, backlog(seed, count), health=health, faults=faults)
        for name in NAMES
        for health, faults in arms.values()
        for seed in seeds
    ]
    raws += [
        build(name, two_projects(seed, count), health=False, fair=fair)
        for name in NAMES
        for fair in (True, False)
        for seed in seeds
    ]
    with ProcessPoolExecutor(workers) as pool:
        results = iter(list(pool.map(run, raws)))

    def mean(rows: Sequence[Record], pick: Any) -> int:
        return ceil_div(sum(pick(row) for row in rows), len(rows))

    broken: Record = {}
    for name in NAMES:
        broken[name] = {}
        for arm in arms:
            rows = [next(results) for _ in seeds]
            broken[name][arm] = {
                "planned": sum(row["tasks"]["planned"] for row in rows),
                "lost": sum(row["tasks"]["planned"] - row["tasks"]["finished"] for row in rows),
                "requeued": sum(row["recovery"]["requeued"] for row in rows),
                "rests": sum(row["recovery"].get("worker_rests", 0) for row in rows),
                "backlog_ms": mean(rows, lambda row: row["end_ms"]),
                "model_reuse_milli": mean(rows, lambda row: reuse_milli(row["loads"])),
                "unsafe": sum(sum(row["safety"].values()) for row in rows),
            }
    projects: Record = {}
    for name in NAMES:
        projects[name] = {}
        for arm in ("turns", "first_come"):
            rows = [next(results) for _ in seeds]
            projects[name][arm] = {
                "small_project_wait_p95_ms": mean(rows, lambda row: row["project_queue_p95_ms"]["small"]),
                "large_project_wait_p95_ms": mean(rows, lambda row: row["project_queue_p95_ms"]["large"]),
                "backlog_ms": mean(rows, lambda row: row["end_ms"]),
                "model_reuse_milli": mean(rows, lambda row: reuse_milli(row["loads"])),
            }
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "seeds": list(seeds),
            "tasks_per_run": count,
            "assumptions": {"fault": BROKEN, "rule": asdict(Health()), "models": MODELS},
            "broken_worker": broken,
            "projects": projects,
            "limits": [
                "declared speeds, equal for every machine",
                "a broken worker reports its failure; one that returns wrong answers is a matter for evaluation",
                "review never waits for a person",
            ],
            "decision": {"decision": "no_hardware_recommendation", "reason": "simulation_only"},
        }
    )

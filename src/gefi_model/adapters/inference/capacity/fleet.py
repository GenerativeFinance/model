"""One worker against one to four simulated Macs, on the same tasks: `gefi.model.fleet-comparison.v1`.

    gefi-model inference fleet --out experiments/capacity/fleet.json

`compare` asks what a second machine costs per accepted task. This asks how far work spreads: how much sooner a backlog
is finished, what is lost when a host fails, and what a tenant that floods the queue does to another one. Speeds are
declared and equal for all machines, reviewers are not the constraint, and nothing here was measured on a Mac.
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from gefi_model.adapters.inference.capacity.compare import GIB, HOST, MODELS, RATES, decide
from gefi_model.adapters.inference.capacity.simulate import run, scenario, task_mix
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, ceil_div, seal

SCHEMA = "gefi.model.fleet-comparison.v1"
CONTROL = "one-48"
SEEDS = tuple(range(1, 7))
RESERVED = 11 * GIB  # operating system, editor and margin, on every machine
CRASH = {"at_ms": 1_800_000, "kind": "crash", "worker_id": "w1", "for_ms": 1_800_000}
SHARED = [1000, 650]  # speed of each of two requests on one host: declared


def _host(memory_gib: int) -> Record:
    return {**HOST, "budget_bytes": memory_gib * GIB - RESERVED}


def _worker(host: str, models: Sequence[str] = ("coder", "planner")) -> Record:
    return {"host_id": host, "kinds": ["inference", "execution"], "slots": 1, "models": list(models)}


def configurations() -> dict[str, tuple[Record, Record, Record]]:
    def same(count: int, memory: int) -> tuple[Record, Record, Record]:
        names = "abcd"[:count]
        return {h: _host(memory) for h in names}, {f"w{i + 1}": _worker(h) for i, h in enumerate(names)}, {}

    pair = {"w1": _worker("a", ["coder"]), "w2": _worker("a", ["planner"])}
    return {
        CONTROL: same(1, 48),
        "one-48-two-workers": ({"a": _host(48)}, pair, {"batch_milli": SHARED}),
        "one-64-two-workers": ({"a": _host(64)}, pair, {"batch_milli": SHARED}),
        "48-and-24": ({"a": _host(48), "b": _host(24)}, {"w1": _worker("a"), "w2": _worker("b", ["planner"])}, {}),
        "two-48": same(2, 48),
        "three-48": same(3, 48),
        "four-48": same(4, 48),
        "four-24": same(4, 24),
    }


def build(name: str, *, seed: int, count: int = 150, faults: Sequence[Record] = ()) -> Record:
    """A backlog: all tasks are there at the start, so that the machines are the limit."""
    hosts, workers, options = configurations()[name]
    tasks = task_mix(seed=seed, count=count, mean_gap_ms=1, models=sorted(MODELS), accept_milli=600)
    return scenario(
        name=name,
        hosts=hosts,
        workers=workers,
        models=MODELS,
        tasks=tasks,
        rates=RATES,
        reviewers=count,
        faults=faults,
        **options,
    )


def flood(seed: int, *, fair: bool, count: int = 150) -> Record:
    """One tenant queues everything at once, another sends one task every ten minutes."""
    hosts, workers, _ = configurations()[CONTROL]
    options: Any = {"models": sorted(MODELS), "accept_milli": 600}
    many = task_mix(seed=seed, count=count, mean_gap_ms=1, **options)
    few = task_mix(seed=seed + 1000, count=count // 10, mean_gap_ms=600_000, **options)
    tasks = [{**t, "tenant": "large"} for t in many]
    tasks += [{**t, "task_id": f"s{t['task_id']}", "tenant": "small"} for t in few]
    return scenario(
        name="flood",
        hosts=hosts,
        workers=workers,
        models=MODELS,
        tasks=tasks,
        rates=RATES,
        reviewers=count,
        fair=fair,
    )


def least_ms(raw: Record) -> int:
    """No schedule can finish sooner: the work of each model over the workers that may run it, without any loading,
    waiting or slowdown. A quick estimate before a simulation, and a check of the simulation."""
    work: dict[str, int] = {}
    tests = 0
    for task in raw["tasks"]:
        model, tries = raw["models"][task["model"]], task["accepted"]
        used = tries.index(True) + 1 if True in tries else len(tries)
        once = ceil_div(task["prompt_tokens"] * 10**6, model["prefill_milli_tps"]) + ceil_div(
            task["output_tokens"] * 10**6, model["decode_milli_tps"]
        )
        work[task["model"]] = work.get(task["model"], 0) + once * used
        tests += task["test_ms"] * used
    slots = {name: sum(w["slots"] for w in raw["workers"].values() if name in w["models"]) for name in work}
    every = sum(w["slots"] for w in raw["workers"].values())
    bounds: list[int] = [(sum(work.values()) + tests) // every, *(work[name] // slots[name] for name in work)]
    return max(bounds)


def _run(raw: Record) -> Record | str:
    try:
        return run(raw)
    except Refusal as refusal:
        return refusal.reason


def _mean(values: Sequence[int]) -> int:
    return sum(values) // len(values)


def _economics(runs: Sequence[Record]) -> Record:
    accepted = sum(row["tasks"]["accepted"] for row in runs)
    costs = [row["cost_microusd"] for row in runs]
    compute = sum(row["hardware"] + row["energy"] for row in costs)
    total = sum(sum(row.values()) for row in costs)
    return {
        "accepted_tasks": accepted,
        "compute_microusd_per_accepted_task": ceil_div(compute, accepted) if accepted else None,
        "total_microusd_per_accepted_task": ceil_div(total, accepted) if accepted else None,
    }


def compare(*, seeds: Sequence[int] = SEEDS, count: int = 150, workers: Any = None) -> Record:
    names = list(configurations())
    calm = [build(name, seed=seed, count=count) for name in names for seed in seeds]
    crashed = [build(name, seed=seed, count=count, faults=[CRASH]) for name in names for seed in seeds]
    floods = [flood(seed, fair=fair, count=count) for fair in (True, False) for seed in seeds]
    with ProcessPoolExecutor(workers) as pool:
        results = list(pool.map(_run, calm + crashed + floods))

    size = len(seeds)
    runs: list[Record] = [r for r in results if not isinstance(r, str)]
    rows: Record = {}
    control: list[int] = []
    for index, name in enumerate(names):
        part = results[index * size : (index + 1) * size]
        hosts, spec, _ = configurations()[name]
        base = {"hosts": len(hosts), "workers": len(spec)}
        refused = [r for r in part if isinstance(r, str)]
        if refused:
            rows[name] = {**base, "status": "cannot_run", "reason": refused[0]}
            continue
        good = [r for r in part if not isinstance(r, str)]
        hit = [r for r in results[len(calm) + index * size :][:size] if not isinstance(r, str)]
        ends = [r["end_ms"] for r in good]
        control = control or ends
        speedups = [a * 1000 // b for a, b in zip(control, ends, strict=True)]
        rows[name] = {
            **base,
            "status": "ran",
            "backlog_ms": _mean(ends),
            "least_possible_ms": _mean([least_ms(raw) for raw in calm[index * size : (index + 1) * size]]),
            "speedup_milli": {"mean": _mean(speedups), "lowest": min(speedups), "highest": max(speedups)},
            "speedup_per_host_milli": _mean(speedups) // len(hosts),
            "model_loads": _mean([r["loads"]["cold"] + r["loads"]["swap"] for r in good]),
            "energy_mj": _mean([r["energy_mj"] for r in good]),
            "declared_economics": _economics(good),
            "with_crash": {
                "backlog_ms": _mean([r["end_ms"] for r in hit]),
                "requeued": sum(r["recovery"]["requeued"] for r in hit),
                "unfinished": sum(r["tasks"]["planned"] - r["tasks"]["finished"] for r in hit),
                "declared_economics": _economics(hit),
            },
            "unsafe": sum(sum(r["safety"].values()) for r in [*good, *hit]),
            "run_digests": [r["digest"] for r in good],
        }
    tail = [r for r in results[len(calm) + len(crashed) :] if not isinstance(r, str)]
    turns = {}
    for label, both in (("turns", tail[:size]), ("first_come", tail[size:])):
        turns[label] = {
            "small_tenant_wait_p95_ms": _mean([r["tenant_queue_p95_ms"]["small"] for r in both]),
            "large_tenant_wait_p95_ms": _mean([r["tenant_queue_p95_ms"]["large"] for r in both]),
            "backlog_ms": _mean([r["end_ms"] for r in both]),
            "reloads_for_isolation": _mean([r["loads"]["clean"] for r in both]),
        }
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "control": CONTROL,
            "seeds": list(seeds),
            "tasks_per_run": count,
            "assumptions": {
                "host": HOST,
                "reserved_bytes": RESERVED,
                "models": MODELS,
                "rates": RATES,
                "two_requests_on_one_host_milli": SHARED,
                "crash": CRASH,
            },
            "configurations": rows,
            "tenants": turns,
            "limits": [
                "declared speeds, equal for every machine and memory size",
                "network, heat and memory bandwidth are not modelled",
                "review never waits for a person",
                "two test runs on one host do not slow each other down",
                "a job that starts alone keeps its full speed when another joins",
            ],
            "decision": decide(runs),
        }
    )

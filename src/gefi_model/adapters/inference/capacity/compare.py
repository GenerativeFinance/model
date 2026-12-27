"""Compare topologies on the same task mixes and state what the evidence allows.

    gefi-model inference capacity --out experiments/capacity/simulated.json

The decision is `keep_single_host` unless measured, independently assessed evidence says otherwise. Simulation alone can
show that a topology is worse or not worth measuring; it can never support buying hardware.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from gefi_model.adapters.inference.capacity.simulate import SCHEMA as RUN_SCHEMA
from gefi_model.adapters.inference.capacity.simulate import run, scenario, task_mix
from gefi_model.adapters.inference.profiling.canon import Record, check_seal, seal
from gefi_model.routing.gate import SCHEMA as ASSESSMENT_SCHEMA
from gefi_model.routing.gate import sign_test

SCHEMA = "gefi.model.capacity-comparison.v1"
CONTROL = "single-sequential"
GIB = 1 << 30
# Declared assumptions, not measurements and not quotes. `budget_bytes` is a 48 GiB machine
# less 11 GiB for the OS, editor and margin.
HOST = {
    "budget_bytes": 37 * GIB,
    "load_bytes_per_s": 3 * 10**9,
    "idle_mw": 8_000,
    "active_mw": 60_000,
    "price_microusd": 2_000 * 10**6,
    "lifetime_s": 3 * 365 * 86_400,
}
MODELS = {
    "planner": {
        "weight_bytes": 6 * GIB,
        "run_bytes": 2 * GIB,
        "prefill_milli_tps": 600_000,
        "decode_milli_tps": 45_000,
    },
    "coder": {"weight_bytes": 18 * GIB, "run_bytes": 2 * GIB, "prefill_milli_tps": 500_000, "decode_milli_tps": 60_000},
}
RATES = {
    "electricity_microusd_per_kwh": 250_000,
    "review_microusd_per_hour": 100 * 10**6,
    "delay_microusd_per_hour": 10**6,
}
LOADS_MS = (900_000, 600_000, 420_000, 300_000, 240_000, 210_000)
DELAY_PRICES = (0, 10**5, 10**6, 10**7)  # what one hour of waiting for one task is worth; decides the answer
SEEDS = tuple(range(1, 9))


def topologies() -> Record:
    def worker(
        host: str,
        kinds: Sequence[str] = ("inference", "execution"),
        slots: int = 1,
        models: Any = ("planner", "coder"),
    ) -> Record:
        return {
            "host_id": host,
            "kinds": list(kinds),
            "slots": slots,
            "models": list(models) if "inference" in kinds else [],
        }

    one, two = {"a": HOST}, {"a": HOST, "b": HOST}
    return {
        CONTROL: (one, {"w1": worker("a")}, {}),
        "single-sequential-fifo": (one, {"w1": worker("a")}, {"policy": "fifo"}),
        "single-test-worker": (one, {"infer": worker("a", ["inference"]), "tests": worker("a", ["execution"])}, {}),
        "single-parallel-requests": (
            one,
            {"infer": worker("a", ["inference"], 2), "tests": worker("a", ["execution"])},
            {"batch_milli": [1000, 650]},
        ),
        "single-one-model": (one, {"w1": worker("a", models=["coder"])}, {"only_model": "coder"}),
        "two-hosts-test-worker": (two, {"infer": worker("a", ["inference"]), "tests": worker("b", ["execution"])}, {}),
        "two-hosts-independent": (two, {"w1": worker("a"), "w2": worker("b")}, {}),
        "two-hosts-model-each": (two, {"w1": worker("a", models=["planner"]), "w2": worker("b", models=["coder"])}, {}),
    }


def build(
    name: str, *, seed: int, gap_ms: int, count: int = 150, reviewers: int = 1, faults: Sequence[Record] = ()
) -> Any:
    hosts, workers, options = topologies()[name]
    options = dict(options)
    tasks = task_mix(seed=seed, count=count, mean_gap_ms=gap_ms, models=sorted(MODELS), accept_milli=600)
    only = options.pop("only_model", None)
    if only:
        tasks = [{**task, "model": only} for task in tasks]
    return scenario(
        name=name,
        hosts=hosts,
        workers=workers,
        models=MODELS,
        tasks=tasks,
        rates=RATES,
        reviewers=reviewers,
        faults=faults,
        **options,
    )


def _job(arguments: tuple[str, Record]) -> Record:
    return run(build(arguments[0], **arguments[1]))


def _mean(values: Sequence[Any]) -> int | None:
    return sum(values) // len(values) if values and None not in values else None


def _summary(runs: list[Record]) -> Record:
    return {
        "runs": len(runs),
        "unfinished_tasks": sum(r["tasks"]["planned"] - r["tasks"]["finished"] for r in runs),
        "task_p95_ms": _mean([r["task_ms"]["p95"] for r in runs]),
        "inference_queue_p95_ms": _mean([r["queue_ms"]["inference"]["p95"] for r in runs]),
        "test_queue_p95_ms": _mean([r["queue_ms"]["execution"]["p95"] for r in runs]),
        "review_wait_p95_ms": _mean([r["review_wait_ms"]["p95"] for r in runs]),
        "model_loads": sum(r["loads"]["cold"] + r["loads"]["swap"] + r["loads"]["clean"] for r in runs),
        "energy_mj": sum(r["energy_mj"] for r in runs),
        "utilization_milli": _mean([max(r["utilization_milli"].values()) for r in runs]),
        "microusd_per_accepted_task": _mean([r["microusd_per_accepted_task"] for r in runs]),
        "unsafe": sum(sum(r["safety"].values()) for r in runs),
    }


def _paired(control: list[Record], other: list[Record], key: Callable[[Record], int]) -> Record:
    pairs = [(key(a), key(b)) for a, b in zip(control, other, strict=False)]
    better, worse = sum(b < a for a, b in pairs), sum(b > a for a, b in pairs)
    p = sign_test(better, worse)
    return {"better": better, "worse": worse, "tied": len(pairs) - better - worse, "p": [p.numerator, p.denominator]}


def decide(
    runs: list[Record], assessments: Sequence[Record] = (), *, skills: Sequence[str] = (), candidate: str | None = None
) -> Record:
    """`assessments` are gate results that compared `candidate` with the single host, one for every skill in the mix."""
    if any(check_seal(r, RUN_SCHEMA)["safety"][key] for r in runs for key in r["safety"]):
        return {"decision": "keep_single_host", "reason": "unsafe_run"}
    proofs = {check_seal(a, ASSESSMENT_SCHEMA)["skill"]: a for a in assessments}
    if not proofs:
        return {"decision": "keep_single_host", "reason": "simulation_only"}
    if (
        not skills
        or set(skills) - set(proofs)
        or any(
            (a["outcome"], a["evidence_class"], a["control"], a["candidate"])
            != ("enable", "measured", CONTROL, candidate)
            for a in proofs.values()
        )
    ):
        return {"decision": "keep_single_host", "reason": "gate_not_cleared"}
    return {"decision": "candidate_for_human_review", "reason": "measured_gate_cleared", "candidate": candidate}


def _cost(run_: Record, delay_microusd_per_hour: int) -> int:
    """Cost per accepted task of a finished run at another price for an hour of waiting."""
    parts, price = run_["cost_microusd"], RATES["delay_microusd_per_hour"]
    total = parts["hardware"] + parts["energy"] + parts["review"] + parts["delay"] * delay_microusd_per_hour // price
    return int(total // max(1, run_["tasks"]["accepted"]))


def _break_even(points: list[tuple[list[Record], list[Record]]], delay_microusd_per_hour: int) -> int | None:
    """Lowest single-host utilization where two hosts are cheaper in a paired test, there and at every higher load."""
    found = None
    for one, two in reversed(points):
        paired = _paired(one, two, lambda r: _cost(r, delay_microusd_per_hour))
        if paired["better"] <= paired["worse"] or 20 * paired["p"][0] > paired["p"][1]:
            break
        found = _summary(one)["utilization_milli"]
    return found


def compare(
    *,
    seeds: Sequence[int] = SEEDS,
    count: int = 150,
    loads: Sequence[int] = LOADS_MS,
    gap_ms: int = 300_000,
    workers: Any = None,
) -> Record:
    names = list(topologies())
    base = [(name, {"seed": seed, "gap_ms": gap_ms, "count": count}) for name in names for seed in seeds]
    # Enough reviewers that machines, not people, are the constraint: the case that favours a second host most.
    sweep = [
        (name, {"seed": seed, "gap_ms": gap, "count": count, "reviewers": 8})
        for gap in loads
        for name in (CONTROL, "two-hosts-independent")
        for seed in seeds
    ]
    with ProcessPoolExecutor(workers) as pool:
        results = list(pool.map(_job, base + sweep, chunksize=2))
    runs = {name: results[i * len(seeds) : (i + 1) * len(seeds)] for i, name in enumerate(names)}
    rest, points, sweeps = results[len(base) :], [], []
    for index, gap in enumerate(loads):
        one, two = (rest[(2 * index + k) * len(seeds) : (2 * index + k + 1) * len(seeds)] for k in (0, 1))
        sweeps.append((one, two))
        points.append(
            {
                "mean_gap_ms": gap,
                "single": _summary(one),
                "two_hosts": _summary(two),
                "cost": _paired(one, two, lambda r: r["microusd_per_accepted_task"]),
            }
        )
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "control": CONTROL,
            "seeds": list(seeds),
            "tasks_per_run": count,
            "mean_gap_ms": gap_ms,
            "assumptions": {"host": HOST, "models": MODELS, "rates": RATES},
            "topologies": {
                name: {
                    **_summary(items),
                    "run_digests": [r["digest"] for r in items],
                    **(
                        {}
                        if name == CONTROL
                        else {
                            "against_control": {
                                "cost": _paired(runs[CONTROL], items, lambda r: r["microusd_per_accepted_task"]),
                                "task_p95": _paired(runs[CONTROL], items, lambda r: r["task_ms"]["p95"]),
                            }
                        }
                    ),
                }
                for name, items in runs.items()
            },
            "load_sweep": points,
            "break_even": [
                {"delay_microusd_per_hour": price, "single_host_utilization_milli": _break_even(sweeps, price)}
                for price in DELAY_PRICES
            ],
            "limits": [
                "declared speeds, power, prices and value of delay",
                "acceptance does not depend on the model or topology",
                "network and thermal effects are not modelled",
            ],
            "decision": decide([r for items in runs.values() for r in items]),
        }
    )

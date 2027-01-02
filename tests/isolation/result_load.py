"""Time result finalization and replay on a synthetic runner and a private SQLite journal."""

import argparse
import json
import platform
import sqlite3
from collections.abc import Callable
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from isolation.bench import FIXED, Bench
from isolation.test_runner import Script, approved

from gefi_model.runner.boundary import TestDouble
from gefi_model.runner.images import MOUNT_POINTS


def measure(operation: Callable[[int], None], count: int) -> dict[str, int | float]:
    samples = []
    for index in range(count):
        started = perf_counter_ns()
        operation(index)
        samples.append(perf_counter_ns() - started)
    ranked = sorted(samples)
    return {
        "samples": count,
        "p50_ms": ranked[ceil(count * 0.50) - 1] / 1e6,
        "p95_ms": ranked[ceil(count * 0.95) - 1] / 1e6,
        "p99_ms": ranked[ceil(count * 0.99) - 1] / 1e6,
        "operations_per_second": count * 1e9 / sum(samples),
    }


def run(folder: Path, history: int, cold: int, repeats: int) -> dict[str, object]:
    root = folder / "image"
    for name in MOUNT_POINTS:
        (root / name).mkdir(parents=True)
    script = Script()
    bench = Bench(folder, TestDouble(script), root)
    supervisor = bench.supervisor
    try:
        for index in range(history):
            key = bench.key(f"history-{index}")
            run_id, _ = supervisor.journal.begin(key)
            receipt = {"run_id": run_id, "request_digest": key.request_digest, "state": "refused"}
            assert supervisor.journal.finish(run_id, receipt)

        manifest = bench.manifest()
        tickets = [bench.ticket({"app/calc.py": FIXED}, manifest) for _ in range(cold)]

        def finish(index: int) -> None:
            record = supervisor.run(bench.key(f"cold-{index}"), tickets[index], manifest)
            assert record.receipt["state"] == "exited"

        cold_times = measure(finish, cold)
        executor, request, blobs = approved(bench, {"app/calc.py": FIXED})
        first = executor.execute(request, blobs)
        assert first.status == "succeeded"

        def replay(_: int) -> None:
            assert executor.execute(request, blobs) == first

        replay_times = measure(replay, repeats)
        assert script.calls == cold + 1
        assert supervisor.journal.verify(supervisor.journal.head()) == supervisor.journal.head()
        return {
            "integration": "mock",
            "python": platform.python_version(),
            "platform": platform.platform(),
            "sqlite": sqlite3.sqlite_version,
            "history_rows": history,
            "cold_supervisor_run": cold_times,
            "warm_executor_replay": replay_times,
            "guest_calls": script.calls,
        }
    finally:
        supervisor.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=int, default=1000)
    parser.add_argument("--cold", type=int, default=30)
    parser.add_argument("--repeats", type=int, default=1000)
    args = parser.parse_args()
    if args.history < 0 or min(args.cold, args.repeats) < 1:
        parser.error("history must be nonnegative and sample counts must be positive")
    with TemporaryDirectory(prefix="gefi-result-load-") as directory:
        print(json.dumps(run(Path(directory), args.history, args.cold, args.repeats), indent=2))


if __name__ == "__main__":
    main()

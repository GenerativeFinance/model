"""Measure study authorization, synthetic cancellation and recovery at 1, 10 and 100 parents.

Run offline with: PYTHONPATH=tests uv run python -m isolation.benchmark_research
"""

from __future__ import annotations

import json
import math
import multiprocessing
import statistics
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from time import perf_counter, sleep
from typing import Any
from unittest.mock import patch

from isolation.research_support import COMPANY, OUTPUT, ResearchDesk
from isolation.test_research_isolation import _interrupt

from gefi_model.runner.boundary import GuestResult, GuestSpec, StopReason

SAMPLES = 30
POLL_SECONDS = 0.01


def summary(samples: list[float]) -> dict[str, float]:
    return {
        "median_ms": round(statistics.median(samples) * 1000, 3),
        "p95_ms": round(sorted(samples)[math.ceil(len(samples) * 0.95) - 1] * 1000, 3),
    }


def measure(path: Path, count: int) -> dict[str, Any]:
    desk = ResearchDesk(path)
    plan = desk.plan(count=count, retain=True)
    authority = desk.authority()
    audited, no_parents, polls = [], [], []
    for _ in range(SAMPLES):
        started = perf_counter()
        with desk.world.ledger.decision("benchmark_baseline"):
            pass
        no_parents.append(perf_counter() - started)
        started = perf_counter()
        with authority.permit(COMPANY, plan, "start"):
            pass
        audited.append(perf_counter() - started)
        started = perf_counter()
        assert authority.stop(plan) is None
        polls.append(perf_counter() - started)

    with closing(desk.runner(plan)) as runner:
        predecessor = runner.run(COMPANY, plan, "checkpoint").receipt["request_sha256"]
    process = multiprocessing.get_context("fork").Process(target=_interrupt, args=(desk, plan, predecessor))
    process.start()
    process.join(20)
    if process.is_alive():
        process.kill()
        process.join()
        raise RuntimeError("interruption did not reach the synthetic guest")
    assert process.exitcode == 73
    started = perf_counter()
    with closing(desk.runner(plan)) as restarted:
        recovered = perf_counter() - started
        assert len(restarted.recovered) == 1
        started = perf_counter()
        assert restarted.run(COMPANY, plan, "resumed", checkpoint=predecessor).payload == OUTPUT
        resumed = perf_counter() - started

    ready = Event()

    def loop(spec: GuestSpec, stop: StopReason) -> GuestResult:
        ready.set()
        while (reason := stop()) is None:
            sleep(POLL_SECONDS)
        return GuestResult(reason, None)

    with closing(desk.runner(plan, answer_with=loop)) as runner, ThreadPoolExecutor(1) as pool:
        active = pool.submit(runner.run, COMPANY, plan, "revocation")
        assert ready.wait(20)
        desk.world.revoke(plan.parents[-1].grant)
        revoked = perf_counter()
        result = active.result(timeout=5)
        stopped = perf_counter()
        assert result.payload is None
        assert result.receipt["reason"] == "grant_revoked"

    late = desk.plan(count=count, retain=True)
    withdrawn_after_cleanup = 0.0
    with closing(desk.runner(late)) as runner:
        clean = runner._clean

        def finish_inputs(run_id: str, *, discard_artifact: bool) -> None:
            nonlocal withdrawn_after_cleanup
            clean(run_id, discard_artifact=discard_artifact)
            if not withdrawn_after_cleanup:
                desk.world.revoke(late.parents[-1].grant)
                withdrawn_after_cleanup = perf_counter()

        with patch.object(runner, "_clean", finish_inputs):
            result = runner.run(COMPANY, late, "after-cleanup")
            withheld = perf_counter()
        assert result.payload is None
        assert result.receipt["reason"] == "grant_revoked"
        assert withdrawn_after_cleanup > 0

    return {
        "integration": "mock",
        "parents": count,
        "samples": SAMPLES,
        "empty_audited_decision": summary(no_parents),
        "authorization": summary(audited),
        "active_poll": summary(polls),
        "configured_poll_ms": POLL_SECONDS * 1000,
        "revocation_to_withheld_ms": round((stopped - revoked) * 1000, 3),
        "cleanup_revocation_to_withheld_ms": round((withheld - withdrawn_after_cleanup) * 1000, 3),
        "restart_and_orphan_cleanup_ms": round(recovered * 1000, 3),
        "checkpoint_resume_ms": round(resumed * 1000, 3),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="study-262-benchmark-") as work:
        for size in (1, 10, 100):
            print(json.dumps(measure(Path(work) / str(size), size), sort_keys=True), flush=True)

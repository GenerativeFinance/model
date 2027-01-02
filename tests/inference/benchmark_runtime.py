"""Measure the guarded session over a scripted Unix-socket server. integration: mock."""

from __future__ import annotations

import json
import time
from contextlib import closing
from pathlib import Path

from inference import support as s
from inference import test_llama_transport as fixture

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, percentile
from gefi_model.adapters.inference.profiling.measure import throughput_milli
from gefi_model.adapters.inference.session import InferenceSession

SAMPLES = 100
COLD_LOADS = 5


def clock_us() -> int:
    return time.monotonic_ns() // 1000


def distribution(values: list[int]) -> Record:
    return {"p50": percentile(values, 500), "p95": percentile(values, 950)}


def cancel(session: InferenceSession) -> int:
    with closing(session.stream(s.ask("hang_after_text"), request_id="cancel")) as events:
        # A timer can fire during prompt counting on a slow host. Wait for a real generation event.
        if next(events) != {"provisional": "pending"}:
            raise RuntimeError("the scripted cancellation case did not reach generation")
        session.cancel(request_id="cancel")
        try:
            next(events)
        except Refusal as refusal:
            if refusal.reason != "cancelled":
                raise
        else:
            raise RuntimeError("the cancellation returned another event")
    seen = json.loads(session.log.path.read_text().splitlines()[-1])
    delay: int = seen["stream"]["stop_us"]
    return delay


def run() -> Record:
    fixture.FAKE = Path(__file__).with_name("fake_llama_server.py")
    harness = fixture.LlamaCpp()
    harness.setUp()
    session: InferenceSession = harness.session()
    session.clock_us = clock_us
    try:
        cold, warm = [], []
        for trial in range(COLD_LOADS):
            began = clock_us()
            load = session.load()
            cold.append(clock_us() - began)
            if trial < COLD_LOADS - 1:
                session.unload()
        request = s.ask("benchmark", max_output_tokens=201)
        for _ in range(SAMPLES):
            response = session.generate(request)
            assert response["result"]["text"] == " synthetic" * 200
            assert response["usage"]["completion_tokens"] == 201
            warm.append(response["usage"])
        delay = cancel(session)
        assert session.generate(request)["result"] == response["result"]
        return {
            "integration": "mock",
            "cold_loads": COLD_LOADS,
            "warm_requests": SAMPLES,
            "cold_load_us": distribution(cold),
            "warm_first_token_us": distribution([row["first_token_us"] for row in warm]),
            "warm_latency_us": distribution([row["latency_us"] for row in warm]),
            "scripted_tokens_per_sec_milli": distribution(
                [rate for row in warm if (rate := throughput_milli(row)) is not None]
            ),
            "load_peak_memory_bytes": load["peak_memory_bytes"],
            "warm_peak_memory_bytes": max((row["peak_memory_bytes"] or 0 for row in warm), default=0) or None,
            "peak_memory_source": load["peak_memory_source"],
            "cancel_to_end_us": delay,
        }
    finally:
        session.unload()
        harness.doCleanups()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))

"""Workload measurement `gefi.model.measurement.v1`: cold load, warm repeats, then a sustained loop.

The harness drives an inference session (`adapters.inference.session`) and a pressure sampler. It stops at the first
pressure, swap or thermal breach and records why. The class of the receipt is decided here, not by the caller:
`measured` needs a real adapter and a probed host, anything else is `synthetic`, and a synthetic receipt can never open
a route. Statistics are recomputed by `verify`, so an edited number is found even if the digest was recomputed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from gefi_model.adapters.inference.profiling.approval import pressure_reasons
from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    check_seal,
    need_int,
    need_keys,
    percentile,
    seal,
    when,
)
from gefi_model.adapters.inference.profiling.hardware import host_digest

SCHEMA = "gefi.model.measurement.v1"
PROTOCOL = {
    "warm_repeats": 5,
    "sustained_us": 30 * 60 * 10**6,
    "drift_window": 10,
    "max_drift_milli": 150,
    "max_requests": 20000,
}
SAMPLE = ("prompt_tokens", "completion_tokens", "first_token_us", "latency_us")


def first_tokens(samples: Any) -> list[int]:
    """The times to the first token, or none at all: with some missing, the rest would look better than the whole."""
    found = [item["first_token_us"] for item in samples]
    return [] if None in found else found


def throughput_milli(sample: Record) -> int | None:
    """Decode throughput in thousandths of a token per second; the first token is prompt work and is left out."""
    if sample["first_token_us"] is None:
        return None
    decode = sample["latency_us"] - sample["first_token_us"]
    return (
        (sample["completion_tokens"] - 1) * 10**9 // decode if decode > 0 and sample["completion_tokens"] > 1 else None
    )


def summarize(warm: Any, sustained: Any, protocol: Record) -> Record:
    rates = [rate for rate in map(throughput_milli, sustained) if rate is not None]
    window, drift = protocol["drift_window"], None
    if len(rates) >= 2 * window:
        first, last = percentile(rates[:window], 500), percentile(rates[-window:], 500)
        drift = (first - last) * 1000 // first if first and last is not None else None
    return {
        "warm_first_token_us_p50": percentile(first_tokens(warm), 500),
        "warm_latency_us_p50": percentile([s["latency_us"] for s in warm], 500),
        "sustained_requests": len(sustained),
        "sustained_first_token_us_p50": percentile(first_tokens(sustained), 500),
        "sustained_first_token_us_p95": percentile(first_tokens(sustained), 950),
        "sustained_latency_us_p95": percentile([s["latency_us"] for s in sustained], 950),
        "sustained_throughput_milli_p50": percentile(rates, 500),
        "throughput_drift_milli": drift,
    }


def _status(aborted: Any, summary: Record, protocol: Record, sustained_us: int) -> Any:
    if aborted:
        return "aborted"
    drift = summary["throughput_drift_milli"]
    if drift is None or sustained_us < protocol["sustained_us"]:
        return "incomplete"
    return "unstable" if drift > protocol["max_drift_milli"] else "complete"


def run(
    session: Any,
    *,
    profile: Record,
    hardware: Record,
    requests: Any,
    clock_us: Callable[[], int],
    sample: Callable[[], Record],
    observed_at: str,
    source_revision: str,
    protocol: Record | None = None,
    data_class: str | None = None,
) -> Record:
    """Measure one approved profile. `requests` is a fixed, non-empty list, used in order and repeated. `data_class` is
    that of the most sensitive request."""
    protocol = {**PROTOCOL, **(protocol or {})}
    need_keys(protocol, "protocol", tuple(PROTOCOL))
    for name, value in protocol.items():
        need_int(value, name, 1)
    when(observed_at, "observed_at")
    if not requests:
        raise Refusal("measurement_requests_missing")
    description = session.describe()
    if description["profile_digest"] != profile["digest"] or host_digest(hardware) != profile["host_digest"]:
        raise Refusal("measurement_profile_mismatch")
    real = description["measurement"] == "measured" and hardware["evidence_class"] == "observed"
    pressures: list[Record] = []
    warm: list[Record] = []
    sustained: list[Record] = []
    peaks: list[int] = []
    aborted, load, elapsed = None, None, 0

    def observe() -> None:
        pressures.append(sample())
        reasons = pressure_reasons(profile["stop"], pressures[-1], pressures[0]["swap_used_bytes"])
        if reasons:
            raise Refusal("stop:" + ",".join(reasons))

    def one(index: int, into: list[Record]) -> None:
        usage = session.generate(requests[index % len(requests)], data_class=data_class)["usage"]
        into.append({name: usage[name] for name in SAMPLE})
        if usage["peak_memory_bytes"] is not None:
            peaks.append(usage["peak_memory_bytes"])
        observe()

    try:
        observe()
        load = session.load()
        if load["peak_memory_bytes"] is not None:
            peaks.append(load["peak_memory_bytes"])
        observe()
        for _ in range(protocol["warm_repeats"]):
            one(0, warm)
        start = clock_us()
        while elapsed < protocol["sustained_us"] and len(sustained) < protocol["max_requests"]:
            one(len(sustained), sustained)
            elapsed = clock_us() - start
    except Refusal as refusal:
        aborted = refusal.reason
    finally:
        session.unload()
    summary = summarize(warm, sustained, protocol)
    peak, estimate = max(peaks, default=None), profile["memory_plan"]["gpu_required_bytes"]
    swaps = [p["swap_used_bytes"] for p in pressures if p["swap_used_bytes"] is not None]
    limits = [p["speed_limit_pct"] for p in pressures if p["speed_limit_pct"] is not None]
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "measured" if real else "synthetic",
            "observed_at": observed_at,
            "source_revision": source_revision,
            "profile_digest": profile["digest"],
            "host_digest": profile["host_digest"],
            "entry_digest": profile["entry_digest"],
            "runtime": profile["runtime"],
            "limits": profile["limits"],
            "protocol": protocol,
            "status": _status(aborted, summary, protocol, elapsed),
            "aborted": aborted,
            # The OS page cache is not purged, so a "cold" load is a new process, not necessarily a cold disk.
            "cold_load": None
            if load is None
            else {"kind": "new_process_page_cache_unknown", "load_us": load["load_us"]},
            "warm": warm,
            "sustained": sustained,
            "sustained_us": elapsed,
            "summary": summary,
            "memory": {
                "estimated_gpu_bytes": estimate,
                "observed_peak_bytes": peak,
                "observed_minus_estimated_bytes": None if peak is None else peak - estimate,
                "peak_source": load["peak_memory_source"] if load else None,
            },
            "pressure": {
                "samples": len(pressures),
                "worst_level": max(
                    (p["level"] for p in pressures),
                    default="unknown",
                    key=("normal", "warn", "critical", "unknown").index,
                ),
                "swap_growth_bytes": max(swaps) - swaps[0] if swaps else None,
                "min_speed_limit_pct": min(limits) if limits else None,
            },
        }
    )


def verify(receipt: Record) -> Any:
    """Re-derive the statistics and status. Raises a named refusal on any disagreement."""
    check_seal(receipt, SCHEMA)
    summary = summarize(receipt["warm"], receipt["sustained"], receipt["protocol"])
    if summary != receipt["summary"]:
        raise Refusal("measurement_summary_inconsistent")
    if receipt["status"] != _status(receipt["aborted"], summary, receipt["protocol"], receipt["sustained_us"]):
        raise Refusal("measurement_status_inconsistent")
    return receipt


def usable(receipt: Record, profile: Record) -> Any:
    """Why this receipt cannot support routing for this profile. Empty means it can."""
    verify(receipt)
    reasons = []
    if receipt["evidence_class"] != "measured":
        reasons.append(f"measurement_{receipt['evidence_class']}")
    if receipt["status"] != "complete":
        reasons.append(f"measurement_{receipt['status']}")
    if receipt["memory"]["observed_peak_bytes"] is None:
        reasons.append("peak_memory_unobserved")
    if receipt["profile_digest"] != profile["digest"]:
        reasons.append("measurement_for_other_profile")
    weaker = [k for k, v in PROTOCOL.items() if k in ("warm_repeats", "sustained_us") and receipt["protocol"][k] < v]
    if weaker or receipt["protocol"]["max_drift_milli"] > PROTOCOL["max_drift_milli"]:
        reasons.append("measurement_protocol_weakened")
    return reasons

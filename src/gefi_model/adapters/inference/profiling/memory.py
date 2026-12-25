"""Memory plan `gefi.model.memory-plan.v1`: one model on one host, every consumer counted separately.

Two limits apply on Apple Silicon and both must hold:

- everything together must fit in unified memory;
- weights, cache, scratch and runtime buffers must also fit in the GPU wired limit, which is below total memory.

Workload numbers are declared assumptions (`source: assumed`) until a measured receipt replaces them. The plan never
combines the memory of two machines.
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, ceil_div, need_int, need_keys, seal
from gefi_model.adapters.inference.profiling.hardware import host_digest

SCHEMA = "gefi.model.memory-plan.v1"
WORKLOAD_SCHEMA = "gefi.model.workload.v1"
FIELDS = (
    "context_tokens",
    "concurrency",
    "kv_bytes_per_element_milli",
    "scratch_per_sequence_bytes",
    "runtime_fixed_bytes",
    "prompt_cache_bytes",
    "os_bytes",
    "editor_bytes",
    "sandbox_bytes",
    "margin_bytes",
    "default_gpu_share_milli",
)
GIB = 1 << 30


def workload(**overrides: Any) -> Record:
    """Conservative defaults. llama-server's own prompt cache defaults to 8 GiB, so our launcher sets it to zero."""
    values = {
        "context_tokens": 16384,
        "concurrency": 1,
        "kv_bytes_per_element_milli": 2000,
        "scratch_per_sequence_bytes": 1 * GIB,
        "runtime_fixed_bytes": GIB // 2,
        "prompt_cache_bytes": 0,
        "os_bytes": 5 * GIB,
        "editor_bytes": 2 * GIB,
        "sandbox_bytes": 4 * GIB,
        "margin_bytes": 2 * GIB,
        "default_gpu_share_milli": 667,
    }
    unknown = set(overrides) - set(values)
    if unknown:
        raise Refusal(f"workload_unknown_field:{sorted(unknown)[0]}")
    return validate_workload({"schema": WORKLOAD_SCHEMA, "source": "assumed", **values, **overrides})


def validate_workload(raw: Record) -> Record:
    need_keys(raw, "workload", ("schema", "source", *FIELDS))
    if raw["schema"] != WORKLOAD_SCHEMA or raw["source"] != "assumed":
        raise Refusal("workload_schema")
    for name in FIELDS:
        need_int(raw[name], name, 1 if name in ("context_tokens", "concurrency", "kv_bytes_per_element_milli") else 0)
    need_int(raw["default_gpu_share_milli"], "default_gpu_share_milli", 1, 1000)
    return raw


def cache_bytes(architecture: Record, context_tokens: int, element_milli: int = 2000) -> int:
    """KV and recurrent state for one sequence."""
    total = 0
    for group in architecture["cache"]:
        if group["kind"] == "state":
            total += group["layers"] * group["bytes_per_layer"]
            continue
        tokens = min(context_tokens, group["window"]) if group["kind"] == "kv_window" else context_tokens
        total += ceil_div(2 * group["layers"] * group["kv_heads"] * group["head_dim"] * tokens * element_milli, 1000)
    return total


def gpu_bytes(architecture: Record, weight_bytes: int, load: Record) -> dict[str, int]:
    count = load["concurrency"]
    return {
        "weights": weight_bytes,
        "cache": cache_bytes(architecture, load["context_tokens"], load["kv_bytes_per_element_milli"]) * count,
        "scratch": load["scratch_per_sequence_bytes"] * count,
        "runtime_fixed": load["runtime_fixed_bytes"],
    }


def plan(
    architecture: Record, weight_bytes: int, hardware: Record, load: Record, *, files_present: bool = False
) -> Record:
    """`weight_bytes` is the resident weight set: all shards and all experts, not only the active ones.

    Free storage only matters while the files are still absent (`files_present=False`).
    """
    load = validate_workload(load)
    need_int(weight_bytes, "weight_bytes", 1)
    reasons = []
    if load["context_tokens"] > architecture["max_context_tokens"]:
        reasons.append("context_exceeds_model_max")
    gpu = gpu_bytes(architecture, weight_bytes, load)
    host = {
        "prompt_cache": load["prompt_cache_bytes"],
        "os": load["os_bytes"],
        "editor": load["editor_bytes"],
        "sandbox": load["sandbox_bytes"],
        "margin": load["margin_bytes"],
    }
    total = hardware["snapshot"]["memory"]["system_bytes"]
    unified = hardware["snapshot"]["memory"]["kind"] == "unified"
    limit = hardware["gpu_wired_limit_bytes"]
    source = (
        "observed" if limit and hardware["evidence_class"] == "observed" else "declared" if limit else "assumed_share"
    )
    limit = limit or total * load["default_gpu_share_milli"] // 1000
    needed, wired = sum(gpu.values()) + sum(host.values()), sum(gpu.values())
    if needed > total:
        reasons.append("insufficient_memory")
    if unified and wired > limit:
        reasons.append("exceeds_gpu_wired_limit")
    storage = hardware["storage"]
    if not files_present and storage is not None and storage["free_bytes"] < weight_bytes:
        reasons.append("insufficient_storage")
    return seal(
        {
            "schema": SCHEMA,
            "status": "refused" if reasons else "fits",
            "reasons": reasons,
            "evidence_class": "estimate",
            "host_digest": host_digest(hardware),
            "workload": load,
            "gpu_bytes": gpu,
            "host_bytes": host,
            "required_bytes": needed,
            "system_bytes": total,
            "headroom_bytes": total - needed,
            "gpu_required_bytes": wired,
            "gpu_limit_bytes": limit if unified else None,
            "gpu_limit_source": source if unified else None,
        }
    )

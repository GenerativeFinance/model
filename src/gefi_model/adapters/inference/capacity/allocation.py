"""How to divide the memory that is left for caches between parallel requests: `gefi.model.context-allocation.v1`.

llama.cpp gives every slot the same context, so more slots mean a shorter context for each. This lists what each number
of slots would serve, from the sizes of earlier jobs, and names the largest number that still serves enough of them.
The sizes are counts. The result proposes a setting; a changed setting is a new runtime profile that has to be measured
and approved again.
"""

from __future__ import annotations

from collections.abc import Sequence

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, need_int, seal
from gefi_model.adapters.inference.profiling.memory import cache_bytes

SCHEMA = "gefi.model.context-allocation.v1"
STEP = 256
MAX_SLOTS = 16


def allocate(
    architecture: Record,
    *,
    cache_budget_bytes: int,
    scratch_per_slot_bytes: int,
    job_tokens: Sequence[int],
    serve_milli: int = 950,
    max_slots: int = 4,
    element_milli: int = 2000,
) -> Record:
    """`job_tokens` are prompt and output tokens of each earlier job. `serve_milli` is the share that has to fit."""
    need_int(cache_budget_bytes, "cache_budget_bytes", 1)
    need_int(scratch_per_slot_bytes, "scratch_per_slot_bytes", 0)
    need_int(serve_milli, "serve_milli", 1, 1000)
    need_int(max_slots, "max_slots", 1, MAX_SLOTS)
    if not job_tokens:
        raise Refusal("job_sizes_missing")
    for size in job_tokens:
        need_int(size, "job_tokens", 1)
    rows = []
    for slots in range(1, max_slots + 1):
        room = cache_budget_bytes // slots - scratch_per_slot_bytes
        context = _largest(architecture, room, element_milli)
        served = sum(size <= context for size in job_tokens)
        rows.append({"slots": slots, "context_tokens": context, "served_milli": served * 1000 // len(job_tokens)})
    enough = [row for row in rows if row["served_milli"] >= serve_milli]
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "estimate",
            "jobs": len(job_tokens),
            "largest_job_tokens": max(job_tokens),
            "serve_milli": serve_milli,
            "rows": rows,
            "proposed": enough[-1] if enough else None,
            "reason": None if enough else "no_division_serves_enough",
            "needs": ["new_runtime_profile", "measurement", "approval"],
        }
    )


def _largest(architecture: Record, room: int, element_milli: int) -> int:
    """The longest context in steps of `STEP` whose cache fits. More tokens never need less memory."""
    low, high = 0, int(architecture["max_context_tokens"]) // STEP
    while low < high:
        middle = (low + high + 1) // 2
        fits = cache_bytes(architecture, middle * STEP, element_milli) <= room
        low, high = (middle, high) if fits else (low, middle - 1)
    return low * STEP

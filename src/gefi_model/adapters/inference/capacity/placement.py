"""Which queued job a worker takes next. Pure: no clock, no storage.

Policies: `fifo` takes the oldest job that fits. `locality` prefers jobs for the model that is already loaded, until a
job has waited `MAX_WAIT_MS`; from then on age wins, so a busy model cannot starve the others.
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal

POLICIES = ("fifo", "locality")
MAX_WAIT_MS = 10 * 60 * 1000


def fits(
    manifest: Record, *, worker: Record, resident: str | None, resident_bytes: int, own: list[Record], free_bytes: int
) -> Any:
    """What the worker must do to run the job beside its own running jobs, or None if it cannot.

    `resident`: the model is loaded. `cold`: load it. `swap`: unload the present model and load it. `none`: no model is
    needed. `evict`: no model is needed, but the idle one must be unloaded to make room.
    `free_bytes` is the host budget minus what other workers on the same host use.
    """
    if manifest["kind"] not in worker["kinds"]:
        return None
    needed = sum(item["run_bytes"] for item in own) + manifest["run_bytes"]
    running = {item["profile_digest"]: item["weight_bytes"] for item in own if item["profile_digest"]}
    if manifest["kind"] == "execution":
        needed += sum(running.values())
        if needed > free_bytes:
            return None
        return "none" if resident is None or resident in running or needed + resident_bytes <= free_bytes else "evict"
    if manifest["profile_digest"] not in worker["profiles"]:
        return None
    if running and manifest["profile_digest"] not in running:
        return None  # one model at a time: it cannot be unloaded under a running request
    if needed + manifest["weight_bytes"] > free_bytes:
        return None
    return "resident" if manifest["profile_digest"] == resident else "swap" if resident else "cold"


def choose(
    *,
    worker: Record,
    resident: str | None,
    resident_bytes: int,
    own: list[Record],
    free_bytes: int,
    queued: list[Record],
    now_ms: int,
    policy: str,
) -> tuple[Record, str] | None:
    """`queued` is oldest first. Returns (manifest, load) or None."""
    if policy not in POLICIES:
        raise Refusal("placement_policy_unknown")
    options = []
    for item in queued:
        load = fits(
            item["manifest"],
            worker=worker,
            resident=resident,
            resident_bytes=resident_bytes,
            own=own,
            free_bytes=free_bytes,
        )
        if load:
            options.append((item, load))
    if not options:
        return None
    oldest = options[0]
    if policy == "locality" and now_ms - oldest[0]["submitted_ms"] < MAX_WAIT_MS:
        near = [option for option in options if option[1] in ("resident", "none")]
        oldest = near[0] if near else oldest
    return oldest[0]["manifest"], oldest[1]

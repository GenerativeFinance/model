"""Which queued job a worker takes next. Pure: no clock, no storage.

Policies: `fifo` takes the oldest job that fits. `locality` prefers jobs for the model that is already loaded, until a
job has waited `MAX_WAIT_MS`; from then on age wins, so a busy model cannot starve the others.

With several tenants the turn comes first: the tenant with the fewest running jobs, then the one served longest ago. The
policy then picks among that tenant's jobs. A tenant that queues a thousand jobs gets no more turns by that. Projects of
one tenant take turns in the same way. They share a loaded model without a reload, because one tenant owns them all.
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
    needed. `evict`: no model is needed, but the idle one must be unloaded to make room. `choose` turns `resident` into
    `clean` when the loaded model served another tenant: unload it and load it again, which empties its cache.
    `free_bytes` is the host budget minus what other workers on the same host use.
    """
    if manifest["kind"] not in worker["kinds"]:
        return None
    needed = sum(item["run_bytes"] for item in own) + manifest["run_bytes"]
    running: dict[str, int] = {}
    for item in own:
        if model := item["profile_digest"]:
            running[model] = max(running.get(model, 0), item["weight_bytes"])
    if resident is not None and resident in running:
        running[resident] = max(running[resident], resident_bytes)
    if manifest["kind"] == "execution":
        needed += sum(running.values())
        if needed > free_bytes:
            return None
        return "none" if resident is None or resident in running or needed + resident_bytes <= free_bytes else "evict"
    if manifest["profile_digest"] not in worker["profiles"]:
        return None
    model = manifest["profile_digest"]
    if running and set(running) != {model}:
        return None  # one model at a time: it cannot be unloaded under a running request
    weights = max(manifest["weight_bytes"], running.get(model, 0), resident_bytes if model == resident else 0)
    if needed + weights > free_bytes:
        return None
    return "resident" if model == resident else "swap" if resident else "cold"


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
    resident_tenant: str | None,
    own_tenants: set[str],
    turns: dict[str, tuple[int, int]],
    project_turns: dict[tuple[str, str], tuple[int, int]] | None = None,
) -> tuple[Record, str, str] | None:
    """`queued` is oldest first. Returns (manifest, load, tenant) or None.

    `turns` gives each waiting tenant its running jobs and the time of its last start; the smallest goes first."""
    if policy not in POLICIES:
        raise Refusal("placement_policy_unknown")
    options = []
    waiting = [q for q in queued if own_tenants - {q["tenant"]} and now_ms - q["submitted_ms"] >= MAX_WAIT_MS]
    if any(
        fits(
            q["manifest"],
            worker=worker,
            resident=resident,
            resident_bytes=resident_bytes,
            own=[],
            free_bytes=free_bytes,
        )
        for q in waiting
    ):
        return None  # let the running jobs end: overlapping jobs of one tenant would keep the others out for ever
    for item in queued:
        if own_tenants - {item["tenant"]}:
            continue  # one tenant at a time in one worker process
        load = fits(
            item["manifest"],
            worker=worker,
            resident=resident,
            resident_bytes=resident_bytes,
            own=own,
            free_bytes=free_bytes,
        )
        if load == "resident" and resident_tenant != item["tenant"]:
            load = "clean"
        if load:
            options.append((item, load))
    if not options:
        return None
    first = min({item["tenant"] for item, _ in options}, key=lambda name: (turns[name], name))
    options = [option for option in options if option[0]["tenant"] == first]
    if project_turns:
        mine = min({item["project"] for item, _ in options}, key=lambda name: (project_turns[first, name], name))
        options = [option for option in options if option[0]["project"] == mine]
    oldest = options[0]
    if now_ms - oldest[0]["submitted_ms"] >= MAX_WAIT_MS:
        return oldest[0]["manifest"], oldest[1], oldest[0]["tenant"]
    if any(item.get("priority", 0) for item, _ in options):
        # A priority stays within this project's turn and cannot jump ahead of a fresh attempt.
        failed_here = oldest[0].get("failed_here", False)
        eligible = [option for option in options if option[0].get("failed_here", False) == failed_here]
        priority = max(item.get("priority", 0) for item, _ in eligible)
        options = [option for option in eligible if option[0].get("priority", 0) == priority]
        oldest = options[0]
    if policy == "locality":
        near = [option for option in options if option[1] in ("resident", "none")]
        oldest = near[0] if near else oldest
    return oldest[0]["manifest"], oldest[1], oldest[0]["tenant"]

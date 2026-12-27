"""Which models fit on one Mac together, how much context is left, and what still blocks an evaluation.

`plan` in `memory.py` covers one model. Here several models stay loaded side by side, each in its own runtime. What the
system, the editor and the sandbox need is counted once; weights, cache, scratch and runtime are counted per model.
Every number is an estimate. Nothing here opens a route, and memory of two machines is never added up.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, seal
from gefi_model.adapters.inference.profiling.hardware import host_digest
from gefi_model.adapters.inference.profiling.matrix import RUNTIME_FORMATS
from gefi_model.adapters.inference.profiling.measure import PROTOCOL
from gefi_model.adapters.inference.profiling.memory import plan, validate_workload, workload
from gefi_model.adapters.inference.profiling.models import validate_candidates

SET_SCHEMA = "gefi.model.memory-set.v1"
SELECTION_SCHEMA = "gefi.model.local-selection.v1"
EVALUATION_SCHEMA = "gefi.model.evaluation-config.v1"
STEP = 1024
# What the manifest says in `conversion` when the origin of an artifact is disputed.
UNRESOLVED = "Resolve before approval"
# An embedding or a reranking request is a passage, not a conversation.
SMALL_CONTEXT = 8192


def plan_set(parts: Sequence[Record], hardware: Record, load: Record) -> Record:
    """`parts` holds {model_id, architecture, weight_bytes, context_tokens} for each model."""
    load = validate_workload(load)
    if not parts or len({part["model_id"] for part in parts}) != len(parts):
        raise Refusal("candidate_set_malformed")
    singles = {
        part["model_id"]: plan(
            part["architecture"],
            part["weight_bytes"],
            hardware,
            {**load, "context_tokens": part["context_tokens"]},
            files_present=True,
        )
        for part in parts
    }
    first = next(iter(singles.values()))
    # The runtime's prompt cache is per process, although it lies outside the GPU limit.
    shared = sum(value for name, value in first["host_bytes"].items() if name != "prompt_cache")
    wired = sum(one["gpu_required_bytes"] for one in singles.values())
    needed = shared + wired + len(parts) * load["prompt_cache_bytes"]
    reasons = sorted({r for one in singles.values() for r in one["reasons"] if r == "context_exceeds_model_max"})
    if needed > first["system_bytes"]:
        reasons.append("insufficient_memory")
    if first["gpu_limit_bytes"] is not None and wired > first["gpu_limit_bytes"]:
        reasons.append("exceeds_gpu_wired_limit")
    storage = hardware["storage"]
    if storage is not None and storage["free_bytes"] < sum(part["weight_bytes"] for part in parts):
        reasons.append("insufficient_storage")
    return seal(
        {
            "schema": SET_SCHEMA,
            "status": "refused" if reasons else "fits",
            "reasons": reasons,
            "evidence_class": "estimate",
            "host_digest": host_digest(hardware),
            "workload": load,
            "models": {
                part["model_id"]: {
                    "context_tokens": part["context_tokens"],
                    "gpu_bytes": singles[part["model_id"]]["gpu_bytes"],
                }
                for part in parts
            },
            "shared_host_bytes": shared,
            "required_bytes": needed,
            "system_bytes": first["system_bytes"],
            "headroom_bytes": first["system_bytes"] - needed,
            "gpu_required_bytes": wired,
            "gpu_limit_bytes": first["gpu_limit_bytes"],
            "gpu_limit_source": first["gpu_limit_source"],
        }
    )


def largest_context(architecture: Record, weight_bytes: int, hardware: Record, load: Record) -> int:
    """In whole steps of 1,024 tokens. 0 when not even one step fits. The cache only grows, so halving finds it."""
    low, high = 0, architecture["max_context_tokens"] // STEP
    while low < high:
        middle = (low + high + 1) // 2
        found = plan(
            architecture, weight_bytes, hardware, {**load, "context_tokens": middle * STEP}, files_present=True
        )
        low, high = (middle, high) if found["status"] == "fits" else (low, middle - 1)
    return low * STEP


def _pick(candidate: Record, runtime: str) -> Record | None:
    found = [a for a in candidate["artifacts"] if a["format"] == RUNTIME_FORMATS[runtime]]
    if not found or found[0]["bytes"] is None or candidate["architecture"] is None:
        return None
    if runtime == "mlx" and candidate["task"] != "chat":  # our MLX worker generates text only
        return None
    return dict(found[0])


def selection(
    candidates: Record, hosts: Sequence[Record], *, load: Record | None = None, runtime: str = "llama_cpp"
) -> Record:
    """What could be tried on each host. No model is recommended: quality was not measured for any of them."""
    validate_candidates(candidates)
    load = load or workload()
    options = [(c, a) for c in candidates["models"] if (a := _pick(c, runtime)) is not None]
    report = []
    for host in hosts:
        single = {}
        for candidate, artifact in options:
            alone = plan(candidate["architecture"], artifact["bytes"], host, load, files_present=True)
            single[candidate["model_id"]] = {
                "task": candidate["task"],
                "scheme": artifact["scheme"],
                "status": alone["status"],
                "reasons": alone["reasons"],
                "headroom_bytes": alone["headroom_bytes"],
                "largest_context_tokens": largest_context(candidate["architecture"], artifact["bytes"], host, load),
            }
        fitting: list[tuple[set[str], Record]] = []
        for size in range(len(options), 0, -1):
            for chosen in combinations(options, size):
                names = {c["model_id"] for c, _ in chosen}
                if any(names < bigger for bigger, _ in fitting):
                    continue
                context = load["context_tokens"]
                parts = [
                    {
                        "model_id": c["model_id"],
                        "architecture": c["architecture"],
                        "weight_bytes": a["bytes"],
                        "context_tokens": context if c["task"] == "chat" else min(context, SMALL_CONTEXT),
                    }
                    for c, a in chosen
                ]
                together = plan_set(parts, host, load)
                if together["status"] == "fits":
                    fitting.append((names, together))
        report.append(
            {
                "host": host["snapshot"]["label"],
                "host_evidence": host["evidence_class"],
                "models": single,
                "largest_sets": [
                    {
                        "models": sorted(names),
                        "headroom_bytes": together["headroom_bytes"],
                        "gpu_required_bytes": together["gpu_required_bytes"],
                        "gpu_limit_bytes": together["gpu_limit_bytes"],
                    }
                    for names, together in sorted(fitting, key=lambda item: sorted(item[0]))
                ],
            }
        )
    return seal(
        {
            "schema": SELECTION_SCHEMA,
            "evidence_class": "estimate",
            "runtime": runtime,
            "candidates_digest": digest(candidates["schema"], candidates),
            "workload": load,
            "hosts": report,
            "recommendation": None,
            "why_none": "quality_speed_and_rights_unknown",
        }
    )


def evaluation(candidates: Record, *, contexts: Sequence[int], runtime: str = "mlx") -> Record:
    """What an authorized run would do, fixed before anyone runs it. It holds no permission and starts nothing."""
    validate_candidates(candidates)
    subjects = []
    for candidate in candidates["models"]:
        artifact = _pick(candidate, runtime)
        if artifact is None:
            continue
        subjects.append(
            {
                "model_id": candidate["model_id"],
                "source_revision": candidate["revision"],
                "artifact": {name: artifact[name] for name in ("repo", "revision", "scheme", "bytes", "file_sha256")},
                "contexts": [c for c in contexts if c <= candidate["architecture"]["max_context_tokens"]],
            }
        )
    if not subjects or not contexts:
        raise Refusal("candidate_set_malformed")
    return seal(
        {
            "schema": EVALUATION_SCHEMA,
            "authorized": False,
            "runtime": runtime,
            "backend": "metal",
            "candidates_digest": digest(candidates["schema"], candidates),
            "protocol": dict(PROTOCOL),
            "concurrency": 1,
            "subjects": subjects,
            "quality": {"gate": "gefi.model.portfolio-decision.v1", "cases": None, "labels": "independent_and_blinded"},
            "never": ["download_weights", "use_the_network", "send_private_data", "open_a_route"],
        }
    )


def blockers(config: Record, candidates: Record, host: Record | None, approvals: Any = ()) -> dict[str, list[str]]:
    """Everything that stands between this configuration and a run, per model. `approvals` holds approved profiles."""
    if config != evaluation(
        candidates, contexts=sorted({c for s in config["subjects"] for c in s["contexts"]}), runtime=config["runtime"]
    ):
        raise Refusal("evaluation_config_changed")
    general = []
    if host is None or host["evidence_class"] != "observed":
        general.append("host_not_observed")
    else:
        if not any(a["kind"] == "apple_gpu" for a in host["snapshot"]["accelerators"]):
            general.append("accelerator_missing:apple_gpu")
        if not any(r["kind"] == config["runtime"] and r["status"] == "present" for r in host["runtimes"]):
            general.append("runtime_absent")
    models = {c["model_id"]: c for c in candidates["models"]}
    approved = {
        p["model_id"]
        for p in approvals
        if p["approval"] is not None and host is not None and p["host_digest"] == host_digest(host)
    }
    result = {}
    for subject in config["subjects"]:
        name, found = subject["model_id"], list(general)
        if models[name]["license"]["rights_decision"] != "granted":
            found.append("rights_decision_absent")
        if not subject["artifact"]["file_sha256"]:
            found.append("artifact_digests_unverified")
        if UNRESOLVED in (_pick(models[name], config["runtime"]) or {}).get("conversion", ""):
            found.append("artifact_provenance_conflict")
        if name not in approved:
            found.append("profile_not_approved")
        if config["quality"]["cases"] is None:
            found.append("evaluation_cases_absent")
        result[name] = found
    return result

"""Approved runtime profile `gefi.model.runtime-profile.v1`: the only thing a session will load.

It pins the model entry, files, template, tokenizer, runtime build, host and limits. `check` runs before every load, so
a changed OS build, runtime binary, file or limit, an expiry or a revocation refuses until the profile is recomputed.
The approval block records a human decision made elsewhere; this code cannot create one that is authenticated.
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    need_int,
    need_keys,
    need_str,
    seal,
    when,
)
from gefi_model.adapters.inference.profiling.hardware import host_digest
from gefi_model.adapters.inference.profiling.memory import gpu_bytes
from gefi_model.adapters.inference.profiling.models import entry_digest, rights_reasons, weight_digest

SCHEMA = "gefi.model.runtime-profile.v1"
REVOCATIONS_SCHEMA = "gefi.intel-local.revocations.v1"
FORMAT_OF = {"llama_cpp": "gguf", "mlx": "mlx", "mock": None}
LIMITS = ("context_tokens", "max_output_tokens", "max_concurrency", "request_timeout_ms", "load_timeout_ms")
STOP = ("min_available_bytes", "max_swap_growth_bytes", "min_speed_limit_pct", "refuse_level")


def build(
    *,
    entry: Record,
    hardware: Record,
    runtime: Record,
    memory_plan: Record,
    limits: Record,
    stop: Record,
    approval: Any,
) -> Record:
    """Create a sealed profile. `approval` is None (unapproved) or {approver, reference, approved_at, expires_at}."""
    return validate(
        seal(
            {
                "schema": SCHEMA,
                "model_id": entry["model_id"],
                "entry_digest": entry_digest(entry),
                "weight_digest": weight_digest(entry),
                "template_sha256": entry["template_sha256"],
                "tokenizer_sha256": entry["tokenizer_sha256"],
                "runtime": dict(runtime),
                "host_digest": host_digest(hardware),
                "memory_plan": memory_plan,
                "limits": dict(limits),
                "stop": dict(stop),
                "approval": approval,
            }
        )
    )


def validate(raw: Record) -> Record:
    check_seal(raw, SCHEMA)
    runtime = need_keys(raw["runtime"], "runtime", ("kind", "version", "artifact_sha256", "backend"))
    if runtime["kind"] not in FORMAT_OF:
        raise Refusal("runtime_kind_unknown")
    need_str(runtime["version"], "runtime_version")
    need_str(runtime["artifact_sha256"], "runtime_artifact_sha256", HEX64)
    if runtime["backend"] not in ("metal", "cpu", "none"):
        raise Refusal("runtime_backend_unknown")
    need_keys(raw["limits"], "limits", LIMITS)
    for name in LIMITS:
        need_int(raw["limits"][name], name, 1)
    if raw["limits"]["max_concurrency"] != 1:
        raise Refusal("only_concurrency_one_is_supported")
    if raw["limits"]["max_output_tokens"] >= raw["limits"]["context_tokens"]:
        raise Refusal("output_limit_leaves_no_prompt")
    need_keys(raw["stop"], "stop", STOP)
    if raw["stop"]["refuse_level"] not in ("warn", "critical"):
        raise Refusal("stop_level_invalid")
    for name in STOP[:3]:
        need_int(raw["stop"][name], name)
    check_seal(raw["memory_plan"], "gefi.model.memory-plan.v1")
    if raw["memory_plan"]["workload"]["context_tokens"] < raw["limits"]["context_tokens"]:
        raise Refusal("memory_plan_covers_less_context_than_limits")
    if raw["approval"] is not None:
        need_keys(raw["approval"], "approval", ("approver", "reference", "approved_at", "expires_at"))
        need_str(raw["approval"]["approver"], "approver", IDENT)
        need_str(raw["approval"]["reference"], "approval_reference")
        if when(raw["approval"]["approved_at"]) >= when(raw["approval"]["expires_at"]):
            raise Refusal("approval_window_invalid")
    return raw


def revoked(entry: Record, revocations: Record) -> str | None:
    if not isinstance(revocations, dict) or revocations.get("schema") != REVOCATIONS_SCHEMA:
        return "revocation_state_unavailable"
    for item in revocations["revoked"]:
        if item.get("weight_digest") == weight_digest(entry) or (
            item.get("model_id") == entry["model_id"] and item.get("revision") in (None, entry["revision"])
        ):
            return f"model_revoked:{item['reason']}"
    return None


def check(profile: Record, *, entry: Record, hardware: Record, revocations: Record, now: str) -> Any:
    """Every reason this profile may not be loaded here and now. Empty means it may."""
    validate(profile)
    reasons, approval = [], profile["approval"]
    if approval is None:
        reasons.append("profile_not_approved")
    elif not when(approval["approved_at"]) <= when(now) < when(approval["expires_at"]):
        reasons.append("approval_expired_or_not_yet_valid")
    if entry_digest(entry) != profile["entry_digest"]:
        reasons.append("entry_changed")
    wanted = FORMAT_OF[profile["runtime"]["kind"]]
    if wanted and entry["format"] != wanted:
        reasons.append(f"format_unsupported:{entry['format']}")
    if host_digest(hardware) != profile["host_digest"]:
        reasons.append("host_changed")
    if profile["memory_plan"]["status"] != "fits":
        reasons += profile["memory_plan"]["reasons"]
    if profile["memory_plan"]["host_digest"] != profile["host_digest"]:
        reasons.append("memory_plan_for_other_host")
    if profile["memory_plan"]["gpu_bytes"] != gpu_bytes(
        entry["architecture"], sum(item["bytes"] for item in entry["files"]), profile["memory_plan"]["workload"]
    ):
        reasons.append("memory_plan_for_other_model")
    if profile["runtime"]["kind"] != "mock":
        installed = [
            r for r in hardware["runtimes"] if r["kind"] == profile["runtime"]["kind"] and r["status"] == "present"
        ]
        if not installed:
            reasons.append("runtime_absent")
        elif installed[0]["artifact_sha256"] != profile["runtime"]["artifact_sha256"]:
            reasons.append("runtime_changed")
        if profile["runtime"]["backend"] == "metal" and not any(
            a["kind"] == "apple_gpu" for a in hardware["snapshot"]["accelerators"]
        ):
            reasons.append("accelerator_missing:apple_gpu")
    reasons += rights_reasons(entry, now)
    state = revoked(entry, revocations)
    return reasons + ([state] if state else [])


def pressure_reasons(stop: Record, sample: Record, baseline_swap: Any = None) -> list[str]:
    """Unknown pressure refuses: an unreadable sensor is not evidence of free memory."""
    level, available = sample["level"], sample["available_bytes"]
    reasons = []
    if level == "unknown" or available is None:
        reasons.append("memory_pressure_unknown")
    elif level == "critical" or level == stop["refuse_level"]:
        reasons.append(f"memory_pressure:{level}")
    if available is not None and available < stop["min_available_bytes"]:
        reasons.append("available_memory_below_threshold")
    if (
        baseline_swap is not None
        and sample["swap_used_bytes"] is not None
        and (sample["swap_used_bytes"] - baseline_swap > stop["max_swap_growth_bytes"])
    ):
        reasons.append("swap_growth_exceeded")
    if sample["speed_limit_pct"] is not None and sample["speed_limit_pct"] < stop["min_speed_limit_pct"]:
        reasons.append("thermal_throttling")
    return reasons

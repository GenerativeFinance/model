"""Shared synthetic fixtures. Nothing here describes a real model, machine or approval."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference import clearance
from gefi_model.adapters.inference.contract import request
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import approval, hardware, measure, memory
from gefi_model.adapters.inference.profiling.canon import Record
from gefi_model.adapters.inference.session import Budget, InferenceSession
from gefi_model.contracts import QualificationReceipt

NOW = "2026-12-24T12:00:00Z"
GIB = 1 << 30
NO_REVOCATIONS = {"schema": approval.REVOCATIONS_SCHEMA, "epoch": 1, "revoked": []}
LIMITS = {
    "context_tokens": 4096,
    "max_output_tokens": 256,
    "max_concurrency": 1,
    "request_timeout_ms": 5000,
    "load_timeout_ms": 5000,
}
STOP = {"min_available_bytes": GIB, "max_swap_growth_bytes": GIB, "min_speed_limit_pct": 80, "refuse_level": "warn"}
ARCHITECTURE = {
    "total_params": 8 * 10**9,
    "active_params": 8 * 10**9,
    "layers": 32,
    "max_context_tokens": 32768,
    "experts": None,
    "cache": [{"kind": "kv", "layers": 32, "kv_heads": 8, "head_dim": 128}],
}
READ_FILE = {
    "name": "read_file",
    "description": "Read one repository file.",
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["path"],
        "properties": {
            "path": {"type": "string", "maxLength": 200, "pattern": r"[A-Za-z0-9_./-]+"},
            "start_line": {"type": "integer", "minimum": 1},
        },
    },
}


def sha(text: Any) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def qualification(profile_digest: str, **changes: Any) -> QualificationReceipt:
    """A receipt as Session 5 would issue it. Synthetic, so it qualifies nothing outside these tests."""
    base = {
        "contract": "gefi.model.qualification-receipt.v1",
        "receipt_id": "synthetic",
        "subject": {"kind": "model", "id": "synthetic", "digest": profile_digest},
        "owner": {"kind": "agent", "id": "inference"},
        "evaluator": {"kind": "service", "id": "evaluation"},
        "suite_id": "synthetic",
        "suite_digest": sha("suite"),
        "outcome": "qualified",
        "metrics": [{"name": "accepted", "numerator": 9, "denominator": 10}],
        "blockers": [],
        "limits": [],
        "evidence": [],
        "evidence_class": "synthetic_benchmark",
        "integration": "integrated",
        "valid_from": "2026-12-20T00:00:00Z",
        "valid_until": "2027-01-20T00:00:00Z",
    }
    return QualificationReceipt.model_validate_json(json.dumps({**base, **changes}))


class Clock:
    def __init__(self) -> None:
        self.us = 0

    def advance(self, us: Any) -> None:
        self.us += us

    def __call__(self) -> Any:
        return self.us


def entry(
    fmt: Any = "gguf",
    files: Any = None,
    *,
    task: Any = "chat",
    template: Any = "synthetic-template",
    architecture: Any = None,
    **changes: Any,
) -> Record:
    grants = dict.fromkeys(("commercial_use", "redistribution", "training", "fine_tuning"), False)
    return {
        "schema": "gefi.model.entry.v1",
        "model_id": "synthetic-8b",
        "revision": "a" * 40,
        "task": task,
        "format": fmt,
        "quantization": {"scheme": "q4-synthetic", "bits_per_weight_milli": 4500},
        "files": files or [{"path": "model.gguf", "sha256": sha("weights"), "bytes": 4 * GIB}],
        "architecture": architecture or ARCHITECTURE,
        "license": {"status": "resolved", "spdx": "Apache-2.0", "evidence_ref": "synthetic", "expires_at": None},
        "rights": {"decision": "approved", "decision_ref": "synthetic", "grants": {"local_inference": True, **grants}},
        "template_sha256": sha(template),
        "tokenizer_sha256": sha("tokenizer"),
        "conversion": {"source_repo": "synthetic", "source_revision": "b" * 40, "tool": "none", "tool_version": "0"},
        **changes,
    }


def host(gib: Any = 64, **changes: Any) -> Any:
    return hardware.declared(
        **{
            "label": f"synthetic-{gib}g",
            "system_bytes": gib * GIB,
            "chip": "Synthetic GPU",
            "source": "fixture",
            "storage": {"total_bytes": 500 * GIB, "free_bytes": 200 * GIB},
            **changes,
        }
    )


def profile(
    model: Any = None,
    machine: Any = None,
    *,
    runtime: Any = None,
    limits: Any = None,
    stop: Any = None,
    approve: Any = True,
    load: Any = None,
) -> Any:
    model, machine, limits = model or entry(), machine or host(), {**LIMITS, **(limits or {})}
    plan = memory.plan(
        model["architecture"],
        sum(f["bytes"] for f in model["files"]),
        machine,
        load or memory.workload(context_tokens=limits["context_tokens"]),
        files_present=True,
    )
    decision = (
        {
            "approver": "synthetic-reviewer",
            "reference": "synthetic",
            "approved_at": "2026-12-01T00:00:00Z",
            "expires_at": "2027-01-31T00:00:00Z",
        }
        if approve is True
        else approve or None
    )
    return approval.build(
        entry=model,
        hardware=machine,
        memory_plan=plan,
        limits=limits,
        stop={**STOP, **(stop or {})},
        runtime=runtime or {"kind": "mock", "version": "1", "artifact_sha256": sha("mock"), "backend": "none"},
        approval=decision,
    )


def calm(available: Any = 40 * GIB) -> Any:
    return lambda: hardware.pressure("normal", available, 0, 100)


def private_dir(parent: Any, name: Any = "state") -> Any:
    path = Path(parent) / name
    path.mkdir(mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def cleared(prof: Any, *classes: str, **changes: Any) -> Record:
    window = {"approved_at": "2026-12-01T00:00:00Z", "expires_at": "2027-01-31T00:00:00Z", **changes}
    return clearance.build(prof, classes, approver="synthetic-reviewer", reference="synthetic", **window)


def session(
    state_dir: Any,
    *,
    script: Any = (),
    model: Any = None,
    machine: Any = None,
    prof: Any = None,
    backend: Any = None,
    sample: Any = None,
    clock: Any = None,
    now: Any = NOW,
    budget: Any = None,
    revocations: Any = NO_REVOCATIONS,
    **changes: Any,
) -> Any:
    model, machine, clock = model or entry(), machine or host(), clock or Clock()
    prof = prof or profile(model, machine)
    changes.setdefault("clearance", lambda: cleared(prof, *clearance.DATA_CLASSES))
    return InferenceSession(
        profile=prof,
        entry=model,
        hardware=machine,
        revocations=lambda: revocations,
        backend=backend or MockBackend(script, clock=clock),
        budget=budget or Budget(calls=10**6, tokens=10**9, time_us=10**15),
        state_dir=private_dir(state_dir),
        lock_dir=private_dir(state_dir, "lock"),
        sample=sample or calm(),
        now=now if callable(now) else lambda: now,
        clock_us=clock,
        watch_seconds=0.05,
        **changes,
    )


def ask(text: Any = "Explain the failing assertion.", **options: Any) -> Any:
    options.setdefault("max_output_tokens", 64)
    return request([{"role": "user", "content": text}], **options)


def observed_host(cores: int = 18) -> Any:
    """A host record as a real probe on an Apple machine would give it. No such machine was used."""
    run = {"gpu": json.dumps({"SPDisplaysDataType": [{"sppci_model": "Apple Synthetic", "sppci_cores": "20"}]})}
    runtime = {"kind": "llama_cpp", "status": "present", "version": "1", "artifact_sha256": sha("runtime")}
    return hardware.probe(
        "/",
        run=lambda name, *_: run.get(name),
        system="Darwin",
        arch="arm64",
        memory_bytes=64 * GIB,
        cores=cores,
        runtimes=[runtime],
        label="synthetic-observed",
    )


class Measured:
    """Stands in for a session with a real runtime, to test what may be built on a complete receipt."""

    def __init__(self, prof: Record, clock: Clock) -> None:
        self.prof, self.clock = prof, clock

    def describe(self) -> Record:
        return {"profile_digest": self.prof["digest"], "measurement": "measured"}

    def load(self) -> Record:
        return {"load_us": 1, "peak_memory_bytes": GIB, "peak_memory_source": "synthetic"}

    def generate(self, _: Any, *, data_class: Any = None) -> Record:
        self.clock.advance(60 * 10**6)
        usage = {"prompt_tokens": 9, "completion_tokens": 9, "first_token_us": 1000, "latency_us": 60 * 10**6}
        return {"usage": {**usage, "peak_memory_bytes": GIB}}

    def unload(self) -> None:
        pass


def measured(model: Any, machine: Any, **options: Any) -> tuple[Record, Record]:
    """A profile and a receipt that `measure.usable` accepts. The numbers are invented."""
    clock = Clock()
    runtime = {"kind": "llama_cpp", "version": "1", "artifact_sha256": sha("runtime"), "backend": "metal"}
    prof = profile(model, machine, runtime=runtime, **options)
    receipt = measure.run(
        Measured(prof, clock),
        profile=prof,
        hardware=machine,
        requests=[None],
        clock_us=clock,
        sample=calm(),
        observed_at=NOW,
        source_revision="0" * 40,
    )
    return prof, receipt

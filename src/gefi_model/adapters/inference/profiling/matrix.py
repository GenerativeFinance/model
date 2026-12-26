"""Qualification matrix `gefi.model.qualification-matrix.v1`.

Every combination of host, candidate artifact, runtime and context gets one row with one of three outcomes:

- `measured`: a verified measurement receipt exists for exactly this combination;
- `refused`: a rule or the memory estimate already rules it out;
- `unavailable`: it might work, and the missing evidence is named.

Only `measured` rows may be routable. An estimate that fits is still `unavailable`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.approval import validate as validate_profile
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, seal
from gefi_model.adapters.inference.profiling.hardware import host_digest
from gefi_model.adapters.inference.profiling.measure import usable
from gefi_model.adapters.inference.profiling.memory import plan, workload
from gefi_model.adapters.inference.profiling.models import entry_digest, validate_candidates

SCHEMA = "gefi.model.qualification-matrix.v1"
RUNTIME_FORMATS = {"llama_cpp": "gguf", "mlx": "mlx", "ollama": "gguf"}
CONTEXTS = (8192, 16384, 32768)


def _row(candidate: Record, artifact: Record | None, host: Record, runtime: str, context: int, load: Record) -> Record:
    base: Record = {
        "host": host["snapshot"]["label"],
        "model_id": candidate["model_id"],
        "runtime": runtime,
        "context_tokens": context,
        "scheme": artifact["scheme"] if artifact else None,
        "artifact_repo": artifact["repo"] if artifact else None,
        "routable": False,
        "receipt_digest": None,
        "estimate": None,
    }
    refused: list[str] = []
    missing: list[str] = []
    if artifact is None:
        return {**base, "status": "unavailable", "reasons": [f"no_{RUNTIME_FORMATS[runtime]}_artifact_recorded"]}
    if runtime == "mlx" and candidate["task"] != "chat":
        refused.append(f"adapter_cannot_serve_{candidate['task']}")  # MlxBackend generates text only
    if candidate["architecture"] is None:
        missing.append("architecture_unverified")
    elif artifact["bytes"] is None:
        missing.append("artifact_size_unverified")
    else:
        estimate = plan(candidate["architecture"], artifact["bytes"], host, {**load, "context_tokens": context})
        base["estimate"] = {
            key: estimate[key]
            for key in (
                "status",
                "required_bytes",
                "headroom_bytes",
                "gpu_required_bytes",
                "gpu_limit_bytes",
                "gpu_limit_source",
            )
        }
        refused += estimate["reasons"]
    if refused:
        return {**base, "status": "refused", "reasons": refused}
    for fact in ("architecture", "license", "tool_support", "artifacts"):
        if candidate["evidence"][fact]["level"] != "primary":
            missing.append(f"{fact}_evidence_{candidate['evidence'][fact]['level']}")
    if not artifact["file_sha256"]:
        missing.append("artifact_digests_unverified")
    missing.append("rights_decision_absent")
    if host["evidence_class"] != "observed":
        missing.append("host_not_observed")
    if not any(r["kind"] == runtime and r["status"] == "present" for r in host["runtimes"]):
        missing.append("runtime_not_installed_or_not_observed")
    return {**base, "status": "unavailable", "reasons": [*missing, "measurement_absent"]}


def _file_problems(artifact: Record, entry: Record) -> list[str]:
    known = set(artifact["file_sha256"].values())
    if not known:
        return ["artifact_digests_unverified"]
    return [] if known <= {item["sha256"] for item in entry["files"]} else ["measurement_for_other_files"]


def build(
    candidates: Record,
    hosts: Any,
    *,
    runtimes: Sequence[str] = ("llama_cpp", "mlx"),
    contexts: Sequence[int] = CONTEXTS,
    load: Record | None = None,
    measured: Any = (),
    source_revision: str,
) -> Record:
    """`measured` holds (host label, model_id, scheme, runtime, context, entry, profile, receipt) tuples."""
    validate_candidates(candidates)
    load = load or workload()
    receipts = {}
    for label, model_id, scheme, runtime, context, entry, profile, receipt in measured:
        validate_profile(profile)
        if (
            profile["model_id"] != model_id
            or profile["entry_digest"] != entry_digest(entry)
            or entry["quantization"]["scheme"] != scheme
            or profile["runtime"]["kind"] != runtime
            or (profile["limits"]["context_tokens"] != context)
        ):
            raise Refusal("matrix_receipt_does_not_match_row")
        receipts[(label, model_id, scheme, runtime, context)] = (entry, profile, receipt)
    rows = []
    for host in hosts:
        for candidate in candidates["models"]:
            for runtime in runtimes:
                usable_artifacts = [a for a in candidate["artifacts"] if a["format"] == RUNTIME_FORMATS[runtime]] or [
                    None
                ]
                for artifact in usable_artifacts:
                    for context in contexts:
                        row = _row(candidate, artifact, host, runtime, context, load)
                        found = receipts.pop((row["host"], row["model_id"], row["scheme"], runtime, context), None)
                        if found:
                            entry, profile, receipt = found
                            # The label and the scheme are only names. What was measured is the host and the files.
                            if profile["host_digest"] != host_digest(host):
                                raise Refusal("matrix_receipt_for_other_host")
                            problems = usable(receipt, profile) + _file_problems(artifact, entry)
                            if row["status"] == "refused":
                                problems = row["reasons"] + problems
                            row.update(
                                status=row["status"] if problems else "measured",
                                reasons=problems,
                                receipt_digest=receipt["digest"],
                                routable=not problems,
                            )
                        rows.append(row)
    if receipts:
        raise Refusal("matrix_receipt_without_row")
    counts = {status: sum(row["status"] == status for row in rows) for status in ("measured", "refused", "unavailable")}
    return seal(
        {"schema": SCHEMA, "source_revision": source_revision, "workload": load, "counts": counts, "rows": rows}
    )

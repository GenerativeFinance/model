"""Model candidates `gefi.model.candidates.v1` and exact model entries.

A *candidate* describes an upstream model and what is known about it, with a source for each group of facts. A
candidate cannot be loaded. An *entry* names exact local files by SHA-256 and carries the licence and rights
decisions; only an entry can be budgeted for a load, verified on disk or qualified.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    digest,
    need_int,
    need_keys,
    need_str,
    when,
)
from gefi_model.adapters.inference.profiling.hardware import sha256_file

CANDIDATES_SCHEMA = "gefi.model.candidates.v1"
ENTRY_SCHEMA = "gefi.model.entry.v1"
UPSTREAM_ENTRY_SCHEMA = "gefi.intel-local.model-entry.v1"
WEIGHTS_DOMAIN = "gefi.intel-local.weights.v1"
FORMATS = ("gguf", "mlx")
TASKS = ("chat", "embedding", "reranking")
EVIDENCE = ("primary", "secondary", "unverified")
REVISION = re.compile(r"[a-f0-9]{40}|sha256:[a-f0-9]{64}")
FILE_PATH = re.compile(r"(?!/)(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9._/-]{1,255}")
USES = ("local_inference", "commercial_use", "redistribution", "training", "fine_tuning")


def validate_architecture(raw: Record) -> Record:
    """`cache` lists layer groups, because hybrid and sliding-window models do not hold full KV on every layer.

    - `kv`: full key/value cache, growing with context
    - `kv_window`: key/value cache capped at `window` tokens
    - `state`: a fixed recurrent state of `bytes_per_layer` per sequence
    """
    need_keys(
        raw, "architecture", ("total_params", "active_params", "layers", "max_context_tokens", "cache", "experts")
    )
    total = need_int(raw["total_params"], "total_params", 1)
    active = need_int(raw["active_params"], "active_params", 1, total)
    if raw["experts"] is None:
        if active != total:
            raise Refusal("active_below_total_without_experts")
    else:
        need_keys(raw["experts"], "experts", ("total", "active_per_token"))
        need_int(
            raw["experts"]["active_per_token"],
            "experts_active",
            1,
            need_int(raw["experts"]["total"], "experts_total", 2) - 1,
        )
    need_int(raw["max_context_tokens"], "max_context_tokens", 1)
    for group in raw["cache"]:
        kind = group.get("kind")
        if kind == "state":
            need_keys(group, "cache_group", ("kind", "layers", "bytes_per_layer"))
            need_int(group["bytes_per_layer"], "bytes_per_layer", 1)
        elif kind in ("kv", "kv_window"):
            need_keys(
                group,
                "cache_group",
                ("kind", "layers", "kv_heads", "head_dim") + (("window",) if kind == "kv_window" else ()),
            )
            for name in ("kv_heads", "head_dim") + (("window",) if kind == "kv_window" else ()):
                need_int(group[name], name, 1)
        else:
            raise Refusal("cache_group_kind_unknown")
        need_int(group["layers"], "cache_group_layers", 1)
    if sum(group["layers"] for group in raw["cache"]) != need_int(raw["layers"], "layers", 1):
        raise Refusal("cache_groups_do_not_cover_layers")
    return raw


def validate_candidates(raw: Record) -> Record:
    need_keys(raw, "candidates", ("schema", "observed_at", "models"))
    if raw["schema"] != CANDIDATES_SCHEMA:
        raise Refusal("candidates_schema")
    seen = set()
    for item in raw["models"]:
        need_keys(
            item,
            "candidate",
            (
                "model_id",
                "repo",
                "revision",
                "task",
                "architecture",
                "license",
                "tool_support",
                "artifacts",
                "evidence",
                "notes",
            ),
        )
        need_str(item["model_id"], "model_id", IDENT)
        if item["model_id"] in seen:
            raise Refusal(f"candidate_duplicate:{item['model_id']}")
        seen.add(item["model_id"])
        if item["task"] not in TASKS:
            raise Refusal("candidate_task_unknown")
        if item["revision"] is not None:
            need_str(item["revision"], "candidate_revision", REVISION)
        if item["architecture"] is not None:
            validate_architecture(item["architecture"])
        for artifact in item["artifacts"]:
            need_keys(
                artifact,
                "artifact",
                (
                    "repo",
                    "revision",
                    "format",
                    "scheme",
                    "bits_per_weight_milli",
                    "bytes",
                    "publisher",
                    "conversion",
                    "file_sha256",
                ),
            )
            if artifact["format"] not in (*FORMATS, "safetensors"):
                raise Refusal("artifact_format_unknown")
            if artifact["revision"] is not None:
                need_str(artifact["revision"], "artifact_revision", REVISION)
            for name, value in artifact["file_sha256"].items():
                need_str(name, "artifact_file", FILE_PATH)
                need_str(value, "artifact_sha256", HEX64)
        for fact, proof in item["evidence"].items():
            need_keys(proof, "evidence", ("level", "ref"))
            if proof["level"] not in EVIDENCE or (proof["level"] != "unverified") != bool(proof["ref"]):
                raise Refusal(f"evidence_malformed:{item['model_id']}:{fact}")
        for fact in ("architecture", "license", "tool_support", "artifacts"):
            if fact not in item["evidence"]:
                raise Refusal(f"evidence_missing:{item['model_id']}:{fact}")
    return raw


def validate_entry(raw: Record) -> Record:
    need_keys(
        raw,
        "entry",
        (
            "schema",
            "model_id",
            "revision",
            "task",
            "format",
            "quantization",
            "files",
            "architecture",
            "license",
            "rights",
            "template_sha256",
            "tokenizer_sha256",
            "conversion",
        ),
    )
    if raw["schema"] != ENTRY_SCHEMA:
        raise Refusal("entry_schema")
    need_str(raw["model_id"], "model_id", IDENT)
    need_str(raw["revision"], "model_revision_not_exact", REVISION)
    if raw["task"] not in TASKS or raw["format"] not in FORMATS:
        raise Refusal("entry_task_or_format_unknown")
    need_keys(raw["quantization"], "quantization", ("scheme", "bits_per_weight_milli"))
    need_int(raw["quantization"]["bits_per_weight_milli"], "bits_per_weight_milli", 1000, 32000)
    if not isinstance(raw["files"], list) or not raw["files"]:
        raise Refusal("entry_files_missing")
    for item in raw["files"]:
        need_keys(item, "entry_file", ("path", "sha256", "bytes"))
        need_str(item["path"], "entry_file_path", FILE_PATH)
        need_str(item["sha256"], "entry_file_sha256", HEX64)
        need_int(item["bytes"], "entry_file_bytes", 1)
    names = [item["path"] for item in raw["files"]]
    if names != sorted(set(names)):
        raise Refusal("entry_files_not_sorted_unique")
    validate_architecture(raw["architecture"])
    need_keys(raw["license"], "license", ("status", "spdx", "evidence_ref", "expires_at"))
    need_keys(raw["rights"], "rights", ("decision", "decision_ref", "grants"))
    if set(raw["rights"]["grants"]) != set(USES) or any(type(v) is not bool for v in raw["rights"]["grants"].values()):
        raise Refusal("rights_grants_malformed")
    if raw["rights"]["decision"] != "approved" and any(raw["rights"]["grants"].values()):
        raise Refusal("grants_without_approval")
    if raw["rights"]["decision"] == "approved":
        need_str(raw["rights"]["decision_ref"], "rights_decision_ref")
    if raw["task"] == "chat":
        need_str(raw["template_sha256"], "chat_template_missing", HEX64)
    need_str(raw["tokenizer_sha256"], "tokenizer_sha256", HEX64)
    need_keys(raw["conversion"], "conversion", ("source_repo", "source_revision", "tool", "tool_version"))
    return raw


def entry_digest(entry: Record) -> str:
    return digest(ENTRY_SCHEMA, validate_entry(entry))


def weight_digest(entry: Record) -> str:
    """Same domain and shape as INT-09, so revocations by weight digest apply to both registries."""
    return digest(WEIGHTS_DOMAIN, [dict(item) for item in entry["files"]])


def rights_reasons(entry: Record, now: str, use: str = "local_inference") -> list[str]:
    reasons = []
    if entry["license"]["status"] != "resolved" or not entry["license"]["spdx"]:
        reasons.append("license_unresolved")
    elif entry["license"]["expires_at"] is not None and when(entry["license"]["expires_at"]) <= when(now):
        reasons.append("license_expired")
    if entry["rights"]["decision"] != "approved":
        reasons.append(f"rights_{entry['rights']['decision']}")
    elif not entry["rights"]["grants"][use]:
        reasons.append(f"use_not_granted:{use}")
    return reasons


def file_marks(entry: Record, root: str | Path) -> list[tuple[int, ...]]:
    """Identity and change time of every registered file. Equal marks before hashing and after loading mean that the
    runtime opened the bytes that were hashed, because a write or a replacement moves the change time or the inode."""
    try:
        stats = [os.stat(Path(root) / item["path"]) for item in entry["files"]]
    except OSError as error:
        raise Refusal("weight_file_unavailable") from error
    return [(s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for s in stats]


def verify_files(entry: Record, root: str | Path) -> Any:
    """Hash every registered file under `root`. Extra weight or code files and links out of it are refused."""
    try:
        root = Path(root).resolve(strict=True)
    except OSError as error:
        raise Refusal("model_directory_missing") from error
    if not root.is_dir():
        raise Refusal("model_directory_missing")
    known = {item["path"]: item for item in entry["files"]}
    for name, item in known.items():
        path = root / name
        try:
            if not path.resolve(strict=True).is_relative_to(root):
                raise Refusal(f"weight_file_outside_root:{name}")
            if path.stat().st_size != item["bytes"] or sha256_file(path) != item["sha256"]:
                raise Refusal(f"weight_digest_mismatch:{name}")
        except OSError as error:
            raise Refusal(f"weight_file_unavailable:{name}") from error
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if name not in known and path.suffix in (".safetensors", ".gguf", ".py", ".json", ".jinja", ".model"):
            raise Refusal(f"unregistered_model_file:{name}")
    return weight_digest(entry)


def to_upstream(entry: Record) -> Record:
    """The INT-09 registry entry for a model whose layers all hold a full KV cache. Others have no exact equivalent."""
    arch = entry["architecture"]
    if len(arch["cache"]) != 1 or arch["cache"][0]["kind"] != "kv":
        raise Refusal("upstream_entry_requires_uniform_kv")
    group = arch["cache"][0]
    return {
        "schema": UPSTREAM_ENTRY_SCHEMA,
        "model_id": entry["model_id"],
        "revision": entry["revision"],
        "format": entry["format"],
        "quantization": dict(entry["quantization"]),
        "weights": [dict(f) for f in entry["files"]],
        "architecture": {
            "total_params": arch["total_params"],
            "active_params": arch["active_params"],
            "layers": arch["layers"],
            "kv_heads": group["kv_heads"],
            "head_dim": group["head_dim"],
            "max_context_tokens": arch["max_context_tokens"],
            "experts": arch["experts"],
        },
        "license": {k: entry["license"][k] for k in ("status", "spdx", "evidence_ref")},
        "rights": entry["rights"],
    }

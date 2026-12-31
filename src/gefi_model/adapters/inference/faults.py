"""What a refusal means and what may be done about it. One table, so that no caller invents its own reaction.

`kind` says who has to act. `restart` is the only kind that may be tried again without a change, and only for a request
without side effects. An unknown reason is `defect`: it is reported and never retried.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Kind = Literal["request", "policy", "capacity", "budget", "output", "runtime", "stopped", "defect"]
ACTIONS: dict[Kind, str] = {
    "request": "change the request",
    "policy": "ask the person who approves models or data",
    "capacity": "wait until the host is free",
    "budget": "stop, the allowance is spent",
    "output": "try another qualified route or abstain; the same input gives the same output",
    "runtime": "restart the runtime, then retry once",
    "stopped": "nothing, a person or a caller ended it",
    "defect": "report it with the receipt",
}
# The longest matching prefix wins.
_PREFIXES: dict[Kind, tuple[str, ...]] = {
    "request": (
        "max_total_tokens", "request_", "message_", "tool_name", "tool_parameters", "tool_malformed", "schema_",
        "response_schema",
        "context_", "output_limit", "max_output_tokens", "seed", "batch_", "prompt_not_utf8", "model_is_not_for",
        "data_class_unknown", "segment_id", "tool_missing", "tool_unknown_field", "output_tokens", "runtime_cannot",
        "non_canonical_value", "model_has_no_tool_calling",
        "query_", "probe_", "source_revision", "input_", "unit_", "currency_", "version_not_offered",
        "chart_image_",
    ),
    "policy": (
        "profile_", "approval_", "approver", "entry_", "host_changed", "format_unsupported", "model_revoked",
        "revocation_", "license_", "rights_", "use_not_granted", "clearance_", "refused", "weight", "unregistered_",
        "runtime_absent", "runtime_changed", "runtime_kind", "runtime_backend", "runtime_version", "runtime_artifact",
        "runtime_context", "runtime_serves", "runtime_slot", "runtime_missing", "runtime_malformed",
        "runtime_unknown_field", "runtime_not_given", "chat_template", "accelerator_missing", "memory_plan_",
        "insufficient_memory", "insufficient_storage", "exceeds_gpu", "context_exceeds_model", "limits_", "stop_",
        "only_concurrency", "output_limit_leaves", "file_", "model_", "endpoint_", "private_path", "gguf_file",
        "llama_backend_needs", "record_", "timestamp", "model_directory", "candidate", "evaluation_", "evidence_",
        "product_repo", "accelerators_", "active_below", "apple_gpu", "artifact_", "cache_group", "grants_",
        "hardware_", "upstream_", "workload_", "socket_path", "specialist_", "selection_", "finance_catalogue",
        "chart_table_unavailable", "chart_table_identity_mismatch",
    ),
    "capacity": (
        "host_busy", "host_lock", "session_busy", "insufficient_available", "memory_pressure", "available_memory",
        "swap_", "thermal_", "already_loaded", "queue_", "tenant_queue_full", "model_not_loaded", "runtime_unstable",
    ),
    "budget": ("budget_",),
    "output": (
        "tool_", "value_", "structured_", "response_", "json_", "finish_reason", "runtime_exceeded_limits",
        "embedding_", "rerank_", "draft_",
        "chart_axis_", "chart_candle_", "chart_cell_", "chart_form_", "chart_image_identity_mismatch", "chart_layout_",
        "chart_legend_", "chart_log_", "chart_mark_", "chart_panel_", "chart_pixel_", "chart_plot_", "chart_row_",
        "chart_scale_", "chart_table_visual_mismatch", "chart_ticks_", "chart_unattributed_", "chart_unit_",
        "chart_x_axis_",
    ),
    "runtime": (
        "transport_", "runtime_error", "runtime_exited", "runtime_properties", "runtime_start", "runtime_did",
        "request_timeout", "load_timeout", "usage_", "prompt_t",
    ),
    "stopped": ("cancelled", "closed_by_caller"),
    "defect": ("internal_error", "receipt_", "already_sealed", "matrix_", "pressure_level",
        "stop:", "measurement_", "simulation_", "result_", "engine_", "finance_", "comparison_",
        "experiment_", "peak_memory"),
}  # fmt: skip
_TABLE = sorted(((p, kind) for kind, names in _PREFIXES.items() for p in names), key=lambda pair: -len(pair[0]))


@dataclass(frozen=True)
class Fault:
    reason: str
    kind: Kind
    known: bool

    @property
    def action(self) -> str:
        return ACTIONS[self.kind]

    @property
    def retry(self) -> bool:
        """True if the same request may run again on a fresh runtime. A timeout would only be repeated."""
        return self.kind == "runtime" and not self.reason.startswith(("request_timeout", "load_timeout"))


def classify(reason: str) -> Fault:
    for prefix, kind in _TABLE:
        if reason.startswith(prefix):
            return Fault(reason, kind, True)
    return Fault(reason, "defect", False)

"""Local operator guidance for the operational health report."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from gefi_model.ops.contracts import HealthReport
from gefi_model.ops.service import INTEGRITY

_OPERATIONAL = {"halt", "limits", "runtime", "stale_workers", "state_size"}


@dataclass(frozen=True)
class Incident:
    level: Literal["normal", "operator", "security"]
    failed_checks: tuple[str, ...]
    actions: tuple[str, ...]


def triage(report: HealthReport) -> Incident:
    """Classify control failures without executing actions or granting authority."""
    failed = {check.name for check in report.checks if check.status != "ok"}
    seen = {check.name for check in report.checks}
    missing = INTEGRITY - seen
    if report.mode == "stopped" or INTEGRITY.intersection(failed) or missing:
        return Incident(
            "security", tuple(sorted(failed | missing)),
            ("engage_halt", "restrict_state_access", "preserve_independent_checkpoints", "escalate_to_security"),
        )  # fmt: skip
    failed |= _OPERATIONAL - seen
    if failed or report.mode == "read_only":
        return Incident(
            "operator", tuple(sorted(failed)),
            ("keep_work_blocked", "reconcile_workers_and_authority", "notify_duty_operator"),
        )  # fmt: skip
    return Incident("normal", (), ())

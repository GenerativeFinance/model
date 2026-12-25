"""Read-only GitHub intake (issue #12). It sends GET requests to one host and cannot send anything else."""

from gefi_model.adapters.github.client import GitHubReader, HttpsTransport, Response, Transport
from gefi_model.adapters.github.intake import IntakeSnapshot, PullSnapshot, snapshot_issue, task_from_snapshot

__all__ = [
    "GitHubReader",
    "HttpsTransport",
    "IntakeSnapshot",
    "PullSnapshot",
    "Response",
    "Transport",
    "snapshot_issue",
    "task_from_snapshot",
]

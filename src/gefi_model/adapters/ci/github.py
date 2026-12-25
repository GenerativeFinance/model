"""Turn GitHub API documents that an authorized collector saved into a `CiReceipt`. No request is made here."""

from __future__ import annotations

import re
from typing import Any, Literal

from gefi_model.adapters.ci.contracts import CiReceipt
from gefi_model.adapters.repo.extract import workflow_jobs
from gefi_model.canonical import canonical_bytes
from gefi_model.errors import GefiModelError

Phase = Literal["setup", "lane", "after"]


class ReceiptError(GefiModelError):
    """The API documents do not describe one job attempt of this workflow."""


def lane_step(workflow: str, lane: str) -> str | None:
    """Name of the step that runs `ci/run.py <lane>` in the job with that key."""
    job = next((j for j in workflow_jobs(workflow) if j["job"] == lane), None)
    if job is None:
        raise ReceiptError("workflow_job_unknown", lane)
    name = None
    for line in workflow.split("\n")[job["start"] : job["end"]]:
        if re.match(r"\s*- ", line):
            name = None
        if m := re.match(r"\s*(?:- )?name:\s*(.+?)\s*(?:#.*)?$", line):
            name = m[1].strip("\"'")
        if re.search(rf"\bci/run\.py {re.escape(lane)}\b", line):
            return name
    return None


def failed_phase(steps: list[dict[str, Any]], lane_name: str | None) -> Phase | None:
    """Setup, the lane itself, or later. None when no step failed or the lane step cannot be told apart."""
    ordered = sorted(steps, key=lambda s: s["number"])
    bad = next((n for n, s in enumerate(ordered) if s.get("conclusion") in ("failure", "timed_out")), None)
    at = [n for n, s in enumerate(ordered) if s.get("name") == lane_name]
    if bad is None or len(at) != 1:
        return None
    return "setup" if bad < at[0] else "lane" if bad == at[0] else "after"


def receipt(
    run: dict[str, Any], job: dict[str, Any], artifacts: list[dict[str, Any]], *,
    lane: str, tested_sha: str, workflow: str, workflow_sha: str, observed_at: str, integration: str = "integrated",
) -> CiReceipt:  # fmt: skip
    """`tested_sha` comes from the collector's own look at the merge ref: GitHub's run document has only the head."""
    if job.get("run_id") != run.get("id") or job.get("run_attempt") != run.get("run_attempt"):
        raise ReceiptError("job_of_another_run", str(job.get("id")))
    wanted = f"platform-intelligence-{lane}-attempt-{run['run_attempt']}"
    mine = [a for a in artifacts if a.get("name") == wanted and (a.get("workflow_run") or {}).get("id") == run["id"]]
    if len(mine) > 1:
        raise ReceiptError("artifact_ambiguous", wanted)
    known = next((j for j in workflow_jobs(workflow) if j["job"] == lane), None)
    if known is None or job.get("name") != (known["name"] or lane):
        raise ReceiptError("job_name_mismatch", lane)
    artifact = None
    if mine:
        kind, _, value = str(mine[0].get("digest")).partition(":")
        if kind != "sha256":
            raise ReceiptError("artifact_digest_missing", wanted)
        artifact = {"id": mine[0]["id"], "name": wanted, "sha256": value, "expires_at": mine[0]["expires_at"]}
    phase = failed_phase(job.get("steps") or [], lane_step(workflow, lane))
    if job["conclusion"] in ("success", "skipped", "startup_failure"):
        phase = None
    document = {
        "contract": CiReceipt.CONTRACT, "repo": run["repository"]["full_name"],
        "workflow_path": str(run["path"]).partition("@")[0], "workflow_sha": workflow_sha, "event": run["event"],
        "head_sha": run["head_sha"], "tested_sha": tested_sha, "run_id": run["id"], "run_attempt": run["run_attempt"],
        "lane": lane, "job_id": job["id"], "conclusion": job["conclusion"], "failed_phase": phase,
        "artifact_state": "absent" if not mine else "expired" if mine[0].get("expired") is not False else "available",
        "artifact": artifact, "observed_at": observed_at, "integration": integration,
    }  # fmt: skip
    return CiReceipt.model_validate_json(canonical_bytes(document))

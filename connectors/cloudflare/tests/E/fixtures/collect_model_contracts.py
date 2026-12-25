"""Writes `model-contracts.json` with the real contract code of model pull requests 89 and 90.

Run it in a checkout of branch `claude/s04-24-operations` at 737f7b9a0aec62b037f36ce3d1aaa995c851d4c5:

    uv run python collect_model_contracts.py > model-contracts.json

All data is invented. Only the document shapes come from the other session.
"""

import json
import tempfile
from pathlib import Path

from gefi_model.ops.contracts import CostRates, OpsLimits, Reviewed, TaskClosed, Usage
from gefi_model.ops.drill import REPO, Site, about
from gefi_model.ops.score import scorecard
from gefi_model.profiles.operations.release import ReleaseEvidence, review_release

RATES = CostRates(
    energy_microusd_per_kwh=200_000,
    machine_microusd_per_hour=360_000,
    reviewer_microusd_per_hour=36_000_000,
    source="synthetic",
)
COMMON = {
    "max_attempts": 2,
    "machine_ms_per_day": 1000,
    "stale_after_seconds": 60,
    "retention_days": 30,
    "max_state_bytes": 1000,
    "issued_at": "2026-01-01T00:00:00Z",
    "expires_at": "2026-02-01T00:00:00Z",
}

found = {}
with tempfile.TemporaryDirectory() as folder:
    site = Site(Path(folder))
    ops = site.operations(None)
    found["health_halted"] = ops.health()
    site.release(ops)
    found["health_ready"] = ops.health()
    found["scorecard_none"] = scorecard(ops.events.events(), RATES)
    for number, outcome in enumerate(("failed", "timed_out", "succeeded"), 1):
        ops.start_run(repo=REPO, task_id="task-1", run_id=f"run-{number}", **about("task-1"))
        used = Usage(queue_ms=10, inference_ms=0, test_ms=5, machine_ms=36_000, energy_mj=1_800_000, hosted_microusd=0)
        ops.events.finish(f"run-{number}", outcome, used)
    ops.events.review("run-3", Reviewed(verdict="approved", receipt_digest="2" * 64, reviewer_ms=100_000))
    ops.events.close_task("task-1", TaskClosed(decision="accepted", decision_digest="1" * 64))
    found["scorecard"] = scorecard(ops.events.events(), RATES)
    found["scorecard_unpriced"] = scorecard(ops.events.events(), None)
found["limits_hosted"] = OpsLimits(
    limits_id="synthetic-1", hosted_microusd_per_day=2_000_000, hosted_approval="approval-1", **COMMON
)
found["limits_local"] = OpsLimits(limits_id="synthetic-2", hosted_microusd_per_day=0, hosted_approval=None, **COMMON)
evidence = ReleaseEvidence.model_validate_json(Path("cases/jobs/releases/clean.json").read_text())
found["release_review"] = review_release(evidence)
print(json.dumps({name: item.model_dump(mode="json") for name, item in found.items()}, indent=1, sort_keys=True))

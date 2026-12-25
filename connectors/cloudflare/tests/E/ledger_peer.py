"""Test peer: applies commands from standard input to the real operational ledger of a synthetic installation.

Input: {"steps": [{"commands": [...], "evidence": {...}, "may_halt": false}], "ask": [{"task_id", "role", "binding"}]}.
Output: the answer to each step, the resume points, and the ledger's own scorecard, totals and health.
"""

import json
import sys
import tempfile
from pathlib import Path

from gefi_model.errors import GefiModelError
from gefi_model.ops.drill import Site
from gefi_model.ops.events import history
from gefi_model.ops.score import scorecard

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "automation"))
from ledger_bridge import apply

request = json.load(sys.stdin)
with tempfile.TemporaryDirectory() as folder:
    site = Site(Path(folder))
    operations = site.operations(None)
    before = operations.health().mode
    if request.get("release", True):
        site.release(operations)
    answers = []
    for step in request["steps"]:
        site.now += step.get("wait", 0)
        try:
            answers.append(
                apply(operations, step["commands"], step.get("evidence"), may_halt=step.get("may_halt", False))
            )
        except GefiModelError as error:
            answers.append(str(error.code))
    entries = len(operations.trust.checked(operations.noted_trust_head))
    points = []
    for ask in request.get("ask", []):
        point = operations.events.resume_point(ask["task_id"], ask["role"], ask["binding"], entries)
        points.append(point.model_dump(mode="json", include={"stage", "state_digest"}) if point else None)
    operations.events.verify()
    runs = history(operations.events.events())
    print(
        json.dumps(
            {
                "before": before,
                "answers": answers,
                "resume": points,
                "outcomes": {name: run.finished.outcome if run.finished else None for name, run in runs.items()},
                "integrations": sorted({str(e.integration.value) for e in operations.events.events()}),
                "health": operations.health().model_dump(mode="json"),
                "scorecard": scorecard(operations.events.events(), None).model_dump(mode="json"),
            }
        )
    )

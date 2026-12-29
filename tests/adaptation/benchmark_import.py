"""Rehearse routing-import performance on 10,080 synthetic run records."""

from __future__ import annotations

import json
import resource
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from adaptation.test_records import BASE, LIMITS, WORDS, cases, clean, except_research, plans, record, statement
from knowledge_support import NOW

from gefi_model.adaptation.records import import_records
from gefi_model.contracts.common import Integration


def measure() -> dict[str, object]:
    listed = cases(420)
    synthetic = {"evidence_class": "synthetic"}
    control = record(wins=except_research, cases=listed, dataset=synthetic, integration="mock")
    lexical = record(WORDS, cases=listed, dataset=synthetic, integration="mock")
    fixed = plans((BASE, WORDS), listed=listed, integration=Integration.MOCK)
    supplied = statement(control, lexical, plans=fixed, integration="mock")
    times = []
    for order in ((control, lexical), (lexical, control), (control, lexical)):
        began = time.perf_counter()
        made = import_records(order, supplied, LIMITS, clean, decision_id="benchmark", now=NOW)
        times.append(time.perf_counter() - began)
        assert made.decision.integration is Integration.MOCK
        assert all(place.proposed == BASE for place in made.decision.domains)
        if len(times) == 1:
            first = (made.decision, made.inputs, made.report)
        else:
            assert (made.decision, made.inputs, made.report) == first

    return {
        "integration": "mock",
        "runs": len(control["runs"]) + len(lexical["runs"]),
        "median_ms": round(statistics.median(times) * 1000, 1),
        "peak_rss_native": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "domains": {d.domain: d.proposed for d in made.decision.domains},
        "comparisons": {d: result.to_wire() for d, result in made.candidates[1].results.items()},
        "research_effort": {
            arm.approach: arm.effort["research"].to_wire()
            | {"microusd_per_accepted_task": arm.effort["research"].per_accepted_task()}
            for arm in made.candidates
        },
    }


if __name__ == "__main__":
    sys.stdout.write(json.dumps(measure(), sort_keys=True) + "\n")

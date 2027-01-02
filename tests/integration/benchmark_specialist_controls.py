"""Measure three explanation controls after the same verified synthetic GF-M38 calculation."""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Callable
from typing import Any

from gefi_model.canonical import digest
from gefi_model.controller.specialist_run import Found
from gefi_model.evaluation.explanation import EXPLANATION, case, typed
from gefi_model.plugins.specialist_rehearsal import RUNWAY, FixtureParts, example, fixture

Json = dict[str, Any]
NOW = "2026-12-28T10:00:00Z"


def measure(samples: int) -> Json:
    held = fixture()
    task = example(held, "benchmark-controls")
    parts = FixtureParts(held)
    for preflight in (parts.identity, parts.rights, parts.selection):
        checked = preflight(task, NOW)
        if checked.refused or checked.unavailable:
            raise RuntimeError("the synthetic request did not pass its preflight")
    checked = parts.calculation(task, task.digest())
    if checked.refused or checked.unavailable or "calculation_oracle" not in checked.evidence:
        raise RuntimeError("the synthetic calculation did not verify")
    receipt = checked.output
    notes = [
        {**{k: v for k, v in note.items() if k != "text"}, "digest": digest(note["text"])} for note in held["evidence"]
    ]
    case_record = case(
        case_id=task.scope.query_id, family="runway", tenant=task.scope.tenant, receipt=receipt,
        data_vintage=held["data"]["as_of"], wanted=held["profile"]["wanted"],
        conclusions=held["profile"]["conclusions"], evidence=notes,
    )  # fmt: skip

    def template(retrieve: bool) -> Found:
        claims = [
            {"id": f"c{index}", "kind": "value", "pointer": path, "value": typed(receipt["answer"], "GF-M38", path)}
            for index, path in enumerate(held["profile"]["wanted"], 1)
        ]
        basis = next(claim["id"] for claim in claims if claim["pointer"] == "projection.zeroCashCrossing.status")
        claims.append({
            "id": "c10", "kind": "conclusion", "code": "cash_runs_out_in_the_horizon", "basis": [basis],
            "certainty": "given_the_inputs",
        })  # fmt: skip
        if retrieve:
            pinned = {entry.name: entry.digest for entry in task.evidence}
            for index, note in enumerate(held["evidence"], 20):
                text = note["text"]
                if pinned.get(note["id"]) != digest(text):
                    raise RuntimeError("the retrieved fixture text differs from its pin")
                claims.append({
                    "id": f"c{index}", "kind": "citation", "evidence": note["id"], "digest": pinned[note["id"]],
                    "start": 0, "end": len(text), "quote": text,
                })  # fmt: skip
        return Found(output={
            "schema": EXPLANATION, "case": case_record["digest"], "tenant": task.scope.tenant,
            "subject": {"name": "fixture-template", "revision": "v1", "prompt_digest": digest("fixed template")},
            "operation": RUNWAY, "engine_receipt": receipt["digest"], "engine_version": receipt["version"],
            "data_vintage": held["data"]["as_of"], "state": "answered", "reason": None, "claims": claims,
        })  # fmt: skip

    def run(opening: Callable[[], Found]) -> Json:
        spent = []
        verdicts = []
        tokens = 0
        calls = parts.model_calls
        for _ in range(samples):
            began = time.perf_counter_ns()
            got = opening()
            if got.refused or got.unavailable:
                raise RuntimeError("a synthetic explanation producer was unavailable")
            verdict = parts.explanation(task, receipt, got.output, NOW)
            spent.append((time.perf_counter_ns() - began) / 1e6)
            verdicts.append("accepted" if not (verdict.refused or verdict.unavailable) else "withheld")
            tokens += got.model_tokens
        p95 = sorted(spent)[(95 * samples + 99) // 100 - 1]
        return {
            "p50_ms": round(statistics.median(spent), 2), "p95_ms": round(p95, 2),
            "runtime_calls": parts.model_calls - calls, "fixture_tokens": tokens,
            "accepted": verdicts.count("accepted"), "withheld": verdicts.count("withheld"),
        }  # fmt: skip

    return {
        "integration": "mock", "scorer": "independent explanation verifier", "qualified": False,
        "samples_per_control": samples, "calculation_receipt": receipt["digest"],
        "deterministic_template": run(lambda: template(False)),
        "retrieval_only": run(lambda: template(True)),
        "scripted_model": run(lambda: parts.inference(task, receipt, task.digest(), task.budget.model_tokens)),
    }  # fmt: skip


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20, choices=range(1, 101), metavar="1-100")
    print(json.dumps(measure(parser.parse_args().samples), indent=2, sort_keys=True))

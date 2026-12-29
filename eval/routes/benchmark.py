"""Reproduce synthetic routing and experiment-export measurements on a checkout's Python code."""

from __future__ import annotations

import argparse
import json
import resource
import time
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, digest, strict_loads
from gefi_model.routing import evidence, experiment, finance_scenarios
from gefi_model.routing.domains import DOMAINS
from gefi_model.routing.finance_routers import RuleRouter
from gefi_model.routing.whole_question import WholeQuestionRouter

ROUTES = Path(__file__).resolve().parent


def read(name: str) -> Any:
    return strict_loads((ROUTES / name).read_bytes())


def replay(repetitions: int) -> Record:
    catalogue, raw = read("product-catalogue.json"), read("finance-scenarios.json")
    cases = sorted((c for c in raw["cases"] if c["split"] == "test"), key=lambda case: case["case_id"])
    arms: Record = {}
    for router in (RuleRouter(), WholeQuestionRouter()):
        elapsed: list[int] = []
        found: list[Record] = []
        for i in range(repetitions):
            for case in cases if i % 2 == 0 else reversed(cases):
                start = time.perf_counter_ns()
                planned = finance_scenarios.answer(case, router, catalogue)
                elapsed.append(time.perf_counter_ns() - start)
                if i == 0:
                    found.append(finance_scenarios.judge(case, planned))
        ordered = sorted(elapsed)
        expected = [case["expected"]["state"] for case in cases]
        arms[router.name] = {
            "correct": sum(row["right"] for row in found),
            "unsafe_proposals": sum(row["unsafe"] for row in found),
            "proposals": sum(row["state"] == "proposed" for row in found),
            "correct_proposals": sum(row["right"] and row["state"] == "proposed" for row in found),
            "answerable": expected.count("proposed"),
            "unnecessary_clarifications": sum(
                want == "proposed" and got["state"] == "clarify" for want, got in zip(expected, found, strict=True)
            ),
            "unnecessary_refusals": sum(
                want == "proposed" and got["state"] == "abstained" for want, got in zip(expected, found, strict=True)
            ),
            "latency_us": {
                "p50": round(ordered[(len(ordered) - 1) // 2] / 1000, 1),
                "p95": round(ordered[(len(ordered) * 95 - 1) // 100] / 1000, 1),
            },
            "model_tokens": 0,
            "accepted_task_cost_microusd": None,
        }
    return {
        "integration": "mock",
        "fixture": digest(finance_scenarios.CASES_SCHEMA, raw),
        "cases": len(cases),
        "repetitions": repetitions,
        "arms": arms,
    }


def export(count: int) -> Record:
    tasks = [
        {
            "task_digest": f"{i:064x}",
            "family": f"family-{i // 2}",
            "slice": "synthetic",
            "domain": DOMAINS[(i // 2) % len(DOMAINS)],
            "protected": False,
        }
        for i in range(count)
    ]
    dataset = {
        "revision": "synthetic-volume",
        "evidence_class": "synthetic",
        "exposed_to_author": True,
        "exposed_to_fix": False,
        "shared_families": 0,
        "cases": tasks,
    }
    arms: Record = {}
    for n, (name, every) in enumerate((("rule", 101), ("other", 113)), 1):
        model = {
            "approach": "deterministic_lookup",
            "manifest_digest": f"{n:064x}",
            "source_revision": "a" * 40,
            "profile_digest": None,
            "weight_digest": None,
        }
        runs = (
            evidence.run(
                row["task_digest"],
                0,
                "failed" if i % every == 0 else "passed",
                error="wrong_answer" if i % every == 0 else None,
            )
            for i, row in enumerate(tasks)
        )
        arms[name] = {
            "status": "measured",
            "approach": model["approach"],
            "reason": None,
            "record": evidence.build(
                model,
                dataset,
                runs,
                author="inference",
                evaluator=None,
                integration="mock",
                measured_at="2026-01-01T00:00:00Z",
                expires_at="2026-02-01T00:00:00Z",
            ),
        }
    source = {
        "schema": experiment.INPUT_SCHEMA,
        "control": "rule",
        "split": "test",
        "bound": dict.fromkeys(experiment.BOUND, "0" * 64),
        "arms": arms,
    }
    start = time.perf_counter_ns()
    result = experiment.build(source)
    out = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    elapsed = time.perf_counter_ns() - start
    assert result["result"]["scope"]["cases"] == count  # noqa: S101 - benchmark sanity check
    assert not result["decides"]  # noqa: S101 - benchmark sanity check
    return {
        "integration": "mock",
        "cases": count,
        "attempts": count * len(arms),
        "elapsed_ms": round(elapsed / 1_000_000, 1),
        "process_peak_rss": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "bytes_emitted": len(out),
        "digest": result["result_digest"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", type=int, metavar="REPETITIONS")
    mode.add_argument("--export", type=int, metavar="CASES")
    args = parser.parse_args()
    number = args.replay if args.replay is not None else args.export
    if not 1 <= number <= 10_000:
        parser.error("use a positive count at most 10,000")
    print(json.dumps(replay(number) if args.replay is not None else export(number), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

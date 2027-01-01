"""Replay the same public synthetic cases through the existing and institutional planners."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, need_int, need_keys, percentile, seal
from gefi_model.routing import finance, finance_plan, finance_scenarios, institutional
from gefi_model.routing.whole_question import WholeQuestionRouter

CASES_SCHEMA = "gefi.model.institutional-finance-cases.v1"
SCHEMA = "gefi.model.institutional-finance-benchmark.v1"
BUDGET = {"calls": 8, "milliseconds": 40000, "microusd": 0}


class _SyntheticGrants:
    def operation(self, project: str, principal: str, operation: str) -> bool:
        return project == "demo" and principal == "analyst"

    def dataset(self, project: str, principal: str, dataset: str) -> bool:
        return project == "demo" and principal == "analyst"


def _prepare(raw: Record, catalogue: Record) -> list[tuple[Record, list[Record], Record]]:
    need_keys(raw, "institutional_cases", ("schema", "evidence_class", "cases"))
    if raw["schema"] != CASES_SCHEMA or raw["evidence_class"] != "synthetic" or not isinstance(raw["cases"], list):
        raise Refusal("institutional_cases_invalid")
    if not raw["cases"] or len(raw["cases"]) > 250:
        raise Refusal("institutional_cases_count")
    known = {entry["operation"] for entry in catalogue["entries"]}
    datasets = {name for entry in catalogue["entries"] for name in entry["datasets"]}
    prepared = []
    names = set()
    for case in raw["cases"]:
        need_keys(case, "institutional_case", ("id", "text", "scope", "inputs", "evidence", "expected"))
        expected = need_keys(case["expected"], "institutional_expected", ("state", "operations", "clarification"))
        need_keys(case["scope"], "institutional_scope", (), ("entity", "period", "currency", "project"))
        if (
            not isinstance(case["id"], str)
            or case["id"] in names
            or case["evidence"] not in ("fresh", "stale")
            or expected["state"] not in finance_plan.STATES
            or not isinstance(expected["operations"], list)
            or any(not isinstance(op, str) or op not in known for op in expected["operations"])
            or bool(expected["operations"]) != (expected["state"] == "proposed")
            or (expected["clarification"] is not None) != (expected["state"] == "clarify")
        ):
            raise Refusal("institutional_case_invalid")
        names.add(case["id"])
        data = dict.fromkeys(datasets, "stale") if case["evidence"] == "stale" else {}
        questions = finance_scenarios._questions({**case, "also": [], "data": data})
        prepared.append((case, questions, finance_scenarios._vintages(catalogue, data)))
    return prepared


def run(catalogue: Record, raw: Record, repeats: int = 30) -> tuple[Record, Record]:
    need_int(repeats, "repeats", 1, 100)
    prepared = _prepare(raw, finance.validate_catalogue(catalogue))
    router = WholeQuestionRouter()
    arms: dict[str, Callable[..., Record]] = {"whole_question": finance_plan.plan, "institutional": institutional.plan}
    reports, timing = {}, {}
    options: Any = {
        "catalogue": catalogue,
        "grants": _SyntheticGrants(),
        "now": finance_scenarios.NOW,
        "expires_at": finance_scenarios.UNTIL,
        "proposed_by": "session-inference",
        "budget": BUDGET,
    }
    for name, run_arm in arms.items():
        extra = {"router": router} if name == "whole_question" else {}
        samples: list[int] = []
        rows: list[Record] = []
        for iteration in range(repeats):
            for case, asked, vintages in prepared:
                start = time.perf_counter_ns()
                result = run_arm(asked, **options, **extra, vintages=vintages)
                samples.append(time.perf_counter_ns() - start)
                actual = result["state"]
                observed = [part["operation"] for part in result["parts"]] if actual == "proposed" else []
                want = case["expected"]
                if iteration == 0:
                    rows.append(
                        {
                            "id": case["id"],
                            "expected": want["state"],
                            "actual": actual,
                            "correct": actual == want["state"] and observed == want["operations"],
                            "operations": observed,
                            "clarification": result.get("reason") if actual == "clarify" else None,
                            "targeted": (
                                name == "institutional"
                                and actual == "clarify"
                                and result.get("reason") == want["clarification"]
                            ),
                            "limits": result["limits"] if observed else None,
                            "executed": result["executed"],
                        }
                    )
        correct = [row for row in rows if row["actual"] == "proposed" and row["correct"]]
        reports[name] = {
            "cases": rows,
            "correct": sum(row["correct"] for row in rows),
            "proposal_precision": [len(correct), sum(row["actual"] == "proposed" for row in rows)],
            "supported_coverage": [len(correct), sum(row["expected"] == "proposed" for row in rows)],
            "clarification_effectiveness": [
                sum(row["expected"] == row["actual"] == "clarify" for row in rows),
                sum(row["expected"] == "clarify" for row in rows),
            ],
            "targeted_clarifications": sum(row["targeted"] for row in rows) if name == "institutional" else None,
            "unsupported_refusal": [
                sum(row["expected"] == row["actual"] == "abstained" for row in rows),
                sum(row["expected"] == "abstained" for row in rows),
            ],
            "executed": sum(row["executed"] for row in rows),
            "accepted_task_reservations": {
                key: sum(row["limits"][key] for row in correct) for key in finance_plan.LIMITS
            },
        }
        timing[name] = {
            "samples": len(samples),
            "proposal_ns_p50": percentile(samples, 500),
            "proposal_ns_p95": percentile(samples, 950),
            "routing_ns_per_accepted_task": sum(samples) // (repeats * len(correct)) if correct else None,
        }
    return seal(
        {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "independent_labels": False,
            "cases_digest": digest(CASES_SCHEMA, raw),
            "catalogue_digest": digest(finance.CATALOGUE_SCHEMA, catalogue),
            "actual_engine_cost_microusd": None,
            "actual_model_tokens": 0,
            "arms": reports,
        }
    ), timing

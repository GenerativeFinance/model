"""Measure ranked leads, scoped retrieval and compact evidence from fixed engineering cases."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from repo.engineering_cases import CASES, CONFIG, PY_CALC, PY_TEST, RS_LIB, RS_TEST, TS_API, history, open_index
from repo.support import ROOT
from repo.test_engineering_intelligence import evidence

from gefi_model.adapters.ci.explain import explain
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.store import Store
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.diagnosis.investigate import investigate

RUNWAY_FIXTURE = "platform/packages/calc/fixtures/runway-v1.json"
RUNWAY_TS_TEST = "platform/packages/calc/src/runway.test.ts"
INTRODUCED_RUNWAY = "73c88d32ca07ae02781025a3e74059feef48b81f"
RUNWAY_PARENT = "2b5676e39506bdcbddedf26dc79450622fdbec73"


def latencies(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {"p50_ms": round(median(ordered), 3), "p95_ms": round(ordered[-(len(ordered) // 20 + 1)], 3)}


def synthetic(folder: Path, distractors: int, repeats: int) -> dict[str, Any]:
    git, good, bad, store = history(folder, distractors)
    with open_index(git, store, good) as before, open_index(git, store, bad) as after:
        record = evidence(after, folder)
        scores, context_sizes, timings = {}, {}, []
        for case in CASES:
            for _ in range(repeats):
                started = perf_counter()
                found = investigate(git, good, bad, after, case.symptom(), good_index=before, arm="graph")
                timings.append(1000 * (perf_counter() - started))
            scores[case.name] = next((h.rank for h in found.hypotheses if case.cause in h.paths), None)
            context_sizes[case.name] = len(
                json.dumps([h.to_wire() for h in found.hypotheses[:3]], separators=(",", ":")).encode()
            )
        scoped = f"platform/packages/extra/p{distractors - 1:04}/lib.ts#VERSION"
        started = perf_counter()
        try:
            resolved = after.resolve(scoped)
        except QueryError:
            resolved = []
        symbol_ms = 1000 * (perf_counter() - started)
        started = perf_counter()
        traced = explain(record, index=after)
        trace_ms = 1000 * (perf_counter() - started)
        impact = after.impact(f"{PY_CALC}#plan_runway")
        return {
            "integration": "mock", "unrelated_commit_files": distractors, "repeats_per_case": repeats,
            "good": good, "bad": bad, "ranks": scores, "top_one": sum(r == 1 for r in scores.values()),
            "top_three": sum(1 <= r <= 3 for r in scores.values() if r is not None),
            "rank_latency": latencies(timings), "top_three_hypothesis_json_bytes": context_sizes,
            "scoped_symbol_found": bool(resolved), "scoped_symbol_ms": round(symbol_ms, 3),
            "ci_named_test_cited": bool(traced.first_failure and traced.first_failure.source
                                        and traced.first_failure.file == PY_TEST),
            "ci_source_ms": round(trace_ms, 3), "ci_explanation_bytes": len(traced.canonical()),
            "impact_runway_test_found": any(p["symbol"] == "RunwayTests.test_total" for p in impact.affected),
            "impact_unrelated_test_found": any(p["symbol"] == "ArchiveTests.test_total" for p in impact.affected),
        }  # fmt: skip


def public(folder: Path, product_repo: Path, compare_revision: str | None) -> dict[str, Any]:
    lock = json.loads((ROOT / "contracts/gefi-lock.json").read_bytes())
    git, store = Git(product_repo), Store(folder / "public-index")
    pin = git.commit(lock["base"]["commit"])
    started = perf_counter()
    receipt = store.build(git, Bridge(str(product_repo), lock, folder / "upstream"), pin, use_members=False)
    build_ms = round(1000 * (perf_counter() - started), 3)
    results, times = {}, []
    cases = (
        ("python_runway", f"{PY_CALC}#plan_runway", (PY_TEST,)),
        ("rust_service_contract", f"{RS_LIB}#validate", (RS_TEST,)),
        ("typescript_api", f"{TS_API}#readProjectFinanceSchedule", (TS_API.removesuffix(".ts") + ".test.ts",)),
        ("infra_worker", CONFIG, ()),
        ("cross_language_fixture", RUNWAY_FIXTURE, (RUNWAY_TS_TEST, PY_TEST)),
    )
    with Index(git, store.open(pin)[0]) as index:
        for label, target, expected in cases:
            started = perf_counter()
            result = index.impact(target, depth=2)
            elapsed = 1000 * (perf_counter() - started)
            times.append(elapsed)
            located = {p["path"] for p in result.affected}
            path, _, _ = target.partition("#")
            line = result.target[0]["line"]
            citation = index.cite(path, line, line).reference
            results[label] = {
                "path": path, "line": line, "blob": index.file(path)[1], "source_digest": citation.content_sha256,
                "expected_dependents_found": sorted(set(expected) & located),
                "expected_dependents_missing": sorted(set(expected) - located),
                "latency_ms": round(elapsed, 3), "context_bytes": len(json.dumps(result.affected[:3]).encode()),
            }  # fmt: skip
    changes = git.changes(RUNWAY_PARENT, INTRODUCED_RUNWAY)
    assert git.is_ancestor(INTRODUCED_RUNWAY, pin)
    assert PY_CALC in changes
    return {
        "scope": "public source and Git history only", "pin": pin, "build_ms": build_ms,
        "records": receipt["records_total"], "cases": results, "impact_latency": latencies(times),
        "runway_introduction": INTRODUCED_RUNWAY, "runway_parent": RUNWAY_PARENT,
        "runway_path_added": changes[PY_CALC][1] is None,
        "comparison_revision": compare_revision,
        "changed_pins": sorted(set(git.changes(pin, compare_revision)) & {case[1].split("#")[0] for case in cases})
        if compare_revision else None,
    }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distractors", type=int, default=80)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--product-repo", type=Path)
    parser.add_argument("--compare-revision")
    args = parser.parse_args()
    if args.distractors < 1 or args.repeats < 1:
        parser.error("distractors and repeats must be positive")
    with tempfile.TemporaryDirectory(prefix="engineering-bench-") as name:
        folder = Path(name)
        report = {"synthetic": synthetic(folder, args.distractors, args.repeats)}
        if args.product_repo is not None:
            report["public"] = public(folder, args.product_repo, args.compare_revision)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

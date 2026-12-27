"""Compare both product kernels with the hand cases and the independent reference, and run seeded faults."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest, load, sha256_hex
from ..plan import ROOT
from . import reference
from .boundaries import boundary_cases

CASES = ROOT / "cases" / "cash"
HERE = Path(__file__).parent
TS = "platform/packages/calc/src"
PY = "platform/services/quant-engine/gefi_quant"
FILES = {
    "typescript": [f"{TS}/{n}.ts" for n in ("cash-flow", "runway", "working-capital")],
    "python": [f"{PY}/{n}.py" for n in ("__init__", "cash", "runway", "working_capital")],
}


def load_cases() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in ("runway", "working-capital", "liquidity"):
        out += load(CASES / f"{name}.v1.json")["cases"]
    out += boundary_cases(out)
    if len({c["case_id"] for c in out}) != len(out):
        raise EvalError("case_duplicate")
    return out


def stage(product: Path, target: Path, language: str, mutation: dict[str, Any] | None = None) -> Path:
    """Copy only the kernel files. The product checkout is never written."""
    edits = (mutation or {}).get(language, [])
    folder = target / language / ("gefi_quant" if language == "python" else "")
    folder.mkdir(parents=True)
    for name in FILES[language]:
        text = (product / name).read_text(encoding="utf-8")
        for edit in edits:
            if edit["file"] == Path(name).name:
                if text.count(edit["old"]) != 1:
                    raise EvalError("mutation_does_not_apply", f"{mutation and mutation['id']}:{language}")
                text = text.replace(edit["old"], edit["new"])
        (folder / Path(name).name).write_text(text, encoding="utf-8")
    return target / language


def call(language: str, folder: Path, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if language == "python":
        command = [sys.executable, "-B", "-S", str(HERE / "kernel_probe.py"), str(folder)]
    else:
        command = [
            "node",
            "--experimental-transform-types",
            "--no-warnings",
            str(HERE / "kernel_probe.mts"),
            str(folder),
        ]
    env = {"PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
    done = subprocess.run(  # noqa: S603 - fixed interpreters and arguments, no shell
        command, input=json.dumps(requests), capture_output=True, text=True, timeout=60, env=env
    )
    if done.returncode:
        raise EvalError("kernel_unavailable", f"{language}: {done.stderr.strip()[-300:]}")
    answers: list[dict[str, Any]] = json.loads(done.stdout)
    return answers


def at(value: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(value, list):
            value = value[int(part)] if int(part) < len(value) else "<absent>"
        elif isinstance(value, dict):
            value = value.get(part, "<absent>")
        else:
            return "<absent>"
    return value


def same(left: Any, right: Any) -> bool:
    """Exact and type-strict. JSON true is not 1, and "0" is not 0 or null."""
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def against_hand(case: dict[str, Any], answer: dict[str, Any]) -> list[str]:
    if "error" in case["expected"]:
        return [] if answer.get("error") == case["expected"]["error"] else ["error"]
    if "value" not in answer:
        return ["value"]
    if "$" in case["expected"]:  # a scalar result, or only acceptance when it is null
        wanted = case["expected"]["$"]
        return [] if wanted is None or same(answer["value"], wanted) else ["$"]
    return [path for path, wanted in case["expected"].items() if not same(at(answer["value"], path), wanted)]


def differences(expected: Any, actual: Any, where: str = "") -> list[str]:
    """Paths where `actual` misses or contradicts the reference. Descriptive product fields are not compared."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        return [
            p for k in expected for p in differences(expected[k], actual.get(k, "<absent>"), f"{where}.{k}".strip("."))
        ]
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        return [p for i, item in enumerate(expected) for p in differences(item, actual[i], f"{where}.{i}")]
    return [] if same(expected, actual) else [where or "$"]


def _size(rng: random.Random, top: int) -> str:
    """Zero is over-represented because it is where denominators and signs fail."""
    return str(rng.choice([0, rng.randint(0, top), rng.randint(0, top)]))


def generated(seed: int, count: int) -> list[dict[str, Any]]:
    """Random valid inputs for reference comparison. They extend the hand cases and never replace them."""
    rng = random.Random(seed)  # noqa: S311 - reproducible inputs, not secrets
    out = []
    for n in range(count):
        year, month = rng.randint(2026, 2029), rng.randint(1, 12)
        start, months = f"{year}-{month:02d}-01", rng.randint(1, 7)
        end = reference._first_of_month(reference.calendar(start), months)
        span = (end - reference.calendar(start)).days

        def day(low: int, high: int, origin: str = start) -> str:
            return date.fromordinal(reference.calendar(origin).toordinal() + rng.randint(low, high)).isoformat()

        hires = []
        for i in range(rng.randint(0, 3)):
            first = day(-40, span - 1)
            offset = reference.calendar(first).toordinal() - reference.calendar(start).toordinal()
            hires.append(
                {
                    "id": f"h{i}",
                    "startDate": first,
                    "monthlyCostMinor": str(rng.randint(0, 99_999)),
                    "endExclusive": None if rng.random() < 0.4 else day(max(offset, 0) + 1, span + 40),
                }
            )
        out.append(
            {
                "op": "runway",
                "input": {
                    "cash": {
                        "currency": "EUR",
                        "minorDigits": 2,
                        "startDate": start,
                        "horizonMonths": months,
                        "openingCashMinor": str(rng.randint(0, 500_000)),
                        "thresholdMinor": str(rng.randint(0, 90_000)),
                        "monthlyReceiptsMinor": str(rng.randint(0, 90_000)),
                        "monthlyPaymentsMinor": str(rng.randint(0, 190_000)),
                        "growthPpm": rng.choice([0, 500_000, -500_000, rng.randint(-1_000_000, 1_000_000)]),
                        "collectionDelayDays": rng.choice([0, 1, 30, rng.randint(0, 120)]),
                        "events": [
                            {
                                "id": f"e{i}",
                                "date": day(0, span - 1),
                                "amountMinor": str(rng.randint(-90_000, 90_000)),
                                "currency": "EUR",
                            }
                            for i in range(rng.randint(0, 4))
                        ],
                    },
                    "hires": hires,
                    "funding": [
                        {"id": f"f{i}", "date": day(0, span - 1), "amountMinor": str(rng.randint(1, 900_000))}
                        for i in range(rng.randint(0, 2))
                    ],
                    "fundingScenarioId": f"s{n}",
                    "sourceObservedOn": day(-20, 0),
                    "maxAgeDays": rng.randint(0, 20),
                    "stalePolicy": rng.choice(["block", "allow_with_warning"]),
                },
            }
        )
        bought = rng.randint(0, 90_000)
        out.append(
            {
                "op": "working_capital",
                "input": {
                    "currency": "EUR",
                    "minorDigits": 2,
                    "startDate": start,
                    "endExclusive": day(1, 366),
                    "opening": {
                        "receivablesMinor": _size(rng, 90_000),
                        "inventoryMinor": _size(rng, 90_000),
                        "payablesMinor": _size(rng, 90_000),
                    },
                    "creditSalesMinor": _size(rng, 90_000),
                    "collectionsMinor": _size(rng, 60_000),
                    "receivableWriteoffsMinor": _size(rng, 900),
                    "inventoryPurchasesMinor": str(bought),
                    "costOfSalesMinor": _size(rng, 60_000),
                    "inventoryWritedownsMinor": _size(rng, 900),
                    "creditPurchasesMinor": str(rng.randint(0, bought)),
                    "supplierPaymentsMinor": _size(rng, 60_000),
                },
            }
        )
        out.append(
            {
                "op": "collections",
                "input": {
                    "currency": "EUR",
                    "minorDigits": 2,
                    "asOfDate": start,
                    "endExclusive": day(1, 90),
                    "delayDays": rng.randint(0, 60),
                    "invoices": [
                        {
                            "id": f"i{i}",
                            "dueDate": None if rng.random() < 0.15 else day(-90, 90),
                            "unpaidMinor": _size(rng, 90_000),
                            "currency": "EUR",
                        }
                        for i in range(rng.randint(0, 5))
                    ],
                },
            }
        )
    return out


def _requests(cases: list[dict[str, Any]], sweep: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"op": c["operation"], "input": c["input"]} for c in cases] + sweep


def compare(product: Path, *, seed: int = 20261224, count: int = 150) -> dict[str, Any]:
    """Unmodified kernels against hand values and the reference."""
    cases, sweep = load_cases(), generated(seed, count)
    requests = _requests(cases, sweep)
    expected = [reference.answer(r["op"], r["input"]) for r in requests]
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
        got = {name: call(name, stage(product, Path(scratch), name), requests) for name in FILES}
    for i, case in enumerate(cases):
        found = {name: against_hand(case, got[name][i]) for name in FILES}
        ours = against_hand(case, expected[i])
        if case["convention"] == "unaligned":
            state = "inconclusive"
        else:
            state = "passed" if not ours and not any(found.values()) else "failed"
        rows.append(
            {
                "case_id": case["case_id"],
                "state": state,
                "reference_mismatch": ours,
                **{f"{name}_mismatch": paths for name, paths in found.items()},
                "observed_errors": {name: got[name][i].get("error") for name in FILES},
                "result_digests": {name: digest(got[name][i]) for name in FILES},
            }
        )
    deviations = []
    for i, request in enumerate(requests):
        if i < len(cases) and cases[i]["convention"] == "unaligned":
            continue
        for name in FILES:
            paths = differences(expected[i], got[name][i])
            if paths:
                deviations.append({"request": i, "op": request["op"], "language": name, "paths": paths[:5]})
    return {
        "schema": "gefi.model.corporate-comparison.v1",
        "reference": reference.VERSION,
        "seed": seed,
        "files": {n: sha256_hex((product / n).read_bytes()) for names in FILES.values() for n in names},
        "cases_digest": digest(cases),
        "cases": rows,
        "sweep": {
            "requests": len(sweep),
            "values": sum("value" in e for e in expected[len(cases) :]),
            "refusals": sum("error" in e for e in expected[len(cases) :]),
            "deviations": deviations,
        },
        "inconclusive": [r["case_id"] for r in rows if r["state"] == "inconclusive"],
        "state": "failed" if deviations or any(r["state"] == "failed" for r in rows) else "passed",
    }


def mutants() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = load(CASES / "mutations.json")["mutations"]
    return out


def kill_matrix(product: Path, *, seed: int = 20261224, count: int = 60, workers: int = 4) -> dict[str, Any]:
    """Put the same fault in both kernels. Cross-language agreement cannot see it; the expected values must."""
    cases, sweep = [c for c in load_cases() if c["convention"] == "aligned"], generated(seed, count)
    requests = _requests(cases, sweep)
    expected = [reference.answer(r["op"], r["input"]) for r in requests]

    def one(mutation: dict[str, Any] | None) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
            got = {n: call(n, stage(product, Path(scratch), n, mutation), requests) for n in FILES}
        row: dict[str, Any] = {"id": mutation["id"] if mutation else "unchanged-control"}
        for name in FILES:
            row[name] = {
                "hand_cases": [c["case_id"] for i, c in enumerate(cases) if against_hand(c, got[name][i])],
                "reference_sweep": sum(
                    bool(differences(expected[i], got[name][i])) for i in range(len(cases), len(requests))
                ),
            }
        row["cross_language_disagreements"] = sum(
            bool(differences(got["python"][i], got["typescript"][i])) for i in range(len(requests))
        )
        row["killed_by_hand_cases"] = all(row[n]["hand_cases"] for n in FILES)
        return row

    with ThreadPoolExecutor(workers) as pool:
        control, *rows = pool.map(one, [None, *mutants()])
    clean = not any(control[n]["hand_cases"] or control[n]["reference_sweep"] for n in FILES)
    survivors = [r["id"] for r in rows if not r["killed_by_hand_cases"]]
    return {
        "schema": "gefi.model.corporate-mutation.v1",
        "seed": seed,
        "control_clean": clean,
        "mutants": len(rows),
        "killed_by_hand_cases": len(rows) - len(survivors),
        "survivors": survivors,
        "invisible_to_cross_language_check": sum(not r["cross_language_disagreements"] for r in rows),
        "rows": rows,
        "state": "passed" if clean and not survivors else "failed",
    }

"""Checks for a quantitative candidate: hand values, exact reference, future invariance, internal balances, replay.

A candidate is any callable `(operation, input) -> {"value": ...} | {"error": code}`. Numbers are decimal text. Each
comparison uses the tolerance declared for that field before the run, and a changed tolerance file is refused.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from gefi_model.errors import GefiModelError

from ..canonical import EvalError, digest, identical, load
from ..plan import ROOT, instant
from . import control, reference

CASES = ROOT / "cases" / "quant"
Candidate = Callable[[str, dict[str, Any]], dict[str, Any]]


# ---------------------------------------------------------------- inputs


def tolerances() -> dict[str, Any]:
    out: dict[str, Any] = load(CASES / "tolerances.v1.json")
    return out


def cases() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = load(CASES / "cases.v1.json")["cases"]
    if len({c["case_id"] for c in out}) != len(out):
        raise EvalError("case_duplicate")
    return out


def from_source(text: str) -> Candidate:
    """Load a trusted variant of the control. Never use this for a candidate someone else wrote."""
    space: dict[str, Any] = {"__name__": "candidate"}
    exec(compile(text, "candidate.py", "exec"), space)  # noqa: S102 - committed control source plus committed faults
    answer: Candidate = space["answer"]
    return answer


def _costly(value: Any) -> bool:
    """Exact arithmetic writes 1e400000000 out in full, so a short text could stop the evaluation."""
    if isinstance(value, dict | list):
        return any(_costly(item) for item in (value.values() if isinstance(value, dict) else value))
    return isinstance(value, str) and (len(value) > 1000 or re.search(r"\de[+-]?0*[1-9]\d{2}", value, re.I) is not None)


def guarded(candidate: Candidate) -> Candidate:
    """A crash is an observation about the candidate, not a failure of the evaluation."""

    def call(operation: str, value: dict[str, Any]) -> dict[str, Any]:
        try:
            answer = candidate(operation, deepcopy(value))
        except Exception as error:  # noqa: BLE001
            return {"error": f"CRASH:{type(error).__name__}"}
        if not isinstance(answer, dict) or not (set(answer) == {"value"} or set(answer) == {"error"}):
            return {"error": "ANSWER_SHAPE"}
        try:
            digest(answer)
        except (GefiModelError, TypeError, ValueError):
            return {"error": "ANSWER_NOT_CANONICAL"}
        if _costly(answer):
            return {"error": "ANSWER_NUMBER_TOO_LARGE"}
        # A later call may reuse the candidate's output buffer. Keep the answer this call actually returned.
        return deepcopy(answer)

    return call


def from_command(command: list[str], *, cwd: Path | None = None, seconds: int = 60) -> Candidate:
    """Adapter for a real candidate: one JSON request on stdin, one JSON answer on stdout, one process per call.

    There is no sandbox here. Run untrusted code inside the isolated executor of issue #5.
    """

    def call(operation: str, value: dict[str, Any]) -> dict[str, Any]:
        request = json.dumps({"op": operation, "input": value})
        env = {"PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
        try:
            done = subprocess.run(  # noqa: S603 - caller supplies the argument list, no shell
                command, input=request, capture_output=True, text=True, timeout=seconds, cwd=cwd, env=env
            )
            answer = json.loads(done.stdout) if done.returncode == 0 else None
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
            answer = None
        return answer if isinstance(answer, dict) else {"error": "CANDIDATE_FAILED"}

    return call


# ---------------------------------------------------------------- comparison


def _rule(policy: dict[str, Any], field: str) -> dict[str, Any] | None:
    found: dict[str, Any] | None = policy["fields"].get(field)
    return found


def _number(value: object) -> Fraction | None:
    if not isinstance(value, str):
        return None
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None


def differences(expected: Any, actual: Any, policy: dict[str, Any], where: str = "$", field: str = "") -> list[str]:
    """Paths that miss or contradict the expectation. A field without a declared tolerance must match exactly."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict) or set(expected) - set(actual):
            return [where]
        extra = [f"{where}.{k}" for k in sorted(set(actual) - set(expected))]
        named = {k: field if _rule(policy, k) is None and field else k for k in expected}
        return extra + [
            p for k, v in expected.items() for p in differences(v, actual[k], policy, f"{where}.{k}", named[k])
        ]
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return [where]
        return [p for i, v in enumerate(expected) for p in differences(v, actual[i], policy, f"{where}[{i}]", field)]
    rule = _rule(policy, field)
    left, right = _number(expected), _number(actual)
    if rule is None or left is None or right is None:
        return [] if identical(expected, actual) else [where]
    limit = Fraction(rule["limit"]) * (abs(left) if rule["kind"] == "relative" else 1)
    return [] if abs(left - right) <= limit else [where]


# ---------------------------------------------------------------- point-in-time rules


def _later(cutoff: str, days: int) -> str:
    return (instant(cutoff) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def future_variants(config: dict[str, Any], cutoff: str) -> list[tuple[str, dict[str, Any]]]:
    """Inputs that differ only in facts nobody could have known at `cutoff`."""
    out: list[tuple[str, dict[str, Any]]] = []

    def add(name: str, change: Callable[[dict[str, Any]], object]) -> None:
        copy = deepcopy(config)
        change(copy)
        out.append((name, copy))

    for kind in ("observations", "returns"):
        for i, row in enumerate(config[kind]):
            if row["available_at"] <= cutoff:
                continue
            add(f"{kind}[{i}]:value", lambda c, k=kind, i=i: c[k][i].update(value="987654"))  # type: ignore[misc]
            add(f"{kind}[{i}]:sign", lambda c, k=kind, i=i: c[k][i].update(value="-987654"))  # type: ignore[misc]
            add(f"{kind}[{i}]:missing", lambda c, k=kind, i=i: c[k][i].update(value=None))  # type: ignore[misc]
            add(f"{kind}[{i}]:deleted", lambda c, k=kind, i=i: c[k].pop(i))  # type: ignore[misc]
    seen = {(r["asset"], r["period_end"]) for r in config["observations"] if r["available_at"] <= cutoff}
    for asset, period in sorted(seen):  # a correction that arrives later for a period that was already used
        for value in ("987654", "-987654"):
            row = {
                "asset": asset,
                "period_end": period,
                "published_at": _later(cutoff, 1),
                "available_at": _later(cutoff, 1),
                "revision": 99,
                "value": value,
            }
            add(f"correction:{asset}:{period}:{value}", lambda c, r=row: c["observations"].append(r))  # type: ignore[misc]
    return out


def invariance(candidate: Candidate, config: dict[str, Any]) -> dict[str, Any]:
    """Decisions up to a cutoff must not move when only later facts change.

    A candidate that ignores its data would pass trivially, so the report also counts how many of the same changes move
    a decision once they are visible. Without any, the result is `not_exercised`.
    """
    candidate = guarded(candidate)
    base = candidate("study", config)
    if "value" not in base:
        return {"state": "not_exercised", "reason": base.get("error"), "variants": 0, "leaks": [], "moved_later": 0}
    leaks, variants, moved = [], 0, 0
    for index, cutoff in enumerate(config["cutoffs"]):
        before = base["value"]["decisions"][: index + 1]
        for name, changed in future_variants(config, cutoff):
            variants += 1
            after = candidate("study", changed)
            # Bad future rows may stop a later decision. That refusal is judged by running up to this cutoff only.
            if "value" not in after:
                head = {**changed, "cutoffs": config["cutoffs"][: index + 1], "ends_at": _end(config, index)}
                after = candidate("study", head)
            if "value" not in after or digest(after["value"]["decisions"][: index + 1]) != digest(before):
                leaks.append(f"{cutoff}:{name}")
            elif digest(after["value"]["decisions"]) != digest(base["value"]["decisions"]):
                moved += 1
    state = "leak" if leaks else ("invariant" if moved else "not_exercised")
    return {"state": state, "reason": None, "variants": variants, "leaks": leaks[:20], "moved_later": moved}


def _end(config: dict[str, Any], index: int) -> str:
    cutoffs = config["cutoffs"]
    end: str = cutoffs[index + 1] if index + 1 < len(cutoffs) else config["ends_at"]
    return end


def vintage_audit(config: dict[str, Any], value: dict[str, Any]) -> list[str]:
    """Every vintage that a decision reports must exist and must have been available at that decision."""
    rows = {(r["asset"], r["period_end"], r["revision"]): r for r in config["observations"]}
    out = []
    for decision in value["decisions"]:
        for asset, used in decision["used"].items():
            row = rows.get((asset, used["period_end"], used["revision"]))
            if row is None:
                out.append(f"unknown_vintage:{decision['cutoff']}:{asset}")
            elif row["available_at"] > decision["cutoff"]:
                out.append(f"vintage_from_the_future:{decision['cutoff']}:{asset}")
        if set(decision["weights"]) & set(decision["excluded"]):
            out.append(f"excluded_asset_traded:{decision['cutoff']}")
    return out


def balances(operation: str, config: dict[str, Any], value: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    """Identities that hold without knowing the right answer."""
    limit = Fraction(policy["identity_limit"])

    def off(left: Fraction, right: Fraction) -> bool:
        return abs(left - right) > limit

    out = []
    if operation == "study":
        nets = []
        for period, decision in zip(value["periods"], value["decisions"], strict=True):
            weights = [Fraction(w) for w in decision["weights"].values()]
            if off(sum(weights, Fraction(0)), Fraction(0)):
                out.append(f"not_dollar_neutral:{period['start']}")
            if Fraction(period["cost"]) < 0:
                out.append(f"negative_cost:{period['start']}")
            if period["net"] is None:
                continue
            nets.append(Fraction(period["net"]))
            if off(nets[-1], Fraction(period["gross"]) - Fraction(period["cost"])):
                out.append(f"net_not_gross_less_cost:{period['start']}")
        if value["total_net"] is not None and off(Fraction(value["total_net"]), sum(nets, Fraction(0))):
            out.append("total_not_sum_of_periods")
    elif operation == "portfolio":
        weights = [Fraction(w) for w in value["weights"]]
        if off(sum(weights, Fraction(0)), Fraction(1)):
            out.append("budget_violated")
        for i, weight in enumerate(weights):
            if weight < Fraction(config["lower"][i]) - limit or weight > Fraction(config["upper"][i]) + limit:
                out.append(f"bound_violated:{i}")
        if Fraction(value["variance"]) < 0:
            out.append("negative_variance")
    elif operation == "tail" and Fraction(value["expected_shortfall"]) < Fraction(value["value_at_risk"]) - limit:
        out.append("shortfall_below_value_at_risk")
    elif operation == "black76":
        forward, strike, discount = (Fraction(config[k]) for k in ("forward", "strike", "discount"))
        call = config["kind"] == "call"
        floor = discount * max((forward - strike) if call else (strike - forward), Fraction(0))
        price = Fraction(value["price"])
        if not floor - limit <= price <= discount * (forward if call else strike) + limit:
            out.append("price_outside_no_arbitrage_bounds")
    elif operation == "implied_volatility":
        from decimal import Decimal

        found = Decimal(value["volatility"])
        if not 0 <= found <= Decimal(config["max_volatility"]):  # an infinite one would never be priced
            return ["volatility_outside_range"]
        again = Fraction(reference.option_price(config, found))
        if abs(again - Fraction(config["price"])) > Fraction(policy["reprice_limit"]):
            out.append("volatility_does_not_reprice")
    return out


# ---------------------------------------------------------------- whole run


def _hand(case: dict[str, Any], answer: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    if "error" in case["expected"]:
        return [] if answer.get("error") == case["expected"]["error"] else ["$.error"]
    if "value" not in answer:
        return ["$"]
    out = []
    for path, wanted in case["expected"].items():
        found: Any = answer["value"]
        parts = path.split("/")
        for part in parts:
            if isinstance(found, list):
                found = found[int(part)] if int(part) < len(found) else None
            else:
                found = found.get(part, "<absent>") if isinstance(found, dict) else "<absent>"
        field = next((p for p in reversed(parts) if not p.isdigit()), "")
        out += differences(wanted, found, policy, path, field)
    return out


def _shorten(findings: list[str], most: int = 5) -> list[str]:
    """Keep the first few of every kind, so a long list of one kind never hides another."""
    kept: dict[str, list[str]] = {}
    for item in findings:
        kept.setdefault(item.split(":")[0], []).append(item)
    return [item for group in kept.values() for item in group[:most]]


def _readable(kind: str, check: Callable[..., list[str]], *given: Any) -> list[str]:
    """An answer that a check cannot read, such as a price of "nan", is a finding and never ends the evaluation."""
    try:
        return [f"{kind}:{item}" for item in check(*given)]
    except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError) as error:
        return [f"{kind}:unreadable:{type(error).__name__}"]


def evaluate(candidate: Candidate, *, tolerance_digest: str, seed: int = 20261224) -> dict[str, Any]:
    """Run every case. `tolerance_digest` is the value declared before the run, and it must still match the file."""
    call, policy = guarded(candidate), tolerances()
    if digest(policy) != tolerance_digest:
        raise EvalError("tolerance_changed", "the tolerance file is not the one that was declared")
    rows = []
    for case in cases():
        operation, value = case["operation"], case["input"]
        if operation == "simulate":
            value = {**value, "seed": seed}
        answer = call(operation, value)
        findings = [f"hand:{p}" for p in _hand(case, answer, policy)]
        if digest(call(operation, value)) != digest(answer):
            findings.append("replay:same_input_differs")
        if operation == "simulate" and identical(call(operation, {**value, "seed": seed + 1}), answer):
            findings.append("replay:seed_ignored")
        if operation in reference.OPERATIONS:
            expected = reference.answer(operation, value)
            if ("error" in expected) or ("error" in answer):
                if expected.get("error") != answer.get("error"):
                    findings.append("reference:$.error")
            else:
                findings += [
                    f"reference:{p}"
                    for p in differences(expected["value"], answer["value"], policy)
                    if expected["value"]
                ]
        if "value" in answer:
            findings += _readable("balance", balances, operation, value, answer["value"], policy)
            if operation == "study":
                findings += _readable("vintage", vintage_audit, value, answer["value"])
        leak = invariance(candidate, value) if operation == "study" and case.get("invariance") else None
        if leak and leak["state"] != "invariant":
            findings.append(f"invariance:{leak['state']}")
        rows.append(
            {"case_id": case["case_id"], "operation": operation, "findings": _shorten(findings), "invariance": leak}
        )
    return {
        "schema": "gefi.model.quant-evaluation.v1",
        "reference": reference.VERSION,
        "seed": seed,
        "cases_digest": digest(cases()),
        "tolerance_digest": tolerance_digest,
        "rows": rows,
        "state": "failed" if any(r["findings"] for r in rows) else "passed",
        "evidence_class": "synthetic_benchmark",
    }


def mutants() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = load(CASES / "mutations.v1.json")["mutations"]
    return out


def kill_matrix(tolerance_digest: str, workers: int = 4) -> dict[str, Any]:
    """Seed each numerical fault in the control and record which kinds of check see it."""
    text = Path(control.__file__).read_text(encoding="utf-8")

    def one(mutation: dict[str, Any]) -> dict[str, Any]:
        if text.count(mutation["old"]) != 1:
            raise EvalError("mutation_does_not_apply", mutation["id"])
        report = evaluate(
            from_source(text.replace(mutation["old"], mutation["new"])), tolerance_digest=tolerance_digest
        )
        kinds = sorted({f.split(":")[0] for r in report["rows"] for f in r["findings"]})
        failing = [r["case_id"] for r in report["rows"] if r["findings"]]
        return {"id": mutation["id"], "fault": mutation["fault"], "detected_by": kinds, "cases": failing}

    clean = evaluate(control.answer, tolerance_digest=tolerance_digest)["state"] == "passed"
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, mutants()))
    survivors = [r["id"] for r in rows if not r["detected_by"]]
    unnamed = [
        r["id"]
        for r, m in zip(rows, mutants(), strict=True)
        if r["detected_by"] and m["must_be_seen_by"] not in r["detected_by"]
    ]
    return {
        "schema": "gefi.model.quant-mutation.v1",
        "control_clean": clean,
        "mutants": len(rows),
        "survivors": survivors,
        "not_seen_by_intended_check": unnamed,
        "rows": rows,
        "state": "passed" if clean and not survivors and not unnamed else "failed",
    }


__all__ = ["Candidate", "evaluate", "from_command", "from_source", "invariance", "kill_matrix", "tolerances"]

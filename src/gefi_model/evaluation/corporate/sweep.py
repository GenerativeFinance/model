"""Unselected mutation sweep over the Python kernels.

The faults in mutations.json were written by someone who knew the cases, so their detection rate flatters the suite.
This sweep changes every comparison, addition, subtraction, negation and integer constant, one at a time. A survivor
is either a missing test or an equivalent change, and only reading it tells which.
"""

from __future__ import annotations

import ast
import copy
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..canonical import EvalError
from . import reference
from .runner import FILES, against_hand, call, differences, generated, load_cases, stage

# Survivors at the pinned revision, read one by one. Each is unobservable through the public operations.
REVIEWED = {
    ("cash.py", 45, "denominator <= 0 -> denominator < 0"): "every caller passes a positive denominator",
    ("cash.py", 45, "0 -> 1"): "every caller passes a denominator of at least 28",
    ("cash.py", 95, "0 -> 1"): "a zero flow adds 0 to either side",
    ("cash.py", 79, "600 -> 601"): "runway refuses more than 120 months first",
    ("cash.py", 95, "value >= 0 -> value > 0"): "a zero flow adds 0 to either side",
    ("working_capital.py", 78, "366 -> 367"): "ratio_days repeats the check with the same code",
}

_SWAP: dict[type, type] = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
}


def _sites(tree: ast.AST) -> list[tuple[int, str]]:
    out = []
    for index, node in enumerate(ast.walk(tree)):
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _SWAP:
            out.append((index, "comparison"))
        elif isinstance(node, ast.BinOp) and type(node.op) in _SWAP:
            out.append((index, "add_subtract"))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            out.append((index, "negation"))
        elif isinstance(node, ast.Constant) and type(node.value) is int:
            out.append((index, "constant"))
    return out


def mutate(source: str, index: int) -> tuple[str, int, str]:
    tree = ast.parse(source)
    node: Any = list(ast.walk(tree))[index]
    before = ast.unparse(copy.deepcopy(node))
    if isinstance(node, ast.Compare):
        node.ops[0] = _SWAP[type(node.ops[0])]()
    elif isinstance(node, ast.BinOp):
        node.op = _SWAP[type(node.op)]()
    elif isinstance(node, ast.UnaryOp):
        node.op = ast.UAdd()
    else:
        node.value += 1
    return ast.unparse(tree), node.lineno, f"{before} -> {ast.unparse(node)}"


def run(product: Path, *, seed: int = 20261224, count: int = 40, workers: int = 4) -> dict[str, Any]:
    cases = [c for c in load_cases() if c["convention"] == "aligned"]
    requests = [{"op": c["operation"], "input": c["input"]} for c in cases] + generated(seed, count)
    expected = [reference.answer(r["op"], r["input"]) for r in requests]
    jobs = []
    for name in FILES["python"][1:]:
        source = (product / name).read_text(encoding="utf-8")
        jobs += [(Path(name).name, source, i, kind) for i, kind in _sites(ast.parse(source))]

    def one(job: tuple[str, str, int, str]) -> dict[str, Any]:
        name, source, index, kind = job
        text, line, change = mutate(source, index)
        with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
            folder = stage(product, Path(scratch), "python")
            (folder / "gefi_quant" / name).write_text(text, encoding="utf-8")
            try:
                got = call("python", folder, requests)
            except EvalError:
                return {"file": name, "line": line, "kind": kind, "change": change, "hand": True, "reference": True}
        hand = any(against_hand(c, got[i]) for i, c in enumerate(cases))
        return {
            "file": name,
            "line": line,
            "kind": kind,
            "change": change,
            "hand": hand,
            "reference": hand or any(differences(e, g) for e, g in zip(expected, got, strict=True)),
        }

    with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
        control = call("python", stage(product, Path(scratch), "python"), requests)
    if any(against_hand(c, control[i]) for i, c in enumerate(cases)) or any(
        differences(e, g) for e, g in zip(expected, control, strict=True)
    ):
        # With a failing control every fault looks detected.
        raise EvalError("control_not_clean")
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, jobs))
    survivors = [{k: v for k, v in r.items() if k not in ("hand", "reference")} for r in rows if not r["reference"]]
    unexplained = [s for s in survivors if (s["file"], s["line"], s["change"]) not in REVIEWED]
    return {
        "schema": "gefi.model.corporate-sweep.v1",
        "state": "failed" if unexplained else "passed",
        "unexplained_survivors": unexplained,
        "mutants": len(rows),
        "detected_by_hand_cases": sum(r["hand"] for r in rows),
        "detected_with_reference_sweep": sum(r["reference"] for r in rows),
        "survivors": survivors,
        "missed_by_hand_cases": [
            {k: v for k, v in r.items() if k not in ("hand", "reference")} for r in rows if not r["hand"]
        ],
    }

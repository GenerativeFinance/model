"""Shrink an input that exposes a fault into a small proposed test.

The expected value comes from the independent reference, never from a model or from the kernel under test. A proposal is
not a frozen case: someone has to derive the value by hand before it joins cases/cash.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

from ..canonical import EvalError, digest
from . import reference
from .runner import call, differences, generated, load_cases, stage


def _smaller(value: Any) -> Iterator[Any]:
    """Inputs one step simpler: a list item removed, or an amount or count made 0 or 1."""
    if isinstance(value, dict):
        for key, item in value.items():
            for reduced in _smaller(item):
                yield {**value, key: reduced}
    elif isinstance(value, list):
        for i in range(len(value)):
            yield value[:i] + value[i + 1 :]
        for i, item in enumerate(value):
            for reduced in _smaller(item):
                yield [*value[:i], reduced, *value[i + 1 :]]
    elif isinstance(value, str) and value.lstrip("-").isdigit() and value not in ("0", "1"):
        yield from ("0", "1", str(int(value) // 2))
    elif type(value) is int and value > 1:
        yield from (0, 1, value // 2)


def propose(product: Path, mutation: dict[str, Any], *, seed: int = 20261224, rounds: int = 60) -> dict[str, Any]:
    """The smallest input found on which the unchanged kernel matches the reference and the faulty one does not."""
    with tempfile.TemporaryDirectory(prefix="gefi-eval-") as scratch:
        good = stage(product, Path(scratch) / "good", "python")
        bad = stage(product, Path(scratch) / "bad", "python", mutation)

        def exposing(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if not requests:
                return []
            right, wrong = call("python", good, requests), call("python", bad, requests)
            out = []
            for request, a, b in zip(requests, right, wrong, strict=True):
                expected = reference.answer(request["op"], request["input"])
                if not differences(expected, a) and differences(expected, b):
                    out.append(request)
            return out

        pool = [{"op": c["operation"], "input": c["input"]} for c in load_cases() if c["convention"] == "aligned"]
        found = exposing(pool + generated(seed, 40))
        if not found:
            raise EvalError("fault_not_exposed", mutation["id"])
        best = min(found, key=lambda r: len(str(r)))
        for _ in range(rounds):
            options = [{"op": best["op"], "input": deepcopy(item)} for item in _smaller(best["input"])]
            shorter = exposing(options[:400])
            if not shorter:
                break
            best = min(shorter, key=lambda r: (len(str(r)), str(r)))
    expected = reference.answer(best["op"], best["input"])
    return {
        "schema": "gefi.model.proposed-test.v1",
        "status": "proposed",
        "fault": mutation["id"],
        "operation": best["op"],
        "input": best["input"],
        "expected": expected,
        "expected_from": "reference",
        "reference": reference.VERSION,
        "input_digest": digest(best["input"]),
        "next_step": "Derive the expected value by hand before freezing it as a case.",
    }

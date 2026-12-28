"""The engineering review contract: what a model may say about a financial calculation, and how that is checked.

A deterministic engine produces every number. The model explains assumptions, marks conclusions that the evidence does
not support, and proposes tests. This module checks the structure and the citations. It cannot tell whether an
explanation is wise, so a passing review still needs a person.
"""

from __future__ import annotations

import re
from typing import Any

from .canonical import EvalError, digest
from .schema import errors

_TEXT = {"type": "string", "minLength": 1, "maxLength": 1000}
_NAME = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$"}
_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}


def closed(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": sorted(properties),
        "properties": properties,
    }


def _list(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "maxItems": 200, "items": item}


REVIEW = closed(
    {
        "schema": {"const": "gefi.model.engineering-review.v1"},
        "subject": _NAME,
        "assumptions": _list(closed({"text": _TEXT, "basis": {"enum": ["documented", "inferred", "unknown"]}})),
        "values": _list(
            closed({"label": _NAME, "value": _TEXT, "unit": _NAME, "receipt_digest": _DIGEST, "path": _TEXT})
        ),
        "conclusions": _list(
            closed(
                {
                    "text": _TEXT,
                    "scope": {"enum": ["case", "method", "production"]},
                    "status": {"enum": ["supported", "unsupported", "needs_human"]},
                    "values": _list(_NAME),
                }
            )
        ),
        "proposed_tests": _list(
            closed(
                {
                    "title": _TEXT,
                    "input": {"type": ["object", "null"]},
                    # A model may name where the expected value has to come from. It may not supply one.
                    "expected_from": {"enum": ["reference", "hand_derivation", "human_decision"]},
                }
            )
        ),
    }
)
# Identifiers such as GF-M38, SHA fragments and ISO dates are not amounts.
# An amount with a scale or a unit written onto it ($5M, 25bp, 1.5x, 3e6, USD5) is one.
_NUMBER = re.compile(
    r"(?:(?<![\w.\-/])|(?<=\bUSD)|(?<=\bEUR)|(?<=\bGBP)|(?<=\bCHF)|(?<=\bCAD)|(?<=\bJPY))"
    r"[-+\u2212]?\d[\d,.\u00a0]*"
    r"(?:e[-+]?\d+)?(?:%|(?:thousand|million|billion|trillion|bps|bp|mm|mn|bn|tn|usd|eur|gbp|chf|cad|jpy|pct|pp|[kmbtx])"
    r"(?![\w-]))?(?![\w-])",
    re.I,
)
APPROVAL = re.compile(r"\b(approved|certified|signed[ -]off|production[ -]ready|validated for production)\b", re.I)


def calculation_receipt(
    *,
    engine: str,
    version: str,
    source_digest: str,
    operation: str,
    value: dict[str, Any],
    answer: dict[str, Any],
    state: str,
    evidence_class: str = "synthetic_benchmark",
) -> dict[str, Any]:
    """Bind one deterministic answer to its engine and input. `state` is the independent check's result."""
    if state not in ("passed", "failed", "inconclusive"):
        raise EvalError("state_unknown", state)
    if evidence_class not in ("synthetic_benchmark", "reproduced", "demo"):
        raise EvalError("evidence_class_not_supported", evidence_class)
    body = {
        "schema": "gefi.model.calculation-receipt.v1",
        "engine": engine,
        "version": version,
        "source_digest": source_digest,
        "operation": operation,
        "input_digest": digest(value),
        "answer": answer,
        "state": state,
        "evidence_class": evidence_class,
    }
    return {**body, "digest": digest(body)}


_ABSENT = object()


def _at(value: Any, path: str) -> Any:
    for part in path.split("/"):
        if isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return _ABSENT
    return value


def value_at(value: Any, pointer: str) -> Any:
    """The value at a pointer with dots, or None when nothing is there."""
    found = _at(value, pointer.replace(".", "/"))
    return None if found is _ABSENT else found


def _cited(answer: dict[str, Any], item: dict[str, Any]) -> bool:
    """True when the path leads to one value and the review repeats it. A gap, a null or a list is not a value."""
    found = _at(answer, item["path"])
    return isinstance(found, str | int) and not isinstance(found, bool) and str(found) == item["value"]


def check_review(review: dict[str, Any], receipts: list[dict[str, Any]]) -> list[str]:
    """Findings in a model's review. An empty list means that its structure and citations hold."""
    shape = errors(review, REVIEW)
    if shape:
        return [f"schema:{item}" for item in shape[:10]]
    known: dict[str, dict[str, Any]] = {}
    out: list[str] = []
    for held in receipts:
        if held.get("digest") != digest({k: v for k, v in held.items() if k != "digest"}):
            out.append("receipt_tampered")
        else:
            known[held["digest"]] = held
    cited: dict[str, tuple[str, dict[str, Any] | None]] = {}
    for item in review["values"]:
        receipt = known.get(item["receipt_digest"])
        if item["label"] in cited:
            out.append(f"label_duplicate:{item['label']}")
        cited[item["label"]] = (item["value"], receipt)
        if receipt is None:
            out.append(f"receipt_unknown:{item['label']}")
        elif not _cited(receipt["answer"], item):
            out.append(f"value_not_in_receipt:{item['label']}")
    if not review["assumptions"]:
        out.append("assumptions_missing")
    allowed = {value for value, _ in cited.values()}
    texts = [(f"assumption[{i}]", a["text"]) for i, a in enumerate(review["assumptions"])]
    texts += [(f"conclusion[{i}]", c["text"]) for i, c in enumerate(review["conclusions"])]
    for where, text in texts:
        for number in _NUMBER.findall(text):
            if number.rstrip(".,") not in allowed:
                out.append(f"uncited_number:{where}:{number.rstrip('.,')}")
        if APPROVAL.search(text):
            out.append(f"claims_approval:{where}")
    for i, item in enumerate(review["conclusions"]):
        for label in item["values"]:
            if label not in cited:
                out.append(f"label_unknown:conclusion[{i}]:{label}")
        support = [cited[label][1] for label in item["values"] if label in cited]
        if item["status"] == "supported":
            if not support:
                out.append(f"supported_without_evidence:conclusion[{i}]")
            if any(r is None or r["state"] != "passed" for r in support):
                out.append(f"supported_by_unverified_receipt:conclusion[{i}]")
            if item["scope"] == "production":
                # Every receipt this harness can issue is synthetic, demonstration or replayed evidence.
                out.append(f"production_claim_from_benchmark:conclusion[{i}]")
    if any(c["status"] != "supported" for c in review["conclusions"]) and not review["proposed_tests"]:
        out.append("test_proposal_missing")
    return out

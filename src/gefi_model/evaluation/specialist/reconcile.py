"""Puts the records about one model next to each other: the product's register, our calculations, and receipts.

Each record keeps its own question. A right calculation says nothing about a forecast, a passed study says nothing about
another protocol, and a receipt says nothing about another version. This module finds what is missing, contradictory or
too old. It decides nothing, and no gate can pass here.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

from gefi_model.contracts.receipts import QualificationReceipt

from ..canonical import EvalError, digest

Json = dict[str, Any]
SCHEMA = "gefi.model.evidence-reconciliation.v1"


def _version(key: str) -> tuple[str, str]:
    """`GF-M38/runway@runway-1.0.0` is the model GF-M38 at version runway-1.0.0."""
    name, _, version = key.partition("@")
    return name.split("/")[0], version


def _calculation(rows: list[Json], current: bool) -> tuple[str, list[str]]:
    if not rows:
        return "missing", ["calculation:missing"]
    refused = sorted({reason for r in rows for reason in r["refused"]})
    if refused:
        return "refused", [f"calculation:{reason}" for reason in refused]
    if not current:
        return "stale", ["calculation:of_another_commit"]
    return "verified_synthetic", []


def _declared(model: Json | None, versions: Collection[str]) -> list[str]:
    if model is None:
        return ["register:model_unknown"]
    out = []
    for version in sorted(versions):
        held = [x for v, x in model["versions"].items() if v.split("@")[0] == version]
        if not held:
            out.append(f"register:version_unknown:{version}")
        elif len(held) > 1:
            out.append(f"register:version_on_two_files:{version}")
        elif held[0]["relation"] != "admitted_version":
            out.append(f"register:{held[0]['relation']}:{version}")
        out += sorted({f"register:dependencies_{x['dependencies']}" for x in held if x["dependencies"] != "complete"})
    if model["admission"] != "experiment_passed":
        out.append(f"register:{model['admission']}")
    return out


def receipt_state(receipt: QualificationReceipt, *, now: str, withdrawn: Collection[str] = ()) -> str:
    """The first reason why a receipt cannot stand, or `qualified`. The order goes from the record to its content."""
    own = receipt.digest()
    if own in withdrawn or receipt.subject.digest in withdrawn or {e.digest for e in receipt.evidence} & set(withdrawn):
        return "withdrawn"
    if receipt.integration.value != "integrated":
        return "mock"
    if now < receipt.valid_from:
        return "not_valid_yet"
    if now >= receipt.valid_until:
        return "expired"
    if not receipt.metrics or any(not m.denominator for m in receipt.metrics):
        return "incomplete"
    return receipt.outcome


def reconcile(
    report: Json,
    evidence: Json,
    receipts: Iterable[tuple[str, QualificationReceipt]] = (),
    *,
    models: Json,
    now: str,
    withdrawn: Collection[str] = (),
) -> Json:
    """`report` is `studies.report`, `models` the models of the same register view, `evidence` is `evidence.bind`.

    `receipts` come with the model that they are said to be about, because a receipt itself names only a digest."""
    for name, record in (("report", report), ("evidence", evidence)):
        if digest({k: v for k, v in record.items() if k != "digest"}) != record.get("digest"):
            raise EvalError("record_altered", name)
    current = evidence["source"]["commit"] == report["source"]["commit"]
    by_model: dict[str, list[Json]] = {}
    for row in evidence["capabilities"]:
        by_model.setdefault(_version(row["capability"])[0], []).append(row)
    held = list(receipts)
    known = {m["experiment_id"]: (name, m) for name, m in models.items()}
    opposed: dict[str, list[Json]] = {}
    for claim in report["affected"]:
        opposed.setdefault(models[claim["definition"]]["experiment_id"], []).append(claim)
    rows = []
    for model in sorted({*by_model, *opposed, *(name for name, _ in held)}):
        mine = by_model.get(model, [])
        state, open_ = _calculation(mine, current)
        definition, entry = known.get(model, (None, None))
        open_ += _declared(entry, {_version(r["capability"])[1] for r in mine})
        open_ += [f"studies:{c['class']}:{c['direction']}" for c in opposed.get(model, [])]
        states = [receipt_state(r, now=now, withdrawn=withdrawn) for name, r in held if name == model]
        # One receipt that says no is not outvoted by another one.
        contradiction = len({s for s in states if s in ("qualified", "not_qualified")}) == 2
        open_ += ["receipts:contradict_each_other"] if contradiction else []
        open_ += [f"receipt:{s}" for s in sorted(set(states)) if s != "qualified"] or (
            [] if states else ["receipt:missing"]
        )
        rows.append(
            {
                "model": model,
                "definition": definition,
                "calculation": state,
                "claims": sorted(c["claim"] for c in opposed.get(model, [])),
                "receipts": sorted(states),
                "open": open_,
            }
        )
    body = {
        "schema": SCHEMA,
        "register": report["source"],
        "studies": report["digest"],
        "evidence": evidence["digest"],
        "at": now,
        "models": rows,
        "gate": "not_decided_here",
        "qualified": False,
        "state": "open" if any(r["open"] for r in rows) else "nothing_open_here",
    }
    return {**body, "digest": digest(body)}

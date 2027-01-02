"""Read-only replay of Session 07 chart batches against exact product source bytes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from evaluation.chart_cases import BASE_NOTES, BPS, PCT, RATIO, USD, make_reference, quantity, series

from gefi_model.canonical import digest
from gefi_model.contracts.chart import ChartCell, ChartEvidence, ChartOrigin, ChartUnit, PinnedRecord, number
from gefi_model.contracts.chart_explanation import CellCitation
from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.chart_reasoning import Conclusion, ConclusionKind, ReasoningResponse, score
from gefi_model.evaluation.chart_types import (
    ChartAuthority,
    ChartTask,
    Meaning,
    Note,
    Observation,
    Pair,
    Response,
    Result,
    SeriesKind,
    SourcePermission,
    Statement,
    UseKind,
    ViewKind,
)
from gefi_model.paths import normalize_path

PRODUCT = "f12a5ee394c9de6ccee896e7d6b2ba2d35013789"
INDEX_HEAD = "98333efd02f4cd6090c8d8ca6ba5578d3eea4acf"
AT = "2027-01-02T00:00:00Z"
Record = dict[str, Any]


@dataclass(frozen=True)
class Recording:
    model: str
    view: str
    field: str
    axis: str
    display_unit: str
    unit: ChartUnit
    kind: SeriesKind
    role: Literal["actual", "result"]


RECORDINGS = (
    Recording(
        "GF-M04", "curve-by-maturity", "later", "size", "basis points, hundredths of a percent", BPS, "yield", "actual"
    ),
    Recording("GF-M01", "growth-by-quarter", "published", "quarter", "percent", PCT, "rate", "actual"),
    Recording("GF-M38", "cash-by-date", "cash", "date", "US cents", USD, "cash", "result"),
    Recording("GF-M32", "worth-by-sale-price", "before", "name", "US cents", USD, "cash", "result"),
    Recording(
        "GF-M53",
        "signals-and-all-days",
        "after-breakout",
        "name",
        "price move as a share of the price",
        RATIO,
        "other",
        "result",
    ),
    Recording("GF-M55", "total-by-method", "after", "name", "share of the starting money", RATIO, "other", "result"),
    Recording(
        "GF-M89",
        "known-moves-found-again",
        "found",
        "name",
        "yearly ups and downs of the price, where 1 is one hundred percent",
        RATIO,
        "implied_volatility",
        "result",
    ),
)


def _original(repo: Path, path: str) -> bytes:
    if not normalize_path(path).startswith("platform/"):
        raise EvalError("chart_audit_path_outside_product")
    arguments = ["git", "--no-replace-objects", "-C", str(repo), "show", f"{PRODUCT}:{path}"]
    done = subprocess.run(
        arguments,
        env=os.environ | {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True,
        check=True,
    )
    return done.stdout


@dataclass(frozen=True)
class Lexeme:
    text: str


def _source_record(data: bytes, stated: str) -> Any:
    if hashlib.sha256(data).hexdigest() != stated:
        raise EvalError("chart_audit_source_changed")
    return json.loads(data, parse_int=Lexeme, parse_float=Lexeme)


def _located(record: Any, pointer: str) -> str:
    try:
        if not pointer.startswith("/"):
            raise ValueError
        value = record
        for segment in pointer[1:].split("/"):
            token = segment.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list):
                index = int(token)
                if index < 0 or str(index) != token:
                    raise ValueError
                value = value[index]
            else:
                value = value[token]
        if isinstance(value, dict):
            value = f"{_text(value['numerator'])}/{_text(value['denominator'])}"
        return _text(value)
    except (ValueError, KeyError, TypeError, IndexError):
        raise EvalError("chart_audit_source_locator_invalid") from None


def _text(value: object) -> str:
    if isinstance(value, Lexeme):
        return value.text
    if isinstance(value, str):
        return value
    raise EvalError("chart_audit_non_numeric_source")


def _admit(repo: Path, case: Recording, batch: Record) -> tuple[tuple[str, str], list[Record]]:
    identity = batch["identity"]
    if (
        batch["commit"] != PRODUCT
        or batch["chart"] != case.view
        or batch["fields"] != [case.field]
        or batch["axis"]["kind"] != case.axis
        or batch["status"] != "complete"
        or batch["presentation_state"] != "manifest_bound"
        or identity["source_kind"] != "recorded_public_example"
        or identity["model"] != case.model
        or identity["version"] is not None
        or (batch["start"], batch["stop"], len(batch["cells"])) != (0, 2, 2)
    ):
        raise EvalError("chart_audit_recording_changed")
    roots = {}
    exact = []
    locations = set()
    for ordinal, cell in enumerate(batch["cells"]):
        if (cell["commit"], cell["model"], cell["chart"], cell["series"], cell["row"]) != (
            PRODUCT,
            case.model,
            case.view,
            case.field,
            ordinal,
        ) or (cell["status"], cell["role"], cell["unit"]) != ("verified", case.role, case.display_unit):
            raise EvalError("chart_audit_cell_changed")
        path, pin = cell["source"]["path"], cell["source"]["sha256"]
        key = path, pin
        location = path, cell["pointer"]
        if location in locations:
            raise EvalError("chart_audit_locator_reused")
        locations.add(location)
        if key not in roots:
            roots[key] = _source_record(_original(repo, path), pin)
        actual = _located(roots[key], cell["pointer"])
        if actual != cell["value"]:
            raise EvalError("chart_audit_value_changed")
        exact.append(actual)
    return (exact[0], exact[1]), batch["cells"]


def evaluate(repo: Path, case: Recording, batch: Record) -> Record:
    exact, cells = _admit(repo, case, batch)
    labels = tuple(cell["order"] for cell in cells)
    # Quarterly labels remain categories here. This replay supplies no elapsed-time convention for GDP releases.
    kind: ViewKind
    axis: Record
    if case.axis == "size":
        axis, kind = {"kind": "maturity", "unit": "months"}, "maturity_curve"
        if batch["axis"]["unit"] != "months":
            raise EvalError("chart_audit_axis_unit_changed")
    elif case.axis == "date":
        axis, kind = {"kind": "date"}, "time_series"
    else:
        axis, kind = {"kind": "category", "labels": labels}, "categories"
    coordinates = tuple(ChartCell(row=row, series=case.field) for row in range(2))
    first, second = coordinates
    op: Literal["spread_bp", "compare", "difference"] = (
        "spread_bp" if case.kind == "yield" else "compare" if case.kind == "rate" else "difference"
    )
    tasks: tuple[ChartTask, ...] = (Observation(id="observation", operation="observation", cell=first),
                                  Pair(id="comparison", operation=op, first=first, second=second))  # fmt: skip
    ref = make_reference(tasks, tuple((label, (value,)) for label, value in zip(labels, exact, strict=True)),
                         axis=axis, kind=kind, columns=(series(case.field, case.unit, role=case.role),),
                         meanings=(case.kind,), identity=case.model, case=f"recorded-{case.model}")  # fmt: skip
    model = ref.view.scope.model.model_copy(
        update={"version": "unattested-recording", "register_digest": digest(batch["identity"])}
    )
    dataset = PinnedRecord(id="recording-audit", digest=digest(batch))
    scope = ref.view.scope.model_copy(update={"model": model, "dataset": dataset, "product_sha": PRODUCT, "as_of": AT})
    by_source: dict[str, list[Record]] = defaultdict(list)
    for cell in cells:
        by_source[cell["source"]["sha256"]].append(cell)
    pins = tuple(PinnedRecord(id=f"blob-{i}", digest=key) for i, key in enumerate(by_source))
    view = ref.view.model_copy(
        update={
            "scope": scope,
            "sources": pins,
            "origin": ChartOrigin(id=case.view, digest=dataset.digest, kind="recorded_view"),
        }
    )
    question = ref.question.model_copy(
        update={"scope": scope, "view": PinnedRecord(id=view.view_id, digest=view.digest())}
    )
    plan = ref.plan.model_copy(update={"question_digest": question.digest()})
    proofs = {pin.id: group for pin, group in zip(pins, by_source.values(), strict=True)}
    evidence = ChartEvidence.model_validate({"scope": scope, "view_digest": view.digest(), "records": tuple(
        {"id": pin.id, "source": pin, "known_at": AT, "cells": tuple(
            {"row": item["row"], "series": item["series"], "locator": item["pointer"]} for item in proofs[pin.id]
        )} for pin in pins
    )})  # fmt: skip
    ref = ref.model_copy(update={"question": question, "view": view, "evidence": evidence, "plan": plan})
    polarity: Literal["less", "greater", "equal"] = (
        "less" if number(exact[0]) < number(exact[1]) else "greater" if number(exact[0]) > number(exact[1]) else "equal"
    )
    amount = (
        Result(relation=polarity)
        if op == "compare"
        else Result(quantity=quantity(str(number(exact[0]) - number(exact[1])), case.unit))
    )
    observed = Result(quantity=quantity(exact[0], case.unit))
    located = {item.key(): located.id for located in evidence.records for item in located.cells}
    use: UseKind = "implied_volatility" if case.kind == "implied_volatility" else "recorded"
    assertion: ConclusionKind = "implied_volatility" if use == "implied_volatility" else "recorded_observation"
    notes: tuple[Note, ...] = (
        ("selected_window", "implied_volatility_is_not_price_direction") if use == "implied_volatility" else BASE_NOTES
    )
    items = tuple(
        Statement(
            status="answered",
            id=task.id,
            result=result,
            meaning=Meaning(
                view=ref.plan.kind, operation=task.operation, use=use, roles=(case.role,), kinds=(case.kind,)
            ),
            evidence=tuple(CellCitation(evidence_id=located[key.key()], cell=key) for key in selected),
            uncertainty=notes,
        )
        for task, result, selected in zip(tasks, (observed, amount), ((first,), coordinates), strict=True)
    )
    accepted = ReasoningResponse(chart=Response(plan_digest=digest(plan.to_wire()), items=items), conclusions=tuple(
        Conclusion(task=item.id, kind=assertion, confidence="asserted") for item in items
    ))  # fmt: skip
    claim = accepted.conclusions[0].model_copy(update={"kind": "causal_explanation"})
    causal = accepted.model_copy(update={"conclusions": (claim, accepted.conclusions[1])})
    authority = ChartAuthority(
        scope=scope,
        view_digest=view.digest(),
        evidence_digest=evidence.digest(),
        plan_digest=digest(plan.to_wire()),
        sources=tuple(SourcePermission(source=pin, expires_at="2027-01-03T00:00:00Z") for pin in pins),
    )
    checked = score(ref, authority, accepted, now=AT)
    rejected = score(ref, authority, causal, now=AT)
    assert checked["accepted_answers"] == 2, (case.model, checked["chart"]["scores"])
    assert (rejected["chart"]["accepted"], rejected["false_confidence"]) == (2, 1)
    return {
        "model": case.model,
        "chart": case.view,
        "axis": axis["kind"],
        "version": None,
        "verified_claims": checked["accepted_answers"],
        "unsupported_causal_claims_rejected": rejected["false_confidence"],
        "batch_digest": dataset.digest,
        "evidence_digest": evidence.digest(),
        "score_digest": digest(checked),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--index-cli", type=Path, help="installed Session 07 chart index CLI")
    inputs.add_argument(
        "--recordings", type=Path, help="recheck previously captured batches against the same source blobs"
    )
    args = parser.parse_args()
    results = []
    for recording in RECORDINGS:
        if args.recordings is not None:
            batch = json.loads((args.recordings / f"{recording.model}.json").read_bytes())
            results.append(evaluate(args.repo, recording, batch))
            continue
        command = [
            str(args.index_cli),
            "chart-index",
            "cells",
            "--repo",
            str(args.repo),
            "--sha",
            PRODUCT,
            "--model",
            recording.model,
            "--chart",
            recording.view,
            "--select",
            recording.field,
            "--start",
            "0",
            "--stop",
            "2",
        ]
        captured = subprocess.run(command, capture_output=True, check=True)
        results.append(evaluate(args.repo, recording, json.loads(captured.stdout)))
    print(
        json.dumps(
            {
                "format": "gefi.model.recorded-chart-audit.v1",
                "product_commit": PRODUCT,
                "expected_index_head": INDEX_HEAD,
                "integration": "mock",
                "data": "public_recorded",
                "qualifies": "nothing",
                "families": results,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()

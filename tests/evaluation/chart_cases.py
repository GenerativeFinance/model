"""Public invented chart cases with independently written expectations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts.chart import ChartCell, ChartEvidence, ChartQuantity, ChartQuestion, ChartUnit, ChartView
from gefi_model.contracts.chart_explanation import CellCitation
from gefi_model.contracts.common import DataClass, Integration
from gefi_model.evaluation.chart_types import (
    ChartAuthority,
    ChartPlan,
    ChartTask,
    Meaning,
    Note,
    Reference,
    Response,
    ResponseItem,
    Result,
    SeriesKind,
    SourcePermission,
    Statement,
    Surface,
    UseKind,
    ViewKind,
)

AS_OF = "2026-03-01T00:00:00Z"
NOW = "2026-03-02T00:00:00Z"
EXPIRES = "2026-04-01T00:00:00Z"
PRODUCT = "cc38353703a7134e98afc50ff41cb3a9e31203db"
USD = ChartUnit(code="currency", currency="USD", minor_digits=2)
EUR = ChartUnit(code="currency", currency="EUR", minor_digits=2)
BPS = ChartUnit(code="basis_points", currency=None, minor_digits=None)
PCT = ChartUnit(code="percent", currency=None, minor_digits=None)
RATIO = ChartUnit(code="ratio", currency=None, minor_digits=None)
BASE_NOTES: tuple[Note, ...] = ("selected_window", "exact_records")
FIXTURES = Path(__file__).parents[2] / "src/gefi_model/controller/fixtures"


def cell(row: int, series: str = "value") -> ChartCell:
    return ChartCell(row=row, series=series)


def quantity(value: str, unit: ChartUnit = USD) -> ChartQuantity:
    return ChartQuantity(value=value, unit=unit)


def series(
    name: str = "value", unit: ChartUnit | None = USD, role: str = "actual", *, scenario: str | None = None
) -> dict[str, Any]:
    return {
        "id": name,
        "label": name,
        "role": role,
        "unit": unit.to_wire() if unit else None,
        "visible": True,
        "scenario": scenario,
    }


def make_reference(
    tasks: tuple[ChartTask, ...],
    observations: tuple[tuple[str, tuple[str | None, ...]], ...],
    *,
    kind: ViewKind = "time_series",
    axis: dict[str, Any] | None = None,
    columns: tuple[dict[str, Any], ...] | None = None,
    meanings: tuple[SeriesKind, ...] = ("cash",),
    surface: Surface | None = None,
    identity: str = "GF-M38",
    case: str = "public-synthetic",
    intent: str = "compare",
    start: int = 0,
) -> Reference:
    columns = columns or (series(),)
    kinds = tuple({"series": item["id"], "kind": meaning} for item, meaning in zip(columns, meanings, strict=True))
    scope = {
        "tenant": "fixture-tenant",
        "principal": "fixture-reader",
        "purpose": "chart_rehearsal",
        "model": {"id": identity, "version": "fixture-1", "register_digest": digest("invented fixture register")},
        "product_sha": PRODUCT,
        "dataset": {"id": case, "digest": digest(list(observations_as_json(observations)))},
        "authority_revision": digest("invented rights fixture"),
        "as_of": AS_OF,
        "data_class": DataClass.SYNTHETIC,
        "integration": Integration.MOCK,
    }
    source = {"id": "public-fixture", "digest": digest(scope["dataset"])}
    bounds = {"start": start, "stop": start + len(observations)}
    view = ChartView.model_validate(
        {
            "view_id": case,
            "scope": scope,
            "origin": {**source, "kind": "recorded_view"},
            "axis": axis or {"kind": "date"},
            "series": columns,
            "row_range": bounds,
            "rows": tuple({"axis": label, "values": values} for label, values in observations),
            "sources": (source,),
            "transformations": (),
        }
    )
    question = ChartQuestion.model_validate(
        {
            "scope": scope,
            "view": {"id": view.view_id, "digest": view.digest()},
            "rows": bounds,
            "series": tuple(item["id"] for item in columns),
            "intent": intent,
            "question": "Verify the independently specified comparison on this invented chart.",
        }
    )
    evidence = ChartEvidence.model_validate(
        {
            "scope": scope,
            "view_digest": view.digest(),
            "records": (
                {
                    "id": "record.1",
                    "source": source,
                    "known_at": AS_OF,
                    "cells": tuple(
                        {"row": row, "series": item["id"], "locator": f"rows[{row}].values[{offset}]"}
                        for row in range(bounds["start"], bounds["stop"])
                        for offset, item in enumerate(columns)
                    ),
                },
            ),
        }
    )
    plan = ChartPlan.model_validate(
        {
            "question_digest": question.digest(),
            "kind": kind,
            "series": kinds,
            "tasks": tasks,
            "surface": surface,
        }
    )
    return Reference(question=question, view=view, evidence=evidence, plan=plan)


def observations_as_json(observations: tuple[tuple[str, tuple[str | None, ...]], ...]) -> list[list[object]]:
    return [[label, list(values)] for label, values in observations]


def reuse_contract_fixture(
    name: str, kind: ViewKind, meanings: tuple[SeriesKind, ...], tasks: tuple[ChartTask, ...]
) -> Reference:
    fixture = json.loads((FIXTURES / f"chart-{name}.json").read_bytes())
    question = ChartQuestion.model_validate_json(json.dumps(fixture["question"]))
    plan = ChartPlan.model_validate(
        {
            "question_digest": question.digest(),
            "kind": kind,
            "series": tuple(
                {"series": key, "kind": meaning} for key, meaning in zip(question.series, meanings, strict=True)
            ),
            "tasks": tasks,
        }
    )
    return Reference(
        question=question,
        plan=plan,
        view=ChartView.model_validate_json(json.dumps(fixture["view"])),
        evidence=ChartEvidence.model_validate_json(json.dumps(fixture["evidence"])),
    )


def authority(reference: Reference, *, expires_at: str = EXPIRES) -> ChartAuthority:
    return ChartAuthority(
        scope=reference.question.scope,
        view_digest=reference.view.digest(),
        evidence_digest=reference.evidence.digest(),
        plan_digest=digest(reference.plan.to_wire()),
        sources=tuple(SourcePermission(source=source, expires_at=expires_at) for source in reference.view.sources),
    )


def answer(
    ref: Reference,
    target: ChartTask,
    result: Result,
    support: tuple[ChartCell, ...],
    *,
    roles: tuple[str, ...] = ("actual",),
    kinds: tuple[SeriesKind, ...] = ("cash",),
    use: UseKind = "recorded",
    notes: tuple[Note, ...] = BASE_NOTES,
) -> Statement:
    meaning = Meaning.model_validate(
        {
            "operation": target.operation,
            "view": ref.plan.kind,
            "use": use,
            "roles": roles,
            "kinds": kinds,
        }
    )
    return Statement(
        status="answered",
        id=target.id,
        result=result,
        meaning=meaning,
        uncertainty=notes,
        evidence=tuple(CellCitation(evidence_id="record.1", cell=held) for held in support),
    )


def response(ref: Reference, *items: ResponseItem) -> Response:
    return Response(plan_digest=digest(ref.plan.to_wire()), items=items)

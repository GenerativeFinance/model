"""Tiny invented recordings in the pinned GeFi repository format, with hand checks."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gefi_model.canonical import canonical_bytes, sha256_hex

AUDIT_PRODUCT = "e62af91fd9ab877c823b44fadaacdde7d2f4d2b1"
CATALOGUE = Path("platform/apps/web/src/lib/site/model-charts")
VIEW = "recording"


@dataclass(frozen=True)
class Recording:
    model: str
    series: str
    unit: str
    axis: str
    meaning: str
    kind: str
    labels: tuple[str, ...]
    values: tuple[str | None, ...]
    question: str
    rows: tuple[int, ...]  # ordered source operands of the hand check
    answer: str

    @property
    def operation(self) -> str:
        return "observation" if len(self.rows) == 1 else "difference"

    @property
    def wire_unit(self) -> dict[str, Any]:
        if self.unit == "USD minor units":
            return {"code": "currency", "currency": "USD", "minor_digits": 2}
        return {"code": self.unit, "currency": None, "minor_digits": None}


RECORDINGS = (
    Recording(
        "GF-M04", "yield", "bps", "maturity", "maturity_curve", "yield", ("6", "18"), ("430.25", "405.25"),
        "How much higher is the 6-month yield than the 18-month yield in this view?", (0, 1), "25",
    ),
    Recording(
        "GF-M38", "cash", "USD minor units", "date", "time_series", "cash",
        ("2026-01-01", "2026-02-01", "2026-03-01"), ("500000", "380000", None),
        "Calculate the change in cash from first row to 2026-02-01", (1, 0), "-120000",
    ),
    Recording(
        "GF-M53", "price", "USD minor units", "date", "time_series", "price",
        ("2026-01-01", "2026-02-01", "2026-03-01"), ("10000", "10750", "9900"),
        "Quote price at 2026-02-01 in USD", (1,), "10750",
    ),
    Recording(
        "GF-M55", "signal", "percent", "category", "categories", "other", ("bridge", "seasonal"), ("2.75", "1.50"),
        "Calculate the difference between last row and first row", (1, 0), "-5/4",
    ),
    Recording(
        "GF-M89", "volatility", "percent", "ordinal", "implied_volatility_surface", "implied_volatility",
        ("1", "2"), ("21.50", "22.25"), "Quote volatility at first row", (0,), "21.50",
    ),
)  # fmt: skip


def _git(repo: Path, *words: str) -> str:
    environment = {
        **os.environ,
        "GIT_AUTHOR_DATE": "2026-03-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-03-01T00:00:00Z",
    }
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Chart Fixture", "-c", "user.email=fixture@example.invalid", *words],
        check=True, capture_output=True, text=True, timeout=30, env=environment,
    )  # fmt: skip
    return result.stdout.strip()


def _write(repo: Path, path: str | Path, raw: bytes) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)


def make_repo(repo: Path) -> str:
    repo.mkdir()
    _git(repo, "init", "-q", "--object-format=sha1")
    definitions, identities, imports = {}, [], []
    for case in RECORDINGS:
        slug = case.model.lower()
        path = f"platform/evaluation/results/{slug}/synthetic.json"
        data = canonical_bytes({"points": [
            {"key": key, "value": value} for key, value in zip(case.labels, case.values, strict=True)
        ]})  # fmt: skip
        _write(repo, path, data)
        identities.append({"experimentId": case.model, "slug": slug, "definitionId": slug, "family": "Synthetic"})
        imports.append(f'  "{case.model}": () => import("./{slug}.json"),')
        kind = {"maturity": "size", "date": "date", "category": "name", "ordinal": "step"}[case.axis]
        form = "bars" if case.axis == "category" else "line"
        order = {"label": "Axis", "kind": kind,
                 "unit": "months" if case.axis == "maturity" else None, "repeats": None}  # fmt: skip
        series = {"id": case.series, "label": case.series, "field": "value", "role": "actual"}
        definitions[case.model] = {
            "files": {"data": {"path": path}},
            "views": [{"id": VIEW, "form": form, "unit": case.unit, "order": order,
                       "lists": [{"rows": "data:points", "order": "key"}], "series": [series]}],
        }  # fmt: skip
        view: dict[str, Any] = {
            "id": VIEW, "title": f"{case.model} synthetic recording", "form": form, "unit": case.unit,
            "shows": "Invented data", "doesNotShow": "No live signal", "units": [{"label": case.unit, "stated": []}],
            "order": order | {"from": "field", "field": "key", "first": None},
            "sources": [{"id": "data", "path": path, "sha256": sha256_hex(data)}],
            "lists": [{"source": "data", "place": "points", "recorded": len(case.labels),
                       "kept": len(case.labels), "subset": None}],
            "series": [series | {"unit": case.unit, "list": 0, "number": "decimal", "opening": True}],
            "levels": [], "columns": [], "periods": None, "missing": "No observation." if None in case.values else None,
            "test": {"name": "Synthetic", "recorded": None, "outcome": None, "source": None,
                     "place": None, "note": None, "because": []},
            "data": {"label": "Synthetic", "stated": None},
            "rows": [{"order": key, "at": [i], "values": [case.values[i]], "cells": []}
                     for i, key in enumerate(case.labels)],
        }  # fmt: skip
        _write(repo, CATALOGUE / f"{slug}.json", canonical_bytes({
            "model": case.model, "slug": slug, "schema": "gefi.web.model-charts.v1", "views": [view],
        }))  # fmt: skip
    loader = "const FILES: Record<string, unknown> = Object.freeze({\n" + "\n".join(imports) + "\n});\n"
    loader += "const REASONS: Record<string, string> = Object.freeze({\n});\n"
    _write(repo, CATALOGUE / "index.ts", loader.encode())
    _write(repo, "platform/docs/financial/model-evidence-register.json", canonical_bytes({"models": identities}))
    _write(repo, "platform/apps/web/scripts/model-chart-sources.json", canonical_bytes({
        "schema": "gefi.web.model-chart-sources.v1", "models": definitions,
    }))  # fmt: skip
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "Invented chart recordings")
    return _git(repo, "rev-parse", "HEAD")


def alter_chart(repo: Path) -> str:
    for path in (CATALOGUE / "gf-m04.json", Path("platform/apps/web/scripts/model-chart-sources.json")):
        changed = (repo / path).read_bytes().replace(b'"form":"line"', b'"form":"bars"', 1)
        _write(repo, path, changed)
        _git(repo, "add", str(path))
    _git(repo, "commit", "-qm", "Changed chart definition")
    return _git(repo, "rev-parse", "HEAD")

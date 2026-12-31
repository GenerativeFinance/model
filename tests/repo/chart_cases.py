"""Small synthetic chart catalogue for lineage regressions and the downstream handoff."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from gefi_model.adapters.repo.charts import DEFINITIONS, DIRECTORY, LOADER
from gefi_model.adapters.repo.register import REGISTER

MODEL = "GF-M04"
VIEW = "maturity-curve"
FILE = f"{DIRECTORY}/gf-m04.json"
SOURCE = "platform/evaluation/results/gfm04/observations.json"


def document(model: str, source: str, raw: str, value: str) -> tuple[dict[str, Any], dict[str, Any]]:
    definition: dict[str, Any] = {
        "id": VIEW,
        "form": "line",
        "unit": "basis points",
        "order": {"label": "Tenor", "kind": "size", "unit": "months", "repeats": "Two observations use this tenor."},
        "lists": [
            {
                "rows": "data:observations",
                "order": "tenor",
                "where": {"included": "true"},
                "subset": "only the included synthetic observations.",
            }
        ],
        "series": [{"id": "yield", "label": "Example yield", "field": "rate", "role": "actual"}],
        "levels": [{"id": "target", "label": "Reference level", "value": "data:target"}],
    }
    view = {
        "id": VIEW,
        "title": "Synthetic yield by maturity",
        "shows": "A made-up yield curve.",
        "doesNotShow": "This exercise holds no forecast.",
        "form": "line",
        "unit": "basis points",
        "units": [{"label": "basis points", "stated": []}],
        "order": definition["order"] | {"from": "field", "field": "tenor", "first": None},
        "sources": [{"id": "data", "path": source, "sha256": hashlib.sha256(raw.encode()).hexdigest()}],
        "lists": [
            {
                "source": "data",
                "place": "observations",
                "recorded": 4,
                "kept": 3,
                "subset": "only the included synthetic observations.",
            }
        ],
        "series": [
            {
                "id": "yield",
                "label": "Example yield",
                "role": "actual",
                "unit": "basis points",
                "list": 0,
                "field": "rate",
                "number": "decimal",
                "opening": True,
            }
        ],
        "levels": [
            {
                "id": "target",
                "label": "Reference level",
                "unit": "basis points",
                "source": "data",
                "place": "target",
                "value": "4.00",
            }
        ],
        "columns": [],
        "periods": None,
        "missing": "One observation has a gap.",
        "test": {
            "name": "Synthetic source check",
            "recorded": None,
            "outcome": None,
            "source": None,
            "place": None,
            "note": "The example is synthetic.",
            "because": [],
        },
        "data": {"label": "Made-up data", "stated": None},
        "rows": [
            {"order": "6", "at": [0], "values": [value], "cells": []},
            {"order": "6", "at": [2], "values": ["8e0"], "cells": []},
            {"order": "12", "at": [3], "values": [None], "cells": []},
        ],
    }
    return (
        {"files": {"data": {"path": source}}, "views": [definition]},
        {"model": model, "slug": model.lower(), "schema": "gefi.web.model-charts.v1", "views": [view]},
    )


def tree(value: str = "7.50") -> dict[str, str | bytes | None]:
    models: dict[str, Any] = {}
    files: dict[str, str | bytes | None] = {}
    imports, identities = [], []
    for model in (MODEL, "GF-M38", "GF-M76"):
        identities.append(
            {"experimentId": model, "slug": model.lower(), "definitionId": f"synthetic-{model}", "family": "Synthetic"}
        )
        if model == "GF-M76":
            continue
        name = f"{model.lower()}.json"
        source = f"platform/evaluation/results/gfm{model[-2:]}/observations.json"
        shown = value if model == MODEL else "7.50"
        raw = f'{{"target":4.00,"observations":[{{"tenor":6,"rate":{shown},"included":true}},' + (
            '{"tenor":2,"rate":1,"included":false},{"tenor":6,"rate":8e0,"included":true},'
            '{"tenor":12,"rate":null,"included":true}]}'
        )
        models[model], recorded = document(model, source, raw, shown)
        files[f"{DIRECTORY}/{name}"] = json.dumps(recorded)
        files[source] = raw
        imports.append(f'"{model}": () => import("./{name}"),')
    loader = (
        "const FILES: Readonly<Record<string, unknown>> = Object.freeze({\n"
        + "\n".join(imports)
        + "\n});\nconst REASONS: Readonly<Record<string, string>> = Object.freeze({\n"
        + '"GF-M76": "This synthetic model has no table.",\n});\n'
    )
    files[LOADER] = loader
    files[REGISTER] = json.dumps({"models": identities})
    files[DEFINITIONS] = json.dumps({"schema": "gefi.web.model-chart-sources.v1", "models": models})
    return files

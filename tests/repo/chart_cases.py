"""Small synthetic chart catalogue for lineage regressions and the downstream handoff."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.charts import DEFINITIONS, DIRECTORY, LOADER
from gefi_model.adapters.repo.register import REGISTER

MODEL = "GF-M04"
VIEW = "maturity-curve"
FILE = f"{DIRECTORY}/gf-m04.json"
SOURCE = "platform/evaluation/results/gfm04/observations.json"


def document(model: str, source: str, raw: str, value: str) -> tuple[dict[str, Any], dict[str, Any]]:
    definition: dict[str, Any] = {
        "id": VIEW,
        "title": "Synthetic yield by maturity",
        "shows": "A made-up yield curve.",
        "doesNotShow": "This exercise holds no forecast.",
        "missing": "One observation has a gap.",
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
        {
            "files": {"data": {"path": source}},
            "views": [definition],
            "units": {"basis points": []},
            "test": {"name": view["test"]["name"], "note": view["test"]["note"], "outcome": None},
            "data": view["data"] | {"stated": None},
        },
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


def nested_tree(amount: str = "7.50") -> dict[str, str | bytes | None]:
    """Two invented scenarios and an explicit strike column in the public row grammar."""
    files = tree()
    records = [
        {"point": {"tenor": 6, "strike": "95", "market": "north"},
         "outputs": [{"id": "base", "value/~": amount}, {"id": "late", "value/~": "7.50"}]},
        {"point": {"tenor": 6, "strike": "105", "market": "north"},
         "outputs": [{"id": "base", "value/~": "8e0"}, {"id": "late", "value/~": "7.25"}]},
        {"point": {"tenor": 12, "strike": "95", "market": "south"}, "outputs": None},
    ]  # fmt: skip
    source = json.dumps({"result": {"curves/~": [{"kind": "synthetic", "rows": records}]}, "target": "4.00"})
    spec, document_value = document(MODEL, SOURCE, source, amount)
    (definition,) = spec["views"]
    (view,) = document_value["views"]
    definition["order"]["names"] = "Market {point.market}"
    definition["lists"] = [{"rows": 'data:result["curves/~"][kind=synthetic].rows', "order": "point.tenor"}]
    definition["series"][0]["field"] = 'outputs[id=base]["value/~"]'
    definition["series"].append({"id": "late", "label": "Late receipts", "field": 'outputs[id=late]["value/~"]',
                                 "role": "comparison"})  # fmt: skip
    definition["columns"] = [
        {"id": "strike", "label": "Strike", "field": "point.strike", "role": "input", "unit": "USD"}
    ]
    view["order"].update(field="point.tenor")
    view["lists"] = [
        {"source": "data", "place": 'result["curves/~"][0].rows', "recorded": 3, "kept": 3, "subset": None}
    ]
    view["series"][0]["field"] = 'outputs[0]["value/~"]'
    view["series"].append({
        "id": "late", "label": "Late receipts", "field": 'outputs[1]["value/~"]', "list": 0,
        "number": "decimal", "role": "comparison", "unit": "basis points", "opening": True,
    })  # fmt: skip
    view["units"].append({"label": "USD", "stated": []})
    spec["units"]["USD"] = []
    view["columns"] = [definition["columns"][0] | {"list": 0, "value": "decimal"}]
    view["rows"] = [
        {"order": "6", "name": "Market north", "at": [0], "values": [amount, "7.50"], "cells": ["95"]},
        {"order": "6", "name": "Market north", "at": [1], "values": ["8e0", "7.25"], "cells": ["105"]},
        {"order": "12", "name": "Market south", "at": [2], "values": [None, None], "cells": ["95"]},
    ]
    manifest = json.loads(str(files[DEFINITIONS]))
    manifest["models"][MODEL] = spec
    return files | {FILE: json.dumps(document_value), SOURCE: source, DEFINITIONS: json.dumps(manifest)}


def register_versions(files: dict[str, Any], tags: tuple[str, ...]) -> dict[str, str | bytes | None]:
    models = json.loads(files[register.REGISTER])["models"]
    for row in models:
        row["definitionId"] = row["definitionId"].lower()
    added: dict[str, str | bytes | None] = {}
    for tag in tags:
        path = f"{tag}.json"
        added[register.DECLARATIONS + path] = json.dumps(
            {"modelDefinitionId": f"synthetic-{MODEL.lower()}", "producer": {"version": tag}}
        )
    models[0]["declaredVersions"] = [
        {"version": tag, "file": f"{tag}.json", "importClosure": "incomplete"} for tag in tags
    ]
    definitions = [
        {"id": row["definitionId"], "experimentId": row["experimentId"], "slug": row["slug"]} for row in models
    ]
    return added | {
        register.REGISTER: json.dumps({"view": register.VIEW, "models": models, "totals": {"models": len(models)}}),
        register.DEFINITIONS: json.dumps(definitions), register.CATALOGUE: json.dumps({"definitions": definitions}),
        register.SOURCE: json.dumps({"count": len(models)}),
    }  # fmt: skip

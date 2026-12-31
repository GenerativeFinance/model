"""Explicit read-only product audit. Requires both product pins and their chart blobs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.git import Git

AUDIT = "cc38353703a7134e98afc50ff41cb3a9e31203db"
CURRENT = "e62af91fd9ab877c823b44fadaacdde7d2f4d2b1"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="local GeFi reference clone, read only")
    args = parser.parse_args()
    indexer = ChartRepository(Git(args.repo))
    audit = indexer.build(AUDIT)
    assert audit.coverage()["files"] == 91
    current = indexer.build(CURRENT)
    assert current.model("GF-M76")["status"] == "no_chart"
    assert indexer.stats.reused_models > 0
    fresh = ChartRepository(Git(args.repo)).build(CURRENT)
    assert current.coverage() == fresh.coverage()
    report = current.coverage()
    assert report["files"] == report["listed"] == report["totals"]["recorded"]
    assert report["totals"]["views"] > report["files"]
    assert report["totals"]["cells_unresolved"] == 0
    for model in ("GF-M01", "GF-M04", "GF-M38", "GF-M53", "GF-M55", "GF-M57", "GF-M89"):
        for view_id in current.model(model)["views"]:
            wrapped = current.view(model, view_id)
            view = wrapped["recorded"]
            assert wrapped == fresh.view(model, view_id)
            assert not wrapped["reasons"]
            for group, key in (("series", "values"), ("columns", "cells")):
                for n, field in enumerate(view[group]):
                    for ordinal, row in enumerate(view["rows"]):
                        cell = current.cell(model, view_id, field["id"], ordinal)
                        expected = row[key][n]
                        assert cell["value"] == expected
                        assert cell["status"] == ("gap" if expected is None else "verified")
                        if expected is not None:
                            assert cell["pointer"].startswith("/")
                            assert cell["source"]["sha256"]
    print(json.dumps({"product_commit": CURRENT, "coverage": report, "qualifies": "nothing"}, indent=2))


if __name__ == "__main__":
    main()

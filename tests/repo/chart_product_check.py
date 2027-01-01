"""Explicit read-only product audit. Requires both product pins and their chart blobs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.git import Git

AUDIT = "cc38353703a7134e98afc50ff41cb3a9e31203db"
CURRENT = "e62af91fd9ab877c823b44fadaacdde7d2f4d2b1"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="local GeFi reference clone, read only")
    parser.add_argument("--current", default=CURRENT, help="exact product commit to audit")
    parser.add_argument(
        "--all-models", action="store_true", help="join the hydrated register and check every chart cell"
    )
    args = parser.parse_args()
    indexer = ChartRepository(Git(args.repo))
    audit = indexer.build(AUDIT)
    assert audit.coverage()["files"] == 91
    current = indexer.build(args.current)
    assert current.model("GF-M76")["status"] == "no_chart"
    assert indexer.stats.reused_models > 0
    fresh = ChartRepository(Git(args.repo)).build(args.current)
    assert current.coverage() == fresh.coverage()
    report = current.coverage()
    assert report["files"] == report["listed"] == report["totals"]["recorded"]
    assert report["totals"]["views"] > report["files"]
    assert report["totals"]["cells_unresolved"] == 0
    sample = ("GF-M01", "GF-M04", "GF-M38", "GF-M53", "GF-M55", "GF-M57", "GF-M89")
    if args.all_models:
        report = current.matrix(register.read(indexer.git, args.current))
        assert all(item["register_join"] == "matched" for item in report["models"].values())
        assert all(item["version"] is None for item in report["models"].values())
        sample = tuple(model for model, item in report["models"].items() if item["status"] == "recorded")
    verified = gaps = 0
    for model in sample:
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
                        if expected is None:
                            gaps += 1
                        else:
                            verified += 1
                            assert cell["pointer"].startswith("/")
                            assert cell["source"]["sha256"]
    if args.all_models:
        assert (verified, gaps) == (report["totals"]["cells_verified"], report["totals"]["cells_gap"])
    print(json.dumps({
        "product_commit": args.current, "coverage": report, "qualifies": "nothing",
        "checks": {"recorded_models": len(sample), "verified_cells": verified, "gaps": gaps},
    }, indent=2))  # fmt: skip


if __name__ == "__main__":
    main()

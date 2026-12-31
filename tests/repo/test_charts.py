"""Pinned chart catalogue, source lineage, and incremental-snapshot regressions."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest
from repo.chart_cases import FILE, MODEL, SOURCE, VIEW, tree
from repo.support import Repo

from gefi_model.adapters.repo.chart_rows import ChartError
from gefi_model.adapters.repo.charts import DEFINITIONS, ChartRepository
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.cli import main

AUDIT = "cc38353703a7134e98afc50ff41cb3a9e31203db"
CURRENT = "e62af91fd9ab877c823b44fadaacdde7d2f4d2b1"


def test_exact_chart_gaps_levels_and_scoped_query(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    sha = repo.commit("charts", tree())
    index = ChartRepository(Git(repo.path)).build(sha)
    cell = index.cell(MODEL, VIEW, "yield", 0)
    assert (cell["status"], cell["value"], cell["pointer"], cell["version"]) == (
        "verified",
        "7.50",
        "/observations/0/rate",
        None,
    )
    assert cell["source"]["path"] == SOURCE
    assert cell["order_evidence"]["pointer"] == "/observations/0/tenor"
    second = index.cell(MODEL, VIEW, "yield", 1)
    assert (second["order"], second["value"], second["pointer"]) == ("6", "8e0", "/observations/2/rate")
    gap = index.cell(MODEL, VIEW, "yield", 2)
    assert (gap["status"], gap["reason"], gap["value"], gap["pointer"]) == (
        "gap",
        "source_null",
        None,
        "/observations/3/rate",
    )
    level = index.view(MODEL, VIEW)["references"]["level"][0]
    assert (level["status"], level["pointer"]) == ("verified", "/target")
    matches = index.search(model=MODEL, chart=VIEW, series="yield", field="rate", concept="basis tenor")
    assert len(matches) == 1
    assert (matches[0]["model"], matches[0]["commit"], matches[0]["field"]) == (MODEL, sha, "rate")
    assert not index.search(model="GF-M76", concept="yield")
    assert index.coverage()["totals"]["cells_gap"] == 2
    assert index.coverage()["totals"]["cells_unresolved"] == 0
    assert index.model("GF-M76")["status"] == "no_chart"
    with pytest.raises(ChartError, match="chart_no_table"):
        index.cell("GF-M76", VIEW, "yield", 0)
    with pytest.raises(ChartError, match="chart_model_unknown"):
        index.model("GF-M99")


def test_worktree_edits_and_missing_chart_differ_from_documented_absence(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    sha = repo.commit("charts", tree())
    indexer = ChartRepository(Git(repo.path))
    repo.write({FILE: None})
    assert indexer.build(sha).model(MODEL)["status"] == "recorded"
    missing = repo.commit("remove chart")
    index = indexer.build(missing)
    assert index.model(MODEL)["reason"] == "chart_file_missing"
    assert index.model("GF-M76")["status"] == "no_chart"


def test_incremental_source_change_invalidates_only_dependents_and_never_promotes_stale_values(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    old = repo.commit("charts", tree())
    git = Git(repo.path)
    indexer = ChartRepository(git)
    first = indexer.build(old)
    changed_source = tree("7.51")[SOURCE]
    change = repo.commit("update source without rebuilding the chart", {SOURCE: changed_source})
    current = indexer.build(change)
    assert (indexer.stats.rebuilt_models, indexer.stats.reused_models) == (1, 2)
    blocked = current.cell(MODEL, VIEW, "yield", 0)
    assert (blocked["status"], blocked["source"], blocked["pointer"]) == ("unresolved", None, None)
    assert "source_digest_mismatch" in blocked["reasons"]
    assert current.cell("GF-M38", VIEW, "yield", 0)["status"] == "verified"
    assert first.cell(MODEL, VIEW, "yield", 0)["status"] == "verified"
    fresh = ChartRepository(Git(repo.path)).build(change)
    assert fresh.coverage() == current.coverage()
    assert fresh.search() == current.search()
    assert fresh.view(MODEL, VIEW) == current.view(MODEL, VIEW)
    refilled = repo.commit("regenerate chart", {FILE: tree("7.51")[FILE]})
    repaired = indexer.build(refilled)
    assert repaired.cell(MODEL, VIEW, "yield", 0)["value"] == "7.51"
    assert indexer.stats.rebuilt_models == 1
    stable = indexer.build(refilled)
    assert stable.coverage() == repaired.coverage()
    assert (indexer.stats.rebuilt_models, indexer.stats.blobs_read) == (0, 3)


def test_unavailable_blob_is_retried_at_the_same_commit(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    sha = repo.commit("chart metadata precedes hydrated sources", tree())

    class PartialGit(Git):
        missing: str | None = None

        def sizes(self, oids: Iterable[str]) -> dict[str, int]:
            wanted = set(oids)
            if self.missing in wanted:
                raise GitError("blob_unavailable", "synthetic partial clone")
            return super().sizes(wanted)

    git = PartialGit(repo.path)
    git.missing = git.ls_tree(sha, SOURCE)[SOURCE][1]
    indexer = ChartRepository(git)
    first = indexer.build(sha)
    for model in (MODEL, "GF-M38"):
        assert "source_blob_unavailable" in first.cell(model, VIEW, "yield", 0)["reasons"]
    git.missing = None
    recovered = indexer.build(sha)
    for model in (MODEL, "GF-M38"):
        assert recovered.cell(model, VIEW, "yield", 0)["status"] == "verified"
    assert (indexer.stats.rebuilt_models, indexer.stats.reused_models) == (2, 1)


def _truncate(view: dict[str, Any]) -> None:
    view["rows"].pop(1)
    view["lists"][0]["kept"] = 2
    view["order"]["repeats"] = None


def _swap(view: dict[str, Any]) -> None:
    view["rows"][0], view["rows"][1] = view["rows"][1], view["rows"][0]


@pytest.mark.parametrize(
    ("change", "code", "row"),
    [
        (_truncate, "chart_list_count_mismatch", 0),
        (_swap, "chart_row_position_mismatch", 0),
        (lambda v: v["rows"][0]["values"].__setitem__(0, "7.5"), "source_value_mismatch", 0),
        (lambda v: v["rows"][2]["values"].__setitem__(0, "0"), "chart_gap_invalid", 2),
        (lambda v: v["rows"][0]["at"].__setitem__(0, 1), "chart_row_position_mismatch", 0),
        (lambda v: v["rows"][0].update(order="99"), "chart_row_order_invalid", 0),
        (lambda v: v["sources"][0].update(path="platform/../secret.json"), "source_definition_mismatch", 0),
    ],
)
def test_refuse_tampering_with_chart_order_shape_value_or_source(
    tmp_path: Path,
    change: Callable[[dict[str, Any]], None],
    code: str,
    row: int,
) -> None:
    repo = Repo(tmp_path)
    files = tree()
    raw = files[FILE]
    assert isinstance(raw, str)
    chart = json.loads(raw)
    change(chart["views"][0])
    files[FILE] = json.dumps(chart)
    sha = repo.commit("changed chart", files)
    index = ChartRepository(Git(repo.path)).build(sha)
    cell = index.cell(MODEL, VIEW, "yield", row)
    assert cell["status"] == "unresolved"
    assert cell["source"] is None
    assert code in index.view(MODEL, VIEW)["reasons"]
    assert index.cell("GF-M38", VIEW, "yield", 0)["status"] == "verified"


def test_manifest_path_escape_and_deleted_source_are_distinguished(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    files = tree()
    raw_manifest, raw_chart = files[DEFINITIONS], files[FILE]
    assert isinstance(raw_manifest, str)
    assert isinstance(raw_chart, str)
    old = repo.commit("stored chart", files)
    next_revision = repo.commit("a missing record", {SOURCE: None})
    indexer = ChartRepository(Git(repo.path))
    assert indexer.build(old).cell(MODEL, VIEW, "yield", 0)["status"] == "verified"
    assert "source_missing" in indexer.build(next_revision).cell(MODEL, VIEW, "yield", 0)["reasons"]
    definition, chart = json.loads(raw_manifest), json.loads(raw_chart)
    escaped = "platform/evaluation/../../secret.json"
    definition["models"][MODEL]["files"]["data"]["path"] = escaped
    chart["views"][0]["sources"][0]["path"] = escaped
    escape = repo.commit("a forged path", {DEFINITIONS: json.dumps(definition), FILE: json.dumps(chart)})
    assert "source_path_refused" in indexer.build(escape).cell(MODEL, VIEW, "yield", 0)["reasons"]


def test_scope_rejects_source_of_a_different_model_even_with_same_bytes(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    files = tree()
    other = "platform/evaluation/results/gfm38/observations.json"
    assert files[other] == files[SOURCE]
    for path in (DEFINITIONS, FILE):
        raw = files[path]
        assert isinstance(raw, str)
        files[path] = raw.replace(SOURCE, other)
    sha = repo.commit("swapped source ownership", files)
    indexer = ChartRepository(Git(repo.path))
    assert "source_model_mismatch" in indexer.build(sha).cell(MODEL, VIEW, "yield", 0)["reasons"]


def test_synthetic_downstream_handoff(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    held = json.loads(Path(__file__).with_name("data").joinpath("chart-handoff-261.json").read_bytes())
    repo = Repo(tmp_path)
    sha = repo.commit("recorded", tree())
    args = [
        "chart-index",
        "cell",
        "--model",
        held["model"],
        "--chart",
        held["view"],
        "--series",
        held["series"],
        "--row",
        str(held["row"]),
        "--repo",
        str(tmp_path),
    ]
    assert main([*args, "--sha", sha]) == 0
    passed = json.loads(capsys.readouterr().out)
    assert all(passed[key] == value for key, value in held["admitted"].items())
    newest = repo.commit("change source", {SOURCE: tree(held["refused"]["source_value"])[SOURCE]})
    assert main([*args, "--sha", newest, "--previous", sha]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["status"] == held["refused"]["status"]
    assert held["refused"]["reason"] in refused["reasons"]


@pytest.mark.requires_gefi
def test_actual_pinned_and_current_inventory_roundtrip() -> None:
    repo = os.environ.get("GEFI_CHART_REFERENCE_REPO")
    if not repo:
        pytest.skip("GEFI_MODEL_PRODUCT_REPO: set GEFI_CHART_REFERENCE_REPO to the read-only product reference")
    indexer = ChartRepository(Git(repo))
    audit = indexer.build(AUDIT)
    assert audit.coverage()["files"] == 91
    current = indexer.build(CURRENT)
    assert current.model("GF-M76")["status"] == "no_chart"
    assert indexer.stats.reused_models > 0
    fresh = ChartRepository(Git(repo)).build(CURRENT)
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

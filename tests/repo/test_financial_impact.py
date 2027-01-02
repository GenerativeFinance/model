"""Synthetic reverse dependencies, immutable snapshots and financial evidence gaps."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from repo.chart_cases import FILE, MODEL, SOURCE, VIEW, register_versions, tree
from repo.support import Repo

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.charts import DEFINITIONS, LOADER, ChartRepository
from gefi_model.adapters.repo.financial_impact import EvidenceImpact
from gefi_model.adapters.repo.git import Git
from gefi_model.cli import main
from gefi_model.errors import GefiModelError

MODEL_ID = f"synthetic-{MODEL.lower()}"
SECOND_ID = "synthetic-gf-m38"
BASE = register.ENGINE + register.PACKAGE + "/"
DEP = BASE + "shared.py"
CALC = BASE + "yield_curve.py"
ORPHAN = BASE + "orphan.py"
DATASET = "platform/evaluation/results/gfm04/synthetic-dataset.json"


def _files() -> dict[str, str | bytes | None]:
    files = tree()
    data = '{"data": "synthetic"}'
    declared = register_versions(files, ("yield-1.0.0",))
    held = json.loads(str(declared[register.REGISTER]))
    for row, tag in zip(held["models"][:2], ("yield-1.0.0", "comparison-1.0.0"), strict=True):
        engine = "from .shared import exact\n\ndef entry():\n    return exact()\n"
        text = json.dumps({
            "modelDefinitionId": row["definitionId"],
            "producer": {"version": tag, "path": CALC, "entry": "gefi_quant.yield_curve.entry",
                         "sha256": hashlib.sha256(engine.encode()).hexdigest()},
            "evidence": {"dataset": {"path": DATASET, "sha256": hashlib.sha256(data.encode()).hexdigest()}},
        })  # fmt: skip
        row["declaredVersions"] = [
            {"version": tag, "file": f"{tag}.json", "sha256": hashlib.sha256(text.encode()).hexdigest(),
             "importClosure": "incomplete"},
        ]  # fmt: skip
        declared[register.DECLARATIONS + tag + ".json"] = text
        files[CALC] = engine
    declared[register.REGISTER] = json.dumps(held)
    files[DEP] = "def exact():\n    return 7\n"
    files[DATASET] = data
    files[ORPHAN] = "def unused_by_static_closure():\n    return 0\n"
    return files | declared


def test_exact_reverse_index_links_shared_imports_and_chart_sources(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    commit = repo.commit("synthetic catalogue", _files())
    git = Git(repo.path)
    charts = ChartRepository(git).build(commit)
    impact = EvidenceImpact(git, charts, register.read(git, commit))
    read_before = git.read_blobs
    result = impact.lookup([DEP, SOURCE, DATASET, ORPHAN, DEP, "platform/unlisted.json"])
    assert git.read_blobs == read_before
    assert result["affected_models"] == [MODEL_ID, SECOND_ID]
    rows = {row["path"]: row for row in result["paths"]}
    assert {(link["kind"], link["model"], link["version_key"]) for link in rows[DEP]["links"]} == {
        ("static_import", MODEL_ID, "yield-1.0.0"), ("static_import", SECOND_ID, "comparison-1.0.0"),
    }  # fmt: skip
    assert [(link["view"], link["version_key"]) for link in rows[SOURCE]["links"]] == [(VIEW, None)]
    assert rows[DATASET]["links"][0]["kind"] == "declared_evidence"
    assert rows[ORPHAN]["links"][0]["model"] is None
    assert rows["platform/unlisted.json"]["state"] == "no_link_observed"
    assert result["qualification"] == "unverified"

    report = impact.gaps()
    assert report["gap_counts"]["chart_version_unattested"] == 2
    assert report["gap_counts"]["owner_unassigned"] == 2
    assert report["gap_counts"]["protocol_not_bound"] == 2
    assert report["catalogue_counts"]["declared_versions"] == 2
    assert all(held["code"] != "chart_unavailable" for held in report["gaps"] if held["research_id"] == "GF-M76")


def test_compare_keeps_old_links_and_compares_shared_document_slices(tmp_path: Path) -> None:
    files = _files()
    repo = Repo(tmp_path)
    old = repo.commit("known dependents", files)
    manifest = json.loads(str(files[DEFINITIONS]))
    manifest["models"][MODEL]["views"][0]["shows"] = "Changed chart description."
    held = json.loads(str(files[register.REGISTER]))
    held["models"][0]["family"] = "Revised Synthetic"
    new = repo.commit("revise first model and remove shared files", {
        DEFINITIONS: json.dumps(manifest), register.REGISTER: json.dumps(held), SOURCE: None, DEP: None,
        "platform/unlisted.json": "{}",
    })  # fmt: skip
    git = Git(repo.path)
    indexer = ChartRepository(git)
    first = indexer.build(old)
    before = EvidenceImpact(git, first, register.read(git, old))
    after_charts = indexer.build(new)
    after = EvidenceImpact(git, after_charts, register.read(git, new))
    result = after.compare(before)
    rows = {row["path"]: row for row in result["paths"]}
    assert result["changed_paths"] == 5
    assert result["unmapped_changed_paths"] == 1
    assert rows[SOURCE]["change"]["state"] == "D"
    assert rows[DEP]["change"]["state"] == "D"
    assert all(edge["before"] and not edge["current"] for edge in rows[DEP]["links"])
    for path in (DEFINITIONS, register.REGISTER):
        (link,) = rows[path]["links"]
        assert (link["model"], link["current"], link["before"]) == (MODEL_ID, True, True)
    assert before.lookup([SOURCE])["paths"][0]["links"][0]["current"]
    assert first.cell(MODEL, VIEW, "yield", 0)["status"] == "verified"
    assert after_charts.cell(MODEL, VIEW, "yield", 0)["status"] == "unresolved"
    with pytest.raises(GefiModelError, match="financial_evidence_pin_mismatch"):
        EvidenceImpact(git, first, register.read(git, new))
    with pytest.raises(GefiModelError, match="financial_impact_path_invalid"):
        after.lookup(["platform/../outside"])
    with pytest.raises(GefiModelError, match="financial_impact_path_invalid"):
        after.lookup(f"platform/path-{i}.json" for i in range(65))


def test_installed_subcommands_expose_recorded_changes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = Repo(tmp_path)
    old = repo.commit("before", _files())
    new = repo.commit("source removed", {SOURCE: None, FILE: None})
    cli = ["model-catalogue", "--repo", str(repo.path), "--sha", new]
    assert main([*cli, "impact", "--previous", old, "--path", SOURCE]) == 0
    assert json.loads(capsys.readouterr().out)["paths"][0]["change"]["current_blob"] is None
    assert main([*cli, "gaps"]) == 0
    assert json.loads(capsys.readouterr().out)["gap_counts"]["chart_unavailable"] == 1


def test_older_revision_without_chart_inputs_retains_register_impact(tmp_path: Path) -> None:
    files = _files()
    repo = Repo(tmp_path)
    old = repo.commit("older product without loader", {path: value for path, value in files.items() if path != LOADER})
    new = repo.commit("publish catalogue", {LOADER: files[LOADER]})
    repo_charts = ChartRepository(Git(repo.path))
    before = EvidenceImpact.open(repo_charts, old)
    after = EvidenceImpact.open(repo_charts, new)
    assert before.gaps()["chart_counts"] is None
    assert before.lookup([DEP])["affected_models"] == [MODEL_ID, SECOND_ID]
    comparison = after.compare(before)
    assert (comparison["previous_chart_catalogue"], comparison["chart_catalogue"]) == ("unavailable", "indexed")
    assert all(not link["before"] for link in comparison["paths"][0]["links"])

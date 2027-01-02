"""Pinned chart catalogue, source lineage, and incremental-snapshot regressions."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest
from repo.chart_cases import FILE, MODEL, SOURCE, VIEW, nested_tree, register_versions, tree
from repo.support import Repo

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.chart_rows import ChartError
from gefi_model.adapters.repo.charts import DEFINITIONS, ChartRepository
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.cli import main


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
    assert cell["source_kind"] == "recorded_public_example"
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
    assert (indexer.stats.rebuilt_models, indexer.stats.blobs_read) == (0, 0)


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


def test_chart_register_cannot_map_two_experiments_to_one_definition(tmp_path: Path) -> None:
    files = tree()
    document = json.loads(str(files[register.REGISTER]))
    first, second, _ = document["models"]
    second["definitionId"] = first["definitionId"].upper()
    repo = Repo(tmp_path)
    commit = repo.commit("ambiguous chart definitions", files | {register.REGISTER: json.dumps(document)})
    with pytest.raises(ChartError, match="chart_register_invalid"):
        ChartRepository(Git(repo.path)).build(commit)


def test_compact_chart_projection_has_values_but_no_presentation_attestation(tmp_path: Path) -> None:
    files = tree()
    manifest = json.loads(str(files[DEFINITIONS]))
    compact = manifest["models"][MODEL]
    for field in ("units", "test", "data"):
        compact.pop(field)
    document = json.loads(str(files[FILE]))
    (view,) = document["views"]
    levels = view.pop("levels")
    view["levels"] = []
    repo = Repo(tmp_path)
    revision = repo.commit(
        "compact projection", files | {DEFINITIONS: json.dumps(manifest), FILE: json.dumps(document)}
    )
    index = ChartRepository(Git(repo.path))
    answer = index.build(revision).cell(MODEL, VIEW, "yield", 0)
    assert (answer["status"], answer["presentation_state"]) == ("verified", "unattested")

    published = repo.commit("missing metadata in full manifest", {
        DEFINITIONS: json.dumps(manifest | {"$comment": "Published chart manifest"}),
    })  # fmt: skip
    assert index.build(published).cell(MODEL, VIEW, "yield", 0)["status"] == "unresolved"
    view["levels"] = levels
    claimed = repo.commit("unattested level", {DEFINITIONS: json.dumps(manifest), FILE: json.dumps(document)})
    result = index.build(claimed).cell(MODEL, VIEW, "yield", 0)
    assert result["status"] == "unresolved"
    assert "chart_metadata_mismatch" in result["reasons"]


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


def test_batch_traces_nested_scenarios_strikes_and_repeated_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = Repo(tmp_path)
    revision = repo.commit("nested chart", nested_tree())
    index = ChartRepository(Git(repo.path)).build(revision)
    fields = ("strike", "late", "yield")
    result = index.cells(MODEL, VIEW, fields, 0, 3)
    assert result["status"] == "complete"
    assert (result["axis"]["kind"], result["axis"]["unit"]) == ("size", "months")
    assert result["cells"] == [index.cell(MODEL, VIEW, key, row) for row in range(3) for key in fields]
    first, second, third = result["cells"][:3]
    root = "/result/curves~1~0/0/rows/0"
    assert (first["pointer"], first["value"]) == (root + "/point/strike", "95")
    assert (second["pointer"], second["value"]) == (root + "/outputs/1/value~1~0", "7.50")
    assert (third["pointer"], third["value"]) == (root + "/outputs/0/value~1~0", "7.50")
    assert [row["name"] for row in result["row_labels"]] == ["Market north", "Market north", "Market south"]
    assert (
        index.view(MODEL, VIEW)["references"]["row_label"][1]["pointer"] == "/result/curves~1~0/0/rows/1/point/market"
    )
    assert result["cells"][7]["reason"] == "source_null"
    words = ["chart-index", "cells", "--repo", str(repo.path), "--sha", revision, "--model", MODEL, "--chart", VIEW,
             "--select", "strike", "--select", "late", "--select", "yield", "--start", "0", "--stop", "3"]  # fmt: skip
    assert main(words) == 0
    assert json.loads(capsys.readouterr().out) == result
    with pytest.raises(ChartError, match="chart_fields_invalid"):
        index.cells(MODEL, VIEW, ("yield", "yield"), 0, 2)
    with pytest.raises(ChartError, match="chart_range_invalid"):
        index.cells(MODEL, VIEW, fields, 0, 401)
    with pytest.raises(ChartError, match="chart_series_unknown"):
        index.cells(MODEL, VIEW, ("target",), 0, 1)


@pytest.mark.parametrize("mutation", ["label", "equal_cell", "claimed_pass"])
def test_display_and_calculation_metadata_cannot_borrow_its_neighbours_evidence(tmp_path: Path, mutation: str) -> None:
    files = nested_tree()
    document = json.loads(str(files[FILE]))
    (view,) = document["views"]
    if mutation == "label":
        view["rows"][1]["name"] = "Market south"
        reason = "chart_row_label_mismatch"
    elif mutation == "equal_cell":
        view["series"][1]["field"] = 'outputs[0]["value/~"]'
        reason = "source_field_mismatch"
    else:
        view["test"]["outcome"] = "passed"
        reason = "chart_test_outcome_mismatch"
    repo = Repo(tmp_path)
    revision = repo.commit("changed chart metadata", files | {FILE: json.dumps(document)})
    index = ChartRepository(Git(repo.path)).build(revision)
    result = index.cells(MODEL, VIEW, ("late",), 0, 1)
    assert reason in result["view_reasons"]
    if mutation == "claimed_pass":
        assert index.view(MODEL, VIEW)["references"]["test_outcome"] == [
            {"status": "unresolved", "reason": reason, "pointer": None, "source": None},
        ]
    else:
        assert result["status"] == "unresolved"
        assert result["cells"][0]["pointer"] is None


def test_trial_statement_binds_to_the_declared_source_pointer(tmp_path: Path) -> None:
    files = nested_tree()
    value = json.loads(str(files[SOURCE]))
    value["test"] = {"outcome": "passed", "another": "passed"}
    source = json.dumps(value)
    definitions = json.loads(str(files[DEFINITIONS]))
    definitions["models"][MODEL]["test"]["outcome"] = "data:test.outcome"
    document = json.loads(str(files[FILE]))
    (view,) = document["views"]
    view["sources"][0]["sha256"] = hashlib.sha256(source.encode()).hexdigest()
    view["test"].update(recorded="passed", outcome="passed", source="data", place="test.another")
    repo = Repo(tmp_path)
    rejected = repo.commit("borrow a passing outcome", files | {
        FILE: json.dumps(document), SOURCE: source, DEFINITIONS: json.dumps(definitions),
    })  # fmt: skip
    chart = ChartRepository(Git(repo.path))
    assert chart.build(rejected).view(MODEL, VIEW)["references"]["test_outcome"][0]["reason"] == (
        "chart_test_reference_unbound"
    )
    view["test"]["place"] = "test.outcome"
    repaired = repo.commit("use the declared outcome", {FILE: json.dumps(document)})
    assert chart.build(repaired).view(MODEL, VIEW)["references"]["test_outcome"][0]["pointer"] == "/test/outcome"


@pytest.mark.parametrize("mutation", ["title", "periods", "level_label", "level_removed", "unit_pointer", "unit_value"])
def test_presentation_metadata_must_match_the_manifest(tmp_path: Path, mutation: str) -> None:
    files = nested_tree()
    document = json.loads(str(files[FILE]))
    (view,) = document["views"]
    if mutation == "title":
        view["title"] = "Forecast with guaranteed higher yields"
    elif mutation == "periods":
        view["periods"] = {"by": "rows", "rows": 2}
    elif mutation == "level_label":
        view["levels"][0]["label"] = "Regulatory minimum"
    elif mutation == "level_removed":
        view["levels"].clear()
    else:
        raw = json.loads(str(files[SOURCE]))
        raw.update(unit="basis points", another_unit="basis points")
        source = json.dumps(raw)
        view["sources"][0]["sha256"] = hashlib.sha256(source.encode()).hexdigest()
        unit = {"source": "data", "place": "unit", "text": "USD"}
        if mutation == "unit_pointer":
            unit.update(place="another_unit", text="basis points")
        view["units"][0]["stated"] = [unit]
        manifest = json.loads(str(files[DEFINITIONS]))
        manifest["models"][MODEL]["units"]["basis points"] = ["data:unit"]
        files.update({SOURCE: source, DEFINITIONS: json.dumps(manifest)})
    repo = Repo(tmp_path)
    revision = repo.commit("misleading metadata with the same exact amounts", files | {FILE: json.dumps(document)})
    index = ChartRepository(Git(repo.path)).build(revision)
    answer = index.cell(MODEL, VIEW, "yield", 0)
    assert answer["status"] == "unresolved"
    assert answer["pointer"] is None
    code = "source_value_mismatch" if mutation == "unit_value" else "chart_metadata_mismatch"
    assert code in answer["reasons"]
    assert index.cell("GF-M38", VIEW, "yield", 0)["status"] == "verified"


def test_incremental_version_context_and_nested_source_revisions_match_fresh_index(tmp_path: Path) -> None:
    repo = Repo(tmp_path)
    files = nested_tree()
    git = Git(repo.path)
    indexer = ChartRepository(git)
    old = repo.commit("one declaration", files | register_versions(files, ("yield-1.0.0",)))
    first = indexer.build(old)
    added = repo.commit("second declaration", register_versions(files, ("yield-1.0.0", "yield-2.0.0")))
    second = indexer.build(added)
    assert indexer.stats.rebuilt_models == 0
    pinned = register.read(git, added)
    matrix = second.matrix(pinned)
    assert matrix["models"][MODEL]["version"] is None
    assert set(matrix["models"][MODEL]["version_evidence"]) == {"yield-1.0.0", "yield-2.0.0"}
    views = matrix["models"][MODEL]["views"][VIEW]
    assert views["repeated_display_labels"] == 1
    assert views["fields"]["late"]["recorded_numeric_observations"] == 2
    assert views["fields"]["late"]["gaps"] == {"source_null": 1}
    assert set(first.matrix(register.read(git, old))["models"][MODEL]["version_evidence"]) == {"yield-1.0.0"}
    with pytest.raises(ChartError, match="chart_register_pin_mismatch"):
        first.matrix(pinned)

    new_source = nested_tree("7.60")
    revisions: tuple[tuple[dict[str, str | bytes | None], str], ...] = (
        ({SOURCE: new_source[SOURCE]}, "unresolved"),
        ({FILE: new_source[FILE]}, "complete"),
        ({SOURCE: None}, "unresolved"),
    )
    for changes, expected in revisions:
        revision = repo.commit("update nested recording", changes)
        fresh = ChartRepository(Git(repo.path)).build(revision)
        incremental = indexer.build(revision)
        assert (indexer.stats.rebuilt_models, indexer.stats.reused_models) == (1, 2)
        selected = incremental.cells(MODEL, VIEW, ("yield", "late"), 0, 2)
        assert selected == fresh.cells(MODEL, VIEW, ("yield", "late"), 0, 2)
        assert selected["status"] == expected
        report = register.read(git, revision)
        assert incremental.matrix(report) == fresh.matrix(report)
    assert first.cell(MODEL, VIEW, "yield", 0)["value"] == "7.50"

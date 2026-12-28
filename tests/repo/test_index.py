"""Issue #9: what the index holds, exact citations, incremental equality, crash safety, rollback and staleness."""

from __future__ import annotations

import fcntl
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from repo.conftest import World
from repo.product import API, CALC, CALC_TEST, LEGACY, MIGRATION, PAGE, PRODUCT, TABLES

from gefi_model.adapters.repo import extract, store
from gefi_model.adapters.repo.changes import check_citation, compare
from gefi_model.adapters.repo.files import write_atomic
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.overlay import Overlay, withheld
from gefi_model.adapters.repo.query import Index, QueryError, terms
from gefi_model.adapters.repo.store import IndexStoreError
from gefi_model.contracts.evidence import GitLocator
from gefi_model.ports import RepositoryIndex

REPO = "GenerativeFinance/gefi"


def users(index: Index, target: str) -> dict[tuple[str, str | None], str]:
    return {(a["path"], a["symbol"]): a["certainty"] for a in index.impact(target).affected}


# -- content -------------------------------------------------------------------------------------------------------


def test_every_tracked_file_is_listed_with_a_reason(product: Index) -> None:
    rows = {p: (s, c) for p, s, c in product.db.execute("SELECT path,status,class FROM files")}
    assert set(rows) == set(PRODUCT)
    assert rows[CALC] == ("ok", "canonical")
    assert rows[LEGACY] == ("ok", "legacy")
    assert rows["platform/evaluation/holdout_answers.md"][0].startswith("withheld:")


def test_canonical_code_outranks_its_legacy_twin(product: Index) -> None:
    assert [s.path for s in product.symbols("cashRunway")] == [CALC, LEGACY]
    assert product.lexical("Where is cash runway calculated?")[0].place == "canonical"
    row = product.file(LEGACY)
    assert (row[5], row[6], row[7]) == ("product", "migrate", "platform/packages/calc")


def test_withheld_text_is_never_searchable_or_readable(product: Index) -> None:
    assert not [s for s in product.lexical("sealed answers forty") if "holdout" in s.path]
    with pytest.raises(QueryError, match="path_withheld"):
        product.read(REPO, product.commit, "platform/evaluation/holdout_answers.md")


def test_decisions_workflows_tables_and_routes_are_recorded(product: Index) -> None:
    assert product.db.execute("SELECT id,status FROM decisions ORDER BY id").fetchall() == [
        ("0001", "accepted"),
        ("0002", "proposed"),
    ]
    assert product.db.execute("SELECT job,name,needs FROM jobs ORDER BY id").fetchall() == [
        ("typescript", "Platform / TypeScript", "[]"),
        ("required", "Platform / Required", '["typescript"]'),
    ]
    assert product.tables("portfolios")[0]["file"] == MIGRATION
    assert [(r["method"], r["path"]) for r in product.routes(API)] == [
        ("POST", "/v1/runway"),
        ("GET", "/v1/portfolios/:id"),
    ]


def test_unresolved_references_stay_visible(product: Index) -> None:
    rows = product.db.execute("SELECT kind,src,target FROM edges WHERE status='unresolved'").fetchall()
    assert ("import", "platform/packages/db/src/missing.ts", "./gone.js") in rows
    assert ("doc-ref", "platform/docs/old-guide.md", "scripts/export-portfolio.ts") in rows


# -- impact --------------------------------------------------------------------------------------------------------


def test_a_calculation_change_reaches_its_test_route_and_page(product: Index) -> None:
    found = users(product, f"{CALC}#cashRunway")
    assert found[(API, "route POST /v1/runway")] == "proven"
    assert found[(PAGE, "RunwayPage")] == "likely"  # the page names the route in a string: a text match, not a proof
    assert found[("platform/apps/web/src/app.tsx", "App")] == "likely"
    assert any(path == CALC_TEST for path, _ in found)
    assert not any(path.startswith("legacy/") for path, _ in found)
    assert (PAGE, "PortfolioPage") not in found


def test_a_table_change_reaches_the_schema_module_and_tests(product: Index) -> None:
    paths = {p for p, _ in users(product, "table:portfolios")}
    assert "platform/packages/db/src/schema.test.ts" in paths
    assert TABLES in {t["path"] for t in product.impact("table:portfolios").target}


def test_unknown_and_ambiguous_targets_are_refused(product: Index) -> None:
    for target in ("noSuchThing", "table:none", "route:GET /nope", f"{CALC}#nope"):
        with pytest.raises(QueryError, match="target_unknown"):
            product.impact(target)


def test_impact_says_when_it_stopped_early(product: Index) -> None:
    assert product.impact(f"{CALC}#cashRunway", limit=1).truncated
    assert not product.impact(f"{CALC}#cashRunway").truncated


def test_unresolved_imports_of_the_target_are_reported(world: World) -> None:
    commit = world.repo.commit("bad import", {"platform/x/src/a.ts": 'import { cashRunway } from "../runway.js";\n'})
    found = world.build(commit).impact(f"{CALC}#cashRunway").unresolved
    assert [(u["path"], u["reason"]) for u in found] == [("platform/x/src/a.ts", "relative_target_missing")]


# -- the port and citations ----------------------------------------------------------------------------------------


def test_the_port_returns_exact_bytes(product: Index) -> None:
    port: RepositoryIndex = product
    found = port.search(REPO, product.commit, "cash runway", 3)
    assert found
    for source in found:
        where = source.reference.locator
        assert isinstance(where, GitLocator)
        assert hashlib.sha256(source.content).hexdigest() == source.reference.content_sha256
        assert where.line_start is not None
        assert where.line_end is not None
        rows = str(PRODUCT[where.path]).split("\n")[where.line_start - 1 : where.line_end]
        assert source.content.decode() == "\n".join(rows)
    whole = port.read(REPO, product.commit, CALC)
    assert whole.content.decode() == PRODUCT[CALC]


def test_another_commit_or_repository_is_refused(product: Index) -> None:
    with pytest.raises(QueryError, match="index_stale"):
        product.read(REPO, "0" * 40, CALC)
    with pytest.raises(QueryError, match="repository_not_indexed"):
        product.search("o/other", product.commit, "x", 1)
    with pytest.raises(QueryError, match="lines_out_of_range"):
        product.cite(CALC, 1, 999)


# -- changes between commits ---------------------------------------------------------------------------------------


def test_moves_changes_renames_and_removed_dependencies(world: World) -> None:
    before = world.build()
    old = world.commit
    moved = "platform/packages/calc/src/amounts.ts"
    api = str(PRODUCT[API]).replace("/v1/portfolios/:id", "/v1/holdings/:id")
    calc = str(PRODUCT[CALC]).replace("./money.js", "./amounts.js").replace("burn <= 0", "burn < 0")
    commit = world.repo.commit(
        "change",
        {
            "platform/packages/calc/src/money.ts": None,
            moved: PRODUCT["platform/packages/calc/src/money.ts"],
            API: api,
            CALC: calc,
            LEGACY: "export function cashRunway(cash: number, burn: number): number {\n  return cash / burn;\n}\n",
        },
    )
    after = world.build(commit)
    diff = compare(world.git, before, after)
    assert diff["files"]["moved"] == [{"from": "platform/packages/calc/src/money.ts", "to": moved}]
    assert {"path": CALC, "symbol": "cashRunway", "kind": "function"} in diff["symbols"]["changed"]
    assert [m["symbol"] for m in diff["symbols"]["moved"]] == ["round"]
    assert diff["routes"]["rename_candidates"] == [
        {"method": "GET", "from": "/v1/portfolios/:id", "to": "/v1/holdings/:id", "file": API}
    ]
    assert {"path": LEGACY, "package": "old-chart-lib", "still_used_elsewhere": False} in diff["dependencies_removed"]
    stale = {(s["kind"], s["path"]) for s in diff["stale_references"]}
    assert ("http-ref", PAGE) in stale  # the page still calls the old route
    assert old != commit


def test_a_deleted_file_makes_documents_and_imports_stale(world: World) -> None:
    before = world.build()
    after = world.build(world.repo.commit("delete", {CALC: None}))
    stale = {(s["kind"], s["path"]) for s in compare(world.git, before, after)["stale_references"]}
    assert {("doc-ref", "platform/docs/runway.md"), ("import", API), ("import", CALC_TEST)} <= stale
    assert after.symbols("cashRunway")[0].path == LEGACY  # nothing of the deleted file is left behind


def test_old_citations_are_followed_or_declared_stale(world: World) -> None:
    index = world.build()
    cited = index.cite(CALC, 3, 6).reference.locator
    assert isinstance(cited, GitLocator)
    assert check_citation(world.git, cited, index.commit)["status"] == "current"
    shifted = world.repo.commit("shift", {CALC: "// note\n" + str(PRODUCT[CALC])})
    assert check_citation(world.git, cited, shifted) == {
        "status": "moved",
        "path": CALC,
        "line_start": 4,
        "line_end": 7,
    }
    edited = world.repo.commit("edit", {CALC: str(PRODUCT[CALC]).replace("burn <= 0", "burn < 0")})
    assert check_citation(world.git, cited, edited) == {"status": "stale", "reason": "lines_changed"}
    renamed = world.repo.commit("rename", {CALC: None, "platform/r.ts": PRODUCT[CALC]})
    assert check_citation(world.git, cited, renamed)["path"] == "platform/r.ts"
    removed = world.repo.commit("remove", {"platform/r.ts": None})
    assert check_citation(world.git, cited, removed)["reason"] == "path_removed"
    forged = cited.model_copy(update={"blob_sha": "0" * 40})
    assert check_citation(world.git, forged, index.commit)["status"] == "invalid"


# -- generations ---------------------------------------------------------------------------------------------------


def test_incremental_and_clean_builds_are_identical(world: World, tmp_path: Path) -> None:
    world.build()
    commit = world.repo.commit("edit", {CALC: str(PRODUCT[CALC]) + "// end\n", "platform/docs/notes.md": None})
    world.build(commit)
    incremental = world.store.receipt(str(world.store.current()))
    assert incremental["built_from"] is not None
    clean = store.Store(tmp_path / "clean").build(world.git, world.bridge, commit, use_members=False)
    assert clean["built_from"] is None
    assert clean["logical_digest"] == incremental["logical_digest"]


def test_rebuilding_the_same_commit_keeps_one_generation(world: World) -> None:
    world.build()
    world.build()
    assert len(world.store.history()) == 1


@pytest.mark.parametrize("point", ["CATALOGUE.json", "receipt.json"])
def test_a_crash_while_publishing_keeps_the_old_index(
    world: World, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    world.build()
    first = world.store.current()
    commit = world.repo.commit("edit", {CALC: "export const cashRunway = 1;\n"})

    def crash(path: Path, data: bytes) -> None:
        if path.name == point:
            raise KeyboardInterrupt
        write_atomic(path, data)

    monkeypatch.setattr(store, "write_atomic", crash)
    with pytest.raises(KeyboardInterrupt):
        world.build(commit)
    monkeypatch.undo()
    assert world.store.current() == first
    assert world.open().symbols("cashRunway")[0].kind == "function"
    assert world.build(commit).symbols("cashRunway")[0].kind == "constant"  # and the next build recovers


def test_rollback_returns_to_the_previous_generation(world: World) -> None:
    old = world.commit
    world.build()
    world.build(world.repo.commit("edit", {CALC: "export const cashRunway = 1;\n"}))
    assert world.store.rollback().startswith(old)
    assert world.open().commit == old
    with pytest.raises(IndexStoreError, match="index_no_earlier_generation"):
        world.store.rollback()


def test_a_damaged_generation_is_refused_and_never_reused(world: World) -> None:
    world.build()
    name = str(world.store.current())
    file = world.store.generations / name / "index.sqlite"
    data = bytearray(file.read_bytes())
    data[len(data) // 2] ^= 1
    file.write_bytes(data)
    with pytest.raises(IndexStoreError, match="index_corrupt"):
        world.open()
    world.build()
    assert world.store.receipt(str(world.store.current()))["built_from"] is None


def test_a_stale_index_is_not_used_for_another_commit(world: World) -> None:
    world.build()
    newer = world.repo.commit("edit", {CALC: "export const cashRunway = 1;\n"})
    with pytest.raises(IndexStoreError, match="index_stale"):
        world.store.open(newer)


def test_a_second_writer_is_refused(world: World) -> None:
    world.build()
    with (world.store.root / "lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(IndexStoreError, match="index_busy"):
            world.build()


def test_old_generations_are_pruned(world: World) -> None:
    world.store.keep = 2
    for n in range(3):
        world.build(world.repo.commit(str(n), {"platform/n.ts": f"export const n = {n};\n"})).close()
    assert len(list(world.store.generations.iterdir())) == 2


# -- extraction ----------------------------------------------------------------------------------------------------


def test_markdown_sections_ignore_fenced_headings() -> None:
    text = "intro\n# One\n```\n# not a heading\n```\n## Two ##\nend\n"
    assert [(s.name, s.start, s.end) for s in extract.markdown_sections(text)] == [
        ("(preamble)", 1, 1),
        ("One", 2, 5),
        ("Two", 6, 7),
    ]


@pytest.mark.parametrize("scan", [extract.markdown_sections, extract.yaml_sections, extract.workflow_jobs])
def test_empty_documents_are_harmless(scan: Callable[[str], list[object]]) -> None:
    assert scan("") == []


def test_path_links_do_not_cut_extensions_or_read_urls() -> None:
    text = "`a/b.json` https://x.y/z/w.ts [t](c/d.md) (e/f.js) $OUT/g/h.py apps/[id]/page.tsx\n"
    assert {link.target for link in extract.path_links(text)} == {
        "a/b.json", "c/d.md", "e/f.js", "g/h.py", "apps/[id]/page.tsx",
    }  # fmt: skip


def test_route_parameters_compare_equal() -> None:
    link = extract.http_links("fetch(`/v1/runs/${run.id}/events`)")[0]
    assert extract.route_key(link.target) == extract.route_key("/v1/runs/:runId/events")


@pytest.mark.parametrize("text", ['fetch("/v1/runs/" + id)', "fetch(`/v1/runs/${id}`)", "`/v1/runs/${encode(id)}`"])
def test_a_joined_path_is_one_parameter(text: str) -> None:
    assert [link.target for link in extract.http_links(text)] == ["/v1/runs/:p"]


def test_a_stored_result_reaches_the_page_that_reads_it_back(world: World) -> None:
    route = '  app.get("/v1/runway/:id", async (c) => {\n    return c.json({});\n  });\n  return app;'
    api = str(PRODUCT[API]).replace("  return app;", route)
    page = 'export function Saved(id: string): unknown {\n  return fetch("/v1/runway/" + id);\n}\n'
    index = world.build(world.repo.commit("read back", {API: api, "platform/apps/web/src/saved.tsx": page}))
    assert users(index, f"{CALC}#cashRunway")[("platform/apps/web/src/saved.tsx", "Saved")] == "possible"


def test_overlay_without_an_ownership_file_says_so() -> None:
    overlay = Overlay(None)
    assert overlay.status == "ownership_file_missing"
    assert overlay.place("platform/a.ts").rule == "fallback:platform/"
    assert overlay.place("odd/a.ts").kind == "unclassified"


def test_credentials_are_withheld() -> None:
    assert all(withheld(p) for p in (".env", "a/.env.local", "deploy/key.pem", "cookies.txt", "x/heldout.json"))
    assert withheld("platform/environment.ts") is None


def test_question_terms_split_identifiers_and_drop_function_words() -> None:
    assert terms("Where is cashRunway calculated?") == ["cashrunway", "cash", "runway", "calculated"]


# -- unusual repositories ------------------------------------------------------------------------------------------


def test_hostile_file_names_are_data(world: World) -> None:
    odd = "platform/docs/'; DROP TABLE files; --\n$(id).md"
    index = world.build(world.repo.commit("odd", {odd: "# Quarantine zebra\n\nzebra text\n"}))
    assert index.db.execute("SELECT status FROM files WHERE path=?", (odd,)).fetchone() == ("ok",)
    assert [s.path for s in index.lexical("zebra quarantine")] == [odd]


def test_a_symlink_is_listed_and_never_followed(world: World) -> None:
    (world.repo.path / "platform/link.ts").symlink_to("/etc/passwd")
    index = world.build(world.repo.commit("link"))
    assert index.file("platform/link.ts")[3] == "not_indexed:mode"


def test_a_shallow_clone_gives_the_same_index(world: World, tmp_path: Path) -> None:
    world.build()
    commit = world.repo.commit("second", {"platform/n.ts": "export const n = 1;\n"})
    whole = world.build(commit).meta["digest"]
    world.repo.git("clone", "-q", "--depth=1", f"file://{world.repo.path}", str(tmp_path / "shallow"))
    git = Git(tmp_path / "shallow")
    assert git.is_shallow()
    other = store.Store(tmp_path / "other").build(git, world.bridge, commit, use_members=False)
    assert other["logical_digest"] == whole


def test_a_changed_migration_changes_the_table(world: World) -> None:
    before = world.build()
    assert json.loads(before.tables("portfolios")[0]["columns"]) == ["id", "owner"]
    sql = str(PRODUCT[MIGRATION]).replace('"owner" text NOT NULL', '"holder" text NOT NULL')
    after = world.build(world.repo.commit("schema", {MIGRATION: sql}))
    assert json.loads(after.tables("portfolios")[0]["columns"]) == ["holder", "id"]


def test_uncommitted_work_is_not_seen(world: World) -> None:
    world.repo.write({CALC: "export const changed = 1;\n"})
    assert world.build().symbols("cashRunway")[0].path == CALC

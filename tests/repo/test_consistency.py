"""An index fits together and fits its commit, and a catalogue is held against the product. integration: mock."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from repo.conftest import World, make_world
from repo.test_questions import product

from gefi_model.adapters.repo.consistency import consistency
from gefi_model.adapters.repo.financial import catalogue_table, compare_catalogue, implementations
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import Index, QueryError


@pytest.fixture
def index(world: World) -> Index:
    return world.build(world.repo.commit("one", product()))


def edited(index: Index, statement: str) -> Index:
    """The same index in memory with one row changed, as a faulty indexer could have written it."""
    copy = sqlite3.connect(":memory:")
    index.db.backup(copy)
    copy.row_factory = index.db.row_factory
    copy.execute(statement)
    return Index(index.git, copy)


def test_a_built_index_breaks_no_rule(world: World, index: Index) -> None:
    found = consistency(index)
    assert (found["consistent"], found["broken"]) == (True, {})
    # And again after an increment that moves and removes files.
    text = product()
    first = next(p for p in text if p.endswith(".ts"))
    later = world.build(world.repo.commit("two", {first: None, first.replace(".ts", "-moved.ts"): text[first]}))
    assert consistency(later)["consistent"] is True


@pytest.mark.parametrize(
    ("statement", "rule"),
    [
        ("UPDATE edges SET dst='gone.ts' WHERE id=(SELECT min(id) FROM edges WHERE dst IS NOT NULL)",
         "edge_to_unknown_file"),
        ("UPDATE edges SET src='gone.ts' WHERE id=1", "edge_from_unknown_file"),
        ("UPDATE edges SET line=99999 WHERE id=1", "edge_after_end_of_file"),
        ("UPDATE edges SET dst=NULL WHERE id=(SELECT min(id) FROM edges WHERE status='resolved')",
         "resolved_edge_without_target"),
        ("UPDATE edges SET symbol='x#gone@function' WHERE kind='call' AND status='resolved'", "call_to_unknown_symbol"),
        ("UPDATE symbols SET \"end\"=99999 WHERE id=1", "symbol_outside_its_file"),
        ("DELETE FROM units WHERE id=1", "unit_without_search_entry"),
        ("UPDATE files SET status='withheld:x' WHERE id=(SELECT min(file) FROM symbols)", "content_of_a_withheld_file"),
        ("UPDATE files SET blob='" + "0" * 40 + "' WHERE id=1", "file_of_another_revision"),
        ("DELETE FROM files WHERE id=(SELECT max(id) FROM files)", "file_missing_from_index"),
    ],
)  # fmt: skip
def test_each_defect_is_named(index: Index, statement: str, rule: str) -> None:
    found = consistency(edited(index, statement))
    assert found["consistent"] is False
    assert found["broken"][rule]["rows"] >= 1


def codes(found: dict[str, Any]) -> list[tuple[str, str]]:
    return [(f["code"], f["model"]) for f in found["findings"]]


def test_a_catalogue_is_held_against_the_product(index: Index) -> None:
    graph = implementations(index)
    own = catalogue_table(graph)
    assert compare_catalogue(graph, own)["agrees"] is True
    head, first, *rest = own
    changed = [
        head,
        [*first[:5], "Another title", first[6]],
        *rest[1:],
        ["GF-X1", "extension", "GF-M99", "", "d", "An extension", "proposed"],
        ["GF-M77", "original", "", "", "d", "Not in the product", "active"],
    ]
    found = compare_catalogue(graph, changed, {"original": len(own) - 1, "extension": 140, "proposal": 168})
    assert ("title_differs", first[0]) in codes(found)
    assert ("parent_unknown", "GF-X1") in codes(found)
    assert ("not_defined_in_product", "GF-M77") in codes(found)
    assert [c["short"] for c in found["stated"] if c["kind"] != "original"] == [139, 168]
    if rest:
        assert ("missing_from_other", rest[0][0]) in codes(found)
    # A count that a document states adds no model.
    assert found["other"] == len({r[0] for r in changed[1:]})
    with pytest.raises(QueryError, match="catalogue_malformed"):
        compare_catalogue(graph, [["id"]])


def test_a_call_through_an_index_file_leads_to_the_definition(tmp_path: Path) -> None:
    """The code walk used to stop at `index.ts`, because the function is not defined there."""
    world = make_world(tmp_path, "real")
    folder = "platform/packages/tools/src/"
    files: dict[str, str | bytes | None] = {
        folder + "round.ts": "export function roundHalf(x: number): number {\n  return Math.round(x);\n}\n",
        folder + "index.ts": 'export { roundHalf } from "./round";\n',
        folder + "price.ts": 'import { roundHalf } from "./index";\n\nexport function price(x: number): number {\n'
        "  return roundHalf(x);\n}\n",
    }
    index = world.build(world.repo.commit("tools", files))
    row = index.db.execute("SELECT dst,detail FROM edges WHERE kind='call' AND status='resolved' AND src=?",
                           (folder + "price.ts",)).fetchone()  # fmt: skip
    assert tuple(row) == (folder + "round.ts", f"through {folder}index.ts")
    reached = {(f["path"], f["symbol"]) for f in Links(index).functions(folder + "price.ts", "price")}
    assert (folder + "round.ts", "roundHalf") in reached
    assert consistency(index)["consistent"] is True

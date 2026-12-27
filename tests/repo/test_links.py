"""Uses under other names: aliases, packages, namespaces, dynamic loading and other languages. integration: mock"""

from __future__ import annotations

import pytest
from repo.conftest import World, make_world
from repo.hard_cases import (
    CURVE,
    FEE,
    HARD,
    NOT_USES,
    PRICE,
    SCHEMA,
    SECOND,
    SECOND_NOT_USES,
    SECOND_USES,
    USES,
)  # fmt: skip
from repo.support import needs_gefi

from gefi_model.adapters.repo.changes import check_citation
from gefi_model.adapters.repo.consistency import consistency
from gefi_model.adapters.repo.extract import literal_links, module_links, modules, resolve_module
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import Index


@pytest.fixture(scope="module")
def hard(tmp_path_factory: pytest.TempPathFactory) -> Index:
    world = make_world(tmp_path_factory.mktemp("hard"), "real")
    return world.build(world.repo.commit("hard", {**HARD, **SECOND}))


def _linked(index: Index, target: str, path: str, symbol: str | None) -> bool:
    return any(
        x["path"] == path and symbol in (None, x["symbol"]) and x["certainty"] != "possible"
        for x in index.impact(target, depth=8).affected
    )


@needs_gefi
def test_every_use_is_found_and_no_other_place_is_called_one(hard: Index) -> None:
    assert [c for c in (*USES, *SECOND_USES) if not _linked(hard, *c)] == []
    assert [c for c in (*NOT_USES, *SECOND_NOT_USES) if _linked(hard, *c)] == []
    assert consistency(hard)["consistent"]


@needs_gefi
def test_a_link_through_text_is_never_called_proven(hard: Index) -> None:
    for target, path in (
        (f"{CURVE}#forward", "engine/worker.py"),
        (SCHEMA, "engine/worker.py"),
        (f"{PRICE}#price", "lazy.ts"),
    ):
        (use,) = {x["certainty"] for x in hard.impact(target, depth=8).affected if x["path"].endswith(path)} - {
            "possible"
        }
        assert use == "likely"


@needs_gefi
def test_the_tests_of_a_function_are_found_behind_its_other_names(hard: Index) -> None:
    links = Links(hard)
    assert [t["path"] for t in links.tests(PRICE, "price")] == ["platform/packages/calc/src/quote.test.ts"]
    assert [t["path"] for t in links.tests(CURVE, "discount")] == ["platform/services/engine/tests/test_factor.py"]
    assert links.tests(FEE, "rebate") == []


def test_names_in_text_become_links_only_when_one_file_fits(world: World) -> None:
    files = {
        "a/tools/run.py": "x = 1\n", "b/tools/run.py": "x = 1\n", "a/only.py": "x = 1\n",
        "a/start.py": 'import importlib\n\nimportlib.import_module("tools.run")\nimportlib.import_module("only")\n'
        'importlib.import_module("numpy.linalg")\nNAME = "a/absent.json"\n',
    }  # fmt: skip
    index = world.build(world.repo.commit("names", dict(files)))
    rows = index.db.execute("SELECT kind,status,dst FROM edges WHERE src='a/start.py' AND kind LIKE '%-ref'").fetchall()
    assert rows == [("module-ref", "lexical", "a/only.py")]


def test_reading_names_from_text() -> None:
    text = (
        'run(["python", "-m", "pkg.job"])\nos.system("python3 -u -m pkg.other")\nopen("conf/rules.json")\n"no/ending"\n'
    )
    assert [(x.line, x.target) for x in module_links(text)] == [(1, "pkg.job"), (2, "pkg.other")]
    assert [(x.line, x.target) for x in literal_links(text)] == [(3, "conf/rules.json")]
    known = modules(["x/pkg/job.py", "x/pkg/__init__.py", "x/tool/__main__.py", "x/tool/__init__.py", "y/z.py"])
    assert resolve_module("pkg.job", known) == "x/pkg/job.py"
    assert resolve_module("tool", known) == "x/tool/__main__.py"
    assert resolve_module("ob", known) is None


def test_a_citation_follows_a_file_that_was_renamed_and_edited(world: World) -> None:
    body = "".join(f"export const row{n} = {n};\n" for n in range(40))
    first = world.repo.commit("one", {"platform/packages/calc/src/table.ts": body})
    cited = world.build(first).cite("platform/packages/calc/src/table.ts", 10, 12).reference.locator
    new = "platform/packages/calc/src/rows.ts"
    second = world.repo.commit("two", {"platform/packages/calc/src/table.ts": None, new: "// moved\n" + body})
    found = check_citation(world.git, cited, second)  # type: ignore[arg-type]
    assert found == {"status": "moved", "path": new, "line_start": 11, "line_end": 13}
    # The same lines in two new files prove nothing.
    third = world.repo.commit("three", {"platform/packages/calc/src/copy.ts": "// copy\n" + body})
    assert check_citation(world.git, cited, third)["status"] == "stale"  # type: ignore[arg-type]

"""An index built on an earlier one is the index that a clean build gives, and only what changed is read (#185)."""

from __future__ import annotations

import random
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from repo.bench_index import measure
from repo.conftest import World, make_world
from repo.product import CALC, PRODUCT
from repo.support import Repo

from gefi_model.adapters.repo import build as module
from gefi_model.adapters.repo import extract
from gefi_model.adapters.repo import store as store_module
from gefi_model.adapters.repo.build import LOGICAL, SCHEMA
from gefi_model.adapters.repo.consistency import consistency
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.adapters.repo.overlay import OWNERSHIP
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.store import Store
from gefi_model.retrieval.search import Retriever

NOW = datetime(2026, 12, 28, tzinfo=UTC)
WORD = "quokkaledger"
QUESTIONS = (
    "runway", "cash burn portfolio", "which function computes the cash runway", "import portfolio notes", "round money",
    "platform job queue", "total values", "test runway page", "export const", WORD,
)  # fmt: skip
Files = dict[str, str | bytes | None]


def _made(world: World, store: Store, **options: Any) -> tuple[dict[str, Any], Index]:
    commit = world.git.commit(world.repo.git("rev-parse", "HEAD"))
    made = store.build(world.git, world.bridge, commit, use_members=False, **options)
    return made, Index(world.git, store.open(commit)[0])


def _everything(index: Index) -> list[Any]:
    """All rows without their numbers, what a search finds with its score, and the citation of each place."""
    rows = [index.db.execute(statement).fetchall() for statement in LOGICAL]
    found: list[Any] = []
    for question in QUESTIONS:
        spans = index.lexical(question, 50)
        found.append([(s, index.cite(s.path, s.start, s.end, at=NOW).reference) for s in spans])
        answer = Retriever(index).find(question)
        found.append([(answer.status, answer.detail, answer.spans)])
    return [*rows, *found]


def _same_as_clean(world: World, folder: Path) -> dict[str, Any]:
    """Builds the newest commit both ways and compares them. Returns the work of the incremental build."""
    made, index = _made(world, world.store)
    clean, other = _made(world, Store(folder / str(world.repo.tick)))
    assert clean["work"]["reuse"] == "no_previous"
    assert made["logical_digest"] == clean["logical_digest"]
    assert _everything(index) == _everything(other)
    assert consistency(index)["consistent"], consistency(index)["broken"]
    index.close()
    other.close()
    work: dict[str, Any] = made["work"]
    return work


RUNWAY = str(PRODUCT[CALC])
MOVED = "platform/packages/calc/src/moved.ts"
OWNERS = str(PRODUCT[OWNERSHIP])
CHANGES: dict[str, tuple[Files, dict[str, int], int]] = {
    # name: (files, why rows were not kept, contents taken apart)
    "nothing": ({}, {}, 0),
    "one file edited": ({CALC: RUNWAY + "// end\n"}, {"bytes": 1}, 1),
    "an import modified": (
        {"platform/packages/db/src/missing.ts": 'import { round } from "../../calc/src/money.js";\nround(1);\n'},
        {"bytes": 1}, 1,
    ),
    "a file renamed": ({CALC: None, MOVED: RUNWAY}, {"added": 1, "removed": 1}, 0),
    "a file copied": ({MOVED: RUNWAY}, {"added": 1}, 0),
    "a file removed": ({"platform/docs/notes.md": None}, {"removed": 1}, 0),
    "ownership changed": ({OWNERSHIP: OWNERS.replace("retain,", "retire-shell,")}, {}, 0),
    "ownership removed": ({OWNERSHIP: None}, {}, 0),
    "the target of links removed": ({"platform/docs/architecture/ADR-0002-queue.md": None}, {"removed": 1}, 0),
    "a decision accepted": (
        {"platform/docs/architecture/ADR-0009-x.md": "# ADR-0009: x\n\nStatus: accepted\n\nSee ADR-0001.\n"},
        {"added": 1}, 1,
    ),
    "another language for the same bytes": (
        {"platform/docs/notes.md": None, "platform/docs/notes.yaml": PRODUCT["platform/docs/notes.md"]},
        {"added": 1, "removed": 1}, 1,
    ),
    "files that hold nothing": ({"platform/empty.md": "", "platform/docs/blank.md": "\n\n"}, {"added": 2}, 2),
}  # fmt: skip


@pytest.mark.parametrize("name", CHANGES)
def test_a_change_gives_the_index_of_a_clean_build_and_costs_only_itself(
    world: World, tmp_path: Path, name: str
) -> None:
    files, why, parsed = CHANGES[name]
    world.build().close()
    world.repo.commit(name, files)
    work = _same_as_clean(world, tmp_path)
    assert work["reuse"] == "yes"
    expected = {**dict.fromkeys(("added", "removed", "bytes", "symbols", "eligibility"), 0), **why}
    if name.startswith("ownership"):  # The file itself is a CSV, whose text is not indexed.
        expected["bytes" if files[OWNERSHIP] else "removed"] = 1
    assert (work["why"], work["contents_taken_apart"]) == (expected, parsed)
    assert work["files_read_into_search"] <= 2
    # What leaves the search is read once more, because its words have to be named.
    assert work["blobs_read"] <= work["files_read_into_search"] + work["files_removed_from_search"]


def test_what_becomes_withheld_leaves_the_file_too(world: World, tmp_path: Path) -> None:
    """The word is in no table, in no search entry and nowhere in the bytes of the new database."""
    plain, sealed = "platform/docs/answers.md", "platform/docs/holdout-answers.md"
    text = f"# Answers\n\nThe {WORD} says 42. See platform/{WORD}/x.md and ADR-0001.\n"
    world.repo.commit("open", {plain: text})
    made, index = _made(world, world.store)
    assert [s.path for s in index.lexical(WORD)] == [plain]
    index.close()
    before = world.store.generations / made["generation"] / "index.sqlite"
    assert WORD[:8].encode() in before.read_bytes()
    world.repo.commit("sealed", {plain: None, sealed: text})
    work = _same_as_clean(world, tmp_path)
    assert (work["reuse"], work["blobs_read"], work["files_removed_from_search"]) == ("yes", 1, 1)
    file = world.store.generations / str(world.store.current()) / "index.sqlite"
    assert WORD[:8].encode() not in file.read_bytes()
    db = sqlite3.connect(file)
    assert db.execute("SELECT status FROM files WHERE path=?", (sealed,)).fetchone()[0].startswith("withheld:")
    db.close()


def test_files_that_are_no_text_or_too_large(world: World, tmp_path: Path) -> None:
    large = "# Large\n\n" + "word " * (extract.MAX_TEXT // 5) + "\n"
    world.repo.commit("odd", {"platform/a.md": b"\xff\xfe\x00", "platform/b.md": large, "platform/c.md": "# c\n"})
    _made(world, world.store)[1].close()
    world.repo.commit("next", {"platform/c.md": "# d\n", "platform/e.md": large, "platform/f.md": b"\xff\xfe\x00"})
    _same_as_clean(world, tmp_path)
    world.repo.commit("small", {"platform/b.md": "# Small now\n", "platform/a.md": "# Text now\n"})
    work = _same_as_clean(world, tmp_path)
    assert work["contents_taken_apart"] == 2
    index = Index(world.git, world.store.open()[0])
    assert index.file("platform/e.md")[3] == "skipped:too_large"
    assert index.file("platform/f.md")[3] == "skipped:not_text"
    index.close()


def test_a_parser_that_finds_other_symbols_changes_only_those_files(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.build().close()
    real = world.bridge.call

    def other(*args: Any, **options: Any) -> dict[str, Any]:
        answer: dict[str, Any] = real(*args, **options)
        for record in answer["index"]["files"]:
            if record["path"] == "platform/packages/calc/src/money.ts":
                record["symbols"][0]["endLine"] = record["symbols"][0]["startLine"]
        return answer

    monkeypatch.setattr(world.bridge, "call", other)
    world.repo.commit("same files", {})
    work = _same_as_clean(world, tmp_path)
    assert (work["why"]["symbols"], work["files_read_into_search"], work["contents_taken_apart"]) == (1, 1, 0)


def test_other_rules_reuse_nothing(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A changed line in the code that reads, hides or places files is another set of rules."""
    world.build().close()
    kept = module.rules("off")
    for name in ("extract", "members", "overlay", "reconcile"):
        part = getattr(module, name)
        copy = tmp_path / f"{name}.py"
        copy.write_bytes(Path(str(part.__file__)).read_bytes() + b"\n# changed\n")
        with monkeypatch.context() as patched:
            patched.setattr(part, "__file__", str(copy))
            module.rules.cache_clear()
            assert module.rules("off") != kept
    module.rules.cache_clear()
    assert module.rules("off") == kept != module.rules("not_installed")

    monkeypatch.setattr(module, "rules", lambda _: "0" * 64)
    monkeypatch.setattr("gefi_model.adapters.repo.store.rules", lambda _: "0" * 64)
    made, index = _made(world, world.store)  # Even the same commit is built again.
    assert (made["work"]["reuse"], made["work"]["files_kept"]) == ("rules_changed", 0)
    index.close()


def test_the_same_commit_is_not_built_twice(world: World) -> None:
    made, index = _made(world, world.store)
    state, calls = world.store.catalogue(), []
    world.bridge.call, real = lambda *a, **k: calls.append(a), world.bridge.call
    again, other = _made(world, world.store)
    assert (again["work"], calls) == ({"reuse": "same_commit"}, [])
    assert (again["generation"], world.store.catalogue()) == (made["generation"], state)
    world.bridge.call = real
    asked, third = _made(world, world.store, incremental=False)
    assert asked["work"]["reuse"] == "no_previous"
    assert asked["generation"] == made["generation"]
    for one in (index, other, third):
        one.close()


def test_twenty_random_steps_end_where_one_clean_build_does(world: World, tmp_path: Path) -> None:
    """Edits, copies, renames and removals in a row, each built on the one before."""
    world.build().close()
    dice = random.Random(185)  # noqa: S311 - a repeatable choice, no secret
    files = {p: t for p, t in PRODUCT.items() if p.startswith("platform/docs/") and p.endswith(".md")}
    sizes = []
    for step in range(20):
        path = dice.choice(sorted(files))
        text, change = str(files[path]), dice.choice(["edit", "copy", "rename", "remove"])
        new = f"platform/docs/step-{step}.md"
        made: Files = {}
        if change == "edit":
            made = {path: text + f"\nstep {step} portfolio\n"}
        elif change == "copy":
            made = {new: text}
        elif change == "rename" or len(files) > 3:
            made = {path: None, **({new: text} if change == "rename" else {})}
        world.repo.commit(f"{change} {step}", made)
        for name, value in made.items():
            if value is None:
                del files[name]
            else:
                files[name] = str(value)
        done, index = _made(world, world.store)
        index.close()
        if step not in (6, 13, 19):
            sizes.append((world.store.generations / done["generation"] / "index.sqlite").stat().st_size)
            continue
        world_commit, clean = _made(world, Store(tmp_path / f"clean{step}"))
        assert world_commit["logical_digest"] == done["logical_digest"]
        other = Index(world.git, world.store.open()[0])
        assert _everything(other) == _everything(clean)
        clean.close()
        other.close()
    assert max(sizes) <= 1.5 * sizes[0]  # What is thrown away does not pile up.


def test_equal_scores_at_the_cut_do_not_depend_on_row_numbers(tmp_path: Path) -> None:
    """900 files of the same words, entered in two orders. A search looks at 400, and the same places come back."""
    repo = Repo(tmp_path / "repo")
    commit = repo.commit("x", {"a.md": "# a\n"})
    answers = []
    for name, step in (("one", 1), ("two", -1)):
        db = sqlite3.connect(tmp_path / name)
        db.executescript(SCHEMA)
        db.execute("INSERT INTO meta VALUES('commit',?)", (commit,))
        for number in range(900)[::step]:
            path = f"platform/f{number:03}.md"
            row = db.execute("INSERT INTO files(path,blob,class,test) VALUES(?,?,'canonical',0)", (path, "b" * 40))
            unit = db.execute(
                "INSERT INTO units(file,kind,name,start,\"end\") VALUES(?,'text','x',1,1)", (row.lastrowid,)
            )
            db.execute(
                "INSERT INTO terms(rowid,name,path,body) VALUES(?,'x','same','ledger balance')", (unit.lastrowid,)
            )
        answers.append(Index(Git(repo.path), db).lexical("ledger balance", 5))
    assert answers[0] == answers[1]
    assert [s.path for s in answers[0]] == [f"platform/f00{n}.md" for n in range(5)]


def test_a_damaged_source_is_not_built_on(world: World, tmp_path: Path) -> None:
    made, index = _made(world, world.store)
    index.close()
    file = world.store.generations / made["generation"] / "index.sqlite"
    shutil.copy(file, tmp_path / "copy")
    db = sqlite3.connect(file)
    db.execute('UPDATE facts SET body=\'{"lines": 9, "adr": []}\'')
    db.commit()
    db.close()
    world.repo.commit("next", {CALC: RUNWAY + "// end\n"})
    work = _same_as_clean(world, tmp_path / "clean")
    assert work["reuse"] == "no_previous"


def test_without_the_earlier_text_everything_is_read_again(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone may no longer have the blob that a removed file had. A guess would leave its words in the search."""
    world.build().close()
    world.repo.commit("next", {CALC: RUNWAY + "// end\n"})
    old, real = world.git.ls_tree(world.commit)[CALC][1], world.git.blobs

    def without(oids: Any) -> dict[str, bytes]:
        wanted = list(oids)
        if old in wanted:
            raise GitError("blob_unavailable", old)
        return real(wanted)

    monkeypatch.setattr(world.git, "blobs", without)
    work = _same_as_clean(world, tmp_path)
    assert (work["reuse"], work["files_kept"]) == ("earlier_text_missing", 0)


def test_the_benchmark_counts_what_it_says(tmp_path: Path) -> None:
    """The counts are exact, so they are checked here. Times are not."""
    rows = {row["change"]: row for row in measure(60, 1, tmp_path)}
    assert rows["start"]["blobs_read"] == 59
    assert {name: row["blobs_read"] for name, row in rows.items() if name != "start"} == {
        "same_commit": 0, "same": 1, "edit": 3, "rename": 3, "remove": 2, "owner": 1,
    }  # fmt: skip
    assert all(row["same_as_clean"] for name, row in rows.items() if name != "start")


def test_changed_parser_cannot_inherit_upstream_records(tmp_path: Path) -> None:
    world = make_world(tmp_path, "double")
    _made(world, world.store)[1].close()
    world.bridge.identity = "updated-parser"
    world.repo.commit("same tree", {})
    work = _same_as_clean(world, tmp_path)
    assert world.bridge.previous == [None, None, None]
    assert work["files_read_into_search"] == 0  # The fresh parser found identical symbols.


def test_same_commit_checks_the_published_files_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path, "double")
    _made(world, world.store)[1].close()
    calls = []
    sha256 = store_module._sha256

    def counted(path: str | Path, folder: int | None = None) -> str:
        calls.append(str(path))
        return sha256(path, folder)

    monkeypatch.setattr(store_module, "_sha256", counted)
    made = world.store.build(world.git, world.bridge, world.commit, use_members=False)
    assert made["work"]["reuse"] == "same_commit"
    assert calls == list(store_module.FILES)
    assert made["records"]["total"] == made["records_total"]


def test_withheld_code_never_reaches_the_saved_upstream_index(tmp_path: Path) -> None:
    world = make_world(tmp_path, "double")
    path = "platform/packages/calc/src/holdOut-[abc].ts"
    marker = "sensitiveFixtureMarker"
    world.repo.commit("synthetic withheld source", {path: f"export function {marker}() {{ return 1; }}\n"})
    made, index = _made(world, world.store)
    assert index.file(path)[3].startswith("withheld:")
    index.close()
    root = world.store.generations / made["generation"]
    assert marker.encode() not in (root / "upstream.json").read_bytes()
    assert marker.encode() not in (root / "index.sqlite").read_bytes()


def test_upstream_record_must_name_the_committed_blob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path, "double")
    _made(world, world.store)[1].close()
    original, parse = world.store.current(), world.bridge.call

    def bad(*args: Any, **kwargs: Any) -> dict[str, Any]:
        answer: dict[str, Any] = parse(*args, **kwargs)
        next(record for record in answer["index"]["files"] if record["path"] == CALC)["blob"] = "0" * 40
        return answer

    monkeypatch.setattr(world.bridge, "call", bad)
    with pytest.raises(GitError, match="index_record_mismatch"):
        _made(world, world.store, incremental=False)
    assert world.store.current() == original


def test_many_paths_with_one_blob_share_one_read(tmp_path: Path) -> None:
    world = make_world(tmp_path, "double")
    files: Files = {f"platform/notes/{n}.md": "# Same note\n\nledger terms\n" for n in range(510)}
    world.repo.commit("copies", files)
    git_blobs = world.git.blobs
    counts: list[str] = []

    def counted(oids: Any) -> dict[str, bytes]:
        data = git_blobs(oids)
        counts.extend(data)
        return data

    world.git.blobs = counted  # type: ignore[method-assign]
    made, index = _made(world, world.store)
    blob = index.file(next(iter(files)))[1]
    assert counts.count(blob) == 1
    assert made["work"]["files_read_into_search"] >= len(files)
    assert index.db.execute("SELECT COUNT(*) FROM files WHERE blob=?", (blob,)).fetchone() == (len(files),)
    index.close()


def test_incremental_build_keeps_content_indexes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path, "double")
    _made(world, world.store)[1].close()
    world.repo.commit("one change", {CALC: "export function total() { return 7; }\n"})
    original = module.Builder._start
    statements: list[str] = []

    def recorded(builder: module.Builder, target: Path, previous: Path | None) -> tuple[sqlite3.Connection, str]:
        db, why = original(builder, target, previous)
        if why == "yes":
            db.set_trace_callback(statements.append)
        return db, why

    monkeypatch.setattr(module.Builder, "_start", recorded)
    work = _same_as_clean(world, tmp_path)
    assert work["reuse"] == "yes"
    assert any("DROP INDEX IF EXISTS edges_src" in sql for sql in statements)
    assert not any(
        name in sql and ("DROP INDEX" in sql or "CREATE INDEX" in sql)
        for sql in statements
        for name in ("symbols_file", "symbols_name", "symbols_uid", "units_file")
    )

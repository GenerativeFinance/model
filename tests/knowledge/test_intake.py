"""Exports of the registers before anyone reads them (issues #4, #8, #35). Every row is invented."""

from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from knowledge.test_catalogue import cells, synthetic
from knowledge_support import refuses
from pydantic import ValidationError

from gefi_model.canonical import sha256_hex
from gefi_model.config import Settings
from gefi_model.knowledge.catalogue import COLUMNS, KINDS
from gefi_model.knowledge.cli import COMMANDS
from gefi_model.knowledge.intake import RegisterFile, check_package, public
from gefi_model.knowledge.register import RESOURCE_COLUMNS

KEY, NOW = b"k" * 32, "2026-12-27T00:00:00Z"


def table(columns: tuple[str, ...], *rows: list[str]) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows([list(columns), *rows])
    return out.getvalue().encode()


def resource(number: int, **over: str) -> list[str]:
    values = {"Agent": "a", "Wave": "1", "Source file": "f", "Entry ID": str(number), "Resource": "Invented", **over}
    return [values.get(name, "") for name in RESOURCE_COLUMNS]


def stated(raw: bytes, count: int, **over: Any) -> RegisterFile:
    fields: dict[str, Any] = {
        "source_id": "register-a", "title": "Synthetic register", "revision": "rev-7", "domain": "financial_research",
        "modified_at": "2026-12-14T00:00:00Z", "exported_at": "2026-12-20T00:00:00Z", "exported_by": "writer",
        "owner": "research-lead", "shape": "resources", "sha256": sha256_hex(raw), "rows": count, "complete": True,
        **over,
    }  # fmt: skip
    return RegisterFile.model_validate(fields)


def check(item: RegisterFile, raw: bytes | None, **over: Any) -> dict[str, Any]:
    files = {} if raw is None else {item.source_id: raw}
    return check_package([item], files, key=KEY, now=over.pop("now", NOW), **over)


GOOD = table(RESOURCE_COLUMNS, resource(1), resource(2))
LISTED = table(COLUMNS, *synthetic())
CATALOGUE: dict[str, Any] = {"shape": "catalogue", "authority": "research_register", "covers": KINDS}


def test_a_whole_package_is_ready_for_people_and_admits_nothing() -> None:
    found = check(stated(GOOD, 2), GOOD)
    assert (found["ready_for_review"], found["admitted"], found["absent"]) == (True, False, [])
    assert found["registers"]["register-a"]["system"] == "research"
    assert found["definitions"]["kinds"]["proposal"]["state"] == "unavailable"
    text = json.dumps(public(found))
    assert not [w for w in ("register-a", "rev-7", "Invented", "a:1:f:1") if w in text]


@pytest.mark.parametrize(
    ("raw", "over", "problem"),
    [
        (None, {}, "file_absent"),
        (GOOD + b"\n", {"sha256": sha256_hex(GOOD)}, "content_differs_from_statement"),
        (GOOD, {"rows": 3}, "row_count_differs"),
        (GOOD, {"revision": "latest"}, "revision_ambiguous"),
        (GOOD, {"complete": False}, "not_complete"),
        (GOOD, {"exported_at": "2027-01-01T00:00:00Z"}, "exported_in_the_future"),
        (GOOD, {"shape": "evidence"}, "register_header_mismatch"),
        (GOOD, {"domain": "model_evaluation"}, "belongs_to_the_custodian"),
        (b"\xff", {"sha256": sha256_hex(b"\xff")}, "table_unreadable"),
    ],
)
def test_each_problem_has_a_reason(raw: bytes | None, over: dict[str, Any], problem: str) -> None:
    found = check(stated(GOOD, 2, **over), raw)
    assert problem in found["registers"]["register-a"]["problems"]
    assert not found["ready_for_review"]


def test_rows_that_were_set_aside_keep_a_package_waiting() -> None:
    raw = table(RESOURCE_COLUMNS, resource(1), resource(2, Resource="=1+1"))
    found = check(stated(raw, 2), raw)
    assert found["registers"]["register-a"]["staged"] == {"formula_cell": 1}
    assert not found["ready_for_review"]


@pytest.mark.parametrize(
    "pair",
    [
        ({"Agent": "team a"}, {"Agent": "team_a"}),
        ({"Agent": "a:1", "Wave": "f"}, {"Agent": "a", "Wave": "1:f"}),
        ({"Wave": ""}, {"Wave": "-"}),
    ],
)
def test_two_names_that_become_one_are_set_aside(pair: tuple[dict[str, str], dict[str, str]]) -> None:
    raw = table(RESOURCE_COLUMNS, resource(1, **pair[0]), resource(1, **pair[1]), resource(2))
    found = check(stated(raw, 3), raw)["registers"]["register-a"]
    assert (found["staged"], len(found["entries"]), found["problems"]) == ({"ambiguous_identity": 2}, 1, [])


def test_one_file_is_not_two_registers() -> None:
    listed = [stated(GOOD, 2, source_id=name) for name in ("register-a", "register-b")]
    found = check_package(listed, {i.source_id: GOOD for i in listed}, key=KEY, now=NOW)
    assert [r["problems"] for r in found["registers"].values()] == [["same_content_as_another"]] * 2
    assert not found["ready_for_review"]


def test_a_register_that_did_not_come_is_absent_and_not_empty() -> None:
    found = check(stated(GOOD, 2), GOOD, expected=["register-a", "register-b"])
    assert (found["absent"], found["ready_for_review"]) == (["register-b"], False)
    assert public(found)["absent"] == 1
    later = check_package([], {}, key=KEY, now=NOW, previous=check(stated(GOOD, 2), GOOD))
    assert later["absent"] == ["register-a"]


def test_a_new_revision_shows_what_changed() -> None:
    first = check(stated(GOOD, 2), GOOD)
    raw = table(RESOURCE_COLUMNS, resource(2, Resource="Another"), resource(3))
    second = check(stated(raw, 2, revision="rev-8", modified_at="2026-12-15T00:00:00Z"), raw, previous=first)
    assert second["registers"]["register-a"]["since_previous"] == {"added": 1, "gone": 1, "changed": 1}
    assert second["ready_for_review"]
    same = check(stated(raw, 2), raw, previous=first)["registers"]["register-a"]
    assert same["problems"] == ["same_revision_other_content"]
    old = check(stated(GOOD, 2, modified_at="2026-12-01T00:00:00Z"), GOOD, previous=first)["registers"]["register-a"]
    assert old["problems"] == ["older_than_previous"]


def test_the_claimed_numbers_need_a_complete_register() -> None:
    whole = check(stated(LISTED, 400, **CATALOGUE), LISTED)["definitions"]
    assert {k["state"] for k in whole["kinds"].values()} == {"agrees"}
    # The numbers agree, but only the product decides which IDs exist.
    assert not whole["established"]
    assert whole["objections"]["not_in_product_export"] == 400
    fewer = table(COLUMNS, *synthetic()[:-1])
    found = check(stated(fewer, 399, **CATALOGUE), fewer)["definitions"]
    assert found["kinds"]["extension"] == {"claimed": 140, "found": 139, "difference": -1, "state": "drift"}
    assert not found["established"]
    broken = check(stated(LISTED, 400, **{**CATALOGUE, "complete": False}), LISTED)["definitions"]
    assert broken["kinds"]["original"]["found"] is None


def test_two_registers_that_disagree_are_reported() -> None:
    raws = [table(COLUMNS, cells("SYN-1", version=v)) for v in ("v1", "v2")]
    listed = [
        stated(raw, 1, **{**CATALOGUE, "source_id": f"register-{n}", "covers": ("original",)})
        for n, raw in enumerate(raws)
    ]
    found = check_package(listed, {i.source_id: r for i, r in zip(listed, raws, strict=True)}, key=KEY, now=NOW)
    assert found["definitions"]["in_several_registers"] == 1
    assert found["definitions"]["objections"]


def test_statements_that_contradict_themselves_are_refused() -> None:
    for wrong in ({"authority": "research_register"}, {"shape": "catalogue"}, {"exported_at": "2026-12-01T00:00:00Z"}):
        with pytest.raises(ValidationError):
            stated(GOOD, 2, **wrong)
    refuses("register_repeated", check_package, [stated(GOOD, 2)] * 2, {}, key=KEY, now=NOW)
    refuses("key_too_short", check_package, [], {}, key=b"short", now=NOW)


def test_the_command_keeps_the_last_good_package(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    command = next(c for c in COMMANDS if c.name == "register-intake")
    folder, settings = tmp_path / "package", Settings(state_dir=tmp_path / "state")
    folder.mkdir()

    def run(raw: bytes, **over: Any) -> tuple[int, dict[str, Any]]:
        item = {**stated(raw, 2, **over).model_dump(mode="json"), "file": "a.csv"}
        (folder / "a.csv").write_bytes(raw)
        (folder / "package.json").write_text(json.dumps({"expected": ["register-a"], "registers": [item]}))
        code = command.run(argparse.Namespace(package=folder), settings)
        return code, json.loads(capsys.readouterr().out)

    assert run(GOOD)[0] == 0
    kept = (tmp_path / "state/library/intake.json").read_bytes()
    (folder / ".DS_Store").touch()
    assert run(GOOD)[0] == 0
    (folder / "b.csv").touch()
    code, shown = run(GOOD)
    assert (code, shown["unlisted_files"]) == (1, 1)
    (folder / "b.csv").unlink()
    raw = table(RESOURCE_COLUMNS, resource(1), resource(3))
    code, shown = run(raw)
    assert (code, shown["registers"][0]["problems"]) == (1, ["same_revision_other_content"])
    assert (tmp_path / "state/library/intake.json").read_bytes() == kept
    code, shown = run(raw, revision="rev-8")
    assert (code, shown["registers"][0]["since_previous"]) == (0, {"added": 1, "changed": 0, "gone": 1})
    assert (tmp_path / "state/library/intake.key").stat().st_mode & 0o777 == 0o600
    (folder / "package.json").write_text('{"expected": [], "registers": [{"file": "../a.csv"}]}')
    refuses("package_malformed", command.run, argparse.Namespace(package=folder), settings)
    (tmp_path / ".git").mkdir()
    refuses("state_inside_git_worktree", command.run, argparse.Namespace(package=folder), settings)

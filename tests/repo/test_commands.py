"""The Session 2 commands, end to end through the CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from repo.conftest import World, make_world
from repo.product import CALC, LEGACY

from gefi_model.cli import main


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    world: World = make_world(tmp_path / "state", "double")
    monkeypatch.setenv("GEFI_MODEL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GEFI_MODEL_PRODUCT_REPO", str(world.repo.path))

    def run(*argv: str) -> tuple[int, Any]:
        code = main(list(argv))
        out = capsys.readouterr()
        return code, json.loads(out.out) if out.out.startswith("{") else out.out or out.err

    run.world = world  # type: ignore[attr-defined]
    return run


def test_locate_names_the_replacement_of_a_legacy_place(cli: Any) -> None:
    cli.world.build()
    code, found = cli("locate", "cashRunway")
    places = {p["path"]: p for p in found["places"]}
    assert code == 0
    assert found["match"] == "symbol"
    assert found["places"][0]["path"] == CALC
    assert places[LEGACY]["class"] == "legacy"
    assert places[LEGACY]["authority"] == "platform/packages/calc"
    assert cli("locate", "zzqy")[0] == 1


def test_impact_hides_only_what_it_counts(cli: Any) -> None:
    cli.world.build()
    whole, sure = (
        cli("impact", f"{CALC}#cashRunway")[1],
        cli("impact", f"{CALC}#cashRunway", "--certainty", "proven")[1],
    )
    assert whole["hidden"] == 0
    assert sure["hidden"] == len(whole["affected"]) - len(sure["affected"]) > 0


def test_ask_plan_and_exit_codes(cli: Any, tmp_path: Path) -> None:
    cli.world.build()
    assert cli("ask", "Where is the cash runway calculated?")[1]["status"] == "answered"
    code, text = cli("ask", "Where is the cash runway calculated?", "--text")
    assert code == 0
    assert CALC in text
    code, refused = cli("ask", "What does ADR-0099 decide?")
    assert code == 1
    assert refused["status"] == "abstained"


def test_diff_and_rollback(cli: Any) -> None:
    world = cli.world
    first = world.build().commit
    second = world.build(world.repo.commit("new", {"platform/n.ts": "export const n = 1;\n"})).commit
    assert "platform/n.ts" in json.dumps(cli("diff-index", first, second)[1])
    assert cli("index", "rollback")[1]["published"].startswith(first)
    assert cli("index", "status")[1]["commit"] == first
    code, text = cli("locate", "cashRunway", "--sha", second)
    assert code != 0
    assert "index_stale" in str(text)


def test_without_an_index_the_command_says_so(cli: Any) -> None:
    code, text = cli("locate", "cashRunway")
    assert code != 0
    assert "index_missing" in str(text)

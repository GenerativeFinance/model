"""Stopping, competing operators, spent approvals in old backups, and records that lost their newest part."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gefi_model.canonical import canonical_bytes
from gefi_model.cli import main
from gefi_model.ops.authority_drill import run_authority_drill
from gefi_model.ops.backup import AUTHORITY, EVENTS, file_of
from gefi_model.ops.drill import Site


def test_the_drill_passes_and_says_that_it_is_a_mock(tmp_path: Path) -> None:
    report = run_authority_drill(tmp_path)
    assert [step for step in report["steps"] if not step["ok"]] == []
    assert (report["integration"], report["ok"], len(report["steps"])) == ("mock", True, 22)
    canonical_bytes(report)


def test_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ops", "authority-drill"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


@pytest.mark.parametrize(
    ("component", "note", "check"),
    [(AUTHORITY, "audit_head", "authority_audit"), (EVENTS, "event_head", "event_ledger")],
)
def test_a_file_put_back_to_an_earlier_state_is_found_with_the_noted_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], component: str, note: str, check: str
) -> None:
    state, trust = tmp_path / "state", tmp_path / "trust"

    def ops(*words: object) -> Any:
        main(["ops", *map(str, words)])
        return json.loads(capsys.readouterr().out)

    place = ("--state", state, "--trust", trust, "--trust-head", "none")
    ops("init", "--state", state, "--trust", trust)
    early = file_of(state, component).read_bytes()
    ops("halt", "--state", state)
    noted = ops("status", *place)["note_elsewhere"][note]
    option = "--" + note.replace("_", "-")
    assert ops("status", *place, option, noted)["health"]["mode"] == "read_only"
    file_of(state, component).write_bytes(early)
    assert ops("status", *place)["health"]["mode"] == "read_only", "control: the shorter chain is whole"
    report = ops("status", *place, option, noted)["health"]
    assert report["mode"] == "stopped"
    assert [item["name"] for item in report["checks"] if item["name"] == check and item["status"] == "failed"]


def test_a_restored_state_needs_a_new_note(tmp_path: Path) -> None:
    site = Site(tmp_path)
    first = site.operations(None)
    site.release(first)
    assert first.health().mode == "ready"
    assert site.operations(first.noted_trust_head, noted_audit_head="0" * 64).health().mode == "stopped"

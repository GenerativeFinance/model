"""`gefi-model science` reads an owner's criteria and a custodian's book. Every document here is invented."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gefi_model.cli import main
from gefi_model.contracts import Principal
from gefi_model.science import CustodyEntry, append

KEEPER, AT = Principal(kind="human", id="custodian"), "2026-01-01T00:00:00Z"
STAGE = {"stage": "s2_deterministic_tools", "metric": "representative_success", "good": 1, "of": 1, "min_cases": 5,
         "min_families": 5, "case_set": "a" * 64, "controls": ["baseline"]}  # fmt: skip
CRITERIA = {
    "contract": "gefi.model.scientific-criteria.v1", "criteria_id": "invented", "model": "b" * 64, "claim": "runway",
    "stages": [STAGE], "custodian": KEEPER.to_wire(), "decided_by": {"kind": "human", "id": "owner"},
    "decision": "invented", "decided_at": AT, "expires_at": "2027-01-01T00:00:00Z",
}  # fmt: skip


def ask(tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str, value: object) -> tuple[int, dict[str, object]]:
    file = tmp_path / "document.json"
    file.write_text(json.dumps(value), encoding="utf-8")
    code = main(["science", kind, str(file)])
    told = capsys.readouterr()
    return code, json.loads(told.out or told.err)


def test_open_stages_are_named_and_not_filled_in(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, found = ask(tmp_path, capsys, "criteria", CRITERIA)
    assert code == 1
    assert found["criterion_not_set"] == [
        "s0_profile", "s1_retrieval", "s3_blinded_competence", "s4_composition", "s5_change_control",
    ]  # fmt: skip


@pytest.mark.parametrize("change", [{"decided_by": {"kind": "agent", "id": "x"}}, {"stages": [STAGE | {"good": 0.9}]}])
def test_a_wrong_document_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], change: dict[str, object]
) -> None:
    code, _ = ask(tmp_path, capsys, "criteria", CRITERIA | change)
    assert code != 0


def test_a_book(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    book: tuple[CustodyEntry, ...] = append(
        (), event="registered", holdout="c" * 64, custodian=KEEPER, at=AT, cases=5, families=5, case_set="a" * 64
    )
    book = append(book, event="retired", holdout="c" * 64, custodian=KEEPER, at=AT, reason="unused", by="custodian")
    rows = [entry.to_wire() for entry in book]
    assert ask(tmp_path, capsys, "custody", rows) == (
        0, {"ok": True, "head": book[-1].digest(), "problems": [], "sets": {"c" * 64: "retired"}},
    )  # fmt: skip
    code, found = ask(tmp_path, capsys, "custody", rows[1:])
    assert (code, found["ok"]) == (1, False)
    assert ask(tmp_path, capsys, "custody", {})[0] != 0

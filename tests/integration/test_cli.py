import json
import sys
from pathlib import Path

import factories
import pytest

from gefi_model.cli import BUILT_IN, main
from gefi_model.plugins import load_plugins

VALID = Path(__file__).resolve().parents[1] / "fixtures" / "contracts" / "valid"


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def test_doctor_is_offline_and_healthy(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "doctor")
    assert code == 0, out
    assert json.loads(out)["network_used"] is False


def test_validate_reports_every_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    code, out, _ = run(capsys, "validate", str(VALID / "task.v1.json"), str(bad), str(tmp_path / "absent"))
    results = json.loads(out)
    assert code == 1
    assert [r["ok"] for r in results] == [True, False, False]
    assert [r["error"]["code"] for r in results[1:]] == ["unknown_schema", "not_found"]


def test_validate_with_policy_applies_local_limits(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    path = tmp_path / "task.json"
    task = factories.rebuild(factories.task(), expires_at="2999-01-01T00:00:00Z", repo="Someone/else")
    path.write_bytes(task.canonical())
    assert run(capsys, "validate", str(path))[0] == 0
    code, out, _ = run(capsys, "validate", "--policy", str(path))
    assert code == 1
    assert json.loads(out)[0]["error"]["code"] == "repository_denied"


def test_schema_check_finds_drift_and_stale_files(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert run(capsys, "schema", "write", "--dir", str(tmp_path))[0] == 0
    assert run(capsys, "schema", "check", "--dir", str(tmp_path))[0] == 0
    (tmp_path / "task.v1.schema.json").write_text("{}")
    (tmp_path / "old.v1.schema.json").write_text("{}")
    code, out, _ = run(capsys, "schema", "check", "--dir", str(tmp_path))
    assert code == 1
    assert json.loads(out) == {"drift": ["task.v1.schema.json"], "ok": False, "stale": ["old.v1.schema.json"]}


GOOD_PLUGIN = """
from typing import ClassVar, Literal
from gefi_model.contracts import Contract
from gefi_model.plugins import Command, Plugin
class Note(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.example-note.v1"
    contract: Literal["gefi.model.example-note.v1"] = "gefi.model.example-note.v1"
    text: str
PLUGIN = Plugin("example", "session-x", (Note,), (Command("{name}", "help", lambda p: None, lambda a, s: 7),))
"""


def test_plugins_load_without_core_changes_and_faults_stay_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "synthetic_plugins"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "a_good.py").write_text(GOOD_PLUGIN.replace("{name}", "example"))
    (package / "b_broken.py").write_text("raise RuntimeError('boom')")
    (package / "c_clash.py").write_text(GOOD_PLUGIN.replace("{name}", "doctor"))
    monkeypatch.syspath_prepend(tmp_path)
    loaded = load_plugins("synthetic_plugins", BUILT_IN)
    for name in [m for m in sys.modules if m.startswith("synthetic_plugins")]:
        del sys.modules[name]
    assert [p.name for p in loaded.plugins] == ["example"]
    assert "gefi.model.example-note.v1" in loaded.registry.names()
    assert [p.detail["plugin"] for p in loaded.problems] == ["b_broken", "c_clash"]

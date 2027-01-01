"""The documented commands, end to end, on the synthetic fixture in this directory."""

from __future__ import annotations

import io
import json
import sqlite3
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import FAR, GUARD, FakeClock, right

from gefi_model.adapters.drive.index import DriveIndex
from gefi_model.cli import main
from gefi_model.knowledge.research import ResearchStore

FIXTURE = Path(__file__).parent / "fixture"
POLICY = {
    "project": "gefi",
    "version": "p1",
    "producers": ["drive-importer"],
    "verifiers": ["checker"],
    "reviewers": ["reviewer"],
    "rights_officers": ["rights-officer"],
}
SYNC = ["drive-sync", "--source", "notes", "--fixture", str(FIXTURE)]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    # Keep the CLI's actual stores and policy checks, but use the synthetic fixture's clock.
    fixed = FakeClock()
    monkeypatch.setattr("gefi_model.adapters.drive.cli.ResearchStore", partial(ResearchStore, clock=fixed))
    monkeypatch.setattr("gefi_model.adapters.drive.cli.DriveIndex", partial(DriveIndex, clock=fixed))
    monkeypatch.setattr("gefi_model.adapters.drive.cli.utc_now", fixed)
    return fixed


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEFI_MODEL_STATE_DIR", str(tmp_path / "state"))
    folder = tmp_path / "state" / "knowledge"
    (folder / "scopes").mkdir(parents=True)
    folder.chmod(0o700)
    (folder / "policy.json").write_text(json.dumps(POLICY))
    (folder / "guard.json").write_text(GUARD.dump())
    scope = {"alias": "notes", "root": "fixture-root", "folders": {"fixture-root": "all"}}
    (folder / "scopes" / "notes.json").write_text(json.dumps(scope))
    return folder


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, Any]:
    code = main(args)
    out = capsys.readouterr()
    return code, json.loads(out.out or out.err)


def grants(path: Path) -> str:
    kinds = [(f, r) for f in ("fixture-note", "fixture-table") for r in ("storage", "index", "rag")]
    path.write_text(json.dumps([right(kind, file_id, "v1").to_wire() for file_id, kind in kinds]))
    return str(path)


def test_dry_run_then_rights_then_import(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], clock: FakeClock
) -> None:
    code, shown = run(capsys, *SYNC, "--dry-run")
    assert (code, shown["dry_run"], shown["integration"]) == (0, True, "mock")
    assert "fixture-note" not in json.dumps(shown)
    run(capsys, *SYNC)
    code, results = run(capsys, "drive-rights", grants(tmp_path / "rights.json"))
    assert code == 0, results
    _, shown = run(capsys, *SYNC, "--private")
    found = {item["title"]: item["reason"] for item in shown["manifest"]["items"]}
    assert found == {"Queue note": None, "Latency table": None, "Private folder": "folder_not_allowed"}

    # At the actual expiry boundary, the same rights must no longer permit ingestion.
    clock.now = FAR
    code, shown = run(capsys, *SYNC, "--private")
    assert code == 0
    found = {item["title"]: item["reason"] for item in shown["manifest"]["items"]}
    assert found == {
        "Queue note": "right_expired_storage",
        "Latency table": "right_expired_storage",
        "Private folder": "folder_not_allowed",
    }


def test_rights_for_an_unknown_revision_are_refused(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, results = run(capsys, "drive-rights", grants(tmp_path / "rights.json"))
    assert (code, results[0]["ok"]) == (1, False)


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        ("guard.json", "holdout_guard_unavailable"),
        ("policy.json", "policy_invalid"),
        ("scopes/notes.json", "scope_invalid"),
    ],
)
def test_missing_configuration_stops_the_command(
    home: Path, capsys: pytest.CaptureFixture[str], damage: str, code: str
) -> None:
    (home / damage).unlink()
    status, shown = run(capsys, *SYNC)
    assert (status, shown["error"]["code"]) == (1, code)


def test_live_needs_a_token_on_stdin(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setattr("gefi_model.adapters.drive.cli.encryption", lambda *_, **__: "volume")
    status, shown = run(capsys, "drive-sync", "--source", "notes", "--live")
    assert (status, shown["error"]["code"]) == (1, "drive_token_missing")


def test_live_needs_encrypted_storage(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("synthetic"))
    monkeypatch.setattr("gefi_model.adapters.drive.cli.encryption", lambda *_, **__: "not_shown")
    status, shown = run(capsys, "drive-sync", "--source", "notes", "--live")
    assert (status, shown["error"]["code"]) == (1, "encryption_not_shown")
    assert not (home / "drive.db").exists()


def test_status_and_purge(home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, shown = run(capsys, "drive-purge")
    assert (status, shown["error"]["code"]) == (1, "nothing_to_purge")
    run(capsys, *SYNC)
    run(capsys, "drive-rights", grants(tmp_path / "rights.json"))
    run(capsys, *SYNC)
    assert run(capsys, "drive-purge") == (0, {"files_purged": 0})
    code, shown = run(capsys, "knowledge-status")
    assert (code, shown["separation"]["problems"]) == (0, [])
    assert "fixture-note" not in json.dumps(shown)


def test_a_wider_scope_is_shown_and_accepted_once(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "drive-scope", "--source", "notes")[1]["error"]["code"] == "nothing_imported"
    assert run(capsys, *SYNC)[0] == 0
    path = home / "scopes" / "notes.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "files": ["file-another"]}))
    assert run(capsys, *SYNC)[1]["error"]["code"] == "scope_widened"
    assert run(capsys, *SYNC, "--dry-run")[0] == 0
    _, shown = run(capsys, "drive-scope", "--source", "notes")
    assert (shown["allows_more"], shown["accepted"]) == (["file_added"], False)
    accept = ("drive-scope", "--source", "notes", "--accept", shown["scope"])
    assert run(capsys, *accept)[1]["error"]["code"] == "officer_and_digest_belong_together"
    assert run(capsys, *accept, "--officer", "importer")[1]["error"]["code"] == "role_not_authorized"
    assert run(capsys, *accept, "--officer", "rights-officer")[0] == 0
    assert run(capsys, *SYNC)[0] == 0
    assert run(capsys, "drive-scope", "--source", "notes")[1]["allows_more"] == []


def test_readiness_defaults_to_offline_and_never_opens_a_reader(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("gefi_model.adapters.drive.cli.encryption", lambda *_, **__: "not_shown")
    status, shown = run(capsys, "drive-readiness", "--source", "notes")
    assert (status, shown["metadata"], shown["ingestion"]) == (1, "not_checked", "not_run")
    assert shown["blockers"] == ["drive_authorization_not_verified", "encryption_not_shown"]
    assert not (home / "research.db").exists()


def test_readiness_uses_only_fixture_metadata(home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "drive.json").write_bytes((FIXTURE / "drive.json").read_bytes())
    status, shown = run(capsys, "drive-readiness", "--source", "notes", "--fixture", str(tmp_path))
    assert (status, shown["integration"], shown["metadata"], shown["ingestion"]) == (0, "mock", "checked", "not_run")
    assert shown["refusals"] == {"folder_not_allowed": 1, "source_unknown": 2}
    assert "fixture-note" not in json.dumps(shown)
    assert "Queue note" not in json.dumps(shown)
    assert not (home / "drive.db").exists()


def test_dry_run_never_migrates_an_existing_database(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, *SYNC)[0] == 0
    database = home / "research.db"
    with sqlite3.connect(database) as db:
        db.execute("DELETE FROM schema_migrations WHERE version = (SELECT MAX(version) FROM schema_migrations)")
    before = database.read_bytes()
    status, shown = run(capsys, *SYNC, "--dry-run")
    assert (status, shown["error"]["code"]) == (1, "store_migration_required")
    assert database.read_bytes() == before

"""Version records of the product (issue #35). Every name here is invented."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import H, refuses

from gefi_model.canonical import digest
from gefi_model.knowledge.catalogue import COLUMNS, Catalogue, compile_catalogue, read_export
from gefi_model.knowledge.versions import Crosswalk, drift, evidence, join, read_crosswalk, summary

Raw = dict[str, Any]


def version(model: str = "model-lease", name: str = "lease-1.0.0", **over: Any) -> Raw:
    states = {"declared": "verified", "routed": "no", "experiment": "passed", "available": "yes"}
    states |= {"qualified": "no_record"} | {k: over.pop(k) for k in (*states, "qualified") if k in over}
    row = {
        "definition_id": model,
        "experiment_id": f"SYN-{model.removeprefix('model-')}",
        "version": name,
        "normalized": name.replace(".", "_"),
        "api_version": None,
        "declaration_sha256": H(f"{model} {name}"),
        "ambiguous": False,
        "states": states,
    }
    return row | over


def raw(*rows: Raw, **over: Any) -> bytes:
    listed = list(rows)
    body = {
        "integration": "mock",
        "contract": "gefi.model.register-crosswalk.draft",
        "repository": "GenerativeFinance/gefi",
        "commit": "0" * 40,
        "agreement": "confirmed",
        "models_without_versions": [],
        "rows": listed,
        "rows_sha256": digest(listed),
        "standing": "names and states of records",
    }
    return json.dumps(body | over).encode()


def read(*rows: Raw, **over: Any) -> Crosswalk:
    return read_crosswalk(raw(*rows, **over))


def catalogue(*rows: tuple[str, str, str], status: str = "active") -> Catalogue:
    cells = [[m, kind, parent, "v1", "credit", f"Title of {m}", status] for m, kind, parent in rows]
    export = read_export(
        [list(COLUMNS), *cells], source_id="product", revision="r1", authority="product_export", complete=True
    )
    return compile_catalogue([export])


def test_a_version_with_every_record_is_recorded_and_never_qualified() -> None:
    found = read(version(), version(name="lease-1.1.0", experiment="none_for_this_version"))
    assert [(v["version"], v["state"], v["reasons"]) for v in evidence(found)] == [
        ("lease-1.0.0", "recorded", []),
        ("lease-1.1.0", "unavailable", ["experiment_not_passed"]),
    ]
    assert summary(found)["qualified"] == 0


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"declared": "missing"}, "declaration_not_verified"),
        ({"declaration_sha256": None}, "declaration_not_verified"),
        ({"experiment": "failed"}, "experiment_not_passed"),
        ({"experiment": "a_word_nobody_knows"}, "experiment_not_passed"),
        ({"available": "no"}, "files_not_complete"),
        ({"available": "closure_not_complete"}, "files_not_complete"),
        ({"ambiguous": True}, "version_ambiguous"),
    ],
)
def test_a_route_does_not_replace_a_record(over: Raw, reason: str) -> None:
    found = read(version(api_version="lease-1_0_0", routed="matches", **over))
    assert evidence(found)[0]["reasons"] == [reason]
    shown = summary(found)
    assert (shown["routed"], shown["routed_but_unavailable"], shown["recorded"]) == (1, 1, 0)


def test_a_register_that_was_not_confirmed_carries_nothing() -> None:
    assert evidence(read(version(), agreement="unavailable"))[0]["reasons"] == ["register_not_confirmed"]


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        (version("model-loan", "lease-1.0.0"), "version_ambiguous"),
        (version("model-loan", "lease-1_0.0"), "version_ambiguous"),
        (version("model-loan", "lease-1.0.0", normalized="written_differently"), "version_ambiguous"),
        (version("model-lease", "lease-1.0.0", declaration_sha256=H("another")), "version_ambiguous"),
        (version("Model_Lease", "loan-1.0.0", experiment_id="SYN-loan"), "identifier_collision"),
        (version("model-loan", "loan-1.0.0", experiment_id="syn-LEASE"), "identifier_collision"),
    ],
)
def test_names_that_can_be_confused_are_found_even_when_the_export_missed_them(other: Raw, reason: str) -> None:
    rows = evidence(read(version(), other))
    assert [row["reasons"] for row in rows] == [[reason], [reason]]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda: b"{", "invalid_json"),
        (lambda: b"[]", "crosswalk_malformed"),
        (lambda: raw(version(qualified="approved")), "crosswalk_malformed"),
        (lambda: raw(version() | {"score": 1}), "crosswalk_malformed"),
        (lambda: raw(version() | {"definition_id": "=cmd()"}), "crosswalk_malformed"),
        (lambda: raw(version(), contract="gefi.model.register-crosswalk.v2"), "crosswalk_malformed"),
        (lambda: raw(version(), repository="someone/else"), "crosswalk_malformed"),
        (lambda: raw(version(), rows=[]), "crosswalk_digest_mismatch"),
        (lambda: raw(version(), rows_sha256=H("other")), "crosswalk_digest_mismatch"),
        (lambda: raw(version(), version()), "crosswalk_row_repeated"),
        (lambda: raw(version(), models_without_versions=["model-lease"]), "crosswalk_model_repeated"),
        (lambda: raw(models_without_versions=["model-a", "model-a"]), "crosswalk_model_repeated"),
        (lambda: raw(version(), version(name="lease-2.0.0", experiment_id="SYN-x")), "crosswalk_names_disagree"),
    ],
)
def test_a_file_that_does_not_hold_together_is_refused_whole(change: Callable[[], bytes], code: str) -> None:
    refuses(code, read_crosswalk, change())


def test_names_are_joined_only_when_they_are_equal() -> None:
    found = read(version(), models_without_versions=["model-bond"])
    entries = catalogue(
        ("model-lease", "original", ""),
        ("model-bond", "original", ""),
        ("model-leases", "original", ""),
        ("SYN-P1", "proposal", ""),
        ("SYN-X1", "extension", "model-lease"),
    )
    joined = join(entries, found)
    assert {k: v["relation"] for k, v in joined.items()} == {
        "model-lease": "versions_declared",
        "model-bond": "no_version_declared",
        "model-leases": "not_in_register",
        "SYN-P1": "proposal_only",
        "SYN-X1": "proposal_only",
    }
    assert [k for k, v in joined.items() if v["usable_records"]] == ["model-lease"]
    assert summary(found, joined)["with_usable_records"] == 1
    bare = join(entries, read(version(experiment="failed")))["model-lease"]
    assert (bare["relation"], bare["usable_records"]) == ("versions_declared", False)
    by_experiment = join(catalogue(("SYN-lease", "original", "")), found)["SYN-lease"]
    assert (by_experiment["definition_id"], by_experiment["usable_records"]) == ("model-lease", True)


def test_a_proposal_with_the_name_of_a_product_model_does_not_become_one() -> None:
    entry = join(catalogue(("model-lease", "proposal", "")), read(version()))["model-lease"]
    assert entry["relation"] == "proposal_uses_product_name"
    assert (entry["definition_id"], entry["versions"], entry["usable_records"]) == (None, [], False)


def test_an_experiment_name_of_two_models_joins_neither() -> None:
    found = read(version(), version("model-loan", "loan-1.0.0", experiment_id="SYN-lease"))
    entry = join(catalogue(("SYN-lease", "original", "")), found)["SYN-lease"]
    assert (entry["relation"], entry["definition_id"], entry["versions"]) == ("name_shared", None, [])


def test_a_withdrawn_entry_has_no_usable_records() -> None:
    entry = join(catalogue(("model-lease", "original", ""), status="withdrawn"), read(version()))["model-lease"]
    assert "withdrawn" in entry["problems"]
    assert not entry["usable_records"]


def test_drift_lists_what_is_gone_and_what_changed() -> None:
    old = read(version(), version("model-loan", "loan-1.0.0"), version("model-fund", "fund-1.0.0"))
    new = read(
        version(declaration_sha256=H("changed"), experiment="failed", api_version="lease-1_0_0"),
        version("model-loan", "loan-2.0.0"),
        models_without_versions=["model-bond"],
    )
    found = drift(old, new)
    assert found == {
        "models_added": ["model-bond"],
        "models_gone": ["model-fund"],
        "versions_added": ["model-loan loan-2.0.0"],
        "versions_gone": ["model-fund fund-1.0.0", "model-loan loan-1.0.0"],
        "declaration_changed": ["model-lease lease-1.0.0"],
        "experiment_name_changed": [],
        "route_changed": ["model-lease lease-1.0.0"],
        "states_changed": ["model-lease lease-1.0.0"],
    }
    assert not any(drift(old, old).values())


def test_the_command_prints_counts_and_keeps_the_rows_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace

    from gefi_model.config import Settings
    from gefi_model.knowledge import cli

    export = catalogue(("model-lease", "original", "")).exports[0]
    monkeypatch.setattr(cli, "read_product", lambda document, read: SimpleNamespace(export=export))
    monkeypatch.setattr(cli, "git_reader", lambda repo, commit: None)
    (tmp_path / "map.json").write_text(json.dumps({"commit": "0" * 40}))
    (tmp_path / "new.json").write_bytes(raw(version()))
    (tmp_path / "old.json").write_bytes(raw(version(), version("model-loan", "loan-1.0.0"), commit="1" * 40))
    options = argparse.Namespace(
        map=tmp_path / "map.json",
        crosswalk=tmp_path / "new.json",
        previous=tmp_path / "old.json",
        repo=tmp_path,
        registers=None,
    )
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    [command] = [c for c in cli.COMMANDS if c.name == "specialist-versions"]
    assert command.run(options, Settings(state_dir=state)) == 0
    shown = capsys.readouterr().out
    assert "model-l" not in shown
    assert json.loads(shown)["drift"]["models_gone"] == 1
    kept = state / "library/versions.json"
    assert kept.stat().st_mode & 0o777 == 0o600
    assert json.loads(kept.read_bytes())["drift"]["models_gone"] == ["model-loan"]
    options.crosswalk = tmp_path / "old.json"
    refuses("commits_differ", command.run, options, Settings(state_dir=state))
    options.crosswalk = tmp_path / "none.json"
    refuses("crosswalk_unreadable", command.run, options, Settings(state_dir=state))

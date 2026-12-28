"""Session C's comparison of product files (issue #170) as evidence for a knowledge package. All invented."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from knowledge.package_cases import Bench
from knowledge_support import H, refuses

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.comparison import dependencies, read_comparison
from gefi_model.knowledge.package import UNKNOWN, Dependencies

Raw = dict[str, Any]
VERSION = "runway-1.0.0"


@pytest.fixture(scope="module")
def bench() -> Bench:
    return Bench()


def commit(bench: Bench) -> str:
    return next(iter(bench.compiler.library.cards.values())).commit


def component(**over: Any) -> Raw:
    whole = {"sha256": H("kernel"), "stated": H("kernel"), "state": "verified", "path": "engine/runway.py"}
    return {
        "state": "complete",
        "reasons": [],
        "experiment_id": "GF-T1",
        "version": VERSION,
        "declaration": {"path": "declared/runway.json", "sha256": H("declaration"), "state": "verified"},
        "kernel": whole,
        "imports": [{"path": "engine/shared.py", "sha256": H("shared"), "pinned": H("shared")}],
        "not_pinned": [],
        "record_sha256": H("row"),
        "qualified": "no_record",
        **over,
    }


def raw(at: str, *entries: Raw, seal: str | None = None, **over: Any) -> bytes:
    body = {
        "contract": "gefi.model.component-compatibility.draft",
        "version": 1,
        "integration": "mock",
        "repository": "GenerativeFinance/gefi",
        "positions": [{"commit": at, "components": {e["experiment_id"]: e for e in entries}}],
        **over,
    }
    return json.dumps({**body, "sha256": seal or digest(body)}).encode()


def known(bench: Bench, entry: Raw, at: str | None = None, **over: Any) -> Dependencies:
    fields = {"model": "GF-T1", "engine_version": VERSION, "integration": Integration.MOCK, **over}
    return dependencies(read_comparison(raw(at or commit(bench), entry)), bench.compiler.library, **fields)


def test_a_sound_comparison_completes_a_package(bench: Bench) -> None:
    found = known(bench, component())
    assert found.closure == "complete"
    made = bench.package(dependencies=found)
    assert (made.complete, made.enabled, made.qualified) == (True, False, False)
    assert known(bench, component(), model="model-runway") == found


def test_the_evidence_follows_the_files_and_not_only_the_register(bench: Bench) -> None:
    before = known(bench, component())
    moved = component(imports=[{"path": "engine/shared.py", "sha256": H("new"), "pinned": H("new")}])
    assert moved["record_sha256"] == component()["record_sha256"]
    after = known(bench, moved)
    assert after.closure == "complete"
    assert after.evidence_sha256 != before.evidence_sha256


@pytest.mark.parametrize(
    "over",
    [
        {"state": "incomplete", "reasons": ["import_closure_incomplete"]},
        {"state": "incomplete"},
        {"reasons": ["protocol_not_verified"]},
        {"not_pinned": ["engine/other.py"]},
        {"imports": [{"path": "engine/shared.py", "sha256": H("shared"), "pinned": None}]},
        {"imports": [{"path": "engine/shared.py", "sha256": H("changed"), "pinned": H("shared")}]},
        {"imports": [{"path": "engine/shared.py", "sha256": None, "pinned": None}]},
        {"kernel": None},
        {"kernel": {**component()["kernel"], "stated": H("another")}},
        {"kernel": {**component()["kernel"], "sha256": None, "stated": None}},
        {"kernel": {**component()["kernel"], "state": "differs"}},
        {"declaration": {**component()["declaration"], "state": "missing"}},
        {"declaration": {**component()["declaration"], "sha256": None}},
    ],
)
def test_complete_is_not_taken_on_trust(bench: Bench, over: Raw) -> None:
    found = known(bench, component(**over))
    assert found.closure == "incomplete"
    made = bench.package(dependencies=found)
    assert not made.complete
    assert "dependencies_incomplete" in made.problems


def test_what_was_not_compared_is_unavailable(bench: Bench) -> None:
    assert known(bench, component(), at="9" * 40) == UNKNOWN
    assert known(bench, component(experiment_id="GF-T2")) == UNKNOWN
    assert known(bench, component(version="runway-2.0.0")) == UNKNOWN
    gone = {"experiment_id": "GF-T1", "state": "unavailable", "reasons": ["version_ambiguous"]}
    assert known(bench, gone) == UNKNOWN
    refuses("model_unknown", known, bench, component(), model="GF-T9")


def test_two_entries_for_one_model_choose_neither(bench: Bench) -> None:
    both = raw(commit(bench), component(), component(experiment_id="model-runway"))
    found = dependencies(read_comparison(both), bench.compiler.library, "GF-T1", VERSION, Integration.MOCK)
    assert found == UNKNOWN


def test_an_invented_comparison_says_nothing_about_a_real_package(bench: Bench) -> None:
    assert known(bench, component(), integration=Integration.INTEGRATED) == UNKNOWN
    body = json.loads(raw(commit(bench), component()))
    del body["integration"]
    refuses("comparison_digest_mismatch", read_comparison, json.dumps(body).encode())


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"contract": "gefi.model.component-compatibility.v2"}, "comparison_format_unknown"),
        ({"version": 2}, "comparison_format_unknown"),
        ({"repository": "someone/else"}, "comparison_format_unknown"),
        ({"integration": "live"}, "comparison_format_unknown"),
        ({"seal": H("other")}, "comparison_digest_mismatch"),
        ({"positions": {}}, "comparison_malformed"),
        ({"positions": [1]}, "comparison_malformed"),
        ({"positions": [{"commit": "a" * 40, "components": []}]}, "comparison_malformed"),
        ({"positions": [{"commit": "a" * 40, "components": {}}] * 2}, "comparison_commit_repeated"),
    ],
)
def test_a_file_that_does_not_hold_together_is_refused(change: Raw, code: str) -> None:
    refuses(code, read_comparison, raw("a" * 40, component(), **change))


@pytest.mark.parametrize(
    "spoil",
    [
        lambda e: e.update(qualified="approved"),
        lambda e: e.update(state="fine"),
        lambda e: e.pop("not_pinned"),
        lambda e: e.update(imports=[{"path": "../up.py", "sha256": None, "pinned": None}]),
    ],
)
def test_an_entry_that_cannot_be_read_is_refused_and_not_skipped(bench: Bench, spoil: Callable[[Raw], Any]) -> None:
    entry = deepcopy(component())
    spoil(entry)
    refuses("comparison_malformed", known, bench, entry)

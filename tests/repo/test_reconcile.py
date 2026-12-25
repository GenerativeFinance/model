"""Issue #3: ancestry, squash, rename, unrelated history, missing files and overclaims."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from repo.support import GEFI, ROOT, Repo, needs_gefi

from gefi_model.adapters.repo.files import seal
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.adapters.repo.upstream import reconcile as R
from gefi_model.canonical import digest
from gefi_model.plugins.repository import INVENTORY, LOCK

MATRIX = """### INT-02 CI evidence ([#1594](x), epic)

| Issue | Component | State | Open PR | Tests | Check by hand | Also needed |
|---|---|---|---|---|---|---|
| [#1610](x) | Assertion ids | B | [#7](x) | `assertions` | Rename | A hosted run |
| [#1612](x) | Fingerprints | A | none | `fingerprints`, `nowhere` | Look | - |
"""
P = "platform/ci/intelligence/"


def inventory(base: str, prs: dict[int, str], matrix_pr: int) -> dict[str, Any]:
    heads = [{"number": n, "head": h} for n, h in prs.items()]
    for entry in heads:
        if entry["number"] == matrix_pr:
            entry["comparison_only"] = 1
    return {
        "schema": R.INVENTORY_SCHEMA,
        "repository": "o/r",
        "base": {"ref": "main", "commit": base},
        "pull_requests": heads,
        "matrix": {"pull_request": matrix_pr, "path": "matrix.md"},
        "roots": {"I": P},
        "epics": {"1594": "INT-02"},
        "components": [
            {
                "issue": 1609,
                "epic": 1594,
                "consumers": [15],
                "reuse": "reuse",
                "closed": True,
                "paths": ["I:manifest.py"],
            },
            {
                "issue": 1610,
                "epic": 1594,
                "consumers": [15],
                "reuse": "reuse",
                "paths": ["I:assertions.py", "I:lane.py"],
            },
            {"issue": 1612, "epic": 1594, "consumers": [23], "reuse": "reuse", "paths": ["I:fingerprints.py"]},
        ],
        "authorities": [{"id": "ADR-1", "path": "adr.md", "governs": "x"}],
    }


@dataclass
class History:
    git: Git
    base: str
    inventory: dict[str, Any]
    lock: dict[str, Any]

    def pr(self, number: int) -> dict[str, Any]:
        return next(p for p in self.lock["pull_requests"] if p["number"] == number)

    def issue(self, number: int) -> dict[str, Any]:
        return next(c for c in self.lock["components"] if c["issue"] == number)


@pytest.fixture(scope="module")
def h(tmp_path_factory: pytest.TempPathFactory) -> History:
    folder: Path = tmp_path_factory.mktemp("history")
    r = Repo(folder)
    r.commit(
        "root",
        {
            P + "manifest.py": "S = 'gefi-ci-manifest/v1'\ndef verify(): pass\n",
            P + "old.py": "A = 1\n" * 9,
            P + "assertions.py": "def extract(): pass\n",
            "LICENSE": "p",
            "adr.md": "# A\n\n- **Status: Proposed (draft).**\n",
            "platform/ci/tests/test_intelligence_assertions.py": "pass\n",
        },
    )
    same: dict[str, str | bytes | None] = {P + "fingerprints.py": "def f(): pass\n"}
    r.git("switch", "-qc", "squashed")
    squashed = r.commit("s1", same)
    r.git("switch", "-q", "main")
    r.commit("Squash of the same content (#5)", same)
    r.git("switch", "-qc", "feature")
    inner = r.commit("inner", {P + "lane.py": "def collect(): pass\n"})
    outer = r.commit("Merge pull request #6 into feature", {P + "assertions.py": "def extract(x): pass\n"})
    r.git("switch", "-q", "main")
    r.git("switch", "-qc", "renames")
    r.git("mv", P + "old.py", P + "new.py")
    renamed = r.commit("rename")
    r.git("switch", "-q", "main")
    r.git("switch", "-qc", "ledger")
    ledger = r.commit("matrix", {"matrix.md": MATRIX})
    r.git("switch", "-q", "--orphan", "unrelated")
    unrelated = r.commit("other", {"x": "y"})
    r.git("switch", "-qf", "main")
    base = r.commit("main moves on", {"z": "1"})
    inv = inventory(base, {5: squashed, 6: inner, 7: outer, 8: renamed, 9: ledger, 10: unrelated}, 9)
    git = Git(folder)
    return History(git, base, inv, R.build(git, inv))


def test_squash_is_found_by_content_not_by_ancestry(h: History) -> None:
    assert h.pr(5)["disposition"] == "content_in_base"


def test_merge_into_a_feature_branch_is_not_on_the_base(h: History) -> None:
    assert (h.pr(6)["disposition"], h.pr(6)["contained_in"]) == ("not_in_base", [7])
    lane = next(f for f in h.issue(1610)["files"] if f["path"].endswith("lane.py"))
    assert (lane["base_blob"], lane["state"]) == (None, "proposed_only")


def test_rename_is_a_delete_and_an_add(h: History) -> None:
    assert (h.pr(8)["changed"], h.pr(8)["disposition"]) == (2, "not_in_base")


def test_unrelated_history(h: History) -> None:
    assert h.pr(10)["unrelated_history"]
    assert h.pr(10)["disposition"] == "not_in_base"


def test_each_row_maps_once_and_the_closed_manifest_is_reused(h: History) -> None:
    assert sorted(c["issue"] for c in h.lock["components"]) == [1609, 1610, 1612]
    assert h.issue(1609)["reuse"] == "reuse"
    fewer = copy.deepcopy(h.inventory)
    fewer["components"].pop()
    with pytest.raises(R.ReconcileError, match="row_unmapped:1612"):
        R.build(h.git, fewer)
    twice = copy.deepcopy(h.inventory)
    twice["components"].append(twice["components"][1])
    with pytest.raises(R.ReconcileError, match="inventory_issue_repeated"):
        R.build(h.git, twice)


def test_unresolved_test_name_and_adr_status_are_reported(h: History) -> None:
    assert "test_name_unresolved:nowhere" in h.issue(1612)["missing_prerequisites"]
    assert h.lock["authorities"][0]["status"] == "proposed"


def test_missing_file_blocks_only_its_consumer(h: History) -> None:
    broken = copy.deepcopy(h.inventory)
    broken["components"][2]["paths"] = ["I:never.py"]
    lock = R.build(h.git, broken)
    assert [b["issue"] for b in R.consumer_state(lock, 23)["blocked"]] == [1612]
    state = R.consumer_state(lock, 15)
    assert ([r["issue"] for r in state["ready"]], state["blocked"]) == ([1609, 1610], [])


def test_unknown_schema_blocks_only_its_consumer(h: History) -> None:
    known = frozenset({"gefi-ci-other/v1"})
    assert R.consumer_state(h.lock, 15, supported=known)["blocked"][0]["unsupported_schemas"] == ["gefi-ci-manifest/v1"]
    assert R.consumer_state(h.lock, 23, supported=known)["blocked"] == []


def test_verify_detects_edits(h: History) -> None:
    assert R.verify(h.git, h.lock, h.inventory)["status"] == "ok"
    edited = copy.deepcopy(h.lock)
    edited["pull_requests"][0]["disposition"] = "in_base"
    assert "digest_mismatch" in R.verify(h.git, edited, h.inventory)["problems"]
    assert "rebuild_differs" in R.verify(h.git, seal(edited), h.inventory)["problems"]


def test_overclaims_are_refused(h: History) -> None:
    claim = copy.deepcopy(h.lock)
    claim["components"][1]["implementation"] = "merged_to_base"
    claim["components"][0]["independently_accepted"] = True
    problems = R.check_lock(seal(claim))
    assert {"overclaimed:1610", "acceptance_without_evidence:1609"} <= set(problems)


def test_short_or_symbolic_commits_are_refused(h: History) -> None:
    for bad in ("main", h.base[:12], "0" * 40, None):
        with pytest.raises(GitError):
            h.git.commit(bad)


def test_repeated_matrix_rows_are_refused() -> None:
    with pytest.raises(R.ReconcileError, match="matrix_row_repeated"):
        R.parse_matrix(MATRIX + MATRIX.splitlines()[4])


def test_committed_lock_is_consistent() -> None:
    lock = R.load(ROOT / LOCK)
    assert R.check_lock(lock) == []
    assert (lock["matrix"]["epics"], lock["matrix"]["children"], len(lock["components"])) == (12, 57, 58)
    assert lock["inventory_digest"] == digest(R.load(INVENTORY))


@needs_gefi
@pytest.mark.requires_gefi
def test_lock_rebuilds_from_the_real_clone() -> None:
    assert R.verify(Git(GEFI), R.load(ROOT / LOCK), R.load(INVENTORY)) == {"status": "ok", "problems": []}

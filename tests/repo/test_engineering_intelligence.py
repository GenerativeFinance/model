"""Public component shapes exercised with synthetic commits and mock CI evidence."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from repo.engineering_cases import (
    CASES,
    PY_CALC,
    PY_OTHER,
    PY_TEST,
    RS_GLOB_TEST,
    RS_LIB,
    RS_TEST,
    Case,
    history,
    open_index,
)
from repo.test_ci import Ci

from gefi_model.adapters.ci.explain import explain
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.adapters.repo.store import Store
from gefi_model.diagnosis.investigate import investigate


@pytest.fixture
def pinned(tmp_path: Path) -> tuple[Git, str, str, Store]:
    return history(tmp_path, distractors=55)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_graph_evidence_outranks_misleading_text_and_recent_changes(
    pinned: tuple[Git, str, str, Store], case: Case
) -> None:
    git, good, bad, store = pinned
    with open_index(git, store, good) as before, open_index(git, store, bad) as after:
        result = investigate(git, good, bad, after, case.symptom(), good_index=before, arm="graph")
    assert result.status == "hypotheses"
    assert result.cause is None
    assert result.hypotheses[0].paths == (case.cause,)
    assert result.next_replay == (case.cause,)
    assert all(h.result == "untested" for h in result.hypotheses)


def test_scoped_symbols_resolve_before_applying_the_global_result_limit(pinned: tuple[Git, str, str, Store]) -> None:
    git, _, bad, store = pinned
    with open_index(git, store, bad) as index:
        target = "platform/packages/extra/p0054/lib.ts#VERSION"
        assert index.resolve(target) == [("platform/packages/extra/p0054/lib.ts", "VERSION", 1)]
        with pytest.raises(QueryError, match="target_ambiguous"):
            index.resolve(f"{PY_TEST}#test_total")
        retrieved = index.test_symbol(PY_TEST, f"{PY_TEST}::RunwayTests::test_total[USD]")
        assert retrieved is not None
        assert retrieved.name == "RunwayTests.test_total"
        assert index.test_symbol(PY_TEST, "test_runway.AbsentTests.test_total") is None
        assert index.test_symbol(PY_TEST, "test_total") is None
        impact = index.impact(f"{PY_CALC}#plan_runway")
        assert any(p["path"] == PY_TEST and p["symbol"] == "RunwayTests.test_total" for p in impact.affected)
        assert not any(p["symbol"] == "ArchiveTests.test_total" for p in impact.affected)


def test_rust_impact_follows_alias_and_wildcard_imports(pinned: tuple[Git, str, str, Store]) -> None:
    git, _, bad, store = pinned
    with open_index(git, store, bad) as index:
        impact = index.impact(f"{RS_LIB}#validate")
        assert {(p["path"], p["symbol"], p["certainty"]) for p in impact.affected} >= {
            (RS_TEST, "shared_fixtures", "likely"),
            (RS_GLOB_TEST, "wildcard_fixture", "likely"),
        }


def test_stale_comparison_index_cannot_supply_a_negative_control(pinned: tuple[Git, str, str, Store]) -> None:
    git, good, bad, store = pinned
    with open_index(git, store, bad) as after:
        result = investigate(git, good, bad, after, CASES[0].symptom(), good_index=after)
        assert result.status == "abstained"
        assert result.failure is not None
        assert result.failure.code == "index_of_another_commit"
        assert result.hypotheses == ()


def evidence(index: Index, directory: Path) -> dict[str, Any]:
    """Mock receipt projection with a deliberately incorrect stack frame."""
    original = Ci(directory).add("python", lane="python", job_id=903)["record"]
    record: dict[str, Any] = copy.deepcopy(original)
    record["receipt"]["tested_sha"] = index.commit
    check = next(c for c in record["evidence"]["checks"] if c["status"] == "failed")
    check.update(test_id=CASES[0].test_id, file=PY_OTHER, line=1)
    return record


def test_ci_uses_the_named_test_and_scoped_call_over_a_foreign_stack_frame(
    pinned: tuple[Git, str, str, Store], tmp_path: Path
) -> None:
    git, _, bad, store = pinned
    with open_index(git, store, bad) as index:
        result = explain(evidence(index, tmp_path), index=index)
        assert result.first_failure is not None
        assert result.first_failure.file == PY_TEST
        assert result.first_failure.symbol == "RunwayTests.test_total"
        assert result.first_failure.line is None
        assert result.first_failure.source == index.cite(PY_TEST, 5, 7).reference
        assert result.next_command is not None
        assert result.next_command.argv[-1] == "test_runway.RunwayTests.test_total"
        assert any(p.path == PY_CALC and p.symbol == "plan_runway" for p in result.affected)
        assert all(p.path != PY_OTHER or p.symbol is None for p in result.affected)
        assert any("different files" in u for u in result.unknowns)


def test_ci_does_not_infer_edges_from_an_unknown_test(pinned: tuple[Git, str, str, Store], tmp_path: Path) -> None:
    git, _, bad, store = pinned
    with open_index(git, store, bad) as index:
        record = evidence(index, tmp_path)
        trial = next(c for c in record["evidence"]["checks"] if c["status"] == "failed")
        trial["test_id"] = "test_runway.MissingClass.test_total"
        result = explain(record, index=index)
        assert result.first_failure is not None
        assert result.first_failure.source is None
        assert [(a.path, a.symbol) for a in result.affected] == [(PY_TEST, None)]
        assert result.next_command is not None
        assert result.next_command.scope == "file"


def test_incomplete_evidence_cannot_cite_or_supply_a_pass(pinned: tuple[Git, str, str, Store], tmp_path: Path) -> None:
    git, _, bad, store = pinned
    with open_index(git, store, bad) as index:
        record = evidence(index, tmp_path)
        record["evidence"]["state"] = "evidence_missing"
        record["evidence"]["assertions"] = [{"group": "unbound", "binding": "bound", "counts": {"passed": 1}}]
        result = explain(record, index=index)
        assert result.outcome == "missing_evidence"
        assert result.first_failure is None
        assert result.affected == ()
        assert result.assertions == ()
        assert result.next_command is None


def test_unobserved_sibling_check_is_not_inferred_flaky(pinned: tuple[Git, str, str, Store], tmp_path: Path) -> None:
    git, _, bad, store = pinned
    with open_index(git, store, bad) as index:
        record = evidence(index, tmp_path)
        other = copy.deepcopy(record)
        other["receipt"]["run_attempt"] += 1
        check = copy.deepcopy(other["evidence"]["checks"][0])
        check.update(name="another-check", status="failed")
        other["evidence"]["checks"].append(check)
        result = explain(record, (other,), index=index)
        assert not any(d.outcome == "flaky" and d.check == "another-check" for d in result.diagnoses)

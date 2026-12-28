"""Storage, separation of the five systems, audit and register mapping."""

import sqlite3
from pathlib import Path
from typing import Any, ClassVar

import pytest
from knowledge_support import GUARD, POLICY, SEALED, FakeClock, admit, claim, claim_fields, granted, refuses, store

from gefi_model.canonical import digest
from gefi_model.contracts.evidence import GitLocator
from gefi_model.knowledge import register
from gefi_model.knowledge.contracts import Right
from gefi_model.knowledge.holdout import EvaluationRefs, HoldoutGuard, check
from gefi_model.knowledge.memory import RepositoryStore, TaskMemory
from gefi_model.knowledge.research import ResearchStore
from gefi_model.knowledge.storage import Store


def test_a_store_opens_only_as_its_own_system(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    RepositoryStore(path).close()
    refuses("store_belongs_to_other_system", EvaluationRefs, path)
    refuses("store_belongs_to_other_system", ResearchStore, path, POLICY)
    foreign = tmp_path / "f.db"
    with sqlite3.connect(foreign) as raw:
        raw.execute("CREATE TABLE t (x)")
    raw.close()
    foreign.chmod(0o600)
    refuses("store_belongs_to_other_system", RepositoryStore, foreign)


def test_state_stays_out_of_git_and_private(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    refuses("state_inside_git_worktree", RepositoryStore, tmp_path / "repo" / "state" / "s.db")
    with RepositoryStore(tmp_path / "state" / "s.db") as db:
        assert db.path is not None
        assert db.path.stat().st_mode & 0o077 == 0


class One(Store):
    system: ClassVar[str] = "repository"
    migrations: ClassVar[tuple[str, ...]] = ("CREATE TABLE a (x INTEGER) STRICT;\n",)


class Two(One):
    migrations = (*One.migrations, "ALTER TABLE a ADD COLUMN y INTEGER;\n")


class Broken(One):
    migrations = (*One.migrations, "CREATE TABLE half (x INTEGER) STRICT;\nCREATE TABLE a (x INTEGER) STRICT;\n")


class Edited(One):
    migrations = ("CREATE TABLE a (x TEXT) STRICT;\n",)


def test_migrations_upgrade_once_and_fail_whole(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    with One(path) as db:
        db.db.execute("INSERT INTO a VALUES (7)")
    with pytest.raises(sqlite3.OperationalError):
        Broken(path)
    with One(path) as db:
        assert not db.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'half'").fetchone()
    refuses("store_migration_changed", Edited, path)
    for _ in range(2):
        with Two(path) as db:
            assert tuple(db.db.execute("SELECT x, y FROM a").fetchone()) == (7, None)
    refuses("store_schema_newer_than_code", One, path)


def test_audit_is_append_only_chained_and_free_of_text() -> None:
    with store() as db:
        granted(db)
        admit(db, claim(statement="A private research sentence."))
        head, count = db.audit_head(), db.verify_audit()
        assert count == 6
        assert "private research" not in str([tuple(r) for r in db.db.execute("SELECT * FROM audit")])
        for sql in (
            "UPDATE audit SET actor = 'x'",
            "DELETE FROM audit",
            "INSERT OR REPLACE INTO audit SELECT * FROM audit",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.db.execute(sql)
        db.db.execute("DROP TRIGGER audit_no_update")
        db.db.execute("UPDATE audit SET actor = 'reviewer-2' WHERE seq = 6")
        refuses("audit_chain_broken", db.verify_audit)
        db.db.execute("DROP TRIGGER audit_no_delete")
        db.db.execute("DELETE FROM audit WHERE seq = 6")
        assert db.verify_audit() == 5  # A cut tail is a valid shorter chain...
        refuses("audit_history_missing", db.verify_audit, includes=head)  # ...unless the head was kept elsewhere.


def test_a_failed_transaction_leaves_no_event() -> None:
    with store() as db:
        granted(db)
        before = db.audit_head()
        refuses("related_claim_unknown", db.submit, claim(derived_from=["missing"]))
        assert db.audit_head() == before


def test_task_memory_expires_is_scoped_and_leaves_only_as_a_proposal() -> None:
    clock = FakeClock()
    with TaskMemory(":memory:", guard=GUARD, clock=clock) as memory, store() as db:
        memory.put("task-1", "idea", "Cache the parsed index.", author="writer", ttl_seconds=60)
        assert memory.get("task-2", "idea") is None
        draft = memory.propose("task-1", "idea", **claim_fields(confidence=claim().confidence, kind=claim().kind))
        assert draft.origin == "ai_generated"
        granted(db)
        db.submit(draft)
        refuses("provisional_until_verified", db.decide, "c1", reviewer="reviewer", decision="admit", reason="r")
        clock.now = "2026-01-10T00:01:00Z"
        assert memory.get("task-1", "idea") is None
        assert memory.end_task("task-1") == 1
        refuses("ttl_invalid", memory.put, "t", "k", "x", author="writer", ttl_seconds=8 * 24 * 3600)


def test_repository_facts_are_exact_to_a_commit() -> None:
    with RepositoryStore(":memory:") as repo:
        fact: dict[str, Any] = {
            "repo": "a/b",
            "commit_sha": "a" * 40,
            "path": "src/a.py",
            "blob_sha": "b" * 40,
            "line_start": 1,
            "line_end": 4,
        }
        repo.record(GitLocator(**fact), symbol="run", indexer="indexer")
        repo.record(GitLocator(**fact), symbol="run", indexer="indexer")
        changed = GitLocator(**{**fact, "blob_sha": "c" * 40})
        refuses("repository_fact_conflict", repo.record, changed, symbol="run", indexer="indexer")
        assert repo.lookup(repo="a/b", commit_sha="a" * 40, symbol="run") == [GitLocator(**fact)]
        assert repo.lookup(repo="a/b", commit_sha="d" * 40, symbol="run") == []


def test_protected_content_never_enters_and_a_missing_guard_refuses() -> None:
    refuses("holdout_content", check, GUARD, f"Notes: {SEALED.upper()}, probably.")
    refuses("holdout_guard_unavailable", check, None, "anything")
    check(GUARD, "An unrelated paragraph about caching the parsed index between two runs.")
    refuses("guard_key_too_short", HoldoutGuard, b"short", ())
    refuses("guard_empty", HoldoutGuard, b"k" * 32, ())
    with TaskMemory(":memory:", guard=GUARD, clock=FakeClock()) as memory:
        refuses("holdout_content", memory.put, "t", "k", SEALED, author="writer", ttl_seconds=60)


def test_evaluation_references_are_opaque_and_exposure_is_permanent() -> None:
    with EvaluationRefs(":memory:") as refs:
        refs.register("wave1-0001", custodian="custodian", wave=1)
        refuses("evaluation_ref_unknown", refs.mark_exposed, "wave1-0001", custodian="someone")
        refs.mark_exposed("wave1-0001", custodian="custodian")
        refuses("evaluation_ref_exists", refs.register, "wave1-0001", custodian="custodian", wave=2)
        assert refs.state("wave1-0001") == "exposed"
        columns = {row["name"] for row in refs.db.execute("PRAGMA table_info(refs)")}
        assert columns == {"ref", "custodian", "wave", "state"}


# Register


def row(entry: str = "R001", **over: str) -> list[str]:
    fields = {
        **dict.fromkeys(register.RESOURCE_COLUMNS, ""),
        "Agent": "S1",
        "Wave": "1",
        "Source file": "resources.tsv",
        "Entry ID": entry,
        "Resource": "Synthetic spec",
        "Official URL": "https://example.org/spec/",
        "Version / revision": "v1",
        "License": "MIT",
        "Training rights": "GRANTED",
        **over,
    }
    return [fields[name] for name in register.RESOURCE_COLUMNS]


def read(*rows: list[str]) -> dict[str, Any]:
    return register.read_tab("resources", [list(register.RESOURCE_COLUMNS), *rows])


def test_register_rows_are_accounted_for_and_grant_nothing() -> None:
    result = read(
        row(),
        row(),
        row("R002"),
        row("R002", Resource="Other"),
        row("R003", Resource="=HYPERLINK(1)"),
        row(""),
        ["short"],
        row("R004", **{"Requirements / size": "-5"}),
    )
    assert [r["record_id"] for r in result["records"]] == ["S1:1:resources.tsv:R001", "S1:1:resources.tsv:R004"]
    assert [s["reason"] for s in result["staged"]] == [
        "repeated_row",
        "conflicting_identity",
        "conflicting_identity",
        "formula_cell",
        "identity_missing",
        "width_mismatch",
    ]
    assert len(result["records"]) + len(result["staged"]) == result["counts"]["rows"] == 8
    assert set(register.initial_rights(result["records"][0]["fields"]).values()) == {"unknown"}
    assert set(register.initial_rights({})) == set(Right)
    refuses("register_header_mismatch", register.read_tab, "resources", [["Agent"]])


def test_identity_is_proposed_from_exact_metadata_and_decided_by_a_person() -> None:
    records = read(
        row("R001"),
        row("R002", **{"Official URL": "https://EXAMPLE.org/spec"}),
        row("R003", **{"Version / revision": "v2"}),
        row("R004", **{"Official URL": "https://example.org/fork"}),
    )["records"]
    [proposal] = register.merge_proposals(records)
    assert [m[-4:] for m in proposal["members"]] == ["R001", "R002"]  # Same title alone (R004) proposes nothing.
    with store() as db:
        refuses("role_not_authorized", register.decide_identity, db, proposal, reviewer="writer", same=True)
        assert register.canonical_id(db, proposal["members"][1]) == proposal["members"][1]
        register.decide_identity(db, proposal, reviewer="reviewer", same=True)
        assert register.canonical_id(db, proposal["members"][1]) == proposal["members"][0]
        refuses("identity_already_decided", register.decide_identity, db, proposal, reviewer="reviewer", same=False)
        third = sorted([proposal["members"][1], "S1:1:resources.tsv:R009"])
        overlap = {"proposal_id": digest(third), "members": third}
        refuses("identity_already_mapped", register.decide_identity, db, overlap, reviewer="reviewer", same=True)
        refuses("proposal_invalid", register.decide_identity, db, {**overlap, "members": third[:1]},
                reviewer="reviewer", same=True)  # fmt: skip
        assert register.decide_identity(db, overlap, reviewer="reviewer", same=False) == ""
        assert register.canonical_id(db, third[1]) == third[1]


def test_a_register_that_is_too_long_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(register, "MAX_ROWS", 1)
    refuses("register_too_large", read, row(), row("R002"))


def test_exported_cells_cannot_run() -> None:
    assert register.inert_cell("=1+1") == "'=1+1"
    assert register.inert_cell(" @SUM(A1)") == "' @SUM(A1)"
    assert register.inert_cell("-12.5") == "-12.5"
    assert register.inert_cell("\u2014") == "\u2014"

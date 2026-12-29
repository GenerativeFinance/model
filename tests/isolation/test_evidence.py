"""The run journal, kept artifacts, and the comparison of a receipt with facts from elsewhere."""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from isolation.bench import FIXED, TEST_ID, Bench
from isolation.test_images import contract

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.policy.common import Denied
from gefi_model.policy.grants import Grant
from gefi_model.runner import journal as journal_module
from gefi_model.runner.artifacts import ArtifactStore
from gefi_model.runner.boundary import GUARANTEES, Boundary, GuestResult, TestDouble
from gefi_model.runner.evidence import Facts, verify_run
from gefi_model.runner.images import MOUNT_POINTS, Image
from gefi_model.runner.journal import Journal, RunKey
from gefi_model.runner.namespaces import NamespaceBackend
from gefi_model.runner.supervisor import RunRecord

Json = dict[str, Any]


def refused(code: str, call: Callable[..., Any], *args: Any) -> None:
    with pytest.raises(Denied) as caught:
        call(*args)
    assert caught.value.code == code


# Journal


@pytest.fixture
def journal(tmp_path: Path) -> Iterator[Journal]:
    made = Journal(tmp_path / "state")
    for number in range(3):
        run_id, _ = made.begin(key(number))
        if number < 2:
            made.finish(run_id, {"state": "exited", "number": number})
    yield made
    made.close()


def key(number: int) -> RunKey:
    return RunKey(f"r{number}", digest(number), "task-1", 1)


def edit(folder: Path, *statements: str) -> None:
    with sqlite3.connect(folder / "state/runs.sqlite3") as conn:
        for statement in statements:
            conn.execute(statement)
    conn.close()


FORGED = {"state": "exited", "number": 7}


def rewritten(request: str) -> str:
    text, identity = canonical_bytes(FORGED).decode(), digest(FORGED)
    return (
        f"UPDATE runs SET receipt = CAST('{text}' AS BLOB), receipt_digest = '{identity}'"  # noqa: S608 - fixed text
        f" WHERE request_id = '{request}'"
    )


EDITS = {
    "receipt": "UPDATE runs SET receipt = CAST('{}' AS BLOB) WHERE request_id = 'r0'",
    "receipt and its digest": rewritten("r0"),
    "reopened": "UPDATE runs SET receipt = NULL, receipt_digest = NULL WHERE request_id = 'r0'",
    "closed by hand": rewritten("r2"),
    "generation": "UPDATE runs SET fencing_token = 9 WHERE request_id = 'r0'",
    "request": "UPDATE runs SET request_digest = 'other' WHERE request_id = 'r0'",
    "run removed": "DELETE FROM runs WHERE request_id = 'r0'",
    "orphan removed": "DELETE FROM runs WHERE request_id = 'r2'",
    "link removed": "DELETE FROM chain WHERE seq = 2",
    "link changed": "UPDATE chain SET body = CAST(replace(CAST(body AS TEXT), 'task-1', 'x') AS BLOB) WHERE seq = 1",
    "link moved": "UPDATE chain SET run_id = (SELECT run_id FROM chain WHERE seq = 3) WHERE seq = 1",
    "link renumbered": "UPDATE chain SET seq = 9 WHERE seq = 5",
    "link garbled": "UPDATE chain SET body = x'ff' WHERE seq = 1",
    "link in another form": "UPDATE chain SET body = CAST(CAST(body AS TEXT) || ' ' AS BLOB) WHERE seq = 2",
    "link as text": "UPDATE chain SET body = CAST(body AS TEXT) WHERE seq = 2",
}


@pytest.mark.parametrize("name", EDITS)
def test_an_edited_journal_does_not_open_again(tmp_path: Path, journal: Journal, name: str) -> None:
    assert journal.verify() == journal.head()
    journal.close()
    edit(tmp_path, EDITS[name])
    refused("ledger_integrity_failed", Journal, tmp_path / "state")
    refused("ledger_integrity_failed", Journal, tmp_path / "state")  # and the first refusal gave the lock back


@pytest.mark.parametrize("name", ["receipt", "receipt and its digest", "reopened", "generation"])
def test_an_edit_while_it_is_open_is_noticed_when_the_receipt_is_read(
    tmp_path: Path, journal: Journal, name: str
) -> None:
    edit(tmp_path, EDITS[name])
    refused("ledger_integrity_failed", journal.receipt_of, digest(0))
    refused("ledger_integrity_failed", journal.begin, key(0))
    refused("ledger_integrity_failed", journal.verify)
    assert journal.receipt_of(digest(1)) == {"state": "exited", "number": 1}


def test_a_link_rewritten_with_its_own_digest_does_not_fit_the_next(tmp_path: Path, journal: Journal) -> None:
    journal.close()
    with sqlite3.connect(tmp_path / "state/runs.sqlite3") as conn:
        body = json.loads(conn.execute("SELECT body FROM chain WHERE seq = 1").fetchone()[0]) | {"task_id": "task-2"}
        conn.execute("UPDATE chain SET body = ?, digest = ? WHERE seq = 1", (canonical_bytes(body), digest(body)))
    conn.close()
    refused("ledger_integrity_failed", Journal, tmp_path / "state")


def test_a_run_and_its_link_edited_alike_are_noticed_when_read(tmp_path: Path, journal: Journal) -> None:
    changed = "CAST(replace(CAST(body AS TEXT), '\"fencing_token\":1', '\"fencing_token\":9') AS BLOB)"
    edit(tmp_path, EDITS["generation"], f"UPDATE chain SET body = {changed} WHERE seq = 2")  # noqa: S608 - fixed text
    refused("ledger_integrity_failed", journal.receipt_of, digest(0))


def test_only_a_noted_head_shows_a_cut_end(tmp_path: Path, journal: Journal) -> None:
    noted = journal.head()
    journal.begin(key(3))
    assert journal.verify(noted) == journal.head() != noted
    journal.close()
    edit(tmp_path, "DELETE FROM runs WHERE request_id IN ('r2', 'r3')", "DELETE FROM chain WHERE seq > 4")
    shorter = Journal(tmp_path / "state")
    assert shorter.verify() == shorter.head()
    refused("ledger_integrity_failed", shorter.verify, noted)
    shorter.close()


def test_a_journal_from_before_the_chain_is_taken_over_once(tmp_path: Path, journal: Journal) -> None:
    receipts = journal.receipts()
    journal.close()
    edit(tmp_path, "DROP TABLE chain")
    refused("ledger_integrity_failed", Journal, tmp_path / "state")  # a removed chain looks just the same
    adopted = Journal(tmp_path / "state", adopt=True)
    assert adopted.receipts() == receipts
    assert len(adopted.orphans()) == 1
    adopted.finish(adopted.orphans()[0][0], {"state": "refused"})
    adopted.verify()
    adopted.close()
    with sqlite3.connect(tmp_path / "state/runs.sqlite3") as conn:
        events = [json.loads(raw)["event"] for (raw,) in conn.execute("SELECT body FROM chain ORDER BY seq")]
    assert events == ["adopted", "adopted", "adopted", "closed"]
    Journal(tmp_path / "state").close()
    edit(tmp_path, "DROP TABLE chain", EDITS["receipt"])
    with pytest.raises(Denied, match="ledger_integrity_failed"):
        Journal(tmp_path / "state", adopt=True)


def test_a_run_that_ends_while_its_receipt_is_read_is_no_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Journal(tmp_path / "state")
    key = RunKey("r", "0" * 64, "t", 1)
    run_id, _ = held.begin(key)
    real = journal_module._facts
    ending: list[threading.Thread] = []

    def facts(conn: Any, asked: str) -> Any:
        """Another thread ends the run between the two reads. It has to wait until both are done."""
        if not ending:
            ending.append(threading.Thread(target=held.finish, args=(run_id, {"state": "exited"})))
            ending[0].start()
            ending[0].join(0.3)
        return real(conn, asked)

    monkeypatch.setattr(journal_module, "_facts", facts)
    assert held.receipt_of(key.request_digest) is None
    ending[0].join()
    assert held.receipt_of(key.request_digest) == {"state": "exited"}
    ending.clear()
    held.close()


def test_a_journal_that_is_no_database_refuses(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir(mode=0o700)
    (tmp_path / "state/runs.sqlite3").write_bytes(b"not a database, and long enough to be looked at " * 40)
    (tmp_path / "state/runs.sqlite3").chmod(0o600)
    refused("ledger_integrity_failed", Journal, tmp_path / "state")


# Artifacts


def receipt_for(artifacts: dict[str, bytes]) -> Json:
    return {"artifacts": [{"path": n, "sha256": sha256_hex(c), "bytes": len(c)} for n, c in artifacts.items()]}


def test_kept_artifacts_come_back_only_unchanged(tmp_path: Path) -> None:
    store, files = ArtifactStore(tmp_path / "kept"), {"tests.json": b"{}", "a/b": b"", "a/c": b"{}"}
    receipt = receipt_for(files)
    store.keep(receipt, files)
    store.keep(receipt, files)
    assert store.read(receipt) == files
    assert len(list((tmp_path / "kept").iterdir())) == 2
    place = tmp_path / "kept" / sha256_hex(b"{}")
    for change in (b"[]", b"{", b"{}\n", b"x" * 100):
        place.write_bytes(change)
        refused("artifact_integrity_failed", store.read, receipt)
    store.keep(receipt, files)
    assert store.read(receipt) == files, "keeping the right bytes again repairs the file"
    place.unlink()
    refused("artifact_integrity_failed", store.read, receipt)
    (tmp_path / "elsewhere").write_bytes(b"{}")
    place.symlink_to(tmp_path / "elsewhere")
    refused("artifact_integrity_failed", store.read, receipt)
    place.unlink()
    os.mkfifo(place)
    refused("artifact_integrity_failed", store.read, receipt)


def test_only_what_the_receipt_lists_is_kept(tmp_path: Path) -> None:
    store, receipt = ArtifactStore(tmp_path), receipt_for({"a": b"1"})
    store.keep(receipt, {"a": b"1"})
    changed: tuple[dict[str, bytes], ...] = ({}, {"a": b"2"}, {"b": b"1"}, {"a": b"1", "b": b"1"})
    for files in changed:
        refused("artifact_integrity_failed", store.keep, receipt, files)
    for size in (0, 2):
        refused("artifact_integrity_failed", store.read, {"artifacts": [receipt["artifacts"][0] | {"bytes": size}]})
    receipt["artifacts"][0]["path"] = "../a"
    store.keep(receipt, {"../a": b"1"})
    refused("path_malformed", store.read, receipt)
    receipt["artifacts"][0]["sha256"] = "../../etc/passwd"
    refused("identity_malformed", store.read, receipt)


def test_artifact_read_refuses_duplicate_paths_and_non_file_content(tmp_path: Path) -> None:
    store, receipt = ArtifactStore(tmp_path), receipt_for({"a": b"1"})
    store.keep(receipt, {"a": b"1"})
    item = receipt["artifacts"][0]
    refused("artifact_integrity_failed", store.read, {"artifacts": [item, item]})
    place = tmp_path / item["sha256"]
    place.unlink()
    place.mkdir()
    refused("artifact_integrity_failed", store.read, receipt)


# Evidence


@dataclass
class Case:
    bench: Bench
    record: RunRecord
    facts: Facts

    def verdict(self, receipt: Json | None = None, **facts: Any) -> tuple[str, set[str]]:
        found = verify_run(receipt or self.record.receipt, replace(self.facts, **facts))
        assert found.qualifies is False
        assert found.integration == "mock"
        notes = found.contradictions if found.verdict == "contradicted" else found.missing
        return found.verdict, {item.code for item in notes}


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Case]:
    """One run on a double that poses as the prototype, so that a complete receipt can be made anywhere."""
    monkeypatch.setattr(TestDouble, "boundary", Boundary.SHARED_KERNEL)
    monkeypatch.setattr(TestDouble, "prove", lambda _: frozenset(GUARANTEES))
    root = tmp_path / "image"
    for name in MOUNT_POINTS:
        (root / name).mkdir(parents=True)
    report = json.dumps({TEST_ID: "passed"}).encode()
    result = GuestResult(
        "exited", 0, b"ok\n", artifacts={"tests.json": report}, wall_ms=5, cpu_ms=3, peak_memory_bytes=9
    )
    bench = Bench(tmp_path, TestDouble(lambda spec, stop: result), root)
    yield run_once(bench, root)
    bench.supervisor.close()


def run_once(bench: Bench, root: Path) -> Case:
    """One approved run, and every fact about it taken from where it is kept and not from the receipt."""
    bench.image = Image(bench.image.digest, "synthetic_fixture", None, contract(root, packages=[], locks=[]))
    bench.restart()
    manifest = bench.manifest()
    ticket_id = bench.ticket({"app/calc.py": FIXED}, manifest)
    record = bench.supervisor.run(bench.key(), ticket_id, manifest)
    with bench.world.ledger.connect() as conn:
        ticket = json.loads(conn.execute("SELECT body FROM tickets").fetchone()[0])
        grant = Grant.model_validate_json(conn.execute("SELECT body FROM grants").fetchone()[0])
    candidate = bench.world.broker.candidate(bench.world.caller, grant.digest(), sha256_hex(manifest))["manifest"]
    facts = Facts(
        grant=grant,
        ticket=ticket,
        candidate=candidate,
        test_manifest=manifest,
        command_digest=bench.catalogue.digest("unit-tests"),
        image_digest=bench.image.digest,
        image_contract=bench.image.contract,
        artifacts=record.artifacts,
        log=record.log,
        journal=bench.supervisor.journal,
        noted_head=bench.supervisor.journal.head(),
    )
    return Case(bench, record, facts)


def test_a_real_contained_run_is_verified_from_its_ledger_files(
    folder: Path, root: Path, backend: NamespaceBackend
) -> None:
    bench = Bench(folder, backend, root)
    bench.edits = {"budget.wall_seconds": 20}
    case = run_once(bench, root)
    store = ArtifactStore(folder / "kept")
    store.keep(case.record.receipt, case.record.artifacts)
    assert case.record.receipt["boundary"] == "shared_kernel"
    assert case.verdict(artifacts=store.read(case.record.receipt)) == ("verified", set())
    bench.supervisor.close()


def test_a_receipt_that_agrees_with_every_fact_is_verified(case: Case) -> None:
    assert case.verdict() == ("verified", set())


@pytest.mark.parametrize("name", list(Facts.__dataclass_fields__))
def test_a_fact_that_nobody_supplied_leaves_it_incomplete(case: Case, name: str) -> None:
    missing = {"command_digest": "command_missing", "image_digest": "image_missing"}.get(name, f"{name}_missing")
    verdict, codes = case.verdict(**{name: None})
    assert (verdict, missing in codes) == ("incomplete", True)


def _set(path: str, value: Any) -> Callable[[Json], None]:
    def change(receipt: Json) -> None:
        *folders, last = path.split(".")
        for folder in folders:
            receipt = receipt[int(folder)] if isinstance(receipt, list) else receipt[folder]
        receipt[last] = value

    return change


def _drop(name: str) -> Callable[[Json], None]:
    return lambda receipt: receipt.pop(name)


def _harness_failed(receipt: Json) -> None:
    receipt["exit_code"], receipt["tests"][0]["outcome"] = 3, "failed"


X = "e" * 64
FORGERIES: list[tuple[str, Callable[[Json], None], str]] = [
    ("grant", _set("grant_digest", X), "grant_differs"),
    ("ticket", _set("ticket_sha256", X), "ticket_differs"),
    ("reviewer", _set("reviewer", "agent-1"), "outside_grant"),
    ("command", _set("command", "lint"), "outside_grant"),
    ("command digest", _set("command_digest", X), "command_differs"),
    ("candidate", _set("candidate.base_sha", "b" * 40), "candidate_differs"),
    ("candidate digest", _set("candidate_digest", X), "candidate_differs"),
    ("tests", _set("test_manifest_digest", X), "tests_differ"),
    ("test name", _set("tests.0.test_id", "other"), "tests_differ"),
    ("no tests", _set("tests", []), "tests_differ"),
    ("outcome", _set("tests.0.outcome", "skipped"), "outcome_differs"),
    ("failed", _set("tests.0.outcome", "failed"), "outcome_differs"),
    ("exit code", _set("exit_code", 1), "outcome_differs"),
    ("exit code of no harness", _harness_failed, "outcome_differs"),
    ("other witness", _set("tests_reported_by", "supervisor"), "witness_overstated"),
    ("image", _set("image_digest", X), "image_differs"),
    ("image contract", _set("image_contract_digest", None), "image_differs"),
    ("harness", _set("harness", "node-test"), "image_differs"),
    ("proof left out", _set("guarantees_proven", ["no_network"]), "containment_unproven"),
    ("certified", _set("boundary", "certified_vm"), "boundary_overstated"),
    ("not synthetic", _set("synthetic", False), "boundary_overstated"),
    ("other boundary", _set("boundary", "vault"), "receipt_malformed"),
    ("log", _set("log.sha256", X), "log_differs"),
    ("artifact", _set("artifacts.0.sha256", X), "artifacts_differ"),
    ("artifact added", lambda r: r["artifacts"].append(r["artifacts"][0]), "artifacts_differ"),
    ("wall", _set("usage.wall_ms", 12_001), "limit_ignored"),
    ("cpu", _set("usage.cpu_ms", 7_001), "limit_ignored"),
    ("memory", _set("usage.peak_memory_bytes", 2**29), "limit_ignored"),
    ("log size", _set("log.bytes", 2**20), "limit_ignored"),
    ("early", _set("started_at", "2026-12-24T11:00:00Z"), "outside_grant"),
    ("backwards", _set("finished_at", "2026-12-24T11:59:59Z"), "times_impossible"),
    ("stopped with result", _set("state", "wall_exceeded"), "result_after_stop"),
    ("unknown end", _set("state", "fine"), "result_after_stop"),
    ("refused with result", _set("state", "refused"), "refusal_with_result"),
    ("field gone", _drop("usage"), "receipt_malformed"),
    ("contract", _set("contract", "gefi.model.run-receipt.v9"), "receipt_malformed"),
    ("only the time", _set("finished_at", "2026-12-24T12:00:01Z"), "receipt_not_in_journal"),
]


@pytest.mark.parametrize(("change", "code"), [f[1:] for f in FORGERIES], ids=[f[0] for f in FORGERIES])
def test_a_forged_receipt_is_contradicted_even_without_the_journal(
    case: Case, change: Callable[[Json], None], code: str
) -> None:
    forged = copy.deepcopy(case.record.receipt)
    change(forged)
    verdict, codes = case.verdict(forged)
    assert (verdict, {code, "receipt_not_in_journal"} - codes) == ("contradicted", set())
    if code != "receipt_not_in_journal":
        assert code in case.verdict(forged, journal=None)[1]


def test_an_exit_code_that_no_harness_gives_contradicts_every_outcome(case: Case) -> None:
    receipt = copy.deepcopy(case.record.receipt)
    _harness_failed(receipt)
    assert case.verdict(receipt, journal=None, artifacts=None) == ("contradicted", {"outcome_differs"})


@pytest.mark.parametrize("name", ["wall_ms", "cpu_ms", "peak_memory_bytes"])
def test_a_use_that_nobody_measured_is_not_below_its_limit(case: Case, name: str) -> None:
    receipt = copy.deepcopy(case.record.receipt)
    receipt["usage"][name] = None
    assert case.verdict(receipt, journal=None) == ("incomplete", {"journal_missing", "usage_missing"})


def test_changed_facts_are_noticed_too(case: Case) -> None:
    ticket = dict(case.facts.ticket or {})
    assert case.verdict(ticket=ticket | {"reviewer": "reviewer-2"})[1] == {"ticket_differs"}
    assert case.verdict(artifacts={"tests.json": b"{}"})[1] == {"artifacts_differ"}
    assert case.verdict(log=b"other")[1] == {"log_differs"}
    assert case.verdict(noted_head=X)[1] == {"journal_broken"}
    assert case.verdict(candidate={})[1] == {"candidate_differs"}


def test_a_refusal_is_verified_as_a_refusal(case: Case) -> None:
    manifest = case.bench.manifest()
    record = case.bench.supervisor.run(case.bench.key("request-2"), "0" * 64, manifest)
    assert record.receipt["reason"] == "ticket_unknown"
    assert case.verdict(record.receipt)[0] == "verified"
    assert case.verdict(record.receipt | {"tests": [{"test_id": TEST_ID, "outcome": "passed"}]})[0] == "contradicted"


def test_a_test_double_never_gives_a_verified_run(case: Case) -> None:
    receipt = case.record.receipt | {"boundary": "test_double", "guarantees_proven": []}
    verdict, codes = case.verdict(receipt, journal=None)
    assert (verdict, "containment_missing" in codes) == ("incomplete", True)

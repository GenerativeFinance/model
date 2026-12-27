"""The specialist stays off. Stories, interruptions and faults that the rehearsal has to notice."""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

from gefi_model.contracts.receipts import QualificationReceipt
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.specialist import pack, rehearsal, simulator
from gefi_model.evaluation.specialist.simulator import Release, World

BOOK = rehearsal.book()
PACKS = rehearsal.packs(BOOK)
OWN = {ref: digest(p) for ref, p in PACKS.items()}


@pytest.fixture(autouse=True)
def _nothing_leaves_the_process(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("the rehearsal tried to reach something real")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)


def fresh(folder: Path, name: str = "j") -> Release:
    return Release(folder / name, PACKS.values(), World())


def running(folder: Path) -> Release:
    release = fresh(folder)
    rehearsal.perform(release, {"do": "allow", "pack": "g1"}, BOOK)
    assert release.deploy(OWN["g1"], "operator-1")["state"] == "active"
    return release


def test_every_story_in_both_orders() -> None:
    first, second = rehearsal.run(), rehearsal.run(reverse=True)
    assert [r for r in first["rows"] if r["problems"]] == []
    assert first["rows"] == second["rows"]
    assert (first["integration"], first["real_models_called"], first["deployment"]) == ("mock", 0, "denied")


def test_a_refused_story_never_calls_the_model() -> None:
    calls = {r["case_id"][:3]: r["calls"] for r in rehearsal.run()["rows"]}
    refused = ["R01", "R02", "R03", "R04", "R05", "R06", "R07", "R08", "R09", "R10", "R11", "R14", "R15", "R19", "R22"]
    assert {calls[c] for c in refused} == {0}


def test_every_interruption_ends_like_an_undisturbed_run() -> None:
    result = rehearsal.interruptions()
    assert result["problems"] == []
    assert result["interruptions"] == 3 * result["writes"] >= 100
    assert result["most_answers_lost_by_one"] == 1


def test_a_second_operator_repeats_the_rollback_from_the_manifest(tmp_path: Path) -> None:
    assert rehearsal.second_operator()["state"] == "passed"
    case = next(c for c in BOOK["cases"] if c["case_id"] == BOOK["rollback_case"])
    release, _ = rehearsal.story(case, BOOK, tmp_path)
    manifest = rehearsal.rollback_manifest(release)
    assert (manifest["from"], manifest["to"]) == (None, OWN["g1"])  # the second one was already off
    with pytest.raises(EvalError) as error:
        rehearsal.reproduce({**manifest, "to": OWN["g2"]}, "operator-2", tmp_path)
    assert error.value.code == "rollback_manifest_altered"
    # Without the decision about the rollback, the other operator is refused as well.
    body = {k: v for k, v in manifest.items() if k != "digest"}
    body["records"] = [r for r in body["records"] if r["kind"] != "rollback"]
    again = rehearsal.reproduce({**body, "digest": digest(body)}, "operator-2", tmp_path)
    assert (again["state"], again["outcome"]["reasons"]) == ("failed", ["rollback:missing"])


def _skips(name: str) -> Any:
    real = getattr(Release, name)

    def faulty(self: Release, *args: Any) -> Any:
        found = real(self, *args)
        return [r for r in found if not r.startswith(("claim", "withdrawn"))]

    return faulty


def _forgets_open_requests(self: Release) -> dict[str, Any]:
    self.state.requests = {k: r for k, r in self.state.requests.items() if r["state"] != "reserved"}
    self._settle()
    return {}


def _believes_the_runtime(self: Release, own: str, why: str) -> dict[str, Any]:
    for part in pack.PARTS:
        wanted = self.packs[own]["parts"][part]
        self._write("loaded", part=part, digest=self.world.serves.get(wanted, wanted))
    self._write("activated", pack=own)
    return {"state": "active", "pack": own}


def _activates_first(self: Release, own: str, why: str) -> dict[str, Any]:
    self._write("activated", pack=own)
    for part in pack.PARTS:
        self._write("loaded", part=part, digest=self.packs[own]["parts"][part])
    return {"state": "active", "pack": own}


@pytest.mark.parametrize(
    ("name", "fault", "seen_by"),
    [
        ("refusals", _skips("refusals"), "stories"),
        ("_finish", _believes_the_runtime, "stories"),
        ("_finish", _activates_first, "interruptions"),
        ("recover", _forgets_open_requests, "interruptions"),
        ("spent", lambda self, own: {"calls": 0, "cost_microusd": 0}, "stories"),
    ],
)
def test_a_broken_simulator_is_noticed(name: str, fault: Any, seen_by: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Release, name, fault)
    found = rehearsal.run() if seen_by == "stories" else rehearsal.interruptions()
    assert found["state"] == "failed"


def test_the_same_claim_is_not_reactivated_between_withdrawal_and_invalidation(tmp_path: Path) -> None:
    release = running(tmp_path)
    rehearsal.perform(release, {"do": "allow", "pack": "g2"}, BOOK)
    release.crash = (len(release.events), "after")
    with pytest.raises(simulator.Interrupted):
        release.withdraw(PACKS["g3"]["parts"]["image"], "operator-1")  # nothing running rests on this one
    again = Release(release.path, PACKS.values(), release.world)
    assert again.deploy(OWN["g2"], "operator-1")["reasons"] == ["claims_not_yet_invalidated"]
    again.recover()
    assert again.deploy(OWN["g2"], "operator-1")["state"] == "active"


def test_a_real_record_or_a_remote_pack_has_no_place_here(tmp_path: Path) -> None:
    release = fresh(tmp_path)
    with pytest.raises(EvalError) as error:
        release.record({**rehearsal.record("approval", OWN["g1"]), "simulated": False})
    assert error.value.code == "real_record_refused"
    for change in ({"execution": "remote"}, {"remote_fallback": True}):
        with pytest.raises(EvalError) as error:
            Release(tmp_path / "other", [{**PACKS["g1"], **change}], World())
        assert error.value.code == "remote_execution_not_permitted"


def test_approval_and_deployment_do_not_stand_in_for_each_other(tmp_path: Path) -> None:
    for left_out in pack.DECISIONS:
        release = fresh(tmp_path, left_out)
        rehearsal.perform(release, {"do": "allow", "pack": "g1", "without": [left_out], "also": ["rollback"]}, BOOK)
        assert release.deploy(OWN["g1"], "operator-1")["reasons"] == [f"{left_out}:missing"]


def test_one_changed_part_is_another_release(tmp_path: Path) -> None:
    changed = {**PACKS["g1"], "region": "synthetic-region-b"}
    release = Release(tmp_path / "j", [PACKS["g1"], changed], World())
    rehearsal.perform(release, {"do": "allow", "pack": "g1"}, BOOK)
    assert len(release.deploy(digest(changed), "operator-1")["reasons"]) == 6
    assert release.deploy("0" * 64, "operator-1")["reasons"] == ["pack_unknown"]


def test_an_expired_record_beside_its_replacement(tmp_path: Path) -> None:
    release = fresh(tmp_path)
    old = {"security": {"valid_until": "2040-01-01T00:00:00Z"}}
    rehearsal.perform(release, {"do": "allow", "pack": "g1", "changes": old}, BOOK)
    assert release.deploy(OWN["g1"], "operator-1")["reasons"] == ["security:not_valid_now"]
    release.record(rehearsal.record("security", OWN["g1"]))
    assert release.deploy(OWN["g1"], "operator-1")["state"] == "active"


def test_an_altered_journal_stops_and_a_torn_line_does_not(tmp_path: Path) -> None:
    release = running(tmp_path)
    whole = release.path.read_text()
    release.path.write_text(whole + '{"n":')
    assert Release(release.path, PACKS.values(), World()).recover()["torn_line_removed"] is True
    assert release.path.read_text() == whole
    lines = whole.splitlines(keepends=True)
    for bad in (
        whole.replace("operator-1", "operator-9"),
        "".join(lines[:2] + lines[3:]),
        "".join([lines[1], lines[0], *lines[2:]]),
        "[]\n",
    ):
        release.path.write_text(bad)
        with pytest.raises(EvalError) as error:
            Release(release.path, PACKS.values(), World())
        assert error.value.code == "journal_altered"


def test_figures_are_simulated_proposals() -> None:
    result = rehearsal.measure()
    # 4000 + 9000 + 50 + 700 for the parts and 200 for the check.
    assert result["found"]["restoration_ms"] == 13_950
    assert (result["clock"], result["budgets_approved"], result["real_latency"]) == ("simulated", False, "not_measured")


def _register(result: str = "passed") -> dict[str, Any]:
    return {"rows": [{"id": "P0-x", "priority": "P0", "result": result}, {"id": "P2-y", "priority": "P2"}]}


def test_readiness_stays_disabled_even_with_all_that_can_be_shown() -> None:
    now = "2040-06-01T00:00:00Z"
    real = QualificationReceipt.model_validate_json(
        json.dumps(
            {
                "receipt_id": "invented",
                "subject": {"kind": "specialist", "id": "synthetic", "digest": OWN["g1"]},
                "owner": {"id": "synthetic-owner", "kind": "human"},
                "evaluator": {"id": "synthetic-evaluator", "kind": "human"},
                "suite_id": pack.SUITE,
                "suite_digest": "0" * 64,
                "outcome": "qualified",
                "metrics": [{"name": "m", "numerator": 1, "denominator": 1}],
                "evidence_class": "synthetic_benchmark",
                "integration": "integrated",
                "valid_from": "2040-01-01T00:00:00Z",
                "valid_until": "2041-01-01T00:00:00Z",
            }
        )
    )
    none = pack.readiness(_register("not_run"), PACKS["g1"], now=now)
    some = pack.readiness(_register(), PACKS["g1"], [real], now=now)
    other = pack.readiness(_register(), PACKS["g2"], [real], now=now)
    late = pack.readiness(_register(), PACKS["g1"], [real], now="2042-01-01T00:00:00Z")
    assert {"gate:P0-x:not_run", "scientific:missing"} <= set(none["blockers"])
    assert not [b for b in some["blockers"] if b.startswith(("gate", "scientific"))]
    assert "scientific:missing" in other["blockers"]
    assert "scientific:not_qualified" in late["blockers"]
    for found in (none, some):
        assert (found["state"], found["deployment"], found["qualified"]) == ("disabled", "denied", False)
        assert "real_execution:not_implemented" in found["blockers"]

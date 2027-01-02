"""What is missing before a specialist may be rehearsed, measured or used. integration: mock"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from gefi_model.cli import main
from gefi_model.config import Settings
from gefi_model.contracts import EvidenceClass, Integration
from gefi_model.controller import readiness
from gefi_model.controller.readiness import EVIDENCE, Local, ReadinessEvidence, RunTimings, Subject, report, timings
from gefi_model.controller.specialist_run import RunStore
from gefi_model.errors import GefiModelError
from gefi_model.plugins import specialist_readiness as command
from gefi_model.plugins import specialist_rehearsal as rehearsal

Json = dict[str, Any]
NOW = "2026-12-28T10:00:00Z"
SUBJECT = Subject(model="1" * 64, host="2" * 64, tenant="tenant-a", protocol="3" * 64, revision="4" * 40)
HERE = [Local("package_assets", None, "Nothing.")]
FIELDS = ("model", "host", "tenant", "protocol", "revision")


def evidence(name: str, mode: readiness.Mode = "use", **new: Any) -> ReadinessEvidence:
    need = next(need for need in EVIDENCE[mode] if need.name == name)
    wire = {
        "requirement": name,
        "producer": f"producer-of-{name}",
        **{field: getattr(SUBJECT, field) if field in need.about else None for field in FIELDS},
        "verdict": "yes",
        "evidence_class": None if need.kind == "decision" else "reproduced",
        "integration": "integrated",
        "receipt": "5" * 64,
        "issued_at": "2026-12-27T00:00:00Z",
        "expires_at": "2027-01-27T00:00:00Z",
    }
    return ReadinessEvidence.model_validate({**wire, **new}, strict=False)


def whole(mode: readiness.Mode) -> list[ReadinessEvidence]:
    return [evidence(need.name, mode) for need in EVIDENCE[mode]]


GOOD = {need.name: lambda _: True for mode in readiness.MODES for need in EVIDENCE[mode]}


def line(
    name: str, given: list[ReadinessEvidence], mode: readiness.Mode = "use", **more: Any
) -> tuple[str, str | None]:
    found = report(mode, NOW, HERE, subject=SUBJECT, evidence=given, **{"verify": GOOD, **more})
    check = next(check for check in found.checks if check.requirement == name)
    return check.state, check.reason


def test_the_three_questions_have_their_own_lists() -> None:
    names = {mode: [need.name for need in EVIDENCE[mode]] for mode in readiness.MODES}
    assert names["rehearse"] == []
    # What only a measurement can give must not be asked for before the first one, or nobody ever begins.
    assert not {"measurement", "scientific_assessment", "use_approval"} & set(names["benchmark"])
    assert {"measurement", "scientific_assessment", "use_approval", "product_engine"} <= set(names["use"])
    assert not {"use_approval"} & set(names["benchmark"])
    # Reading asks for no cloud account and for no right to write.
    assert not [name for mode in names.values() for name in mode if "patch" in name or "cloud" in name]


def test_everything_there_is_still_no_permission() -> None:
    for mode in ("benchmark", "use"):
        found = report(mode, NOW, HERE, subject=SUBJECT, evidence=whole(mode), verify=GOOD)
        assert (found.state, found.permits) == ("nothing_missing", "nothing")
    measured = report("use", NOW, HERE, subject=SUBJECT, evidence=whole("benchmark"), verify=GOOD)
    assert measured.state == "blocked", "what allows a measurement allows no use"
    assert report("rehearse", NOW, HERE).state == "nothing_missing"


@pytest.mark.parametrize("name", [need.name for need in EVIDENCE["use"]])
@pytest.mark.parametrize(
    ("change", "state", "reason"),
    [
        ({"expires_at": NOW}, "refused", "evidence_expired"),
        ({"issued_at": "2026-12-29T00:00:00Z"}, "refused", "evidence_from_the_future"),
        ({"integration": "mock"}, "refused", "evidence_is_a_mock"),
        ({"verdict": "no"}, "refused", "producer_says_no"),
        ({"model": "9" * 64}, "refused", "evidence_of_another_model"),
        ({"host": "9" * 64}, "refused", "evidence_of_another_host"),
        ({"tenant": "tenant-b"}, "refused", "evidence_of_another_tenant"),
        ({"protocol": "9" * 64}, "refused", "evidence_of_another_protocol"),
        ({"revision": "9" * 40}, "refused", "evidence_of_another_revision"),
        ({}, "held", None),
    ],
)
def test_evidence_that_does_not_hold(name: str, change: Json, state: str, reason: str | None) -> None:
    others = [item for item in whole("use") if item.requirement != name]
    assert line(name, [*others, evidence(name, **change)]) == (state, reason)


@pytest.mark.parametrize("name", [need.name for need in EVIDENCE["use"]])
def test_missing_unnamed_edited_and_unchecked_evidence(name: str) -> None:
    need = next(need for need in EVIDENCE["use"] if need.name == name)
    assert line(name, []) == ("missing", "evidence_missing")
    for field in need.about:
        assert line(name, [evidence(name, "use", **{field: None})]) == ("refused", f"evidence_without_{field}")
    assert line(name, [evidence(name)], verify={name: lambda _: False}) == ("refused", "evidence_altered")
    assert line(name, [evidence(name)], verify={name: lambda _: 1}) == ("refused", "evidence_altered")
    assert line(name, [evidence(name)], verify=None) == ("unavailable", "evidence_not_verified")

    def away(_: ReadinessEvidence) -> bool:
        raise OSError

    assert line(name, [evidence(name)], verify={name: away}) == ("unavailable", "verifier_unavailable")


@pytest.mark.parametrize("weak", [item for item in EvidenceClass if item not in readiness.REAL])
def test_a_weaker_class_is_no_measurement(weak: EvidenceClass) -> None:
    assert line("measurement", [evidence("measurement", evidence_class=weak)]) == ("refused", "evidence_class_too_low")
    assert line("measurement", [evidence("measurement", evidence_class=None)])[1] == "evidence_of_another_kind"
    assert (
        line("use_approval", [evidence("use_approval", evidence_class="reproduced")])[1] == "evidence_of_another_kind"
    )


def test_a_newer_no_ends_an_older_yes_and_other_subjects_do_not_hide_it() -> None:
    old = evidence("model_clearance")
    no = evidence("model_clearance", verdict="no", issued_at="2026-12-27T10:00:00Z")
    other = evidence("model_clearance", model="9" * 64, issued_at="2026-12-27T20:00:00Z")
    later = evidence("model_clearance", verdict="no", issued_at="2026-12-29T00:00:00Z")
    assert line("model_clearance", [old, no])[1] == "producer_says_no"
    assert line("model_clearance", [no, old, other])[1] == "producer_says_no"
    assert line("model_clearance", [old, other, later]) == ("held", None)
    same = evidence("model_clearance", verdict="no")
    assert line("model_clearance", [old, same])[1] == line("model_clearance", [same, old])[1] == "producer_says_no"


def test_a_report_needs_a_subject_and_a_look_at_this_installation() -> None:
    with pytest.raises(GefiModelError, match="subject_required"):
        report("use", NOW, HERE)
    with pytest.raises(GefiModelError, match="subject_required"):
        report("rehearse", NOW, HERE, subject=SUBJECT)
    with pytest.raises(GefiModelError, match="local_checks_missing"):
        report("rehearse", NOW, [])


# Times


def record(*samples: tuple[str, int, int], producer: str = "a", memory: int | None = 5, **new: Any) -> RunTimings:
    rows = [
        {"stage": s, "basis": "measured", "begin_ms": b, "end_ms": e, "peak_memory_kib": memory} for s, b, e in samples
    ]
    wire = {
        "run_key": "run-1", "producer": producer, "integration": "integrated", "samples": rows, "accepted": None,
        "cost_microusd": None,
    }  # fmt: skip
    return RunTimings.model_validate({**wire, **new}, strict=False)


def test_stages_that_overlap_count_once() -> None:
    cold = timings("run-1", [record(("model_load", 0, 1000), ("retrieval", 200, 700), ("inference", 1000, 1500))])
    assert [cold["stages"][s]["measured_ms"] for s in ("model_load", "retrieval", "inference")] == [1000, 500, 500]
    assert (cold["busy_ms"], cold["elapsed_ms"], cold["shared_ms"]) == (1500, 1500, 500)
    warm = timings("run-1", [record(("retrieval", 0, 500), ("inference", 600, 1100))])
    assert (warm["busy_ms"], warm["elapsed_ms"], warm["shared_ms"]) == (1000, 1100, 0)
    assert "model_load" in warm["unknown_stages"]
    assert warm["stages"]["model_load"]["measured_ms"] is None


def test_the_same_stage_twice_at_once_counts_once() -> None:
    found = timings("run-1", [record(("tool", 0, 100), ("tool", 50, 150), ("tool", 20, 30), ("tool", 300, 310))])
    assert (found["stages"]["tool"]["measured_ms"], found["busy_ms"]) == (160, 160)


def test_estimates_stay_apart_from_what_was_measured() -> None:
    mixed = record(("inference", 0, 100)).to_wire()
    mixed["samples"].append(
        {"stage": "queue", "basis": "estimated", "begin_ms": 0, "end_ms": 900, "peak_memory_kib": 99}
    )
    found = timings("run-1", [RunTimings.model_validate(mixed, strict=False)])
    assert found["stages"]["queue"] == {"measured_ms": None, "estimated_ms": 900, "peak_memory_kib": None}
    assert found["busy_ms"] == 100
    assert "queue" not in found["unknown_stages"]


def test_what_nobody_knows_stays_unknown() -> None:
    nothing = timings("run-1", [record()])
    assert (nothing["busy_ms"], nothing["elapsed_ms"], nothing["cost_microusd"]) == (None, None, None)
    some = record(("tool", 0, 1)).to_wire()
    some["samples"].append({"stage": "tool", "basis": "measured", "begin_ms": 1, "end_ms": 2, "peak_memory_kib": None})
    found = timings("run-1", [RunTimings.model_validate(some, strict=False)])
    assert found["stages"]["tool"]["peak_memory_kib"] is None
    half = timings("run-1", [record(cost_microusd=5, accepted=1), record(producer="b")])
    assert (half["cost_microusd"], half["cost_per_accepted_microusd"]) == (None, None)


def test_no_accepted_task_has_no_price_per_task() -> None:
    none = timings("run-1", [record(cost_microusd=10, accepted=0)])
    assert (none["cost_microusd"], none["accepted"], none["cost_per_accepted_microusd"]) == (10, 0, None)
    two = timings("run-1", [record(cost_microusd=10, accepted=2), record(producer="b", cost_microusd=0)])
    assert two["cost_per_accepted_microusd"] == 5
    assert timings("run-1", [record(), record(producer="b", integration="mock")])["integration"] == "mock"


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ([], "timings_missing"),
        ([record(run_key="run-2")], "timings_of_another_run"),
        ([record(), record()], "timings_twice"),
        ([record(accepted=1), record(producer="b", accepted=1)], "acceptance_twice"),
    ],
)
def test_records_that_do_not_belong_together(given: list[RunTimings], code: str) -> None:
    with pytest.raises(GefiModelError) as caught:
        timings("run-1", given)
    assert caught.value.code == code


# The command


def call(capsys: pytest.CaptureFixture[str], config: Path, *words: str) -> tuple[int, Json]:
    code = main(["--config", str(config), "specialist-readiness", *words])
    text = capsys.readouterr()
    found: Json = json.loads(text.out or text.err)
    return code, found.get("error", found)


def test_a_clean_checkout_lists_what_to_do_and_leaves_nothing_behind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("socket.socket", None)  # Any connection would fail loudly.
    config = tmp_path / "c.toml"
    config.write_text(f'state_dir = "{tmp_path / "state"}"\n')
    code, found = call(capsys, config, "check", "rehearse")
    assert (code, [item["reason"] for item in found["to_do"]]) == (1, ["operator_missing"])
    config.write_text(f'state_dir = "{tmp_path / "state"}"\noperators = ["operator-1"]\n')
    assert call(capsys, config, "check", "rehearse")[0] == 0
    subject = tmp_path / "subject.json"
    subject.write_text(json.dumps(SUBJECT.to_wire()))
    paper = tmp_path / "evidence.json"
    paper.write_text(json.dumps(evidence("model_clearance").to_wire()))
    code, found = call(capsys, config, "check", "benchmark", "--subject", str(subject), "--evidence", str(paper))
    reasons = {item["requirement"]: item["reason"] for item in found["to_do"]}
    assert code == 1
    assert reasons["model_clearance"] == "evidence_not_verified"
    assert reasons["approved_local_backend"] == "specialist_backend_unavailable"
    assert {reasons[need.name] for need in EVIDENCE["benchmark"][1:]} == {"evidence_missing"}
    assert all(item["next"] and item["who"] for item in found["to_do"])
    assert call(capsys, config, "check", "use")[1]["code"] == "subject_required"
    subject.write_text("{}")
    assert call(capsys, config, "check", "use", "--subject", str(subject))[1]["code"] == "subject_malformed"
    assert not (tmp_path / "state").exists()


def test_what_is_wrong_with_this_installation_is_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "state"
    settings = Settings(state_dir=folder, operators=("operator-1",))

    def problems() -> list[str | None]:
        return [item.problem for item in command.local(settings, "rehearse") if item.problem]

    assert problems() == []
    store = RunStore(folder / command.STORE)
    store.disable(True)
    store.close()
    assert problems() == ["specialist_runs_disabled"]
    folder.chmod(0o750)
    assert problems() == ["private_state_unsafe", "specialist_runs_disabled"]
    folder.chmod(0o700)
    (folder / command.STORE).write_bytes(b"no database" * 400)
    assert problems() == ["run_store_unreadable"]
    (folder / command.STORE).unlink()
    monkeypatch.setattr("gefi_model.evaluation.corporate.reference.answer", lambda *_: {"error": "BROKEN"})
    monkeypatch.setattr(rehearsal, "ASSET", "none.json")
    assert problems() == ["package_asset_missing", "reference_engine_wrong"]


def test_the_times_of_a_rehearsal_can_be_joined(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    made = rehearsal.timings("run-1", {"rights": 8, "calculation": 7, "inference": 2}, Integration.MOCK)
    path = tmp_path / "t.json"
    path.write_text(json.dumps(made.to_wire()))

    config = tmp_path / "c.toml"
    config.write_text("")
    code, found = call(capsys, config, "timings", "run-1", str(path))
    assert (code, found["busy_ms"], found["integration"], found["cost_microusd"]) == (0, 17, "mock", None)
    assert found["unknown_stages"] == ["queue", "model_load", "reviewer", "retry"]
    path.write_text(json.dumps(evidence("measurement").to_wire()))
    assert call(capsys, config, "timings", "run-1", str(path))[1]["code"] == "document_unexpected"


def test_only_a_measurement_and_a_use_need_the_check_of_explanations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    found = {mode: [i.problem for i in command.local(Settings(), mode) if i.name == "explanation_check"]
             for mode in readiness.MODES}  # fmt: skip
    assert found == {"rehearse": [], "benchmark": ["validator_missing"], "use": ["validator_missing"]}


def test_the_store_is_only_read(tmp_path: Path) -> None:
    folder = tmp_path / "state"
    RunStore(folder / command.STORE).close()
    before = (folder / command.STORE).read_bytes()
    command.local(Settings(state_dir=folder), "use")
    assert (folder / command.STORE).read_bytes() == before
    assert [item.name for item in folder.iterdir()] == [command.STORE]
    with sqlite3.connect(folder / command.STORE) as db:
        assert db.execute("SELECT count(*) FROM control").fetchone() == (0,)

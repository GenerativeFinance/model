"""The release manifest of a specialist. A complete set of invented evidence first, then one fault at a time.

The invented documents say `integrated` and `reproduced`, or no rule behind those words could be reached. They only
exist in memory, describe no real model and allow nothing.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from gefi_model.contracts.common import DataClass, EvidenceClass, FailureReason, Integration, Principal
from gefi_model.contracts.evidence import EvidenceReference, FixtureLocator
from gefi_model.contracts.receipts import (
    CandidateBinding,
    Metric,
    QualificationReceipt,
    QualificationSubject,
    ReviewReceipt,
)
from gefi_model.evaluation.canonical import EvalError, digest
from gefi_model.evaluation.specialist import manifest as release
from gefi_model.evaluation.specialist import rehearsal
from gefi_model.evaluation.specialist.manifest import Evidence, assess
from gefi_model.evaluation.specialist.pack import SUITE

Json = dict[str, Any]
NOW, FROM, UNTIL = "2040-01-10T00:00:00Z", "2040-01-01T00:00:00Z", "2040-02-01T00:00:00Z"
PACK = rehearsal.packs(rehearsal.book())["g2"]
OWN = digest(PACK)
MODEL = {"id": "synthetic-model", "version": "2.0.0", "generation": 2}
RUNTIME = {
    "engine": "synthetic-engine",
    "engine_version": "1.4.0",
    "architecture": "x86_64",
    "precision": "bf16",
    "tokenizer": "a" * 64,
    "built_for": PACK["parts"]["model"],
}
REGISTER = {"rows": [{"id": g, "priority": g[:2], "result": "passed"} for g in sorted(release.GATES)]}
MONITORING = {"signals": list(release.SIGNALS), "stop": "disable_specialist", "on_call": "synthetic-operator"}
REHEARSED = rehearsal.second_operator()  # The real result of the simulated rollback from this pack.


def person(name: str) -> Principal:
    return Principal(kind="human", id=name)


def receipt(**changes: Any) -> QualificationReceipt:
    body: Json = {
        "receipt_id": "synthetic-receipt",
        "subject": QualificationSubject(kind="specialist", id="specialist", digest=OWN),
        "owner": Principal(kind="agent", id=PACK["owner"]),
        "evaluator": Principal(kind="agent", id="synthetic-judge"),
        "suite_id": SUITE,
        "suite_digest": "c" * 64,
        "outcome": "qualified",
        "metrics": tuple(Metric(name=f"specialist.{s}", numerator=20, denominator=20) for s in release.STAGES),
        "evidence_class": EvidenceClass.REPRODUCED,
        "integration": Integration.INTEGRATED,
        "valid_from": FROM,
        "valid_until": UNTIL,
    }
    return QualificationReceipt(**{**body, **changes})


_unchecked: Any = CandidateBinding.model_construct
NOTHING_BOUND = _unchecked()  # The manifest binds to the receipt; the code under review plays no part here.


def review(of: QualificationReceipt, **changes: Any) -> ReviewReceipt:
    body: Json = {
        "receipt_id": "synthetic-review",
        "kind": "human",
        "candidate": NOTHING_BOUND,
        "execution_receipt_digest": of.digest(),
        "proposer": Principal(kind="agent", id=PACK["owner"]),
        "reviewer": person("synthetic-reviewer"),
        "verdict": "approved",
        "integration": Integration.INTEGRATED,
        "reviewed_at": FROM,
        "expires_at": UNTIL,
    }
    return ReviewReceipt.model_construct(**{**body, **changes})


def right(kind: str, **changes: Any) -> Json:
    body = {"subject": PACK[kind]["id"], "kind": kind, "decision": "granted", "uses": ["evaluation", "inference"]}
    by = {"id": "synthetic-counsel", "kind": "human"}
    return {**body, "decided_by": by, "valid_from": FROM, "valid_until": UNTIL, **changes}


def decided(kind: str, subject: str, **changes: Any) -> Json:
    by = {"id": f"synthetic-{kind}", "kind": "human"}
    body = {"kind": kind, "subject": subject, "verdict": "approved", "by": by}
    return {**body, "decided_at": FROM, "valid_until": UNTIL, **changes}


def complete(
    given: QualificationReceipt | None = None,
    seen_by: Json | None = None,
    monitoring: Json | None = None,
    runtime: Json | None = None,
    approval: Json | None = None,
    deployment: Json | None = None,
    pack: Json = PACK,
    register: Json = REGISTER,
) -> tuple[Json, Evidence]:
    held = given or receipt()
    checked = review(held, **(seen_by or {}))
    parts: Json = {
        "model": MODEL,
        "runtime": {**RUNTIME, **(runtime or {})},
        "receipt": held,
        "review": checked,
        "register": register,
        "monitoring": monitoring or MONITORING,
        "rehearsal": REHEARSED["manifest_digest"],
    }
    subject = release.subject_of(release.write(pack, **parts))
    decisions = (
        {**decided("approval", subject), **(approval or {})},
        {**decided("deployment", subject), **(deployment or {})},
    )
    made = release.write(pack, **parts, decisions=decisions)
    return made, Evidence(
        receipts=(held,),
        reviews=(checked,),
        rights=(right("licence"), right("source")),
        stored={d: {"bytes_digest": d, "size": 10, "signed_by": "synthetic-builder"} for d in pack["parts"].values()},
        offered={"image": pack["parts"]["image"], **RUNTIME},
        signers=("synthetic-builder",),
        register=register,
        decisions=decisions,
        watched=dict.fromkeys(release.SIGNALS, NOW),
        rehearsals=(REHEARSED,),
    )


def found(m: Json, seen: Evidence, name: str, now: str = NOW) -> tuple[str, list[str]]:
    out = assess(m, PACK, seen, now=now)
    others = [k for k, v in out["prerequisites"].items() if v["state"] != "met" and k != name]
    assert (out["state"], out["deployment"], out["qualified"], others) == ("disabled", "denied", False, [])
    row = out["prerequisites"][name]
    return row["state"], row["reasons"]


def test_even_complete_evidence_switches_nothing_on() -> None:
    out = assess(*_with_pack(complete()), now=NOW)
    assert {r["state"] for r in out["prerequisites"].values()} == {"met"}
    assert out["state"] == "prerequisites_met_release_still_disabled"
    assert (out["deployment"], out["qualified"]) == ("denied", False)


def _with_pack(both: tuple[Json, Evidence]) -> tuple[Json, Json, Evidence]:
    return both[0], PACK, both[1]


def test_without_evidence_everything_is_unavailable_and_nothing_is_met_by_default() -> None:
    bare = release.write(PACK, model=MODEL, runtime=RUNTIME)
    out = assess(bare, PACK, Evidence(), now=NOW)
    states = {name: row["state"] for name, row in out["prerequisites"].items()}
    assert states == {
        **dict.fromkeys(release.PREREQUISITES, "unavailable"),
        "model_version": "met",
        "monitoring": "blocked",
    }
    assert out["state"] == "disabled"


MOCK = {"integration": Integration.MOCK, "evidence_class": EvidenceClass.SYNTHETIC_BENCHMARK}
NO = {"outcome": "not_qualified", "blockers": (FailureReason(code="s2_wrong", message="invented"),)}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (NO, "not_qualified"),
        ({"valid_until": "2040-01-09T00:00:00Z"}, "stale"),
        ({"valid_from": "2040-01-11T00:00:00Z"}, "stale"),
        ({"evidence_class": EvidenceClass.SYNTHETIC_BENCHMARK}, "evidence_class_too_weak"),
        ({**NO, **MOCK}, "mock"),
        ({"suite_id": "another-suite"}, "other_suite"),
        (
            {"subject": QualificationSubject(kind="specialist", id="specialist", digest="d" * 64)},
            "receipt_of_another_subject",
        ),
        ({"subject": QualificationSubject(kind="model", id="m", digest=OWN)}, "receipt_of_another_subject"),
        ({"owner": person("somebody"), "evaluator": person(PACK["owner"].upper())}, "evaluated_by_the_owner"),
        (
            {"metrics": tuple(Metric(name=f"specialist.{s}", numerator=1, denominator=1) for s in release.STAGES[:5])},
            "stage_not_measured:s5_change_control",
        ),
        (
            {"metrics": tuple(Metric(name=f"specialist.{s}", numerator=0, denominator=20) for s in release.STAGES)},
            "stage_without_a_pass:s3_blinded_competence",
        ),
    ],
)
def test_a_receipt_that_does_not_fit_blocks(change: Json, reason: str) -> None:
    held = receipt(**change)
    assert reason in found(*complete(held), "evaluation")[1]


def test_a_later_no_is_not_outvoted() -> None:
    m, seen = complete()
    later = receipt(**NO, receipt_id="later", valid_from="2040-01-05T00:00:00Z")
    assert found(m, replace(seen, receipts=(*seen.receipts, later)), "evaluation")[1] == ["a_newer_receipt_disagrees"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"verdict": "rejected"}, "rejected"),
        ({"expires_at": NOW}, "stale"),
        ({"reviewer": Principal(kind="agent", id="bot"), "kind": "specialist"}, "not_by_a_person"),
        ({"reviewer": person("Synthetic-Judge")}, "not_independent"),
        ({"reviewer": person(PACK["owner"])}, "not_independent"),
        ({"execution_receipt_digest": "e" * 64}, "review_of_another_receipt"),
        ({"integration": Integration.MOCK}, "mock"),
    ],
)
def test_a_review_that_does_not_fit_blocks(change: Json, reason: str) -> None:
    assert reason in found(*complete(seen_by=change), "independent_review")[1]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"approval": {"subject": "f" * 64}}, "approval_for_another_manifest"),
        ({"approval": {"valid_until": NOW}}, "approval_stale"),
        ({"approval": {"verdict": "rejected"}}, "approval_not_approved"),
        ({"deployment": {"verdict": "rejected"}}, "deployment_not_approved"),
        ({"deployment": {"note": "under conditions"}}, "deployment_fields"),
        ({"approval": {"by": {"id": "bot", "kind": "agent"}}}, "approval_not_by_a_person"),
        ({"approval": {"by": {"id": PACK["owner"], "kind": "human"}}}, "approval_by_the_owner"),
        ({"deployment": {"by": {"id": "Synthetic-Approval", "kind": "human"}}}, "one_person_decided_both"),
        ({"deployment": {"kind": "approval"}}, "unavailable:deployment"),
    ],
)
def test_an_incomplete_approval_blocks(change: Json, reason: str) -> None:
    state, reasons = found(*complete(**change), "deployment_approval")
    assert reason in reasons
    assert state in ("blocked", "unavailable")


def test_one_decision_alone_is_not_enough() -> None:
    m, seen = complete()
    for kind, left in (("approval", seen.decisions[1:]), ("deployment", seen.decisions[:1])):
        assert found(m, replace(seen, decisions=left), "deployment_approval") == (
            "unavailable",
            [f"unavailable:{kind}"],
        )


def test_a_later_refusal_is_not_outvoted_by_an_approval() -> None:
    m, seen = complete()
    subject = release.subject_of(m)
    refusal = decided("approval", subject, verdict="rejected", decided_at="2040-01-05T00:00:00Z")
    after = replace(seen, decisions=(*seen.decisions, refusal))
    assert found(m, after, "deployment_approval")[1] == ["approval_refused_since"]
    earlier = {**refusal, "decided_at": "2039-12-05T00:00:00Z"}
    out = assess(m, PACK, replace(seen, decisions=(*seen.decisions, earlier)), now=NOW)
    assert out["prerequisites"]["deployment_approval"] == {"state": "met", "reasons": []}


def test_a_gate_that_left_the_register_is_not_passed() -> None:
    short = {"rows": REGISTER["rows"][1:]}
    m, seen = complete(register=short)
    gone = REGISTER["rows"][0]["id"]
    assert found(m, seen, "security") == ("unavailable", [f"unavailable:gate:{gone}"])
    deferred = {"rows": [{**REGISTER["rows"][0], "priority": "P2", "result": "not_run"}, *short["rows"]]}
    assert found(*complete(register=deferred), "security")[1] == [f"gate:{gone}:not_run"]


def test_an_approval_ends_when_the_manifest_changes() -> None:
    m, seen = complete()
    changed = deepcopy(m)
    changed["monitoring"]["on_call"] = "somebody-else"
    reasons = found(changed, seen, "deployment_approval")[1]
    assert reasons == ["approval_for_another_manifest", "deployment_for_another_manifest"]


def test_a_no_from_another_reviewer_is_not_outvoted() -> None:
    m, seen = complete()
    why = (FailureReason(code="wrong", message="invented"),)
    for at in ("2039-12-01T00:00:00Z", "2040-01-05T00:00:00Z"):
        no = review(seen.receipts[0], verdict="rejected", reasons=why, reviewer=person("second"), reviewed_at=at)
        both = replace(seen, reviews=(*seen.reviews, no))
        assert found(m, both, "independent_review") == ("blocked", ["another_review_rejects"])
    elsewhere = review(receipt(receipt_id="other"), verdict="rejected", reasons=why, reviewer=person("second"))
    after = assess(m, PACK, replace(seen, reviews=(*seen.reviews, elsewhere)), now=NOW)
    assert after["prerequisites"]["independent_review"]["state"] == "met"


CITED = EvidenceReference(
    reference_id="invented-source",
    title="Invented source",
    locator=FixtureLocator(kind="fixture", fixture_id="invented"),
    content_sha256="7" * 64,
    data_class=DataClass.SYNTHETIC,
    evidence_class=EvidenceClass.SYNTHETIC_BENCHMARK,
    retrieved_at=FROM,
)


@pytest.mark.parametrize("what", ["suite", "source", "reference", "register", "licence", "source_right"])
def test_a_withdrawal_reaches_everything_below_the_evidence(what: str) -> None:
    m, seen = complete(receipt(evidence=(CITED,)))
    assert assess(m, PACK, seen, now=NOW)["withdrawn"] == []
    gone = {
        "suite": seen.receipts[0].suite_digest,
        "source": CITED.content_sha256,
        "reference": CITED.digest(),
        "register": digest(REGISTER),
        "licence": digest(seen.rights[0]),
        "source_right": digest(seen.rights[1]),
    }[what]
    out = assess(m, PACK, replace(seen, withdrawn=[gone]), now=NOW)
    assert (out["state"], out["withdrawn"]) == ("disabled", [gone])


def _swap(**change: Any) -> Callable[[Evidence], Evidence]:
    return lambda seen: replace(seen, **change)


ALL = dict.fromkeys(release.SIGNALS, NOW)
IMAGE = PACK["parts"]["image"]


@pytest.mark.parametrize(
    ("name", "change", "reason"),
    [
        ("data_rights", _swap(rights=(right("licence"),)), "unavailable:source_decision"),
        ("data_rights", _swap(rights=(right("licence"), right("source", decision="refused"))), "source_refused"),
        (
            "data_rights",
            _swap(rights=(right("licence", uses=["evaluation"]), right("source"))),
            "licence_not_for_inference",
        ),
        ("data_rights", _swap(rights=(right("licence", valid_until=NOW), right("source"))), "licence_decision_stale"),
        (
            "data_rights",
            _swap(rights=(right("licence", decided_by={"id": "bot", "kind": "agent"}), right("source"))),
            "licence_not_decided_by_a_person",
        ),
        ("runtime", _swap(offered=None), "unavailable:runtime_description"),
        ("runtime", _swap(offered={"image": IMAGE, **RUNTIME, "precision": "int4"}), "precision_incompatible"),
        ("runtime", _swap(offered={"image": IMAGE, **RUNTIME, "tokenizer": "9" * 64}), "tokenizer_incompatible"),
        ("runtime", _swap(offered={**RUNTIME, "image": "9" * 64}), "description_of_another_image"),
        ("security", _swap(register=None), "unavailable:register"),
        ("security", _swap(register={"rows": []}), "register_changed_since"),
        ("monitoring", _swap(watched=None), "unavailable:monitoring"),
        ("monitoring", _swap(watched={"cost": NOW}), "unavailable:signal:incidents"),
        ("monitoring", _swap(watched={**ALL, "cost": "1999-01-01T00:00:00Z"}), "signal_not_current:cost"),
        ("monitoring", _swap(watched={**ALL, "cost": "2040-01-10T00:00:01Z"}), "signal_not_current:cost"),
        ("rollback", _swap(rehearsals=({**REHEARSED, "left": "9" * 64},)), "rehearsal_of_another_release"),
        ("rollback", _swap(rehearsals=({**REHEARSED, "to": "9" * 64},)), "rehearsal_of_another_release"),
        ("rollback", _swap(rehearsals=({**REHEARSED, "to": None},)), "rehearsal_of_another_release"),
        ("rollback", _swap(rehearsals=()), "unavailable:rehearsal"),
        ("rollback", _swap(rehearsals=({**REHEARSED, "state": "failed"},)), "rehearsal_failed"),
    ],
)
def test_other_evidence_that_is_missing_or_wrong(
    name: str, change: Callable[[Evidence], Evidence], reason: str
) -> None:
    m, seen = complete()
    assert reason in found(m, change(seen), name)[1]


def test_artifacts_are_what_was_found_and_not_what_was_written() -> None:
    m, seen = complete()
    weights = PACK["parts"]["model"]
    for change, reason in (
        ({"bytes_digest": "0" * 64}, "model_has_other_bytes"),
        ({"size": 0}, "model_has_other_bytes"),
        ({"signed_by": None}, "model_unsigned"),
        ({"signed_by": "anybody"}, "model_signed_by_somebody_else"),
    ):
        stored = {**seen.stored, weights: {**seen.stored[weights], **change}}
        assert found(m, replace(seen, stored=stored), "artifacts")[1] == [reason]
    left = {k: v for k, v in seen.stored.items() if k != weights}
    assert found(m, replace(seen, stored=left), "artifacts") == ("unavailable", ["unavailable:model"])


def test_an_artifact_for_another_model_is_incompatible() -> None:
    m, seen = complete(runtime={"built_for": "8" * 64})
    assert found(m, seen, "runtime")[1] == ["runtime_built_for_another_model"]


def test_monitoring_needs_a_rule_to_stop_and_a_person() -> None:
    weak = {"signals": ["cost"], "stop": "tell_somebody", "on_call": None}
    reasons = found(*complete(monitoring=weak), "monitoring")[1]
    assert {"no_rule_to_stop", "nobody_on_call", "signal_missing:incidents"} <= set(reasons)


def test_every_withdrawal_reaches_the_release() -> None:
    m, seen = complete()
    first = [PACK["parts"]["model"], PACK["licence"]["id"], PACK["claims"][0]["rests_on"][0]]
    named = [m["evaluation"]["receipt"], m["independent_review"]["review"], *m["deployment_approval"].values()]
    for gone in [*first, *named, m["rollback"]["rehearsal"], digest(m)]:
        out = assess(m, PACK, replace(seen, withdrawn=[gone]), now=NOW)
        assert (out["state"], out["withdrawn"]) == ("disabled", [gone])
    back = replace(seen, withdrawn=[PACK["previous"]])
    assert found(m, back, "rollback")[1] == ["previous_generation_withdrawn"]


def test_time_alone_ends_a_release() -> None:
    m, seen = complete()
    out = assess(m, PACK, seen, now=UNTIL)
    assert out["state"] == "disabled"
    blocked = {k for k, v in out["prerequisites"].items() if v["state"] == "blocked"}
    assert blocked == {"evaluation", "data_rights", "independent_review", "deployment_approval", "monitoring"}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda m: m.update(execution="enabled"), "execution_not_permitted"),
        (lambda m: m.update(note="approved"), "release_manifest_fields"),
        (lambda m: m["security"].update(waived=True), "release_manifest_fields"),
        (lambda m: m.pop("rollback"), "release_manifest_fields"),
        (lambda m: m.update(pack="7" * 64), "manifest_of_another_pack"),
    ],
)
def test_a_manifest_cannot_say_more_than_it_may(change: Callable[[Json], Any], code: str) -> None:
    m, seen = complete()
    change(m)
    with pytest.raises(EvalError, match=code):
        assess(m, PACK, seen, now=NOW)


def _scientific() -> Any:
    path = Path(__file__).parents[2] / "connectors/cloudflare/evaluation/scientific.py"
    if not path.is_file():
        pytest.skip("the scientific scoring of session F is not here")
    spec = importlib.util.spec_from_file_location("session_f_scientific", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look themselves up
    spec.loader.exec_module(module)
    return module


def test_the_receipt_of_session_f_fits() -> None:
    """Their scoring writes the receipt, and this manifest reads it. Without runs it says no, stage by stage."""
    f = _scientific()
    assert f.SUITE == SUITE
    assert tuple(s.value for s in f.Stage) == release.STAGES
    none = f.specialist_receipt(
        receipt_id="from-session-f",
        subject=OWN,
        model=PACK["parts"]["model"],
        generation=2,
        owner=Principal(kind="agent", id=PACK["owner"]),
        evaluator=Principal(kind="agent", id="synthetic-judge"),
        runs=(),
        book=(),
        replayed={},
        withdrawn=(),
        valid=(FROM, UNTIL),
    )
    m, seen = complete(none)
    out = assess(m, PACK, seen, now=NOW)["prerequisites"]["evaluation"]
    assert out["state"] == "blocked"
    assert {"not_qualified", "mock", *(f"stage_not_measured:{s}" for s in release.STAGES)} <= set(out["reasons"])

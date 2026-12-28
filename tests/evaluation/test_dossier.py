"""Reconciliation of the records about one model, and the dossier of GF-M38. All records here are invented."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from evaluation.test_specialist_manifest import CITED
from evaluation.test_studies import BASE, COMMIT, ENGINE, PLACE, models, read

from gefi_model.contracts.common import EvidenceClass, Integration, Principal
from gefi_model.contracts.receipts import Metric, QualificationReceipt, QualificationSubject
from gefi_model.evaluation import release
from gefi_model.evaluation.canonical import EvalError, digest, load
from gefi_model.evaluation.derivation.oracles import SILENT
from gefi_model.evaluation.plan import ROOT
from gefi_model.evaluation.specialist import dossier, reconcile, rehearsal, runway, studies
from gefi_model.evaluation.specialist.manifest import PREREQUISITES, SIGNALS

Json = dict[str, Any]
NOW, FROM, UNTIL = "2040-01-10T00:00:00Z", "2040-01-01T00:00:00Z", "2040-02-01T00:00:00Z"
GOOD = Metric(name="s3", numerator=20, denominator=20)
KEYS = {
    "GF-M31": "GF-M31/plan@startup-1.0.0",
    "GF-M32": "GF-M32/valuation@vc-valuation-1.0.0",
    "GF-M38": "GF-M38/runway@runway-1.0.0",
}


def sealed(body: Json) -> Json:
    body = {k: v for k, v in body.items() if k != "digest"}
    return {**body, "digest": digest(body)}


def evidence(commit: str = COMMIT, **refused: list[str]) -> Json:
    rows = [
        {"capability": key, "refused": refused.get(m.replace("-", "_"), []), "report_digest": digest(key)}
        for m, key in KEYS.items()
    ]
    return sealed(
        {
            "source": {"repository": "GenerativeFinance/gefi", "commit": commit, "kernels": {"runway": "a" * 64}},
            "capabilities": rows,
            "unresolved": ["blinded_cases"],
            "state": "refused" if any(r["refused"] for r in rows) else "verified_synthetic",
        }
    )


def receipt(**changes: Any) -> QualificationReceipt:
    body: Json = {
        "receipt_id": "invented-receipt",
        "subject": QualificationSubject(kind="specialist", id="specialist", digest="d" * 64),
        "owner": Principal(kind="agent", id="invented-owner"),
        "evaluator": Principal(kind="agent", id="invented-judge"),
        "suite_id": "invented-suite",
        "suite_digest": "c" * 64,
        "outcome": "qualified",
        "metrics": (GOOD,),
        "evidence_class": EvidenceClass.REPRODUCED,
        "integration": Integration.INTEGRATED,
        "valid_from": FROM,
        "valid_until": UNTIL,
    }
    return QualificationReceipt(**{**body, **changes})


REFUSAL = {"outcome": "not_qualified", "blockers": ({"code": "invented", "message": "invented"},)}


def compared(view: Json | None = None, held: Json | None = None, *receipts: Any, **more: Any) -> Json:
    view = view or read()
    return reconcile.reconcile(
        studies.report(view), held or evidence(), receipts, models=view["models"], now=NOW, **more
    )


def about(out: Json, model: str) -> Json:
    found: Json = next(r for r in out["models"] if r["model"] == model)
    return found


# ---------------------------------------------------------------- reconciliation


def test_each_record_keeps_its_own_question() -> None:
    out = compared()
    assert (out["state"], out["gate"], out["qualified"]) == ("open", "not_decided_here", False)
    assert about(out, "GF-M31") == {
        "model": "GF-M31",
        "definition": "model-gf-m31",
        "calculation": "verified_synthetic",
        "claims": [],
        "receipts": [],
        "open": ["receipt:missing"],
    }
    assert "register:dependencies_incomplete" in about(out, "GF-M38")["open"]
    capital = about(out, "GF-M49")
    assert capital["calculation"] == "missing"
    assert len(capital["claims"]) == 1
    assert "studies:different_question:experiment_passed_study_failed" in capital["open"]
    # All five opposite pairs of the register are there, each once.
    assert len({c for r in out["models"] for c in r["claims"]}) == sum(len(r["claims"]) for r in out["models"]) == 5


def test_stale_refused_and_unknown_records_stay_open() -> None:
    old = compared(held=evidence("e" * 40))
    assert {about(old, m)["calculation"] for m in KEYS} == {"stale"}
    bad = compared(held=evidence(GF_M38=["contaminated"]))
    assert about(bad, "GF-M38")["open"][0] == "calculation:contaminated"
    rows = models()
    rows[0]["declaredVersions"][0]["version"] = "startup-2.0.0"
    del rows[1]
    other = compared(read(rows))
    assert "register:version_unknown:startup-1.0.0" in about(other, "GF-M31")["open"]
    assert "register:model_unknown" in about(other, "GF-M32")["open"]


@pytest.mark.parametrize(
    ("state", "changes"),
    [
        ("qualified", {}),
        ("not_qualified", REFUSAL),
        ("expired", {"valid_until": NOW}),
        ("not_valid_yet", {"valid_from": "2040-01-11T00:00:00Z"}),
        (
            "mock",
            {**REFUSAL, "integration": Integration.MOCK, "evidence_class": EvidenceClass.SYNTHETIC_BENCHMARK},
        ),
        ("incomplete", {**REFUSAL, "metrics": ()}),
        ("incomplete", {"metrics": (GOOD, Metric(name="s4", numerator=0, denominator=0))}),
    ],
)
def test_only_a_current_real_and_complete_receipt_stands(state: str, changes: Json) -> None:
    row = about(compared(None, None, ("GF-M31", receipt(**changes))), "GF-M31")
    assert row["receipts"] == [state]
    assert row["open"] == ([] if state == "qualified" else [f"receipt:{state}"])


def test_a_withdrawn_receipt_and_two_opposite_ones() -> None:
    good, bad = receipt(evidence=(CITED,)), receipt(**REFUSAL)
    for name in (good.digest(), "d" * 64, good.suite_digest, CITED.content_sha256, CITED.digest()):
        gone = compared(None, None, ("GF-M31", good), withdrawn=[name])
        assert about(gone, "GF-M31")["open"] == ["receipt:withdrawn"]
    both = about(compared(None, None, ("GF-M31", good), ("GF-M31", bad)), "GF-M31")
    assert both["open"] == ["receipts:contradict_each_other", "receipt:not_qualified"]


def test_altered_records_are_not_read() -> None:
    with pytest.raises(EvalError, match="record_altered"):
        compared(held={**evidence(), "state": "verified_synthetic", "unresolved": []})


# ---------------------------------------------------------------- dossier


def parts(**changes: Any) -> Json:
    view = read()
    pack = runway.assemble(BASE, ENGINE, view, workspace=PLACE, engine_commit=COMMIT)
    held = changes.pop("evidence", None) or evidence()
    out: Json = {
        "pack": pack,
        "pack_blockers": runway.blockers(pack),
        "evidence": held,
        "reconciliation": compared(view, held),
        "refused_cases": [{"case_id": "R1", "refused_with": "INVALID_AMOUNT", "state": "passed"}],
        "faults": {"state": "passed", "digest": "f" * 64},
        "gates": {"gates": [{"id": "P0-x", "result": "not_run", "rehearsed": None}], "register_digest": "1" * 64},
        "rehearsal": rehearsal.second_operator(),
        "silent": SILENT,
    }
    return {**out, **changes}


WHOLE = dossier.assemble(**parts())


def test_the_dossier_is_disabled_and_names_who_has_to_supply_what() -> None:
    assert (WHOLE["state"], WHOLE["deployment"], WHOLE["qualified"]) == ("disabled", "denied", False)
    assert set(WHOLE["prerequisites"]) == set(PREREQUISITES)
    assert {p["state"] for p in WHOLE["prerequisites"].values()} == {"unavailable"}
    assert WHOLE["identity"]["language_model"] is None
    assert WHOLE["monitoring"]["on_call"] is None
    assert all(COMMIT in WHOLE["sources"][k] for k in ("register", "kernels", "gates"))
    open_ = WHOLE["unresolved"]
    assert open_["gates"] == ["P0-x:not_run"]
    assert "scientific:missing" in open_["pack"]
    assert list(open_["undefined_output_fields"]) == ["GF-M31/plan"]
    assert WHOLE["rollback"]["rehearsal"]["simulated"] is True
    assert WHOLE["rollback"]["previous"] is None
    assert dossier.assemble(**parts()) == WHOLE


def test_nothing_open_would_still_be_disabled() -> None:
    clean = dossier.assemble(**parts(pack_blockers=[], gates={"gates": [], "register_digest": "1" * 64}))
    assert (clean["state"], clean["deployment"]) == ("disabled", "denied")


def test_what_went_wrong_is_listed() -> None:
    bad = dossier.assemble(
        **parts(
            evidence=evidence(GF_M38=["case_failed"]),
            refused_cases=[{"case_id": "R1", "refused_with": "X", "state": "failed"}],
            faults={"state": "failed", "digest": "f" * 64},
            rehearsal={"state": "failed"},
        )
    )
    assert bad["calculation"]["state"] == "refused"
    assert bad["unresolved"]["calculation"] == [
        "blinded_cases",
        "GF-M38/runway@runway-1.0.0:case_failed",
        "case_not_refused:R1",
        "seeded_fault_missed",
        "rollback_not_rehearsed",
    ]


def test_parts_of_two_releases_are_refused() -> None:
    other = evidence("e" * 40)
    for change in ({"evidence": other}, {"reconciliation": compared(held=other)}):
        with pytest.raises(EvalError, match="release_mixed"):
            dossier.assemble(**{**parts(), **change})
    held = parts()
    held["pack"] = sealed({**held["pack"], "register": "0" * 64})
    with pytest.raises(EvalError, match="release_mixed"):
        dossier.assemble(**held)
    with pytest.raises(EvalError, match="record_altered"):
        dossier.assemble(**parts(pack={**parts()["pack"], "state": "enabled"}))
    short = evidence()
    short["capabilities"] = short["capabilities"][:2]
    with pytest.raises(EvalError, match="calculation_evidence_missing"):
        dossier.assemble(**parts(evidence=sealed(short)))


SEEN: Json = {
    "kernels": WHOLE["identity"]["kernels"],
    "register_sha256": WHOLE["sources"]["register_sha256"],
    "composed_result": WHOLE["calculation"]["composed_result"],
    "one_cent_changes_the_answer": True,
    "differences": 0,
    "withdrawn": [],
    "signal_age_seconds": dict.fromkeys(SIGNALS, 60),
}
STOPPED: list[tuple[str, Callable[[Json], Any]]] = [
    ("code_changed", lambda s: s["kernels"].update(runway="b" * 64)),
    ("register_changed", lambda s: s.update(register_sha256="0" * 64)),
    ("answer_not_reproduced", lambda s: s.update(composed_result="0" * 64)),
    ("one_cent_not_seen", lambda s: s.update(one_cent_changes_the_answer=False)),
    ("oracles_disagree", lambda s: s.update(differences=1)),
    ("oracles_disagree", lambda s: s.update(differences=False)),
    ("evidence_withdrawn", lambda s: s.update(withdrawn=[WHOLE["calculation"]["evidence"]])),
    ("evidence_withdrawn", lambda s: s.update(withdrawn=[WHOLE["calculation"]["capabilities"][0]["report_digest"]])),
    ("signal_not_current", lambda s: s["signal_age_seconds"].update({SIGNALS[0]: 3601})),
    ("signal_not_current", lambda s: s["signal_age_seconds"].pop(SIGNALS[1])),
]


@pytest.mark.parametrize(("rule", "change"), STOPPED)
def test_each_rule_to_stop_is_seen_alone(rule: str, change: Callable[[Json], Any]) -> None:
    assert dossier.watch(WHOLE, SEEN) == []
    seen = deepcopy(SEEN)
    change(seen)
    assert dossier.watch(WHOLE, seen) == [rule]


def test_a_monitor_that_reads_nothing_stops_everything() -> None:
    assert dossier.watch(WHOLE, {}) == list(dossier.STOPS)


def test_the_committed_dossier_is_whole_and_disabled() -> None:
    held = load(ROOT / "eval" / "evidence" / "gf-m38-dossier.v1.json")
    assert sealed(held) == held
    assert held["state"] == "disabled"
    assert release.SWEEP == 100

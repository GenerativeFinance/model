"""The release dossier of GF-M38 for the people who decide. It gathers what exists and names what does not.

Everything in it is read from another record and carries that record's digest. Nothing is decided here. The state is
always `disabled`, also when nothing is open any more. GF-M38 is deterministic code of the product. A language model
that explains its answers would be a second subject with its own receipts, and none is named here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..canonical import EvalError, digest, identical
from .manifest import PREREQUISITES, SIGNAL_MAX_AGE_SECONDS, SIGNALS

Json = dict[str, Any]
SCHEMA = "gefi.model.release-dossier.v1"
SUBJECT = "GF-M38"
# What a person has to supply. No name and no threshold is proposed here.
NEEDED = {
    "model_version": ("the owner of the product", "complete dependency declaration of the admitted version"),
    "evaluation": ("Session F and a custodian", "receipt of S0 to S5 on blinded cases, with approved thresholds"),
    "data_rights": ("counsel", "decision about the licence and the source of every real record"),
    "runtime": ("Session B", "image that was built, and what it says about itself"),
    "artifacts": ("the owner of the release", "stored and signed files, and who may sign"),
    "security": ("the owner of the product", "all gates of the register passed"),
    "independent_review": ("a person who wrote none of it", "review of the receipt and of the expected values"),
    "deployment_approval": ("two different people", "one decision to approve and one to deploy, about this subject"),
    "monitoring": ("Session E and an operator", "current signals and somebody on call"),
    "rollback": ("an operator", "rehearsal with the real release, and a state to go back to"),
}
# What has to stop the specialist, and how it shows. Each is an exact comparison, so none needs a tuned limit.
STOPS = {
    "code_changed": "the digest of a kernel file is not the one in this dossier",
    "register_changed": "the product's register of evidence is not the one in this dossier",
    "answer_not_reproduced": "the composed example gives another result digest",
    "one_cent_not_seen": "one minor unit more opening cash changes no answer",
    "oracles_disagree": "the product and an independent calculation give different amounts",
    "evidence_withdrawn": "a record that this dossier names was withdrawn",
    "signal_not_current": f"a signal is missing or older than {SIGNAL_MAX_AGE_SECONDS} seconds (proposed limit)",
}
WITHDRAW = (
    "Stop new questions to the specialist. Queued ones are answered with a refusal, not by another provider.",
    "Record the withdrawal with the digest of what was withdrawn. Do not delete a record.",
    "List every claim that rests on it. They no longer count, also for reports that were already sent.",
    "Go back to the previous generation. For the first release there is none, so the specialist stays off.",
    "Check that the standard calculations of the product still answer. They do not depend on the specialist.",
    "A second person repeats the way back from the manifest alone and compares the result.",
    "Coming back needs new evidence and two new decisions. The old ones are used up.",
)


def _sealed(name: str, record: Json) -> str:
    if digest({k: v for k, v in record.items() if k != "digest"}) != record.get("digest"):
        raise EvalError("record_altered", name)
    return str(record["digest"])


def assemble(
    *,
    pack: Json,
    pack_blockers: Sequence[str],
    evidence: Json,
    reconciliation: Json,
    refused_cases: Sequence[Json],
    faults: Json,
    gates: Json,
    rehearsal: Json,
    silent: Mapping[str, Sequence[str]],
) -> Json:
    """All parts have to be about one product commit. A part of another one is refused, not noted."""
    held = {n: _sealed(n, r) for n, r in (("pack", pack), ("evidence", evidence), ("reconciliation", reconciliation))}
    commit = pack["commit"]
    commits = {commit, evidence["source"]["commit"], reconciliation["register"]["commit"]}
    if len(commits) != 1 or reconciliation["evidence"] != held["evidence"] or pack["subject"] != SUBJECT:
        raise EvalError("release_mixed", "the parts are not about the same thing")
    if pack["register"] != reconciliation["register"]["sha256"]:
        raise EvalError("release_mixed", "two registers")
    base = f"https://github.com/{evidence['source']['repository']}/blob/{commit}/"
    models = {part["model_id"] for part in pack["components"].values()}
    rows = [r for r in evidence["capabilities"] if r["capability"].split("/")[0] in models]
    if {r["capability"].split("/")[0] for r in rows} != models:
        raise EvalError("calculation_evidence_missing", ", ".join(sorted(models)))
    open_gates = [f"{g['id']}:{g['result']}" for g in gates["gates"] if g["result"] != "passed"]
    unresolved = {
        "pack": list(pack_blockers),
        "calculation": [
            *evidence["unresolved"],
            *(f"{r['capability']}:{why}" for r in rows for why in r["refused"]),
            *(f"case_not_refused:{c['case_id']}" for c in refused_cases if c["state"] != "passed"),
            *([] if faults["state"] == "passed" else ["seeded_fault_missed"]),
            *([] if rehearsal["state"] == "passed" else ["rollback_not_rehearsed"]),
        ],
        "models": {r["model"]: r["open"] for r in reconciliation["models"] if r["model"] in models},
        "gates": open_gates,
        "undefined_output_fields": {k: list(v) for k, v in sorted(silent.items()) if k.split("/")[0] in models},
    }
    body = {
        "schema": SCHEMA,
        "identity": {
            "subject": SUBJECT,
            "commit": commit,
            "components": {
                node: {k: part[k] for k in ("model_id", "definition", "version", "protocol", "dependencies")}
                for node, part in pack["components"].items()
            },
            "kernels": evidence["source"]["kernels"],
            "language_model": None,
        },
        "prerequisites": {
            name: {"state": "unavailable", "from": NEEDED[name][0], "needs": NEEDED[name][1]} for name in PREREQUISITES
        },
        "sources": {
            "register": base + "platform/docs/financial/model-evidence-register.json",
            "kernels": base + "platform/services/quant-engine/gefi_quant/",
            "gates": base + "platform/security/release-gates.json",
            "register_sha256": pack["register"],
            "gates_digest": gates["register_digest"],
        },
        "calculation": {
            "evidence": held["evidence"],
            "state": evidence["state"],
            "capabilities": rows,
            "composed_result": pack["result"],
            "pack": held["pack"],
            "counterexample": pack["counterexample"],
        },
        "rejected": {
            "cases": list(refused_cases),
            "faults": faults,
        },
        "reconciliation": held["reconciliation"],
        "unresolved": unresolved,
        "monitoring": {"signals": list(SIGNALS), "stop": STOPS, "action": "disable_specialist", "on_call": None},
        "rollback": {
            "previous": None,
            "steps": list(WITHDRAW),
            "rehearsal": {"digest": digest(rehearsal), "state": rehearsal["state"], "simulated": True},
        },
        "evidence_class": "synthetic_benchmark",
        "state": "disabled",
        "deployment": "denied",
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


def watch(dossier: Json, seen: Json) -> list[str]:
    """Which rules to stop hold. `seen` is what a monitor really read. What it did not read counts as a reason."""
    _sealed("dossier", dossier)
    named = {dossier["digest"], dossier["reconciliation"], *dossier["identity"]["kernels"].values()}
    named |= {dossier["calculation"][k] for k in ("evidence", "pack", "composed_result")}
    named |= {r["report_digest"] for r in dossier["calculation"]["capabilities"] if "report_digest" in r}
    ages = seen.get("signal_age_seconds") or {}
    found = {
        "code_changed": not identical(seen.get("kernels"), dossier["identity"]["kernels"]),
        "register_changed": seen.get("register_sha256") != dossier["sources"]["register_sha256"],
        "answer_not_reproduced": seen.get("composed_result") != dossier["calculation"]["composed_result"],
        "one_cent_not_seen": seen.get("one_cent_changes_the_answer") is not True,
        "oracles_disagree": not identical(seen.get("differences"), 0),
        "evidence_withdrawn": seen.get("withdrawn") is None or bool(named & set(seen["withdrawn"])),
        "signal_not_current": any(
            type(ages.get(s)) is not int or not 0 <= ages[s] <= SIGNAL_MAX_AGE_SECONDS for s in SIGNALS
        ),
    }
    return [name for name in STOPS if found[name]]

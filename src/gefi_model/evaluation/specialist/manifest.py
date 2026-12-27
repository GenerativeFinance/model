"""One document for one specialist release: what it is, what allows it, how it is watched, and how it is taken back.

`write` fills in everything that follows from the pack. `assess` checks ten prerequisites, each against its evidence.
An evidence that is not there makes its prerequisite `unavailable`, never `met`. The scientific part is the receipt that
Session F's S0 to S5 scoring writes. It is read through the shared contract. Here every stage
only has to be measured with at least one pass. Whether that is enough is the rule of that scoring, and its outcome has
to say `qualified`.

The best answer is `prerequisites_met_release_still_disabled`. No code in this repository can switch a specialist on.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any

from gefi_model.contracts.common import EvidenceClass, Integration
from gefi_model.contracts.receipts import QualificationReceipt, ReviewReceipt

from ..canonical import EvalError, digest, same_name
from ..plan import instant
from .pack import PARTS, SUITE, check_pack, pinned

Json = dict[str, Any]
SCHEMA = "gefi.model.specialist-release-manifest.v1"
STAGES = (
    "s0_profile",
    "s1_retrieval",
    "s2_deterministic_tools",
    "s3_blinded_competence",
    "s4_composition",
    "s5_change_control",
)
PREREQUISITES = (
    "model_version",
    "evaluation",
    "data_rights",
    "runtime",
    "artifacts",
    "security",
    "independent_review",
    "deployment_approval",
    "monitoring",
    "rollback",
)
# Sections of Session E's operator report that a specialist cannot be run without.
SIGNALS = ("cost", "incidents", "qualification", "specialist_jobs")
SIGNAL_MAX_AGE_SECONDS = 3600
"""Proposed, not approved by an operator. A signal that is older does not show that anybody would notice today."""
_DECISION = {"kind", "subject", "verdict", "by", "decided_at", "valid_until"}
# The rows of the product's register that are not deferred, at the pinned commit. One that is gone was not passed.
GATES = frozenset(
    {
        *("P0-oidc-mfa-session-csrf", "P0-tenant-isolation", "P0-durable-postgresql", "P0-encryption-secrets"),
        *("P0-data-classification-retention", "P0-provider-agreements", "P0-threat-model-incident-response"),
        *("P0-scanning-sbom", "P0-audit-integrity-operator-access", "P0-backup-restore-dr"),
        *("P0-external-identity-isolation-test", "P1-sandboxed-runtime", "P1-resource-limits", "P1-signed-artifacts"),
        *("P1-secrets-isolation-egress", "P1-malicious-model-corpus", "P1-artifact-scanning-output-validation"),
        *("S-1215-durable-postgresql", "S-1219-deploy-authentication", "S-1220-release-images"),
    }
)
_REAL = (EvidenceClass.PRODUCTION_MEASURED, EvidenceClass.REPRODUCED)
_FIELDS = {"schema", "pack", *PREREQUISITES, "execution"}
_PARTS: dict[str, set[str]] = {
    "model_version": {"id", "version", "generation", "weights"},
    "evaluation": {"suite", "receipt"},
    "data_rights": {"licence", "source", "data_class"},
    "runtime": {"image", "engine", "engine_version", "architecture", "precision", "tokenizer", "built_for"},
    "artifacts": set(PARTS),
    "security": {"register"},
    "independent_review": {"review"},
    "deployment_approval": {"approval", "deployment"},
    "monitoring": {"signals", "stop", "on_call"},
    "rollback": {"previous", "rehearsal"},
}
# What a runtime has to offer and an artifact was made for. A difference may load and still give other numbers.
COMPATIBLE = ("engine", "engine_version", "architecture", "precision", "tokenizer")


@dataclass(frozen=True)
class Evidence:
    """Everything that somebody else has to supply. Nothing in it is taken from the manifest."""

    receipts: tuple[QualificationReceipt, ...] = ()
    reviews: tuple[ReviewReceipt, ...] = ()
    rights: tuple[Json, ...] = ()
    """`{subject, kind, decision, uses, decided_by, valid_from, valid_until}` for the licence and for the source."""
    stored: dict[str, Json] = field(default_factory=dict)
    """`{digest: {bytes_digest, size, signed_by}}` of what a reader really found in the store."""
    signers: Collection[str] = ()
    """Who may sign an artifact. Without a list, no signature counts."""
    offered: Json | None = None
    """What the runtime image says about itself."""
    register: Json | None = None
    """The product's register of release gates."""
    decisions: tuple[Json, ...] = ()
    """`{kind, subject, verdict, by, decided_at, valid_until}` for `approval` and `deployment`, both by people."""
    watched: Json | None = None
    """`{signal: observed_at}` from the monitoring that would watch this specialist."""
    rehearsals: tuple[Json, ...] = ()
    """Results of `rehearsal.second_operator`."""
    withdrawn: Collection[str] = ()


def write(
    pack: Json,
    *,
    model: Json,
    runtime: Json,
    receipt: QualificationReceipt | None = None,
    review: ReviewReceipt | None = None,
    register: Json | None = None,
    decisions: Iterable[Json] = (),
    monitoring: Json | None = None,
    rehearsal: str | None = None,
) -> Json:
    """The manifest of a pack. What is not known is null, so a reader sees the gap in the document itself."""
    own = check_pack(pack)
    made = {d["kind"]: digest(d) for d in decisions}
    out = {
        "schema": SCHEMA,
        "pack": own,
        "model_version": {**model, "weights": pack["parts"]["model"]},
        "evaluation": {"suite": SUITE, "receipt": receipt.digest() if receipt else None},
        "data_rights": {
            "licence": pack["licence"]["id"],
            "source": pack["source"]["id"],
            "data_class": pack["data_class"],
        },
        "runtime": {"image": pack["parts"]["image"], **runtime},
        "artifacts": dict(pack["parts"]),
        "security": {"register": digest(register) if register else None},
        "independent_review": {"review": review.digest() if review else None},
        "deployment_approval": {"approval": made.get("approval"), "deployment": made.get("deployment")},
        "monitoring": monitoring or {"signals": [], "stop": None, "on_call": None},
        "rollback": {"previous": pack["previous"], "rehearsal": rehearsal},
        "execution": "disabled",
    }
    check(out)
    return out


def check(manifest: Json) -> str:
    if set(manifest) != _FIELDS or manifest["schema"] != SCHEMA:
        raise EvalError("release_manifest_fields")
    for name, fields in _PARTS.items():
        if not isinstance(manifest[name], dict) or set(manifest[name]) != fields:
            raise EvalError("release_manifest_fields", name)
    if manifest["execution"] != "disabled":
        raise EvalError("execution_not_permitted", "this document cannot switch anything on")
    return digest(manifest)


# ---------------------------------------------------------------- the ten checks


def _evaluation(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    named = m["evaluation"]["receipt"]
    held = next((r for r in seen.receipts if r.digest() == named), None)
    if named is None or held is None:
        return ["unavailable:receipt"]
    out = []
    subject = (held.subject.kind, held.subject.digest)
    if subject != ("specialist", digest(pack)):
        out.append("receipt_of_another_subject")
    if held.suite_id != SUITE or m["evaluation"]["suite"] != SUITE:
        out.append("other_suite")
    if held.outcome != "qualified":
        out.append(held.outcome)
    if not held.valid_from <= now < held.valid_until:
        out.append("stale")
    if held.integration is Integration.MOCK:
        out.append("mock")
    if held.evidence_class not in _REAL:
        out.append("evidence_class_too_weak")
    if held.evaluator.id.casefold() == str(pack["owner"]).casefold():
        out.append("evaluated_by_the_owner")
    measured = {x.name for x in held.metrics if x.denominator}
    out += [f"stage_not_measured:{s}" for s in STAGES if f"specialist.{s}" not in measured]
    empty = {x.name for x in held.metrics if x.denominator and not x.numerator}
    out += [f"stage_without_a_pass:{s}" for s in STAGES if f"specialist.{s}" in empty]
    # Another receipt for the same pack that says no is not outvoted by the one that was picked.
    if any(
        r.subject.digest == digest(pack) and r.outcome == "not_qualified" and r.valid_from >= held.valid_from
        for r in seen.receipts
        if r.digest() != named and r.suite_id == SUITE
    ):
        out.append("a_newer_receipt_disagrees")
    return out


def _review(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    named = m["independent_review"]["review"]
    held = next((r for r in seen.reviews if r.digest() == named), None)
    if named is None or held is None:
        return ["unavailable:review"]
    out = []
    if held.kind != "human" or held.reviewer.kind != "human":
        out.append("not_by_a_person")
    if held.verdict != "approved":
        out.append(held.verdict)
    if held.execution_receipt_digest != m["evaluation"]["receipt"]:
        out.append("review_of_another_receipt")
    if not held.reviewed_at <= now < held.expires_at:
        out.append("stale")
    if held.integration is Integration.MOCK:
        out.append("mock")
    evaluators = {r.evaluator.id.casefold() for r in seen.receipts if r.digest() == m["evaluation"]["receipt"]}
    if held.reviewer.id.casefold() in {str(pack["owner"]).casefold(), *evaluators}:
        out.append("not_independent")
    # The receipt did not change, so a no from another person stands beside any yes, whichever came first.
    if any(
        r.verdict == "rejected" and r.execution_receipt_digest == m["evaluation"]["receipt"] and r.digest() != named
        for r in seen.reviews
    ):
        out.append("another_review_rejects")
    return out


def _rights(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    out = []
    for kind in ("licence", "source"):
        subject = pack[kind]["id"]
        mine = [r for r in seen.rights if (r.get("kind"), r.get("subject")) == (kind, subject)]
        if m["data_rights"][kind] != subject:
            out.append(f"{kind}_differs_from_the_pack")
        if now >= pack[kind]["expires_at"]:
            out.append(f"{kind}_expired")
        if not mine:
            out.append(f"unavailable:{kind}_decision")
        elif any(r["decision"] != "granted" for r in mine):
            out.append(f"{kind}_refused")
        elif not any(r["valid_from"] <= now < r["valid_until"] for r in mine):
            out.append(f"{kind}_decision_stale")
        elif not any("inference" in r["uses"] and r["valid_from"] <= now < r["valid_until"] for r in mine):
            out.append(f"{kind}_not_for_inference")  # a right to evaluate is not a right to serve
        elif any(r["decided_by"]["kind"] != "human" for r in mine):
            out.append(f"{kind}_not_decided_by_a_person")
    return out


def _artifacts(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    out = []
    for name in PARTS:
        wanted = pack["parts"][name]
        if m["artifacts"][name] != wanted:
            out.append(f"{name}_differs_from_the_pack")
        found = seen.stored.get(wanted)
        if found is None:
            out.append(f"unavailable:{name}")
        elif found["bytes_digest"] != wanted or not found["size"]:
            out.append(f"{name}_has_other_bytes")
        elif not found["signed_by"]:
            out.append(f"{name}_unsigned")
        elif found["signed_by"] not in seen.signers:
            out.append(f"{name}_signed_by_somebody_else")
    return out


def _runtime(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    out = [] if m["runtime"]["image"] == pack["parts"]["image"] else ["image_differs_from_the_pack"]
    if m["runtime"]["built_for"] != pack["parts"]["model"]:
        out.append("runtime_built_for_another_model")
    if seen.offered is None:
        return [*out, "unavailable:runtime_description"]
    if seen.offered.get("image") != pack["parts"]["image"]:
        out.append("description_of_another_image")
    return out + [f"{k}_incompatible" for k in COMPATIBLE if seen.offered.get(k) != m["runtime"][k]]


def _security(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    if seen.register is None or m["security"]["register"] is None:
        return ["unavailable:register"]
    if digest(seen.register) != m["security"]["register"]:
        return ["register_changed_since"]
    rows = [r for r in seen.register["rows"] if r["priority"] != "P2" or r["id"] in GATES]
    absent = sorted(GATES - {r["id"] for r in rows})
    return [f"gate:{r['id']}:{r['result']}" for r in rows if r["result"] != "passed"] + [
        f"unavailable:gate:{name}" for name in absent
    ]


def _approval(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    """Two decisions by people, both about this exact manifest without its approvals."""
    own, out, people = subject_of(m), [], []
    for kind in ("approval", "deployment"):
        named = m["deployment_approval"][kind]
        held = next((d for d in seen.decisions if digest(d) == named), None)
        if named is None or held is None:
            out.append(f"unavailable:{kind}")
            continue
        if set(held) != _DECISION:
            out.append(f"{kind}_fields")
            continue
        people.append(held["by"]["id"])
        # A no that came with or after the yes is not outvoted by the one that was picked.
        later = [
            d
            for d in seen.decisions
            if (d.get("kind"), d.get("subject")) == (kind, own)
            and d.get("verdict") != "approved"
            and str(d.get("decided_at")) >= held["decided_at"]
        ]
        checks = {
            "is_another_decision": held["kind"] != kind,
            "not_approved": held["verdict"] != "approved",
            "refused_since": bool(later) and held["verdict"] == "approved",
            "for_another_manifest": held["subject"] != own,
            "stale": not held["decided_at"] <= now < held["valid_until"],
            "not_by_a_person": held["by"]["kind"] != "human",
            "by_the_owner": same_name(held["by"]["id"], str(pack["owner"])),
        }
        out += [f"{kind}_{why}" for why, bad in checks.items() if bad]
    if len(people) == 2 and same_name(*people):
        out.append("one_person_decided_both")
    return out


def _monitoring(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    wanted = m["monitoring"]
    out = [f"signal_missing:{s}" for s in SIGNALS if s not in wanted["signals"]]
    if wanted["stop"] != "disable_specialist":
        out.append("no_rule_to_stop")
    if not wanted["on_call"]:
        out.append("nobody_on_call")
    if seen.watched is None:
        return [*out, "unavailable:monitoring"]
    for name in wanted["signals"]:
        at = seen.watched.get(name)
        if not at:
            out.append(f"unavailable:signal:{name}")
        elif not 0 <= (instant(now) - instant(at)).total_seconds() <= SIGNAL_MAX_AGE_SECONDS:
            out.append(f"signal_not_current:{name}")
    return out


def _rollback(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    before = m["rollback"]["previous"]
    out = [] if before == pack["previous"] else ["previous_differs_from_the_pack"]
    if before is None:
        # Taking the first one back means switching it off, and that also has to be rehearsed.
        out.append("unavailable:previous_generation")
    elif before in seen.withdrawn:
        out.append("previous_generation_withdrawn")
    held = next((r for r in seen.rehearsals if r.get("manifest_digest") == m["rollback"]["rehearsal"]), None)
    if m["rollback"]["rehearsal"] is None or held is None:
        out.append("unavailable:rehearsal")
    else:
        if held["state"] != "passed":
            out.append("rehearsal_failed")
        if (held.get("left"), held.get("to")) != (digest(pack), before):
            out.append("rehearsal_of_another_release")
    return out


def _model(m: Json, pack: Json, seen: Evidence, now: str) -> list[str]:
    held = m["model_version"]
    out = [] if held["weights"] == pack["parts"]["model"] else ["weights_differ_from_the_pack"]
    if not held["id"] or not held["version"]:
        out.append("unavailable:version")
    if type(held["generation"]) is not int or held["generation"] < 1:
        out.append("unavailable:generation")
    return out


CHECKS = {
    "model_version": _model,
    "evaluation": _evaluation,
    "data_rights": _rights,
    "runtime": _runtime,
    "artifacts": _artifacts,
    "security": _security,
    "independent_review": _review,
    "deployment_approval": _approval,
    "monitoring": _monitoring,
    "rollback": _rollback,
}


def subject_of(manifest: Json) -> str:
    """What the two people decide about: everything except their own decisions."""
    return digest({k: v for k, v in manifest.items() if k != "deployment_approval"})


def rests_on(receipt: QualificationReceipt) -> set[str]:
    """Everything whose withdrawal ends a receipt, with the receipt itself."""
    cited = {d for e in receipt.evidence for d in (e.digest(), e.content_sha256)}
    return {receipt.digest(), receipt.subject.digest, receipt.suite_digest, *cited}


def assess(manifest: Json, pack: Json, seen: Evidence, *, now: str) -> Json:
    own = check(manifest)
    if manifest["pack"] != check_pack(pack):
        raise EvalError("manifest_of_another_pack")
    gone = set(seen.withdrawn)
    named = {
        manifest["evaluation"]["receipt"],
        manifest["independent_review"]["review"],
        *manifest["deployment_approval"].values(),
        manifest["rollback"]["rehearsal"],
        manifest["security"]["register"],
    }
    for receipt in seen.receipts:
        if receipt.digest() == manifest["evaluation"]["receipt"]:
            named |= rests_on(receipt)
    # A withdrawn decision about the rights counts as long as somebody still brings it.
    subjects = {(kind, pack[kind]["id"]) for kind in ("licence", "source")}
    named |= {digest(r) for r in seen.rights if (r.get("kind"), r.get("subject")) in subjects}
    rows = {}
    for name in PREREQUISITES:
        reasons = CHECKS[name](manifest, pack, seen, now)
        if reasons:
            missing = all(r.startswith("unavailable:") for r in reasons)
            rows[name] = {"state": "unavailable" if missing else "blocked", "reasons": reasons}
        else:
            rows[name] = {"state": "met", "reasons": []}
    withdrawn = sorted((pinned(pack) | (named - {None}) | {own, subject_of(manifest)}) & gone)
    met = all(r["state"] == "met" for r in rows.values()) and not withdrawn
    body = {
        "schema": "gefi.model.specialist-release-assessment.v1",
        "manifest": own,
        "pack": manifest["pack"],
        "at": now,
        "prerequisites": rows,
        "withdrawn": withdrawn,
        "state": "prerequisites_met_release_still_disabled" if met else "disabled",
        "next": "a person outside this repository" if met else "supply what is missing, then assess again",
        "deployment": "denied",
        "qualified": False,
    }
    return {**body, "digest": digest(body)}

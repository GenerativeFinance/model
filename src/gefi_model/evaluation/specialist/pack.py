"""What would be released, which records allow it, and why it is still refused.

A pack pins every exact thing. A record is one decision about one pack, by its digest. Approval and deployment are two
records, and neither can replace the other or a scientific, security, rights or review record.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

from gefi_model.contracts.receipts import QualificationReceipt, ReviewReceipt

from ..canonical import EvalError, digest

Json = dict[str, Any]
PACK = "gefi.model.specialist-pack.v1"
SUITE = "gefi.specialist.s0-s5.v1"
PARTS = ("image", "model", "policy", "corpus")
EVIDENCE = ("scientific", "security", "rights", "independent_review")
DECISIONS = ("approval", "deployment")
BY_PERSON = ("independent_review", *DECISIONS, "rollback")
_PACK = {
    "schema",
    "name",
    "owner",
    "previous",
    "build",
    "parts",
    "region",
    "data_class",
    "licence",
    "source",
    "caps",
    "execution",
    "remote_fallback",
    "claims",
}
_RECORD = {"kind", "subject", "result", "by", "valid_from", "valid_until", "basis", "simulated"}


def check_pack(pack: Json) -> str:
    """The identity of a well-formed pack. Local execution and no fallback are part of the form, not an option."""
    if set(pack) != _PACK or pack["schema"] != PACK or set(pack["parts"]) != set(PARTS):
        raise EvalError("pack_fields")
    if pack["execution"] != "local" or pack["remote_fallback"] is not False:
        raise EvalError("remote_execution_not_permitted")
    caps = pack["caps"]
    if set(caps) != {"calls", "cost_microusd", "per_call_microusd"} or any(
        type(v) is not int or v <= 0 for v in caps.values()
    ):
        raise EvalError("pack_caps")
    return digest(pack)


def check_record(record: Json) -> str:
    if set(record) != _RECORD or record["kind"] not in (*EVIDENCE, *DECISIONS, "rollback"):
        raise EvalError("record_fields")
    if record["simulated"] is not True:
        raise EvalError("real_record_refused", "a rehearsal must not use up or imitate a real decision")
    if record["result"] not in ("accepted", "rejected"):
        raise EvalError("record_result")
    return digest(record)


def pinned(pack: Json) -> set[str]:
    """Everything whose withdrawal ends this pack."""
    return {
        digest(pack),
        *pack["parts"].values(),
        *pack["build"].values(),
        pack["licence"]["id"],
        pack["source"]["id"],
        *(basis for claim in pack["claims"] for basis in claim["rests_on"]),
    }


def invalid_claims(packs: Iterable[Json], withdrawn: Collection[str]) -> list[str]:
    """Claims that rest on something withdrawn, also through another claim."""
    claims = {c["id"]: set(c["rests_on"]) for p in packs for c in p["claims"]}
    gone = set(withdrawn)
    while found := {name for name, basis in claims.items() if name not in gone and basis & gone}:
        gone |= found
    return sorted(gone & set(claims))


def blockers(pack: Json, records: Iterable[Json], withdrawn: Collection[str], now: str, *extra: str) -> list[str]:
    """Every reason against this pack at this moment. An empty list allows a simulated run and nothing else."""
    own, out = digest(pack), []
    held = list(records)
    for kind in (*EVIDENCE, *DECISIONS, *extra):
        mine = [r for r in held if r["kind"] == kind and r["subject"] == own]
        if not mine:
            out.append(f"{kind}:missing")
        elif any(r["result"] == "rejected" for r in mine):
            out.append(f"{kind}:rejected")
        elif all(found := [_unfit(r, pack, withdrawn, now) for r in mine]):
            # One good record is enough, so an old one may expire beside its replacement.
            out += [f"{kind}:{reason}" for reason in sorted({x for why in found for x in why})]
    out += [f"{name}:expired" for name in ("licence", "source") if now >= pack[name]["expires_at"]]
    out += [f"withdrawn:{name}" for name in sorted(pinned(pack) & set(withdrawn))]
    return out


def _unfit(record: Json, pack: Json, withdrawn: Collection[str], now: str) -> list[str]:
    kind, by = record["kind"], record["by"]
    checks = {
        "not_valid_now": not record["valid_from"] <= now < record["valid_until"],
        "withdrawn": bool({digest(record), record["basis"]} & set(withdrawn)),
        "not_by_a_person": kind in BY_PERSON and by["kind"] != "human",
        "not_independent": kind in ("scientific", "independent_review", "approval") and by["id"] == pack["owner"],
    }
    return [name for name, bad in checks.items() if bad]


# ---------------------------------------------------------------- the real state

# Which rows of the product's register apply to a specialist, and what the rehearsal says about the same subject.
# A rehearsal never changes a row. Federation (P2) is deferred by the product and is not needed for a local specialist.
REHEARSED = {
    "P0-tenant-isolation": "consent and request identity per workspace, in one process only",
    "P0-provider-agreements": "licence and source expiry",
    "P0-data-classification-retention": "data class of the request",
    "P0-audit-integrity-operator-access": "chained journal without a signature",
    "P0-backup-restore-dr": "restoration of the previous generation, on a simulated clock",
    "P1-resource-limits": "call and cost caps",
    "P1-signed-artifacts": "digests of the loaded parts, without a signature",
    "P1-secrets-isolation-egress": "no alternate provider exists in the simulator",
    "S-1220-release-images": "wrong image",
}


def readiness(
    register: Json,
    pack: Json,
    receipts: Iterable[QualificationReceipt] = (),
    reviews: Iterable[ReviewReceipt] = (),
    *,
    now: str,
) -> Json:
    """What stands between this pack and a real release today. The best state is still `disabled`."""
    own, gates, out = digest(pack), [], []
    for row in register["rows"]:
        if row["priority"] == "P2":
            continue
        gates.append({"id": row["id"], "result": row["result"], "rehearsed": REHEARSED.get(row["id"])})
        if row["result"] != "passed":
            out.append(f"gate:{row['id']}:{row['result']}")
    mine = [r for r in receipts if r.subject.kind == "specialist" and r.subject.digest == own and r.suite_id == SUITE]
    fit = [r for r in mine if r.outcome == "qualified" and r.valid_from <= now < r.valid_until]
    if not fit:
        out.append("scientific:" + ("not_qualified" if mine else "missing"))
    seen = {
        v.execution_receipt_digest
        for v in reviews
        if v.kind == "human" and v.verdict == "approved" and v.reviewed_at <= now < v.expires_at
        if v.reviewer.id != pack["owner"]
    }
    if not any(r.digest() in seen for r in fit):
        out.append("independent_review:missing")
    out += ["rights:missing", "approval:missing", "deployment:missing", "real_execution:not_implemented"]
    return {
        "schema": "gefi.model.specialist-readiness.v1",
        "pack": own,
        "register_digest": digest(register),
        "gates": gates,
        "blockers": out,
        "state": "disabled",
        "deployment": "denied",
        "qualified": False,
    }

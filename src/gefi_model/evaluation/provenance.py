"""Where a receipt comes from: everything behind it is looked at again, in one step.

A digest proves that a document was not changed after somebody made it. It does not prove that the document was ever
true, because whoever invents a score can also compute its digest. So this module takes the receipt together with what
it rests on, and works out the score and every scan for earlier exposure itself.

    legacy       a receipt of the first version. It names no registration. It can be read, and it attests nothing.
    refused      something contradicts the receipt
    unverified   nothing contradicts it, but something was not handed over
    verified     everything that can be recomputed came out the same

`verified` is not `true`. It does not say who the evaluator is or whether each observation happened, and a mock run
stays a mock run. `open` names what nobody checked.
"""

from __future__ import annotations

import hmac
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from . import receipts
from .canonical import EvalError, canonical_bytes, digest, identical, load, same_name
from .contamination import Corpus, check_report, scan
from .plan import PROTOCOL_DIR, instant, plan_digest
from .scoring import RULE

Json = dict[str, Any]
CHECK = "gefi.model.provenance-check.v1"
REGISTRATION = "gefi.model.run-registration.v1"
# The same in the registration and in the receipt, one by one.
_PROMISED = (
    "plan_digest",
    "subject_digest",
    "subject_owner",
    "evaluator",
    "evaluator_source_digest",
    "scoring_rule",
    "split",
    "seed",
)
_REGISTERED = {"schema", "case_set", "corpus_digest", "criteria_digest", "registered_at", "digest", *_PROMISED}
_RECEIPT = {
    "schema",
    "protocol",
    "registration",
    "scoring_rule",
    "plan_digest",
    "subject",
    "subject_digest",
    "subject_owner",
    "evaluator",
    "evaluator_source_digest",
    "code",
    "environment",
    "seed",
    "split",
    "evidence_class",
    "integration",
    "commands",
    "outcomes_digest",
    "contamination",
    "score",
    "started_at",
    "finished_at",
    "independent_human_acceptance",
    "receipt_digest",
}
_CASE = {"prompt", "answer", "cutoff", "lineage"}
# What no computation here can show. It goes along with every result.
OPEN = (
    "evidence_behind_each_outcome",
    "evaluator_is_who_the_receipt_says",
    "host_was_not_measured",
    "exposure_in_training_data",
    "independent_review",
)


def own_source() -> str:
    """Digest of the evaluator that runs now. A receipt of another evaluator cannot be recomputed by this one."""
    return receipts.source_digest(Path(__file__).parent)


def case_set(cases: Mapping[str, Json], key: bytes | None = None) -> str:
    """One name for the exact tasks. Protected ones need a key: a bare digest would let anyone confirm a guess.

    With a key this is the commitment to a held-out set as Session F's custody book has it: HMAC-SHA256 over the bytes.
    """
    raw = canonical_bytes(dict(cases))
    if key is None:
        return sha256(raw).hexdigest()
    if len(key) < 32:
        raise EvalError("custody_key_too_short")
    return hmac.new(key, raw, sha256).hexdigest()


def register(
    plan: Json,
    identity: Json,
    *,
    subject_owner: str,
    evaluator: str,
    split: str,
    seed: int,
    cases: Mapping[str, Json],
    corpus: Sequence[Json],
    registered_at: str,
    case_key: bytes | None = None,
) -> Json:
    """What is fixed before a run. Whatever differs afterwards belongs to another run."""
    if split == "protected" and case_key is None:
        raise EvalError("custody_key_required")
    if split != "protected" and case_key is not None:
        raise EvalError("custody_key_not_used")  # a public set is named without a key, so this could never verify
    instant(registered_at)
    body = {
        "schema": REGISTRATION,
        "plan_digest": plan_digest(plan),
        "subject_digest": receipts.check_identity(identity),
        "subject_owner": subject_owner,
        "evaluator": evaluator,
        "evaluator_source_digest": own_source(),
        "scoring_rule": RULE,
        "split": split,
        "seed": seed,
        "case_set": case_set(cases, case_key),
        "corpus_digest": digest(list(corpus)),
        "criteria_digest": digest(load(PROTOCOL_DIR / "levels.json")),
        "registered_at": registered_at,
    }
    return {**body, "digest": digest(body)}


@dataclass(frozen=True)
class Context:
    """What a receipt rests on. None means that it was not handed over, and that is never read as fine."""

    plan: Json
    outcomes: list[Json]
    now: str
    registration: Json | None = None
    cases: Mapping[str, Json] | None = field(default=None, repr=False)
    corpus: Sequence[Json] | None = field(default=None, repr=False)
    reports: list[Json] | None = None
    abstentions: dict[str, bool] | None = field(default=None, repr=False)
    case_key: bytes | None = field(default=None, repr=False)
    canaries: tuple[str, ...] = field(default=(), repr=False)
    # From the custodian's book, for the protected split: its head, its problems and what it says about this set.
    custody: Json | None = None
    # Case sets that were opened for another subject before. Empty means that the caller knows of none.
    opened_before: Collection[str] | None = None


@dataclass
class _Found:
    findings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    scans: int = 0

    def add(self, checks: Mapping[str, bool]) -> None:
        self.findings += [name for name, wrong in checks.items() if wrong]


def _registered(receipt: Json, held: Json | None, found: _Found) -> None:
    if held is None:
        found.missing.append("registration")
        return
    whole = set(held) == _REGISTERED and held["schema"] == REGISTRATION
    if not whole or digest({k: v for k, v in held.items() if k != "digest"}) != held["digest"]:
        found.findings.append("registration_altered")
        return
    found.add(
        {
            "registration_of_another_run": receipt["registration"] != held["digest"],
            **{f"registered_otherwise:{name}": not identical(receipt[name], held[name]) for name in _PROMISED},
            "registered_after_the_start": instant(held["registered_at"]) > instant(receipt["started_at"]),
            "criteria_changed": held["criteria_digest"] != digest(load(PROTOCOL_DIR / "levels.json")),
        }
    )


def _subject(receipt: Json, found: _Found) -> None:
    subject = receipt["subject"]
    try:
        receipts.check_identity(subject)
    except EvalError as error:
        found.findings.append(f"subject:{error.code}")
        return
    speaks = subject["kind"] in ("model", "specialist")
    found.add(
        {
            "evaluator_replaced": receipt["evaluator_source_digest"] != own_source(),
            "model_not_named": speaks and subject["model"] is None,
            "prompt_not_named": speaks and subject["prompt_digest"] is None,
            "self_evaluation": same_name(receipt["evaluator"], receipt["subject_owner"]),
        }
    )


def _exposure(receipt: Json, context: Context, found: _Found) -> None:
    """Every scan is made again from the task, its answer and the documents."""
    held = {"cases": context.cases, "corpus": context.corpus, "contamination_reports": context.reports}
    found.missing += [name for name, value in held.items() if value is None]
    if context.cases is None or context.corpus is None or context.reports is None:
        return
    planned = {s["slot_id"]: s for s in context.plan["slots"] if s["split"] == receipt["split"]}
    if set(context.cases) != set(planned) or any(set(c) != _CASE for c in context.cases.values()):
        found.missing.append("cases_of_every_slot")
        return
    names = [r.get("slot_id") for r in context.reports]
    if len(set(names)) != len(names) or set(names) - set(planned):
        found.findings.append("contamination_reports_of_other_slots")
        return
    if set(names) != set(planned):
        found.missing.append("contamination_report_of_every_slot")
    corpus = Corpus(context.corpus)
    protected = receipt["split"] == "protected"
    if protected and context.case_key is None:
        found.missing.append("custody_key")
    elif context.registration is not None:
        named = case_set(context.cases, context.case_key if protected else None)
        found.add(
            {
                "cases_replaced": context.registration.get("case_set") != named,
                "corpus_replaced": context.registration.get("corpus_digest") != corpus.digest,
                "set_opened_before": named in (context.opened_before or ()),
            }
        )
    subject = receipt["subject_digest"]
    wrong: set[str] = set()
    for report in context.reports:
        slot, case = planned[report["slot_id"]], context.cases[report["slot_id"]]
        if any(slot[name] not in (None, case[name]) for name in ("cutoff", "lineage")):
            wrong.add("case_differs_from_the_plan")
            continue
        try:
            check_report(report, subject)
        except EvalError as error:
            wrong.add(error.code)
            continue
        if not context.canaries and any(f["code"] == "canary_in_corpus" for f in report["findings"]):
            found.missing.append("canaries")  # an honest finding, which cannot be made again without them
            continue
        again = scan(
            {**slot, "cutoff": case["cutoff"], "lineage": case["lineage"]},
            case["prompt"],
            case["answer"],
            corpus,
            context.canaries,
            subject_digest=subject,
        )
        found.scans += 1
        if not identical(again, report):
            wrong.add("contamination_report_differs")
    found.findings += sorted(wrong)
    if not wrong:
        told = receipts.exposure(receipt["subject"], context.outcomes, context.reports)
        found.add({"contamination_summary_differs": not identical(told, receipt["contamination"])})


def _times(receipt: Json, context: Context, found: _Found) -> None:
    started, finished = instant(receipt["started_at"]), instant(receipt["finished_at"])
    found.add({"finished_before_the_start": finished < started, "from_the_future": finished > instant(context.now)})


def _custody(receipt: Json, context: Context, found: _Found) -> None:
    """The book belongs to the custodian and its form to Session F. Read here: what it says about this one run."""
    if receipt["split"] != "protected":
        return
    if context.opened_before is None:
        found.missing.append("sets_opened_before")
    book = context.custody
    if book is None or not isinstance(book.get("set"), dict):
        found.missing.append("custody_book")
        return
    use, state = book["set"], book["set"].get("state")
    who = (use.get("released_to") or {}).get("id")
    registration = context.registration
    found.add(
        {
            "custody_book_has_problems": book.get("problems") != [] or not book.get("head"),
            "custody_of_another_set": registration is not None and use.get("holdout") != registration.get("case_set"),
            "custody_for_another_subject": use.get("model") != receipt["subject_digest"],
            "custody_for_another_plan": use.get("plan") != receipt["plan_digest"],
            "custody_for_another_evaluator": not isinstance(who, str) or not same_name(who, receipt["evaluator"]),
            f"custody_set_{state}": state in ("exposed", "retired"),
            "custody_not_released": state not in ("released", "scored", "exposed", "retired"),
            "custody_for_another_run": state == "scored" and use.get("run") != receipt["receipt_digest"],
        }
    )
    if state == "released":
        found.missing.append("custody_entry_of_the_scoring")


def verify(receipt: Json, context: Context) -> Json:
    """The one check that an assessment rests on. The steps have no order that a caller could get wrong."""
    found = _Found()
    legacy = receipt.get("schema") == receipts.LEGACY
    if not legacy:
        try:
            if set(receipt) != _RECEIPT:
                found.findings.append("receipt_fields")
            else:
                found.findings += receipts.verify(receipt, context.plan, context.outcomes, context.abstentions)
                found.add({"scoring_rule_unknown": receipt["scoring_rule"] != RULE})
                _registered(receipt, context.registration, found)
                _subject(receipt, found)
                _times(receipt, context, found)
                _exposure(receipt, context, found)
                _custody(receipt, context, found)
        except (EvalError, KeyError, TypeError, ValueError, AttributeError) as error:
            # A document that cannot even be read is a finding about the document.
            found.findings.append(f"unreadable:{getattr(error, 'code', type(error).__name__)}")
    findings, missing = sorted(set(found.findings)), sorted(set(found.missing))
    state = "legacy" if legacy else "refused" if findings else "unverified" if missing else "verified"
    body = {
        "schema": CHECK,
        "state": state,
        "receipt_digest": receipt.get("receipt_digest"),
        "registration": (context.registration or {}).get("digest"),
        "custody_head": (context.custody or {}).get("head"),
        "evaluator_source_digest": own_source(),
        "integration": receipt.get("integration"),
        "findings": findings,
        "missing": ["registration"] if legacy else missing,
        "open": list(OPEN),
        "scans_repeated": found.scans,
        "checked_at": context.now,
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


__all__ = ["CHECK", "OPEN", "REGISTRATION", "Context", "case_set", "own_source", "register", "verify"]

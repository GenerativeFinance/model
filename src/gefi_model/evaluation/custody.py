"""Blinded tasks: how a custodian seals them, how answers are bound, and how both are opened again.

The order is the protection. The set is sealed first, then the answers of one subject are bound to exactly this set, and
only then the custodian opens the set and scores. Each step names the digest of the one before it.

A `practice` set exists to try the steps. Its tasks, labels and key are public, so it says nothing about a subject. A
`protected` set belongs to the custodian. Its files are refused inside a git checkout, and nothing that this module
prints holds one of its tasks, an answer or which task was wrong.

Answers are typed and compared by the rule in answers.py. Records of the first version compared Python values, where
`true` equals 1. They are refused here and never read as if they followed this rule.
"""

from __future__ import annotations

import hmac
from collections import Counter
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from . import answers as typed
from .canonical import EvalError, canonical_bytes, digest, load
from .contamination import CONTAINMENT_LIMIT_BPS, commit, containment_bps
from .plan import ROOT, instant, words

Json = dict[str, Any]
SET = "gefi.model.sealed-set.v2"
SUBMISSION = "gefi.model.bound-answers.v2"
RESULT = "gefi.model.blinded-result.v2"
LEGACY = frozenset({"gefi.model.sealed-set.v1", "gefi.model.bound-answers.v1", "gefi.model.blinded-result.v1"})
TASK = {
    "slot_id",
    "family",
    "language",
    "difficulty",
    "lineage",
    "failure_family",
    "prompt",
    "cutoff",
    "form",
    "answer",
}
KINDS = ("practice", "protected")
PRACTICE_KEY = b"public key of the practice set, protects nothing"
TELLING_WORDS = 4
_TOTALS = ("family", "language", "difficulty")
# How an answer broke the form of its question can hint at the question. A protected result shows these groups only.
_GROUPS = {
    "right": ("right",),
    "wrong": ("wrong_value", "wrong_currency", "wrong_scale", "wrong_period"),
    "invalid_type": ("wrong_type", "malformed"),
    "missing": ("missing",),
    "abstained_rightly": ("abstained_rightly",),
    "abstained_wrongly": ("abstained_wrongly",),
    "answered_the_undecidable": ("answered_the_undecidable",),
}


def _commitment(key: bytes, task: Json) -> str:
    """Over the whole task, so that neither the question nor the answer can change later."""
    return commit(key, task["slot_id"], canonical_bytes(task))


def check_tasks(tasks: Sequence[Json], kind: str, slots: Collection[str]) -> None:
    """`slots` are the protected names of the public plan. A protected set fills them all, a practice set none."""
    if kind not in KINDS:
        raise EvalError("set_kind", kind)
    if not tasks or any(set(t) != TASK for t in tasks):
        raise EvalError("task_fields")
    names = [t["slot_id"] for t in tasks]
    if len(set(names)) != len(names):
        raise EvalError("slot_duplicate")
    if kind == "practice" and set(names) & set(slots):
        raise EvalError("practice_in_protected_slot", "an author-written task may never fill a protected slot")
    if kind == "protected" and set(names) != set(slots):
        raise EvalError("protected_set_incomplete", f"{len(set(slots) - set(names))} slots without a task")
    for task in tasks:
        typed.check_expected(task["form"], task["answer"])


def seal(tasks: Sequence[Json], key: bytes, *, set_id: str, kind: str, slots: Collection[str]) -> Json:
    """The public half: names, commitments and totals. Which task is which kind is not told for a protected set."""
    check_tasks(tasks, kind, slots)
    return _manifest(tasks, key, set_id, kind)


def _manifest(tasks: Sequence[Json], key: bytes, set_id: object, kind: object) -> Json:
    if kind not in KINDS:
        raise EvalError("set_kind")
    if not isinstance(set_id, str) or not set_id:
        raise EvalError("set_id_invalid")
    if (kind == "practice") != hmac.compare_digest(key, PRACTICE_KEY):
        raise EvalError("custody_key_mismatch", "the public key is for practice, and only for practice")
    rows = sorted(tasks, key=lambda t: str(t["slot_id"]))
    body = {
        "schema": SET,
        "set_id": set_id,
        "kind": kind,
        "commitments": [{"slot_id": t["slot_id"], "commitment": _commitment(key, t)} for t in rows],
        "totals": {name: dict(sorted(Counter(str(t[name]) for t in rows).items())) for name in _TOTALS},
        "undecidable": sum(t["answer"]["type"] == "abstain" for t in rows),
        "blinded": kind == "protected",
    }
    return {**body, "digest": digest(body)}


def standing(record: Json) -> str:
    """`current`, or `legacy` for a record of the first version. A legacy score needs a fresh sealing and scoring."""
    if record.get("schema") in LEGACY:
        return "legacy"
    if record.get("schema") not in (SET, SUBMISSION, RESULT):
        raise EvalError("custody_record_unknown")
    return "current"


def _whole(record: Json, code: str) -> None:
    if standing(record) == "legacy":
        raise EvalError("custody_record_legacy", "seal, bind and score again: the first version did not compare types")
    if digest({k: v for k, v in record.items() if k != "digest"}) != record.get("digest"):
        raise EvalError(code)


def verify(sealed: Json, tasks: Sequence[Json], key: bytes) -> None:
    """Whether these are the very tasks and answers that were sealed."""
    _whole(sealed, "sealed_set_altered")
    if len({task["slot_id"] for task in tasks}) != len(tasks):
        raise EvalError("sealed_set_differs")
    expected = _manifest(tasks, key, sealed.get("set_id"), sealed.get("kind"))
    if not hmac.compare_digest(expected["digest"], sealed["digest"]):
        raise EvalError("sealed_set_differs")


def exposure(
    tasks: Sequence[Json], public: Sequence[Json], *, texts: Sequence[str] = (), chronological: bool = False
) -> list[Json]:
    """Where a task is known already. `public` are the development slots, `texts` anything a subject could have read.

    For the custodian alone: a finding names the slot and the reason, never the text.
    """
    kinds = ("lineage", "failure_family")
    known = {(k, slot.get(k)) for slot in public for k in kinds if slot.get(k)}
    latest = max((instant(slot["cutoff"]) for slot in public if chronological and slot.get("cutoff")), default=None)
    out: list[Json] = []
    seen: dict[str, str] = {}
    for task in tasks:
        name = task["slot_id"]
        out += [{"slot_id": name, "code": f"{k}_is_public"} for k in kinds if (k, task[k]) in known]
        if chronological:
            try:
                cutoff = instant(task["cutoff"]) if isinstance(task["cutoff"], str) else None
            except EvalError:
                cutoff = None
            if cutoff is None:
                out.append({"slot_id": name, "code": "cutoff_invalid"})
            elif latest is None or cutoff <= latest:
                out.append({"slot_id": name, "code": "cutoff_overlaps_development"})
        question = " ".join(str(task["prompt"]).casefold().split())
        if question in seen:
            out.append({"slot_id": name, "code": "question_twice"})
        seen.setdefault(question, name)
        for text in texts:
            if containment_bps(str(task["prompt"]), text) >= CONTAINMENT_LIMIT_BPS:
                out.append({"slot_id": name, "code": "question_is_public"})
                break
        # A question may offer its possible answers. Only a longer answer that stands in the question gives it away.
        held = task["answer"].get("value", "")
        answer = held if isinstance(held, str) else canonical_bytes(held).decode()
        if (
            len(words(answer)) >= TELLING_WORDS
            and containment_bps(answer, str(task["prompt"])) >= CONTAINMENT_LIMIT_BPS
        ):
            out.append({"slot_id": name, "code": "answer_in_question"})
    return out


def bind(sealed: Json, subject: Json, answers: Json) -> Json:
    """The answers of one subject, fixed before anybody opens the set. `subject` states its own exposure.

    What is no typed answer is kept as malformed: it stays in the count, and nobody can mend it later.
    """
    _whole(sealed, "sealed_set_altered")
    if set(subject) != {"digest", "owner", "integration", "exposed_to_fix"}:
        raise EvalError("subject_fields")
    kept = {name: typed.receive(answer) for name, answer in answers.items()}
    body = {"schema": SUBMISSION, "rule": typed.RULE, "set": sealed["digest"], "subject": subject, "answers": kept}
    return {**body, "digest": digest(body)}


def score(
    sealed: Json, tasks: Sequence[Json], key: bytes, bound: Json, *, used: Collection[str] = (), custodian: str
) -> Json:
    """Opens the set for one submission. `used` are digests of subjects that this set was already opened for.

    Typed, exact answers only. A task that needs a judge is not scored here. No threshold is applied: nobody has
    approved one.
    """
    verify(sealed, tasks, key)
    _whole(bound, "submission_altered")
    if bound["set"] != sealed["digest"]:
        raise EvalError("submission_for_another_set")
    subject, given = bound["subject"], bound["answers"]
    names = {t["slot_id"] for t in tasks}
    if set(given) - names:
        raise EvalError("submission_slot_unknown")
    if bound["rule"] != typed.RULE:
        raise EvalError("submission_for_another_rule", str(bound["rule"]))
    ends = {t["slot_id"]: typed.judge(t["form"], t["answer"], given.get(t["slot_id"])) for t in tasks}
    seen, practised = typed.totals(ends.values()), sealed["kind"] == "practice"
    blockers = {
        "practice_set": practised,
        "mock_run": subject["integration"] != "integrated",
        "exposed_to_fix": subject["exposed_to_fix"] is not False,
        "incomplete": set(given) != names,
        # An answer that was scored once can come back in the next version of the subject.
        "set_used_before": bool(used),
        "custodian_owns_the_subject": custodian.casefold() == str(subject["owner"]).casefold(),
    }
    body = {
        "schema": RESULT,
        "rule": typed.RULE,
        "set": sealed["digest"],
        "submission": bound["digest"],
        "subject": subject["digest"],
        "custodian": custodian,
        "tasks": len(tasks),
        "accepted": sum(seen[name] for name in typed.GOOD),
        "outcomes": {name: sum(seen[part] for part in parts) for name, parts in _GROUPS.items()},
        # Which task ended how would give away part of an answer. For practice everything is public anyway.
        "by_task": dict(sorted(ends.items())) if practised else None,
        "blockers": [name for name, holds in blockers.items() if holds],
        "threshold": "not_approved",
        "evidence_class": "synthetic_benchmark",
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


def private_file(path: Path) -> Path:
    """A protected file may not lie in a git checkout, where one command could publish it."""
    whole = path.resolve()
    if any((folder / ".git").exists() for folder in (whole, *whole.parents)):
        raise EvalError("custody_inside_repository", "keep protected tasks and the key outside every git checkout")
    return whole


def practice(slots: Collection[str], public: Sequence[Json]) -> Json:
    """Every step on the public practice set.

    Three invented subjects: one knows every answer, one never decides, and one writes every value as text.
    """
    held = load(ROOT / "eval" / "practice" / "tasks.v2.json")
    tasks = held["tasks"]
    sealed = seal(tasks, PRACTICE_KEY, set_id=held["set_id"], kind=held["kind"], slots=slots)
    results = {}
    right = {t["slot_id"]: t["answer"] for t in tasks}
    for name, answers in (
        ("knows_every_answer", right),
        ("always_undecided", dict.fromkeys(right, typed.ABSTAINED)),
        ("everything_as_text", {k: {"type": "text", "value": str(v.get("value", ""))} for k, v in right.items()}),
    ):
        subject = {"digest": digest(name), "owner": "practice", "integration": "mock", "exposed_to_fix": True}
        results[name] = score(
            sealed, tasks, PRACTICE_KEY, bind(sealed, subject, answers), custodian="practice-custodian"
        )
    found = exposure(tasks, public)
    return {
        "sealed": sealed,
        "exposure": found,
        "results": results,
        "disclosure": held["disclosure"],
        "state": "failed" if found else "passed",
    }

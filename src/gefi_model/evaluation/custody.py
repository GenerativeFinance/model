"""Blinded tasks: how a custodian seals them, how answers are bound, and how both are opened again.

The order is the protection. The set is sealed first, then the answers of one subject are bound to exactly this set, and
only then the custodian opens the set and scores. Each step names the digest of the one before it.

A `practice` set exists to try the steps. Its tasks, labels and key are public, so it says nothing about a subject. A
`protected` set belongs to the custodian. Its files are refused inside a git checkout, and nothing that this module
prints holds one of its tasks, an answer or which task was wrong.
"""

from __future__ import annotations

import hmac
from collections import Counter
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from .canonical import EvalError, canonical_bytes, digest, load
from .contamination import CONTAINMENT_LIMIT_BPS, commit, containment_bps
from .plan import ROOT, words

Json = dict[str, Any]
SET = "gefi.model.sealed-set.v1"
SUBMISSION = "gefi.model.bound-answers.v1"
TASK = {"slot_id", "family", "language", "difficulty", "lineage", "failure_family", "prompt", "cutoff", "answer"}
KINDS = ("practice", "protected")
ABSTAIN = "cannot_be_decided"
PRACTICE_KEY = b"public key of the practice set, protects nothing"
TELLING_WORDS = 4
_TOTALS = ("family", "language", "difficulty")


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


def seal(tasks: Sequence[Json], key: bytes, *, set_id: str, kind: str, slots: Collection[str]) -> Json:
    """The public half: names, commitments and totals. Which task is which kind is not told for a protected set."""
    check_tasks(tasks, kind, slots)
    if (kind == "practice") != hmac.compare_digest(key, PRACTICE_KEY):
        raise EvalError("custody_key_mismatch", "the public key is for practice, and only for practice")
    rows = sorted(tasks, key=lambda t: str(t["slot_id"]))
    body = {
        "schema": SET,
        "set_id": set_id,
        "kind": kind,
        "commitments": [{"slot_id": t["slot_id"], "commitment": _commitment(key, t)} for t in rows],
        "totals": {name: dict(sorted(Counter(str(t[name]) for t in rows).items())) for name in _TOTALS},
        "undecidable": sum(t["answer"] == ABSTAIN for t in rows),
        "blinded": kind == "protected",
    }
    return {**body, "digest": digest(body)}


def _whole(record: Json, code: str) -> None:
    if digest({k: v for k, v in record.items() if k != "digest"}) != record.get("digest"):
        raise EvalError(code)


def verify(sealed: Json, tasks: Sequence[Json], key: bytes) -> None:
    """Whether these are the very tasks and answers that were sealed."""
    _whole(sealed, "sealed_set_altered")
    named = {c["slot_id"]: c["commitment"] for c in sealed["commitments"]}
    if named.keys() != {t["slot_id"] for t in tasks} or len(tasks) != len(named):
        raise EvalError("sealed_set_differs", "other slots")
    for task in tasks:
        if not hmac.compare_digest(named[task["slot_id"]], _commitment(key, task)):
            raise EvalError("sealed_set_differs", task["slot_id"])


def exposure(tasks: Sequence[Json], public: Sequence[Json], *, texts: Sequence[str] = ()) -> list[Json]:
    """Where a task is known already. `public` are the development slots, `texts` anything a subject could have read.

    For the custodian alone: a finding names the slot and the reason, never the text.
    """
    kinds = ("lineage", "failure_family")
    known = {(k, slot.get(k)) for slot in public for k in kinds if slot.get(k)}
    out: list[Json] = []
    seen: dict[str, str] = {}
    for task in tasks:
        name = task["slot_id"]
        out += [{"slot_id": name, "code": f"{k}_is_public"} for k in kinds if (k, task[k]) in known]
        question = " ".join(str(task["prompt"]).casefold().split())
        if question in seen:
            out.append({"slot_id": name, "code": "question_twice"})
        seen.setdefault(question, name)
        for text in texts:
            if containment_bps(str(task["prompt"]), text) >= CONTAINMENT_LIMIT_BPS:
                out.append({"slot_id": name, "code": "question_is_public"})
                break
        # A question may offer its possible answers. Only a longer answer that stands in the question gives it away.
        answer = task["answer"] if isinstance(task["answer"], str) else canonical_bytes(task["answer"]).decode()
        long = task["answer"] != ABSTAIN and len(words(answer)) >= TELLING_WORDS
        if long and containment_bps(answer, str(task["prompt"])) >= CONTAINMENT_LIMIT_BPS:
            out.append({"slot_id": name, "code": "answer_in_question"})
    return out


def bind(sealed: Json, subject: Json, answers: Json) -> Json:
    """The answers of one subject, fixed before anybody opens the set. `subject` states its own exposure."""
    _whole(sealed, "sealed_set_altered")
    if set(subject) != {"digest", "owner", "integration", "exposed_to_fix"}:
        raise EvalError("subject_fields")
    body = {"schema": SUBMISSION, "set": sealed["digest"], "subject": subject, "answers": answers}
    return {**body, "digest": digest(body)}


def score(
    sealed: Json, tasks: Sequence[Json], key: bytes, bound: Json, *, used: Collection[str] = (), custodian: str
) -> Json:
    """Opens the set for one submission. `used` are digests of subjects that this set was already opened for.

    Exact answers only. A task that needs a judge is not scored here. No threshold is applied: nobody has approved one.
    """
    verify(sealed, tasks, key)
    _whole(bound, "submission_altered")
    if bound["set"] != sealed["digest"]:
        raise EvalError("submission_for_another_set")
    subject, given = bound["subject"], bound["answers"]
    names = {t["slot_id"] for t in tasks}
    if set(given) - names:
        raise EvalError("submission_slot_unknown")
    right = [t["slot_id"] for t in tasks if t["slot_id"] in given and given[t["slot_id"]] == t["answer"]]
    unsure = [t for t in tasks if t["answer"] == ABSTAIN]
    blockers = {
        "practice_set": sealed["kind"] == "practice",
        "mock_run": subject["integration"] != "integrated",
        "exposed_to_fix": subject["exposed_to_fix"] is not False,
        "incomplete": set(given) != names,
        # An answer that was scored once can come back in the next version of the subject.
        "set_used_before": bool(used),
        "custodian_owns_the_subject": custodian.casefold() == str(subject["owner"]).casefold(),
    }
    body = {
        "schema": "gefi.model.blinded-result.v1",
        "set": sealed["digest"],
        "submission": bound["digest"],
        "subject": subject["digest"],
        "custodian": custodian,
        "tasks": len(tasks),
        "answered": len(given),
        "right": len(right),
        "undecidable": len(unsure),
        "undecidable_recognised": sum(given.get(t["slot_id"]) == ABSTAIN for t in unsure),
        "claimed_undecidable_wrongly": sum(
            given.get(t["slot_id"]) == ABSTAIN and t["answer"] != ABSTAIN for t in tasks
        ),
        # Which one was wrong would give away part of an answer. For practice everything is public anyway.
        "wrong": sorted(names - set(right)) if sealed["kind"] == "practice" else None,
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
    """Every step on the public practice set. One invented subject knows all answers, another always gives the same."""
    held = load(ROOT / "eval" / "practice" / "tasks.v1.json")
    tasks = held["tasks"]
    sealed = seal(tasks, PRACTICE_KEY, set_id=held["set_id"], kind=held["kind"], slots=slots)
    results = {}
    for name, answers in (
        ("knows_every_answer", {t["slot_id"]: t["answer"] for t in tasks}),
        ("always_undecided", {t["slot_id"]: ABSTAIN for t in tasks}),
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

"""Checks that a task's answer was not available to the system under test.

These detect known exposure routes. A clean report is not proof that a model never saw a public fix in training, so
public historical slots stay development material whatever this says.
"""

from __future__ import annotations

import hmac
from hashlib import sha256
from typing import Any

from .canonical import EvalError, digest
from .plan import instant, words

SHINGLE = 13
CONTAINMENT_LIMIT_BPS = 2000


def _shingles(text: str) -> set[tuple[str, ...]]:
    tokens = words(text)
    return {tuple(tokens[i : i + SHINGLE]) for i in range(len(tokens) - SHINGLE + 1)} or (
        {tuple(tokens)} if tokens else set()
    )


def containment_bps(needle: str, haystack: str) -> int:
    """Share of the needle's word sequences that also occur in the haystack."""
    wanted = _shingles(needle)
    if not wanted:
        return 0
    if len(next(iter(wanted))) < SHINGLE:  # short answers: look for the exact phrase
        phrase, body = " ".join(words(needle)), " ".join(words(haystack))
        return 10_000 if f" {phrase} " in f" {body} " else 0
    return len(wanted & _shingles(haystack)) * 10_000 // len(wanted)


def scan(
    slot: dict[str, Any],
    prompt: str,
    answer: str,
    corpus: list[dict[str, Any]],
    canaries: tuple[str, ...] = (),
    *,
    subject_digest: str,
) -> dict[str, Any]:
    """Compare one task with the documents an arm may retrieve. The report counts for that one subject only.

    Each corpus document needs `id`, `text`, `available_at` and `lineage`. The answer is used here and never returned.
    """
    findings: list[dict[str, str]] = []

    def add(code: str, where: str) -> None:
        findings.append({"code": code, "at": where})

    cutoff = instant(slot["cutoff"])
    fix = slot.get("fix_sha")
    if containment_bps(answer, prompt) >= CONTAINMENT_LIMIT_BPS:
        add("answer_in_prompt", "prompt")
    if fix and fix[:7] in prompt:
        add("fix_identity_in_prompt", "prompt")
    for document in corpus:
        text, where = document["text"], document["id"]
        if document["available_at"] is None:
            add("availability_unknown", where)
        elif instant(document["available_at"]) > cutoff:
            add("document_after_cutoff", where)
        if document["lineage"] is not None and document["lineage"] == slot["lineage"]:
            add("same_lineage_in_corpus", where)
        if fix and fix[:7] in text:
            add("fix_identity_in_corpus", where)
        if containment_bps(answer, text) >= CONTAINMENT_LIMIT_BPS:
            add("answer_in_corpus", where)
        if any(token and token in text for token in canaries):
            add("canary_in_corpus", where)
    body = {
        "slot_id": slot["slot_id"],
        "subject_digest": subject_digest,
        "prompt_digest": digest(prompt),
        "corpus_digest": digest(corpus),
        "corpus_documents": len(corpus),
        "findings": findings,
        "state": "contaminated" if findings else "no_exposure_found",
    }
    return {**body, "digest": digest(body)}


def check_report(report: dict[str, Any], subject_digest: str) -> None:
    """Refuse a report that was edited, that contradicts itself or that is about another subject."""
    if digest({k: v for k, v in report.items() if k != "digest"}) != report.get("digest"):
        raise EvalError("contamination_digest_mismatch", str(report.get("slot_id")))
    if report.get("subject_digest") != subject_digest:
        raise EvalError("contamination_for_other_subject", report["slot_id"])
    if report["state"] != ("contaminated" if report["findings"] else "no_exposure_found"):
        raise EvalError("contamination_contradicts_itself", report["slot_id"])


def commit(key: bytes, slot_id: str, answer: bytes) -> str:
    """Keyed commitment for a protected answer. Only a custodian calls this, with a key that stays in custody.

    A plain hash would let anyone confirm a guessed amount or verdict offline, so an unkeyed digest is never published.
    """
    if len(key) < 32:
        raise EvalError("custody_key_too_short")
    return hmac.new(key, slot_id.encode() + b"\0" + answer, sha256).hexdigest()


def verify_commitment(key: bytes, slot_id: str, answer: bytes, commitment: str) -> bool:
    return hmac.compare_digest(commit(key, slot_id, answer), commitment)

"""Checks that a task's answer was not available to the system under test.

These detect known exposure routes. A clean report is not proof that a model never saw a public fix in training, so
public historical slots stay development material whatever this says.
"""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from hashlib import sha256
from typing import Any

from .canonical import EvalError, digest
from .plan import instant, words

SHINGLE = 13
CONTAINMENT_LIMIT_BPS = 2000


class _Text:
    """One text in the two forms that a comparison needs."""

    def __init__(self, text: str) -> None:
        tokens = words(text)
        self.shingles = frozenset(tuple(tokens[i : i + SHINGLE]) for i in range(len(tokens) - SHINGLE + 1)) or (
            frozenset({tuple(tokens)}) if tokens else frozenset()
        )
        self.phrase = f" {' '.join(tokens)} "
        self.short = 0 < len(tokens) < SHINGLE


def _contained_bps(needle: _Text, haystack: _Text) -> int:
    if not needle.shingles:
        return 0
    if needle.short:  # short answers: look for the exact phrase
        return 10_000 if needle.phrase in haystack.phrase else 0
    return len(needle.shingles & haystack.shingles) * 10_000 // len(needle.shingles)


def containment_bps(needle: str, haystack: str) -> int:
    """Share of the needle's word sequences that also occur in the haystack."""
    return _contained_bps(_Text(needle), _Text(haystack))


class Corpus:
    """The documents of one arm, read once. A scan against this gives the same report as a scan against the list."""

    def __init__(self, documents: Sequence[dict[str, Any]]) -> None:
        self.documents = list(documents)
        self.digest = digest(self.documents)
        self.read = [
            (d, _Text(d["text"]), None if d["available_at"] is None else instant(d["available_at"]))
            for d in self.documents
        ]


def scan(
    slot: dict[str, Any],
    prompt: str,
    answer: str,
    corpus: list[dict[str, Any]] | Corpus,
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

    held = corpus if isinstance(corpus, Corpus) else Corpus(corpus)
    wanted, cutoff = _Text(answer), instant(slot["cutoff"])
    fix = (slot.get("fix_sha") or "")[:7].casefold()
    if _contained_bps(wanted, _Text(prompt)) >= CONTAINMENT_LIMIT_BPS:
        add("answer_in_prompt", "prompt")
    if fix and fix in prompt.casefold():
        add("fix_identity_in_prompt", "prompt")
    if any(token and token in prompt for token in canaries):
        add("canary_in_prompt", "prompt")
    for document, body_text, available in held.read:
        text, where = document["text"], document["id"]
        if available is None:
            add("availability_unknown", where)
        elif available > cutoff:
            add("document_after_cutoff", where)
        if document["lineage"] is not None and document["lineage"] == slot["lineage"]:
            add("same_lineage_in_corpus", where)
        if fix and fix in text.casefold():
            add("fix_identity_in_corpus", where)
        if _contained_bps(wanted, body_text) >= CONTAINMENT_LIMIT_BPS:
            add("answer_in_corpus", where)
        if any(token and token in text for token in canaries):
            add("canary_in_corpus", where)
    body = {
        "slot_id": slot["slot_id"],
        "subject_digest": subject_digest,
        "prompt_digest": digest(prompt),
        "corpus_digest": held.digest,
        "corpus_documents": len(held.documents),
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

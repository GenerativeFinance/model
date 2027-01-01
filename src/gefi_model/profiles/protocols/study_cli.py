"""`gefi-model study-review`. Reads synthetic metadata and prints a decision, or the view of one institution."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.config import Settings
from gefi_model.contracts import Contract, parse_timestamp
from gefi_model.profiles.protocols.assess import assess, decide, reproduce, terms_view
from gefi_model.profiles.protocols.eligibility import StudyRefused, evaluate, institution_view
from gefi_model.profiles.protocols.exchange import ProtocolExchange
from gefi_model.profiles.protocols.history import StudyBook
from gefi_model.profiles.protocols.rounds import RoundBook
from gefi_model.profiles.protocols.study import StudyAuthority, StudyEvidence
from gefi_model.profiles.protocols.terms import AssuranceDecision, RoundRecord, StudyTerms


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("authority", type=Path, help="a gefi.model.federated-authority.v1 file, from the authority")
    parser.add_argument("evidence", type=Path, help="a gefi.model.federated-evidence.v1 file, from the coordinator")
    parser.add_argument("--key-file", type=Path, required=True, help="at least 32 secret bytes for the commitments")
    parser.add_argument("--at", required=True, help="the time of the decision, YYYY-MM-DDTHH:MM:SSZ")
    either = parser.add_mutually_exclusive_group()
    either.add_argument("--book", type=Path, help="file of decided rounds; the round is entered there")
    either.add_argument("--institution", help="reference of an institution; prints only what it may see")
    parser.add_argument("--terms", type=Path, help="a gefi.model.federated-terms.v1 file, from the authority")
    parser.add_argument("--record", type=Path, help="a gefi.model.federated-round-record.v1 file, from the coordinator")
    parser.add_argument("--exchange", type=Path, help="a gefi.model.protocol-exchange.v1 file, the run of the backend")
    parser.add_argument("--reproduce", type=Path, help="an earlier decision with terms; checks that it still holds")
    parser.add_argument("--book-head", help="head of the book from your own note")


def _load[T: Contract](kind: type[T], path: Path) -> T:
    """A fault is reported without the text of the document, because an error could otherwise print a reference."""
    try:
        return kind.model_validate_json(canonical_bytes(strict_loads(path.read_bytes())))
    except ValidationError:
        raise StudyRefused("study_document_invalid") from None


def run(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that nothing is supported, or that the evidence claims more than is."""
    if args.book_head is not None and args.book is None:
        raise StudyRefused("study_document_invalid")
    authority, evidence = _load(StudyAuthority, args.authority), _load(StudyEvidence, args.evidence)
    key = args.key_file.read_bytes()
    try:
        now = int(parse_timestamp(args.at).timestamp())
    except ValueError:
        raise StudyRefused("study_document_invalid") from None
    if args.terms is not None or args.record is not None:
        return _with_terms(args, authority, evidence, key, now)
    if args.exchange is not None or args.reproduce is not None:
        raise StudyRefused("study_terms_missing")
    if args.institution is not None:
        view = institution_view(authority, evidence, args.institution, key=key, now=now)
        sys.stdout.write(view.model_dump_json(indent=2) + "\n")
        return int(bool(view.unmet))
    if args.book is None:
        decision = evaluate(authority, evidence, key=key, now=now)
    else:
        decision = RoundBook(args.book, clock=lambda: now).decide(
            authority, evidence, key=key, noted_head=args.book_head
        )
    sys.stdout.write(decision.model_dump_json(indent=2) + "\n")
    return int(decision.strongest_claim is None or bool(decision.refused_claims))


def _with_terms(
    args: argparse.Namespace, authority: StudyAuthority, evidence: StudyEvidence, key: bytes, now: int
) -> int:
    if args.terms is None:
        raise StudyRefused("study_terms_missing")
    terms = _load(StudyTerms, args.terms)
    if args.institution is not None:
        view = terms_view(authority, evidence, terms, args.institution, key=key, now=now)
        sys.stdout.write(view.model_dump_json(indent=2) + "\n")
        return int(bool(view.unmet))
    if args.record is None:
        raise StudyRefused("study_terms_missing")
    record = _load(RoundRecord, args.record)
    exchange = None if args.exchange is None else _load(ProtocolExchange, args.exchange)
    book = None if args.book is None else StudyBook(args.book, clock=lambda: now, noted_head=args.book_head)
    if book is not None:  # A book that saw a later time keeps to it.
        now = book.now()
    if args.reproduce is not None:
        decision, history = _load(AssuranceDecision, args.reproduce), None if book is None else book.history()
        try:
            reproduce(decision, authority, evidence, terms, record, exchange, key=key, now=now, history=history)
        except StudyRefused as error:
            if book is not None and error.code == "decision_expired" and (end := decision.valid_until) is not None:
                book.decided(lambda at: at >= int(parse_timestamp(end).timestamp()), now)
            raise
        if book is not None and history is not None:
            book.require_current(decision, checked_head=history.head)
    elif book is None:
        decision = assess(authority, evidence, terms, record, exchange, key=key, now=now)
    else:
        decision = decide(book, authority, evidence, terms, record, exchange, key=key)
    sys.stdout.write(decision.model_dump_json(indent=2) + "\n")
    return int(decision.strongest_claim is None or bool(decision.refused_claims))

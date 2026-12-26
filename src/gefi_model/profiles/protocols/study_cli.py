"""`gefi-model study-review`. Reads synthetic metadata and prints a decision, or the view of one institution."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.config import Settings
from gefi_model.contracts import Contract, parse_timestamp
from gefi_model.profiles.protocols.eligibility import StudyRefused, evaluate, institution_view
from gefi_model.profiles.protocols.rounds import RoundBook
from gefi_model.profiles.protocols.study import StudyAuthority, StudyEvidence


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("authority", type=Path, help="a gefi.model.federated-authority.v1 file, from the authority")
    parser.add_argument("evidence", type=Path, help="a gefi.model.federated-evidence.v1 file, from the coordinator")
    parser.add_argument("--key-file", type=Path, required=True, help="at least 32 secret bytes for the commitments")
    parser.add_argument("--at", required=True, help="the time of the decision, YYYY-MM-DDTHH:MM:SSZ")
    either = parser.add_mutually_exclusive_group()
    either.add_argument("--book", type=Path, help="file of decided rounds; the round is entered there")
    either.add_argument("--institution", help="reference of an institution; prints only what it may see")
    parser.add_argument("--book-head", help="head of the book from your own note")


def _load[T: Contract](kind: type[T], path: Path) -> T:
    """A fault is reported without the text of the document, because an error could otherwise print a reference."""
    try:
        return kind.model_validate_json(canonical_bytes(strict_loads(path.read_bytes())))
    except ValidationError:
        raise StudyRefused("study_document_invalid") from None


def run(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that nothing is supported, or that the evidence claims more than is."""
    authority, evidence = _load(StudyAuthority, args.authority), _load(StudyEvidence, args.evidence)
    key = args.key_file.read_bytes()
    try:
        now = int(parse_timestamp(args.at).timestamp())
    except ValueError:
        raise StudyRefused("study_document_invalid") from None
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

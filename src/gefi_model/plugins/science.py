"""`gefi-model science`: check an owner's criteria or a custodian's book. It approves nothing."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from gefi_model.canonical import strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry
from gefi_model.contracts.common import format_timestamp
from gefi_model.errors import ContractError, ReasonCode
from gefi_model.plugins import Command, Plugin
from gefi_model.science import CustodyEntry, ReviewPackage, ScientificCriteria, read_book
from gefi_model.science.capabilities import CapabilityMatrix, CapabilityRequest, capability_matrix

CONTRACTS = (ScientificCriteria, CustodyEntry, ReviewPackage, CapabilityRequest, CapabilityMatrix)


def _arguments(parser: argparse.ArgumentParser) -> None:
    kinds = parser.add_subparsers(dest="kind", required=True)
    for name, about in (("criteria", "one criteria document"), ("custody", "a JSON list of custody entries")):
        kinds.add_parser(name, help=about).add_argument("file", help="path, or - for stdin")
    matrix = kinds.add_parser("capability-matrix", help="inspect a capability request without granting authority")
    matrix.add_argument("file", help="path, or - for stdin")


def _run(args: argparse.Namespace, _settings: Settings) -> int:
    registry = ContractRegistry(CONTRACTS)
    raw = read_document(args.file)
    if args.kind == "capability-matrix":
        request = registry.parse(raw)
        if not isinstance(request, CapabilityRequest):
            raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "this is no capability request")
        emit(capability_matrix(request, format_timestamp(datetime.now(UTC))).to_wire())
        return 0
    if args.kind == "criteria":
        criteria = registry.parse(raw)
        if not isinstance(criteria, ScientificCriteria):
            raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "this is no criteria document")
        still = list(criteria.open_stages)
        emit({"ok": not still, "digest": criteria.digest(), "claim": criteria.claim, "criterion_not_set": still})
        return 1 if still else 0
    rows = strict_loads(raw)
    if not isinstance(rows, list):
        raise ContractError(ReasonCode.INVALID_FIELD, "a book is a list of entries")
    book = [entry for row in rows if isinstance(entry := registry.parse_value(row), CustodyEntry)]
    if len(book) != len(rows):
        raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "a book holds custody entries only")
    sets, head, problems = read_book(book)
    emit({"ok": not problems, "head": head, "problems": problems, "sets": {k: v.state for k, v in sets.items()}})
    return 1 if problems else 0


PLUGIN = Plugin(
    name="science",
    owner="workspace",
    commands=(Command("science", "check criteria, custody and financial capability evidence", _arguments, _run),),
    contracts=CONTRACTS,
)

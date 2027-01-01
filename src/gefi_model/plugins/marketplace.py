"""Marketplace contracts and the offline specialist availability catalogue."""

import argparse
from datetime import UTC, datetime

from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry
from gefi_model.contracts.common import format_timestamp
from gefi_model.errors import ContractError, ReasonCode
from gefi_model.marketplace import Admission, Appeal, AppealView, Comparison, Listing, RunRequest, Shelf
from gefi_model.marketplace.portfolio import PortfolioRequest, SpecialistCatalogue, specialist_catalogue
from gefi_model.plugins import Command, Plugin


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", help="catalogue request, or - for stdin")


def _run(args: argparse.Namespace, _settings: Settings) -> int:
    request = ContractRegistry((PortfolioRequest,)).parse(read_document(args.file))
    if not isinstance(request, PortfolioRequest):
        raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "this is no specialist availability request")
    emit(specialist_catalogue(request, format_timestamp(datetime.now(UTC))).to_wire())
    return 0


PLUGIN = Plugin(
    name="marketplace",
    owner="workspace",
    commands=(
        Command("specialist-catalogue", "show read-only availability by specialist and capability", _arguments, _run),
    ),
    contracts=(
        Shelf,
        Listing,
        RunRequest,
        Admission,
        Comparison,
        Appeal,
        AppealView,
        PortfolioRequest,
        SpecialistCatalogue,
    ),
)

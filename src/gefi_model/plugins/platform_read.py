"""Installed platform response contracts and synthetic examples."""

from __future__ import annotations

import argparse

from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry
from gefi_model.controller.chart_rehearsal import NOW
from gefi_model.controller.platform_read import ChartRead, PlatformReadReply, PlatformReadRequest, platform_read
from gefi_model.controller.platform_rehearsal import ACTOR, PlatformFixture
from gefi_model.errors import ContractError, ReasonCode
from gefi_model.plugins import Command, Plugin


def _arguments(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--example", choices=("chart", "saved-chart", "research", "availability", "evaluation"))
    mode.add_argument("--request", help="path, or - for stdin")
    parser.add_argument("--mock", action="store_true", help="enable packaged synthetic fixtures")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    if args.example:
        fixture = PlatformFixture(saved=args.example == "saved-chart")
        emit(fixture.example("chart" if args.example == "saved-chart" else args.example).to_wire())
        return 0
    request = ContractRegistry((PlatformReadRequest,)).parse(read_document(args.request))
    if not isinstance(request, PlatformReadRequest):
        raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "this is no platform read request")
    if args.mock:
        saved = isinstance(request.operation, ChartRead) and request.operation.request.origin.kind == "specialist_run"
        reply = platform_read(request, ACTOR, PlatformFixture(saved=saved), now=lambda: NOW)
    else:
        reply = platform_read(request, None)
    emit(reply.to_wire())
    return 0 if reply.status == "ok" else 2


PLUGIN = Plugin(
    name="platform-read",
    owner="workspace",
    contracts=(PlatformReadRequest, PlatformReadReply),
    commands=(Command("platform-read", "render a scoped versioned reply on packaged fixtures", _arguments, _run),),
)

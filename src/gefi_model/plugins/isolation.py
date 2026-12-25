"""Session 4: published authority and protocol review contracts."""

import argparse
import sys
from pathlib import Path

from gefi_model.config import Settings
from gefi_model.plugins import Command, Plugin
from gefi_model.policy.grants import Approval, Grant
from gefi_model.profiles.protocols.exchange import ProtocolExchange, ProtocolReview
from gefi_model.profiles.protocols.review import review


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("exchange", type=Path, help="a gefi.model.protocol-exchange.v1 file")


def _review(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that the answer contradicts the documentation or a claim goes too far."""
    result = review(ProtocolExchange.model_validate_json(args.exchange.read_bytes()))
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return int(result.verdict == "contradicted" or any(f.code == "claim_not_supported" for f in result.findings))


PLUGIN = Plugin(
    name="isolation",
    owner="session-4",
    contracts=(Grant, Approval, ProtocolExchange, ProtocolReview),
    commands=(Command("protocol-review", "Review one recorded protocol exchange.", _configure, _review),),
)

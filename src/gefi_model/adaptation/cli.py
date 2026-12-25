"""`gefi-model adaptation-decide`: read evidence, print the decision. It starts nothing."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from gefi_model.adaptation.contracts import AdaptationEvidence
from gefi_model.adaptation.gate import decide
from gefi_model.config import Settings
from gefi_model.knowledge.policy import Refused
from gefi_model.knowledge.storage import utc_now
from gefi_model.plugins import Command


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("evidence", type=Path, help="JSON file; what is missing counts as not measured")
    parser.add_argument("--id", required=True, help="identifier of this decision")
    parser.add_argument("--author", required=True, help="who prepared the evidence")


def _run(args: argparse.Namespace, _settings: Settings) -> int:
    try:
        evidence = AdaptationEvidence.model_validate_json(args.evidence.read_bytes())
        decision = decide(evidence, decision_id=args.id, author=args.author, decided_at=utc_now())
    except (OSError, ValidationError):
        raise Refused("evidence_invalid") from None
    sys.stdout.write(json.dumps(decision.to_wire(), indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


COMMANDS = (Command("adaptation-decide", "say whether adaptation is worth proposing", _configure, _run),)

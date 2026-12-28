"""Commands that read evidence and print a decision. They start nothing and change no route."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from gefi_model.adaptation.contracts import AdaptationEvidence
from gefi_model.adaptation.evidence import ComparisonSupplement, read_table
from gefi_model.adaptation.gate import decide
from gefi_model.adaptation.ledger import DecisionLedger
from gefi_model.adaptation.portfolio import Limits, decide_portfolio
from gefi_model.adaptation.records import RoutingImport
from gefi_model.canonical import strict_loads
from gefi_model.config import Settings
from gefi_model.errors import ContractError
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


def _configure_portfolio(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("table", type=Path, help="gefi.model.domain-comparison.v1")
    parser.add_argument("--supplement", type=Path, required=True, help="what the evaluator states beside the table")
    parser.add_argument("--limits", type=Path, required=True, help="the owner's limits, set before the results")
    parser.add_argument("--problems", type=Path, help="JSON: manifest digest to the codes that rights owners report")
    parser.add_argument("--id", required=True, help="identifier of this decision")


def _portfolio(args: argparse.Namespace, _settings: Settings) -> int:
    try:
        table: Any = strict_loads(args.table.read_bytes())
        supplement = ComparisonSupplement.model_validate_json(args.supplement.read_bytes())
        limits = Limits.model_validate_json(args.limits.read_bytes())
        known: Any = strict_loads(args.problems.read_bytes()) if args.problems else {}
        if not isinstance(table, dict) or not isinstance(known, dict):
            raise Refused("evidence_invalid")
        # An approach that no owner of rights answered for is not taken to be free of problems.
        evidence = read_table(table, supplement, lambda manifest: known.get(manifest, ["rights_not_checked"]))
    except (OSError, ValidationError, ContractError):
        raise Refused("evidence_invalid") from None
    decision = decide_portfolio(evidence.baseline, evidence.candidates, limits, decision_id=args.id, now=utc_now())
    shown = {"decision": decision.to_wire(), "gaps": {name: list(found) for name, found in evidence.gaps.items()}}
    sys.stdout.write(json.dumps(shown, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _configure_import(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("records", type=Path, nargs="+", help="gefi.model.routing-evidence.v1, one file for each route")
    parser.add_argument("--statement", type=Path, required=True, help="gefi.model.routing-import.v1")
    parser.add_argument("--limits", type=Path, required=True, help="the owner's limits, set before the results")
    parser.add_argument(
        "--problems", type=Path, help="JSON: digest of a manifest or of the limits to its owner's codes"
    )
    parser.add_argument("--actor", required=True, help="who imports")
    parser.add_argument("--record", action="store_true", help="write a new decision into the private ledger")


def _ledger(settings: Settings, *, create: bool) -> DecisionLedger:
    path = settings.state_dir / "adaptation" / "decisions.db"
    return DecisionLedger(path if create or path.exists() else ":memory:")


def _import(args: argparse.Namespace, settings: Settings) -> int:
    try:
        records: list[Any] = [strict_loads(path.read_bytes()) for path in args.records]
        statement = RoutingImport.model_validate_json(args.statement.read_bytes())
        limits = Limits.model_validate_json(args.limits.read_bytes())
        known: Any = strict_loads(args.problems.read_bytes()) if args.problems else {}
        if not isinstance(known, dict):
            raise Refused("evidence_invalid")
    except (OSError, ValidationError, ContractError):
        raise Refused("evidence_invalid") from None
    with _ledger(settings, create=args.record) as ledger:
        shown = ledger.propose(
            records,
            statement,
            limits,
            lambda subject: known.get(subject, ["rights_not_checked"]),
            actor=args.actor,
            record=args.record,
        )
    sys.stdout.write(json.dumps(shown, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _configure_withdraw(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("evidence", help="the `evidence` or `record` digest that routing-import printed")
    parser.add_argument("--unseen", action="store_true", help="also when no recorded decision used this evidence")
    parser.add_argument("--actor", required=True)
    parser.add_argument("--reason", required=True, help="a code, not a sentence")


def _withdraw(args: argparse.Namespace, settings: Settings) -> int:
    with _ledger(settings, create=True) as ledger:
        new = ledger.withdraw(args.evidence, actor=args.actor, reason=args.reason, unseen=args.unseen)
    sys.stdout.write(json.dumps({"asked": args.evidence, "withdrawn": True, "new": new}, sort_keys=True) + "\n")
    return 0


COMMANDS = (
    Command("adaptation-decide", "say whether adaptation is worth proposing", _configure, _run),
    Command(
        "portfolio-decide", "propose the simplest proven approach for each domain", _configure_portfolio, _portfolio
    ),
    Command(
        "routing-import", "show what measured routes would change, without changing it", _configure_import, _import
    ),
    Command("routing-withdraw", "take back evidence for good", _configure_withdraw, _withdraw),
)

"""Session 4: published authority, review and operations contracts and commands."""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from gefi_model.config import Settings
from gefi_model.ops.cli import configure as configure_ops
from gefi_model.ops.cli import run as run_ops
from gefi_model.ops.contracts import (
    BackupManifest,
    CostRates,
    HealthReport,
    OpsEvent,
    OpsLimits,
    RestoreReceipt,
    Scorecard,
    TrustEntry,
)
from gefi_model.plugins import Command, Plugin
from gefi_model.policy.grants import Approval, Grant
from gefi_model.profiles.operations.release import ReleaseEvidence, ReleaseReview, review_release
from gefi_model.profiles.operations.replay import review as review_trace
from gefi_model.profiles.operations.trace import JobReview, JobTrace
from gefi_model.profiles.protocols.exchange import ProtocolExchange, ProtocolReview
from gefi_model.profiles.protocols.review import review
from gefi_model.profiles.protocols.study import InstitutionView, StudyAuthority, StudyDecision, StudyEvidence
from gefi_model.profiles.protocols.study_cli import configure as configure_study
from gefi_model.profiles.protocols.study_cli import run as run_study
from gefi_model.profiles.protocols.terms import AssuranceDecision, RoundRecord, StudyTerms
from gefi_model.runner.configuration import review_configuration
from gefi_model.runner.evidence import RunVerification
from gefi_model.runner.images import ImageContract
from gefi_model.runner.independence import RunIndependence
from gefi_model.runner.machine import MachineContract, MachineQualification
from gefi_model.runner.observation import HostObservation, HostRunAuthorization, HostVerification
from gefi_model.runner.observation import configure as configure_host
from gefi_model.runner.observation import run as run_host


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("exchange", type=Path, help="a gefi.model.protocol-exchange.v1 file")


def _review(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that the answer contradicts the documentation or a claim goes too far."""
    result = review(ProtocolExchange.model_validate_json(args.exchange.read_bytes()))
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return int(result.verdict == "contradicted" or any(f.code == "claim_not_supported" for f in result.findings))


def _file(contract: str) -> Callable[[argparse.ArgumentParser], None]:
    def configure(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("file", type=Path, help=f"a {contract} file")

    return configure


def _job(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that the record breaks a rule. Open questions alone give 0, and the verdict names them."""
    result = review_trace(JobTrace.model_validate_json(args.file.read_bytes()))
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return int(result.verdict == "contradicted")


def _release(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that nothing positive can be said about the release."""
    result = review_release(ReleaseEvidence.model_validate_json(args.file.read_bytes()))
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return int(result.statement == "no_positive_statement")


def _machine(args: argparse.Namespace, _: Settings) -> int:
    """Exit code 1 means that no machine may be made like this. 0 allows nothing: a signed record is still needed."""
    contract, findings = review_configuration(args.file.read_bytes())
    for item in findings:
        sys.stdout.write(f"{item.code}: {item.place}\n")
    if contract is not None:
        sys.stdout.write(contract.model_dump_json(indent=2) + f"\nmachine_digest: {contract.digest()}\n")
    return int(contract is None)


PLUGIN = Plugin(
    name="isolation",
    owner="session-4",
    contracts=(
        Grant,
        Approval,
        ProtocolExchange,
        ProtocolReview,
        StudyAuthority,
        StudyEvidence,
        StudyDecision,
        InstitutionView,
        StudyTerms,
        RoundRecord,
        AssuranceDecision,
        JobTrace,
        JobReview,
        ReleaseEvidence,
        ReleaseReview,
        OpsEvent,
        OpsLimits,
        CostRates,
        Scorecard,
        TrustEntry,
        BackupManifest,
        RestoreReceipt,
        HealthReport,
        ImageContract,
        RunVerification,
        MachineContract,
        MachineQualification,
        HostRunAuthorization,
        HostObservation,
        HostVerification,
        RunIndependence,
    ),
    commands=(
        Command("protocol-review", "Review one recorded protocol exchange.", _configure, _review),
        Command("study-review", "Decide what one federated round supports.", configure_study, run_study),
        Command("job-review", "Replay one recorded job trace.", _file(JobTrace.CONTRACT), _job),
        Command("release-review", "Review recorded release evidence.", _file(ReleaseEvidence.CONTRACT), _release),
        Command("machine-review", "Check a machine configuration without a machine.", _file("neutral JSON"), _machine),
        Command("host-review", "Compare a machine's receipt with what was seen on its host.", configure_host, run_host),
        Command("ops", "Operate local state: health, halt, cost, withdrawal, backup, restore.", configure_ops, run_ops),
    ),
)

"""`gefi-model specialist-readiness`: what is missing before a rehearsal, a measurement or a use. It only reads.

It opens no connection, downloads nothing, asks no model and makes no file. The checks behind real evidence belong to
other components and none of them is joined here yet, so real evidence is reported as not verified. That is on purpose:
a document that says yes about itself is no evidence.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from gefi_model.canonical import strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import ContractRegistry
from gefi_model.contracts.common import format_timestamp
from gefi_model.controller import readiness
from gefi_model.controller.readiness import Local, ReadinessEvidence, RunTimings, Subject
from gefi_model.errors import GefiModelError
from gefi_model.evaluation.corporate import reference
from gefi_model.plugins import Command, Plugin
from gefi_model.plugins.specialist_rehearsal import SCHEMA, fixture, independent_runway

STORE = "specialist-runs.sqlite3"


def _asset() -> str | None:
    try:
        held = fixture()
        return None if held["schema"] == SCHEMA else "fixture_malformed"
    except GefiModelError as error:
        return error.code


def _engine() -> str | None:
    """One hand value of the reference, so that a broken installation shows before a run does."""
    value = {
        "currency": "USD", "minorDigits": 2, "startDate": "2026-01-01", "horizonMonths": 1,
        "openingCashMinor": "300", "thresholdMinor": "0", "monthlyReceiptsMinor": "100", "monthlyPaymentsMinor": "250",
        "growthPpm": 0, "collectionDelayDays": 0, "events": [],
    }  # fmt: skip
    whole = {
        "cash": value, "hires": [], "funding": [], "fundingScenarioId": "none", "sourceObservedOn": "2025-12-31",
        "maxAgeDays": 45, "stalePolicy": "block",
    }  # fmt: skip
    answer = reference.answer("runway", whole).get("value", {})
    points = answer.get("projection", {}).get("points", [])
    if not points or points[-1]["closingMinor"] != "150":
        return "reference_engine_wrong"
    try:
        independent_runway(whole, answer)
    except GefiModelError as error:
        return error.code
    return None


def _state(folder: Path) -> str | None:
    """Without making anything. A folder that is not there yet is made private by the first run."""
    try:
        found = folder.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return "private_state_unsafe"
    good = stat.S_ISDIR(found.st_mode) and found.st_uid == os.geteuid() and not found.st_mode & 0o077
    return None if good else "private_state_unsafe"


def _enabled(store: Path) -> str | None:
    if not os.path.lexists(store):
        return None
    try:
        db = sqlite3.connect(f"{store.absolute().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            row = db.execute("SELECT value FROM control WHERE name='disabled'").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return "run_store_unreadable"
    return "specialist_runs_disabled" if row and row[0] else None


def local(settings: Settings, mode: readiness.Mode) -> list[Local]:
    checks = [
        Local("package_assets", _asset(), "Install the wheel again."),
        Local("reference_engine", _engine(), "Install the wheel again. Trust no calculation until this is gone."),
        Local(
            "operator_named",
            None if settings.operators else "operator_missing",
            "Name at least one operator in the configuration.",
        ),
        Local("private_state", _state(settings.state_dir), "Look at the state folder, then make it private."),
        Local(
            "runs_enabled",
            _enabled(settings.state_dir / STORE),
            "Find out why the runs were switched off before anybody switches them on.",
        ),
    ]
    if mode != "rehearse":
        there = importlib.util.find_spec("gefi_model.evaluation.explanation") is not None
        checks.append(
            Local(
                "explanation_check",
                None if there else "validator_missing",
                "Install a version that has the independent check of explanations.",
            )
        )
        checks.append(
            Local(
                "approved_local_backend",
                "specialist_backend_unavailable",
                "Connect the approved runtime, pinned calculation and rights-checked evidence ports.",
            )
        )
    return checks


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    check = actions.add_parser("check", help="list what is there and what is missing for one purpose")
    check.add_argument("mode", choices=readiness.MODES)
    check.add_argument("--subject", type=Path, help="document with model, host, tenant, protocol and revision")
    check.add_argument("--evidence", type=Path, action="append", default=[], help="evidence document; repeat as needed")
    join = actions.add_parser("timings", help="join what several components measured about one run")
    join.add_argument("run_key")
    join.add_argument("records", nargs="+")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    registry = ContractRegistry((ReadinessEvidence, RunTimings))
    if args.action == "timings":
        records = [registry.parse(read_document(name)) for name in args.records]
        if not all(isinstance(record, RunTimings) for record in records):
            raise GefiModelError("document_unexpected", "one of the documents holds no timings")
        emit(readiness.timings(args.run_key, [record for record in records if isinstance(record, RunTimings)]))
        return 0
    subject = None
    if args.subject is not None:
        try:
            subject = Subject.model_validate(strict_loads(read_document(str(args.subject))))
        except ValidationError:
            raise GefiModelError("subject_malformed", "a subject has model, host, tenant, protocol, revision") from None
    given = [registry.parse(read_document(str(path))) for path in args.evidence]
    if not all(isinstance(item, ReadinessEvidence) for item in given):
        raise GefiModelError("document_unexpected", "one of the documents holds no evidence")
    found = readiness.report(
        args.mode,
        format_timestamp(datetime.now(UTC)),
        local(settings, args.mode),
        subject=subject,
        evidence=[item for item in given if isinstance(item, ReadinessEvidence)],
    )
    emit(
        {
            "report": found.to_wire(),
            "to_do": [
                {"requirement": check.requirement, "reason": check.reason, "who": check.role, "next": check.next}
                for check in found.checks
                if check.state != "held"
            ],
        }
    )
    return 0 if found.state == "nothing_missing" else 1


PLUGIN = Plugin(
    name="specialist-readiness",
    owner="workspace",
    contracts=(*readiness.READINESS_CONTRACTS, RunTimings),
    commands=(Command("specialist-readiness", "what is missing before a specialist may be used", _arguments, _run),),
)

"""`gefi-model pilot`: the first supervised repair. People authorize and decide with `gefi-model task`."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path

from gefi_model.cli import emit
from gefi_model.config import Settings
from gefi_model.contracts import Principal
from gefi_model.controller import Controller, Journal
from gefi_model.controller.export import export_packet
from gefi_model.controller.states import State
from gefi_model.errors import ConfigError, ReasonCode
from gefi_model.pilots.components import PilotExecutor, PilotReplay, Workbench
from gefi_model.pilots.repair import candidate_patch, compare_upstream, execute, prepare, verify_pair
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.spec import Pilot
from gefi_model.plugins import Command, Plugin


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", type=Path, default=Path("pilots/repair-01"))
    parser.add_argument("--clone", type=Path, help="local clone (default: product_repo from the settings)")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("verify", help="show that the defect and its fix are real")
    actions.add_parser("prepare", help="verify, then plan the task").add_argument("--operator", required=True)
    run = actions.add_parser("execute", help="propose, test and replay the candidate of an authorized task")
    run.add_argument("--out", type=Path, required=True, help="new directory for the review packet")
    run.add_argument("--candidate", type=Path, help="other text for the one writable file")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    clone = args.clone or settings.product_repo
    if clone is None:
        raise ConfigError(ReasonCode.INVALID_CONFIG, "set product_repo or pass --clone")
    pilot = Pilot(args.dir)
    bench = Workbench(pilot, clone, Sandbox())
    if args.action == "verify":
        report = verify_pair(bench)
        emit(report)
        return 0 if report["ok"] else 1
    journal = Journal(settings.state_dir / "controller.sqlite3")
    try:
        controller = Controller(journal, settings, operators=frozenset(settings.operators))
        if args.action == "prepare":
            emit(asdict(prepare(controller, bench, Principal(kind="human", id=args.operator))))
            return 0
        patch = candidate_patch(bench, args.candidate.read_bytes() if args.candidate else None)
        view = execute(controller, PilotExecutor(bench), PilotReplay(bench), patch, pilot.spec.pilot_id)
        if view.state is not State.AWAITING_HUMAN:
            emit(asdict(view))
            return 1
        packet, stored = controller.packet(view.task_id)
        export_packet(packet, stored, args.out)
        emit({**asdict(view), "upstream_test_for_information": compare_upstream(bench, stored)})
        return 0
    finally:
        journal.close()


PLUGIN = Plugin(
    name="repair01",
    owner="workspace",
    commands=(Command("pilot", "run the first supervised repair", _arguments, _run),),
)

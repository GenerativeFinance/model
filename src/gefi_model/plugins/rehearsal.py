"""`gefi-model rehearse`: the supervised workflow on an invented product, with session 4's operating limits around it.

This file joins modules of different sessions, which the modules themselves must not do.
"""

from __future__ import annotations

import argparse
import tempfile
import time
from dataclasses import dataclass, field
from importlib.resources import as_file, files
from pathlib import Path
from typing import Literal

from gefi_model.cli import emit
from gefi_model.config import Settings
from gefi_model.contracts import Integration, Task
from gefi_model.ops.contracts import Usage
from gefi_model.ops.drill import BUILD, Site
from gefi_model.ops.service import Operations
from gefi_model.pilots.rehearsal import load, make_product, rehearse
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.teamwork import TeamCase, load_team, rehearse_team
from gefi_model.plugins import Command, Plugin


@dataclass
class OperationsGate:
    """`ports.RunGate` over `ops.Operations`. A run reserves its whole time, and the emergency halt voids its result."""

    operations: Operations
    build: str
    """Commit of the assistant's own code."""
    integration: Integration = Integration.MOCK
    runs: list[str] = field(default_factory=list)

    def start(self, task: Task, run_id: str, role: str, binding: str, wall_seconds: int) -> None:
        self.operations.start_run(
            repo=task.repo,
            task_id=task.task_id,
            run_id=run_id,
            integration=self.integration,
            role=role,
            model_id=None,
            build=self.build,
            binding=binding,
            reserved_machine_ms=wall_seconds * 1000,
            reserved_hosted_microusd=0,
            hosted_approval=None,
        )
        self.runs.append(run_id)

    def finish(self, run_id: str, outcome: Literal["succeeded", "failed", "timed_out"], wall_ms: int | None) -> None:
        self.operations.events.finish(run_id, outcome, Usage(test_ms=wall_ms, machine_ms=wall_ms, hosted_microusd=0))


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("case", nargs="?", help="one case (default: all)")
    parser.add_argument("--team", action="store_true", help="tasks that several specialists do together")
    parser.add_argument("--dir", type=Path, help="override the bundled synthetic cases")
    parser.add_argument(
        "--no-isolation", action="store_true", help="run the invented product's own tests without namespaces"
    )


def _run(args: argparse.Namespace, settings: Settings) -> int:
    if args.dir is not None:
        return _rehearse(args, args.dir)
    name = "team" if args.team else "rehearsal"
    bundled = files("gefi_model.pilots").joinpath("assets", name)
    if bundled.is_dir():
        with as_file(bundled) as directory:
            return _rehearse(args, directory)
    # Editable installs use the tracked fixtures from their own checkout.
    return _rehearse(args, Path(__file__).resolve().parents[3] / "pilots" / name)


def _rehearse(args: argparse.Namespace, directory: Path) -> int:
    started = time.monotonic()
    cases = load_team(directory) if args.team else load(directory)
    sandbox = Sandbox(require_isolation=not args.no_isolation)
    reports = []
    with tempfile.TemporaryDirectory(prefix="gefi-rehearse-") as name:
        folder = Path(name)
        base_sha = make_product(directory, folder / "product")
        # Synthetic keys and limits of session 4's drill. They authorize nothing outside this folder.
        site = Site(folder / "operations")
        operations = site.operations(None)
        site.release(operations)
        gate = OperationsGate(operations, BUILD)
        setup_ms = round((time.monotonic() - started) * 1000)
        for case in cases.cases:
            if args.case in (None, case.case_id):
                place = folder / case.case_id
                place.mkdir(mode=0o700)
                where = (cases.repo, folder / "product", base_sha, place, sandbox, gate)
                reports.append(rehearse_team(case, *where) if isinstance(case, TeamCase) else rehearse(case, *where))
    good = "ended_as_planned" if args.team else "stopped_at_the_human_decision"
    ok = bool(reports) and all(report[good] for report in reports)
    emit({"ok": ok, "integration": "mock", "isolated": sandbox.isolated, "setup_ms": setup_ms, "rehearsals": reports})
    return 0 if ok else 1


PLUGIN = Plugin(
    name="rehearsal",
    owner="workspace",
    commands=(Command("rehearse", "rehearse the supervised workflow locally", _arguments, _run),),
)

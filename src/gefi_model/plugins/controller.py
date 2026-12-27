"""`gefi-model task` and `gefi-model intake`."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from gefi_model.adapters.github import (
    GitHubReader,
    HttpsTransport,
    IntakeSnapshot,
    snapshot_issue,
    task_from_snapshot,
)
from gefi_model.adapters.github.forge import ForgeGrant
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import AcceptanceCriterion, Capability, ContractRegistry, Principal, Task
from gefi_model.controller import Controller, Journal, TaskView
from gefi_model.controller.documents import CONTROLLER_CONTRACTS
from gefi_model.controller.export import export_packet
from gefi_model.errors import ContractError, GefiModelError, ReasonCode
from gefi_model.plugins import Command, Plugin
from gefi_model.ports import TestManifest


def _human(name: str) -> Principal:
    return Principal(kind="human", id=name)


def _show(view: TaskView) -> None:
    emit(asdict(view))


def _task_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)

    def add(name: str, text: str, *arguments: str) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text)
        for argument in arguments:
            if argument.startswith("--"):
                sub.add_argument(argument, required=True)
            else:
                sub.add_argument(argument)
        return sub

    add("submit", "record a task document", "file").add_argument("--snapshot", help="snapshot it was made from")
    add("scope", "check limits and ownership", "task_id")
    add("plan", "make a plan from the template (a mock planner)", "task_id").add_argument(
        "--manifest", required=True, help="JSON file with test_ids and protected files"
    )
    add("authorize", "permit work on one exact plan", "task_id", "--operator", "--plan-digest", "--manifest-digest")
    add("status", "show one task or all").add_argument("task_id", nargs="?")
    add("cancel", "stop a task", "task_id", "--operator", "--reason")
    add("export", "write the review packet to a new directory", "task_id", "--out")
    decide = add("decide", "accept or reject a packet", "task_id", "--operator", "--packet-digest", "--base-sha")
    decide.add_argument("--reason", required=True)
    decide.add_argument("verdict", choices=["accept", "reject"])
    add("recover", "apply expired leases and deadlines")
    add("verify", "check the journal's integrity")
    add("log", "print a task's events", "task_id")


def _manifest(name: str) -> TestManifest:
    try:
        return TestManifest.model_validate_json(canonical_bytes(strict_loads(read_document(name))))
    except ValidationError as failure:
        first = failure.errors(include_url=False, include_input=False)[0]
        raise ContractError(ReasonCode.INVALID_FIELD, f"test manifest: {first['msg']}") from None


def _run_task(args: argparse.Namespace, settings: Settings) -> int:
    journal = Journal(settings.state_dir / "controller.sqlite3")
    try:
        controller = Controller(journal, settings, operators=frozenset(settings.operators))
        _dispatch(args, controller, journal)
    finally:
        journal.close()
    return 0


def _dispatch(args: argparse.Namespace, controller: Controller, journal: Journal) -> None:
    registry = ContractRegistry((Task, IntakeSnapshot))
    match args.action:
        case "submit":
            task = registry.parse(read_document(args.file))
            snapshot = registry.parse(read_document(args.snapshot)) if args.snapshot else None
            if not isinstance(task, Task) or not (snapshot is None or isinstance(snapshot, IntakeSnapshot)):
                raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "expected a task, and optionally a snapshot")
            _show(controller.submit(task, snapshot))
        case "scope":
            _show(controller.scope(args.task_id))
        case "plan":
            manifest = _manifest(args.manifest)
            _show(controller.plan(args.task_id, TemplatePlanner(manifest.test_ids), manifest))
        case "authorize":
            _show(controller.authorize(args.task_id, _human(args.operator), args.plan_digest, args.manifest_digest))
        case "status":
            views = (controller.view(args.task_id),) if args.task_id else controller.tasks()
            emit([asdict(view) for view in views])
        case "cancel":
            _show(controller.cancel(args.task_id, _human(args.operator), args.reason))
        case "export":
            packet, patch = controller.packet(args.task_id)
            files = export_packet(packet, patch, Path(args.out))
            emit({"packet_digest": packet.digest(), "files": [str(f) for f in files]})
        case "decide":
            _show(
                controller.decide(
                    args.task_id,
                    _human(args.operator),
                    packet_digest=args.packet_digest,
                    base_sha=args.base_sha,
                    accept=args.verdict == "accept",
                    reason=args.reason,
                )
            )
        case "recover":
            emit([asdict(view) for view in controller.recover()])
        case "verify":
            emit({"ok": True, **journal.verify()})
        case "log":
            controller.view(args.task_id)
            emit(journal.events(args.task_id))


def _intake_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default="GenerativeFinance/gefi")
    parser.add_argument("--issue", type=int, required=True)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--operator", required=True)
    parser.add_argument("--path", action="append", default=[], help="path a writer may change; repeat as needed")
    parser.add_argument("--test", action="append", default=[], required=True, help="test ID that must pass")
    parser.add_argument("--risk", choices=["low", "medium", "high"], default="medium")
    parser.add_argument("--allow-linked-pull", action="store_true")
    parser.add_argument("--out", type=Path, required=True, help="new directory for task.json and snapshot.json")


def _run_intake(args: argparse.Namespace, settings: Settings) -> int:
    """The only command that uses the network: GET requests to api.github.com."""
    reader = GitHubReader(HttpsTransport(), settings.allowed_repos)
    snapshot = snapshot_issue(reader, args.repo, args.issue, args.branch)
    writing = (Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE) if args.path else ()
    criteria: list[Any] = [
        AcceptanceCriterion(criterion_id=f"test-{n}", statement="The named test passes", check="test", test_id=test)
        for n, test in enumerate(args.test, start=1)
    ]
    criteria.append(AcceptanceCriterion(criterion_id="human", statement="A person accepts it", check="human"))
    task = task_from_snapshot(
        snapshot,
        operator=_human(args.operator),
        paths=tuple(args.path),
        capabilities=(Capability.REPO_READ, *writing),
        budget=settings.budget_ceiling,
        acceptance=tuple(criteria),
        risk=args.risk,
        now=datetime.now(UTC),
        allow_linked_pull=args.allow_linked_pull,
    )
    try:
        args.out.mkdir(parents=True)
    except FileExistsError:
        raise GefiModelError(ReasonCode.CONFLICT, "the output directory already exists") from None
    (args.out / "task.json").write_bytes(task.canonical())
    (args.out / "snapshot.json").write_bytes(snapshot.canonical())
    emit({"task_id": task.task_id, "task_digest": task.digest(), "snapshot_digest": snapshot.digest()})
    return 0


PLUGIN = Plugin(
    name="controller",
    owner="workspace",
    contracts=(IntakeSnapshot, ForgeGrant, *CONTROLLER_CONTRACTS),
    commands=(
        Command("task", "run the engineering controller", _task_arguments, _run_task),
        Command("intake", "read a GitHub issue into a task (uses the network)", _intake_arguments, _run_intake),
    ),
)
